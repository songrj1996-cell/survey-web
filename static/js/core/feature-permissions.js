// Server-supplied permission catalog is the single source for menu and checkbox labels.
window.PlatformPermissions = (() => {
  let catalog = [], levels = {}, settingsVisible = false, isAdmin = false, isLocal = false;
  const allowed = key => Object.prototype.hasOwnProperty.call(levels, key);
  const canUse = key => levels[key] === 'use';
  const tabs = feature => feature.tabs || (feature.tab ? [feature.tab] : []);
  const featureForTab = name => catalog.flatMap(group => group.children).find(feature => tabs(feature).includes(name));
  const teamAccess = () => groupKeys().length > 0 && groupKeys().every(canUse);
  const canOpenTab = name => {
    if (name === 'group_log') return teamAccess();
    const feature = featureForTab(name);
    if (!feature || !allowed(feature.key)) return false;
    return (!feature.admin_only || isAdmin || (isLocal && feature.allow_local_read === true))
      && (!(feature.admin_tabs || []).includes(name) || isAdmin);
  };
  function apply(identity) {
    catalog = identity.feature_catalog || [];
    levels = identity.permission_levels || Object.fromEntries((identity.perms || []).map(key => [key, 'use']));
    isAdmin = identity.is_admin === true;
    isLocal = identity.login_required === false;
    const navigation = document.querySelector('.sidebar__nav');
    settingsVisible = false;
    document.querySelectorAll('.settings-nav__item[data-stab]').forEach(tab => { tab.style.display = 'none'; });
    catalog.forEach(group => {
      // Settings stay inside their drawer; the main sidebar has one footer entry.
      if (group.key === 'settings') {
        group.children.forEach(feature => {
          tabs(feature).forEach(name => {
            const show = canOpenTab(name);
            document.querySelectorAll(`.settings-nav__item[data-stab="${name}"]`).forEach(tab => {
              tab.style.display = show ? '' : 'none';
            });
            if (show) settingsVisible = true;
          });
        });
        return;
      }
      let section = navigation.querySelector(`[data-feature-group="${group.key}"]`);
      if (!section) {
        section = document.createElement('section');
        section.className = 'platform-nav-group';
        section.dataset.featureGroup = group.key;
        const title = document.createElement('div');
        title.className = 'platform-nav-title'; title.textContent = group.label;
        section.append(title); navigation.append(section);
      }
      let visible = 0;
      group.children.forEach(feature => {
        let item;
        item = document.getElementById(`nav-${feature.key}`);
        if (item) section.append(item);
        const show = allowed(feature.key) && (!feature.admin_only || identity.is_admin);
        if (item) item.style.display = show ? '' : 'none';
        if (show) visible++;
      });
      section.hidden = !visible;
    });
    const operations = window.GroupNav?.mount(teamAccess(), identity) || [];
    const logs = document.getElementById('stab-group_log-nav');
    if (logs && teamAccess()) {
      logs.style.display = '';
      settingsVisible = true;
    }
    const settingsEntry = document.getElementById('nav-settings');
    if (settingsEntry) settingsEntry.hidden = !settingsVisible;
    document.querySelectorAll('[data-settings-group]').forEach(group => {
      group.hidden = ![...group.querySelectorAll('.settings-nav__item[data-stab]')].some(item => canOpenTab(item.dataset.stab));
    });
    const active = document.querySelector('.settings-nav__item--active');
    if (active && !canOpenTab(active.dataset.stab)) {
      active.classList.remove('settings-nav__item--active');
      active.removeAttribute('aria-current');
      document.querySelectorAll('[data-settings-panel]').forEach(panel => { panel.style.display = 'none'; });
      const heading = document.getElementById('settings-page-heading');
      if (heading) heading.hidden = true;
    }
    return catalog.flatMap(group => [
      ...(group.key === 'groups' ? operations : []),
      ...group.children.filter(f => !f.tab && f.key !== 'roster' && allowed(f.key)).map(f => f.key)
    ]);
  }
  function groupKeys() {
    return (catalog.find(group => group.key === 'groups')?.children || [])
      .filter(feature => !feature.admin_only).map(feature => feature.key);
  }
  function memberGrants(keys, saved = {}) {
    const parts = groupKeys();
    if (!parts.length || !parts.every(key => keys.includes(key) && saved[key] !== 'read')) return keys;
    return [...keys.filter(key => !parts.includes(key)), 'groups'];
  }
  function selected(element) {
    return [...element.querySelectorAll('[data-permission]')].flatMap(input =>
      input.indeterminate ? input.legacyGrants || [] : input.checked ? [input.value] : []);
  }
  function tree(container, selected = [], disabled = false, saved = {}) {
    selected = memberGrants(selected, saved);
    container.replaceChildren();
    catalog.forEach(group => {
      const children = group.children.filter(feature => !feature.admin_only);
      if (!children.length) return;
      const fieldset = document.createElement('fieldset'); fieldset.className = 'permission-tree-group';
      const legend = document.createElement('legend'), parentLabel = document.createElement('label');
      const parent = document.createElement('input'); parent.type = 'checkbox'; parent.disabled = disabled;
      parentLabel.append(parent, ' ' + group.label); legend.append(parentLabel); fieldset.append(legend);
      if (group.key === 'groups') {
        parent.value = parent.dataset.permission = 'groups';
        parent.checked = selected.includes('groups');
        parent.legacyGrants = selected.filter(key => children.some(item => item.key === key));
        parent.indeterminate = !parent.checked && parent.legacyGrants.length > 0;
        const hint = document.createElement('div');
        hint.className = 'workflow-muted';
        const explain = () => {
          hint.textContent = parent.indeterminate
            ? '保留原有部分权限。勾选可开放全部群组功能，再取消可移除群组权限。'
            : '共同维护所有群组的成员、排期、备注和违规记录，处理质量标注与奖励。';
        };
        parent.onchange = () => { parent.indeterminate = false; explain(); };
        explain();
        fieldset.append(hint);
        container.append(fieldset);
        return;
      }
      const countLabel = document.createElement('small'); countLabel.className = 'permission-count'; parentLabel.append(countLabel);
      children.forEach(feature => {
        const label = document.createElement('label'), input = document.createElement('input');
        input.type = 'checkbox'; input.value = feature.key; input.dataset.permission = feature.key;
        input.checked = selected.includes(feature.key); input.disabled = disabled;
        label.append(input, ' ' + feature.label); fieldset.append(label);
      });
      const inputs = [...fieldset.querySelectorAll('[data-permission]')];
      const update = () => { const count = inputs.filter(input => input.checked).length; parent.checked = count === inputs.length; parent.indeterminate = count > 0 && count < inputs.length; countLabel.textContent = `${count}/${inputs.length}`; };
      parent.onchange = () => { inputs.forEach(input => { input.checked = parent.checked; }); update(); };
      inputs.forEach(input => input.onchange = update); update(); container.append(fieldset);
    });
  }
  return {apply, allowed, canUse, tree, canOpenTab, featureForTab, canOpenSettings: () => settingsVisible, catalog: () => catalog, selected, memberGrants};
})();

