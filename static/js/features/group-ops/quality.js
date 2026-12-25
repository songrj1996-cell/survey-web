
/* 人工复核、批次锁定与发放记录。 */
let qrReviewTab='待标注',qrPayTab='待结算',qrSelection=[],qrDraft=null,qrFilter='',qrKeyword='',qrTid='',qrHistQuery='',qrHistDate='',qrHistMax=50;
function qrTabs(opts,current,field){
    return '<div class="tabs">'+opts.map(([k,n])=>`<button class="${current===k?'active':''}" onclick="${field}='${k}';render()">${e(k)} <span class="qr-counter">${fmt(n)}</span></button>`).join('')+'</div>';
}
function qrName(pid,clickable=true){
    const p=player(pid);
    return p?`<div class="row qr-person">${avatar(p)}<div>${clickable?`<button class="qr-player" onclick="openPlayer('${pid}')">${e(p.name)}</button>`:`<b>${e(p.name)}</b>`}<div class="hint">${e(p.ori||p.id)}</div></div></div>`:e(pid);
}
function qrTitle(t){
    return `<div class="qr-title">${e(t.title)}</div><div class="hint">${e(groupNames(t.groups))} · ${e(t.owner)}</div>`;
}
function qrCross(ts){
    const ids=[...new Set(ts.flatMap(t=>t.groups))];
    return ids.length<2?'':`<div class="notice">本次按整项任务处理，包含 ${e(groupNames(ids))} 的全部参与者。切换群组只筛选任务。</div>`;
}
function qrGrades(t){
    const n=k=>t.responses.filter(r=>r.grade===k).length;
    return {pending:n('待复核'),good:n('优秀'),ok:n('有效'),bad:n('无效')};
}
function qrMoney(n){return `<b class="qr-money">${fmt(n)} <span>钻</span></b>`}
function qrTotal(arr){return arr.reduce((n,r)=>n+(Number(r.amount)||0),0)}
function qrStats(list){
    return `<div class="qr-stats">${list.map(([label,value])=>`<div><span class="hint">${e(label)}</span><strong>${e(value)}</strong></div>`).join('')}</div>`;
}
function qualityPage(){
    const ts=scopedTasks().filter(t=>!t.archive&&t.responses.length&&['待标注','待结算','待发放','已完成'].includes(t.status));
    const active=ts.filter(t=>t.status==='待标注'), done=ts.filter(t=>t.status!=='待标注');
    const shown=qrReviewTab==='待标注'?active:done;
    const rows=shown.map(t=>{
        const g=qrGrades(t),n=t.responses.length;
        return `<tr class="clickable" onclick="if(!event.target.closest('button'))openReview('${t.id}')"><td>${qrTitle(t)}</td><td>${e(dateMD(t.end))}</td><td>${submitted(t)} 人</td>
        <td><div class="between qr-review-count"><span>${n-g.pending} / ${n}</span>${g.pending?pill(g.pending+' 待复核','amber'):pill('已核完','green')}</div>${progress(n-g.pending,n)}</td>
        <td>${g.good} / ${g.ok} / ${g.bad}</td><td>${qrMoney(total(t))}</td><td>${btn(t.status==='待标注'?(g.pending?'复核':'确认结果'):'查看结果',`openReview('${t.id}')`,t.status==='待标注'?'small primary':'small')}</td></tr>`;
    }).join('');
    return `<div class="stack">${heading('质量标注','任务回收后进入复核，确认结果时同步玩家档案和奖励明细。',btn('标注工作台',"opsLegacy('quality')",'','file')+btn('查看任务', "go('tasks')",'','file'))}
    <section class="card">${qrTabs([['待标注',active.length],['已标注',done.length]],qrReviewTab,'qrReviewTab')}
    ${rows?`<div class="table-wrap"><table><thead><tr><th>任务 / 群组</th><th>截止</th><th>已交</th><th>已标注条数</th><th>优秀 / 有效 / 无效</th><th>预估奖励</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`:empty('当前范围内暂无'+qrReviewTab+'任务')}</section>
    </div>`;
}
function openReview(tid){
    const t=task(tid);
    if(!t||t.archive) return toast('历史项目仅供查阅');
    qrTid=tid;qrKeyword='';
    qrFilter=qrGrades(t).pending?'待复核':'全部';
    qrDrawReview();
}
function qrDrawReview(){
    const t=task(qrTid), g=qrGrades(t),editable=t.status==='待标注';
    const rules=t.parts.map(x=>`<div class="between small"><b>${e(x.name)}</b><span class="muted">至少 ${x.min} 次 · 有效 ${x.base} 钻 · 优秀追加 ${x.bonus} 钻</span></div>`).join('');
    const footer=editable?
        btn('稍后继续','closeDrawer()')+(g.pending?btn('定位待复核 '+g.pending+" 条","qrFilter='待复核';qrKeyword='';qrDrawReview()",'primary'):btn('确认标注结果','qrFinishReview()','primary','check')):
        btn('返回任务',`openTask('${t.id}')`)+(t.status==='待结算'?btn('预览奖励',`openSettlement('${t.id}')`,'primary','gift'):'');
    drawer('质量标注',`<div class="stack"><div class="between"><h2>${e(t.title)}</h2>${phase(t)}</div>
    ${qrCross([t])}<div class="qr-rule">${rules}</div>
    ${qrStats([['提交玩家',submitted(t)],['待复核',g.pending],['优秀',g.good],['预估钻石',fmt(total(t))]])}
    <div class="between"><div class="seg">${['全部','待复核','优秀','有效','无效'].map((x,i)=>`<button class="${qrFilter===x?'active':''}" onclick="qrFilter='${x}';qrKeyword='';qrDrawReview()">${x} ${[t.responses.length,g.pending,g.good,g.ok,g.bad][i]}</button>`).join('')}</div>
    <input class="qr-find" placeholder="搜索玩家或反馈" aria-label="搜索玩家或反馈" id="qr-needle" value="${e(qrKeyword)}" oninput="qrKeyword=this.value;qrFind(this,'qr-resp')"></div>
    <div class="hint">${editable?'请逐条确认反馈质量。未达门槛的反馈不计奖励。':'结果已确认，保留最终判断和奖励依据。'}</div>
    <div id="qr-resp" class="stack">${t.responses.map((r,i)=>{
        if(qrFilter!=='全部'&&r.grade!==qrFilter)return '';
        const part=t.parts[r.part],low=r.count<part.min;
        return `<section class="qr-response" data-row><div class="between">${qrName(r.pid,false)}<div class="row">${pill(part.name+' · '+r.count+' 次')}${low?pill('数量不足','red'):qrMoney(amount(t,r))}</div></div>
        <p class="qr-answer">${e(r.text||'无文本反馈')}</p><div class="between">
        <span class="row small">${pill(r.grade,({'待复核':'amber','无效':'red','优秀':'purple','有效':'green'})[r.grade])}${r.qrBy?e(r.qrBy):r.grade==='待复核'?'需人工判断':'预标注'}</span>
        ${editable?`<div class="row qr-options">${['无效','有效','优秀','AI 作答'].map(x=>btn(x,`qrGrade(${i},'${x}')`,'small')).join('')}</div>`:''}</div></section>`;
    }).join('')||empty('当前筛选下没有反馈')}</div></div>`,footer,830);
    if(qrKeyword)qrFind(document.getElementById('qr-needle'),'qr-resp');
}
function qrFind(input,id){
    const root=document.getElementById(id);if(!root)return;
    const query=input.value.trim().toLowerCase();
    root.querySelectorAll('[data-row]').forEach(el=>el.hidden=!el.textContent.toLowerCase().includes(query));
    const parent=root.closest('.table-wrap')||root.parentElement;
    parent.querySelector(':scope > .qr-none')?.remove();
    if(root.querySelector('[data-row]')&&!root.querySelector('[data-row]:not([hidden])'))parent.insertAdjacentHTML('beforeend','<div class="qr-none hint">未找到匹配内容</div>');
}
function qrGrade(i,x){
    const t=task(qrTid);
    if(t.status!=='待标注')return;
    const r=t.responses[i],y=document.getElementById('drawerBody').scrollTop;
    r.grade=x==='AI 作答'?'无效':x;
    r.qrBy=opsUser+(x==='AI 作答'?' · 判为 AI 作答':' · 人工确认');
    if(!t.responses.some(a=>a.grade===qrFilter)) qrFilter='全部';
    render();qrDrawReview();document.getElementById('drawerBody').scrollTop=y;
}
function qrFinishReview(){
    const t=task(qrTid),g=qrGrades(t);
    if(t.status!=='待标注'||g.pending)return;
    modal('确认标注结果',`<div class="stack"><b>${e(t.title)}</b>${qrStats([['优秀',g.good],['有效',g.ok],['无效',g.bad],['预估钻石',fmt(total(t))]])}
    <p class="muted">将锁定本次判断，写入 ${submitted(t)} 位玩家的任务记录。实际发放前，再核对在群状态和账号。</p></div>`,btn('继续检查','closeModal()')+btn('确认并进入结算','qrCommitReview()','primary'));
}

