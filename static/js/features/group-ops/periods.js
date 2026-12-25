let histDates=[];
function mxTabs(hist=false){return `<div class="tabs"><button onclick="matrix()" class="${hist?'':'active'}">任务进度</button><button onclick="periodMatrix()" class="${hist?'active':''}">历史参与</button></div>`}
function periodMatrix(){
 drawer('参与总表',`<div class="stack">${mxTabs(true)}<div class="between"><input type="search" placeholder="搜索玩家、账号或任务名" id="periodQ" oninput="periodRender()"><select aria-label="历史参与筛选" onchange="periodRender()" id="periodFilter"><option>全部记录</option><option>各期均有任务</option><option>有优秀反馈</option><option>有效性未标注</option><option>仅有奖励记录</option></select></div><div id="periodRows"></div></div>`,btn('返回','closeDrawer()'),1070);
 periodRender()
}
function periodRender(limit=40){
 const q=byId('periodQ').value.trim().toLowerCase(),filter=byId('periodFilter').value;
 const data=db.players.filter(p=>stMembership.get(p.id)?.some(scopeOK)).map(p=>{
 const hs=(p.history||[]).filter(h=>rpRecord(h)&&rpFactScope(h,scope,p)&&`${p.name} ${p.id} ${p.ori} ${p.channel} ${h.title}`.toLowerCase().includes(q)).map(h=>({...h,p}));
 if(!hs.length)return null;
 const s=stSummary(hs),byDate=new Map();
 for(const h of hs){
  if(!byDate.has(h.date))byDate.set(h.date,[]);
  byDate.get(h.date).push(h);
 }
 const buckets=rpDates.map(d=>byDate.get(d)||[]);
 if(filter==='各期均有任务'&&!buckets.every(b=>b.some(h=>h.kind==='task'))||filter==='有优秀反馈'&&!s.excellent||filter==='有效性未标注'&&s.known.length===s.tasks.length||filter==='仅有奖励记录'&&s.tasks.length)return null;
 return {p,s,buckets,hs}
 }).filter(Boolean);
 const all=stSummary(data.flatMap(r=>r.hs));
 stDetails=[];
 byId('periodRows').innerHTML=`<div class="stack"><div class="between"><b>${fmt(data.length)} 位玩家 · ${fmt(all.tasks.length)} 条任务记录 · ${fmt(all.rewards.length)} 条奖励记录</b>${pill('按历史发奖日','blue')}</div>
 <p class="hint">按记录所属群统计。点击任一期查看任务与奖励明细，空白期仅表示没有关联记录，无法据此判断缺交。奖励数为登记值。</p>
 ${!data.length?empty('没有符合条件的记录'):`<div class="card table-wrap mx"><table><thead><tr><th>玩家 / 历史群组</th>${rpDates.map(d=>`<th>${e(d)}<p class="hint">任务 · 奖励</p></th>`).join('')}<th>有效 / 已标注</th><th>优秀反馈</th><th>登记钻石</th></tr></thead><tbody>${data.slice(0,limit).map(({p,s,buckets,hs})=>`<tr><td><button onclick="openPlayer('${p.id}','tasks')" style="text-align:left"><b>${e(p.name)}</b><div class="hint">${e(groupNames([...new Set(hs.flatMap(h=>rpFactGroups(h,p)))]))}</div></button></td>${buckets.map((b,i)=>{
  if(!b.length)return '<td class="muted">—</td>';const a=stSummary(b);return `<td><button class="btn link" ${stDetail(b,p.name+' · '+dateMD(rpDates[i]))}>${a.tasks.length?a.tasks.length+' 条':'—'} · ${a.amount!=null?fmt(a.amount)+' 钻':'—'}</button></td>`
 }).join('')}<td>${s.known.length?s.valid.length+' / '+s.known.length:'—'}</td><td>${stFmt(s.excellent)}</td><td>${stFmt(s.amount)}</td></tr>`).join('')}</tbody></table></div>${data.length>limit?btn('加载更多',`periodRender(${limit+40})`,'small'):''}`}</div>`
}
