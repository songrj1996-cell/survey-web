// Derive the original start before applying any platform-only change to the deadline.
function sourcePeriod(row){
 const end=row.deadline?.slice(0,10)||row.end;
 const explicit=row.fromAt?.slice(0,10)||(row.start!==end?row.start:'');
 // Group Plan and Hero use the creation field as the start, including for all-day events.
 const candidate=explicit||row.created?.slice(0,10)||row.start;
 const valid=rpValidDate(candidate)&&candidate<=end;
 return {start:valid?candidate:end,end,invalidRange:!!candidate&&!valid};
}
// A linked platform schedule uses the same calendar schema and revision checks as
// a new one. Only the merged view is rendered, with the original id and source.
const sourcePlanId=raw=>raw.archive?'EVT_HIST_'+raw.id:'EVT_'+raw.id;
const linkedPlan=row=>/^EVT_(CAL|HIST)_/.test(row.id);
function sourcePlans(){
 return new Map((db.calendarItems||[]).filter(t=>linkedPlan(t)&&!t.cancelled).map(t=>[t.id,t]));
}
function scheduledSource(raw,plans=sourcePlans()){
 const edit=plans.get(sourcePlanId(raw));
 const x=raw.archive?{...raw}:{...raw,...sourcePeriod(raw),calendar:true};
 if(!raw.archive){
  x.groups=db.agendaGroups?.[raw.id]??raw.groups;
  x.end=db.agendaDeadlines?.[raw.id]??x.end;
 }
 x.title||='未填写标题';
 if(!edit)return x;
 const {title,groups,start,end,kind,owner,requesterId='',note,line,urgent}=edit;
 const initial=calendarKind({...raw,title});
 const same=initial===(kind==='task'&&urgent?'urgent':kind);
 const type=kind==='task'&&line?line:same&&raw.type?raw.type:calLabels[kind];
 return {...x,title,groups,start,end,owner,requesterId,type,urgent:kind==='task'&&!!urgent,
  line:kind==='task'?raw.line||'':'',sourceKind:kind,opsCategory:kind==='ops'?line:'',
  detail:note||(raw.detail?.length>4000?raw.detail:''),invalidRange:false};
}
function sourceEvents(plans=sourcePlans()){
 return (db.agenda||[]).map(raw=>scheduledSource(raw,plans)).filter(x=>scope==='all'||x.groups.some(scopeOK));
}
function sourceBooks(rows){
 return new Map(rows.map(x=>[x.src,x.origin]));
}
function sourceGroups(x){
 return x.groups.length?x.groups.map(groupTag).join(' '):pill('UE · 未指定子群');
}
function sourceBtn(){
 return db.agenda?.length?btn('多维表排期 · '+sourceEvents().length,'showSourcePlan()','','calendar'):'';
}
function sourceJump(date,source){
 if(calSource&&calSource!==source)calSource=source;
 calDate=date;calView='week';weekOffset=0;go('calendar');
}
function showSourcePlan(){
 const books=sourceBooks(sourceEvents());
 const rows=`<div class="stack">
  <div class="row"><input class="grow" type="search" aria-label="搜索多维表排期" id="agendaQuery" placeholder="按标题、日期或类型搜索" oninput="showSourceRows()">
   <select id="agendaBook" aria-label="多维表来源" onchange="showSourceRows()"><option value="">全部来源</option>
   ${Array.from(books,([k,v])=>`<option value="${e(k)}" ${page==='calendar'&&calSource===k?'selected':''}>${e(v)}</option>`).join('')}</select>
  </div>
  <p class="hint">按平台调整后的日期展示，未调整时沿用原表日期。UE 未指定子群的安排只在全部群组下展示。</p>
  <div id="agendaRows"></div></div>`;
 drawer('多维表排期',rows,btn('关闭','closeDrawer()'),820);showSourceRows();
}
function showSourceRows(n=0){
 const q=byId('agendaQuery').value.trim().toLowerCase(),book=byId('agendaBook').value;
 const rows=sourceEvents().filter(x=>(!book||book===x.src)&&[x.title,x.start,x.end,x.type,x.owner,x.opsCategory,x.origin,x.detail].join(' ').toLowerCase().includes(q))
  .sort((a,b)=>b.start.localeCompare(a.start));
 byId('agendaRows').innerHTML=`<div class="between"><span class="hint">共 ${rows.length} 条</span><div class="row">
  ${n?btn('上一页',`showSourceRows(${n-15})`,'small'):''}${rows.length>n+15?btn('下一页',`showSourceRows(${n+15})`,'small'):''}
  </div></div><div class="stack cal-records">
  ${rows.length?rows.slice(n,n+15).map(x=>`<button class="card pad stack" onclick="${e(calOpen(x))}">
    <div class="between"><span>${e(x.start)}${x.end!==x.start?' 至 '+e(x.end):''}</span><small class="muted">${e(x.origin)}</small></div>
    <b>${e(x.title)}</b><div class="row">${sourceGroups(x)}${x.type?pill(x.type,'purple'):''}</div>
   </button>`).join(''):empty('没有匹配的排期')}</div>`;
}
