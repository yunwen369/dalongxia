/* ===================== 悬浮弹窗 / 检视器 ===================== */
function svgKline(it){
  const detail=(window.MC_ITEM||{})[STATE.market+':'+it.code];
  const kd=detail&&detail.kline;
  if(!kd){
    if(window.MC&&MC.supportedKline(STATE.market))MC.loadItem(STATE.market,it.code);
    return '<div class="mc-kline-empty">'+((window.MC&&MC.supportedKline(STATE.market))?'日 K 线加载中…':'该市场日 K 线尚未接入，按空态展示')+'</div>';
  }
  const vmax=Math.max.apply(null,kd.volume.map(x=>x||0).concat([1]));
  const arr=kd.dates.map((d,i)=>({o:kd.open[i],c:kd.close[i],h:kd.high[i],l:kd.low[i],v:(kd.volume[i]||0)/vmax*100}));
  const n=arr.length;const W=306,H=88,VH=22,pad=2;const hi=Math.max(...arr.map(x=>x.h)),lo=Math.min(...arr.map(x=>x.l));
  const y=v=>pad+(hi-v)/(hi-lo||1)*(H-2*pad);const cw=W/n;let s='<svg width="100%" height="118" viewBox="0 0 '+W+' '+(H+VH+8)+'">';
  arr.forEach((d,i)=>{const x=i*cw+cw/2,up=d.c>=d.o,col=up?'var(--up)':'var(--down)';
    s+='<line x1="'+x+'" y1="'+y(d.h)+'" x2="'+x+'" y2="'+y(d.l)+'" stroke="'+col+'" stroke-width="1"/>';
    s+='<rect x="'+(x-cw*0.32)+'" y="'+y(Math.max(d.o,d.c))+'" width="'+(cw*0.64)+'" height="'+Math.max(1,Math.abs(y(d.o)-y(d.c)))+'" fill="'+col+'"/>';
    s+='<rect x="'+(x-cw*0.32)+'" y="'+(H+4+(1-d.v/100)*VH)+'" width="'+(cw*0.64)+'" height="'+(d.v/100*VH)+'" fill="'+col+'" opacity=".7"/>';});
  s+='<line x1="0" y1="'+(H+2)+'" x2="'+W+'" y2="'+(H+2)+'" stroke="var(--border)" stroke-width="1"/></svg>';return s;
}
/* 迷你走势：近 20 日收盘，按需从 /api/market-cloud/trends 加载。
   mini 为 null = 尚未返回（显示加载占位）；为 false = 取数失败（显示 --，不画随机折线）。 */
