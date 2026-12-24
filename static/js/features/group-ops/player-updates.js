/* Player fields are shared across groups. Chat totals always belong to one group.
   Keep the source and the preview on the drawer, outside the saved workspace. */
const plBulkLabels={
 id:'玩家编号',ori:'正式服 ID',uid:'游戏 UID',zone:'区服 ID',discord:'Discord 账号',wa:'WhatsApp 账号',any:'自动匹配 ID',
 group:'所属群组',rank:'当前段位',chat:'近两月发言数',count:'名单任务数',lane:'分路',region:'地区',peakRank:'生涯最高段位',
 role:'常用职业',heroes:'常用英雄',device:'设备',updated:'资料已更新'
};
const plBulkKeys=['id','ori','uid','discord','wa','any'];
const plBulkFields=['rank','chat','count','lane','region','peakRank','role','heroes','device','updated'];
const plBulkGroupField=key=>key==='chat'||key==='count';
const plBulkHeader=value=>crKey(value).replace(/[\s_-]+/g,'');
const plBulkAliases=new Map(Object.entries({
 id:['平台编号','平台ID','平台玩家编号'],ori:['正式服','游戏ID','正式服账号','ori','uid(zoneid)'],uid:['uid','user_id'],
 zone:['zone','zone_id','区服','服务器ID'],discord:['discord','discord_id','DC账号','DCID'],wa:['whatsapp','whatsapp_id','WA账号'],
 any:['id','玩家ID','playerid'],group:['群组','群名称','群组名称','group','group_id','gid'],
 rank:['段位','目前段位','rank','current_rank'],chat:['发言数','发言次数','发言量','近两个月发言数','chat','chat_count','message_count','messages'],
 count:['任务数','名单内任务数','task_count'],
 lane:['主分路','常用分路','lane'],region:['国家','国家/地区','region','country'],peakRank:['最高段位','peak_rank'],
 role:['职业','role'],heroes:['英雄','heroes'],device:['device'],updated:['已更新信息','资料更新','updated']
}).flatMap(([key,names])=>[plBulkLabels[key],...names].map(name=>[plBulkHeader(name),key])));

