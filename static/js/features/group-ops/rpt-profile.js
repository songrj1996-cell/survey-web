const rpAxes=['性别','年龄','当前赛季最高段位','生涯最高段位','自述地区','近 30 天常玩分路','近 30 天常用职业'];
const rpPalette=['#8061db','#4586d7','#28a689','#ec9b45','#c1679b','#6a7bba','#8fa84b','#66969f','#b88a69','#6590bf','#856f9e','#909aab'];

function rpProfilesFor(g,all=false){
 const users=all?rpMembers(g.id):rppAggregate(g.id).filter(x=>x.done).map(x=>x.p);
 const axes=['gender','ageBand','rank','peakRank','region','lane','role'].map(key=>{
  const counts=Object.create(null);
  for(const p of users){
   const label=String(p[key]??'').trim()||'未记录';
   counts[label]=(counts[label]||0)+1;
  }
  return counts;
 });
 return {n:users.length,axes};
}
function rpProfileCards(){
 const gs=rpGroups(),obj=gs.map(g=>rpProfilesFor(g,rpPopulation==='all')),vals=Object.create(null);
 for(const p of obj) for(const [l,v] of Object.entries(p.axes[rpAxis]))vals[l]=(vals[l]||0)+v;
 const keys=Object.keys(vals).sort((a,b)=>Number(/未记录/.test(a))-Number(/未记录/.test(b))||(rpAxis===1?a.localeCompare(b):vals[b]-vals[a]));
 const colors=keys.map((s,i)=>/未记录/.test(s)?'#98a3b8':rpPalette[i%rpPalette.length]);
 return `<div class="rp-profiles ${gs.length===1?'rp-one':''}">${gs.map((g,i)=>{
  let item=obj[i],cnts=keys.map(k=>item.axes[rpAxis][k]||0);
  return `<section class="card pad"><div class="between"><b>${groupTag(g.id)}</b>${item.n?`<span class="hint">${item.n} 人</span>`:''}</div>
   ${!item.n?empty('该群无匹配样本'):`<div class="rp-profile-box"><div class="rp-donut" style="background:${rpRing(cnts,colors)}"><div><b>${item.n}</b><small>样本人数</small></div></div>
   <div class="grow">${keys.map((k,j)=>cnts[j]?`<div class="rp-value"><span><i class="dot" style="--gc:${colors[j]}"></i>${e(k)}</span><span class="muted">${cnts[j]}</span><strong>${rpPct(cnts[j],item.n)}</strong></div>`:'').join('')}</div></div>`}
   </section>`
 }).join('')}</div>`
}
function rpProfile(){
 const n=rpPopulation==='all'?rpMembers().length:rppAggregate().filter(x=>x.done).length;
 return `<div class="stack"><div class="between"><div><h2>玩家画像分布　<span class="muted">${n?fmt(n)+' 人':'无可用样本'}</span></h2><p class="hint">${rpPopulation==='month'?`${rppInterval()} 归档中至少有一条有效反馈，且当前在群`:'当前全部在群成员'}</p></div>
 <div class="seg">${[['month','月内活跃成员'],['all','全部在群成员']].map(([k,l])=>`<button onclick="rpPopulation='${k}';render()" class="${rpPopulation===k?'active':''}">${l}</button>`).join('')}</div></div>
 <div class="row rp-axes">${rpAxes.map((s,i)=>`<button class="btn small ${rpAxis===i?'primary':''}" onclick="rpAxis=${i};render()">${s}</button>`).join('')}</div>
 ${rpProfileCards()}<p class="hint">${rpAxis===4?'地区使用成员自述，未使用地理定位。':rpAxis<2?'本项由玩家自述，图中只保留分群汇总。':'按成员档案中的游戏资料汇总。'} 总人数按玩家编号去重，各群分别汇总，空白字段计入未记录。</p>
 <div class="card pad stack"><h2>画像结论与补人计划</h2>${rpGroups().map(g=>`<div class="between"><div>${groupTag(g.id)}<p class="hint">${e(rnNote(g.id).profile||'尚未填写本期结论')}</p></div>${btn('记录结论',`rnEdit('${g.id}','profile')`,'small','edit')}</div>`).join('')}</div></div>`
}
function rpPreviewBits(){
 const all=rpGroups(),s=rpCompare(rpDate,scope);
 const note=s.count?`本期 ${s.qty} 项任务收到 ${fmt(s.count)} 条反馈。${fmt(s.known.length)} 条已有有效性判断，${fmt(s.exc.length)} 条有明确优秀标记。`:'本期没有可关联的反馈记录。';
 const top3=rpTaskList().sort((a,b)=>b.people-a.people).slice(0,3);
 return `<div class="stack"><p class="hint">${note}</p>
 ${top3.length?`<h3>回复人数最多的任务</h3>${top3.map(t=>`<div class="between small"><b>${e(t.name)}</b><div class="row"><span>${t.people} 人</span><span>有效率 ${rpPct(t.valid,t.known)}</span><span>优秀率 ${rpPct(t.excellent,t.exKnown)}</span></div></div>`).join('')}`:''}
 <div class="divider"></div><h2>月内成员表现 · ${rppInterval()}</h2>
 <div class="table-wrap"><table><thead><tr><th>所属群组</th><th>月内活跃</th><th>活跃且优秀</th><th>活跃未优秀</th><th>质量待定</th><th>月内最高钻石</th><th>半年最高钻石</th></tr></thead><tbody>${all.map(g=>{
 const a=rppAggregate(g.id).filter(x=>x.done);return `<tr><td>${groupTag(g.id)}</td><td>${a.length||'—'}</td>${['best','normal','pending'].map(k=>`<td>${a.length?a.filter(x=>x.tier===k).length:'—'}</td>`).join('')}<td>${rpTopValue('short',g.id)}</td><td>${rpTopValue('long',g.id)}</td></tr>`
 }).join('')}</tbody></table></div><p class="hint">月内活跃限当前仍在群且当月有有效反馈的成员。优秀依据任务质量标注。</p>
 <h2>周活跃与发言 · ${rwPeriod()}</h2>${rwInfo()}</div>`
}
