/* 长线从归档月往前数五个完整自然月的首日算起，支持跨年。 */
function rpRankStart(term){
 const d=new Date(rpDate.slice(0,8)+'01T00:00Z');
 if(term==='long')d.setUTCMonth(d.getUTCMonth()-5);
 return iso(d);
}
function rpRankRows(term,gid){
 const from=rpRankStart(term),people=new Map();
 for(const h of rpFacts){
  if(h.kind!=='reward'||h.date<from||h.date>rpDate||!rpFactScope(h,gid)||!Number.isFinite(h.amount))continue;
  const pid=h.p.id;
  if(!people.has(pid))people.set(pid,{pid,code:h.p.name||pid,amount:0});
  people.get(pid).amount+=h.amount;
 }
 return [...people.values()].filter(r=>r.amount>0).sort((a,b)=>b.amount-a.amount||a.pid.localeCompare(b.pid)).slice(0,15);
}
function rpTopValue(term,gid){return stFmt(rpRankRows(term,gid)[0]?.amount)}
