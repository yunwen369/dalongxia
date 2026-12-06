"""大盘云图扩展数据源（对标 dapanyuntu.com 补齐批次的增量数据）。

主体快照与分组仍在 :mod:`backend.app.datasource.market_cloud`；本模块只承载该
主模块之外的四类增量数据，避免主模块（已逾千行）继续膨胀：

1. 可转债信用评级 —— 东财数据中心 ``RPT_BOND_CB_LIST.RATING``，映射为二级分组
   （AAA / AA+ / AA / AA- / A+ / A及以下 / 未评级）；
2. 沪深两市「较昨日同期」成交额 —— 东财 ``trends2`` 分时成交额（**每分钟值**，
   需按分钟累加），取今日截至最新一分钟与昨日同一时刻的差额；
3. 同分组迷你走势 —— 东财 ``kline`` 近 N 日收盘，按 secid 逐只抓取、并发受控、
   带缓存，供悬浮卡排行列表绘制 sparkline；
4. 各视图涨跌统计 —— 基于整市场快照按视图口径汇总，指数成分类视图的成分名录
   只读缓存、不阻塞请求，未命中时标记 ``pending`` 并由后台线程预热。

红线与主模块一致：数值只来自源站；缺字段、上游失败、日期不匹配一律输出
``None``，不补零、不估算、不合成。本模块不写手写退避循环
（``check_dup_patterns`` P1），重试交由 :func:`netfix.http_request` 的会话适配器。
"""

from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Iterable, List, Optional

from backend.app import config
from backend.app.core import cache, netfix
from backend.app.datasource import market_cloud as mc
from backend.app.datasource import utils

logger = logging.getLogger(__name__)

_DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_TRENDS_URL = "https://push2his.eastmoney.com/api/qt/stock/trends2/get"
_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
_HEADERS = {"Referer": "https://quote.eastmoney.com/", "User-Agent": "Mozilla/5.0"}

MINI_TREND_BARS = 20
_MAX_TREND_CODES = 50
_TREND_WORKERS = 6


