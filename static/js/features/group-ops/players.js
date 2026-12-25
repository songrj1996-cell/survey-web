const plState={scope:'',mode:'active',term:'',filters:{},checked:new Set(),page:1,more:false};
const plById=id=>document.getElementById(id);
const plCases=p=>db.cases.filter(c=>c.pid===p.id);
const plPending=p=>plCases(p).some(c=>c.status==='待处理'&&scopeOK(c.gid));
const plGroupLabels=ids=>ids.map(g=>groupTag(g)).join(' ');
const plOpt=(v,t,sel)=>`<option value="${e(v)}" ${v===sel?'selected':''}>${e(t)}</option>`;
const plGroupOpts=(ids,sel)=>{
 const options=groups.filter(g=>!ids||ids.includes(g.id));
 const chosen=multiScope(sel)?options.find(g=>scopeIncludes(sel,g.id))?.id:sel;
 return options.map(g=>plOpt(g.id,g.name,chosen)).join('');
};
const plValue=v=>v==null||v===''?'—':e(v);
const plPerson=p=>`<div class="pl-person">${avatar(p)}<span><strong>${e(p.name)}</strong><small>${e(p.id)}${p.region?' · '+e(p.region):''}</small></span></div>`;
const plInput=(id,label,val='',opts='')=>`<label class="field">${e(label)}<input id="pl-${id}" value="${e(val||'')}" ${opts}></label>`;
const plField=id=>plById('pl-'+id).value.trim();
const plDay=d=>d?e(d):'日期未记录';
function plRule(p) {
  const rs=p.groups.filter(scopeOK).map(gid=>db.rules.find(r=>r.gid===gid)).filter(Boolean);
  const low=rs.some(r=>chatActive(p,r.gid)===false);
  const missing=!rs.length||rs.some(r=>r.chatMin!=null&&getChat(p,r.gid)==null);
  return !p.active?'left':low?'low':missing?'missing':rs.some(r=>r.chatMin!=null)?'ok':'free';
}
function plRuleTag(p){
  const [label,tone]={left:['已离群','neutral'],low:['发言偏少','amber'],missing:['缺记录','neutral'],ok:['发言达标','green'],free:['不考核','neutral']}[plRule(p)];
  return pill(label,tone);
}
function plReset(scopeChanged=false){
  Object.assign(plState,{scope,mode:'active',term:'',filters:{},checked:new Set(),page:1,more:false});
  if(!scopeChanged) render();
}
function plActions(){
  const rules=group(scope)?btn('群组规则',`ruleEdit('${scope}')`,'','settings'):'';
  const more=`<div class="pl-tools">
    <button type="button" class="btn" id="pl-more-trigger" popovertarget="pl-more-menu">更多操作 ${icon('down',14)}</button>
    <div id="pl-more-menu" popover="auto" role="group" aria-label="更多操作" onbeforetoggle="if(event.newState==='open')plPrepareMenu(this)">
      ${btn('迁移方案','this.parentElement.hidePopover();migrationPlan()','','file')}
      ${btn('参与总表','this.parentElement.hidePopover();matrix()','','tasks')}
      ${btn('成员更替',"crewGo('rules')",'','refresh')}
      ${btn('招募管理',"go('recruitment')",'','users')}
    </div>
  </div>`;
  return rules+btn('导出名单','plExportOpen()','','file')+more+btn('添加成员','addPlayer()','primary','plus');
}
function plPrepareMenu(menu){
  const box=byId('pl-more-trigger').getBoundingClientRect();
  menu.style.left=Math.max(8,Math.min(box.right-160,innerWidth-168))+'px';
  menu.style.top=(box.bottom+6)+'px';
}
function playersPage(){
  if(plState.scope!==scope)plReset(true);
  const pop=scopedPlayers(),s=plState;
  const stats=[['active','在群成员',p=>p.active],['low','发言偏少',p=>plRule(p)==='low'],['missing','发言缺记录',p=>plRule(p)==='missing'],['case','违规待处理',plPending],['left','离群档案',p=>!p.active]];
  const filter=(key,title,opts)=>`<label class="pl-filter"><span>${e(title)}</span><select onchange="plState.filters['${key}']=this.value;plState.page=1;render()">${plOpt('','全部',s.filters[key])}${opts.map(a=>plOpt(a[0],a[1],s.filters[key])).join('')}</select></label>`;
  const list=k=>[...new Set(pop.map(p=>p[k]).filter(Boolean))].sort().map(v=>[v,v]);
  const tri=[['yes','是'],['no','否'],['unknown','未记录']];
  return heading('玩家管理','按玩家统一管理四个群的成员、参与记录与身份变更。',plActions())+`
    <div class="card pl-sheet">
    <div class="pl-summary">${stats.map(([id,title,pred])=>`<button class="${s.mode===id?'pl-current':''}" onclick="plState.mode='${id}';plState.page=1;render()"><span>${e(title)}</span><strong>${fmt(pop.filter(pred).length)}</strong></button>`).join('')}</div>
    <div class="pl-toolbar row">
      <label class="pl-search">${icon('search',17)}<input placeholder="搜索玩家、游戏 ID、社群账号" value="${e(s.term)}" oninput="plState.term=this.value;plRefresh(true)"></label>
      ${filter('region','地区',list('region'))}${filter('lane','分路',list('lane'))}
      ${btn('更多筛选'+(Object.values(s.filters).filter(Boolean).length?' · '+Object.values(s.filters).filter(Boolean).length:''),'plState.more=!plState.more;render()',s.more?'primary':'','filter')}${btn('重置','plReset()','link')}
    </div>
    ${s.more?`<div class="row pl-more">${filter('rank','段位',list('rank'))}${filter('adv','测试服',tri)}${filter('updated','资料已更新',tri)}</div>`:''}
    <div id="pl-results">${plResults()}</div>
    </div><div class="pl-foot">${icon('alert',14)}<span>${db.rules.filter(r=>scopeOK(r.gid)).map(r=>e(group(r.gid).short)+' '+(r.chatMin==null?'不考核发言':'近两月发言 ≥ '+e(r.chatMin))).join('　·　')}。${group(scope)?'':'选择单个群组后可调整群组规则。'}分路和段位以最近登记为准。名单任务数按群显示，未记录的数值用「—」表示。</span></div>`;
}
function plFiltered(){
  const {mode,term,filters}=plState;
  return scopedPlayers().filter(p=>{
    if(mode==='case'?!plPending(p):mode==='active'?!p.active:plRule(p)!==mode)return false;
    if(term.trim()&&![p.id,p.name,crewAccount(p,'g1'),crewAccount(p,'wa'),p.ori,p.test,p.heroes].join(' ').toLowerCase().includes(term.trim().toLowerCase()))return false;
    return Object.entries(filters).every(([k,v])=>!v||(['adv','updated'].includes(k)?p[k]==null?'unknown':p[k]?'yes':'no':p[k])===v);
  });
}
function plRefresh(first=false){if(first)plState.page=1;plById('pl-results').innerHTML=plResults()}
function plChoose(ids,yes){
 ids.forEach(id=>yes?plState.checked.add(id):plState.checked.delete(id));
 refreshTableInPlace('#pl-results .table-wrap',plRefresh);
}
function plChosen(){return [...plState.checked].filter(id=>player(id)?.active&&player(id).groups.some(scopeOK))}
function plExportOpen(){
 const selected=plChosen(),filtered=plFiltered().map(p=>p.id),all=db.players.map(p=>p.id);
 const options=[
  ['filtered','当前筛选结果',filtered,scopeLabel()+' · 包含全部分页'],
  ['selected','已勾选玩家',selected,scopeLabel()+' · 包含跨页勾选'],
  ['all','全部玩家',all,'全部群组 · 包含离群档案，不受当前筛选限制']
 ];
 const initial=selected.length?'selected':filtered.length?'filtered':'';
 modal('导出名单',`<div id="pl-export" class="stack">
   <div class="pl-export-options" role="radiogroup" aria-label="导出范围">
    ${options.map(([key,label,ids,hint])=>`<label>
      <input type="radio" name="pl-export-mode" value="${key}" ${key===initial?'checked':''} ${ids.length?'':'disabled'} onchange="byId('pl-export-save').disabled=false">
      <span class="grow"><b>${label}</b><span class="hint">${e(hint)}</span></span><strong>${fmt(ids.length)} 人</strong>
    </label>`).join('')}
   </div>
   <p class="hint">Excel 包含「玩家名单」和「分群明细」。同一玩家在名单中只列一次，发言数和任务数按群查看。文件含账号信息，请妥善保管。</p>
   <div role="status" id="pl-export-status">${all.length?'':'当前没有可导出的玩家'}</div>
  </div>`,btn('取消','closeModal()')+`<button class="btn primary" id="pl-export-save" type="button" onclick="plExportSave()" ${initial?'':'disabled'}>导出 Excel</button>`);
 const panel=byId('pl-export');
 panel.ids={filtered,selected,all};panel.scope=scope;
}
async function plExportSave(){
 const panel=byId('pl-export'),save=byId('pl-export-save'),status=byId('pl-export-status');
 const mode=panel.querySelector(':checked')?.value;
 if(save.disabled||!panel.ids[mode]?.length)return;
 const choices=[...panel.querySelectorAll('input:enabled')];
 save.disabled=true;
 choices.forEach(input=>input.disabled=true);
 status.textContent='正在核对已保存的名单…';
 try{
  if(!await opsRequireSaved())throw Error('暂时无法核对已保存的名单，请稍后重试。');
  if(!panel.isConnected||panel.scope!==scope)return;
  status.textContent='正在生成 Excel…';
  const response=await fetch(opsEndpoint+'/players/export',{
   method:'POST',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({workspace:opsWorkspace,version:opsVersion,player_ids:panel.ids[mode],
    group_ids:scopeIds(mode==='all'?'all':scope)})
  });
  if(!response.ok){
   const body=await response.json().catch(()=>null);
   const detail=typeof body?.detail==='string'?body.detail:'无法导出名单，请检查登录和权限后重试。';
   if(response.status===409&&panel.isConnected)opsFailure({code:409,message:detail});
   throw Error(detail);
  }
  const file=await response.blob();
  if(!file.size||!file.type.includes('spreadsheetml.sheet'))throw Error('未收到有效的 Excel 文件，请重试。');
  if(!panel.isConnected||panel.scope!==scope)return;
  const link=document.createElement('a'),url=URL.createObjectURL(file);
  link.href=url;link.download=`玩家名单-${mode==='all'?'全部玩家':mode==='selected'?'已勾选':'筛选结果'}-${TODAY}.xlsx`;
  document.body.appendChild(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
  closeModal();toast(`已生成 ${fmt(panel.ids[mode].length)} 人的玩家名单`);
 }catch(error){
  if(panel.isConnected)status.textContent=error instanceof TypeError?'网络连接失败，请重试。':error.message;
 }finally{
  save.disabled=false;
  choices.forEach(input=>input.disabled=false);
 }
}
// A roster change records the platform entry day, never the period covered by the source data.
const plProfileKeys=['lane','rank','updated'];
function plMarkRecorded(p,key,value,gid){
 const field=gid?key+':'+gid:key;
 if(value==null||value===''){
  if(p.rosterRecordedOn)delete p.rosterRecordedOn[field];
 }else (p.rosterRecordedOn??={})[field]=TODAY;
}
function plRecordedValue(p,key,value,gid){
 if(value==null||value==='')return '—';
 const day=p.rosterRecordedOn?.[gid?key+':'+gid:key];
 const label=typeof value==='boolean'?(value?'是':'否'):value;
 return `${e(label)}<small>${rpValidDate(day)&&day<=TODAY?e(day)+' 登记':'登记日期未知'}</small>`;
}
function plRosterInfo(p){
 const metrics=[['分路','lane'],['段位','rank'],['资料已更新','updated']];
 return `<section class="pl-roster">
  <h3>最近登记的资料</h3>
  <p class="hint">分路和段位由各群共用，不随游戏实时更新。「资料已更新」是名单标记，未记录对应周期。</p>
  <div class="pl-metrics">${metrics.map(([title,key])=>`<div><span class="hint">${title}</span>${plRecordedValue(p,key,p[key])}</div>`).join('')}</div>
  <h3>分群统计</h3>
  <p class="hint">发言数和任务数按群登记。名单任务数未记录统计起止日期，下方日期是平台登记日。</p>
  <div class="table-wrap"><table><thead><tr><th>所属群组</th><th>近两月发言数</th><th>名单任务数</th></tr></thead>
   <tbody>${p.groups.map(g=>`<tr><td>${groupTag(g)}</td><td>${plRecordedValue(p,'chat',getChat(p,g),g)}</td><td>${plRecordedValue(p,'count',crewCount(p,g),g)}</td></tr>`).join('')}</tbody></table></div>
 </section>`;
}
function plValuesByGroup(p,read){
 return `<div class="pl-lines">${p.groups.filter(scopeOK).map(g=>`<span>${plValue(read(p,g))}</span>`).join('')}</div>`;
}
function plResults(){
  const s=plState,all=plFiltered(),size=12,last=Math.max(1,Math.ceil(all.length/size));
  s.page=Math.max(1,Math.min(s.page,last));
  const rows=all.slice((s.page-1)*size,s.page*size),canSelect=rows.filter(p=>p.active),chosen=plChosen();
  const allCheck=canSelect.length>0&&canSelect.every(p=>s.checked.has(p.id));
  return `<div class="between pl-bar ${chosen.length?'pl-selected':''}"><div class="row"><span>筛选结果 <strong>${fmt(all.length)}</strong> 人</span>${chosen.length?`<strong>跨页已选 ${fmt(chosen.length)} 人</strong>${btn('清空选择','plState.checked.clear();plRefresh()','link')}`:''}</div>
    <div class="row">
      ${all.some(p=>p.active&&!s.checked.has(p.id))?btn('选择全部筛选结果','plChoose(plFiltered().filter(p=>p.active).map(p=>p.id),true)','link'):''}
      ${chosen.length?btn('批量清退','crewManual()','small danger')+btn('批量加群','plBatchGroup()','small','users'):''}
      ${chosen.length||s.mode!=='left'?btn('批量更新资料','plBulkOpen()','primary small','edit'):''}
    </div></div>
    <div class="table-wrap"><table class="pl-table"><thead><tr><th><input type="checkbox" aria-label="选择当前页" ${allCheck?'checked':''} ${canSelect.length?'':'disabled'} onchange="plChoose([${canSelect.map(p=>"'"+e(p.id)+"'").join(',')}],this.checked)"></th><th>玩家 / 地区</th><th>正式服 ID</th><th>测试服 ID</th><th>分路 / 段位<span class="pl-sub">最近登记</span></th><th>所属群组</th><th>发言数<span class="pl-sub">近两月</span></th><th>名单任务数<span class="pl-sub">周期未记录</span></th><th>状态</th><th></th></tr></thead><tbody>
    ${rows.map(p=>`<tr class="clickable ${s.checked.has(p.id)&&p.active?'pl-checked':''}" onclick="openPlayer('${e(p.id)}')"><td onclick="event.stopPropagation()"><input type="checkbox" aria-label="选择${e(p.name)}" ${p.active?s.checked.has(p.id)?'checked':'':'disabled'} onchange="plChoose(['${e(p.id)}'],this.checked)"></td>
    <td>${plPerson(p)}</td><td class="pl-game-id">${plValue(p.ori)}</td><td class="pl-game-id">${plValue(p.test)}</td>
    <td class="pl-role">${plValue(p.lane)}<span class="pl-sub">${plValue(p.rank)}</span></td><td><div class="pl-lines">${plGroupLabels(p.groups.filter(scopeOK))}</div></td>
    <td>${plValuesByGroup(p,getChat)}</td><td>${plValuesByGroup(p,crewCount)}</td><td>${plPending(p)?pill('违规待处理','red'):plRuleTag(p)}</td><td>${icon('right')}</td></tr>`).join('')}</tbody></table></div>
    ${!rows.length?empty('当前条件下暂无成员'):''}
    <div class="between pl-bottom"><span class="hint">每页 ${size} 人</span><div class="row"><button class="btn small" ${s.page===1?'disabled':''} onclick="plState.page--;plRefresh()">${icon('left')}</button>${s.page} / ${last}<button class="btn small" ${s.page===last?'disabled':''} onclick="plState.page++;plRefresh()">${icon('right')}</button></div></div>`;
}
function plArchive(p,tab){
  const hist=p.history||[];
  if(tab==='log')return (p.changes||[]).length?p.changes.map(v=>`<div class="pl-record">${e(v)}</div>`).join(''):empty('暂无变更记录');
  if(tab==='cases')return plCases(p).length?plCases(p).map(c=>plCaseRow(c)).join(''):empty('暂无违规记录');
  if(tab==='tasks'){
    const ts=db.tasks.filter(t=>!t.deleted&&!t.archive&&t.audience.includes(p.id));
    const records=hist.filter(h=>h.kind==='task'&&!h.demo&&!ts.some(t=>t.id===h.tid));
    return ts.map(t=>{const rs=t.responses.filter(r=>r.pid===p.id);return `<div class="pl-record between clickable" onclick="openTask('${e(t.id)}','audience')"><div class="grow">${e(t.title)} <div class="pl-sub">${e(t.end)} 截止 · ${e(t.status)}</div></div>${rs.length?pill(rs.map(r=>r.grade).join(' / '),'blue'):pill(t.exempt?.includes(p.id)?'已豁免':t.status==='待发布'?'待发布':'未提交')}</div>`}).join('')+records.map(h=>`<div class="pl-record between"><div class="grow">${e(h.title)}<div class="pl-sub">${plDay(h.date)} · 历史发奖日</div></div>${h.excellent?pill('优秀','purple'):h.valid==null?pill('未记录'):h.valid?pill('有效','green'):pill('无效','red')}</div>`).join('')+(!ts.length&&!records.length?empty('暂无任务明细'):'');
  }
  if(tab==='rewards'){
    const items=db.batches.flatMap(b=>b.items.filter(i=>i.pid===p.id).map(i=>({...i,date:b.date,status:b.status,bid:b.id}))).concat(hist.filter(h=>h.kind==='reward'&&!h.demo&&!db.batches.some(b=>b.id===h.bid)));
    return items.length?items.map(i=>`<div class="pl-record between ${i.bid?'clickable':''}" ${i.bid?`onclick="openBatch('${e(i.bid)}')"`:''}><div class="grow">${e(i.title)}<div class="pl-sub">${plDay(i.date)} · ${e(i.status||'历史发奖日')}</div></div><strong>${plValue(i.amount)} 钻</strong></div>`).join(''):empty('暂无奖励记录');
  }
  const identity=[['正式服 ID',p.ori],['测试服 ID',p.test],['Discord 账号',crewAccount(p,'g1')],['WhatsApp 账号',crewAccount(p,'wa')]];
  const fields=[[p.joined?'入群日期':'入群批次',p.joined||p.batch],['所在地区',p.region],['生涯最高段位',p.peakRank],['常用职业',p.role],['年龄段',p.ageBand],['性别',p.gender],['常用英雄',p.heroes],['设备',p.device]];
  const grid=items=>`<div class="pl-info">${items.map(([k,v])=>`<div><span>${e(k)}</span>${plValue(v)}</div>`).join('')}</div>`;
  return grid(identity)+plRosterInfo(p)+grid(fields)+`<div class="pl-record"><div class="hint">运营备注</div>${plValue(p.note)}</div>`;
}
function openPlayer(pid,tab='info'){
 const p=player(pid); if(!p)return;
 const tabs=[['info','玩家资料'],['tasks','任务参与'],['rewards','奖励记录'],['cases','违规记录'],['log','变更记录']];
 if(!tabs.some(a=>a[0]===tab))tab='info';
 drawer('玩家档案',`<div class="stack"><div class="between pl-profile">${plPerson(p)}<div class="row">${plGroupLabels(p.groups)}${plRuleTag(p)}</div></div><div class="tabs">${tabs.map(([k,v])=>`<button class="${tab===k?'active':''}" onclick="openPlayer('${e(pid)}','${k}')">${e(v)}</button>`).join('')}</div><div>${plArchive(p,tab)}</div></div>`,
 (p.active?btn('登记违规',`plNewCase('${pid}')`,'','shield')+btn('办理离群',`plLeave('${pid}')`):'')+btn(p.active?'编辑资料与分群':'重新入群',`plEdit('${pid}')`,'primary','edit'));
}

let plSequence=[...db.players,...(db.recruits||[]),...db.cases]
 .reduce((n,p)=>Math.max(n,Number(/^[PRC]D(\d+)$/.exec(p.id)?.[1]||0)),0);
function plNext(prefix){
 const entries=prefix==='P'?db.players:prefix==='C'?db.cases:db.recruits;
 let id;
 do{id=prefix+'D'+(++plSequence).toString().padStart(3,'0')}while(entries.some(row=>row.id===id));
 return id
}
function plAppend(p,msg){(p.changes||=[]).unshift(TODAY+' · '+msg);logAction(p.name+' · '+msg)}
function addPlayer(){plEdit('')}
function plEdit(pid='',recruitId=''){
 const rec=plRecruits.find(r=>r.id===recruitId);
 const p=pid?player(pid):{name:rec?.name||'',channel:rec?.channel||'',region:rec?.region||'',groups:rec?[rec.gid]:scope==='all'?[]:scopeIds(),joined:TODAY};
 const tri=(id,label,v)=>`<label class="field">${label}<select id="pl-${id}">${plOpt('','未记录','')}${plOpt('y','是',v===true?'y':'')}${plOpt('n','否',v===false?'n':'')}</select></label>`;
 modal(rec?'确认入群':!pid?'添加成员':p.active?'编辑资料与分群':'重新入群',`<div class="form-grid">
 <div class="wide"><h3>所属群组</h3><div class="pl-checks">${groups.map(g=>`<label><input name="pl-gids" type="checkbox" value="${e(g.id)}" ${p.groups.includes(g.id)?'checked':''} ${rec?.gid===g.id?'disabled':''}>${groupTag(g.id)}</label>`).join('')}</div></div>
 ${plInput('name','玩家昵称 *',p.name,'maxlength="48"') }${plInput('channel','Discord 账号',crewAccount(p,'g1'))}${plInput('wa','WhatsApp 账号',crewAccount(p,'wa'))}${plInput('ori','正式服 ID · 发奖用 uid(zoneid)',p.ori,'placeholder="如 100001(3018)"')}${plInput('region','地区',p.region)}${tri('adv','有测试服',p.adv)}${plInput('test','测试服 ID',p.test)}
 ${plInput('lane','分路',p.lane)}${plInput('rank','段位',p.rank)}${plInput('heroes','常用英雄',p.heroes)}${plInput('device','设备',p.device)}
 ${plInput('peakRank','生涯最高段位',p.peakRank)}${plInput('role','常用职业',p.role)}${plInput('ageBand','年龄段（自愿填写）',p.ageBand)}${plInput('gender','性别（自愿填写）',p.gender)}
 ${plInput('joined',p.batch?'入群日期（批次 '+p.batch+'）':'入群日期',pid&&!p.active?TODAY:p.joined,'type="date" max="'+TODAY+'"')}${tri('updated','资料已更新',p.updated)}
 <label class="field wide">运营备注<input id="pl-note" value="${e(p.note||'')}" placeholder="记录分群调整原因、玩家偏好等"></label></div>`,btn('取消','closeModal()')+btn(rec?'确认加入名单':'保存',`plSave('${pid}','${recruitId}')`,'primary'),620);
}
function plSave(pid,rid){
 const gids=[...document.querySelectorAll('input[name="pl-gids"]:checked')].map(el=>el.value);
 const data={groups:gids,active:true};
 for(const k of ['name','region','channel','ori','test','lane','rank','heroes','device','peakRank','role','ageBand','gender','joined','note']) data[k]=plField(k);
 for(const k of ['adv','updated'])data[k]=plField(k)===''?null:plField(k)==='y';
 const accounts={Discord:plField('channel'),WhatsApp:plField('wa')};
 if(!gids.length||!data.name)return toast('请选择所属群组并填写昵称');
 for(const gid of gids)if(!accounts[crewChannel(gid)]&&(!pid||!player(pid).active||!player(pid).groups.includes(gid)||crewAccount(player(pid),gid)))return toast('请补充 '+crewChannel(gid)+' 账号');
 data.channel=accounts[crewChannel(gids[0])];
 if(data.joined>TODAY&&(!pid||player(pid).joined!==data.joined))return toast('入群日期不能晚于今天');
 if(data.adv===false&&data.test&&(!pid||player(pid).test!==data.test||player(pid).adv!==false))return toast('无测试服时请清空测试服 ID');
 if(data.test&&(!pid||player(pid).test!==data.test))data.adv=true;
 const dup=db.players.find(p=>p.id!==pid&&(['ori','test'].some(k=>data[k]&&(!pid||player(pid)[k]!==data[k])&&crEqual(data,p,k))||['g1','wa'].some(g=>{const key=crKey(accounts[crewChannel(g)]);return key&&(!pid||key!==crKey(crewAccount(player(pid),g)))&&key===crKey(crewAccount(p,g))})));
 if(dup)return toast('账号已关联 '+dup.name+'，请在原档案中调整分群');
 const p=pid?player(pid):{id:plNext('P'),history:[],changes:[],chat:null,count:null};
 const old=pid?groupNames(p.groups):'',diff=pid&&Object.keys(data).filter(k=>k!=='groups'&&k!=='active'&&(p[k]??'')!==(data[k]??''));
 const action=!pid?(rid?'招募入群':'添加成员'):!p.active?'重新入群':old!==groupNames(gids)?'调整分群，原属 '+old+' →':'更新资料';
 const oldGroups=p.active?[...p.groups]:[],removed=oldGroups.filter(g=>!gids.includes(g)),added=gids.filter(g=>!oldGroups.includes(g));
 if(removed.some(g=>crewLocked(p.id,g)))return toast('该成员有待发放奖励，请完成发放后再移出对应群');
 if(pid)crewAccountChanged(p,accounts);
 for(const key of plProfileKeys)if(!pid||diff.includes(key))plMarkRecorded(p,key,data[key]);
 Object.assign(p,data,{crewAccounts:accounts});
 if(oldGroups.length&&diff?.includes('joined')){
  const first=oldGroups[0];
  (p.crewDates??={})[first]=data.joined;
 }
 for(const gid of removed){if(p.crewDates)delete p.crewDates[gid];crewInvalidate(p.id,gid,'档案调整，已离群')}
 for(const gid of added){crewTrackJoin(p,gid,oldGroups.length?crewDay(gid):data.joined);crewInvalidate(p.id,gid,'档案调整，已入群')}
 if(!pid)db.players.unshift(p);
 for(const gid of added)crewBaseCounts[gid]=Math.max(crewBaseCounts[gid]||0,members(gid).length);
 if(rid)Object.assign(plRecruits.find(r=>r.id===rid),{status:'已入群',pid:p.id});
 plAppend(p,action+' '+groupNames(gids)+(diff?.length?' · 修改 '+diff.length+' 项资料':''));
 if(!pid)plReset(true);
 closeModal();render();openPlayer(p.id);toast('已保存玩家档案');
}
function plLeave(pid){
 const p=player(pid);
 modal('办理离群',`<div class="stack">${plPerson(p)}<div class="notice">从 ${e(groupNames(p.groups))} 全部离群，保留档案、任务及奖励记录。仅退出部分群请使用编辑分群。</div>${plInput('why','离群原因')}</div>`,btn('取消','closeModal()')+btn('确认离群',`plLeaveNow('${pid}')`,'danger'));
}
function plLeaveNow(pid){
 const p=player(pid),reason=plField('why');
 if(!reason)return toast('请填写离群原因');
 if(p.groups.some(g=>crewLocked(pid,g)))return toast('该成员有待发放奖励，请完成发放后再办理离群');
 const previous=[...p.groups];for(const g of previous)crewRemove(g,[{pid,reason}],'办理离群');
 p.groups=previous;p.channel=crewAccount(p,p.groups[0]);plState.checked.delete(pid);plAppend(p,'离开 '+groupNames(p.groups)+' · '+reason);
 closeModal();render();openPlayer(pid,'log');toast('已保留离群档案');
}
const plRecruits=db.recruits??=[];
let plRView='全部',plCView='全部';
function plTabs(labels,current,fn,rows){
 return `<div class="tabs pl-tabs">${labels.map(v=>`<button class="${v===current?'active':''}" onclick="${fn}='${v}';render()">${e(v)} ${v==='全部'?rows.length:rows.filter(x=>x.status===v).length}</button>`).join('')}</div>`;
}
function recruitmentPage(){
 const all=plRecruits.filter(r=>scopeOK(r.gid)),rows=all.filter(r=>plRView==='全部'||r.status===plRView);
 return heading('招募入群','从候选人筛选到确认入群，沿用同一份玩家档案。',btn('批量补员',"crewGo('join')",'','users')+btn('查看玩家',"go('players')",'','users')+btn('添加候选人','newRecruit()','primary','plus'))+
 `<div class="card pl-sheet">${plTabs(['全部','待筛选','待邀请','已邀请','已入群','未通过'],plRView,'plRView',all)}
 <div class="table-wrap"><table><thead><tr><th>候选人</th><th>目标群组</th><th>登记日期</th><th>招募备注</th><th>进度</th><th>操作</th></tr></thead><tbody>
 ${rows.map(r=>`<tr><td><strong>${e(r.name)}</strong> ${r.source?pill(r.source):''}<span class="pl-sub">${e(r.channel)} · ${plValue(r.region)}</span></td><td>${groupTag(r.gid)}</td><td>${e(r.date)}</td><td class="pl-wrap">${plValue(r.note)}</td><td>${pill(r.status,{'已邀请':'blue','待邀请':'purple','已入群':'green','待筛选':'amber'}[r.status])}</td><td>${r.pid?btn('查看档案',`openPlayer('${r.pid}')`,'link'):btn({'待筛选':'审核','待邀请':'邀请入群','已邀请':'确认入群','未通过':'重新筛选'}[r.status],`plStep('${r.id}')`,'link')}</td></tr>`).join('')}</tbody></table></div>${rows.length?'':empty('暂无候选人')}</div>`;
}
function newRecruit(){
 modal('添加候选人',`<div class="form-grid">${plInput('name','候选人昵称 *')}${plInput('channel','社群账号 *')}${plInput('ori','正式服 ID · 发奖用 uid(zoneid)','','placeholder="如 100001(3018)"')}${plInput('region','地区')}<label class="field">目标群组<select id="pl-gid">${plGroupOpts(null,scope)}</select></label><label class="field wide">招募备注<textarea id="pl-note"></textarea></label></div>`,btn('取消','closeModal()')+btn('加入待筛选','plAddR()','primary'));
}
function plAddR(){
 const r={id:plNext('R'),date:TODAY,status:'待筛选'};
 for(const k of ['name','channel','ori','region','gid','note'])r[k]=plField(k);
 if(!r.name||!r.channel)return toast('请填写昵称和社群账号');
 const check=crCheck(r);if(check.error)return toast(check.error);
 plRecruits.unshift(r);plRView='全部';logAction('招募登记 · '+r.name);closeModal();render();toast('已加入待筛选');
}
function plStep(id){
 const r=plRecruits.find(x=>x.id===id);
 if(r.status==='已邀请')return crSingle(id);
 const invite=r.status==='待邀请';
 modal(invite?'邀请入群':'筛选候选人',`<div class="stack"><div class="between"><strong>${e(r.name)} · ${e(r.channel)}</strong>${groupTag(r.gid)}</div><label class="field">${invite?'邀请内容（在外部渠道发出后登记）':'筛选备注'}<textarea id="pl-rnote">${e(invite?'你好，邀请你加入 '+group(r.gid).name+'，参与后续玩家调研。':r.note)}</textarea></label></div>`,btn('取消','closeModal()')+(!invite?btn('未通过',`plAdvance('${id}','未通过')`):'')+btn(invite?'登记已邀请':'通过筛选',`plAdvance('${id}','${invite?'已邀请':'待邀请'}')`,'primary'));
}
function plAdvance(id,status){
 const r=plRecruits.find(x=>x.id===id);
 if(status!=='未通过'&&crCheck(r).error)return toast(crCheck(r).error);
 if(status==='已邀请'&&!plField('rnote'))return toast('请填写邀请内容');
 r.status=status;if(status==='已邀请')r.invite=plField('rnote');else r.note=plField('rnote');logAction(r.name+' · '+status);closeModal();render();toast('招募进度已更新为'+status);
}

function plCaseTag(c){
 return pill(c.status,{'待处理':'amber','已警告':'red','已移除':'neutral','已处理':'green'}[c.status]);
}
function plCaseRow(c){
 return `<div class="pl-record between clickable" onclick="openCase('${e(c.id)}')"><div class="grow">${e(c.reason)}${caseImageBadge(c)}<div class="pl-sub">${plDay(c.date)} · ${e(group(c.gid).short)}</div></div>${plCaseTag(c)}</div>`;
}
function casesPage(){
 const all=db.cases.filter(c=>scopeOK(c.gid)),rows=all.filter(c=>plCView==='全部'||c.status===plCView);
 return heading('违规处理','登记群内违规事项，处理结果同步至玩家档案。',btn('登记违规','plNewCase()','primary','plus'))+
 `<div class="card pl-sheet">${plTabs(['全部','待处理','已警告','已移除','已处理'],plCView,'plCView',all)}
 <div class="table-wrap"><table><thead><tr><th>玩家</th><th>所属群组</th><th>登记日期</th><th>违规事项</th><th>状态</th><th>操作</th></tr></thead><tbody>${rows.map(c=>`<tr><td class="clickable" onclick="openPlayer('${e(c.pid)}','cases')">${player(c.pid)?plPerson(player(c.pid)):e(c.pid)}</td><td>${groupTag(c.gid)}</td><td>${plDay(c.date)}</td><td class="pl-wrap">${e(c.reason)}${caseImageBadge(c)}</td><td>${plCaseTag(c)}</td><td>${btn(c.status==='待处理'?'处理':'查看详情',`openCase('${c.id}')`,'link')}</td></tr>`).join('')}</tbody></table></div>${rows.length?'':empty('当前范围暂无违规记录')}</div>`;
}
function plCaseGroups(){
 const p=player(plField('pid'));plById('pl-gid').innerHTML=p&&p.active?plGroupOpts(p.groups,scope):'';
}
function plNewCase(pid=''){
 const p=player(pid);
 modal('登记违规',`<div class="stack">
  <label class="field">选择玩家<input id="pl-pid" list="pl-list" placeholder="输入玩家编号或昵称选择" oninput="plCaseGroups()" value="${e(pid)}" ${pid?'readonly':''}>
   <datalist id="pl-list">${scopedPlayers().filter(x=>x.active).map(x=>`<option value="${e(x.id)}">${e(x.name)} · ${e(groupNames(x.groups))}</option>`).join('')}</datalist></label>
  <label class="field">所属群组<select id="pl-gid">${p?plGroupOpts(p.groups,scope):''}</select></label>
  ${caseEditor('reason','违规事项','描述违规行为，或粘贴聊天截图')}
 </div>`,btn('取消','closeModal()')+btn('提交登记','plCaseSave()','primary'),540);
 caseBindEditor();
}
function plCaseSave(){
 const p=player(plField('pid')),gid=plField('gid'),reason=plField('reason');
 const shots=byId('pl-reason').closest('.case-editor').shots;
 if(!p?.active||!p.groups.includes(gid))return toast('请选择在群玩家和所属群组');
 if(!reason&&!shots.length)return toast('请填写违规事项或添加截图');
 const c={id:plNext('C'),pid:p.id,gid,date:TODAY,reason:reason||'见登记截图',status:'待处理'};
 if(shots.length)c.reasonImages=shots;
 db.cases.unshift(c);plCView='全部';
 plAppend(p,'违规登记 · '+group(gid).short+' · '+c.reason+(shots.length?`（${shots.length} 张截图）`:''));
 closeAll();render();openCase(c.id);
}
function openCase(id){
 const c=db.cases.find(x=>x.id===id);if(!c)return;
 const p=player(c.pid),waiting=c.status==='待处理'&&!!p,allowRemove=p?.active&&p.groups.includes(c.gid);
 const body=`<div class="stack">
  <div class="between">${p?plPerson(p):e(c.pid)}${plCaseTag(c)}</div>
  <div class="row">${groupTag(c.gid)}<span class="muted">${plDay(c.date)}</span></div>
  <div class="field"><span class="muted">违规事项</span>
   <div class="pl-note case-text">${e(c.reason)}</div>${caseSaved(c.reasonImages,'登记截图')}
  </div>
  ${waiting?`<label class="field">处理方式
   <select id="pl-res" onchange="plById('pl-warning').hidden=this.value!=='已移除'">
    ${plOpt('已警告','记录警告')}${plOpt('已处理','核查结案')}${allowRemove?plOpt('已移除','移出该群'):''}
   </select></label>
   <p class="hint" id="pl-warning" hidden>请填写移出原因。移出后保留玩家档案和其他群的成员身份。</p>
   ${caseEditor('desc','处理说明','填写核查结果、处理原因，或粘贴聊天截图')}`:
   `<div class="field"><span class="muted">处理说明</span><p class="case-text">${e(c.desc||'无补充说明')}</p>${caseSaved(c.descImages,'处理截图')}</div>`}
 </div>`;
 const footer=btn('关闭','closeModal()')+(p?btn('玩家档案',`closeModal();openPlayer('${c.pid}','cases')`):'')+
  (waiting?btn('确认处理',`plResolve('${id}')`,'primary'):'');
 modal(waiting?'处理违规':'违规详情',body,footer,540);
 if(waiting)caseBindEditor();
}
function plResolve(id){
 const c=db.cases.find(x=>x.id===id),p=player(c.pid),status=plField('res'),desc=plField('desc');
 const shots=byId('pl-desc').closest('.case-editor').shots;
 if(!desc&&status==='已移除')return toast('请填写移出该群的原因');
 if(!desc&&!shots.length)return toast('请填写处理说明或添加截图');
 if(status==='已移除'){
  if(!p.active||!p.groups.includes(c.gid))return toast('该玩家已不在本群');
  if(crewLocked(p.id,c.gid))return toast('该成员有待发放奖励，请完成发放后再处理');
  crewRemove(c.gid,[{pid:p.id,reason:desc}],'违规移出');
 }
 Object.assign(c,{status,desc:desc||'见处理截图'});
 if(shots.length)c.descImages=shots;
 plAppend(p,group(c.gid).short+' · '+status+' · '+c.desc+(shots.length?`（${shots.length} 张截图）`:''));
 closeAll();render();openPlayer(p.id,'cases');
 queueMicrotask(async()=>{await opsSaving;if(!opsStopped)toast('处理结果已记入档案')});
}


function plBatchGroup(){
 const ids=plChosen();
 const opts=groups.map(g=>[g,ids.filter(id=>!player(id).groups.includes(g.id)&&crewAccount(player(id),g.id)).length]).filter(a=>a[1]>0);
 if(!opts.length)return toast('无可添加的群。跨渠道加群请先补全对应账号');
 modal('批量加群',`<div class="stack"><div class="notice">共选择 ${fmt(ids.length)} 人。保留原群身份，自动跳过已在目标群或缺少对应渠道账号的玩家。</div><label class="field">目标群组<select id="pl-target">${opts.map(([g,n])=>plOpt(g.id,g.name+' · 新增 '+n+' 人')).join('')}</select></label>${plInput('memo','变更备注')}</div>`,btn('取消','closeModal()')+btn('确认加群','plBatchApply()','primary'));
}
function plBatchApply(){
 const gid=plField('target'),memo=plField('memo'),add=plChosen().map(player).filter(p=>!p.groups.includes(gid)&&crewAccount(p,gid));
 if(!add.length)return toast('没有符合条件的成员');
 add.forEach(p=>{p.groups.push(gid);crewTrackJoin(p,gid)});
 crewRecord(gid,'补员','批量加群',add.map(p=>crewFreeze(p,'其他群在群','在群',memo||'从已有成员加群')));
 const msg=add.length+' 人加入 '+group(gid).name;
 plState.checked.clear();closeModal();render();toast(msg);
}
