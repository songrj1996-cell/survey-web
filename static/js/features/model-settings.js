// Administrator model configuration, draft editing, and version review.
window.ModelSettings = (() => {
  // The admin drawer uses the document. An embedded workspace supplies its own event root.
  const surface = document.currentScript?.modelSettingsRoot || document;
  const copy = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  const canonical = value => Array.isArray(value) ? value.map(canonical) : value && typeof value === 'object' ? Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])])) : value;
  const equal = (a, b) => JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
  const html = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const effortLabel = value => ({default:'模型默认',none:'不推理',minimal:'最低',low:'低',medium:'中',high:'高',xhigh:'极高',max:'最高'}[value] || value);
  let root, saved, draft, tab = 'tasks', business = '', task = '', editor = null;
  let busy = false, loading = null, review = null, restoredFrom = null, note = '', message = '', error = '', conflict = false, merges = [];
  let advanced = false, catalogQuery = '', picker = null, priceDraft = null;
  let taskQuery = '', taskFilter = 'all', catalogFilter = 'all', exactTaskModel = null;
  let syncReportOpen = false, showZeroSyncCats = false;
  let importedDraft = null, modalTrigger = null;
  const expandedHistory = new Map(), historyCompareMode = new Map();
  const configurationFormat = 'survey_model_settings_v1';
  const importLimit = 2 * 1024 * 1024;
  const meta = id => saved?.sync?.models?.[id] || {};
  const capacityLabel = value => value == null ? '未知' : value >= 1000000 ? `${Number((value/1000000).toFixed(2))}M` : value >= 1000 ? `${Number((value/1000).toFixed(1))}K` : String(value);
  const unavailable = m => !m.verified ? '未核实，请先填写核实依据' : meta(m.id).deprecated_at ? '已下线，不可新选' : '';
  const verifiedLabel = m => m.verified ? (meta(m.id).interface_confirmed ? '接口已确认' : '管理员已核实') : '尚未核实';
  const priceLabel = id => meta(id).price == null ? '价格未知' : `${meta(id).price}${meta(id).price_is_manual?'（手动）':''}`;
  const dirty = () => !!saved && !equal(draft, saved.configuration);
  const hasDraft = () => dirty() || !!editor;
  const changedTasks = () => saved ? saved.tasks.filter(s => !equal(draft.tasks[s.key], saved.configuration.tasks[s.key])) : [];
  const model = id => draft.models.find(m => m.id === id);
  const current = () => draft.tasks[task];
  const quickPostwrite = (key = task) => saved.tasks.find(s => s.key === key)?.default_group === 'LLM_POSTWRITE';
  const defaultAttempts = (cfg, key = task) => {
    if (key === 'group_operations.announcement_translation' && !cfg.fallbacks.length) return '2 次';
    return quickPostwrite(key) ? `自动 ${cfg.fallbacks.length + 1} 次` : '原规则';
  };
  const attemptLabel = (cfg, key = task) => cfg.max_http_attempts == null ? defaultAttempts(cfg, key) : `${cfg.max_http_attempts} 次`;
  const manualAttemptLimits = new WeakMap();
  const button = (label, attrs = '', primary = false, disabled = false) => `<button type="button" class="btn ${primary?'btn--primary':'btn--ghost'}" ${attrs} ${disabled?'disabled':''}>${label}</button>`;
  const syncFrequencies = {12: '每 12 小时', 24: '每天一次', 72: '每 3 天', 168: '每周一次'};

  function timeLabel(value, missing = '时间未记录') {
    const time = formatBeijingTime(value);
    return time ? `${time}（北京时间）` : missing;
  }

  function syncFrequencyLabel(hours) {
    return syncFrequencies[hours] || '每 ' + hours + ' 小时';
  }

  function syncScheduleLabel(sync) {
    return sync.enabled ? '自动同步已开启 · ' + syncFrequencyLabel(sync.interval_hours) : '自动同步已关闭';
  }

  function applySyncStatus(summary) {
    if (saved) saved.sync = {...saved.sync, ...summary};
  }
  async function request(path, body, method) {
    let response;
    try { response = await fetch('/api/model-settings' + path, {method:method || (body ? 'POST' : 'GET'), headers:body?{'Content-Type':'application/json'}:{}, body:body?JSON.stringify(body):undefined}); }
    catch (_) { throw Object.assign(new Error('未能连接配置服务，请检查网络后重试；草稿已保留。'), {status:0}); }
    let data;
    try { data = await response.json(); } catch (_) { data = {}; }
    if (!response.ok) {
      const detail = data.detail;
      const text = typeof detail === 'string' ? detail : detail?.message || (response.status === 422 ? '字段格式不正确，请检查模型标识、推理选项和数字范围。' : '配置操作未完成，请稍后重试。');
      throw Object.assign(new Error(text + `（HTTP ${response.status}）`), {status:response.status, problems:detail?.errors || [], warnings:detail?.warnings || []});
    }
    return data;
  }
  function accept(response) {
    saved = response; draft = copy(response.configuration);
    if (!saved.tasks.some(s => s.key === task)) task = saved.tasks[0]?.key || '';
    business = saved.tasks.find(s => s.key === task)?.business || '';
    review = null; editor = null; restoredFrom = null; conflict = false; merges = [];
    importedDraft = null;
  }
  async function load({showCatalog = false, showSyncReport = false, initialTask = ''} = {}) {
    root = surface.getElementById('model-settings-root');
    if (!root) return;
    if (!saved && initialTask) task = initialTask;
    if (showCatalog) {
      tab = 'models';
      syncReportOpen = showSyncReport;
    }
    if (saved && hasDraft()) { render(); return; }
    if (loading) return loading;
    root.innerHTML = '<p class="model-settings-loading" role="status">正在读取模型配置…</p>';
    loading = (async () => {
      try { accept(await request('')); error = ''; message = ''; render(); }
      catch (e) { error = e.message; root.innerHTML = `<p class="model-settings-error" role="alert">${html(error)}</p>${button('重新加载','data-ms="reload"')}`; }
      finally { loading = null; }
    })();
    return loading;
  }
  function startEdit() { review = null; restoredFrom = null; error = ''; message = ''; }
  function importBlocked() { return hasDraft() || conflict || merges.length > 0; }
  function resetImportedDraft() {
    if (importedDraft) note = importedDraft.previousNote;
    importedDraft = null;
  }
  function openTransferDialog(trigger, title, fields, footer) {
    closePicker();
    root.querySelector('.model-settings').insertAdjacentHTML('beforeend', `
      <dialog class="ms-transfer-dialog" aria-labelledby="ms-transfer-title">
        <div class="model-settings-title">
          <h2 id="ms-transfer-title">${title}</h2>
          ${button('关闭', 'data-ms-transfer-close')}
        </div>
        ${fields}
        <div class="model-settings-actions ms-transfer-footer">${footer}</div>
      </dialog>`);
    const dialog = root.querySelector('.ms-transfer-dialog');
    dialog.querySelector('[data-ms-transfer-close]').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => {
      dialog.remove();
      if (trigger.isConnected && !trigger.disabled) trigger.focus();
    });
    dialog.showModal();
    return dialog;
  }
  function exportConfiguration(fromDraft) {
    const config = fromDraft ? draft : saved.configuration;
    const exportCandidate = ({model, reasoning, max_tokens}) => ({model, reasoning, max_tokens});
    // Use the configuration schema as an allowlist. Metadata from settings and sync responses stays out.
    const models = config.models.map(({id, name, efforts, context_tokens, max_output_tokens, verified, verification_note, supports_vision}) =>
      ({id, name, efforts, context_tokens, max_output_tokens, verified, verification_note, supports_vision}));
    const tasks = Object.fromEntries(saved.tasks.map(({key}) => {
      const {primary, fallbacks, timeout_seconds, max_http_attempts} = config.tasks[key];
      return [key, {primary: exportCandidate(primary), fallbacks: fallbacks.map(exportCandidate), timeout_seconds, max_http_attempts}];
    }));
    return {
      export_format: configurationFormat,
      exported_at: formatBeijingTime(new Date()).replace(' ', 'T') + '+08:00',
      source_version: saved.version,
      ...(fromDraft ? {from_draft: true} : {}),
      configuration: {models, tasks},
    };
  }
  function openExport(trigger) {
    const dialog = openTransferDialog(trigger, '导出模型配置', `
      <fieldset class="ms-transfer-options">
        <legend>导出来源</legend>
        <label><input type="radio" name="ms-export-source" value="published" checked autofocus>
          <span>${saved.version ? '当前已发布配置' : '当前环境默认配置'}</span></label>
        <label><input type="radio" name="ms-export-source" value="draft" ${dirty() ? '' : 'disabled'}><span>当前草稿</span></label>
      </fieldset>
      <label for="ms-export-json">JSON 预览</label>
      <textarea id="ms-export-json" class="ms-transfer-json" rows="9" readonly spellcheck="false"></textarea>
      <p class="model-settings-muted">导出内容包含模型目录和业务环节配置。密钥与版本历史不会随配置导出。</p>
      <p class="model-settings-status" role="status" hidden></p>`,
    `${button('复制 JSON', 'id="ms-copy-export"')}${button('下载 .json 文件', 'id="ms-download-export"', true)}`);
    const preview = dialog.querySelector('#ms-export-json');
    const status = dialog.querySelector('[role="status"]');
    const refresh = () => {
      const fromDraft = dialog.querySelector('[name="ms-export-source"]:checked').value === 'draft';
      preview.value = JSON.stringify(exportConfiguration(fromDraft), null, 2);
      status.hidden = true;
    };
    refresh();
    dialog.addEventListener('change', refresh);
    dialog.querySelector('#ms-copy-export').addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(preview.value);
        status.textContent = '已复制 JSON。';
      } catch (_) {
        preview.select();
        status.textContent = '浏览器无法自动复制，请手动复制选中的 JSON，或下载文件。';
      }
      status.hidden = false;
    });
    dialog.querySelector('#ms-download-export').addEventListener('click', () => {
      const {exported_at, source_version, from_draft} = JSON.parse(preview.value);
      const date = timeLabel(exported_at).slice(0, 10).replaceAll('-', '');
      const url = URL.createObjectURL(new Blob([preview.value], {type: 'application/json'}));
      const link = document.createElement('a');
      link.href = url;
      link.download = `model-settings-v${source_version}-${date}${from_draft ? '-draft' : ''}.json`;
      dialog.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }
  function openImport(trigger) {
    if (importBlocked()) return;
    const dialog = openTransferDialog(trigger, '导入模型配置', `
      <fieldset class="ms-transfer-options">
        <legend>导入范围</legend>
        <label><input type="radio" name="ms-import-scope" value="full" checked autofocus>
          <span>完整导入<small>模型目录和全部业务环节</small></span></label>
        <label><input type="radio" name="ms-import-scope" value="tasks_only">
          <span>仅导入业务环节<small>保留当前模型目录</small></span></label>
      </fieldset>
      <label for="ms-import-file">选择 .json 文件（最大 2 MB）</label>
      <input id="ms-import-file" type="file" accept=".json,application/json">
      <label for="ms-import-json">或粘贴 JSON</label>
      <textarea id="ms-import-json" class="ms-transfer-json" rows="7" spellcheck="false"></textarea>
      <p class="model-settings-muted">导入后先预览差异，确认发布后才会更新配置。</p>
      <div class="model-settings-error" role="alert" hidden></div>
      <p class="model-settings-status" role="status" hidden></p>`,
    button('校验并载入草稿', 'id="ms-submit-import"', true));
    const input = dialog.querySelector('#ms-import-json');
    const file = dialog.querySelector('#ms-import-file');
    const submit = dialog.querySelector('#ms-submit-import');
    const alert = dialog.querySelector('[role="alert"]');
    const status = dialog.querySelector('[role="status"]');
    const showError = lines => {
      alert.textContent = lines.join('\n');
      alert.hidden = false;
    };
    const setWorking = label => {
      dialog.querySelectorAll('input, textarea, #ms-submit-import').forEach(el => { el.disabled = !!label; });
      status.textContent = label;
      status.hidden = !label;
    };
    file.addEventListener('change', async () => {
      const selected = file.files[0];
      if (!selected) return;
      file.value = '';
      if (selected.size > importLimit) {
        showError(['文件超过 2 MB，请选择更小的 JSON 文件。']);
        return;
      }
      alert.hidden = true;
      setWorking('正在读取 JSON 文件…');
      try {
        input.value = await selected.text();
      } catch (_) {
        showError(['无法读取此文件，请重新选择文件或粘贴 JSON。']);
      } finally {
        setWorking('');
        if (dialog.open) input.focus();
      }
    });
    input.addEventListener('input', () => { alert.hidden = true; });
    submit.addEventListener('click', async () => {
      let payload;
      try { payload = JSON.parse(input.value); }
      catch (_) {
        showError(['JSON 格式不正确，请检查括号、逗号和引号后重试。']);
        return;
      }
      if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
        showError(['请提供包含模型配置的 JSON 对象。']);
        return;
      }
      const scope = dialog.querySelector('[name="ms-import-scope"]:checked').value;
      const revision = saved.revision;
      alert.hidden = true;
      setWorking('正在校验导入配置…');
      try {
        const result = await request('/import-draft', {expected_revision: revision, scope, payload});
        if (!dialog.open || !dialog.isConnected || importBlocked() || saved.revision !== revision) return;
        dialog.close();
        error = '';
        message = result.message;
        if (!result.no_change) {
          importedDraft = {notes: result.compatibility_notes, previousNote: note};
          draft = copy(result.configuration);
          restoredFrom = null;
          review = result.check;
          if (!note) note = result.suggested_note;
        }
        render();
        if (result.no_change) root.querySelector('[data-ms="open-import"]')?.focus();
        else {
          modalTrigger = '[data-ms="open-import"]';
          root.querySelector('.model-settings-review h3')?.focus();
        }
      } catch (e) {
        showError([e.message, ...(e.problems || []), ...(e.warnings || []).map(w => '提示：' + w)]);
      } finally {
        setWorking('');
      }
    });
  }
  const tag = (text, color = '') => `<span class="ms-tag${color ? ` ms-tag--${color}` : ''}">${html(text)}</span>`;
  const dot = color => `<i class="ms-dot ms-dot--${color}" aria-hidden="true"></i>`;
  function healthInfo(raw) {
    const status = String(raw ?? '').trim().toLowerCase();
    if (['healthy','ok','good','green'].includes(status)) return {dot:'green', tag:'ms-tag--green', text:'健康'};
    if (['unhealthy','error','down','red'].includes(status)) return {dot:'red', tag:'ms-tag--red', text:'异常'};
    if (['degraded','yellow','amber','warn'].includes(status)) return {dot:'amber', tag:'ms-tag--amber', text:'波动'};
    return {dot:'gray', tag:'', text:'状态未知'};
  }
  function tags(m, inCatalog = false) {
    const info = meta(m.id), health = healthInfo(info.health_status);
    const badges = [`<span class="ms-tag ${health.tag}">${dot(health.dot)}${health.text}</span>`];
    if (inCatalog) badges.unshift(tag(verifiedLabel(m), m.verified ? 'green' : 'amber'));
    else if (!m.verified) badges.push(tag('未核实', 'amber'));
    if (m.supports_vision === true) badges.push(tag('支持图片识别', 'accent'));
    else if ((info.input_capabilities || []).some(v => ['image','vision'].includes(String(v).toLowerCase()))) {
      badges.push(tag('接口显示支持图片 · 目录未勾选'));
    }
    if (info.deprecated_at) badges.push(tag('已下线', 'red'));
    if (info.missing_since) badges.push(tag('接口已缺失 · 接口已不再返回该模型', 'amber'));
    if (!inCatalog && info.price != null) badges.push(tag(`参考价 ${priceLabel(m.id)}`));
    return `<span class="ms-tags">${badges.join('')}</span>`;
  }
  function mismatch(id) {
    const item = (saved.sync?.last_report?.max_tokens_mismatch || []).find(v => v.id === id);
    return item ? `<p class="ms-warning">接口的 max_tokens 为 ${html(item.max_tokens)}，与最大输出 ${html(item.max_output_tokens)} 不一致，请向接口维护方确认</p>` : '';
  }
  function pickerDisabledReason(m, index) {
    if (quickPostwrite()) {
      const used = candidates(current()).findIndex((c, i) => i !== index + 1 && c.model === m.id);
      if (used >= 0) return `本环节已用作${used === 0 ? '主模型' : '备用模型 ' + used}，不能重复选择`;
    }
    return unavailable(m);
  }
  function chooseModel(index, id) {
    const selected=model(id);if(!selected || pickerDisabledReason(selected,index))return;
    startEdit();const c=index<0?current().primary:current().fallbacks[index];c.model=id;
    if(!selected.efforts.includes(c.reasoning)){c.reasoning='default';message='新模型未声明原推理选项，已改为模型默认；输出长度仍保留，请检查能力限制。';}
    picker=null;render();root.querySelector(`[data-ms-picker="${index}"]`)?.focus();
  }
  function closePicker(focus=false) {
    if(!picker)return;const index=picker.index;picker=null;
    root.querySelector('.ms-picker-panel')?.remove();
    const trigger=root.querySelector(`[data-ms-picker="${index}"]`);trigger?.setAttribute('aria-expanded','false');
    if(focus)trigger?.focus();
  }
  function pickerResults(query='') {
    const list=root.querySelector('#ms-picker-list');if(!list||!picker)return;
    const q=query.toLowerCase();picker.matches=draft.models.filter(m=>`${m.id}\n${m.name}`.toLowerCase().includes(q));picker.active=-1;
    list.innerHTML=picker.matches.length?picker.matches.map((m,i)=>{
      const reason = pickerDisabledReason(m, picker.index);
      return `<button type="button" role="option" id="ms-option-${i}" aria-selected="${m.id===picker.selected}" aria-disabled="${!!reason}" data-ms-option="${html(m.id)}" ${reason?'disabled':''}><strong>${html(m.name)}</strong><small>${html(m.id)} · 上下文 ${capacityLabel(m.context_tokens)} · ${html(priceLabel(m.id))}</small>${tags(m)}${reason?`<small>${html(reason)}</small>`:''}</button>`;
    }).join(''):'<p role="status">没有匹配的模型</p>';
    root.querySelector('#ms-picker-search')?.removeAttribute('aria-activedescendant');
  }
  function openPicker(index) {
    closePicker();const trigger=root.querySelector(`[data-ms-picker="${index}"]`),c=index<0?current().primary:current().fallbacks[index];
    picker={index,selected:c.model,active:-1,matches:[]};trigger.setAttribute('aria-expanded','true');
    trigger.insertAdjacentHTML('afterend','<div class="ms-picker-panel"><input id="ms-picker-search" role="combobox" aria-label="搜索模型" aria-expanded="true" aria-controls="ms-picker-list" aria-autocomplete="list" placeholder="搜索模型名称或标识…"><div id="ms-picker-list" role="listbox" aria-label="模型搜索结果"></div></div>');
    pickerResults();root.querySelector('#ms-picker-search').focus();
  }
  function field(label, control, extra = '') {
    return `<label class="ms-field"><span class="ms-field-head">${label}</span>${control}${extra}</label>`;
  }
  function selector(candidate, index, name) {
    const m = model(candidate.model);
    const title = m?.name || (candidate.model ? `${candidate.model}（目录缺失）` : '尚未配置');
    return `<div class="ms-field"><span class="ms-field-head">${name}</span>
      <div class="ms-picker"><button type="button" role="combobox" aria-label="${name}" aria-expanded="false" aria-haspopup="listbox" aria-controls="ms-picker-list" data-ms-picker="${index}" data-ms-candidate="${index}" data-field="model"><span class="ms-combobox-value" title="${html(title)}">${html(title)}</span><span aria-hidden="true">▾</span></button>
      ${m ? tags(m) : ''}</div></div>`;
  }
  function candidateFields(candidate, index) {
    const supported = model(candidate.model)?.efforts || ['default'];
    const values = supported.includes(candidate.reasoning) ? supported : [candidate.reasoning, ...supported];
    const name = index < 0 ? '主模型' : `备用模型 ${index+1}`;
    return `${selector(candidate, index, name)}${field('推理程度', `<select aria-label="${name}推理程度" data-ms-candidate="${index}" data-field="reasoning">${values.map(v => `<option value="${html(v)}" ${v === candidate.reasoning ? 'selected' : ''}>${html(effortLabel(v))}${supported.includes(v) ? '' : '（目录未声明）'}</option>`).join('')}</select>`)}`;
  }
  const taskChanged = key => !equal(draft.tasks[key], saved.configuration.tasks[key]);
  const candidates = route => [route.primary, ...route.fallbacks];
  function visionWarning(items) {
    if (!items.length) return '';
    return `<div class="ms-vision-warning" role="status">
      <strong>请核对图片识别能力</strong>
      <ul>${items.map(item => `<li>${html(item)}</li>`).join('')}</ul>
      上传截图时，这些模型可能无法识图。请更换模型，或核实后在模型目录中勾选「支持图片识别」。仍可继续发布。
    </div>`;
  }
  function visionNotice(stage, cfg) {
    if (!stage.requires_vision) return '';
    const missing = candidates(cfg).flatMap(({model:id}, index) => {
      if (!id || model(id)?.supports_vision === true) return [];
      const role = index ? `备用模型 ${index}` : '主模型';
      return [`${role} ${id} 未标记支持图片识别`];
    });
    return `<div class="ms-vision-info"><strong>图片识别（多模态）</strong>
      ${html(stage.capability_hint)}</div>${visionWarning(missing)}`;
  }
  function editFallbacks(change) {
    startEdit();
    const cfg = current(), count = cfg.fallbacks.length + 1, limit = cfg.max_http_attempts;
    change(cfg.fallbacks);
    if (quickPostwrite() && limit != null) {
      // A saved limit matching the chain length follows it. Preserve larger or manually entered limits.
      const floor = manualAttemptLimits.get(cfg) ?? (limit === count ? 1 : limit);
      manualAttemptLimits.set(cfg, floor);
      const nextCount = cfg.fallbacks.length + 1;
      cfg.max_http_attempts = nextCount > count ? Math.max(limit, nextCount) : Math.min(limit, Math.max(floor, nextCount));
    }
    render();
  }
  function fallbackHint(cfg) {
    if (!quickPostwrite()) return '<p class="model-settings-muted">按顺序尝试，每个模型使用自己的参数，最大输出以 tokens 为单位。</p>';
    const count = cfg.fallbacks.length + 1, limit = cfg.max_http_attempts ?? count;
    if (limit < count) {
      return `<p class="ms-warning" role="alert">当前上限为 ${html(limit)} 次，部分备用模型可能无法尝试。请在「高级设置」中将真实请求上限调至至少 ${count} 次，或留空自动计算。</p>`;
    }
    return `<p class="model-settings-muted">添加备用时自动补足请求次数。主模型调用失败后按顺序尝试备用，成功即停止。最多请求 ${html(limit)} 次（含重试）。${cfg.timeout_seconds == null ? '' : '主备模型共用设置的等待时限。'}</p>`;
  }
  const modelUsage = id => saved.tasks.filter(s => candidates(draft.tasks[s.key]).some(c => c.model === id));
  const hasModelIssue = id => !!(meta(id).missing_since || meta(id).deprecated_at);
  const taskWarning = key => candidates(draft.tasks[key]).some(({model:id}) => id && (!model(id)?.verified || hasModelIssue(id)));
  function filterPills(group, options, active) {
    return `<div class="ms-filter-pills" role="group" aria-label="${group === 'task' ? '业务环节筛选' : '模型目录筛选'}">${options.map(([key, label, count]) =>
      `<button type="button" class="ms-pill" data-ms-${group}-filter="${key}" aria-pressed="${active === key}">${label} <span>(${count})</span></button>`).join('')}</div>`;
  }
  function renderStages() {
    const query = taskQuery.trim().toLowerCase();
    const across = !!query || taskFilter !== 'all';
    const matching = saved.tasks.filter(s => {
      if (!across) return s.business === business;
      if (taskFilter === 'dirty' && !taskChanged(s.key)) return false;
      if (taskFilter === 'warning' && !taskWarning(s.key)) return false;
      const ids = candidates(draft.tasks[s.key]).map(c => c.model);
      if (exactTaskModel !== null) return ids.includes(exactTaskModel);
      return [s.business, s.label, ...ids].some(v => String(v ?? '').toLowerCase().includes(query));
    });
    if (!matching.length) return '<p class="model-settings-muted">没有匹配的业务环节。</p>';
    const byBusiness = new Map();
    for (const entry of matching) {
      if (!byBusiness.has(entry.business)) byBusiness.set(entry.business, []);
      byBusiness.get(entry.business).push(entry);
    }
    return [...byBusiness].map(([group, entries]) => `
      ${across ? `<div class="ms-stage-group-hdr">${html(group)}</div>` : ''}
      ${entries.map(s => {
        const config = draft.tasks[s.key], modelId = config.primary.model || '尚未配置';
        return `<button type="button" data-ms-task="${html(s.key)}" aria-pressed="${s.key === task}">
          <span class="ms-stage-top"><strong>${html(s.label)}</strong><span class="ms-stage-indicators">
            ${s.requires_vision ? tag('需识图', 'accent') : ''}
            ${taskChanged(s.key) ? '<span class="ms-dot ms-dot--accent" role="img" aria-label="已修改" title="已修改"></span>' : ''}
            ${taskWarning(s.key) ? '<span class="ms-dot ms-dot--amber" role="img" aria-label="异常引用" title="异常引用"></span>' : ''}
          </span></span>
          <small><span class="ms-stage-model" title="${html(modelId)}">${html(modelId)}</span>${config.primary.reasoning !== 'default' ? tag(effortLabel(config.primary.reasoning)) : ''}${config.fallbacks.length ? tag(`+${config.fallbacks.length} 备`) : ''}</small>
        </button>`;
      }).join('')}`).join('');
  }
  function renderTasks() {
    const groups = [...new Set(saved.tasks.map(s => s.business))];
    const selected = saved.tasks.find(s => s.key === task), cfg = current();
    const announcement = task === 'group_operations.announcement_translation';
    const description = announcement
      ? '任务和活动的英文、印尼语公告共用此配置。发布后下次翻译生效，已有译文和质量标注保持不变。'
      : '仅调整此环节，其他环节独立配置';
    const wait = cfg.timeout_seconds ?? (announcement ? 120 : null);
    const options = [['all','全部',saved.tasks.length], ['dirty','已修改',changedTasks().length],
      ['warning','异常引用',saved.tasks.filter(s => taskWarning(s.key)).length]];
    return `<div class="ms-tasks-toolbar tasks-toolbar">
      ${field('业务', `<select id="ms-business">${groups.map(g => `<option ${g === business ? 'selected' : ''}>${html(g)}</option>`).join('')}</select>`)}
      ${field('搜索业务环节', `<input id="ms-task-search" type="search" placeholder="业务、环节或模型 ID" value="${html(taskQuery)}">`)}
      ${filterPills('task', options, taskFilter)}
      </div>
      <div class="model-settings-workspace">
        <nav class="model-settings-stages" aria-label="业务环节">${renderStages()}</nav>
        <section class="model-settings-editor">
          <header class="ms-editor-head"><div><h3>${html(selected.label)}</h3><p class="model-settings-muted">${html(selected.business)} · ${description}</p></div>
            ${taskChanged(task) ? button('撤销本环节修改', 'data-ms="discard-task"') : ''}</header>
          ${visionNotice(selected, cfg)}
          <div class="ms-primary-grid">${candidateFields(cfg.primary, -1)}</div>
          <details class="ms-adv-details" data-ms-advanced ${advanced ? 'open' : ''}>
            <summary>高级设置 <span>输出 ${html(capacityLabel(cfg.primary.max_tokens))} tokens · 等待 ${html(wait == null ? '原规则' : `${wait} 秒`)} · 请求 ${html(attemptLabel(cfg))}</span></summary>
            <div class="ms-adv-grid">
              ${field('主模型最大输出', `<input aria-label="主模型最大输出" type="number" min="1024" step="1" value="${html(cfg.primary.max_tokens)}" data-ms-candidate="-1" data-field="max_tokens">`)}
              ${field('单次最长等待', `<input aria-label="单次最长等待" type="number" min="1" step="1" placeholder="沿用原有规则" value="${html(cfg.timeout_seconds)}" data-ms-route="timeout_seconds">`, '<small>单位：秒</small>')}
              ${field('真实请求上限', `<input aria-label="真实请求上限" type="number" min="1" max="100" step="1" placeholder="${quickPostwrite() ? defaultAttempts(cfg) : '沿用原有规则'}" value="${html(cfg.max_http_attempts)}" data-ms-route="max_http_attempts">`, quickPostwrite() ? '<small>留空按主备模型总数计算</small>' : '<small>包含重试和备用</small>')}
            </div>
          </details>
          <div class="model-settings-section">
            <div class="model-settings-title"><h4>备用模型</h4>${button('＋ 添加备用','data-ms="add-fallback"',false,cfg.fallbacks.length>=16)}</div>
            ${fallbackHint(cfg)}
            ${cfg.fallbacks.length ? cfg.fallbacks.map((c,i) => `<div class="model-settings-fallback">
              <div class="model-settings-title"><strong>备用 ${i+1}</strong><div class="model-settings-actions">
                ${button('上移',`data-ms-move="${i}" data-dir="-1" aria-label="上移备用 ${i+1}"`,false,i===0)}
                ${button('下移',`data-ms-move="${i}" data-dir="1" aria-label="下移备用 ${i+1}"`,false,i===cfg.fallbacks.length-1)}
                ${button('移除',`data-ms-remove="${i}" aria-label="移除备用 ${i+1}"`)}</div></div>
              <div class="ms-fallback-grid">${candidateFields(c,i)}
                ${field('最大输出', `<input aria-label="备用 ${i+1}最大输出" type="number" min="1024" step="1" value="${html(c.max_tokens)}" data-ms-candidate="${i}" data-field="max_tokens">`)}</div>
              </div>`).join('') : '<p class="ms-empty">未设置备用，保留失败后停止的配置。</p>'}
          </div>
        </section>
      </div>`;
  }
  function modelForm() {
    const m = editor, info = meta(m.id);
    return `<dialog class="ms-modal-dialog" aria-labelledby="ms-model-title">
      <form id="ms-model-form">
        <header class="model-settings-title"><h3 id="ms-model-title">${m.original ? '编辑模型' : '新增模型'}</h3></header>
        <div class="ms-dialog-grid-2">
          ${field('模型标识', `<input name="id" aria-label="模型标识" value="${html(m.id)}" maxlength="100" ${m.original ? 'readonly' : 'autofocus'} required>`)}
          ${field('显示名称', `<input name="name" aria-label="显示名称" value="${html(m.name)}" maxlength="100" ${m.original ? 'autofocus' : ''} required>`)}
          ${capacityField('上下文容量', '上下文容量', 'context_tokens', info)}
          ${capacityField('最大输出', '模型最大输出', 'max_output_tokens', info)}
        </div>
        ${mismatch(m.id)}${m.original ? priceEditor() : ''}
        ${field('支持的推理选项（英文值，以逗号分隔）', `<input name="efforts" aria-label="支持的推理选项" value="${html(m.efforts.join(', '))}" required>`)}
        <p class="model-settings-muted">保留 default（模型默认），其余选项以实际服务支持为准，例如 medium、high。</p>
        <label class="model-settings-checkbox"><input name="supports_vision" type="checkbox" ${m.supports_vision === true ? 'checked' : ''}>支持图片识别（多模态）</label>
        <label class="model-settings-checkbox"><input name="verified" type="checkbox" ${m.verified ? 'checked' : ''}>已按实际模型服务资料核实以上能力</label>
        ${field('核实依据', `<textarea name="verification_note" aria-label="核实依据" maxlength="1000" placeholder="填写资料来源、版本或核对说明；不要填写密钥">${html(m.verification_note)}</textarea>`)}
        <p class="model-settings-muted">这是管理员声明；本页面不会发起真实模型测试。</p>
        <p class="model-settings-error" id="ms-model-error" role="alert">${html(error)}</p>
        <p class="model-settings-status" role="status">${html(busy ? '正在处理配置，请稍候…' : message)}</p>
        <div class="model-settings-actions ms-modal-actions">${button('取消', 'data-ms="cancel-model"')}<button type="submit" class="btn btn--primary">保存到草稿</button></div>
      </form>
    </dialog>`;
  }
  function capacityField(label, ariaLabel, key, info) {
    return `<div class="ms-field">
      <span class="ms-field-head"><label for="ms-${key}">${label}（tokens）</label>
        ${info[key] == null ? '' : `<button type="button" class="ms-link" data-ms-interface="${key}" aria-label="${key === 'context_tokens' ? '上下文' : '最大输出'}恢复为接口值">恢复接口值</button>`}
      </span>
      <input id="ms-${key}" name="${key}" aria-label="${ariaLabel}" type="number" min="1024" step="1" placeholder="未知，留空" value="${html(editor[key])}">
      <small class="model-settings-muted">接口值：${html(info[key] ?? '未提供')}</small>
    </div>`;
  }
  function priceEditor() {
    const value=priceDraft || {value:meta(editor.id).manual_price??'',note:meta(editor.id).manual_price_note||''};
    return `<fieldset class="ms-price"><legend>显示价格（单独保存）</legend><p class="model-settings-muted">接口平均价格，单位和口径以接口维护方为准</p><p>当前显示：${html(priceLabel(editor.id))}</p><label>手动价格<input id="ms-price-value" aria-label="手动价格" type="number" min="0" max="1000000" step="any" value="${html(value.value)}" placeholder="留空则显示接口平均价格"></label><label>价格备注<input id="ms-price-note" aria-label="价格备注" maxlength="1000" value="${html(value.note)}"></label>${button('保存价格','data-ms="save-price"')}<small>仅保存显示价格，不发布配置版本；清空后保存即可恢复接口价格。</small></fieldset>`;
  }
  const syncCategories = [
    ['adjusted_tasks','已调整环节输出长度','accent'], ['updated','已更新','accent'], ['added','已新增','green'],
    ['kept_manual','已保留手动值'], ['skipped_by_check','未更新'], ['missing_in_interface','接口已缺失','amber'],
    ['deprecated_in_use','使用中的已下线模型','red'], ['max_tokens_mismatch','接口容量字段不一致','amber'], ['invalid_records','接口记录提示']
  ];
  function syncItem(key, item) {
    switch (key) {
      case 'adjusted_tasks': return `已将 ${item.task_label}（${item.candidate}，${item.model}）的输出长度从 ${item.old_max_tokens} 调到 ${item.new_max_tokens}，以符合模型上限`;
      case 'updated': return `${item.field}：${item.old ?? '未知'} → ${item.new}`;
      case 'kept_manual': return `${item.field}：当前 ${item.current_value}，接口 ${item.interface_value}`;
      case 'max_tokens_mismatch': return `接口的 max_tokens 为 ${item.max_tokens}，与最大输出 ${item.max_output_tokens} 不一致，请向接口维护方确认`;
      default: return item.reason || '';
    }
  }
  function syncReport(report) {
    if (!report?.finished_at) return '';
    const categories = syncCategories.map(([key, label, color]) => ({key, label, color, items: report[key] || []}));
    const changed = categories.filter(category => category.items.length);
    const zero = categories.length - changed.length;
    return `<div class="ms-sync-summary">
      <div class="ms-filter-pills">${changed.map(({label,items,color}) => tag(`${label} ${items.length}`, color)).join('')}${zero ? tag(`${changed.length ? '其余 ' : ''}${zero} 类无变化`) : ''}</div>
      <button type="button" class="ms-link" data-ms="toggle-sync-report" aria-expanded="${syncReportOpen}" aria-controls="ms-sync-report">${syncReportOpen ? '收起同步报告 ▴' : '展开同步报告 ▾'}</button>
      </div>
      <div class="ms-sync-report" id="ms-sync-report" ${syncReportOpen ? '' : 'hidden'}>
        <div class="model-settings-title"><strong>最近同步报告 · ${html(timeLabel(report.finished_at))}</strong>
          <label class="model-settings-checkbox"><input type="checkbox" id="ms-sync-show-zero" ${showZeroSyncCats ? 'checked' : ''}>显示无变化的 0 项分类</label></div>
        ${categories.map(({key,label,items}) => `<section ${!items.length && !showZeroSyncCats ? 'hidden' : ''}>
          <h4>${label}（${items.length}）</h4>${items.length ? `<ul>${items.map(item => `<li>${html(item.id)} ${html(syncItem(key,item))}</li>`).join('')}</ul>` : ''}
        </section>`).join('')}
      </div>`;
  }
  function syncBar() {
    const sync = saved.sync || {};
    const [status, color] = ({
      success: ['同步成功', 'green'], no_change: ['无配置变化', 'green'], failed: ['最近一次同步失败', 'red'],
    })[sync.last_status] || ['尚未同步', 'gray'];
    const blocked = saved.version === 0 && sync.enabled ? '等待管理员手动初始化' : '';
    const explanation = [blocked, sync.auto_blocked_reason, sync.last_error].filter(Boolean);
    if (sync.last_status === 'failed' || explanation.length) {
      explanation.push('上次成功：' + timeLabel(sync.last_success_at, '尚无记录'));
    }
    const syncDisabled = hasDraft() || conflict || merges.length > 0;
    return `<section class="ms-sync-bar" aria-label="模型同步状态">
      <div class="catalog-sync-row">
        <div class="ms-sync-status">${dot(color)}<strong>${status}</strong>
          <span>${html(syncScheduleLabel(sync))}</span>
        </div>
        <div class="catalog-sync-actions">
          ${surface === document ? button('调整自动同步', 'data-ms="adjust-sync"') : ''}
          ${button('立即同步', 'data-ms="sync"' + (syncDisabled ? ' title="请先处理模型配置草稿或冲突"' : ''), true, syncDisabled)}
        </div>
      </div>
      ${explanation.length ? '<p class="catalog-sync-note ms-warning">' + html(explanation.join('；')) + '</p>' : ''}
      ${syncReport(sync.last_report)}
    </section>`;
  }
  function catalogEntries() {
    const query = catalogQuery.trim().toLowerCase();
    const entries = draft.models.map(m => ({
      model: m, used: modelUsage(m.id).length, issues: hasModelIssue(m.id)
    }));
    const filters = [
      ['all','全部',() => true],
      ['verified','已核实',e => e.model.verified],
      ['unverified','未核实',e => !e.model.verified],
      ['issues','缺失·下线',e => e.issues],
      ['used','业务引用',e => e.used > 0]
    ];
    const matchFilter = filters.find(([key]) => key === catalogFilter)[2];
    const matches = entries.filter(entry => matchFilter(entry) &&
      `${entry.model.id}\n${entry.model.name}`.toLowerCase().includes(query));
    return {
      pills: filterPills('catalog', filters.map(([key,label,match]) => [key,label,entries.filter(match).length]), catalogFilter),
      cards: matches.length ? matches.map(({model:m,used}) => catalogCard(m,used)).join('') : '<p class="ms-empty">没有匹配的模型。</p>'
    };
  }
  function catalogCard(m, used) {
    return `<article data-ms-catalog-id="${html(m.id)}">
      <div class="ms-catalog-main">
        <div class="ms-catalog-title"><strong>${html(m.name)}</strong><code class="ms-mono">${html(m.id)}</code>${tags(m,true)}</div>
        <div class="ms-catalog-specs"><span>推理 ${html(m.efforts.map(effortLabel).join(' / '))}</span>
          <span>上下文 ${html(m.context_tokens?.toLocaleString() ?? '未知')}</span>
          <span>最大输出 ${html(m.max_output_tokens?.toLocaleString() ?? '未知')} tokens</span>
          <span>${meta(m.id).price == null ? '价格未知' : `参考价 ${html(priceLabel(m.id))}`}</span>
          ${used ? `<button type="button" class="ms-link" data-ms-usage="${html(m.id)}">被 ${used} 个环节引用 →</button>` : ''}
        </div>
        ${meta(m.id).differs?.length ? '<p class="ms-warning">与接口值不一致</p>' : ''}${mismatch(m.id)}
      </div>
      <div class="model-settings-actions">${button('编辑',`data-ms-model="${html(m.id)}"`)}${button('删除',`data-ms-delete-model="${html(m.id)}" aria-label="删除模型 ${html(m.id)}"`)}</div>
    </article>`;
  }
  function renderModels() {
    const entries = catalogEntries();
    return `${syncBar()}
      <div class="ms-catalog-toolbar">
        <input id="ms-catalog-search" aria-label="搜索模型目录" placeholder="搜索模型名称或标识…" value="${html(catalogQuery)}">
        <div class="ms-catalog-filters">${entries.pills}</div>
        ${button('＋ 新增模型','data-ms="new-model"',true)}
      </div>
      <p class="model-settings-muted">删除先进入草稿。被业务环节引用的模型须先调整引用。</p>
      <div class="model-settings-catalog">${entries.cards}</div>`;
  }
  function historySummary(diff) {
    if (!diff) return tag('最早保留版本');
    const {tasks, models, reordered} = diff;
    const added = models.filter(m => m.kind === 'added').length;
    const updated = models.filter(m => m.kind === 'updated').length;
    const removed = models.filter(m => m.kind === 'removed').length;
    return [
      tasks.length && tag(`业务环节改 ${tasks.length} 项`, 'accent'),
      added && tag(`模型 +${added}`, 'green'),
      updated && tag(`模型改 ${updated}`, 'accent'),
      removed && tag(`模型 -${removed}`, 'red'),
      reordered && tag('目录顺序调整'),
    ].filter(Boolean).join('') || tag('无有效参数变化');
  }
  function historyPreview(diff) {
    if (!diff) return '';
    const rows = [...diff.tasks, ...diff.models].flatMap(item => item.rows.map(row => ({...row, label:item.title}))).slice(0,2);
    return rows.length ? `<div class="ms-history-preview">${rows.map(row => `<div><strong>${html(row.label)}</strong> · ${html(row.field)} ${diffValues(row)}</div>`).join('')}</div>` : '';
  }
  function renderHistoryCard(h, previous) {
    const latest = h.version === saved.version;
    const before = previous?.configuration;
    const diff = before ? computeConfigDiff(before, h.configuration, saved.tasks) : null;
    const expanded = expandedHistory.get(h.version) ?? latest;
    const mode = !latest && (!before || historyCompareMode.get(h.version) === 'current') ? 'current' : 'prev';
    const active = expanded && mode === 'current' ? computeConfigDiff(saved.configuration, h.configuration, saved.tasks) : diff;
    const compare = (key, label) => `<button type="button" aria-pressed="${mode === key}" data-ms-history-mode="${key}" data-version="${html(h.version)}">${label}</button>`;
    return `<article class="model-settings-history${latest ? ' ms-history-current' : ''}">
      <header class="ms-history-top">
        <div><div class="ms-history-badges"><strong>v${html(h.version)}</strong>
          ${latest ? tag('当前已发布','green') : ''}${h.restored_from ? tag(`恢复自 v${h.restored_from}`,'amber') : ''}${historySummary(diff)}</div>
          <p>${html(h.actor_name)} · <time>${html(timeLabel(h.created_at))}</time></p>
        </div>
        <div class="model-settings-actions">
          ${button(expanded ? '收起变更详情 ▴' : '查看变更详情 ▾',`data-ms-history="${html(h.version)}" aria-expanded="${expanded}" aria-controls="ms-history-${html(h.version)}"`)}
          ${button('恢复为草稿',`data-ms-restore="${html(h.version)}"`,false,latest)}
        </div>
      </header>
      ${h.note?.trim() ? `<p class="ms-history-note">备注：${html(h.note)}</p>` : ''}
      ${!expanded ? historyPreview(diff) : ''}
      <div id="ms-history-${html(h.version)}" class="ms-diff-box" ${expanded ? '' : 'hidden'}>
        ${expanded ? `<div class="ms-diff-mode-bar">
          ${!latest ? `<div class="ms-segmented" role="group" aria-label="版本对比视角">${before ? compare('prev',`较上一版变更（v${html(previous.version)} → v${html(h.version)}）`) : ''}${compare('current',`若恢复此版，与当前 v${html(saved.version)} 的差异`)}</div>` : ''}
          ${mode === 'current' ? `<p class="model-settings-muted">红色为当前 v${html(saved.version)} 的值，绿色为恢复到 v${html(h.version)} 后的值。</p>` : ''}
          </div>
          ${active ? renderStructuredDiff(active) : '<p class="ms-empty">这是最早保留的快照，没有更早的版本可供对比。</p>'}` : ''}
      </div>
    </article>`;
  }
  function renderHistory() {
    return `<h3>配置版本历史</h3><p class="model-settings-muted">恢复先形成草稿，确认发布后生成新版本。</p>
      ${saved.history.length ? saved.history.map((h,i) => renderHistoryCard(h,saved.history[i+1])).join('') : '<p class="ms-empty">尚未保存配置版本，当前展示环境默认值。</p>'}`;
  }
  function brief(value, key) {
    const candidates = [value.primary,...value.fallbacks];
    return candidates.map((c,i)=>`${i?'备用 '+i:'主模型'}：${c.model || '尚未配置'} / ${effortLabel(c.reasoning)} / 输出 ${c.max_tokens.toLocaleString()}`).join(' → ') + `；等待 ${value.timeout_seconds??'原规则'}；请求上限 ${value.max_http_attempts ?? defaultAttempts(value, key)}`;
  }
  function computeConfigDiff(beforeCfg, afterCfg, taskOrder) {
    const fields = (before, after, definitions) => definitions.flatMap(([name, read, format]) => {
      const a = before ? read(before) : null, b = after ? read(after) : null;
      if (before && after && equal(a,b)) return [];
      return [{field:name, old:before ? format(a) : null, now:after ? format(b) : null}];
    });
    const formatModel = id => id || '尚未配置';
    const formatLimit = unit => value => value == null ? '原规则' : `${value} ${unit}`;
    const formatCapacity = value => value == null ? '未知' : `${value.toLocaleString()} tokens`;
    const formatFallback = list => list.length ? list.map((c,i) =>
      `${i+1}. ${formatModel(c.model)}（${effortLabel(c.reasoning)} / ${formatCapacity(c.max_tokens)}）`).join(' → ') : '未配置备用';
    const routeFields = key => [
      ['主模型', r => r.primary.model, formatModel],
      ['主模型推理', r => r.primary.reasoning, effortLabel],
      ['主模型最大输出', r => r.primary.max_tokens, formatCapacity],
      ['单次最长等待', r => r.timeout_seconds, formatLimit('秒')],
      ['真实请求上限', r => attemptLabel(r, key), String],
      ['备用顺序', r => r.fallbacks, formatFallback]
    ];
    const tasks = taskOrder.flatMap(s => {
      const before = beforeCfg.tasks[s.key], after = afterCfg.tasks[s.key];
      if (!before || !after) return [];
      const rows = fields(before,after,routeFields(s.key));
      return rows.length ? [{title:`${s.business} / ${s.label}`, rows}] : [];
    });
    const modelFields = [
      ['显示名称', m => m.name, String],
      ['上下文容量', m => m.context_tokens, formatCapacity],
      ['最大输出', m => m.max_output_tokens, formatCapacity],
      ['推理选项', m => m.efforts, values => values.map(effortLabel).join(' / ')],
      ['图片识别（多模态）', m => m.supports_vision ?? null, value => value == null ? '未标记' : value ? '已勾选' : '未勾选'],
      ['核实状态', m => m.verified, value => value ? '已核实' : '未核实'],
      ['核实依据', m => m.verification_note, value => value || '空']
    ];
    const previous = new Map(beforeCfg.models.map(m => [m.id,m]));
    const next = new Map(afterCfg.models.map(m => [m.id,m]));
    const models = afterCfg.models.flatMap(m => {
      const old = previous.get(m.id);
      const rows = fields(old,m,modelFields);
      return rows.length ? [{kind:old ? 'updated' : 'added', title:m.id, rows}] : [];
    });
    for (const m of beforeCfg.models) {
      if (!next.has(m.id)) models.push({kind:'removed', title:m.id, rows:[{field:'显示名称', old:m.name, now:null}]});
    }
    const previousOrder = [...previous.keys()].filter(id => next.has(id));
    const nextOrder = [...next.keys()].filter(id => previous.has(id));
    return {tasks, models, reordered:!equal(previousOrder,nextOrder)};
  }
  function diffValues(row) {
    return `${row.old != null ? `<span class="ms-diff-old">${html(row.old)}</span>` : ''}
      ${row.old != null && row.now != null ? '<span class="ms-diff-arrow" aria-label="变更为">→</span>' : ''}
      ${row.now != null ? `<span class="ms-diff-new">${html(row.now)}</span>` : ''}`;
  }
  function renderStructuredDiff(diff, {emptyText = '该对比视角下没有任何参数变化。'} = {}) {
    const {tasks, models, reordered} = diff;
    const labels = {added:['新增模型','green'], updated:['修改模型','accent'], removed:['删除模型','red']};
    const item = ({title, rows, kind}) => `<div class="ms-diff-item">
      <div class="ms-diff-item-head"><strong>${kind ? `${labels[kind][0]}：` : ''}${html(title)}</strong>${tag(kind ? labels[kind][0] : `${rows.length} 处字段改动`, kind ? labels[kind][1] : 'accent')}</div>
      ${rows.map(row => `<div class="ms-diff-row"><span>${html(row.field)}</span><div class="ms-diff-values">${diffValues(row)}</div></div>`).join('')}
    </div>`;
    if (!tasks.length && !models.length && !reordered) return `<p class="ms-empty">${html(emptyText)}</p>`;
    return `${tasks.length ? `<h4>业务环节变更（${tasks.length} 项）</h4>${tasks.map(item).join('')}` : ''}
      ${models.length || reordered ? `<h4>模型目录变更${models.length ? `（${models.length} 项）` : ''}</h4>${models.map(item).join('')}${reordered ? '<p class="ms-empty">已有模型的目录顺序已调整。</p>' : ''}` : ''}`;
  }
  function reviewPanel() {
    if (!review) return '';
    const vision = review.vision_warnings || [];
    const warnings = review.warnings.filter(w => !vision.includes(w));
    const compatibility = importedDraft?.notes || [];
    const importNotice = compatibility.length
      ? `<div class="model-settings-notice ms-import-notes"><strong>导入兼容提示</strong><ul>${compatibility.map(item => `<li>${html(item)}</li>`).join('')}</ul></div>`
      : '';
    return `<dialog class="ms-review-dialog" aria-labelledby="ms-review-title">
      <section class="model-settings-review" aria-label="发布预览">
        <header><h3 id="ms-review-title" tabindex="-1">发布配置版本 v${html(saved.version+1)}</h3></header>
        ${importNotice}
        ${visionWarning(vision)}
        <p class="model-settings-notice">发布后，新任务使用新版本；进行中的任务及从检查点恢复的任务沿用各自原有快照。保存配置本身不调用模型。</p>
        <div class="ms-diff-box">${renderStructuredDiff(computeConfigDiff(saved.configuration,draft,saved.tasks))}</div>
        <p class="model-settings-notice">新任务使用这些配置后，换模型可能影响准确性、信息完整性与引用可靠性；推理程度和备用尝试可能增加等待及费用。保存配置本身不调用模型。</p>
        <details class="ms-adv-details"><summary>查看待核实事项（${warnings.length} 项）</summary><ul>${warnings.map(w => `<li>${html(w)}</li>`).join('')}</ul></details>
        ${field('修改说明（选填）', `<textarea id="ms-note" maxlength="1000">${html(note)}</textarea>`)}
        ${error ? `<p class="model-settings-error" role="alert">${html(error)}</p>` : ''}
        ${busy ? '<p class="model-settings-status" role="status">正在处理配置，请稍候…</p>' : ''}
        <div class="model-settings-actions ms-modal-actions">${button('继续编辑','data-ms="close-review"')}${button('发布配置版本','data-ms="publish"',true)}</div>
      </section>
    </dialog>`;
  }
  function footer(count, catalogChanged) {
    const summary = [count && `${count} 个环节已修改`, catalogChanged && '模型目录已修改'].filter(Boolean).join(' · ');
    return `<div class="model-settings-footer${hasDraft() ? ' model-settings-footer--dirty' : ''}">
      <div><strong class="ms-footer-summary">${dot(hasDraft() ? 'accent' : 'green')}${summary || (editor ? '正在编辑模型' : '没有未保存修改')}</strong>
        <p class="model-settings-muted">${restoredFrom ? `已恢复 v${html(restoredFrom)} 为草稿，尚未发布。` : '草稿保留在当前页面；刷新或离开页面前会提醒。'}</p></div>
      <div class="model-settings-actions">
        ${count ? button('定位已改环节','data-ms="locate-dirty"') : ''}
        ${button('撤销全部修改','data-ms="discard"',false,!hasDraft())}
        ${button('预览发布','data-ms="preview"',true,!dirty()||!!editor||merges.length>0||conflict)}
      </div>
    </div>`;
  }
  function renderConflicts() {
    const describe = (item, value) => item.kind === 'task' ? brief(value, item.key) : (value ? JSON.stringify(value) : '已删除模型条目');
    return `${conflict ? `<div class="model-settings-notice">草稿没有丢失。加载最新配置后，可逐项核对双方修改。${button('加载最新版本并核对','data-ms="reconcile"')}</div>` : ''}
      ${merges.map((m,i) => `<div class="model-settings-conflict"><strong>${html(m.label)}：双方均已修改</strong>
        <p>我的草稿：${html(describe(m,m.mine))}</p>
        <p>最新配置：${html(describe(m,m.theirs))}</p>
        <div class="model-settings-actions">${button('保留我的修改',`data-ms-resolve="${i}" data-choice="mine"`)}${button('采用最新修改',`data-ms-resolve="${i}" data-choice="theirs"`)}</div>
      </div>`).join('')}`;
  }
  function closeModal() {
    if (busy) return;
    const trigger = modalTrigger;
    modalTrigger = null;
    if (editor) {
      editor = null;
      priceDraft = null;
    }
    review = null;
    error = '';
    render();
    const opener = trigger && root.querySelector(trigger);
    if (opener && !opener.disabled) opener.focus({preventScroll:true});
    else root.querySelector('[data-ms="preview"]:enabled, [data-ms-tab][aria-selected="true"]')?.focus({preventScroll:true});
  }
  function render() {
    if (!root || !saved) return;
    // A field can change before the browser dispatches the queued details toggle.
    advanced = root.querySelector('[data-ms-advanced]')?.open ?? advanced;
    const oldModal = root.querySelector('.ms-modal-dialog[open], .ms-review-dialog[open]');
    const modalScroll = oldModal?.scrollTop ?? 0;
    picker = null;
    if (!dirty()) resetImportedDraft();
    const count = changedTasks().length, catalogChanged = !equal(draft.models,saved.configuration.models);
    const tabs = [
      ['tasks','业务配置', count ? tag(`改 ${count}`,'accent') : tag(saved.tasks.length)],
      ['models','模型目录', catalogChanged ? tag('已修改','accent') : tag(draft.models.length)],
      ['history','版本历史', tag(saved.history.length)]
    ];
    root.innerHTML = `<section class="model-settings">
      <header class="model-settings-title">
        <h2>模型管理</h2>
        <span class="ms-catalog-updated">最近更新：${html(timeLabel(saved.sync?.last_attempt_at || saved.sync?.last_success_at, '尚未同步'))}</span>
      </header>
      <div class="ms-configuration-tools">
        <p class="model-settings-muted">配置发布后用于新任务，进行中及恢复的任务沿用原配置。未核实的模型不能新选，接口未提供的容量可留空。</p>
        <div class="ms-transfer-actions">
          <span class="ms-version-chip">${saved.version ? `最新保存 v${html(saved.version)}` : '环境默认值'}</span>
          ${button('导出配置','data-ms="open-export"')}
          ${button('导入配置','data-ms="open-import"'+(importBlocked()?' title="请先保存或撤销当前草稿，再导入配置"':''),false,importBlocked())}
        </div>
      </div>
      ${editor || review ? '' : `<p class="model-settings-status" role="status" aria-live="polite">${html(busy ? '正在处理配置，请稍候…' : message)}</p>`}
      <div class="model-settings-tabs" role="tablist" aria-label="模型管理页面">
        ${tabs.map(([key,label,badge]) => `<button type="button" id="ms-tab-${key}" role="tab" aria-label="${label}" aria-controls="ms-panel" aria-selected="${tab === key}" tabindex="${tab === key ? 0 : -1}" data-ms-tab="${key}">${label}<span aria-hidden="true">${badge}</span></button>`).join('')}
      </div>
      <div id="ms-panel" role="tabpanel" aria-labelledby="ms-tab-${tab}">${tab === 'tasks' ? renderTasks() : tab === 'models' ? renderModels() : renderHistory()}</div>
      ${error && !editor && !review ? `<div class="model-settings-error" role="alert">${html(error)}</div>` : ''}
      ${renderConflicts()}
      ${footer(count,catalogChanged)}
      ${editor ? modelForm() : reviewPanel()}
    </section>`;
    if (busy) root.querySelectorAll('button,input,select,textarea').forEach(el => {el.disabled = true;});
    const modal = root.querySelector('.ms-modal-dialog, .ms-review-dialog');
    if (modal) {
      modal.addEventListener('cancel', e => {e.preventDefault();closeModal();});
      modal.showModal();
      if (review) modal.querySelector('h3').focus({preventScroll:true});
      modal.scrollTop = modalScroll;
    }
    root.dispatchEvent(new CustomEvent('model-settings:draft-change', {bubbles:true, detail:{dirty:hasDraft()}}));
  }
  async function action(fn) {
    if (busy) return;
    busy=true;error='';render();
    try { await fn(); }
    catch (e) {error=[e.message,...(e.problems||[])].join('\n');if(e.status===409){conflict=true;review=null;}}
    finally {busy=false;render();}
  }
  async function reconcile() {
    const latest=await request(''),old=saved.configuration,ours=copy(draft),merged=copy(latest.configuration);
    merges=[];
    for (const s of latest.tasks) {
      const a=old.tasks[s.key],b=ours.tasks[s.key],c=latest.configuration.tasks[s.key];
      if(b && !equal(a,b)){merged.tasks[s.key]=b;if(!equal(a,c)&&!equal(b,c))merges.push({kind:'task',key:s.key,label:`${s.business} / ${s.label}`,mine:b,theirs:c});}
    }
    for (const id of new Set([...old.models,...ours.models].map(m=>m.id))) {
      const a=old.models.find(v=>v.id===id),b=ours.models.find(v=>v.id===id),c=latest.configuration.models.find(v=>v.id===id);
      if(!equal(a,b)){
        const index=merged.models.findIndex(v=>v.id===id);
        if(b){if(index<0)merged.models.push(b);else merged.models[index]=b;}
        else merged.models=merged.models.filter(v=>v.id!==id);
        if(!equal(a,c)&&!equal(b,c))merges.push({kind:'model',key:id,label:id,mine:b,theirs:c});
      }
    }
    saved=latest;draft=merged;conflict=false;review=null;restoredFrom=null;
    message=merges.length?'请逐项选择如何处理双方修改。':'已保留你的修改，并载入其他管理员的新配置；请重新预览。';
  }
  async function handleClick(event) {
    const b=event.target.closest('button');if(!b || !root?.contains(b) || b.disabled || busy)return;
    if(b.hasAttribute('data-ms-picker')){if(picker?.index===Number(b.dataset.msPicker))closePicker(true);else openPicker(Number(b.dataset.msPicker));return;}
    if(b.hasAttribute('data-ms-option')){chooseModel(picker.index,b.dataset.msOption);return;}
    if(b.hasAttribute('data-ms-interface')){const field=b.dataset.msInterface;if(editor&&meta(editor.id)[field]!=null){startEdit();editor[field]=meta(editor.id)[field];render();}return;}
    const refreshFocus = () => {
      const selector = [...b.attributes].filter(attr => attr.name.startsWith('data-ms-') || attr.name === 'data-version' || attr.name === 'data-ms')
        .map(attr => `[${attr.name}="${CSS.escape(attr.value)}"]`).join('');
      render();
      if (selector) root.querySelector(selector)?.focus({preventScroll:true});
    };
    if(b.dataset.msTab){tab=b.dataset.msTab;refreshFocus();return;}
    if(b.dataset.msTask){task=b.dataset.msTask;business=saved.tasks.find(s=>s.key===task).business;refreshFocus();return;}
    if(b.dataset.msTaskFilter){taskFilter=b.dataset.msTaskFilter;refreshFocus();return;}
    if(b.dataset.msCatalogFilter){catalogFilter=b.dataset.msCatalogFilter;refreshFocus();return;}
    if(b.dataset.msUsage){
      tab='tasks';taskFilter='all';taskQuery=b.dataset.msUsage;exactTaskModel=taskQuery;
      const entry=modelUsage(taskQuery)[0];
      if(entry){task=entry.key;business=entry.business;}
      render();root.querySelector('#ms-task-search')?.focus({preventScroll:true});return;
    }
    if(b.dataset.msHistory){
      const version=Number(b.dataset.msHistory);
      expandedHistory.set(version,!(expandedHistory.get(version) ?? (version===saved.version)));refreshFocus();return;
    }
    if(b.dataset.msHistoryMode){
      historyCompareMode.set(Number(b.dataset.version),b.dataset.msHistoryMode);refreshFocus();return;
    }
    if(b.hasAttribute('data-ms-remove')){editFallbacks(items => items.splice(Number(b.dataset.msRemove),1));return;}
    if(b.hasAttribute('data-ms-move')){startEdit();const i=Number(b.dataset.msMove),j=i+Number(b.dataset.dir);[current().fallbacks[i],current().fallbacks[j]]=[current().fallbacks[j],current().fallbacks[i]];render();return;}
    if(b.hasAttribute('data-ms-delete-model')){
      if(editor){message='请先保存到草稿或取消正在编辑的模型，再删除。';render();return;}
      const id=b.dataset.msDeleteModel;
      const uses=saved.tasks.flatMap(s=>{
        const cfg=draft.tasks[s.key],positions=[];
        if(cfg.primary.model===id)positions.push('主模型');
        cfg.fallbacks.forEach((c,i)=>{if(c.model===id)positions.push(`备用模型 ${i+1}`);});
        return positions.map(position=>`${s.business} / ${s.label}（${position}）`);
      });
      if(uses.length){error=`暂不能删除 ${id}，请先调整以下环节的模型引用：\n${uses.join('\n')}`;message='模型目录未删除任何条目。';render();return;}
      return action(async()=>{
        if(!await window.workflowConfirm(`确认从模型目录删除“${id}”？删除先进入草稿，发布后新任务将不能再选择它；旧版本、进行中及恢复任务的原有快照保留。`,'删除模型'))return;
        startEdit();draft.models=draft.models.filter(m=>m.id!==id);
        message=`模型 ${id} 已从草稿移除，尚未发布；可撤销全部修改。`;
      });
    }
    if(b.dataset.msModel){
      priceDraft=null;error='';message='';
      editor={...copy(model(b.dataset.msModel)),original:b.dataset.msModel};
      modalTrigger=`[data-ms-model="${CSS.escape(b.dataset.msModel)}"]`;render();return;
    }
    if(b.hasAttribute('data-ms-resolve')){const i=Number(b.dataset.msResolve),m=merges[i],chosen=copy(b.dataset.choice==='mine'?m.mine:m.theirs);if(m.kind==='task')draft.tasks[m.key]=chosen;else{draft.models=draft.models.filter(v=>v.id!==m.key);if(chosen)draft.models.push(chosen);}merges.splice(i,1);render();return;}
    if(b.hasAttribute('data-ms-restore')){
      if(hasDraft()){message='请先保存或撤销现有草稿，再恢复历史版本。';render();return;}
      return action(async()=>{const result=await request('/versions/'+Number(b.dataset.msRestore)+'/restore',{expected_revision:saved.revision});draft=result.configuration;restoredFrom=result.restored_from;review=null;message=result.message;});
    }
    switch(b.dataset.ms){
      case 'adjust-sync': return window.switchSettingsTab('system');
      case 'sync':if(hasDraft())return;return action(async()=>{
        if(!await window.workflowConfirm('将从内部模型接口读取模型信息；有变化会直接发布新的配置版本，新任务使用新值，进行中任务不受影响','同步模型目录'))return;
        try {
          accept(await request('/sync', {}));
        } catch (syncError) {
          // The server may have recorded an attempt even if the request failed.
          const latest = await request('').catch(() => null);
          if (latest) saved.sync = latest.sync;
          throw syncError;
        }
        syncReportOpen=false;showZeroSyncCats=false;message='模型目录同步完成，请核对同步报告。';
      });
      case 'save-price':{
        const value=root.querySelector('#ms-price-value').value,noteValue=root.querySelector('#ms-price-note').value;
        priceDraft={value,note:noteValue};const price=value===''?null:Number(value);
        if(price!==null&&(!Number.isFinite(price)||price<0||price>1000000)){error='价格须为 0 至 1,000,000 的有限数值。';render();return;}
        return action(async()=>{const response=await request('/sync/models/'+encodeURIComponent(editor.id)+'/price',{manual_price:price,note:noteValue},'PUT');saved.sync=response.sync;message='显示价格已保存，配置版本未改变。';});
      }

      case 'open-export': return openExport(b);
      case 'open-import': return openImport(b);
      case 'reload': return load();
      case 'add-fallback': {
        const m = draft.models.find(m => !unavailable(m) && !candidates(current()).some(c => c.model === m.id));
        if (!m) {message='没有可添加的其他已核实且未下线模型，请先维护模型目录。';render();return;}
        editFallbacks(items => items.push({model:m.id,reasoning:'default',max_tokens:Math.min(current().primary.max_tokens,m.max_output_tokens??current().primary.max_tokens)}));
        break;
      }
      case 'new-model':
        if(editor)return;
        error='';message='';priceDraft=null;
        editor={id:'',name:'',efforts:['default'],context_tokens:null,max_output_tokens:null,verified:false,verification_note:''};
        modalTrigger='[data-ms="new-model"]';render();break;
      case 'cancel-model':
      case 'close-review':closeModal();break;
      case 'toggle-sync-report':syncReportOpen=!syncReportOpen;refreshFocus();break;
      case 'locate-dirty': {
        const entry=changedTasks()[0];
        tab='tasks';taskQuery='';exactTaskModel=null;taskFilter='dirty';
        if(entry){task=entry.key;business=entry.business;}
        render();root.querySelector(`[data-ms-task="${CSS.escape(task)}"]`)?.focus();break;
      }
      case 'discard-task':
        startEdit();draft.tasks[task]=copy(saved.configuration.tasks[task]);
        message='已撤销本环节修改。';render();root.querySelector('[data-ms-picker="-1"]')?.focus({preventScroll:true});break;
      case 'discard':if(window.workflowConfirm && !await window.workflowConfirm('撤销全部未保存的模型配置修改？已保存版本不受影响。','撤销修改'))return;resetImportedDraft();draft=copy(saved.configuration);editor=null;review=null;restoredFrom=null;merges=[];conflict=false;error='';message='已撤销全部草稿修改。';render();break;
      case 'preview':return action(async()=>{const result=await request('/check',{expected_revision:saved.revision,configuration:draft,restored_from:restoredFrom});if(!result.valid){error=result.errors.join('\n');review=null;}else{review=result;modalTrigger='[data-ms="preview"]';message='配置检查完成，没有调用模型。';}});
      case 'publish': {
        let published = false;
        await action(async () => {
          const response = await request('/publish',{expected_revision:saved.revision,configuration:draft,note,restored_from:restoredFrom});
          accept(response);
          modalTrigger = null;
          note = '';
          message = response.message;
          tab = 'history';
          published = true;
        });
        if (published) root.querySelector('#ms-tab-history')?.focus();
        return;
      }
      case 'reconcile':return action(reconcile);
    }
  }
  surface.addEventListener('click',e=>{if(e.target.closest('#model-settings-root'))handleClick(e).catch(()=>{error='操作未完成，草稿已保留，请重试。';busy=false;render();});});
  surface.addEventListener('change',e=>{
    if(!root?.contains(e.target)||busy||!saved)return;
    const el=e.target;
    if(el.id==='ms-business'){
      business=el.value;task=saved.tasks.find(s=>s.business===business).key;
      taskQuery='';exactTaskModel=null;taskFilter='all';render();root.querySelector('#ms-business')?.focus({preventScroll:true});return;
    }
    if(el.id==='ms-sync-show-zero'){
      showZeroSyncCats=el.checked;
      root.querySelectorAll('.ms-sync-report section').forEach(section=>{section.hidden=!showZeroSyncCats&&!section.querySelector('ul');});
      return;
    }
    if(el.hasAttribute('data-ms-candidate')){
      startEdit();const i=Number(el.dataset.msCandidate),field=el.dataset.field,c=i<0?current().primary:current().fallbacks[i];c[field]=field==='max_tokens'?Number(el.value):el.value;
      if(field==='model' && !model(c.model)?.efforts.includes(c.reasoning)){c.reasoning='default';message='新模型未声明原推理选项，已改为模型默认；输出长度仍保留，请检查能力限制。';}
      render();root.querySelector(`[data-ms-candidate="${i}"][data-field="${field}"]`)?.focus({preventScroll:true});return;
    }
    if(el.dataset.msRoute){
      startEdit();current()[el.dataset.msRoute]=el.value===''?null:Number(el.value);
      if(el.dataset.msRoute==='max_http_attempts' && quickPostwrite()) manualAttemptLimits.set(current(), current().max_http_attempts);
      render();
    }
  });
  surface.addEventListener('input',e=>{
    if(!root?.contains(e.target)||busy)return;
    if(e.target.id==='ms-note')note=e.target.value;
    if(e.target.id==='ms-picker-search'){pickerResults(e.target.value);return;}
    if(e.target.id==='ms-catalog-search'){
      catalogQuery=e.target.value;
      const entries=catalogEntries();
      root.querySelector('.ms-catalog-filters').innerHTML=entries.pills;
      root.querySelector('.model-settings-catalog').innerHTML=entries.cards;
      return;
    }
    if(e.target.id==='ms-task-search'){
      taskQuery=e.target.value;exactTaskModel=null;
      root.querySelector('.model-settings-stages').innerHTML=renderStages();
      return;
    }
    if(['ms-price-value','ms-price-note'].includes(e.target.id)){priceDraft={value:root.querySelector('#ms-price-value').value,note:root.querySelector('#ms-price-note').value};return;}

    if(editor && e.target.name && e.target.closest('#ms-model-form')){
      const el=e.target;
      editor[el.name]=el.type==='checkbox'?el.checked:el.name==='efforts'?el.value.split(/[,，]/).map(v=>v.trim()).filter(Boolean):['context_tokens','max_output_tokens'].includes(el.name)?(el.value===''?null:Number(el.value)):el.value;
    }
  });
  surface.addEventListener('submit',e=>{
    if(e.target.getAttribute('id')!=='ms-model-form')return;e.preventDefault();if(busy)return;
    const m={...copy(editor)};delete m.original;
    const problems=[];
    if(!/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$/.test(m.id))problems.push('模型标识须为 1 至 100 位字母、数字或 . _ : / -');
    if(!m.name.trim()||m.name.length>100)problems.push('请填写 1 至 100 字的显示名称');
    if(!editor.original && model(m.id))problems.push('该模型标识已存在');
    if(!m.efforts.includes('default')||new Set(m.efforts).size!==m.efforts.length||m.efforts.some(v=>!/^[a-z][a-z0-9_-]{0,31}$/.test(v)))problems.push('推理选项须为英文值，不重复且保留 default');
    for(const key of ['context_tokens','max_output_tokens'])if(m[key]!==null&&(!Number.isInteger(m[key])||m[key]<1024||m[key]>100000000))problems.push('容量须为 1,024 至 100,000,000 的整数，未知可留空');
    if(m.context_tokens!==null&&m.max_output_tokens!==null&&m.max_output_tokens>=m.context_tokens)problems.push('最大输出必须小于上下文容量');
    if(m.verified&&!m.verification_note.trim())problems.push('标记已核实前，请填写核实依据');
    if(problems.length){root.querySelector('#ms-model-error').textContent=problems.join('；');return;}
    startEdit();const index=draft.models.findIndex(v=>v.id===editor.original);if(index<0)draft.models.push(m);else draft.models[index]=m;const trigger=modalTrigger;editor=null;priceDraft=null;modalTrigger=null;
    message='模型目录已更新到草稿，尚未保存版本。';render();
    (trigger && root.querySelector(trigger) || root.querySelector('[data-ms="new-model"]'))?.focus({preventScroll:true});
  });
  surface.addEventListener('keydown',e=>{
    if(root?.contains(e.target)&&e.target.hasAttribute('data-ms-picker')&&['ArrowDown','ArrowUp'].includes(e.key)&&!busy){e.preventDefault();openPicker(Number(e.target.dataset.msPicker));return;}
    if(picker&&root?.contains(e.target)){
      if(e.key==='Escape'){e.preventDefault();closePicker(true);return;}
      if(e.target.id==='ms-picker-search'&&['ArrowDown','ArrowUp','Enter'].includes(e.key)){
        e.preventDefault();const enabled=picker.matches.map((m,i)=>!pickerDisabledReason(m,picker.index)?i:-1).filter(i=>i>=0);
        if(e.key==='Enter'){if(picker.active>=0)chooseModel(picker.index,picker.matches[picker.active].id);return;}
        if(!enabled.length)return;const old=enabled.indexOf(picker.active);picker.active=enabled[(old+(e.key==='ArrowDown'?1:old<0?0:-1)+enabled.length)%enabled.length];
        root.querySelectorAll('[data-ms-option]').forEach((el,i)=>el.classList.toggle('ms-option-active',i===picker.active));
        e.target.setAttribute('aria-activedescendant','ms-option-'+picker.active);root.querySelector('#ms-option-'+picker.active)?.scrollIntoView({block:'nearest'});return;
      }
    }
    if(!root?.contains(e.target)||!e.target.matches('[data-ms-tab]')||!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;
    const tabs=[...root.querySelectorAll('[data-ms-tab]')],i=tabs.indexOf(e.target),j=e.key==='Home'?0:e.key==='End'?tabs.length-1:(i+(e.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;
    e.preventDefault();tabs[j].click();root.querySelector('#'+tabs[j].id)?.focus();
  });
  surface.addEventListener('click',e=>{if(picker&&!e.target.closest('.ms-picker'))closePicker();});
  surface.addEventListener('focusin',e=>{if(picker&&!e.target.closest('.ms-picker'))closePicker();});
  window.addEventListener('beforeunload',e=>{if(hasDraft()){e.preventDefault();e.returnValue='';}});
  return {load, hasDraft, timeLabel, syncFrequencyLabel, syncScheduleLabel, applySyncStatus};
})();
