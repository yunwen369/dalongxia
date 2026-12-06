/* =====================================================================
   平台能力（v3.1）：URL 同步（PRD §4.4.6）、截图分享（画布导出 + 水印）、
   文件下载、行情跳转、快捷键工具、安装到桌面。
   与渲染层分离，供 main.js / widgets.js 调用；所有能力不做界面占位：
   做不到时返回 false / null，由调用方如实提示。
   ===================================================================== */

/* ---------- 是否内嵌在工作台 iframe 中 ---------- */
function mcIsEmbedded() {
  try { return window.parent && window.parent !== window; } catch (e) { return true; }
}

/* ===================== URL 同步（PRD §4.4.6） ===================== */
/* 写入地址栏的状态：market / view / areaMetric / period / direction / 下钻 l1、l2。
   分组与区间筛选会随数据变化，不进 URL（链接打开后筛选面板可重新勾选）。 */
function mcBuildQuery() {
  var f = STATE.filters || {}, d = STATE.drill || {}, parts = [];
  function add(key, value) {
    if (value == null || value === '') return;
    parts.push(encodeURIComponent(key) + '=' + encodeURIComponent(value));
  }
  var metric = MARKETS[STATE.market] ? MARKETS[STATE.market].metric : null;
  add('market', STATE.market);
  if (STATE.view && STATE.view !== 'all') add('view', STATE.view);
  if (STATE.areaMetric && STATE.areaMetric !== metric) add('areaMetric', STATE.areaMetric);
  if (f.period && f.period !== 'day') add('period', f.period);
  if (f.direction && f.direction !== 'all') add('direction', f.direction);
  if (d.l1) add('l1', d.l1);
  if (d.l2) add('l2', d.l2);
  return parts.join('&');
}

var mcUrlTimer = 0;
/* 独立打开时把状态同步到自身地址栏（replaceState，不产生历史记录、不触发跳转）。
   内嵌工作台时不改写父页面 hash：宿主的 hashchange 会重新下发 setMarket，
   从而把刚切换的筛选重置掉，造成回环。内嵌场景只在「复制链接」时生成带参数地址。 */
function mcSyncUrl() {
  if (mcIsEmbedded()) return;
  clearTimeout(mcUrlTimer);
  mcUrlTimer = setTimeout(function () {
    try {
      var query = mcBuildQuery();
      history.replaceState(null, '', location.pathname + (query ? '?' + query : ''));
    } catch (e) { /* 地址栏不可写时忽略，不影响功能 */
    }
  }, 150);
}

function mcReadParams() {
  var out = {};
  var raw = (location.search || '').replace(/^\?/, '');
  raw.split('&').forEach(function (pair) {
    if (!pair) return;
    var index = pair.indexOf('=');
    if (index < 0) return;
    try {
      out[decodeURIComponent(pair.slice(0, index))] = decodeURIComponent(pair.slice(index + 1));
    } catch (e) { /* 非法转义时丢弃该参数 */
    }
  });
  return out;
}

/* 启动时按地址栏参数恢复状态；非法值一律忽略（不回退到错误页面） */
function mcRestoreFromUrl() {
  var params = mcReadParams();
  if (!Object.keys(params).length) return false;
  if (params.market && MARKETS[params.market]) STATE.market = params.market;
  STATE.areaMetric = MARKETS[STATE.market].metric;
  if (params.areaMetric && MARKETS[STATE.market].metrics.some(function (m) { return m[0] === params.areaMetric; })) {
    STATE.areaMetric = params.areaMetric;
  }
  if (params.view && VIEWS.some(function (v) { return v[0] === params.view; }) &&
      (STATE.market === 'stock' || params.view === 'watchlist')) STATE.view = params.view;
  if (['day', 'week', 'month', 'year'].indexOf(params.period) >= 0) STATE.filters.period = params.period;
  if (params.direction === 'up' || params.direction === 'down') STATE.filters.direction = params.direction;
  if (params.l1) STATE.drill = { l1: params.l1, l2: params.l2 || null };
  return true;
}

