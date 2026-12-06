/* ===================== 状态（模块私有，mc_ 前缀持久化） ===================== */
const MC_KEY='mc_settings_proto_v1';
const MC_HK_KEY='mc_keymap_v1';
const DEFAULT_SETTINGS={theme:'dark',palette:'prd',accent:'red',polarity:'redUp',colorTheme:'classic',
  showGroupStat:true,filterOpenMode:'click',language:'zh',jumpSite:'xueqiu',showThumbnail:false,refreshInterval:60};
/* 快捷键默认映射（动作 → 按键）。可重绑并持久化到 mc_keymap_v1；
   Esc 用于取消/关闭，↑/↓、J/K、S / Shift+S 是弹窗列表的固定导航键，均不可重绑。 */
const DEFAULT_KEYMAP={screenshot:'c',resetView:'r',fullscreen:'f',openSettings:',',toggleSidebar:'b',
  toggleTheme:'d',toggleFilter:'l',dockInspector:'m',pinInspector:'g'};
const FIXED_KEYS=['escape','arrowup','arrowdown','j','k','s','shift'];
let saved={};try{saved=JSON.parse(localStorage.getItem(MC_KEY)||'{}');}catch(e){saved={};}
let savedKeymap={};try{savedKeymap=JSON.parse(localStorage.getItem(MC_HK_KEY)||'{}')||{};}catch(e){savedKeymap={};}
/* 筛选默认值。hidden = 默认不展示的一级分组（ETF 默认隐藏债券与货币，与对标站点「已选 7」一致），
   由后端 defaultHiddenGroups 下发后在 applyDefaultHidden() 中填充。 */
function defaultFilters(){return {groups:[],hidden:[],period:'day',direction:'all',pctMin:null,pctMax:null,keyword:''};}
const STATE={market:'stock',view:'all',areaMetric:'marketCapTotal',filters:defaultFilters(),
  settings:Object.assign({},DEFAULT_SETTINGS,saved),zoom:1,tx:0,ty:0,focus:null,selected:null,inspector:'hidden',
  drill:{l1:null,l2:null},
  dataState:'default',sortBy:'changePct',popCode:null,rankTab:'changePct',hotkeyRecord:null,
  keymap:Object.assign({},DEFAULT_KEYMAP,savedKeymap),
  inspectorPinned:false,       /* G 键：固定检视器内容，悬浮其它方块不替换 */
  trendRequested:{},           /* "market:code" -> 最近一次请求迷你走势的时间戳，避免重复回源 */
  pendingDefaults:true,        /* 该市场的首个快照到达后，把后端 defaultHidden 填入 filters.hidden */
  watchlist:(function(){try{return JSON.parse(localStorage.getItem('mc_watchlist')||'[]')}catch(e){return []}})()};
const $=id=>document.getElementById(id);
const save=()=>{try{localStorage.setItem(MC_KEY,JSON.stringify(STATE.settings));}catch(e){}};
const saveKeymap=()=>{try{localStorage.setItem(MC_HK_KEY,JSON.stringify(STATE.keymap));}catch(e){}};
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtPct=p=>p==null?'--':(p>0?'+':'')+p.toFixed(2)+'%';
const pctColor=p=>p==null?'var(--dim)':(Math.abs(p)<=0.05?'var(--dim)':((STATE.settings.polarity==='redUp'?p>0:p<0)?'var(--up)':'var(--down)'));
const fmtCap=v=>v==null?'--':(v>=10000?(v/10000).toFixed(2)+'万亿':v.toFixed(2)+'亿');
/* 千分位整数（上涨/平盘/下跌家数），缺失显示 -- */
const fmtInt=n=>(n==null||isNaN(n))?'--':Number(n).toLocaleString('en-US');
/* 当前面积口径对应的数值（后端字段名与前端扁平键不同，映射见 charts.js AREA_KEY） */
const metricLabel=()=>{const m=MARKETS[STATE.market].metrics.find(x=>x[0]===STATE.areaMetric);return m?m[1]:'--';};
