// Unified questionnaire import and report-focus workflow.
'use strict';

let reportStyleRequestSerial = 0;
function selectedReportStyle() { return 'full'; }
function lockReportStyleSelection(locked) { state.reportStyleSelection.locked = !!locked; }
async function loadReportStyleOptions() {
  const sessionId=state.sessionId, serial=++reportStyleRequestSerial;
  if(!sessionId)return;
  if(state.reportStyleSelection.sessionId!==sessionId) state.reportStyleSelection={sessionId,value:'full',enabled:true,locked:false};
  let currentOptions = null;
  try {
    const response=await fetch(`/api/report/${sessionId}/options`);
    const options=await response.json();
    if(!response.ok)throw new Error(options.detail||'无法读取报告方式');
    if(serial!==reportStyleRequestSerial||sessionId!==state.sessionId)return;
    state.reportStyleSelection.enabled=options.quick_enabled===true;
    state.reportStyleSelection.value=selectedReportStyle();
    currentOptions = options;
  } catch {
    // Keep this session's default or last successful availability.
    if(serial!==reportStyleRequestSerial||sessionId!==state.sessionId)return;
  }
  if(typeof renderSurveyFocus==='function')renderSurveyFocus();
  return currentOptions;
}

const surveyEntry = {
  step1View: 'picker', googleLinkAvailable: false, inlineFocusOpen: false,
  method: 'local', files: { responses: null, questionnaire: null, statistics: null },
  busy: false, sourceBusy: false, columnsLoading: false, preferredFocus: 'insight', focus: 'insight',
  statsSource: 'python', importSignature: '', familyId: '', platform: 'auto',
};
const surveySheetPicker = createExcelSheetPicker($('qe-sheet-picker'), {
  endpoint: '/api/upload/inspect-sheets',
  onStateChange: renderSurveyEntry,
});

function syncSurveySheetPicker() {
  const { responses, questionnaire, statistics } = surveyEntry.files;
  surveySheetPicker.setFile(questionnaire && !statistics ? null : responses);
}

const ENTRY_VIEWS = {
  picker: ['选择问卷数据导入方式', '选择本次数据的来源，导入后即可确认分析题目与调研背景。'],
  local: ['上传本地文件并选择报告方式', '只需一份问卷回答数据，下一步可核对题型与补充调研背景。'],
  link: ['连接 Google Forms 并选择报告方式', '先授予谷歌服务账号问卷编辑权限，再粘贴编辑链接。公开填写链接无法授权读取。'],
};
const ENTRY_FILE_RULES = {
  responses: { label: '问卷回答数据', extension: /\.(csv|xlsx)$/i },
  questionnaire: { label: '调研问卷源文件', extension: /\.(xls|xlsx)$/i },
  statistics: { label: '统计结果表', extension: /\.xlsx$/i },
};
const ENTRY_FOCUS = {
  quick: {
    label: '快速总结', open: '综合所选题目回答，提炼核心发现及依据',
    outline: [['调研背景', '交代业务背景和本次要回答的问题'], ['样本说明', '说明样本及适用范围'], ['核心结论与主要发现', '结合客观统计与玩家原文回答研究问题'], ['报告核对', '自动运行 Python 量表比较校验，阅读时可按需发起 AI 结论与统计核验']],
  },
  insight: {
    label: '观点洞察', open: '深入拆解观点、原因、情境与分歧',
    outline: [['核心观点与决策含义', '呈现主要观点、少数声音和证据边界'], ['原因、情境与分歧', '归纳使用场景与不同玩家的反馈'], ['关键人群差异', '统计数字辅助解释观点'], ['发现中的决策含义', '证据与行动含义就近说明，避免重复总结']],
  },
  statistics: {
    label: '统计解读', open: '解释关键统计结果背后的原因',
    outline: [['总体指标表现', '解释满意度、偏好分布与关键结果'], ['核心人群差异', '比较画像和行为分组的统计差异'], ['开放题原因解释', '用代表性反馈解释重要数字'], ['完整统计附录', '保留正式统计结果和数据来源']],
  },
};

