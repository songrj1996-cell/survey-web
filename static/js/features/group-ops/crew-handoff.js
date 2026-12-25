/* 每行沿用批次执行时保存的账号和群籍，外部跟进状态单独记录。 */
let chCurrent=null,chHistoryMode='全部批次',chFilter='',chQuery='',chKind='';
const chSelected=new Set();
const chService=b=>b.gid==='wa'?'WhatsApp':'Discord';
const chAccount=r=>r.channel;
const chUsable=r=>r&&!r.archived&&r.status!=='已失效';
const chPending=r=>r.status==='待处理'||r.status==='异常';
const chWhen=b=>[b.date,b.time].filter(Boolean).join(' ');
const chCount=(b,s)=>b.items.filter(r=>r.status===s).length;
const chStatus=s=>pill(s,({'待处理':'amber','已处理':'green','异常':'red'})[s]||'neutral');
function chBatchRow(b){
 const pending=crewPending(b),done=chCount(b,'已处理'),bad=chCount(b,'异常'),invalid=chCount(b,'已失效');
 const label=chHistoryMode==='待跟进'?'待跟进':'';
 return `<tr><td><div class="row">${pill(b.kind,b.kind==='清退'?'amber':'green')}<b>${e(b.id)}</b></div><div class="ch-title">${e(b.title)}</div></td>
 <td>${groupTag(b.gid)}<div class="hint">${chService(b)}</div></td><td>${e(chWhen(b))}<div class="hint">${e(b.mode)}执行</div></td>
 <td>${fmt(b.items.length)} 人<div class="hint">${invalid?'已失效 '+invalid+' 人':'已处理 '+done+' 人'}</div></td>
 <td><div class="ch-meter"><div class="between"><span>${done} / ${b.items.length-invalid} 已处理</span>${bad?pill(bad+' 异常','red'):''}</div>${progress(done,b.items.length-invalid,'var(--green)')}</div></td>
 <td>${b.kind==='清退'&&crewGap(b.gid)?btn('补员',`crewFill('${b.gid}')`,'link')+'　':''}${btn(pending?'跟进 '+pending+' 人':'查看清单',`chOpen('${b.id}','${label}')`,pending?'primary small':'small')}</td></tr>`;
}
function chPage(){
 const batches=crewBatches.filter(b=>scopeOK(b.gid));
 if(!batches.length)return `<section class="card pad stack">${empty('当前群组还没有清退或补员批次。处理成员后，需在外部群执行的操作会在这里列出。')}<div class="row ch-center">${btn('清退规则',"crewGo('rules')",'','settings')}${btn('去补员',"crewGo('join')",'primary','adduser')}</div></section>`;
 const pending=batches.filter(b=>crewPending(b)>0),rows=(chHistoryMode==='待跟进'?pending:batches).filter(b=>!chKind||b.kind===chKind);
 const outstanding=pending.reduce((n,b)=>n+crewPending(b),0);
 const bad=pending.reduce((n,b)=>n+chCount(b,'异常'),0);
 return `<div class="card">
 <div class="between ch-toolbar"><div class="row"><h2>外部群操作清单</h2>${outstanding?pill(outstanding+' 项待跟进','amber'):pill('暂无待办','green')}${bad?pill('含 '+bad+' 项异常','red'):''}</div>
 <div class="row"><div class="seg">${[['全部批次',batches],['待跟进',pending]].map(([s,bs])=>`<button class="${s===chHistoryMode?'active':''}" onclick="chHistoryMode='${s}';render()">${s} ${bs.length}</button>`).join('')}</div>
 <select aria-label="批次类型" onchange="chKind=this.value;render()"><option value="">全部类型</option>${['清退','补员'].map(k=>`<option ${chKind===k?'selected':''}>${k}</option>`).join('')}</select></div></div>
 <p class="hint ch-caption">名单变更后，请到对应的 Discord 或 WhatsApp 群手动操作，再回来勾选处理结果。</p>
 ${rows.length?`<div class="table-wrap"><table><thead><tr><th>批次 / 规则</th><th>群组</th><th>执行时间</th><th>变更人数</th><th>外部处理进度</th><th></th></tr></thead><tbody>${rows.map(chBatchRow).join('')}</tbody></table></div>`:empty('当前筛选下暂无批次')}</div>`;
}
function chFiltered(){
 const q=chQuery.trim().toLowerCase();
 return chCurrent.items.filter(r=>(chFilter==='待跟进'?chPending(r):!chFilter||r.status===chFilter)&&
   (!q||[r.pid,r.name,r.channel,r.ori,r.action,r.reason,r.note,r.before,r.after].join(' ').toLowerCase().includes(q)));
}
function chChecked(){return chFiltered().filter(r=>chUsable(r)&&chSelected.has(r))}
function chOpen(id,filter='',retain=false){
 const b=crewBatches.find(b=>b.id===id);
 if(!b)return toast('未找到该批次');
 chCurrent=b;chSelected.clear();chFilter=filter;if(!retain)chQuery='';
 const invalid=chCount(b,'已失效'),service=chService(b);
 drawer('外部操作清单 · '+b.id,`<div class="stack">
 <div class="between"><div class="row">${groupTag(b.gid)}${pill(b.kind)}<h2>${e(b.title)}</h2></div>${pill(service,'purple')}</div>
 <div class="between"><p class="hint">${e(chWhen(b))} · ${e(b.mode)}执行 · 共 ${b.items.length} 人${invalid?' · '+invalid+' 项已失效，勿再执行':''}</p>
 <div class="row">${b.kind==='清退'&&crewGap(b.gid)?btn('去补员 · 缺 '+crewGap(b.gid)+' 人',`crewFill('${b.gid}')`,'small','adduser'):''}${btn('导出 CSV','chExport()','small','file')}</div></div>
 <div class="notice">${service} 群操作需人工完成。这里保留执行时的账号和成员状态。勾选后可标记处理结果，不会修改外部群。</div>
 <div class="between ch-filter"><div class="seg">${['','待跟进','待处理','异常','已处理','已失效'].map(k=>`<button class="${k===chFilter?'active':''}" onclick="chFilter='${k}';chRefresh(true)">${k||'全部'} ${k==='待跟进'?crewPending(b):k?chCount(b,k):b.items.length}</button>`).join('')}</div>
 <input type="search" aria-label="搜索成员、账号、原因或备注" placeholder="搜索成员、账号、原因或备注" value="${e(chQuery)}" oninput="chQuery=this.value;chRefresh()"></div>
 <div id="ch-body"></div>
 </div>`,'<div class="between ch-foot" id="ch-foot"></div>',1190);
 chPaint();
}
function chRefresh(statusChanged=false){
 chSelected.clear();
 if(statusChanged)byId('drawerBody').querySelectorAll('.ch-filter .seg button').forEach((x,i)=>x.classList.toggle('active',['','待跟进','待处理','异常','已处理','已失效'][i]===chFilter));
 chPaint();
}
function chPaint(){
 const rows=chFiltered();
 byId('ch-body').innerHTML=rows.length?`<div class="table-wrap ch-grid"><table><thead><tr><th><input type="checkbox" id="ch-all" aria-label="勾选当前筛选中全部有效记录" onchange="chToggleAll(this.checked)"></th>
 <th>成员 / 平台编号</th><th>${chService(chCurrent)} 账号 / 正式服</th><th>群籍变更</th><th>外部操作 / 原因</th><th>跟进状态 / 备注</th><th></th></tr></thead><tbody>
 ${rows.map(r=>{
 const i=chCurrent.items.indexOf(r),valid=chUsable(r),updated=r.updates?.at(-1);
 return `<tr class="${valid?'':'ch-void'}"><td><input type="checkbox" aria-label="勾选 ${e(r.name)}" ${valid?'':'disabled'} ${chSelected.has(r)?'checked':''} data-ch-index="${i}" onchange="chToggle(${i},this.checked)"></td>
 <td><b>${e(r.name)}</b><div class="hint">${e(r.pid)}</div></td><td>${e(r.channel||'账号缺失')}<div class="hint">${e(r.ori||'—')}</div></td>
 <td>${e(r.before)} ${icon('arrow',13)} ${e(r.after)}</td>
 <td><span class="ch-action">${e(r.archived?'已完成归档':r.action)}</span><div class="hint ch-text">${e(r.reason||'—')}</div></td>
 <td>${chStatus(r.status)}<div class="hint ch-text">${e(r.note||'')}${updated?`<div>${e(updated.time)} · ${e(updated.actor||'')}</div>`:''}</div></td>
 <td>${btn('详情',`chInfo(${i})`,'link')}</td></tr>`;
 }).join('')}</tbody></table></div>`:empty('当前筛选下没有成员');
 chFooter();
}
function chToggle(i,checked){
 const r=chCurrent.items[i];
 if(checked&&chUsable(r))chSelected.add(r);else chSelected.delete(r);
 chFooter();
}
function chToggleAll(checked){
 chSelected.clear();
 if(checked)chFiltered().filter(chUsable).forEach(r=>chSelected.add(r));
 byId('ch-body').querySelectorAll('[data-ch-index]').forEach(node=>node.checked=checked&&!node.disabled);
 chFooter();
}
function chFooter(){
 const rows=chFiltered(),valid=rows.filter(chUsable),sel=chChecked(),n=sel.length;
 const all=byId('ch-all');
 if(all){all.disabled=!valid.length;all.checked=n>0&&n===valid.length;all.indeterminate=n>0&&n<valid.length;}
 const undo=sel.some(r=>r.status!=='待处理'),done=sel.some(r=>r.status!=='已处理');
 byId('ch-foot').innerHTML=`<div class="row"><b>已选 ${n} / ${valid.length}</b><span class="hint">${rows.length} 条匹配</span>${n?btn('清空','chToggleAll(false)','link'):''}</div>
 <div class="row ch-actions">${n?btn('复制渠道账号','chCopy()','small','copy')+btn('备注',"chMark('备注')",'small')+
 (undo?btn('撤回标记',"chMark('待处理')",'small'):'')+btn('标记异常',"chMark('异常')",'small')+
 (done?btn('标记已处理',"chMark('已处理')",'primary small','check'):''):btn('关闭','closeDrawer()')}</div>`;
}

