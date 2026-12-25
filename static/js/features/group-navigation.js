// The platform owns the only sidebar. The workspace frame isolates its forms, styles and globals.
window.GroupNav = (() => {
  const entries = {
    home: ['运营首页','M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z'],
    tasks: ['运营事项','M9 5H4v16h16V5h-5M9 3h6v4H9zM8 13l3 3 5-5'],
    calendar: ['任务日历','M3 5h18v16H3zM7 3v4m10-4v4M3 10h18M7 14h1m4 0h1m-6 3h1m4 0h1'],
    players: ['玩家管理','M15 21v-2a6 6 0 0 0-6-6H8a6 6 0 0 0-6 6v2M12 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0m4-4a4 4 0 0 1 0 8m1 3c3 1 5 2 5 7'],
    crew: ['成员更替','M20 11a8 8 0 1 0-1 5m1-12v7h-7'],
    recruitment: ['招募入群','M15 21v-2a6 6 0 0 0-6-6H8a6 6 0 0 0-6 6v2M12 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0m6 1v8m-4-4h8'],
    cases: ['违规处理','M12 2l8 4v6q0 6-8 10-8-4-8-10V6zM12 8v5m0 3v.1'],
    quality: ['质量标注'], rewards: ['奖励整理'],
    stats: ['运营复盘','M3 3v18h18M8 16V9m5 7V5m5 11v-5']
  };
  const native = {quality:'annotate',rewards:'reward'};
  const frame = document.getElementById('group-frame');
  const panel = document.getElementById('group-content');
  const mode = key => 'ops-'+key;
  const keyOf = value => value.startsWith('ops-') ? value.slice(4) : '';
  const byKey = key => document.getElementById('nav-'+(native[key]||mode(key)));
  let enabled = false, initial = true, pending = '', identity = '';
  function mount(show, user) {
    const section = document.querySelector('[data-feature-group="groups"]');
    if (!section) return [];
    const next = user.open_id || user.email || '';
    if (!show || identity !== next) {
      pending = '';
      frame.removeAttribute('src');
      for (const badge of section.querySelectorAll('.group-nav-count')) badge.remove();
      panel.classList.add('panel--hidden');
      document.querySelector('.main').classList.remove('show-group-content');
      document.getElementById('stab-content-group_log')?.replaceChildren();
    }
    enabled = show;
    identity = next;
    for (const [key,[title,path]] of Object.entries(entries)) {
      let item = byKey(key);
      if (!item) {
        item = document.createElement('div');
        item.id = 'nav-'+mode(key);
        item.className = 'nav-item';
        item.innerHTML = `<button type="button" class="nav-item__header" title="${title}" aria-label="${title}">
          <svg class="nav-item__icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>
          <span>${title}</span></button>`;
        item.firstElementChild.onclick = () => switchMode(mode(key),{home:true});
      }
      item.firstElementChild.title = title;
      if (path) item.hidden = !show;
      section.append(item);
    }
    section.hidden = !show && !['reward','annotate'].some(PlatformPermissions.allowed);
    return show ? Object.keys(entries).map(mode) : [];
  }
  function entry(allowed) {
    if (!initial) return;
    initial = false;
    const url = new URL(location.href);
    const old = url.searchParams.get('from-group');
    const key = url.hash.startsWith('#group/') ? url.hash.slice(7) : old;
    if (!key) return;
    if (key === 'models' && PlatformPermissions.canOpenTab('models')) {
      queueMicrotask(()=>{openDrawer('settings-drawer');switchSettingsTab('models')});
    }
    const target = Object.hasOwn(entries,key) ? mode(key) : key;
    if (allowed.includes(target)) return target;
  }
  function setActive(key) {
    for (const name of Object.keys(entries)) {
      const item = byKey(name);
      const active = name===key || (!key && native[name]===currentMode);
      item.classList.toggle('nav-item--active',active);
      if (active) item.firstElementChild.setAttribute('aria-current','page');
      else item.firstElementChild.removeAttribute('aria-current');
    }
  }
  function applyTheme() {
    const theme = document.documentElement.dataset.theme==='light'?'light':'dark';
    if (frame.contentDocument) frame.contentDocument.documentElement.dataset.theme=theme;
  }
  new MutationObserver(applyTheme).observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
  const params = ['group','tab','calendarSource'];
  function updateURL(key, source) {
    const url = new URL(location.href);
    if (!key && !url.hash.startsWith('#group/') && !url.searchParams.has('from-group')) return;
    url.searchParams.delete('from-group');
    for (const p of params) {
      const value = source?.searchParams.get(p);
      if(value) url.searchParams.set(p,value); else url.searchParams.delete(p);
    }
    url.hash = key ? 'group/'+key : '';
    history.replaceState(history.state,'',url);
  }
  function show(value) {
    const key=keyOf(value);
    document.querySelector('.main').classList.toggle('show-group-content',!!key);
    panel.classList.toggle('panel--hidden',!key);
    setActive(key);
    pending = key;
    if (!key) {updateURL('');return;}
    frame.title=entries[key][0];
    if (!frame.hasAttribute('src')) {
      const url = new URL('/static/group-operations.html',location.origin);
      const source = new URL(location.href);
      for (const p of params) if (source.searchParams.has(p)) url.searchParams.set(p,source.searchParams.get(p));
      url.hash=key;
      frame.src=url.href;
    } else if (frame.contentWindow.opsNavigate) {
      pending='';
      frame.contentWindow.opsNavigate(key);
    }
  }
  function ready(child,key) {
    if (!enabled || child!==frame.contentWindow) return;
    applyTheme();
    const requested=pending;
    pending='';
    if (requested && key!==requested) child.opsNavigate(requested);
    else sync(child,key);
  }
  function sync(child,key,counts) {
    if (!enabled || child!==frame.contentWindow || !Object.hasOwn(entries,key)) return;
    for (const [name,count] of Object.entries(counts||{})) {
      const header=byKey(name).firstElementChild;
      const badge=header.querySelector('.group-nav-count')||document.createElement('small');
      badge.className='group-nav-count';
      badge.textContent=String(count);
      if(count)header.append(badge);else badge.remove();
    }
    if (!keyOf(currentMode) || pending) return;
    currentMode=mode(key);
    setActive(key);
    frame.title=entries[key][0];
    updateURL(key,new URL(child.location.href));
  }
  function leave() {
    if (!keyOf(currentMode)) return true;
    return frame.contentWindow?.opsMayLeave?.() ?? true;
  }
  async function logs() {
    const target=document.getElementById('stab-content-group_log');
    if (!enabled || !target) return;
    target.textContent='正在读取群组操作记录…';
    const owner=identity;
    try {
      const data=await workflowRequest('/api/group-operations?logs_only=true');
      if(!enabled||owner!==identity)return;
      target.innerHTML=data.logs.map(log=>`<article class="workflow-card"><small class="workflow-muted">${esc(log.time)}　${esc(log.actor)}</small><p>${esc(log.msg)}</p></article>`).join('') || '<p class="workflow-muted">暂无群组操作记录</p>';
    } catch (e) {target.textContent=e.message;}
  }
  return {mount,entry,show,sync,ready,leave,logs,isPage:value=>enabled&&Object.hasOwn(entries,keyOf(value)),
    teamButton:key=>enabled?`<button type="button" class="btn btn--ghost" onclick="switchMode('ops-${key}')">${key==='quality'?'运营任务复核':'运营任务奖励'}</button>`:''};
})();
