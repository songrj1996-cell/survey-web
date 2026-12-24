const stMembership=new Map();
let stPeriods=[];
let stPeriod=0,stMetric='people',stDetails=[];
function stCollect(gid=scope){
 const [,start,end]=stPeriods[stPeriod];
 return rpFacts.filter(h=>h.date>=start&&h.date<=end&&rpFactScope(h,gid));
}
function stSummary(rows){
 const tasks=rows.filter(h=>h.kind==='task'),rewards=rows.filter(h=>h.kind==='reward'),known=tasks.filter(h=>[true,false,1,0].includes(h.valid)),valid=known.filter(h=>h.valid),exc=tasks.filter(h=>[true,false,1,0].includes(h.excellent)),paid=rewards.filter(h=>Number.isFinite(h.amount));
 return {tasks,rewards,known,valid,exc,people:tasks.length?new Set(tasks.map(h=>h.p.id)).size:null,count:tasks.length||null,rate:pct(valid.length,known.length),excellent:exc.length?exc.filter(h=>h.excellent).length:null,amount:paid.length?paid.reduce((n,h)=>n+h.amount,0):null,paid};
}
const stFmt=n=>n==null?'—':fmt(n);
function stDetail(rows,title){
 const idx=stDetails.push({rows,title})-1;
 return rows.length?`onclick="stOpen(${idx})"`:'disabled';
}
function stOpen(idx,num=1){
 const {rows,title}=stDetails[idx],last=Math.ceil(rows.length/20);
 const items=[...rows].sort((a,b)=>b.date.localeCompare(a.date)).slice((num-1)*20,num*20);
 drawer(title,`<div class="stack"><div class="between"><span class="muted">${fmt(rows.length)} 条匹配记录 · 按登记发奖日排序</span>${pill('历史记录','blue')}</div>
 <div class="table-wrap"><table><thead><tr><th>日期</th><th>玩家</th><th>项目</th><th>记录</th></tr></thead><tbody>${items.map(h=>`<tr class="clickable" onclick="openPlayer('${e(h.p.id)}','${h.kind==='task'?'tasks':'rewards'}')"><td>${e(h.date)}</td><td>${e(h.p.name)}</td><td class="st-title">${e(h.title||'未命名')}</td><td>${h.kind==='reward'?stFmt(h.amount)+' 钻':h.excellent?pill('优秀','purple'):h.valid==null?pill('未记录'):h.valid?pill('有效','green'):pill('无效','red')}</td></tr>`).join('')}</tbody></table></div></div>`,
 (num>1?btn('上一页',`stOpen(${idx},${num-1})`):'')+`<span>${num} / ${last}</span>`+(num<last?btn('下一页',`stOpen(${idx},${num+1})`):''),760);
}
function stTrend(rows){
 const [,start,end]=stPeriods[stPeriod],bucket=[],step=Math.max(1,Math.ceil((Date.parse(end)-Date.parse(start)+86400000)/(9*86400000)));
 for(let day=Date.parse(start);day<=Date.parse(end);day+=step*86400000){
  const a=new Date(day).toISOString().slice(0,10),b=new Date(Math.min(day+(step-1)*86400000,Date.parse(end))).toISOString().slice(0,10);
  const data=stSummary(rows.filter(h=>h.date>=a&&h.date<=b));
  bucket.push({label:dateMD(a)+' – '+dateMD(b),date:dateMD(a),n:data[stMetric],items:stMetric==='amount'?data.rewards:data.tasks});
 }
 const max=Math.max(1,...bucket.map(b=>b.n??0));
 return `<section class="card pad st-trend"><div class="between"><h2>分期趋势</h2><div class="seg">${[['people','参与人数'],['count','任务记录'],['amount','奖励钻石']].map(([k,l])=>`<button class="${stMetric===k?'active':''}" onclick="stMetric='${k}';render()">${l}</button>`).join('')}</div></div>
 <div class="st-chart">${bucket.map(b=>`<button title="${e(b.label)}" ${stDetail(b.items,b.label+' · 历史明细')}><span style="height:${b.n==null?0:Math.max(1,b.n*100/max)}%"><b>${stFmt(b.n)}</b></span><small>${e(b.date)}</small></button>`).join('')}</div>
 <div class="hint">按发奖日每 ${step} 天汇总，横轴为起始日，末段截至 ${dateMD(end)}。</div></section>`;
}
function rpLegacy(){
 stDetails=[];
 const rows=stCollect(),s=stSummary(rows),[,start,end]=stPeriods[stPeriod];
 const cards=[['参与玩家',stFmt(s.people),'按玩家编号去重',s.tasks],['任务记录',stFmt(s.count),s.known.length?'已标注有效性 '+fmt(s.known.length)+' 条':'暂无有效性标注',s.tasks],['有效率',s.rate,s.known.length?'有效 '+fmt(s.valid.length)+' / 已标注 '+fmt(s.known.length):'暂无有效性标注',s.known],['登记奖励（钻）',stFmt(s.amount),s.paid.length?'有金额 '+fmt(s.paid.length)+' / '+fmt(s.rewards.length)+' 条':'暂无可用奖励金额',s.rewards]];
 const ranking=new Map();
 s.tasks.forEach(h=>{const key=rpTaskKey(h);if(!ranking.has(key))ranking.set(key,[]);ranking.get(key).push(h)});
 const top=[...ranking].map(([,r])=>({t:r[0].title||'未命名',r,n:stSummary(r).people})).sort((a,b)=>b.n-a.n).slice(0,5);
 return `<div class="between rp-old-head"><h2>历史统计 · 按发奖日</h2><div class="seg" style="max-width:min(100%,600px)">${stPeriods.map(([name],i)=>`<button class="${stPeriod===i?'active':''}" onclick="stPeriod=${i};render()">${name}</button>`).join('')}</div></div><div class="stack">
 <div class="st-cards">${cards.map(([k,v,d,r])=>`<button class="card" ${stDetail(r,k+' · 明细')}><span class="between">${k}${icon('right',14)}</span><strong>${v}</strong><span class="hint">${d}</span></button>`).join('')}</div>
 <div class="st-pair">${stTrend(rows)}<section class="card pad"><div class="between"><h2>参与人数前五</h2><span class="hint">按任务汇总</span></div><div class="st-rank">${top.length?top.map(({t,r,n},i)=>`<button ${stDetail(r,t)}><span>${i+1}</span><div><div title="${e(t)}">${e(t)}</div>${progress(n,top[0].n,'var(--green)')}</div><b>${fmt(n)}</b></button>`).join(''):empty('所选时段暂无关联任务')}</div></section></div>
 <section class="card"><div class="between pad"><h2>群组表现</h2><span class="hint">按记录所属群统计，跨群人数不可直接相加</span></div>
 <div class="table-wrap"><table><thead><tr><th>群组</th><th>参与玩家</th><th>任务记录</th><th>有效 / 已标注</th><th>有效率</th><th>优秀记录</th><th>登记奖励（钻）</th><th></th></tr></thead><tbody>
 ${groups.filter(g=>scopeOK(g.id)).map(g=>{const r=stCollect(g.id),a=stSummary(r);return `<tr class="${r.length?'clickable':''}" ${stDetail(r,g.name+' · 明细')}><td>${groupTag(g.id)}</td><td>${stFmt(a.people)}</td><td>${stFmt(a.count)}</td><td>${a.known.length?fmt(a.valid.length)+' / '+fmt(a.known.length):'—'}</td><td>${a.rate}</td><td>${stFmt(a.excellent)}</td><td>${stFmt(a.amount)}</td><td>${r.length?icon('right'):''}</td></tr>`}).join('')}</tbody></table></div></section>
 <p class="hint">仅含可关联至玩家的历史任务与奖励记录。缺少记录或标注时显示 —，有效率仅计算已标注记录。登记奖励按有金额的记录求和，发奖日期不能证明奖励已到账。</p></div>`;
}
