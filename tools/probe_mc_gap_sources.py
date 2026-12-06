"""大盘云图缺口批次：数据源探测脚本（只读取证，不改业务文件）。

逐项验证对标站点已有、本项目缺失的数据能否从上游真实取得：
  1. 可转债信用评级（东财 datacenter RPT_BOND_CB_LIST.RATING）
  2. 港股子行业（东财 clist 扩展字段 / F10 接口）
  3. ETF 债券型板块编码（东财 b:MK00NN 逐个探测 511010 国债ETF 归属）
  4. 沪深两市「较昨日同期」成交额（push2his trends2，ndays=2）
  5. 非上市市场日 K（push2his kline，按 secid 前缀区分市场）

用法::

    ./.venv/Scripts/python.exe tools/probe_mc_gap_sources.py

产物：``_tmp_api/gap_probe.json``。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app import config  # noqa: E402
from backend.app.core import netfix  # noqa: E402

OUT = ROOT / "_tmp_api" / "gap_probe.json"
HEADERS = {"Referer": "https://quote.eastmoney.com/", "User-Agent": "Mozilla/5.0"}
RESULT: Dict[str, Any] = {}


def _get(url: str, params: Dict[str, Any]) -> Dict[str, Any]:
    started = time.time()
    try:
        resp = netfix.http_request(
            "GET", url, params=params, headers=HEADERS,
            timeout=config.DATASOURCE_TIMEOUT,
        )
        elapsed = round(time.time() - started, 2)
        if resp.status_code != 200:
            return {"ok": False, "status": resp.status_code, "elapsed": elapsed}
        try:
            return {"ok": True, "json": resp.json(), "elapsed": elapsed}
        except ValueError:
            return {"ok": False, "status": 200, "elapsed": elapsed,
                    "text": resp.text[:200]}
    except Exception as exc:  # noqa: BLE001 - 探测脚本需记录任何失败形态
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "elapsed": round(time.time() - started, 2)}


# ---------------------------------------------------------------- 1. 可转债评级
def probe_cb_rating() -> None:
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    ratings: Dict[str, str] = {}
    listed = 0
    page = 1
    while page <= 5:
        res = _get(url, {
            "sortColumns": "PUBLIC_START_DATE", "sortTypes": -1,
            "pageSize": 500, "pageNumber": page, "reportName": "RPT_BOND_CB_LIST",
            "columns": "ALL",
        })
        if not res.get("ok"):
            RESULT["cb_rating"] = {"ok": False, "page": page, "why": res}
            return
        data = (res["json"].get("result") or {}).get("data") or []
        pages = (res["json"].get("result") or {}).get("pages") or 1
        for row in data:
            code = str(row.get("SECURITY_CODE") or "").strip()
            rating = str(row.get("RATING") or "").strip()
            if not code:
                continue
            if row.get("DELIST_DATE"):
                continue
            listed += 1
            if rating and rating not in ("-", "None"):
                ratings[code] = rating
        if page >= pages:
            break
        page += 1
    from collections import Counter

    RESULT["cb_rating"] = {
        "ok": bool(ratings),
        "pages": pages,
        "listed_rows": listed,
        "rated": len(ratings),
        "distribution": dict(Counter(ratings.values())),
        "sample": dict(list(ratings.items())[:6]),
        "elapsed": res.get("elapsed"),
    }


# ---------------------------------------------------------------- 2. 港股子行业
def probe_hk_subindustry() -> None:
    out: Dict[str, Any] = {}
    # 2a. clist 扩展字段：看港股记录里除 f100 之外是否还有行业层级字段
    res = _get("https://push2.eastmoney.com/api/qt/clist/get", {
        "pn": 1, "pz": 3, "po": 1, "np": 1, "fltt": 2, "invt": 2,
        "fid": "f3", "fs": "m:128+t:3,m:128+t:4",
        "fields": "f12,f14,f100,f102,f103,f104,f105,f106,f107",
    })
    if res.get("ok"):
        rows = (res["json"].get("data") or {}).get("diff") or []
        out["clist_fields"] = rows[:3]
        out["clist_elapsed"] = res.get("elapsed")
    else:
        out["clist_fields"] = res
    # 2b. F10 核心题材接口（PC_HKF10 CoreConception）
    res = _get("https://emweb.securities.eastmoney.com/PC_HKF10/CoreConception/PageAjax",
               {"code": "00700"})
    if res.get("ok"):
        payload = res["json"]
        out["f10_keys"] = list(payload.keys())[:10] if isinstance(payload, dict) else str(type(payload))
        out["f10_sample"] = {k: (v[:2] if isinstance(v, list) else v)
                             for k, v in list(payload.items())[:4]} if isinstance(payload, dict) else payload
    else:
        out["f10"] = res
    # 2c. 东财 datacenter 港股公司资料库（若存在则含行业分级）
    for name in ("RPT_HKF10_INFO_HKMAININDUSTRY", "RPT_HKF10_FN_MAININD"):
        res = _get("https://datacenter-web.eastmoney.com/api/data/v1/get", {
            "pageSize": 2, "pageNumber": 1, "reportName": name, "columns": "ALL",
        })
        out[f"dc:{name}"] = (
            {"ok": True,
             "fields": sorted(((res["json"].get("result") or {}).get("data") or [{}])[0].keys())[:20],
             "rows": len((res["json"].get("result") or {}).get("data") or [])}
            if res.get("ok") else res
        )
    RESULT["hk_subindustry"] = out


# ---------------------------------------------------------------- 3. ETF 债券板块
def probe_etf_bond_board() -> None:
    out: Dict[str, Any] = {"boards": {}}
    for idx in range(21, 41):
        code = f"MK{idx:04d}"
        res = _get("https://push2.eastmoney.com/api/qt/clist/get", {
            "pn": 1, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2,
            "fid": "f3", "fs": f"b:{code}", "fields": "f12,f14",
        })
        if not res.get("ok"):
            out["boards"][code] = "ERR"
            continue
        data = res["json"].get("data") or {}
        rows = data.get("diff") or []
        codes = {str(r.get("f12")) for r in rows}
        out["boards"][code] = {
            "total": data.get("total"),
            "has_511010": "511010" in codes,
            "has_511880": "511880" in codes,
            "has_159001": "159001" in codes,
            "sample": [str(r.get("f14")) for r in rows[:4]],
        }
        time.sleep(0.15)
    RESULT["etf_bond_board"] = out


# ---------------------------------------------------------------- 4. 较昨日同期
def probe_turnover_diff() -> None:
    out: Dict[str, Any] = {}
    for secid in ("1.000001", "0.399001"):
        res = _get("https://push2his.eastmoney.com/api/qt/stock/trends2/get", {
            "secid": secid, "ndays": 2, "iscr": 0, "fields1": "f1,f2,f3,f4,f5,f6,f7,f8",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        })
        if not res.get("ok"):
            out[secid] = res
            continue
        data = res["json"].get("data") or {}
        trends = data.get("trends") or []
        by_day: Dict[str, List[str]] = {}
        for line in trends:
            day = str(line).split(",")[0][:10]
            by_day.setdefault(day, []).append(str(line))
        days = sorted(by_day)
        summary = {}
        for day in days:
            rows = by_day[day]
            last = rows[-1].split(",")
            summary[day] = {
                "rows": len(rows,
                            ),
                "first": rows[0][:40],
                "last_time": last[0],
                "f57_cum_amount": last[7] if len(last) > 7 else None,
            }
        out[secid] = {"ok": True, "days": summary, "elapsed": res.get("elapsed"),
                      "preClose": data.get("preClose")}
    RESULT["turnover_diff"] = out


# ---------------------------------------------------------------- 5. 非上市市场日 K
def probe_kline_secid() -> None:
    out: Dict[str, Any] = {}
    for label, secid in (
        ("etf_sh", "1.510300"), ("etf_sz", "0.159915"),
        ("cb_sh", "1.113050"), ("cb_sz", "0.123089"),
        ("hk", "116.00700"), ("bj", "0.920108"),
    ):
        res = _get("https://push2his.eastmoney.com/api/qt/stock/kline/get", {
            "secid": secid, "klt": 101, "fqt": 1, "lmt": 20,
            "fields1": "f1,f2,f3", "fields2": "f51,f52,f53,f54,f55,f56,f57",
        })
        if not res.get("ok"):
            out[label] = res
            continue
        data = res["json"].get("data") or {}
        klines = data.get("klines") or []
        out[label] = {
            "ok": True, "name": data.get("name"), "code": data.get("code"),
            "market": data.get("market"), "bars": len(klines),
            "first": klines[0] if klines else None,
            "last": klines[-1] if klines else None,
            "elapsed": res.get("elapsed"),
        }
        time.sleep(0.15)
    RESULT["kline_secid"] = out


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    for name, func in (
        ("cb_rating", probe_cb_rating),
        ("hk_subindustry", probe_hk_subindustry),
        ("etf_bond_board", probe_etf_bond_board),
        ("turnover_diff", probe_turnover_diff),
        ("kline_secid", probe_kline_secid),
    ):
        started = time.time()
        try:
            func()
        except Exception as exc:  # noqa: BLE001 - 单项失败不阻断其余探测
            RESULT[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        RESULT[name]["_elapsed"] = round(time.time() - started, 2)
        print(f"[{name}] {json.dumps(RESULT[name], ensure_ascii=False)[:900]}")
    OUT.write_text(json.dumps(RESULT, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
