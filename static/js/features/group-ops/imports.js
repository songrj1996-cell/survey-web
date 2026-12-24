const opsColumns={
 members:['玩家编号','玩家昵称','所属群组','在群状态','Discord 账号','WhatsApp 账号','正式服 ID','测试服 ID','入群日期','地区','近两月发言数','名单任务数','资料已更新','分路','段位','常用英雄','设备','备注','生涯最高段位','常用职业','年龄段','性别'],
 history:['玩家编号','发奖日','所属群组','记录类型','任务或奖励名称','有效','优秀','钻石','关联任务编号','原始记录编号','任务完成日期'],
 projects:['排期编号','登记日期','任务名称','所属群组','业务线','任务类型','备注']
};
function opsTemplate(key){
 const link=document.createElement('a');
 const url=URL.createObjectURL(new Blob(['\uFEFF'+opsColumns[key].join(',')+'\r\n'],{type:'text/csv;charset=utf-8'}));
 link.href=url;link.download='群组迁入_'+key+'.csv';link.click();setTimeout(()=>URL.revokeObjectURL(url),30000)
}
function opsImportFields(key){
 const tip={
  members:'一人一行。前四列必填，状态为在群或已离群，填入对应社群账号。跨群成员用 | 分隔群组，发言数和任务数也按同样顺序填写。空值保留未知。',
  history:'前五列必填。类型填写任务或奖励，有效和优秀填是、否或留空。任务与奖励沿用同一关联编号。同名多次记录请填写不同的原始记录编号。周活跃按任务完成日期统计，留空的记录只参与发奖日口径的统计。',
  projects:'前四列必填。历史排期只展示登记内容，可在任务页复制为新任务。'
 };
 byId('ops-import-body').innerHTML=`<div class="stack"><p>${tip[key]}</p>
 <p class="hint">${groups.map(g=>e(g.name)+'（'+g.id+'）').join('、')}。日期按 YYYY-MM-DD。编号请用英文、数字、下划线或短横线，保留前导零。</p>
 <pre>${e(opsColumns[key].join(' · '))}</pre>
 <input type="file" id="ops-file" aria-label="导入文件" accept=".csv,.txt,.tsv" onchange="opsReadFile('${key}',this)">
 <label class="field">UTF-8 CSV 或制表符分隔内容<textarea id="ops-input" placeholder="可含表头。每次先预览再确认。" oninput="opsDryRun('${key}')"></textarea></label><div id="ops-preview" aria-live="polite"></div></div>`
}
async function opsReadFile(key,input){
 const file=input.files[0];if(!file)return;
 if(file.size>8*1024*1024)return toast('文件较大，请拆分为每份 8 MB 以内');
 const target=byId('ops-input');
 try{
   const content=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
   if(target.isConnected){target.value=content;opsDryRun(key)}
 }catch{toast('请上传 UTF-8 编码的文本文件')}
}
function opsParse(text){
 text=text.replace(/^\uFEFF/,'').replace(/\r\n?/g,'\n');
 const delimiter=text.split('\n')[0].includes('\t')?'\t':',';
 let line=[],cell='',quoted=false,rows=[];
 for(let i=0;i<text.length;i++){
   const c=text[i];
   if(c==='"'&&(quoted||!cell)){
    if(quoted&&text[i+1]==='"'){cell+='"';i++}else quoted=!quoted;
   }else if(!quoted&&(c==='\n'||c===delimiter)){
    line.push(cell.trim());cell='';
    if(c==='\n'){rows.push(line);line=[]}
   }else cell+=c
 }
 if(quoted)throw new Error('引号未闭合，请核对文件');
 line.push(cell.trim());rows.push(line);
 return rows.filter(r=>r.some(Boolean))
}
function opsRequired(value,message){if(!value)throw new Error(message);return value}
function opsId(id){
 return opsRequired(typeof id==='string'&&/^[\w-]{1,96}$/.test(id)&&!(id in Object.prototype),'编号格式有误')&&id
}
function opsDay(day){
 return opsRequired(rpValidDate(day)&&day<=TODAY,'请填写不晚于今天的日期')&&day
}
function opsNumber(v){
 if(!v)return null;
 return opsRequired(/^\d{1,9}$/.test(v),'次数或金额须为非负整数')&&Number(v)
}
function opsFlag(v){
 if(!v)return null;
 return opsRequired(['是','否','1','0'].includes(v),'请填是、否或留空')&&['是','1'].includes(v)
}
function opsGroupList(s){
 const ids=s.split('|').map(part=>opsRequired(groups.find(g=>[g.id,g.name,g.short].includes(part.trim())),'群组无法识别').id);
 return opsRequired(new Set(ids).size===ids.length,'群组重复')&&ids
}
function opsMigrationKey(p,h){
 if(h.externalId)return p.id+'#'+h.externalId;
 return JSON.stringify([p.id,h.date,h.kind,h.title,h.tid||'',h.groups||p.groups])
}
function opsImportPlan(key){
 const rows=opsParse(byId('ops-input').value);
 if(rows[0]?.[0]===opsColumns[key][0])rows.shift();
 const players=new Map(db.players.map(p=>[p.id,p]));
 const ids=new Set(key==='members'?players.keys():db.tasks.map(t=>t.id));
 const history=new Set(),accounts=new Set();
 const accountKey=(k,v)=>k+'|'+(k==='ori'?crKey(v).replace(/\s/g,''):crKey(v));
 for(const p of db.players){
  if(key==='history')for(const h of p.history)history.add(opsMigrationKey(p,h));
  for(const [k,v] of [['ori',p.ori],['test',p.test],['dc',crewAccount(p,'g1')],['wa',crewAccount(p,'wa')]])if(v)accounts.add(accountKey(k,v))
 }
 const accepted=[],errors=[];
 rows.forEach((row,idx)=>{
  try{
   opsRequired(row.length<=opsColumns[key].length,'列数过多，请使用模板');
   const id=opsId(row[0]);
   if(key==='history'){
    const p=opsRequired(players.get(id),'找不到玩家编号'),[,date,scope,type,title,valid,excellent,amount,tid,externalId,completedOn]=row;
    const kind=type==='任务'?'task':type==='奖励'?'reward':'';
    opsRequired(kind&&title,'请填写类型与名称');
    const h={date:opsDay(date),groups:opsGroupList(scope||''),title,kind,valid:opsFlag(valid),excellent:opsFlag(excellent),amount:opsNumber(amount)};
    opsRequired(kind==='task'||h.amount!==null,'请填写奖励金额');
    opsRequired(!(h.valid===false&&h.excellent===true),'无效任务不能标为优秀');
    if(tid)h.tid='past_'+opsId(tid);
    if(externalId)h.externalId=opsId(externalId);
    if(completedOn){
     opsRequired(kind==='task','只有任务记录可填完成日期');
     h.completedOn=opsDay(completedOn)
    }
    const ref=opsMigrationKey(p,h);
    opsRequired(!history.has(ref),'重复的历史记录');history.add(ref);
    accepted.push({p,h});return
   }
   opsRequired(!ids.has(id),'编号重复');
   if(key==='projects'){
    const [,date,title,gids,line='',type='问卷调研',note='']=row;
    opsRequired(title,'缺少任务名称');
    const task={id,title,start:opsDay(date),end:date,type:type||'问卷调研',groups:opsGroupList(gids||''),line,note,owner:opsUser,
     payout:'',remind:'',status:'已完成',archive:true,parts:[],notices:{},audience:[],responses:[],exempt:[]};
    ids.add(id);accepted.push(task);return
   }
   const [,name,gids,status,dc='',wa='',ori='',test='',joined='',region='',chat='',count='',updated='',lane='',rank='',heroes='',device='',note='',peakRank='',role='',ageBand='',gender='']=row;
   const selected=opsGroupList(gids||'');
   opsRequired(name&&['在群','已离群'].includes(status),'需填写昵称和在群状态');
   opsRequired(selected.every(g=>g==='wa'?wa:dc),'缺少对应渠道账号');
   if(joined)opsDay(joined);
   const keys=Object.entries({dc,wa,ori,test}).filter(([,v])=>v).map(([k,v])=>accountKey(k,v));
   opsRequired(!keys.some(k=>accounts.has(k)),'账号已存在，请在原档案中分群');
   const byGroup=v=>{
    const values=v.split('|');opsRequired(values.length<=selected.length,'统计值比群组多');
    return Object.fromEntries(selected.map((g,i)=>[g,opsNumber(values[i])]))
   };
   const groupChats=byGroup(chat),groupCounts=byGroup(count);
   const person={id,name,groups:selected,active:status==='在群',ori,test,joined,region,lane,rank,heroes,device,note,peakRank,role,ageBand,gender,
    channel:selected[0]==='wa'?wa:dc,crewAccounts:{Discord:dc,WhatsApp:wa},groupChats,groupCounts,
    chat:groupChats[selected[0]],count:groupCounts[selected[0]],updated:opsFlag(updated),adv:test?true:null,batch:'',history:[],changes:[]};
   ids.add(id);keys.forEach(k=>accounts.add(k));accepted.push(person)
  }catch(err){errors.push(`第 ${idx+1} 条 · ${err.message}`)}
 });
 return {accepted,errors}
}
function opsDryRun(key){
 const target=byId('ops-preview');
 try{
  const plan=opsImportPlan(key);
  target.innerHTML=`<div class="stack"><div class="row">${pill('可追加 '+plan.accepted.length,'green')}${pill('跳过 '+plan.errors.length,'amber')}</div>
   ${plan.errors.length?`<pre>${e(plan.errors.slice(0,8).join('\n'))}</pre>`:''}
   <div class="table-wrap"><table><tbody>${plan.accepted.slice(0,10).map(r=>`<tr><td>${e(r.id||r.p.id)}</td><td>${e(r.title||r.name||r.h.title)}</td><td>${e(groupNames(r.groups||r.h.groups))}</td></tr>`).join('')}</tbody></table></div></div>`;
  return plan
 }catch(err){target.textContent=err.message}
}
function opsImport(key){
 const plan=opsDryRun(key);if(!plan?.accepted.length)return toast('没有可导入的数据');
 if(key==='members'){
   for(const p of plan.accepted){
    for(const key of plProfileKeys)plMarkRecorded(p,key,p[key]);
    for(const gid of p.groups){
     plMarkRecorded(p,'chat',getChat(p,gid),gid);
     plMarkRecorded(p,'count',crewCount(p,gid),gid);
    }
   }
   db.players.push(...plan.accepted);
   for(const g of groups)crewBaseCounts[g.id]=Math.max(crewBaseCounts[g.id]||0,members(g.id).length)
 }else if(key==='projects')db.tasks.push(...plan.accepted);
 else for(const {p,h} of plan.accepted)p.history.push(h);
 logAction('迁入'+({members:'成员名单',projects:'历史排期',history:'历史记录'})[key]+' · '+plan.accepted.length+' 条');
 closeDrawer();render();toast('已追加 '+plan.accepted.length+' 条，跳过 '+plan.errors.length+' 条')
}
