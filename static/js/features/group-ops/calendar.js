let calDate=TODAY,calView='month',weekOffset=0,calSource='';
function iso(x){return x.toISOString().slice(0,10)}
function dayDelta(d,n){const x=new Date(d+'T00:00Z');x.setUTCDate(x.getUTCDate()+n);return iso(x)}
function monday(d){return dayDelta(d,-((new Date(d+'T00:00Z').getUTCDay()+6)%7))}

const calLabels={task:'任务',ops:'运营',activity:'活动',special:'特殊节点',urgent:'紧急任务',other:'其他'};
const calKinds=new Set();
const calTypeMap=new Map([
 ['任务规划','task'],['问卷调研','task'],['体验测试','task'],['长期反馈','task'],['访谈','task'],
 ['运营事务','ops'],['内部排期','ops'],['Internal Task','ops'],['运营','ops'],
 ['奖励发放','ops'],['信息更新','ops'],['招募入群','ops'],['成员更替','ops'],
 ['活动规划','activity'],['社群活动','activity'],['版本节点','special'],['节假日','special'],
 ['版本&假日节点','special'],['特殊节点','special'],['假期','special'],['版本','special'],
 ['紧急需求','urgent'],['临时需求','urgent']
]);
function calendarKind(t){
 if(t.sourceKind)return t.urgent?'urgent':t.sourceKind;
 if(t.urgent||t.kind==='urgent')return 'urgent';
 if(calTypeMap.has(t.type))return calTypeMap.get(t.type);
 const title=t.title||'';
 if(/假期|节假日|放假|休假|holiday|版本节点|全服上线/i.test(title))return 'special';
 if(/团建|组队赛|team\s*building|5v5|社群活动/i.test(title))return 'activity';
 if(/运营|奖励(?:整理|结算)/.test(title)||operationsCategory(t)!=='其他运营')return 'ops';
 if(/任务|调研|测试|问卷|调访|反馈|survey|task/i.test(title))return 'task';
 return 'other';
}
const colorOf=t=>`var(--cal-${calendarKind(t)})`;

function calEntries(){
 const plans=sourcePlans(),imported=sourceEvents(plans),book=page==='calendar'?calSource:'';
 const filter=book==='platform'||sourceBooks(imported).has(book)?book:'';
 const entries=[];
 if(!filter||filter==='platform'){
  for(const item of db.calendarItems||[]){
   if(!linkedPlan(item)&&!item.cancelled&&(item.start||item.end)&&(!item.groups.length||item.groups.some(scopeOK))){
    entries.push({...item,kind:item.urgent?'urgent':item.kind,start:item.start||item.end,end:item.end||item.start,plan:true,origin:'平台排期'});
   }
  }
  for(const raw of db.tasks){
   if(raw.deleted)continue;
   const t=raw.archive?scheduledSource(raw,plans):raw;
   if(scope!=='all'&&(t.archive||t.groups.length)&&!t.groups.some(scopeOK))continue;
   if(t.start||t.end)entries.push({...t,start:t.start||t.end,end:t.end||t.start,kind:calendarKind(t)});
   if(t.archive)continue;
   for(const [day,name] of [[t.remind,'提醒'],[t.payout,'发奖']]){
    if(day)entries.push({...t,title:name+' · '+t.title,start:day,end:day,kind:'ops',milestone:name});
   }
  }
 }
 for(const t of imported)if(!filter||filter===t.src)entries.push({...t,kind:calendarKind(t)});
 return entries;
}
function calVisible(entries){
 return calKinds.size?entries.filter(t=>calKinds.has(t.kind)||(t.kind==='urgent'&&calKinds.has('task'))):entries;
}
function toggleCalKind(kind){
 if(kind==='all')calKinds.clear();
 else if(calKinds.has(kind))calKinds.delete(kind);
 else calKinds.add(kind);
 render();
 document.querySelector(`.cal-legend [data-kind="${kind}"]`)?.focus({preventScroll:true});
}
function calLegend(entries){
 const types=new Set(['task','ops','activity','special',...calKinds,...entries.map(t=>t.kind)]);
 return `<div class="cal-legend" role="group" aria-label="筛选排期类型，可多选">
  <button data-kind="all" aria-pressed="${!calKinds.size}" onclick="toggleCalKind('all')">全部</button>
  ${Object.entries(calLabels).filter(([k])=>types.has(k)).map(([k,label])=>
   `<button data-kind="${k}" aria-pressed="${calKinds.has(k)}" onclick="toggleCalKind('${k}')"
    title="${k==='special'?'特殊节点包括版本、节假日等':'筛选'+label}，可多选"><i></i>${label}</button>`).join('')}</div>`;
}
// Every scheduling surface uses the same action for the same record.
function calEditable(t){
 return t.calendar||t.archive||t.plan||t.status==='待发布';
}
function calOpen(t){
 const id=JSON.stringify(t.id);
 if(t.archive||t.calendar)return `editSourcePlan(${id},${!!t.archive})`;
 if(t.plan)return `editCalendarItem('',${id})`;
 return calEditable(t)?`tskEdit(${id})`:`openTask(${id})`;
}
function calText(t){
 const dates=t.start===t.end?t.start:`${t.start} – ${t.end}`;
 return `${calLabels[t.kind]} · ${t.title}　${dates}　${t.origin||(t.archive?'历史排期':'平台任务')}`;
}
function dayEvents(d){
 return calVisible(calEntries()).filter(t=>t.start<=d&&d<=t.end).map(t=>[t,calLabels[t.kind]]);
}
function calItemContent(t,label){
 return `<span class="cal-item-type">${e(label)}</span><span class="grow"><b>${e(t.title)}</b>
  <small>${e(t.start)}${t.end!==t.start?' – '+e(t.end):''}　${e(t.plan?groupNames(t.groups):t.origin||groupNames(t.groups))}</small></span>`;
}
function calRows(events){
 return events.length?`<div class="stack cal-daily">${events.map(([t,label])=>`
  <button class="cal-item" data-kind="${t.kind}" onclick="${e(calOpen(t))}">
   ${calItemContent(t,label)}${icon('right',16)}
  </button>`).join('')}</div>`:empty('这天没有安排');
}
function dayDetail(d){
 drawer(`${d} · 当日安排`,calRows(dayEvents(d)),btn('新建任务',`newTask('${d}')`)+btn('添加排期',`editCalendarItem('${d}')`,'primary','plus'),580);
}

