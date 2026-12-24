const rpGroups=()=>groups.filter(g=>scopeOK(g.id));
let rpTab='overview',rpDate=TODAY,rpAxis=0,rpPopulation='month';
function rpScope(p,gid){return gid==='all'||p.groups.some(g=>scopeIncludes(gid,g))}
function rpRows(date=rpDate,gid=scope){return (rpByDate.get(date)||[]).filter(h=>rpFactScope(h,gid))}
function rpMonthRows(gid=scope){return rpFacts.filter(h=>h.date.slice(0,7)===rpDate.slice(0,7)&&h.date<=rpDate&&rpFactScope(h,gid))}
function rpMembers(gid=scope){return rpFixed.filter(p=>p.active&&rpScope(p,gid))}
function rpTaskKey(h){
 // 有编号时严格按编号归属，旧记录缺少编号时才使用名称。
 if(h.tid)return 'id:'+h.tid;
 if(h.kind==='reward'&&h.bid)return null;
 return 'name:'+String(h.title||'').trim().replace(/-优秀$/,'');
}
function rpTaskList(date=rpDate,gid=scope){
 const rows=rpRows(date,gid),byTask=new Map();
 for(const h of rows){
  if(h.kind!=='task')continue;
  const key=rpTaskKey(h);
  if(!byTask.has(key))byTask.set(key,{name:h.title||'未命名任务',feedback:[],rewards:[],gids:new Set()});
  const task=byTask.get(key);
  task.feedback.push(h);
  for(const g of rpFactGroups(h))if(scopeIncludes(gid,g))task.gids.add(g);
 }
 for(const h of rows){
  if(h.kind!=='reward')continue;
  const task=byTask.get(rpTaskKey(h));
  if(task&&rpFactGroups(h).some(g=>task.gids.has(g)))task.rewards.push(h);
 }
 return [...byTask.values()].map(({name,feedback,rewards})=>{
  const rows=[...feedback,...rewards],s=stSummary(rows);
  return {name,feedback,rewards,rows,people:s.people,valid:s.valid.length,invalid:s.known.length-s.valid.length,excellent:s.excellent??0,known:s.known.length,exKnown:s.exc.length,amount:s.amount,recipients:new Set(s.paid.map(r=>r.p.id)).size};
 });
}
const rpFmt=(n,d=1)=>n==null?'—':n.toLocaleString('zh-CN',{maximumFractionDigits:d}),rpPct=(n,d)=>d?rpFmt(100*n/d)+'%':'—';
function rpCompare(date,gid){
 const rows=rpRows(date,gid),s=stSummary(rows),count=rpTaskList(date,gid).length;
 return {...s,rows,qty:count,avg:count?s.count/count:null,xAvg:count&&s.exc.length?s.excellent/count:null,xRate:s.exc.length?s.excellent/s.exc.length:null}
}
function rpSummaryHTML(){
 const renderRow=(gid,total=false)=>{
  const s=rpCompare(rpDate,gid);
  const label=total?(gid==='all'?'全部群组':'所选群组合计'):groupTag(gid);
  return `<tr class="${total?'rp-total':''}"><td>${label}</td><td>${stFmt(s.qty||null)}</td><td>${stFmt(s.people)}</td><td>${stFmt(s.count)}</td><td>${rpFmt(s.avg)}</td><td>${rpPct(s.valid.length,s.known.length)}</td><td>${rpPct(s.excellent,s.exc.length)}</td><td>${rpFmt(s.xAvg)}</td><td>${stFmt(s.amount)}</td></tr>`
 };
 const selected=rpGroups();
 return `<div class="table-wrap"><table class="rp-summary"><thead><tr><th>群组</th><th>任务数</th><th>回复人数</th><th>回复量</th><th>回复 / 任务</th><th>有效率</th><th>优秀率</th><th>优秀 / 任务</th><th>登记钻石</th></tr></thead><tbody>${selected.map(g=>renderRow(g.id)).join('')}${selected.length>1?renderRow(scope,true):''}</tbody></table></div>`
}

function rpHelp(){
 drawer('数据来源与口径',`<div class="stack intro"><div class="notice">复盘读取平台中的任务、奖励、玩家与运营记录。点击关键指标查看明细，缺少数据时显示 —。</div>
 ${[
 ['周报日期与发奖期','周报按所选截止日和之前六天统计周活跃。任务按登记发奖日归期，确认发放后使用实际登记日期。截止日未发奖时沿用最近有记录的一期，不使用将来的记录。'],
 ['任务与回复','统计有回复的任务。同一任务跨群按任务编号汇总，缺少编号的历史任务才使用名称。回复量取任务记录数，回复人数按玩家编号去重。一个玩家可以属于多个群，跨群人数不能直接相加。'],
 ['有效、无效、优秀','有效率和无效率使用已标明有效性的反馈作分母。优秀率以明确评定过是否优秀的回复为分母，优秀反馈同时可以是有效反馈。'],
 ['登记钻石','以登记金额求和。任务钻石按发奖日、任务编号与群组归属关联，单任务人均以有效回复人数为分母。额外奖励和无法匹配的奖励计入总额，登记金额不代表实际到账。'],
 ['周活跃与月内分层','周活跃指当周有有效任务的去重玩家，按完成日和人工核对结果统计。发言数按周单独登记。月内分层从归档月一号累计到归档日，限当前仍在群的成员。'],
 ['榜单与画像','短线从归档月第一天开始，长线从包含归档月的六个自然月的首日开始。画像使用当前成员自愿填写的档案字段，月内活跃人群仅含有有效任务的在群成员。'],
 ['运营记录','每个群按周报日期保存独立记录。周报预览默认隐藏玩家属性备注和私信事件。']
 ].map(([h,s])=>`<h3>${h}</h3><p>${s}</p>`).join('')}</div>`,btn('知道了','closeDrawer()','primary'),610)
}
const rpTabs={overview:'复盘概览',task:'任务与钻石',people:'成员表现',rank:'奖励榜',profile:'玩家画像',notes:'运营记录',old:'历史统计'};
function rpTo(k){rpTab=k;render();window.scrollTo(0,0)}
function statsPage(){
 stDetails=[];
 const body=({overview:rpOverview,task:rtPage,people:rpPeoplePage,rank:rpRankPage,profile:rpProfile,notes:rnPage,old:rpLegacy})[rpTab]();
 const controls=btn('统计口径','rpHelp()','','help')+(rpTab==='old'?'':`<select id="rp-week" aria-label="周报日期" onchange="rpChange(this.value)">${rpWeeks.map(d=>`<option value="${d}" ${d===rpWeek?'selected':''}>${d} 周报</option>`).join('')}<option value="choose">自选截止日期…</option></select>`+btn('预览周报','rnPreview()','primary','file'));
 return heading('运营复盘',`${scopeLabel()}　·　${rpTab==='old'?'历史明细汇总':'玩家群组运营周报'}`,controls)+
 `<div class="tabs rp-tabs">${Object.entries(rpTabs).map(([k,t])=>`<button class="${rpTab===k?'active':''}" onclick="rpTo('${k}')">${t}</button>`).join('')}</div>${rpTab==='old'?'':rpWeekBanner()}${body}`
}
