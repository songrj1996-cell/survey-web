const groups=[
 {id:'g1',name:'UE Discord 1.0',short:'Discord 1.0',color:'#6659d5'},
 {id:'g2',name:'UE Discord 2.0',short:'Discord 2.0',color:'#337cc7'},
 {id:'wa',name:'UE WhatsApp',short:'WhatsApp',color:'#128466'},
 {id:'hero',name:'Hero ADV',short:'Hero ADV',color:'#bd691d'}];
const db=opsState;
let scope='all',page='home';
function normalizeScope(filter){
 const ids=groups.map(g=>g.id).filter(id=>String(filter||'').split(',').includes(id));
 return ids.length&&ids.length<groups.length?ids.join(','):'all';
}
function multiScope(filter=scope){return filter.includes(',')}
function scopeIncludes(filter,gid){
 return filter==='all'||filter===gid||(multiScope(filter)&&filter.split(',').includes(gid));
}
function scopeIds(filter=scope){return filter==='all'?groups.map(g=>g.id):filter.split(',')}
function scopeLabel(filter=scope){
 return filter==='all'?'全部群组':group(filter)?.name||groupNames(scopeIds(filter));
}
function e(v){return String(v??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[x])}
const byId=id=>document.getElementById(id),fmt=n=>Number(n||0).toLocaleString('en-US'),group=id=>groups.find(g=>g.id===id),groupNames=ids=>ids.map(x=>group(x)?.short).join('、'),scopeOK=id=>scopeIncludes(scope,id),scopedTasks=()=>db.tasks.filter(t=>!t.deleted&&(!t.groups.length||t.groups.some(scopeOK))),scopedPlayers=()=>db.players.filter(p=>p.groups.some(scopeOK)),player=id=>db.players.find(p=>p.id===id),task=id=>db.tasks.find(t=>t.id===id),members=(gid=scope)=>db.players.filter(p=>p.active&&(gid==='all'||p.groups.some(id=>scopeIncludes(gid,id)))),dateMD=d=>d?d.slice(5,10).replace('-','/'):'—',pct=(n,t)=>t?Math.round(n/t*100)+'%':'—',submitted=t=>new Set(t.responses.map(r=>r.pid)).size;
function due(t){let s=new Set([...t.responses.map(r=>r.pid),...(t.exempt||[])]);return t.audience.filter(x=>!s.has(x))}
function amount(t,r){let a=t.parts[r.part];return !a||!['优秀','有效'].includes(r.grade)||r.count<a.min?0:Number(a.base)+(r.grade==='优秀'?Number(a.bonus):0)}
function total(t){return t.responses.reduce((v,r)=>v+amount(t,r),0)}
// The schedule may end before feedback is reconciled. Keep the stored workflow stage intact.
function taskStage(t){
 const end=t.end||t.start;
 if(!t.archive&&['待发布','进行中'].includes(t.status)&&!['社群活动','运营事务'].includes(t.type)&&end&&end<TODAY)return '已截止';
 return t.status;
}
function phase(t){
 const stage=taskStage(t);
 return pill(stage,{'进行中':'blue','待标注':'amber','待结算':'purple','待发放':'amber','已完成':'green'}[stage]);
}
function chatActive(p,gid=p.groups[0]){let m=db.rules.find(g=>g.gid===gid)?.chatMin; let c=getChat(p,gid);return c==null||m==null?null:c>=m}
const paths={
 plus:'M12 5v14M5 12h14',search:'M20 20l-5-5M17 10A7 7 0 1 1 3 10a7 7 0 0 1 14 0',right:'m9 6 6 6-6 6',left:'m15 6-6 6 6 6',arrow:'M4 12h16m-6-6 6 6-6 6',check:'m4 12 5 5L20 6',close:'m6 6 12 12M18 6 6 18',clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 6v6l4 2',calendar:'M4 5h16q1 0 1 1v14q0 1-1 1H4q-1 0-1-1V6q0-1 1-1M7 3v4m10-4v4M3 10h18M7 14h1m4 0h1m4 0h.1M7 17h1m4 0h1',users:'M2 20v-2q0-5 7-5t7 5v2M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0m4-3q6 3 0 7m1 3q4 1 4 6',file:'M5 3h9l5 5v13H5zM13 3v6h6M8 13h8M8 17h5',gift:'M3 8h18v5H3zM5 13v8h14v-8M12 8v13M12 8C3 8 5 2 8 3q3 0 4 5 2-6 5-5c4 2 0 6-5 5',shield:'M12 2q4 3 9 4 0 12-9 16Q3 18 3 6q5-1 9-4zM12 8v5m0 3v.2',star:'m12 2 3 7 7 .6-5.5 5 1.6 7-6.1-3.9-6.1 3.9 1.6-7-5.5-5L9 9z',edit:'M4 16 17 3l4 4L8 20l-5 1zM14 6l4 4',settings:'M12 4H3m18 0h-4M6 12H3m18 0H11m2 8H3m18 0h-3M12 2h5v4h-5zM6 10h5v4H6zM13 18h5v4h-5z',filter:'M3 4h18l-7 8v7l-4 2v-9z',alert:'M12 3 2 21h20zM12 10v4m0 3v.4',send:'M22 2 2 10l9 3 3 9zM11 13 22 2',refresh:'M20 10a8 8 0 1 0-1 7M20 4v6h-6',user:'M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21q0-7 8-7t8 7',checkCircle:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0m-13 0 3 3 5-6',down:'m6 9 6 6 6-6',more:'M5 12h.1m6.8 0h.1m6.8 0h.1',arrowUp:'M12 20V4m-7 7 7-7 7 7',history:'M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v5l4 2',copy:'M9 9h12v12H9zM15 5V3H3v12h2',home:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',bars:'M3 3v18h18M8 16v-4m5 4V6m5 10V9',moon:'M21 14A9 9 0 0 1 10 3a9 9 0 1 0 11 11z',sun:'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0',panel:'M3 4h18v16H3zM9 4v16',help:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M9 9a3 3 0 1 1 5 2l-2 2v1m0 3v.1',chat:'M4 4h16q1 0 1 2v10q0 2-2 2H9l-6 4V5zM7 9h10M7 13h5',adduser:'M15 21q0-7-6-7t-6 7M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0M19 8v7m-3.5-3.5h7',tasks:'M9 5H4v16h16V5h-5M9 3h6v4H9zM8 14l3 3 5-6'};
function icon(name,size=16){return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.75" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]||paths.down}"/></svg>`}
function pill(text,tone='neutral'){return `<span class="pill ${tone}">${e(text)}</span>`}
function groupTag(id){let g=group(id);return g?`<span class="gtag"><i style="--gc:${g.color}"></i>${e(g.short)}</span>`:''}
function avatar(p){return `<span class="av" style="--gc:${group(p.groups[0])?.color||'#8365cf'}">${e(p.id.slice(-2))}</span>`}
function btn(text,js,kind='',iconName=''){return `<button type="button" class="btn ${kind}" onclick="${e(js)}">${iconName?icon(iconName):''}${e(text)}</button>`}
function ib(name,js,title){return `<button class="ic" title="${e(title)}" aria-label="${e(title)}" onclick="${e(js)}">${icon(name,18)}</button>`}
function empty(text){return `<div class="empty">${icon('file',24)}${e(text)}</div>`}
function progress(n,t,c='var(--accent)'){return `<div class="bar"><i style="width:${t?Math.min(100,100*n/t):0}%;background:${c}"></i></div>`}