function sparkline(it){
  const arr=it.mini;
  if(arr===false)return '<span class="sp none">--</span>';
  if(!arr||arr.length<2)return '<span class="sp wait">…</span>';
  const mx=Math.max(...arr),mn=Math.min(...arr);
  const pts=arr.map((v,i)=>(i/(arr.length-1)*50).toFixed(1)+','+(15-(v-mn)/(mx-mn||1)*13).toFixed(1)).join(' ');
  return '<svg class="sp" width="50" height="16" viewBox="0 0 50 16"><polyline points="'+pts+'" fill="none" stroke="'+(it.pct>=0?'var(--up)':'var(--down)')+'" stroke-width="1.4"/></svg>';
}
const RANK_TABS=[['changePct','涨幅'],['changePctAsc','跌幅'],['amplitude','振幅'],['turnover','成交额'],['name','名称'],['mcapTotal','总市值'],['mcapFloat','流通市值']];
const RANK_LIMIT=50;          /* 排行行数上限（与后端 _RANKING_LIMIT 一致） */
const RANK_FIRST_BATCH=14;    /* 首批加载迷你走势的行数（可见区域），其余滚动到时再取 */
/* 同分组 = 与该标的同一一级且同一二级；二级与一级同名时退化为同一级 */
function sameGroup(it){
  const all=DEMO_DATA[STATE.market];
  return all.filter(x=>x.l1===it.l1&&(!it.l2||it.l2===it.l1||x.l2===it.l2));
}
function rankList(it){
  const peers=sameGroup(it);const sb=STATE.rankTab;
  let arr=peers.slice();
  if(sb==='changePctAsc')arr.sort((a,b)=>a.pct-b.pct);
  else if(sb==='name')arr.sort((a,b)=>a.name.localeCompare(b.name));
  else arr.sort((a,b)=>(b[sb]||0)-(a[sb]||0));
  return arr.slice(0,RANK_LIMIT);
}
function ensureTrends(rows){
  if(!window.MC||!MC.loadTrends)return;
  const now=Date.now(),need=[];
  rows.forEach(r=>{if(r.mini!=null)return;const k=STATE.market+':'+r.code;
    if(STATE.trendRequested[k]&&now-STATE.trendRequested[k]<60000)return;
    STATE.trendRequested[k]=now;need.push(r.code);});
  if(!need.length)return;
  MC.loadTrends(STATE.market,need).then(function(res){
    need.forEach(c=>{const it=findItem(c);if(it)it.mini=(res&&res[c])||false;});
    repaintPopover();
  });
}
function repaintPopover(){
  const p=$('B-popover');
  if(!p||!p.classList.contains('on')||!STATE.popCode)return;
  const it=findItem(STATE.popCode);
  if(it)renderPopover(it,parseFloat(p.dataset.x)||20,parseFloat(p.dataset.y)||20);
}
function renderPopover(it,x,y){
  const p=$('B-popover'),list=rankList(it),g=summary(sameGroup(it)),digits=STATE.market==='hk'?3:2;
  const price=v=>v==null?'--':v.toFixed(digits);
  let h='<div class="mc-pop-h"><b>'+esc(it.name)+'</b><span class="code num">'+esc(it.code)+'</span></div>';
  h+='<div class="mc-pop-quote"><b class="price num">'+price(it.price)+'</b><span class="cap"><i>市值</i><b class="num">'+fmtCap(it.mcapTotal)+'</b></span><b class="pct num" style="color:'+pctColor(it.pct)+'">'+fmtPct(it.pct)+'</b></div>';
  h+='<div class="mc-kline">'+svgKline(it)+'</div>';
  h+='<div class="mc-pop-hint">快捷键：'+mcKeyLabel(STATE.keymap.pinInspector)+'键固定，'+mcKeyLabel(STATE.keymap.dockInspector)+'键停靠，S / Shift+S 切换排序</div>';
  h+='<div class="mc-pop-path"><span>'+esc(it.l1)+(it.l2&&it.l2!==it.l1?' - '+esc(it.l2):'')+'</span><span class="st">涨 '+g.up+' 跌 '+g.down+' <b class="num" style="color:'+pctColor(g.avgPct)+'">'+fmtPct(g.avgPct)+'</b></span></div>';
  h+='<div class="mc-rank-tabs">'+RANK_TABS.map(t=>'<button data-rank="'+t[0]+'" class="'+(STATE.rankTab===t[0]?'on':'')+'">'+t[1]+'</button>').join('')+'</div>';
  h+='<div class="mc-rank">'+list.map(r=>'<div class="r'+(r.code===it.code?' on':'')+'" data-rank-code="'+esc(r.code)+'"><span class="nm">'+esc(r.name)+'</span>'+sparkline(r)+'<span class="v num">'+price(r.price)+'</span><span class="pc num" style="color:'+pctColor(r.pct)+'">'+fmtPct(r.pct)+'</span></div>').join('')+'</div>';
  h+='<div class="mc-pop-foot">↑/↓ 或 J/K 切换标的 · '+mcKeyLabel(STATE.keymap.pinInspector)+' 固定 · '+mcKeyLabel(STATE.keymap.dockInspector)+' 停靠 · Esc 关闭</div>';
  p.innerHTML=h;p.classList.add('on');
  p.dataset.x=x;p.dataset.y=y;
  const canvas=$('B-canvas').getBoundingClientRect();
  let lx=x+16,ly=y+12;
  const pw=p.offsetWidth||322,ph=p.offsetHeight||410;
  if(lx+pw>canvas.width)lx=x-pw-16;
  if(ly+ph>canvas.height)ly=Math.max(4,canvas.height-ph-8);
  p.style.left=Math.max(4,lx)+'px';p.style.top=Math.max(4,ly)+'px';
  STATE.popCode=it.code;
  ensureTrends(list.slice(0,RANK_FIRST_BATCH));
}
function renderInspector(it){
  const p=$('C-inspector'),list=rankList(it),digits=STATE.market==='hk'?3:2;
  let h='<div class="mc-insp-h" id="C-insp-drag"><b>'+esc(it.name)+' <span style="color:var(--faint);font-size:11px;font-weight:400">'+esc(it.code)+'</span></b>';
  if(STATE.inspectorPinned)h+='<i class="pin" title="检视器已固定：悬浮或点选其它方块不替换内容，按 '+mcKeyLabel(STATE.keymap.pinInspector)+' 取消固定">已固定</i>';
  h+='<button class="x" data-close="inspector">×</button></div><div class="mc-insp-p">';
  h+='<div class="mc-insp-big num" style="color:'+pctColor(it.pct)+'">'+(it.price==null?'--':it.price.toFixed(digits))+'</div>';
  h+='<div class="num" style="color:'+pctColor(it.pct)+';font-size:15px;font-weight:600;margin-top:2px">'+fmtPct(it.pct)+'　<span style="font-size:12px">'+(it.changeAmt==null?'--':((it.changeAmt>0?'+':'')+it.changeAmt.toFixed(2)+' 元'))+'</span></div>';
  h+='<div class="mc-insp-metrics">'+[['总市值',fmtCap(it.mcapTotal)],['流通市值',fmtCap(it.mcapFloat)],['成交额',fmtCap(it.turnover)],['振幅',fmtPct(it.amplitude)],['换手率',it.turnoverRate==null?'--':it.turnoverRate.toFixed(2)+'%'],[metricLabel(),fmtCap(areaVal(it))]].map(x=>'<div>'+x[0]+'<b class="num">'+x[1]+'</b></div>').join('')+'</div>';
  h+='<div style="font-size:11px;color:var(--dim)">所属分组：'+esc(it.l1)+(it.l2&&it.l2!==it.l1?' / '+esc(it.l2):'')+'　同分组排名 '+((list.findIndex(x=>x.code===it.code)+1)||'--')+'/'+sameGroup(it).length+'</div>';
  h+='<div class="mc-kline" style="margin-top:10px"><div class="kt"><span>近期日 K 线 · MA5/MA10</span><span>'+(window.MC.supportedKline(STATE.market)?'东方财富日线':'该市场未接入')+'</span></div><div id="C-echarts" style="height:160px"></div></div>';
  h+='<div class="mc-insp-btns"><button id="C-watchlist">＋ 加入自选</button><button class="primary" id="C-jump">打开行情页</button></div>';
  h+='<div style="font-size:10px;color:var(--faint);margin-top:8px">'+mcKeyLabel(STATE.keymap.dockInspector)+' 停靠 / 取消 · '+mcKeyLabel(STATE.keymap.pinInspector)+' 固定 · 双击方块跳转行情页'+(STATE.inspector==='float'?' · 拖动标题栏可移动':'')+'</div></div>';
  p.innerHTML=h;initInspectorChart(it);
}
function openInspector(it,mode){
  /* 检视器被固定（G）时，点选其它方块不替换内容 */
  if(STATE.inspectorPinned&&STATE.selected&&STATE.selected!==it.code)return;
  STATE.selected=it.code;STATE.inspector=mode||'docked';
  $('market-cloud-root').className='mc-root'+(STATE.settings.sidebarCollapsed?' collapsed':'')+(mode==='docked'?' docked':'');
  const p=$('C-inspector');p.classList.toggle('float',mode==='float');
  renderInspector(it);renderTreemap();
}
function togglePin(){
  if(!STATE.selected){toastMsg('先点选一个方块，再按 '+mcKeyLabel(STATE.keymap.pinInspector)+' 固定检视器');return;}
  STATE.inspectorPinned=!STATE.inspectorPinned;
  renderInspectorIfOpen();
  toastMsg(STATE.inspectorPinned?'检视器已固定：悬浮或点选其它方块不替换内容':'已取消固定');
}

