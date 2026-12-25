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

  // ATTACHMENT_RENDER_START
  function attachmentUrls(groups) {
    const urls = (Array.isArray(groups) ? groups : []).flatMap(group => Array.isArray(group?.urls) ? group.urls : []);
    return [...new Set(urls.filter(url => {
      if (typeof url !== 'string' || !/^https?:\/\//i.test(url)) return false;
      try { return !!new URL(url).hostname; } catch { return false; }
    }))];
  }

  async function copyAttachmentUrls(urls, card, trigger) {
    try {
      await navigator.clipboard.writeText(urls.join('\n'));
      trigger.textContent = '已复制';
    } catch {
      card.querySelector('.attachment-manual-copy')?.remove();
      const input = element('textarea', 'attachment-manual-copy');
      input.readOnly = true;
      input.value = urls.join('\n');
      input.setAttribute('aria-label', '自动复制不可用，请手动复制附件链接');
      card.append(input);
      input.select();
    }
  }

  function attachmentBlock(groups, standalone = false) {
    const urls = attachmentUrls(groups);
    if (!urls.length) return null;
    const card = element(standalone ? 'section' : 'div', standalone ? 'source-card attachment-card' : 'inline-att');
    const head = element('div', 'inline-att-head');
    head.append(element('strong', '', '相关附件 · ' + urls.length));
    if (urls.length > 1) {
      const all = button('复制全部', () => copyAttachmentUrls(urls, card, all), 'btn-xs');
      head.append(all);
    }
    const list = element('ul', 'att-list');
    urls.forEach((url, index) => {
      const item = element('li', 'att-item');
      const link = element('a', 'att-link');
      link.setAttribute('href', url);
      link.setAttribute('target', '_blank');
      link.setAttribute('rel', 'noopener noreferrer');
      link.setAttribute('title', url);
      link.append(element('span', 'att-tag', '附件 ' + (index + 1)), element('span', 'att-url', url));
      const copy = button('复制', () => copyAttachmentUrls([url], card, copy), 'btn-xs');
      item.append(link, copy);
      list.append(item);
    });
    card.append(head, list);
    return card;
  }
  // ATTACHMENT_RENDER_END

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

  function playerKey(label) {
    return (label || '').replace(/^[RP]0*(?=\d)/, 'R');
  }

  function distinctPlayers(labels) {
    // The dossier treats P00065, P65 and R65 as one player. Keep the first spelling.
    const players = new Map();
    for (const label of labels) {
      const key = playerKey(label);
      if (!players.has(key)) players.set(key, label);
    }
    return [...players.values()];
  }

  function enhancePlayerRefs(content) {
    const walker = document.createTreeWalker(content, NodeFilter.SHOW_TEXT);
    const nodes = [];
    let node;
    while ((node = walker.nextNode())) {
      if (/[RP]\d/.test(node.data) && !node.parentElement.closest('code,pre,a,button,script,style,.r-player-ref,.r-player-host,.r-cluster-host,[data-review-only]')) {
        nodes.push(node);
      }
    }
    const refs = [];
    // Slash can join player labels, but a standalone path like q1/R2 isn't a reference.
    const sequence = /(?<![A-Za-z0-9_/])[RP]\d+(?![A-Za-z0-9_])(?:\s*[、，,/和与及]\s*[RP]\d+(?![A-Za-z0-9_]))*/g;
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
        const tokens = [...match[0].matchAll(/[RP]\d+/g)];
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
    const tabs = $('report-source-tabs');
    const playerTab = tabs.querySelector('[data-source-tab="player"]');
    const dossier = $('report-player-dossier');
    const enabled = ctx?.reportMode === 'quick' && ctx.inputSnapshot?.report_engine === 'postwrite-v1';
    tabs.hidden = !enabled;
    side.classList.toggle('has-source-tabs', enabled);
    side.classList.remove('is-reading-sources');
    playerTab.hidden = dossier.hidden = true;
    playerTab.textContent = '玩家档案';
    dossier.replaceChildren();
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
    let playerRequest;
    dispose = () => {
      closePicker();
      ranges.disconnect();
      lifecycle.abort();
      playerRequest?.abort();
      removeDraftPrefix();
    };

    function selectTab(tab, reveal = true) {
      if (!current()) return;
      if (reveal && side.classList.contains('qa-side--collapsed')) $('btn-qa-collapse').click();
      side.classList.toggle('is-reading-sources', tab !== 'qa');
      dossier.hidden = tab !== 'player';
      tabs.querySelectorAll('button').forEach(el => el.setAttribute('aria-pressed', String(el.dataset.sourceTab === tab)));
      refs.forEach(entry => {
        const {ref, host} = entry;
        const active = tab === 'player' && (entry === group ||
          !!ref.dataset.playerRef && playerKey(ref.dataset.playerRef) === playerKey(selected));
        ref.classList.toggle('is-active', active);
        host.classList.toggle('is-active', active);
      });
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

    function rememberTranslation(item) {
      if (typeof item.translation_zh !== 'string' || !item.translation_zh.trim()) return false;
      translations.set(item.response_id, {text: item.translation_zh});
      return true;
    }

    function needsTranslation(id) {
      const result = translations.get(id);
      return !result?.text && !result?.pending;
    }

    function refreshTranslations() {
      playerBody.querySelectorAll('[data-source-translation]').forEach(card => {
        const result = translations.get(card.dataset.sourceTranslation);
        const body = card.querySelector('.source-text');
        const displayed = result?.text || card.querySelector('.orig-text').textContent;
        if (body.textContent !== displayed) body.textContent = displayed;
        card.querySelector('.orig-toggle').hidden = !result?.text || result.text === card.querySelector('.orig-text').textContent;

        const action = card.querySelector('button');
        if (!action) return;
        action.hidden = !!result?.text;
        action.disabled = !!result?.pending;
        action.textContent = result?.pending ? '翻译中…' : result?.error ? '重新翻译' : '翻译此条';
        const output = card.querySelector('.source-error');
        output.hidden = !result?.error;
        output.textContent = result?.error || '';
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
      const todo = [...new Set(ids)].filter(needsTranslation);
      todo.forEach(id => translations.set(id, {pending: true}));
      refreshTranslations();
      // The existing endpoint accepts at most 50 answers in one request.
      for (let i = 0; i < todo.length && current(); i += 50) {
        // Reopening a dossier can supply cached translations while a batch is in flight.
        const batch = todo.slice(i, i + 50).filter(id => translations.get(id)?.pending);
        if (!batch.length) continue;
        try {
          const data = await request(base + '/translate', {
            method: 'POST', headers: {'Content-Type': 'application/json'}, signal,
            body: JSON.stringify({...scope, response_ids: batch}),
          });
          if (!current()) return;
          if (data.version !== version) throw new Error('译文版本不匹配，请重试');
          const results = new Map(data.items.map(item => [item.response_id, item]));
          for (const id of batch) {
            if (!translations.get(id)?.pending) continue;
            const item = results.get(id);
            if (item?.translation_status === 'complete' && rememberTranslation(item)) continue;
            translations.set(id, {error: translationErrors[item?.translation_error] || '未能获得完整译文，请重试'});
          }
        } catch (error) {
          if (!current()) return;
          for (const id of batch) {
            if (translations.get(id)?.pending) translations.set(id, {error: '翻译失败，' + error.message});
          }
        }
        refreshTranslations();
      }
    }

    function translatedText(text, id, translated, tag = 'div') {
      text = String(text);
      const card = element(tag);
      card.append(element('span', 'source-text', text));
      // As in the translation service, mixed text still needs translation.
      if (id && /[^\P{L}\p{Script=Han}]/u.test(text)) {
        rememberTranslation({response_id: id, translation_zh: translated});
        card.dataset.sourceTranslation = id;
        const details = element('details', 'orig-toggle');
        details.append(element('summary', '', '查看外语原文'), element('p', 'orig-text', text));
        card.append(details);
        if (canEdit()) {
          const row = element('div', 'source-translation');
          const output = element('p', 'source-error');
          output.setAttribute('role', 'status');
          row.append(button('翻译此条', () => translate([id])), output);
          card.append(row);
        }
      }
      return card;
    }

    function answerCard(item, allowTranslation = true) {
      const card = element('article', 'source-card');
      const header = element('div', 'source-row');
      const question = translatedText(item.question, allowTranslation && item.question_response_id,
        item.question_translation_zh);
      question.className = 'source-question';
      header.append(question, element('code', '', item.response_id));
      card.append(header, translatedText(item.text, allowTranslation && item.response_id, item.translation_zh));
      const attachments = attachmentBlock(item.attachments);
      if (attachments) card.append(attachments);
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
      for (const [key, value] of ids) {
        fields.append(element('dt', '', key), element('dd', '', value));
      }
      const profile = player.profile_items ?? Object.entries(player.profile).map(([label, value]) => ({label, value}));
      for (const item of profile) {
        fields.append(translatedText(item.label, item.label_response_id, item.label_zh, 'dt'),
          translatedText(item.value, item.value_response_id, item.value_zh, 'dd'));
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
        choice.setAttribute('aria-pressed', String(playerKey(choice.textContent) === playerKey(selected)));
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
      if (!answers.length) answers.push(element('p', '', '当前版本未记录该玩家的开放题原文'));
      const details = element('details');
      details.append(element('summary', '', '客观题作答记录 · ' + player.objective_answers.length));
      for (const item of player.objective_answers) details.append(answerCard(item));
      if (!player.objective_answers.length) details.append(element('p', '', '当前版本未记录客观题作答'));
      const unattached = attachmentBlock(player.unattached_attachments, true);
      playerBody.replaceChildren(playerInfo(player), open, ...answers, ...(unattached ? [unattached] : []), details);
      bulkIds = [...new Set(Array.from(playerBody.querySelectorAll('[data-source-translation]'),
        card => card.dataset.sourceTranslation))];
      bulkButton = null;
      if (canEdit() && bulkIds.length) {
        bulkButton = button('一键翻译外语原文', () => translate(bulkIds));
        open.append(bulkButton);
      }
      refreshTranslations();
    }

    async function openPlayer(ref, nextGroup = null) {
      if (!current()) return;
      const samePlayer = playerKey(ref) === playerKey(selected);
      const groupChanged = group !== nextGroup;
      group = nextGroup;
      selected = ref;
      recent = distinctPlayers([ref, ...recent]).slice(0, 6);
      playerTab.hidden = false;
      playerTab.textContent = '玩家档案 ' + ref;
      selectTab('player');
      updateSwitcher(groupChanged);
      if (samePlayer) {
        // HTML export may have populated the cache since the last visit.
        if (playerRequest || !bulkIds.some(needsTranslation)) return;
      } else {
        dossier.scrollTop = 0;
        bulkButton = null;
        bulkIds = [];
        playerHeader.replaceChildren();
        playerBody.replaceChildren(element('p', '', '正在读取 ' + ref + ' 的冻结原文…'));
      }
      playerRequest?.abort();
      playerRequest = new AbortController();
      const {signal} = playerRequest;
      try {
        const player = await request(base + '/player/' + encodeURIComponent(ref) + '?' + new URLSearchParams(scope), {signal});
        if (signal.aborted || !current()) return;
        renderPlayer(player);
        if (canEdit()) void translate(bulkIds);
      } catch (error) {
        if (signal.aborted || !current() || samePlayer) return;
        playerBody.replaceChildren(element('p', 'source-error', error.message),
          button('重新读取', () => { selected = ''; openPlayer(ref, group); }));
      } finally {
        if (!signal.aborted) playerRequest = null;
      }
    }

    tabs.addEventListener('click', event => {
      const tab = event.target.closest('[data-source-tab]');
      if (tab === playerTab && dossier.hidden && selected) openPlayer(selected, group);
      else if (tab) selectTab(tab.dataset.sourceTab);
    }, {signal});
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
    selectTab('qa', false);
  }

  return {mount};
})();
