/* Mobile presentation only. Original navigation/actions remain the authority. */
(() => {
  'use strict';
  const narrow = window.matchMedia('(max-width: 640px)');
  let dispose = null;

  function mount() {
    const byId = id => document.getElementById(id);
    const layout = document.querySelector('.layout');
    const sidebar = document.querySelector('.sidebar');
    const main = document.querySelector('.main');
    if (!layout || !sidebar || !main) return null;
    const lifecycle = new AbortController();
    const additions = [];
    const restored = new Map();
    let frame = 0;
    let overlay = '';
    let returnFocus = null;
    let lastPanel = '';
    const bodyClasses = ['mobile-drawer-open', 'mobile-sheet-open', 'mobile-toc-open', 'mobile-qa-open', 'mobile-report-reading'];
    const bodyHadClass = document.body.hasAttribute('class');
    const actions = [
      ['btn-report-edit', '编辑正文'],
      ['btn-report-postwrite-review', '结论与统计核验'],
      ['btn-report-regenerate', '重新生成整份报告'],
      ['btn-report-partial-rerun', '局部重做'],
      ['btn-comparison-validation', '量表比较校验'],
      ['btn-report-llm-usage', '模型用量'],
    ];
    const listen = (element, type, callback, options = {}) => element?.addEventListener(type, callback, {...options, signal: lifecycle.signal});
    const attr = (element, name, value) => {
      if (element && element.getAttribute(name) !== String(value)) element.setAttribute(name, String(value));
    };
    const hide = (element, value) => { if (element && element.hidden !== value) element.hidden = value; };
    const write = (element, value) => { if (element && element.textContent !== value) element.textContent = value; };
    const bodyClass = (name, value) => {
      if (document.body.classList.contains(name) !== value) document.body.classList.toggle(name, value);
    };
    function remember(element, name) {
      if (!element) return;
      if (!restored.has(element)) restored.set(element, new Map());
      const values = restored.get(element);
      if (!values.has(name)) values.set(name, element.getAttribute(name));
    }
    function temporaryAttr(element, name, value) { remember(element, name); attr(element, name, value); }
    function add(parent, html) {
      const template = document.createElement('template');
      template.innerHTML = html.trim();
      const element = template.content.firstElementChild;
      additions.push(element);
      parent.append(element);
      return element;
    }
    const icon = path => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
    const topbar = add(layout, `<header class="mobile-topbar" id="mobile-topbar">
      <button type="button" class="mobile-icon-button" id="btn-mobile-menu" aria-label="打开菜单" aria-expanded="false">${icon('M4 6h16M4 12h16M4 18h16')}</button>
      <div class="mobile-topbar__heading"><strong id="mobile-topbar-title">调研分析</strong><small id="mobile-topbar-sub"></small></div>
      <button type="button" id="btn-mobile-running-jobs" hidden aria-label="查看后台任务"></button>
      <button type="button" class="mobile-icon-button" id="btn-mobile-theme" aria-label="切换主题">${icon('M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10Z')}</button>
    </header>`);
    const navIcons = {survey: 'M4 20h16M6 16V9h3v7M11 16V4h3v12M16 16v-4h3v4', interview: 'M4 4h16v12h-9l-6 4v-4H4Z', comment: 'M4 4h16v12H9l-5 4ZM8 8h8M8 12h5', history: 'M3 3v5h5M3 8a9 9 0 1 1 0 6M12 7v5l4 2'};
    const tabbar = add(layout, `<nav class="mobile-tabbar" id="mobile-tabbar" aria-label="移动端主导航">${[['survey', '问卷'], ['interview', '访谈'], ['comment', '评论'], ['history', '历史']].map(([mode, label]) => `<button type="button" data-mobile-tab="${mode}">${mode === 'history' ? '<span class="mobile-tabbar__dot" id="mobile-history-dot" hidden></span>' : ''}${icon(navIcons[mode])}<span>${label}</span></button>`).join('')}</nav>`);
    const drawerBackdrop = add(layout, '<div class="mobile-sidebar-backdrop" id="mobile-sidebar-backdrop" aria-hidden="true"></div>');
    const sheetBackdrop = add(layout, '<div class="mobile-sheet-backdrop" id="mobile-sheet-backdrop" aria-hidden="true" hidden></div>');
    const reportBar = add(layout, '<nav class="mobile-report-bar" id="mobile-report-bar" aria-label="报告阅读工具" hidden><button type="button" id="btn-mobile-toc" aria-controls="report-toc" aria-expanded="false">☰ 目录</button><button type="button" id="btn-mobile-qa" aria-controls="qa-side" aria-expanded="false">✨ 继续追问</button></nav>');
    const sheet = add(layout, '<section class="mobile-sheet" id="mobile-report-more-sheet" role="dialog" aria-modal="true" aria-labelledby="mobile-more-title" hidden><div class="mobile-sheet__header"><strong id="mobile-more-title">报告操作</strong><button type="button" data-mobile-close aria-label="关闭报告操作">关闭</button></div><div class="mobile-sheet__actions"></div></section>');
    const more = add(byId('report-toolbar').querySelector('.report-toolbar__actions'), '<button class="mobile-report-more" id="btn-mobile-report-more" type="button" aria-haspopup="dialog" aria-controls="mobile-report-more-sheet" aria-expanded="false">更多 ⋯</button>');
    const toc = byId('report-toc');
    const qa = byId('qa-side');
    const tocClose = add(toc.querySelector('.report-toc__header'), '<button class="mobile-panel-close" type="button" data-mobile-close aria-label="关闭报告目录">关闭</button>');
    const qaClose = add(qa.querySelector('.qa-side__header'), '<button class="mobile-panel-close" type="button" data-mobile-close aria-label="关闭追问面板">关闭</button>');
    remember(sidebar, 'inert');
    remember(toc, 'inert');
    sidebar.inert = true;
    toc.inert = true;

    // CSS hides secondary originals on phones. Check their authoritative hidden /
    // disabled flags and ancestors, rather than their mobile computed display.
    function available(element) {
      if (!element || !element.isConnected) return false;
      for (let node = element; node && node !== document.body; node = node.parentElement) {
        if (node.hidden || node.style.display === 'none') return false;
        if (node !== element && getComputedStyle(node).display === 'none') return false;
      }
      return true;
    }
    function clickOriginal(id) {
      if (!narrow.matches) return;
      const original = byId(id);
      if (available(original) && !original.matches(':disabled')) original.click();
    }
    const proxies = actions.map(([id, label]) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = label;
      button.dataset.mobileProxy = id;
      sheet.querySelector('.mobile-sheet__actions').append(button);
      listen(button, 'click', event => {
        event.stopPropagation();
        const original = byId(id);
        if (!available(original) || original.matches(':disabled')) return;
        closeOverlay();
        clickOriginal(id);
        // The usage panel stays in place; scroll it into view after opening.
        if (id === 'btn-report-llm-usage') byId('report-toolbar-llm')?.scrollIntoView({block: 'nearest'});
        else if (id === 'btn-report-edit') byId('btn-report-edit-save')?.focus({preventScroll: true});
      });
      return {id, button};
    });

    function closeOverlay({focus = true} = {}) {
      if (!overlay) return;
      overlay = '';
      for (const name of bodyClasses.slice(0, 4)) bodyClass(name, false);
      sidebar.inert = true;
      toc.inert = true;
      hide(sheet, true);
      hide(sheetBackdrop, true);
      for (const id of ['btn-mobile-menu', 'btn-mobile-toc', 'btn-mobile-qa', 'btn-mobile-report-more']) attr(byId(id), 'aria-expanded', false);
      for (const element of [sidebar, toc, qa]) {
        const values = restored.get(element);
        for (const name of ['role', 'aria-modal', 'aria-label', 'tabindex']) {
          if (!values?.has(name)) continue;
          const value = values.get(name);
          if (value === null) element.removeAttribute(name); else attr(element, name, value);
        }
      }
      if (focus && returnFocus?.isConnected) returnFocus.focus({preventScroll: true});
      returnFocus = null;
    }
    function openOverlay(name, trigger = document.activeElement) {
      if (!narrow.matches) return;
      closeOverlay({focus: false});
      overlay = name;
      returnFocus = trigger;
      const drawer = name === 'drawer';
      bodyClass('mobile-drawer-open', drawer);
      bodyClass('mobile-sheet-open', !drawer);
      bodyClass('mobile-toc-open', name === 'toc');
      bodyClass('mobile-qa-open', name === 'qa');
      hide(sheetBackdrop, drawer);
      hide(sheet, name !== 'more');
      sidebar.inert = !drawer;
      toc.inert = name !== 'toc';
      const panel = {drawer: sidebar, toc, qa, more: sheet}[name];
      if (name !== 'more') {
        temporaryAttr(panel, 'role', 'dialog');
        temporaryAttr(panel, 'aria-modal', 'true');
        temporaryAttr(panel, 'aria-label', {drawer: '主菜单', toc: '报告目录', qa: '继续追问与玩家档案'}[name]);
        temporaryAttr(panel, 'tabindex', '-1');
      }
      const triggerId = {drawer: 'btn-mobile-menu', toc: 'btn-mobile-toc', qa: 'btn-mobile-qa', more: 'btn-mobile-report-more'}[name];
      attr(byId(triggerId), 'aria-expanded', true);
      const first = name === 'toc' ? tocClose : name === 'qa' ? qaClose : panel.querySelector('button:not([disabled]), a, [tabindex="0"]');
      (first || panel).focus({preventScroll: true});
    }
    function openHistory() { closeOverlay({focus: false}); clickOriginal('btn-open-history'); schedule(); }
    listen(byId('btn-mobile-menu'), 'click', () => openOverlay('drawer'));
    listen(byId('btn-mobile-theme'), 'click', () => { clickOriginal('btn-theme'); schedule(); });
    listen(byId('btn-mobile-running-jobs'), 'click', openHistory);
    listen(drawerBackdrop, 'click', () => closeOverlay());
    listen(sheetBackdrop, 'click', () => closeOverlay());
    listen(more, 'click', () => openOverlay('more'));
    listen(byId('btn-mobile-toc'), 'click', () => openOverlay('toc'));
    listen(byId('btn-mobile-qa'), 'click', () => {
      openOverlay('qa');
      // Honor the existing source tabs when returning from a player dossier.
      const qaTab = qa.querySelector('[data-source-tab="qa"]');
      if (qaTab && !qaTab.closest('[hidden]')) qaTab.click();
    });
    for (const close of [tocClose, qaClose, sheet.querySelector('[data-mobile-close]')]) listen(close, 'click', () => closeOverlay());
    listen(sidebar, 'click', event => {
      if (event.target.closest('button, a, .nav-item__header, .nav-step, [data-survey-step], [data-iv-step]')) closeOverlay({focus: false});
    });
    listen(toc, 'click', event => {
      const link = event.target.closest('#report-toc-list a');
      if (!link) return;
      closeOverlay();
      // The original handler reveals collapsed report sections. The mobile reader
      // scrolls .main, so finish the jump there after that handler has run.
      const heading = byId(link.hash.slice(1));
      if (heading) requestAnimationFrame(() => {
        if (narrow.matches && !lifecycle.signal.aborted) heading.scrollIntoView({block: 'start', behavior: 'smooth'});
      });
    });
    listen(tabbar, 'click', event => {
      const tab = event.target.closest('[data-mobile-tab]');
      if (!tab || tab.hidden) return;
      const mode = tab.dataset.mobileTab;
      if (mode === 'history') openHistory();
      else { closeOverlay({focus: false}); clickOriginal('nav-header-' + mode); schedule(); }
    });
    listen(document, 'keydown', event => {
      if (!overlay || !narrow.matches) return;
      if (event.key === 'Escape') {
        // A nested native dialog owns Escape until it closes.
        if (document.querySelector('dialog[open]')) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        closeOverlay();
      } else if (event.key === 'Tab') {
        const panel = {drawer: sidebar, toc, qa, more: sheet}[overlay];
        const items = [...panel.querySelectorAll('button, a[href], input, textarea, select, [tabindex="0"]')].filter(el => !el.matches(':disabled') && el.getClientRects().length && !el.closest('[inert]'));
        const first = items[0], last = items.at(-1);
        if (!first) { event.preventDefault(); return; }
        if (event.shiftKey && (document.activeElement === first || !panel.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && (document.activeElement === last || !panel.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
      }
    }, {capture: true});
    // Source references use shadow DOM too; composedPath keeps those reachable.
    listen(document, 'click', event => {
      if (!narrow.matches) return;
      if (event.composedPath().some(el => el.matches?.('.r-player-host, [data-player-ref], .source-ref'))) {
        queueMicrotask(() => {
          if (narrow.matches && qa.classList.contains('is-reading-sources') && !byId('panel-5').classList.contains('panel--hidden')) openOverlay('qa', byId('btn-mobile-qa'));
        });
      }
    });
    function sync() {
      frame = 0;
      if (!narrow.matches || lifecycle.signal.aborted) return;
      const panel = [...main.children].find(el => el.matches('.panel') && !el.classList.contains('panel--hidden'));
      const panelId = panel?.id || '';
      if (lastPanel && panelId !== lastPanel) closeOverlay({focus: false});
      lastPanel = panelId;
      const reading = panelId === 'panel-5';
      bodyClass('mobile-report-reading', reading);
      hide(reportBar, !reading);
      const known = panelId.match(/^(iv-|cm-)?panel-(\d)$/);
      let title = '调研分析', subtitle = '';
      if (known) {
        const mode = known[1] === 'iv-' ? 'interview' : known[1] === 'cm-' ? 'comment' : 'survey';
        const labels = {survey: ['上传数据', '数据确认', '方案确认', '生成报告', '报告与追问'], interview: ['上传记录', '生成报告', '查看报告'], comment: ['上传评论', '分析中', '舆情结果']};
        title = {survey: '问卷分析', interview: '访谈报告', comment: '评论分析'}[mode];
        subtitle = `Step ${known[2]}/${labels[mode].length} · ${labels[mode][Number(known[2]) - 1]}`;
      } else {
        title = sidebar.querySelector('.nav-item--active .nav-item__header span')?.textContent.trim() || '调研分析平台';
      }
      write(byId('mobile-topbar-title'), title);
      write(byId('mobile-topbar-sub'), subtitle);
      const historyOpen = byId('history-drawer')?.classList.contains('drawer--open');
      for (const tab of tabbar.querySelectorAll('[data-mobile-tab]')) {
        const mode = tab.dataset.mobileTab;
        const source = mode === 'history' ? byId('btn-open-history') : byId('nav-' + mode);
        hide(tab, !available(source));
        const active = mode === 'history' ? historyOpen : !historyOpen && source?.classList.contains('nav-item--active');
        if (active) attr(tab, 'aria-current', 'page'); else if (tab.hasAttribute('aria-current')) tab.removeAttribute('aria-current');
      }
      const badge = byId('report-jobs-badge');
      const jobsBar = byId('report-jobs-bar');
      const running = badge && !badge.hidden;
      hide(byId('btn-mobile-running-jobs'), !running);
      write(byId('btn-mobile-running-jobs'), running ? badge.textContent.trim() : '后台任务');
      hide(byId('mobile-history-dot'), !running && (!jobsBar || jobsBar.hidden || jobsBar.classList.contains('report-jobs-bar--archive')));
      attr(byId('btn-mobile-theme'), 'aria-label', document.documentElement.dataset.theme === 'light' ? '切换深色主题' : '切换浅色主题');
      let count = 0;
      for (const {id, button} of proxies) {
        const original = byId(id);
        const show = available(original);
        hide(button, !show);
        const disabled = !show || original.matches(':disabled');
        if (button.disabled !== disabled) button.disabled = disabled;
        if (original?.title) attr(button, 'title', original.title);
        if (show) count++;
      }
      hide(more, !count);
      const tocEmpty = !byId('report-toc-list')?.children.length;
      if (byId('btn-mobile-toc').disabled !== tocEmpty) byId('btn-mobile-toc').disabled = tocEmpty;
      // Keep a reading overlay from covering a newly opened global dialog.
      if (overlay && (historyOpen || !byId('profile-modal').hidden || document.querySelector('.drawer--open, .modal-shell:not([hidden]), dialog[open]'))) closeOverlay({focus: false});
    }
    function schedule() {
      if (!frame && narrow.matches && !lifecycle.signal.aborted) frame = requestAnimationFrame(sync);
    }
    const observer = new MutationObserver(schedule);
    const options = {subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class', 'hidden', 'style', 'disabled', 'aria-pressed', 'title']};
    for (const element of [main, sidebar, byId('history-drawer'), byId('profile-modal')]) observer.observe(element, options);
    observer.observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme']});
    listen(document, 'click', schedule);
    sync();
    return () => {
      lifecycle.abort();
      observer.disconnect();
      cancelAnimationFrame(frame);
      closeOverlay({focus: false});
      for (const name of bodyClasses) bodyClass(name, false);
      if (!bodyHadClass && !document.body.className) document.body.removeAttribute('class');
      for (const [element, values] of restored) {
        for (const [name, value] of values) {
          if (value === null) element.removeAttribute(name); else element.setAttribute(name, value);
        }
      }
      for (const element of additions) element.remove();
    };
  }
  function updateBreakpoint() {
    if (narrow.matches) { if (!dispose) dispose = mount(); }
    else if (dispose) { dispose(); dispose = null; }
  }
  narrow.addEventListener('change', updateBreakpoint);
  updateBreakpoint();
})();
