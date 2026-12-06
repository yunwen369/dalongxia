"""大盘云图「真实后端降级」回归（真实 HTTP 链路，不依赖行情源是否可达）。

为什么要这一套
--------------
另外两套 CDP 回归（``verify_mc_v3.py`` / ``verify_market_cloud.py``）验的是
**上游正常**时的数据与交互；``verify_mc_ui_states.py`` 验的是**打桩**下的四态。
两者之间留了一个空档：**真实后端返回错误信封时，页面到底长什么样**。

这个空档只在行情源不可达时才暴露，正是它的价值——本机 push2 域常年被间歇封锁，
封锁期跑这套脚本，能拿到「真实 500/UPSTREAM_ERROR → 前端错误态」的完整证据链：

- 后端五个端点是否都吐 ``UPSTREAM_ERROR`` 且文案是中文、不泄露内部类名；
- 前端是否进入 ``error`` 态、覆盖层是否说明「不展示演示数据」；
- 左栏是否老实显示「行情未连接 / 暂无 --」，而不是拿旧值或假值糊弄；
- 「重试」按钮点了是否还能回到错误态而不是白屏。

判据口径
--------
本脚本只在**行情源确实不可用**时有意义。若后端返回正常数据，脚本会以
``SKIP`` 退出（码 3）并说明「本次无需降级验证」，不当成失败。

运行::

    ./.venv/Scripts/python.exe -u tools/verify_mc_live_degrade.py --base http://127.0.0.1:6971
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ui_clickthrough import CDP, eval_js, launch_chrome, page_ws  # noqa: E402

RESULTS: list = []

EXPECT_SCRIPTS = [
    "vendor/echarts.min.js", "js/base.js", "js/app.js", "js/platform.js",
    "js/i18n.js", "js/views.js", "js/canvasview.js", "js/charts.js",
    "js/widgets.js", "js/data.js", "js/api.js", "js/main.js",
]

APIS = [
    "/api/market-cloud/overview?market=stock",
    "/api/market-cloud/filters?market=stock",
    "/api/market-cloud/view-stats?period=day",
    "/api/market-cloud/trends?codes=600519",
]


def check(name: str, ok: bool, detail: str = "") -> None:
    """记录一条断言。"""
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ("  | " + detail if detail else ""), flush=True)


def wait_until(cdp: CDP, expr: str, timeout: float = 30.0, interval: float = 0.35) -> bool:
    """轮询等待 JS 表达式为真。"""
    end = time.time() + timeout
    while time.time() < end:
        if eval_js(cdp, expr):
            return True
        time.sleep(interval)
    return False


def _get(path: str, base: str, timeout: float = 30.0) -> dict:
    """直连本地服务取 JSON（禁用代理，避免 HTTP_PROXY 拦 localhost）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(base + path, timeout=timeout) as resp:  # noqa: S310 - 固定本地地址
        return json.loads(resp.read().decode("utf-8", "replace"))