/* ===================== 筛选浮层 ===================== */
function applyDefaultHidden(){
  const names=(window.MC_META&&window.MC_META.defaultHidden)||[];
  STATE.filters.hidden=names.slice();
}
function isGroupOn(g){
  const f=STATE.filters;
  return !(f.groups.length&&f.groups.indexOf(g)<0)&&!(f.hidden&&f.hidden.indexOf(g)>=0);
}
function toggleGroup(g,on){
  const f=STATE.filters,all=Array.from(new Set(DEMO_DATA[STATE.market].map(x=>x.l1)));
  f.hidden=(f.hidden||[]).filter(x=>x!==g);
  if(g==='__all__'){
    if(on){f.groups=[];f.hidden=[];}
    else{f.groups=[];f.hidden=all.slice();}
    return;
  }
  if(on){
    if(f.groups.length&&f.groups.indexOf(g)<0)f.groups.push(g);
    return;
  }
  if(f.groups.length)f.groups=f.groups.filter(x=>x!==g);
  else f.groups=all.filter(x=>x!==g&&f.hidden.indexOf(x)<0);
}
function renderDrawer(){
  const f=STATE.filters,items=DEMO_DATA[STATE.market],groups=Array.from(new Set(items.map(x=>x.l1)));
  const onCount=groups.filter(isGroupOn).length;
  const allOn=!f.groups.length&&!(f.hidden&&f.hidden.length);
  let h='<div class="mc-fgroup"><label>一级板块 <span class="sel">已选 '+onCount+'</span></label><div class="mc-checks">';
  h+='<div class="mc-check"><input type="checkbox" data-group="__all__" '+(allOn?'checked':'')+'><span>全部板块</span><span>'+fmtInt(items.length)+'</span></div>';
  groups.forEach(g=>{const cnt=items.filter(x=>x.l1===g).length;
    h+='<div class="mc-check"><input type="checkbox" data-group="'+esc(g)+'" '+(isGroupOn(g)?'checked':'')+'><span>'+esc(g)+'</span><span>'+fmtInt(cnt)+'</span></div>';});
  h+='</div></div>';
  h+='<div class="mc-fgroup"><label>涨跌区间</label><div class="mc-seg" data-seg="period">'+[['day','当日'],['week','周'],['month','月'],['year','年']].map(x=>'<button data-v="'+x[0]+'" class="'+(f.period===x[0]?'on':'')+'">'+x[1]+'</button>').join('')+'</div><div class="mc-fhint">周=近 5 日 · 月=近 20 日 · 年=年初至今，均由上游逐票字段直接下发</div></div>';
  h+='<div class="mc-fgroup"><label>涨跌筛选</label><div class="mc-seg" data-seg="direction">'+[['all','全部'],['up','上涨'],['down','下跌']].map(x=>'<button data-v="'+x[0]+'" class="'+(f.direction===x[0]?'on':'')+'">'+x[1]+'</button>').join('')+'</div></div>';
  const lo=f.pctMin==null?-20:f.pctMin,hi=f.pctMax==null?20:f.pctMax;
  h+='<div class="mc-fgroup"><label>涨跌幅范围（%）</label><div class="mc-range"><div class="track"></div><div class="fill" id="D-fill"></div><input type="range" id="D-min" min="-20" max="20" step="0.5" value="'+lo+'"><input type="range" id="D-max" min="-20" max="20" step="0.5" value="'+hi+'"></div>';
  h+='<div class="mc-dual"><input id="D-min-num" type="number" min="-20" max="20" value="'+lo+'"><span>至</span><input id="D-max-num" type="number" min="-20" max="20" value="'+hi+'"></div>';
  h+='<div class="mc-marks">'+['-20%','-10%','0%','+10%','+20%'].map(x=>'<span class="num">'+x+'</span>').join('')+'</div>';
  h+='<div class="mc-quick">'+[['±3%',-3,3],['±5%',-5,5],['0~5%',0,5],['5~10%',5,10],['-5~0%',-5,0],['-10~-5%',-10,-5]].map(x=>'<button data-q="'+x[1]+','+x[2]+'">'+x[0]+'</button>').join('')+'</div></div>';
  h+='<div class="mc-fgroup"><label>面积指标</label><div class="mc-seg" data-seg="metric">'+MARKETS[STATE.market].metrics.map(x=>'<button data-v="'+x[0]+'" class="'+(STATE.areaMetric===x[0]?'on':'')+'">'+x[1]+'</button>').join('')+'</div></div>';
  h+='<div class="mc-fgroup"><label>缩略图</label><div class="mc-seg" data-seg="thumb">'+[['0','关'],['1','开']].map(x=>'<button data-v="'+x[0]+'" class="'+((STATE.settings.showThumbnail?1:0)==Number(x[0])?'on':'')+'">'+x[1]+'</button>').join('')+'</div></div>';
  h+='<div class="mc-fgroup"><label>名称 / 代码过滤</label><input id="D-keyword" class="mc-dual" style="width:100%;background:var(--bg-card);border:1px solid var(--border);border-radius:5px;padding:6px 8px" placeholder="输入名称或代码" value="'+esc(f.keyword)+'"></div>';
  h+='<button id="D-reset" style="width:100%;border:1px solid var(--border);border-radius:5px;padding:8px;font-size:12px;color:var(--dim)">重置筛选</button>';
  $('D-body').innerHTML=h;syncRange();
}
function syncRange(){
  const lo=Number($('D-min').value),hi=Number($('D-max').value);
  const fill=$('D-fill');if(fill){fill.style.left=((lo+20)/40*100)+'%';fill.style.width=((hi-lo)/40*100)+'%';}
}
function refreshAll(){
  renderSide();renderTreemap();refreshViewStats();
  if(typeof mcSyncUrl==='function')mcSyncUrl();
}