function plBulkOpen(){
 const chosen=plChosen();
 const allowed=new Set(chosen.length?chosen:plFiltered().filter(p=>p.active).map(p=>p.id));
 if(!allowed.size)return toast('当前筛选下没有在群成员，请先调整筛选条件');
 const range=chosen.length?'已勾选':'当前筛选';
 const options=groups.filter(g=>scopeOK(g.id));
 drawer('批量更新资料',`<div id="pl-bulk" class="stack">
  <div class="pl-bulk-scope">
   <div><strong>${range}的 ${fmt(allowed.size)} 位在群玩家</strong><div class="hint">${e(scopeLabel())} · 仅更新匹配到的成员</div></div>
   <label class="pl-filter"><span>统计所属群</span><select id="pl-bulk-group" onchange="plBulkPreview()" ${options.length===1?'disabled':''}>
    ${options.length>1?plOpt('','按每行群组匹配',''):''}${options.map(g=>plOpt(g.id,g.name)).join('')}</select></label>
  </div>
  <div>
   <div class="between"><h3>导入数据</h3><div class="row">
    ${btn('填入当前名单','plBulkRoster()','small','users')}
    ${btn('下载空模板','plBulkTemplate()','small')}
    <input id="pl-bulk-file" type="file" hidden accept=".csv,.tsv,.txt" onchange="plBulkFile(this)">
    ${btn('选择文件',"byId('pl-bulk-file').click()",'small','file')}
   </div></div>
   <label class="pl-quick"><input type="checkbox" id="pl-bulk-quick" onchange="plBulkFormat()">快速更新发言数（无表头）</label>
   <p id="pl-bulk-guide" class="hint">从 Excel 或飞书复制含表头的单元格，或选择 UTF-8 CSV / TSV。用玩家编号、正式服 ID 或社群账号匹配，长编号请保留文本格式。</p>
   <textarea id="pl-bulk-input" aria-label="粘贴玩家资料" wrap="off" rows="5" oninput="plBulkRead()" placeholder="玩家编号&#9;当前段位&#9;发言数&#9;所属群组&#10;P0001&#9;荣耀神话&#9;120&#9;Discord 1.0&#10;P0002&#9;传奇&#9;0&#9;Discord 2.0"></textarea>
   <p class="hint">空白保留原值，填 0 会更新为零。近两月发言数和名单任务数按群更新，段位等资料由同一玩家的各群共享。</p>
  </div>
  <details id="pl-bulk-cols" hidden><summary></summary><div class="pl-bulk-mapping"></div></details>
  <div id="pl-bulk-preview" aria-live="polite"></div>
 </div>`,`<span class="hint grow" id="pl-bulk-status">预览后再确认更新</span>${btn('取消','closeDrawer()')}<button type="button" id="pl-bulk-save" class="btn primary" disabled onclick="plBulkSave()">确认更新</button>`,820);
 const panel=byId('pl-bulk');
 panel.allowed=allowed;
 panel.scope=scope;
 panel.guide=byId('pl-bulk-guide').textContent;
 panel.placeholder=byId('pl-bulk-input').placeholder;
 byId('pl-bulk-input').focus();
}
function plBulkFormat(){
 const panel=byId('pl-bulk'),quick=byId('pl-bulk-quick').checked,input=byId('pl-bulk-input');
 byId('pl-bulk-guide').textContent=quick?'每行填写玩家编号、发言数和可选的名单任务数，用空格、逗号或制表符分开。跨群成员请先选择统计所属群。':panel.guide;
 input.placeholder=quick?'P0001 120 3\nP0002 0':panel.placeholder;
 panel.header=null;
 plBulkRead();
}
function plBulkTemplate(){
 const link=document.createElement('a');
 const blob=new Blob(['\uFEFF玩家编号,所属群组,当前段位,发言数,名单任务数,分路,地区,生涯最高段位,常用职业,常用英雄,设备,资料已更新\r\n'],{type:'text/csv;charset=utf-8'});
 const url=URL.createObjectURL(blob);
 link.href=url;link.download='批量更新玩家资料.csv';link.click();setTimeout(()=>URL.revokeObjectURL(url),30000);
}
function plBulkRoster(){
 const panel=byId('pl-bulk'),input=byId('pl-bulk-input'),gid=byId('pl-bulk-group').value;
 if(input.value.trim()&&!confirm('填入名单会替换当前输入，是否继续？'))return;
 const quick=byId('pl-bulk-quick').checked;
 if(quick&&!gid)return toast('请先选择统计所属群，再填入当前名单');
 const rows=[['玩家编号','所属群组','当前段位','发言数','名单任务数']];
 for(const p of db.players){
  if(!panel.allowed.has(p.id))continue;
  for(const g of p.groups.filter(scopeOK)){
   if(!gid||gid===g)rows.push([p.id,group(g).short,p.rank||'',getChat(p,g)??'',crewCount(p,g)??'']);
  }
 }
 if(rows.length===1)return toast('所选群组里没有符合条件的成员');
 const data=quick?rows.slice(1).map(([id,,,chat,count])=>[id,chat,count]):rows;
 input.value=data.map(row=>row.map(v=>/[\t\n\r"]/.test(v)?'"'+String(v).replaceAll('"','""')+'"':v).join('\t')).join('\n');
 plBulkRead();
}
async function plBulkFile(el){
 const file=el.files[0];el.value='';
 if(!file)return;
 const input=byId('pl-bulk-input');
 // A replacement file, including an unreadable one, must invalidate the previous plan.
 input.value='';
 plBulkRead();
 if(file.size>8*1024*1024)return plBulkNotice('文件超过 8 MB，请拆分后导入。',true);
 if(!/\.(csv|tsv|txt)$/i.test(file.name))return plBulkNotice('请直接复制 Excel 单元格或导入 CSV / TSV。',true);
 plBulkNotice('正在读取文件…');
 const token=el.readToken={};
 try{
  const text=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
  if(!input.isConnected||token!==el.readToken)return;
  input.value=text;plBulkRead();
 }catch{if(input.isConnected&&token===el.readToken)plBulkNotice('无法读取，请另存为 UTF-8 CSV 或直接粘贴表格。',true)}
}

function plBulkIndex(){
 const keys=new Map();
 function add(kind,value,p){
  if(!value)return;
  const key=kind+':'+value;
  if(!keys.has(key))keys.set(key,new Set());
  keys.get(key).add(p);
 }
 for(const p of db.players){
  add('id',p.id,p);
  const ori=crOri(p.ori),uid=qrAccount(ori)?.uid||(/^\d+$/.test(ori)?ori:'');
  add('ori',ori,p);add('uid',uid,p);
  add('discord',crKey(crewAccount(p,'g1')),p);
  add('wa',crKey(crewAccount(p,'wa')),p);
 }
 return keys;
}
function plBulkMatch(values,index){
 const identifiers=plBulkKeys.filter(k=>values[k]);
 if(!identifiers.length)throw Error('缺少玩家编号或账号');
 if(values.zone&&!values.uid&&!values.ori&&!values.any)throw Error('区服 ID 需要同时填写游戏 UID');
 const matches=new Set();
 for(const k of identifiers){
  const v=values[k];
  if(/^[+-]?\d+(\.\d+)?e[+-]?\d+$/i.test(v))throw Error('编号已变为科学计数，请按文本重新复制');
  let keys;
  if(k==='any'&&(!values.zone||values.uid||values.ori))keys=['id:'+v,'ori:'+crOri(v),'uid:'+v,'discord:'+crKey(v),'wa:'+crKey(v)];
  else if(k==='id')keys=['id:'+v];
  else if(k==='uid'||k==='ori'||k==='any'){
   const raw=crOri(v),account=qrAccount(raw);
   if(values.zone){
    if(!/^\d+$/.test(values.zone)||(account?account.zone!==values.zone:!/^\d+$/.test(raw)))throw Error('区服与游戏 ID 不匹配');
    keys=['ori:'+(account?.uid||raw)+'('+values.zone+')'];
   }else keys=[(/^\d+$/.test(raw)?'uid:':'ori:')+raw];
  }else keys=[k+':'+crKey(v)];
  const hit=new Set(keys.flatMap(key=>Array.from(index.get(key)||[])));
  if(!hit.size)throw Error(plBulkLabels[k]+' 未匹配');
  if(hit.size>1)throw Error('匹配到多人，请改用唯一玩家编号');
  matches.add(hit.values().next().value);
 }
 if(matches.size>1)throw Error('各列编号指向不同玩家');
 return matches.values().next().value;
}
function plBulkValue(key,value){
 if(plBulkGroupField(key)){
  if(!/^\d+$/.test(value)||!Number.isSafeInteger(Number(value)))throw Error(plBulkLabels[key]+'须为非负整数');
  return Number(value);
 }
 if(key==='updated'){
  if(!['是','否','1','0'].includes(value))throw Error('资料已更新请填是或否');
  return opsFlag(value);
 }
 if(value.length>200||/[\u0000-\u001f]/.test(value))throw Error(plBulkLabels[key]+' 仅支持 200 字以内的单行文字');
 return value;
}
function plBulkPlan(rows,columns,allowed,defaultGroup){
 const mapped=columns.filter(Boolean);
 if(new Set(mapped).size!==mapped.length)throw Error('有多列对应同一字段，请在「列对应关系」中调整。');
 if(!mapped.some(k=>plBulkKeys.includes(k)))throw Error('请在「列对应关系」中指定玩家编号、正式服 ID 或社群账号列。');
 if(!mapped.some(k=>plBulkFields.includes(k)))throw Error('请选择要更新的列，如当前段位、发言数或分路。');
 const index=plBulkIndex(),seen=new Map(),shared=new Map();
 const entries=rows.map((cells,i)=>{
  const values=Object.fromEntries(columns.flatMap((key,n)=>key&&cells[n]?[[key,cells[n]]]:[]));
  const row={line:i+2,key:plBulkKeys.map(k=>values[k]).find(Boolean)||'',edits:[]};
  try{
   if(cells.length!==columns.length)throw Error('列数与表头不一致，请保留空单元格');
   const p=plBulkMatch(values,index);
   if(!p.active)throw Error('玩家已离群');
   if(!allowed.has(p.id))throw Error('不在本次更新范围');
   row.player=p;
   const possible=p.groups.filter(scopeOK);
   const named=values.group&&groups.find(g=>[g.id,g.name,g.short].some(n=>crKey(n)===crKey(values.group)));
   if(values.group&&!named)throw Error('群组名称无法识别');
   if(named&&defaultGroup&&named.id!==defaultGroup)throw Error('与所选群组不符');
   const gid=named?.id||defaultGroup||(possible.length===1?possible[0]:'');
   if(gid&&!possible.includes(gid))throw Error('玩家不在该群或群组未选中');
   if(!gid&&(values.chat||values.count))throw Error('玩家在多个群，请指定统计所属群');
   row.gid=gid;
   const fields=plBulkFields.filter(k=>values[k]);
   if(!fields.length)return row;
   const pair=p.id+':'+gid;
   if(seen.has(pair)){
    seen.get(pair).error='同一玩家和群组重复';
    throw Error('同一玩家和群组重复');
   }
   seen.set(pair,row);
   for(const key of fields){
    const next=plBulkValue(key,values[key]);
    const old=key==='chat'?getChat(p,gid):key==='count'?crewCount(p,gid):p[key];
    if(!plBulkGroupField(key)){
     const ref=p.id+':'+key;
     if(!shared.has(ref))shared.set(ref,new Map());
     const byValue=shared.get(ref);
     if(!byValue.has(next))byValue.set(next,[]);
     byValue.get(next).push(row);
    }
    if(old!==next)row.edits.push({key,old,next});
   }
  }catch(error){row.error=error.message}
  return row;
 });
 for(const byValue of shared.values()){
  if(byValue.size>1)for(const same of byValue.values())for(const row of same)row.error='同一玩家的共享资料有冲突';
 }
 return entries;
}

function plBulkQuickRows(source){
 const lines=source.split(/\r\n?|\n/).filter(line=>line.trim());
 if(!lines.length)return [];
 return [['玩家编号','发言数','名单任务数'],...lines.map(line=>{
  // Preserve empty cells when a task count is present but chat is blank.
  const row=/[,，\t]/.test(line)?line.split(/[,，\t]/).map(cell=>cell.trim()):line.trim().split(/\s+/);
  if(row.length===2)row.push('');
  return row;
 })];
}
function plBulkRead(){
 const panel=byId('pl-bulk'),input=byId('pl-bulk-input'),cols=byId('pl-bulk-cols');
 byId('pl-bulk-file').readToken=null;
 cols.hidden=true;panel.rows=[];
 let data;
 try{
  if(input.value.length>8*1024*1024)throw Error('请拆分成 8 MB 以内的表格。');
  data=byId('pl-bulk-quick').checked?plBulkQuickRows(input.value):intakeParse(input.value);
  if(!data.length)return plBulkNotice('粘贴后可预览每位玩家的改动。');
  if(data.length>5001||data[0].length>80)throw Error('单次最多 5,000 条、80 列，请拆分表格。');
 }catch(err){return plBulkNotice(err.message.replace('答卷','表格'),true)}
 const headers=data.shift();
 panel.rows=data;
 const same=panel.header===JSON.stringify(headers);
 panel.header=JSON.stringify(headers);
 cols.hidden=false;
 if(!same){
  cols.open=false;
  cols.querySelector('.pl-bulk-mapping').innerHTML=headers.map((h,i)=>{
   const picked=plBulkAliases.get(plBulkHeader(h))||'';
   return `<label><span title="${e(h)}">${i+1}. ${e(h||'未命名列')}</span><select onchange="plBulkPreview()">${plOpt('','忽略此列',picked)}${Object.entries(plBulkLabels).map(([k,name])=>plOpt(k,name,picked)).join('')}</select></label>`;
  }).join('');
 }
 plBulkPreview();
}
function plBulkNotice(message,warning=false){
 byId('pl-bulk').plan=null;
 byId('pl-bulk-save').disabled=true;
 byId('pl-bulk-status').textContent='尚未更新任何资料';
 byId('pl-bulk-preview').innerHTML=`<p class="${warning?'pl-bulk-warn':'hint'}">${e(message)}</p>`;
}
function plBulkPreview(){
 const panel=byId('pl-bulk'),cols=byId('pl-bulk-cols');
 if(cols.hidden)return;
 const columns=Array.from(cols.querySelectorAll('select'),el=>el.value);
 const ignored=columns.filter(k=>!k).length;
 cols.querySelector('summary').textContent=`列对应关系 · 已识别 ${columns.length-ignored} 列${ignored?'，忽略 '+ignored+' 列':''}`;
 if(!panel.rows.length)return plBulkNotice('请在表头下方填写需要更新的资料。');
 try{
  const rows=plBulkPlan(panel.rows,columns,panel.allowed,byId('pl-bulk-group').value);
  if(byId('pl-bulk-quick').checked)for(const row of rows)row.line--;
  const changed=rows.filter(r=>!r.error&&r.edits.length);
  const skipped=rows.filter(r=>r.error);
  const count=new Set(changed.map(r=>r.player.id)).size;
  panel.plan={rows,changed,skipped,count};
  byId('pl-bulk-save').disabled=!count;
  byId('pl-bulk-status').textContent=`将更新 ${count} 人`+(skipped.length?`，跳过 ${skipped.length} 行异常数据`:'');
  plBulkShow('all',0);
 }catch(error){
  cols.open=true;plBulkNotice(error.message,true);
 }
}
function plBulkText(value){
 return value==null||value===''?'未记录':value===true?'是':value===false?'否':e(value);
}
function plBulkShow(mode,pageIndex){
 const {rows,changed,skipped}=byId('pl-bulk').plan;
 const size=30,display=mode==='errors'?skipped:mode==='changed'?changed:rows;
 const pages=Math.ceil(display.length/size);
 const head=[['all','全部',rows.length],['changed','有变动',changed.length],['errors','异常',skipped.length]];
 const tabs=head.map(([key,title,n])=>`<button type="button" aria-pressed="${mode===key}" onclick="plBulkShow('${key}',0)">${title} ${n}</button>`).join('');
 const item=row=>{
  const person=row.player?`<strong>${e(row.player.name)}</strong><div class="hint">${e(row.player.id)}</div>`:e(row.key||'—');
  const diff=row.edits.map(d=>`<div>${e(plBulkLabels[d.key])}　<span class="hint">${plBulkText(d.old)}</span> → <b>${plBulkText(d.next)}</b></div>`).join('');
  const result=row.error?`<span class="pl-bulk-warn">${e(row.error)}</span>`:diff||'<span class="hint">无变化</span>';
  return `<tr><td>${row.line}</td><td>${person}</td><td>${row.gid?groupTag(row.gid):'—'}</td><td>${result}</td></tr>`;
 };
 byId('pl-bulk-preview').innerHTML=`<div class="between"><h3>更新预览</h3><div class="pl-bulk-tabs">${tabs}</div></div>
  <div class="pl-bulk-table card table-wrap"><table><thead><tr><th>行</th><th>玩家 / 编号</th><th>所属群组</th><th>变更内容</th></tr></thead>
   <tbody>${display.slice(pageIndex*size,(pageIndex+1)*size).map(item).join('')}</tbody></table>${display.length?'':empty(mode==='errors'?'没有异常行':'没有需要更新的资料')}</div>
  ${pages>1?`<div class="row pl-bulk-pages">${pageIndex?ib('left',`plBulkShow('${mode}',${pageIndex-1})`,'上一页'):''}${pageIndex+1} / ${pages}${pageIndex<pages-1?ib('right',`plBulkShow('${mode}',${pageIndex+1})`,'下一页'):''}</div>`:''}`;
}
async function plBulkSave(){
 const panel=byId('pl-bulk'),save=byId('pl-bulk-save'),plan=panel.plan;
 if(!plan?.count||save.disabled||panel.saving)return;
 save.disabled=true;panel.saving=true;
 const ready=await opsRequireSaved();
 panel.saving=false;
 if(!ready||!panel.isConnected||plan!==panel.plan||scope!==panel.scope){
  if(panel.isConnected&&plan===panel.plan)save.disabled=false;
  return;
 }
 const messages=new Map();
 for(const {player:p,gid,edits} of plan.changed){
  if(!messages.has(p))messages.set(p,new Set());
  for(const {key,next} of edits){
   if(key==='chat'){
    (p.groupChats??={})[gid]=next;
    if(p.groups.length===1)p.chat=next;
   }else if(key==='count'){
    (p.groupCounts??={})[gid]=next;
    if(p.groups.length===1)p.count=next;
   }else p[key]=next;
   if(plBulkGroupField(key))plMarkRecorded(p,key,next,gid);
   else if(plProfileKeys.includes(key))plMarkRecorded(p,key,next);
   messages.get(p).add((plBulkGroupField(key)?group(gid).short+' ':'')+plBulkLabels[key]);
  }
 }
 for(const [p,fields] of messages)(p.changes??=[]).unshift(`${TODAY} · 批量更新资料 · ${[...fields].join('、')}`);
 const summary=`更新 ${plan.count} 人资料`+(plan.skipped.length?`，跳过 ${plan.skipped.length} 行`:'');
 logAction('批量'+summary);
 closeDrawer();render();opsCapture();
 await opsSaving;
 if(!opsStopped)toast('已'+summary);
}