function surveyEntryBusy() { return surveyEntry.busy || surveyEntry.sourceBusy || surveyEntry.columnsLoading; }
function surveyConfirmationIsLocked() {
  return state.currentStep > 2 || (surveyEntryBusy() && !surveyEntry.columnsLoading);
}
function surveyUploadIsLocked() { return surveyEntryBusy() || (!!state.sessionId && state.currentStep > 1); }
function entryHasStatistics() { return surveyEntry.method === 'local' && !!surveyEntry.files.statistics; }
function entryStatus(message, error = false) {
  $('qe-upload-status').textContent = message;
  $('qe-upload-status').classList.toggle('is-error', error);
}
function entryError(data, fallback) {
  return typeof data?.detail === 'string' ? data.detail : (data?.detail?.message || fallback);
}
function entrySyncFocus() {
  surveyEntry.focus = entryHasStatistics() || surveyEntry.statsSource === 'external_crosstab' ? 'statistics' : surveyEntry.preferredFocus;
  if (state.currentStep <= 2) state.reportMode = surveyEntry.focus;
}
function entrySetBusy(busy) { surveyEntry.busy = busy; renderSurveyEntry(); }

function mountSurveyFocus() {
  const inConfirm = state.viewStep === 2 && surveyEntry.inlineFocusOpen;
  const local = surveyEntry.method === 'local';
  const mount = $(inConfirm ? 'qe-inline-focus' : (local ? 'qe-local-focus' : 'qe-link-focus'));
  const panel = $('qe-focus-panel');
  if (panel.parentElement !== mount) mount.appendChild(panel);
  $('qe-inline-focus').hidden = !inConfirm;
  $('qe-change-focus').setAttribute('aria-expanded', String(inConfirm));
  $('qe-change-focus').textContent = inConfirm ? '收起报告方式' : '更改报告方式';
  panel.querySelector('.qe-section-number').hidden = inConfirm;
}

function renderSurveyEntry() {
  const locked = surveyUploadIsLocked();
  $('qe-entry-content').toggleAttribute('inert', locked);
  document.getElementById('qsrc-google-family')?.toggleAttribute('inert', locked);
  const files = surveyEntry.files;
  const view = surveyEntry.step1View;
  const [title, description] = ENTRY_VIEWS[view];
  $('qe-entry-title').textContent = title;
  $('qe-entry-description').textContent = description;
  $('qe-entry-picker').hidden = view !== 'picker';
  $('qe-local-panel').hidden = view !== 'local';
  $('qe-link-panel').hidden = view !== 'link';
  $('qe-entry-actions').hidden = view === 'picker';
  $('qe-entry-badge').textContent = view === 'link' ? 'Google Form Link · 可连接' : '当前方式：上传本地文件';

  const available = surveyEntry.googleLinkAvailable;
  $('qe-link-tab').classList.toggle('entry-card--disabled', !available);
  $('qe-link-tab').setAttribute('aria-disabled', String(!available));
  $('qe-link-badge').textContent = available ? '可连接' : '适配中';
  $('qe-link-cta').textContent = available ? '进入 Google Form Link 连接' : '适配中 · 暂未开放';
  $('qe-link-arrow').hidden = !available;
  $('qe-platform').disabled = locked || !!files.questionnaire;
  $('qe-platform').value = files.questionnaire ? 'bested' : surveyEntry.platform;
  Object.keys(ENTRY_FILE_RULES).forEach(key => {
    const selected = files[key];
    document.querySelector('[data-entry-name="' + key + '"]').textContent = selected?.name || '未选择文件';
    document.querySelector('[data-entry-drop="' + key + '"]').classList.toggle('is-selected', !!selected);
    const remove = document.querySelector('[data-entry-remove="' + key + '"]');
    remove.hidden = !selected;
    remove.disabled = locked;
    document.querySelector('[data-entry-pick="' + key + '"]').disabled = locked;
    $('qe-' + key).disabled = locked;
  });
  $('qe-platform-hint').textContent = files.questionnaire
    ? '已选择倍市得问卷源文件，调研平台固定为倍市得。未上传统计表时，回答数据需为倍市得 XLSX。'
    : '自动识别会参考配套问卷；仅有回答表时按通用表格读取，请在下一步核对题型。';
  $('qe-upload-rule').hidden = !files.statistics || !!files.questionnaire;
  const inspecting = ['loading', 'error'].includes(surveySheetPicker.status);
  $('qe-upload').disabled = locked || inspecting || !files.responses || (!!files.statistics && !files.questionnaire);
  $('qe-upload').textContent = surveyEntry.busy ? '正在读取数据…' : (state.sessionId ? '数据已上传' : '上传文件并继续');
  renderSurveyFocus();
}

