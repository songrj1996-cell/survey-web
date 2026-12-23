// Versioned report export links and quick-report sources.
'use strict';

function reportExportUrl(url, version, scope = 'body') {
  const target = new URL(url, window.location.origin);
  if (version) target.searchParams.set('version', String(version));
  target.searchParams.set('scope', scope === 'evidence' ? 'evidence' : 'body');
  return target.pathname + target.search;
}

window.QuickReportSources = (() => {
  let dispose;

  function element(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    return el;
  }

  function button(label, action, className = '') {
    const el = element('button', className, label);
    el.type = 'button';
    el.addEventListener('click', action);
    return el;
  }

  function enhancePlayerRefs(content) {
    const walker = document.createTreeWalker(content, NodeFilter.SHOW_TEXT);
    const nodes = [];
    let node;
    while ((node = walker.nextNode())) {
      if (node.data.includes('R') && !node.parentElement.closest('code,pre,a,button,script,style,.r-player-ref,.r-player-host,[data-review-only]')) {
        nodes.push(node);
      }
    }
    const refs = [];
    for (const text of nodes) {
      const fragment = document.createDocumentFragment();
      let start = 0;
      for (const match of text.data.matchAll(/(?<![A-Za-z0-9_/])R(\d+)(?![A-Za-z0-9_])/g)) {
        const label = match[0];
        // Review's text walkers skip button descendants. Project the original
        // light-DOM text into a native button so ranges stay in the report.
        const host = element('span', 'r-player-host', label);
        const ref = element('button', 'r-player-ref');
        ref.type = 'button';
        ref.dataset.playerRef = label;
        ref.title = '点击查看 ' + label + ' 玩家信息与原文';
        ref.part.add('ref');
        // Fallback keeps button.textContent identical. Only the assigned text is rendered.
        ref.append(element('slot', '', label));
        host.attachShadow({mode: 'open'}).append(ref);
        if (match.index > start) fragment.append(text.data.slice(start, match.index));
        fragment.append(host);
        start = match.index + label.length;
        refs.push(ref);
      }
      if (start) {
        if (start < text.length) fragment.append(text.data.slice(start));
        text.replaceWith(fragment);
      }
    }
    return refs;
  }

  async function request(url, options) {
    let response;
    try {
      response = await fetch(url, {cache: 'no-store', ...options});
    } catch {
      throw new Error('网络连接失败，请检查网络后重试');
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      throw new Error(typeof data?.detail === 'string' ? data.detail : '请求失败，请稍后重试');
    }
    return data;
  }

  const translationErrors = {
    call_timeout: '翻译超时，请重试',
    page_timeout: '翻译超时，请重试',
    model_error: '翻译服务出错，请重试',
    translation_unavailable: '翻译服务暂不可用，请稍后重试',
    input_budget_exceeded: '原文过长，超出单次翻译上限',
    cancelled: '翻译已取消，可重新翻译',
  };

  function mount(content, ctx) {
    dispose?.();
    dispose = null;
    const side = $('qa-side');
    const toolbar = $('btn-report-view-sources');
    const tabs = $('report-source-tabs');
    const playerTab = tabs.querySelector('[data-source-tab="player"]');
    const dossier = $('report-player-dossier');
    const all = $('report-all-sources');
    const list = $('report-source-list');
    const search = $('report-source-search');
    const question = $('report-source-question');
    const count = $('report-source-count');
    const more = $('btn-report-more-sources');
    const enabled = ctx?.reportMode === 'quick' && ctx.inputSnapshot?.report_engine === 'postwrite-v1';
    toolbar.hidden = tabs.hidden = !enabled;
    side.classList.toggle('has-source-tabs', enabled);
    side.classList.remove('is-reading-sources');
    playerTab.hidden = dossier.hidden = all.hidden = more.hidden = true;
    playerTab.textContent = '玩家档案';
    dossier.replaceChildren();
    list.replaceChildren();
    search.value = count.textContent = '';
    question.replaceChildren(new Option('全部题目', ''));
    if (!enabled) return;

    // Each render owns its requests, listeners and translations, even on a return to V1.
    const reportId = activeReportId();
    const view = state.viewMode;
    const version = activeVersionNumber(ctx);
    const scope = {version, history_id: view === 'history' ? reportId : ''};
    const base = '/api/report/' + encodeURIComponent(reportId) + '/sources';
    const canEdit = () => ctx.canEdit !== false && window.PlatformPermissions?.canUse('survey') !== false;
    const lifecycle = new AbortController();
    const {signal} = lifecycle;
    const current = () => !signal.aborted && view === state.viewMode && activeReportId() === reportId
      && activeReportCtx() === ctx && activeVersionNumber() === version;
    const translations = new Map();
    const refs = enhancePlayerRefs(content);
    const players = [...new Set(refs.map(ref => ref.dataset.playerRef))].slice(0, 6);
    // Locate wraps text in <mark> and later unwraps it. Rebind the selection
    // ranges when that replaces a reference's text node at a sentence boundary.
    const ranges = new MutationObserver(() => {
      if (current() && ctx.reportAudit) {
        decorateQuickAudit(ctx);
        window.PostwriteReview?.updateSelection(content);
      }
    });
    let recent = [], selected = '', bulkButton, bulkIds = [], draftPrefix = '';
    let playerRequest, pageRequest, timer, offset = 0, started = false;
    dispose = () => {
      clearTimeout(timer);
      ranges.disconnect();
      lifecycle.abort();
      playerRequest?.abort();
      pageRequest?.abort();
      removeDraftPrefix();
    };

    function selectTab(tab, reveal = true) {
      if (!current()) return;
      if (reveal && side.classList.contains('qa-side--collapsed')) $('btn-qa-collapse').click();
      side.classList.toggle('is-reading-sources', tab !== 'qa');
      dossier.hidden = tab !== 'player';
      all.hidden = tab !== 'all';
      tabs.querySelectorAll('button').forEach(el => el.setAttribute('aria-pressed', String(el.dataset.sourceTab === tab)));
      refs.forEach(ref => {
        const active = tab === 'player' && ref.dataset.playerRef === selected;
        ref.classList.toggle('is-active', active);
        ref.getRootNode().host.classList.toggle('is-active', active);
      });
      if (tab === 'all' && !started) loadPage();
    }

    function refreshTranslations() {
      side.querySelectorAll('[data-source-translation]').forEach(row => {
        const result = translations.get(row.dataset.sourceTranslation);
        const action = row.querySelector('button');
        const output = row.querySelector('p');
        action.hidden = !!result?.text;
        action.disabled = !!result?.pending;
        action.textContent = result?.pending ? '翻译中…' : result?.error ? '重新翻译' : '翻译此条';
        output.hidden = !result?.text && !result?.error;
        output.classList.toggle('source-error', !!result?.error);
        output.textContent = result?.error || (result?.text ? '译文 · ' + result.text : '');
      });
      if (bulkButton) {
        const pending = bulkIds.some(id => translations.get(id)?.pending);
        const done = bulkIds.every(id => translations.get(id)?.text);
        bulkButton.disabled = pending || done;
        bulkButton.textContent = pending ? '翻译中…' : done ? '译文已显示' : '一键翻译外语原文';
      }
    }

    async function translate(ids) {
      if (!current() || !canEdit()) return;
      const todo = ids.filter(id => !translations.get(id)?.text && !translations.get(id)?.pending);
      todo.forEach(id => translations.set(id, {pending: true}));
      refreshTranslations();
      // The existing endpoint accepts at most 50 answers in one request.
      for (let i = 0; i < todo.length && current(); i += 50) {
        const batch = todo.slice(i, i + 50);
        try {
          const data = await request(base + '/translate', {
            method: 'POST', headers: {'Content-Type': 'application/json'}, signal,
            body: JSON.stringify({...scope, response_ids: batch}),
          });
          if (!current()) return;
          if (data.version !== version) throw new Error('译文版本不匹配，请重试');
          const results = new Map(data.items.map(item => [item.response_id, item]));
          for (const id of batch) {
            const item = results.get(id);
            if (item?.translation_status === 'complete' && item.translation_zh) {
              translations.set(id, {text: item.translation_zh});
            } else {
              translations.set(id, {error: translationErrors[item?.translation_error] || '未能获得完整译文，请重试'});
            }
          }
        } catch (error) {
          if (!current()) return;
          batch.forEach(id => translations.set(id, {error: '翻译失败，' + error.message}));
        }
        refreshTranslations();
      }
    }

    function answerCard(item, showPlayer = false, allowTranslation = true) {
      const card = element('article', 'source-card');
      const header = element('div', 'source-row');
      if (showPlayer && item.player_label) {
        header.append(button(item.player_label, () => openPlayer(item.player_label), 'source-ref'));
      }
      header.append(element('strong', '', item.question), element('code', '', item.response_id));
      card.append(header, element('p', 'source-text', item.text));
      // As in the translation service, mixed text still needs translation.
      if (allowTranslation && canEdit() && item.response_id && /[^\P{L}\p{Script=Han}]/u.test(item.text)) {
        const row = element('div', 'source-translation');
        row.dataset.sourceTranslation = item.response_id;
        const output = element('p');
        output.setAttribute('role', 'status');
        row.append(button('翻译此条', () => translate([item.response_id])), output);
        card.append(row);
      }
      return card;
    }

    function removeDraftPrefix() {
      const input = $('qa-input');
      if (draftPrefix && input.value.startsWith(draftPrefix)) input.value = input.value.slice(draftPrefix.length);
      draftPrefix = '';
    }

    function askAbout(player) {
      const input = $('qa-input');
      if (input.disabled || !current() || !canEdit()) return;
      selectTab('qa');
      removeDraftPrefix();
      const prefix = '关于 ' + player.player_label + (player.source_id ? '（' + player.source_id + '）' : '') + '：';
      if (!input.value.startsWith(prefix)) {
        draftPrefix = prefix;
        input.value = prefix + input.value;
      }
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }

    function playerInfo(player) {
      const card = element('section', 'source-card');
      const title = element('div', 'source-row');
      title.append(element('strong', '', '玩家信息与账号 ID'));
      const ids = Object.entries(player.ids);
      if (ids.length) {
        title.append(button('复制 ID', async () => {
          try {
            await navigator.clipboard.writeText(ids.map(([key, value]) => key + '：' + value).join('\n'));
            showToast('账号 ID 已复制', 'success');
          } catch {
            showToast('无法复制，请手动选择账号 ID', 'error');
          }
        }));
      }
      const fields = element('dl');
      for (const [key, value] of [...ids, ...Object.entries(player.profile)]) {
        fields.append(element('dt', '', key), element('dd', '', value));
      }
      card.append(title, fields.children.length ? fields : element('p', '', '当前版本未记录额外账号或画像字段'));
      return card;
    }

    function renderPlayer(player) {
      const header = element('div', 'source-row');
      const identity = [player.source_id && '对应 ' + player.source_id,
        player.source_row && '原始数据第 ' + player.source_row + ' 行'].filter(Boolean).join(' · ');
      const ask = button('带入追问', () => askAbout(player));
      ask.disabled = !canEdit();
      if (ask.disabled) ask.title = $('qa-input').placeholder;
      header.append(element('b', 'source-badge', player.player_label), element('span', '', identity), ask);
      const switcher = element('div', 'source-switcher', '快速切换');
      for (const ref of [...new Set([...recent, ...players])].slice(0, 6)) {
        const choice = button(ref, () => openPlayer(ref), 'source-ref');
        choice.setAttribute('aria-pressed', String(ref === selected));
        switcher.append(choice);
      }
      const open = element('div', 'source-row');
      open.append(element('strong', '', '开放题原文 · ' + player.open_answers.length));
      const answers = player.open_answers.map(item => answerCard(item));
      bulkIds = answers.map(card => card.querySelector('[data-source-translation]')?.dataset.sourceTranslation).filter(Boolean);
      if (bulkIds.length) {
        bulkButton = button('一键翻译外语原文', () => translate(bulkIds));
        open.append(bulkButton);
      }
      if (!answers.length) answers.push(element('p', '', '当前版本未记录该玩家的开放题原文'));
      const details = element('details');
      details.append(element('summary', '', '客观题作答记录 · ' + player.objective_answers.length));
      for (const item of player.objective_answers) details.append(answerCard(item, false, false));
      if (!player.objective_answers.length) details.append(element('p', '', '当前版本未记录客观题作答'));
      dossier.replaceChildren(header, switcher, playerInfo(player), open, ...answers, details);
      refreshTranslations();
    }

    async function openPlayer(ref) {
      if (!current()) return;
      if (ref === selected) return selectTab('player');
      selected = ref;
      recent = [ref, ...recent.filter(item => item !== ref)].slice(0, 6);
      playerTab.hidden = false;
      playerTab.textContent = '玩家档案 ' + ref;
      selectTab('player');
      bulkButton = null;
      dossier.replaceChildren(element('p', '', '正在读取 ' + ref + ' 的冻结原文…'));
      dossier.scrollTop = 0;
      playerRequest?.abort();
      playerRequest = new AbortController();
      const {signal} = playerRequest;
      try {
        const player = await request(base + '/player/' + encodeURIComponent(ref) + '?' + new URLSearchParams(scope), {signal});
        if (!signal.aborted && current()) renderPlayer(player);
      } catch (error) {
        if (signal.aborted || !current()) return;
        dossier.replaceChildren(element('p', 'source-error', error.message),
          button('重新读取', () => { selected = ''; openPlayer(ref); }));
      }
    }

    async function loadPage() {
      if (!current()) return;
      started = true;
      pageRequest?.abort();
      pageRequest = new AbortController();
      const {signal} = pageRequest;
      const params = new URLSearchParams({...scope, q: search.value.trim(), question_key: question.value, offset, limit: 50});
      count.textContent = '正在读取原文…';
      more.hidden = true;
      try {
        const page = await request(base + '?' + params, {signal});
        if (signal.aborted || !current()) return;
        if (question.options.length === 1) {
          for (const item of page.questions) {
            question.add(new Option(item.question + '（' + item.count + '）', item.question_key));
          }
        }
        list.append(...page.items.map(item => answerCard(item, true)));
        refreshTranslations();
        offset += page.items.length;
        count.textContent = '本版本 ' + page.player_count + ' 位玩家 · 已显示 ' + offset + ' / ' + page.total + ' 条';
        if (!page.total) list.append(element('p', '', search.value || question.value ? '没有符合条件的原文' : '当前版本没有冻结原文'));
        more.hidden = offset >= page.total || !page.items.length;
        more.textContent = '加载更多';
      } catch (error) {
        if (signal.aborted || !current()) return;
        count.textContent = '原文读取失败，' + error.message;
        more.textContent = '重试';
        more.hidden = false;
      }
    }

    function filter(delay) {
      clearTimeout(timer);
      pageRequest?.abort();
      offset = 0;
      list.replaceChildren();
      all.scrollTop = 0;
      more.hidden = true;
      count.textContent = '正在搜索…';
      timer = setTimeout(loadPage, delay);
    }

    tabs.addEventListener('click', event => {
      const tab = event.target.closest('[data-source-tab]');
      if (tab) selectTab(tab.dataset.sourceTab);
    }, {signal});
    toolbar.addEventListener('click', () => selectTab('all'), {signal});
    for (const ref of refs) {
      const host = ref.getRootNode().host;
      ranges.observe(host, {childList: true});
      ref.addEventListener('click', event => {
        const selection = window.getSelection();
        if (event.detail && selection && !selection.isCollapsed && selection.containsNode(host, true)) return;
        openPlayer(ref.dataset.playerRef);
      }, {signal});
    }
    search.addEventListener('input', () => filter(280), {signal});
    question.addEventListener('change', () => filter(0), {signal});
    more.addEventListener('click', loadPage, {signal});
    selectTab('qa', false);
  }

  return {mount};
})();
