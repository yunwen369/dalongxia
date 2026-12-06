"""大盘云图「UI 状态与交互」回归（浏览器内 fetch 打桩，不依赖行情源）。

为什么要单独一套
----------------
``verify_market_cloud.py`` / ``verify_mc_v3.py`` 跑的是**真实行情**，只能验证
「上游正常」这一条路径；而本轮补齐的功能里有一半只在特定状态下才可见：

- 上游失败 → 错误态（且必须明说「不展示演示数据」）
- 上游成功但为空 → 空态（与错误态严格区分）
- 回吐磁盘旧快照 → 延迟徽章 + 数据时间说明
- 悬浮卡排行 / 迷你走势 / 检视器固定 / 快捷键重绑 / 截图导出 / URL 同步

这些状态无法用真实行情稳定复现，故本脚本在**页面脚本执行前**注入 fetch 桩，
用固定夹具驱动真实前端代码（不是另写一套前端），断言交互与状态机。
夹具只关心结构真实（市场/分组/字段齐备），数值不用于结论。

运行::

    ./.venv/Scripts/python.exe -u tools/verify_mc_ui_states.py --base http://127.0.0.1:6971
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ui_clickthrough import CDP, click_at, eval_js, launch_chrome, page_ws  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """记录一条断言。"""
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ("  | " + detail if detail else ""), flush=True)


def wait_until(cdp: CDP, expr: str, timeout: float = 20.0, interval: float = 0.35) -> bool:
    """轮询等待 JS 表达式为真。"""
    end = time.time() + timeout
    while time.time() < end:
        if eval_js(cdp, expr):
            return True
        time.sleep(interval)
    return False


# =============================================================
# 夹具（结构对齐 §6.1 ItemDTO / §6.2 GroupNode / §6.8 kline）
# =============================================================
def _item(code: str, name: str, price: float, pct: float, cap: float, turnover: float) -> dict:
    """构造一只标的（字段与后端 overview 下发一致）。"""
    return {
        "code": code, "name": name, "price": price, "changePct": pct,
        "changeAmt": round(price * pct / 100, 2), "amplitude": round(abs(pct) + 1.1, 2),
        "marketCapFloat": round(cap * 0.8, 2), "marketCapTotal": cap,
        "turnover": turnover, "scale": cap, "status": "trading",
        "extra": {
            "industry": name[:2], "subIndustry": name[:2], "estimated": False,
            "turnoverRate": 1.2, "changePctDay": pct,
            "changePctWeek": round(pct * 3, 2), "changePctMonth": round(pct * 4, 2),
            "changePctYear": round(pct * 8, 2),
        },
    }


def _group(level1: str, children: list[tuple[str, list[dict]]]) -> dict:
    """构造一级分组节点（涨跌家数与均值按二级明细汇总）。"""
    items = [it for _, rows in children for it in rows]
    up = sum(1 for it in items if it["changePct"] > 0.05)
    down = sum(1 for it in items if it["changePct"] < -0.05)
    return {
        "level1": level1, "level1Code": f"stock:{level1}", "count": len(items),
        "up": up, "flat": len(items) - up - down, "down": down,
        "avgPct": round(sum(it["changePct"] for it in items) / len(items), 2),
        "totalScale": round(sum(it["marketCapTotal"] for it in items), 2),
        "children": [{"level2": l2, "items": rows} for l2, rows in children],
    }


def _summary(groups: list[dict], diff: float | None = 120.5) -> dict:
    """概览统计盒（含「较昨日同期」）。"""
    items = [it for g in groups for c in g["children"] for it in c["items"]]
    up = sum(1 for it in items if it["changePct"] > 0.05)
    down = sum(1 for it in items if it["changePct"] < -0.05)
    return {
        "up": up, "flat": len(items) - up - down, "down": down,
        "avgPct": round(sum(it["changePct"] for it in items) / len(items), 2),
        "turnover": round(sum(it["turnover"] for it in items), 2), "turnoverUnit": "亿元",
        "turnoverDiff": diff, "turnoverDiffUnit": "亿元",
        "turnoverDiffLabel": ("放量" if (diff or 0) > 0 else "缩量") if diff is not None else None,
        "turnoverDiffAsOf": "2026-12-06 15:00:00" if diff is not None else None,
        "count": len(items),
    }


def _fixtures() -> dict:
    """四个市场的概览载荷（A 股 2 个一级 / 4 个二级 / 22 只，足够驱动悬浮卡与排行）。"""
    bank = [
        _item("601398", "工商银行", 6.20, 1.15, 22100.0, 58.2),
        _item("601939", "建设银行", 8.10, 0.86, 19500.0, 41.7),
        _item("600036", "招商银行", 38.50, -0.42, 9700.0, 33.1),
        _item("601166", "兴业银行", 18.20, 0.55, 3800.0, 21.5),
        _item("000001", "平安银行", 11.30, -1.24, 2200.0, 18.9),
        _item("601288", "农业银行", 4.70, 1.73, 16400.0, 47.3),
    ]
    elec = [
        _item("002415", "海康威视", 31.60, 2.04, 2900.0, 26.4),
        _item("603501", "韦尔股份", 108.50, -1.86, 1300.0, 19.2),
        _item("688981", "中芯国际", 92.40, 3.12, 7300.0, 55.6),
        _item("002371", "北方华创", 402.30, 1.48, 2100.0, 24.8),
    ]
    chip = [
        _item("002475", "立讯精密", 41.20, 0.73, 2900.0, 22.1),
        _item("000725", "京东方A", 4.35, -0.68, 1650.0, 15.4),
        _item("300433", "蓝思科技", 22.10, 2.31, 1100.0, 12.6),
        _item("002241", "歌尔股份", 24.80, 1.02, 850.0, 11.3),
    ]
    food = [
        _item("600519", "贵州茅台", 1580.00, 0.94, 19800.0, 62.7),
        _item("000858", "五粮液", 142.60, -0.35, 5500.0, 28.4),
        _item("603288", "海天味业", 44.10, 1.36, 2450.0, 9.8),
    ]
    liquor = [
        _item("000568", "泸州老窖", 148.30, 1.82, 2180.0, 17.5),
        _item("600809", "山西汾酒", 205.40, -0.91, 2500.0, 16.2),
        _item("002304", "洋河股份", 88.60, 0.42, 1330.0, 8.4),
    ]
    stock_groups = [
        _group("银行", [("国有大型银行", bank[:3]), ("股份制银行", bank[3:])]),
        _group("电子", [("半导体", elec), ("消费电子", chip)]),
        _group("食品饮料", [("白酒", food), ("白酒Ⅱ", liquor)]),
    ]
    stock_items = [it for g in stock_groups for c in g["children"] for it in c["items"]]
    overview_stock = {
        "market": "stock", "marketLabel": "股票", "asOf": "2026-12-06 15:00:00",
        "session": "closed", "sessionText": "收盘快照", "isRealtime": False,
        "stale": False, "source": "eastmoney_clist", "sourceNote": None,
        "areaMetric": "marketCapTotal", "areaUnit": "亿元",
        "legend": {"min": -4.0, "max": 4.0, "upColor": "#f03a3f", "downColor": "#12b146",
                   "period": "day"},
        "summary": _summary(stock_groups),
        "defaultHiddenGroups": [], "period": "day", "view": "all", "memberCount": None,
        "sortBy": "changePct", "availableMetrics": ["marketCapTotal", "marketCapFloat", "turnover"],
        "total": len(stock_items), "notice": None,
        "groups": stock_groups,
    }

    etf_wide = [_item("510300", "沪深300ETF", 4.12, 0.68, 3800.0, 42.1),
                _item("510050", "上证50ETF", 2.86, 0.52, 1600.0, 18.3),
                _item("512500", "中证500ETF", 6.31, -0.24, 900.0, 12.7)]
    etf_bond = [_item("511010", "国债ETF", 118.20, 0.05, 260.0, 3.1)]
    etf_groups = [_group("宽基", [("沪深300", etf_wide[:2]), ("中证500", etf_wide[2:])]),
                  _group("债券", [("利率债", etf_bond)])]
    overview_etf = dict(overview_stock)
    overview_etf.update({
        "market": "etf", "marketLabel": "ETF", "areaMetric": "scale",
        "groups": etf_groups, "total": sum(g["count"] for g in etf_groups),
        "summary": _summary(etf_groups, diff=None),
        "defaultHiddenGroups": ["etf:债券"],
        "availableMetrics": ["scale", "turnover"],
    })

    cb_a = [_item("113050", "浦发转债", 105.20, 0.32, 50.0, 6.2),
            _item("110001", "上银转债", 108.90, -0.18, 40.0, 4.1)]
    cb_b = [_item("123089", "精测转债", 152.30, 1.24, 12.0, 8.7)]
    cb_groups = [_group("债性区（<110）", [("AAA", cb_a)]),
                 _group("高价区（≥150）", [("AA", cb_b)])]
    overview_cb = dict(overview_stock)
    overview_cb.update({
        "market": "convertible", "marketLabel": "可转债", "areaMetric": "scale",
        "groups": cb_groups, "total": sum(g["count"] for g in cb_groups),
        "summary": _summary(cb_groups, diff=None), "defaultHiddenGroups": [],
        "availableMetrics": ["scale", "turnover"],
        "sourceNote": None,
    })

    hk_a = [_item("00700", "腾讯控股", 402.20, 1.16, 38000.0, 92.4),
            _item("09988", "阿里巴巴-W", 108.40, -0.72, 21000.0, 61.2)]
    hk_b = [_item("00005", "汇丰控股", 68.35, 0.44, 13500.0, 12.8)]
    hk_groups = [_group("软件服务", [("软件服务", hk_a)]), _group("银行", [("银行", hk_b)])]
    overview_hk = dict(overview_stock)
    overview_hk.update({
        "market": "hk", "marketLabel": "港股", "areaMetric": "marketCapFloat",
        "areaUnit": "亿港元", "groups": hk_groups,
        "total": sum(g["count"] for g in hk_groups),
        "summary": _summary(hk_groups, diff=None), "defaultHiddenGroups": [],
        "availableMetrics": ["marketCapFloat", "marketCapTotal", "turnover"],
    })

    return {"stock": overview_stock, "etf": overview_etf,
            "convertible": overview_cb, "hk": overview_hk}


def _kline(bars: int = 30) -> dict:
    """构造一段日 K（收盘线性上行，均线可直接判断）。"""
    dates = [f"2026-11-{d:02d}" for d in range(1, bars + 1)]
    close = [round(10 + i * 0.25, 2) for i in range(bars)]

    def ma(window: int) -> list:
        out = []
        for i in range(bars):
            if i + 1 < window:
                out.append(None)
            else:
                out.append(round(sum(close[i + 1 - window:i + 1]) / window, 3))
        return out

    return {"dates": dates, "open": [c - 0.1 for c in close], "close": close,
            "high": [c + 0.2 for c in close], "low": [c - 0.3 for c in close],
            "volume": [1000 + i for i in range(bars)],
            "ma": {"ma5": ma(5), "ma10": ma(10)}}


def _item_payload(fixtures: dict, market: str, code: str) -> dict:
    """单标的详情（同分组 = 同一级且同一二级）。"""
    ov = fixtures.get(market) or fixtures["stock"]
    target = None
    peers: list[dict] = []
    for group in ov["groups"]:
        for child in group["children"]:
            hits = [it for it in child["items"] if it["code"] == code]
            if hits:
                target = hits[0]
                peers = list(child["items"])
    if target is None:
        target = ov["groups"][0]["children"][0]["items"][0]
        peers = ov["groups"][0]["children"][0]["items"]
    up = sum(1 for it in peers if it["changePct"] > 0.05)
    down = sum(1 for it in peers if it["changePct"] < -0.05)
    ranked = sorted(peers, key=lambda x: -(x.get("changePct") or 0))
    return {
        "item": target,
        "groupPath": {"level1": ov["groups"][0]["level1"], "level2": peers and "组内"},
        "groupStat": {"up": up, "flat": len(peers) - up - down, "down": down,
                      "avgPct": round(sum(i["changePct"] for i in peers) / len(peers), 2),
                      "count": len(peers)},
        "kline": _kline(),
        "ranking": [{"code": it["code"], "name": it["name"], "price": it["price"],
                     "changePct": it["changePct"], "changeAmplitude": it["amplitude"],
                     "turnover": it["turnover"], "marketCapTotal": it["marketCapTotal"],
                     "marketCapFloat": it["marketCapFloat"], "miniTrend": None}
                    for it in ranked[:50]],
        "sortBy": "changePct", "sourceNote": "", "asOf": ov["asOf"],
    }


def _stub_source(fixtures: dict) -> str:
    """生成注入脚本：拦截 /api/market-cloud/*，按 ``window.__mcMode`` 返回不同状态。"""
    payload = json.dumps(fixtures, ensure_ascii=False)
    return """
(function(){
  var FIX = %s;
  window.__mcMode = 'normal';   /* normal | error | empty | stale */
  window.__mcCalls = [];
  function jr(obj){ return Promise.resolve({ok:true,status:200,
    json:function(){return Promise.resolve(obj);},
    text:function(){return Promise.resolve(JSON.stringify(obj));}}); }
  function qs(u){ var q={},i=u.indexOf('?'); if(i<0)return q;
    u.slice(i+1).split('&').forEach(function(kv){var p=kv.split('='); if(p[0])q[decodeURIComponent(p[0])]=decodeURIComponent(p[1]||'');});
    return q; }
  function clone(o){ return JSON.parse(JSON.stringify(o)); }
  function overview(url){
    var q=qs(url), mk=q.market||'stock';
    if(window.__mcMode==='error'){ return {data:null,error:'行情源暂时不可用（连接被重置），请稍后重试',error_code:'UPSTREAM_ERROR'}; }
    var d=clone(FIX[mk]||FIX.stock);
    if(q.period) d.period=q.period;
    if(window.__mcMode==='empty'){ d.groups=[]; d.total=0; d.summary=null; }
    if(window.__mcMode==='stale'){
      d.stale=true; d.asOf='2026-12-06 10:00:00';
      d.sourceNote='展示的是 2026-12-06 10:00:00 的快照，已 720 分钟未能刷新（行情源暂时不可用，数值可能滞后）。';
    }
    return {data:d,error:null,error_code:null};
  }
  function trends(url){
    var q=qs(url), codes=(q.codes||'').split(',').filter(Boolean), items={};
    codes.forEach(function(c){ var arr=[]; for(var i=0;i<20;i++)arr.push(+(10+i*0.2).toFixed(2)); items[c]=arr; });
    return {data:{market:q.market||'stock',bars:20,items:items,ok:codes.length,total:codes.length},
            error:null,error_code:null};
  }
  function viewStats(){
    var v={}, g={up:11,flat:3,down:8,avgPct:0.42,count:22};
    ['all','sh','sz','hs300','a500','chinext','star','bj'].forEach(function(k){ v[k]=clone(g); });
    return {data:{market:'stock',period:'day',asOf:'2026-12-06 15:00:00',views:v,watchlist:null,pending:[]},
            error:null,error_code:null};
  }
  function klineJS(){
    var n=30, dates=[], close=[], open=[], high=[], low=[], vol=[];
    for(var i=0;i<n;i++){ dates.push('2026-11-'+('0'+(i+1)).slice(-2));
      close.push(+(10+i*0.25).toFixed(2)); open.push(+(10+i*0.25-0.1).toFixed(2));
      high.push(+(10+i*0.25+0.2).toFixed(2)); low.push(+(10+i*0.25-0.3).toFixed(2));
      vol.push(1000+i); }
    function ma(w){ var out=[]; for(var i=0;i<n;i++){ if(i+1<w){out.push(null);continue;}
      var s=0; for(var k=i+1-w;k<=i;k++)s+=close[k]; out.push(+(s/w).toFixed(3)); } return out; }
    return {dates:dates,open:open,close:close,high:high,low:low,volume:vol,ma:{ma5:ma(5),ma10:ma(10)}};
  }
  function itemPayload(url){
    var q=qs(url), mk=q.market||'stock', code=q.code||'', d=clone(FIX[mk]||FIX.stock);
    var target=null, peers=[], l1='', l2='';
    d.groups.forEach(function(g){ g.children.forEach(function(c){
      var hit=null; c.items.forEach(function(it){ if(it.code===code)hit=it; });
      if(hit){ target=hit; peers=c.items.slice(); l1=g.level1; l2=c.level2; } }); });
    if(!target){ target=d.groups[0].children[0].items[0]; peers=d.groups[0].children[0].items.slice();
      l1=d.groups[0].level1; l2=d.groups[0].children[0].level2; }
    var up=0,down=0,sum=0;
    peers.forEach(function(it){ if(it.changePct>0.05)up++; else if(it.changePct<-0.05)down++; sum+=it.changePct; });
    var ranked=peers.slice().sort(function(a,b){ return (b.changePct||0)-(a.changePct||0); });
    return {data:{item:target, groupPath:{level1:l1,level2:l2},
      groupStat:{up:up,flat:peers.length-up-down,down:down,avgPct:+(sum/peers.length).toFixed(2),count:peers.length},
      kline:klineJS(),
      ranking:ranked.slice(0,50).map(function(it){ return {code:it.code,name:it.name,price:it.price,
        changePct:it.changePct,changeAmplitude:it.amplitude,turnover:it.turnover,
        marketCapTotal:it.marketCapTotal,marketCapFloat:it.marketCapFloat,miniTrend:null}; }),
      sortBy:'changePct',sourceNote:'',asOf:d.asOf}, error:null, error_code:null};
  }
  var orig = window.fetch;
  window.fetch = function(input, init){
    var url = (typeof input === 'string') ? input : ((input && input.url) || '');
    window.__mcCalls.push(url);
    if(url.indexOf('/api/market-cloud/overview')>=0) return jr(overview(url));
    if(url.indexOf('/api/market-cloud/item')>=0) return jr(itemPayload(url));
    if(url.indexOf('/api/market-cloud/view-stats')>=0) return jr(viewStats());
    if(url.indexOf('/api/market-cloud/trends')>=0) return jr(trends(url));
    return orig ? orig(input, init) : Promise.reject(new Error('未拦截的请求'));
  };
})();
""" % payload


def _leaf_point_js() -> str:
    """取最大叶子的屏幕坐标（IIFE：CDP 求值要求单表达式）。"""
    return """(function(){
      var all=(window.MCV&&MCV.all())||[];
      var ls=all.filter(function(b){return b.kind==='leaf';}).sort(function(a,b){return b.w*b.h-a.w*a.h;});
      if(!ls.length)return null;
      var L=ls[0], cv=document.getElementById('B-inner'), r=cv.getBoundingClientRect();
      return JSON.stringify({x:Math.round(r.left+(L.x+L.w/2)*STATE.zoom+STATE.tx),
                             y:Math.round(r.top+(L.y+L.h/2)*STATE.zoom+STATE.ty),
                             code:L.item.code});
    })()"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:6971")
    ap.add_argument("--port", type=int, default=9477)
    ap.add_argument("--keep", action="store_true", help="跑完不关闭浏览器（调试用）")
    args = ap.parse_args()

    fixtures = _fixtures()
    profile = os.path.join(os.environ.get("TEMP", "."), f"mc_ui_{int(time.time())}")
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
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 1500, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": _stub_source(fixtures)})
        cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": (
            "window.__uiErrors=[];"
            "window.addEventListener('error',function(e){window.__uiErrors.push(String(e.message||e))});"
            "window.addEventListener('unhandledrejection',function(e){window.__uiErrors.push('promise:'+String(e.reason))});"
        )})
        cdp.call("Page.navigate", {"url": args.base + "/market-cloud/index.html"})

        # ---------- U-01 首帧：真实前端代码 + 桩数据渲染 ----------
        ready = wait_until(cdp, "!!(window.MCV&&MCV.all().length>0&&(window.MC_META||{}).ok)", 25)
        check("U-01 首帧渲染（桩数据驱动真实前端）", ready,
              str(eval_js(cdp, "(window.MCV&&MCV.all().length)||0")) + " 盒｜" +
              str(eval_js(cdp, "JSON.stringify(window.MC_META&&{ok:MC_META.ok,total:MC_META.total})")))

        # ---------- U-02 头部元信息真的被渲染（历史缺陷：只写 JS 变量不写 DOM） ----------
        meta_dom = eval_js(cdp, """(function(){
          var rf=document.getElementById('A-refresh'),
              src=document.getElementById('A-source-note'),
              lm=document.getElementById('B-legend-meta'),
              ticks=document.getElementById('B-ticks');
          return JSON.stringify({refresh:(rf||{}).textContent||'',
            note:((src||{}).textContent||'').slice(0,60),
            legend:(lm||{}).textContent||'',
            ticks:((ticks||{}).textContent||'').slice(0,40)});
        })()""")
        md = json.loads(meta_dom) if isinstance(meta_dom, str) else (meta_dom or {})
        check("U-02 数据时间/来源/色阶刻度已写入 DOM",
              md.get("refresh", "") == "15:00:00" and "东方财富 push2" in md.get("note", "")
              and "±4" in md.get("legend", "") and "%" in md.get("ticks", ""), str(meta_dom)[:180])

        # ---------- U-03 统计盒：涨跌家数与「较昨日同期」（两块分属 #A-cards / #A-stat） ----------
        stat = eval_js(cdp, """(function(){
          var a=document.getElementById('A-cards'), b=document.getElementById('A-stat');
          return JSON.stringify({adv:(a?a.textContent.replace(/\\s+/g,' '):''),
                                 turn:(b?b.textContent.replace(/\\s+/g,' '):'')});})()""")
        sd = json.loads(stat) if isinstance(stat, str) else (stat or {})
        check("U-03 统计盒含涨跌家数与「较昨日同期·放量」",
              "上涨" in sd.get("adv", "") and "较昨日同期" in sd.get("turn", "")
              and "放量" in sd.get("turn", ""), str(stat)[:170])

        # ---------- U-04 悬浮卡 + 排行 + 迷你走势 ----------
        raw_pt = eval_js(cdp, _leaf_point_js())
        if isinstance(raw_pt, dict):
            pt = raw_pt
        elif isinstance(raw_pt, str) and raw_pt.startswith("{"):
            pt = json.loads(raw_pt)
        else:
            pt = None
        if pt:
            cdp.call("Input.dispatchMouseEvent",
                     {"type": "mouseMoved", "x": pt["x"], "y": pt["y"], "button": "none"})
            time.sleep(1.4)
        pop = eval_js(cdp, """(function(){var p=document.getElementById('B-popover');
          return JSON.stringify({on:!!p&&p.classList.contains('on'),
            quote:(p&&p.querySelector('.mc-pop-quote .price')||{}).textContent||'',
            rows:p?p.querySelectorAll('.mc-rank .r').length:0,
            tabs:p?p.querySelectorAll('.mc-rank-tabs [data-rank]').length:0});})()""")
        pd = json.loads(pop) if isinstance(pop, str) else (pop or {})
        check("U-04 悬浮卡打开并显示价格/排行/页签",
              bool(pd.get("on")) and pd.get("quote") not in ("", None)
              and pd.get("rows", 0) >= 3 and pd.get("tabs", 0) >= 7, str(pop)[:160])
        spark = wait_until(cdp, """(function(){var p=document.getElementById('B-popover');
          return !!(p&&p.querySelector('svg.sp polyline'));})()""", 12)
        check("U-05 迷你走势画成折线（取 /trends 真实返回，而非随机数）", spark,
              str(eval_js(cdp, "(function(){var p=document.getElementById('B-popover');return p?p.querySelectorAll('svg.sp').length:0;})()")))

        # ---------- U-06 检视器：开启 → 固定 → 点其它方块不被替换 ----------
        if pt:
            click_at(cdp, pt["x"], pt["y"])
            time.sleep(1.6)
        insp = eval_js(cdp, """(function(){
          var root=document.querySelector('.mc-root'), p=document.getElementById('C-inspector');
          return JSON.stringify({docked:!!root&&root.classList.contains('docked'),
            selected:STATE.selected||null, html:p?p.innerHTML.length:0});})()""")
        idp = json.loads(insp) if isinstance(insp, str) else (insp or {})
        check("U-06 单击方块打开检视器（docked + 有内容）",
              bool(idp.get("docked")) and bool(idp.get("selected")) and idp.get("html", 0) > 200,
              str(insp)[:140])

        pin = eval_js(cdp, """(function(){
          togglePin();
          var p=document.getElementById('C-inspector'), tag=p.querySelector('.mc-insp-h .pin');
          return JSON.stringify({pinned:!!STATE.inspectorPinned, tag:tag?tag.textContent:''});})()""")
        pin_d = json.loads(pin) if isinstance(pin, str) else (pin or {})
        check("U-07 检视器可固定并显示「已固定」标记",
              bool(pin_d.get("pinned")) and "已固定" in str(pin_d.get("tag")), str(pin)[:140])

        # 固定后点选另一只标的：内容不得被替换
        other_raw = eval_js(cdp, """(function(){
          var all=(window.MCV&&MCV.all())||[];
          var ls=all.filter(function(b){return b.kind==='leaf';}).sort(function(a,b){return b.w*b.h-a.w*a.h;});
          var second=ls.filter(function(b){return b.item.code!==STATE.selected;})[0];
          if(!second)return null;
          var cv=document.getElementById('B-inner'), r=cv.getBoundingClientRect();
          return JSON.stringify({x:Math.round(r.left+(second.x+second.w/2)*STATE.zoom+STATE.tx),
            y:Math.round(r.top+(second.y+second.h/2)*STATE.zoom+STATE.ty), code:second.item.code});})()""")
        if isinstance(other_raw, dict):
            od = other_raw
        elif isinstance(other_raw, str) and other_raw.startswith("{"):
            od = json.loads(other_raw)
        else:
            od = None
        if od:
            before = eval_js(cdp, "STATE.selected")
            click_at(cdp, od["x"], od["y"])
            time.sleep(1.2)
            after = eval_js(cdp, "STATE.selected")
            check("U-08 固定后点选其它方块不替换检视器内容",
                  before == after and after is not None, f"{before} -> {after} (点了 {od['code']})")
        else:
            check("U-08 固定后点选其它方块不替换检视器内容", False, "未找到第二只标的")

        # ---------- U-09 快捷键重绑校验：冲突键与固定导航键被拒绝 ----------
        rebind = eval_js(cdp, """(function(){
          return JSON.stringify({conflict:mcValidateKey('r','screenshot'),
            fixed:mcValidateKey('j','screenshot'),
            freeKey:mcValidateKey('y','screenshot'),
            fixedKeys:MC_FIXED_KEYS.slice(0,4)});})()""")
        rd = json.loads(rebind) if isinstance(rebind, str) else (rebind or {})
        check("U-09 快捷键校验：冲突键与固定导航键被拒绝、空闲键可用",
              "已用于" in str(rd.get("conflict")) and "固定导航键" in str(rd.get("fixed"))
              and rd.get("freeKey") is None, str(rebind)[:180])

        # 把「截图分享」重绑到一个空闲键，再按该键，验证分发真的走新键
        eval_js(cdp, """(function(){STATE.keymap.screenshot='y';saveKeymap();
          document.dispatchEvent(new KeyboardEvent('keydown',{key:'y',bubbles:true}));
          return true;})()""")
        time.sleep(0.8)
        share_on = eval_js(cdp, "(function(){var g=document.getElementById('G-bg');return !!g&&g.classList.contains('on');})()")
        check("U-10 重绑后的新键可唤起截图分享弹窗", bool(share_on))

        # ---------- U-10 分享导出：真实生成 PNG（预览 img + blob URL） ----------
        shot = wait_until(cdp, """(function(){var p=document.getElementById('G-preview');
          var img=p&&p.querySelector('img'); return !!(img&&img.src.indexOf('blob:')===0);})()""", 15)
        check("U-10b 截图分享生成真实 PNG（blob 预览）", shot,
              str(eval_js(cdp, "(function(){var i=document.querySelector('#G-preview img');return i?i.src.slice(0,12):'none';})()")))
        eval_js(cdp, "(function(){var g=document.getElementById('G-bg');g.classList.remove('on');return true;})()")

        # ---------- U-11 URL 同步 + 刷新可复现（分享链接等价） ----------
        eval_js(cdp, """(function(){var b=document.querySelector('[data-market="etf"]');if(b)b.click();return true;})()""")
        synced = wait_until(cdp, "(location.search.indexOf('market=etf')>=0)", 20)
        check("U-11 市场切换后地址栏同步（独立打开）", synced,
              str(eval_js(cdp, "location.search")))
        cdp.call("Page.reload")
        time.sleep(0.6)
        restored = wait_until(cdp, "(window.MC_META||{}).market==='etf' && (window.MC_META||{}).ok", 25)
        check("U-12 带参数刷新后恢复同一市场（分享链接可复现）", restored,
              str(eval_js(cdp, "(window.MC_META||{}).market")))
        hidden = eval_js(cdp, """(function(){
          var b=document.querySelector('[data-market="etf"]');
          return JSON.stringify({active:!!(b&&b.classList.contains('on')),
            hidden:(STATE.filters.hidden||[]).slice()});})()""")
        check("U-13 ETF 默认隐藏分组来自后端（债券）", "债券" in str(hidden), str(hidden)[:120])

        # ---------- U-14 错误态：明说不展示演示数据 ----------
        eval_js(cdp, "(function(){window.__mcMode='error';STATE.market='stock';MC.reload();return true;})()")
        err = wait_until(cdp, "STATE.dataState==='error'", 20)
        err_txt = eval_js(cdp, "(function(){var b=document.getElementById('B-state');return b?b.textContent.replace(/\\s+/g,' ').slice(0,120):'';})()")
        check("U-14 上游失败进入错误态且说明不展示演示数据",
              err and "行情获取失败" in str(err_txt) and "演示数据" in str(err_txt), str(err_txt)[:120])
        check("U-15 错误态不显示「延迟快照」徽章",
              eval_js(cdp, "(function(){var s=document.getElementById('B-stale');return s?s.style.display==='none':true;})()") is True)

        # ---------- U-16 空态：与错误态严格区分 ----------
        eval_js(cdp, "(function(){window.__mcMode='empty';MC.reload();return true;})()")
        empty = wait_until(cdp, """(function(){var b=document.getElementById('B-state');
          return !!b&&b.textContent.indexOf('无匹配标的')>=0;})()""", 20)
        check("U-16 空数据走空态（不冒充错误）", empty,
              str(eval_js(cdp, "(function(){var b=document.getElementById('B-state');return b?b.textContent.slice(0,40):'';})()")))

        # ---------- U-17 陈旧快照：延迟徽章 + 数据时间说明 ----------
        eval_js(cdp, "(function(){window.__mcMode='stale';MC.reload();return true;})()")
        stale = wait_until(cdp, """(function(){var s=document.getElementById('B-stale');
          var n=document.getElementById('A-source-note');
          return !!s&&s.style.display!=='none'&&!!n&&n.textContent.indexOf('未能刷新')>=0;})()""", 20)
        check("U-17 旧快照显示延迟徽章并说明原因", stale,
              str(eval_js(cdp, "(function(){var n=document.getElementById('A-source-note');return n?n.textContent.slice(0,80):'';})()")))

        # ---------- U-18 无未捕获异常 ----------
        errs = eval_js(cdp, "JSON.stringify((window.__uiErrors||[]).slice(0,5))")
        check("U-18 全程无未捕获脚本异常", str(errs) in ("[]", "None", "null", ""), str(errs)[:200])

        passed = sum(1 for _, ok, _ in RESULTS if ok)
        print(f"\n合计 {passed}/{len(RESULTS)} PASS")
        return 0 if passed == len(RESULTS) else 1
    finally:
        if cdp is not None:
            try:
                cdp.ws.close()
            except Exception:  # noqa: BLE001
                pass
        if not args.keep:
            proc.terminate()


if __name__ == "__main__":
    sys.exit(main())
