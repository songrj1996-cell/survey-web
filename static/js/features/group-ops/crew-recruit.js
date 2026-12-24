let crStatus='待筛选',crSearch='',crScope='',crChosen=new Set(),crBatch=[],crParsed=[];
const crKey=v=>String(v??'').normalize('NFKC').trim().toLowerCase();
const crOri=v=>crKey(v).replace(/\s+/g,'');
const crEqual=(a,b,k)=>{
 const norm=k==='ori'?crOri:crKey;
 return !!norm(a[k])&&norm(a[k])===norm(b[k])
};
const crOverlap=(a,b)=>crEqual(a,b,'ori')||crewChannel(a.gid)===crewChannel(b.gid)&&crEqual(a,b,'channel');
const crMismatch=(a,b)=>(crewChannel(a.gid)===crewChannel(b.gid)?['ori','channel']:['ori']).some(k=>crKey(a[k])&&crKey(b[k])&&!crEqual(a,b,k));
const crGet=id=>plRecruits.find(x=>x.id===id);
const crStages=['待筛选','待邀请','已邀请','已入群','未通过'];
function crCheck(r){
 if(!group(r.gid)||!r.name||(!crKey(r.ori)&&(!r.id||r.source==='游戏内招募'))||!crKey(r.channel))return {error:'缺少昵称、正式服 ID 或社群 ID'};
 if([r.ori,r.channel].some(v=>/^(?:-|—|无|null|none|n\/a)$/i.test(v)))return {error:'账号不可填占位符'};
 const {p,error}=crewMatch(r.gid,r);if(error)return {error};
 const candidates=plRecruits.filter(x=>x.id!==r.id&&['待筛选','待邀请','已邀请'].includes(x.status)&&crOverlap(x,r));
 if(candidates.some(x=>crMismatch(x,r)))return {error:'与候选人账号冲突'};
 if(candidates.some(x=>x.gid===r.gid))return {error:'本群已有候选记录'};
 return {p,label:p?p.active?'跨群加入':'重新入群':'新增成员'};
}
function crImport(gid=scopeIds()[0]){
 drawer('导入游戏内招募结果',`<div class="stack">
 <label class="field">本批目标群组<select id="cr-gid" onchange="crPreview()">${plGroupOpts(null,gid)}</select></label>
 <div class="between"><h3>粘贴游戏内报名名单</h3>${window.opsSandbox?btn('填入示例','crExample()','link','file'):''}</div>
 <p class="hint">每人一行，依次填写正式服 ID、昵称、社群 ID、地区。可用制表符或逗号分隔。奖励发放需要 uid(zoneid) 格式的正式服 ID，如 100001(3018)。</p>
 <textarea id="cr-text" rows="6" oninput="crPreview()" placeholder="正式服 ID，昵称，社群 ID，地区"></textarea>
 <div id="cr-preview"></div></div>`,btn('取消','closeDrawer()')+'<button class="btn primary" id="cr-submit" onclick="crCommit()" disabled>导入待筛选</button>',830);
 crPreview();
}
function crExample(){
 if(!window.opsSandbox)return;
 byId('cr-text').value='正式服 ID,昵称,社群 ID,地区\n100901(3018),候选人 A,CHAT-901,PH\n100902(3018),候选人 B,CHAT-902,MY\n100903(3018),候选人 C,CHAT-903,ID\n100901(3018),候选人 A,CHAT-901,PH\n100904(3018),候选人 D,,PH\n100905(3018),候选人 E,CHAT-905,MY\n100906(3018),候选人 F,CHAT-905,ID';
 crPreview();
}
function crParse(){
 const gid=byId('cr-gid').value,seen=new Set(),keys=new Map();
 const data=byId('cr-text').value.split(/\r?\n/).map((row,i)=>{
  if(!row.trim())return null;
  const fields=row.split(row.includes('\t')?'\t':/[,，]/).map(x=>x.trim());
  const [ori,name,channel,region]=fields;
  if(/^(正式服|游戏|玩家|game|ori)\s*(id|账号)?$/i.test(ori)&&/昵称|name/i.test(name))return null;
  const r={ori,name,channel,region,gid};
  const check=fields.length!==4?{error:'请按四列格式填写'}:!region?{error:'缺少地区'}:crCheck(r);
  const ids=['ori','channel'].map(k=>k+'|'+(k==='ori'?crOri(r[k]):crKey(r[k])));
  if(!check.error)for(const key of ids){if(!keys.has(key))keys.set(key,new Set());keys.get(key).add(JSON.stringify(ids))}
  return {num:i+1,r,ids,...check};
 }).filter(Boolean);
 for(const x of data){
  if(x.error)continue;
  if(x.ids.some(k=>keys.get(k).size>1))x.error='批内账号冲突';
  else if(seen.has(x.ids[0]))x.error='批内重复';
  seen.add(x.ids[0]);
 }
 return data;
}
function crPreview(){
 crParsed=crParse();
 const good=crParsed.filter(x=>!x.error);
 byId('cr-submit').disabled=!good.length;byId('cr-submit').textContent='导入待筛选（'+good.length+'）';
 byId('cr-preview').innerHTML=crParsed.length?`<div class="stack"><div class="row">${pill('通过校验 '+good.length,'green')}${pill('跳过 '+(crParsed.length-good.length),'amber')}<span class="hint">可在上方修改后重新校验</span></div><div class="card table-wrap"><table><thead><tr><th>行</th><th>正式服 ID</th><th>昵称</th><th>社群 ID</th><th>地区</th><th>校验结果</th></tr></thead><tbody>${crParsed.map(({num,r,error,label})=>`<tr><td>${num}</td><td>${plValue(r.ori)}</td><td>${plValue(r.name)}</td><td>${plValue(r.channel)}</td><td>${plValue(r.region)}</td><td>${pill(error||label,error?'amber':'green')}</td></tr>`).join('')}</tbody></table></div></div>`:empty('粘贴后自动校验账号、重复报名与在群情况');
}
function crCommit(){
 const good=crParse().filter(x=>!x.error);
 if(!good.length)return crPreview();
 const records=good.map(({r})=>({...r,id:plNext('R'),date:TODAY,status:'待筛选',source:'游戏内招募',note:'游戏内报名'}));
 plRecruits.unshift(...records);crChosen=new Set(records.map(x=>x.id));crStatus='待筛选';crSearch='';plRView='全部';
 const msg=group(records[0].gid).short+' · 导入 '+records.length+' 位游戏内候选人';
 if(!scopeOK(records[0].gid))scope=records[0].gid;
 crScope=scope;
 logAction(msg);closeDrawer();plReset(true);qrSelection=[];tskOffset=0;crewGo('join');toast(msg);
}


