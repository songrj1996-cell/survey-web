// 首页与列表共用日历的有效日期和群组。提醒、预计发放是任务的附属日期，不能再算一项。
const itemKinds=['task','ops','activity','special','other'];
const itemCategories=['奖励发放','信息更新','招募入群','成员更替','其他运营'];
const itemTimes=['全部时间','今日在办','今天截止','未开始','已结束','未排期'];
let itemPageSize=12;
let itemKind='',itemTime='全部时间',itemCategory='',itemSubset='',tskQuery='',tskOffset=0;

function operationsCategory(t){
 if(t.sourceKind==='ops'&&itemCategories.includes(t.opsCategory))return t.opsCategory;
 // 平台排期以运营分类为准。旧排期与导入记录保留原文，只在查看时识别分类。
 if(!t.calendar&&itemCategories.includes(t.line))return t.line;
 const text=[t.type,t.title].join(' ');
 if(/发奖|(?:发放|派发)奖励|奖励.{0,8}(?:发放|派发)|reward.*(?:issue|send|distribut|payout)/i.test(text))return '奖励发放';
 if(/(?:资料|信息|名单|数据).{0,6}(?:更新|收集|核对|维护|同步)|更新.{0,6}(?:资料|信息|名单|数据)|(?:profile|info).*update/i.test(text))return '信息更新';
 if(/更替|清退|轮换|换人|移出群|成员替换|rotation/i.test(text))return '成员更替';
 if(/招募|招人|招新|补招|入群|进群|补员|(?:成员|批次)筛选|recruit|onboard/i.test(text))return '招募入群';
 return '其他运营';
}
function itemState(t){
 if(t.archive||t.status==='已完成')return '已结束';
 if(!rpValidDate(t.start)||!rpValidDate(t.end)||t.start>t.end)return '未排期';
 if(t.end<TODAY)return '已结束';
 return t.start>TODAY?'未开始':'今日在办';
}
function itemRows(){
 const entries=calEntries().filter(t=>!t.milestone);
 return entries.concat(pendingPlans()).map(t=>{
  const kind=t.kind||calendarKind(t);
  return {...t,kind:kind==='urgent'?'task':kind,urgent:kind==='urgent'||!!t.urgent,
   category:kind==='ops'?operationsCategory(t):t.type||'',timing:itemState(t)};
 });
}
function itemOrder(a,b){
 if(a.timing!==b.timing)return itemTimes.indexOf(a.timing)-itemTimes.indexOf(b.timing);
 if(a.timing==='未开始')return a.start.localeCompare(b.start);
 if(a.timing==='已结束')return (b.end||'').localeCompare(a.end||'');
 return (a.end||'').localeCompare(b.end||'');
}
function itemReminder(t){
 const diff=date=>(Date.parse(date)-Date.parse(TODAY))/86400000;
 let text=t.timing,tone='',glyph='';
 if(t.timing==='今日在办'){
  const todayAction=t.kind==='ops'&&t.start===TODAY&&({
   奖励发放:['今天发奖','gift'],信息更新:['今天更新','refresh'],
   招募入群:['今天招募','adduser'],成员更替:['今天更替','refresh']
  })[t.category];
  [text,glyph]=todayAction||[t.end===TODAY?'今天截止':`还剩 ${diff(t.end)} 天`,'clock'];
  tone=todayAction||t.end===TODAY?'due':'active';
 }else if(t.timing==='未开始'){
  text=diff(t.start)===1?'明天开始':diff(t.start)+' 天后开始';
 }
 return `<span class="item-reminder ${tone}">${glyph?icon(glyph,14):''}${text}</span>`;
}
function itemGroups(t,short=false){
 const names=groupNames(t.groups);
 if(!names)return t.calendar?'未指定子群':'未指定群组';
 if(t.groups.length===groups.length)return '全部群组';
 if(t.groups.includes('g1')&&t.groups.includes('g2')){
  if(t.groups.length===2)return 'Discord 两群';
  if(t.groups.length===3&&t.groups.includes('wa'))return 'UE 三群';
 }
 if(short&&t.groups.length>1)return t.groups.length+' 个群组';
 return short?e(names):tskGroups(t);
}
function itemTypeLabel(t){
 return t.urgent?'紧急任务':calLabels[t.kind];
}
function itemMeta(t){
 const source=t.archive?'历史排期':t.calendar?'飞书排期':'平台新建';
 const fields=[t.category,t.kind==='task'?t.line:'',source];
 return [...new Set(fields.filter(Boolean))].join(' · ');
}
function resetItems(time='全部时间',subset=''){
 itemTime=time;itemSubset=subset;itemKind='';itemCategory='';tskQuery='';tskOffset=0;
}
function showItems(time,subset){
 resetItems(time,subset);go('tasks');
}
function revealNewItem(t){
 resetItems();
 if(t.groups.length&&!t.groups.some(scopeOK))return;
 const index=itemRows().sort(itemOrder).findIndex(row=>row.id===t.id);
 if(index>=0)tskOffset=index;
}
function newItem(){
 const kind=page==='tasks'&&itemKind||'task';
 const type=kind==='task'&&itemCategory||'问卷调研';
 beginPlan({title:'',type,kind,groups:scope==='all'?[]:scopeIds(),start:'',end:'',
  line:kind==='ops'?itemCategory:''});
}
// Measure the available space, independent of the number of rows on the last page.
const itemSizer=new ResizeObserver(fitItemPage);
function fitItemPage(){
 const frame=byId('item-frame');
 if(!frame)return itemSizer.disconnect();
 const desktop=matchMedia('(min-width:961px)').matches;
 const height=selector=>frame.querySelector(selector).getBoundingClientRect().height;
 const room=desktop?frame.getBoundingClientRect().height-height('.tsk-tools')-height('thead')-height('.tsk-footer')-2:0;
 const size=desktop?Math.max(6,Math.floor(room/48)):12;
 frame.style.setProperty('--item-row',Math.max(48,room/size)+'px');
 if(itemPageSize!==size){
  itemPageSize=size;
  tskRefresh(tskOffset);
 }
}
function watchItemPage(){
 itemSizer.disconnect();
 const frame=byId('item-frame');
 if(!frame)return;
 itemSizer.observe(frame);
 itemSizer.observe(frame.querySelector('.tsk-tools'));
 fitItemPage();
}
function tasksPage(){
 queueMicrotask(watchItemPage);
 const {tabs,times,body}=tskResults();
 const ops=itemKind==='ops';
 const options=ops?itemCategories:tskTypes.filter(t=>!['社群活动','运营事务'].includes(t));
 const sub=ops||itemKind==='task'?`<select aria-label="${ops?'运营分类':'任务类型'}" onchange="itemCategory=this.value;tskRefresh()">
  <option value="">${ops?'全部运营':'全部任务类型'}</option>${tskOptions(options,itemCategory)}</select>`:'';
 const actions=sourceBtn()+btn('参与总表','matrix()','','users')+btn('排期日历',"go('calendar')",'','calendar')+btn('新建事项','newItem()','primary','plus');
 return heading('运营事项','按排期查看各群的任务、运营、活动和特殊节点。',actions)+
  `<div id="item-frame"><div class="card tsk-index">
   <div class="tsk-tools">
    <div class="tabs tsk-tabs" id="tsk-tabs" role="group" aria-label="事项类型">${tabs}</div>
    <div class="tsk-filters">
     <div class="item-times" id="tsk-times" role="group" aria-label="时间筛选">${times}</div>
     ${itemSubset?btn(itemSubset+' ×',"showItems()",'small link item-subset'):''}
     ${sub}
     <label class="item-search">${icon('search',15)}<input type="search" class="tsk-find" placeholder="搜索事项、负责人" aria-label="搜索事项、负责人" value="${e(tskQuery)}" oninput="tskQuery=this.value;tskRefresh()"></label>
    </div>
   </div>
   <div id="tsk-results">${body}</div>
  </div></div>`;
}
function tskSet(kind){
 itemKind=kind;itemCategory='';tskOffset=0;render();
 tskEl('tabs').querySelector('[aria-pressed=true]')?.focus({preventScroll:true});
}
function tskRefresh(off=0){
 tskOffset=off;
 const {tabs,times,body}=tskResults();
 tskEl('tabs').innerHTML=tabs;
 tskEl('times').innerHTML=times;
 tskEl('results').innerHTML=body;
}
function itemSetTime(time){
 itemTime=time;tskRefresh();
 tskEl('times').querySelector('[aria-pressed=true]')?.focus({preventScroll:true});
}
function itemMatchesTime(t,f){
 if(f==='今天截止')return t.timing==='今日在办'&&t.end===TODAY;
 return f==='全部时间'||t.timing===f;
}
function itemRow(t){
 const label=itemTypeLabel(t),meta=itemMeta(t),open=calOpen(t);
 const edit=calEditable(t);
 const action=btn(edit?'编辑':'查看','event.stopPropagation();'+open,edit?'small link item-edit':'small link');
 const valid=rpValidDate(t.start)&&rpValidDate(t.end)&&t.start<=t.end;
 const dates=!valid?'—':[...new Set([t.start,t.end])].map((day,i)=>{
  const year=i?t.start.slice(0,4):TODAY.slice(0,4);
  return day.startsWith(year)?dateMD(day):day.replaceAll('-','/');
 }).join(' – ');
 return `<tr class="clickable" onclick="${e(open)}">
  <td><button type="button" class="tsk-name strong" title="${e(t.title)}">${e(t.title)}</button><div class="hint tsk-sub" title="${e(meta)}">${e(meta)}</div></td>
  <td><span class="item-tag" data-kind="${e(t.kind)}">${e(label)}</span></td>
  <td title="${e(groupNames(t.groups))}">${itemGroups(t)}</td>
  <td title="${e([t.start,t.end].filter(Boolean).join(' 至 '))}">${e(dates)}</td>
  <td title="${e(t.owner)}">${e(t.owner||'—')}</td>
  <td>${itemReminder(t)}</td><td>${action}</td>
 </tr>`;
}
function tskResults(){
 const base=itemRows().filter(t=>{
  if(itemSubset==='历史排期'&&!t.archive)return false;
  if(itemSubset==='待发布'&&!itemPending(t))return false;
  return !tskQuery||tskHas([t.title,t.line,t.owner,t.category,groupNames(t.groups),t.id].join(' '),tskQuery);
 });
 const atTime=base.filter(t=>itemMatchesTime(t,itemTime));
 const ofType=base.filter(t=>(!itemKind||itemKind===t.kind)&&(!itemCategory||itemCategory===t.category));
 const list=ofType.filter(t=>itemMatchesTime(t,itemTime)).sort(itemOrder);
 const tabs=['',...itemKinds].map(k=>{
  const count=k?atTime.filter(t=>t.kind===k).length:atTime.length;
  return `<button class="${k===itemKind?'active':''}" aria-pressed="${k===itemKind}" data-kind="${k}" onclick="tskSet('${k}')">${k?'<i></i>':''}${calLabels[k]||'全部'} <span>${count}</span></button>`;
 }).join('');
 const times=itemTimes.map(f=>{
  const count=ofType.filter(t=>itemMatchesTime(t,f)).length;
  if(f==='未排期'&&!count&&itemTime!==f)return '';
  return `<button aria-pressed="${f===itemTime}" onclick="itemSetTime('${f}')">${f}${f==='今日在办'?` <small>${count}</small>`:''}</button>`;
 }).join('');
 const size=itemPageSize;
 // Keep the anchored item on screen if resizing or wrapping the filters changes the page size.
 if(tskOffset>=list.length)tskOffset=Math.max(0,list.length-1);
 const offset=Math.floor(tskOffset/size)*size;
 const rows=list.slice(offset,offset+size).map(itemRow).join('');
 const body=`<div class="table-wrap"><table aria-label="运营事项">
   <thead><tr><th>事项名称</th><th>类型</th><th>目标群组</th><th>起止日期</th><th>负责人</th><th>时间提醒</th><th>操作</th></tr></thead>
   <tbody>${rows}</tbody></table>
   ${list.length?'':empty('没有符合条件的事项')+`<div class="tsk-center">${btn('清除筛选','showItems()','small')}</div>`}</div>
  <div class="between tsk-footer"><span class="hint" aria-live="polite">共 ${fmt(list.length)} 项　·　今天 ${e(TODAY)}</span>
   ${list.length>size?`<div class="row">${offset?btn('上一页',`tskRefresh(${offset-size})`,'small','left'):''}<span class="small">${1+offset/size} / ${Math.ceil(list.length/size)}</span>${offset+size<list.length?btn('下一页',`tskRefresh(${offset+size})`,'small','right'):''}</div>`:''}
  </div>`;
 return {tabs,times,body};
}
function itemPending(t){
 const end=t.end||t.start;
 return !t.archive&&!t.calendar&&!t.plan&&t.status==='待发布'&&(!end||end>=TODAY);
}