/* ===================== 设置中心 ===================== */
const SET_TABS=[['appearance','外观'],['watchlist','自选'],['hotkeys','快捷键'],['help','帮助'],['changelog','更新日志'],['about','关于我们']];
const HOTKEYS=[['screenshot','c','截图分享'],['resetView','r','重置视图'],['fullscreen','f','全屏'],['openSettings',',','设置'],['toggleSidebar','b','收起/展开侧栏'],['toggleTheme','d','浅色/深色'],['toggleFilter','l','筛选'],['dockInspector','m','检视器停靠'],['pinInspector','g','检视器固定']];
const MC_VERSION='3.1';
const MC_RELEASE_DATE='2026-12-06';
const CHANGELOG=[
  [MC_RELEASE_DATE,'v'+MC_VERSION+' 补齐版',
    '可转债按信用评级二级分组、价格带名称带范围；左栏各视图均值改为整市场统计；成交额新增「较昨日同期」；悬浮卡对齐站点（7 个排序页签、50 行可滚动排行、迷你走势、快捷键提示）；真实截图分享（PNG + 底部水印、下载 / 复制图片、带参数链接）；快捷键可重绑并持久化；检视器固定与拖拽；ETF 默认隐藏债券与货币。'],
  ['2026-11-18','v3.0 canvas 版',
    '树图改用 canvas 渲染；版式对齐 dapanyuntu（162px 左栏 / 无顶栏 / 41px 底栏 / 筛选浮层）；单击分组标题下钻与面包屑；周期与指数成分视图。'],
  ['2026-11-18','v2.2 内嵌版','接入工作台 #/cloud 路由 / 侧栏一级入口 / 恢复 7 方法 4 事件契约'],
  ['2026-11-18','v2.0 严格版','PRD §4.11 暗色默认 / iframe 嵌入 / 本地 ECharts 日K / 双语核心文案'],
  ['2026-11-15','v1.0 原型','按 PRD 第 4 章完成五市场云图界面骨架、筛选抽屉、设置中心与四态']
];
function hotkeyLabel(action){
  const key=STATE.keymap[action]||HOTKEYS.find(x=>x[0]===action)[1];
  return mcKeyLabel(key);
}
function renderSettings(){
  $('E-tabs').innerHTML=SET_TABS.map(x=>'<button data-tab="'+x[0]+'" class="'+(STATE.settings.tab===x[0]?'on':'')+'">'+window.t('tab.'+x[0])+'</button>').join('');
  const st=STATE.settings,tab=st.tab||'appearance';let h='';
  if(tab==='appearance'){
    const seg=(key,opts)=>'<div class="mc-seg" data-set="'+key+'">'+opts.map(x=>'<button data-v="'+x[0]+'" class="'+(String(st[key])===String(x[0])?'on':'')+'">'+x[1]+'</button>').join('')+'</div>';
    h+='<div class="mc-setrow"><div class="lb">语言<small>界面文案语言</small></div>'+seg('language',[['zh','中文'],['en','English']])+'</div>';
    h+='<div class="mc-setrow"><div class="lb">显示模式<small>明暗主题（快捷键 '+hotkeyLabel('toggleTheme')+'）</small></div>'+seg('theme',[['dark','暗黑模式'],['light','明亮模式']])+'</div>';
    h+='<div class="mc-setrow"><div class="lb">色板来源<small>PRD §4.11（默认） / 规范 §7.4</small></div>'+seg('palette',[['prd','PRD 标准（默认）'],['workbench','工作台规范 §7.4']])+'</div>';
    h+='<div class="mc-setrow"><div class="lb">板块标题栏统计<small>涨 N 跌 M 平均涨跌</small></div>'+seg('showGroupStat',[[true,'开'],[false,'关']])+'</div>';
    h+='<div class="mc-setrow"><div class="lb">强调色<small>选中态 / 按钮</small></div><div class="mc-swatches">'+Object.keys(ACCENTS).map(k=>'<i data-accent="'+k+'" class="'+(st.accent===k?'on':'')+'" style="background:'+ACCENTS[k]+'"></i>').join('')+'</div></div>';
    h+='<div class="mc-setrow"><div class="lb">涨跌极性<small>中国市场默认红涨绿跌</small></div>'+seg('polarity',[['redUp','红涨绿跌 +2.40%'],['greenUp','绿涨红跌 -1.80%']])+'</div>';
    h+='<div class="mc-setrow"><div class="lb">行情跳转<small>双击个股时打开的站点</small></div>'+seg('jumpSite',[['xueqiu','雪球'],['eastmoney','东方财富'],['ths','同花顺']])+'</div>';
    h+='<div class="mc-setrow"><div class="lb">筛选面板打开方式</div>'+seg('filterOpenMode',[['click','点击（推荐）'],['hover','悬停']])+'</div>';
    h+='<div style="margin-top:14px;font-size:12px;font-weight:700">热力图配色</div><div class="mc-themes" style="margin-top:8px">'+Object.keys(THEMES).map(k=>{
      const c=THEMES[k];return '<button data-theme-card="'+k+'" class="'+(st.colorTheme===k?'on':'')+'"><div class="g" style="background:linear-gradient(90deg,'+c[0]+',#8a8f98,'+c[1]+')"></div>'+k+'</button>';}).join('')+'</div>';
    h+='<div style="margin-top:14px"><button id="E-export" style="border:1px solid var(--border);border-radius:5px;padding:7px 12px;font-size:12px">导出主题配置</button> <span style="font-size:10px;color:var(--faint)">下载 JSON 文件（外观偏好与快捷键映射）；所有偏好即时生效并写入 '+MC_KEY+'</span></div>';
  }else if(tab==='watchlist'){
    h+='<p style="font-size:12px;color:var(--dim)">通过股票名称或代码添加，生成你的专属热力图。上限 80 只。</p>';
    h+='<div style="display:flex;gap:6px"><input id="E-wl-input" placeholder="输入名称或代码" style="flex:1;background:var(--bg-card);border:1px solid var(--border);border-radius:5px;padding:7px 9px"><button id="E-wl-add" style="background:var(--accent,#9B5181);color:#fff;border-radius:5px;padding:0 12px">添加</button></div>';
    h+='<h4 style="margin:14px 0 6px;font-size:12px">批量添加</h4>';
    h+='<textarea id="E-wl-paste" rows="4" placeholder="粘贴多只股票的名称或代码，用换行、空格或逗号分隔" style="width:100%;background:var(--bg-card);border:1px solid var(--border);border-radius:5px;padding:7px 9px;font-size:12px;resize:vertical"></textarea>';
    h+='<div style="display:flex;align-items:center;gap:8px;margin-top:6px"><button id="E-wl-shot" style="border:1px solid var(--border);border-radius:5px;padding:7px 12px;font-size:12px;color:var(--dim)">按粘贴内容批量添加</button><span style="font-size:10px;color:var(--faint)">不支持直接识别截图图片；可先用系统截图文字识别后把文字粘贴到这里。</span></div>';
    h+='<button id="E-wl-back" style="margin-top:10px;border:1px solid var(--border);border-radius:5px;padding:6px 10px;font-size:11px;color:var(--dim)">返回 A 股全图</button>';
    h+='<h4 style="margin:14px 0 6px;font-size:12px">已添加 '+STATE.watchlist.length+' <span style="font-weight:400;color:var(--faint)">'+STATE.watchlist.length+'/80</span></h4>';
    h+=STATE.watchlist.length?STATE.watchlist.map(k=>{const it=findItem(k.split(':')[1]);return '<div class="mc-wl"><span>'+esc(it?it.name:k)+'</span><span style="color:var(--faint)">'+esc(k)+'</span><button class="x" data-wl-del="'+esc(k)+'">×</button></div>';}).join(''):'<div style="font-size:12px;color:var(--faint);padding:14px 0">还没有自选股票</div>';
  }else if(tab==='hotkeys'){
    h+='<p style="font-size:12px;color:var(--dim)">点击一项后按下新按键即可绑定；Esc 取消录制且不可重映射。列表导航键（↑/↓、J/K、S）为固定键，不可改写。</p>';
    h+=HOTKEYS.map(x=>'<div class="mc-setrow"><div class="lb" style="width:auto;flex:1">'+window.t('hk.'+x[0])+'</div><button data-rebind="'+x[0]+'" class="mc-hk'+(STATE.hotkeyRecord===x[0]?' rec':'')+'">'+(STATE.hotkeyRecord===x[0]?'请按键…':hotkeyLabel(x[0]))+'</button></div>').join('');
    h+='<button id="E-hk-reset" style="margin-top:12px;border:1px solid var(--border);border-radius:5px;padding:7px 12px;font-size:12px">恢复默认</button>';
  }else if(tab==='help'){
    const tips=[
      '面积代表当前面积口径（如总市值），颜色代表涨跌幅',
      '单击一级或二级标题进入该分组，面包屑可逐级返回',
      '单击方块打开检视器；双击方块打开行情页',
      '悬浮方块显示行情摘要与同分组排行，排行可按 7 个维度切换排序',
      '滚轮以光标为中心缩放，缩放后按住鼠标可拖动画布',
      '开启缩略图可查看当前可视范围'
    ];
    h+='<h4 style="margin:0 0 8px;font-size:13px">使用帮助</h4><p style="font-size:11px;color:var(--faint);margin:0 0 10px">通过面积、颜色和行业分组快速阅读市场。</p><ul style="padding:0;margin:0">';
    tips.forEach(function(t,i){h+='<li class="mc-help">'+(i+1)+'. '+t+'</li>';});
    h+='</ul><h4 style="margin:16px 0 8px;font-size:13px">键盘快捷键</h4>'+HOTKEYS.map(x=>'<div class="mc-wl">'+window.t('hk.'+x[0])+'<span style="margin-left:auto;color:var(--dim)" class="mc-kbd">'+esc(hotkeyLabel(x[0]))+'</span></div>').join('');
    h+='<div style="margin-top:10px;font-size:10.5px;color:var(--faint)">悬浮排行列表中：↑/↓ 或 J/K 切换标的，S / Shift+S 切换排序。</div>';
  }else if(tab==='changelog'){
    h+=CHANGELOG.map(x=>'<div style="margin-bottom:14px"><div style="font-size:11px;color:var(--faint)">'+x[0]+' · '+x[1]+'</div><div style="font-size:12px;margin-top:4px;color:var(--dim)">'+x[2]+'</div></div>').join('');
  }else{
    h+='<h4 style="margin:0 0 10px">大盘云图 · 工作台独立界面</h4><p style="font-size:12px;color:var(--dim);line-height:1.9">版本：工作台内嵌版 v'+MC_VERSION+'（'+MC_RELEASE_DATE+'）<br>数据来源：东方财富 push2 行情快照（/api/market-cloud/overview）；可转债信用评级来自东方财富数据中心。<br>行情延迟：由 asOf / session / stale 三个字段标注，非盘中时段显示盘后/休市。<br>免责声明：本界面仅供个人研究与投教演示，不构成投资建议，不提供交易下单。<br>反馈入口：工作台内「帮助与反馈」。</p>';
  }
  $('E-pane').innerHTML=h;
}
function findItem(code){return DEMO_DATA[STATE.market].find(x=>x.code===code);}

