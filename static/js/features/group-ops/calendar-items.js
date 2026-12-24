// One editor for calendar plans and unpublished player tasks. Switching types
// keeps the other announcement and unsaved group choices in the editor only.
let planEdit;
function editCalendarItem(day,id=''){
 const item=(db.calendarItems||[]).find(t=>t.id===id&&!t.cancelled);
 if(id&&!item)return toast('这条排期已取消');
 const kind=item?.kind||calKinds.values().next().value||'task';
 const entry=item?structuredClone(item):{start:day,end:day,title:'',groups:scopeIds(),kind};
 if(kind==='urgent'){entry.kind='task';entry.urgent=true}
 beginPlan(entry,!!item);
}
function beginPlan(entry,calendarOnly=false){
 closeAll();
 const kind=entry.kind||(entry.type==='社群活动'?'activity':entry.id&&entry.type==='运营事务'?'ops':'task');
 planEdit={entry,kind,calendarOnly,alternate:{},
  assignee:kind==='task'?{}:{owner:entry.owner,requesterId:entry.requesterId},
  opsType:kind==='ops'?entry.line||'':'',specialGroups:kind==='special'?scopeIds():groups.map(g=>g.id)};
 if(kind!=='task'){entry.owner='';entry.line='';entry.requesterId=''}
 if(!entry.id&&kind==='special')entry.groups=groups.map(g=>g.id);
 if(!calendarOnly)tskInitPlan(entry,kind);
 renderPlan();
}
// Links to saved details and the calendar leave the editor without submitting it.
function guardPlanLinks(form,selector,session={}){
 const values=()=>JSON.stringify(Array.from(form.querySelectorAll('input,textarea,select,[data-kind][aria-pressed]'),
  el=>[el.id,el.value,el.checked,el.dataset.requester,el.getAttribute('aria-pressed')]));
 session.initialFields??=values();
 form.addEventListener('click',ev=>{
  if(!ev.target.closest(selector)||values()===session.initialFields)return;
  if(!confirm('有尚未保存的修改。确定放弃修改并离开编辑吗？')){
   ev.preventDefault();ev.stopPropagation();
  }
 },true);
}
function renderPlan(){
 const {entry:t,kind,calendarOnly}=planEdit;
 const playerKind=!calendarOnly&&['task','activity'].includes(kind),isTask=kind==='task',copy=isTask||kind==='activity';
 const option=(key,label)=>`<button type="button" data-kind="${key}" aria-pressed="${kind===key}" onclick="setPlanKind('${key}')"><i></i>${label}</button>`;
 const kinds=Object.entries(calLabels).filter(([k])=>k!=='urgent'&&(!t.id||calendarOnly||(kind==='ops'?k==='ops':['task','activity'].includes(k))));
 const dates=`<label class="field">开始日期<input type="date" id="cal-start" value="${e(t.start)}" onchange="syncPlanEnd()"></label>
  <label class="field">结束日期<input type="date" id="cal-end" value="${e(t.end)}" min="${e(t.start)}"></label>`;
 const assignment=isTask?planPersonField('cal-owner','业务需求人',t)+planLine(t.line):
  planPersonField('cal-assignee','负责人',planEdit.assignee)+
  (kind==='ops'?`<label class="field">运营分类<select id="cal-ops-type"><option value="">按标题识别</option>${tskOptions([...new Set([...itemCategories,planEdit.opsType])].filter(Boolean),planEdit.opsType)}</select></label>`:'');
 const typeName=calLabels[kind],unnamed='未命名'+typeName;
 const body=`<form id="cal-form" class="stack" novalidate onsubmit="event.preventDefault();saveCalendarItem()">
  <div class="cal-types" role="group" aria-label="排期类型">${kinds.map(x=>option(...x)).join('')}
   ${t.id&&!calendarOnly?btn('详情与发布',`closeModal();openTask(${JSON.stringify(t.id)})`,'link small entry-details','file'):''}
   <button type="button" class="ic entry-close" onclick="closeModal()" aria-label="关闭">${icon('close',18)}</button>
  </div>
  <div class="entry-subject">
   <input id="cal-title" aria-label="标题" placeholder="输入${kind==='other'?'':typeName}标题" maxlength="200" autocomplete="off" value="${e(t.title===unnamed?'':t.title)}">
   ${isTask?`<label class="entry-urgent"><input id="cal-urgent" type="checkbox" ${t.urgent?'checked':''}>紧急任务</label>`:''}
  </div>
  <div class="entry-info ${isTask||kind==='ops'?'has-business':'has-assignee'}">${assignment}${dates}</div>
  ${kind==='ops'&&!calendarOnly&&t.id&&(t.remind||t.payout)?`<div class="entry-info">${tskReminderFields(t)}</div>`:''}
  <div class="field"><div class="between"><span>目标群组　<small id="cal-count" class="muted"></small></span>
   <button type="button" class="btn link" id="cal-all" onclick="selectPlanGroups()">全选</button></div>
   <div class="cal-groups">${groups.map(g=>`<label><input type="checkbox" name="cal-group" value="${g.id}" ${t.groups.includes(g.id)?'checked':''} onchange="updatePlanGroups()">${e(g.name)}</label>`).join('')}</div>
  </div>
  <label class="field"><span class="between">内部备注<small class="muted">仅团队可见</small></span><textarea rows="2" id="cal-note" maxlength="4000" placeholder="记录待确认的细节或协作事项">${e(t.note)}</textarea></label>
  ${copy?taskLanguageEditor(t,kind):''}
  ${playerKind?tskRulesForm(t,kind):''}
  <div role="alert" id="cal-error" class="small"></div>
 </form>`;
 const side=t.id?btn(calendarOnly?'删除排期':'删除任务','confirmPlanCancel()','link cal-cancel'):
  '<button type="button" id="cal-day-toggle" class="btn link" aria-expanded="false" aria-controls="cal-day-preview" onclick="syncDayPreview(this.getAttribute(\'aria-expanded\')!==\'true\')"></button>';
 const save=playerKind&&isTask?'保存任务':'保存排期';
 modal((t.id?'编辑':'新建')+typeName,body,`<div class="grow">${side}<span class="hint entry-optional">全部选填 · 仅保存，不会发布</span></div>`+
  btn('取消','closeModal()')+(copy?btn('预览公告','previewTaskLanguages()','entry-preview'):'')+
  `<button type="submit" form="cal-form" class="btn primary">${save}</button>`+
  (t.id?'':'<ul id="cal-day-preview" aria-label="当天安排" hidden></ul>'),740);
 updatePlanGroups(false);syncDayPreview(false);
 if(t.id&&!calendarOnly)guardPlanLinks(byId('cal-form'),'.entry-details',planEdit);
 if(copy)taskCheckLocalLanguages();
 if(!t.title)byId('cal-title').focus({preventScroll:true});
}
function updatePlanGroups(refresh=true){
 const selected=Array.from(document.querySelectorAll('[name=cal-group]:checked'),el=>el.value);
 planEdit.entry.groups=selected;
 byId('cal-count').textContent='已选 '+selected.length+' 个群';
 byId('cal-all').textContent=selected.length===groups.length?'取消全选':'全选';
 if(refresh&&byId('task-copy-editor'))taskLanguageGroups(selected);
 if(byId('tsk-audience'))tskPreviewAudience();
}
function selectPlanGroups(){
 const checked=planEdit.entry.groups.length!==groups.length;
 for(const box of document.querySelectorAll('[name=cal-group]'))box.checked=checked;
 updatePlanGroups();
}
function capturePlan(switching=false){
 const {entry:t,kind}=planEdit;
 for(const key of ['title','start','end','note'])t[key]=byId('cal-'+key).value;
 if(kind==='task'){
  Object.assign(t,readPlanPerson('cal-owner'));
  t.line=byId('cal-line').value;t.urgent=byId('cal-urgent').checked;
 }else{
  planEdit.assignee=readPlanPerson('cal-assignee');
  if(kind==='ops')planEdit.opsType=byId('cal-ops-type').value;
 }
 if(byId('task-copy-editor')){
  const data=readTaskLanguages(switching);
  if(!data)return false;
  Object.assign(t,data);
 }
 if(byId('tsk-audience')&&!tskReadRules(switching))return false;
 if(switching)return true;
 const error=msg=>{byId('cal-error').textContent=msg;toast(msg);return false};
 if(kind==='ops'&&tskEl('remind')){
  const dateError=tskReadReminders(t);
  if(dateError)return error(dateError);
 }
 if([t.start,t.end].some(d=>d&&(!rpValidDate(d)||d.startsWith('0000'))))return error('请检查开始或结束日期');
 if(t.start&&t.end&&t.start>t.end)return error('结束日期不能早于开始日期');
 if(t.title.length>200||t.note.length>4000)return error('标题最多 200 字，内部备注最多 4000 字');
 return true;
}
function setPlanKind(kind){
 const state=planEdit,t=state.entry;
 if(state.kind===kind||!capturePlan(true))return;
 if((kind==='special')!==(state.kind==='special')){
  [t.groups,state.specialGroups]=[state.specialGroups,t.groups];
 }
 if((kind==='activity')!==(state.kind==='activity')){
  [t.localizations,state.alternate]=[state.alternate,t.localizations||{}];
  [t.surveyLinks,state.alternateLinks]=[state.alternateLinks||{},t.surveyLinks||{}];
 }
 if(['task','activity'].includes(kind)&&!state.calendarOnly)tskInitPlan(t,kind);
 state.kind=kind;renderPlan();
}
function syncDayPreview(expanded){
 const toggle=byId('cal-day-toggle');
 if(!toggle)return;
 const preview=byId('cal-day-preview'),day=byId('cal-start').value;
 const events=day?dayEvents(day):[];
 const open=events.length>0&&(expanded??!preview.hidden);
 toggle.hidden=!events.length;
 toggle.setAttribute('aria-expanded',String(open));
 toggle.innerHTML=(open?'收起当天安排':`查看当天 ${events.length} 项安排`)+icon('down',14);
 preview.hidden=!open;
 preview.innerHTML=open?events.map(([t,label])=>
  `<li class="cal-item" data-kind="${e(t.kind)}">${calItemContent(t,label)}</li>`).join(''):'';
 preview.scrollTop=0;
}
function syncPlanEnd(){
 const start=byId('cal-start').value,end=byId('cal-end');
 if(start&&(!end.value||end.value<start||end.value===end.min))end.value=start;
 end.min=start;
 syncDayPreview();
}
function saveCalendarItem(){
 if(opsStopped||!capturePlan())return;
 const {entry:t,kind,calendarOnly}=planEdit;
 const fields={title:t.title.trim()||'未命名'+calLabels[kind],start:t.start,end:t.end,groups:t.groups.slice(),note:t.note};
 if(kind==='task')Object.assign(fields,{owner:t.owner,line:t.line,requesterId:t.requesterId,urgent:t.urgent,surveyLinks:t.surveyLinks||{}});
 if(kind!=='task'&&planEdit.assignee.owner)Object.assign(fields,planEdit.assignee);
 // Calendar entries reuse the optional line field for their own category, separate from a task's business line.
 if(kind==='ops'&&planEdit.opsType)fields.line=planEdit.opsType;
 if(['task','activity'].includes(kind))fields.localizations=t.localizations||{};
 if(!calendarOnly&&(t.id||['task','activity'].includes(kind)))return tskStorePlan(fields);
 const items=(db.calendarItems??=[]);
 const uid=t.id||'EVT_'+Array.from(crypto.getRandomValues(new Uint32Array(4))).join('_');
 const row={id:uid,...fields,kind,cancelled:false};
 if(t.id){
  const index=items.findIndex(x=>x.id===t.id&&!x.cancelled);
  if(index<0)return toast('这条排期已删除');
  items[index]=row;
 }else items.push(row);
 logAction(`${t.id?'编辑':'添加'}排期 · ${fields.title}`);
 revealPlan(row,kind);
 toast(!row.start&&!row.end?'已保存，可以在日历的「未排期」中查看':'排期已保存');
}
function revealPlan(t,kind){
 const date=t.start||t.end;
 if(calKinds.size&&!calKinds.has(kind)&&!(t.urgent&&calKinds.has('urgent')))calKinds.clear();
 if(page==='calendar'){
  if(calSource!=='platform')calSource='';
  if(date&&(calView==='day'||!document.querySelector(`.cal-date[data-date="${date}"]`)))calDate=date;
 }else if(date&&page==='home'){
  const first=monday(dayDelta(TODAY,weekOffset*7));
  if((t.end||date)<first||date>dayDelta(first,13))weekOffset=(Date.parse(monday(date))-Date.parse(monday(TODAY)))/604800000;
 }
 if(page==='tasks'&&!planEdit.entry.id)revealNewItem(t);
 closeAll();render();opsLocation();
}
function pendingPlans(){
 return [...(db.calendarItems||[]).filter(x=>!linkedPlan(x)&&!x.cancelled&&(!x.groups.length||x.groups.some(scopeOK))).map(x=>({...x,plan:true})),...scopedTasks()]
  .filter(t=>!t.start&&!t.end);
}
function showPendingPlans(){
 drawer('未排期',`<div class="stack">${pendingPlans().map(t=>`<button class="card pad" onclick="${e(calOpen(t))}">${e(t.title||'未命名任务')}</button>`).join('')||empty('暂无未排期记录')}</div>`);
}
function confirmPlanCancel(){
 const {entry:t,calendarOnly}=planEdit;
 const label=calendarOnly?'排期':'任务';
 const foot=byId('modal').querySelector('.sheetfoot'),form=byId('cal-form'),controls=[...foot.childNodes];
 form.inert=true;
 foot.innerHTML=`<span class="grow small">确认删除「${e(t.title||'未命名'+label)}」？操作记录保留。</span>`+btn('返回编辑','')+btn('确认删除','','danger');
 const [cancel,remove]=foot.querySelectorAll('button');
 cancel.onclick=()=>{form.inert=false;foot.replaceChildren(...controls);byId('cal-title').focus()};
 remove.onclick=()=>{
  if(!calendarOnly)return tskDelete(t.id,true);
  const item=db.calendarItems.find(x=>x.id===t.id&&!x.cancelled);
  if(!item)return;
  item.cancelled=true;logAction('删除排期 · '+item.title);
  closeAll();render();toast('排期已删除');
 };
 cancel.focus();
}
