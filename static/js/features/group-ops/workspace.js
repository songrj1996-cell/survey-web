/* The operations page keeps its own DOM, theme and feature names. Writes are bound
   to the login. Each UI action snapshots changed sections before queuing
   the next revision, so review/lock/payment transitions cannot be coalesced. */
const opsEndpoint='/api/group-operations';
const opsScripts=[
 'base','players','case-images','agenda','agenda-edit','calendar','calendar-items','entry-business','task-language-import','task-languages','tasks','items','quality','stats','home','settings','followup','periods',
 'rpt-data','rpt-archive','rpt-base','rpt-weeks','rpt-overview','rpt-tasks','rpt-people',
 'rpt-profile','rpt-notes','crew','crew-rules','crew-editor','crew-recruit','crew-handoff','migration','imports','player-updates','shell'
];
let opsState,opsUser,TODAY,opsPermissions,opsVersion,opsReady=false,opsStopped=false;
let opsSaving=null,opsPending=[],opsMessages=[],opsPrevious={},opsInitial={},opsWorkspace;

function opsLocation(){
 const u=new URL(location.href);
 u.searchParams.delete('models');
 u.hash=page;
 if(scope==='all')u.searchParams.delete('group');else u.searchParams.set('group',scope);
 if(page==='crew')u.searchParams.set('tab',crewTab);else u.searchParams.delete('tab');
 if(page==='calendar'&&calSource)u.searchParams.set('calendarSource',calSource);else u.searchParams.delete('calendarSource');
 history.replaceState(null,'',u);
 window.parent.GroupNav?.sync(window,page);
}
function opsLegacy(target){
 const mode=({quality:'annotate',rewards:'reward'})[target];
 if(mode&&opsPermissions[mode])window.parent.switchMode(mode,{home:true});
 else toast('当前账号没有该功能权限')
}
function opsMayLeave(){
 if(!opsReady)return true;
 opsCapture();
 if(opsStopped||opsPending.length||opsSaving){
  toast(opsStopped?'请先处理同步提示。':'正在保存更改，请稍后切换。');
  return false;
 }
 const form=document.querySelector('.layer.show :is(input:not([type=hidden]),textarea,select)');
 if(form&&!confirm('当前窗口的内容尚未提交，确定离开吗？'))return false;
 return true;
}
function about(){
 modal('使用说明',`<div class="stack ops-help">
 <div class="notice">${window.opsSandbox?'当前为隔离测试环境。':''}${window.opsSharedWorkspace?'有权限的同事共同维护整个群组工作台，包括名单、排期、违规截图和运营备注。':'当前服务仍使用旧版工作台。'}时间均按北京时间计算。</div>
 <p><b>玩家和群组</b>同一玩家可加入多个群。在「玩家管理 → 更多操作」可以迁入名单和历史记录，或在成员更替中导入游戏招募结果。退出某一群时保留其他群的身份。</p>
 <p><b>运营事项</b>首页在办事项按今天的排期显示，截止当天仍在办。从首页、运营事项或日历点同一条排期可直接编辑。已登记发布的任务打开详情，保留发布时锁定的字段。发奖提醒来自单独的运营排期，跨群只提醒一次。任务的预计发放日期和结算状态不会生成额外待办。</p>
 <p><b>内部记录</b>选择需求人、填写 @姓名、登记发布或提醒都不会向同事或玩家发消息。有群组管理权限的同事可在工作台查看记录。</p>
 <p><b>任务和奖励</b>按排期锁定参与名单，再关联反馈、复核质量、生成发放批次。公告、邀请、实际发奖与社群变更由运营在对应渠道执行。平台保存执行记录。</p>
 <p><b>自动清退</b>每个群单独启用。服务运行时按期重新核对，变更名单后会生成待跟进的外部操作。请在执行前核对最新状态。</p>
 <p><b>运营复盘</b>按发奖日查看历史记录，补充运营总结，预览周报。缺少的统计不按零填充。</p>
 <div class="row">${btn('查看历史排期',`showItems('全部时间','历史排期')`,'','calendar')}${btn('迁移方案',`go('players');migrationPlan()`,'','file')}</div></div>`,btn('知道了','closeModal()','primary'),600)
}
function opsStatus(){return opsStopped?'同步暂停':opsPending.length?'保存中…':window.opsSandbox?'隔离测试 · 已保存':'已保存'}
function opsPaint(){const el=document.getElementById('ops-save');if(el)el.textContent=opsStatus()}
function opsLog(text){
 opsMessages.unshift(String(text));
 db.logs.unshift({actor:opsUser,time:new Date().toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}),msg:String(text)});
 queueMicrotask(opsCapture)
}
// Snapshotting runs on every click. Reuse the full JSON while both metadata and
// the original image strings are unchanged, including across unrelated saves.
let opsCaseCache;
function opsCaseSnapshot(rows){
 const photos=[];
 const meta=JSON.stringify(rows,(key,value)=>{
  if((key==='reasonImages'||key==='descImages')&&Array.isArray(value)){
   photos.push(...value);return value.length;
  }
  return value;
 });
 if(opsCaseCache?.meta===meta&&photos.length===opsCaseCache.photos.length&&photos.every((s,i)=>s===opsCaseCache.photos[i]))return opsCaseCache.raw;
 const raw=JSON.stringify(rows);
 opsCaseCache={meta,photos,raw};
 return raw;
}
function opsSnapshot(){
 return Object.fromEntries(Object.keys(opsState).filter(k=>k!=='logs').map(k=>[k,k==='cases'?opsCaseSnapshot(opsState[k]):JSON.stringify(opsState[k])]))
}
function opsCapture(){
 if(!opsReady||opsStopped)return;
 const snapshot=opsSnapshot();
 const changed=Object.keys(snapshot).filter(k=>snapshot[k]!==opsPrevious[k]);
 if(!opsMessages.length&&!changed.length)return;
 const changes={},upserts={},order={};
 // A calendar edit must not submit defaults populated by other modules on startup.
 const calendarOnly=changed.length&&changed.every(k=>['calendarItems','agendaGroups','agendaDeadlines','businessLines','usePlatformRoster'].includes(k));
 for(const [key,raw] of Object.entries(snapshot)){
  if(calendarOnly&&!changed.includes(key))continue;
  if(raw===opsInitial[key])continue;
  const value=JSON.parse(raw);
  if(!['players','tasks','batches','crewBatches','cases','recruits'].includes(key)){
   changes[key]=value;continue
  }
  const original=new Map(JSON.parse(opsInitial[key]||'[]').map(row=>[row.id,JSON.stringify(row)]));
  upserts[key]=value.filter(row=>original.get(row.id)!==JSON.stringify(row));
  const ids=value.map(row=>row.id);
  if(JSON.stringify(ids)!==JSON.stringify([...original.keys()]))order[key]=ids;
 }
 if(calendarOnly){
  for(const key of changed)opsInitial[key]=snapshot[key];
 }else opsInitial=snapshot;
 opsPrevious=snapshot;
 const change_id=Array.from(crypto.getRandomValues(new Uint32Array(4))).join('_');
 opsPending.push({workspace:opsWorkspace,changes,upserts,order,messages:opsMessages,change_id});
 opsMessages=[];opsPaint();opsDrain()
}
function opsRequest(suffix='',args={}){return opsFetch(opsEndpoint+suffix,args)}
async function opsFetch(url,args={}){
 const res=await fetch(url,{cache:'no-store',credentials:'same-origin',...args});
 const data=await res.json().catch(()=>null);
 if(!res.ok||!data){
   const err=new Error(typeof data?.detail==='string'?data.detail:res.status===401?'登录已过期，请重新登录。':`操作失败（${res.status}），请检查服务或权限。`);
   err.code=res.status;throw err
 }
 return data
}
function opsFailure(err){
 opsStopped=true;opsPaint();
 const box=document.getElementById('ops-problem');
 document.getElementById('ops-problem-title').textContent=err.code===409?'服务器记录已更新':opsPending.length?'更改尚未保存':'无法同步工作台';
 document.getElementById('ops-error').textContent=err.message;
 document.getElementById('ops-retry').hidden=!opsPending.length||[403,409,422].includes(err.code);
 document.getElementById('ops-local').hidden=!opsPending.length||[401,403].includes(err.code);
 box.oncancel=ev=>ev.preventDefault();
 if(!box.open)box.showModal()
}
function opsDraftDownload(){
 if(!confirm('未保存的更改可能含玩家账号、聊天截图、答卷或运营私密备注。确认仅保存到受保护的本地目录？'))return;
 const link=document.createElement('a');
 const url=URL.createObjectURL(new Blob([JSON.stringify({version:opsVersion,pending:opsPending})],{type:'application/json'}));
 link.href=url;link.download='群组未保存更改-'+TODAY+'.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),30000)
}
function opsReload(){opsReady=false;location.reload()}
function opsRetry(){opsStopped=false;document.getElementById('ops-problem').close();opsDrain()}
function opsDrain(){
 if(opsSaving||opsStopped)return opsSaving;
 opsSaving=(async()=>{
  try{
   while(opsPending.length){
    const job=opsPending[0];
    const result=await opsRequest('',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:opsVersion,...job})});
    opsVersion=result.version;
    opsPending.shift();
    const offset=opsPending.reduce((sum,item)=>sum+item.messages.length,0)+opsMessages.length;
    db.logs.splice(offset,job.messages.length,...result.logs);
   }
  }catch(err){opsFailure(err)}
  finally{opsSaving=null;opsPaint()}
 })();
 return opsSaving
}
async function opsCheck(){
 if(!opsReady||opsStopped||opsPending.length||opsSaving)return false;
 const version=opsVersion;
 try{
  const remote=await opsRequest('?version_only=true');
  if(opsVersion!==version||opsPending.length)return false;
  if(remote.workspace!==opsWorkspace){
   opsFailure({code:403,message:'登录账号已变化，请重新载入工作台。'});return false
  }
  // A new Beijing date alone can refresh the schedule without writing tasks or discarding an open edit.
  if(remote.version===version&&remote.today!==TODAY&&rpValidDate(remote.today)&&['home','tasks','calendar'].includes(page)){
   if(document.querySelector('.layer.show, #scope-menu:popover-open')||document.activeElement.matches('input,textarea,select'))return false;
   if(calDate===TODAY)calDate=remote.today;
   TODAY=remote.today;
   render();
  }
  if(remote.version!==version||remote.today!==TODAY){
   opsFailure({code:409,message:'共享工作台已更新，或已进入新的一天。请载入最新数据后继续。'});return false
  }
  return true
 }catch(err){toast('暂时无法核对服务器版本，请检查连接');return false}
}
async function opsRequireSaved(){
 opsCapture();
 while(opsSaving)await opsSaving;
 return opsCheck()
}
function opsScript(name){
 return new Promise((resolve,reject)=>{
  const node=document.createElement('script');node.async=false;
  const version='entry-31';
  node.src='/static/js/features/group-ops/'+name+'.js?v='+version;
  node.onload=resolve;node.onerror=()=>reject(new Error('工作台模块加载失败，请刷新重试'));
  document.head.append(node)
 })
}
async function opsStart(){
 const initial=await opsRequest();
 opsState=initial.state;opsVersion=initial.version;opsUser=initial.actor||'群组运营';TODAY=initial.today;
 window.opsSandbox=initial.sandbox;opsPermissions=initial.permissions;opsWorkspace=initial.workspace;
 window.opsSharedWorkspace=initial.sharedWorkspace===true;
 window.opsPlatformTranslation=initial.platformTranslation===true;
 opsInitial=opsSnapshot();
 await Promise.all(opsScripts.map(opsScript));
 const u=new URL(location.href);
 const requested=u.hash.slice(1);
 page=Object.hasOwn(navs,requested)?requested:'home';
 if(page==='calendar')calSource=u.searchParams.get('calendarSource')||'';
 scope=normalizeScope(u.searchParams.get('group'));
 const tab=u.searchParams.get('tab');
 if(['join','plans','rules','list'].includes(tab))crewTab=tab;
 render();opsPrevious=opsSnapshot();opsReady=true;
 window.opsNavigate=key=>{
  if(!Object.hasOwn(navs,key))return;
  if(key==='tasks')showItems();else go(key);
  opsCheck();
 };
 for(const event of ['click','change','submit'])document.addEventListener(event,opsCapture);
 window.addEventListener('beforeunload',ev=>{if(opsReady&&(opsPending.length||opsMessages.length)){ev.preventDefault();ev.returnValue=''}});
 window.parent.GroupNav?.ready(window,page);
 document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&window.frameElement?.offsetWidth)opsCheck()});
 window.setInterval(()=>{if(!document.hidden&&window.frameElement?.offsetWidth&&!document.querySelector('.layer.show')&&!document.activeElement.matches('input,textarea,select'))opsCheck()},60000);
}
if(window.frameElement?.id==='group-frame'&&window.parent.GroupNav)opsStart().catch(error=>{
 const main=document.getElementById('main');
 main.innerHTML='<div class="card pad stack"><h2>无法打开群组工作台</h2><p></p><div class="row"><button class="btn primary" onclick="location.reload()">重试</button></div></div>';
 main.querySelector('p').textContent=error.message
})