/* 分享链接：内嵌时指向宿主「云图总览」并带参数（宿主 showCloud 会把参数转发回本页）；
   独立打开时指向本页自身。 */
function mcShareUrl() {
  var query = mcBuildQuery();
  if (mcIsEmbedded()) {
    var base = '';
    try { base = window.parent.location.origin + window.parent.location.pathname; }
    catch (e) {
      var ref = document.referrer || '';
      base = ref ? ref.split('#')[0].split('?')[0] : '';
    }
    return base + '#/cloud' + (query ? '?' + query : '');
  }
  return location.origin + location.pathname + (query ? '?' + query : '');
}

/* ===================== 文件下载 ===================== */
function mcDownload(filename, blob) {
  if (!blob) return false;
  try {
    var url = URL.createObjectURL(blob);
    var link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1500);
    return true;
  } catch (e) { return false; }
}

function mcExportTheme() {
  var payload = {
    format: 'openbb-market-cloud-theme',
    version: '3.1',
    exportedAt: new Date().toISOString(),
    settings: STATE.settings,
    keymap: STATE.keymap,
  };
  var blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
  var day = new Date();
  var stamp = day.getFullYear() + String(day.getMonth() + 1).padStart(2, '0') + String(day.getDate()).padStart(2, '0');
  return mcDownload('mc-theme-' + stamp + '.json', blob);
}

/* ===================== 截图分享（画布导出 + 底部水印） ===================== */
function mcWatermarkText() {
  var meta = window.MC_META || {};
  return '大盘云图 | OpenBB Terminal Pro | 更新时间：' + (meta.asOf || '--');
}

/* 导出当前画布为 PNG。悬浮高亮会先清掉再截图，截完恢复。
   回调收到 Blob；画布不可用时收到 null。 */
function mcCaptureImage(done) {
  var source = $('B-inner');
  if (!source || !source.getContext || !window.MCV) { done(null); return null; }
  var light = document.body.dataset.theme === 'light';
  var dpr = window.devicePixelRatio || 1;
  var footer = Math.round(34 * dpr);
  var out = document.createElement('canvas');
  out.width = source.width;
  out.height = source.height + footer;
  var context = out.getContext('2d');
  context.fillStyle = light ? '#f5f6f8' : '#0b0d11';
  context.fillRect(0, 0, out.width, out.height);
  var hoverBox = MCV.getHover();
  MCV.setHover(null);
  MCV.paint();
  context.drawImage(source, 0, 0);
  MCV.setHover(hoverBox);
  MCV.paint();

  context.fillStyle = light ? 'rgba(31,35,41,.72)' : 'rgba(154,160,170,.92)';
  context.font = Math.round(12 * dpr) + 'px Arial,"PingFang SC","Microsoft YaHei",sans-serif';
  context.textBaseline = 'middle';
  context.textAlign = 'left';
  context.fillText(mcWatermarkText(), Math.round(12 * dpr), source.height + footer / 2);

  try {
    if (out.toBlob) { out.toBlob(done, 'image/png'); }
    else { done(new Blob([out.toDataURL('image/png')], { type: 'image/png' })); }
  } catch (e) { done(null); }
  return out;
}

function mcImageFilename() {
  var meta = window.MC_META || {};
  var stamp = (meta.asOf || '').replace(/[-: ]/g, '').slice(0, 14);
  return '大盘云图-' + STATE.market + '-' + (stamp || Date.now()) + '.png';
}

/* 复制图片到剪贴板。需要安全上下文（https 或 localhost）与用户手势；
   不支持时返回的 Promise 被拒绝，由调用方提示改用「下载图片」。 */
function mcCopyImage(blob) {
  if (!blob || !navigator.clipboard || !navigator.clipboard.write || typeof ClipboardItem === 'undefined') {
    return Promise.reject(new Error('unsupported'));
  }
  return navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
}

