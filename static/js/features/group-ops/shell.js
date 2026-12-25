let popTimer;
function toast(text){byId('toast').textContent=text;clearTimeout(popTimer);popTimer=setTimeout(()=>byId('toast').textContent='',3200)}
function logAction(text){opsLog(text)}
function overlay(id,title,body,foot,width){
 const t=byId(id),close=id==='drawer'?'closeDrawer()':'closeModal()';
 t.innerHTML=`<section class="sheet" role="dialog" aria-label="${e(title)}" aria-modal="true" style="width:${parseInt(width)}px"><div class="sheetheader"><h2>${e(title)}</h2>${ib('close',close,'关闭')}</div><div id="${id}Body" class="sheetbody">${body}</div>${foot?`<div class="sheetfoot">${foot}</div>`:''}</section>`;
 t.classList.add('show');
}
function drawer(title,body,footer='',width=680){overlay('drawer',title,body,footer,width)}
function modal(title,body,footer='',width=500){overlay('modal',title,body,footer,width)}
function closeDrawer(){
 byId('drawer').classList.remove('show');byId('drawer').replaceChildren();
}
function closeModal(){if(byId('modal').planReturn)return byId('modal').planReturn();byId('modal').classList.remove('show');byId('modal').replaceChildren()}
function closeAll(){closeModal();closeDrawer()}
document.addEventListener('keydown',ev=>{if(ev.key==='Escape'){if(byId('modal').classList.contains('show'))closeModal();else closeAll()}});
const navs={home:['运营首页','home',homePage],tasks:['运营事项','tasks',tasksPage],calendar:['任务日历','calendar',calendarPage],players:['玩家管理','users',playersPage],crew:['成员更替','refresh',crewPage],recruitment:['招募入群','adduser',recruitmentPage],cases:['违规处理','shield',casesPage],quality:['质量标注','checkCircle',qualityPage],rewards:['奖励整理','gift',rewardsPage],stats:['运营复盘','bars',statsPage]};
// Selection and "load more" replace the table. Keep the same row in view.
function refreshTableInPlace(selector,refresh){
 const table=document.querySelector(selector);
 const top=table?.scrollTop,left=table?.scrollLeft;
 refresh();
 if(top||left)document.querySelector(selector)?.scrollTo(left,top);
}
function setScope(v){scope=normalizeScope(v);crewFilterReset();chHistoryMode='全部批次';chKind='';qrSelection=[];tskOffset=0;plReset(true);qrHistDate='';qrHistQuery='';go(page)}
function scopePicker(){
 const title=scopeLabel(),label=multiScope()?'已选 '+scopeIds().length+' 个群组':title;
 return `<button id="scope-trigger" aria-label="选择群组" title="${e(title)}" popovertarget="scope-menu">
   <span>${e(label)}</span>${icon('down',13)}</button>
  <div id="scope-menu" popover="auto" role="group" aria-label="选择查看的群组" onbeforetoggle="if(event.newState==='open')prepareScope(this)">
   <div class="between"><strong>查看群组</strong><small class="muted">可多选</small></div>
   <label><input type="checkbox" value="all" onchange="changeScopeDraft(this)">全部群组</label>
   ${groups.map(g=>`<label><input type="checkbox" value="${g.id}" onchange="changeScopeDraft(this)">
    <i style="background:${g.color}"></i>${e(g.name)}</label>`).join('')}
   <div class="between"><button class="btn small link" popovertarget="scope-menu" popovertargetaction="hide">取消</button>
    ${btn('应用','applyScopeDraft()','small primary')}</div>
  </div>`;
}
function prepareScope(menu){
 const box=byId('scope-trigger').getBoundingClientRect();
 menu.style.left=Math.max(8,Math.min(box.left,innerWidth-240))+'px';
 menu.style.top=(box.bottom+6)+'px';
 for(const el of menu.querySelectorAll('input'))el.checked=scope==='all'?el.value==='all':scopeOK(el.value);
 menu.querySelector('.primary').disabled=false;
}
function changeScopeDraft(input){
 const menu=byId('scope-menu'),[all,...choices]=menu.querySelectorAll('input');
 if(input===all)choices.forEach(el=>el.checked=false);
 else all.checked=false;
 menu.querySelector('.primary').disabled=!menu.querySelector('input:checked');
}
function applyScopeDraft(){
 const ids=Array.from(byId('scope-menu').querySelectorAll('input:checked'),el=>el.value);
 if(!ids.length)return;
 byId('scope-menu').hidePopover();
 if(normalizeScope(ids.join(','))!==scope)setScope(ids.join(','));
 byId('scope-trigger').focus({preventScroll:true});
}
function selectPlayers(g){scope=g;plReset(true);qrSelection=[];tskOffset=0;go('players')}
function go(key){
 if(key==='stats'&&page!=='stats')rpTab='overview';
 if(!Object.hasOwn(navs,key))return;
 page=key;closeAll();render();window.scrollTo(0,0);opsLocation()
}
function render(){
 refreshOpsReports();
 const counts={crew:crewOpenCount(),cases:db.cases.filter(c=>c.status==='待处理'&&scopeOK(c.gid)).length,quality:scopedTasks().filter(t=>t.status==='待标注').length};
 const main=byId('main');
 main.dataset.page=page;
 main.innerHTML=navs[page][2]();
 // Each page supplies its own actions, including selectors that depend on the current tab.
 const bar=main.querySelector('template.page-bar');
 byId('top').replaceChildren(bar.content);
 bar.remove();
 window.parent.GroupNav?.sync(window,page,counts);
}
function heading(title,desc='',actionsHtml=''){
 return `<template class="page-bar">
  <div class="page-context">
   <h1${desc?` title="${e(desc)}"`:''}>${e(title)}</h1>
   ${scopePicker()}<span id="ops-save" class="hint" aria-live="polite">${e(opsStatus())}</span>
  </div>
  <div class="page-actions" role="group" aria-label="${e(title)}操作">${actionsHtml}</div>
  <div class="page-tools">
   ${ib('help','about()','使用说明')}
  </div>
 </template>`;
}