const crAvailable=()=>plRecruits.filter(r=>scopeOK(r.gid)&&r.status===crStatus&&[r.name,r.ori,r.channel,r.region].join(' ').toLowerCase().includes(crSearch.trim().toLowerCase()));
const crActions={'待筛选':'批量通过','待邀请':'登记已邀请','已邀请':'确认入群','未通过':'重新筛选'};
function crPage(){
 if(crScope!==scope){crScope=scope;crChosen.clear();crSearch='';crStatus='待筛选'}
 const gs=groups.filter(g=>scopeOK(g.id));
 return `<div class="stack"><section class="card pad stack"><div class="between"><div><h2>游戏内招募补员</h2><p class="hint">待补人数按本群历史在群人数峰值减去当前人数计算。核实已入群后再加入名单。</p></div><div class="row">${btn('单个登记','newRecruit()','','plus')}${btn('批量导入招募结果','crImport(crewGid)','primary','file')}</div></div>
 <div class="cr-gaps">${gs.map(g=>`<button onclick="crImport('${g.id}')">${groupTag(g.id)}<span>待补 <strong>${fmt(crewGap(g.id))}</strong> 人 ${icon('right',14)}</span></button>`).join('')}</div></section>
 <section class="card cr-card"><div class="tabs cr-tabs">${crStages.map(k=>`<button class="${crStatus===k?'active':''}" onclick="crTab('${k}')">${k} ${plRecruits.filter(r=>scopeOK(r.gid)&&r.status===k).length}</button>`).join('')}</div>
 <div class="between cr-tools"><input type="search" aria-label="筛选候选人" placeholder="搜索昵称、账号或地区" value="${e(crSearch)}" oninput="crSearch=this.value;crChosen.clear();crRefresh()"><div class="row" id="cr-controls">${crControls()}</div></div>
 <div id="cr-rows">${crRows()}</div></section><p class="hint">与招募管理共用同一批候选人。邀请状态只作登记，不发送消息，同群入群确认后可核对操作清单。</p></div>`;
}
function crTab(k){crStatus=k;crChosen.clear();crSearch='';render()}
function crRefresh(){byId('cr-rows').innerHTML=crRows();byId('cr-controls').innerHTML=crControls()}
function crToggle(id,on){
 for(const r of crAvailable())if(!id||r.id===id){if(on)crChosen.add(r.id);else crChosen.delete(r.id)}
 refreshTableInPlace('#cr-rows .table-wrap',crRefresh);
}
function crControls(){
 const action=crActions[crStatus],n=crAvailable().filter(r=>crChosen.has(r.id)).length;
 if(!action)return pill('已同步至玩家名单','green');
 return `<span class="hint">已选 ${n} 人</span>${['待筛选','待邀请','已邀请'].includes(crStatus)?`<button class="btn danger" ${n?'':'disabled'} onclick="crDo('淘汰')">淘汰</button>`:''}<button class="btn primary" ${n?'':'disabled'} onclick="crDo('${action}')">${action}</button>`;
}
function crRows(){
 const rows=crAvailable(),select=crStatus!=='已入群';
 if(!rows.length)return empty('暂无符合条件的候选人');
 return `<div class="table-wrap"><table><thead><tr>${select?`<th><input type="checkbox" aria-label="全选候选人" ${rows.every(r=>crChosen.has(r.id))?'checked':''} onchange="crToggle('',this.checked)"></th>`:''}<th>候选人</th><th>目标群组</th><th>正式服 ID</th><th>社群 ID</th><th>地区</th><th>来源 / 登记日</th><th>核对</th></tr></thead><tbody>
 ${rows.map(r=>{
 const check=select?crCheck(r):{};
 return `<tr>${select?`<td><input type="checkbox" aria-label="选择${e(r.name)}" ${crChosen.has(r.id)?'checked':''} onchange="crToggle('${e(r.id)}',this.checked)"></td>`:''}
 <td><b>${e(r.name)}</b></td><td>${groupTag(r.gid)}</td><td>${plValue(r.ori)}</td><td>${plValue(r.channel)}</td><td>${plValue(r.region)}</td><td>${e(r.source||'原候选人')} · ${dateMD(r.date)}</td><td>${r.pid?btn('玩家档案',`openPlayer('${r.pid}')`,'link'):check.error?pill(check.error,'amber'):pill(check.label,check.p?'blue':'neutral')}</td></tr>`}).join('')}</tbody></table></div>`;
}
function crSingle(id){
 const r=crGet(id);if(!r||r.status!=='已邀请')return toast('候选人进度已变化，请刷新');
 crDo('确认入群',[r]);
}
function crDo(action,rows=crAvailable().filter(r=>crChosen.has(r.id))){
 if(!rows.length)return toast('请先勾选候选人');
 const join=action==='确认入群',reject=action==='淘汰',invite=action==='登记已邀请';
 if(join&&new Set(rows.map(r=>r.gid)).size>1)return toast('请按单个目标群分别确认，便于生成操作清单');
 crBatch=rows.map(r=>({id:r.id,status:r.status}));
 const verified=rows.map(r=>({r,...(reject?{}:crCheck(r))})),valid=verified.filter(x=>!x.error);
 const detail=join?'请确认选中的成员已实际加入目标群。已有档案将保留任务与奖励历史。':invite?'仅更新邀请状态，不向玩家发送消息。':reject?'未通过的候选人可重新筛选。':'仅处理通过账号校验的候选人。';
 modal(action,`<div class="stack"><p class="hint">${detail}</p><div class="row">${pill('可处理 '+valid.length,'green')}${valid.length!==rows.length?pill('冲突跳过 '+(rows.length-valid.length),'amber'):''}</div>
 <div class="cr-confirm">${verified.map(({r,error,label})=>`<div class="between"><div><b>${e(r.name)}</b> ${groupTag(r.gid)}<div class="hint">${plValue(r.ori)} · ${e(r.channel)}</div></div>${error?pill(error,'amber'):join?pill(label,'blue'):''}</div>`).join('')}</div>
 ${invite?'<label class="field">邀请文案<textarea id="cr-msg">你好，邀请你加入玩家调研群，参与定期游戏反馈。</textarea></label>':reject?'<label class="field">淘汰原因<input id="cr-msg" placeholder="选填"></label>':''}</div>`,btn('取消','closeModal()')+(valid.length?btn(join?'确认加入名单':action,`crApply('${action}')`,reject?'danger':'primary'):''),560);
}
function crApply(action){
 const reject=action==='淘汰',msg=byId('cr-msg')?.value.trim()||'';
 if(action==='登记已邀请'&&!msg)return toast('请填写邀请文案');
 const rows=[];
 for(const {id,status} of crBatch){
  const r=crGet(id);
  if(!r||r.status!==status||(!reject&&crCheck(r).error))continue;
  if(!reject&&rows.some(x=>crOverlap(x,r)&&(x.gid===r.gid||crMismatch(x,r))))continue;
  rows.push(r);
 }
 if(!rows.length)return toast('候选状态或档案已变化，请重新核对');
 if(action==='确认入群'){
  if(rows.some(r=>r.status!=='已邀请'||r.gid!==rows[0].gid))return toast('请选择同一群已邀请的候选人');
  crChosen.clear();crStatus='已入群';crSearch='';return crewJoin(rows[0].gid,rows);
 }
 const next={'批量通过':'待邀请','淘汰':'未通过','登记已邀请':'已邀请','重新筛选':'待筛选'}[action];
 for(const r of rows){r.status=next;if(reject&&msg)r.note=msg;if(action==='登记已邀请')r.invite=msg}
 const result=action+' · '+rows.length+' 人';
 logAction(result);closeModal();crStatus=next;crSearch='';crChosen=new Set(reject?[]:rows.map(x=>x.id));render();toast(result);
}
