// Versioned report export links and quick-report sources.
'use strict';

function reportExportUrl(url, version, scope = 'body') {
  const target = new URL(url, window.location.origin);
  if (version) target.searchParams.set('version', String(version));
  // Interactive HTML has a fixed scope: the body and its referenced players.
  if (scope !== null) target.searchParams.set('scope', scope === 'evidence' ? 'evidence' : 'body');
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

  function playerRef(original, labels, wrapped) {
    const cluster = labels.length > 1;
    // Review walks the light DOM, ignoring button descendants. Keep the exact
    // source there and project it through the button, including any locate marks.
    const host = element('span', cluster ? 'r-cluster-host' : 'r-player-host', original);
    const ref = element('button', cluster ? 'r-cluster-pill' : 'r-player-ref');
    ref.type = 'button';
    const slot = element('slot');
    if (cluster) {
      const label = element('span', '', wrapped ? labels.length + '位玩家 ▾' : labels[0] + ' 等' + labels.length + '人 ▾');
      ref.title = '包含：' + labels.join('、') + '（点击选择玩家或右侧连看全部）';
      ref.setAttribute('aria-label', label.textContent);
      ref.setAttribute('aria-haspopup', 'dialog');
      ref.setAttribute('aria-expanded', 'false');
      ref.part.add('pill');
      label.part.add('label');
      slot.part.add('original');
      ref.append(label, slot);
    } else {
      ref.dataset.playerRef = original;
      ref.title = '点击查看 ' + original + ' 玩家信息与原文';
      ref.part.add('ref');
      slot.textContent = original;
      ref.append(slot);
    }
    host.attachShadow({mode: 'open'}).append(ref);
    return {host, ref, labels};
  }

  function distinctPlayers(labels) {
    // The dossier treats R01 and R1 as the same player. Keep the first spelling.
    const players = new Map();
    for (const label of labels) {
      const key = label.replace(/^R0+(?=\d)/, 'R');
      if (!players.has(key)) players.set(key, label);
    }
    return [...players.values()];
  }

  function enhancePlayerRefs(content) {
    const walker = document.createTreeWalker(content, NodeFilter.SHOW_TEXT);
    const nodes = [];
    let node;
    while ((node = walker.nextNode())) {
      if (node.data.includes('R') && !node.parentElement.closest('code,pre,a,button,script,style,.r-player-ref,.r-player-host,.r-cluster-host,[data-review-only]')) {
        nodes.push(node);
      }
    }
    const refs = [];
    // Slash can join player labels, but a standalone path like q1/R2 isn't a reference.
    const sequence = /(?<![A-Za-z0-9_/])R\d+(?![A-Za-z0-9_])(?:\s*[、，,/和与及]\s*R\d+(?![A-Za-z0-9_]))*/g;
    for (const text of nodes) {
      const fragment = document.createDocumentFragment();
      let start = 0;
      function append(from, to, labels, wrapped = false) {
        if (from > start) fragment.append(text.data.slice(start, from));
        const entry = playerRef(text.data.slice(from, to), labels, wrapped);
        fragment.append(entry.host);
        refs.push(entry);
        start = to;
      }
      for (const match of text.data.matchAll(sequence)) {
        const tokens = [...match[0].matchAll(/R\d+/g)];
        const labels = distinctPlayers(tokens.map(token => token[0]));
        if (labels.length < 3) {
          for (const token of tokens) {
            const from = match.index + token.index;
            append(from, from + token[0].length, [token[0]]);
          }
          continue;
        }
        const end = match.index + match[0].length;
        const left = text.data.slice(start, match.index).match(/[（(]\s*$/);
        const right = left && text.data.slice(end).match(/^\s*(?:等\s*)?[）)]/);
        if (right) append(match.index - left[0].length, end + right[0].length, labels, true);
        else append(match.index, end, labels);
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
    const players = distinctPlayers(refs.flatMap(entry => entry.labels)).slice(0, 6);
    // Locate wraps text in <mark> and later unwraps it. Rebind the selection
    // ranges when that replaces a reference's text node at a sentence boundary.
    const ranges = new MutationObserver(() => {
      if (current() && ctx.reportAudit) {
        decorateQuickAudit(ctx);
        window.PostwriteReview?.updateSelection(content);
      }
    });
    let recent = [], selected = '', bulkButton, bulkIds = [], draftPrefix = '';
    let group = null, picker = null;
    let playerRequest, pageRequest, timer, offset = 0, started = false;
    dispose = () => {
      clearTimeout(timer);
      closePicker();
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
      refs.forEach(entry => {
        const {ref, host} = entry;
        const active = tab === 'player' && (entry === group || ref.dataset.playerRef === selected);
        ref.classList.toggle('is-active', active);
        host.classList.toggle('is-active', active);
      });
      if (tab === 'all' && !started) loadPage();
    }

    function closePicker(restoreFocus = false) {
      if (!picker) return;
      const {entry, panel} = picker;
      picker = null;
      panel.remove();
      entry.ref.setAttribute('aria-expanded', 'false');
      entry.host.classList.remove('is-open');
      if (restoreFocus) entry.ref.focus({preventScroll: true});
    }

    function placePicker() {
      if (!picker) return;
      const {entry, panel} = picker;
      const rect = entry.ref.getBoundingClientRect();
      const {clientWidth: width, clientHeight: height} = document.documentElement;
      if (!current() || !rect.width || rect.bottom < 0 || rect.top > height) return closePicker();
      const above = rect.top - 14, below = height - rect.bottom - 14;
      panel.style.maxHeight = Math.max(above, below) + 'px';
      const top = below >= panel.offsetHeight ? rect.bottom + 6 : rect.top - 6 - panel.offsetHeight;
      panel.style.top = Math.max(8, top) + 'px';
      panel.style.left = Math.max(8, Math.min(rect.left, width - panel.offsetWidth - 8)) + 'px';
    }

    function togglePicker(entry) {
      const same = picker?.entry === entry;
      closePicker();
      if (same || !current()) return;
      const {labels, host, ref} = entry;
      const choose = label => {
        closePicker(true);
        openPlayer(label, entry);
      };
      const panel = element('div', 'r-cluster-popover');
      const title = '本处引用 ' + labels.length + ' 位玩家';
      panel.setAttribute('role', 'dialog');
      panel.setAttribute('aria-label', title);
      const head = element('div', 'r-cluster-head');
      const allPlayers = button('右侧连看全部', () => choose(labels[0]));
      head.append(element('span', '', title), allPlayers);
      const chips = element('div', 'r-cluster-chips');
      for (const label of labels) chips.append(button(label, () => choose(label), 'source-ref'));
      panel.append(head, chips);
      picker = {entry, panel};
      host.classList.add('is-open');
      ref.setAttribute('aria-expanded', 'true');
      document.body.append(panel);
      placePicker();
      allPlayers.focus({preventScroll: true});
    }

    document.addEventListener('click', event => {
      if (picker && !picker.panel.contains(event.target) && !event.composedPath().includes(picker.entry.host)) closePicker();
    }, {capture: true, signal});
    document.addEventListener('keydown', event => {
      if (picker && event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        closePicker(true);
      }
    }, {capture: true, signal});
    window.addEventListener('resize', placePicker, {signal});
    document.addEventListener('scroll', event => {
      if (picker && !picker.panel.contains(event.target)) placePicker();
    }, {capture: true, signal});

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

    // Keep the whole group navigable even while an individual dossier loads or fails.
    const groupBar = element('div', 'source-group');
    const position = element('span');
    const step = delta => openPlayer(group.labels[group.labels.indexOf(selected) + delta], group);
    const previous = button('上一位', () => step(-1));
    const next = button('下一位', () => step(1));
    const pager = element('div', 'source-row');
    pager.append(position, previous, next);
    const switcher = element('div', 'source-switcher');
    const playerHeader = element('div', 'source-row');
    const playerBody = element('div');
    groupBar.append(pager);
    dossier.append(playerHeader, playerBody);

    function updateSwitcher(groupChanged) {
      if (groupChanged || !group) {
        switcher.replaceChildren(group ? '' : '快速切换');
        const labels = group ? group.labels : distinctPlayers([...recent, ...players]).slice(0, 6);
        for (const label of labels) {
          switcher.append(button(label, () => openPlayer(label, group), 'source-ref'));
        }
        if (group) {
          groupBar.append(switcher);
          dossier.prepend(groupBar);
        } else {
          groupBar.remove();
          playerHeader.after(switcher);
        }
      }
      for (const choice of switcher.children) {
        choice.setAttribute('aria-pressed', String(choice.textContent === selected));
      }
      if (group) {
        const index = group.labels.indexOf(selected);
        position.textContent = '本组 ' + (index + 1) + ' / ' + group.labels.length + ' 位';
        previous.disabled = index === 0;
        next.disabled = index === group.labels.length - 1;
        const chip = switcher.children[index];
        if (chip.offsetTop < switcher.scrollTop || chip.offsetTop + chip.offsetHeight > switcher.scrollTop + switcher.clientHeight) {
          switcher.scrollTop = chip.offsetTop;
        }
      }
    }

    function renderPlayer(player) {
      const identity = [player.source_id && '对应 ' + player.source_id,
        player.source_row && '原始数据第 ' + player.source_row + ' 行'].filter(Boolean).join(' · ');
      const ask = button('带入追问', () => askAbout(player));
      ask.disabled = !canEdit();
      if (ask.disabled) ask.title = $('qa-input').placeholder;
      playerHeader.replaceChildren(element('b', 'source-badge', player.player_label), element('span', '', identity), ask);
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
      playerBody.replaceChildren(playerInfo(player), open, ...answers, details);
      refreshTranslations();
    }

    async function openPlayer(ref, nextGroup = null) {
      if (!current()) return;
      const samePlayer = ref === selected;
      const groupChanged = group !== nextGroup;
      group = nextGroup;
      selected = ref;
      recent = distinctPlayers([ref, ...recent]).slice(0, 6);
      playerTab.hidden = false;
      playerTab.textContent = '玩家档案 ' + ref;
      selectTab('player');
      updateSwitcher(groupChanged);
      dossier.scrollTop = 0;
      if (samePlayer) return;
      bulkButton = null;
      playerHeader.replaceChildren();
      playerBody.replaceChildren(element('p', '', '正在读取 ' + ref + ' 的冻结原文…'));
      playerRequest?.abort();
      playerRequest = new AbortController();
      const {signal} = playerRequest;
      try {
        const player = await request(base + '/player/' + encodeURIComponent(ref) + '?' + new URLSearchParams(scope), {signal});
        if (!signal.aborted && current()) renderPlayer(player);
      } catch (error) {
        if (signal.aborted || !current()) return;
        playerBody.replaceChildren(element('p', 'source-error', error.message),
          button('重新读取', () => { selected = ''; openPlayer(ref, group); }));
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
    for (const entry of refs) {
      const {host, ref} = entry;
      ranges.observe(host, {childList: true});
      let press;
      ref.addEventListener('pointerdown', event => { press = event; }, {signal});
      ref.addEventListener('click', event => {
        const selection = window.getSelection();
        if (event.detail && press && Math.hypot(event.clientX - press.clientX, event.clientY - press.clientY) > 5) return;
        if (event.detail && selection && !selection.isCollapsed && selection.containsNode(host, true)) return;
        if (entry.labels.length > 1) togglePicker(entry);
        else openPlayer(ref.dataset.playerRef);
      }, {signal});
    }
    search.addEventListener('input', () => filter(280), {signal});
    question.addEventListener('change', () => filter(0), {signal});
    more.addEventListener('click', loadPage, {signal});
    selectTab('qa', false);
  }

  return {mount};
})();
