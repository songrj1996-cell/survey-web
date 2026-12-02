(() => {
  'use strict';

  const CAPABILITIES_ENDPOINT = '/api/questionnaire-sources/capabilities';
  const FAMILIES_ENDPOINT = '/api/questionnaire-sources/google-forms/families';
  const MAX_VARIANTS = 10;
  const state = {
    variants: [{ source_label: '', form_url: '' }],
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
    error.summary = detail?.summary;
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
    return error instanceof Error ? error.message : '请求失败';
  }

  function setStatus(message, kind = '') {
    const host = document.getElementById('qsrc-status');
    if (!host) return;
    host.textContent = message;
    host.className = `qsrc-status${kind ? ` qsrc-status--${kind}` : ''}`;
  }

  function clearSummary() {
    state.summary = null;
    setStatus('');
    renderSummary();
  }

  function validate() {
    const title = String(document.getElementById('qsrc-title')?.value || '').trim();
    if (!title) throw new Error('请填写调研项目名称');
    if (state.variants.length < 1 || state.variants.length > MAX_VARIANTS) {
      throw new Error('请添加 1–10 个 Google Forms 编辑链接');
    }
    const formIds = new Set();
    const variants = state.variants.map(item => {
      const sourceLabel = item.source_label.trim();
      const formUrl = String(item.form_url || '').trim();
      const formId = parseEditLink(formUrl);
      if (formIds.has(formId)) throw new Error('同一 Google Form 不能重复添加');
      formIds.add(formId);
      return { form_url: formUrl, ...(sourceLabel ? { source_label: sourceLabel } : {}) };
    });
    return { title, variants };
  }

  function renderVariants() {
    const host = document.getElementById('qsrc-variants');
    if (!host) return;
    host.replaceChildren();
    const isBusy = state.busy || state.catalogBusy;
    state.variants.forEach((item, index) => {
      const row = el('div', 'qsrc-variant');
      const sourceLabel = el('label', 'qsrc-field');
      const source = document.createElement('input');
      source.type = 'text';
      source.maxLength = 60;
      source.placeholder = '来源备注（选填）';
      source.setAttribute('aria-label', `问卷 ${index + 1} 来源备注（选填）`);
      source.value = item.source_label;
      source.dataset.qsrcField = 'source_label';
      source.dataset.qsrcIndex = String(index);
      sourceLabel.appendChild(source);

      const linkLabel = el('label', 'qsrc-field qsrc-field--link');
      const link = document.createElement('input');
      link.type = 'url';
      link.maxLength = 2048;
      link.placeholder = 'https://docs.google.com/forms/d/.../edit';
      link.setAttribute('aria-label', `问卷 ${index + 1} Google Forms 编辑链接`);
      link.value = item.form_url;
      link.dataset.qsrcField = 'form_url';
      link.dataset.qsrcIndex = String(index);
      linkLabel.appendChild(link);

      const remove = el('button', 'qsrc-remove', '移除');
      remove.type = 'button';
      remove.disabled = state.variants.length <= 1 || isBusy;
      remove.setAttribute('aria-label', `移除问卷链接 ${index + 1}`);
      remove.addEventListener('click', () => {
        if (state.variants.length <= 1) return;
        state.variants.splice(index, 1);
        renderVariants();
        clearSummary();
      });
      row.append(sourceLabel, linkLabel, remove);
      host.appendChild(row);
    });
    host.querySelectorAll('input').forEach(input => {
      input.disabled = isBusy;
      input.addEventListener('input', event => {
        const index = Number(event.target.dataset.qsrcIndex);
        const field = event.target.dataset.qsrcField;
        if (state.variants[index] && (field === 'source_label' || field === 'form_url')) {
          state.variants[index][field] = event.target.value;
          clearSummary();
        }
      });
    });
    document.getElementById('qsrc-title').disabled = isBusy;
    document.getElementById('qsrc-save-family').disabled = isBusy;
    const add = document.getElementById('qsrc-add-variant');
    if (add) {
      add.disabled = isBusy || state.variants.length >= MAX_VARIANTS;
      add.textContent = state.variants.length >= MAX_VARIANTS
        ? '已达到 10 份问卷上限'
        : `+ 添加问卷链接（${state.variants.length}/10）`;
    }
  }

  function describeSources(project) {
    const names = project.source_labels?.length ? project.source_labels : project.languages;
    return `${project.variant_count} 份问卷${names?.length ? `（${names.join(' · ')}）` : ''}`;
  }

  function renderDiagnosticSection(items, blocking, title, guide) {
    const kind = blocking ? 'blocking' : 'notice';
    const section = el('section', `qsrc-diagnostic-section qsrc-diagnostic-section--${kind}`);
    const heading = el('div', 'qsrc-diagnostic-section__heading');
    heading.append(
      el('h4', 'qsrc-diagnostic-section__title', title),
      el('span', 'qsrc-diagnostic-section__note', blocking ? '需先处理' : '不影响继续'),
    );
    section.appendChild(heading);
    const list = el('ul', 'qsrc-diagnostics');
    items.forEach(item => {
      const entry = el('li');
      const header = el('div', 'qsrc-diagnostic__header');
      const source = item.source_label || item.language;
      if (source) header.appendChild(el('span', 'qsrc-diagnostic__label', source));
      if (item.question_title) {
        header.appendChild(el('strong', 'qsrc-diagnostic__question', `「${item.question_title}」`));
      }
      const message = el('p', 'qsrc-diagnostic__message', item.message || '请核对相关问卷的题目。');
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
    host.hidden = !summary;
    if (!summary) return;

    const diagnostics = Array.isArray(summary.diagnostics) ? summary.diagnostics : [];
    const blockingItems = diagnostics.filter(item => item.blocking === true);
    const noticeItems = diagnostics.filter(item => item.code === 'partial_source_question');
    const hasBlocking = blockingItems.length > 0 || summary.status !== 'ready';
    const isBusy = state.busy || state.catalogBusy;
    const blockingCount = summary.blocking_issue_count ?? blockingItems.length;
    const noticeCount = noticeItems.length;
    const formCount = summary.variant_count;
    const commonCount = summary.canonical_question_count - noticeCount;
    let title;
    let description = describeSources(summary);
    if (hasBlocking) {
      title = `有 ${blockingCount} 处题目冲突，暂不能合并`;
    } else if (noticeCount) {
      title = `已合并 ${formCount} 份问卷（含 ${noticeCount} 道独有题）`;
      description += ` · ${commonCount} 道共有题已对齐，${noticeCount} 道独有题已留空并入`;
    } else {
      title = formCount === 1 ? '已通过问卷检查' : `已合并 ${formCount} 份问卷，题目结构完全一致`;
      description += formCount === 1
        ? ` · 共 ${commonCount} 道题`
        : ` · 共 ${commonCount} 道题全部对齐`;
    }

    const badge = hasBlocking ? '无法合并' : noticeCount ? '可继续' : '已通过';
    const badgeTone = hasBlocking ? 'blocked' : 'passed';
    const header = el('div', 'qsrc-summary__header');
    const heading = el('div', 'qsrc-summary__heading');
    const headingLine = el('div', 'qsrc-summary__heading-line');
    headingLine.append(
      el('span', `qsrc-summary__badge qsrc-summary__badge--${badgeTone}`, badge),
      el('h3', 'qsrc-summary__title', title),
    );
    heading.append(headingLine, el('p', 'qsrc-summary__meta', description));
    const count = noticeCount ? `${blockingCount} 冲突 · ${noticeCount} 差异`
      : hasBlocking ? `${blockingCount} 冲突` : '无差异';
    header.append(heading, el('span', 'qsrc-summary__count', count));
    host.appendChild(header);

    if (hasBlocking) {
      host.appendChild(renderDiagnosticSection(
        blockingItems,
        true,
        '存在无法自动合并的题目',
        '请在对应 Google Form 中核对上述题目，保存后点击「重新检查」。',
      ));
    }
    if (noticeCount) {
      host.appendChild(renderDiagnosticSection(
        noticeItems,
        false,
        hasBlocking ? '部分问卷独有的题目' : '部分问卷独有的题目（已自动留空合并）',
        '这些题目在下一步「数据确认」中默认不勾选，如需纳入分析可手动勾选。',
      ));
    }

    const footer = el('div', 'qsrc-summary__footer');
    const actions = el('div', 'qsrc-summary__actions');
    if (hasBlocking) {
      const refresh = el('button', 'btn btn--ghost', state.catalogBusy ? '正在重新检查…' : '重新检查');
      refresh.type = 'button';
      refresh.disabled = isBusy;
      refresh.addEventListener('click', () => refreshFamily(summary.family_id));
      actions.appendChild(refresh);
    }
    const start = el('button', 'btn btn--primary', '读取回答并进入数据确认');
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
      el('p', 'qsrc-note', '点击继续后将读取最新回答并进入「数据确认」。'),
      actions,
    );
    host.appendChild(footer);
  }

  async function createFamily() {
    if (state.busy || state.catalogBusy || window.surveySessionIngress?.isLocked()) return;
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
    setStatus('正在读取问卷并检查题目能否合并…', 'loading');
    try {
      state.summary = await requestJson(FAMILIES_ENDPOINT, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      setStatus(
        state.summary.status === 'ready'
          ? '检查完成，可以读取回答并进入数据确认。'
          : '请先处理下方列出的题目冲突。',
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
    if (!familyId || state.busy || state.catalogBusy || window.surveySessionIngress?.isLocked()) return;
    state.busy = true;
    window.surveySessionIngress?.setSourceBusy(true);
    renderVariants();
    renderSummary();
    setStatus('正在读取最新回答…', 'loading');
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
      setStatus('回答已读取。', 'success');
    } catch (error) {
      if (error?.code === 'google_forms_family_needs_review' && error.summary) {
        state.summary = error.summary;
        await loadCatalog();
      }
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
    renderVariants();
    renderSummary();
    setStatus('正在重新检查问卷…', 'loading');
    try {
      state.summary = await requestJson(
        `${FAMILIES_ENDPOINT}/${encodeURIComponent(familyId)}/refresh`,
        { method: 'POST' },
      );
      renderSummary();
      await loadCatalog();
      const ready = state.summary.status === 'ready';
      setStatus(
        ready ? '检查完成，可以读取回答并进入数据确认。' : '请先处理下方列出的题目冲突。',
        ready ? 'success' : 'warning',
      );
    } catch (error) {
      setStatus(errorText(error), 'error');
    } finally {
      state.catalogBusy = false;
      window.surveySessionIngress?.setSourceBusy(false);
      renderVariants();
      renderSummary();
    }
  }

  function renderCatalog(items, hasMore) {
    const host = document.getElementById('qsrc-catalog-list');
    if (!host) return;
    host.replaceChildren();
    host.parentElement.querySelector('summary').textContent = `已保存调研项目（${items.length}${hasMore ? '+' : ''}）`;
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
          `${describeSources(item)} · 共 ${item.canonical_question_count} 道题`,
        ),
      );
      const actions = el('div', 'qsrc-project__actions');
      const refresh = el('button', 'btn btn--ghost', '重新检查');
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
      renderCatalog(Array.isArray(payload?.items) ? payload.items : [], Boolean(payload?.next_cursor));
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
    const h2 = el('h2', 'qsrc-heading__title', '合并读取 Google Forms 问卷');
    h2.id = 'qsrc-title-heading';
    headingText.append(
      h2,
      el(
        'p',
        'qsrc-heading__desc',
        '支持粘贴 1–10 个编辑链接。同语言不同群的问卷和多语言问卷均可合并，无需填写语言代码。读取回答后进入数据确认。',
      ),
    );
    heading.appendChild(headingText);

    const titleLabel = el('label', 'qsrc-field');
    titleLabel.appendChild(el('span', 'qsrc-field__label', '调研项目名称'));
    const titleInput = document.createElement('input');
    titleInput.id = 'qsrc-title';
    titleInput.maxLength = 200;
    titleInput.placeholder = '例如：呼呼牌多群体验调研';
    titleInput.addEventListener('input', clearSummary);
    titleLabel.appendChild(titleInput);

    const linksHeading = el('div', 'qsrc-links-heading');
    linksHeading.append(
      el('span', 'qsrc-field__label', 'Google Forms 编辑链接'),
      el('span', 'qsrc-note', '来源备注为选填，不填将自动使用问卷标题'),
    );

    const variants = el('div', 'qsrc-variants');
    variants.id = 'qsrc-variants';

    const controls = el('div', 'qsrc-controls');
    const add = el('button', 'btn btn--ghost', '+ 添加问卷链接（1/10）');
    add.id = 'qsrc-add-variant';
    add.type = 'button';
    add.addEventListener('click', () => {
      if (state.variants.length >= MAX_VARIANTS) return;
      state.variants.push({ source_label: '', form_url: '' });
      renderVariants();
      clearSummary();
    });
    const save = el('button', 'btn btn--primary', '检查并合并问卷');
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

    panel.append(heading, titleLabel, linksHeading, variants, controls, status, summary, catalog);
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
