"""dapanyuntu.com 分市场取证（只读，对照用）。

在 probe_dapanyuntu.py 基础上扩展：逐个切换市场截图、抓左栏文本、筛选浮层文本、
悬浮卡文本与字号、下钻态、设置各页签、分享弹层。产物写入 ``_tmp_api/dpy2_*``。
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ui_clickthrough import CDP, eval_js, launch_chrome, page_ws  # noqa: E402

URL = "https://www.dapanyuntu.com/"
OUT = Path("_tmp_api")

LEAF_TEXTS = (
    "JSON.stringify(Array.from(document.querySelectorAll('body *')).filter(function(e){"
    "var r=e.getBoundingClientRect();return r.width>0&&r.height>0&&e.children.length===0"
    "&&(e.innerText||'').trim().length>0;}).map(function(e){return (e.innerText||'').trim().slice(0,60);})"
    ")"
)


def shot(cdp: CDP, name: str) -> None:
    data = cdp.call("Page.captureScreenshot", {"format": "png"}).get("result", {}).get("data")
    if data:
        OUT.mkdir(exist_ok=True)
        (OUT / name).write_bytes(base64.b64decode(data))
        print("saved", name)


def click_text(cdp: CDP, text: str, tag: str = "button,a") -> bool:
    js = (
        "(function(){var el=Array.from(document.querySelectorAll(" + json.dumps(tag) + "))"
        ".find(function(e){return (e.innerText||'').trim()===" + json.dumps(text) + ";});"
        "if(!el)return false;el.click();return true;})()"
    )
    return bool(eval_js(cdp, js))


def texts(cdp: CDP) -> set:
    raw = eval_js(cdp, LEAF_TEXTS)
    try:
        return set(json.loads(raw))
    except Exception:  # noqa: BLE001
        return set(raw or [])


def left_column(cdp: CDP) -> str:
    js = (
        "JSON.stringify(Array.from(document.querySelectorAll('nav,aside,[class*=sidebar]')).map(function(e){"
        "var r=e.getBoundingClientRect();return {w:Math.round(r.width),h:Math.round(r.height),"
        "t:(e.innerText||'').replace(/\\n+/g,' | ').slice(0,700)};}))"
    )
    return str(eval_js(cdp, js))


def new_after(before: set, after: set) -> list:
    return [t for t in after if t not in before]


def hover_probe(cdp: CDP, x: int, y: int) -> list:
    before = texts(cdp)
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none"})
    time.sleep(1.6)
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x + 2, "y": y + 2, "button": "none"})
    time.sleep(1.2)
    return new_after(before, texts(cdp))


def hover_fonts(cdp: CDP) -> str:
    js = (
        "JSON.stringify((function(){var all=Array.from(document.querySelectorAll('body *'));"
        "var best=null,bestA=0;all.forEach(function(e){var r=e.getBoundingClientRect();"
        "var a=r.width*r.height;if(a>bestA&&a<220000&&r.width<420&&r.width>180&&r.height>240"
        "&&(e.innerText||'').length>40){best=e;bestA=a;}});"
        "if(!best)return null;var r=best.getBoundingClientRect();var cs=getComputedStyle(best);"
        "return {w:Math.round(r.width),h:Math.round(r.height),bg:cs.backgroundColor,radius:cs.borderRadius,"
        "font:cs.fontSize,text:(best.innerText||'').replace(/\\n+/g,' | ').slice(0,900)};})())"
    )
    return str(eval_js(cdp, js))


def main() -> int:
    port = 9347
    profile = os.path.join(os.environ.get("TEMP", "."), f"dpy2_{int(time.time())}")
    proc = launch_chrome(port, profile, 1600, 1000)
    cdp = None
    try:
        for _ in range(60):
            try:
                cdp = CDP(page_ws(port))
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.4)
        if cdp is None:
            print("无法连接调试端口")
            return 2
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 1600, "height": 1000, "deviceScaleFactor": 1, "mobile": False,
        })
        cdp.call("Page.navigate", {"url": URL})
        time.sleep(12)

        report = {}
        for key, label in (("stock", "股票"), ("etf", "ETF"), ("convertible", "可转债"), ("hk", "港股")):
            if key != "stock":
                print("click market", label, click_text(cdp, label))
                time.sleep(7)
            shot(cdp, f"dpy2_{key}.png")
            col = left_column(cdp)
            report[f"{key}.left"] = col
            print(f"--- {key} left:", col[:900])

            # 筛选浮层
            if click_text(cdp, "筛选") or eval_js(cdp, "(function(){var b=document.querySelector('[data-heatmap-filter-trigger]');if(b){b.click();return true;}return false;})()"):
                time.sleep(1.5)
                shot(cdp, f"dpy2_filter_{key}.png")
                js = ("JSON.stringify(Array.from(document.querySelectorAll('[role=dialog],[data-state=open]')).map("
                      "function(e){return {w:Math.round(e.getBoundingClientRect().width),"
                      "h:Math.round(e.getBoundingClientRect().height),t:(e.innerText||'').replace(/\\n+/g,' | ').slice(0,900)};}))")
                report[f"{key}.filter"] = str(eval_js(cdp, js))
                print(f"--- {key} filter:", report[f"{key}.filter"][:1200])
                cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
                cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
                time.sleep(1.0)

            # 悬浮卡
            got = hover_probe(cdp, 520, 620)
            shot(cdp, f"dpy2_hover_{key}.png")
            report[f"{key}.hover"] = got
            print(f"--- {key} hover new texts:", " | ".join(got)[:900])
            print(f"--- {key} hover box:", hover_fonts(cdp))

        # 下钻：单击一个一级标题
        cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": 520, "y": 620, "button": "left", "clickCount": 1})
        cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": 520, "y": 620, "button": "left", "clickCount": 1})
        time.sleep(1.5)
        shot(cdp, "dpy2_hk_click.png")

        # 设置中心
        if click_text(cdp, "设置"):
            time.sleep(1.2)
            shot(cdp, "dpy2_settings.png")
            for tab in ("外观", "自选", "快捷键", "帮助", "更新日志", "关于我们"):
                if click_text(cdp, tab):
                    time.sleep(0.8)
                    js = ("JSON.stringify(Array.from(document.querySelectorAll('[role=dialog]')).map(function(e){"
                          "return (e.innerText||'').replace(/\\n+/g,' | ').slice(0,1500);}))")
                    report[f"settings.{tab}"] = str(eval_js(cdp, js))
                    print(f"--- settings {tab}:", report[f"settings.{tab}"][:1500])
                    if tab == "自选":
                        shot(cdp, "dpy2_settings_watchlist.png")
            cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
            cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
            time.sleep(0.8)

        # 分享
        if click_text(cdp, "分享"):
            time.sleep(1.2)
            shot(cdp, "dpy2_share.png")
            js = ("JSON.stringify(Array.from(document.querySelectorAll('[role=dialog]')).map(function(e){"
                  "return (e.innerText||'').replace(/\\n+/g,' | ').slice(0,800);}))")
            report["share"] = str(eval_js(cdp, js))
            print("--- share:", report["share"][:800])

        OUT.mkdir(exist_ok=True)
        (OUT / "dpy2_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print("saved _tmp_api/dpy2_report.json")
        return 0
    finally:
        if cdp is not None:
            try:
                cdp.ws.close()
            except Exception:  # noqa: BLE001
                pass
        proc.terminate()


if __name__ == "__main__":
    sys.exit(main())
