// Edit the platform schedule, never the imported row or its task workflow.
function sameSourceGroups(a,b){
 return a.length===b.length&&a.every(gid=>b.includes(gid));
}
function originalPlanInfo(raw){
 const original=raw.archive?raw:sourcePeriod(raw);
 const fields=[
  ['原表标题',raw.title],['原表类型',raw.type],['负责人',raw.owner],['业务线',raw.line],
  ['所属群组',groupNames(raw.groups)||'未指定子群'],
  ['创建时间',raw.created],['原表开始时间',raw.fromAt||original.start],
  ['原表截止时间',raw.deadline||original.end],['原表说明',raw.detail||raw.note]
 ];
 const source=raw.archive?'历史排期':raw.origin+' · 第 '+raw.seq+' 条';
 return `<details class="agenda-original">
  <summary>原始记录 <span class="hint">${e(source)}</span></summary>
  <dl>${fields.filter(([,v])=>v).map(([k,v])=>`<dt>${k}</dt><dd>${e(v)}</dd>`).join('')}</dl>
 </details>`;
}
function editSourcePlan(id,archive=false){
 const raw=archive?task(id):db.agenda?.find(x=>x.id===id);
 if(opsStopped||!raw||raw.deleted||!!raw.archive!==archive)return;
 const x=scheduledSource(raw),kind=calendarKind(x);
 const original=archive?raw:sourcePeriod(raw);
 const type=kind==='urgent'?'task':kind;
 const taskTypes=tskTypes.filter(t=>!['社群活动','运营事务'].includes(t));
 const subtype=type==='task'&&taskTypes.includes(x.type)?x.type:'';
 const detail=x.detail||'';
 const longOriginal=detail.length>4000;
 const navigation=archive?btn('历史详情',`openTask(${JSON.stringify(id)})`,'link small','file'):
  btn('全部排期','showSourcePlan()','link small')+
  btn('定位到这周',`sourceJump(${JSON.stringify(x.start)},${JSON.stringify(x.src)})`,'link small','calendar');
 const body=`<form id="agenda-edit" class="stack" novalidate>
  <div class="agenda-section">
   <div class="between"><label for="agenda-title">事项名称</label><div class="row agenda-links">${navigation}</div></div>
   <input id="agenda-title" maxlength="200" value="${e(x.title)}" placeholder="输入排期标题">
  </div>
  <div class="entry-info">
   <div class="field">
    <div class="between"><label for="agenda-kind">事项类型</label>${btn('恢复自动识别','','link small agenda-auto','refresh')}</div>
    <select id="agenda-kind">${itemKinds.map(k=>`<option value="${k}" ${type===k?'selected':''}>${calLabels[k]}</option>`).join('')}</select>
   </div>
   <label class="field" id="agenda-ops-field"><span>运营分类</span>
    <select id="agenda-category"><option value="">按标题识别</option>${tskOptions(itemCategories,x.opsCategory)}</select>
   </label>
   <label class="field" id="agenda-task-field"><span>任务类型</span>
    <select id="agenda-subtype"><option value="">沿用默认分类</option>${tskOptions(taskTypes,subtype)}</select>
   </label>
   ${planPersonField('agenda-owner','负责人',x)}
   <label id="agenda-urgent-field" class="entry-urgent"><input id="agenda-urgent" type="checkbox" ${kind==='urgent'?'checked':''}>紧急任务</label>
  </div>
  <div class="entry-info">
   <label class="field">开始日期<input id="agenda-start" type="date" value="${e(x.start)}"></label>
   <div class="field"><div class="between"><label for="agenda-end">结束日期</label>
    <button id="agenda-restore-dates" type="button" class="btn link small" hidden>恢复原表日期</button></div>
    <input id="agenda-end" type="date" value="${e(x.end)}">
   </div>
  </div>
  ${x.invalidRange?'<div class="notice">原表起始时间异常，已用原截止日作为开始日期。</div>':''}
  <div class="agenda-section" role="group" aria-label="所属群组">
   <div class="between">所属群组 <div class="row">
    <button type="button" class="btn link small" id="agenda-restore-groups">恢复原表群组</button>
    <button type="button" class="btn link small" id="agenda-all">全选</button>
   </div></div>
   <div class="cal-groups">${groups.map(g=>`<label><input type="checkbox" name="agenda-group" value="${g.id}" ${x.groups.includes(g.id)?'checked':''}>${groupTag(g.id)}</label>`).join('')}</div>
   <span id="agenda-scope-hint" class="hint"></span>
  </div>
  <label class="field">${raw.detail?.length>4000?'补充说明（长原文保留在原始记录中）':'排期说明'}
   <textarea id="agenda-detail" maxlength="4000" placeholder="补充安排、链接或注意事项">${longOriginal?'':e(detail)}</textarea>
  </label>
  ${originalPlanInfo(raw)}
  ${archive?'':'<p class="hint">截止当天仍在办。这条排期不计入玩家参与记录，也不生成奖励。</p>'}
  <div id="agenda-error" role="alert" hidden></div>
 </form>`;
 const foot=`<span class="hint grow">${archive?'只调整排期，不改变历史任务状态':'仅在平台生效，不回写飞书'}</span>`+
  btn('取消','closeDrawer()')+'<button class="btn primary" type="submit" form="agenda-edit">保存修改</button>';
 drawer('编辑排期',body,foot,580);
 const form=byId('agenda-edit'),pick=byId('agenda-kind'),category=byId('agenda-category'),urgent=byId('agenda-urgent');
 const checkboxes=[...form.querySelectorAll('[name=agenda-group]')],all=byId('agenda-all');
 const selected=()=>checkboxes.filter(c=>c.checked).map(c=>c.value);
 const begin=byId('agenda-start'),finish=byId('agenda-end'),restoreDates=byId('agenda-restore-dates');
 const updateDates=()=>{
  restoreDates.hidden=!original.start||!original.end||(begin.value===original.start&&finish.value===original.end);
 };
 begin.oninput=finish.oninput=updateDates;
 restoreDates.onclick=()=>{begin.value=original.start;finish.value=original.end;updateDates()};
 const updateKind=()=>{
  byId('agenda-ops-field').hidden=pick.value!=='ops';
  byId('agenda-task-field').hidden=byId('agenda-urgent-field').hidden=pick.value!=='task';
  const autoType={...raw,title:byId('agenda-title').value};
  category.options[0].textContent='自动识别 · '+operationsCategory(autoType);
 };
 const updateGroups=()=>{
  const ids=selected();
  byId('agenda-restore-groups').hidden=sameSourceGroups(raw.groups,ids);
  all.textContent=ids.length===groups.length?'取消全选':'全选';
  byId('agenda-scope-hint').textContent=!ids.length?'未指定子群，仅在「全部群组」下显示':
   ids.length&&!ids.some(scopeOK)?'保存后，这条排期将移出当前群组视图':'已选 '+ids.length+' 个群组';
 };
 pick.onchange=updateKind;
 byId('agenda-title').oninput=updateKind;
 form.querySelector('.agenda-auto').onclick=()=>{
  const k=calendarKind({...raw,title:byId('agenda-title').value});
  pick.value=k==='urgent'?'task':k;
  urgent.checked=k==='urgent';category.value='';byId('agenda-subtype').value='';
  updateKind();toast('已恢复自动识别，保存后生效');
 };
 checkboxes.forEach(c=>c.onchange=updateGroups);
 byId('agenda-restore-groups').onclick=()=>{
  checkboxes.forEach(c=>c.checked=raw.groups.includes(c.value));updateGroups();
 };
 all.onclick=()=>{
  const next=selected().length!==checkboxes.length;
  checkboxes.forEach(c=>c.checked=next);updateGroups();
 };
 updateKind();updateGroups();updateDates();
 guardPlanLinks(form,'.agenda-links button');
 form.onsubmit=ev=>{
  ev.preventDefault();
  if(opsStopped)return;
  const fail=(msg,field)=>{
   const error=byId('agenda-error');error.textContent=msg;error.hidden=false;
   field?.focus();error.scrollIntoView({block:'nearest'});
  };
  const start=begin.value,end=finish.value;
  if(!rpValidDate(start)||!rpValidDate(end)||start.startsWith('0000')||end.startsWith('0000'))return fail('请选择有效的开始和结束日期');
  if(end<start)return fail('结束日期不能早于开始日期',byId('agenda-end'));
  const title=byId('agenda-title').value.trim()||'未命名'+calLabels[pick.value];
  if(title.length>200)return fail('标题最多 200 字',byId('agenda-title'));
  const row={id:sourcePlanId(raw),kind:pick.value,title,groups:selected(),start,end,cancelled:false,
   ...readPlanPerson('agenda-owner'),note:byId('agenda-detail').value,
   line:pick.value==='ops'?category.value:pick.value==='task'?byId('agenda-subtype').value:''};
  if(pick.value==='task'&&urgent.checked)row.urgent=true;
  if(!/^EVT_[a-zA-Z0-9_-]{1,124}$/.test(row.id))return fail('原排期编号格式异常，请先核对导入记录');
  const linked=sourcePlans().get(row.id);
  const changes=[];
  if(row.title!==x.title)changes.push('标题');
  if(row.kind!==type||!!row.urgent!==(kind==='urgent')||row.line!==(x.opsCategory||subtype))changes.push('分类');
  if(row.owner!==(x.owner||'')||row.requesterId!==(x.requesterId||''))changes.push('负责人');
  if(!sameSourceGroups(row.groups,x.groups))changes.push('群组');
  if(start!==x.start||end!==x.end)changes.push('日期');
  if(row.note!==(longOriginal?'':detail))changes.push('说明');
  if(!changes.length)return closeDrawer();
  if(!linked&&!archive&&changes.length===1&&changes[0]==='群组'&&(row.groups.length||!raw.groups.length)){
   if(sameSourceGroups(row.groups,raw.groups))delete db.agendaGroups?.[id];
   else (db.agendaGroups??={})[id]=row.groups;
  }else if(!linked&&!archive&&changes.length===1&&changes[0]==='日期'&&start===x.start){
   // Keep prior deadline-only overrides reversible without creating a second schedule.
   if(end===original.end)delete db.agendaDeadlines?.[id];
   else (db.agendaDeadlines??={})[id]=end;
  }else{
   if(linked)Object.assign(linked,{urgent:false},row);
   else (db.calendarItems??=[]).push(row);
   if(!archive){
    // A full edit incorporates prior group and deadline adjustments.
    delete db.agendaGroups?.[id];delete db.agendaDeadlines?.[id];
   }
  }
  const scopeChange=changes.includes('群组')?`（${groupNames(x.groups)||'未指定'} → ${groupNames(row.groups)||'未指定'}）`:'';
  const datesChange=changes.includes('日期')?`（${x.start} 至 ${x.end} → ${start} 至 ${end}）`:'';
  logAction(`编辑${archive?'历史':'飞书'}排期 · ${title}（${id}） · ${changes.join('、')}${scopeChange}${datesChange}`);
  closeDrawer();render();opsLocation();
  const visible=scope==='all'||row.groups.some(scopeOK);
  queueMicrotask(async()=>{
   await opsSaving;
   if(!opsStopped)toast(visible?'排期已更新':'排期已更新，可在「全部群组」查看');
  });
 };
}