function entryFileChanged(key, file) {
  if (surveyUploadIsLocked()) return;
  if (file && (!ENTRY_FILE_RULES[key].extension.test(file.name) || file.size > 50 * 1024 * 1024)) {
    entryStatus(ENTRY_FILE_RULES[key].label + '格式不支持或超过 50MB，请按文件卡片说明选择。', true);
    $('qe-' + key).value = '';
    return;
  }
  surveyEntry.files[key] = file;
  syncSurveySheetPicker();
  if (file && key !== 'responses') $('qe-optional-files').open = true;
  surveyEntry.importSignature = '';
  entrySyncFocus();
  entryStatus(key === 'statistics' && !file ? '已移除统计表，其他文件已保留；三种报告方式重新开放。' : '');
  renderSurveyEntry();
}

Object.keys(ENTRY_FILE_RULES).forEach(key => {
  const input = $('qe-' + key);
  document.querySelector('[data-entry-pick="' + key + '"]').addEventListener('click', () => input.click());
  document.querySelector('[data-entry-remove="' + key + '"]').addEventListener('click', () => {
    if (surveyUploadIsLocked()) return;
    input.value = '';
    entryFileChanged(key, null);
  });
  input.addEventListener('change', () => {
    if (input.files[0]) entryFileChanged(key, input.files[0]);
  });
  const card = document.querySelector('[data-entry-drop="' + key + '"]');
  card.addEventListener('dragover', event => {
    event.preventDefault();
    if (!surveyUploadIsLocked()) card.classList.add('is-dragging');
  });
  card.addEventListener('dragleave', () => card.classList.remove('is-dragging'));
  card.addEventListener('drop', event => {
    event.preventDefault();
    card.classList.remove('is-dragging');
    if (!surveyUploadIsLocked() && event.dataTransfer.files[0]) entryFileChanged(key, event.dataTransfer.files[0]);
  });
});
document.querySelectorAll('[data-entry-method]').forEach(button => {
  button.addEventListener('click', () => {
    if (surveyUploadIsLocked()) return;
    const method = button.dataset.entryMethod;
    if (method === 'link' && !surveyEntry.googleLinkAvailable) {
      entryStatus($('qe-link-status').textContent);
      return;
    }
    surveyEntry.method = method;
    surveyEntry.step1View = method;
    entryStatus('');
    renderSurveyEntry();
    $('qe-back-picker').focus({ preventScroll: true });
  });
});
$('qe-back-picker').addEventListener('click', () => {
  if (surveyUploadIsLocked()) return;
  surveyEntry.step1View = 'picker';
  entryStatus('');
  renderSurveyEntry();
  $(surveyEntry.method === 'local' ? 'qe-local-tab' : 'qe-link-tab').focus({ preventScroll: true });
});
$('qe-platform').addEventListener('change', () => {
  if (surveyUploadIsLocked()) return;
  surveyEntry.platform = $('qe-platform').value;
  surveyEntry.importSignature = '';
  if (surveyEntry.platform === 'bested') $('qe-optional-files').open = true;
});
$('qe-unlock-statistics').addEventListener('click', () => {
  if (surveyUploadIsLocked()) return;
  $('qe-statistics').value = '';
  entryFileChanged('statistics', null);
  document.querySelector('[data-entry-focus="' + surveyEntry.focus + '"]').focus();
});
$('qe-copy-account').addEventListener('click', async () => {
  const account = $('qe-service-account');
  const text = account.textContent.trim();
  let copied = false;
  try {
    const clipboard = navigator.clipboard;
    if (typeof clipboard?.writeText === 'function') {
      await clipboard.writeText(text);
      copied = true;
    }
  } catch {
    // The Clipboard API may be blocked even when it is available.
  }

  if (!copied) {
    const textarea = document.createElement('textarea');
    textarea.readOnly = true;
    textarea.value = text;
    textarea.style.position = 'fixed';
    textarea.style.left = '-9999px';
    textarea.style.top = '0';
    try {
      document.body.appendChild(textarea);
      textarea.select();
      textarea.setSelectionRange(0, textarea.value.length);
      copied = document.execCommand('copy');
    } catch {
      // Some browsers also block the fallback copy command.
    } finally {
      textarea.remove();
    }
  }

  if (copied) {
    showToast('服务账号已复制', 'success');
  } else {
    document.getSelection()?.selectAllChildren(account);
    showToast('无法自动复制，请选中邮箱手动复制', 'info');
  }
});

