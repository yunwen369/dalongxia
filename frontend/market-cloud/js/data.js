/* =====================================================================
   真实行情接入层（PRD §7.1 /api/market-cloud/overview）
   职责：把后端 groups 树摊平成渲染层使用的扁平标的数组，写回 DEMO_DATA；
        同时把 asOf/session/stale/source 等元信息写到 window.MC_META。
   红线：请求失败时**清空**演示数据并进入错误态，不拿 mock 冒充实盘。
   ===================================================================== */
(function () {
  var API = '/api/market-cloud/overview';
  var loaded = {};       // "market:period" -> true：已成功取到一次快照
  var inflight = {};     // "market:period" -> Promise：同参数并发去重
  var metaByMarket = {}; // "market:period" -> 最近一次成功的元信息
  var seq = 0;           // 请求序号：只允许最新一次响应改写界面
  var currentKey = null;  // DEMO_DATA 当前承载的是哪一组 (market,period,view) 的数据

  function ck(market, period, view) { return market + ':' + (period || 'day') + ':' + (view || 'all'); }

  window.MC_META = {
    market: 'stock', period: 'day', asOf: null, session: null, sessionText: null,
    stale: false, source: null, sourceNote: null, notice: null,
    total: 0, legendMax: null, ok: false, error: null,
    summary: null, defaultHidden: []
  };

  function resetMeta(market) {
    window.MC_META = {
      market: market, period: 'day', asOf: null, session: null, sessionText: null,
      stale: false, source: null, sourceNote: null, notice: null,
      total: 0, legendMax: null, ok: false, error: null,
      summary: null, defaultHidden: []
    };
  }

  /* groups -> 扁平数组（字段名对齐渲染层既有的 it.pct / it.mcapTotal 等） */
  function flatten(data) {
    var out = [];
    (data.groups || []).forEach(function (g) {
      (g.children || []).forEach(function (c) {
        (c.items || []).forEach(function (it) {
          out.push({
            code: it.code,
            name: it.name,
            l1: g.level1,
            l2: c.level2,
            price: it.price,
            pct: it.changePct,
            changeAmt: it.changeAmt,
            amplitude: it.amplitude,
            mcapTotal: it.marketCapTotal,
            mcapFloat: it.marketCapFloat,
            scale: it.scale,
            turnover: it.turnover,
            turnoverRate: it.extra && it.extra.turnoverRate != null ? it.extra.turnoverRate : null,
            status: it.status === 'trading' ? 'trading' : it.status,
            mini: null,
            idx: null
          });
        });
      });
    });
    return out;
  }

  function replaceMarket(market, items) {
    var target = DEMO_DATA[market];
    if (!target) return;
    target.length = 0;
    for (var i = 0; i < items.length; i++) target.push(items[i]);
  }

  function applyMeta(data, period, view) {
    window.MC_META = {
      market: data.market,
      period: period || 'day',
      view: view || 'all',
      asOf: data.asOf,
      session: data.session,
      sessionText: data.sessionText,
      stale: !!data.stale,
      source: data.source,
      sourceNote: data.sourceNote || null,
      notice: data.notice || null,
      total: data.total || 0,
      ok: true,
      error: null,
      summary: data.summary || null,
      /* 默认不展示的一级分组名（后端编码形如 "etf:债券"，这里只取分组名） */
      defaultHidden: (data.defaultHidden || data.defaultHiddenGroups || []).map(function (code) {
        var text = String(code);
        var index = text.indexOf(':');
        return index >= 0 ? text.slice(index + 1) : text;
      })
    };
    metaByMarket[ck(data.market, period, view)] = window.MC_META;
    if (data.legend && data.legend.max) window.MC_META.legendMax = data.legend.max;
    /* MARKETS 在 js/base.js 里是 const，不会挂到 window，必须裸引用 + typeof 保护 */
    if (typeof MARKETS !== 'undefined' && MARKETS[data.market]) {
      if (data.legend && data.legend.max) MARKETS[data.market].legend = data.legend.max;
      if (data.areaUnit) MARKETS[data.market].unit = data.areaUnit;
    }
  }

  function fetchMarket(market, force, period, view) {
    period = period || (STATE.filters && STATE.filters.period) || 'day';
    var key = ck(market, period, view);
    if (inflight[key]) return inflight[key];
    var url = API + '?market=' + encodeURIComponent(market) + '&period=' + encodeURIComponent(period);
    if (view && view !== 'all') url += '&view=' + encodeURIComponent(view);
    if (force) url += '&refresh=1';
    var my = ++seq;
    var p = fetch(url, { headers: { Accept: 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (body) {
        if (body.error) throw new Error(body.error);
        var data = body.data || {};
        if (my !== seq) return data; // 已被更新的请求取代，丢弃过期响应
        replaceMarket(market, flatten(data));
        if (market === STATE.market) applyMeta(data, period, view);
        loaded[key] = true;
        currentKey = key;
        return data;
      })
      .then(function (data) {
        delete inflight[key];
        if (my === seq && market === STATE.market) {
          /* 空/错分离：请求成功但没有任何标的 → 空态（不是错误态）；
             有标的才回到 default。错误态只由 catch 分支设置。 */
          STATE.dataState = (DEMO_DATA[market] || []).length ? 'default' : 'empty';
          /* 该市场首个快照：把后端下发的默认隐藏分组写入筛选状态，再做首帧渲染 */
          if (STATE.pendingDefaults) {
            STATE.pendingDefaults = false;
            if (typeof applyDefaultHidden === 'function') applyDefaultHidden();
          }
          if (typeof renderState === 'function') renderState();
          refreshAll();
        }
        return data;
      })
      .catch(function (err) {
        delete inflight[key];
        if (my !== seq) throw err;
        replaceMarket(market, []);
        if (market === STATE.market) {
          resetMeta(market);
          window.MC_META.error = err && err.message ? err.message : '行情获取失败';
          STATE.dataState = 'error';
          if (typeof renderState === 'function') renderState();
          refreshAll();
        }
        throw err;
      });
    inflight[key] = p;
    return p;
  }

  /* 单标的详情（PRD §7.3）：供弹窗/检视器取真实日 K 与同分组排行 */
  var itemCache = window.MC_ITEM || (window.MC_ITEM = {});
  var itemInflight = {};

  function loadItem(market, code) {
    var key = market + ':' + code;
    if (itemCache[key]) return Promise.resolve(itemCache[key]);
    if (itemInflight[key]) return itemInflight[key];
    var p = fetch('/api/market-cloud/item?market=' + encodeURIComponent(market) + '&code=' + encodeURIComponent(code))
      .then(function (r) { return r.json(); })
      .then(function (body) {
        if (body.error) throw new Error(body.error);
        itemCache[key] = body.data;
        delete itemInflight[key];
        repaintFor(code);
        return body.data;
      })
      .catch(function () { delete itemInflight[key]; return null; });
    itemInflight[key] = p;
    return p;
  }

  /* 详情到达后就地重绘（只在用户仍停留在该标的时） */
  function repaintFor(code) {
    if (typeof findItem !== 'function') return;
    var it = findItem(code);
    if (!it) return;
    var pop = document.getElementById('B-popover');
    if (STATE.popCode === code && pop && pop.classList.contains('on')) {
      renderPopover(it, parseInt(pop.style.left, 10) || 20, parseInt(pop.style.top, 10) || 20);
    }
    if (STATE.selected === code && STATE.inspector !== 'hidden') renderInspector(it);
  }

  /* 各视图涨跌统计（/api/market-cloud/view-stats）：整市场口径，切到成分视图后仍有效。
     指数成分名录未缓存时后端返回 pending，这里隔几秒再取一次（最多 4 次）。 */
  var viewStats = null, viewStatsAt = 0, viewStatsInflight = null, viewStatsRetries = 0;
  var VIEW_STATS_TTL = 60000, VIEW_STATS_RETRY_MS = 4000, VIEW_STATS_MAX_RETRY = 4;

  function loadViewStats(codes) {
    var now = Date.now();
    if (viewStatsInflight) return viewStatsInflight;
    var period = (STATE.filters && STATE.filters.period) || 'day';
    var pending = viewStats && (viewStats.pending || []).length && viewStats.period === period;
    if (viewStats && viewStats.period === period && now - viewStatsAt < VIEW_STATS_TTL && !pending) {
      return Promise.resolve(false);
    }
    if (viewStats && now - viewStatsAt < 1500) return Promise.resolve(false);
    var url = '/api/market-cloud/view-stats?market=stock&period=' + encodeURIComponent(period);
    if (codes && codes.length) url += '&codes=' + encodeURIComponent(codes.join(','));
    viewStatsInflight = fetch(url, { headers: { Accept: 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (body) {
        viewStatsInflight = null; viewStatsAt = Date.now();
        if (body.error) return false;
        viewStats = window.MC_VIEW_STATS = body.data || null;
        var stillPending = viewStats && (viewStats.pending || []).length;
        viewStatsRetries = stillPending ? viewStatsRetries + 1 : 0;
        if (stillPending && viewStatsRetries < VIEW_STATS_MAX_RETRY) {
          setTimeout(function () { loadViewStats(codes).then(function (ok) { if (ok) refreshAll(); }); }, VIEW_STATS_RETRY_MS);
        }
        return true;
      })
      .catch(function () { viewStatsInflight = null; return false; });
    return viewStatsInflight;
  }

  /* 同分组迷你走势（/api/market-cloud/trends）：逐批取近 20 日收盘，单只结果缓存 5 分钟。
     返回 {code: [收盘…]}；取数失败的代码值为 null（界面显示 --）。 */
  var trendCache = {};
  var TREND_TTL = 300000;

  function loadTrends(market, codes) {
    var result = {};
    var pending = [];
    (codes || []).forEach(function (code) {
      var hit = trendCache[market + ':' + code];
      if (hit && Date.now() - hit.at < TREND_TTL) result[code] = hit.closes;
      else pending.push(code);
    });
    if (!pending.length) return Promise.resolve(result);
    var url = '/api/market-cloud/trends?market=' + encodeURIComponent(market) +
      '&codes=' + encodeURIComponent(pending.join(','));
    return fetch(url, { headers: { Accept: 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (body) {
        if (body.error) throw new Error(body.error);
        var items = (body.data && body.data.items) || {};
        pending.forEach(function (code) {
          var closes = items[code] || null;
          trendCache[market + ':' + code] = { at: Date.now(), closes: closes };
          result[code] = closes;
        });
        return result;
      })
      .catch(function () {
        pending.forEach(function (code) { trendCache[market + ':' + code] = { at: Date.now(), closes: null }; });
        return result;
      });
  }

  /* 对外：切换市场/周期时按需拉取；同参数已加载过则直接用缓存，force=true 强制回源 */
  window.MC = {
    ensure: function (market, force, period, view) {
      period = period || (STATE.filters && STATE.filters.period) || 'day';
      var key = ck(market, period, view);
      if (!force && loaded[key] && currentKey === key) {
        /* 命中已加载组合：恢复该组合的元信息，避免停留在上一周期的量程/asOf */
        if (metaByMarket[key]) {
          window.MC_META = metaByMarket[key];
          if (typeof MARKETS !== 'undefined' && MARKETS[market] && window.MC_META.legendMax) {
            MARKETS[market].legend = window.MC_META.legendMax;
          }
        }
        refreshAll();
        return Promise.resolve();
      }
      return fetchMarket(market, force, period, view).catch(function () { /* 错误态已渲染 */ });
    },
    reload: function () {
      var m = STATE.market;
      loaded[ck(m, STATE.filters.period, STATE.view === 'watchlist' ? 'all' : STATE.view)] = false;
      STATE.dataState = 'default';
      return fetchMarket(m, true, STATE.filters.period, STATE.view).catch(function () { /* 错误态已渲染 */ });
    },
    loadItem: loadItem,
    loadViewStats: loadViewStats,
    loadTrends: loadTrends,
    /* 除美股外各市场日 K 均已接入（东财 kline，按 secid 区分市场）；美股按空态展示 */
    supportedKline: function (market) { return market !== 'us'; },
    meta: function () { return window.MC_META; }
  };

  /* 启动：先清空 mock，避免首帧把演示数据当成实盘展示；市场/视图/周期取地址栏恢复后的状态 */
  Object.keys(DEMO_DATA).forEach(function (m) { DEMO_DATA[m].length = 0; });
  resetMeta(STATE.market);
  fetchMarket(STATE.market, false, STATE.filters.period, STATE.view === 'watchlist' ? 'all' : STATE.view)
    .catch(function () { /* 错误态已渲染 */ });
})();