const chHeaders=['批次编号','业务类型','执行模式','名单变更时间','群组','外部渠道','规则说明','成员编号','成员代号','渠道账号','正式服账号','操作前','操作后','需执行动作','原因','跟进状态','备注','最近标记时间'];
function chCells(r){
 const b=chCurrent;
 return [b.id,b.kind,b.mode,chWhen(b),group(b.gid)?.name,chService(b),b.title,r.pid,r.name,r.channel,r.ori,r.before,r.after,r.archived?'已完成归档，勿重复操作':chUsable(r)?r.action:'已失效，勿操作',r.reason,r.status,r.note,r.updates?.at(-1)?.time||''];
}
function chInfo(i){
 const r=chCurrent.items[i],events=r.updates||[];
 const cells=chCells(r);
 modal('跟进详情 · '+r.name,`<div class="stack">
 ${chUsable(r)?'':'<div class="notice">账号或群籍已发生变化，旧记录仅供核对，请勿操作。</div>'}
 <div class="ch-details">${chHeaders.map((h,j)=>`<span class="muted">${e(h)}</span><div>${e(cells[j]||'—')}</div>`).join('')}</div>
 ${events.length?`<div class="divider"></div><h3>跟进记录</h3>${events.slice().reverse().map(x=>`<div class="ch-event"><div class="between"><strong>${e(x.label)}</strong><span class="hint">${e(x.time)} · ${e(x.actor||'')}</span></div><p>${e(x.note)}</p></div>`).join('')}`:''}
 </div>`,btn('关闭','closeModal()'),535);
}
const chLabel={'已处理':'标记已处理','异常':'标记异常','待处理':'撤回标记','备注':'追加备注'};
function chTargets(status){return chChecked().filter(r=>!['已处理','待处理'].includes(status)||r.status!==status)}
function chMark(status){
 const rows=chTargets(status);
 if(!rows.length)return toast('没有可变更的成员');
 const msg={'已处理':'请先核实外部渠道的操作已完成。','异常':'异常成员仍显示在待跟进列表。','待处理':'所选成员将恢复为待处理，原备注保留。撤回不会还原平台群籍。','备注':'备注将追加到每位成员的原有记录，跟进状态保持不变。'}[status];
 const required=['异常','备注'].includes(status);
 modal(chLabel[status],`<div class="stack">
 <div class="row">${groupTag(chCurrent.gid)}<b>${e(chCurrent.id)} · ${rows.length} 人</b></div>
 <p>${e(rows.slice(0,5).map(r=>r.name).join('、'))}${rows.length>5?' 等':''}</p>
 <p class="notice">${msg} 本次仅更新跟进清单。</p>
 <label class="field">${status==='异常'?'异常原因':'跟进备注'}${required?'（必填）':'（选填）'}<textarea id="ch-note" rows="3" maxlength="500" placeholder="请勿填写真实联系方式或私信原文"></textarea></label>
 </div>`,btn('取消','closeModal()')+btn('确认'+chLabel[status],`chCommit('${status}')`,'primary'));
}
function chCommit(status){
 const note=byId('ch-note').value.trim(),rows=chTargets(status);
 if(['异常','备注'].includes(status)&&!note){byId('ch-note').focus();return toast('请填写'+(status==='异常'?'异常原因':'跟进备注'))}
 if(!rows.length)return toast('没有可变更的成员');
 const time=crewDay(chCurrent.gid)+' '+new Date().toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
 rows.forEach(r=>{
   (r.updates??=[]).push({time,actor:opsUser,label:status==='备注'?'追加备注':r.status+' → '+status,note});
   if(status!=='备注')r.status=status;
   if(note)r.note=[r.note,note].filter(Boolean).join('\n');
 });
 logAction(chCurrent.id+' · '+chLabel[status]+' · '+rows.length+' 人');
 closeModal();render();chOpen(chCurrent.id,chFilter,true);
 toast(chLabel[status]+' · '+rows.length+' 人');
}