function qrWriteHistory(t,pid,date){
 const p=player(pid);
 if(!p)return;
 p.history??=[];
 const rr=t.responses.filter(r=>r.pid===pid);
 const pass=r=>r.count>=t.parts[r.part].min&&['优秀','有效'].includes(r.grade);
 const prior=p.history.find(r=>r.kind==='task'&&r.tid===t.id);
 if(prior){prior.date=date;return}
 const completedOn=rr.map(r=>r.receivedOn).filter(Boolean).sort()[0]||'';
 p.history.unshift({kind:'task',tid:t.id,title:t.title,date,completedOn,groups:[...tskMemberGroups(t,p)],valid:rr.some(pass),excellent:rr.some(r=>pass(r)&&r.grade==='优秀'),amount:0});
}
function qrLogRewards(b,item){
 const p=player(item.pid);
 if(!p)return;
 p.history??=[];
 if(p.history.some(h=>h.bid===b.id))return;
 const sums=new Map();
 for(const entry of item.breakdown){
  if(!entry.amount)continue;
  const key=entry.tid||'';
  sums.set(key,(sums.get(key)||0)+entry.amount);
 }
 for(const [tid,amount] of sums){
  const t=tid?task(tid):null;
  const gs=t?tskMemberGroups(t,p):p.groups.filter(g=>b.tids.some(id=>task(id).groups.includes(g)));
  p.history.unshift({kind:'reward',date:b.paidOn,title:t?t.title:item.note,tid,bid:b.id,groups:[...gs],amount,valid:null,excellent:null});
 }
}
function qrCommitReview(){
 const t=task(qrTid);
 if(t.status!=='待标注'||!t.responses.length||qrGrades(t).pending)return;
 t.status='待结算';t.reviewedOn=TODAY;
 for(const pid of new Set(t.responses.map(r=>r.pid)))qrWriteHistory(t,pid,t.payout||TODAY);
 logAction('确认质量标注 · '+t.title);
 qrPayTab='待结算';closeAll();render();openSettlement(t.id);
}