def _get_json(url: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """单次 GET 并解析 JSON；任何失败返回 ``None``（不重试、不抛出）。"""
    try:
        resp = netfix.http_request(
            "GET", url, params=params, headers=_HEADERS,
            timeout=config.DATASOURCE_TIMEOUT,
        )
        if resp.status_code != 200:
            return None
        return resp.json()
    except Exception as exc:  # noqa: BLE001 - 上游失败按缺失处理，由调用方降级
        logger.debug("云图扩展取数失败 url=%s：%s", url, type(exc).__name__)
        return None


def _num(value: Any) -> Optional[float]:
    """安全转 float；``-``/空/非数值返回 None。"""
    return utils.to_float(value)


def _ttl(name: str, default: int) -> int:
    """读取 ``config.TTL`` 中登记的缓存秒数，未登记时用默认值。"""
    return int(config.TTL.get(name, default))


# =============================================================
# 一、可转债信用评级（二级分组）
# =============================================================
CB_RATING_BUCKETS: tuple = (
    "AAA", "AA+", "AA", "AA-", "A+", "A及以下", "未评级",
)
_CB_TOP = frozenset(("AAA", "AA+", "AA", "AA-"))
# 评级字母可重复 1~3 次（A / AA / BBB / CC），后接可选 +/-
_RATED_RE = re.compile(r"^([A-D])\1{0,2}[+-]?$")


def cb_rating_bucket(raw: Any) -> str:
    """把上游评级文本归入二级分组。

    上游个别记录带 ``sti`` 后缀（如 ``AA-sti``），取其字母部分；A+ 单列，
    A 及以下（A、A-、BBB 级及更低）合并为一组；空值或无法识别归「未评级」。

    Args:
        raw: 上游 ``RATING`` 字段原值。

    Returns:
        str: ``CB_RATING_BUCKETS`` 之一。
    """
    text = str(raw or "").strip().upper()
    if text.endswith("STI"):
        text = text[:-3]
    if text in _CB_TOP:
        return text
    if text == "A+":
        return "A+"
    if _RATED_RE.match(text):
        return "A及以下"
    return "未评级"


def _load_cb_ratings() -> Dict[str, str]:
    """抓取在市可转债的信用评级并归组（最多 5 页 × 500 条）。"""
    ratings: Dict[str, str] = {}
    page = 1
    while page <= 5:
        payload = _get_json(_DATACENTER_URL, {
            "sortColumns": "PUBLIC_START_DATE", "sortTypes": -1,
            "pageSize": 500, "pageNumber": page,
            "reportName": "RPT_BOND_CB_LIST", "columns": "ALL",
        })
        result = (payload or {}).get("result") or {}
        for row in result.get("data") or []:
            if row.get("DELIST_DATE"):
                continue
            code = str(row.get("SECURITY_CODE") or "").strip()
            if code:
                ratings[code] = cb_rating_bucket(row.get("RATING"))
        pages = int(result.get("pages") or 1)
        if page >= pages:
            break
        page += 1
    return ratings


def cb_ratings() -> Dict[str, str]:
    """可转债代码 → 评级分组（6 小时缓存；上游失败返回空字典，调用方归「未评级」）。"""
    try:
        return cache.get_or_load(
            "market_cloud:cb_ratings", _ttl("market_cloud_cb_rating", 21600),
            _load_cb_ratings,
        ) or {}
    except Exception as exc:  # noqa: BLE001 - 评级缺失不影响主快照
        logger.warning("云图可转债评级取数失败：%s", type(exc).__name__)
        return {}


def cb_rating_of(code: str) -> str:
    """单只可转债的评级分组；名录里没有则「未评级」。"""
    return cb_ratings().get(str(code).strip(), "未评级")


# =============================================================
# 二、较昨日同期成交额
# =============================================================
# 上证指数覆盖沪市全部 A/B 股；深证综指（399106）覆盖深市全部股票。
# 深证成指（399001）只含 500 只成分股，不能代表深市成交额，故不采用。
_TURNOVER_INDEXES = (("sh", "1.000001"), ("sz", "0.399106"))


def _index_cumulative(secid: str) -> Optional[Dict[str, Dict[str, float]]]:
    """取指数近两个交易日的分时成交额并按分钟累加。

    Args:
        secid: 东财指数 secid。

    Returns:
        Optional[Dict[str, Dict[str, float]]]: ``{日期: {HH:MM: 截至该分钟的累计成交额(元)}}``；
        上游失败或无数据返回 None。
    """
    payload = _get_json(_TRENDS_URL, {
        "secid": secid, "ndays": 2, "iscr": 0,
        "fields1": "f1,f2,f3,f4,f5,f6,f7,f8",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
    })
    trends = ((payload or {}).get("data") or {}).get("trends") or []
    by_day: Dict[str, Dict[str, float]] = {}
    running: Dict[str, float] = {}
    for line in trends:
        parts = str(line).split(",")
        if len(parts) < 7:
            continue
        stamp = parts[0]
        day, clock = stamp[:10], stamp[11:16]
        amount = _num(parts[6])
        if amount is None:
            continue
        running[day] = running.get(day, 0.0) + amount
        by_day.setdefault(day, {})[clock] = running[day]
    return by_day or None


def _load_turnover_diff() -> Optional[Dict[str, Any]]:
    """计算今日截至最新一分钟的两市成交额与昨日同一时刻的差额。"""
    series: Dict[str, Dict[str, Dict[str, float]]] = {}
    for key, secid in _TURNOVER_INDEXES:
        data = _index_cumulative(secid)
        if not data:
            return None
        series[key] = data
    sh, sz = series["sh"], series["sz"]
    common_days = sorted(set(sh) & set(sz))
    if len(common_days) < 2:
        return None
    today, prev = common_days[-1], common_days[-2]
    latest = sorted(set(sh[today]) & set(sz[today]))
    if not latest:
        return None
    clock = latest[-1]
    if clock not in sh[prev] or clock not in sz[prev]:
        return None
    now_sum = sh[today][clock] + sz[today][clock]
    before_sum = sh[prev][clock] + sz[prev][clock]
    diff = round((now_sum - before_sum) / 1e8, 2)
    return {
        "value": diff,
        "unit": "亿元",
        "label": "放量" if diff > 0 else ("缩量" if diff < 0 else "持平"),
        "clock": clock,
        "date": today,
        "prevDate": prev,
    }


def turnover_diff() -> Optional[Dict[str, Any]]:
    """两市「较昨日同期」成交额（与主快照同为 60 秒缓存）。

    Returns:
        Optional[Dict[str, Any]]: ``{value, unit, label, clock, date, prevDate}``；
        上游失败或日期不匹配返回 None（前端显示 --）。
    """
    try:
        return cache.get_or_load(
            "market_cloud:turnover_diff", _ttl("market_cloud", 60),
            _load_turnover_diff,
        )
    except Exception as exc:  # noqa: BLE001 - 辅助指标缺失不影响主响应
        logger.warning("云图较昨日同期取数失败：%s", type(exc).__name__)
        return None


# =============================================================
# 三、日 K / 迷你走势（东财 kline）
# =============================================================
def _is_shanghai(code: str) -> bool:
    """是否沪市：股票 6 开头、基金 5 开头、可转债 11 开头、B 股 900 开头。

    注意北交所新代码段为 920xxx（同样以 9 开头），不能按首位数字简单判定；
    A 股股票与 ETF 没有以 11 开头的代码，故 11 归沪市对各市场都安全。
    """
    if code.startswith("9"):
        return code.startswith("900")
    return code.startswith(("6", "5", "11"))


def secid_of(market: str, code: str) -> Optional[str]:
    """把市场 + 代码拼成东财 secid；无法判定的返回 None。

    沪市标的前缀 ``1``，深市与北交所前缀 ``0``；港股为 ``116.`` + 5 位代码；
    美股 secid 规则不同，本批次未接入。
    """
    text = str(code or "").strip()
    if not text:
        return None
    if market == "hk":
        return "116." + text.zfill(5)
    if market == "us":
        return None
    return ("1." if _is_shanghai(text) else "0.") + text


def _fetch_kline(secid: str, bars: int) -> Optional[List[Dict[str, Any]]]:
    """取近 ``bars`` 根日 K（前复权），返回按日期升序的行；失败返回 None。"""
    payload = _get_json(_KLINE_URL, {
        "secid": secid, "klt": 101, "fqt": 1, "lmt": bars,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57",
    })
    data = (payload or {}).get("data") or {}
    rows: List[Dict[str, Any]] = []
    for line in data.get("klines") or []:
        parts = str(line).split(",")
        if len(parts) < 7:
            continue
        rows.append({
            "date": parts[0],
            "open": _num(parts[1]),
            "close": _num(parts[2]),
            "high": _num(parts[3]),
            "low": _num(parts[4]),
            "volume": _num(parts[5]),   # 手
            "amount": _num(parts[6]),   # 元
        })
    return rows or None


def kline_rows(market: str, code: str, bars: Optional[int] = None) -> Optional[List[Dict[str, Any]]]:
    """各市场日 K 行（5 分钟缓存）；未接入或取数失败返回 None。"""
    count = int(bars or mc._KLINE_BARS)
    secid = secid_of(market, code)
    if not secid:
        return None
    key = f"market_cloud:kline:{market}:{code}:{count}"
    try:
        return cache.get_or_load(key, _ttl("market_cloud_kline", 300),
                                lambda: _fetch_kline(secid, count)) or None
    except Exception as exc:  # noqa: BLE001 - K 线缺失按空态展示（§7.3）
        logger.warning("云图日 K 取数失败 market=%s code=%s：%s", market, code, type(exc).__name__)
        return None


def _closes(code: str, market: str) -> Optional[List[float]]:
    secid = secid_of(market, code)
    if not secid:
        return None
    rows = _fetch_kline(secid, MINI_TREND_BARS)
    if not rows:
        return None
    closes = [r["close"] for r in rows if r["close"] is not None]
    return closes or None


def mini_trends(market: str, codes: Iterable[str]) -> Dict[str, Optional[List[float]]]:
    """批量取近 N 日收盘，供排行 sparkline 使用。

    逐只请求东财 kline，6 路并发，单只 5 分钟缓存；任一只失败只影响它自己
    （值为 None），不拖垮整批。

    Args:
        market: 市场键。
        codes: 标的代码（最多取前 50 个）。

    Returns:
        Dict[str, Optional[List[float]]]: ``{code: 收盘序列}``，失败的代码值为 None。
    """
    wanted = list(dict.fromkeys(
        str(c).strip() for c in codes if str(c).strip()
    ))[:_MAX_TREND_CODES]
    ttl = _ttl("market_cloud_kline", 300)
    out: Dict[str, Optional[List[float]]] = {}
    todo: List[str] = []
    for code in wanted:
        cached = cache.get(f"market_cloud:closes:{market}:{code}", ttl)
        if cached is not None:
            out[code] = cached
        else:
            todo.append(code)
    if todo:
        with ThreadPoolExecutor(max_workers=_TREND_WORKERS) as pool:
            results = list(pool.map(lambda c: _closes(c, market), todo))
        for code, closes in zip(todo, results):
            out[code] = closes
            if closes is not None:
                try:
                    cache.set(f"market_cloud:closes:{market}:{code}", closes)
                except Exception:  # noqa: BLE001 - 写缓存失败不影响本次返回
                    logger.debug("迷你走势写缓存失败 code=%s", code)
    return out


# =============================================================
# 四、各视图涨跌统计
# =============================================================
_PERIOD_KEY = {
    "day": "changePct", "week": "changePctWeek",
    "month": "changePctMonth", "year": "changePctYear",
}
_warm_lock = threading.Lock()
_warming: set = set()


def _pct_of(item: Dict[str, Any], period: str) -> Optional[float]:
    """取标的在指定周期下的涨跌幅（day 取 changePct，其余取 extra.*）。"""
    if period == "day":
        return item.get("changePct")
    return (item.get("extra") or {}).get(_PERIOD_KEY.get(period, "changePctDay"))


def _stat(items: Iterable[Dict[str, Any]], period: str) -> Dict[str, Any]:
    """涨跌家数与平均涨跌幅（与主模块 ``_group_stat`` 同口径：±0.05 为平盘）。"""
    up = flat = down = 0
    total = 0.0
    sample = 0
    for it in items:
        pct = _pct_of(it, period)
        if pct is None:
            continue
        sample += 1
        total += pct
        if pct > 0.05:
            up += 1
        elif pct < -0.05:
            down += 1
        else:
            flat += 1
    return {
        "avgPct": round(total / sample, 2) if sample else None,
        "up": up, "flat": flat, "down": down,
        "count": sample,
    }


def _warm_members(view: str) -> None:
    """后台预热指数成分名录缓存（同一视图同进程只预热一次）。"""
    with _warm_lock:
        if view in _warming:
            return
        _warming.add(view)
    try:
        threading.Thread(
            target=lambda: mc.index_members(view), name=f"mc-warm-{view}", daemon=True,
        ).start()
    except Exception:  # noqa: BLE001 - 预热失败时下次请求再试
        with _warm_lock:
            _warming.discard(view)


def view_stats(period: str = "day", codes: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """A 股各快捷视图的涨跌统计（基于整市场快照，60 秒缓存）。

    指数成分类视图（hs300 / a500）只读成分名录缓存：未命中时不阻塞请求，
    返回 ``None`` 并记入 ``pending``，同时起后台线程预热，前端稍后重取。

    Args:
        period: 涨跌周期（非法值回退 day）。
        codes: 自选代码列表；为空时 ``watchlist`` 为 None。

    Returns:
        Dict[str, Any]: ``{asOf, period, views: {view: stat|None}, watchlist, pending}``。
    """
    period_value = period if period in mc.PERIODS else "day"
    snap = mc.snapshot("stock")
    items = snap["items"]
    views: Dict[str, Optional[Dict[str, Any]]] = {}
    pending: List[str] = []
    for view in mc.VIEWS:
        if view == "watchlist":
            continue
        members = None
        if view in mc._INDEX_BOARD or view in mc._INDEX_CSINDEX:
            cached = cache.get(
                f"market_cloud:members:{view}",
                _ttl("market_cloud_index", 43200),
            )
            if not cached:
                views[view] = None
                pending.append(view)
                _warm_members(view)
                continue
            members = frozenset(cached)
        subset = [
            it for it in items
            if mc._match_view(it, view) and (members is None or it["code"] in members)
        ]
        views[view] = _stat(subset, period_value)

    wanted = {str(c).strip() for c in (codes or ()) if str(c).strip()}
    watchlist = _stat(
        (it for it in items if it["code"] in wanted), period_value,
    ) if wanted else None
    return {
        "market": "stock",
        "period": period_value,
        "asOf": snap["as_of"],
        "views": views,
        "watchlist": watchlist,
        "pending": pending,
    }
