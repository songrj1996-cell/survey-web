const crewBatches=db.crewBatches??=[],crewBaseCounts=db.crewBaseCounts??={};
for(const g of groups)crewBaseCounts[g.id]=Math.max(crewBaseCounts[g.id]||0,members(g.id).length);
function crewCount(p,gid){
 if(p.groupCounts&&Object.hasOwn(p.groupCounts,gid))return p.groupCounts[gid];
 return !p.crewNew?.[gid]&&p.groups[0]===gid?p.count??null:null
}
let crewTab='rules',crewGid='g1',crewIdx=crewBatches.reduce((n,b)=>Math.max(n,Number(/^MC(\d+)$/.exec(b.id)?.[1]||0)),0);
const crewPending=b=>b.items.filter(x=>['待处理','异常'].includes(x.status)).length;
const crewGap=gid=>Math.max(0,crewBaseCounts[gid]-members(gid).length);
const crewChannel=gid=>gid==='wa'?'WhatsApp':'Discord';
function crewAccount(p,gid){
 if(!p.crewAccounts)return crewChannel(p.groups[0])===crewChannel(gid)?p.channel||'':'';
 return p.crewAccounts[crewChannel(gid)]||''
}
function crewRemember(p){
 return p.crewAccounts??={[crewChannel(p.groups[0])]:p.channel||''}
}
function crewAccountChanged(p,accounts){
 for(const g of groups)if(crKey(crewAccount(p,g.id))!==crKey(accounts[crewChannel(g.id)]))crewInvalidate(p.id,g.id,'渠道账号已更改，请核对新账号后再操作')
}
const crewOpenCount=()=>crewBatches.filter(b=>scopeOK(b.gid)).reduce((n,b)=>n+crewPending(b),0);
const crewDay=gid=>crewRules[gid]?.clock||TODAY;
function crewGo(k='rules'){if(k==='rules')crewFilterReset();if(k==='list'){chKind='';chHistoryMode='全部批次'}crewTab=k;go('crew')}
function crewFill(gid){crewGid=gid;crewTab='join';setScope(gid)}
function crewSetG(gid){crewGid=gid;crewFilterReset();render()}
function crewPage(){
 if(!scopeOK(crewGid)){crewGid=scopeIds()[0];crewFilterReset()}
 const count=crewOpenCount(),n=crewBatches.filter(b=>scopeOK(b.gid)).length;
 const entries=[['rules','清退规则'],['join','批量补员'],['list','处理名单'],['plans','自动计划']];
 return heading('成员更替','平台按规则更新成员状态，运营按名单处理外部群。',(crewTab==='join'?'':btn('批量导入候选人',`crImport('${crewGid}')`,'','adduser'))+(crewTab==='list'?'':btn(count?`${count} 项待跟进`:'查看处理名单',`crewGo('list')`,count?'primary':'','tasks')))+
 `<div class="tabs crew-tabs">${entries.map(([k,v])=>`<button class="${k===crewTab?'active':''}" onclick="crewGo('${k}')">${v}${k==='list'&&n?` <span>${n}</span>`:k==='plans'?` <span>${groups.filter(g=>scopeOK(g.id)&&crewRules[g.id].enabled).length}</span>`:''}</button>`).join('')}</div>
 ${crewTab==='rules'?crewRulePage():crewTab==='list'?chPage():crewTab==='join'?crPage():crewPlanPage()}`
}
function crewMatch(gid,r){
 const norm=crKey,ch=norm(r.channel),o=crOri(r.ori);
 const fail=error=>({p:null,error});
 if(!group(gid)||!ch)return fail('缺少社群账号');
 const match=db.players.filter(p=>norm(crewAccount(p,gid))===ch||o&&crOri(p.ori)===o);
 if(match.length>1)return fail('两个账号关联不同档案');
 const p=match[0]||null;
 if(p){
  if(norm(crewAccount(p,gid))&&norm(crewAccount(p,gid))!==ch||o&&crOri(p.ori)&&crOri(p.ori)!==o)return fail('账号与原档案不一致');
  if(p.active&&p.groups.includes(gid))return fail('已在本群');
 }
 return {p,error:''}
}
function crewFreeze(p,before,after,reason){
 return {pid:p.id,name:p.name,channel:p.channel||'',ori:p.ori||'',before,after,reason,status:'待处理',note:''}
}
function crewInvalidate(pid,gid,desc){
 for(const b of crewBatches)if(b.gid===gid){
    const x=b.items.find(i=>i.pid===pid);
    if(x?.status==='已处理'&&!x.archived){x.archived=true;x.note=(x.note?x.note+' · ':'')+'已归档，'+desc}
    if(x&&['待处理','异常'].includes(x.status)){x.status='已失效';x.note=(x.note?x.note+' · ':'')+desc}
 }
}
function crewRecord(gid,kind,title,items,mode='手动',date=crewDay(gid),detail=''){
 if(!items.length)return;
 const before=members(gid).length+(kind==='清退'?items.length:0);
 crewBaseCounts[gid]=Math.max(before,crewBaseCounts[gid]||0);
 const id='MC'+String(++crewIdx).padStart(3,'0'),time=new Date().toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false});
 for(const x of items){
  const p=player(x.pid);
  x.channel=crewAccount(p,gid);
  crewInvalidate(x.pid,gid,`已被 ${id} 的成员状态变更替代`);
  x.action=gid==='wa'?(kind==='清退'?'移出 WhatsApp 群':'核对 WhatsApp 入群'):(kind==='清退'?'移除本群身份组':'添加本群身份组');
  x.action=gid!=='wa'&&kind==='清退'&&p.active&&p.groups.some(g=>g!=='wa')?'仅移除本群身份组，保留其他群':x.action;
  (p.changes??=[]).unshift(`${date} · ${group(gid).name} · ${mode}${kind} · ${id} · ${x.reason}`);
  plState.checked.delete(x.pid);
 }
 const b={id,gid,kind,title,mode,date,time,items,detail};
 crewBatches.unshift(b);
 logAction(`${id} · ${group(gid).name} · ${mode}${kind} ${items.length} 人 · ${title}`);
 return b
}
function crewAfter(b){
 if(!b)return;
 crewTab='list';chHistoryMode='全部批次';chKind='';closeAll();go('crew');chOpen(b.id)
}
function crewTrackJoin(p,gid,day=crewDay(gid)){
 (p.crewDates??={})[gid]=day;
 (p.groupChats??={})[gid]=null;
 (p.groupCounts??={})[gid]=null;
 plMarkRecorded(p,'chat',null,gid);
 plMarkRecorded(p,'count',null,gid);
 (p.crewNew??={})[gid]=true
}
function crewJoin(gid,recruits){
 if(!recruits.length)return toast('请先选择候选人');
 const seen=new Set(),rows=[];
 for(const r of recruits){
  if(!r||r.gid!==gid||r.status!=='已邀请'||!plRecruits.includes(r))return toast('候选状态已变化，请重新核对');
  const {p,error}=crewMatch(gid,r);if(error)return toast(r.name+' · '+error);
  const check=[r.channel?'c'+crKey(r.channel):'',r.ori?'o'+crOri(r.ori):'',p?'p'+p.id:''].filter(Boolean);
  if(check.some(k=>seen.has(k)))return toast('选择中含重复身份，请重新核对');
  check.forEach(k=>seen.add(k));rows.push({r,p})
 }
 const items=rows.map(({r,p})=>{
  let before=!p?'候选人':p.active?'其他群在群':'已离群',reason=!p?'招募入群':p.active?'跨群补员':'原档案重新入群';
  if(!p){
   p={id:plNext('P'),name:r.name,region:r.region||'',channel:r.channel,ori:r.ori||'',active:true,groups:[gid],joined:crewDay(gid),batch:'',chat:null,count:null,adv:null,updated:null,test:'',lane:'',device:'',heroes:'',rank:'',note:r.note||'',history:[],changes:[]};
   db.players.unshift(p)
  }else{
   crewRemember(p)[crewChannel(gid)]=r.channel;
   if(!p.active){p.joined=crewDay(gid);p.groups=[gid];p.active=true;p.count=null;p.chat=null}
   else p.groups.push(gid);
   p.channel=crewAccount(p,p.groups[0]);p.ori||=r.ori||'';
  }
  crewTrackJoin(p,gid);Object.assign(r,{status:'已入群',pid:p.id});
  return crewFreeze(p,before,'在群',reason)
 });
 plReset(true);crewAfter(crewRecord(gid,'补员','招募确认入群',items))
}
function crewRemove(gid,rows,reason,mode='手动',date=crewDay(gid),detail=''){
 const items=[];
 for(const r of rows){
   const p=player(r.pid);
   if(!p?.active||!p.groups.includes(gid))continue;
   crewRemember(p);
   if(p.groups.length>1){
    for(const groupId of p.groups){
     if(!Object.hasOwn(p.groupCounts??{},groupId))(p.groupCounts??={})[groupId]=crewCount(p,groupId);
     if(!Object.hasOwn(p.groupChats??{},groupId))(p.groupChats??={})[groupId]=getChat(p,groupId);
    }
   }
   if(p.groups.length===1)p.active=false;else{p.groups=p.groups.filter(k=>k!==gid);p.channel=crewAccount(p,p.groups[0])}
   if(p.crewDates)delete p.crewDates[gid];
   items.push(crewFreeze(p,'在群',p.active?'退出本群，保留其他群':'已离群',r.reason))
 }
 return crewRecord(gid,'清退',reason,items,mode,date,detail)
}
function crewManual(){
 const ids=plChosen(),options=groups.filter(g=>scopeOK(g.id)).map(g=>[g,ids.filter(id=>player(id).groups.includes(g.id)).length]).filter(x=>x[1]>0);
 if(!options.length)return toast('请先勾选在群成员');
 modal('按勾选名单清退',`<div class="stack"><p>已选 ${ids.length} 人。每次只调整一个群，其他群身份及历史记录保留。</p><label class="field">目标群组<select id="crew-manual-g" onchange="crewManualPreview()">${options.map(([g,n])=>`<option value="${g.id}">${g.name} · 所选 ${n} 人</option>`).join('')}</select></label><label class="field">清退原因<input id="crew-manual-reason" maxlength="120" placeholder="填写统一原因，写入档案和处理名单"></label><div id="crew-manual-preview"></div></div>`,btn('取消','closeModal()')+btn('确认清退','crewManualApply()','danger'),630);crewManualPreview()
}
function crewManualPreview(){
 const gid=byId('crew-manual-g').value,rows=plChosen().map(player).filter(p=>p.groups.includes(gid));
 let items=rows.filter(p=>!crewLocked(p.id,gid));
 byId('crew-manual-preview').innerHTML=`<div class="stack"><div class="notice">手动清退不检查自动规则。将处理 ${items.length} 人，跳过 ${rows.length-items.length} 位待发放成员。完成后生成 ${crewChannel(gid)} 清单。</div><div class="table-wrap card" style="max-height:245px"><table><thead><tr><th>玩家</th><th>社群账号</th><th>本次处理</th></tr></thead><tbody>${rows.map(p=>`<tr><td>${e(p.name)}</td><td>${e(crewAccount(p,gid))}</td><td>${crewLocked(p.id,gid)?pill('待发放 · 跳过','amber'):pill('退出本群','red')}</td></tr>`).join('')}</tbody></table></div></div>`;
 return {items,gid}
}
function crewManualApply(){
 const reason=byId('crew-manual-reason').value.trim(),{items,gid}=crewManualPreview();
 if(!reason)return toast('请填写清退原因');
 if(!items.length)return toast('当前没有可处理的成员');
 crewAfter(crewRemove(gid,items.map(p=>({pid:p.id,reason})),'手动勾选清退'))
}
