const rwLimit=()=>db.weekly?.[rpWeek]?.chatLimit||10;
function rwPeriod(){return dateMD(dayDelta(rpWeek,-6))+' – '+dateMD(rpWeek)}
function rwList(gid){
 const people=rpMembers(gid),manual=db.weekly?.[rpWeek]?.[gid]||[];
 const rows=new Map(),start=dayDelta(rpWeek,-6);
 // 完成日期与发奖日期分开。人工核对的成员覆盖平台自动统计，其余保留。
 for(const p of db.players){
  const ids=new Set();
  for(const h of p.history||[]){
   if(h.kind!=='task'||h.demo||!h.valid||!rpValidDate(h.completedOn))continue;
   if(h.completedOn<start||h.completedOn>rpWeek||!rpFactScope(h,gid,p))continue;
   ids.add(h.tid||h);
  }
  if(ids.size)rows.set(p.id,{pid:p.id,valid:ids.size,chat:null});
 }
 const autoCount=rows.size;
 for(const row of manual)rows.set(row.pid,row);
 const raw=[...rows.values()],active=raw.filter(x=>x.valid>0),talk=raw.filter(x=>x.chat!=null&&x.chat>=rwLimit());
 return {people,manual,autoCount,raw,active,talk};
}
function rwInfo(){
 const all=rpGroups().map(g=>({g,...rwList(g.id)}));
 return `<div class="table-wrap"><table class="rp-summary"><thead><tr><th>群组</th><th>周有效任务活跃</th><th>周高频发言</th><th>人工核对</th></tr></thead><tbody>${all.map(x=>`<tr><td>${groupTag(x.g.id)}</td><td>${x.raw.length?x.active.length+' 人':'待登记完成日期'}</td><td>${x.manual.length?x.talk.length+' 人':'待登记周发言'}</td><td>${x.manual.length?`${x.manual.length} 人`:'—'}</td></tr>`).join('')}</tbody></table></div>`;
}
function rwEdit(gid=rpGroups()[0].id){
 const list=rwList(gid);
 drawer('周活跃口径与试算',`<div class="stack">
 <div class="notice">${rwPeriod()} · 至少完成 1 个有效任务即为活跃。平台按完成日识别 ${list.autoCount} 名活跃成员。人工登记的成员以核对值为准，其余仍按完成日计算。</div>
 <div class="form-grid"><label class="field">统计群组<select id="rw-group" onchange="rwEdit(this.value)">${rpGroups().map(g=>`<option value="${g.id}" ${g.id===gid?'selected':''}>${g.name}</option>`).join('')}</select></label>
 <label class="field">高频发言最低条数<input type="number" min="1" step="1" id="rw-limit" value="${rwLimit()}" oninput="rwPreview()"></label></div>
 <div class="hint">高频门槛适用于本期全部群组，不改变群组的近两月考核规则。未登记周发言数的玩家不参与发言统计。</div>
 <label class="field">每行依次填写玩家编号、本周有效任务数和发言条数<textarea id="rw-input" rows="6" placeholder="只填已核对的数据，列间用空格或制表符分隔" oninput="rwPreview()">${e(list.manual.map(x=>`${x.pid} ${x.valid} ${x.chat}`).join('\n'))}</textarea></label>
 <div class="hint">${list.people.length?'例如 '+e(list.people[0].id)+' 2 12。':''}重复编号、其他群成员和缺失数值不能计入。试算只统计本次输入的成员。</div><div id="rw-preview"></div></div>`,btn('取消','closeDrawer()')+btn('保存试算','rwSave()','primary'),610);
 rwPreview();
}
function rwPreview(){
 const gid=byId('rw-group').value,limit=Number(byId('rw-limit').value),ok=[],errors=[];
 const ids=new Set(rpMembers(gid).map(p=>p.id));
 for(const row of db.weekly?.[rpWeek]?.[gid]||[])ids.add(row.pid);
 const text=byId('rw-input').value;
 if(!Number.isSafeInteger(limit)||limit<1||limit>9999999)errors.push('高频门槛需为 1 至 9999999 的整数');
 text.split(/\n/).forEach((l,i)=>{
  if(!l.trim())return;
  const [pid,n,c,...tail]=l.trim().split(/[\s,，]+/);
  if(!ids.delete(pid)||!/^\d{1,6}$/.test(n)||!/^\d{1,7}$/.test(c)||tail.length)errors.push(`第 ${i+1} 行无法匹配或数据不完整`);
  else ok.push({pid,valid:Number(n),chat:Number(c)});
 });
 byId('rw-preview').innerHTML=errors.length?`<p style="color:var(--red)">${e(errors.slice(0,3).join(' · '))}</p>`:ok.length?`<div class="notice">登记 ${ok.length} 人　活跃 ${ok.filter(x=>x.valid>0).length} 人　高频发言 ${ok.filter(x=>x.chat>=limit).length} 人</div>`:'<p class="hint">保存空白将清除本群本周的人工核对结果，恢复按完成日统计。</p>';
 return {gid,limit,ok,errors};
}
function rwSave(){
 const {gid,limit,ok,errors}=rwPreview();if(errors.length)return toast('请先修正试算数据');
 if(!group(gid)||!scopeOK(gid))return;
 db.weekly??={};
 const week=db.weekly[rpWeek]??={};
 week[gid]=ok;
 week.chatLimit=limit;
 logAction('更新 '+group(gid).name+' 周活跃试算 · '+rpWeek);
 closeDrawer();render();toast('已更新本周核对结果');
}
function rpDelta(a,b,k){
 if(a==null||b==null)return '<span class="hint">无上期可比数据</span>';
 let diff=k==='xRate'?(a-b)*100:a-b;
 if(Math.abs(diff)<.05)return '<span class="hint">较上期持平</span>';
 return `<span class="hint">较上期 <b style="color:${diff>0?'var(--green)':'var(--amber)'}">${diff>0?'+':''}${rpFmt(diff)}${k==='xRate'?' 个百分点':''}</b></span>`
}
function rpOverview(){
 const curr=rpCompare(rpDate,scope),pd=rpDates.find(d=>d<rpDate),prev=pd?rpCompare(pd,scope):{};
 const metrics=[['avg','任务平均回复','条',curr.tasks,'chat'],['xAvg','任务平均优秀回复','条',curr.tasks.filter(t=>t.excellent),'star'],['xRate','优秀回复占比','%',curr.exc,'checkCircle'],['amount','登记钻石总额','钻',curr.rewards,'gift']];
 const s=rppAggregate(),m=s.filter(x=>x.done>0),gs=rpGroups();
 return `<div class="stack rp-content">
 <div class="rp-kpis">${metrics.map(([k,l,u,rs,ic],i)=>`<button class="card" ${stDetail(rs,l+' · '+dateMD(rpDate))}><span class="between muted">${l}<i style="color:var(--${['accent','green','blue','amber'][i]})">${icon(ic,16)}</i></span><strong>${rpFmt(k==='xRate'&&curr[k]!=null?curr[k]*100:curr[k])}<small>${curr[k]!=null?u:''}</small></strong>${rpDelta(curr[k],prev[k],k)}</button>`).join('')}</div>
 <section class="card"><div class="blockHead between"><div class="row"><h2>群组表现</h2>${pill(dateMD(rpDate)+' 发奖期','purple')}</div>${btn('逐任务查看',`rpTo('task')`,'link','arrow')}</div>${rpSummaryHTML()}<div class="hint rp-foot">任务数只计本期有回复的项目，同一任务跨群合并。${curr.count?`共 ${fmt(curr.count)} 条回复，${fmt(curr.known.length)} 条已标有效性，${fmt(curr.exc.length)} 条有明确优秀标记。`:'本期没有已关联的回复。'}</div></section>
 <div class="rp-split"><div class="card pad"><div class="between"><h2>月内活跃成员</h2>${btn('查看名单',`rpTo('people')`,'link','right')}</div>
 <div class="hint">${rppInterval()}　·　在群成员中有有效任务记录的玩家</div>
 <div class="rp-layers"><div class="rp-donut" style="background:${rpRing(['best','normal','pending'].map(k=>m.filter(x=>x.tier===k).length),['var(--accent)','var(--blue)','var(--amber)'])}"><div><b>${m.length||'—'}</b><small>活跃人数</small></div></div>
 <div class="grow">${[['best','活跃且优秀','accent'],['normal','活跃未优秀','blue'],['pending','质量待定','amber']].map(([k,l,c])=>`<button class="between rp-mem" onclick="rpLayer('${k}')"><span><i class="dot" style="--gc:var(--${c})"></i>${l}</span><b>${m.length?m.filter(x=>x.tier===k).length:'—'} ${icon('right',13)}</b></button>`).join('')}</div></div></div>
 <div class="card pad"><div class="between"><h2>周活跃与发言</h2>${btn('核对周数据','rwEdit()','link','edit')}</div><p class="hint">${rwPeriod()}　·　至少 1 个有效任务，高频发言至少 ${rwLimit()} 条</p><div class="rp-week">${gs.map(g=>{
  let w=rwList(g.id);return `<button class="between" onclick="rwEdit('${g.id}')">${groupTag(g.id)}<span class="hint">${w.raw.length?`活跃 ${w.active.length} 人 · 高频 ${w.manual.length?w.talk.length+' 人':'待登记'}`:'缺周数据'} ${icon('right',13)}</span></button>`
 }).join('')}</div><p class="hint">活跃按完成日及人工核对数据统计。高频只统计已登记的周发言数。</p></div></div>
 <div class="card pad"><div class="between"><h2>本期运营记录</h2>${btn('分群整理',`rpTo('notes')`,'link','edit')}</div>${gs.map(g=>`<button class="rp-ops" onclick="rnSelected='${g.id}';rpTo('notes')">${groupTag(g.id)}<span class="ellip">${e(rnNote(g.id).focus||rnNote(g.id).topic||'未录入本期摘要')}</span>${icon('right',15)}</button>`).join('')}</div></div>`
}
function rpLayer(k){rpTo('people');rppPick(k)}
function rpRing(counts,colors){
 const n=counts.reduce((a,b)=>a+b,0);if(!n)return 'var(--line)';
 let offset=0;return `conic-gradient(${counts.map((num,i)=>{let a=offset;offset+=100*num/n;return `${colors[i]} ${a}% ${offset}%`}).join(',')})`
}
