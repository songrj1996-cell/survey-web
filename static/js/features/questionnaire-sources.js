(() => {
  'use strict';

  const CAPABILITIES_ENDPOINT = '/api/questionnaire-sources/capabilities';
  const FAMILIES_ENDPOINT = '/api/questionnaire-sources/google-forms/families';
  const MAX_VARIANTS = 10;
  const state = {
    variants: [{ language: '', form_url: '' }],
    summary: null,
    busy: false,
    catalogBusy: false,
  };

  const el = (tag, className = '', text = '') => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };

  function structuredError(status, payload) {
    const detail = payload && typeof payload.detail === 'object'
      ? payload.detail
      : null;
    const message = detail?.message
      || (typeof payload?.detail === 'string' ? payload.detail : '')
      || `请求失败（HTTP ${status}）`;
    const error = new Error(message);
    error.status = status;
    error.code = typeof detail?.code === 'string' ? detail.code : '';
    return error;
  }

  async function requestJson(url, options = {}) {
    const response = await fetch(url, {
      credentials: 'same-origin',
      ...options,
    });
    let payload = null;
    try {
      payload = await response.json();
    } catch (_) {
      payload = null;
    }
    if (!response.ok) throw structuredError(response.status, payload);
    return payload;
  }

  function parseEditLink(value) {
    const raw = String(value || '').trim();
    let parsed;
    try {
      parsed = new URL(raw);
    } catch (_) {
      throw new Error('请输入完整的 Google Forms 编辑链接');
    }
    if (
      parsed.protocol !== 'https:'
      || parsed.hostname !== 'docs.google.com'
      || !/^\/forms\/d\/[A-Za-z0-9_-]+\/edit\/?$/.test(parsed.pathname)
    ) {
      throw new Error('仅支持 https://docs.google.com/forms/d/.../edit 编辑链接');
    }
    return parsed.pathname.split('/')[3];
  }

  function errorText(error) {
    const message = error instanceof Error ? error.message : '请求失败';
    return error?.code ? `${message}（${error.code}）` : message;
  }

  function setStatus(message, kind = '') {
    const host = document.getElementById('qsrc-status');
    if (!host) return;
    host.textContent = message;
    host.className = `qsrc-status${kind ? ` qsrc-status--${kind}` : ''}`;
  }

  function validate() {
    const title = String(document.getElementById('qsrc-title')?.value || '').trim();
    if (!title) throw new Error('请填写调研项目名称');
    if (state.variants.length < 1 || state.variants.length > MAX_VARIANTS) {
      throw new Error('请添加 1–10 个 Google Forms 版本');
    }
    const languages = new Set();
    const formIds = new Set();
    const variants = state.variants.map(item => {
      const language = String(item.language || '').trim().toLowerCase();
      const formUrl = String(item.form_url || '').trim();
      if (!/^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$/.test(language)) {
        throw new Error('语言代码请使用 en、id、zh-cn 这类格式');
      }
      if (languages.has(language)) throw new Error('同一项目不能重复填写语言代码');
      languages.add(language);
      const formId = parseEditLink(formUrl);
      if (formIds.has(formId)) throw new Error('同一 Google Form 不能重复添加');
      formIds.add(formId);
      return { language, form_url: formUrl };
    });
    return { title, variants };
  }

  function renderVariants() {
    const host = document.getElementById('qsrc-variants');
    if (!host) return;
    host.replaceChildren();
    state.variants.forEach((item, index) => {
      const row = el('div', 'qsrc-variant');
      const languageLabel = el('label', 'qsrc-field');
      languageLabel.appendChild(el('span', 'qsrc-field__label', `语言 ${index + 1}`));
      const language = document.createElement('input');
      language.type = 'text';
      language.maxLength = 35;
      language.placeholder = index === 0 ? '例如 en' : '例如 id';
      language.value = item.language;
      language.dataset.qsrcField = 'language';
      language.dataset.qsrcIndex = String(index);
      languageLabel.appendChild(language);

      const linkLabel = el('label', 'qsrc-field qsrc-field--link');
      linkLabel.appendChild(el('span', 'qsrc-field__label', 'Google Forms 编辑链接'));
      const link = document.createElement('input');
      link.type = 'url';
      link.maxLength = 2048;
      link.placeholder = 'https://docs.google.com/forms/d/.../edit';
      link.value = item.form_url;
      link.dataset.qsrcField = 'form_url';
      link.dataset.qsrcIndex = String(index);
      linkLabel.appendChild(link);

      const remove = el('button', 'qsrc-remove', '移除');
      remove.type = 'button';
      remove.disabled = state.variants.length <= 1 || state.busy;
      remove.setAttribute('aria-label', `移除语言版本 ${index + 1}`);
      remove.addEventListener('click', () => {
        if (state.variants.length <= 1) return;
        state.variants.splice(index, 1);
        state.summary = null;
        renderVariants();
        renderSummary();
      });
      row.append(languageLabel, linkLabel, remove);
      host.appendChild(row);
    });
    host.querySelectorAll('input').forEach(input => {
      input.disabled = state.busy;
      input.addEventListener('input', event => {
        const index = Number(event.target.dataset.qsrcIndex);
        const field = event.target.dataset.qsrcField;
        if (state.variants[index] && (field === 'language' || field === 'form_url')) {
          state.variants[index][field] = event.target.value;
          state.summary = null;
          renderSummary();
        }
      });
    });
    const add = document.getElementById('qsrc-add-variant');
    if (add) {
      add.disabled = state.busy || state.variants.length >= MAX_VARIANTS;
      add.textContent = state.variants.length >= MAX_VARIANTS
        ? '已达到 10 个版本上限'
        : `添加语言版本（${state.variants.length}/10）`;
    }
  }

  function renderDiagnosticSection(items, blocking, guide) {
    const kind = blocking ? 'blocking' : 'notice';
    const section = el('section', `qsrc-diagnostic-section qsrc-diagnostic-section--${kind}`);
    section.appendChild(el(
      'h4',
      'qsrc-diagnostic-section__title',
      blocking ? '需先处理的阻断问题' : '已自动处理的差异提醒（不影响继续）',
    ));
    const list = el('ul', 'qsrc-diagnostics');
    items.forEach(item => {
      const entry = el('li');
      const header = el('div', 'qsrc-diagnostic__header');
      const tone = blocking ? 'blocking' : item.severity === 'info' ? 'info' : 'notice';
      const label = { blocking: '阻断', info: '说明', notice: '提醒' }[tone];
      header.append(
        el('span', `qsrc-diagnostic__label qsrc-diagnostic__label--${tone}`, label),
        el('span', 'qsrc-diagnostic__language', item.language || '未记录语言'),
      );
      if (item.question_title) {
        header.appendChild(el('strong', 'qsrc-diagnostic__question', `题目「${item.question_title}」`));
      }
      const message = el('p', 'qsrc-diagnostic__message', item.message || item.code || '结构差异');
      if (item.related_question_title && item.related_question_title !== item.question_title) {
        message.appendChild(el('span', 'qsrc-diagnostic__related', `对应题目「${item.related_question_title}」`));
      }
      entry.append(header, message);
      list.appendChild(entry);
    });
    if (items.length) section.appendChild(list);
    section.appendChild(el('p', 'qsrc-diagnostic__guide', guide));
    return section;
  }

  function renderSummary() {
    const host = document.getElementById('qsrc-summary');
    if (!host) return;
    host.replaceChildren();
    const continueActions = document.getElementById('qe-link-continue');
    if (continueActions) {
      continueActions.replaceChildren();
      continueActions.hidden = true;
    }
    const summary = state.summary;
    if (!summary) {
      host.hidden = true;
      return;
    }
    host.hidden = false;
    const diagnostics = Array.isArray(summary.diagnostics) ? summary.diagnostics : [];
    const blockingItems = diagnostics.filter(item => item.blocking === true);
    const noticeItems = diagnostics.filter(item => item.blocking !== true);
    const hasBlocking = blockingItems.length > 0 || summary.status !== 'ready';
    const isBusy = state.busy || state.catalogBusy;
    const hasOneSidedQuestions = noticeItems.some(item =>
      item.code === 'variant_only_question_merged' || item.code === 'core_question_missing_in_variant'
    );
    let title = '结构检查通过';
    if (hasBlocking) {
      title = '结构存在阻断差异，暂不能开始分析';
    } else if (hasOneSidedQuestions) {
      title = '结构检查通过（存在单边差异提醒）';
    } else if (noticeItems.length) {
      title = '结构检查通过（有结构提醒）';
    }
    const badge = hasBlocking ? '已阻断' : noticeItems.length ? '可继续' : '已通过';
    const badgeTone = hasBlocking ? 'blocked' : 'passed';
    const header = el('div', 'qsrc-summary__header');
    const heading = el('div', 'qsrc-summary__heading');
    const headingLine = el('div', 'qsrc-summary__heading-line');
    headingLine.append(
      el('span', `qsrc-summary__badge qsrc-summary__badge--${badgeTone}`, badge),
      el('h3', 'qsrc-summary__title', title),
    );
    heading.append(
      headingLine,
      el(
        'p',
        'qsrc-summary__meta',
        `${summary.variant_count} 个版本 · ${(summary.languages || []).join(' / ')}`
        + ` · ${summary.canonical_question_count} 道规范题`,
      ),
    );
    const blockingCount = summary.blocking_issue_count ?? blockingItems.length;
    const noticeCount = summary.warning_count ?? noticeItems.length;
    const count = hasBlocking || noticeItems.length
      ? `${blockingCount} 阻断 · ${noticeCount} 提醒`
      : '无差异';
    header.append(heading, el('span', 'qsrc-summary__count', count));
    host.appendChild(header);

    if (hasBlocking) {
      host.appendChild(renderDiagnosticSection(
        blockingItems,
        true,
        '请先在对应 Google Form 中核对或调整题目，保存后点击下方「刷新结构」重新检查。',
      ));
    }
    if (noticeItems.length) {
      let guide = '可点击下方按钮进入「数据确认」，核对合并后的列和回答。';
      if (hasBlocking) {
        guide = '解决阻断问题后，可进入「数据确认」核对合并结果。';
      } else if (hasOneSidedQuestions) {
        guide = '单边差异题已自动留空合并，可进入「数据确认」按需勾选或取消勾选。';
      }
      host.appendChild(renderDiagnosticSection(noticeItems, false, guide));
    }

    const footer = el('div', 'qsrc-summary__footer');
    const actions = el('div', 'qsrc-summary__actions');
    if (hasBlocking) {
      const refresh = el('button', 'btn btn--ghost', state.catalogBusy ? '正在刷新…' : '刷新结构');
      refresh.type = 'button';
      refresh.disabled = isBusy;
      refresh.addEventListener('click', () => refreshFamily(summary.family_id));
      actions.appendChild(refresh);
    }
    const start = el('button', 'btn btn--primary', '读取最新回答并进入数据确认');
    start.type = 'button';
    start.disabled = hasBlocking || isBusy;
    start.addEventListener('click', () => startAnalysis(summary.family_id));
    if (continueActions && !hasBlocking) {
      continueActions.appendChild(start);
      continueActions.hidden = false;
    } else {
      actions.appendChild(start);
    }
    footer.append(
      el(
        'p',
        'qsrc-note',
        '开始分析后会读取最新回答。每个 Form 内按 responseId 防止 API 重复读取，不做跨 Form 的回答内容去重。',
      ),
      actions,
    );
    host.appendChild(footer);
  }

  async function createFamily() {
    if (state.busy || window.surveySessionIngress?.isLocked()) return;
    let payload;
    try {
      payload = validate();
    } catch (error) {
      setStatus(errorText(error), 'error');
      return;
    }
    state.busy = true;
    window.surveySessionIngress?.setSourceBusy(true);
    renderVariants();
    renderSummary();
    setStatus('正在只读读取各语言 Form，并建立统一题目映射…', 'loading');
    try {
      state.summary = await requestJson(FAMILIES_ENDPOINT, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      setStatus(
        state.summary.status === 'ready'
          ? '项目已保存，可以读取回答并开始分析。'
          : '项目已保存，但结构差异需要先处理。',
        state.summary.status === 'ready' ? 'success' : 'warning',
      );
      await loadCatalog();
    } catch (error) {
      setStatus(errorText(error), 'error');
    } finally {
      state.busy = false;
      window.surveySessionIngress?.setSourceBusy(false);
      renderVariants();
      renderSummary();
    }
  }

  async function startAnalysis(familyId) {
    if (!familyId || state.busy || window.surveySessionIngress?.isLocked()) return;
    state.busy = true;
    window.surveySessionIngress?.setSourceBusy(true);
    renderVariants();
    renderSummary();
    setStatus('正在分页读取回答，并创建统一分析会话…', 'loading');
    try {
      const session = await requestJson(
        `${FAMILIES_ENDPOINT}/${encodeURIComponent(familyId)}/analysis-sessions`,
        { method: 'POST' },
      );
      const ingress = window.surveySessionIngress;
      if (!ingress || typeof ingress.acceptGoogleFormsFamilySession !== 'function') {
        throw new Error('问卷分析入口尚未就绪');
      }
      await ingress.acceptGoogleFormsFamilySession(session);
      setStatus('统一分析会话已创建。', 'success');
    } catch (error) {
      setStatus(errorText(error), 'error');
    } finally {
      state.busy = false;
      window.surveySessionIngress?.setSourceBusy(false);
      renderVariants();
      renderSummary();
    }
  }

  async function refreshFamily(familyId) {
    if (!familyId || state.catalogBusy || state.busy || window.surveySessionIngress?.isLocked()) return;
    state.catalogBusy = true;
    window.surveySessionIngress?.setSourceBusy(true);
    renderSummary();
    setStatus('正在刷新已保存项目的问卷结构…', 'loading');
    try {
      state.summary = await requestJson(
        `${FAMILIES_ENDPOINT}/${encodeURIComponent(familyId)}/refresh`,
        { method: 'POST' },
      );
      renderSummary();
      await loadCatalog();
      setStatus('项目结构已刷新。', 'success');
    } catch (error) {
      setStatus(errorText(error), 'error');
    } finally {
      state.catalogBusy = false;
      window.surveySessionIngress?.setSourceBusy(false);
      renderSummary();
    }
  }

  function renderCatalog(items) {
    const host = document.getElementById('qsrc-catalog-list');
    if (!host) return;
    host.replaceChildren();
    if (!items.length) {
      host.appendChild(el('p', 'qsrc-empty', '还没有已保存的 Google Forms 调研项目。'));
      return;
    }
    items.forEach(item => {
      const card = el('article', 'qsrc-project');
      const body = el('div', 'qsrc-project__body');
      body.append(
        el('strong', 'qsrc-project__title', item.title || '未命名项目'),
        el(
          'span',
          'qsrc-project__meta',
          `${(item.languages || []).join(' / ')} · ${item.variant_count} 个版本`
          + ` · ${item.canonical_question_count} 道规范题`,
        ),
      );
      const actions = el('div', 'qsrc-project__actions');
      const refresh = el('button', 'btn btn--ghost', '刷新结构');
      refresh.type = 'button';
      refresh.addEventListener('click', () => refreshFamily(item.family_id));
      const start = el('button', 'btn btn--primary', '继续分析');
      start.type = 'button';
      start.disabled = item.status !== 'ready';
      start.addEventListener('click', () => startAnalysis(item.family_id));
      actions.append(refresh, start);
      card.append(body, actions);
      host.appendChild(card);
    });
  }

  async function loadCatalog() {
    const host = document.getElementById('qsrc-catalog-list');
    if (host) host.replaceChildren(el('p', 'qsrc-empty', '正在读取已保存项目…'));
    try {
      const payload = await requestJson(`${FAMILIES_ENDPOINT}?limit=20`);
      renderCatalog(Array.isArray(payload?.items) ? payload.items : []);
    } catch (error) {
      if (host) {
        host.replaceChildren(el('p', 'qsrc-empty qsrc-empty--error', errorText(error)));
      }
    }
  }

  function buildPanel() {
    const mount = document.getElementById('survey-google-upload');
    if (!mount) return null;

    const panel = el('section', 'qsrc-panel');
    panel.id = 'qsrc-google-family';
    panel.hidden = true;
    panel.setAttribute('aria-labelledby', 'qsrc-title-heading');

    const heading = el('div', 'qsrc-heading');
    const headingText = el('div');
    const h2 = el('h2', 'qsrc-heading__title', '直接连接多语言 Google Forms');
    h2.id = 'qsrc-title-heading';
    headingText.append(
      h2,
      el(
        'p',
        'qsrc-heading__desc',
        '支持 1–10 个语言版本；服务账号需获得每份问卷的编辑权限。读取回答后进入数据确认。',
      ),
    );
    heading.appendChild(headingText);

    const titleLabel = el('label', 'qsrc-field');
    titleLabel.appendChild(el('span', 'qsrc-field__label', '调研项目名称'));
    const titleInput = document.createElement('input');
    titleInput.id = 'qsrc-title';
    titleInput.maxLength = 200;
    titleInput.placeholder = '例如：Chat Lobby 多语言调研';
    titleLabel.appendChild(titleInput);

    const variants = el('div', 'qsrc-variants');
    variants.id = 'qsrc-variants';

    const controls = el('div', 'qsrc-controls');
    const add = el('button', 'btn btn--ghost', '添加语言版本（1/10）');
    add.id = 'qsrc-add-variant';
    add.type = 'button';
    add.addEventListener('click', () => {
      if (state.variants.length >= MAX_VARIANTS) return;
      state.variants.push({ language: '', form_url: '' });
      state.summary = null;
      renderVariants();
      renderSummary();
    });
    const save = el('button', 'btn btn--primary', '检查结构并保存项目');
    save.id = 'qsrc-save-family';
    save.type = 'button';
    save.addEventListener('click', createFamily);
    controls.append(add, save);

    const status = el('div', 'qsrc-status');
    status.id = 'qsrc-status';
    status.setAttribute('aria-live', 'polite');

    const summary = el('section', 'qsrc-summary');
    summary.id = 'qsrc-summary';
    summary.hidden = true;

    const catalog = el('details', 'qsrc-catalog');
    catalog.open = false;
    catalog.append(
      el('summary', 'qsrc-catalog__title', '已保存调研项目'),
      Object.assign(el('div', 'qsrc-catalog__list'), { id: 'qsrc-catalog-list' }),
    );

    panel.append(heading, titleLabel, variants, controls, status, summary, catalog);
    mount.appendChild(panel);
    renderVariants();
    return panel;
  }

  async function initialize() {
    const panel = buildPanel();
    if (!panel) return;
    try {
      const capabilities = await requestJson(CAPABILITIES_ENDPOINT);
      if (
        capabilities?.google_forms_connection !== true
        || capabilities?.google_forms_unified_analysis !== true
      ) {
        document.getElementById('qe-link-status').textContent = 'Google Form Link 仍在适配中，当前环境未开放连接。请使用上传本地文件。';
        window.surveySessionIngress?.setGoogleLinkAvailable(false);
        return;
      }
      panel.hidden = false;
      document.getElementById('qe-link-status').textContent = '系统会检查问卷和回答的读取权限。读取失败时可改用上传本地文件。';
      window.surveySessionIngress?.setGoogleLinkAvailable(true);
      await loadCatalog();
    } catch (error) {
      panel.hidden = true;
      document.getElementById('qe-link-status').textContent = error.status === 404
        ? 'Google Form Link 仍在适配中，当前环境未开放连接。请使用上传本地文件。'
        : '暂时无法检查连接权限：' + errorText(error) + '。请先登录并确认权限，或改用上传本地文件。';
      window.surveySessionIngress?.setGoogleLinkAvailable(false);
    }
  }

  initialize();
})();
