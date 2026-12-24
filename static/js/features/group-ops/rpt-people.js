let rppView='active',rppSearch='',rppIndex=1,rppTerm='long',rppStamp='',rppCache=[];
const rppStart=()=>rpDate.slice(0,8)+'01';
const rppInterval=()=>dateMD(rppStart())+' – '+dateMD(rpDate);
const rppYes=x=>x===true||x===1;
const rppNo=x=>x===false||x===0;
const rppOrder=(a,b)=>String(a.p.id).localeCompare(String(b.p.id));
const rppColors={best:'green',normal:'blue',pending:'amber',other:'neutral'};
const rppNames={best:'活跃且优秀',normal:'活跃未优秀',pending:'质量待定',other:'未确认活跃'};
const rppOrdinal=i=>`<span class="rpp-ordinal ${i<3?'rpp-top':''}">${i+1}</span>`;
function rppAggregate(gid=scope){
 const members=new Map(rpMembers(gid).map(p=>[p.id,{p,tasks:[]}]));
 for(const h of rpMonthRows(gid)){
  if(h.kind==='task'&&!h.demo)members.get(h.p.id)?.tasks.push(h);
 }
 return [...members.values()].map(({p,tasks})=>{
  const pass=tasks.filter(h=>rppYes(h.valid)),done=pass.length,best=pass.filter(h=>rppYes(h.excellent)).length;
  const unmarked=pass.filter(h=>!rppYes(h.excellent)&&!rppNo(h.excellent)).length;
  const unknown=tasks.filter(h=>!rppYes(h.valid)&&!rppNo(h.valid)).length;
  const tier=!done?'other':best?'best':unmarked?'pending':'normal';
  return {p,tasks,done,best,unmarked,unknown,tier};
 }).sort((a,b)=>b.done-a.done||b.best-a.best||rppOrder(a,b));
}
function rppIn(x,key){return key==='active'?x.done>0:x.tier===key}
function rppPick(key){rppView=key;rppSearch='';rppIndex=1;render()}
function rppUpdate(j){
 rppIndex=j;byId('rpp-list').innerHTML=rppTable();
}
function rppTable(){
 const q=rppSearch.toLowerCase().trim(),rows=rppCache.filter(x=>rppIn(x,rppView)&&[x.p.name,x.p.id,...Object.values(x.p.crewAccounts||{}),x.p.channel,x.p.ori].join(' ').toLowerCase().includes(q));
 const last=Math.max(1,Math.ceil(rows.length/10));rppIndex=Math.min(last,Math.max(1,rppIndex));
 const slice=rows.slice((rppIndex-1)*10,rppIndex*10);
 if(!slice.length)return empty(q?'没有符合搜索条件的成员':'本期该分层暂无成员');
 return `<div class="table-wrap"><table class="rpp-tbl"><thead><tr><th>成员</th><th>在群群组</th><th>已完成</th><th>优秀</th><th>待标注</th><th>成员分层</th><th></th></tr></thead><tbody>
 ${slice.map(x=>{
  const {p,done,best,unmarked,unknown,tier}=x;
  const label=tier==='other'?!x.tasks.length?'无关联任务':unknown?'有效性待定':'暂无有效记录':rppNames[tier];
  return `<tr class="clickable" onclick="rppDetails('${e(p.id)}')"><td><div class="row">${avatar(p)}<button class="strong">${e(p.name)}</button></div></td><td>${p.groups.map(groupTag).join(' ')}</td><td>${done||(!x.tasks.length||unknown?'—':0)}</td><td>${best||(!done||unmarked?'—':0)}</td><td>${unknown||unmarked?[unknown?'有效性 '+unknown:'',unmarked?'优秀 '+unmarked:''].filter(Boolean).join(' · '):'—'}</td><td>${pill(label,rppColors[tier])}</td><td>${icon('right',15)}</td></tr>`
 }).join('')}</tbody></table></div>
 <div class="between rpp-page"><div class="hint">共 ${fmt(rows.length)} 人</div><div class="row"><button class="btn small" ${rppIndex===1?'disabled':''} onclick="rppUpdate(rppIndex-1)">${icon('left')}</button><span class="small">${rppIndex} / ${last}</span><button class="btn small" ${rppIndex===last?'disabled':''} onclick="rppUpdate(rppIndex+1)">${icon('right')}</button></div></div>`;
}
function rppDetails(id){
 const x=rppCache.find(x=>x.p.id===id);if(!x)return;
 const status=h=>!rppYes(h.valid)?rppNo(h.valid)?pill('无效','red'):pill('有效性待定','amber'):rppYes(h.excellent)?pill('优秀','green'):rppNo(h.excellent)?pill('有效','blue'):pill('有效 · 优秀待定','amber');
 drawer(x.p.name+' · 成员表现',`<div class="stack"><div class="between"><span class="muted">${rppInterval()} · 按登记发奖日</span>${pill(rppNames[x.tier],rppColors[x.tier])}</div>
 ${x.tasks.length?`<div class="card table-wrap"><table><thead><tr><th>日期</th><th>任务</th><th>标注结果</th></tr></thead><tbody>${[...x.tasks].sort((a,b)=>b.date.localeCompare(a.date)).map(h=>`<tr><td>${dateMD(h.date)}</td><td class="rpp-title">${e(h.title||'未命名任务')}</td><td>${status(h)}</td></tr>`).join('')}</tbody></table></div>`:empty('本期未关联任务记录，无法判断是否缺交')}</div>`,btn('关闭','closeDrawer()')+btn('查看玩家档案',`openPlayer('${id}','tasks')`,'primary','user'));
}
function rppTop(k,title,color){
 const top=rppCache.filter(x=>x[k]>0).sort((a,b)=>b[k]-a[k]||rppOrder(a,b)).slice(0,10);
 return `<section class="card pad"><div class="between"><h2>${title} TOP 10</h2><span class="hint">条</span></div><div class="rpp-toprows">${top.length?top.map((x,i)=>`<button class="rpp-toprow" onclick="rppDetails('${e(x.p.id)}')">${rppOrdinal(i)}<span class="rpp-name">${e(x.p.name)}</span>${progress(x[k],top[0][k],color)}<b>${x[k]}</b></button>`).join(''):empty('暂无已确认记录')}</div></section>`;
}
function rpPeoplePage(){
 const stamp=rpDate+'-'+scope;
 if(stamp!==rppStamp){rppSearch='';rppIndex=1;rppView='active';rppStamp=stamp}
 rppCache=rppAggregate();
 const tabs=[['active','活跃成员','至少 1 条有效记录'],['best','活跃且优秀','有效且优秀 ≥ 1 条'],['normal','活跃未优秀','有效任务均未评优'],['pending','质量待定','无已知优秀且标注不全'],['other','未确认活跃','暂无已确认有效记录']];
 return `<div class="stack"><section class="card rpp-box">
 <div class="between pad"><div><h2>当月成员表现</h2><p class="hint">${rppInterval()} · 当前在群 ${fmt(rppCache.length)} 人 · 按登记发奖日累计</p></div>
 <input type="search" placeholder="搜索玩家、编号或账号" value="${e(rppSearch)}" oninput="rppSearch=this.value;rppUpdate(1)" aria-label="搜索当前分层"></div>
 <div class="rpp-segments">${tabs.map(([k,label,hint])=>`<button aria-pressed="${rppView===k}" onclick="rppPick('${k}')"><span>${label}</span><strong>${fmt(rppCache.filter(x=>rppIn(x,k)).length)}</strong><small class="hint">${hint}</small></button>`).join('')}</div>
 <div id="rpp-list">${rppTable()}</div></section>
 <div class="rpp-split">${rppTop('done','完成任务','var(--accent)')}${rppTop('best','优秀反馈','var(--green)')}</div>
 <p class="hint">两榜统计当前群组全部在群成员。按有效记录、有效且优秀记录分别计数，同数按玩家编号排序。缺少关联记录不能认定为未完成。</p></div>`;
}


