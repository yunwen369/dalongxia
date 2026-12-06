# -*- coding: utf-8 -*-
"""大盘云图数据源与路由的离线单测（全流程打桩，绝不触网）。

覆盖「对标 dapanyuntu.com 补齐」批次的真实契约，而不是实现细节：

1. 可转债评级分桶（含上游 ``sti`` 后缀、重复字母评级）与价格带；
2. secid 映射（沪/深/北交所/港股/美股、沪市可转债 11 段、B 股 900 段）；
3. 「较昨日同期」成交额——东财 ``trends2`` 第 7 列为**每分钟**成交额，
   必须按分钟累加后再比较（本文件专门锁这条，避免退回「取末行」的错口径）；
4. 日 K / 迷你走势 / 视图统计的取数与缓存语义（失败不缓存、上限 50 只）；
5. 概览响应：周期改写不改缓存、ETF 默认隐藏分组、上游失败与真实为空的区分、
   磁盘旧快照的陈旧标记；
6. 筛选树排序（可转债价格带按价格升序、评级按 AAA→未评级）；
7. 单标的详情的「同分组」口径（同一级 **且** 同一二级）；
8. ``/view-stats``、``/trends`` 两个新增端点的参数校验与响应外壳；
9. 前端承载文件的本批契约（脚本加载顺序、版本号三处一致、演示生成器已清理）。
"""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.core import cache, netfix
from backend.app.datasource import market_cloud as mc
from backend.app.datasource import market_cloud_ext as ext
from backend.app.datasource import utils
from backend.app.routers import market_cloud as mc_router

ROOT = Path(__file__).resolve().parents[1]
CLOUD = ROOT / "frontend" / "market-cloud"


# =============================================================
# 夹具
# =============================================================
@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """红线：本文件的任何用例都不得访问网络。

    把 ``netfix.http_request`` 打成抛错——若某个用例忘了打桩，会立刻红，
    而不是悄悄依赖外网（那会让「上游被封锁」的环境表现成用例失败）。
    """
    def _boom(*args, **kwargs):  # noqa: ARG001 - 签名对齐被测函数
        raise AssertionError("单测不得访问网络，请打桩 _fetch_page / _get_json")

    monkeypatch.setattr(netfix, "http_request", _boom)


@pytest.fixture(autouse=True)
def _reset_warming():
    """重置视图统计的后台预热标记（进程级状态，跨用例会互相污染）。"""
    ext._warming.clear()  # noqa: SLF001 - 测试隔离需直接复位模块级集合
    yield
    ext._warming.clear()  # noqa: SLF001


def _row(code, name, price=10.0, pct=1.0, *, cap_yuan=5e10, turnover_yuan=1e8,
         industry="白酒", week=None, month=None, year=None, high=None, low=None,
         prev=None, rate=1.2):
    """构造一条东财 clist 原始记录（字段号与上游一致）。"""
    return {
        "f12": code, "f14": name, "f2": price, "f3": pct, "f4": 0.1,
        "f6": turnover_yuan, "f8": rate,
        "f15": high if high is not None else price * 1.02,
        "f16": low if low is not None else price * 0.98,
        "f18": prev if prev is not None else price / (1 + pct / 100),
        "f20": cap_yuan, "f21": cap_yuan * 0.8, "f100": industry,
        "f109": week, "f110": month, "f25": year,
    }


def _stock_rows():
    """三只 A 股：两只食品饮料（同一级/同一二级）+ 一只电力设备；含周/月/年口径。"""
    return [
        _row("600519", "贵州茅台", price=1500.0, pct=1.2, cap_yuan=1.9e12, industry="白酒",
             week=4.0, month=7.0, year=18.0),
        _row("000858", "五粮液", price=140.0, pct=-0.8, cap_yuan=5.4e11, industry="白酒",
             week=-2.0, month=3.0, year=9.0),
        _row("300750", "宁德时代", price=250.0, pct=2.5, cap_yuan=1.1e12, industry="电池",
             week=6.0, month=11.0, year=25.0),
    ]


def _fake_clist(rows, *, fail_pages=(), empty=False):
    """生成 ``_fetch_page`` 桩：按页码切片，可指定失败页 / 整体为空。"""
    page_size = mc._PAGE_SIZE  # noqa: SLF001 - 与被测分页口径保持一致

    def _fetch(fs: str, page: int):  # noqa: ARG001 - fs 由各用例自己关心
        if page in fail_pages:
            return None
        if empty:
            return {}
        start = (page - 1) * page_size
        chunk = rows[start:start + page_size]
        if not chunk:
            return {}
        return {"diff": chunk, "total": len(rows)}

    return _fetch


def _stub_snapshot(monkeypatch, items, *, as_of=None, total=None,
                   missing=0, pages=1):
    """直接替换 ``mc.snapshot``，省掉抓取链路（供概览/详情类用例使用）。"""
    snap = {
        "items": items,
        "total": total if total is not None else len(items),
        "pages_expected": pages,
        "pages_ok": pages - missing,
        "missing_pages": missing,
        "as_of": as_of or utils.now_text(),
    }
    monkeypatch.setattr(mc, "snapshot", lambda market, force=False: dict(snap))
    return snap


def _items(rows, market="stock"):
    """把原始行转成 ItemDTO（跳过 None）。"""
    out = []
    for row in rows:
        item = mc._to_item(row, market)  # noqa: SLF001 - 被测归一化函数
        if item is not None:
            out.append(item)
    return out