/* ===================== 行情跳转 ===================== */
/* 按设置中的站点生成行情页地址；站点没有对应市场的页面时返回 null（调用方如实提示）。 */
function mcJumpUrl(code) {
  var text = String(code || '').trim();
  if (!text) return null;
  var market = STATE.market, site = STATE.settings.jumpSite;
  var sh = text.indexOf('6') === 0 || text.indexOf('5') === 0 || text.indexOf('11') === 0 || text.indexOf('900') === 0;
  var exch = sh ? 'sh' : 'sz';
  if (market === 'hk') {
    var hk = text.zfill(5);
    if (site === 'xueqiu') return 'https://xueqiu.com/S/HK' + hk;
    return 'https://quote.eastmoney.com/hk/' + hk + '.html';
  }
  if (market === 'stock' && text.indexOf('920') === 0) exch = 'bj';
  if (market === 'stock' && (text.indexOf('8') === 0 || text.indexOf('4') === 0)) exch = 'bj';
  if (site === 'xueqiu') {
    var suffix = exch === 'bj' ? 'BJ' : exch.toUpperCase();
    return 'https://xueqiu.com/S/' + suffix + text;
  }
  if (site === 'eastmoney') return 'https://quote.eastmoney.com/' + exch + text + '.html';
  if (market !== 'stock') return null;
  return 'https://stockpage.10jqka.com.cn/' + text + '/';
}

/* ===================== 快捷键工具 ===================== */
/* 不可重绑的固定键：Esc（取消/关闭）与弹窗列表导航键 */
const MC_FIXED_KEYS = ['escape', 'arrowup', 'arrowdown', 'j', 'k', 's', 'shift'];

function mcKeyLabel(key) {
  var map = { ',': ',', escape: 'Esc', arrowup: '↑', arrowdown: '↓' };
  return map[key] || String(key || '').toUpperCase();
}

/* 某个按键当前绑定的动作；未绑定返回 null */
function mcActionOfKey(key) {
  var lower = String(key || '').toLowerCase();
  var found = null;
  Object.keys(STATE.keymap).forEach(function (action) {
    if (STATE.keymap[action] === lower) found = action;
  });
  return found;
}

/* 校验新按键：返回 null 表示可用，否则返回不可用的原因 */
function mcValidateKey(key, action) {
  var lower = String(key || '').toLowerCase();
  if (!lower || lower.length !== 1) return '只支持单个字符按键';
  if (MC_FIXED_KEYS.indexOf(lower) >= 0) return '「' + mcKeyLabel(lower) + '」是固定导航键，不能重绑';
  var owner = mcActionOfKey(lower);
  if (owner && owner !== action) return '该按键已用于「' + window.t('hk.' + owner) + '」，请换一个按键';
  return null;
}

/* ===================== 安装到桌面（PWA） ===================== */
/* 只有宿主提供 Web App Manifest 且浏览器触发 beforeinstallprompt 时才能安装；
   本工作台目前未提供清单，mcCanInstall() 返回 false，由界面如实说明。 */
var mcDeferredInstall = null;
window.addEventListener('beforeinstallprompt', function (event) {
  event.preventDefault();
  mcDeferredInstall = event;
});

function mcCanInstall() { return !!mcDeferredInstall; }

function mcInstall() {
  if (!mcDeferredInstall) return Promise.resolve(null);
  var promptEvent = mcDeferredInstall;
  mcDeferredInstall = null;
  promptEvent.prompt();
  return promptEvent.userChoice.then(function (choice) { return choice && choice.outcome; });
}

/* 本文件先于 data.js 加载：在这里读地址栏，保证首个行情请求就是地址栏指定的市场，
   避免先拉股票再改拉 ETF 的重复回源 */
if (typeof STATE !== 'undefined' && typeof MARKETS !== 'undefined') mcRestoreFromUrl();