function rppRankGroup(g){
 const records=rpRankRows(rppTerm,g.id);
 const max=Math.max(1,...records.map(x=>x.amount));
 return `<section class="card rpp-rank" style="--rpp-g:${g.color}"><div class="between rpp-ghead"><h3>${e(g.name)}</h3><span class="hint">${records.length} 人 · 钻石</span></div>
 ${records.length?`<div class="rpp-ranks">${records.map(({pid,code,amount},i)=>
  `<button class="rpp-rankrow" onclick="openPlayer('${e(pid)}','rewards')" title="查看${e(code)}的奖励档案">${rppOrdinal(i)}<div class="rpp-name">${e(code)}${icon('right',12)}</div><strong>${fmt(amount)}</strong><div class="rpp-track"><i style="width:${100*amount/max}%"></i></div></button>`
 ).join('')}</div>`:empty('本期无可关联的奖励金额')}</section>`;
}
function rpRankPage(){
 const long=rppTerm==='long',selected=rpGroups();
 return `<div class="stack"><div class="between"><div><div class="row"><h2>分群钻石榜 TOP 15</h2>${pill('按登记记录汇总','green')}</div>
 <p class="hint">${rpRankStart(rppTerm)} – ${rpDate} · 各群独立排名</p></div>
 <div class="seg"><button class="${long?'active':''}" onclick="rppTerm='long';render()">长线 · 近 6 个月</button><button class="${long?'':'active'}" onclick="rppTerm='short';render()">短线 · 当月</button></div></div>
 <div class="rpp-grid ${selected.length===1?'rpp-single':''}">${selected.map(rppRankGroup).join('')}</div>
 <p class="hint">按所选期间的奖励归属群组分别统计，只展示总额大于 0 的玩家。金额相同按玩家编号排序。未登记金额无法计算，登记值不代表实际到账。</p>
 </div>`;
}