# =============================================================
# 一、可转债评级分桶
# =============================================================
class TestCbRatingBucket:
    """上游 RATING 文本 → 二级分组。"""

    @pytest.mark.parametrize("raw,expected", [
        ("AAA", "AAA"),
        ("AAAsti", "AAA"),          # 上游带 sti 后缀的变体
        ("AA+", "AA+"),
        ("AA+sti", "AA+"),
        ("AA", "AA"),
        ("aa-sti", "AA-"),          # 小写 + 后缀
        ("AA-", "AA-"),
        ("A+", "A+"),
        ("A", "A及以下"),
        ("A-", "A及以下"),
        ("BBB+", "A及以下"),        # 重复字母评级不得被误判为「未评级」
        ("BBB", "A及以下"),
        ("CC", "A及以下"),
        ("C", "A及以下"),
        ("", "未评级"),
        (None, "未评级"),
        ("-", "未评级"),
        ("--", "未评级"),
        ("无评级", "未评级"),
    ])
    def test_bucket_mapping(self, raw, expected):
        assert ext.cb_rating_bucket(raw) == expected

    def test_every_output_is_a_declared_bucket(self):
        for raw in ("AAA", "AA+", "AA-", "A+", "BBB", "CC", "", None, "xyz"):
            assert ext.cb_rating_bucket(raw) in ext.CB_RATING_BUCKETS

    def test_bucket_order_is_high_to_low(self):
        """筛选面板按该顺序展示，顺序变了会与对标站点不一致。"""
        assert ext.CB_RATING_BUCKETS == ("AAA", "AA+", "AA", "AA-", "A+", "A及以下", "未评级")


class TestCbRatings:
    """评级名录抓取与缓存。"""

    def test_load_skips_delisted_and_pages(self, monkeypatch):
        calls = []

        def _get_json(url, params):
            calls.append(params["pageNumber"])
            assert params["reportName"] == "RPT_BOND_CB_LIST"
            if params["pageNumber"] == 1:
                return {"result": {"pages": 2, "data": [
                    {"SECURITY_CODE": "113050", "RATING": "AA+", "DELIST_DATE": None},
                    {"SECURITY_CODE": "123089", "RATING": "A+sti", "DELIST_DATE": None},
                ]}}
            return {"result": {"pages": 2, "data": [
                {"SECURITY_CODE": "118000", "RATING": "AAA", "DELIST_DATE": "2026-01-05"},
                {"SECURITY_CODE": "110001", "RATING": "BBB", "DELIST_DATE": None},
            ]}}

        monkeypatch.setattr(ext, "_get_json", _get_json)
        ratings = ext._load_cb_ratings()  # noqa: SLF001
        assert calls == [1, 2], "必须按 pages 翻页，且不越界"
        assert ratings["113050"] == "AA+"
        assert ratings["123089"] == "A+"
        assert "118000" not in ratings, "已退市转债不得进入评级名录"
        assert ratings["110001"] == "A及以下"

    def test_rating_of_unknown_code_is_unrated(self, monkeypatch):
        monkeypatch.setattr(ext, "_load_cb_ratings", lambda: {"113050": "AA+"})
        assert ext.cb_rating_of("113050") == "AA+"
        assert ext.cb_rating_of("999999") == "未评级"

    def test_upstream_failure_yields_empty_and_unrated(self, monkeypatch):
        monkeypatch.setattr(ext, "_get_json", lambda url, params: None)
        assert ext.cb_ratings() == {}
        assert ext.cb_rating_of("113050") == "未评级"

    def test_second_call_hits_cache(self, monkeypatch):
        calls = []

        def _get_json(url, params):
            calls.append(params["pageNumber"])
            return {"result": {"pages": 1, "data": [
                {"SECURITY_CODE": "113050", "RATING": "AA+", "DELIST_DATE": None},
            ]}}

        monkeypatch.setattr(ext, "_get_json", _get_json)
        ext.cb_ratings()
        ext.cb_ratings()
        assert calls == [1], "6 小时缓存内不得重复回源"


# =============================================================
# 二、可转债价格带
# =============================================================
class TestPriceBand:
    """价格带名称必须自带区间（与对标站点筛选面板一致）。"""

    @pytest.mark.parametrize("price,expected", [
        (None, "无价格"),
        (99.5, "债性区（<110）"),
        (109.99, "债性区（<110）"),
        (110.0, "平衡区（110–120）"),
        (119.99, "平衡区（110–120）"),
        (120.0, "偏股区（120–130）"),
        (129.99, "偏股区（120–130）"),
        (130.0, "股性区（130–150）"),
        (149.99, "股性区（130–150）"),
        (150.0, "高价区（≥150）"),
        (1000.0, "高价区（≥150）"),
    ])
    def test_band_edges(self, price, expected):
        assert mc._price_band(price) == expected  # noqa: SLF001

    def test_band_rank_is_ascending_by_price(self):
        ranks = [mc._band_rank(name) for name, _, _ in mc._CB_BANDS]  # noqa: SLF001
        assert ranks == sorted(ranks)
        assert mc._band_rank(mc._NO_PRICE_BAND) == len(mc._CB_BANDS)  # noqa: SLF001

    def test_each_band_label_carries_its_range(self):
        """名称必须自带区间：``<110`` / ``110–120`` / ``≥150`` 三种写法都算。"""
        for name, _, _ in mc._CB_BANDS:  # noqa: SLF001
            assert re.search(r"\d", name), name
            assert any(ch in name for ch in ("<", "≥", "–")), name