window.workflowTime = value => {
  const time = formatBeijingTime(value);
  return time ? `${time} UTC+8` : '时间未记录';
};

window.workflowConfirm = (message, acceptLabel = '放弃并继续') => new Promise(resolve => {
  const dialog = document.createElement('dialog');
  dialog.className = 'workflow-dialog workflow-confirm';
  dialog.setAttribute('aria-label', '确认当前操作');
  dialog.innerHTML = '<h2>请确认</h2><p class="workflow-confirm-message"></p><div class="workflow-toolbar"><button type="button" class="btn btn--ghost" data-answer="stay">继续编辑</button><button type="button" class="btn btn--primary" data-answer="continue"></button></div>';
  dialog.querySelector('.workflow-confirm-message').textContent = message;
  dialog.querySelector('[data-answer="continue"]').textContent = acceptLabel;
  dialog.querySelectorAll('[data-answer]').forEach(button => button.onclick = () => dialog.close(button.dataset.answer));
  dialog.addEventListener('close', () => { const accepted = dialog.returnValue === 'continue'; dialog.remove(); resolve(accepted); }, {once: true});
  document.body.append(dialog); dialog.showModal();
});

window.workflowRequest = async (url, {method = 'GET', body, ...options} = {}) => {
  const form = body instanceof FormData;
  const response = await fetch(url, {method, ...options, ...(body === undefined ? {} : {body: form ? body : JSON.stringify(body)}),
    headers: {...(form || body === undefined ? {} : {'Content-Type':'application/json'}), ...(options.headers || {})}});
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = payload.detail;
    const error = new Error(typeof detail === 'string' ? detail : detail?.message || (Array.isArray(detail) ? '填写内容不完整或格式无效，请检查必填项' : '操作未完成，请重试'));
    error.detail = detail; error.status = response.status; throw error;
  }
  return payload;
};