def _js(cdp: CDP, expr: str):
    """求值并尽量还原成 Python 对象（eval_js 对 dict 的返回不可靠，统一走 JSON 串）。"""
    raw = eval_js(cdp, "(function(){try{return JSON.stringify(%s);}catch(e){return JSON.stringify(null);}})()" % expr)
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001 - 非 JSON 就直接回原文
            return raw
    return raw


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:6971")
    ap.add_argument("--port", type=int, default=9479)
    ap.add_argument("--keep", action="store_true", help="跑完不关闭浏览器（调试用）")
    args = ap.parse_args()

    # ---------- L-01 后端五个端点：错误码与文案（先探后端，决定这套是否有意义） ----------
    # 并行探测：降级期每个端点都要等上游超时（约 15~20s），串行会轻易冲破
    # 本机「90~120 秒无输出即被打断」的限制，因此四个请求同时发。
    probe = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {}
        for path in APIS:
            key = path.split("?")[0].rsplit("/", 1)[-1]
            futures[pool.submit(_get, path, args.base)] = key
        for fut, key in futures.items():
            try:
                probe[key] = fut.result()
            except Exception as exc:  # noqa: BLE001 - 连通失败本身也是一条结论
                probe[key] = {"data": None, "error": f"HTTP 调用失败 {type(exc).__name__}",
                              "error_code": "UNREACHABLE"}
    codes = {k: (v or {}).get("error_code") for k, v in probe.items()}

    def _no_fabrication(key: str) -> bool:
        """该端点是否「没有伪造数据」：要么整体报错，要么成功但逐只都是 null。

        ``trends`` 是**逐只**接口：50 只里可能只有一部分取不到，故设计为成功信封 +
        每只 ``null`` + ``ok/total`` 计数，前端据此显示 ``.sp.none`` 占位。
        这里只要求它「不拿假值充数」，不要求它整体报错。
        """
        body = probe.get(key) or {}
        if body.get("error_code") in ("UPSTREAM_ERROR", "NOT_FOUND"):
            return True
        data = body.get("data") or {}
        items = data.get("items")
        if isinstance(items, dict):
            return all(v is None for v in items.values()) and int(data.get("ok") or 0) == 0
        return False

    print("后端探测：" + json.dumps(codes, ensure_ascii=False), flush=True)
    upstream_down = sum(1 for c in codes.values() if c == "UPSTREAM_ERROR")
    if upstream_down == 0:
        print("SKIP 本次后端未处于降级状态（无 UPSTREAM_ERROR），无需验证真实降级链路。", flush=True)
        return 3
    check("L-01 四个端点均无「假数据」：整体报错或逐只 null",
          all(_no_fabrication(k) for k in probe),
          json.dumps(codes, ensure_ascii=False))
    texts = " ".join(str((v or {}).get("error") or "") for v in probe.values())
    check("L-02 错误文案为中文用户话术，不泄露内部类名",
          ("暂时不可用" in texts) and ("连接失败" in texts)
          and ("MarketCloudUpstreamError" not in texts) and ("Exception" not in texts),
          texts[:120])

    profile = os.path.join(os.environ.get("TEMP", "."), f"mc_deg_{int(time.time())}")
    proc = launch_chrome(args.port, profile, 1500, 900)
    cdp = None
    try:
        for _ in range(40):
            try:
                cdp = CDP(page_ws(args.port))
                break
            except Exception:  # noqa: BLE001 - 启动期轮询
                time.sleep(0.3)
        if cdp is None:
            print("FAIL 无法连接调试端口")
            return 2

        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Network.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 1500, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": (
            "window.__uiErrors=[];"
            "window.addEventListener('error',function(e){window.__uiErrors.push(String(e.message||e))});"
            "window.addEventListener('unhandledrejection',function(e){window.__uiErrors.push('promise:'+String(e.reason))});"
        )})
        cdp.call("Page.navigate", {"url": args.base + "/market-cloud/index.html"})

        # ---------- L-03 脚本加载顺序（契约：base.js 在 app.js 前，无 demoData） ----------
        got = wait_until(cdp, "document.scripts.length>=12", 20)
        srcs = _js(cdp, "Array.prototype.map.call(document.scripts,function(s){return s.getAttribute('src')||''})") if got else []
        srcs = [s for s in (srcs or []) if s]
        check("L-03 脚本加载顺序与契约一致（无 demoData.js）",
              srcs == EXPECT_SCRIPTS,
              " > ".join(s.rsplit("/", 1)[-1] for s in srcs))

        # ---------- L-04 真实后端返回错误 → 前端进入 error 态 ----------
        entered = wait_until(cdp, "(typeof STATE!=='undefined')&&STATE.dataState==='error'", 45)
        check("L-04 前端进入 error 态（非 default/empty）", entered,
              str(_js(cdp, "(typeof STATE!=='undefined')&&STATE.dataState")))

        # ---------- L-05 覆盖层可见且文案正确 ----------
        ov = _js(cdp, """(function(){
          var el=document.getElementById('B-state');
          return el?{cls:el.className,txt:(el.textContent||''),retry:!!document.getElementById('S-error-retry')}:null;
        })()""") or {}
        cls = ov.get("cls") or ""
        check("L-05 错误覆盖层已显示（.mc-state.on）", "on" in cls.split(), cls)
        check("L-06 覆盖层文案含「行情获取失败」且有重试按钮",
              ("行情获取失败" in (ov.get("txt") or "")) and bool(ov.get("retry")),
              (ov.get("txt") or "")[:80])
        check("L-07 覆盖层明示「不展示演示数据」",
              "不展示演示数据" in (ov.get("txt") or ""),
              (ov.get("txt") or "")[:80])

        # ---------- L-08 左栏老实标「行情未连接」，不给假值 ----------
        note = _js(cdp, "(document.getElementById('A-source-note')||{}).textContent||''") or ""
        check("L-08 左栏数据来源位显示「行情未连接，等待重试」", "行情未连接" in note, note[:80])

        stat = _js(cdp, "(document.getElementById('A-stat')||{}).textContent||''") or ""
        check("L-09 「较昨日同期」显示「暂无 --」，无伪造数值",
              ("暂无 --" in stat) and ("较昨日同期" in stat), stat[:80])

        # ---------- L-10 左栏视图行不出现无来源的涨跌幅 ----------
        filled = _js(cdp, """Array.prototype.filter.call(
          document.querySelectorAll('#A-views .mc-view em.num'),
          function(e){return (e.textContent||'').indexOf('%')>=0}).length""") or 0
        rows = _js(cdp, "document.querySelectorAll('#A-views .mc-view').length") or 0
        check("L-10 左栏视图行无伪造均值（有行、无百分比）",
              rows >= 6 and filled == 0, f"行 {rows}｜带百分比 {filled}")

        # ---------- L-11 画布区不残留骨架/加载文案 ----------
        body = _js(cdp, "(document.getElementById('B-state')||{}).textContent||''") or ""
        check("L-11 无残留「正在拉取全市场行情」骨架文案", "正在拉取" not in body, body[:40])

        # ---------- L-12 点「重试」后仍回到错误态（不白屏、不崩） ----------
        eval_js(cdp, "document.getElementById('S-error-retry').click();")
        # 重试会真的再打一次上游（降级期约 15~20s），等 30s 足够；再长会顶到本机
        # 「90~120 秒无输出即被打断」的硬限制。
        again = wait_until(cdp, "(typeof STATE!=='undefined')&&STATE.dataState==='error'", 30)
        check("L-12 点「重试」后仍返回错误态且页面未白屏",
              bool(again) and bool(_js(cdp, "!!document.getElementById('B-inner')")), "")

        # ---------- L-13 全程无未捕获异常 ----------
        errs = _js(cdp, "window.__uiErrors||[]") or []
        check("L-13 全程 0 未捕获异常", errs == [], json.dumps(errs, ensure_ascii=False)[:160])
    finally:
        if not args.keep:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001 - 收尾
                pass

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n合计 {passed}/{len(RESULTS)} PASS", flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