# =============================================================
# 三、secid 映射
# =============================================================
class TestSecid:
    """东财 secid 前缀：沪市 1、深市/北交所 0、港股 116。"""

    @pytest.mark.parametrize("market,code,expected", [
        ("stock", "600519", "1.600519"),
        ("stock", "688981", "1.688981"),
        ("stock", "900901", "1.900901"),      # 沪市 B 股
        ("stock", "000001", "0.000001"),
        ("stock", "300750", "0.300750"),
        ("stock", "301288", "0.301288"),
        ("stock", "920002", "0.920002"),      # 北交所新代码段不得判成沪市
        ("stock", "830799", "0.830799"),
        ("stock", "430047", "0.430047"),
        ("etf", "510300", "1.510300"),
        ("etf", "159915", "0.159915"),
        ("convertible", "113050", "1.113050"),
        ("convertible", "110001", "1.110001"),
        ("convertible", "111000", "1.111000"),
        ("convertible", "118000", "1.118000"),
        ("convertible", "123089", "0.123089"),
        ("hk", "00700", "116.00700"),
        ("hk", "700", "116.00700"),           # 不足 5 位左补零
        ("us", "AAPL", None),                 # 美股未接入
        ("stock", "", None),
        ("stock", None, None),
    ])
    def test_secid(self, market, code, expected):
        assert ext.secid_of(market, code) == expected


# =============================================================
# 四、较昨日同期成交额
# =============================================================
def _trends_payload(lines):
    return {"data": {"trends": lines}}


def _minute_lines(day, minutes, amounts):
    """按分钟序列造 trends2 行：时间,开,收,高,低,量,**每分钟额**,均价。"""
    out = []
    for minute, amount in zip(minutes, amounts):
        out.append(f"{day} {minute},3360.00,3361.00,3362.00,3359.00,1000,{amount},3360.50")
    return out


class TestTurnoverDiff:
    """「较昨日同期」必须按分钟累加每分钟成交额，不能直接取末行。"""

    def test_cumulative_sums_per_minute_amounts(self, monkeypatch):
        lines = _minute_lines("2026-12-04", ["09:31", "09:32", "09:33"], [10.0, 20.0, 30.0])
        monkeypatch.setattr(ext, "_get_json", lambda url, params: _trends_payload(lines))
        data = ext._index_cumulative("1.000001")  # noqa: SLF001
        assert data["2026-12-04"]["09:31"] == 10.0
        assert data["2026-12-04"]["09:32"] == 30.0, "每分钟额必须累加"
        assert data["2026-12-04"]["09:33"] == 60.0

    def test_cumulative_skips_malformed_lines(self, monkeypatch):
        lines = _minute_lines("2026-12-04", ["09:31"], [10.0]) + ["坏行", "2026-12-04 09:32,a,b"]
        monkeypatch.setattr(ext, "_get_json", lambda url, params: _trends_payload(lines))
        data = ext._index_cumulative("1.000001")  # noqa: SLF001
        assert list(data["2026-12-04"]) == ["09:31"]

    def test_intraday_diff_compares_same_minute(self, monkeypatch):
        """盘中：今日最新一分钟 vs 昨日同一分钟（不是昨日收盘）。"""
        lines = (_minute_lines("2026-12-03", ["09:31", "09:32"], [5e7, 5e7])
                 + _minute_lines("2026-12-04", ["09:31", "09:32"], [1e8, 2e8]))
        # 两个指数都要回两天数据，否则两市无共同交易日 → 无法比较
        monkeypatch.setattr(ext, "_get_json", lambda url, params: _trends_payload(lines))
        diff = ext._load_turnover_diff()  # noqa: SLF001
        assert diff is not None
        # 今日两市 09:32 累计 = (1e8+2e8)*2 = 6e8；昨日 09:32 = (5e7+5e7)*2 = 2e8
        assert diff["value"] == pytest.approx(4.0, abs=0.01)   # 亿元
        assert diff["label"] == "放量"
        assert diff["clock"] == "09:32"
        assert diff["date"] == "2026-12-04"
        assert diff["prevDate"] == "2026-12-03"

    def test_shrink_is_labelled(self, monkeypatch):
        lines = (_minute_lines("2026-12-03", ["15:00"], [3e8])
                 + _minute_lines("2026-12-04", ["15:00"], [1e8]))
        monkeypatch.setattr(ext, "_get_json", lambda url, params: _trends_payload(lines))
        diff = ext._load_turnover_diff()  # noqa: SLF001
        assert diff["value"] < 0
        assert diff["label"] == "缩量"

    def test_single_day_returns_none(self, monkeypatch):
        """上游只回一天数据（如新股上市首日）→ 无同期可比，返回 None 而不是 0。"""
        lines = _minute_lines("2026-12-04", ["15:00"], [1e8])
        monkeypatch.setattr(ext, "_get_json", lambda url, params: _trends_payload(lines))
        assert ext._load_turnover_diff() is None  # noqa: SLF001

    def test_minute_mismatch_returns_none(self, monkeypatch):
        """昨日缺同一分钟（半日市）→ 无同期可比，返回 None。"""
        today = _minute_lines("2026-12-04", ["09:31", "15:00"], [1e8, 1e8])
        prev = _minute_lines("2026-12-03", ["09:31"], [1e8])

        def _get_json(url, params):
            return _trends_payload(today if params["secid"] == "1.000001" else prev)

        monkeypatch.setattr(ext, "_get_json", _get_json)
        assert ext._load_turnover_diff() is None  # noqa: SLF001

    def test_upstream_failure_returns_none(self, monkeypatch):
        monkeypatch.setattr(ext, "_get_json", lambda url, params: None)
        assert ext.turnover_diff() is None

    def test_diff_is_cached_for_a_minute(self, monkeypatch):
        calls = []

        def _two_days(url, params):
            calls.append(params["secid"])
            return _trends_payload(
                _minute_lines("2026-12-03", ["15:00"], [1e8])
                + _minute_lines("2026-12-04", ["15:00"], [2e8]))

        monkeypatch.setattr(ext, "_get_json", _two_days)
        first = ext.turnover_diff()
        second = ext.turnover_diff()
        assert first is not None and second is not None
        assert first["value"] == pytest.approx(2.0, abs=0.01), \
            "两市各 2e8 − 各 1e8 = 2e8 元 = 2.0 亿元"
        assert len(calls) == 2, "60 秒缓存内只回源一次（两个指数各一次）"