// Clip each event to its Monday–Sunday row, keeping its original dates and id.
function calWeekLayout(entries,start,limit){
 const days=Array.from({length:7},(_,i)=>dayDelta(start,i)),last=days.at(-1);
 const lanes=[],segments=[],hidden=days.map(()=>0);
 // Keep the source's order among items starting on the same day, even when
 // a longer item would otherwise take the last visible lane.
 const items=entries.filter(t=>t.start<=last&&t.end>=start).sort((a,b)=>
  a.start.localeCompare(b.start)||Number(!!a.archive)-Number(!!b.archive));
 for(const item of items){
  const first=item.start<start?0:days.indexOf(item.start);
  const end=item.end>last?days.length-1:days.indexOf(item.end);
  if(first<0||end<first)continue;
  let lane=lanes.findIndex(tail=>tail<first);
  if(lane===-1)lane=lanes.length;
  lanes[lane]=end;
  if(lane<limit)segments.push({item,first,end,lane});
  else for(let i=first;i<=end;i++)hidden[i]++;
 }
 return {days,segments,hidden,depth:Math.min(limit,lanes.length)};
}
const calMonthMaxRows=5;
function calWeek(start,entries,view,layout,capacity=calMonthMaxRows+1){
 const mini=view==='mini',month=view==='month';
 const limit=month?Math.min(capacity,calMonthMaxRows):Infinity;
 const {days,segments,hidden,depth}=layout||calWeekLayout(entries,start,limit);
 const overflow=hidden.some(Boolean),moreRows=days.map(()=>2);
 const rows=month?(overflow?capacity:limit):Math.max(depth,mini?homeRows:5),slots=[];
 const dates=days.map((d,i)=>{
  const number=Number(d.slice(8)),showMonth=d.endsWith('-01')||(!month&&!i);
  const label=mini?`<small>周${'一二三四五六日'[i]}</small><span>${d.endsWith('-01')?Number(d.slice(5,7))+'/':''}${number}</span>`:
   showMonth?`<span class="cal-long-date">${Number(d.slice(5,7))}月${number}日</span><span class="cal-short-date">${Number(d.slice(5,7))}/${number}</span>`:`<span>${number}</span>`;
  const shade=mini?` cal-column${i>4?' weekend':''}${d===TODAY?' current':''}`:i>4?' weekend':'';
  const slot=`<button class="cal-slot${shade}" style="grid-column:${i+1}" data-day="${d}" tabindex="-1"
   aria-label="在 ${d} 添加排期" onclick="editCalendarItem('${d}')"></button>`;
  if(mini)slots.push(slot);
  return `${mini?'':slot}
   <button class="cal-date${d===TODAY?' is-today':''}${month&&d.slice(0,7)!==calDate.slice(0,7)?' outside':''}"
   style="grid-column:${i+1}" data-date="${d}" aria-label="${d}，添加排期" title="添加排期" ${d===TODAY?'aria-current="date"':''}
   onclick="editCalendarItem('${d}')">${label}${icon('plus',14)}</button>`;
 }).join('');
 const bars=segments.map(({item:t,first,end,lane})=>{
  if(overflow){
   // Free the last slot only where a hint would overlap a bar. Keep multi-day bars whole.
   if(lane===rows-1&&hidden.slice(first,end+1).some(Boolean)){
    for(let i=first;i<=end;i++)hidden[i]++;
    return '';
   }
   for(let i=first;i<=end;i++)moreRows[i]=Math.max(moreRows[i],lane+3);
  }
  const title=e(calText(t)),left=t.start<days[0],right=t.end>days.at(-1);
  return `<button class="cal-bar${left?' continued':''}${right?' continues':''}" data-kind="${t.kind}"
   data-id="${e(t.id)}" data-start="${e(t.start)}" data-end="${e(t.end)}"
   style="grid-column:${first+1}/${end+2};grid-row:${lane+(mini?1:2)}" title="${title}" aria-label="${title}"
   onclick="${e(calOpen(t))}"><span>${e(t.title)}</span></button>`;
 }).join('');
 if(mini)return `<div class="cal-week" data-week="${start}">
  <div class="home-week-head">${dates}</div>
  <div class="home-week-events" style="--rows:${rows}" aria-label="${start} 当周排期">${slots.join('')}${bars}</div>
 </div>`;
 const rest=hidden.map((n,i)=>n?`<button class="cal-more" style="grid-column:${i+1};grid-row:${moreRows[i]}"
   aria-label="${days[i]} 还有 ${n} 项，查看当天全部安排" title="查看当天全部安排"
   onclick="dayDetail('${days[i]}')"><span>还有 </span>${n} 项</button>`:'').join('');
 return `<div class="cal-week" data-week="${start}" style="--rows:${rows}">${dates}${bars}${rest}</div>`;
}
function calGrid(first,weeks,view,entries){
 const header=`<div class="cal-weekdays">${Array.from('一二三四五六日',s=>`<span>周${s}</span>`).join('')}</div>`;
 return `<div class="cal-grid" style="--weeks:${weeks}">${header}
  ${Array.from({length:weeks},(_,i)=>calWeek(dayDelta(first,i*7),entries,view)).join('')}</div>`;
}
function shiftCal(n){
 if(calView==='month'){
  const x=new Date(calDate.slice(0,7)+'-01T00:00Z');
  x.setUTCMonth(x.getUTCMonth()+n);calDate=iso(x);
 }else calDate=dayDelta(calDate,n*(calView==='week'?7:1));
 render();
}
function calPeriod(first,last){
 return first.slice(0,4)===last.slice(0,4)?`${dateMD(first)} – ${dateMD(last)}`:`${first} – ${last}`;
}
function homeShowSchedule(first,end){
 const events=calVisible(calEntries()).filter(t=>t.start<=end&&t.end>=first)
  .sort((a,b)=>a.start.localeCompare(b.start)).map(t=>[t,calLabels[t.kind]]);
 drawer('双周排期 · '+calPeriod(first,end),calRows(events),'',620);
}
function weekPanel(sel,mini=false){
 const first=monday(sel),weeks=mini?2:1,end=dayDelta(first,7*weeks-1);
 const entries=calEntries().filter(x=>x.start<=end&&x.end>=first);
 const visible=calVisible(entries);
 if(!mini)return calGrid(first,weeks,'week',visible);
 const layouts=[first,dayDelta(first,7)].map(d=>calWeekLayout(visible,d,Infinity));
 const extra=layouts.reduce((n,row)=>n+Math.max(0,row.depth-homeRows),0);
 return `<div class="card cal-panel cal-mini agenda">
  <div class="between blockHead">
   <div class="row home-week-title">
    <button class="jump" onclick="calSource='';calDate='${sel}';calView='week';go('calendar')">双周排期${icon('right',16)}</button>
    ${homeMore(extra,`homeShowSchedule('${first}','${end}')`,'行')}
   </div>
   ${calLegend(entries)}
   <div class="row wkNav">${ib('left','weekOffset--;render()','上一周')}
   <button title="回到本周" onclick="weekOffset=0;render()">${calPeriod(first,end)}</button>${ib('right','weekOffset++;render()','下一周')}
   ${ib('plus',`editCalendarItem('${sel}')`,'添加排期')}</div>
  </div>
  <div class="cal-grid">${layouts.map(row=>calWeek(row.days[0],visible,'mini',row)).join('')}</div>
  ${!visible.length&&calKinds.size?'<div class="cal-empty">这两周没有符合筛选的排期</div>':''}</div>`;
}
// Measure the mounted grid, so resizing or wrapping a toolbar cannot clip a row.
const calMonthObserver=new ResizeObserver((changes,observer)=>{
 for(const {target:grid} of changes){
  if(!grid.isConnected){observer.unobserve(grid);continue}
  const first=grid.querySelector('.cal-week');
  const room=first.clientHeight-first.querySelector('.cal-date').offsetHeight-parseFloat(getComputedStyle(first).paddingBottom);
  const capacity=Math.min(calMonthMaxRows+1,Math.max(2,Math.floor(room/19)));
  if(Number(grid.dataset.capacity||calMonthMaxRows+1)===capacity)continue;
  grid.dataset.capacity=capacity;
  const visible=calVisible(calEntries());
  for(const week of grid.querySelectorAll('.cal-week')){
   week.outerHTML=calWeek(week.dataset.week,visible,'month',null,capacity);
  }
 }
});
function monthPanel(entries){
 const month=calDate.slice(0,7)+'-01',first=monday(month);
 const next=new Date(month+'T00:00Z');next.setUTCMonth(next.getUTCMonth()+1);
 const weeks=Math.ceil((next-Date.parse(first+'T00:00Z'))/(7*86400000));
 queueMicrotask(()=>{
  const grid=document.querySelector('.cal-month .cal-grid');
  if(grid)calMonthObserver.observe(grid);
 });
 return calGrid(first,weeks,'month',entries);
}
function changeCalSource(value){
 calSource=value;render();opsLocation();
}
function calendarPage(){
 const books=sourceBooks(sourceEvents());
 if(calSource!=='platform'&&!books.has(calSource))calSource='';
 const filter=books.size?`<select aria-label="排期来源" onchange="changeCalSource(this.value)">
  ${Array.from([['','全部排期'],['platform','平台排期与任务'],...books],([id,label])=>
   `<option value="${e(id)}" ${id===calSource?'selected':''}>${e(label)}</option>`).join('')}</select>`:'';
 const month=calView==='month',week=calView==='week',unit=month?'个月':week?'周':'天';
 const period=month?`${calDate.slice(0,4)}年${Number(calDate.slice(5,7))}月`:week?calPeriod(monday(calDate),dayDelta(monday(calDate),6)):calDate;
 const entries=calEntries();
 const controls=`<div class="row cal-nav">${btn('今天','calDate=TODAY;render()','small')}
  ${ib('left','shiftCal(-1)','上一'+unit)}<h2>${period}</h2>${ib('right','shiftCal(1)','下一'+unit)}</div>`;
 const toggle=`<div class="seg" role="group" aria-label="日历视图">${[['day','日'],['week','周'],['month','月']].map(([k,s])=>
  `<button class="${calView===k?'active':''}" aria-pressed="${calView===k}" onclick="calView='${k}';render()">${s}</button>`).join('')}</div>`;
 const unscheduled=pendingPlans().length;
 return heading('任务日历','',filter+(unscheduled?btn('未排期 · '+unscheduled,'showPendingPlans()'):'')+sourceBtn()+btn('新建任务','newTask()')+btn('添加排期',`editCalendarItem('${calDate}')`,'primary','plus'))+
  `<div class="card cal-panel cal-full cal-${week?'week-view':calView}"><div class="cal-toolbar">${controls}${calLegend(entries)}${toggle}</div>
   ${month?monthPanel(calVisible(entries)):week?weekPanel(calDate):calRows(dayEvents(calDate))+
    `<button class="cal-day-add" onclick="editCalendarItem('${calDate}')">${icon('plus',15)} 在这一天添加排期</button>`}</div>`;
}
