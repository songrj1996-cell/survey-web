const crewMetrics={
 chat:['近两月发言数','条',5],count:['名单任务数','次',2],valid:['有效任务记录','条',2],rate:['反馈有效率','%',60],good:['优秀反馈率','%',20],none:['无关联任务记录','',0],info:['资料未更新','',0]
};
const crewFreq={week:'每周',two:'每两周',month:'每月'};
const crewRules=db.crewRules??={};
for(const {id} of groups){
 const plan=crewRules[id]??={enabled:false,saved:null,next:null,runs:[]};
 const draft=plan.saved?JSON.parse(JSON.stringify(plan.saved)):crewDefaults(id);
 draft.start=plan.next&&plan.next>=TODAY?plan.next:TODAY;
 // Form values and the local test clock are transient. Only explicitly enabled plans are scheduled.
 Object.defineProperties(plan,{
   draft:{value:draft,writable:true,configurable:true,enumerable:false},
   clock:{value:TODAY,writable:true,configurable:true,enumerable:false}
 });
}
function crewDueNow(day){
 const now=new Date(Date.now()+8*3600000);
 return day===TODAY&&iso(now)===TODAY&&now.getUTCHours()>=9
}
let crewFilter='hit',crewSearch='',crewLimit=40;
function crewDefaults(gid){
 const full=gid==='hero'||gid==='g1';
 return {criteria:full?[{k:'chat',op:'lt',n:5},{k:'count',op:'lt',n:2}]:[{k:'valid',op:'lt',n:2}],join:'all',period:1,grace:14,exclude:[],freq:'month',start:TODAY}
}
const crewClone=x=>JSON.parse(JSON.stringify(x));
const crewDraft=()=>crewRules[crewGid].draft;
function crewLocked(pid,gid){return db.batches.some(b=>b.status==='待发放'&&b.tids.some(id=>task(id)?.groups.includes(gid))&&b.items.some(x=>x.pid===pid))}
function crewFilterReset(){crewFilter='hit';crewSearch='';crewLimit=40}
function crewSince(p,gid){
 if(p.crewDates&&Object.hasOwn(p.crewDates,gid))return p.crewDates[gid];
 if(p.joined)return p.joined;
 const a=/^(\d{2,4})年(\d{1,2})月$/.exec(p.batch||'');
 return a&&[2,4].includes(a[1].length)&&+a[2]>=1&&+a[2]<=12?iso(new Date(Date.UTC(a[1].length===2?2000+Number(a[1]):+a[1],+a[2],0))):''
}
function crewUsesHistory(rule){return rule.criteria.some(x=>['valid','good','rate','none'].includes(x.k))}
function crewCondition(c){
 const [s,u]=crewMetrics[c.k];return u?`${s} ${{lt:'<',le:'≤',eq:'=',ge:'≥',gt:'>'}[c.op]} ${c.n}${u}`:s
}
function crewText(rule){return rule.criteria.map(crewCondition).join(rule.join==='all'?' 且 ':' 或 ')+(crewUsesHistory(rule)?` · 近 ${rule.period} 期`:'')}
function crewTest(v,c){return ({lt:v<c.n,le:v<=c.n,eq:v===c.n,ge:v>=c.n,gt:v>c.n})[c.op]}
function crewCheck(rule,day){
 if(!rule.criteria.length)return '至少保留一项清退条件';
 if(rule.criteria.some(c=>!Number.isSafeInteger(c.n)||c.n<0||c.n>(crewMetrics[c.k][1]==='%'?100:1000000)))return '请填写有效的整数门槛，百分比应在 0 至 100 之间';
 if(!Number.isSafeInteger(rule.grace)||rule.grace<0||rule.grace>3650)return '保护天数需为 0 至 3650 的整数';
 if(day&&(!rule.start||rule.start<day||rule.start>'2099-12-31'))return `首次执行日期应在 ${day} 至 2099 年内`;
 return ''
}
function crewEvaluate(gid,rule,day){
 const ps=members(gid),dates=histDates.slice(0,rule.period),start=dates.at(-1);
 const history=new Map(),covered=new Set();
 if(crewUsesHistory(rule)){
  for(const p of db.players){
   const rows=(p.history||[]).filter(h=>!h.demo&&h.kind==='task'&&dates.includes(h.date)&&
     (h.groups?.length?h.groups:p.groups).includes(gid));
   for(const h of rows)covered.add(h.date);
   history.set(p.id,rows);
  }
 }
 const allDates=covered.size===rule.period;
 const rows=ps.map(p=>{
  let since=crewSince(p,gid);
  let protection=rule.exclude.includes(p.id)?'在保留名单中':crewLocked(p.id,gid)?'奖励批次待发放':rule.grace>0&&since&&dayDelta(since,rule.grace)>day?`入群保护至 ${dayDelta(since,rule.grace)}`:'';
  const hist=allDates?(history.get(p.id)||[]).filter(h=>!p.crewNew?.[gid]||since&&h.date>=since):[];
  const known=hist.filter(h=>h.valid!=null),good=hist.filter(h=>h.excellent!=null),pass=known.filter(h=>h.valid);
  const vals={chat:getChat(p,gid),count:crewCount(p,gid),valid:known.length===hist.length&&hist.length?pass.length:null,rate:known.length&&known.length===hist.length?100*pass.length/known.length:null,good:good.length&&good.length===hist.length?100*good.filter(h=>h.excellent).length/good.length:null,info:p.updated==null?null:!p.updated,none:since&&since<=start&&allDates?!hist.length:null};
  const cols=rule.criteria.map(c=>{
   const val=vals[c.k],label=crewMetrics[c.k][0],unit=crewMetrics[c.k][1],unknown=val==null;
   const hit=!unknown&&(unit?crewTest(val,c):val);
   const display=unknown?'缺记录':unit?rpFmt(val)+unit:val?'是':'否';
   return {label,hit,unknown,display,why:`${label} ${display}`};
  });
  const missing=cols.filter(c=>c.unknown).map(c=>c.label);if(rule.grace>0&&!since)missing.push('入群日期');
  const hit=rule.join==='all'?cols.every(c=>c.hit):cols.some(c=>c.hit);
  let state='keep',reason='未命中清退条件';
  if(protection){state='safe';reason=protection}
  else if(missing.length){state='unknown';reason='待核对 · '+missing.join('、')}
  else if(hit){state='hit';reason=cols.filter(c=>c.hit).map(c=>c.why).join('、')+'（'+crewText(rule)+'）'}
  return {p,pid:p.id,cols,state,reason,since}
 });
 const by={};for(let k of ['hit','safe','unknown','keep'])by[k]=rows.filter(r=>r.state===k);
 return {...by,rows}
}
function crewNext(freq,day,anchor){
 if(freq!=='month')return dayDelta(day,freq==='week'?7:14);
 const x=new Date(day+'T00:00Z'),year=x.getUTCFullYear(),month=x.getUTCMonth();
 return iso(new Date(Date.UTC(year,month+1,Math.min(+anchor.slice(8),new Date(Date.UTC(year,month+2,0)).getUTCDate()))))
}
function crewRun(gid,rule,mode,day){
 const result=crewEvaluate(gid,rule,day),plan=crewRules[gid];
 const title=crewText(rule),batch=crewRemove(gid,result.hit,title,mode,day);
 plan.runs.unshift({date:day,title,mode,rule:crewClone(rule),count:result.hit.length,bid:batch?.id||'',safe:result.safe.length,missing:result.unknown.length});
 if(!batch)logAction(`${group(gid).name} · ${day} · 无符合条件的成员`);
 return batch
}
function crewConfirm(mode){
 const plan=crewRules[crewGid],rule=crewClone(plan.draft),auto=mode==='自动',msg=crewCheck(rule,auto?plan.clock:'');
 if(msg)return toast(msg);
 const gid=crewGid,day=auto?rule.start:plan.clock,res=crewEvaluate(gid,rule,day);
 if(!auto&&!res.hit.length)return toast('没有符合条件的成员，请检查规则或缺失数据');
 const now=crewDueNow(day);
 modal(auto?'启用自动清退':'确认本次清退',`<div class="stack"><div class="between">${groupTag(gid)}${pill(auto?'自动计划':'单次执行','purple')}</div><h3>${e(crewText(rule))}</h3>
 <div class="crew-verify"><div>本次预计处理<b>${res.hit.length} 人</b></div><div>保护跳过<b>${res.safe.length} 人</b></div><div>资料待核对<b>${res.unknown.length} 人</b></div></div>
 ${auto?`<p>${crewFreq[rule.freq]}执行，${now?'今日已过 09:00，保存后立即执行首轮。':'首轮为 '+day+' 09:00（北京时间）。'}到期时重新筛选符合条件的成员并自动更新平台状态，无需逐人审批。${plan.enabled?'新规则将替换本群当前计划。':''}</p>`:'<p>只执行这一次，不改变已启用的周期计划。</p>'}
 <div class="notice">仅退出 ${group(gid).name}，不删除玩家档案。将生成 ${crewChannel(gid)} 操作名单，需在外部群组单独处理。</div></div>`,btn('返回核对','closeModal()')+btn(auto?(now?'启用并执行首轮':'确认启用'):`确认清退 ${res.hit.length} 人`,`crewApply('${gid}','${mode}',${now})`,auto?'primary':'danger'),540)
}
function crewApply(gid,mode,confirmedNow=false){
 const plan=crewRules[gid],rule=crewClone(plan.draft),isAuto=mode==='自动';
 if(crewCheck(rule,isAuto?plan.clock:''))return;
 if(isAuto&&confirmedNow!==crewDueNow(rule.start)){
  closeModal();return crewConfirm(mode)
 }
 closeModal();
 if(isAuto){
  plan.saved=rule;plan.next=rule.start;plan.enabled=true;
  logAction(`启用 ${group(gid).name} · ${crewFreq[rule.freq]}自动清退 · ${crewText(rule)}`);
  if(confirmedNow&&crewDueNow(plan.next))return crewTick(gid);
  crewGo('plans');return toast('已启用自动清退，按北京时间执行')
 }
 let b=crewRun(gid,rule,mode,plan.clock);crewFilterReset();
 if(b)crewAfter(b);else{render();toast('未发现可处理的成员')}
}
function crewTick(gid){
 const a=crewRules[gid];if(!a.enabled||!a.saved||!a.next||(!window.opsSandbox&&!crewDueNow(a.next)))return;
 const date=a.next;a.clock=date;
 const b=crewRun(gid,a.saved,'自动',date);
 a.next=crewNext(a.saved.freq,date,a.saved.start);
 a.draft.start=a.next;
 crewFilterReset();
 if(b)crewAfter(b);else{render();toast('本轮已完成，无符合条件的成员')}
}
function crewPause(gid){
 const a=crewRules[gid];if(!a.enabled)return;
 a.enabled=false;logAction('暂停 '+group(gid).name+' 自动清退');render();toast('已暂停，原有处理名单保留')
}
function crewToRule(gid,useSaved=false){
 crewGid=gid;const a=crewRules[gid];
 if(useSaved&&a.saved){a.draft=crewClone(a.saved);a.draft.start=a.next&&a.next>=a.clock?a.next:a.clock}
 crewFilterReset();crewGo('rules')
}
function crewPlanPage(){
 const gs=groups.filter(g=>scopeOK(g.id)),rr=gs.flatMap(g=>crewRules[g.id].runs.map(x=>({...x,g}))).sort((a,b)=>b.date.localeCompare(a.date));
 return `<div class="stack"><div class="notice">每群可设一条自动计划。到期后平台在北京时间 09:00 按已保存规则筛选成员并更新名单，暂停后保留执行记录。${window.opsSandbox?'隔离测试中可提前模拟下一轮，模拟结果会写入测试名单。':''}</div>
 <div class="card table-wrap"><table><thead><tr><th>目标群</th><th>生效条件</th><th>状态</th><th>下次执行</th><th>操作</th></tr></thead><tbody>${gs.map(g=>{
 const a=crewRules[g.id];
 return `<tr><td>${groupTag(g.id)}</td><td class="crew-wrap">${a.saved?e(crewText(a.saved))+'<p class="hint">'+crewFreq[a.saved.freq]+' · 保护 '+a.saved.grace+' 天 · 保留 '+a.saved.exclude.length+' 人</p>':'尚未设置'}</td><td>${a.enabled?pill('已启用','green'):pill(a.saved?'已暂停':'未启用')}</td><td>${a.enabled?a.next+'<p class="hint">09:00</p>':'—'}</td>
 <td>${btn(a.enabled?'编辑':a.saved?'重新设置':'设置规则',`crewToRule('${g.id}',true)`,'link')}${a.enabled?'　'+btn('暂停',`crewPause('${g.id}')`,'link')+(window.opsSandbox?'　'+btn('模拟到期',`crewTick('${g.id}')`,'primary small','clock'):''):''}</td></tr>`
 }).join('')}</tbody></table></div><div class="card"><div class="blockHead between"><h2>执行记录</h2><span class="hint">含未命中的轮次</span></div>${rr.length?`<div class="table-wrap"><table><thead><tr><th>执行日期</th><th>群组</th><th>方式</th><th>清退</th><th>保护</th><th>待核对</th><th>批次</th></tr></thead><tbody>${rr.map(x=>`<tr><td>${x.date}</td><td>${groupTag(x.g.id)}</td><td>${x.mode}</td><td>${x.count} 人</td><td>${x.safe} 人</td><td>${x.missing} 人</td><td>${x.bid?btn(x.bid,`chOpen('${x.bid}')`,'link'):'无变更'}</td></tr>`).join('')}</tbody></table></div>`:empty('未执行过清退计划')}</div></div>`
}