# =============================================================
# 五、日 K 与迷你走势
# =============================================================
def _kline_payload(rows):
    return {"data": {"klines": [
        f"{d},{o},{c},{h},{l},{v},{a}" for d, o, c, h, l, v, a in rows
    ]}}


class TestKline:
    """日 K 行解析、缓存与市场分支。"""

    def test_fetch_kline_parses_rows(self, monkeypatch):
        payload = _kline_payload([
            ("2026-12-03", 10, 11, 12, 9.5, 1000, 1010),
            ("2026-12-04", 11, 12, 12.5, 10.5, 1200, 1210),
        ])
        monkeypatch.setattr(ext, "_get_json", lambda url, params: payload)
        rows = ext._fetch_kline("1.600519", 2)  # noqa: SLF001
        assert [r["date"] for r in rows] == ["2026-12-03", "2026-12-04"]
        assert rows[1]["close"] == 12.0
        assert rows[1]["volume"] == 1200.0
        assert rows[1]["amount"] == 1210.0

    def test_fetch_kline_skips_short_lines(self, monkeypatch):
        monkeypatch.setattr(ext, "_get_json",
                            lambda url, params: {"data": {"klines": ["2026-12-04,10,11"]}})
        assert ext._fetch_kline("1.600519", 2) is None  # noqa: SLF001

    def test_kline_rows_cached(self, monkeypatch):
        calls = []
        payload = _kline_payload([("2026-12-04", 11, 12, 12.5, 10.5, 1200, 1210)])

        def _get_json(url, params):
            calls.append(params["secid"])
            return payload

        monkeypatch.setattr(ext, "_get_json", _get_json)
        ext.kline_rows("etf", "510300")
        ext.kline_rows("etf", "510300")
        assert calls == ["1.510300"], "5 分钟缓存内不得重复回源"

    def test_kline_failure_not_cached(self, monkeypatch):
        calls = []

        def _get_json(url, params):
            calls.append(1)
            return None

        monkeypatch.setattr(ext, "_get_json", _get_json)
        assert ext.kline_rows("etf", "510300") is None
        assert ext.kline_rows("etf", "510300") is None
        assert len(calls) == 2, "失败结果不得写入缓存（否则 5 分钟内无法恢复）"

    def test_us_market_not_supported(self):
        assert mc._kline_of("us", "AAPL") is None  # noqa: SLF001

    def test_stock_kline_uses_ashare_chain(self, monkeypatch):
        from backend.app.datasource import ashare

        monkeypatch.setattr(ashare, "get_kline", lambda code, period, fq, bars:
                            [{"date": "2026-12-04", "open": 1, "close": 2,
                              "high": 3, "low": 0.5, "volume": 10}])
        kline = mc._kline_of("stock", "600519")  # noqa: SLF001
        assert kline["dates"] == ["2026-12-04"]
        assert kline["ma"]["ma5"] == [None]
        assert kline["ma"]["ma10"] == [None]

    def test_stock_kline_failure_is_none(self, monkeypatch):
        from backend.app.datasource import ashare

        def _boom(*args, **kwargs):
            raise RuntimeError("上游不可用")

        monkeypatch.setattr(ashare, "get_kline", _boom)
        assert mc._kline_of("stock", "600519") is None  # noqa: SLF001


class TestMiniTrends:
    """排行 sparkline 的批量取数。"""

    def test_caps_at_fifty_codes_and_dedupes(self, monkeypatch):
        calls = []

        def _get_closes(code, market):
            calls.append(code)
            return [1.0, 2.0]

        monkeypatch.setattr(ext, "_closes", _get_closes)
        codes = [f"60{i:04d}" for i in range(55)] + ["600000", "600000"]
        out = ext.mini_trends("stock", codes)
        assert len(out) == 50, "单批最多 50 只（与端点契约一致）"
        assert len(calls) == 50, "重复代码只请求一次"

    def test_partial_failure_only_affects_that_code(self, monkeypatch):
        def _get_closes(code, market):
            return None if code == "000858" else [1.0, 2.0]

        monkeypatch.setattr(ext, "_closes", _get_closes)
        out = ext.mini_trends("stock", ["600519", "000858"])
        assert out["600519"] == [1.0, 2.0]
        assert out["000858"] is None

    def test_closes_drop_none_and_empty(self, monkeypatch):
        monkeypatch.setattr(ext, "_get_json", lambda url, params: _kline_payload([
            ("2026-12-03", 1, 10, 10, 10, 1, 1),
            ("2026-12-04", 1, 11, 11, 11, 1, 1),
        ]))
        assert ext._closes("600519", "stock") == [10.0, 11.0]  # noqa: SLF001

    def test_closes_none_when_unsupported(self):
        assert ext._closes("AAPL", "us") is None  # noqa: SLF001


