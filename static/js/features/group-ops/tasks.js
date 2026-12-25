let tskDraft;
function newTask(date='',preselectedIds=[]){
 const picks=[...new Set(preselectedIds)].filter(id=>player(id)?.active);
 const gids=picks.length?[...new Set(picks.flatMap(pid=>player(pid).groups))].filter(scopeOK):scope==='all'?[]:scopeIds();
 beginPlan({title:'',type:'问卷调研',groups:gids,start:date,end:date?tskDate(date,7):'',picks,selectedOnly:!!picks.length});
}
function tskCopy(id){
 const raw=task(id),t=raw.archive?scheduledSource(raw):raw;
 // Do not carry last period's group links, final messages or player list into a new task.
 beginPlan({title:t.title+'（副本）',owner:t.archive?'':t.owner,requesterId:t.archive?'':t.requesterId,
  line:t.line||'',type:t.type,groups:[...t.groups],start:TODAY,end:tskDate(TODAY,7),note:t.archive?'':t.note,
  parts:t.parts?.length?structuredClone(t.parts):undefined,localizations:taskCopyDraft(t),copy:true});
}
function tskEdit(id){
 const t=task(id);
 if(t.archive||t.deleted||t.status!=='待发布')return;
 const entry=structuredClone(t);
 taskPrepareCopy(entry);
 entry.picks=t.audience.slice();
 entry.selectedOnly=!!entry.picks.length&&t.audienceMode!=='all'&&t.audienceMode!=='adv';
 entry.advOnly=t.audienceMode==='adv';
 beginPlan(entry);
}
function tskInitPlan(t,kind){
 tskDraft=t;
 const activity=kind==='activity';
 t.picks??=[];t.notices??={};
 if(kind==='ops')return; // A legacy operations task has a participant list and a task ID.
 if(activity){
  if(t.type!=='社群活动')t.taskType=t.type;
  t.type='社群活动';
 }else if(!t.type||t.type==='社群活动'||t.type==='运营事务')t.type=t.taskType||'问卷调研';
 t.parts??=[{name:'问卷反馈',min:1,base:0,bonus:0}];
 if(!t.id&&['问卷反馈','活动参与'].includes(t.parts[0].name))t.parts[0].name=activity?'活动参与':'问卷反馈';
}
function tskPartRow(p={}){
  return `<div class="tsk-rule"><input aria-label="项目名称" placeholder="子任务名称" value="${e(p.name||'')}">${['min','base','bonus'].map((k,i)=>`<input aria-label="${['最低次数','基础奖励','优秀加奖'][i]}" type="number" min="${i?0:1}" max="1000000" step="1" value="${e(p[k]??(i?0:1))}">`).join('')}<button type="button" title="移除项目" aria-label="移除项目" onclick="tskEl('rules').children.length>1?this.parentElement.remove():toast('请至少保留一个项目')">${icon('close')}</button></div>`
}
function tskReminderFields(t){
 return `<label class="field">未提交提醒<input id="tsk-remind" type="date" value="${e(t.remind)}"></label>
  <label class="field">预计发放<input id="tsk-payout" type="date" value="${e(t.payout)}"></label>`;
}
function tskReadReminders(t){
 t.remind=tskEl('remind').value;t.payout=tskEl('payout').value;
 if([t.remind,t.payout].some(d=>d&&(!rpValidDate(d)||d.startsWith('0000'))))return '请检查提醒和发放日期';
 if(t.remind&&(t.start&&t.remind<t.start||t.end&&t.remind>t.end)||t.payout&&t.end&&t.payout<t.end)return '提醒需在任务期内，发放不能早于截止日期';
 return '';
}
function tskRulesForm(t,kind){
 const types=[...new Set([...tskTypes,t.type])].filter(x=>!['社群活动','运营事务'].includes(x));
 const audience=`<select id="tsk-audience" onchange="tskPreviewAudience()">${t.picks.length?`<option value="picks" ${t.selectedOnly?'selected':''}>沿用所选名单（${t.picks.length} 人）</option>`:''}
  <option value="all" ${!t.selectedOnly&&!t.advOnly?'selected':''}>目标群全部在群玩家</option><option value="adv" ${t.advOnly?'selected':''}>仅有测试服资格的玩家</option></select>`;
 return `<details class="tsk-advanced"><summary>参与名单与奖励规则 <span class="hint" id="tsk-preview"></span></summary>
  <div class="stack tsk-tight">
   <div class="form-grid">
    ${kind==='task'?`<label class="field">任务类型<select id="tsk-type">${tskOptions(types,t.type)}</select></label>`:''}
    <label class="field">参与范围${audience}</label>
    ${tskReminderFields(t)}
   </div>
   <div class="between"><h3>项目与奖励规则</h3><div class="row">
    ${kind==='activity'?btn('添加 5v5 角色','tskGame()','small'):''}
    ${btn('添加项目',"tskEl('rules').insertAdjacentHTML('beforeend',tskPartRow())",'small','plus')}</div></div>
   <div class="tsk-rulebox"><div class="tsk-rule hint"><span>子任务 / 活动角色</span><span>最低次数</span><span>基础奖励</span><span>优秀加奖</span></div>
    <div id="tsk-rules">${t.parts.map(tskPartRow).join('')}</div></div>
   ${btn('下一步 · 分群公告','tskNext()','small','right')}
  </div></details>`;
}
function tskGame(){
  const rows=tskEl('rules'),names=[...rows.querySelectorAll('.tsk-rule')].map(r=>r.firstElementChild.value);
  if(names.length===1&&names[0]==='活动参与')rows.firstElementChild.firstElementChild.value='参赛玩家';
  ['参赛玩家','主持人','观战记录员'].filter(n=>![...rows.children].some(r=>r.firstElementChild.value===n)).forEach(name=>rows.insertAdjacentHTML('beforeend',tskPartRow({name})))
}
function tskPreviewAudience(){
  const t=tskDraft;
  t.selectedOnly=tskEl('audience').value==='picks';t.advOnly=tskEl('audience').value==='adv';
  tskUpdateAudience(t);
  tskEl('preview').textContent=`跨群去重后 ${fmt(t.audience.length)} 人`
}
function tskUpdateAudience(t){
  t.audience=db.players.filter(p=>p.active&&p.groups.some(g=>t.groups.includes(g))&&(!t.selectedOnly||t.picks.includes(p.id))&&(!t.advOnly||p.adv===true)).map(p=>p.id);
}
function tskTemplate(t,g){
  const id=g==='wa';
  const requirements=t.parts.map(p=>`• ${p.name} × ${p.min}  |  ${p.base} + ${p.bonus} (${id?'bonus':'excellent'})`).join('\n');
  return taskCopyMessage(`${t.title}\n${group(g).short} · ${t.start} — ${t.end}\n\n${id?'Syarat dan hadiah':'Requirements and rewards'}\n${requirements}\n\n${id?'Kirim tanggapan sebelum':'Submit your feedback by'} ${t.end}.`,t.surveyLinks?.[g])
}
function tskReadRules(switching){
 const t=tskDraft;tskPreviewAudience();
 t.type=tskEl('type')?.value||'社群活动';
 const dateError=tskReadReminders(t);
 t.parts=[...tskEl('rules').children].map(r=>{
  const [name,min,base,bonus]=[...r.querySelectorAll('input')].map(x=>x.value.trim());
  return {name,min:min||1,base:base||0,bonus:bonus||0};
 });
 if(switching)return true;
 const error=message=>{byId('cal-form').querySelector('details.tsk-advanced').open=true;toast(message);return false};
 if(dateError)return error(dateError);
 for(const [i,p] of t.parts.entries()){
  p.name||='任务反馈 '+(i+1);
  for(const k of ['min','base','bonus']){
   p[k]=Number(p[k]);
   if(!Number.isInteger(p[k])||p[k]<(k==='min'?1:0)||p[k]>1000000)return error('请检查最低次数和奖励金额，均需填写有效整数');
  }
 }
 if(new Set(t.parts.map(p=>p.name)).size!==t.parts.length)return error('请检查重复的项目名称');
 return true;
}
function tskNoticeKey(t){return JSON.stringify([t.groups,t.localizations,t.surveyLinks,t.parts,t.title,t.start,t.end])}
function tskNoticeDraft(t,g){
 if(t.reviewedKey===tskNoticeKey(t)&&t.reviewed?.[g]!=null)return t.reviewed[g];
 const previous=t.id&&task(t.id);
 if(previous&&t.notices[g]&&t.originalCopy?.[g]===taskCopyKey(t,g)&&t.notices[g]!==tskTemplate(previous,g))return t.notices[g];
 return taskGroupDraft(t,g)||(t.start&&t.end&&t.title.trim()?tskTemplate(t,g):'');
}
function tskNext(){
 if(!capturePlan())return;
 const t=tskDraft;
 if(!t.groups.length)return toast('请先选择要核对公告的群组');
 closeModal();
 drawer('分群公告',`<div class="stack tsk-body"><h2>${e(t.title)}</h2><p class="hint">${t.groups.length} 个群 · ${t.audience.length} 名玩家 · ${tskDates(t)}</p>
  ${t.groups.map(g=>`<div class="stack tsk-tight"><div class="between">${groupTag(g)}<div class="row">${taskLanguageSelect(t,g)}${btn('按规则生成',`tskEl('draft-${g}').value=tskTemplate(tskDraft,'${g}')`,'small','refresh')}</div></div>
   <textarea id="tsk-draft-${g}" rows="7" aria-label="${e(group(g).short)} 公告">${e(tskNoticeDraft(t,g))}</textarea></div>`).join('')}</div>`,
  btn('上一步','tskSave(true)','','left')+btn('保存为待发布','tskSave(false)','primary','check'),700);
}
function tskSave(back){
 const t=tskDraft;
 t.reviewedKey=tskNoticeKey(t);
 t.reviewed=Object.fromEntries(t.groups.map(g=>[g,tskEl('draft-'+g).value.trim()]));
 if(back){closeDrawer();renderPlan();return}
 tskStorePlan(null);
}
function tskStorePlan(fields){
 const t=tskDraft,edit=!!t.id,activity=t.type==='社群活动';
 if(edit&&(task(t.id)?.status!=='待发布'||task(t.id)?.deleted))return toast('当前任务已锁定');
 const legacyOps=t.type==='运营事务',isTask=!activity&&!legacyOps;
 const original=edit?task(t.id):null;
 const person=isTask?t:planEdit.assignee;
 if(legacyOps)tskUpdateAudience(t);
 const notices=Object.fromEntries(t.groups.map(g=>[g,(t.reviewedKey===tskNoticeKey(t)?t.reviewed?.[g]:null)??tskNoticeDraft(t,g)]));
 const saved={id:t.id||'TD'+Date.now()+'_'+db.tasks.length,title:t.title.trim()||'未命名'+calLabels[planEdit.kind],
  type:t.type,groups:t.groups.slice(),owner:person.owner||'',
  requesterId:person.requesterId||'',
  line:isTask?t.line||'':legacyOps?planEdit.opsType:original?.type==='社群活动'?original.line||'':'',
  note:t.note,start:t.start,end:t.end,remind:t.remind,payout:t.payout,urgent:!activity&&!!t.urgent,
  surveyLinks:activity?{}:t.surveyLinks||{},localizations:t.localizations||{},parts:t.parts,audience:t.audience,
  audienceMode:t.selectedOnly?'picks':t.advOnly?'adv':'all',notices,
  excuses:Object.fromEntries(Object.entries(t.excuses||{}).filter(([pid])=>t.audience.includes(pid))),
  exempt:(t.exempt||[]).filter(pid=>t.audience.includes(pid)),archive:false,status:'待发布',responses:[]};
 if(edit)Object.assign(task(t.id),saved);else db.tasks.unshift(saved);
 logAction(`${edit?'更新':'新建'}任务「${saved.title}」`);
 revealPlan(saved,planEdit.kind);
 if(page==='tasks'||!fields)openTask(saved.id,fields?'overview':'notices');
 toast('已保存为待发布，未发送消息');
}
function tskDelete(id,confirmed=false){
 const t=task(id);if(!t||t.deleted||t.archive||opsStopped)return;
 if(!confirmed)return modal('删除任务？',`<p>确定将「${e(t.title)}」从任务列表和日历中移除？已记录的反馈、奖励和操作历史会保留。</p>`,
  btn('取消','closeModal()')+btn('确认删除',`tskDelete('${id}',true)`,'danger'),460);
 t.deleted=true;
 logAction('删除任务 · '+t.title);closeAll();render();toast('任务已删除');
}
// 原始历史任务保持只读，排期调整在日历视图中合并。
const tskTypes=['问卷调研','体验测试','长期反馈','社群活动','访谈','运营事务'];
let tskRoster='全部', tskSearch='', tskLimit=40;
const tskEl=id=>document.getElementById('tsk-'+id);
const tskN=t=>t.audience.length-(t.exempt||[]).length;
const tskGroups=t=>`<div class="tsk-groups">${t.groups.map(id=>groupTag(id)).join('')}</div>`;
const tskHas=(s,q)=>String(s||'').toLowerCase().includes(q.trim().toLowerCase());
const tskDates=t=>t.archive?dateMD(t.start):[t.start,t.end].filter(Boolean).map(s=>e(dateMD(s))).join(' – ')||'—';
const tskOptions=(items,selected)=>items.map(x=>`<option ${selected===x?'selected':''}>${e(x)}</option>`).join('');
const tskDate=(date,d)=>{const x=new Date(date+'T00:00:00Z');x.setUTCDate(x.getUTCDate()+d);return x.toISOString().slice(0,10)};
function canEditDeadline(t){
 return t&&!t.archive&&!t.deleted&&t.status==='进行中'&&!['社群活动','运营事务'].includes(t.type);
}
// Only a published platform task has a locked workflow and a separate deadline action.
function editDeadline(id){
 const t=task(id);
 if(opsStopped||!canEditDeadline(t))return;
 const limit=t.payout;
 modal('修改截止日',`<div class="stack">
  <b class="tsk-title">${e(t.title)}</b>
  <label class="field">截止日期<input type="date" id="task-end-date" min="${e(t.start)}" max="${e(limit)}" value="${e(t.end)}"></label>
  <p class="hint">截止日当天仍在办，次日起自动移出。已发布的公告和已收集的反馈保持不变。</p>
  <p class="small" id="task-end-hint" role="status" hidden></p>
 </div>`,btn('取消','closeModal()')+btn('保存日期','','primary'),460);
 const field=byId('task-end-date'),hint=byId('task-end-hint');
 const save=byId('modal').querySelector('.sheetfoot .primary');
 function check(){
  const day=field.value;
  const error=!rpValidDate(day)?'请选择截止日期':day<t.start?`不能早于开始日期 ${t.start}`:
   limit&&day>limit?`不能晚于预计发放日期 ${limit}`:'';
  save.disabled=!!error;
  const note=error||(t.remind>day?'原提醒时间超出任务期，保存后提醒日期将提前到新截止日。':'');
  hint.textContent=note;hint.hidden=!note;
  return !error;
 }
 field.oninput=check;
 save.onclick=()=>{
  if(opsStopped||!check())return;
  const end=field.value,before=t.end;
  if(end===before)return closeModal();
  t.end=end;
  if(t.remind>end)t.remind=end;
  logAction(`修改任务截止日 · ${t.title}（${id}） · ${before} → ${end}`);
  closeModal();render();openTask(id);
  queueMicrotask(async()=>{await opsSaving;if(!opsStopped)toast('截止日已更新为 '+end)});
 };
 field.focus();
}
function tskCTA(t,mini=false){
  const id=t.id, action=(text,cmd)=>btn(text,cmd,mini?'link':'primary');
  if(t.archive)return mini?action('查看排期',`openTask('${id}')`):action('复制为新任务',`tskCopy('${id}')`);
  if(taskStage(t)==='已截止'){
    if(t.status==='待发布')return mini?action('调整日期',`tskEdit('${id}')`):'';
    return mini?action('核对反馈',`openTask('${id}','audience')`):action('确认反馈并去标注',`tskFinish('${id}')`);
  }
  switch(t.status){
    case '待发布':return mini?action('核对公告',`openTask('${id}','notices')`):action('登记发布',`tskPublish('${id}')`);
    case '进行中':return mini?action('跟进回收',`openTask('${id}','audience')`):action('结束收集',`tskFinish('${id}')`);
    case '待标注':return action('去标注',`openReview('${id}')`);
    case '待结算':return action('去结算',`openSettlement('${id}')`);
    default:{const b=db.batches.find(b=>b.status!=='已作废'&&b.tids.includes(id));return b?action('查看发放批次',`openBatch('${b.id}')`):action('查看标注',`openReview('${id}')`)}
  }
}
function openTask(tid,tab='overview'){
  if(tid.startsWith('CAL_')&&sourceEvents().some(x=>x.id===tid))return editSourcePlan(tid);
  const raw=task(tid);if(!raw||raw.deleted)return;
  const t=raw.archive?scheduledSource(raw):raw;
  if(t.archive&&tab==='audience')tab='overview';
  tskRoster='全部';tskSearch='';tskLimit=40;
  const tabs=[['overview','任务详情'],...(t.archive?[]:[['notices','分群公告'],['audience',`参与名单 · ${t.audience.length}`]])];
  const body=`<div class="stack tsk-body">
    <div><div class="row">${t.archive?pill('历史排期'):phase(t)}${pill(t.type,'purple')}<span class="hint">${e(t.line||'')} </span></div>
    <h2 class="tsk-title">${e(t.title)}</h2>${tskGroups(t)}</div>
    <div class="tabs tsk-tabs">${tabs.map(([key,label])=>`<button class="${tab===key?'active':''}" onclick="openTask('${tid}','${key}')">${label}</button>`).join('')}</div>
    ${tab==='notices'?tskNotices(t):tab==='audience'?tskAudience(t):tskOverview(t)}</div>`;
  drawer(t.archive?'历史排期':'事项详情',body,(t.archive?'':btn('删除任务',`tskDelete('${tid}')`,'link cal-cancel')+btn('复制任务',`tskCopy('${tid}')`,'','copy'))+
    (t.archive?btn('编辑排期',`editSourcePlan('${tid}',true)`,'','edit'):
     t.status==='待发布'?btn('编辑任务',`tskEdit('${tid}')`,'','edit'):'')+tskCTA(t),735)
}
function tskOverview(t){
  const dates=t.archive?[['开始',t.start],['截止',t.end]]:[['开始',t.start],['提醒',t.remind],['截止',t.end],['预计发放',t.payout]];
  const parts=t.parts||[];
  return `<div class="tsk-timeline">${dates.map(([l,v])=>`<div><div class="hint">${l}</div><b>${e(v||'—')}</b></div>`).join('')}</div>
    ${!t.archive&&t.status!=='待发布'?`<div class="between"><span class="hint">已登记发布，负责人、群组和奖励规则已锁定。</span>
      ${canEditDeadline(t)?btn('修改截止日',`editDeadline(${JSON.stringify(t.id)})`,'link','edit'):''}</div>`:''}
    <div class="row small"><span class="muted">负责人</span>${e(t.owner||'—')} ${t.line?`<span class="muted">${t.type==='运营事务'?'运营分类':'业务线'}</span>${e(t.line)}`:''}</div>
    ${t.archive&&t.detail?`<div><small class="muted">排期说明</small><p class="tsk-note">${e(t.detail)}</p></div>`:''}
    ${taskLanguageCards(t)}
    ${!t.archive&&t.note?`<div><small class="muted">内部备注</small><p class="tsk-note">${e(t.note)}</p></div>`:''}
    ${t.archive?originalPlanInfo(task(t.id))+'<div class="notice">编辑排期不改变历史任务的完成状态、原公告和奖励记录。</div>':`<div class="card pad stack">
      <div class="between"><h3>${t.status==='待发布'?'计划参与':'提交进度'}</h3>${btn('查看名单',`openTask('${t.id}','audience')`,'link','users')}</div>
      <div class="between"><div><strong class="tsk-big">${fmt(submitted(t))}</strong><span class="muted"> / ${fmt(tskN(t))} 人</span></div><span>${pct(submitted(t),tskN(t))}</span></div>
      ${progress(submitted(t),tskN(t))}<div class="hint">${fmt(due(t).length)} 人未提交 · ${fmt((t.exempt||[]).length)} 人豁免 · 每人提交任一子任务即计入</div>
    </div>`}
    ${parts.length?`<h3>${t.type==='社群活动'?'活动项目与奖励':'子任务与奖励'}</h3><div class="card table-wrap"><table><thead><tr><th>项目</th><th>最低次数</th><th>基础奖励</th><th>优秀加奖</th>${t.archive?'':'<th>已提交</th>'}</tr></thead><tbody>${parts.map((p,i)=>`<tr><td class="tsk-name">${e(p.name)}</td><td>${e(p.min??'—')}</td><td>${e(p.base??'—')}</td><td>${e(p.bonus??'—')}</td>${t.archive?'':`<td>${t.responses.filter(r=>r.part===i).length}</td>`}</tr>`).join('')}</tbody></table></div>
    ${t.archive?'':'<p class="hint">按子任务分别核算。达到最低次数且标注有效才发基础奖励，优秀反馈另加奖励。</p>'}`:''}`
}
function tskNotices(t){
  return `<p class="hint">${t.archive?'历史排期保留原有内容，复制后可以重新编排。':t.status==='待发布'?'按群核对语言、要求和日期。发布后将锁定参与名单与奖励规则。':'已记录发布。可复制对应公告到社群，平台不会自动发送消息。'}</p>${t.groups.map(g=>`<div class="card pad stack">
    <div class="between">${groupTag(g)}<div class="row">${btn('复制公告',`opsCopyText(task('${t.id}').notices['${g}'],'分群公告')`,'small','copy')}${!t.archive&&t.status==='待发布'?btn('编辑',`tskEditNotice('${t.id}','${g}')`,'small','edit'):''}</div></div>
    <p class="tsk-note">${e(t.notices?.[g]||'未收录公告正文')}</p></div>`).join('')}`
}
function tskEditNotice(id,g){
  const t=task(id);
  modal('编辑分群公告',`<div class="stack">${groupTag(g)}<textarea aria-label="公告" rows="8" id="tsk-notice">${e(t.notices?.[g]||'')}</textarea></div>`,btn('取消','closeModal()')+btn('保存公告',`tskSaveNotice('${id}','${g}')`,'primary'))
}
function tskSaveNotice(id,g){
  const s=tskEl('notice').value.trim(),t=task(id);
  if(!s)return toast('请填写公告正文');
  if(t.archive||t.status!=='待发布')return;
  t.notices||={};t.notices[g]=s;logAction(`编辑了「${t.title}」的${group(g).short}公告`);
  closeModal();openTask(id,'notices');toast('公告已更新')
}


