const homeRows=6;
function homeMore(extra,action,unit='条'){
 return extra>0?`<button class="home-more" onclick="${action}">还有 ${extra} ${unit}${icon('down',13)}</button>`:'';
}
function homeTodoItems(){
 const items=[];
 function push(iconName,c,title,n,suffix,js){if(n)items.push({iconName,c,title,n,suffix,js})}
 const pending=scopedTasks().filter(itemPending),rc=plRecruits.filter(x=>scopeOK(x.gid)&&x.status==='待筛选'),cs=db.cases.filter(x=>scopeOK(x.gid)&&x.status==='待处理');
 push('clock','--amber','任务待发布',pending.length,'项',pending.length===1?calOpen(pending[0]):"showItems('全部时间','待发布')");
 push('adduser','--green','招募待筛选',rc.length,'人',`plRView='待筛选';go('recruitment')`);
 push('refresh','--accent','外部群组待跟进',crewOpenCount(),'项',`chHistoryMode='全部批次';chKind='';crewGo('list')`);
 push('shield','--red','违规待处理',cs.length,'起',`plCView='待处理';go('cases')`);
 return items;
}
function homeTodoRows(items){
 return items.map(k=>`<button class="todo" onclick="${e(k.js)}"><i style="color:var(${k.c})">${icon(k.iconName,17)}</i><span class="grow">${k.title}</span><b>${k.n}</b><small>${k.suffix}</small>${icon('right',15)}</button>`).join('');
}
function homeTodos(){
 const items=homeTodoItems();
 return `<div class="card todopane">
  <div class="between blockHead"><div class="row"><h2>待办事项</h2>${pill(items.length+' 类','neutral')}</div>
   ${homeMore(items.length-homeRows,'homeShowTodos()','类')}</div>
  <div class="todos" aria-label="待办事项">${homeTodoRows(items)||empty('当前群组暂无待办')}</div>
 </div>`;
}
function homeShowTodos(){
 drawer('全部待办事项',homeTodoRows(homeTodoItems()),'',480);
}
function homeWork(){
 return itemRows().filter(t=>t.timing==='今日在办').sort(itemOrder);
}
function groupGlyph(g){
 let s=g.id==='hero'?icon('star',21):g.id==='wa'?icon('chat',20):`<svg width="23" height="23" viewBox="0 0 24 24" fill="currentColor"><path d="M5.4 5q2-.9 4.2-1.2l.6 1.2q1.8-.3 3.6 0l.6-1.2q2 .1 4.2 1.2 3.4 5.5 3.4 12-2.3 2-5.1 2.7l-1.1-1.8 1.9-1.1-.5-.5a11 11 0 0 1-10.4 0l-.5.5 1.9 1.1-1.1 1.8Q4.3 19 2 17q0-6.5 3.4-12z"/><g fill="var(--surface)"><ellipse cx="8.5" cy="12" rx="1.7" ry="2.1"/><ellipse cx="15.5" cy="12" rx="1.7" ry="2.1"/></g></svg>`;
 return `<i class="gicon" style="--gc:${g.color}">${s}</i>`
}
function homePage(){
 const shown=groups.filter(g=>scopeOK(g.id)),ms=members(scope),list=homeWork(),single=shown.length===1;
 const top=single?`<div class="card memberStrip single">${groupGlyph(shown[0])}<div><div class="hint">${shown[0].name} · 在群</div><strong>${ms.length}</strong></div>${[['已更新信息',ms.some(p=>p.updated!=null)?ms.filter(p=>p.updated).length:'—'],['有发言记录',ms.some(p=>getChat(p,scope)!=null)?ms.filter(p=>getChat(p,scope)!=null).length:'—']].map(([k,n])=>`<div><div class="hint">${k}</div><strong>${n}</strong></div>`).join('')}${btn('管理成员',`selectPlayers('${scope}')`,'','users')}</div>`:
 `<div class="card memberStrip" style="--shown-groups:${shown.length}"><button class="totalP" onclick="selectPlayers('${scope}')"><span>${icon('users',16)} 在群玩家</span><strong>${fmt(ms.length)}<small>人</small></strong></button>${shown.map(g=>`<button title="查看${g.name} 的成员" class="gp" onclick="selectPlayers('${g.id}')">${groupGlyph(g)}<div><span>${g.name}</span><strong>${members(g.id).length}<small>人</small></strong></div>${icon('right',15)}</button>`).join('')}</div>`;
 return heading('运营首页',`${new Date(TODAY+'T00:00Z').toLocaleDateString('zh-CN',{year:'numeric',month:'long',day:'numeric',weekday:'long',timeZone:'UTC'})}　·　${scopeLabel()}`,btn('添加玩家','addPlayer()','','adduser')+btn('新建事项','newItem()','primary','plus'))+
 `<div class="stack hm">${top}
  <div class="home-board" style="--home-rows:${homeRows}">
   ${weekPanel(dayDelta(TODAY,weekOffset*7),true)}
   <div class="home-actions">
    <div class="card workpane">
     <div class="between blockHead">
      <div class="row"><h2>在办事项</h2>${pill(list.length+' 项')}</div>
      <button class="btn link" onclick="showItems('今日在办')">查看全部${icon('arrow',14)}</button>
     </div>
     <div class="worklist" aria-label="在办事项">${list.map(homeTask).join('')||empty('今天暂无在办事项')}</div>
    </div>
    ${homeTodos()}
   </div>
  </div>
  <p class="hint">在群人数按玩家去重。跨群事项只显示一次，截止当天仍在办。</p>
 </div>`
}
function homeTask(t){
 const tip=`${itemTypeLabel(t)} · ${t.title} · ${t.end} 截止 · ${groupNames(t.groups)||'未指定群组'}`;
 return `<div class="home-task"><button class="task-summary" onclick="${e(calOpen(t))}" title="${e(tip)}">
  <span class="home-brief"><b>${e(t.title)}</b>
   <small><i data-kind="${e(t.kind)}"></i>${itemTypeLabel(t)} · ${itemGroups(t,true)}</small></span>
  ${itemReminder(t)}
 </button></div>`
}