# =============================================================
# 六、视图统计
# =============================================================
class TestViewStats:
    """左栏每行均值：整市场口径，成分视图未就绪时如实返回 pending。"""

    def test_shape_and_non_index_views(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        monkeypatch.setattr(ext, "_warm_members", lambda view: None)
        stats = ext.view_stats("day")
        assert stats["market"] == "stock"
        assert stats["period"] == "day"
        assert "watchlist" not in stats["views"], "自选由 codes 单独给出"
        assert stats["views"]["all"]["count"] == 3
        assert stats["views"]["sh"]["count"] == 1        # 600519
        assert stats["views"]["sz"]["count"] == 2        # 000858 / 300750
        assert stats["views"]["chinext"]["count"] == 1   # 300750
        assert stats["views"]["star"]["count"] == 0
        assert stats["pending"] == ["hs300", "a500"], "成分名录未缓存时必须如实 pending"
        assert stats["views"]["hs300"] is None

    def test_index_views_use_cached_members(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        cache.set("market_cloud:members:hs300", ["600519"])
        cache.set("market_cloud:members:a500", ["600519", "000858"])
        stats = ext.view_stats("day")
        assert stats["pending"] == []
        assert stats["views"]["hs300"]["count"] == 1
        assert stats["views"]["a500"]["count"] == 2

    def test_warm_is_triggered_for_missing_members(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        warmed = []
        monkeypatch.setattr(ext, "_warm_members", lambda view: warmed.append(view))
        ext.view_stats("day")
        assert warmed == ["hs300", "a500"]

    def test_period_switch_uses_extra_field(self, monkeypatch):
        rows = [
            _row("600519", "贵州茅台", pct=1.0, week=6.0),
            _row("000858", "五粮液", pct=-1.0, week=2.0),
        ]
        _stub_snapshot(monkeypatch, _items(rows))
        monkeypatch.setattr(ext, "_warm_members", lambda view: None)
        day = ext.view_stats("day")
        week = ext.view_stats("week")
        assert day["views"]["all"]["avgPct"] == 0.0
        assert week["views"]["all"]["avgPct"] == 4.0

    def test_illegal_period_falls_back_to_day(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        monkeypatch.setattr(ext, "_warm_members", lambda view: None)
        assert ext.view_stats("q1")["period"] == "day"

    def test_watchlist_stat_from_codes(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        monkeypatch.setattr(ext, "_warm_members", lambda view: None)
        stats = ext.view_stats("day", ["600519", "999999"])
        assert stats["watchlist"]["count"] == 1
        assert ext.view_stats("day")["watchlist"] is None


# =============================================================
# 七、概览
# =============================================================
class TestOverview:
    """§7.1 响应的本批新增字段与错误语义。"""

    def test_default_hidden_groups(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items([_row("510300", "沪深300ETF")], "etf"), total=1)
        monkeypatch.setattr(ext, "turnover_diff", lambda: None)
        etf = mc.overview("etf")
        assert etf["defaultHiddenGroups"] == ["etf:债券", "etf:货币"]

        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        assert mc.overview("stock")["defaultHiddenGroups"] == []

    def test_summary_turnover_diff_only_for_stock(self, monkeypatch):
        fixed = {"value": 3595.21, "unit": "亿元", "label": "放量",
                 "clock": "15:00", "date": "2026-12-04", "prevDate": "2026-12-03"}
        calls = []
        monkeypatch.setattr(ext, "turnover_diff", lambda: calls.append(1) or fixed)
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        stock = mc.overview("stock")
        assert stock["summary"]["turnoverDiff"] == 3595.21
        assert stock["summary"]["turnoverDiffLabel"] == "放量"
        assert stock["summary"]["turnoverDiffAsOf"] == "2026-12-04 15:00"

        calls.clear()
        _stub_snapshot(monkeypatch, _items([_row("510300", "沪深300ETF")], "etf"), total=1)
        etf = mc.overview("etf")
        assert etf["summary"]["turnoverDiff"] is None
        assert calls == [], "非 A 股市场不得触发较昨日同期取数"

    def test_turnover_diff_none_not_zero(self, monkeypatch):
        """上游失败时必须是 None（前端显示 --），不得补 0 冒充「持平」。"""
        monkeypatch.setattr(ext, "turnover_diff", lambda: None)
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        summary = mc.overview("stock")["summary"]
        assert summary["turnoverDiff"] is None
        assert summary["turnoverDiffLabel"] is None

    def test_period_switch_does_not_mutate_snapshot(self, monkeypatch):
        rows = [_row("600519", "贵州茅台", pct=1.0, week=6.0, month=9.0, year=20.0)]
        snap = _stub_snapshot(monkeypatch, _items(rows))
        week = mc.overview("stock", period="week")
        assert week["groups"][0]["children"][0]["items"][0]["changePct"] == 6.0
        assert snap["items"][0]["changePct"] == 1.0, "周期改写必须是副本，不得污染缓存快照"
        assert week["legend"]["max"] == pytest.approx(10.0)   # 4.0 × 2.5
        assert week["legend"]["period"] == "week"

    def test_etf_note_mentions_missing_bond_board(self, monkeypatch):
        monkeypatch.setattr(ext, "turnover_diff", lambda: None)
        _stub_snapshot(monkeypatch, _items([_row("510300", "沪深300ETF")], "etf"), total=1)
        note = mc.overview("etf")["sourceNote"]
        assert "债券型 ETF" in note and "默认隐藏" in note

    def test_convertible_has_no_market_note(self, monkeypatch):
        monkeypatch.setattr(ext, "cb_rating_of", lambda code: "AA+")
        _stub_snapshot(monkeypatch, _items([_row("113050", "浦发转债", price=105.0)], "convertible"),
                       total=1)
        assert mc.overview("convertible")["sourceNote"] is None

    def test_index_view_unavailable_uses_chinese_label(self, monkeypatch):
        """成分名录不可用时，提示文案不得暴露内部键「hs300」。"""
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        monkeypatch.setattr(mc, "index_members", lambda view: frozenset())
        data = mc.overview("stock", view="hs300")
        assert data["view"] == "all"
        assert "沪深300" in data["notice"]
        assert "hs300" not in data["notice"]
        assert any("成分名录拉取失败" in n for n in data["sourceNote"].split("；"))

    def test_index_view_filters_by_members(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        monkeypatch.setattr(mc, "index_members", lambda view: frozenset({"600519"}))
        data = mc.overview("stock", view="hs300")
        leaves = [it["code"] for g in data["groups"] for c in g["children"] for it in c["items"]]
        assert leaves == ["600519"]
        assert data["memberCount"] == 1

    def test_first_page_failure_is_error_not_empty(self, monkeypatch):
        """上游不可用不得伪装成「成功 + 空数据」（项目空/错分离原则）。"""
        monkeypatch.setattr(mc, "_fetch_page", _fake_clist([], fail_pages={1}))
        with pytest.raises(mc.MarketCloudUpstreamError):
            mc.overview("stock", force=True)

    def test_genuine_empty_is_success(self, monkeypatch):
        monkeypatch.setattr(mc, "_fetch_page", _fake_clist([], empty=True))
        monkeypatch.setattr(ext, "turnover_diff", lambda: None)
        data = mc.overview("stock", force=True)
        assert data["total"] == 0
        assert data["groups"] == []
        assert data["stale"] is False

    def test_partial_pages_marked_stale(self, monkeypatch):
        rows = [_row(f"6{i:05d}", f"N{i}") for i in range(250)]
        monkeypatch.setattr(mc, "_fetch_page", _fake_clist(rows, fail_pages={2, 3}))
        monkeypatch.setattr(ext, "turnover_diff", lambda: None)
        data = mc.overview("stock", force=True)
        assert data["stale"] is True
        assert "缺失 2 页" in data["sourceNote"]

    def test_old_snapshot_marked_stale(self, monkeypatch):
        """磁盘旧快照兜底时，按数据时间标注陈旧并说明原因。"""
        old = (utils.bj_now() - datetime.timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
        _stub_snapshot(monkeypatch, _items(_stock_rows()), as_of=old)
        monkeypatch.setattr(ext, "turnover_diff", lambda: None)
        data = mc.overview("stock")
        assert data["stale"] is True
        assert "未能刷新" in data["sourceNote"]
        assert data["asOf"] == old, "asOf 必须如实回显旧快照时间"

    def test_fresh_snapshot_not_stale(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        monkeypatch.setattr(ext, "turnover_diff", lambda: None)
        data = mc.overview("stock")
        assert data["stale"] is False
        assert data["sourceNote"] is None

    def test_area_metric_fallback(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items([_row("510300", "沪深300ETF")], "etf"), total=1)
        monkeypatch.setattr(ext, "turnover_diff", lambda: None)
        data = mc.overview("etf", area_metric="marketCapTotal")  # ETF 不支持总市值口径
        assert data["areaMetric"] == "scale"

    def test_unknown_filter_codes_ignored(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        data = mc.overview("stock", filters="不存在的一级,食品饮料")
        leaves = [it["code"] for g in data["groups"] for c in g["children"] for it in c["items"]]
        assert sorted(leaves) == ["000858", "600519"]


# =============================================================
# 八、筛选树
# =============================================================
class TestFiltersTree:
    """§7.2 节点结构与排序口径。"""

    def test_convertible_nodes_sorted_by_band(self, monkeypatch):
        monkeypatch.setattr(ext, "cb_rating_of", lambda code: {"113050": "AAA",
                                                               "123089": "AA+",
                                                               "110001": "AA"}.get(code, "未评级"))
        rows = [
            _row("113050", "浦发转债", price=105.0),
            _row("123089", "某转债", price=155.0),
            _row("110001", "另一转债", price=125.0),
        ]
        _stub_snapshot(monkeypatch, _items(rows, "convertible"), total=3)
        tree = mc.filters_tree("convertible")
        names = [node["name"] for node in tree["nodes"]]
        assert names == ["债性区（<110）", "偏股区（120–130）", "高价区（≥150）"]
        ranks = [mc._band_rank(name) for name in names]  # noqa: SLF001
        assert ranks == sorted(ranks)

    def test_convertible_children_sorted_by_rating(self, monkeypatch):
        ratings = {"113050": "AA", "113051": "AAA", "113052": "未评级", "113053": "A+"}
        monkeypatch.setattr(ext, "cb_rating_of", lambda code: ratings.get(code, "未评级"))
        rows = [_row(code, f"N{code}", price=105.0) for code in ratings]
        _stub_snapshot(monkeypatch, _items(rows, "convertible"), total=len(rows))
        tree = mc.filters_tree("convertible")
        children = tree["nodes"][0]["children"]
        assert [c["name"] for c in children] == ["AAA", "AA", "A+", "未评级"]

    def test_nodes_carry_counts_and_levels(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        tree = mc.filters_tree("stock")
        assert tree["market"] == "stock"
        top = tree["nodes"][0]
        assert top["level"] == 1 and top["count"] == 2      # 食品饮料两只
        assert all(c["level"] == 2 for c in top["children"])
        assert sum(node["count"] for node in tree["nodes"]) == 3


# =============================================================
# 九、单标的详情
# =============================================================
class TestItemDetail:
    """§7.3 PopoverDTO：同分组口径与排行。"""

    def test_peers_require_same_level1_and_level2(self, monkeypatch):
        rows = [
            _row("113050", "A转债", price=105.0),
            _row("113051", "B转债", price=106.0),
            _row("123089", "C转债", price=155.0),
        ]
        monkeypatch.setattr(ext, "cb_rating_of", lambda code: "AAA")
        monkeypatch.setattr(mc, "_kline_of", lambda market, code: None)
        _stub_snapshot(monkeypatch, _items(rows, "convertible"), total=3)
        data = mc.item_detail("convertible", "113050")
        assert data["groupPath"] == {"level1": "债性区（<110）", "level2": "AAA"}
        assert data["groupStat"]["count"] == 2, "同价格带不同代码才算同组，跨价格带不算"
        assert {row["code"] for row in data["ranking"]} == {"113050", "113051"}

    def test_hk_groups_by_level1_only(self, monkeypatch):
        rows = [_row("00700", "腾讯控股", industry="软件服务"),
                _row("09988", "阿里巴巴-W", industry="软件服务"),
                _row("00005", "汇丰控股", industry="银行")]
        monkeypatch.setattr(mc, "_kline_of", lambda market, code: None)
        _stub_snapshot(monkeypatch, _items(rows, "hk"), total=3)
        data = mc.item_detail("hk", "00700")
        assert data["groupPath"] == {"level1": "软件服务", "level2": "软件服务"}
        assert data["groupStat"]["count"] == 2

    def test_ranking_capped_and_sorted(self, monkeypatch):
        rows = [_row(f"6005{i:02d}", f"N{i}", pct=i * 0.1) for i in range(60)]
        monkeypatch.setattr(mc, "_kline_of", lambda market, code: None)
        _stub_snapshot(monkeypatch, _items(rows), total=60)
        data = mc.item_detail("stock", "600500")
        assert len(data["ranking"]) == mc._RANKING_LIMIT  # noqa: SLF001
        pcts = [row["changePct"] for row in data["ranking"]]
        assert pcts == sorted(pcts, reverse=True)

    def test_sort_by_name(self, monkeypatch):
        """同组内按名称排序（Unicode 码位序：丙 < 乙 < 甲）；不同组不得混入。"""
        rows = [_row("600519", "丙", industry="白酒"),
                _row("600520", "甲", industry="白酒"),
                _row("600521", "乙", industry="白酒"),
                _row("300750", "丁", industry="电池")]
        monkeypatch.setattr(mc, "_kline_of", lambda market, code: None)
        _stub_snapshot(monkeypatch, _items(rows), total=4)
        data = mc.item_detail("stock", "600519", sort_by="name")
        assert data["sortBy"] == "name"
        names = [row["name"] for row in data["ranking"]]
        assert names == ["丙", "乙", "甲"]
        assert "丁" not in names

    def test_unknown_code_returns_none(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        assert mc.item_detail("stock", "999999") is None

    def test_kline_none_adds_note(self, monkeypatch):
        monkeypatch.setattr(mc, "_kline_of", lambda market, code: None)
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        data = mc.item_detail("stock", "600519")
        assert data["kline"] is None
        assert "日 K 线暂不可用" in data["sourceNote"]

    def test_internal_fields_stripped(self, monkeypatch):
        monkeypatch.setattr(mc, "_kline_of", lambda market, code: None)
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        item = mc.item_detail("stock", "600519")["item"]
        assert not any(key.startswith("_") for key in item)


class TestKlineFromRows:
    """§6.8 结构拼装与均线对齐。"""

    def test_moving_average_alignment(self):
        rows = [{"date": f"2026-12-{i:02d}", "open": 1, "close": float(i),
                 "high": 1, "low": 1, "volume": 1} for i in range(1, 8)]
        kline = mc._kline_from_rows(rows)  # noqa: SLF001
        assert kline["ma"]["ma5"][:4] == [None, None, None, None]
        assert kline["ma"]["ma5"][4] == pytest.approx(3.0)   # 1..5 均值
        assert kline["ma"]["ma10"] == [None] * 7

    def test_empty_rows_is_none(self):
        assert mc._kline_from_rows([]) is None  # noqa: SLF001


# =============================================================
# 十、路由
# =============================================================
def _client():
    app = FastAPI()
    app.include_router(mc_router.router)
    return TestClient(app)


class TestRoutes:
    """端点注册、参数校验与统一外壳。"""

    def test_all_endpoints_registered(self):
        paths = {route.path for route in mc_router.router.routes}
        assert paths == {
            "/api/market-cloud/overview",
            "/api/market-cloud/filters",
            "/api/market-cloud/item",
            "/api/market-cloud/view-stats",
            "/api/market-cloud/trends",
        }

    def test_overview_invalid_market(self):
        body = _client().get("/api/market-cloud/overview", params={"market": "xx"}).json()
        assert body["error_code"] == "INVALID_PARAM"
        assert "market" in body["error"]

    @pytest.mark.parametrize("params", [
        {"market": "stock", "pctMin": 30},
        {"market": "stock", "pctMax": -25},
        {"market": "stock", "pctMin": 5, "pctMax": -5},
        {"market": "stock", "keyword": "长" * 21},
    ])
    def test_overview_param_validation(self, params):
        body = _client().get("/api/market-cloud/overview", params=params).json()
        assert body["error_code"] == "INVALID_PARAM"

    def test_overview_success_envelope(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        monkeypatch.setattr(ext, "turnover_diff", lambda: None)
        body = _client().get("/api/market-cloud/overview", params={"market": "stock"}).json()
        assert body["error"] is None and body["error_code"] is None
        assert body["data"]["market"] == "stock"
        assert body["data"]["source"] == "eastmoney_clist"
        assert body["data"]["summary"]["count"] == 3

    def test_overview_upstream_failure(self, monkeypatch):
        monkeypatch.setattr(mc, "_fetch_page", _fake_clist([], fail_pages={1}))
        body = _client().get("/api/market-cloud/overview",
                             params={"market": "stock", "refresh": "1"}).json()
        assert body["error_code"] == "UPSTREAM_ERROR"
        assert "行情源暂时不可用" in body["error"]
        assert "连接失败" in body["error"]
        assert "MarketCloudUpstreamError" not in body["error"], "提示不得暴露内部类名"

    def test_item_not_found(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        body = _client().get("/api/market-cloud/item",
                             params={"market": "stock", "code": "999999"}).json()
        assert body["error_code"] == "NOT_FOUND"

    def test_view_stats_rejects_other_markets(self):
        body = _client().get("/api/market-cloud/view-stats", params={"market": "etf"}).json()
        assert body["error_code"] == "INVALID_PARAM"
        assert "view-stats" in body["error"]

    def test_view_stats_success(self, monkeypatch):
        _stub_snapshot(monkeypatch, _items(_stock_rows()))
        monkeypatch.setattr(ext, "_warm_members", lambda view: None)
        body = _client().get("/api/market-cloud/view-stats",
                             params={"market": "stock", "period": "week",
                                     "codes": "600519"}).json()
        assert body["error"] is None
        assert body["data"]["period"] == "week"
        assert body["data"]["views"]["all"]["count"] == 3
        assert body["data"]["watchlist"]["count"] == 1
        assert body["data"]["pending"] == ["hs300", "a500"]

    def test_trends_requires_codes(self):
        """codes 为必填：缺失由 FastAPI 直接 422；传空串则由路由给出统一信封。"""
        missing = _client().get("/api/market-cloud/trends", params={"market": "stock"})
        assert missing.status_code == 422
        blank = _client().get("/api/market-cloud/trends",
                              params={"market": "stock", "codes": ""}).json()
        assert blank["error_code"] == "INVALID_PARAM"
        assert "codes" in blank["error"]

    def test_trends_success(self, monkeypatch):
        monkeypatch.setattr(ext, "_closes", lambda code, market: [1.0, 2.0, 3.0])
        body = _client().get("/api/market-cloud/trends",
                             params={"market": "stock", "codes": "600519,000858"}).json()
        assert body["error"] is None
        assert body["data"]["bars"] == ext.MINI_TREND_BARS
        assert body["data"]["ok"] == 2 and body["data"]["total"] == 2
        assert body["data"]["items"]["600519"] == [1.0, 2.0, 3.0]

    def test_trends_partial_failure_keeps_shape(self, monkeypatch):
        monkeypatch.setattr(ext, "_closes",
                            lambda code, market: None if code == "000858" else [1.0])
        body = _client().get("/api/market-cloud/trends",
                             params={"market": "stock", "codes": "600519,000858"}).json()
        items = body["data"]["items"]
        assert items["000858"] is None, "取数失败的代码返回 null，界面对应显示 --"
        assert body["data"]["ok"] == 1


# =============================================================
# 十一、前端承载文件的本批契约
# =============================================================
class TestFrontendAssets:
    """静态契约守卫：加载顺序、版本三处一致、演示生成器不得回归。"""

    def _read(self, name):
        return (CLOUD / name).read_text(encoding="utf-8")

    def test_script_order_contract(self):
        html = self._read("index.html")
        order = ["vendor/echarts.min.js", "js/base.js", "js/app.js", "js/platform.js",
                 "js/i18n.js", "js/views.js", "js/canvasview.js", "js/charts.js",
                 "js/widgets.js", "js/data.js", "js/api.js", "js/main.js"]
        positions = []
        for item in order:
            assert item in html, f"index.html 未加载 {item}"
            positions.append(html.index(item))
        assert positions == sorted(positions), "脚本必须按依赖顺序同步加载"
        tags = re.findall(r"<script[^>]*>", html)
        assert not any(("async" in tag or "defer" in tag) for tag in tags), \
            "云图脚本不得异步化（破坏全局依赖顺序）"

    def test_base_js_has_no_demo_generator(self):
        """合成行情生成器属演示残留，已清理；回归即红。"""
        base = self._read("js/base.js")
        for symbol in ("buildData", "mulberry32", "NAMES", "SUBS", "RND"):
            assert symbol not in base, f"base.js 不得再含演示生成器符号 {symbol}"
        assert "DEMO_DATA={stock:[],etf:[],convertible:[],hk:[]}" in base.replace(" ", ""), \
            "标的容器必须初始为空，由 data.js 用真实快照填充"
        assert "demoData.js" not in self._read("index.html"), "旧演示文件不得再被加载"

    def test_data_layer_clears_demo_container_at_startup(self):
        data_js = self._read("js/data.js")
        assert "DEMO_DATA[m].length = 0" in data_js, "启动必须清空容器，避免首帧展示演示数据"
        assert "replaceMarket(market, [])" in data_js, "失败态必须清空并进入错误态"

    def test_version_consistency(self):
        """云图内版本号三处一致（页面标题 / 事件上报 / 关于页）。"""
        title = re.search(r"<title>.*?v(\d+\.\d+)", self._read("index.html"))
        events = re.search(r"version:\s*'(\d+\.\d+)'", self._read("js/api.js"))
        about = re.search(r"MC_VERSION='(\d+\.\d+)'", self._read("js/widgets.js"))
        assert title and events and about, "三处版本号都必须可解析"
        assert title.group(1) == events.group(1) == about.group(1), \
            f"版本号不一致：{title.group(1)} / {events.group(1)} / {about.group(1)}"

    def test_new_endpoints_consumed_by_frontend(self):
        data_js = self._read("js/data.js")
        assert "/api/market-cloud/view-stats" in data_js
        assert "/api/market-cloud/trends" in data_js
        assert "defaultHiddenGroups" in data_js, "后端默认隐藏分组必须被前端消费"