/* 导出只响应显式点击，所有文本加引号，防止表格软件把备注等字段当作公式。 */
function chCsvCell(v){
 let s=String(v??'').replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g,' ').replace(/[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/g,'');
 if(/^[=+\-@]/.test(s.normalize('NFKC').trimStart())||/^(\d{15,}|0\d+)$/.test(s))s="'"+s;
 return '"'+s.replace(/"/g,'""')+'"';
}
async function chDownload(rows,label){
 if(!await opsRequireSaved())return;
 if(!rows.length)return toast('暂无可导出的记录');
 const csv='\uFEFF'+[chHeaders,...rows.map(chCells)].map(line=>line.map(chCsvCell).join(',')).join('\r\n')+'\r\n';
 try{
   const href=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8;'}));
   const link=document.createElement('a');
   link.href=href;link.download='群组跟进_'+String(chCurrent.id).replace(/[^a-zA-Z0-9_-]/g,'_')+'_'+label+'.csv';
   document.body.appendChild(link);link.click();link.remove();
   setTimeout(()=>URL.revokeObjectURL(href),30000);
   closeModal();toast('已生成本地 CSV · '+rows.length+' 条');
 }catch(err){toast('当前窗口不支持本地下载，请在浏览器中打开平台');}
}
function chExport(){
 const rows=chFiltered();
 modal('导出跟进清单',`<div class="stack"><p>批次 ${e(chCurrent.id)} · UTF-8 CSV。包含渠道账号、操作说明、当前状态与跟进备注。</p>
 <div class="notice">账号仅供内部跟进，请妥善保管。导出到本机，不会向 Discord 或 WhatsApp 发送数据。勾选仅用于批量标记与复制。</div></div>`,
 btn('取消','closeModal()')+btn('全部 '+chCurrent.items.length+' 条',"chDownload(chCurrent.items,'全部')")+(rows.length?btn('当前筛选 '+rows.length+' 条',"chDownload(chFiltered(),'筛选')",'primary'):''));
}
async function chCopy(){
 if(!await opsRequireSaved())return;
 const rows=chChecked();
 if(!rows.length)return toast('请先勾选需要复制的成员');
 const values=rows.map(r=>String(chAccount(r)||'').replace(/[\r\n\t]/g,' ').trim()).filter(x=>x&&x!=='—');
 const unique=[...new Set(values)],payload=unique.join('\n'),n=rows.length-values.length;
 const hint=unique.length+' 个渠道账号'+(n?'，跳过 '+n+' 条缺失账号':'');
 if(!unique.length)return toast('所选成员缺少渠道账号');
 try{await navigator.clipboard.writeText(payload);toast('已复制 '+hint);}
 catch(err){
   modal('渠道账号 · 只读预览',`<div class="stack"><p>此窗口无法直接写入剪贴板。可手动复制下方 ${e(hint)}。</p><textarea readonly aria-label="勾选的渠道账号" rows="9" class="ch-accounts" onclick="this.select()">${e(payload)}</textarea></div>`,btn('关闭','closeModal()'));
 }
}