function entryInitializeSession(data) {
  state.sessionId = data.session_id;
  state.mode = data.mode || null;
  state.surveySource = data.source_type || (entryHasStatistics() ? 'bested' : 'google');
  state.questionnaireUsed = !!data.questionnaire_used;
  const external = data.stats_source === 'external_crosstab' || data.mode === 'crosstab';
  $('qe-confirm-title').textContent = external ? '确认统计结构' : '确认要分析的题目';
  $('qe-confirm-description').textContent = external
    ? '题目与统计分组沿用已上传的专业统计表，请核对数据来源后继续。'
    : (state.questionnaireUsed ? '已从问卷源文件读取题型、选项和矩阵结构，请逐一核对。' : '请逐一核对识别出的题型与中文题名。题型直接影响后续统计口径。');
  state.viewMode = 'session';
  state.historyId = null;
  state.columns = null;
  state.columnDraftSession = null;
  state.selectedQuestionKeys = null;
  state.columnFilter = 'all';
  state.planData = null;
  state.reportMd = null;
  state.reportVersionLoading = false;
  clearPlanInput();
  state.sessionReport = {
    sampleCount: Number(data.total_rows) || 0,
    id: null, reportMd: null, title: '', reportNo: '', version: null, versions: [],
    activeVersion: null, selectedVersion: null, nextVersion: null, maxVersions: 5,
    canGenerateVersion: true, versionInstructions: {}, qaHtml: '', qaMessages: [],
    feishuLinkHtml: '', running: false, stream: '', pendingVersionRequest: null,
    generatingVersion: null, lastVersionInstruction: '', comparisonValidation: {},
  };
  surveyEntry.statsSource = external ? 'external_crosstab' : (data.stats_source || 'python');
  surveyEntry.inlineFocusOpen = false;
  entrySyncFocus();
  $('qe-confirm-source').textContent = surveyEntry.method === 'link' ? 'Google Form Link'
    : (state.surveySource === 'bested' ? '本地文件（倍市得）' : '本地文件');
  $('qe-question-toolbar').hidden = true;
  $('qe-system-columns').hidden = true;
  $('qe-selection-hint').textContent = '';
  state.uploadedFilename = data.filename;
  $('qe-focus-preview').open = false;
  $('context-form-details').open = true;
  $('qe-plan-details').open = false;
  $('qe-focus-status').textContent = '';
  $('qe-plan-settings').hidden = true;
  renderPreview(data);
  refreshContextFormVisibility();
  goStep(2);
  loadReportStyleOptions();
  renderSurveyEntry();
}

function restoreSurveyDataConfirmation(data) {
  resetUploadZone();
  state.reportMode = data.report_mode;
  surveyEntry.preferredFocus = data.report_mode;
  surveyEntry.focus = data.report_mode;
  entryInitializeSession(data);
  if (data.columns?.length) {
    renderColumnRows(data.columns);
    state.selectedQuestionKeys = data.selected_question_keys;
    renderQuestionList();
  }
  clearContextForm();
  writeContextForm(data.qualitative_context);
  renderSurveyFocus();
}

