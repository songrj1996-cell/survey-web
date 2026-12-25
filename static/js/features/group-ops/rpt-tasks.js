// 按登记发奖期复盘，分开计算全部奖励和能关联到反馈任务的奖励。
let rtMode='tasks',rtMetric='people',rtKeyword='',rtRows=[],rtAsc=false,rtPageNum=1,rtContext='';
const rtLabels={people:'回复人数',valid:'有效率',invalid:'无效率',excellent:'优秀率',amount:'任务总钻石',mean:'人均钻石'};
const rtKeys=()=>rtMode==='tasks'?['people','valid','invalid','excellent']:['amount','mean'];
const rtSum=xs=>xs.reduce((a,b)=>a+b,0);
const rtRatio=(n,d)=>n==null||!d?null:n/d;
const rtValue=(n,digits=0)=>n==null||!Number.isFinite(n)?'—':n.toLocaleString('zh-CN',{maximumFractionDigits:digits});
const rtPct=n=>n==null?'—':rtValue(100*n,1)+'%';
function rtPeriod(date){
 const rows=rpRows(date),tasks=rpTaskList(date);
 const feedback=tasks.flatMap(t=>t.feedback),rewards=rows.filter(r=>r.kind==='reward'&&Number.isFinite(r.amount));
 const exKnown=rtSum(tasks.map(t=>t.exKnown)),excellent=rtSum(tasks.map(t=>t.excellent));
 return {date,tasks,feedback,rewards,exKnown,excellent,
   replies:rtRatio(feedback.length,tasks.length),quality:exKnown?rtRatio(excellent,tasks.length):null,
   total:rewards.length?rtSum(rewards.map(r=>r.amount)):null};
}
function rtSwitch(mode){
 if(mode===rtMode)return;
 rtMode=mode;rtKeyword='';rtMetric=rtKeys()[0];rtAsc=false;rtPageNum=1;render()
}
function rtPage(){
 if(rtContext!==scope+'|'+rpDate){rtContext=scope+'|'+rpDate;rtKeyword='';rtPageNum=1}
 const dates=rpDates.filter(d=>d<=rpDate).slice(0,3);
 const series=dates.reverse().map(rtPeriod),now=series.at(-1)||rtPeriod(rpDate);
 const cash=rtMode==='cash',tasks=now.tasks;
 rtRows=tasks.map(t=>{
   const people=new Set(t.feedback.filter(r=>r.valid).map(r=>r.p.id)).size;
   return {...t,v:{people:t.people,valid:rtRatio(t.valid,t.known),invalid:rtRatio(t.invalid,t.known),excellent:rtRatio(t.excellent,t.exKnown),
     amount:t.amount,mean:rtRatio(t.amount,people)},validPeople:people,
     detail:stDetail(cash?t.rows:t.feedback,t.name+' · '+dateMD(rpDate)+(cash?' 奖励与反馈':' 回复明细'))}
 });
 const matched=tasks.flatMap(t=>t.rewards).filter(r=>Number.isFinite(r.amount));
 const distinctPaid=new Set(now.rewards.map(r=>r.p.id)).size;
 const summaries=cash?[
   ['登记钻石总额',rtValue(now.total),'含未关联任务的奖励',now.rewards],
   ['关联任务钻石',rtValue(matched.length?rtSum(matched.map(r=>r.amount)):null),'有回复且能匹配的任务',matched],
   ['奖励人数',rtValue(now.rewards.length?distinctPaid:null),'按玩家编号去重',now.rewards],
   ['奖励笔数',rtValue(now.rewards.length||null),'有金额的登记记录',now.rewards]
 ]:[
   ['有回复任务',rtValue(tasks.length||null),'同一任务跨群合并',now.feedback],
   ['总回复条数',rtValue(now.feedback.length||null),'每条反馈计一次',now.feedback],
   ['有效回复',rtValue(tasks.some(t=>t.known)?rtSum(tasks.map(t=>t.valid)):null),'已判定有效性 '+rtValue(rtSum(tasks.map(t=>t.known)))+' 条',now.feedback.filter(r=>r.valid)],
   ['优秀回复',rtValue(now.exKnown?now.excellent:null),'已评定是否优秀 '+rtValue(now.exKnown)+' 条',now.feedback.filter(r=>r.excellent)]
 ];
 return `<div class="stack rt-panel">
   <div class="between"><div class="seg"><button class="${cash?'':'active'}" onclick="rtSwitch('tasks')">任务反馈</button><button class="${cash?'active':''}" onclick="rtSwitch('cash')">钻石发放</button></div><span class="hint">按登记发奖日归期 · ${e(dateMD(rpDate))} 期</span></div>
   <section class="card rt-summary">${summaries.map(([label,value,text,rows])=>`<button type="button" ${stDetail(rows,dateMD(rpDate)+' · '+label)}><span>${e(label)} ${rows.length?icon('right',13):''}</span><strong>${e(value)}</strong><small class="hint">${e(text)}</small></button>`).join('')}</section>
   <div class="rt-charts">${cash?rtLine(series,'total','各期登记钻石总额','钻石','var(--accent)')+rtBreakdown(now,matched):rtLine(series,'replies','每个任务平均回复','条 / 任务','var(--accent)')+rtLine(series,'quality','每个任务平均优秀回复','条 / 任务','var(--green)')}</div>
   <section class="card rt-table ${cash?'rt-money':''}">
    <div class="between pad"><h2>${cash?'任务钻石分布':'逐任务表现'}</h2><input type="search" aria-label="搜索任务名称" placeholder="搜索任务名称" value="${e(rtKeyword)}" oninput="rtKeyword=this.value;rtUpdate()"></div>
    <div id="rt-table-content">${rtTable()}</div>
    <p class="hint rt-note">${cash?'人均钻石 = 任务登记钻石 ÷ 该任务有效回复玩家数，按玩家编号去重。只展示有回复的任务，未匹配金额仍计入本期总额。':'有效率和无效率以已判定有效性的回复为分母。优秀率以已评定是否优秀的回复为分母，优秀回复也可计入有效回复。回复人数按任务内玩家编号去重。'} 无可用记录时显示 —。</p>
   </section>
 </div>`
}
function rtLine(series,k,title,unit,color){
 if(!series.length)return `<section class="card pad rt-trend"><h3>${title}</h3>${empty('暂无发奖期记录')}</section>`;
 const cash=k==='total',quality=k==='quality',max=Math.max(1,...series.map(s=>s[k]??0));
 const ticks=series.map((s,i)=>({...s,x:(i+.5)*100/series.length,y:s[k]==null?null:91-74*s[k]/max}));
 const path=ticks.map((t,i)=>t.y==null?'':`${ticks[i-1]?.y!=null?'L':'M'}${t.x} ${t.y}`).join(' ');
 return `<section class="card pad rt-trend" style="--rt-color:${color}"><div class="between"><h3>${title}</h3><span class="hint">${unit}</span></div>
 <div class="rt-plot"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><path d="${path}" stroke="var(--rt-color)" stroke-width="2.3" fill="none" vector-effect="non-scaling-stroke"/></svg>
 ${ticks.map(t=>{
    const rows=cash?t.rewards:quality?t.feedback.filter(r=>r.excellent):t.feedback;
    const n=quality?t.excellent:t.feedback.length;
    const hint=t.y==null?'暂无数据':cash?rtValue(t.rewards.length)+' 笔':rtValue(n)+' 条 / '+t.tasks.length+' 项';
    return `<button class="${t.date===rpDate?'rt-selected':''}" style="--rt-y:${t.y??48}%" ${stDetail(rows,dateMD(t.date)+' · '+title)} title="${e(t.date+' · '+hint)}"><b>${rtValue(t[k],cash?0:1)}</b>${t.y==null?'':'<i></i>'}<span>${e(dateMD(t.date))}</span><small>${e(hint)}</small></button>`
 }).join('')}</div>
 <p class="hint">${cash?'统计全部有金额的奖励记录，登记日期不代表实际到账。':quality?'优秀回复条数 ÷ 有回复任务数。无优秀标记的整期留空。':'总回复条数 ÷ 有回复任务数。同一玩家多条反馈分别计入。'}</p></section>`
}
function rtBreakdown(now,matched){
 const linked=new Set(matched);
 const rest=now.rewards.filter(r=>!linked.has(r));
 return `<section class="card pad rt-split"><div class="between"><h3>本期钻石构成</h3><span class="hint">${e(dateMD(rpDate))} · 钻石</span></div>
 ${now.total==null?empty('本期暂无奖励金额'):`<div class="rt-segments">${[['关联到反馈任务',matched,'var(--accent)'],['其他奖励或未匹配',rest,'var(--blue)']].map(([name,rows,color])=>{
 const val=rtSum(rows.map(r=>r.amount));
 return `<button ${stDetail(rows,dateMD(rpDate)+' · '+name)}><span><span>${name}</span><b>${rtValue(val)} <small>${rtPct(rtRatio(val,now.total))}</small></b></span>${progress(val,now.total,color)}<small>${rtValue(rows.length)} 笔奖励</small></button>`
 }).join('')}</div>`}<p class="hint">按同一期任务编号和群组关联，未匹配的奖励单独列示。</p></section>`
}


