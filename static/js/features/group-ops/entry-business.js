// The same picker is used for task requesters and schedule owners, including imported plans.
function planPersonField(id,label,person){
 const listId=id+'-suggestions';
 return `<div class="field ops-person">
  <div class="between"><label for="${id}">${label}</label><small id="${id}-hint" class="muted">不通知对方</small></div>
  <div class="ops-mention">${id==='cal-owner'?'<span>@</span>':''}<input id="${id}" aria-describedby="${id}-hint" maxlength="120" autocomplete="off" placeholder="${window.opsSandbox?'输入姓名或拼音':'填写姓名'}" role="combobox" aria-expanded="false" aria-autocomplete="list" aria-controls="${listId}"
   value="${e(person.owner)}" data-requester="${e(person.requesterId)}" oninput="planSearch(this,event.isComposing)" oncompositionend="planSearch(this)" onkeydown="planPersonKey(event)" onblur="planHidePeople(this)">
  <div id="${listId}" class="ops-suggestions" role="listbox" hidden></div></div></div>`;
}
function readPlanPerson(id){
 const el=byId(id);
 // Preserve the original spelling of imported names (including a leading @) on unrelated edits.
 const owner=id==='cal-owner'||el.value!==el.defaultValue?el.value.trim().replace(/^[@＠]+/,'').trim():el.value;
 return {owner,requesterId:el.dataset.requester||''};
}
function planHidePeople(el){
 clearTimeout(el.lookupTimer);el.abortSearch?.abort();
 el.setAttribute('aria-expanded','false');el.removeAttribute('aria-activedescendant');
 const list=el.nextElementSibling;
 list.hidden=true;list.replaceChildren();
}
function planPersonKey(ev){
 const el=ev.target,list=el.nextElementSibling;
 if(ev.isComposing||list.hidden)return;
 const rows=[...list.querySelectorAll('button')];
 if(ev.key==='Escape'){ev.stopPropagation();ev.preventDefault();planHidePeople(el);return}
 if(!['ArrowDown','ArrowUp','Enter'].includes(ev.key))return;
 ev.preventDefault();
 if(!rows.length)return;
 const current=rows.findIndex(x=>x.getAttribute('aria-selected')==='true');
 if(ev.key==='Enter'){rows[Math.max(current,0)].click();return}
 const idx=(current+(ev.key==='ArrowDown'?1:-1)+rows.length)%rows.length;
 rows.forEach((x,i)=>x.setAttribute('aria-selected',String(i===idx)));
 rows[idx].scrollIntoView({block:'nearest'});
 el.setAttribute('aria-activedescendant',rows[idx].id);
}
function planSearch(el,composing=false){
 planHidePeople(el);
 el.dataset.requester='';
 if(composing||document.activeElement!==el)return;
 const query=el.value.trimStart().replace(/^[@＠]+/,'').trim();
 if(!query)return;
 const list=el.nextElementSibling;
 const hint=msg=>{list.innerHTML=`<div class="hint" role="status">${e(msg)}</div>`};
 list.hidden=false;el.setAttribute('aria-expanded','true');
 if(!window.opsSandbox)return hint('此环境未启用飞书搜索，可直接填写姓名。');
 if(query.length>50)return hint('请缩短搜索词，或直接填写姓名。');
 hint('正在搜索飞书联系人…');
 const abort=el.abortSearch=new AbortController();
 el.lookupTimer=setTimeout(async()=>{
  if(!el.isConnected||abort.signal.aborted)return;
  try{
   const {contacts}=await opsRequest('/contacts',{method:'POST',signal:abort.signal,headers:{'Content-Type':'application/json'},body:JSON.stringify({workspace:opsWorkspace,query})});
   if(!el.isConnected||abort.signal.aborted)return;
   if(!contacts?.length)return hint('没有匹配的联系人，可直接保留输入的姓名。');
   list.replaceChildren();
   for(const [i,c] of contacts.entries()){
    const row=document.createElement('button');
    row.type='button';row.id=list.id+'-'+i;row.tabIndex=-1;row.setAttribute('role','option');
    row.setAttribute('aria-selected',String(i===0));
    row.textContent=c.name;
    if(c.department&&contacts.some(other=>other!==c&&other.name===c.name)){
     row.title=c.department;
     row.setAttribute('aria-label',`${c.name}（${c.department}）`);
    }
    row.onmousedown=ev=>ev.preventDefault();
    row.onclick=()=>{el.value=c.name;el.dataset.requester=c.id;planHidePeople(el)};
    list.append(row);
   }
   el.setAttribute('aria-activedescendant',list.firstChild.id);
  }catch(err){
   if(el.isConnected&&!abort.signal.aborted)hint(err.code?err.message:'暂时无法连接飞书，可直接填写姓名。');
  }
 },350);
}
const defaultBusinessLines=['战场','系统','英雄','活动','美术','匹配机制'];
function businessLines(){
 return db.businessLines?.length?db.businessLines:defaultBusinessLines.map(name=>({name,enabled:true}));
}
function planLine(name){
 const choices=businessLines().filter(x=>x.enabled).map(x=>x.name);
 // Keep an existing assignment visible, but a new task or copy can only use enabled options.
 if(name&&planEdit.entry.id&&!choices.includes(name))choices.push(name);
 return `<div class="field"><div class="between"><label for="cal-line">业务线</label>${btn('管理','editBusinessLines()','link','settings')}</div>
  <select id="cal-line"><option value="">选择业务线</option>${tskOptions(choices,name)}</select></div>`;
}
function editBusinessLines(){
 const inPlan=!!byId('cal-form'),items=businessLines().map(x=>({...x}));
 // Hide the draft without destroying inputs or another pending translation.
 const popup=byId('modal'),previous=[...popup.childNodes],current=byId('cal-line')?.value;
 const row=x=>`<div class="row ops-line"><input class="grow" maxlength="60" aria-label="业务线名称" value="${e(x.name)}"><button type="button" class="btn link" aria-pressed="${x.enabled}">${x.enabled?'停用':'启用'}</button></div>`;
 modal('业务线管理',`<div id="ops-lines" class="stack">${items.map(row).join('')}</div>
  <div class="row" style="margin-top:12px"><input maxlength="60" class="grow" id="line-new" aria-label="新业务线" placeholder="新增业务线">${btn('添加','','small','plus')}</div>
  <p class="hint">停用后不再供新任务选择，历史记录保留原名称。</p><p role="alert" id="line-error"></p>`,btn('取消','')+btn('保存选项','','primary'),485);
 const box=byId('ops-lines'),add=byId('line-new');
 const resume=()=>{
  if(inPlan){popup.replaceChildren(...previous);delete popup.planReturn;byId('cal-line').focus({preventScroll:true})}
  else closeModal();
 };
 if(inPlan)popup.planReturn=resume;
 popup.querySelector('.sheetheader .ic').onclick=resume;
 popup.querySelector('.sheetfoot button').onclick=resume;
 box.onclick=ev=>{
  const b=ev.target.closest('button');if(!b)return;
  const enabled=b.getAttribute('aria-pressed')!=='true';
  b.setAttribute('aria-pressed',String(enabled));b.textContent=enabled?'停用':'启用';
 };
 const append=()=>{
  if(!add.value.trim())return add.focus();
  box.insertAdjacentHTML('beforeend',row({name:add.value.trim(),enabled:true}));add.value='';add.focus();
 };
 add.nextElementSibling.onclick=append;
 add.onkeydown=ev=>{if(ev.key==='Enter'&&!ev.isComposing)append()};
 popup.querySelector('.primary').onclick=()=>{
  if(add.value.trim())append();
  const rows=[...box.children].map(x=>({name:x.querySelector('input').value.trim(),enabled:x.querySelector('button').getAttribute('aria-pressed')==='true'}));
  const names=rows.map(x=>x.name.normalize('NFKC').toLowerCase());
  if(names.includes('')||new Set(names).size!==names.length){
   byId('line-error').textContent='请填写不重复的业务线名称。';return;
  }
  db.businessLines=rows;
  logAction('更新业务线选项，共 '+rows.filter(x=>x.enabled).length+' 项启用');
  resume();
  if(inPlan){
   const idx=items.findIndex(x=>x.name===current);
   byId('cal-line').parentElement.outerHTML=planLine(idx>=0?rows[idx].name:current);
  }
  toast('已更新业务线选项');
 };
}