async function uploadSurveyEntry() {
  if (surveyUploadIsLocked()) return;
  const { responses, questionnaire, statistics } = surveyEntry.files;
  if (!responses || (statistics && !questionnaire) || ['loading', 'error'].includes(surveySheetPicker.status)) return;
  if (questionnaire && !statistics && !/\.xlsx$/i.test(responses.name)) {
    entryStatus('配套问卷解析需要倍市得 XLSX 回答数据，请替换回答文件或移除问卷源文件。', true);
    return;
  }
  const source = questionnaire ? 'bested' : (surveyEntry.platform === 'bested' ? 'bested' : 'google');
  const body = new FormData();
  if (statistics) {
    body.append('survey_file', questionnaire);
    body.append('data_file', responses);
    body.append('crosstab_file', statistics);
  } else {
    body.append('file', responses);
    body.append('source_type', source);
    if (questionnaire) body.append('questionnaire_file', questionnaire);
  }
  const sheetName = questionnaire && !statistics ? null : surveySheetPicker.sheetName;
  if (sheetName !== null) body.append(statistics ? 'data_sheet_name' : 'sheet_name', sheetName);
  entrySetBusy(true);
  entryStatus('正在读取文件，请稍候…');
  try {
    const response = await fetch(statistics ? '/api/upload/crosstab' : '/api/upload', { method: 'POST', body });
    const data = await response.json();
    if (!response.ok) throw new Error(entryError(data, '上传失败'));
    if (!data.session_id || !Array.isArray(data.headers)) throw new Error('上传结果不完整，请重试');
    data.source_type = data.source_type || source;
    const fileSignature = contextFileSignature(responses);
    const signature = sheetName === null ? fileSignature : JSON.stringify([fileSignature, sheetName]);
    const draft = loadContextDraft();
    const retain = preserveContextDraftOnNextUpload || draft?.fileSignature === signature;
    currentContextFileSignature = signature;
    if (retain && draft) writeContextForm(draft.fields || {});
    else { clearContextDraft(); clearContextForm(); }
    preserveContextDraftOnNextUpload = false;
    surveyEntry.familyId = '';
    entryInitializeSession(data);
    entryStatus('已上传：' + responses.name + (sheetName === null ? '' : ' · ' + sheetName));
    if (statistics) {
      $('col-list').replaceChildren();
      const summary = document.createElement('div');
      summary.className = 'qe-notice';
      summary.textContent = '已读取专业统计表：' + data.crosstab_questions + ' 道题；统计分组：'
        + (data.crosstab_segments || []).join('、') + '。题目与统计结构以该表为准，无需重新识别题型。';
      $('col-list').appendChild(summary);
      $('col-confirm-count').textContent = '统计结构已确认';
      $('btn-start-plan').disabled = false;
    } else {
      await entryLoadColumns();
    }
  } catch (error) {
    entryStatus(error.message, true);
    showToast('上传失败：' + error.message, 'error');
  } finally { entrySetBusy(false); }
}
$('qe-upload').addEventListener('click', uploadSurveyEntry);

async function acceptGoogleFormsFamilySession(data) {
  if (!data?.questionnaire_family_id || !Array.isArray(data.languages) || !data.session_id) throw new Error('Google Forms 统一会话返回结果无效');
  if (state.sessionId && state.currentStep > 1) throw new Error('当前分析已经开始，不能替换回答来源');
  surveyEntry.method = 'link';
  surveyEntry.step1View = 'link';
  surveyEntry.familyId = data.questionnaire_family_id;
  currentContextFileSignature = '';
  clearContextDraft();
  clearContextForm();
  entryInitializeSession(data);
  entryStatus('已连接多语言 Google Forms 回答');
  const count = Number(data.file_upload_answer_count) || 0;
  if (count) showToast(count + ' 个文件上传回答仅保留 Drive 元数据，文件内容未进入分析', 'info', 8000);
  await entryLoadColumns();
}
async function entryLoadColumns() {
  surveyEntry.columnsLoading = true;
  renderSurveyFocus();
  try {
    await loadColumns();
  } finally {
    surveyEntry.columnsLoading = false;
    renderSurveyFocus();
  }
}
Object.defineProperty(window, 'surveySessionIngress', {
  value: Object.freeze({
    acceptGoogleFormsFamilySession,
    isLocked: surveyUploadIsLocked,
    setGoogleLinkAvailable(available) {
      surveyEntry.googleLinkAvailable = available === true;
      renderSurveyEntry();
    },
    setSourceBusy(value) { surveyEntry.sourceBusy = value; renderSurveyEntry(); },
  }), configurable: true, enumerable: false, writable: false,
});

