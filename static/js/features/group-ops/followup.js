
function matrix(){
 const ts=scopedTasks().filter(t=>!t.archive&&t.status!=='待发布');
 drawer('参与总表',`<div class="stack">${mxTabs()}<div class="notice">每位在群玩家只占一行。点击任务标题查看该任务的参与名单，点击玩家查看历次任务与奖励。未分配的任务不计入应交。</div>
 <div class="between"><input type="search" id="mxName" placeholder="搜索玩家、编号或账号" oninput="matrixBody()"><div class="row"><select aria-label="按任务筛选" id="mxTask" onchange="matrixBody()"><option value="">全部已发布任务</option>${ts.map(t=>`<option value="${t.id}">${e(t.title)}</option>`).join('')}</select>
 <select id="mxStatus" aria-label="参与情况" onchange="matrixBody()"><option value="">所有参与情况</option><option>有未提交</option><option>全部已交</option><option>有豁免</option><option>有待复核</option></select></div></div><div id="mxContent"></div></div>`,btn('返回','closeDrawer()'),1110);
 matrixBody()
}
function matrixBody(limit=50){
 const q=byId('mxName').value.toLowerCase().trim(),pick=byId('mxTask').value,mode=byId('mxStatus').value;
 const ts=scopedTasks().filter(t=>!t.archive&&t.status!=='待发布'&&(!pick||t.id===pick));
 const cells=ts.map(t=>{
 const m=new Map(t.audience.map(id=>[id,t.exempt?.includes(id)?'豁免':'未提交']));
 for(let r of t.responses){
   if(m.get(r.pid)==='待复核')continue;
   if(!['进行中','待标注'].includes(t.status))m.set(r.pid,m.get(r.pid)==='优秀'||r.grade==='优秀'?'优秀':m.get(r.pid)==='有效'||r.grade==='有效'?'有效':'无效');
   else m.set(r.pid,t.status==='待标注'&&r.grade==='待复核'?'待复核':'已交')
 }
 return m
 });
 const arr=members().filter(p=>[p.id,p.ori,p.name,crewAccount(p,'g1'),crewAccount(p,'wa')].join(' ').toLowerCase().includes(q)).map(p=>{
 const values=cells.map((m,i)=>{
   const status=m.get(p.id);
   // A task and a player can each match the filter but only overlap in an unselected group.
   return status&&(scope==='all'||tskMemberGroups(ts[i],p).some(scopeOK))?status:'—';
 });
 const planned=values.filter(v=>!['—','豁免'].includes(v)).length,miss=values.filter(v=>v==='未提交').length;
 return {p,values,planned,miss}
 }).filter(x=>!mode||({'全部已交':x.planned>0&&!x.miss,'有未提交':x.miss>0,'有豁免':x.values.includes('豁免'),'有待复核':x.values.includes('待复核')})[mode]);
 const tones={'未提交':'amber','待复核':'purple','已交':'blue','优秀':'purple','有效':'green','无效':'red'};
 byId('mxContent').innerHTML=`<div class="stack"><div class="between"><b>共 ${arr.length} 人 · ${ts.length} 项任务</b><span class="hint">提交任一子任务即计已交</span></div>
 ${arr.length&&ts.length?`<div class="card table-wrap mx"><table><thead><tr><th>玩家</th><th>已交 / 应交</th>${ts.map(t=>`<th><button onclick="openTask('${t.id}','audience')">${e(t.title)} ${icon('right',13)}</button><p class="hint">${dateMD(t.end)} 截止</p></th>`).join('')}</tr></thead><tbody>
 ${arr.slice(0,limit).map(({p,values,planned,miss})=>`<tr class="clickable" onclick="openPlayer('${p.id}','tasks')"><td><b>${e(p.name)}</b><div class="hint">${e(groupNames(p.groups))}</div></td><td>${planned?`${planned-miss} / ${planned}`:'—'}</td>${values.map(v=>`<td>${v==='—'?v:pill(v,tones[v])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>${limit<arr.length?btn('加载更多',`matrixBody(${limit+50})`,'small'):''}`:empty('没有匹配的任务或成员')}</div>`
}

// Keep UIDs as strings. Sorting and CRLF rows follow the reward platform TXT contract.
function qrAccount(ori){
 const raw=String(ori||'').replace(/[\u200b\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]/g,'');
 const match=/^\s*(\d+)\s*\(\s*(\d+)\s*\)\s*$/.exec(raw);
 return match?{uid:match[1],zone:match[2],key:`${match[1]}(${match[2]})`}:null
}
function qrText(b){
 const rows=b.items.map(row=>({...qrAccount(row.ori),value:row.amount}));
 if(rows.some(r=>!r.uid||!r.zone||!Number.isSafeInteger(r.value)||r.value<1))return '';
 const compare=(s,t)=>s.length-t.length||s.localeCompare(t);
 rows.sort((a,b)=>compare(a.zone,b.zone)||compare(a.uid,b.uid));
 return rows.map(r=>`${r.zone}\t${r.uid}\t301-${r.value}\r\n`).join('')
}
function qrExportable(id){
 const b=db.batches.find(x=>x.id===id);
 if(!b||b.status==='已作废'||b.status==='待发放'&&qrBatchConflicts(b).length){
   toast('批次已失效或账号、群籍有变化，请重新核对');return null
 }
 if(!qrText(b)){toast('请核对正式服 ID，需使用 uid(zoneid) 格式');return null}
 return b
}
async function txtView(id){
 if(!(await opsRequireSaved()))return;
 const b=qrExportable(id);if(!b)return;
 modal('发奖 TXT 预览',`<div class="stack"><div class="notice">按区服、账号、奖励三列生成。${b.status==='已发放'?'本批次已确认发放，请勿重复操作。':'下载仅生成文件，请实际发放后再确认。'}</div><div class="between"><b>${e(b.id)} · ${b.items.length} 个账号</b><span>${fmt(qrTotal(b.items))} 钻</span></div><textarea readonly style="font-family:Consolas,monospace;tab-size:12" rows="10" aria-label="TXT 预览">${e(qrText(b))}</textarea></div>`,
   btn('关闭','closeModal()')+btn('复制 TXT 内容',`qrDownload('${id}',true)`,'','copy')+btn('下载 TXT',`qrDownload('${id}')`,'primary','file'),620)
}
async function qrDownload(id,copy=false){
 if(!(await opsRequireSaved()))return;
 const b=qrExportable(id);if(!b)return;
 if(copy)return opsCopyText(qrText(b),'发奖 TXT');
 const a=document.createElement('a');
 a.download=`奖励发放-${b.date}-${b.id}.txt`;
 const href=URL.createObjectURL(new Blob([qrText(b)],{type:'text/plain;charset=utf-8'}));
 a.href=href;document.body.appendChild(a);a.click();a.remove();
 setTimeout(()=>URL.revokeObjectURL(href),30000)
}
function eligibleFor(p,ts,x){
 if(!p?.active)return false;
 const match=t=>tskMemberGroups(t,p).some(g=>p.groups.includes(g));
 const earned=ts.filter(t=>x.breakdown.some(z=>z.tid===t.id&&z.amount>0));
 return earned.length?earned.every(match):ts.some(t=>t.groups.some(g=>p.groups.includes(g)))
}

function intake(id){
 const t=task(id);if(t?.status!=='进行中')return;
 modal('关联反馈',`<div class="stack"><b>${e(t.title)}</b>
 <div class="notice">粘贴三列数据或选择 UTF-8 CSV、TSV 文件。按玩家编号或正式服账号匹配已发布的名单。跳过重复、未匹配和豁免记录。</div>
 <label class="field">子任务<select id="iaPart" onchange="intakeRead('${id}')">${t.parts.map((x,i)=>`<option value="${i}">${e(x.name)}</option>`).join('')}</select></label>
 <div class="between"><b>导入答卷</b>${window.opsSandbox?btn('填入演示样例',`intakeSample('${id}')`,'small'):''}</div>
 <input type="file" id="iaFile" aria-label="导入答卷文件" accept=".csv,.tsv,.txt" onchange="intakeFile('${id}',this)">
 <textarea id="iaInput" rows="5" aria-label="反馈答卷" placeholder="玩家编号或正式服账号、完成次数、反馈文本，可用制表符或逗号分隔" oninput="intakeRead('${id}')"></textarea>
 <div class="row"><label class="row"><input type="checkbox" id="iaHeader" onchange="intakeRead('${id}')">首行为列名</label><span class="hint">无次数列时可选择默认 1 次</span></div>
 <div class="row">${['编号列','反馈列','次数列'].map((s,i)=>`<label class="field grow">${s}<select id="ia${i}" onchange="intakeRead('${id}')"></select></label>`).join('')}</div>
 <div id="iaPreview"></div></div>`,btn('取消','closeModal()')+btn('确认关联',`intakeApply('${id}')`,'primary'),710);
 intakeRead(id)
}
async function intakeFile(id,input){
 const file=input.files[0];if(!file)return;
 const field=byId('iaInput');
 try{
  const text=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
  if(!field.isConnected||file!==input.files[0])return;
  if(text.includes('\0'))throw new Error();
  field.value=text;
  byId('iaHeader').checked=/^(?:玩家编号|玩家id|正式服|账号|player.?id|uid|id)(?:[,\t ]|$)/i.test(text);
  intakeRead(id)
 }catch{
  if(!field.isConnected||file!==input.files[0])return;
  field.value='';intakeRead(id);toast('无法读取文件，请转换为 UTF-8 CSV 或 TSV 再导入')
 }
}
function intakeSample(id){
 if(!window.opsSandbox)return;
 const t=task(id),part=+byId('iaPart').value,n=t.parts[part].min;
 const ids=t.audience.filter(pid=>!t.exempt.includes(pid)&&!t.responses.some(x=>x.pid===pid&&x.part===part)).slice(0,2);
 byId('iaInput').value=[...ids.map((pid,i)=>[pid,n,i?'完成对局，建议增加新手提示。':'进入游戏后技能提示有延迟。']),[ids[0]||t.audience[0],n,'补充说明'],['P-DEMO',n,'编号有误的样例']].map(a=>a.join('\t')).join('\n');
 byId('iaHeader').checked=false;intakeRead(id)
}

// Quoted fields can contain line breaks, escaped quotes and delimiters.
function intakeParse(input){
 const data=input.replace(/^\ufeff/,'').replace(/\r\n?/g,'\n');
 const sep=data.split('\n',1)[0].includes('\t')?'\t':',';
 let quoted=false,after=false,s='',row=[],rows=[];
 for(let i=0;i<=data.length;i++){
  const c=data[i]??'\n';
  if(quoted){
   if(c!=='"'){s+=c;continue}
   if(data[i+1]==='"'){s+='"';i++;continue}
   quoted=false;after=true;continue
  }
  if(c===sep||c==='\n'){
   row.push(s.trim());s='';after=false;
   if(c==='\n'){if(row.some(Boolean))rows.push(row);row=[]}
  }else if(after&&c.trim())throw Error('引号后的内容不符合 CSV 格式');
  else if(c==='"'&&!s&&!after)quoted=true;
  else s+=c
 }
 if(quoted)throw Error('请补全答卷中的双引号');
 return rows
}
function intakeRead(id){
 const t=task(id),part=+byId('iaPart').value;
 let data;
 try{data=intakeParse(byId('iaInput').value)}catch(err){byId('iaPreview').textContent=err.message;return []}
 const header=byId('iaHeader').checked?data.shift():null;
 const width=data.reduce((m,row)=>Math.max(m,row.length),Math.max(header?.length||0,3));
 if(width>500){byId('iaPreview').textContent='请保留需要关联的列后再导入（最多 500 列）';return []}
 const indices=[0,2,1].map((def,i)=>{
  const select=byId('ia'+i),sel=select.value!==''&&Number(select.value)<width?Number(select.value):def;
  select.innerHTML=Array.from({length:width},(_,n)=>`<option value="${n}">${n+1} · ${e(header?.[n]||['编号','次数','反馈'][n]||'列')}</option>`).join('')+(i===2?'<option value="-1">默认 1 次</option>':'');
  select.value=String(sel);return sel
 });
 const [a,b,ci]=indices,seen=new Set(t.responses.filter(r=>r.part===part).map(r=>r.pid));
 const keys=new Map();
 for(const id of t.audience){
  const p=player(id);
  for(const key of [id,p.ori,qrAccount(p.ori)?.key].filter(Boolean)){
   if(!keys.has(key))keys.set(key,new Set());
   keys.get(key).add(id)
  }
 }
 const rows=data.map(fields=>{
  const key=fields[a],text=fields[b],count=ci<0?1:Number(fields[ci]);
  const found=keys.get(qrAccount(key)?.key||key),pid=found?.values().next().value;
  const reason=new Set(indices).size!==3?'请分开选列':!pid?'未匹配':found.size>1?'多个账号':t.exempt?.includes(pid)?'已豁免':seen.has(pid)?'重复':!text||!Number.isSafeInteger(count)||count<1?'内容有误':'';
  if(!reason)seen.add(pid);return {key,pid,part,count,text,reason}
 });
 const ok=rows.filter(x=>!x.reason);
 byId('iaPreview').innerHTML=`<div class="stack"><b>可关联 ${ok.length} 条　·　跳过 ${rows.length-ok.length} 条</b><div class="table-wrap card"><table><thead><tr><th>编号</th><th>反馈</th><th>核对结果</th></tr></thead><tbody>${rows.slice(0,30).map(r=>`<tr><td>${e(r.key||'—')}</td><td><div class="ellip" style="max-width:245px">${e(r.text||'—')}</div></td><td>${pill(r.reason||'可关联',r.reason?'amber':'green')}</td></tr>`).join('')}</tbody></table></div>${rows.length>30?'<p class="hint">仅预览前 30 行</p>':''}</div>`;
 return ok
}
function intakeApply(id){
 const t=task(id);if(t?.status!=='进行中')return;
 const ok=intakeRead(id);if(!ok.length)return toast('没有可关联的记录');
 ok.forEach(({pid,part,count,text})=>t.responses.push({pid,part,count,text,grade:'待复核',receivedOn:TODAY}));
 tskRosterDone(t,`已关联 ${ok.length} 条反馈，等待复核`)
}
