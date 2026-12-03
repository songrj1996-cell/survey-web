// Administrator configuration A/B. Publishing stores versions; business routing is not connected yet.
window.ModelSettings = (() => {
  const copy = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  const canonical = value => Array.isArray(value) ? value.map(canonical) : value && typeof value === 'object' ? Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])])) : value;
  const equal = (a, b) => JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
  const html = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const effortLabel = value => ({default:'模型默认',none:'不推理',minimal:'最低',low:'低',medium:'中',high:'高',xhigh:'极高',max:'最高'}[value] || value);
  let root, saved, draft, tab = 'tasks', business = '', task = '', editor = null;
  let busy = false, loading = null, review = null, restoredFrom = null, note = '', message = '', error = '', conflict = false, merges = [];
  let advanced = false, catalogQuery = '', picker = null, priceDraft = null;
  let importedDraft = null;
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
  const deletedModels = () => saved.configuration.models.filter(m => !model(m.id));
  const model = id => draft.models.find(m => m.id === id);
  const current = () => draft.tasks[task];
  const button = (label, attrs = '', primary = false, disabled = false) => `<button type="button" class="btn ${primary?'btn--primary':'btn--ghost'}" ${attrs} ${disabled?'disabled':''}>${label}</button>`;
  function timeLabel(value) {
    const date = new Date(value);
    return Number.isFinite(date.getTime()) ? new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai',dateStyle:'short',timeStyle:'medium'}).format(date) + ' +08:00' : '时间未记录';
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
  async function load() {
    root = document.getElementById('model-settings-root');
    if (!root) return;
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
    const models = config.models.map(({id, name, efforts, context_tokens, max_output_tokens, verified, verification_note}) =>
      ({id, name, efforts, context_tokens, max_output_tokens, verified, verification_note}));
    const tasks = Object.fromEntries(saved.tasks.map(({key}) => {
      const {primary, fallbacks, timeout_seconds, max_http_attempts} = config.tasks[key];
      return [key, {primary: exportCandidate(primary), fallbacks: fallbacks.map(exportCandidate), timeout_seconds, max_http_attempts}];
    }));
    return {
      export_format: configurationFormat,
      exported_at: new Date().toISOString(),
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
        else root.querySelector('.model-settings-review h3')?.focus();
      } catch (e) {
        showError([e.message, ...(e.problems || []), ...(e.warnings || []).map(w => '提示：' + w)]);
      } finally {
        setWorking('');
      }
    });
  }
  function tags(m) {
    const info=meta(m.id),health=info.health_status;
    const healthClass=['healthy','ok','good'].includes(String(health).toLowerCase())?'good':['unhealthy','error','down'].includes(String(health).toLowerCase())?'bad':'unknown';
    return `<span class="ms-tags">${(info.input_capabilities||[]).some(v=>['image','vision'].includes(v.toLowerCase()))?'<span>支持图片</span>':''}${!m.verified?'<span>未核实</span>':''}${info.deprecated_at?'<span class="ms-warning">已下线</span>':''}${info.missing_since?'<span class="ms-warning">接口已不再返回该模型</span>':''}${health?`<span><i class="ms-health ms-health--${healthClass}"></i>${html(health)}</span>`:''}</span>`;
  }
  function mismatch(id) {
    const item=(saved.sync?.last_report?.max_tokens_mismatch||[]).find(v=>v.id===id);
    return item?`<p class="ms-warning">接口的 max_tokens 为 ${item.max_tokens}，与最大输出 ${item.max_output_tokens} 不一致，请向接口维护方确认</p>`:'';
  }
  function chooseModel(index, id) {
    const selected=model(id);if(!selected || unavailable(selected))return;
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
    list.innerHTML=picker.matches.length?picker.matches.map((m,i)=>`<button type="button" role="option" id="ms-option-${i}" aria-selected="${m.id===picker.selected}" aria-disabled="${!!unavailable(m)}" data-ms-option="${html(m.id)}" ${unavailable(m)?'disabled':''}><strong>${html(m.name)}</strong><small>${html(m.id)} · 上下文 ${capacityLabel(m.context_tokens)} · ${html(priceLabel(m.id))}</small>${tags(m)}${unavailable(m)?`<small>${html(unavailable(m))}</small>`:''}</button>`).join(''):'<p role="status">没有匹配的模型</p>';
    root.querySelector('#ms-picker-search')?.removeAttribute('aria-activedescendant');
  }
  function openPicker(index) {
    closePicker();const trigger=root.querySelector(`[data-ms-picker="${index}"]`),c=index<0?current().primary:current().fallbacks[index];
    picker={index,selected:c.model,active:-1,matches:[]};trigger.setAttribute('aria-expanded','true');
    trigger.insertAdjacentHTML('afterend','<div class="ms-picker-panel"><input id="ms-picker-search" role="combobox" aria-label="搜索模型" aria-expanded="true" aria-controls="ms-picker-list" aria-autocomplete="list" placeholder="搜索模型名称或标识…"><div id="ms-picker-list" role="listbox" aria-label="模型搜索结果"></div></div>');
    pickerResults();root.querySelector('#ms-picker-search').focus();
  }
  function selector(candidate,index,name) {
    const m=model(candidate.model);
    return `<div class="ms-picker"><span>${name}</span><button type="button" role="combobox" aria-label="${name}" aria-expanded="false" aria-haspopup="listbox" aria-controls="ms-picker-list" data-ms-picker="${index}" data-ms-candidate="${index}" data-field="model">${html(m?m.name:candidate.model?candidate.model+'（目录缺失）':'尚未配置')}<span aria-hidden="true"> ▾</span></button>${m?tags(m):''}</div>`;
  }
  function candidateFields(candidate, index) {
    const m = model(candidate.model), supported = m?.efforts || ['default'];
    const values = supported.includes(candidate.reasoning) ? supported : [candidate.reasoning,...supported];
    const name = index < 0 ? '主模型' : `备用模型 ${index+1}`;
    return `<div class="model-settings-fields">${selector(candidate,index,name)}<label>推理程度<select aria-label="${name}推理程度" data-ms-candidate="${index}" data-field="reasoning">${values.map(v=>`<option value="${html(v)}" ${v===candidate.reasoning?'selected':''}>${html(effortLabel(v))}${supported.includes(v)?'':'（目录未声明）'}</option>`).join('')}</select></label></div>`;
  }
  function renderTasks() {
    const groups = [...new Set(saved.tasks.map(s=>s.business))], selected = saved.tasks.find(s=>s.key===task), cfg = current();
    return `<div class="model-settings-business"><label for="ms-business">业务</label><select id="ms-business">${groups.map(g=>`<option ${g===business?'selected':''}>${html(g)}</option>`).join('')}</select><span>${saved.tasks.filter(s=>s.business===business).length} 个环节</span></div><div class="model-settings-workspace"><nav class="model-settings-stages" aria-label="业务环节">${saved.tasks.filter(s=>s.business===business).map(s=>`<button type="button" data-ms-task="${s.key}" aria-pressed="${s.key===task}"><strong>${html(s.label)}${equal(draft.tasks[s.key],saved.configuration.tasks[s.key])?'':' · 已修改'}</strong><small>${html(draft.tasks[s.key].primary.model || '尚未配置')}</small></button>`).join('')}</nav><section class="model-settings-editor"><h3>${html(selected.label)}</h3><p class="model-settings-muted">${html(selected.business)} · 仅调整此环节，其他环节独立配置</p>${candidateFields(cfg.primary,-1)}<details data-ms-advanced ${advanced?'open':''}><summary>高级设置：输出长度与请求限制</summary><div class="model-settings-fields"><label>主模型最大输出（tokens）<input aria-label="主模型最大输出" type="number" min="1024" step="1" value="${cfg.primary.max_tokens}" data-ms-candidate="-1" data-field="max_tokens"></label><label>单次最长等待（秒）<input aria-label="单次最长等待" type="number" min="1" step="1" placeholder="沿用原有规则" value="${cfg.timeout_seconds??''}" data-ms-route="timeout_seconds"></label><label>真实请求上限（包含重试和备用）<input aria-label="真实请求上限" type="number" min="1" max="100" step="1" placeholder="沿用原有规则" value="${cfg.max_http_attempts??''}" data-ms-route="max_http_attempts"></label></div></details><div class="model-settings-section"><div class="model-settings-title"><h4>备用模型</h4>${button('＋ 添加备用','data-ms="add-fallback"',false,cfg.fallbacks.length>=16)}</div><p class="model-settings-muted">按顺序尝试，每个模型使用自己的参数。发布后用于新任务；正在运行的任务沿用原配置。</p>${cfg.fallbacks.length?cfg.fallbacks.map((c,i)=>`<div class="model-settings-fallback"><div class="model-settings-title"><span>备用 ${i+1}</span><div class="model-settings-actions">${button('上移',`data-ms-move="${i}" data-dir="-1" aria-label="上移备用 ${i+1}"`,false,i===0)}${button('下移',`data-ms-move="${i}" data-dir="1" aria-label="下移备用 ${i+1}"`,false,i===cfg.fallbacks.length-1)}${button('移除',`data-ms-remove="${i}" aria-label="移除备用 ${i+1}"`)}</div></div>${candidateFields(c,i)}<label class="model-settings-cap">最大输出（tokens）<input aria-label="备用 ${i+1}最大输出" type="number" min="1024" step="1" value="${c.max_tokens}" data-ms-candidate="${i}" data-field="max_tokens"></label></div>`).join(''):'<p class="model-settings-muted">未设置备用，保留失败后停止的配置。</p>'}</div><p class="model-settings-notice">未核实的模型不能被新选。请先在模型目录填写核实依据；接口未提供的容量可留空。</p></section></div>`;
  }
  function modelForm() {
    const m = editor;
    const info=meta(m.id);
    return `<form id="ms-model-form" class="model-settings-editor"><h3>${m.original?'编辑模型':'新增模型'}</h3><div class="model-settings-fields"><label>模型标识<input name="id" aria-label="模型标识" value="${html(m.id)}" maxlength="100" ${m.original?'readonly':''} required></label><label>显示名称<input name="name" aria-label="显示名称" value="${html(m.name)}" maxlength="100" required></label><label>上下文容量（tokens）<input name="context_tokens" aria-label="上下文容量" type="number" min="1024" step="1" placeholder="未知，留空" value="${m.context_tokens??''}">${interfaceHint('context_tokens',info)}</label><label>最大输出（tokens）<input name="max_output_tokens" aria-label="模型最大输出" type="number" min="1024" step="1" placeholder="未知，留空" value="${m.max_output_tokens??''}">${interfaceHint('max_output_tokens',info)}</label></div>${mismatch(m.id)}${m.original?priceEditor():''}<label>支持的推理选项（英文值，以逗号分隔）<input name="efforts" aria-label="支持的推理选项" value="${html(m.efforts.join(', '))}" required></label><p class="model-settings-muted">保留 default（模型默认），其余选项以实际服务支持为准，例如 medium、high。</p><label class="model-settings-checkbox"><input name="verified" type="checkbox" ${m.verified?'checked':''}>已按实际模型服务资料核实以上能力</label><label>核实依据<textarea name="verification_note" aria-label="核实依据" maxlength="1000" placeholder="填写资料来源、版本或核对说明；不要填写密钥">${html(m.verification_note)}</textarea></label><p class="model-settings-muted">这是管理员声明；本页面不会发起真实模型测试。</p><p class="model-settings-error" id="ms-model-error" role="alert"></p><div class="model-settings-actions"><button type="submit" class="btn btn--primary">保存到草稿</button>${button('取消','data-ms="cancel-model"')}</div></form>`;
  }
  function interfaceHint(field,info) {
    return `<small class="model-settings-muted">接口值：${info[field]??'未提供'}</small>${button('恢复为接口值',`data-ms-interface="${field}" aria-label="${field==='context_tokens'?'上下文':'最大输出'}恢复为接口值"`,false,info[field]==null)}`;
  }
  function priceEditor() {
    const value=priceDraft || {value:meta(editor.id).manual_price??'',note:meta(editor.id).manual_price_note||''};
    return `<fieldset class="ms-price"><legend>显示价格（单独保存）</legend><p class="model-settings-muted">接口平均价格，单位和口径以接口维护方为准</p><p>当前显示：${html(priceLabel(editor.id))}</p><label>手动价格<input id="ms-price-value" aria-label="手动价格" type="number" min="0" max="1000000" step="any" value="${html(value.value)}" placeholder="留空则显示接口平均价格"></label><label>价格备注<input id="ms-price-note" aria-label="价格备注" maxlength="1000" value="${html(value.note)}"></label>${button('保存价格','data-ms="save-price"')}<small>仅保存显示价格，不发布配置版本；清空后保存即可恢复接口价格。</small></fieldset>`;
  }
  function syncReport() {
    const report=saved.sync?.last_report;if(!report?.finished_at)return '';
    const labels={adjusted_tasks:'已调整环节输出长度',updated:'已更新',added:'已新增',kept_manual:'已保留手动值',skipped_by_check:'未更新',missing_in_interface:'接口已缺失',deprecated_in_use:'使用中的已下线模型',max_tokens_mismatch:'接口容量字段不一致',invalid_records:'接口记录提示'};
    return `<details class="ms-sync-report" open><summary>最近同步报告 · ${html(timeLabel(report.finished_at))}</summary>${Object.entries(labels).map(([key,label])=>`<section><h4>${label}（${(report[key]||[]).length}）</h4><ul>${(report[key]||[]).map(item=>`<li>${html(item.id)} ${key==='adjusted_tasks'?`已将 ${html(item.task_label)}（${html(item.candidate)}，${html(item.model)}）的输出长度从 ${item.old_max_tokens} 调到 ${item.new_max_tokens}，以符合模型上限`:key==='updated'?`${html(item.field)}：${item.old??'未知'} → ${item.new}`:key==='kept_manual'?`${html(item.field)}：当前 ${item.current_value}，接口 ${item.interface_value}`:key==='max_tokens_mismatch'?`接口的 max_tokens 为 ${item.max_tokens}，与最大输出 ${item.max_output_tokens} 不一致，请向接口维护方确认`:html(item.reason||'')}</li>`).join('')}</ul></section>`).join('')}</details>`;
  }
  function syncBar() {
    const sync=saved.sync||{},status={success:'同步成功',no_change:'无配置变化',failed:'同步失败'}[sync.last_status]||'尚未同步';
    return `<section class="ms-sync-bar" aria-label="模型同步状态"><div><strong>${status}</strong><p>上次成功：${sync.last_success_at?html(timeLabel(sync.last_success_at)):'尚无记录'}</p><p>自动同步：${sync.enabled?'已开启':'已关闭'} · 间隔 ${sync.interval_hours||168} 小时</p><p>下次预计：${sync.enabled?(sync.auto_blocked_reason?'等待管理员手动初始化':sync.next_attempt_at?html(timeLabel(sync.next_attempt_at)):'下一轮后台检查'):'自动同步未开启'}</p>${sync.auto_blocked_reason?`<p class="ms-warning">${html(sync.auto_blocked_reason)}</p>`:''}${sync.last_error?`<p class="ms-warning">${html(sync.last_error)}</p>`:''}${hasDraft()?'<p>请先保存或撤销草稿，再立即同步。</p>':''}</div>${button('立即同步','data-ms="sync"',true,hasDraft()||conflict||merges.length>0)}</section>`;
  }
  function renderModels() {
    return `${syncBar()}${syncReport()}<div class="model-settings-title"><div><h3>模型目录</h3><p class="model-settings-muted">全部接口模型均进入目录；未知容量保持未知。删除先进入草稿，预览发布后生效；被业务环节使用的模型须先调整引用。</p></div>${button('＋ 新增模型','data-ms="new-model"')}</div><label class="ms-catalog-search">搜索模型目录<input id="ms-catalog-search" aria-label="搜索模型目录" placeholder="输入名称或标识，例如 gpt" value="${html(catalogQuery)}"></label>${editor?modelForm():''}<div class="model-settings-catalog">${draft.models.map(m=>`<article data-ms-catalog-id="${html(m.id)}" ${`${m.id}\n${m.name}`.toLowerCase().includes(catalogQuery.toLowerCase())?'':'hidden'}><div><strong>${html(m.name)}</strong><p class="model-settings-muted">${html(m.id)}</p><p class="model-settings-muted">推理：${m.efforts.map(e=>html(effortLabel(e))).join(' / ')}<br>上下文 ${m.context_tokens?.toLocaleString()??'未知'} · 最大输出 ${m.max_output_tokens?.toLocaleString()??'未知'} tokens<br>价格 ${html(priceLabel(m.id))}</p>${tags(m)}${meta(m.id).differs?.length?'<p class="ms-warning">与接口值不一致</p>':''}${mismatch(m.id)}<span class="model-settings-${m.verified?'verified':'unknown'}">${verifiedLabel(m)}</span></div><div class="model-settings-actions">${button('编辑',`data-ms-model="${html(m.id)}"`)}${button('删除',`data-ms-delete-model="${html(m.id)}" aria-label="删除模型 ${html(m.id)}"`)}</div></article>`).join('')}</div>`;
  }
  function renderHistory() {
    return `<h3>配置版本历史</h3><p class="model-settings-muted">恢复先形成草稿；确认发布后形成新版本。历史记录不会被覆盖。</p>${saved.history.length?saved.history.map(h=>`<article class="model-settings-history"><div class="model-settings-title"><strong>v${h.version}${h.version===saved.version?' · 最新保存':''}</strong>${button('恢复为草稿',`data-ms-restore="${h.version}"`,false,h.version===saved.version)}</div><p>${html(h.actor_name)} · <time>${html(timeLabel(h.created_at))}</time></p><p>${html(h.note || '未填写修改说明')}${h.restored_from?' · 恢复自 v'+h.restored_from:''}</p></article>`).join(''):'<p class="model-settings-notice">尚未保存配置版本，当前展示环境默认值。读取页面不会创建配置文件。</p>'}`;
  }
  function brief(value) {
    const candidates = [value.primary,...value.fallbacks];
    return candidates.map((c,i)=>`${i?'备用 '+i:'主模型'}：${c.model || '尚未配置'} / ${effortLabel(c.reasoning)} / 输出 ${c.max_tokens.toLocaleString()}`).join(' → ') + `；等待 ${value.timeout_seconds??'原规则'}；请求上限 ${value.max_http_attempts??'原规则'}`;
  }
  function modelReview() {
    const previous = saved.configuration.models;
    if (equal(draft.models, previous)) return '';
    const describe = m => `名称 ${m.name}；推理 ${m.efforts.map(effortLabel).join(' / ')}；上下文 ${m.context_tokens ?? '未知'}；输出 ${m.max_output_tokens ?? '未知'}；${verifiedLabel(m)}${m.verification_note ? ' · ' + m.verification_note : ''}`;
    const removed = deletedModels().map(m => `<p>删除模型：${html(m.id)}（${html(m.name)}）</p>`);
    const changed = draft.models.flatMap(m => {
      const old = previous.find(v => v.id === m.id);
      if (equal(m, old)) return [];
      return `<p>${old ? '修改模型' : '新增模型'}：${html(m.id)}</p>
        ${old ? `<p>原配置：${html(describe(old))}</p>` : ''}
        <p>新配置：${html(describe(m))}</p>`;
    });
    const currentOrder = draft.models.filter(m => previous.some(v => v.id === m.id)).map(m => m.id);
    const previousOrder = previous.filter(m => model(m.id)).map(m => m.id);
    const order = equal(currentOrder, previousOrder) ? '' : '<p>已有模型的目录顺序已调整。</p>';
    return `<div class="model-settings-diff"><strong>模型目录变更</strong>${removed.join('')}${changed.join('')}${order}</div>`;
  }
  function reviewPanel() {
    if (!review) return '';
    const compatibility = importedDraft?.notes || [];
    const importNotice = compatibility.length
      ? `<div class="model-settings-notice ms-import-notes"><strong>导入兼容提示</strong><ul>${compatibility.map(item => `<li>${html(item)}</li>`).join('')}</ul></div>`
      : '';
    return `<section class="model-settings-review" aria-label="发布预览"><h3 tabindex="-1">发布配置版本 v${saved.version+1}</h3>${importNotice}<p class="model-settings-notice">发布后，新任务使用新版本；进行中的任务及从检查点恢复的任务沿用各自原有快照。保存配置本身不调用模型。</p>${changedTasks().map(s=>`<div class="model-settings-diff"><strong>${html(s.business)} / ${html(s.label)}</strong><div><p>原配置：${html(brief(saved.configuration.tasks[s.key]))}</p><p>新配置：${html(brief(draft.tasks[s.key]))}</p></div></div>`).join('')}${modelReview()}<p class="model-settings-notice">新任务使用这些配置后，换模型可能影响准确性、信息完整性与引用可靠性；推理程度和备用尝试可能增加等待及费用。保存配置本身不调用模型。</p><details><summary>查看待核实事项（${review.warnings.length} 项）</summary><ul>${review.warnings.map(w=>`<li>${html(w)}</li>`).join('')}</ul></details><label>修改说明（选填）<textarea id="ms-note" maxlength="1000">${html(note)}</textarea></label><div class="model-settings-actions">${button('发布配置版本','data-ms="publish"',true)}${button('继续编辑','data-ms="close-review"')}</div></section>`;
  }
  function render() {
    if (!root || !saved) return;
    picker=null;
    if (!dirty()) resetImportedDraft();
    const count=changedTasks().length, catalogChanged=!equal(draft.models,saved.configuration.models);
    const transferActions = `<div class="ms-transfer-actions">
      <span>${saved.version ? '最新保存 v'+saved.version : '环境默认值'}</span>
      ${button('导出配置', 'data-ms="open-export"')}
      ${button('导入配置', 'data-ms="open-import"'+(importBlocked()?' title="请先保存或撤销当前草稿，再导入配置"':''),false,importBlocked())}
    </div>`;
    root.innerHTML=`<section class="model-settings"><div class="model-settings-title"><div><h2>模型管理</h2><p class="model-settings-muted">按业务环节维护模型、推理程度和备用顺序</p></div>${transferActions}</div><p class="model-settings-notice">${html(saved.message)}</p><div class="model-settings-tabs" role="tablist" aria-label="模型管理页面">${[['tasks','业务配置'],['models','模型目录'],['history','版本历史']].map(([key,label])=>`<button type="button" id="ms-tab-${key}" role="tab" aria-controls="ms-panel" aria-selected="${tab===key}" data-ms-tab="${key}">${label}</button>`).join('')}</div><div id="ms-panel" role="tabpanel" aria-labelledby="ms-tab-${tab}">${tab==='tasks'?renderTasks():tab==='models'?renderModels():renderHistory()}</div><div class="model-settings-error" role="alert" ${error?'':'hidden'}>${html(error)}</div>${conflict?`<div class="model-settings-notice">草稿没有丢失。加载最新配置后，可逐项核对双方修改。${button('加载最新版本并核对','data-ms="reconcile"')}</div>`:''}${merges.map((m,i)=>`<div class="model-settings-conflict"><strong>${html(m.label)}：双方均已修改</strong><p>我的草稿：${html(m.kind==='task'?brief(m.mine):(m.mine ? JSON.stringify(m.mine) : '已删除模型条目'))}</p><p>最新配置：${html(m.kind==='task'?brief(m.theirs):(m.theirs ? JSON.stringify(m.theirs) : '已删除模型条目'))}</p><div class="model-settings-actions">${button('保留我的修改',`data-ms-resolve="${i}" data-choice="mine"`)}${button('采用最新修改',`data-ms-resolve="${i}" data-choice="theirs"`)}</div></div>`).join('')}<div class="model-settings-footer"><div><strong>${dirty()?[count?count+' 个环节已修改':'',catalogChanged?'模型目录已修改':''].filter(Boolean).join(' · '):'没有未保存修改'}</strong><p class="model-settings-muted">${restoredFrom?'已恢复 v'+restoredFrom+' 为草稿，尚未发布。':'草稿保留在当前页面；刷新或离开页面前会提醒。'}</p></div><div class="model-settings-actions">${button('撤销全部修改','data-ms="discard"',false,!hasDraft())}${button('预览发布','data-ms="preview"',true,!dirty()||!!editor||merges.length>0||conflict)}</div></div><p class="model-settings-status" role="status" aria-live="polite">${html(busy?'正在处理配置，请稍候…':message)}</p>${reviewPanel()}</section>`;
    root.querySelectorAll('button,input,select,textarea').forEach(el=>{if(busy)el.disabled=true;});
    root.querySelector('[data-ms-advanced]')?.addEventListener('toggle',e=>{advanced=e.target.open;});
  }
  async function action(fn) {
    if (busy) return;
    busy=true;error='';render();
    try { await fn(); }
    catch (e) {error=[e.message,...(e.problems||[])].join('\n');if(e.status===409)conflict=true;}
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
    if(b.dataset.msTab){tab=b.dataset.msTab;review=null;render();return;}
    if(b.dataset.msTask){task=b.dataset.msTask;render();return;}
    if(b.hasAttribute('data-ms-remove')){startEdit();current().fallbacks.splice(Number(b.dataset.msRemove),1);render();return;}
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
    if(b.dataset.msModel){priceDraft=null;editor={...copy(model(b.dataset.msModel)),original:b.dataset.msModel};render();return;}
    if(b.hasAttribute('data-ms-resolve')){const i=Number(b.dataset.msResolve),m=merges[i],chosen=copy(b.dataset.choice==='mine'?m.mine:m.theirs);if(m.kind==='task')draft.tasks[m.key]=chosen;else{draft.models=draft.models.filter(v=>v.id!==m.key);if(chosen)draft.models.push(chosen);}merges.splice(i,1);render();return;}
    if(b.hasAttribute('data-ms-restore')){
      if(hasDraft()){message='请先保存或撤销现有草稿，再恢复历史版本。';render();return;}
      return action(async()=>{const result=await request('/versions/'+Number(b.dataset.msRestore)+'/restore',{expected_revision:saved.revision});draft=result.configuration;restoredFrom=result.restored_from;review=null;message=result.message;});
    }
    switch(b.dataset.ms){
      case 'sync':if(hasDraft())return;return action(async()=>{
        if(!await window.workflowConfirm('将从内部模型接口读取模型信息；有变化会直接发布新的配置版本，新任务使用新值，进行中任务不受影响','同步模型目录'))return;
        const response=await request('/sync',{});accept(response);message='模型目录同步完成，请核对同步报告。';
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
      case 'add-fallback': {const m=draft.models.find(m=>!unavailable(m)&&![current().primary,...current().fallbacks].some(c=>c.model===m.id));if(!m){message='没有可添加的其他已核实且未下线模型，请先维护模型目录。';render();return;}startEdit();current().fallbacks.push({model:m.id,reasoning:'default',max_tokens:Math.min(current().primary.max_tokens,m.max_output_tokens??current().primary.max_tokens)});render();break;}
      case 'new-model': if(editor){message='请先保存或取消正在编辑的模型。';render();return;}editor={id:'',name:'',efforts:['default'],context_tokens:null,max_output_tokens:null,verified:false,verification_note:''};render();break;
      case 'cancel-model':editor=null;render();break;
      case 'close-review':review=null;render();break;
      case 'discard':if(window.workflowConfirm && !await window.workflowConfirm('撤销全部未保存的模型配置修改？已保存版本不受影响。','撤销修改'))return;resetImportedDraft();draft=copy(saved.configuration);editor=null;review=null;restoredFrom=null;merges=[];conflict=false;error='';message='已撤销全部草稿修改。';render();break;
      case 'preview':return action(async()=>{const result=await request('/check',{expected_revision:saved.revision,configuration:draft,restored_from:restoredFrom});if(!result.valid){error=result.errors.join('\n');review=null;}else{review=result;message='配置检查完成，没有调用模型。';}});
      case 'publish':return action(async()=>{const response=await request('/publish',{expected_revision:saved.revision,configuration:draft,note,restored_from:restoredFrom});accept(response);note='';message=response.message;});
      case 'reconcile':return action(reconcile);
    }
  }
  document.addEventListener('click',e=>{if(e.target.closest('#model-settings-root'))handleClick(e).catch(()=>{error='操作未完成，草稿已保留，请重试。';busy=false;render();});});
  document.addEventListener('change',e=>{
    if(!root?.contains(e.target)||busy||!saved)return;
    const el=e.target;
    if(el.id==='ms-business'){business=el.value;task=saved.tasks.find(s=>s.business===business).key;render();return;}
    if(el.hasAttribute('data-ms-candidate')){
      startEdit();const i=Number(el.dataset.msCandidate),field=el.dataset.field,c=i<0?current().primary:current().fallbacks[i];c[field]=field==='max_tokens'?Number(el.value):el.value;
      if(field==='model' && !model(c.model)?.efforts.includes(c.reasoning)){c.reasoning='default';message='新模型未声明原推理选项，已改为模型默认；输出长度仍保留，请检查能力限制。';}
      render();root.querySelector(`[data-ms-candidate="${i}"][data-field="${field}"]`)?.focus({preventScroll:true});return;
    }
    if(el.dataset.msRoute){startEdit();current()[el.dataset.msRoute]=el.value===''?null:Number(el.value);render();}
  });
  document.addEventListener('input',e=>{
    if(!root?.contains(e.target)||busy)return;
    if(e.target.id==='ms-note')note=e.target.value;
    if(e.target.id==='ms-picker-search'){pickerResults(e.target.value);return;}
    if(e.target.id==='ms-catalog-search'){catalogQuery=e.target.value;root.querySelectorAll('[data-ms-catalog-id]').forEach(el=>{const m=model(el.dataset.msCatalogId);el.hidden=!`${m.id}\n${m.name}`.toLowerCase().includes(catalogQuery.toLowerCase());});return;}
    if(['ms-price-value','ms-price-note'].includes(e.target.id)){priceDraft={value:root.querySelector('#ms-price-value').value,note:root.querySelector('#ms-price-note').value};return;}

    if(editor && e.target.name && e.target.closest('#ms-model-form')){
      const el=e.target;
      editor[el.name]=el.name==='verified'?el.checked:el.name==='efforts'?el.value.split(/[,，]/).map(v=>v.trim()).filter(Boolean):['context_tokens','max_output_tokens'].includes(el.name)?(el.value===''?null:Number(el.value)):el.value;
    }
  });
  document.addEventListener('submit',e=>{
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
    startEdit();const index=draft.models.findIndex(v=>v.id===editor.original);if(index<0)draft.models.push(m);else draft.models[index]=m;editor=null;message='模型目录已更新到草稿，尚未保存版本。';render();
  });
  document.addEventListener('keydown',e=>{
    if(root?.contains(e.target)&&e.target.hasAttribute('data-ms-picker')&&['ArrowDown','ArrowUp'].includes(e.key)&&!busy){e.preventDefault();openPicker(Number(e.target.dataset.msPicker));return;}
    if(picker&&root?.contains(e.target)){
      if(e.key==='Escape'){e.preventDefault();closePicker(true);return;}
      if(e.target.id==='ms-picker-search'&&['ArrowDown','ArrowUp','Enter'].includes(e.key)){
        e.preventDefault();const enabled=picker.matches.map((m,i)=>!unavailable(m)?i:-1).filter(i=>i>=0);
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
  document.addEventListener('click',e=>{if(picker&&!e.target.closest('.ms-picker'))closePicker();});
  document.addEventListener('focusin',e=>{if(picker&&!e.target.closest('.ms-picker'))closePicker();});
  window.addEventListener('beforeunload',e=>{if(hasDraft()){e.preventDefault();e.returnValue='';}});
  return {load,hasDraft};
})();