function tskAudience(t){
  const live=t.status==='进行中';
  return `<div class="between"><input type="search" aria-label="搜索参与玩家" placeholder="搜索昵称、玩家编号" oninput="tskSearch=this.value;tskRefreshRoster('${t.id}')">
    <div class="row">${live?btn('关联反馈',`intake('${t.id}')`,'small','file')+ (window.opsSandbox?btn('模拟回收',`tskCollect('${t.id}')`,'small','refresh'):'')+(taskStage(t)==='已截止'?'':btn('登记提醒',`tskRemind('${t.id}')`,'small','edit')):''}</div></div>
    ${t.reminders?.length?btn('提醒记录 · '+t.reminders.length,`tskReminderHistory('${t.id}')`,'link','history'):''}
    <div id="tsk-roster">${tskRosterHTML(t)}</div>`
}
function tskRefreshRoster(id,filter=tskRoster,n=40){tskRoster=filter;tskLimit=n;tskEl('roster').innerHTML=tskRosterHTML(task(id))}
function tskRosterHTML(t){
  const live=t.status==='进行中',canEdit=live||t.status==='待发布',exempt=t.exempt||[], missing=due(t);
  const counts={'全部':t.audience.length,'未提交':missing.length,'已提交':submitted(t),'已豁免':exempt.length};
  const rows=t.audience.map(id=>{
    const p=player(id),r=t.responses.filter(x=>x.pid===id);
    return {id,p,r,s:exempt.includes(id)?'已豁免':r.length?'已提交':'未提交'}
  }).filter(x=>x.p&&(tskRoster==='全部'||tskRoster===x.s)&&tskHas([x.id,x.p.name,x.p.ori,crewAccount(x.p,'g1'),crewAccount(x.p,'wa')].join(' '),tskSearch));
  return `<div class="stack"><div class="row">${Object.keys(counts).map(k=>btn(`${k} ${counts[k]}`,`tskRefreshRoster('${t.id}','${k}')`,tskRoster===k?'small primary':'small')).join('')}</div>
    ${rows.length?`<div class="table-wrap card"><table><thead><tr><th>玩家</th><th>群组</th><th>参与状态</th><th>已交项目</th>${canEdit?'<th>操作</th>':''}</tr></thead>
      <tbody>${rows.slice(0,tskLimit).map(({id,p,r,s})=>`<tr>
      <td><button class="tsk-person" onclick="openPlayer('${id}')">${avatar(p)}<span>${e(p.name)}<br><span class="hint">${e(p.ori||id)}</span></span></button></td>
      <td>${e(groupNames(tskMemberGroups(t,p))||'—')}</td><td>${pill(s,s==='已提交'?'green':s==='未提交'?'amber':'neutral')}${s==='已豁免'?`<div class="hint tsk-name">${e(t.excuses?.[id]||'')}</div>`:''}</td>
      <td>${r.length} / ${t.parts.length}</td>${canEdit?`<td>${r.length?'':btn(s==='已豁免'?'恢复':'豁免',`tskExcuse('${t.id}','${id}')`,'link')}${live&&s!=='已豁免'&&r.length<t.parts.length?btn('补录',`tskRecord('${t.id}','${id}')`,'link'):''}</td>`:''}</tr>`).join('')}</tbody></table></div>
      ${rows.length>tskLimit?btn(`加载更多 · 剩余 ${rows.length-tskLimit} 人`,`tskRefreshRoster('${t.id}',tskRoster,tskLimit+40)`,'small'):''}`:empty('没有匹配的玩家')}</div>`
}
function tskRosterDone(t,msg){logAction(`${t.title} · ${msg}`);closeModal();render();tskRefreshRoster(t.id,tskRoster,tskLimit);toast(msg)}
function tskExcuse(id,pid,ok=false){
  const t=task(id);
  if(!['待发布','进行中'].includes(t.status)||!t.audience.includes(pid)||t.responses.some(r=>r.pid===pid))return;
  t.exempt||=[];t.excuses||={};
  if(t.exempt.includes(pid)){
    t.exempt=t.exempt.filter(x=>x!==pid);delete t.excuses[pid];
    return tskRosterDone(t,`${player(pid).name} 已恢复参与`)
  }
  if(!ok)return modal('豁免本次任务',`<div class="stack"><p>${e(player(pid).name)} 将从应交人数和提醒名单中排除。</p><label class="field">豁免原因<input id="tsk-reason" placeholder="如设备不支持或已请假"></label></div>`,btn('取消','closeModal()')+btn('确认豁免',`tskExcuse('${id}','${pid}',true)`,'primary'));
  if(!tskEl('reason').value.trim())return toast('请填写豁免原因');
  t.excuses[pid]=tskEl('reason').value.trim();t.exempt.push(pid);tskRosterDone(t,`已豁免 ${player(pid).name}`)
}
function tskRecord(id,pid,ok=false){
  const t=task(id);
  if(t?.status!=='进行中'||!t.audience.includes(pid)||t.exempt?.includes(pid))return;
  if(!ok)return modal('补录参与记录',`<div class="stack"><b>${e(player(pid).name)}</b>
    <label class="field">子任务<select id="tsk-part">${t.parts.map((p,i)=>t.responses.some(r=>r.pid===pid&&r.part===i)?'':`<option value="${i}">${e(p.name)} · 至少 ${e(p.min)} 次</option>`).join('')}</select></label>
    <label class="field">实际完成次数<input id="tsk-count" type="number" min="1" value="1"></label><label class="field">反馈或参与凭证<textarea id="tsk-text"></textarea></label></div>`,btn('取消','closeModal()')+btn('保存并待复核',`tskRecord('${id}','${pid}',true)`,'primary'));
  const count=Number(tskEl('count').value),text=tskEl('text').value.trim(),part=Number(tskEl('part').value);
  if(!Number.isSafeInteger(count)||count<1||!text)return toast('请填写正整数次数和反馈内容');
  if(!t.parts[part]||t.responses.some(r=>r.pid===pid&&r.part===part))return toast('请选择尚未提交的子任务');
  t.responses.push({part,pid,count,text,grade:'待复核',receivedOn:TODAY});tskRosterDone(t,`已补录 ${player(pid).name} 的反馈`)
}

