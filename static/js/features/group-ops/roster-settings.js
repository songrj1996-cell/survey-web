// Editing the shared Feishu configuration never selects it as the active roster.
function opsRosterSettings(){
 if(!window.opsSharedWorkspace)return toast('当前服务仍使用旧版工作台，请在新版服务中管理共享名单');
 const platform=db.usePlatformRoster;
 const body=`<div class="stack ops-roster">
  <p class="hint">所有运营人员的质量标注和奖励整理共用以下设置。切换后需要重新预览待发奖励，已生成的批次保持不变。</p>
  <section class="ops-source ${platform?'active':''}">
   <div class="between"><div class="row"><h3>平台名单</h3>${platform?pill('当前使用','purple'):pill('默认')}</div>
    ${platform?btn('管理玩家',"go('players')",'small'):btn('切换到平台名单','opsRosterConfirm(true)','small')}</div>
   <p class="hint">直接使用「玩家管理」中的在群状态和正式服账号。${members('all').length?'当前在群 '+fmt(members('all').length)+' 人。':'名单为空，请先添加成员。'}</p>
  </section>
  <section class="ops-source ${platform?'':'active'}">
   <div class="between"><div class="row"><h3>飞书名单</h3>${platform?pill('备用'):pill('当前使用','purple')}</div>
    ${platform?'<button type="button" class="btn small" id="ops-choose-feishu" disabled>切换到飞书名单</button>':''}</div>
   <p class="hint" id="ops-source-status" role="status">正在检查已保存的飞书配置…</p>
   <button type="button" class="btn link small" id="ops-show-feishu" aria-controls="roster-sources-panel" aria-expanded="false">飞书名单配置 ${icon('down',14)}</button>
   <div id="roster-sources-panel" hidden></div>
  </section>
 </div>`;
 drawer('名单来源',body,btn('关闭','closeDrawer()'),820);
 const root=byId('roster-sources-panel'),button=byId('ops-show-feishu'),choose=byId('ops-choose-feishu');
 const status=byId('ops-source-status');
 if(choose)choose.onclick=()=>opsRosterConfirm(false);
 button.onclick=()=>{
  root.hidden=!root.hidden;
  button.setAttribute('aria-expanded',String(!root.hidden));
  if(!root.hidden&&root.dataset.error)root.editor.open();
 };
 root.editor=window.createRosterSources({
  root,h:e,showToast:toast,canEdit:()=>opsPermissions.roster==='use',ask:msg=>confirm(msg),
  workflowTime:value=>formatBeijingTime(value)||'时间未记录',
  api:(url,{method='GET',body}={})=>opsFetch(url,{method,...(body?{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})}),
  onList:sources=>{
   root.dataset.error=sources?'':'1';
   const active=sources?.filter(s=>s.enabled).length||0;
   if(choose)choose.disabled=!active;
   status.textContent=!sources?'未能读取已保存的来源，展开配置重试。':active?
    `已启用 ${active} 个表格来源。使用飞书名单时，核对前会重新读取这些工作表。`:'暂无已启用的来源。请先配置飞书表格，再切换名单。';
  }
 });
 root.editor.open();
}
function opsRosterConfirm(platform){
 const root=byId('roster-sources-panel');
 if(root.editor.hasDraft())return toast('请先保存或取消飞书名单配置的修改');
 if(platform&&!members('all').length)return toast('请先在玩家管理中添加在群成员');
 const name=platform?'平台名单':'飞书名单';
 modal('切换到'+name,`<p>确认让所有运营人员改用${name}？此后质量标注和奖励整理将按这份名单核对。已有批次不变。</p>`,
  btn('取消','closeModal()')+btn('确认切换','opsRosterChange('+platform+')','primary'));
}
function opsRosterChange(platform){
 if(opsStopped||platform===db.usePlatformRoster)return;
 const name=platform?'平台名单':'飞书名单';
 db.usePlatformRoster=platform;
 logAction('切换共享名单来源 · '+name);
 closeAll();render();
 queueMicrotask(async()=>{await opsSaving;if(!opsStopped)toast('已切换到'+name)});
}