function qrHistoric(){
 return db.players.flatMap(p=>(p.history||[]).filter(row=>row.kind==='reward'&&!row.demo&&rpFactScope({...row,p},scope)).map(r=>({...r,pid:p.id,p}))).sort((a,b)=>String(b.date).localeCompare(String(a.date)));
}
function qrHistContent(){
    const query=qrHistQuery.trim().toLowerCase(),rows=qrHistoric().filter(r=>(!qrHistDate||r.date===qrHistDate)&&(!query||[r.title,r.p.name,r.p.id,r.p.ori].some(x=>String(x||'').toLowerCase().includes(query))));
    return `<div class="between qr-head"><span>${fmt(rows.length)} 条 · ${fmt(new Set(rows.map(x=>x.pid)).size)} 位玩家</span><div class="row">已记录奖励 ${qrMoney(qrTotal(rows))}</div></div>
    ${rows.length?`<div class="table-wrap"><table><thead><tr><th>日期</th><th>玩家 / 正式服</th><th>原名单所属群</th><th>原奖励记录</th><th>奖励</th><th></th></tr></thead><tbody>${rows.slice(0,qrHistMax).map(r=>`<tr>
    <td>${e(r.date||'未记录')}</td><td>${qrName(r.pid)}</td><td>${e(groupNames(r.groups||stMembership.get(r.pid)||r.p.groups)||'—')}</td><td><div class="qr-title">${e(r.title||'未记录任务名')}</div></td><td>${r.amount==null?'—':qrMoney(r.amount)}</td><td>${btn('档案',`openPlayer('${r.pid}')`,'link')}</td></tr>`).join('')}</tbody></table></div>
    ${rows.length>qrHistMax?`<div class="qr-head">${btn('再看 50 条', 'qrHistMax+=50;qrRefreshHist(false)','small')}</div>`:''}`:empty('没有匹配的历史记录')}`;
}
function qrRefreshHist(reset=true){
    if(reset)qrHistMax=50;
    const refresh=()=>{document.getElementById('qr-hist').innerHTML=qrHistContent()};
    if(reset)refresh();else refreshTableInPlace('#qr-hist .table-wrap',refresh);
}
function qrHistView(hist){
    const dates=[...new Set(hist.map(x=>x.date).filter(Boolean))];
    if(!dates.includes(qrHistDate))qrHistDate='';
    return `<div class="between qr-head"><div class="row">${pill('历史快照','blue')}<span class="hint">按记录所属群筛选，登记日期不表示实际到账。</span></div>
    <div class="row"><input aria-label="搜索历史记录" placeholder="搜索玩家、账号或任务" value="${e(qrHistQuery)}" oninput="qrHistQuery=this.value;qrRefreshHist()">
    <select aria-label="发放日期" onchange="qrHistDate=this.value;qrRefreshHist()"><option value="">全部日期</option>${dates.map(d=>`<option ${qrHistDate===d?'selected':''}>${e(d)}</option>`).join('')}</select></div></div><div id="qr-hist">${qrHistContent()}</div>`;
}
function qrRewardsQueue(ts){
    if(!ts.length)return empty('暂无待结算任务，确认标注后会在这里汇总。');
    const n=qrSelection.length;
    return `<div class="between qr-head"><span class="muted small">${n?`已选 ${n} 项 · 预估 ${fmt(ts.filter(t=>qrSelection.includes(t.id)).reduce((s,t)=>s+total(t),0))} 钻`:'勾选多项任务，可按玩家合并发放。'}</span>
        ${n?btn('合并预览 · '+n,'qrStart(qrSelection)','primary','gift'):btn('全选任务','qrSelectAll()','small')}</div>
        <div class="table-wrap"><table><thead><tr><th><input type="checkbox" aria-label="全选任务" ${n===ts.length?'checked':''} onchange="qrSelectAll(this.checked)"></th><th>任务 / 群组</th><th>计划发放</th><th>提交</th><th>优秀反馈</th><th>预估奖励</th><th></th></tr></thead><tbody>
        ${ts.map(t=>`<tr><td><input type="checkbox" aria-label="选择 ${e(t.title)}" ${qrSelection.includes(t.id)?'checked':''} onchange="qrToggle('${t.id}',this.checked)"></td><td>${qrTitle(t)}</td><td>${e(t.payout||'待定')}</td><td>${submitted(t)} 人</td><td>${qrGrades(t).good} 条</td><td>${qrMoney(total(t))}</td>
        <td><div class="row">${btn('查看标注',`openReview('${t.id}')`,'link')}${btn('预览结算',`openSettlement('${t.id}')`,'small primary')}</div></td></tr>`).join('')}</tbody></table></div>`;
}
function qrSelectAll(check=true){
    qrSelection=check?scopedTasks().filter(t=>!t.archive&&t.status==='待结算').map(t=>t.id):[];
    refreshTableInPlace('#main .table-wrap',render);
}
function qrToggle(tid,val){
    qrSelection=qrSelection.filter(x=>x!==tid);if(val)qrSelection.push(tid);
    refreshTableInPlace('#main .table-wrap',render);
}
function qrBatchTag(b){return pill(b.status,b.status==='已发放'?'green':b.status==='待发放'?'amber':'neutral')}
function qrBatchList(bs){
    return !bs.length?empty('当前范围内没有发放批次'):`<div class="table-wrap"><table><thead><tr><th>批次 / 计划日期</th><th>关联任务</th><th>玩家</th><th>合计</th><th>状态</th><th></th></tr></thead><tbody>${bs.map(b=>`<tr class="clickable" onclick="if(!event.target.closest('button'))openBatch('${b.id}')"><td><b>${e(b.id)}</b><div class="hint">${e(b.date)}</div></td><td><div class="qr-title">${e(b.tids.map(id=>task(id)?.title).join('、'))}</div></td><td>${b.items.length} 人</td><td>${qrMoney(qrTotal(b.items))}</td><td>${qrBatchTag(b)}</td><td>${btn(b.status==='待发放'?'核对批次':'查看明细',`openBatch('${b.id}')`,'small')}</td></tr>`).join('')}</tbody></table></div>`;
}
function rewardsPage(){
    const ts=scopedTasks().filter(t=>!t.archive&&t.status==='待结算'),hist=qrHistoric();
    qrSelection=qrSelection.filter(id=>ts.some(t=>t.id===id));
    const batches=db.batches.filter(b=>b.tids.some(id=>task(id)?.groups.some(gid=>scopeOK(gid))));
    const pending=batches.filter(b=>b.status==='待发放'),past=batches.filter(b=>b.status!=='待发放');
    const tabs=[['待结算',ts.length],['待发放',pending.length],['批次记录',past.length],['历史明细',hist.length]];
    return `<div class="stack">${heading('奖励整理','汇总标注结果，按在群名单核对账号，保存批次后确认发放。',btn('发奖工作台',"opsLegacy('rewards')",'','gift')+btn('质量标注',"go('quality')",'','checkCircle'))}
    <section class="card">${qrTabs(tabs,qrPayTab,'qrPayTab')}
    ${qrPayTab==='历史明细'?qrHistView(hist):qrPayTab==='待结算'?qrRewardsQueue(ts):qrBatchList(qrPayTab==='待发放'?pending:past)}</section></div>`;
}
function openSettlement(tid){
    const t=task(tid);
    if(!t||t.archive)return toast('历史任务只读');
    const b=db.batches.find(x=>x.tids.includes(tid)&&x.status!=='已作废');
    if(b)return openBatch(b.id);
    if(t.status==='待标注')return openReview(tid);
    qrStart([tid]);
}
function qrStart(ids){
    const ts=ids.map(id=>task(id));
    if(!ids.length||ts.some(t=>!t||t.archive||t.status!=='待结算'||qrGrades(t).pending))return toast('仅可选择标注已确认的待结算任务');
    const dates=[...new Set(ts.map(t=>t.payout).filter(Boolean))];
    qrDraft={tids:[...new Set(ids)],date:dates.length>1?'':dates[0]||TODAY,extra:{},skip:[],only:false};
    qrPreview();
}
function qrAccountCounts(){
    const accounts=new Map();
    db.players.forEach(p=>{
        const key=qrAccount(p.ori)?.key;
        if(p.active&&key)accounts.set(key,(accounts.get(key)||0)+1)
    });
    return accounts
}
function qrCompute(){
    const d=qrDraft,ts=d.tids.map(id=>task(id)),map=new Map();
    const ensure=pid=>{
        if(!map.has(pid))map.set(pid,{pid,base:0,bonus:0,other:0,breakdown:[],skip:d.skip.includes(pid)});
        return map.get(pid);
    };
    const accounts=qrAccountCounts();
    ts.forEach(t=>{
        t.responses.forEach(r=>{
            const row=ensure(r.pid),a=amount(t,r),part=t.parts[r.part];
            if(a>0){row.base+=Number(part.base);row.bonus+=a-Number(part.base)}
            row.breakdown.push({tid:t.id,name:t.title+' · '+part.name,amount:a,reason:r.count<part.min?'数量不足':r.grade});
        });
    });
    Object.entries(d.extra).forEach(([pid,x])=>{
        const row=ensure(pid);row.other=x.amount;row.note=x.reason;
        row.breakdown.push({name:'其他奖励',amount:x.amount,reason:x.reason});
    });
    const rows=Array.from(map.values()).map(row=>{
        const p=player(row.pid),n=row.base+row.bonus+row.other;
        const fail=!p?'未找到玩家':!eligibleFor(p,ts,row)?'已离群':!p.ori?'账号缺失':!qrAccount(p.ori)?'账号格式有误':accounts.get(qrAccount(p.ori).key)>1?'账号重复':'';
        const reason=fail||(!n?'无应发奖励':row.skip?'人工排除':'');
        const title=[...new Set(row.breakdown.filter(z=>z.amount&&z.tid).map(z=>task(z.tid).title))].join('、')+(row.note?(' · '+row.note):'');
        return {...row,title:title.replace(/^ · /,''),amount:reason?0:n,expected:n,reason,fail,ori:p?.ori||''};
    });
    return {ts,rows,items:rows.filter(x=>x.amount>0),excluded:rows.filter(x=>x.reason)};
}
function qrLine(r){
    return `<tr data-row><td>${qrName(r.pid,false)}</td><td>${fmt(r.base)}</td><td>${fmt(r.bonus)}</td><td>${fmt(r.other)}</td><td>${r.reason?pill(r.reason,r.fail?'red':'neutral'):qrMoney(r.amount)}</td>
    <td>${btn('明细',`qrBreakdown('${r.pid}')`,'link')}${!r.fail&&r.expected?btn(r.skip?'恢复':'排除',`qrSkip('${r.pid}')`,'link'):''}</td></tr>`;
}
function qrPreview(){
    const d=qrDraft,{ts,items,excluded,rows}=qrCompute();
    const dates=[...new Set(ts.map(t=>t.payout).filter(Boolean))];
    const show=d.only?excluded:rows;
    drawer('奖励结算预览',`<div class="stack">
    <div class="between"><h2>${ts.length===1?e(ts[0].title):'合并 '+ts.length+' 项任务'}</h2>${pill('预览 · 未锁定','blue')}</div>
    ${ts.length>1?`<div class="qr-rule">${ts.map(t=>`<div class="between small"><b>${e(t.title)}</b><span class="muted">${e(t.payout||'待定')} · ${fmt(total(t))} 钻</span></div>`).join('')}</div>`:''}
    ${qrCross(ts)}
    ${qrStats([['应发玩家',items.length+' 人'],['未纳入',excluded.length+' 人'],['其他奖励',fmt(items.reduce((s,x)=>s+x.other,0))+' 钻'],['应发合计',fmt(qrTotal(items))+' 钻']])}
    <div class="between"><div class="row"><b>计划发放</b><input type="date" aria-label="计划发放" value="${e(d.date)}" onchange="qrDraft.date=this.value"></div>${btn('其他奖励','qrAddOther()','small','plus')}</div>
    ${dates.length>1?'<p class="hint">所选任务发放日期不同，请设置本批次统一发放日期。</p>':''}
    <div class="hint">已按平台名单核对。仅纳入在群、账号不重复且正式服 ID 为 uid(zoneid) 的玩家，保存后锁定本批次。</div>
    <div class="between"><div class="seg"><button class="${d.only?'':'active'}" onclick="qrDraft.only=false;qrPreview()">全部 ${rows.length}</button><button class="${d.only?'active':''}" onclick="qrDraft.only=true;qrPreview()">未纳入 ${excluded.length}</button></div>
    <input class="qr-find" placeholder="搜索玩家或账号" aria-label="搜索玩家或账号" oninput="qrFind(this,'qr-items')"></div>
    ${show.length?`<div class="table-wrap"><table class="qr-compact"><thead><tr><th>玩家 / 正式服</th><th>普通</th><th>优秀追加</th><th>其他</th><th>应发</th><th></th></tr></thead><tbody id="qr-items">${show.map(qrLine).join('')}</tbody></table></div>`:empty('没有相关记录')}
    </div>`,btn('取消','closeDrawer()')+btn(items.length?'保存批次':'确认无奖励结项','qrReviewBatch()','primary','check'),850);
}
function qrSkip(pid){
    const y=document.getElementById('drawerBody').scrollTop;
    const d=qrDraft;
    if(d.skip.includes(pid))d.skip=d.skip.filter(id=>id!==pid);
    else d.skip.push(pid);
    qrPreview();document.getElementById('drawerBody').scrollTop=y;
}
function qrBreakdown(pid){
    const r=qrCompute().rows.find(x=>x.pid===pid);
    modal('奖励构成',`<div class="stack">${qrName(pid,false)}${r.breakdown.map(x=>`<div class="between"><div class="grow">${e(x.name)}<div class="hint">${e(x.reason)}</div></div>${qrMoney(x.amount)}</div>`).join('')}<div class="divider"></div><div class="between"><b>${e(r.reason||'应发合计')}</b>${qrMoney(r.amount)}</div></div>`,btn('关闭','closeModal()')+(r.other?btn('修改其他奖励',`qrAddOther('${pid}')`,'primary'):''));
}
function qrAddOther(pid=''){
    const {ts}=qrCompute();
    const pool=db.players.filter(p=>p.active&&ts.some(t=>t.groups.some(id=>p.groups.includes(id))));
    if(!pool.length)return toast('相关群组没有在群玩家');
    const x=qrDraft.extra[pid];
    modal('其他奖励',`<div class="form-grid"><label class="field wide">在群玩家<select id="qr-other-p" onchange="qrAddOther(this.value)"><option value="">选择玩家</option>${pool.map(p=>`<option value="${p.id}" ${pid===p.id?'selected':''}>${e(p.name)} · ${e(p.ori||'账号缺失')}</option>`).join('')}</select></label>
    <label class="field wide">追加钻石<input id="qr-other-value" type="number" min="1" step="1" value="${x?x.amount:''}" placeholder="输入正整数"></label>
    <label class="field wide">原因<input id="qr-other-reason" maxlength="100" placeholder="如协助招募、活动补发" value="${e(x?.reason||'')}"></label></div>`,
    (x?btn('移除追加',`delete qrDraft.extra['${pid}'];closeModal();qrPreview()`,'danger'):'')+btn('取消','closeModal()')+btn('保存','qrSaveOther()','primary'));
}
function qrSaveOther(){
    const pid=document.getElementById('qr-other-p').value,n=Number(document.getElementById('qr-other-value').value),reason=document.getElementById('qr-other-reason').value.trim();
    if(!pid||!Number.isSafeInteger(n)||n<1||!reason)return toast('请选择玩家并填写正整数钻石和原因');
    qrDraft.extra[pid]={amount:n,reason};closeModal();qrPreview();
}

