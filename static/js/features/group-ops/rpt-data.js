/* 数据来自群组运营档案。只在渲染时创建索引，不改写任务和玩家记录。 */
let rpFacts=[],rpFixed=[],rpDates=[];
const rpByDate=new Map();
function rpValidDate(value){
 if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(value))return false;
 const d=new Date(value+'T00:00Z');
 return Number.isFinite(+d)&&iso(d)===value;
}
function rpRecord(row){
 return row&&!row.demo&&['task','reward'].includes(row.kind)&&rpValidDate(row.date)&&row.date<=TODAY;
}
function rpFactGroups(h,p=h.p){
 return Array.isArray(h.groups)&&h.groups.length?h.groups:(p?.groups||[]);
}
function rpFactScope(h,gid=scope,p=h.p){
 return gid==='all'||rpFactGroups(h,p).some(g=>scopeIncludes(gid,g));
}
function refreshOpsReports(){
 const period=stPeriods[stPeriod]?.[0];
 stMembership.clear();
 rpByDate.clear();
 rpFixed=db.players;
 rpFacts=[];
 for(const p of rpFixed){
  const groupsForPlayer=new Set(p.groups);
  for(const row of p.history||[]){
   if(!rpRecord(row))continue;
   const fact={...row,p};
   for(const gid of rpFactGroups(fact))groupsForPlayer.add(gid);
   rpFacts.push(fact);
   if(!rpByDate.has(row.date))rpByDate.set(row.date,[]);
   rpByDate.get(row.date).push(fact);
  }
  stMembership.set(p.id,[...groupsForPlayer]);
 }
 // 成员更替仍使用全平台期次。复盘和参与总表只列出所选群组有记录的期次。
 histDates=[...rpByDate.keys()].sort().reverse();
 rpDates=histDates.filter(d=>rpByDate.get(d).some(h=>rpFactScope(h)));
 const months=new Set(rpDates.map(d=>d.slice(0,7)));
 stPeriods=[['全时段',rpDates.at(-1)||TODAY,TODAY]];
 for(const month of months){
  const first=month+'-01',end=new Date(first+'T00:00Z');
  end.setUTCMonth(end.getUTCMonth()+1,0);
  stPeriods.push([month,first,iso(end)>TODAY?TODAY:iso(end)]);
 }
 stPeriod=Math.max(0,stPeriods.findIndex(([name])=>name===period));
 rpRefreshWeeks();
}