function renderSurveyFocus() {
  entrySyncFocus();
  const external = surveyEntry.statsSource === 'external_crosstab';
  const locked = entryHasStatistics() || external;
  const busy = surveyEntryBusy();
  const readonly = state.currentStep > 2;
  const inputLocked = surveyConfirmationIsLocked();
  const loading = surveyEntry.columnsLoading && !external;
  if (locked || inputLocked) surveyEntry.inlineFocusOpen = false;
  mountSurveyFocus();
  $('qe-data-confirm').toggleAttribute('inert', inputLocked);
  $('qe-columns-status').hidden = !loading;
  $('qe-columns-panel').hidden = loading;
  $('qe-focus-lock').hidden = !locked;
  $('qe-confirm-focus').textContent = ENTRY_FOCUS[surveyEntry.focus].label;
  $('qe-confirm-focus-lock').hidden = !locked;
  $('qe-change-focus').hidden = locked;
  $('qe-return-upload').hidden = !external;
  document.querySelectorAll('[data-entry-focus]').forEach(button => {
    const key = button.dataset.entryFocus;
    const active = key === surveyEntry.focus;
    button.disabled = inputLocked || (locked && key !== 'statistics')
      || (key === 'quick' && !!state.sessionId && !state.reportStyleSelection.enabled);
    button.classList.toggle('is-selected', active);
    button.setAttribute('aria-checked', String(active));
  });
  $('qe-focus-outline').innerHTML = ENTRY_FOCUS[surveyEntry.focus].outline
    .map(([title, text]) => '<div class="qe-outline-row"><strong>' + esc(title) + '</strong><p>' + esc(text) + '</p></div>').join('');
  $('qe-return-upload').disabled = busy || readonly;
  $('btn-start-plan').disabled = busy || readonly || !state.sessionId || (state.mode !== 'crosstab' && !state.columns);
  $('qe-confirm-action').textContent = surveyEntry.columnsLoading
    ? (state.questionnaireUsed ? '题型读取中，完成后可继续' : '题型识别中，完成后可继续')
    : (busy ? '正在处理…' : (state.sessionId && state.mode !== 'crosstab' && !state.columns
      ? '请先完成题型识别' : '确认并生成分析方案'));
  if (state.columns && state.mode !== 'crosstab') renderQuestionList();
}
document.addEventListener('survey-step-rendered', mountSurveyFocus);
$('qe-change-focus').addEventListener('click', () => {
  if (surveyConfirmationIsLocked() || surveyEntry.statsSource === 'external_crosstab') return;
  surveyEntry.inlineFocusOpen = !surveyEntry.inlineFocusOpen;
  mountSurveyFocus();
});
document.querySelectorAll('[data-entry-focus]').forEach(button => {
  button.addEventListener('click', () => {
    if (surveyConfirmationIsLocked() || entryHasStatistics() || surveyEntry.statsSource === 'external_crosstab' || button.disabled) return;
    surveyEntry.preferredFocus = button.dataset.entryFocus;
    renderSurveyFocus();
  });
});
$('qe-return-upload').addEventListener('click', () => {
  if (surveyEntryBusy() || state.currentStep > 2) return;
  saveContextDraft();
  preserveContextDraftOnNextUpload = true;
  // A new upload creates a new session; never mutate or delete the old session.
  state.sessionId = null;
  state.mode = null;
  state.columns = null;
  state.planData = null;
  surveyEntry.importSignature = '';
  surveyEntry.statsSource = 'python';
  surveyEntry.method = 'local';
  surveyEntry.step1View = 'local';
  $('qe-optional-files').open = true;
  goStep(1);
  renderSurveyEntry();
  entryStatus('请移除统计结果表后继续；回答数据、问卷源文件和调研背景会保留。');
  document.querySelector('[data-entry-remove="statistics"]').focus();
});