/* ===================== 四态 / toast / 帮助 / 分享 ===================== */
function renderState(){
  const el=$('B-state'),t=STATE.dataState;el.className='mc-state'+(t==='default'?'':' on');
  document.querySelectorAll('.mc-states button').forEach(b=>b.classList.toggle('on',b.dataset.state===t));
  /* 「延迟快照」徽章只由 renderSide 按 MC_META.stale 控制（单一来源）；
     此处若再按 dataState 写一次，会把错误态错误地标成「延迟快照」。 */
  if(t==='loading'){let s='';for(let i=0;i<64;i++)s+='<i style="animation-delay:'+(i%8)*.12+'s"></i>';
    /* 一次请求取整市场，没有可报的百分比 —— 不显示伪造进度，只说明正在做什么 */
    el.innerHTML='<div class="mc-skel">'+s+'</div><h3>正在拉取全市场行情…</h3><p>方块面积代表规模，颜色代表涨跌幅；先选战场，再谈交易。</p>';}
  else if(t==='empty')el.innerHTML='<h3>无匹配标的</h3><p>当前筛选条件下没有可见标的，请调整板块、方向或涨跌幅区间。若所有板块均为空，请稍后重试。</p><button id="S-empty-reset">重置筛选</button>';
  else if(t==='error')el.innerHTML='<h3 style="color:var(--warn)">行情获取失败</h3><p>'+esc((window.MC_META&&window.MC_META.error)||'接口未返回数据')+'。本页不展示演示数据，避免与实盘混淆。</p><button id="S-error-retry">重试</button>';
}
function renderHelp(){
  $('F-body').innerHTML='<h4 style="margin:0 0 8px;font-size:13px">鼠标操作</h4>'+
    [['滚轮','以光标为中心缩放画布'],['左键拖拽','缩放后平移画布；检视器浮动时可拖动标题栏移动'],['单击一级/二级标题','下钻到该分组'],['单击方块','打开检视器'],['双击方块','打开行情页（内嵌时跳工作台个股页）'],['悬浮方块','显示行情摘要与同分组排行']].map(x=>'<div class="mc-wl"><span style="width:110px">'+x[0]+'</span><span style="color:var(--dim)">'+x[1]+'</span></div>').join('')+
    '<h4 style="margin:16px 0 8px;font-size:13px">快捷键</h4>'+HOTKEYS.map(x=>'<div class="mc-wl">'+window.t('hk.'+x[0])+'<span style="margin-left:auto;color:var(--dim)">'+esc(hotkeyLabel(x[0]))+'</span></div>').join('');
}
/* 分享弹窗：真实导出当前画布（含底部水印），支持下载图片、复制图片、复制带参数链接 */
let shareBlob=null;
function renderShare(){
  const viewName=window.t('view.'+(VIEWS.find(v=>v[0]===STATE.view)||VIEWS[0])[0]);
  const url=mcShareUrl();
  shareBlob=null;
  $('G-body').innerHTML='<div class="mc-share-meta"><span>'+window.t('market.'+STATE.market)+' · '+metricLabel()+' · '+viewName+' · '+(STATE.settings.theme==='dark'?'暗黑':'明亮')+'</span><span class="wm num">'+esc(mcWatermarkText())+'</span></div>'+
    '<div class="mc-share-preview" id="G-preview"><span>正在生成截图…</span></div>'+
    '<div class="mc-share-btns"><button id="G-png" class="primary">下载图片</button><button id="G-copy">复制图片</button><button id="G-link">复制链接</button></div>'+
    '<p style="font-size:10px;color:var(--faint);margin:10px 0 0">截图为当前画布并带底部水印；链接打开后恢复当前市场、视图、面积口径、周期与下钻分组。</p>';
  const box=$('G-preview');
  if(typeof mcCaptureImage!=='function'){box.innerHTML='<span>截图功能不可用</span>';return;}
  mcCaptureImage(function(blob){
    if(!box)return;
    if(!blob){box.innerHTML='<span>截图生成失败，请关闭后重试</span>';return;}
    shareBlob=blob;
    box.innerHTML='';
    const img=new Image();
    img.alt='大盘云图截图预览';
    img.onload=function(){box.innerHTML='';box.appendChild(img);};
    img.src=URL.createObjectURL(blob);
  });
}
function copyText(text){
  if(navigator.clipboard&&navigator.clipboard.writeText){return navigator.clipboard.writeText(text);}
  return new Promise(function(resolve,reject){
    const area=document.createElement('textarea');
    area.value=text;area.style.position='fixed';area.style.opacity='0';
    document.body.appendChild(area);area.select();
    const ok=document.execCommand&&document.execCommand('copy');
    area.remove();
    if(ok)resolve();else reject(new Error('copy failed'));
  });
}
function toastMsg(msg){const t=$('H-toast');t.innerHTML='<button class="x" id="H-close">×</button><b>提示</b><p style="margin:8px 0 0">'+esc(msg)+'</p>';t.classList.add('on');}