function tskMemberGroups(t,p){
  return t.groupSnapshot?.[p.id]||p.groups.filter(g=>t.groups.includes(g))
}

async function opsCopyText(value,title){
  if(!value)return toast('没有可复制的内容');
  try{
    await navigator.clipboard.writeText(value);toast('已复制'+title)
  }catch{
    // Embedded browsers may deny clipboard writes. Keep the parent form intact.
    const field=document.createElement('textarea');
    field.value=value;field.readOnly=true;
    const inModal=byId('modal').classList.contains('show');
    if(!inModal)modal(title,`<label class="field">请手动复制<textarea id="ops-copy" rows="10" readonly>${e(value)}</textarea></label>`,btn('关闭','closeModal()'));
    else{
      field.id='ops-copy';field.rows=5;field.setAttribute('aria-label','手动复制'+title);
      byId('ops-copy')?.remove();byId('modalBody').appendChild(field)
    }
    byId('ops-copy').select();toast('当前浏览器不允许自动复制，请手动复制选中的内容')
  }
}
function tskReminderHistory(id){
  const t=task(id);
  modal('提醒记录',`<div class="stack">${[...t.reminders].reverse().map(r=>`<div class="card pad stack"><div class="between"><b>${e(r.date)} · ${r.pids.length} 人</b>${e(r.by)}</div><p>${e(r.text)}</p><p class="hint">${e(r.pids.map(pid=>player(pid)?.name||pid).join('、'))}</p></div>`).join('')}</div>`,btn('关闭','closeModal()'))
}
function tskCurrentDue(t){
  return due(t).filter(pid=>{
    const p=player(pid);
    return p?.active&&tskMemberGroups(t,p).some(g=>p.groups.includes(g))
  })
}
function tskRemind(id,ok=false){
  const t=task(id);
  if(!t||taskStage(t)!=='进行中')return;
  const pids=tskCurrentDue(t),n=pids.length;
  if(!n)return toast('当前没有需要提醒的在群玩家');
  if(!ok){
    const text=pids.map(pid=>{
      const p=player(pid),gs=tskMemberGroups(t,p).filter(g=>p.groups.includes(g));
      const accounts=[...new Set(gs.map(g=>`${g==='wa'?'WhatsApp':'Discord'} ${crewAccount(p,g)||'账号缺失'}`))];
      return [p.id,p.name,groupNames(gs),accounts.join(' / ')].join('\t')
    }).join('\n');
    return modal('登记未提交提醒',`<div class="stack"><p>待提醒 ${n} 名玩家，已排除离群及豁免人员。请复制名单与正文到对应社群操作。</p>
      <div class="between"><b>未交名单</b>${btn('复制名单',`opsCopyText(tskEl('to').value,'未交名单')`,'small','copy')}</div>
      <textarea id="tsk-to" readonly rows="5" aria-label="未交名单">${e(text)}</textarea>
      <div class="between"><b>提醒正文</b>${btn('复制正文',`opsCopyText(tskEl('msg').value,'提醒正文')`,'small','copy')}</div>
      <textarea id="tsk-msg" aria-label="提醒正文">${e(`「${t.title}」将于 ${t.end} 截止，请在截止前提交反馈。`)}</textarea>
      <p class="hint">仅保存提醒记录，不会通知同事或玩家。</p></div>`,btn('取消','closeModal()')+btn('记录已提醒',`tskRemind('${id}',true)`,'primary'),610)
  }
  const text=tskEl('msg').value.trim();if(!text)return toast('请填写提醒内容');
  t.reminders||=[];t.reminders.push({pids,text,date:TODAY,by:opsUser});
  tskRosterDone(t,`已记录提醒 ${n} 人`);openTask(id,'audience')
}