function renderSurveyPlanSettings() {
  const selected = ENTRY_FOCUS[surveyEntry.focus];
  const pairs = [
    ['数据导入', surveyEntry.method === 'link' ? 'Google Form Link' : '上传本地文件'],
    ['调研平台', surveyEntry.method === 'link' ? 'Google Forms' : (state.surveySource === 'bested' ? '倍市得' : (surveyEntry.platform === 'google' ? 'Google Forms' : '通用表格（请核对题型）'))],
    ['统计来源', surveyEntry.statsSource === 'external_crosstab' ? '使用已上传的统计结果' : '系统自动统计'],
    ['报告方式', selected.label + (entryHasStatistics() ? '（已固定）' : '')],
    ['开放题作用', selected.open],
  ];
  $('qe-plan-settings-content').innerHTML = pairs.map(([key,value]) => '<dt>' + esc(key) + '</dt><dd>' + esc(value) + '</dd>').join('');
  $('qe-plan-summary').textContent = pairs[3][1] + ' · ' + pairs[2][1];
  $('qe-plan-settings').hidden = false;
}
async function submitSurveyEntry() {
  if (surveyEntryBusy() || !state.sessionId || state.currentStep > 2) return;
  if (state.mode !== 'crosstab' && !state.columns) {
    showToast('请先完成题型识别', 'info');
    return;
  }
  entrySyncFocus();
  if (surveyEntry.focus === 'quick' && !state.reportStyleSelection.enabled) { showToast('当前会话暂不支持快速总结，请选择其他报告方式', 'info'); return; }
  if (state.mode !== 'crosstab' && !selectedColumnsForSave(state.columns, state.selectedQuestionKeys).length) { showToast('请至少选择一道题目', 'info'); return; }
  entrySetBusy(true);
  renderSurveyFocus();
  $('qe-focus-status').textContent = '正在保存分析方式…';
  try {
    const response = await fetch('/api/analysis-settings/' + state.sessionId, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ report_mode: surveyEntry.focus }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(entryError(data, '保存报告重心失败'));
    state.mode = data.mode || null;
    state.reportMode = data.report_mode || surveyEntry.focus;
    surveyEntry.statsSource = data.stats_source;
    if (state.mode === 'crosstab') {
      const ctxResponse = await fetch('/api/survey-context/' + state.sessionId, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(readContextForm()),
      });
      if (!ctxResponse.ok) throw new Error('保存调研背景失败，请重试');
    }
    renderSurveyPlanSettings();
    await startPlan();
    $('qe-focus-status').textContent = '';
  } catch (error) {
    $('qe-focus-status').textContent = error.message;
    showToast(error.message, 'error');
  } finally { entrySetBusy(false); renderSurveyFocus(); }
}

function returnToSurveyFocus() {
  if (surveyEntryBusy() || state.currentStep !== 3 || state.viewMode !== 'session') return;
  goStep(2);
  $('qe-focus-status').textContent = '';
  renderSurveyFocus();
  $(surveyEntry.statsSource === 'external_crosstab' ? 'qe-return-upload' : 'qe-change-focus').focus();
  document.querySelector('.main').scrollTo({ top: 0, behavior: 'auto' });
}
$('qe-retry-plan').addEventListener('click', returnToSurveyFocus);

function resetUploadZone() {
  surveyEntry.step1View = 'picker';
  surveyEntry.inlineFocusOpen = false;
  $('qe-optional-files').open = false;
  surveyEntry.method = 'local';
  surveyEntry.files = { responses: null, questionnaire: null, statistics: null };
  syncSurveySheetPicker();
  surveyEntry.preferredFocus = 'insight';
  surveyEntry.focus = 'insight';
  surveyEntry.statsSource = 'python';
  surveyEntry.platform = 'auto';
  surveyEntry.familyId = '';
  surveyEntry.importSignature = '';
  state.uploadedFilename = '';
  state.questionnaireUsed = false;
  state.columnDraftSession = null;
  state.selectedQuestionKeys = null;
  state.columnFilter = 'all';
  Object.keys(ENTRY_FILE_RULES).forEach(key => { $('qe-' + key).value = ''; });
  $('qe-focus-preview').open = false;
  $('context-form-details').open = true;
  $('qe-plan-details').open = false;
  $('qe-focus-status').textContent = '';
  $('qe-plan-settings').hidden = true;
  entryStatus('');
  renderSurveyEntry();
}
renderSurveyEntry();