function rtUpdate(num=1){
 rtPageNum=num;
 const el=document.getElementById('rt-table-content');if(el)el.innerHTML=rtTable()
}
function rtOrder(key){rtAsc=rtMetric===key?!rtAsc:false;rtMetric=key;rtUpdate()}
function rtTable(){
 const k=rtMetric,keys=rtKeys(),cash=rtMode==='cash',isRate=['valid','invalid','excellent'].includes(k);
 const filtered=rtRows.filter(t=>t.name.toLowerCase().includes(rtKeyword.trim().toLowerCase())).sort((a,b)=>{
   const x=a.v[k],y=b.v[k];
   if(x==null||y==null)return Number(x==null)-Number(y==null);
   return (rtAsc?x-y:y-x)||b.people-a.people||a.name.localeCompare(b.name,'zh-CN')
 });
 const pageSize=10,last=Math.max(1,Math.ceil(filtered.length/pageSize));
 if(rtPageNum>last)rtPageNum=1;
 const off=(rtPageNum-1)*pageSize;
 const max=isRate?1:Math.max(1,...filtered.map(t=>t.v[k]??0));
 const colors={people:'var(--accent)',valid:'var(--green)',invalid:'var(--red)',excellent:'var(--blue)',amount:'var(--accent)',mean:'var(--blue)'};
 const bar=(t)=>`<div class="rt-bar"><div>${progress(t.v[k]??0,max,colors[k])}</div><b>${isRate?rtPct(t.v[k]):rtValue(t.v[k],k==='mean'?1:0)}</b></div>`;
 const value=(t,c)=>c===k?bar(t):['valid','invalid','excellent'].includes(c)?rtPct(t.v[c]):rtValue(t.v[c],c==='mean'?1:0);
 const valueCell=(t,c)=>{
   const denom=c==='excellent'?t.exKnown:['valid','invalid'].includes(c)?t.known:0;
   return `<td class="${c===k?'rt-focus':''}">${value(t,c)}${denom?`<small>${rtValue(t[c])} / ${rtValue(denom)}</small>`:''}</td>`
 };
 return `<div class="between rt-tools"><div class="seg">${keys.map(c=>`<button class="${k===c?'active':''}" onclick="rtOrder('${c}')">${rtLabels[c]}${c===k?rtAsc?' ↑':' ↓':''}</button>`).join('')}</div><small class="hint">本期 ${rtRows.length} 项${rtKeyword?' · 匹配 '+filtered.length+' 项':''}</small></div>
 ${filtered.length?`<div class="table-wrap"><table>
 <thead><tr><th>任务名称</th>${cash?'<th>有效回复人数</th><th>获奖人数</th>':'<th>回复条数</th>'}
 ${keys.map(c=>`<th><button class="rt-head" onclick="rtOrder('${c}')">${rtLabels[c]}${c===k?rtAsc?' ↑':' ↓':''}</button></th>`).join('')}<th></th></tr></thead>
 <tbody>${filtered.slice(off,off+pageSize).map(t=>`<tr class="clickable" ${t.detail}><td class="rt-title"><button class="rt-head">${e(t.name)}</button></td>${cash?`<td>${rtValue(t.known?t.validPeople:null)}</td><td>${rtValue(t.amount==null?null:t.recipients)}</td>`:`<td>${rtValue(t.feedback.length)}</td>`}
 ${keys.map(c=>valueCell(t,c)).join('')}<td>${icon('right',14)}</td></tr>`).join('')}</tbody></table></div>
 ${last>1?`<div class="row rt-pages">${rtPageNum>1?btn('上一页',`rtUpdate(${rtPageNum-1})`,'small','left'):''}<span class="hint">${rtPageNum} / ${last}</span>${rtPageNum<last?btn('下一页',`rtUpdate(${rtPageNum+1})`,'small','right'):''}</div>`:''}`:empty(rtRows.length?'没有匹配的任务':'本期暂无可关联的任务反馈')}`
}