function tskCollect(id){
  const t=task(id);
  if(!window.opsSandbox||t?.status!=='进行中')return;
  if(!due(t).length)return toast('所有应交玩家均已提交');
  const pids=due(t).slice(0,Math.max(1,Math.ceil(tskN(t)*.15)));
  pids.forEach(pid=>t.responses.push({pid,part:0,count:t.parts[0].min,text:'测试环境合成反馈',grade:'待复核',receivedOn:TODAY}));
  tskRosterDone(t,`新增 ${pids.length} 条合成反馈`)
}
function tskPublish(id,ok=false){
  const t=task(id);
  if(t.archive||t.deleted||t.status!=='待发布')return;
  if(taskStage(t)==='已截止')return toast('任务已截止，请先调整日期');
  if(!t.title?.trim()||['未命名任务','未命名活动','未命名运营'].includes(t.title)||!t.start||!t.end||!t.groups.length)return toast('发布前请编辑任务，补齐标题、日期和目标群组');
  if(Object.values(t.notices||{}).some(s=>s.includes('【问卷链接】')||s.includes('[问卷链接]')))return toast('请先补全问卷链接或移除链接标记');
  if(!tskN(t))return toast('请先添加参与玩家');if(t.audience.some(pid=>!player(pid)?.active||!player(pid).groups.some(g=>t.groups.includes(g))))return toast('计划成员已变动，请先编辑任务并重新核对名单');
  if(t.groups.some(g=>!t.notices?.[g]?.trim())){openTask(id,'notices');return toast('请补全各群公告')}
  if(!ok)return modal('登记任务发布',`<div class="stack"><b>${e(t.title)}</b>${tskGroups(t)}<p>将锁定 ${tskN(t)} 名应交玩家和 ${t.parts.length} 个项目的奖励规则。</p><p class="hint">仅在工作台记录发布状态，不会通知需求人、其他同事或玩家。</p></div>`,btn('取消','closeModal()')+btn('确认登记',`tskPublish('${id}',true)`,'primary','check'));
  t.groupSnapshot=Object.fromEntries(t.audience.map(pid=>[pid,player(pid).groups.filter(g=>t.groups.includes(g))]));
  t.status='进行中';t.publishedOn=TODAY;logAction(`登记发布「${t.title}」`);closeModal();render();openTask(id,'audience');toast('已登记发布，未发送消息')
}
function tskFinish(id,ok=false){
  const t=task(id);
  if(t.archive||t.status!=='进行中')return;
  if(!tskN(t))return toast('暂无应交玩家，请先恢复参与资格');
  if(!ok)return modal(taskStage(t)==='已截止'?'确认反馈并进入标注':'结束收集并进入标注',`<div class="stack"><p>目前已提交 ${submitted(t)} 人，未提交 ${due(t).length} 人。确认后将锁定参与记录。</p><span class="hint">已关联的反馈将保留，未提交和豁免玩家不进入标注。</span></div>`,btn('返回','closeModal()')+btn(taskStage(t)==='已截止'?'确认并去标注':'结束并去标注',`tskFinish('${id}',true)`,'primary'));
  if(!submitted(t))return toast('请先关联或补录至少一条记录');
  t.closedOn=TODAY;t.status='待标注';logAction(`「${t.title}」结束收集，${submitted(t)} 人待标注`);closeModal();render();openReview(id)
}