function qrReviewBatch(){
    if(!rpValidDate(qrDraft.date))return toast('请选择本批次发放日期');
    const {ts,items,excluded}=qrCompute();
    if(!Number.isSafeInteger(qrTotal(items))||excluded.some(x=>!Number.isSafeInteger(x.expected)))return toast('奖励总额过大，请检查追加金额');
    if(ts.some(t=>t.status!=='待结算'))return toast('任务状态变化，请重新选择任务');
    if(!items.length&&excluded.some(x=>x.expected>0))return toast('所有应发玩家都被排除，请核对名单或恢复玩家');
    modal(items.length?'保存待发放批次':'确认无奖励结项',`<div class="stack">
    ${qrStats([['任务',ts.length],['应发玩家',items.length],['应发合计',fmt(qrTotal(items))+' 钻']])}
    ${excluded.length?`<p>${excluded.length} 位玩家未纳入，涉及 ${fmt(excluded.reduce((s,r)=>s+r.expected,0))} 钻。</p>`:''}
    <div class="notice">${items.length?`计划于 ${e(qrDraft.date)} 发放。保存后锁定任务和名单，待发放时可作废重整。请在游戏侧使用发奖 TXT 完成发放。`:'本次没有应发奖励。任务将直接完成，不创建发放批次。'}</div>
    </div>`,btn('返回核对','closeModal()')+btn(items.length?'确认保存':'完成任务','qrCreateBatch()','primary'));
}
function qrCreateBatch(){
    if(!qrDraft)return;
    const {ts,items,excluded}=qrCompute();
    if(ts.some(t=>t.status!=='待结算'))return toast('任务已处理');
    if(!items.length&&excluded.some(r=>r.expected))return;
    ts.forEach(t=>t.status=items.length?'待发放':'已完成');
    qrSelection=qrSelection.filter(id=>!qrDraft.tids.includes(id));
    if(!items.length){
        logAction('无奖励结项 · '+ts.map(t=>t.title).join('、'));
        qrDraft=null;closeAll();render();return toast('任务已完成，本次无应发奖励');
    }
    let i=db.batches.length+1,bid;
    do{bid='B'+String(i++).padStart(4,'0')}while(db.batches.some(x=>x.id===bid));
    db.batches.unshift({id:bid,tids:[...qrDraft.tids],items,excluded,date:qrDraft.date,status:'待发放'});
    logAction('保存批次 '+bid+' · '+items.length+' 人 · '+fmt(qrTotal(items))+' 钻');
    qrDraft=null;qrPayTab='待发放';closeAll();render();openBatch(bid);
}
function qrBatchConflicts(b){
    const ts=b.tids.map(id=>task(id)).filter(Boolean),accounts=qrAccountCounts();
    return b.items.filter(x=>{
        const p=player(x.pid);
        return !p?.active||!qrAccount(p.ori)||p.ori!==x.ori||!eligibleFor(p,ts,x)||
            accounts.get(qrAccount(p.ori).key)>1;
    });
}
function openBatch(bid){
    const b=db.batches.find(x=>x.id===bid);
    if(!b)return toast('批次不存在');
    const ts=b.tids.map(id=>task(id)).filter(Boolean),pending=b.status==='待发放',conflicts=pending?qrBatchConflicts(b):[];
    const records=[...b.items,...(b.excluded||[])];
    const actions=pending?btn('作废批次',`qrConfirmBatch('${bid}',false)`,'danger')+(conflicts.length?'':btn('确认已发放',`qrConfirmBatch('${bid}',true)`,'primary','checkCircle')):btn('关闭','closeDrawer()');
    drawer('发放批次 · '+bid,`<div class="stack">
    <div class="between"><h2>${e(ts.map(t=>t.title).join('、')||'奖励批次')}</h2>${qrBatchTag(b)}</div>
    ${qrCross(ts)}
    ${qrStats([['计划发放',b.date],['纳入玩家',b.items.length+' 人'],['批次总额',fmt(qrTotal(b.items))+' 钻']])}
    ${conflicts.length?`<div class="qr-warning">${conflicts.length} 位玩家的账号或群籍已变化，需作废后重新核对。</div>`:''}
    <div class="notice">${pending?'已锁定任务和名单。实际发放后再确认，平台不会向游戏发送钻石。':b.status==='已作废'?'批次已作废，关联任务已解除锁定。':(b.paidOn?e(b.paidOn)+' · ':'')+'已确认发放，历史批次只读。'}</div>
    <div class="between"><b>批次明细${b.excluded?.length?` · 未纳入 ${b.excluded.length} 人`:''}</b><input class="qr-find" aria-label="搜索批次明细" placeholder="搜索玩家或任务" oninput="qrFind(this,'qr-batchrows')"></div>
    <div class="table-wrap"><table class="qr-compact"><thead><tr><th>玩家</th><th>锁定账号</th><th>奖励来源</th><th>批次金额</th></tr></thead><tbody id="qr-batchrows">
    ${records.map(r=>`<tr data-row><td>${e(player(r.pid)?.name||r.pid)}${conflicts.includes(r)?pill('需重核','red'):''}</td><td>${e(r.ori||'—')}</td><td><div class="qr-source">${e(r.title||'—')}</div>${r.breakdown?`<div class="hint">普通 ${r.base} · 追加 ${r.bonus} · 其他 ${r.other}</div>`:''}</td><td>${r.reason?pill(r.reason):qrMoney(r.amount)}</td></tr>`).join('')}
    </tbody></table></div></div>`,(b.status==='已作废'||conflicts.length?'':btn('TXT 预览',`txtView('${bid}')`,'','file'))+actions,820);
}
function qrConfirmBatch(bid,pay){
    const b=db.batches.find(x=>x.id===bid);
    if(!b||b.status!=='待发放')return;
    if(pay&&qrBatchConflicts(b).length)return openBatch(bid);
    modal(pay?'确认已发放':'作废待发放批次',`<div class="stack">
    <div class="between"><b>${e(bid)} · ${b.items.length} 人</b>${qrMoney(qrTotal(b.items))}</div>
    <p>${pay?'确认后，任务将标记为已完成，奖励写入玩家档案。该批次不可再作废。':'作废后，关联任务将回到待结算。此前的排除和其他奖励需重新核对。'}</p>
    <div class="notice">${pay?'请确认已在游戏侧按本批 TXT 实际发放。此操作不可撤回。':'作废后请勿使用曾经下载的 TXT，需重新结算。'}</div></div>`,
    btn('取消','closeModal()')+btn(pay?'确认发放记录':'确认作废',`qrChangeBatch('${bid}',${pay})`,pay?'primary':'danger'));
}
function qrChangeBatch(bid,pay){
    const b=db.batches.find(x=>x.id===bid);
    if(!b||b.status!=='待发放'||(pay&&qrBatchConflicts(b).length))return;
    b.status=pay?'已发放':'已作废';
    b.tids.forEach(id=>{const t=task(id);if(t)t.status=pay?'已完成':'待结算'});
    if(pay){
        b.paidOn=TODAY;
        for(const tid of b.tids){
            const t=task(tid);
            for(const pid of new Set(t.responses.map(r=>r.pid)))qrWriteHistory(t,pid,TODAY);
        }
        b.items.forEach(x=>qrLogRewards(b,x));
    }
    logAction(b.status+' · '+bid+' · '+fmt(qrTotal(b.items))+' 钻');
    qrPayTab=pay?'批次记录':'待结算';
    closeAll();render();toast(pay?'已登记发放，玩家档案已更新':'已作废，关联任务回到待结算');
}
