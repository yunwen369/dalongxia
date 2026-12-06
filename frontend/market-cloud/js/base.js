/* =====================================================================
   大盘云图页面基础常量与取整辅助（全局作用域，须最先加载）
   ---------------------------------------------------------------------
   本文件只承载「页面配置」与「纯函数工具」，不含任何行情数值：
   - MARKETS  各市场的展示配置（标签 / 默认面积口径 / 可选口径 / 色阶量程 / 单位）
   - VIEWS    A 股快捷视图（左栏视图行；成分类视图的口径由后端过滤）
   - ACCENTS / THEMES  设置页强调色与色板
   - DEMO_DATA 各市场标的的内存容器（启动时为空数组，由 data.js 用
     /api/market-cloud/overview 的真实快照填充；请求失败时清空并进入错误态）
   - P        保留 N 位小数的取整辅助（charts / canvasview / widgets 共用）

   历史：文件原名 data/demoData.js，内含固定种子的合成行情生成器；真实行情
   接入后生成器即被启动流程清空丢弃，属演示残留，已于 2026-12-06 清理并更名。
   ===================================================================== */
const P=(n,d=2)=>Number(n.toFixed(d));
const MARKETS={
 stock:{label:'股票',metric:'marketCapTotal',metrics:[['marketCapTotal','总市值'],['marketCapFloat','流通市值'],['turnover','成交额']],legend:4,unit:'亿元',view:true},
 etf:{label:'ETF',metric:'scale',metrics:[['scale','基金规模'],['turnover','成交额']],legend:4,unit:'亿元',view:false},
 convertible:{label:'可转债',metric:'scale',metrics:[['scale','发行规模'],['turnover','成交额']],legend:4,unit:'亿元',view:false},
 hk:{label:'港股',metric:'marketCapFloat',metrics:[['marketCapFloat','流通市值'],['marketCapTotal','总市值'],['turnover','成交额']],legend:10,unit:'亿港元',view:false}
};
const VIEWS=[['all','A股全图'],['sh','上证A股'],['sz','深证A股'],['hs300','沪深300'],['a500','中证A500'],['chinext','创业板'],['star','科创板'],['bj','北交所'],['watchlist','自选']];
const ACCENTS={green:'#2e9e6b',red:'#c0392b',blue:'#3b7dd8',purple:'#9B5181'};
const THEMES={classic:['#00B061','#FF4B4B'],soft:['#5cbd8e','#e77c7c'],lowSat:['#7f9c8c','#b08a8a'],highContrast:['#00d97a','#ff2b2b'],sunset:['#3aa17e','#e2603f'],aurora:['#12b8a6','#d94f70'],ink:['#5b7c6f','#9b4a4a']};
/* 各市场标的容器：仅作内存结构，初始恒为空，不预置任何演示数据 */
const DEMO_DATA={stock:[],etf:[],convertible:[],hk:[]};
