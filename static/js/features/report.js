function revealReportTarget(target) {
  for(let ancestor=target?.parentElement;ancestor;ancestor=ancestor.parentElement)if(ancestor.tagName==='DETAILS')ancestor.open=true;
}
function reportModeLabel(mode) {return {quick:'快速总结',insight:'观点洞察',statistics:'统计解读'}[mode]||'观点洞察';}
// ============================================================
// STEP 4: Stats + Report
// ============================================================

function showReportFailureUi(message) {
  const rawMessage = String(message || '服务暂时不可用，请稍后重试');
  let cleanMessage = rawMessage;
  if (/Dify\s+503/i.test(rawMessage)) {
    cleanMessage = 'Dify 服务暂时不可用（503），自动重试后仍未恢复，请稍后重新生成。';
  } else if (/Dify\s+(?:502|504)/i.test(rawMessage)) {
    cleanMessage = 'Dify 网关暂时无法完成请求，自动重试后仍未恢复，请稍后重新生成。';
  } else if (cleanMessage.length > 300) {
    cleanMessage = rawMessage.slice(0, 300) + '…';
  }
  state.sessionReport.error = cleanMessage;
  const progress = state.sessionReport.generationProgress;
  progress.endedAt = Date.now();
  renderReportGeneration(progress);
  _renderReportGenerationPreview();
}

function _formatReportWaitTime(ms) {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

function formatReportDuration(value) {
  if (value === null || value === undefined || value === '') return '';
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) return '';
  const totalSeconds = Math.round(parsed);
  if (totalSeconds < 1) return '少于 1 秒';
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  return [
    hours ? `${hours} 小时` : '',
    minutes ? `${minutes} 分` : '',
    seconds || (!hours && !minutes) ? `${seconds} 秒` : '',
  ].filter(Boolean).join(' ');
}

function _parseReportProgress(message) {
  const match = String(message || '').match(/分章生成\s+(\d+)\/(\d+)[：:]\s*(.+)/);
  if (!match) return null;
  return {
    current: Number(match[1]),
    total: Number(match[2]),
    task: match[3].replace(/[.…]+$/, '').trim(),
  };
}

const REPORT_PHASE_LABELS = {
  themes: '逐题主题分析',
  synthesis: '跨题观点归纳',
  writing: '报告撰写',
  finalize: '校验并保存',
};
const REPORT_PHASE_ORDER = Object.keys(REPORT_PHASE_LABELS);
const REPORT_USAGE_PHASE_LABELS = {...REPORT_PHASE_LABELS, audit: 'AI 结论与统计核验'};
const REPORT_LLM_LEGACY_TEXT = '该版本未记录模型/token用量';

function _normalizeReportUsageNumber(value) {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : 0;
}

function _normalizeReportModelList(value) {
  if (!Array.isArray(value)) return [];
  return [...new Set(value.map(item => String(item || '').trim()).filter(Boolean))];
}

function _normalizeReportActiveModels(value) {
  if (!value || typeof value !== 'object') return {};
  return Object.fromEntries(
    Object.entries(value)
      .map(([model, count]) => [String(model || '').trim(), _normalizeReportUsageNumber(count)])
      .filter(([model, count]) => model && count > 0),
  );
}

function normalizeReportLlmUsage(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const normalizeNode = node => {
    const source = node && typeof node === 'object' ? node : {};
    return {
      models_used: _normalizeReportModelList(source.models_used),
      fallback_models_used: _normalizeReportModelList(source.fallback_models_used),
      input_tokens: _normalizeReportUsageNumber(source.input_tokens),
      output_tokens: _normalizeReportUsageNumber(source.output_tokens),
      total_tokens: _normalizeReportUsageNumber(source.total_tokens),
      call_count: _normalizeReportUsageNumber(source.call_count),
      usage_reported_call_count: _normalizeReportUsageNumber(source.usage_reported_call_count),
      usage_missing_call_count: _normalizeReportUsageNumber(source.usage_missing_call_count),
      active_calls: _normalizeReportUsageNumber(source.active_calls),
      active_models: _normalizeReportActiveModels(source.active_models),
      model_usage: source.model_usage,
      estimated_cost_usd: source.estimated_cost_usd ?? null,
      cost_status: source.cost_status,
      cost_incomplete: source.cost_incomplete === true,
    };
  };
  const phases = {};
  let hasAnySignal = false;
  Object.keys(REPORT_USAGE_PHASE_LABELS).forEach(phase => {
    phases[phase] = normalizeNode(raw.phases?.[phase]);
    const phaseUsage = phases[phase];
    if (
      phaseUsage.models_used.length
      || phaseUsage.fallback_models_used.length
      || phaseUsage.total_tokens
      || phaseUsage.call_count
      || phaseUsage.usage_reported_call_count
      || phaseUsage.usage_missing_call_count
      || phaseUsage.active_calls
      || Object.keys(phaseUsage.active_models).length
    ) {
      hasAnySignal = true;
    }
  });
  const totals = normalizeNode(raw.totals);
  if (
    totals.models_used.length
    || totals.fallback_models_used.length
    || totals.total_tokens
    || totals.call_count
    || totals.usage_reported_call_count
    || totals.usage_missing_call_count
    || totals.active_calls
    || Object.keys(totals.active_models).length
  ) {
    hasAnySignal = true;
  }
  return {
    phases,
    totals,
    hasAnySignal,
  };
}

function _reportUsageActiveModelsText(activeModels = {}) {
  return Object.entries(activeModels)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
    .map(([model, count]) => (count > 1 ? `${model} × ${count}` : model))
    .join('、');
}

function _reportUsageModelText(usage, { running = false } = {}) {
  if (!usage) return running ? '模型待调用' : '未记录模型';
  const activeModelsText = _reportUsageActiveModelsText(usage.active_models);
  if (usage.active_calls > 0 && activeModelsText) {
    return `当前：${activeModelsText}`;
  }
  const usedModels = usage.models_used.join('、');
  const fallbackModels = usage.fallback_models_used.join('、');
  if (usedModels && fallbackModels) return `已用：${usedModels}；备选：${fallbackModels}`;
  if (usedModels) return `已用：${usedModels}`;
  if (fallbackModels) return `已用：${fallbackModels}`;
  if (usage.call_count > 0) return `已发起 ${usage.call_count} 次调用`;
  return running ? '等待开始' : '未记录模型';
}

function _reportUsageTokensText(usage, { waitingText = 'Token 待统计', compact = false } = {}) {
  if (!usage) return waitingText;
  if (!usage.total_tokens && !usage.usage_missing_call_count && !usage.usage_reported_call_count) {
    return usage.call_count > 0 ? waitingText : '等待开始';
  }
  const total = (usage.total_tokens || 0).toLocaleString('zh-CN');
  if (usage.usage_missing_call_count > 0) {
    const missing = `${usage.usage_missing_call_count} 次未返回计费数据`;
    return `已统计 ${total}+ tokens（${missing}${compact ? '' : '，不影响正文'}）`;
  }
  return `已统计 ${total} tokens`;
}

function _reportUsagePhaseMeta(
  phase,
  progressState,
  usageState,
  { running = false, hasReport = false } = {},
) {
  const phaseUsage = usageState?.phases?.[phase] || null;
  const phaseStatus = progressState?.phases?.[phase] || 'pending';
  if (!running && usageState && usageState.hasAnySignal === false) {
    return '未记录模型/token';
  }
  if (!phaseUsage || (
    !phaseUsage.call_count
    && !phaseUsage.total_tokens
    && !phaseUsage.usage_reported_call_count
    && !phaseUsage.usage_missing_call_count
    && !phaseUsage.active_calls
    && !phaseUsage.models_used.length
    && !phaseUsage.fallback_models_used.length
  )) {
    if (!running && hasReport && usageState?.hasAnySignal) return '本环节未调用模型';
    if (!running && hasReport) return '未记录模型/token';
    if (phaseStatus === 'pending') return running ? '等待开始' : '未开始';
    if (running && phaseStatus === 'active') return '本地处理中，暂未调用模型';
    if (running && ['completed', 'degraded', 'skipped'].includes(phaseStatus)) {
      return '本环节未调用模型';
    }
    return running ? '等待写入模型 / Token' : '未记录模型/token';
  }
  return `${_reportUsageModelText(phaseUsage, { running })} · ${_reportUsageTokensText(phaseUsage)}`;
}

function _reportUsagePhaseDetailLines(usage, fallbackText) {
  if (!usage) return [fallbackText];
  const lines = [];
  const activeModelsText = _reportUsageActiveModelsText(usage.active_models);
  if (usage.active_calls > 0 && activeModelsText) {
    lines.push(`当前：${activeModelsText}`);
  }
  if (usage.models_used.length) {
    lines.push(`已用：${usage.models_used.join('、')}`);
  } else if (usage.call_count > 0 && !activeModelsText) {
    lines.push(`已发起 ${usage.call_count} 次调用`);
  }
  if (usage.fallback_models_used.length) {
    lines.push(`备选：${usage.fallback_models_used.join('、')}`);
  }
  if (
    usage.call_count > 0
    || usage.active_calls > 0
    || usage.total_tokens > 0
    || usage.usage_reported_call_count > 0
    || usage.usage_missing_call_count > 0
  ) {
    let tokenText = _reportUsageTokensText(usage, { waitingText: '待统计', compact: true });
    if (tokenText === '等待开始') tokenText = '待统计';
    lines.push(`Token 消耗：${tokenText}`);
  }
  if (usage.call_count && usage.cost_status && window.UsageCost) {
    lines.push('估算费用 ' + window.UsageCost.task(usage));
  }
  return lines.length ? lines : [fallbackText];
}

function _reportUsageSummaryTexts(usageState, { running = false, hasReport = false } = {}) {
  if (!usageState) {
    if (running) {
      return {
        total: '模型 / Token 将在调用后显示',
        note: '生成过程中会按环节持续刷新',
        legacy: false,
      };
    }
    if (hasReport) {
      return { total: REPORT_LLM_LEGACY_TEXT, note: '', legacy: true };
    }
    return { total: '', note: '', legacy: false };
  }
  if (!running && hasReport && usageState.hasAnySignal === false) {
    return { total: REPORT_LLM_LEGACY_TEXT, note: '', legacy: true };
  }
  const totals = usageState.totals;
  const total = _reportUsageTokensText(totals, { waitingText: 'Token 待统计' });
  const noteParts = [];
  const modelText = _reportUsageModelText(totals, { running });
  if (modelText && modelText !== '等待开始' && modelText !== '模型待调用') noteParts.push(modelText);
  if (totals.call_count > 0) noteParts.push(`共 ${totals.call_count} 次调用`);
  return {
    total,
    note: noteParts.join(' · '),
    legacy: false,
  };
}

function renderReportLlmUsage({ progressState = null, running = false } = {}) {
  const ctx = activeReportCtx();
  const usageState = normalizeReportLlmUsage(ctx?.reportLlmUsage);
  const hasReport = Boolean(ctx?.reportMd);
  const summary = _reportUsageSummaryTexts(usageState, { running, hasReport });

  const toolbar = $('report-toolbar-llm');
  const popover = $('report-llm-popover');
  const toolbarTotal = $('report-toolbar-llm-total');
  const toolbarNote = $('report-toolbar-llm-note');
  const toolbarPhases = $('report-toolbar-llm-phases');
  if (!toolbar || !popover || !toolbarTotal || !toolbarNote || !toolbarPhases) return;

  const toolbarVisible = hasReport || Boolean(usageState) || running;
  popover.hidden = !toolbarVisible;
  if (!toolbarVisible) setReportLlmPopoverOpen(false);
  const totals = usageState?.totals;
  const versionCost = summary.legacy || !totals?.cost_status
    ? (running ? '估算待统计' : '历史未分拆')
    : window.UsageCost?.task(totals, {noCalls: !totals.call_count}) || '—';
  toolbarTotal.textContent = `当前版本阶段消耗（${versionCost}）`;
  toolbarNote.textContent = [summary.total, summary.note].filter(Boolean).join(' · ');
  const badge = $('report-cost-badge');
  if (badge) {
    badge.textContent = versionCost;
    badge.hidden = !hasReport || running;
  }
  const quick = ctx?.reportMode === 'quick';
  const phases = quick ? ['writing', 'audit'] : REPORT_PHASE_ORDER;
  toolbarPhases.innerHTML = phases.map(phase => {
    if (quick && phase === 'audit' && ctx?.reportAudit?.audit_state === 'not_started') {
      return '<div class="report-toolbar__llm-phase"><strong>AI 结论与统计核验</strong><span>尚未启动</span></div>';
    }
    if (quick && hasReport && phase === 'audit' && !ctx?.reportAudit?.audit_state) return '';
    const phaseLabel = quick && hasReport && phase === 'writing' && !ctx?.reportAudit?.usage_split
      ? '历史记录：写作与核验合计' : REPORT_USAGE_PHASE_LABELS[phase];
    const phaseUsage = usageState?.phases?.[phase] || null;
    const hasPhaseData = Boolean(
      phaseUsage
      && (
        phaseUsage.call_count
        || phaseUsage.total_tokens
        || phaseUsage.usage_reported_call_count
        || phaseUsage.usage_missing_call_count
        || phaseUsage.active_calls
        || phaseUsage.models_used.length
        || phaseUsage.fallback_models_used.length
      )
    );
    const phaseStatus = progressState?.phases?.[phase] || '';
    const className = hasPhaseData
      ? (phaseUsage?.active_calls > 0 || phaseStatus === 'active'
        ? 'report-toolbar__llm-phase report-toolbar__llm-phase--active'
        : 'report-toolbar__llm-phase report-toolbar__llm-phase--done')
      : `report-toolbar__llm-phase${summary.legacy ? ' report-toolbar__llm-phase--legacy' : ''}`;
    const meta = _reportUsagePhaseMeta(
      phase,
      progressState,
      usageState,
      { running: running && state.viewMode === 'session', hasReport },
    );
    const detailLines = _reportUsagePhaseDetailLines(phaseUsage, meta);
    return `
      <div class="${className}">
        <strong>${esc(phaseLabel)}</strong>
        <div class="report-toolbar__llm-phase-details" title="${esc(detailLines.join('；'))}">
          ${detailLines.map(line => `<span>${esc(line)}</span>`).join('')}
        </div>
      </div>`;
  }).join('');
}

const REPORT_GENERATION_SAMPLE_THRESHOLD = 500;
const REPORT_GENERATION_DONE = new Set(['completed', 'degraded', 'skipped']);
const REPORT_GENERATION_PHASES = {
  stats: ['计算统计数据', '计算频数、占比与交叉表'],
  quickWriter: ['整份写作', '结合已选题目、统计与原始回答'],
  comparison: ['Python 自动量表校验', '核对量表均值高低与排序'],
  shortWriter: ['AI 逐章撰写报告', '每章完成并校验后陆续展示'],
  themes: [REPORT_PHASE_LABELS.themes, '提炼各道开放题的回答主题'],
  synthesis: [REPORT_PHASE_LABELS.synthesis, '归纳跨题的共同观点'],
  writing: [REPORT_PHASE_LABELS.writing, '按已确认的大纲撰写报告'],
  finalize: [REPORT_PHASE_LABELS.finalize, '核对统计引用并保存'],
  audit: ['继续核验', '沿用原版本的正文与已保存进度'],
  saveAudit: ['保存核验结果', '将结果更新到原报告版本'],
  partialValidate: ['校验基础版本', '确认选定题目或章节'],
  partialWriter: ['重写目标章节', '保留其他章节正文'],
  partialSave: ['保存新版本', '基础版本仍可查看'],
};

function _createReportTaskProgress({mode, sampleCount, statsPending, auditResume, options, returnToReport}) {
  return {
    mode,
    sampleCount,
    large: sampleCount > REPORT_GENERATION_SAMPLE_THRESHOLD,
    statsPending,
    auditResume,
    options,
    returnToReport,
    startedAt: Date.now(),
    endedAt: null,
    streamOpened: false,
    stopRequested: false,
    phases: {},
    checkpointPhases: [],
    checkpointLabel: '',
    reusedPhases: new Set(),
    hasQualitativeStages: false,
    items: new Map(),
    notices: new Map(),
    current: null,
    chapter: null,
    capacity: null,
    message: '',
    percent: 0,
    completed: false,
    hasPreview: false,
    previewFrame: null,
  };
}

function _reportQuestionLabel(item) {
  const part = Number(item.part_index) > 0
    ? `Part ${item.part_index}${item.part_name ? ` · ${item.part_name}` : ''}`
    : (item.part_name || '未分章开放题');
  return `${part} · ${item.question_name || '开放题'}`;
}

function _reportNoticeTag(event) {
  if (event.status === 'retrying') return '自动重试中';
  if (event.status === 'skipped') return '已跳过';
  if (/未(?:能)?归入(?:具体主题|跨题观点)/.test(event.impact)) return '少量回答未归类';
  if (event.status === 'degraded') {
    return event.phase === 'synthesis' ? '已跳过跨题汇总' : '改用原文直写';
  }
  return '处理提醒';
}

function _applyAnalysisProgress(progress, event) {
  if (Array.isArray(event.checkpoint_phases)) {
    progress.checkpointPhases = event.checkpoint_phases;
    progress.checkpointLabel = event.checkpoint_label;
  }
  if (event.reused) progress.reusedPhases.add(event.phase);
  if (event.phase === 'stats') progress.statsPending = event.status === 'active';
  if (['themes', 'synthesis'].includes(event.phase) && event.status !== 'skipped') {
    progress.hasQualitativeStages = true;
  }
  if (event.phase === 'postwrite' && event.stage === 'writer_capacity') {
    progress.capacity = event.writer_capacity || progress.capacity;
    return;
  }
  if (!progress.sampleCount && !progress.large && ['themes', 'synthesis'].includes(event.phase) && event.status === 'active') {
    progress.large = true;
    progress.percent = 0;
  }

  progress.current = event;
  const phase = event.phase === 'postwrite'
    ? (event.stage === 'comparison' ? 'comparison' : 'writing')
    : event.phase;
  const status = event.status || 'active';
  const scopeKey = event.scope_key != null ? String(event.scope_key) : null;
  const previousItem = scopeKey != null ? progress.items.get(scopeKey) : null;
  if (scopeKey != null) {
    progress.items.set(scopeKey, {...previousItem, ...event});
  }
  // A completed question does not mean the entire phase is complete.
  progress.phases[phase] = scopeKey == null ? status : 'active';
  const noticeKey = scopeKey != null ? `scope:${scopeKey}` : `phase:${phase}`;
  const movedPastRetry = previousItem && progress.notices.get(noticeKey)?.status === 'retrying' && (
    previousItem.phase !== event.phase || (event.step && previousItem.step !== event.step)
  );
  if (status === 'recovered' || event.impact === 'none' || (!event.impact && (status === 'completed' || movedPastRetry))) {
    progress.notices.delete(noticeKey);
  } else if (event.impact) {
    progress.notices.set(noticeKey, {
      key: noticeKey,
      scopeKey,
      phase,
      status,
      tag: _reportNoticeTag(event),
      tone: status === 'retrying' ? 'info' : 'warning',
      label: scopeKey != null
        ? _reportQuestionLabel(progress.items.get(scopeKey))
        : (REPORT_PHASE_LABELS[phase] || '处理提醒'),
      text: event.impact,
    });
  }
  const standardPhaseIndex = REPORT_PHASE_ORDER.indexOf(event.phase);
  if (standardPhaseIndex > 0) {
    for (const previous of REPORT_PHASE_ORDER.slice(0, standardPhaseIndex)) {
      if (!REPORT_GENERATION_DONE.has(progress.phases[previous])) progress.phases[previous] = 'completed';
    }
  }
  progress.message = event.message || '';
}

function _reportGenerationTrack(progress) {
  const {current, phases} = progress;
  if (progress.auditResume) {
    return {keys: ['audit', 'saveAudit'], index: Number(current?.stage === 'saving')};
  }
  if (progress.mode === 'quick') {
    return {keys: ['stats', 'quickWriter', 'comparison'],
      index: !current || current.phase === 'stats' ? 0 : current.stage === 'comparison' ? 2 : 1};
  }
  const hasStageStats = progress.statsPending || current?.phase === 'stats' || progress.checkpointPhases.includes('stats');
  if (progress.large || progress.checkpointPhases.includes('themes')
      || (hasStageStats && progress.hasQualitativeStages)) {
    const keys = hasStageStats ? ['stats', ...REPORT_PHASE_ORDER] : REPORT_PHASE_ORDER;
    return {keys, index: Math.max(0, keys.indexOf(current?.phase))};
  }
  return {keys: ['stats', 'shortWriter'], index: Number(!progress.statsPending),
    states: {stats: progress.statsPending ? 'active' : 'completed', shortWriter: phases.writing}};
}

function _reportProgressPercent(progress, track) {
  if (progress.completed) return 100;
  const {current, chapter} = progress;
  let withinStep = 0.08;
  if (current?.phase === 'themes' && Number(current.item_total) > 0) {
    const done = [...progress.items.values()].filter(item => REPORT_GENERATION_DONE.has(item.status)).length;
    withinStep = done / Number(current.item_total);
  } else if (track.keys[track.index] === 'finalize' && current?.status === 'completed') {
    withinStep = 1;
  } else if (current?.phase === 'writing' && chapter?.total > 0) {
    withinStep = Math.max(0.08, (chapter.current - 1) / chapter.total);
  } else if (progress.mode === 'quick' && progress.hasPreview && track.index === 0) {
    withinStep = 0.75;
  } else if (current?.status === 'completed' && current.scope_key == null && (progress.large || current.stage === 'comparison')) {
    withinStep = 1;
  }
  return Math.min(99, Math.round(((track.index + Math.min(1, withinStep)) / track.keys.length) * 100));
}

function _renderReportPhaseTrack(progress, {keys, index, states = progress.phases}, interrupted) {
  const list = $('report-phase-track');
  list.dataset.length = String(keys.length);
  list.innerHTML = keys.map((key, step) => {
    const [label, caption] = REPORT_GENERATION_PHASES[key];
    let status = 'pending';
    if (progress.completed) status = states[key] === 'skipped' || states[key] === 'degraded' ? states[key] : 'completed';
    else if (step === index) status = interrupted ? 'failed' : REPORT_GENERATION_DONE.has(states[key]) ? states[key] : 'active';
    else if (step < index) status = REPORT_GENERATION_DONE.has(states[key]) ? states[key] : 'completed';
    if (progress.checkpointPhases.includes(key) && ['pending', 'failed'].includes(status)) status = 'completed';
    const mark = {completed: '✓', failed: '!', skipped: '–', degraded: '!' }[status] || step + 1;
    const detail = progress.reusedPhases.has(key) ? '已复用已完成产物'
      : interrupted && progress.checkpointPhases.includes(key) ? '已保存，可在继续时复用'
      : {completed: '已完成', skipped: '已跳过', degraded: '已使用备用方式',
        failed: '本阶段已中断'}[status] || caption;
    return `<li class="report-phase report-phase--${status}" data-report-phase="${key}"${status === 'active' ? ' aria-current="step"' : ''}>
      <span class="report-phase__marker" aria-hidden="true">${mark}</span>
      <div class="report-phase__body"><strong>${label}</strong><small class="report-phase__meta">${detail}</small></div>
    </li>`;
  }).join('');
}

function _renderWriterCapacity(notice) {
  const chip = $('report-writer-capacity');
  chip.hidden = !notice;
  chip.dataset.status = notice?.status || '';
  if (!notice) {
    chip.textContent = '';
    return;
  }
  const label = {
    checking: '正在估算容量',
    sufficient: '容量余量充足',
    near_limit: '容量接近上限',
    over_limit: '容量已达到或超出上限',
  }[notice.status] || '容量暂时无法估算';
  const percent = notice.occupancy_percent;
  chip.textContent = Number.isFinite(percent) ? `${label} · ${percent}%` : label;
}

function _visibleReportNotices(progress) {
  const notices = [...progress.notices.values()].filter(
    notice => !progress.endedAt || notice.status !== 'retrying',
  );
  const affectedThemeQuestions = notices.filter(
    notice => notice.phase === 'themes' && notice.scopeKey != null && notice.status === 'degraded',
  ).length;
  return {
    affectedThemeQuestions,
    notices: affectedThemeQuestions
      ? notices.filter(notice => notice.key !== 'phase:themes' || notice.status !== 'degraded')
      : notices,
  };
}

function _renderReportGenerationDetails(progress, report = state.sessionReport) {
  const usage = report.reportLlmUsage;
  const running = report.running && !progress.endedAt;
  const summary = _reportUsageSummaryTexts(usage, {running});
  const {notices, affectedThemeQuestions} = _visibleReportNotices(progress);
  const onlyRetrying = notices.length > 0 && notices.every(notice => notice.status === 'retrying');
  _renderWriterCapacity(progress.capacity);
  const totals = usage?.totals;
  const cost = totals?.call_count && totals.cost_status && window.UsageCost
    ? '估算费用 ' + window.UsageCost.task(totals) : '';
  const totalText = usage?.hasAnySignal
    ? [summary.note, summary.total, cost].filter(Boolean).join(' · ')
    : running ? '模型 / Token 将在调用后显示' : '本轮用量尚未返回';
  const badge = notices.length
    ? `<span class="report-generation-details__notice-count">${esc(`${notices.length} 项${onlyRetrying ? '自动重试中' : '处理提醒'}`)}</span>`
    : '';
  $('report-llm-total').innerHTML = esc(totalText) + badge;
  const body = $('report-generation-detail-body');
  const phases = progress.mode === 'quick' || progress.auditResume
    ? [progress.auditResume ? 'audit' : 'writing']
    : REPORT_PHASE_ORDER.filter(phase => progress.large || phase === 'writing' || usage?.phases?.[phase]?.call_count);
  const capacity = progress.capacity ? `
    <section class="report-generation-details__capacity">
      <h3>容量预估</h3>
      ${[progress.capacity.message, progress.capacity.impact].filter(Boolean)
        .map(line => `<div>${esc(line)}</div>`).join('')}
    </section>` : '';
  const usageCards = phases.map(phase => {
    const meta = _reportUsagePhaseMeta(phase, progress, usage, {running});
    const lines = _reportUsagePhaseDetailLines(usage?.phases?.[phase], meta);
    return `<div class="report-generation-details__usage-card">
      <strong>${esc(REPORT_USAGE_PHASE_LABELS[phase])}</strong>
      ${lines.map(line => `<div>${esc(line)}</div>`).join('')}
    </div>`;
  }).join('');
  const missingUsageNote = usage?.totals?.usage_missing_call_count > 0
    ? '<p>“未返回计费数据”仅表示模型服务未回传 Token 数，不代表调用失败。</p>' : '';
  const modelUsage = `
    <section class="report-generation-details__usage">
      <h3>模型与用量</h3>
      ${missingUsageNote}
      <div class="report-generation-details__usage-grid">${usageCards}</div>
    </section>`;
  let overview = '审阅时可留意以下处理情况。';
  if (onlyRetrying && running) {
    overview = '系统正在自动处理临时波动，无需手动干预。';
  } else if (affectedThemeQuestions) {
    overview = `${running ? '报告继续生成。' : ''}以下 ${affectedThemeQuestions} 道题使用了简化统计，审阅时可留意。`;
  }
  const noticeSection = notices.length ? `
    <section class="report-generation-details__notices">
      <h3>处理提醒</h3>
      <p>${esc(overview)}</p>
      <ul class="report-generation-details__notice-list">
        ${notices.map(({tag, tone, label, text}) => `
          <li class="report-generation-details__notice">
            <span class="report-generation-details__notice-tag report-generation-details__notice-tag--${esc(tone)}">${esc(tag)}</span>
            <div><strong>${esc(label)}</strong><div>${esc(text)}</div></div>
          </li>`).join('')}
      </ul>
    </section>` : '';
  body.innerHTML = capacity + modelUsage + noticeSection;
}

function _renderReportGenerationClock(progress, error = state.sessionReport.error) {
  const elapsed = _formatReportWaitTime((progress.endedAt ?? Date.now()) - progress.startedAt);
  const label = error ? '中断于' : (progress.hasPreview || progress.completed || progress.backgroundJob ? '已耗时' : '已等待');
  $('report-generation-elapsed').textContent = `${label} ${elapsed}`;
}

function renderReportGeneration(progress, report = state.sessionReport) {
  const error = report.error;
  const job = progress.backgroundJob;
  const track = progress.backgroundTrack || _reportGenerationTrack(progress);
  if (error && !job && progress.checkpointPhases.includes(track.keys[track.index]) && track.keys[track.index + 1]) {
    track.index++;
  }
  const {keys, index} = track;
  const card = $('report-generation-card');
  card.dataset.state = error ? 'interrupted' : progress.completed ? 'completed' : progress.hasPreview ? 'streaming' : 'running';

  let title = progress.message || REPORT_GENERATION_PHASES[keys[index]][0];
  if (job) title = job.phase_title || title;
  else if (progress.statsPending) title = '正在计算统计数据';
  else if (keys[index] === 'quickWriter') {
    title = progress.hasPreview ? '正在流式输出报告正文' : 'AI 正在整份撰写报告初稿';
  } else if (!progress.message && keys[index] === 'shortWriter') {
    title = '正在逐章撰写报告';
  }
  $('report-stream-status-title').textContent = error ? `报告生成中断：${error}`
    : progress.completed ? '报告已生成并保存' : title;
  $('report-stream-status-meta').textContent = error
    ? (progress.checkpointHint || (progress.checkpointLabel
      ? `已保存至「${progress.checkpointLabel}」，继续时会检查并复用已完成产物。`
      : '继续生成将从头执行本轮任务。'))
    : progress.completed ? '' : job?.phase_meta || (keys[index] === 'quickWriter'
      ? '写作完成后将自动进行量表校验。'
      : '已生成的正文会显示在下方。');
  _renderReportGenerationClock(progress, error);
  $('report-stream-count').textContent = error ? '已中断'
    : `第 ${index + 1} / ${keys.length} ${keys.length >= 4 ? '阶段' : '步'}`;
  progress.percent = job ? job.progress : Math.max(progress.percent, _reportProgressPercent(progress, track));
  $('report-generation-progress').setAttribute('aria-valuenow', String(progress.percent));
  $('report-generation-progress-bar').style.width = `${progress.percent}%`;

  const cancel = $('btn-report-cancel');
  cancel.hidden = Boolean(error) || progress.completed;
  cancel.disabled = progress.stopRequested;
  cancel.textContent = progress.stopRequested ? '正在停止…' : progress.auditResume ? '停止核验' : '停止生成';
  const showRecovery = Boolean(error) && !progress.auditResume;
  for (const [id, unavailable] of [
    ['btn-report-retry', job && !progress.canRetry],
    ['btn-report-restart', job ? !progress.canRestart : Boolean(progress.options?.regenerate)],
    ['btn-report-abandon', false],
  ]) {
    const button = $(id);
    if (!button) continue;
    button.hidden = !showRecovery;
    button.disabled = Boolean(unavailable || progress.actionBusy);
  }
  if ($('btn-report-job-new-analysis')) $('btn-report-job-new-analysis').hidden = !job || Boolean(error) || progress.completed;
  _renderReportPhaseTrack(progress, track, Boolean(error));
  _renderReportGenerationDetails(progress, report);
}

function _renderReportGenerationPreview(report = state.sessionReport) {
  const {generationProgress: progress, stream, error} = report;
  const content = $('report-stream-content');
  $('report-preview-skeleton').hidden = Boolean(error) || progress.hasPreview || progress.completed;
  $('report-preview-status').textContent = error
    ? (progress.hasPreview ? '保留中断前已生成内容' : '中断前尚未生成正文')
    : progress.completed ? '已保存'
      : progress.hasPreview ? (progress.mode === 'quick' ? '实时流式输出中' : '已展示的报告正文') : '等待首段内容输出…';
  if (!progress.hasPreview) {
    content.replaceChildren();
    return;
  }
  // Preview-only Markdown: render external links, image URLs, and raw HTML as text.
  const renderer = new marked.Renderer();
  renderer.html = (value) => esc(value.text ?? value);
  renderer.link = (value, _title, text) => esc(value.text ?? text ?? '');
  renderer.image = renderer.link;
  try {
    content.innerHTML = marked.parse(stream, {renderer});
  } catch {
    content.textContent = stream;
  }
}

const EMPTY_RERUN_INSTRUCTION = '未填写补充要求，本次为重新生成';
let partialRerunRunning = false;
let partialRerunContext = null;

function normalizeReportVersions(versions) {
  return (Array.isArray(versions) ? versions : [])
    .map(item => {
      if (item && typeof item === 'object') {
        const version = Number(item.version ?? item.id ?? item.value);
        if (!Number.isFinite(version)) return null;
        const kind = item.kind || '';
        const rawInstruction = String(item.instruction || '').trim();
        const isRerun = kind !== 'manual' && (kind === 'regenerate' || kind === 'rerun' || item.base_version != null);
        return {
          version,
          label: kind === 'manual' ? '手工版' : item.label || `V${version}`,
          created_at: item.created_at || '',
          instruction: rawInstruction || (isRerun ? EMPTY_RERUN_INSTRUCTION : ''),
          kind,
          base_version: item.base_version == null ? null : toFiniteVersion(item.base_version),
          title: item.title || '',
          report_style: 'full',
          report_mode: item.report_mode || 'insight',
          report_status: item.report_status || 'complete',
          plan_approved_at: item.plan_approved_at || '',
          report_completed_at: item.report_completed_at || '',
          report_duration_seconds: item.report_duration_seconds,
          rerun_details: item.rerun_details && typeof item.rerun_details === 'object'
            ? item.rerun_details
            : {},
        };
      }
      const version = Number(item);
      if (!Number.isFinite(version)) return null;
      return { version, label: `V${version}`, created_at: '' };
    })
    .filter(Boolean)
    .sort((a, b) => a.version - b.version);
}

function toFiniteVersion(value) {
  const version = Number(value);
  return Number.isFinite(version) ? version : null;
}

let reportVersionLoadSerial = 0;
let reportVersionLoadTarget = null;

let quickRegenerationChecking = false;

async function ensureQuickRegenerationAllowed() {
  const ctx = activeReportCtx();
  if (ctx.reportMode !== 'quick') return true;
  if (quickRegenerationChecking) return false;
  const full = () => (ctx.versions || []).filter(item => item.kind !== 'manual').length >= Number(ctx.maxVersions || 5);
  const notifyFull = () => showToast(`报告版本已达上限（${ctx.maxVersions || 5} 个），请先删除一个旧版本。`, 'info', 7000);
  if (full()) { notifyFull(); return false; }
  const reportId = activeReportId(), mode = state.viewMode, version = activeVersionNumber();
  quickRegenerationChecking = true;
  updateReportActionAvailability();
  try {
    const url = mode === 'history' ? `/api/history/${encodeURIComponent(reportId)}?version=${version}`
      : `/api/report/${encodeURIComponent(reportId)}/versions`;
    const response = await fetch(url, {credentials:'same-origin', cache:'no-store'});
    const data = await response.json();
    if (activeReportCtx() !== ctx || activeReportId() !== reportId || state.viewMode !== mode || activeVersionNumber() !== version) return false;
    if (!response.ok || !Array.isArray(data.versions)) throw new Error(data.detail || '无法确认报告版本数量');
    ctx.versions = normalizeReportVersions(data.versions);
    ctx.maxVersions = Number(data.max_versions || ctx.maxVersions || 5);
    ctx.nextVersion = data.next_version || ctx.nextVersion;
    updateReportVersionUi();
    if (full()) { notifyFull(); return false; }
    return true;
  } catch (error) {
    showToast(`未开始重新生成：${error.message}。当前报告已保留。`, 'error');
    return false;
  } finally {
    quickRegenerationChecking = false;
    updateReportActionAvailability();
  }
}

function reportInteractionBusy({allowQuickAuditRead = false} = {}) {
  return !!(
    state.reportEdit || quickRegenerationChecking || (!allowQuickAuditRead && activeQuickAudit) || state.sessionReport.running
    || partialRerunRunning
    || state.qaLoading
    || state.reportVersionLoading
    || state.historyLoading
  );
}

function activeReportInteractionBusy() {
  return !!(
    state.reportEdit || quickRegenerationChecking || (activeQuickAudit && quickAuditViewMatches(activeQuickAudit)) || partialRerunRunning
    ||
    state.qaLoading
    || state.reportVersionLoading
    || state.historyLoading
    || (state.viewMode === 'session' && state.sessionReport.running)
  );
}

function updateReportActionAvailability() {
  const busy = activeReportInteractionBusy();
  const editBtn = $('btn-report-edit');
  if (editBtn) {
    const ctx = activeReportCtx();
    const writable = ctx?.canEdit !== false && window.PlatformPermissions?.canUse('survey') !== false;
    const ready = activeReportId() && activeVersionNumber(ctx) && ctx?.reportMd?.trim()
      && (!ctx.reportStatus || ['complete', 'partial'].includes(ctx.reportStatus));
    editBtn.hidden = !writable || !!state.reportEdit;
    editBtn.disabled = !writable || !ready || reportInteractionBusy() || ctx?.reportAudit?.status === 'running'
      || (state.viewMode === 'session' && window.ReportJobs?.currentSessionJob?.()?.status === 'running');
    editBtn.title = editBtn.disabled ? '报告生成、核验或其他操作完成后可编辑' : '保留全部机器版，只更新唯一的手工版';
  }
  const renameBtn = $('btn-report-rename');
  if (renameBtn) renameBtn.disabled = !activeReportId() || busy;
  const regenerateBtn = $('btn-report-regenerate');
  if (regenerateBtn) regenerateBtn.disabled = !activeReportId() || busy;
  document.querySelectorAll('[data-report-export], [data-export-format-trigger]').forEach(button => { button.disabled = busy; });
  if ($('btn-export-feishu-evidence')) syncFeishuEvidenceControls(busy);
  document.querySelectorAll('[data-postwrite-action]').forEach(button => { button.disabled = busy || activeReportCtx()?.canEdit === false || window.PlatformPermissions?.canUse('survey') === false; });
  document.querySelectorAll('[data-postwrite-locate]').forEach(button => { button.disabled = reportInteractionBusy(); });
  const exportDropdown = $('btn-export-dropdown');
  if (exportDropdown) exportDropdown.disabled = busy;
  const partialRerunBtn = $('btn-report-partial-rerun');
  if (partialRerunBtn) {
    const ctx = activeReportCtx();
    const postwrite = !!ctx?.reportAudit || ctx?.inputSnapshot?.report_engine === 'postwrite-v1';
    const readOnly = ctx?.canEdit === false || window.PlatformPermissions?.canUse('survey') === false;
    partialRerunBtn.disabled = !activeReportId() || busy || postwrite || readOnly;
    partialRerunBtn.title = readOnly ? '当前报告仅可查看'
      : postwrite ? '此版本可整份重写或继续未完成核验，暂不支持按章节重做' : '';
    const badge = $('report-partial-rerun-badge');
    if (badge) {
      const missing = ctx?.partialRerun?.missing_scope_keys?.length || 0;
      badge.hidden = !missing || postwrite || state.reportVersionLoading || state.historyLoading;
      badge.textContent = missing ? `${missing} 题缺统计` : '';
    }
  }
  const validationBtn = $('btn-comparison-validation');
  if (validationBtn) validationBtn.disabled = !activeReportId() || busy;
  const hasSession = !!(
    state.sessionId
    || state.sessionReport.reportMd
    || state.sessionReport.running
  );
  const sessionBtn = $('btn-report-session');
  const historyBtn = $('btn-report-history');
  const backBtn = $('btn-report-back-session');
  if (sessionBtn) sessionBtn.disabled = !!state.reportEdit?.saving || state.qaLoading || state.reportVersionLoading || state.historyLoading || !hasSession;
  if (historyBtn) historyBtn.disabled = !!state.reportEdit?.saving || state.qaLoading || state.reportVersionLoading || state.historyLoading;
  if (backBtn) backBtn.disabled = busy;
  if (busy) $('export-dropdown-menu')?.classList.remove('open');
}

function syncReportVersionMeta(target, meta = {}) {
  if (!target) return;
  if (typeof meta.can_edit === 'boolean') target.canEdit = meta.can_edit;
  const normalized = normalizeReportVersions(meta.versions ?? target.versions);
  target.versions = normalized;
  target.versionInstructions = target.versionInstructions || {};
  normalized.forEach(item => {
    if (item.instruction) target.versionInstructions[item.version] = item.instruction;
  });
  const latestVersion = normalized.filter(item => item.kind !== 'manual').at(-1);
  target.lastVersionInstruction = latestVersion?.kind === 'regenerate'
    ? latestVersion.instruction
    : '';
  target.maxVersions = Number(meta.max_versions ?? target.maxVersions ?? 5) || 5;
  target.canGenerateVersion = meta.can_generate_version ?? target.canGenerateVersion ?? (target === state.sessionReport);
  const nextVersion = toFiniteVersion(meta.next_version);
  const version = toFiniteVersion(meta.version);
  const activeVersion = toFiniteVersion(meta.active_version);
  const selectedVersion = toFiniteVersion(meta.selected_version);
  if (nextVersion != null) target.nextVersion = nextVersion;
  if (version != null) target.version = version;
  if (activeVersion != null) target.activeVersion = activeVersion;
  if (selectedVersion != null) target.selectedVersion = selectedVersion;
  if (!target.selectedVersion) target.selectedVersion = target.version || target.activeVersion || normalized.at(-1)?.version || null;
  const selectedSummary = normalized.find(item => item.version === target.selectedVersion);
  target.reportStyle = 'full';
  target.reportMode = meta.report_mode || selectedSummary?.report_mode || 'insight';
  target.reportStatus = meta.report_status || selectedSummary?.report_status || 'complete';
  const snapshotMetaKey = `${target.id || state.sessionId}:${target.selectedVersion}`;
  const sameSnapshot = target.snapshotMetaKey === snapshotMetaKey;
  if (Object.prototype.hasOwnProperty.call(meta, 'report_charts') || Object.prototype.hasOwnProperty.call(meta, 'report_md')) {
    target.reportCharts = meta.report_charts || null;
  } else if (!sameSnapshot) {
    target.reportCharts = null;
  }
  target.reportAudit = Object.prototype.hasOwnProperty.call(meta, 'report_audit') ? meta.report_audit : (sameSnapshot ? target.reportAudit : null);
  target.inputSnapshot = Object.prototype.hasOwnProperty.call(meta, 'input_snapshot') ? meta.input_snapshot : (sameSnapshot ? target.inputSnapshot : null);
  // 后台任务完成时，ReportJobs.watch 打开 partial_rerun_done 对应的历史版本。
  target.partialRerun = Object.prototype.hasOwnProperty.call(meta, 'partial_rerun') ? meta.partial_rerun : (sameSnapshot ? target.partialRerun : null);
  if (target === state.sessionReport) {
    // 从历史整份重生成时，新会话 ID 与归档 ID 不同。
    const sameSession = target.partialRerunSessionId === state.sessionId;
    target.partialRerunHistoryId = meta.history_id || (sameSession ? target.partialRerunHistoryId : null);
    target.partialRerunSessionId = state.sessionId;
  }
  target.snapshotMetaKey = snapshotMetaKey;
  const hasDuration = Object.prototype.hasOwnProperty.call(meta, 'report_duration_seconds')
    || Object.prototype.hasOwnProperty.call(selectedSummary || {}, 'report_duration_seconds');
  if (hasDuration) {
    const rawDuration = meta.report_duration_seconds ?? selectedSummary?.report_duration_seconds;
    const parsedDuration = Number(rawDuration);
    target.reportDurationSeconds = (
      rawDuration !== null
      && rawDuration !== undefined
      && rawDuration !== ''
      && Number.isFinite(parsedDuration)
      && parsedDuration >= 0
    ) ? parsedDuration : null;
  }
  const completedAt = meta.report_completed_at ?? selectedSummary?.report_completed_at;
  if (completedAt !== undefined) target.reportCompletedAt = completedAt || '';
  const hasLlmUsage = Object.prototype.hasOwnProperty.call(meta, 'report_llm_usage')
    || Object.prototype.hasOwnProperty.call(selectedSummary || {}, 'report_llm_usage');
  if (hasLlmUsage) {
    target.reportLlmUsage = normalizeReportLlmUsage(meta.report_llm_usage ?? selectedSummary?.report_llm_usage);
  }
}

function activeVersionNumber(ctx = activeReportCtx()) {
  return Number(ctx?.selectedVersion || ctx?.version || ctx?.activeVersion || 0) || null;
}

function reportVersionRevisionText(item) {
  if (item?.kind === 'manual') {
    const saved = formatBeijingTime(item.created_at, {fallback: '时间未记录'});
    return `基于 V${item.base_version} · 最后保存于 ${saved}`;
  }
  const details = item?.rerun_details || {};
  if (details.target_label) {
    const base = details.base_version ? `基于 ${reportVersionLabel(details.base_version)}` : '局部重做';
    const changed = Array.isArray(details.changed_sections)
      ? details.changed_sections.join('、')
      : '';
    return `${base} · 重做 ${details.target_label}${changed ? ` · 更新 ${changed}` : ''}`;
  }
  return item?.instruction || (item?.version === 1 ? '首次生成' : '未记录修订要求');
}

function withOptionalVersion(url, version) {
  const numericVersion = toFiniteVersion(version);
  return numericVersion != null ? `${url}?version=${encodeURIComponent(numericVersion)}` : url;
}

// 任务结果读取失败返回 null 以便回退归档。用户已切走时返回 false，停止导航。
async function loadSessionReportVersion(version, {job = null, when = null} = {}) {
  if (state.reportEdit && (when || !discardReportEdit())) return false;
  const requestId = ++reportVersionLoadSerial;
  const sessionId = state.sessionId;
  const mode = currentMode;
  const step = state.viewStep;
  // 手动打开时锁定版本操作。自动打开期间仍可切换任务和查看历史。
  if (!when) {
    reportVersionLoadTarget = job ? null : version;
    state.reportVersionLoading = true;
    updateReportVersionUi();
    applyQAAvailability();
  }
  try {
    const url = `/api/report/${encodeURIComponent(sessionId)}?version=${encodeURIComponent(version)}`;
    const resp = await fetch(url, {cache: 'no-store'}).catch(error => {
      if (!job) throw error;
      return null;
    });
    const data = resp && await resp.json().catch(() => ({}));
    if (requestId !== reportVersionLoadSerial || state.sessionId !== sessionId) return false;
    if (job) {
      if (mode !== currentMode || step !== state.viewStep || (when && !when())) return false;
      if (!resp?.ok || data?.version !== version || typeof data.report_md !== 'string' || !data.report_md.trim()
          || (data.history_id || sessionId) !== job.result_history_id) return null;
      if (currentMode !== 'survey') {
        await switchMode('survey');
        if (currentMode !== 'survey' || requestId !== reportVersionLoadSerial || state.sessionId !== sessionId) return false;
      }
      saveActiveReportUi();
      closeDrawer('history-drawer');
      state.sessionReport.id = sessionId;
      state.sessionReport.reportNo = job.result_report_no || '';
      state.sessionReport.pendingVersionRequest = null;
    } else if (!resp.ok) {
      throw new Error(data.detail || '加载报告版本失败');
    }
    state.viewMode = 'session';
    state.historyId = null;
    state.sessionReport.reportMd = data.report_md || '';
    state.sessionReport.title = data.title || reportTitleFromMarkdown(data.report_md || '');
    state.sessionReport.comparisonValidation = data.comparison_validation || {};
    state.sessionReport.qaMessages = normalizeQAMessages(data.qa_messages || []);
    state.sessionReport.qaHtml = '';
    state.sessionReport.feishuLinkHtml = '';
    syncReportVersionMeta(state.sessionReport, {
      ...data,
      report_llm_usage: data.report_llm_usage,
      version: data.version ?? version,
      selected_version: data.version ?? version,
    });
    renderReportWorkspace(state.sessionReport.reportMd, { preserveQa: true });
    return true;
  } finally {
    if (!when && requestId === reportVersionLoadSerial) {
      reportVersionLoadTarget = null;
      state.reportVersionLoading = false;
      updateReportVersionUi();
      applyQAAvailability();
    }
  }
}

async function loadHistoryReportVersion(version) {
  if (state.reportEdit && !discardReportEdit()) return false;
  const requestId = ++reportVersionLoadSerial;
  const historyId = state.historyReport.id;
  reportVersionLoadTarget = version;
  state.reportVersionLoading = true;
  updateReportVersionUi();
  applyQAAvailability();
  try {
    const resp = await fetch(`/api/history/${historyId}?version=${encodeURIComponent(version)}`);
    const data = await resp.json().catch(() => ({}));
    if (
      requestId !== reportVersionLoadSerial
      || state.historyReport.id !== historyId
    ) return false;
    if (!resp.ok) throw new Error(data.detail || '加载历史版本失败');
    state.viewMode = 'history';
    state.historyId = historyId;
    state.historyReport.reportMd = data.report_md || '';
    state.historyReport.title = data.title || reportTitleFromMarkdown(data.report_md || '');
    state.historyReport.comparisonValidation = data.comparison_validation || {};
    state.historyReport.qaMessages = normalizeQAMessages(data.qa_messages || []);
    state.historyReport.qaHtml = '';
    state.historyReport.feishuLinkHtml = '';
    syncReportVersionMeta(state.historyReport, {
      ...data,
      report_llm_usage: data.report_llm_usage,
      version: data.version ?? version,
      selected_version: data.version ?? version,
    });
    renderReportWorkspace(state.historyReport.reportMd, { preserveQa: true });
    return true;
  } finally {
    if (requestId === reportVersionLoadSerial) {
      reportVersionLoadTarget = null;
      state.reportVersionLoading = false;
      updateReportVersionUi();
      applyQAAvailability();
    }
  }
}

function updateReportVersionUi() {
  const bar = $('report-version-bar');
  const picker = $('report-version-picker');
  const trigger = $('report-version-trigger');
  const value = $('report-version-value');
  const menu = $('report-version-menu');
  const manageBtn = $('btn-report-version-manage');
  const ctx = activeReportCtx();
  const versions = normalizeReportVersions(ctx?.versions);
  const hasVersions = versions.length > 0;
  const generatingVersion = toFiniteVersion(state.sessionReport.generatingVersion);
  const linkedHistoryId = String(state.sessionReport.pendingVersionRequest?.linkedHistoryId || '');
  const isLinkedHistoryRunning = state.viewMode === 'history'
    && linkedHistoryId
    && linkedHistoryId === String(state.historyReport.id || state.historyId || '');
  const isVersionRunning = state.sessionReport.running
    && generatingVersion != null
    && (state.viewMode === 'session' || isLinkedHistoryRunning);
  if (bar) bar.hidden = !hasVersions;
  const displayedVersion = state.reportVersionLoading && reportVersionLoadTarget != null
    ? reportVersionLoadTarget
    : activeVersionNumber(ctx) || versions.at(-1)?.version;
  const pickerDisabled = !hasVersions || !!state.reportEdit?.saving
    || state.qaLoading
    || state.reportVersionLoading
    || state.historyLoading
    || (state.viewMode === 'session' && state.sessionReport.running);
  const manual = versions.find(item => item.kind === 'manual');
  const isManual = !!manual && manual.version === displayedVersion;
  const manualBtn = $('report-manual-version');
  if (manualBtn) {
    manualBtn.hidden = !manual || isManual;
    manualBtn.disabled = pickerDisabled;
    manualBtn.title = manual ? reportVersionRevisionText(manual) : '';
    manualBtn.dataset.reportVersionOption = manual?.version || '';
  }
  if (value) value.textContent = isManual ? '手工版' : displayedVersion ? `V${displayedVersion}` : '';
  if (trigger) {
    trigger.disabled = pickerDisabled;
    trigger.classList.toggle('report-manual-pill', isManual);
    trigger.title = isManual ? reportVersionRevisionText(manual)
      : isVersionRunning ? `正在生成 V${generatingVersion}` : '选择报告版本';
  }
  if (menu) {
    menu.innerHTML = versions.map(item => {
      const isSelected = item.version === displayedVersion;
      const isActive = item.version === ctx?.activeVersion;
      const revision = reportVersionRevisionText(item);
      return `
        <button class="report-version-picker__option${isSelected ? ' report-version-picker__option--selected' : ''}"
          type="button" role="option" aria-selected="${isSelected}" data-report-version-option="${item.version}">
          <span class="report-version-picker__option-version${item.kind === 'manual' ? ' report-manual-pill' : ''}"
            title="${esc(revision)}">${esc(item.label)}${isActive ? ' · 当前生效' : ''}</span>
          <span class="report-version-picker__option-note">${esc(revision)}</span>
        </button>`;
    }).join('');
  }
  if (picker && (!hasVersions || pickerDisabled)) {
    setReportVersionMenuOpen(false);
  }
  if (manageBtn) {
    manageBtn.hidden = !(state.viewMode === 'history' && versions.length > 1 && ctx?.canEdit !== false && window.PlatformPermissions?.canUse('survey') !== false);
    manageBtn.disabled = reportInteractionBusy();
  }
  updateReportActionAvailability();
}

function restorePostwriteAuditReport(saved, event = null) {
  Object.assign(state, saved);
  const target = activeReportCtx();
  if (event) {
    syncReportVersionMeta(target, {...event, selected_version: event.version});
    target.reportMd = event.report_md;
    target.reportAudit = event.report_audit;
    target.reportStatus = event.report_status;
    target.comparisonValidation = event.comparison_validation || {};
    target.reportLlmUsage = normalizeReportLlmUsage(event.report_llm_usage);
    target.qaMessages = event.qa_messages ?? target.qaMessages;
    // Regenerate the display from preserved messages if the archive gained a
    // newer follow-up while this audit was running. No follow-up is discarded.
    if (event.qa_messages) target.qaHtml = '';
  }
  state.sessionReport.running = false;
  renderReportWorkspace(target.reportMd, {preserveQa: true});
}

async function runStats(options = {}, retry = null) {
  if (state.sessionReport.running) return;
  const viewedReport = activeReportCtx();
  const auditResume = !!options.resumeAudit && !!viewedReport.reportAudit;
  if (auditResume && viewedReport.reportMode === 'quick') return runQuickAudit(options.auditScope);
  if (!retry && options.regenerate && viewedReport.reportMode === 'quick' && !await ensureQuickRegenerationAllowed()) return false;
  if (!retry && !options.resumeAudit && window.ReportJobs) return window.ReportJobs.startReport(options);
  const returnToReport = retry ? retry.returnToReport
    : (options.regenerate || options.resumeAudit) && (viewedReport.reportMode === 'quick' || viewedReport.reportAudit)
      ? {viewMode:state.viewMode, historyId:state.historyId, sessionId:state.sessionId, reportMode:state.reportMode,
         sessionReport:JSON.parse(JSON.stringify({...state.sessionReport, generationProgress:null})), historyReport:state.historyReport}
      : null;
  const generationMode = retry?.mode || ((options.regenerate || options.resumeAudit) ? viewedReport.reportMode : state.reportMode) || 'insight';
  const historyContext = retry?.streamOpened && options.resume ? null : options.historyId;
  let generationSessionId = historyContext && (options.resumeAudit || options.regenerate) ? historyContext : state.sessionId;
  if (historyContext && (options.resumeAudit || options.regenerate)) state.sessionId = generationSessionId;
  if (!generationSessionId) {
    showToast('当前分析任务已失效，请重新上传文件', 'error');
    return;
  }
  const generationRequestId = (Number(state.reportGenerationSerial) || 0) + 1;
  state.reportGenerationSerial = generationRequestId;
  const isCurrentGeneration = () => (
    state.reportGenerationSerial === generationRequestId
    && state.sessionId === generationSessionId
  );
  const isLinkedRerun = options.linkedRerun === true;
  const linkedHistoryId = String(
    options.historyId || state.sessionReport.pendingVersionRequest?.linkedHistoryId || '',
  ).trim();
  const generationBaseVersion = toFiniteVersion(
    options.baseVersion || state.sessionReport.pendingVersionRequest?.baseVersion,
  );
  const targetVersion = toFiniteVersion(
    options.targetVersion || state.sessionReport.pendingVersionRequest?.targetVersion,
  );
  const generationInstruction = String(
    options.instruction ?? state.sessionReport.pendingVersionRequest?.instruction ?? '',
  ).trim();
  state.sessionReport.generatingVersion = isLinkedRerun ? targetVersion : null;
  if (isLinkedRerun) {
    state.sessionReport.pendingVersionRequest = {
      linkedHistoryId,
      baseVersion: generationBaseVersion,
      targetVersion,
      instruction: generationInstruction,
    };
  }
  const quickRun = generationMode === 'quick';
  const progress = _createReportTaskProgress({
    mode: generationMode,
    sampleCount: retry?.sampleCount ?? viewedReport.sampleCount,
    statsPending: !options.resumeAudit && !options.regenerate,
    auditResume,
    options,
    returnToReport,
  });
  state.viewMode = 'session';
  state.historyId = null;
  state.reportMode = generationMode;
  Object.assign(state.sessionReport, {
    reportMode: generationMode, reportStyle: 'full', running: true, stream: '',
    reportMd: null, title: '', reportDurationSeconds: null, reportCompletedAt: '',
    reportLlmUsage: null, error: '', generationProgress: progress,
  });
  $('report-generation-title').textContent = auditResume ? '继续核验报告' : `生成${reportModeLabel(generationMode)}`;
  $('report-generation-description').textContent = auditResume
    ? '复用已有正文和已完成核验，结果保存在原版本中。'
    : quickRun ? '按已确认的分析重点和大纲整份写作，完成后自动运行 Python 量表校验。'
      : '基于统计结果与开放题反馈组织分析，章节完成后陆续展示。';
  $('report-generation-details').open = false;
  renderReportGeneration(progress);
  _renderReportGenerationPreview();
  goStep(4);
  updateReportVersionUi();
  applyQAAvailability();

  let generationCancelled = false;
  const statusTimer = window.setInterval(() => {
    if (isCurrentGeneration()) _renderReportGenerationClock(progress);
  }, 1000);
  const showingGeneration = () => state.viewMode === 'session' && state.viewStep === 4;
  const stop = (message = '已停止生成') => {
    generationCancelled = true;
    showReportFailureUi(message);
    if (!showingGeneration()) showToast('本次生成已停止，可返回当前分析查看', 'info');
  };

  try {
    if (isLinkedRerun && targetVersion) showToast(`开始生成 V${targetVersion}`, 'info', 3000);

    const onReportEvent = ev => {
      if (!isCurrentGeneration()) return;
      if (ev.type === 'session_ready' && ev.session_id) {
        generationSessionId = ev.session_id;
        state.sessionId = ev.session_id;
      }
      if (ev.type === 'cancelled') {
        if (ev.checkpoint_phases) {
          progress.checkpointPhases = ev.checkpoint_phases;
          progress.checkpointLabel = ev.checkpoint_label;
        }
        stop(ev.message);
        return;
      }
      if (!progress.streamOpened && ev.type !== 'error') {
        progress.streamOpened = true;
        if (progress.stopRequested && ev.type !== 'report_done') requestReportStop(progress);
      }
      if (ev.type === 'analysis_progress') {
        _applyAnalysisProgress(progress, ev);
        renderReportGeneration(progress);
      }
      if (ev.type === 'report_llm_status') {
        state.sessionReport.reportLlmUsage = normalizeReportLlmUsage(ev.report_llm_usage);
        _renderReportGenerationDetails(progress);
      }
      if (ev.type === 'progress') {
        const chapter = _parseReportProgress(ev.message);
        if (chapter) progress.chapter = chapter;
        progress.message = chapter
          ? `正在撰写报告（${chapter.current} / ${chapter.total} 步）：${chapter.task}`
          : ev.message || progress.message;
        renderReportGeneration(progress);
      }
      if (ev.type === 'chunk' && ev.content) {
        state.sessionReport.stream += ev.content;
        if (!progress.hasPreview && ev.content.trim()) {
          progress.hasPreview = true;
          renderReportGeneration(progress);
        }
        if (progress.hasPreview && progress.previewFrame === null) {
          progress.previewFrame = window.requestAnimationFrame(() => {
            progress.previewFrame = null;
            if (isCurrentGeneration() && state.sessionReport.generationProgress === progress) _renderReportGenerationPreview();
          });
        }
      }
      if (ev.type === 'report_done') {
        progress.completed = true;
        progress.endedAt = Date.now();
        state.sessionReport.running = false;
        state.sessionReport.reportLlmUsage = normalizeReportLlmUsage(ev.report_llm_usage ?? state.sessionReport.reportLlmUsage);
        state.sessionReport.stream = ev.report_md || state.sessionReport.stream;
        progress.hasPreview = Boolean(state.sessionReport.stream.trim());
        renderReportGeneration(progress);
        _renderReportGenerationPreview();
        state.sessionReport.generationProgress = null;
        if (auditResume && ev.audit_updated && returnToReport) {
          restorePostwriteAuditReport(returnToReport, ev);
          const pending = ev.report_status === 'partial';
          showToast(`V${ev.version} 核验结果已更新${pending ? '，仍有未完成项' : ''}；未新增报告版本。`, pending ? 'info' : 'success', 7000);
          if (options.historyId && typeof refreshHistoryEntryAfterGeneration === 'function') {
            refreshHistoryEntryAfterGeneration(options.historyId).catch(error => console.warn('[report] Refresh audit metadata failed:', error));
          }
          return;
        }
        state.sessionReport.id = generationSessionId;
        state.sessionReport.reportMd = ev.report_md;
        state.sessionReport.title = reportTitleFromMarkdown(ev.report_md);
        state.sessionReport.comparisonValidation = ev.comparison_validation || {};
        state.sessionReport.reportNo = ev.report_no || state.sessionReport.reportNo || '';
        state.sessionReport.qaMessages = [];
        state.sessionReport.qaHtml = '';
        state.sessionReport.feishuLinkHtml = '';
        const doneVersion = toFiniteVersion(ev.version) || (isLinkedRerun ? targetVersion : null);
        syncReportVersionMeta(state.sessionReport, {
          ...ev,
          versions: ev.versions || ev.report_versions || state.sessionReport.versions,
          active_version: ev.active_version || ev.active_report_version || doneVersion,
          version: doneVersion ?? ev.version,
          selected_version: doneVersion ?? state.sessionReport.selectedVersion,
        });
        if (doneVersion != null && isLinkedRerun) {
          const note = generationInstruction || EMPTY_RERUN_INSTRUCTION;
          state.sessionReport.versionInstructions[doneVersion] = note;
          state.sessionReport.lastVersionInstruction = note;
        }
        if (state.viewMode === 'session' || !panels[3].classList.contains('panel--hidden')) {
          state.viewMode = 'session';
          state.historyId = null;
          showReport(ev.report_md, { notify: !isLinkedRerun });
        } else {
          updateReportContextSwitch();
        }
        if (isLinkedRerun) {
          const versionLabel = doneVersion ? `V${doneVersion}` : '新版本';
          showToast(`${versionLabel} 已生成，并已加入原历史报告`, 'success', 7000);
          if (linkedHistoryId && typeof refreshHistoryEntryAfterGeneration === 'function') {
            refreshHistoryEntryAfterGeneration(linkedHistoryId).catch(error => {
              console.warn('[report] Refresh linked history failed:', error);
            });
          }
        } else if (state.viewMode !== 'session') {
          showToast('当前报告已生成完成，可点击「当前分析」查看', 'success', 7000);
        }
      }
    };
    if (options.resumeAudit || options.regenerate) {
      await consumeSSEPost(`/api/report/${generationSessionId}/${options.resumeAudit ? 'audit/resume' : 'versions'}`, {
        base_version: generationBaseVersion || options.baseVersion, instruction: generationInstruction,
        resume: options.resume === true, ...(historyContext ? {history_id: historyContext} : {}),
      }, onReportEvent);
    } else {
      await consumeSSE(`/api/report/${generationSessionId}${options.resume ? '?resume=true' : ''}`, onReportEvent);
    }
    if (!progress.completed && !generationCancelled) throw new Error('连接结束，尚未收到报告保存确认，请重试');
  } catch (e) {
    if (!isCurrentGeneration()) return;
    if (progress.stopRequested && !progress.streamOpened) {
      stop();
      return false;
    }
    state.sessionReport.running = false;
    if (auditResume && returnToReport) {
      showToast(`核验未能确认保存成功，报告正文已保留。请刷新查看已保存进度。${e.message || ''}`, 'error', 7000);
      return false;
    }
    if (returnToReport && /报告版本已达上限/.test(e.message)) {
      Object.assign(state, returnToReport);
      renderReportWorkspace(activeReportCtx().reportMd, {preserveQa:true});
      showToast(`${e.message}，当前报告已保留。`, 'info', 7000);
      return false;
    }
    showReportFailureUi(e.message);
    if (!showingGeneration()) {
      const label = isLinkedRerun ? '新版本生成中断' : '报告生成中断';
      showToast(`${label}，可返回当前分析查看`, 'error', 7000);
    }
  } finally {
    window.clearInterval(statusTimer);
    if (progress.previewFrame !== null) window.cancelAnimationFrame(progress.previewFrame);
    if (auditResume && !progress.completed && returnToReport) restorePostwriteAuditReport(returnToReport);
    if (isCurrentGeneration()) {
      state.sessionReport.running = false;
      if (isLinkedRerun && progress.completed) state.sessionReport.pendingVersionRequest = null;
      state.sessionReport.generatingVersion = null;
      updateReportVersionUi();
      applyQAAvailability();
    }
  }
  return progress.completed;
}

async function recoverReportGeneration(action) {
  if (window.ReportJobs?.watching()) {
    return window.ReportJobs.actOnWatched(action);
  }
  const progress = state.sessionReport.generationProgress;
  if (state.sessionReport.running || !state.sessionReport.error || !progress || progress.actionBusy) return;
  if (action === 'retry') return runStats({...progress.options, resume: true}, progress);
  const sessionId = state.sessionId;
  if (!sessionId) return;
  progress.actionBusy = true;
  renderReportGeneration(progress);
  try {
    const path = action === 'restart' ? 'restart' : 'abandon';
    const response = await fetch(`/api/report/${encodeURIComponent(sessionId)}/${path}`, {method: 'POST'});
    const context = response.status === 204 ? null : await response.json();
    if (!response.ok) throw new Error(context?.detail || '操作失败，请稍后重试');
    if (state.sessionId !== sessionId || state.viewStep !== 4) return;
    if (context) restoreSurveyDataConfirmation(context);
    else resetSurveyAnalysis();
  } catch (error) {
    showToast(error.message, 'error');
  } finally {
    progress.actionBusy = false;
    if (state.sessionReport.generationProgress === progress && state.viewStep === 4) renderReportGeneration(progress);
  }
}

for (const [id, action] of [
  ['btn-report-retry', 'retry'], ['btn-report-restart', 'restart'], ['btn-report-abandon', 'remove'],
]) {
  $(id)?.addEventListener('click', () => recoverReportGeneration(action));
}

function applyCoreHighlight() {
  const content = $('report-content');
  if (!content) return;
  // Replacing textContent would flatten the manual version's inline markup.
  const keepFormatting = node => content.dataset?.manual === 'true' && node.children.length;

  const detailDividerText = '以下为详细信息，各位可以按需查看';
  const isDetailDivider = el => {
    if (!el || el.tagName !== 'P') return false;
    const text = el.textContent.trim();
    return text === detailDividerText
      || /^-{3,}\s*以下为详细信息，各位可以按需查看\s*-{3,}$/.test(text);
  };

  const detailDivider = Array.from(content.querySelectorAll('p')).find(isDetailDivider) || null;
  if (detailDivider) {
    if (!keepFormatting(detailDivider)) detailDivider.textContent = detailDividerText;
    detailDivider.classList.add('report-detail-divider');
  }

  const wrapElements = (items, extraClass = '') => {
    const cleanItems = items.filter(Boolean);
    if (!cleanItems.length) return;
    if (cleanItems[0].closest('.core-highlight-box')) return;
    const wrapper = document.createElement('div');
    wrapper.className = `core-highlight-box ${extraClass}`.trim();
    cleanItems[0].parentNode.insertBefore(wrapper, cleanItems[0]);
    cleanItems.forEach(item => wrapper.appendChild(item));
  };

  // 兼容历史报告把样本口径写进标题的情况；只调整 DOM，不改写报告原文。
  const sampleCountPattern = /^(?:(?:基于|本次调研(?:共收集)?)\s*)?(?:\d+\s*(?:份|名|位|条|个)\s*(?:有效)?(?:样本|回复|回答|玩家|受访者)|(?:有效|总)?样本(?:数|量|总数)?\s*[:：=为]?\s*\d+|[nN]\s*=\s*\d+)/;
  let coreH2 = null;
  for (const h of content.querySelectorAll('h2')) {
    const title = h.textContent.trim();
    if (title === '核心结论' || (
      /^[一二三四五六七八九十\d]+[、.．)）]\s*核心结论$/.test(title) && activeReportCtx()?.reportMode === 'quick'
    )) { coreH2 = h; break; }
    const match = title.match(/^核心结论\s*(?:（(.+)）|\((.+)\))$/);
    const sampleNote = (match?.[1] || match?.[2] || '').trim();
    // 必须以明确的样本数量开头，避免移动业务限定标题中的普通文字。
    if (!sampleCountPattern.test(sampleNote) || keepFormatting(h)) continue;
    h.textContent = '核心结论';
    const next = h.nextElementSibling;
    if (!['P', 'BLOCKQUOTE'].includes(next?.tagName) || next.textContent.trim() !== sampleNote) {
      const note = document.createElement('p');
      note.textContent = sampleNote;
      h.parentNode.insertBefore(note, next);
    }
    coreH2 = h;
    break;
  }
  if (coreH2) {
    const first = coreH2.nextElementSibling;
    const quotedParagraph = first?.tagName === 'BLOCKQUOTE' && first.children.length === 1
      && first.children[0].tagName === 'P';
    let note = null;
    if ((first?.tagName === 'P' || quotedParagraph) && sampleCountPattern.test(first.textContent.trim())) {
      note = quotedParagraph ? first.children[0] : first;
      // 旧引用格式只拆除单段样本附注的外框，保留段落中的链接等原有节点。
      if (quotedParagraph) {
        first.parentNode.insertBefore(note, first);
        first.remove();
      }
      note.classList.add('core-sample-note');
      const background = Array.from(coreH2.parentElement.children)
        .find(element => element.tagName === 'H2' && element.textContent.trim() === '调研背景');
      if (background) {
        let end = background;
        while (end.nextElementSibling && !['H1', 'H2'].includes(end.nextElementSibling.tagName)
          && !isDetailDivider(end.nextElementSibling)) {
          end = end.nextElementSibling;
        }
        end.after(note);
        note.classList.add('core-sample-note--under-bg');
      }
    }
    const toWrap = [];
    let el = coreH2.nextElementSibling;
    if (el && el === note) el = el.nextElementSibling;
    while (el && el.tagName !== 'H1' && el.tagName !== 'H2') {
      if (isDetailDivider(el)) break;
      if (el.tagName === 'H3' && !keepFormatting(el)) {
        el.textContent = el.textContent.replace(/\s*[:：]\s*关键发现\s*$/, '').trim();
      }
      toWrap.push(el);
      el = el.nextElementSibling;
    }
    wrapElements(toWrap, 'core-summary-box');
  }

  const isSummaryTitle = text => /^(本章总结|本节总结|章节总结|本部分总结)\s*[:：]?$/.test(text.trim());
  const summaryHeadings = Array.from(content.querySelectorAll('h3, h4')).filter(h => isSummaryTitle(h.textContent));
  summaryHeadings.forEach(heading => {
    const items = [heading];
    const summaryBody = heading.nextElementSibling;
    if (summaryBody?.tagName === 'P') items.push(summaryBody);
    wrapElements(items, 'chapter-summary-box');
  });

  const inlineSummaries = Array.from(content.querySelectorAll('p')).filter(p => {
    if (p.closest('.core-highlight-box')) return false;
    return /^(本章总结|本节总结|章节总结|本部分总结)\s*[:：]/.test(p.textContent.trim());
  });
  inlineSummaries.forEach(p => {
    const items = [p];
    const summaryList = p.nextElementSibling;
    if (summaryList && ['OL', 'UL'].includes(summaryList.tagName)) items.push(summaryList);
    wrapElements(items, 'chapter-summary-box');
  });
}

// POSTWRITE_PLAYER_CASES_START
function playerCaseText(element) {
  if (!element.childNodes?.length) return element.textContent || '';
  return Array.from(element.childNodes, node => node.nodeType === 3 ? node.textContent
    : node.tagName === 'BR' ? '\n' : playerCaseText(node)).join('');
}

function playerCaseLabelKind(text) {
  text = text.trim();
  if (/^典型玩家案例\s*[:：]?$/.test(text)) return 'label';
  return /^典型玩家案例\s*(?:[:：｜|]\s*\S|\n\s*[RP]\d+)/.test(text) ? 'inline' : '';
}

const playerCasePerson = /^[RP][0-9]+(?:\s*[:：｜|]|\s*(?:号)?玩家|\s+)/i;
const playerCaseFollowUp = /^(?:该玩家|这位玩家|这名玩家)\s*(?:(?:也|还|又|进一步|特别|另外|再次)\s*)*(?:说|解释|说明|补充|提到|表示|指出|强调|回忆|描述|反馈|分享)/;
const playerCaseExampleLead = /(?:例如|比如|如下|举例)\s*[:：]\s*$/;
const playerCaseAnalysis = /^(?:(?:(?:从|由)\s*)?(?:这个|该|本|这一)(?:玩家)?案例|总体(?:而言|来看)|综上|本节小结|(?:小结|分析|结论|建议)\s*[:：])/;

function playerCaseBody(element) {
  if (element.tagName === 'P') return playerCasePerson.test(playerCaseText(element).trim());
  if (['UL', 'OL'].includes(element.tagName)) {
    const items = Array.from(element.children).filter(item => item.tagName === 'LI');
    return items.length > 0 && items.every(item => playerCasePerson.test(playerCaseText(item).trim()));
  }
  return false;
}

function playerCaseExampleList(element) {
  if (!['UL', 'OL'].includes(element.tagName)) return false;
  const items = Array.from(element.querySelectorAll('li'));
  return items.length > 0 && items.every(item => {
    const text = playerCaseText(item).trim();
    return text && !playerCasePerson.test(text) && !playerCaseLabelKind(text)
      && !text.split('\n').some(line => playerCaseAnalysis.test(line.trim()));
  });
}

function playerCaseGroups(elements) {
  const groups = [];
  for (let i = 0; i < elements.length; i++) {
    const first = elements[i];
    if (!/^(P|H[1-6])$/.test(first.tagName)) continue;
    const firstText = playerCaseText(first).trim();
    const kind = playerCaseLabelKind(firstText);
    if (!kind) continue;
    const items = [first];
    let hasPlayer = kind === 'inline' && playerCasePerson.test(firstText.replace(/^典型玩家案例\s*[:：｜|]?\s*/, ''));
    let expectsExamples = hasPlayer && playerCaseExampleLead.test(firstText);
    while (i + 1 < elements.length) {
      const next = elements[i + 1];
      const paragraph = next.tagName === 'P' ? playerCaseText(next).trim() : '';
      if (playerCaseBody(next) || (hasPlayer && playerCaseFollowUp.test(paragraph))) {
        hasPlayer = true;
        expectsExamples = playerCaseExampleLead.test(paragraph);
      } else if (expectsExamples && playerCaseExampleList(next)) {
        expectsExamples = false;
      } else {
        break;
      }
      items.push(elements[++i]);
    }
    if (kind === 'inline' || items.length > 1) groups.push(items);
  }
  return groups;
}

function stylePlayerCaseLabel(element) {
  // Keep real headings and visible text intact for PostwriteReview.locate().
  const doc = element.ownerDocument;
  const prefix = element.textContent.match(/^\s*典型玩家案例(?:\s*[:：｜|])?/);
  if (!prefix) return;
  const walker = doc.createTreeWalker(element, 4);
  let node, remaining = prefix[0].length, start = null;
  while ((node = walker.nextNode())) {
    if (!start) start = node;
    if (remaining <= node.textContent.length) {
      const range = doc.createRange();
      range.setStart(start, 0); range.setEnd(node, remaining);
      const label = doc.createElement('span'); label.className = 'report-player-case__label';
      label.appendChild(range.extractContents()); range.insertNode(label);
      if (/[｜|]$/.test(prefix[0])) {
        const labelWalker = doc.createTreeWalker(label, 4);
        let textNode, lastText = null;
        while ((textNode = labelWalker.nextNode())) {
          if (textNode.textContent.length) lastText = textNode;
        }
        if (lastText) {
          const separatorRange = doc.createRange();
          separatorRange.setStart(lastText, lastText.textContent.length - 1);
          separatorRange.setEnd(lastText, lastText.textContent.length);
          const separator = doc.createElement('span');
          separator.className = 'report-player-case__separator';
          separator.setAttribute('aria-hidden', 'true');
          separator.appendChild(separatorRange.extractContents());
          separatorRange.insertNode(separator);
        }
      }
      return;
    }
    remaining -= node.textContent.length;
  }
}

function wrapPlayerCaseQuoteRemainder(quote) {
  // Keep the original quote and its nodes so disabling presentation can restore it.
  // Ordinary runs in a mixed quote retain the existing blockquote styles.
  let run = [];
  const flush = () => {
    if (run.some(node => node.nodeType === 1 || (node.textContent || '').trim())) {
      const remainder = quote.ownerDocument.createElement('blockquote');
      remainder.className = 'report-player-case-quote__remainder';
      quote.insertBefore(remainder, run[0]);
      run.forEach(node => remainder.appendChild(node));
    }
    run = [];
  };
  for (const node of Array.from(quote.childNodes)) {
    if (node.nodeType === 1 && node.classList.contains('report-player-case')) flush();
    else run.push(node);
  }
  flush();
  quote.classList.add('report-player-case-quote');
}

function createPlayerCaseBox(doc) {
  const box = doc.createElement('section');
  box.className = 'report-player-case';
  box.setAttribute('aria-label', '典型玩家案例');
  return box;
}

function wrapMarkedPlayerCaseListItems(content) {
  for (const item of content.querySelectorAll('ul > li, ol > li')) {
    if (item.closest('.report-player-case, .report-player-case-list-item, pre, code, table')) continue;
    const first = Array.from(item.childNodes).find(node => node.nodeType === 1 || (node.nodeType === 3 && node.textContent.trim()));
    if (!first) continue;
    const paragraph = first.tagName === 'P' ? first : null;
    let labelText = paragraph ? playerCaseText(paragraph) : '';
    // Tight lists have inline nodes directly inside the list item. Stop
    // before child lists so a case in a nested item cannot label its parent.
    if (!paragraph) {
      for (let node = first; node && !/^(P|UL|OL|H[1-6]|BLOCKQUOTE|TABLE|PRE|DIV|SECTION|HR)$/.test(node.tagName); node = node.nextSibling) {
        if (node.nodeType === 1 || node.nodeType === 3) labelText += node.tagName === 'BR' ? '\n' : playerCaseText(node);
      }
    }
    if (playerCaseLabelKind(labelText) !== 'inline') continue;
    const box = createPlayerCaseBox(content.ownerDocument);
    box.append(...item.childNodes);
    item.appendChild(box);
    item.classList.add('report-player-case-list-item');
    stylePlayerCaseLabel(paragraph || box);
  }
}

function applyPostwritePlayerCases(content, ctx) {
  if (!content) return;
  const audit = ctx?.reportAudit;
  const enabled = !!audit && typeof audit === 'object' && !Array.isArray(audit) && Object.keys(audit).length > 0;
  const previouslyEnabled = content.classList.contains('report-postwrite-cases');
  content.classList.toggle('report-postwrite-cases', enabled);
  content.querySelectorAll('h3').forEach(heading => {
    heading.classList.toggle('report-postwrite-subheading', enabled
      && !heading.closest('.report-player-case')
      && !playerCaseLabelKind(playerCaseText(heading)));
  });
  if (!enabled) {
    if (!previouslyEnabled && !content.querySelector('.report-player-case')) return;
    content.querySelectorAll('.report-player-case__separator').forEach(separator => separator.replaceWith(...separator.childNodes));
    content.querySelectorAll('.report-player-case__label').forEach(label => label.replaceWith(...label.childNodes));
    content.querySelectorAll('.report-player-case').forEach(box => box.replaceWith(...box.childNodes));
    content.querySelectorAll('.report-player-case-list-item').forEach(item => {
      item.classList.remove('report-player-case-list-item');
      if (!item.getAttribute('class')) item.removeAttribute('class');
    });
    content.querySelectorAll('.report-player-case-quote__remainder').forEach(quote => quote.replaceWith(...quote.childNodes));
    content.querySelectorAll('.report-player-case-quote').forEach(quote => {
      quote.classList.remove('report-player-case-quote');
      if (!quote.getAttribute('class')) quote.removeAttribute('class');
    });
    content.normalize();
    return;
  }
  const parents = [content, ...content.querySelectorAll('.core-summary-box, .core-highlight-box, .chapter-summary-box')];
  // Standalone groups are processed separately from individual list items.
  const quotes = Array.from(content.querySelectorAll('blockquote')).filter(quote =>
    !quote.closest('.report-player-case, .report-player-case-quote__remainder, pre, code, table, ul, ol'));
  parents.push(...quotes.reverse());
  for (const parent of parents) {
    const groups = playerCaseGroups(Array.from(parent.children));
    for (const items of groups) {
      const box = createPlayerCaseBox(content.ownerDocument);
      parent.insertBefore(box, items[0]);
      const after = items.at(-1).nextSibling;
      let node = items[0];
      // Move intervening whitespace too, preserving the complete text sequence.
      while (node !== after) {
        const next = node.nextSibling;
        box.appendChild(node);
        node = next;
      }
      stylePlayerCaseLabel(items[0]);
    }
    if (groups.length && parent.tagName === 'BLOCKQUOTE') wrapPlayerCaseQuoteRemainder(parent);
  }
  wrapMarkedPlayerCaseListItems(content);
}
// POSTWRITE_PLAYER_CASES_END

function prepareReportMarkdownForPreview(md) {
  const text = String(md || '');
  if (!text.includes('~')) return text;

  // Treat lone tildes as prose while preserving explicit deletion and code spans.
  const codeSpan = String.raw`(?<!\x60)(\x60+)(?!\x60)(?:(?!\r?\n[ \t]*\r?\n)[\s\S])*?(?<!\x60)\1(?!\x60)`;
  const inline = new RegExp(codeSpan + String.raw`|(?<![\\~])~(?!~)`, 'g');
  const escapeProse = value => value.replace(inline, (match, ticks) => ticks ? match : '\\~');

  const lines = text.split('\n');
  const indentedCode = new Set();
  if (lines.some(line => /^(?: {4}|\t).*~/.test(line))) {
    // Ask the Markdown parser whether indentation is code or list prose.
    let start = 0;
    for (const token of marked.lexer(text)) {
      const rawLines = token.raw.split('\n');
      if (token.type === 'code' && token.codeBlockStyle === 'indented') {
        rawLines.forEach((line, offset) => { if (line) indentedCode.add(start + offset); });
      }
      start += rawLines.length - 1;
    }
  }
  const output = [];
  let prose = [];
  let fence = '';
  const flushProse = () => {
    if (prose.length) output.push(escapeProse(prose.join('\n')));
    prose = [];
  };
  for (const [index, line] of lines.entries()) {
    if (!fence && indentedCode.has(index)) {
      flushProse();
      output.push(line);
      continue;
    }
    const marker = /^[ \t]*(?:>[ \t]*)*(?:(?:[-+*]|\d{1,9}[.)])[ \t]+)?(\x60{3,}|~{3,})([^\r\n]*)/.exec(line);
    if (!fence && marker && !(marker[1][0] === '\x60' && marker[2].includes('\x60'))) {
      flushProse();
      fence = marker[1];
      output.push(line);
    } else if (fence) {
      output.push(line);
      if (marker && marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2].trim()) fence = '';
    } else {
      prose.push(line);
    }
  }
  flushProse();
  return output.join('\n');
}

function removeLegacyStatsChartPayloads() {
  const content = $('report-content');
  if (!content) return;
  content.querySelectorAll('pre code.language-stats-chart').forEach(code => {
    code.closest('pre')?.remove();
  });
}

function enhanceReportTables() {
  const content = $('report-content');
  if (!content) return;

  const percentValue = text => {
    const match = String(text || '').match(/(-?\d+(?:\.\d+)?)\s*%/);
    if (!match) return null;
    return Math.min(100, Math.max(0, Number(match[1])));
  };
  const leadingNumber = text => {
    const match = String(text || '').trim().match(/^(\d+(?:\.\d+)?)/);
    return match ? Number(match[1]) : null;
  };
  const markLowSample = (cell, showBadge = false) => {
    if (!cell) return;
    cell.classList.add('report-cell--low-sample');
    cell.title = '样本不足，仅供参考';
    if (showBadge && !cell.querySelector('.report-low-sample-note')) {
      const note = document.createElement('span');
      note.className = 'report-low-sample-note';
      note.textContent = '样本不足，仅供参考';
      cell.appendChild(note);
    }
  };

  content.querySelectorAll('table').forEach(table => {
    const headers = Array.from(table.querySelectorAll('thead th'));
    if (!headers.length) return;
    const headerLabels = headers.map(th => th.textContent.trim());
    const actionHeaders = ['建议内容', '优先级', '产品动作', '验证方式', '依据', '不确定性/前提'];
    const isActionTable = headerLabels.length === actionHeaders.length
      && actionHeaders.every((label, index) => headerLabels[index] === label);
    if (isActionTable) {
      table.classList.add('report-action-table');
      if (!table.parentElement?.classList.contains('report-table-scroll')) {
        const wrapper = document.createElement('div');
        wrapper.className = 'report-table-scroll report-action-table-scroll';
        table.parentNode.insertBefore(wrapper, table);
        wrapper.appendChild(table);
      }
    }
    const percentIndexes = headers
      .map((th, index) => /占比|比例|百分比/.test(th.textContent) ? index : -1)
      .filter(index => index >= 0);
    const sampleIndex = headers.findIndex(th =>
      /样本量|有效样本|回答人数|该画像总计/.test(th.textContent)
    );
    const metricIndexes = headers
      .map((th, index) => /频数|人数|占比|比例|百分比|样本量|有效样本|回答人数|该画像总计|均值|中位数|标准差/.test(th.textContent)
        ? index : -1)
      .filter(index => index >= 0);
    const isStatsTable = metricIndexes.length > 0
      && /选项|取值|子项|画像/.test(headerLabels[0] || '');
    if (isStatsTable) {
      table.classList.add('report-stats-table');
      table.classList.toggle('report-stats-table--compact', headers.length <= 3);
      table.style.setProperty('--report-stats-min-width', `${Math.max(680, headers.length * 112)}px`);
      metricIndexes.forEach(index => headers[index]?.classList.add('report-stats-table__metric'));
      if (!table.parentElement?.classList.contains('report-table-scroll')) {
        const wrapper = document.createElement('div');
        wrapper.className = 'report-table-scroll report-stats-table-scroll';
        table.parentNode.insertBefore(wrapper, table);
        wrapper.appendChild(table);
      }
      if (headers.length > 3 && (activeReportCtx()?.reportMode === 'quick')) {
        table.parentElement.tabIndex = 0;
        table.parentElement.setAttribute('role', 'region');
        table.parentElement.setAttribute('aria-label', '统计表，可横向滚动查看其他列');
      }
    }

    table.querySelectorAll('tbody tr').forEach(row => {
      const cells = Array.from(row.cells);
      if (isStatsTable) {
        metricIndexes.forEach(index => cells[index]?.classList.add('report-stats-table__metric'));
      }
      percentIndexes.forEach(index => {
        const cell = cells[index];
        const percent = percentValue(cell?.textContent);
        if (cell && percent !== null) {
          cell.classList.add('report-data-bar');
          cell.style.setProperty('--report-data-percent', `${percent}%`);
        }
      });

      cells.forEach(cell => {
        if (/\d+\s*\*/.test(cell.textContent || '')) markLowSample(cell, true);
      });

      if (sampleIndex >= 0) {
        const sampleCell = cells[sampleIndex];
        const sampleN = leadingNumber(sampleCell?.textContent);
        if (sampleN !== null && sampleN < 5) {
          cells.forEach(cell => markLowSample(cell));
          markLowSample(sampleCell, true);
        }
      }
    });
  });
}

function enhanceReportPartJumps(content) {
  const targets = new Map();
  content.querySelectorAll('h2').forEach(heading => {
    const part = heading.textContent.trim().match(/^Part\s+(\d+)\b/);
    if (!part) return;
    const anchor = `part-${part[1]}`;
    heading.dataset.partAnchor = anchor;
    if (targets.has(anchor)) {
      targets.set(anchor, null);
      return;
    }
    targets.set(anchor, heading);
  });
  for (const [anchor, heading] of targets) {
    if (heading && !heading.id && !document.getElementById(anchor)) heading.id = anchor;
  }

  content.querySelectorAll('a[href^="#part-"]').forEach(link => {
    const href = link.getAttribute('href');
    if (!/^#part-\d+$/.test(href)) return;
    const heading = targets.get(href.slice(1));
    if (!heading) {
      link.replaceWith(...link.childNodes);
      return;
    }
    link.classList.add('report-part-jump');
    if (!link.textContent.trimEnd().endsWith('→')) link.classList.add('report-part-jump--arrow');
    link.addEventListener('click', event => {
      event.preventDefault();
      revealReportTarget(heading);
      if (!heading.hasAttribute('tabindex')) heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
      const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      heading.scrollIntoView({ behavior: reducedMotion ? 'instant' : 'smooth', block: 'center' });
      heading.classList.remove('report-part-target--highlight');
      void heading.offsetWidth;
      heading.classList.add('report-part-target--highlight');
      heading.addEventListener('animationend', () => {
        heading.classList.remove('report-part-target--highlight');
      }, { once: true });
    });
  });
}

let _reportTocScrollHandler = null;

function buildTOC() {
  const toc = $('report-toc');
  const tocList = $('report-toc-list');
  if (!toc || !tocList) return;
  const content = state.reportEdit ? $('report-edit-surface') : $('report-content');
  if (!content) return;
  // 选取 h1/h2/h3，跳过第一个 h1（报告大标题）
  const headings = Array.from(content.querySelectorAll('h1, h2, h3'));
  const filtered = headings.filter((h, idx) => {
    if (h.tagName === 'H1' && idx === 0) return false;
    if (h.closest('.core-summary-box') && h.tagName !== 'H2') return false;
    return true;
  });
  const reportBody = document.querySelector('#panel-5 .report-document .report-body');
  if (_reportTocScrollHandler && reportBody) {
    reportBody.removeEventListener('scroll', _reportTocScrollHandler);
    _reportTocScrollHandler = null;
  }
  tocList.innerHTML = '';
  toc.parentElement.classList.toggle('report-document--toc-empty', !filtered.length);
  if (!filtered.length) return;
  const links = [];
  filtered.forEach((h, idx) => {
    if (!h.id && !state.reportEdit) h.id = `toc-h-${idx}`;
    const li = document.createElement('li');
    const a = document.createElement('a');
    a.href = `#${h.id || 'report-edit-surface'}`;
    const headingTitle = h.textContent;
    a.textContent = headingTitle;
    a.title = headingTitle;
    a.setAttribute('aria-label', headingTitle);
    a.classList.add(`report-toc__link--${h.tagName.toLowerCase()}`);
    a.addEventListener('click', e => {
      e.preventDefault();
      revealReportTarget(h);
      if (reportBody) {
        const inset = state.reportEdit ? $('report-edit-toolbar').offsetHeight : 0;
        const top = h.getBoundingClientRect().top - reportBody.getBoundingClientRect().top + reportBody.scrollTop - 24 - inset;
        reportBody.scrollTo({ top, behavior: 'smooth' });
      } else {
        h.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    });
    links.push(a);
    li.appendChild(a);
    tocList.appendChild(li);
  });

  if (reportBody) {
    const updateActiveToc = () => {
      const marker = reportBody.scrollTop + 72;
      let activeIndex = 0;
      filtered.forEach((heading, index) => {
        const top = heading.getBoundingClientRect().top
          - reportBody.getBoundingClientRect().top
          + reportBody.scrollTop;
        if (top <= marker) activeIndex = index;
      });
      links.forEach((link, index) => link.classList.toggle('toc-active', index === activeIndex));
    };
    let activeFrame = null;
    _reportTocScrollHandler = () => {
      if (activeFrame) cancelAnimationFrame(activeFrame);
      activeFrame = requestAnimationFrame(updateActiveToc);
    };
    reportBody.addEventListener('scroll', _reportTocScrollHandler, { passive: true });
    updateActiveToc();
  }
}

let _tocDebounce = null;
function buildTOCDebounced() {
  clearTimeout(_tocDebounce);
  _tocDebounce = setTimeout(buildTOC, 800);
}

function reportTitleFromMarkdown(md) {
  const titleMatch = (md || '').match(/^#\s+(.+?)$/m);
  return titleMatch ? titleMatch[1].trim() : '分析报告';
}

function replaceReportTitleInMarkdown(md, title) {
  const cleanTitle = String(title || '').trim() || '分析报告';
  if (/^#\s+.+?$/m.test(md || '')) {
    return (md || '').replace(/^#\s+.+?$/m, `# ${cleanTitle}`);
  }
  return `# ${cleanTitle}\n\n${String(md || '').trimStart()}`;
}

function activeReportCtx() {
  return state.viewMode === 'history' ? state.historyReport : state.sessionReport;
}

function activeReportId() {
  if (state.viewMode === 'history') {
    return state.historyId || state.historyReport.id || '';
  }
  return state.sessionId || state.sessionReport.id || '';
}

function saveActiveReportUi() {
  const ctx = activeReportCtx();
  const qa = $('qa-messages');
  const inline = $('feishu-link-inline');
  if (qa) ctx.qaHtml = ctx.qaMessages?.length ? '' : qa.innerHTML;
  if (inline) ctx.feishuLinkHtml = inline.innerHTML;
}

function normalizeQAMessages(messages) {
  if (!Array.isArray(messages)) return [];
  return messages
    .filter(m => m && ['user', 'ai', 'assistant'].includes(m.role)
      && (String(m.content || '').trim() || (m.role !== 'user' && m.qa_clarify?.title)))
    .map(m => ({
      role: m.role === 'assistant' ? 'ai' : m.role,
      content: String(m.content || ''),
      ts: m.ts || '',
      ...(m.role === 'user' && Array.isArray(m.attachments)
        ? { attachments: qaAttachmentLabels(m.attachments) } : {}),
      ...(m.role !== 'user' && Array.isArray(m.qa_meta?.badges)
        ? { qa_meta: { badges: m.qa_meta.badges.filter(badge => typeof badge === 'string') } } : {}),
      ...(m.role !== 'user' && m.qa_clarify?.clarify_id && Array.isArray(m.qa_clarify.questions)
        ? { qa_clarify: m.qa_clarify } : {}),
      ...(m.role !== 'user' && Array.isArray(m.charts?.items) ? { charts: m.charts } : {}),
    }));
}

function clearQAMessages(container) {
  container.querySelectorAll('.qa-message__bubble').forEach(bubble => window.ReportCharts?.dispose?.(bubble));
  container.replaceChildren();
}

function renderQAMessages(messages) {
  const container = $('qa-messages');
  if (!container) return;
  clearQAMessages(container);
  normalizeQAMessages(messages).forEach((m, index) => appendQABubble(m.role, m.content, false, m.charts, index, m));
  updateQaBadge();
}

function updateQaBadge() {
  const badge = $('qa-badge');
  if (!badge) return;
  const count = ($('qa-messages')?.querySelectorAll('.qa-message--user') || []).length;
  badge.textContent = count;
  badge.style.display = count > 0 ? '' : 'none';
}

function switchReportTab(name) {
  document.querySelectorAll('[data-report-tab]').forEach(btn => {
    btn.classList.toggle('report-tab__btn--active', btn.dataset.reportTab === name);
  });
  const reportPane = $('report-pane-report');
  const qaPane = $('report-pane-qa');
  if (reportPane) reportPane.classList.toggle('report-tab-pane--active', name === 'report');
  if (qaPane) qaPane.classList.toggle('report-tab-pane--active', name === 'qa');
  if (name === 'qa') {
    updateQaBadge();
    setTimeout(() => $('qa-input')?.focus(), 50);
  }
}

function isCrosstabReport(ctx) {
  return ctx.mode === 'crosstab' || ctx.mode === 'quantitative'
    || (ctx === state.sessionReport && state.mode === 'crosstab');
}

function renderReportBreadcrumb() {
  const el = $('report-breadcrumb');
  if (!el) return;
  const ctx = state.sessionReport;
  const isCrosstab = isCrosstabReport(ctx);
  const reportMode = isCrosstab ? 'statistics' : (ctx.reportMode || state.reportMode);
  const quick = reportMode === 'quick';
  const steps = quick
    ? [{ n: 1, label: '上传数据' }, { n: 2, label: '数据确认' }, { n: 4, label: '生成总结' }, { n: 5, label: '报告 & 追问' }]
    : isCrosstab
    ? [{ n: 1, label: '上传数据' }, { n: 3, label: '方案确认' }, { n: 4, label: '生成报告' }, { n: 5, label: '报告 & 追问' }]
    : [{ n: 1, label: '上传数据' }, { n: 2, label: '数据确认' }, { n: 3, label: '方案确认' }, { n: 4, label: '生成报告' }, { n: 5, label: '报告 & 追问' }];
  let html = '';
  steps.forEach(({ n, label }, i) => {
    const isActive = n === 5;
    const isDone = n < 5;
    let cls = 'report-toolbar__step';
    if (isDone) cls += ' report-toolbar__step--done report-toolbar__step--clickable';
    if (isActive) cls += ' report-toolbar__step--active';
    const displayNum = quick || isCrosstab ? (i + 1) : n;
    const separator = i < steps.length - 1 ? '<span class="report-toolbar__step-sep"> / </span>' : '';
    html += `<span class="report-toolbar__step-item"><span class="${cls}" data-step="${n}">${displayNum}. ${label}</span>${separator}</span>`;
  });
  const duration = formatReportDuration(state.sessionReport.reportDurationSeconds);
  if (duration && state.viewMode === 'session') {
    html += `<span class="report-toolbar__step-item"><span class="report-toolbar__step-sep"> · </span><span class="report-toolbar__step">总耗时 ${esc(duration)}</span></span>`;
  }
  el.innerHTML = `<span class="report-toolbar__history-badge">当前分析 · ${reportModeLabel(reportMode)}</span>`
    + `<span class="report-toolbar__step-list">${html}</span>`;
  el.querySelectorAll('.report-toolbar__step--clickable').forEach(span => {
    span.addEventListener('click', () => {
      const n = +span.dataset.step;
      if (n <= state.currentStep) setViewStep(n);
    });
  });
}

document.querySelectorAll('[data-report-tab]').forEach(btn => {
  btn.addEventListener('click', () => switchReportTab(btn.dataset.reportTab));
});

function updateReportContextSwitch() {
  const bar = $('report-context-switch');
  const sessionBtn = $('btn-report-session');
  const historyBtn = $('btn-report-history');
  if (!bar || !sessionBtn || !historyBtn) return;
  const hasSession = !!(state.sessionId || state.sessionReport.reportMd || state.sessionReport.running);
  const isHistory = state.viewMode === 'history' && !!state.historyReport.reportMd;
  const historyMeta = $('report-history-meta');
  const historyBadge = $('report-history-badge');
  const historyInfo = $('report-history-info');
  const breadcrumb = $('report-breadcrumb');
  const backBtn = $('btn-report-back-session');

  bar.style.display = '';
  sessionBtn.classList.toggle('report-context-switch__btn--active', state.viewMode === 'session');
  sessionBtn.disabled = !hasSession;
  historyBtn.style.display = '';
  historyBtn.classList.toggle('report-context-switch__btn--active', isHistory);
  historyBtn.textContent = '历史报告';
  historyBtn.title = '打开历史记录';

  if (breadcrumb) breadcrumb.hidden = isHistory;
  if (historyMeta) historyMeta.hidden = !isHistory;
  if (backBtn) backBtn.hidden = !hasSession;
  if (isHistory && historyBadge) {
    const ctx = state.historyReport;
    const reportMode = isCrosstabReport(ctx) ? 'statistics' : ctx.reportMode;
    historyBadge.textContent = `历史报告 · ${reportModeLabel(reportMode)}`;
  }
  if (!isHistory) renderReportBreadcrumb();
  if (historyInfo && isHistory) {
    const ctx = state.historyReport;
    const modeLabel = ctx.mode === 'comment' ? '评论分析' : ctx.mode === 'annotate' ? '数据标注' : '问卷分析';
    const createdText = formatBeijingTime(ctx.createdAt, { seconds: false });
    const duration = formatReportDuration(ctx.reportDurationSeconds);
    const durationText = duration ? `总耗时 ${duration}` : '';
    historyInfo.textContent = [ctx.reportNo, createdText, modeLabel, durationText].filter(Boolean).join(' · ');
  }
  updateReportVersionUi();
  renderReportLlmUsage({ running: state.viewMode === 'session' && state.sessionReport.running });
}

function applyQAAvailability() {
  const input = $('qa-input');
  const btn = $('btn-qa-send');
  if (!input || !btn) return;
  const history = state.viewMode === 'history';
  let reason = '';
  if (state.reportEdit) reason = '保存或放弃本次编辑后可继续追问';
  else if (window.PlatformPermissions?.canUse('survey') === false || (history && state.historyReport.canEdit === false))
    reason = '当前报告仅可查看，不能追加追问';
  else if (state.historyLoading) reason = '正在加载历史报告，请稍候';
  else if (state.reportVersionLoading) reason = '正在切换报告版本，请稍候';
  else if (!history && state.sessionReport.running) reason = '报告生成中，暂时不能追问';
  else if (history && !state.historyReport.reportMd) reason = '该历史记录没有可追问的报告';
  if (!state.historyLoading && !state.reportVersionLoading && qaDraft.target !== qaTarget()) {
    if (qaDraft.target) input.value = '';
    resetQAAttachments();
  }
  input.placeholder = reason || qaDefaultPlaceholder;
  input.disabled = !!reason;
  btn.disabled = !!reason || state.qaLoading;
  $('qa-attachments').hidden = !!state.qaLoading;
  for (const control of document.querySelectorAll('.qa-tools input, .qa-tools .qa-tool, .qa-attachment-remove')) {
    control.disabled = btn.disabled;
  }
  for (const control of document.querySelectorAll('.qa-clarify:not(.is-resolved) :is(input, button)')) {
    control.disabled = btn.disabled;
  }
}

function showReportPanelPreservingProgress() {
  state.viewStep = 5;
  panels.forEach((p, i) => {
    const showing = i + 1 === 5;
    p.classList.toggle('panel--hidden', !showing);
    p.classList.remove('panel--readonly');
  });
  renderStepBars();
  document.querySelector('.main').scrollTo({ top: 0, behavior: 'smooth' });
}

function comparisonAuditRow(label, value, className = '') {
  const row = document.createElement('div');
  row.className = `comparison-validation__row ${className}`.trim();
  const labelNode = document.createElement('strong');
  labelNode.textContent = label;
  const valueNode = document.createElement('span');
  valueNode.textContent = String(value || '—');
  row.append(labelNode, valueNode);
  return row;
}

function setComparisonValidationModalOpen(open) {
  const modal = $('comparison-validation-modal');
  const trigger = $('btn-comparison-validation');
  if (!modal || !trigger) return;
  const nextOpen = Boolean(open) && !trigger.disabled && !trigger.hidden;
  modal.hidden = !nextOpen;
  trigger.setAttribute('aria-expanded', String(nextOpen));
  if (nextOpen) {
    document.body.style.overflow = 'hidden';
    $('btn-comparison-validation-close')?.focus();
  } else {
    document.body.style.removeProperty('overflow');
  }
}

function openComparisonValidationModal() {
  setReportVersionMenuOpen(false);
  setReportLlmPopoverOpen(false);
  $('export-dropdown-menu')?.classList.remove('open');
  setComparisonValidationModalOpen(true);
}

function normalizedComparisonValidationStatus(validation = activeReportCtx()?.comparisonValidation) {
  const status = String(validation?.status || (activeReportCtx()?.reportAudit ? 'not_run' : 'legacy'));
  return ['passed', 'repaired', 'needs_review', 'incomplete', 'legacy', 'not_applicable', 'not_run', 'failed'].includes(status)
    ? status
    : 'incomplete';
}

function confirmComparisonValidationExport() {
  const audit = activeReportCtx()?.comparisonValidation || {};
  const status = normalizedComparisonValidationStatus(audit);
  if (status !== 'needs_review' && status !== 'incomplete') return true;
  const unresolved = Number(audit.unresolved_count || 0);
  const warning = status === 'needs_review'
    ? `统计比较校验仍有 ${unresolved} 项待人工确认，导出的报告可能包含未通过复核的比较结论。`
    : '统计比较校验未完整执行，导出的报告可能包含未经完整复核的比较结论。';
  return window.confirm(`${warning}\n\n仍要继续导出吗？`);
}

function renderComparisonValidation(validation) {
  const panel = $('comparison-validation');
  const trigger = $('btn-comparison-validation');
  const triggerLabel = $('comparison-validation-trigger-label');
  const alert = $('comparison-validation-alert');
  const alertTitle = $('comparison-validation-alert-title');
  const alertText = $('comparison-validation-alert-text');
  const statusNode = $('comparison-validation-status');
  const countsNode = $('comparison-validation-counts');
  const body = $('comparison-validation-body');
  if (!panel || !trigger || !triggerLabel || !alert || !alertTitle || !alertText
    || !statusNode || !countsNode || !body) return;

  const audit = validation && typeof validation === 'object' ? validation : {};
  const status = normalizedComparisonValidationStatus(audit);
  const labels = {
    passed: '统计比较校验通过',
    repaired: '统计比较校验已自动修正',
    needs_review: '统计比较校验发现待确认风险',
    incomplete: '统计比较校验未完整执行',
    legacy: '此版本无统计比较校验记录',
    not_applicable: '无适用的量表比较',
    not_run: '统计比较校验尚未执行',
    failed: '统计比较校验执行失败',
  };
  const detected = Number(audit.detected_count || 0);
  const applied = Number(audit.applied_count || 0);
  const unresolved = Number(audit.unresolved_count || 0);
  const hasCheckedClaims = audit.checked_claim_count != null
    && audit.checked_claim_count !== ''
    && Number.isFinite(Number(audit.checked_claim_count));
  const checkedClaims = hasCheckedClaims ? Number(audit.checked_claim_count) : null;
  const hasCatalogGroups = audit.catalog_group_count != null
    && audit.catalog_group_count !== ''
    && Number.isFinite(Number(audit.catalog_group_count));
  const catalogGroups = hasCatalogGroups ? Number(audit.catalog_group_count) : null;
  const noComparableScalesPassed = status === 'passed' && Number(audit.catalog_group_count || 0) === 0;
  const triggerLabels = {
    passed: '校验通过',
    repaired: applied ? `已修正 ${applied}` : '已修正',
    needs_review: unresolved ? `待确认 ${unresolved}` : '待确认',
    incomplete: '校验异常',
    legacy: '未校验',
    not_applicable: '无适用项',
    not_run: '未执行',
    failed: '执行失败',
  };

  panel.dataset.status = status;
  trigger.dataset.status = status;
  const quick = activeReportCtx()?.reportMode === 'quick' || Boolean(activeReportCtx()?.reportAudit);
  const checkResult = {
    passed: '通过', needs_review: unresolved ? '待确认 ' + unresolved : '待确认',
    not_applicable: '无适用项', failed: '异常', incomplete: '异常',
  };
  triggerLabel.textContent = quick ? '量表比较校验：' + (checkResult[status] || triggerLabels[status]) : triggerLabels[status];
  trigger.title = labels[status];
  statusNode.textContent = noComparableScalesPassed
    ? '未发现可确定校验的量表比较'
    : labels[status];
  body.replaceChildren();

  const needsAttention = status === 'needs_review' || status === 'incomplete' || status === 'failed';
  alert.hidden = !needsAttention;
  alert.dataset.status = status;
  if (status === 'needs_review') {
    alertTitle.textContent = '统计比较校验有待确认项';
    alertText.textContent = `发现 ${unresolved} 项需要人工确认，报告中可能保留未通过复核的比较结论。`;
  } else if (status === 'incomplete') {
    alertTitle.textContent = '统计比较校验未完整执行';
    alertText.textContent = '请人工检查报告中的量表比较结论，再决定是否导出使用。';
  } else if (status === 'failed') {
    alertTitle.textContent = '统计比较校验执行失败';
    alertText.textContent = '本版没有完成统计比较复核，不能据此判断比较结论正确；报告正文保持原样。';
  }

  if (['legacy', 'not_run', 'not_applicable', 'failed'].includes(status)) {
    countsNode.textContent = '';
    const explanation = {
      legacy: '此版本没有保存统计比较校验记录，不能据此判断是否执行过复核。',
      not_run: '此版本尚未执行统计比较校验，不能据此判断比较结论已经通过复核。',
      not_applicable: '本版没有至少两个可按同一口径比较的量表项目；此状态不代表其他人数和比例已核验。',
      failed: '本版统计比较校验执行失败，未据此判定正文正确；报告正文保持原样。',
    }[status];
    body.append(comparisonAuditRow(
      '说明',
      audit.error || audit.note || explanation,
    ));
    return;
  }

  const issueCounts = `异常 ${detected} · 已修改 ${applied} · 待确认 ${unresolved}`;
  const passedWithoutIssues = status === 'passed' && detected === 0 && applied === 0 && unresolved === 0;
  if (noComparableScalesPassed) {
    countsNode.textContent = '';
  } else if (passedWithoutIssues && checkedClaims === 0) {
    countsNode.textContent = '命中 0 处比较句 · 异常 0';
  } else if (checkedClaims > 0) {
    countsNode.textContent = `已核对 ${checkedClaims} 处 · ${passedWithoutIssues ? '异常 0' : issueCounts}`;
  } else {
    countsNode.textContent = issueCounts;
  }

  if (audit.coverage) body.append(comparisonAuditRow('校验范围', audit.coverage));
  if (noComparableScalesPassed) {
    body.append(comparisonAuditRow(
      '覆盖说明',
      '本版本没有识别出至少两个可按同一口径比较的量表项目，因此没有执行具体比较句复核。',
    ));
  } else if (status === 'passed') {
    let result = '已完成自动校验，未发现需要修改的量表均值比较异常。';
    if (checkedClaims > 0) {
      const groups = catalogGroups > 0 ? `识别出 ${catalogGroups} 组可比较量表，` : '';
      result = `已自动完成校验：${groups}核对正文中的 ${checkedClaims} 处量表均值比较表述，未发现高低或排序矛盾。`;
    } else if (checkedClaims === 0) {
      const groups = catalogGroups > 0 ? `（识别出 ${catalogGroups} 组可比较量表）` : '';
      result = `已自动完成扫描${groups}，但正文中未出现符合校验规则的量表均值比较句（例如正文主要按好评率、排名占比等口径撰写），因此未发现均值比较异常；此状态不代表其他人数、占比或排名结论已核验。`;
    }
    body.append(comparisonAuditRow('校验结果', result));
  }
  if (audit.error) {
    body.append(comparisonAuditRow('执行状态', audit.error, 'comparison-validation__row--risk'));
  }
  if (audit.repair_error) {
    body.append(comparisonAuditRow('修补状态', audit.repair_error, 'comparison-validation__row--risk'));
  }
  if (audit.risk) {
    body.append(comparisonAuditRow('风险提示', audit.risk, 'comparison-validation__row--risk'));
  }

  const changes = Array.isArray(audit.changes) ? audit.changes : [];
  changes.forEach((change, index) => {
    const item = document.createElement('section');
    item.className = 'comparison-validation__item comparison-validation__item--changed';
    const title = document.createElement('h4');
    title.textContent = `自动修改 ${index + 1} · ${change.section || '报告正文'}`;
    item.append(
      title,
      comparisonAuditRow('修改前', change.original),
      comparisonAuditRow('修改后', change.replacement),
      comparisonAuditRow('事实依据', change.factual_basis),
      comparisonAuditRow('复核说明', change.risk),
    );
    body.append(item);
  });

  const unresolvedItems = Array.isArray(audit.unresolved) ? audit.unresolved : [];
  unresolvedItems.forEach((issue, index) => {
    const item = document.createElement('section');
    item.className = 'comparison-validation__item comparison-validation__item--risk';
    const title = document.createElement('h4');
    title.textContent = `待人工确认 ${index + 1} · ${issue.section || '报告正文'}`;
    item.append(
      title,
      comparisonAuditRow('原文', issue.original),
      comparisonAuditRow('不一致', (issue.reasons || []).join('；')),
      comparisonAuditRow('事实依据', issue.factual_basis),
      comparisonAuditRow('风险', issue.risk),
    );
    body.append(item);
  });

  const warnings = Array.isArray(audit.parser_warnings) ? audit.parser_warnings : [];
  if (warnings.length) {
    body.append(comparisonAuditRow('修补响应提示', warnings.join('；')));
  }
  if (!body.childElementCount) {
    body.append(comparisonAuditRow('结果', '未发现需要修改的统计比较表述。'));
  }
}

function setPostwriteReviewOpen(open, { restoreFocus = true, claimIds = [] } = {}) {
  const drawer = $('postwrite-review-drawer');
  const trigger = $('btn-report-postwrite-review');
  if (!drawer) return;
  open = !!open && !!activeReportCtx()?.reportAudit;
  if (open && reportInteractionBusy({allowQuickAuditRead: true})) return;
  const wasOpen = !drawer.hidden;
  drawer.hidden = !open;
  drawer.inert = !open;
  drawer.classList.toggle('drawer--open', open);
  drawer.setAttribute('aria-hidden', String(!open));
  trigger?.setAttribute('aria-expanded', String(open));
  if (open) {
    if (!window.PostwriteReview?.focusResults?.($('report-postwrite-audit'), claimIds)) {
      $('btn-postwrite-review-close')?.focus();
    }
  } else if (wasOpen && restoreFocus && trigger && !trigger.hidden) trigger.focus();
}

function handlePostwriteReviewKeydown(event) {
  const drawer = $('postwrite-review-drawer');
  if (!drawer || drawer.hidden) return;
  if (event.key === 'Escape') {
    event.preventDefault();
    event.stopPropagation();
    setPostwriteReviewOpen(false);
  } else if (event.key === 'Tab') {
    const items = Array.from(drawer.querySelectorAll('button:not([disabled]):not([tabindex="-1"]), summary, a[href], [tabindex="0"]'))
      .filter(el => !el.hidden && el.getClientRects().length > 0);
    event.preventDefault();
    event.stopPropagation();
    if (items.length) {
      const index = items.indexOf(document.activeElement);
      const next = index < 0 ? (event.shiftKey ? items.length - 1 : 0)
        : (index + (event.shiftKey ? -1 : 1) + items.length) % items.length;
      items[next].focus();
    }
  }
}

let activeQuickAudit = null;

function quickAuditViewMatches(run) {
  const ctx = activeReportCtx();
  return state.viewMode === run.viewMode && activeReportId() === run.id
    && activeVersionNumber(ctx) === run.version;
}

function preserveQuickAuditReadingPosition(update) {
  const content = $('report-content');
  const anchor = [...(content?.querySelectorAll('h2,h3,p') || [])].find(el => {
    const rect = el.getBoundingClientRect();
    return rect.bottom > 95 && rect.top < innerHeight;
  });
  const top = anchor?.getBoundingClientRect().top;
  update();
  if (!anchor?.isConnected) return;
  const delta = anchor.getBoundingClientRect().top - top;
  if (!delta) return;
  let scroller = anchor.parentElement;
  while (scroller && !/auto|scroll/.test(getComputedStyle(scroller).overflowY)) scroller = scroller.parentElement;
  if (scroller && scroller.scrollHeight > scroller.clientHeight) scroller.scrollTop += delta;
  else window.scrollBy(0, delta);
}

function renderQuickAuditProgress() {
  const panel = $('report-audit-progress');
  if (!panel) return;
  const run = activeQuickAudit;
  panel.hidden = !run || !quickAuditViewMatches(run);
  if (panel.hidden) return;
  $('report-audit-progress-title').textContent = run.scope.mode === 'selection' ? '正在核验所选结论' : '正在核验全篇结论';
  $('report-audit-progress-status').textContent = run.message;
  $('btn-report-audit-stop').disabled = !run.sessionId || run.stopping;
  $('btn-report-audit-stop').textContent = run.stopping ? '正在停止…' : '停止核验';
}

function decorateQuickAudit(ctx = activeReportCtx(), model) {
  const review = window.PostwriteReview;
  if (!review?.decorate) return;
  return review.decorate($('report-content'), model ?? (ctx?.reportAudit ? review.build(ctx) : null), {
    canEdit: ctx?.canEdit !== false && window.PlatformPermissions?.canUse('survey') !== false,
    busy: reportInteractionBusy(), isBusy: reportInteractionBusy,
    onResume: scope => runQuickAudit(scope),
    onDetails: claimIds => setPostwriteReviewOpen(true, {claimIds}),
  });
}

async function runQuickAudit(scope = null) {
  const ctx = activeReportCtx();
  const id = activeReportId();
  const version = activeVersionNumber(ctx);
  if (!id || !version || ctx?.reportMode !== 'quick' || !ctx.reportAudit
      || ctx.reportAudit.status === 'complete' || reportInteractionBusy()
      || ctx.canEdit === false || window.PlatformPermissions?.canUse('survey') === false) return false;
  const run = {
    id, version, viewMode: state.viewMode, scope: scope || {mode: 'full'},
    sessionId: '', stopping: false, message: '正在读取所选版本和已保存的核验结果',
  };
  activeQuickAudit = run;
  preserveQuickAuditReadingPosition(() => {
    setPostwriteReviewOpen(false, {restoreFocus: false});
    renderQuickAuditProgress();
    renderPostwriteAudit(ctx);
  });
  updateReportActionAvailability();
  let saved = null;
  try {
    const request = {base_version: version, audit_scope: run.scope};
    if (run.viewMode === 'history') request.history_id = id;
    await consumeSSEPost('/api/report/' + encodeURIComponent(id) + '/audit/resume', request, ev => {
      if (activeQuickAudit !== run) return;
      if (ev.type === 'session_ready') run.sessionId = ev.session_id;
      else if (ev.type === 'analysis_progress' && !run.stopping) run.message = ev.message || run.message;
      else if (ev.type === 'error') throw new Error(ev.message || '核验未完成');
      else if (ev.type === 'cancelled' && !saved) run.message = '核验已停止';
      else if (ev.type === 'report_done' && (ev.audit_updated || ev.audit_unchanged) && toFiniteVersion(ev.version) === version) saved = ev;
      renderQuickAuditProgress();
    });
    if (!saved) {
      if (run.stopping) showToast('核验已停止，当前正文已保留。', 'info');
      else throw new Error('尚未收到保存确认，请刷新查看已保存进度');
      return false;
    }
    if (quickAuditViewMatches(run)) {
      const target = activeReportCtx();
      syncReportVersionMeta(target, {...saved, selected_version: version});
      target.reportAudit = saved.report_audit;
      target.reportLlmUsage = normalizeReportLlmUsage(saved.report_llm_usage);
      target.reportStatus = saved.report_status;
      if (saved.qa_messages) target.qaMessages = saved.qa_messages;
      renderReportLlmUsage();
    }
    if (saved.audit_unchanged) {
      showToast('所选结论已核验，可在核验详情中查看。', 'info');
      return true;
    }
    const status = saved.report_audit?.audit_state;
    showToast(status === 'partial' ? '核验已中断，已完成项已保存，可继续核验。'
      : status === 'scoped_partial' ? '本轮局部核验已保存，可继续核验其余结论。'
      : '结论与统计核验已保存。', status === 'partial' ? 'info' : 'success');
    if (run.viewMode === 'history' && typeof refreshHistoryEntryAfterGeneration === 'function') {
      refreshHistoryEntryAfterGeneration(id).catch(error => console.warn('[report] Refresh audit metadata failed:', error));
    }
    return true;
  } catch (error) {
    showToast('核验未完成。' + (error.message || '') + ' 当前正文已保留。', 'error', 7000);
    return false;
  } finally {
    if (activeQuickAudit === run) {
      activeQuickAudit = null;
      preserveQuickAuditReadingPosition(() => {
        renderQuickAuditProgress();
        renderPostwriteAudit();
      });
      updateReportActionAvailability();
    }
  }
}

$('btn-report-audit-stop')?.addEventListener('click', async () => {
  const run = activeQuickAudit;
  if (!run?.sessionId || run.stopping) return;
  run.stopping = true;
  run.message = '正在停止并保存已完成的结果';
  renderQuickAuditProgress();
  try {
    const response = await fetch('/api/report/' + encodeURIComponent(run.sessionId) + '/cancel', {method: 'POST'});
    if (!response.ok) throw new Error('停止请求失败');
  } catch (error) {
    run.stopping = false;
    run.message = '停止请求失败，可再次尝试';
    renderQuickAuditProgress();
    showToast(error.message, 'error');
  }
});

document.addEventListener('selectionchange', () => {
  window.PostwriteReview?.updateSelection?.($('report-content'));
});

function renderPostwriteAudit(ctx = activeReportCtx()) {
  const panel = $('report-postwrite-audit');
  if (!panel) return;
  panel.replaceChildren();
  const audit = ctx?.reportAudit;
  const trigger = $('btn-report-postwrite-review');
  if (trigger) trigger.hidden = !audit;
  const drawer = $('postwrite-review-drawer');
  const reviewKey = `${state.viewMode}:${ctx?.id || state.sessionId || ''}:${activeVersionNumber(ctx) || ''}`;
  if (!audit || (drawer && drawer.dataset.reviewKey !== reviewKey)) {
    setPostwriteReviewOpen(false, { restoreFocus: false });
  }
  if (drawer) drawer.dataset.reviewKey = reviewKey;
  const title = $('postwrite-review-title');
  if (title) title.textContent = `结论与统计核验 · ${activeVersionNumber(ctx) ? `V${activeVersionNumber(ctx)}` : '当前版本'}`;
  panel.hidden = !audit;
  const review = window.PostwriteReview;
  if (!review) return;
  const model = audit ? review.build(ctx) : null;
  const groups = decorateQuickAudit(ctx, model);
  if (!model) return;
  if (trigger) {
    const concerns = model.issues.length ? model.issues.length + ' 项关注' : '';
    const checked = '已核 ' + Number(audit.checked_claims || 0) + ' 条';
    const status = model.status === 'not_started' ? '未启动'
      : model.status === 'partial' ? ['未完成', concerns].filter(Boolean).join(' · ')
      : model.status === 'scoped_partial' ? ['已局部核验', checked, concerns].filter(Boolean).join(' · ')
      : concerns || checked;
    trigger.textContent = '结论与统计核验（' + status + '）';
    trigger.dataset.auditState = model.status;
    trigger.dataset.quickAudit = String(model.quick);
  }
  const action = (resumeAudit, scope) => {
    if (reportInteractionBusy()) return;
    setPostwriteReviewOpen(false, { restoreFocus: false });
    if (model.quick && resumeAudit) return runQuickAudit(scope);
    return runStats({resumeAudit, regenerate: !resumeAudit, baseVersion: activeVersionNumber(ctx),
      ...(state.viewMode === 'history' ? {historyId: ctx.id} : {})});
  };
  review.render(panel, {...model, groups}, {
    reviewKey, running: !!activeQuickAudit && quickAuditViewMatches(activeQuickAudit),
    canEdit: ctx.canEdit !== false && window.PlatformPermissions?.canUse('survey') !== false,
    busy: reportInteractionBusy(), atVersionLimit: ctx.versions?.filter(item => item.kind !== 'manual').length >= ctx.maxVersions,
    onResume: scope => action(true, scope), onRegenerate: () => action(false),
    onBackToBody: () => {
      setPostwriteReviewOpen(false, {restoreFocus: false});
      trigger?.focus({preventScroll: true});
      showToast('可点击正文观点或小节旁的核验按钮，也可划选想核验的句子。', 'info');
    },
    onLocate: issue => {
      if (reportInteractionBusy()) return;
      setPostwriteReviewOpen(false, { restoreFocus: false });
      if (!review.locate($('report-content'), issue)) {
        showToast('暂未在当前显示内容中唯一定位到这句话，请按面板中的章节和原句查看。', 'info');
      }
    }
  });
}

function renderReportWorkspace(md, { preserveQa = true } = {}) {
  state.reportMd = md;
  if (state.viewMode === 'history') showReportPanelPreservingProgress();
  else goStep(5);

  const ctx = activeReportCtx();
  renderComparisonValidation(ctx.comparisonValidation);
  const title = ctx.title || reportTitleFromMarkdown(md);
  $('report-title-display').textContent = title;
  const renameBtn = $('btn-report-rename');
  if (renameBtn) {
    const reportId = activeReportId();
    renameBtn.dataset.reportId = reportId;
    renameBtn.disabled = !reportId;
  }

  const reportContent = $('report-content');
  reportContent.dataset.viewMode = state.viewMode;
  const manual = ctx.versions?.some(item => item.version === activeVersionNumber(ctx) && item.kind === 'manual');
  reportContent.dataset.manual = String(!!manual);
  try {
    const preview = prepareReportMarkdownForPreview(md);
    if (manual) {
      renderManualBody(reportContent, manualPreviewHtml(preview));
    } else {
      reportContent.innerHTML = renderMarkdown(preview);
    }
    secureReportLinks(reportContent);
  } catch (error) {
    console.error('[report] Markdown render failed, falling back to plain text:', error);
    reportContent.textContent = md || '';
  }
  if (preserveQa && normalizeQAMessages(ctx.qaMessages).length) {
    renderQAMessages(ctx.qaMessages);
  } else {
    const qaContainer = $('qa-messages');
    clearQAMessages(qaContainer);
    if (preserveQa && ctx.qaHtml) qaContainer.innerHTML = ctx.qaHtml;
  }
  const lb = $('feishu-link-box'); if (lb) lb.remove();
  const li = $('feishu-link-inline');
  if (li) {
    li.innerHTML = ctx.feishuLinkHtml || '';
    li.style.display = ctx.feishuLinkHtml ? '' : 'none';
  }
  applyQAAvailability();
  updateReportContextSwitch();
  updateReportVersionUi();
  renderReportLlmUsage({ running: state.viewMode === 'session' && state.sessionReport.running });
  applyCoreHighlight();
  applyPostwritePlayerCases(reportContent, ctx);
  window.QuickReportSources?.mount(reportContent, ctx);
  removeLegacyStatsChartPayloads();
  enhanceReportTables();
  window.ReportCharts?.enhance(reportContent, ctx, activeReportId());
  renderPostwriteAudit(ctx);
  renderQuickAuditProgress();
  enhanceReportPartJumps(reportContent);
  buildTOC();
  switchReportTab('report');
  updateQaBadge();
}

function showReport(md, { notify = true } = {}) {
  const ctx = activeReportCtx();
  ctx.reportMd = md;
  ctx.title = reportTitleFromMarkdown(md);
  renderReportWorkspace(md, { preserveQa: true });
  if (notify && state.viewMode === 'session') {
    if (ctx.reportAudit?.audit_state === 'not_started') {
      showToast('快速总结正文已保存，Python 自动校验已结束。可在报告页按需发起 AI 核验。', 'success');
    } else {
      showToast(ctx.reportStatus === 'partial' ? '正文已保存，可继续未完成的核验' : '报告生成完毕！', ctx.reportStatus === 'partial' ? 'info' : 'success');
    }
  }
}

function switchReportContext(mode) {
  if (state.qaLoading || state.reportVersionLoading || state.historyLoading) {
    showToast('当前操作完成后才能切换报告', 'info');
    return;
  }
  if (mode === state.viewMode) return;
  if (state.reportEdit && !discardReportEdit()) return;
  saveActiveReportUi();
  if (mode === 'history') {
    if (!state.historyReport.reportMd) return;
    state.viewMode = 'history';
    state.historyId = state.historyReport.id;
    renderReportWorkspace(state.historyReport.reportMd, { preserveQa: true });
    return;
  }
  const sessionJob = window.ReportJobs?.currentSessionJob();
  if (!state.sessionReport.generationProgress && sessionJob?.status === 'running') {
    void window.ReportJobs.watch(sessionJob.job_id, {resumeSession: true});
    return;
  }
  if (!state.sessionReport.reportMd && sessionJob?.status === 'completed' && sessionJob.result_version) {
    void loadSessionReportVersion(sessionJob.result_version).catch(error => showToast(error.message, 'error'));
    return;
  }
  state.viewMode = 'session';
  state.historyId = null;
  if (state.sessionReport.reportMd) {
    renderReportWorkspace(state.sessionReport.reportMd, { preserveQa: true });
  } else if (state.sessionReport.generationProgress) {
    goStep(4);
    renderReportGeneration(state.sessionReport.generationProgress);
    _renderReportGenerationPreview();
  } else {
    setViewStep(Math.min(state.currentStep, 4));
  }
  updateReportContextSwitch();
}

$('btn-report-session')?.addEventListener('click', () => switchReportContext('session'));
$('btn-report-history')?.addEventListener('click', () => {
  if (state.qaLoading || state.reportVersionLoading || state.historyLoading) {
    showToast('当前操作完成后才能打开其他报告', 'info');
    return;
  }
  if (typeof openHistoryDrawer === 'function') {
    openHistoryDrawer();
    return;
  }
  openDrawer('history-drawer');
  loadHistory();
});
$('btn-report-back-session')?.addEventListener('click', () => switchReportContext('session'));
let reportRelatedCostRequest;

async function loadReportRelatedCost() {
  const panel = $('report-related-cost');
  const id = activeReportId();
  if (!panel || !id || !window.UsageCost) return;
  const history = state.viewMode === 'history';
  const url = `/api/report/${encodeURIComponent(id)}/usage-summary${history ? '?' + new URLSearchParams({history_id: id}) : ''}`;
  const controller = new AbortController();
  reportRelatedCostRequest?.abort();
  reportRelatedCostRequest = controller;
  panel.hidden = false;
  panel.textContent = '正在读取报告关联费用…';
  try {
    const response = await fetch(url, {cache: 'no-store', signal: controller.signal});
    if (response.status === 401) {
      if (reportRelatedCostRequest === controller) panel.textContent = '登录后可查看当前账号在这份报告上的费用。';
      return;
    }
    if (!response.ok) throw new Error('读取报告关联费用失败');
    const summary = await response.json();
    if (reportRelatedCostRequest !== controller || id !== activeReportId() || history !== (state.viewMode === 'history')) return;
    const labels = {prep: '前置规划', generation: '报告产出', audit: '原意核验', qa: '报告追问', translate: '证据翻译'};
    const display = bucket => bucket?.task_count
      ? window.UsageCost.amount(bucket.estimated_cost_usd, bucket.cost_incomplete)
      : '暂无记录';
    panel.innerHTML = `<div class="report-related-cost__total"><strong>当前账号累计关联费用</strong><strong>${esc(display(summary))}</strong></div>
      <p class="report-related-cost__scope">含多版本产出/核验/追问等关联任务</p>
      <dl>${Object.entries(labels).map(([key, label]) => `<div><dt>${label}</dt><dd>${esc(display(summary.buckets?.[key]))}</dd></div>`).join('')}</dl>
      <p>按接口平均单价（USD）估算，不代表最终账单。${summary.has_legacy_estimates ? ' 含按当前均价反算的历史参考费用。' : ''}${summary.cost_incomplete ? ' 部分费用或用量待补全。' : ''}</p>`;
  } catch (error) {
    if (reportRelatedCostRequest === controller && error.name !== 'AbortError') {
      panel.textContent = '暂时无法读取关联费用，重新打开可重试。';
    }
  }
}

function syncReportLlmPopoverHeight() {
  const popover = $('report-toolbar-llm');
  if (!popover || popover.hidden || !popover.offsetParent) return;
  const bottom = Math.min(window.innerHeight, $('panel-5').getBoundingClientRect().bottom);
  const top = popover.offsetParent.getBoundingClientRect().top + popover.offsetTop;
  popover.style.setProperty('--report-llm-room', Math.max(0, bottom - top - 12) + 'px');
}

function setReportLlmPopoverOpen(open) {
  const popover = $('report-llm-popover');
  const trigger = $('btn-report-llm-usage');
  const panel = $('report-toolbar-llm');
  if (!popover || !trigger || !panel) return;
  const nextOpen = Boolean(open) && !popover.hidden;
  popover.classList.toggle('report-llm-popover--open', nextOpen);
  trigger.setAttribute('aria-expanded', String(nextOpen));
  panel.hidden = !nextOpen;
  if (nextOpen) {
    syncReportLlmPopoverHeight();
    void loadReportRelatedCost();
  } else {
    reportRelatedCostRequest?.abort();
    reportRelatedCostRequest = null;
    const cost = $('report-related-cost');
    if (cost) cost.hidden = true;
  }
}

$('btn-report-llm-usage')?.addEventListener('click', e => {
  e.stopPropagation();
  const trigger = e.currentTarget;
  setReportVersionMenuOpen(false);
  $('export-dropdown-menu')?.classList.remove('open');
  setReportLlmPopoverOpen(trigger.getAttribute('aria-expanded') !== 'true');
});

$('btn-comparison-validation')?.addEventListener('click', openComparisonValidationModal);
$('btn-comparison-validation-alert')?.addEventListener('click', openComparisonValidationModal);
$('btn-comparison-validation-close')?.addEventListener('click', () => setComparisonValidationModalOpen(false));
document.querySelectorAll('[data-comparison-validation-close]').forEach(node => {
  node.addEventListener('click', () => setComparisonValidationModalOpen(false));
});

function setReportVersionMenuOpen(open) {
  const picker = $('report-version-picker');
  const trigger = $('report-version-trigger');
  const menu = $('report-version-menu');
  if (!picker || !trigger || !menu) return;
  const nextOpen = Boolean(open) && !trigger.disabled;
  picker.classList.toggle('report-version-picker--open', nextOpen);
  trigger.setAttribute('aria-expanded', String(nextOpen));
  menu.hidden = !nextOpen;
}

$('report-version-trigger')?.addEventListener('click', e => {
  e.stopPropagation();
  const trigger = e.currentTarget;
  setReportLlmPopoverOpen(false);
  setReportVersionMenuOpen(trigger.getAttribute('aria-expanded') !== 'true');
});

$('report-version-bar')?.addEventListener('click', async e => {
  const option = e.target.closest('[data-report-version-option]');
  if (!option) return;
  e.stopPropagation();
  const version = Number(option.dataset.reportVersionOption);
  setReportVersionMenuOpen(false);
  if (!Number.isFinite(version) || version === activeVersionNumber(activeReportCtx())) return;
  try {
    if (state.viewMode === 'history') {
      await loadHistoryReportVersion(version);
    } else {
      await loadSessionReportVersion(version);
    }
  } catch (error) {
    showToast(error.message, 'error');
    updateReportVersionUi();
  }
});

document.addEventListener('click', e => {
  if (!e.target.closest('#report-version-picker')) setReportVersionMenuOpen(false);
  if (!e.target.closest('#report-llm-popover')) setReportLlmPopoverOpen(false);
});

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    if (partialRerunContext) return closePartialRerunModal();
    setReportVersionMenuOpen(false);
    setReportLlmPopoverOpen(false);
    setComparisonValidationModalOpen(false);
  }
});

function closeReportVersionManageModal() {
  const modal = $('report-version-manage-modal');
  if (modal) modal.hidden = true;
  document.body.style.removeProperty('overflow');
}

function renderReportVersionManageList() {
  const list = $('report-version-manage-list');
  if (!list) return;
  const versions = normalizeReportVersions(state.historyReport.versions);
  list.innerHTML = versions.map(item => {
    const isActive = item.version === state.historyReport.activeVersion;
    const note = reportVersionRevisionText(item) || EMPTY_RERUN_INSTRUCTION;
    return `<div class="report-version-delete-row">
      <div class="report-version-delete-row__content">
        <div class="report-version-delete-row__title">${esc(item.label)}${isActive ? ' · 当前生效' : ''}</div>
        <div class="report-version-delete-row__meta">${esc(formatBeijingTime(item.created_at, { fallback: '生成时间未记录' }))}</div>
        <div class="report-version-delete-row__instruction">${esc(note)}</div>
      </div>
      <div class="report-version-delete-row__actions">
        <button class="btn btn--ghost" type="button" data-history-delete-version="${item.version}"
          ${versions.length <= 1 || reportInteractionBusy() ? 'disabled' : ''}>删除 ${esc(item.label)}</button>
      </div>
    </div>`;
  }).join('');
}

function openReportVersionManageModal() {
  if (state.viewMode !== 'history' || normalizeReportVersions(state.historyReport.versions).length <= 1) return;
  renderReportVersionManageList();
  $('report-version-manage-modal').hidden = false;
  document.body.style.overflow = 'hidden';
}

$('btn-report-version-manage')?.addEventListener('click', openReportVersionManageModal);
$('btn-report-version-manage-close')?.addEventListener('click', closeReportVersionManageModal);
document.querySelectorAll('[data-version-manage-close]').forEach(node => {
  node.addEventListener('click', closeReportVersionManageModal);
});
$('report-version-manage-list')?.addEventListener('click', async e => {
  const deleteBtn = e.target.closest('[data-history-delete-version]');
  if (!deleteBtn || reportInteractionBusy()) return;
  const version = Number(deleteBtn.dataset.historyDeleteVersion);
  const historyId = String(state.historyReport.id || state.historyId || '');
  if (!Number.isFinite(version) || !historyId) return;
  const label = reportVersionLabel(version);
  if (!window.confirm(`确定删除 ${label} 吗？删除后不可恢复。`)) return;

  const requestId = ++reportVersionLoadSerial;
  const previousSelectedVersion = activeVersionNumber(state.historyReport);
  state.reportVersionLoading = true;
  updateReportVersionUi();
  applyQAAvailability();
  renderReportVersionManageList();
  try {
    const resp = await fetch(`/api/history/${encodeURIComponent(historyId)}/versions/${version}`, { method: 'DELETE' });
    const data = await resp.json().catch(() => ({}));
    if (requestId !== reportVersionLoadSerial || String(state.historyReport.id || '') !== historyId) return;
    if (!resp.ok) throw new Error(data.detail || '删除旧版本失败');
    syncReportVersionMeta(state.historyReport, {
      ...data,
      versions: data.versions || data.report_versions || [],
      selected_version: previousSelectedVersion === version ? data.selected_version : previousSelectedVersion,
      active_version: data.active_version || data.active_report_version || data.version,
    });
    const versions = normalizeReportVersions(state.historyReport.versions);
    const selectedStillExists = versions.some(item => item.version === previousSelectedVersion);
    const nextVersion = selectedStillExists
      ? previousSelectedVersion
      : toFiniteVersion(data.active_version || data.active_report_version || data.version) || versions.at(-1)?.version;
    state.historyReport.selectedVersion = nextVersion || null;
    state.reportVersionLoading = false;
    if (!selectedStillExists && nextVersion) await loadHistoryReportVersion(nextVersion);
    if (typeof refreshHistoryEntryAfterGeneration === 'function') {
      await refreshHistoryEntryAfterGeneration(historyId);
    }
    showToast(`已删除 ${label}`, 'success');
    if (versions.length <= 1) closeReportVersionManageModal();
    else renderReportVersionManageList();
  } catch (error) {
    showToast(error.message, 'error');
  } finally {
    if (requestId === reportVersionLoadSerial) state.reportVersionLoading = false;
    updateReportVersionUi();
    applyQAAvailability();
    renderReportVersionManageList();
  }
});

function closePartialRerunModal() {
  if (partialRerunRunning) return;
  const modal = $('report-partial-rerun-modal');
  if (modal) modal.hidden = true;
  partialRerunContext = null;
  document.body.style.removeProperty('overflow');
  $('btn-report-partial-rerun')?.focus({preventScroll: true});
}

function partialRerunTargetKey(type, item) {
  return String(type === 'part' ? item.part_index : item.scope_key);
}

function partialRerunShortcutKeys(type, includeDegraded = false) {
  const { parts, questions } = partialRerunContext.capability;
  const targets = type === 'part' ? parts : questions;
  return targets.filter(item => item.theme_status === 'missing'
    || (includeDegraded && item.theme_status === 'degraded'))
    .map(item => partialRerunTargetKey(type, item));
}

function selectPartialRerunTargets(action) {
  if (partialRerunRunning || !partialRerunContext) return;
  const { type, selected } = partialRerunContext;
  selected[type] = new Set(action === 'clear' ? [] : partialRerunShortcutKeys(type, action === 'incomplete'));
  // 快捷补跑恢复推荐保护，避免把已经成功的主观题一起重跑。
  if (type === 'part') $('report-partial-rerun-skip-ok').checked = true;
  renderPartialRerunTargetOptions();
}

function renderPartialRerunTargetOptions() {
  const { type, capability, selected } = partialRerunContext;
  const { parts, questions } = capability;
  const partMode = type === 'part';
  const targets = partMode ? parts : questions;
  document.querySelectorAll('[data-partial-type]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.partialType === type));
  });
  const missing = partialRerunShortcutKeys(type).length;
  const incomplete = partialRerunShortcutKeys(type, true).length;
  $('report-partial-rerun-missing').textContent = `勾选缺失统计 (${missing})`;
  $('report-partial-rerun-missing').disabled = !missing;
  $('report-partial-rerun-incomplete').textContent = `含部分兜底 (${incomplete})`;
  $('report-partial-rerun-incomplete').hidden = !capability.degraded_scope_keys?.length;
  const labels = {
    missing: '缺观点统计', degraded: '部分兜底', ok: partMode ? '统计完整' : '已有统计',
    skipped: '已跳过', objective_only: '仅客观题',
  };
  function choice(item) {
    const key = partialRerunTargetKey(type, item);
    const status = item.theme_status;
    const label = labels[status] || '暂无状态';
    const summary = partMode
      ? [`${item.scope_keys.length} 道主观题`,
        item.missing_scope_keys?.length && `缺 ${item.missing_scope_keys.length} 题`,
        item.degraded_scope_keys?.length && `${item.degraded_scope_keys.length} 题部分兜底`]
      : [`${item.response_count} 条回答`, item.theme_status_reason];
    return `<label class="report-partial-rerun-choice">
      <input type="checkbox" value="${esc(key)}"${selected[type].has(key) ? ' checked' : ''}>
      <span>${esc(partMode ? item.part_title : item.question_name)}
        <small>${esc(summary.filter(Boolean).join(' · '))}</small>
      </span>
      <span class="report-partial-rerun-status" data-status="${esc(status)}">${esc(label)}</span>
    </label>`;
  }
  const list = $('report-partial-rerun-target');
  list.innerHTML = partMode ? parts.map(choice).join('') : parts.map(part => {
    const group = questions.filter(q => q.part_index === part.part_index);
    return group.length ? `<div class="report-partial-rerun-group">${esc(part.part_title)}</div>${group.map(choice).join('')}` : '';
  }).join('');
  if (!targets.length) list.textContent = '此版本没有可单独重做的主观题，请按 Part 选择。';
  list.scrollTop = 0;
  renderPartialRerunImpact();
}

function partialRerunSelection() {
  const { type, selected, capability } = partialRerunContext;
  const partMode = type === 'part';
  // 按原方案排序，两个维度分别保留选择，提交时只使用当前维度。
  const selectedItems = (partMode ? capability.parts : capability.questions)
    .filter(item => selected[type].has(partialRerunTargetKey(type, item)));
  const keys = selectedItems.map(item => partialRerunTargetKey(type, item));
  const indexes = new Set(selectedItems.map(item => item.part_index));
  const parts = capability.parts.filter(p => indexes.has(p.part_index));
  const questions = capability.questions.filter(q => indexes.has(q.part_index));
  const incomplete = questions.filter(q => ['missing', 'degraded'].includes(q.theme_status));
  const hasOk = questions.some(q => q.theme_status === 'ok');
  const canProtect = partMode && incomplete.length > 0 && hasOk;
  const onlyIncomplete = partMode && incomplete.length > 0
    && (!hasOk || $('report-partial-rerun-skip-ok').checked);
  const rerun = partMode ? (onlyIncomplete ? incomplete : questions) : selectedItems;
  const running = new Set(rerun.map(q => q.scope_key));
  const reused = questions.filter(q => q.theme_status === 'ok' && !running.has(q.scope_key));
  const onlyMissing = rerun.length > 0 && rerun.every(q => q.theme_status === 'missing')
    && parts.every(p => p.scope_keys.length > 0);
  return { type, keys, parts, rerun, reused, canProtect, onlyIncomplete, onlyMissing };
}

function renderPartialRerunImpact() {
  const { type, keys, parts, rerun, reused, canProtect, onlyMissing } = partialRerunSelection();
  $('report-partial-rerun-protect').hidden = !canProtect;
  $('btn-report-partial-rerun-start').disabled = !keys.length || partialRerunRunning;
  $('report-partial-rerun-clear').disabled = !keys.length;
  const unit = type === 'part' ? '个 Part' : '道主观题';
  $('report-partial-rerun-summary').textContent = keys.length
    ? `已选 ${keys.length} ${unit} · 待跑 ${rerun.length} 题 · 复用 ${reused.length} 题`
    : '尚未选择重做范围';
  $('report-partial-rerun-warning').textContent = (parts.length > 1
    ? '跨 Part 重做会保留原有客观表，不能合并量表。'
    : '仅可合并同一 Part 中已有的同量程量表。')
    + '不能新增交叉分组、更改样本筛选或计算新指标。';
  const impact = $('report-partial-rerun-impact');
  if (!keys.length) {
    impact.textContent = '勾选 Part 或主观题后，可在这里查看待跑题目数和写回章节。';
    return;
  }
  const scope = rerun.length ? `待跑 ${rerun.length} 道主观题，复用 ${reused.length} 道完整统计` : '仅重写章节，不重跑主观题';
  const cross = partialRerunContext.report.reportMode === 'statistics'
    ? '统计解读模式不执行跨题归纳。'
    : rerun.length ? '观点统计有变化时，统一更新 1 次跨题归纳。' : '沿用原跨题归纳。';
  const sections = [...parts.map(p => p.part_title), '核心结论', '行动建议'].join('、');
  impact.innerHTML = `<strong>${scope} · 合并保存为 1 个新版本</strong>
    <div>${cross}预计写回 ${esc(sections)}。</div>`
    + (onlyMissing ? '<div>只补跑缺失统计时，全部失败将保留原报告，不占用新版本。未恢复统计的章节可能保持原样。</div>' : '');
}

function partialRerunHistoryId() {
  const report = activeReportCtx();
  if (state.viewMode === 'session' && report.partialRerunSessionId === state.sessionId && report.partialRerunHistoryId) {
    return String(report.partialRerunHistoryId);
  }
  return String(activeReportId() || '');
}

function partialRerunViewMatches({ report, reportId, historyId, baseVersion }) {
  return activeReportCtx() === report && activeReportId() === reportId && partialRerunHistoryId() === historyId
    && activeVersionNumber() === baseVersion;
}

async function openPartialRerunModal() {
  if (reportInteractionBusy() || partialRerunContext) return;
  const historyId = partialRerunHistoryId();
  const baseVersion = activeVersionNumber();
  if (!historyId || !baseVersion) {
    showToast('当前报告没有可绑定的历史版本', 'error');
    return;
  }
  const view = { report: activeReportCtx(), reportId: activeReportId(), historyId, baseVersion };
  setComparisonValidationModalOpen(false);
  const button = $('btn-report-partial-rerun');
  if (button) button.disabled = true;
  try {
    const resp = await fetch(
      `/api/history/${encodeURIComponent(historyId)}?version=${encodeURIComponent(baseVersion)}`,
      { credentials: 'same-origin', cache: 'no-store' },
    );
    const detail = await resp.json().catch(() => ({}));
    if (!partialRerunViewMatches(view) || reportInteractionBusy() || partialRerunContext) return;
    if (!resp.ok) throw new Error(detail.detail || '读取局部重做范围失败');
    const capability = detail.partial_rerun || {};
    view.report.partialRerun = capability;
    if (detail.can_edit === false || !capability.available) {
      showToast(detail.can_edit === false ? '当前报告仅可查看' : capability.reason || '该版本暂不支持局部重做', 'info', 7000);
      return;
    }
    if (Number(detail.version_count || 0) >= Number(detail.max_versions || 5)) {
      showToast(`报告版本已达上限（${detail.max_versions || 5} 个），请先删除一个旧版本`, 'info', 7000);
      return;
    }
    partialRerunContext = {
      ...view, capability, type: 'part',
      selected: {
        part: new Set((capability.missing_part_indexes || []).map(String)),
        question: new Set(capability.missing_scope_keys || []),
      },
    };
    const missing = capability.missing_scope_keys?.length || 0;
    $('report-partial-rerun-base').textContent = `基础版本 ${detail.kind === 'manual' ? '手工版' : 'V' + baseVersion}`;
    $('report-partial-rerun-alert').hidden = !missing;
    $('report-partial-rerun-alert-text').textContent = `${missing} 道主观题缺少观点统计，涉及 ${partialRerunContext.selected.part.size} 个 Part`;
    $('report-partial-rerun-skip-ok').checked = true;
    $('report-partial-rerun-instruction').value = '';
    $('report-partial-rerun-progress').hidden = true;
    renderPartialRerunTargetOptions();
    $('report-partial-rerun-modal').hidden = false;
    document.body.style.overflow = 'hidden';
    $('report-partial-rerun-modal').querySelector('.modal-shell__body').scrollTop = 0;
    $('report-partial-rerun-type').querySelector('[aria-pressed="true"]').focus({preventScroll: true});
  } catch (error) {
    showToast(error.message, 'error', 7000);
  } finally {
    updateReportActionAvailability();
  }
}

async function startPartialRerun() {
  if (partialRerunRunning || !partialRerunContext) return;
  if (!partialRerunViewMatches(partialRerunContext) || reportInteractionBusy()) {
    closePartialRerunModal();
    showToast('报告状态已变化，请重新打开局部重做。', 'info');
    return;
  }
  const { type, keys, onlyIncomplete } = partialRerunSelection();
  if (!keys.length) return;
  const { historyId, baseVersion } = partialRerunContext;
  const instruction = $('report-partial-rerun-instruction').value.trim();
  const fields = $('report-partial-rerun-modal').querySelectorAll('button:enabled, input:enabled, textarea:enabled');
  partialRerunRunning = true;
  fields.forEach(field => { field.disabled = true; });
  const progress = $('report-partial-rerun-progress');
  progress.hidden = false;
  delete progress.dataset.failed;
  $('report-partial-rerun-progress-title').textContent = '正在启动后台任务';
  $('report-partial-rerun-progress-message').textContent = `将基于 ${partialRerunContext.report.versions?.find(item => item.version === baseVersion)?.label || 'V' + baseVersion} 处理所选范围`;
  progress.scrollIntoView({block: 'nearest'});
  updateReportActionAvailability();
  let job;
  try {
    job = await window.ReportJobs.startPartial({
      history_id: historyId, base_version: baseVersion, target_type: type,
      target_key: keys[0], target_keys: keys, only_incomplete_scopes: onlyIncomplete, instruction,
    });
  } catch (error) {
    progress.dataset.failed = 'true';
    $('report-partial-rerun-progress-title').textContent = '未能启动局部重做';
    $('report-partial-rerun-progress-message').textContent = error.message;
    showToast(error.message, 'error', 8000);
  } finally {
    partialRerunRunning = false;
    fields.forEach(field => { field.disabled = false; });
    updateReportActionAvailability();
  }
  if (job) {
    closePartialRerunModal();
    await window.ReportJobs.watch(job.job_id);
  }
}

$('btn-report-partial-rerun')?.addEventListener('click', openPartialRerunModal);
document.querySelectorAll('[data-partial-type]').forEach(button => {
  button.addEventListener('click', () => {
    if (!partialRerunContext || partialRerunRunning) return;
    partialRerunContext.type = button.dataset.partialType;
    renderPartialRerunTargetOptions();
  });
});
document.querySelectorAll('[data-partial-select]').forEach(button => {
  button.addEventListener('click', () => selectPartialRerunTargets(button.dataset.partialSelect));
});
$('report-partial-rerun-target')?.addEventListener('change', event => {
  if (!partialRerunContext || partialRerunRunning) return;
  const { selected, type } = partialRerunContext;
  const input = event.target;
  if (input.checked) selected[type].add(input.value);
  else selected[type].delete(input.value);
  renderPartialRerunImpact();
});
$('report-partial-rerun-skip-ok')?.addEventListener('change', renderPartialRerunImpact);
$('btn-report-partial-rerun-start')?.addEventListener('click', startPartialRerun);
$('btn-report-partial-rerun-cancel')?.addEventListener('click', closePartialRerunModal);
$('btn-report-partial-rerun-close')?.addEventListener('click', closePartialRerunModal);
document.querySelectorAll('[data-partial-rerun-close]').forEach(node => {
  node.addEventListener('click', closePartialRerunModal);
});

async function updateReportTitle(historyId, title) {
  const cleanTitle = String(title || '').trim();
  if (!historyId) throw new Error('没有可改名的报告');
  if (!cleanTitle) throw new Error('报告名称不能为空');
  const payload = JSON.stringify({ id: historyId, title: cleanTitle });
  const attempts = [
    { url: '/api/history-title', options: { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: payload } },
    { url: `/api/history/${encodeURIComponent(historyId)}/title`, options: { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: cleanTitle }) } },
    { url: `/api/history/${encodeURIComponent(historyId)}/title`, options: { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: cleanTitle }) } },
  ];
  let lastError = null;
  for (const attempt of attempts) {
    const resp = await fetch(attempt.url, { ...attempt.options, credentials: 'same-origin', cache: 'no-store' });
    let data = {};
    try { data = await resp.json(); } catch { data = {}; }
    if (resp.ok) return data;
    lastError = data.detail || `${resp.status} ${resp.statusText || ''}`.trim();
    if (resp.status !== 404 && resp.status !== 405) break;
  }
  throw new Error(lastError || '改名失败');
}

function applyRenamedReport(data) {
  const title = data.title || reportTitleFromMarkdown(data.report_md || '');
  if (state.sessionId === data.id) {
    const reportMd = replaceReportTitleInMarkdown(
      state.sessionReport.reportMd || '',
      title,
    );
    state.sessionReport.title = title;
    state.sessionReport.reportNo = data.report_no || state.sessionReport.reportNo || '';
    state.sessionReport.reportMd = reportMd;
  }
  if (state.historyReport.id === data.id) {
    const reportMd = replaceReportTitleInMarkdown(
      state.historyReport.reportMd || '',
      title,
    );
    state.historyReport.title = title;
    state.historyReport.reportNo = data.report_no || state.historyReport.reportNo || '';
    state.historyReport.reportMd = reportMd;
  }
  if ((state.viewMode === 'history' && state.historyId === data.id) || (state.viewMode === 'session' && state.sessionId === data.id)) {
    saveActiveReportUi();
    const reportMd = replaceReportTitleInMarkdown(
      activeReportCtx().reportMd || state.reportMd || '',
      title,
    );
    activeReportCtx().title = title;
    activeReportCtx().reportMd = reportMd;
    state.reportMd = reportMd;
    renderReportWorkspace(reportMd, { preserveQa: true });
  }
}

function startReportTitleEdit() {
  if (reportInteractionBusy()) {
    showToast('当前操作完成后才能修改报告名称', 'info');
    return;
  }
  const titleEl = $('report-title-display');
  const btn = $('btn-report-rename');
  const row = titleEl?.closest('.report-title-row');
  const historyId = btn?.dataset.reportId || activeReportId();
  if (!titleEl || !row || !historyId || row.querySelector('.report-title-edit')) return;

  const oldTitle = titleEl.textContent.trim();
  const input = document.createElement('input');
  input.className = 'report-title-edit';
  input.value = oldTitle;
  input.setAttribute('aria-label', '报告名称');

  const saveBtn = document.createElement('button');
  saveBtn.className = 'btn-title-edit btn-title-edit--save';
  saveBtn.type = 'button';
  saveBtn.textContent = '保存';

  const cancelBtn = document.createElement('button');
  cancelBtn.className = 'btn-title-edit btn-title-edit--cancel';
  cancelBtn.type = 'button';
  cancelBtn.textContent = '取消';

  const finish = () => {
    input.remove();
    saveBtn.remove();
    cancelBtn.remove();
    titleEl.style.display = '';
    btn.style.display = '';
  };

  const save = async () => {
    const nextTitle = input.value.trim();
    if (!nextTitle) { showToast('报告名称不能为空', 'error'); return; }
    saveBtn.disabled = true;
    try {
      const data = await updateReportTitle(historyId, nextTitle);
      finish();
      applyRenamedReport(data);
      showToast('报告名称已更新', 'success');
    } catch (e) {
      saveBtn.disabled = false;
      showToast(`改名失败：${e.message}`, 'error');
    }
  };

  titleEl.style.display = 'none';
  btn.style.display = 'none';
  row.prepend(input);
  row.append(saveBtn, cancelBtn);
  input.focus();
  input.select();
  saveBtn.addEventListener('click', save);
  cancelBtn.addEventListener('click', finish);
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); save(); }
    if (e.key === 'Escape') { e.preventDefault(); finish(); }
  });
}

$('btn-report-rename')?.addEventListener('click', startReportTitleEdit);
$('btn-report-postwrite-review')?.addEventListener('click', () => setPostwriteReviewOpen(true));
document.querySelectorAll('[data-postwrite-review-close]').forEach(el => {
  el.addEventListener('click', () => setPostwriteReviewOpen(false));
});
document.addEventListener('keydown', handlePostwriteReviewKeydown, true);

// ============================================================
// STEP 5: Export + QA
// ============================================================

function downloadReportFile(format, scope = 'body') {
  if (activeReportInteractionBusy()) {
    showToast('当前报告版本准备完成后再导出', 'info');
    return;
  }
  if (!confirmComparisonValidationExport()) return;
  const type = {pdf:'pdf', word:'word', md:'markdown'}[format];
  const id = activeReportId();
  if (!type || !id) { showToast('还没有可导出的报告', 'info'); return; }
  const history = state.viewMode === 'history' ? '-history' : '';
  window.location.href = reportExportUrl(`/api/export/${type}${history}/${encodeURIComponent(id)}`, activeVersionNumber(), scope);
}

// A pending translation belongs to this report and version, even after navigation.
const pendingFeishuEvidence = new Set();

function reportVersionLabel(version) {
  const ctx = state.viewMode === 'history' ? state.historyReport : state.sessionReport;
  return ctx?.versions?.find(item => item.version === version)?.kind === 'manual' ? '手工版' : 'V' + version;
}

function feishuExportTarget() {
  const ctx = state.viewMode === 'history' ? state.historyReport : state.sessionReport;
  return JSON.stringify([state.viewMode, activeReportId(), activeVersionNumber(), ctx?.manualSaveSerial]);
}

function syncFeishuEvidenceControls(busy = activeReportInteractionBusy()) {
  const pending = pendingFeishuEvidence.has(feishuExportTarget());
  $('report-export-label').textContent = pending ? '生成飞书文档…' : '导出';
  $('btn-export-dropdown').ariaBusy = String(pending);
  $('btn-export-feishu-evidence').disabled = busy || pending;
}

// ── 飞书登录状态 + 权限门控 ──
state.feishu = {
  configured: false, logged_in: false, allowed: true, name: '', email: '',
  perms: ['survey', 'interview', 'annotate', 'comment', 'reward'], is_admin: false
};

function applyPermGating() {
  const allowedModes = window.PlatformPermissions.apply(state.feishu);
  $('btn-restart').style.display = currentMode === 'survey' && allowedModes.includes('survey') ? '' : 'none';
  const entry = window.GroupNav?.entry(allowedModes);
  if (entry) { switchMode(entry, {home:true}); return; }
  if (!allowedModes.includes(currentMode)) {
    if (allowedModes.length) switchMode(allowedModes[0]);
    else {
      document.querySelectorAll('main > .panel').forEach(panel => panel.classList.add('panel--hidden'));
      const setting = PlatformPermissions.catalog().flatMap(group => group.children).find(item => item.tab && PlatformPermissions.allowed(item.key));
      if (setting) { openDrawer('settings-drawer'); switchSettingsTab(setting.tab); }
    }
  }
}

async function refreshFeishuStatus() {
  try {
    const r = await fetch('/api/feishu/me');
    state.feishu = await r.json();
  } catch { /* ignore */ }
  const label = $('feishu-login-label');
  if (label) {
    label.textContent = state.feishu.logged_in
      ? `个人中心 · ${state.feishu.name || state.feishu.email || '已登录'}`
      : '登录飞书';
  }
  applyPermGating();
  window.ReportJobs?.syncAccess();
  if (typeof window.syncProfileFromFeishuStatus === 'function') {
    window.syncProfileFromFeishuStatus(state.feishu);
  }
}

// ── 飞书文档导出 ──
function showFeishuConfirmModal(email) {
  return new Promise(resolve => {
    let existing = $('feishu-export-modal');
    if (existing) existing.remove();

    const modal = document.createElement('div');
    modal.id = 'feishu-export-modal';
    modal.style.cssText = 'position:fixed;inset:0;z-index:200;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.5);backdrop-filter:blur(4px);';
    modal.innerHTML = `
      <div style="background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);
                  padding:24px 28px;width:min(400px,90vw);display:flex;flex-direction:column;gap:16px;
                  box-shadow:var(--shadow-lg)">
        <div style="font-size:15px;font-weight:600;color:var(--text)">导出飞书文档</div>
        <div style="font-size:13px;color:var(--text-2);line-height:1.7">
          系统会把当前报告创建为飞书文档（docx），归属于
          <strong style="color:var(--text)">${esc(email)}</strong>，并通过机器人发送文档链接。
        </div>
        <div style="display:flex;gap:8px;justify-content:flex-end">
          <button class="btn btn--ghost" id="feishu-modal-cancel">取消</button>
          <button class="btn btn--primary" id="feishu-modal-confirm">确认生成</button>
        </div>
      </div>`;
    document.body.appendChild(modal);

    const cleanup = (result) => { modal.remove(); resolve(result); };
    $('feishu-modal-cancel').onclick = () => cleanup(false);
    $('feishu-modal-confirm').onclick = () => cleanup(true);
    modal.addEventListener('click', e => { if (e.target === modal) cleanup(false); });
  });
}

async function exportFeishu(scope = 'body') {
  if (state.reportEdit || state.reportVersionLoading || (state.viewMode === 'session' && state.sessionReport.running)) {
    showToast('当前报告版本准备完成后再导出', 'info');
    return;
  }
  if (!confirmComparisonValidationExport()) return;
  if (!state.feishu.configured) {
    showToast('服务端未配置飞书应用', 'error');
    return;
  }
  if (!state.feishu.logged_in) {
    showToast('请先登录飞书（左下角）', 'info');
    window.location.href = `/api/feishu/login?next=${encodeURIComponent(location.pathname)}`;
    return;
  }

  const embedded = scope === 'evidence';
  if (!embedded) {
    const email = state.feishu.email || state.feishu.name || '当前账号';
    const confirmed = await showFeishuConfirmModal(email);
    if (!confirmed) return;
  }

  const exportMode = state.viewMode;
  const exportReportId = activeReportId();
  const exportVersion = activeVersionNumber();
  const versionText = exportVersion ? reportVersionLabel(exportVersion) : '当前报告';
  const target = feishuExportTarget();

  const btn = $('btn-export-feishu');
  const original = btn.innerHTML;
  if (embedded) {
    if (!exportReportId) return showToast('还没有可导出的报告', 'info');
    if (pendingFeishuEvidence.has(target)) return;
    pendingFeishuEvidence.add(target);
    syncFeishuEvidenceControls();
  } else {
    btn.disabled = true;
    btn.textContent = '导出中…';
  }

  const url = exportMode === 'history'
    ? reportExportUrl(`/api/export/feishu-history/${exportReportId}`, exportVersion, scope)
    : reportExportUrl(`/api/export/feishu/${exportReportId}`, exportVersion, scope);
  try {
    const resp = await fetch(url, { method: 'POST' });
    const data = await resp.json();
    if (!resp.ok) {
      if (resp.status === 401) { showToast('飞书登录已过期，请重新登录', 'error'); await refreshFeishuStatus(); }
      throw new Error(data.detail || '生成失败');
    }
    if (embedded && !/^https:\/\//i.test(data?.url)) throw new Error('未收到有效的飞书文档链接，请重试');
    const sameTarget = feishuExportTarget() === target;
    if (sameTarget) showFeishuLink(data.url);
    if (embedded) {
      showToast(`${versionText} 飞书文档已创建${sameTarget ? '，可在「导出」菜单中打开' : ''}`, 'success');
      return;
    }
    try { await navigator.clipboard.writeText(data.url); showToast(`${versionText} 飞书文档已创建，链接已复制，机器人消息已发送`, 'success'); }
    catch { showToast(`${versionText} 飞书文档已创建，机器人消息已发送`, 'success'); }
  } catch (e) {
    showToast(`导出飞书文档失败：${e.message}`, 'error', 10000);
  } finally {
    if (embedded) {
      pendingFeishuEvidence.delete(target);
      syncFeishuEvidenceControls();
    } else {
      btn.disabled = false;
      btn.innerHTML = original;
    }
  }
}

function showFeishuLink(url, label = '查看飞书文档') {
  const oldBox = $('feishu-link-box');
  if (oldBox) oldBox.remove();
  const inline = $('feishu-link-inline');
  if (inline) {
    inline.style.display = '';
    inline.innerHTML = `<a href="${esc(url)}" target="_blank" rel="noopener"
      style="display:flex;align-items:center;gap:6px;padding:6px 14px 8px;font-size:12px;color:var(--accent);text-decoration:none">
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
        <polyline points="14 2 14 8 20 8"/>
      </svg>✓ ${esc(label)} →</a>`;
    activeReportCtx().feishuLinkHtml = inline.innerHTML;
  }
}

function syncReportExportPlacement() {
  const menu = $('export-dropdown-menu');
  if (!menu.classList.contains('open')) return;
  const panel = $('panel-5').getBoundingClientRect();
  const left = Math.max(0, panel.left) + 8;
  const right = Math.min(document.documentElement.clientWidth, panel.right) - 8;
  menu.style.removeProperty('--report-export-shift');
  menu.classList.remove('export-dropdown__menu--align-right',
    'export-dropdown__menu--submenu-right', 'export-dropdown__menu--submenu-inline');

  let bounds = menu.getBoundingClientRect();
  if (bounds.right > right) {
    menu.classList.add('export-dropdown__menu--align-right');
    bounds = menu.getBoundingClientRect();
  }
  const shift = Math.max(left - bounds.left, Math.min(0, right - bounds.right));
  if (shift) menu.style.setProperty('--report-export-shift', shift + 'px');

  const height = Math.max(0, document.documentElement.clientHeight - bounds.top - 8);
  menu.style.setProperty('--report-export-height', height + 'px');
  if (menu.offsetHeight > height) menu.classList.add('export-dropdown__menu--submenu-inline');

  const submenu = menu.querySelector('.report-export-submenu:not([hidden])');
  if (submenu && getComputedStyle(submenu).position === 'absolute') {
    const group = submenu.parentElement.getBoundingClientRect();
    const extra = submenu.offsetWidth - 2;
    if (group.left - extra < left) {
      menu.classList.add(group.right + extra <= right
        ? 'export-dropdown__menu--submenu-right' : 'export-dropdown__menu--submenu-inline');
    }
  }
}

const reportToolbarResizeObserver = new ResizeObserver(() => {
  syncReportExportPlacement();
  syncReportLlmPopoverHeight();
});
reportToolbarResizeObserver.observe($('report-toolbar'));
reportToolbarResizeObserver.observe($('panel-5'));

// Each format owns a submenu, shared by pointer, click and keyboard input.
function setReportExportFormat(format, open = true, focus = false) {
  let firstChoice;
  document.querySelectorAll('[data-export-format]').forEach(group => {
    const selected = open && group.dataset.exportFormat === format;
    const trigger = group.querySelector('[data-export-format-trigger]');
    const submenu = group.querySelector('.report-export-submenu');
    group.classList.toggle('is-open', selected);
    trigger.setAttribute('aria-expanded', String(selected));
    submenu.hidden = !selected;
    if (selected && focus) firstChoice = submenu.querySelector('button');
  });
  if (open && $('btn-export-dropdown').getAttribute('aria-expanded') === 'true') {
    syncReportExportPlacement();
  }
  firstChoice?.focus();
}
function closeReportExportMenu() {
  $('export-dropdown-menu').classList.remove('open');
  $('btn-export-dropdown').setAttribute('aria-expanded', 'false');
  setReportExportFormat('', false);
}

$('btn-export-dropdown').addEventListener('click', event => {
  event.stopPropagation();
  setComparisonValidationModalOpen(false);
  setReportLlmPopoverOpen(false);
  setReportVersionMenuOpen(false);
  const open = !$('export-dropdown-menu').classList.contains('open');
  $('export-dropdown-menu').classList.toggle('open', open);
  $('btn-export-dropdown').setAttribute('aria-expanded', String(open));
  if (open) syncReportExportPlacement();
  else setReportExportFormat('', false);
});
$('btn-export-dropdown').addEventListener('keydown', event => {
  if (event.key !== 'ArrowDown') return;
  event.preventDefault();
  $('export-dropdown-menu').classList.add('open');
  $('btn-export-dropdown').setAttribute('aria-expanded', 'true');
  syncReportExportPlacement();
  $('export-dropdown-menu').querySelector('[data-export-format-trigger]')?.focus();
});
$('export-dropdown-menu').addEventListener('click', event => {
  const trigger = event.target.closest('[data-export-format-trigger]');
  if (trigger) {
    event.stopPropagation();
    setReportExportFormat(trigger.dataset.exportFormatTrigger, true);
    return;
  }
  const choice = event.target.closest('[data-report-export]');
  if (!choice || choice.disabled) return;
  const format = choice.dataset.reportExport, scope = choice.dataset.exportScope;
  closeReportExportMenu();
  if (format === 'feishu') exportFeishu(scope);
  else downloadReportFile(format, scope);
});
document.querySelectorAll('[data-export-format]').forEach(group => group.addEventListener('pointerenter', event => {
  if (event.pointerType === 'touch') return;
  setReportExportFormat(group.dataset.exportFormat);
}));
$('export-dropdown-menu').addEventListener('keydown', event => {
  const trigger = event.target.closest('[data-export-format-trigger]');
  const choice = event.target.closest('[data-report-export]');
  if (event.key === 'Escape') {
    event.preventDefault(); closeReportExportMenu(); $('btn-export-dropdown').focus();
  } else if (trigger && event.key === 'ArrowRight') {
    event.preventDefault(); setReportExportFormat(trigger.dataset.exportFormatTrigger, true, true);
  } else if (choice && event.key === 'ArrowLeft') {
    event.preventDefault();
    const owner = choice.closest('[data-export-format]');
    setReportExportFormat('', false); owner.querySelector('[data-export-format-trigger]').focus();
  } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault();
    const items = choice
      ? [...choice.closest('.report-export-submenu').querySelectorAll('button')]
      : [...$('export-dropdown-menu').querySelectorAll('[data-export-format-trigger], #feishu-link-inline a')];
    const next = (items.indexOf(event.target) + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
    items[next]?.focus();
  }
});
document.addEventListener('click', event => {
  if (!$('export-dropdown').contains(event.target)) closeReportExportMenu();
});

$('btn-qa-send').addEventListener('click', () => sendQA());
const qaDefaultPlaceholder = $('qa-input').placeholder;
const qaDraft = { target: '', files: [] };
const qaFileTypes = {
  image: { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp' },
  table: { csv: 'text/csv', xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' },
};

function qaTarget() {
  return JSON.stringify([state.viewMode, activeReportId(), activeVersionNumber()]);
}

// Keep File objects in the composer only. Never put previews or encoded bytes in report state.
function qaAttachmentLabels(attachments) {
  return attachments.filter(a => a && ['image', 'table'].includes(a.kind)).map(a => ({
    kind: a.kind, name: String(a.name || ''),
    ...(Array.isArray(a.columns) ? { columns: a.columns.map(String) } : {}),
  }));
}

function resetQAAttachments() {
  qaDraft.files.forEach(item => { if (item.preview) URL.revokeObjectURL(item.preview); });
  qaDraft.files = [];
  qaDraft.target = qaTarget();
  $('qa-attachments').replaceChildren();
}

function renderQAAttachments(container, files, draft = false) {
  container.replaceChildren();
  for (const item of files) {
    const image = item.kind === 'image';
    const card = document.createElement('div');
    card.className = 'qa-attachment';
    const thumb = document.createElement(item.preview ? 'img' : 'span');
    thumb.className = 'qa-attachment-thumb' + (image ? '' : ' is-table');
    if (item.preview) {
      thumb.src = item.preview;
      thumb.alt = '';
    } else {
      thumb.textContent = image ? '图' : '表';
    }
    const label = document.createElement('span');
    label.className = 'qa-attachment-name';
    label.textContent = item.name;
    card.title = [item.name, image ? '仅本轮识图' : item.columns?.join(' / ')].filter(Boolean).join(' · ');
    card.append(thumb, label);
    if (draft) {
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'qa-attachment-remove';
      remove.textContent = '×';
      remove.title = '移除 ' + item.name;
      remove.setAttribute('aria-label', remove.title);
      remove.onclick = () => {
        if (item.preview) URL.revokeObjectURL(item.preview);
        qaDraft.files = qaDraft.files.filter(entry => entry !== item);
        card.remove();
        $('qa-input').focus();
      };
      card.append(remove);
    }
    container.append(card);
  }
}

function addQAFileDrafts(kind, files) {
  applyQAAvailability();
  if ($('btn-qa-send').disabled) return;
  const image = kind === 'image';
  for (const file of files) {
    const ext = file.name.split('.').pop().toLowerCase();
    const mime = Object.hasOwn(qaFileTypes[kind], ext) && qaFileTypes[kind][ext];
    if (!mime || (image && file.type && file.type !== mime)) {
      showToast(image ? '请选择 PNG、JPG 或 WebP 图片' : '请选择 XLSX 或 CSV 表格模板', 'error');
      continue;
    }
    if (!file.size || file.size > 5 * 1024 * 1024) {
      showToast('附件不能为空，单个文件最多 5 MB', 'error');
      continue;
    }
    if (qaDraft.files.filter(item => item.kind === kind).length >= (image ? 3 : 1)) {
      showToast(image ? '每次追问最多添加 3 张图片' : '每次追问最多添加 1 个表格模板', 'error');
      break;
    }
    qaDraft.files.push({ kind, file, name: file.name, mime_type: mime, preview: image ? URL.createObjectURL(file) : '' });
  }
  renderQAAttachments($('qa-attachments'), qaDraft.files, true);
  $('qa-input').focus();
}

function readQAAttachment({ file, name, kind, mime_type }) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ kind, name, mime_type, data_base64: reader.result.split(',')[1] });
    reader.onerror = reader.onabort = () => reject(new Error('无法读取附件，请重新选择文件'));
    reader.readAsDataURL(file);
  });
}

for (const kind of ['image', 'table']) {
  const picker = $('qa-' + kind + '-input');
  $('qa-add-' + kind).onclick = () => picker.click();
  picker.onchange = () => {
    addQAFileDrafts(kind, picker.files);
    picker.value = '';
  };
}

$('qa-input').addEventListener('paste', e => {
  const images = Array.from(e.clipboardData?.files || []).filter(file => file.type.startsWith('image/'));
  if (!images.length) return;
  e.preventDefault();
  addQAFileDrafts('image', images);
});

$('qa-input').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); sendQA(); }
});

function renderQAClarify(bubble, card) {
  // Server-supplied labels and user notes are always plain text, never HTML.
  const add = (parent, tag, className, text) => {
    const node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    parent.append(node);
    return node;
  };
  const target = qaTarget();
  const locked = card.status !== 'pending';
  bubble.replaceChildren();
  const root = add(bubble, 'section', 'qa-clarify' + (locked ? ' is-resolved' : ''));
  root.dataset.clarifyId = card.clarify_id;
  const head = add(root, 'div', 'qa-clarify__head');
  add(head, 'span', 'qa-clarify__title', card.title);
  if (locked) add(head, 'span', 'qa-clarify__badge is-confirmed', '已确认');
  const blocks = card.questions.map((question, i) => {
    const block = add(root, 'div', 'qa-clarify__block');
    block.setAttribute('role', 'group');
    block.setAttribute('aria-label', question.title);
    const heading = add(block, 'div', 'qa-clarify__question');
    if (card.questions.length > 1) add(heading, 'span', 'qa-clarify__num', String(i + 1));
    add(heading, 'span', '', question.title);
    add(heading, 'span', 'qa-clarify__kind', question.multi ? '多选' : '单选');
    const saved = card.selected_answers?.find(a => a.question_id === question.id);
    const recommended = question.options.filter(o => o.recommended);
    const defaults = question.multi ? recommended : recommended.slice(0, 1);
    const selected = locked ? (saved?.option_ids || []) : defaults.map(o => o.id);
    const choices = question.options.map(option => {
      const label = add(block, 'label', 'qa-clarify__option');
      const input = add(label, 'input', 'qa-clarify__choice');
      input.type = question.multi ? 'checkbox' : 'radio';
      input.name = 'qa-clarify-' + card.clarify_id + '-' + i;
      input.value = option.id;
      input.checked = selected.includes(option.id);
      input.disabled = locked;
      const body = add(label, 'span', 'qa-clarify__option-body');
      const title = add(body, 'span', 'qa-clarify__label', option.label);
      if (option.recommended) add(title, 'span', 'qa-clarify__badge', '推荐');
      if (option.desc) add(body, 'span', 'qa-clarify__desc', option.desc);
      return input;
    });
    if (locked) {
      if (saved?.custom_text) add(block, 'div', 'qa-clarify__note', '补充说明：' + saved.custom_text);
      return;
    }
    const custom = add(block, 'div', 'qa-clarify__custom');
    const note = add(custom, 'input', 'qa-clarify__input');
    note.type = 'text';
    note.maxLength = 500;
    note.placeholder = '其他 / 补充说明（可选）…';
    note.setAttribute('aria-label', question.title + ' · 补充说明');
    // A selected radio cannot be deselected natively. A free-form answer can stand alone.
    if (!question.multi) {
      const clear = add(custom, 'button', 'qa-clarify__clear', '仅用补充');
      clear.type = 'button';
      clear.hidden = true;
      clear.onclick = () => {
        choices.forEach(input => { input.checked = false; });
        clear.hidden = true;
        note.focus();
      };
      block.oninput = () => { clear.hidden = !note.value.trim() || !choices.some(input => input.checked); };
    }
    return { question, choices, note };
  });
  if (locked) return;
  const error = add(root, 'div', 'qa-clarify__error');
  error.setAttribute('role', 'alert');
  const foot = add(root, 'div', 'qa-clarify__foot');
  add(foot, 'span', '', card.keep_template || '确认后将按所选口径继续处理');
  const submit = add(foot, 'button', 'qa-clarify__submit', '确认并继续');
  submit.type = 'button';
  submit.onclick = () => {
    if (state.qaLoading || target !== qaTarget() || !root.isConnected) return;
    const answers = blocks.map(({ question, choices, note }) => ({
      question_id: question.id,
      option_ids: choices.filter(input => input.checked).map(input => input.value),
      custom_text: note.value.trim(),
    }));
    const missing = answers.findIndex(a => !a.option_ids.length && !a.custom_text);
    if (missing >= 0) {
      error.textContent = '请为第 ' + (missing + 1) + ' 题选择选项或填写补充说明';
      blocks[missing].choices[0].focus();
      return;
    }
    error.textContent = '';
    sendQA({ clarify_id: card.clarify_id, answers }, bubble);
  };
}

async function sendQA(clarifyReply = null, cardBubble = null) {
  applyQAAvailability();
  if ($('btn-qa-send').disabled) return;
  const input = $('qa-input');
  const question = clarifyReply ? '' : input.value.trim();
  if (!clarifyReply && !question) {
    input.focus();
    if (qaDraft.files.length) showToast('请写下想按模板整理的题目或要求');
    return;
  }

  const target = qaTarget();
  const qaCtx = activeReportCtx();
  const responseIndex = (qaCtx.qaMessages?.length || 0) + (clarifyReply ? 0 : 1);
  const reportId = activeReportId();
  const version = activeVersionNumber(qaCtx);
  const history = state.viewMode === 'history';
  const files = clarifyReply ? [] : qaDraft.files;
  let labels = qaAttachmentLabels(files);
  let scope = '';
  let meta;
  let clarify;
  let pendingRender;
  const sameReport = () => qaTarget() === target && qaCtx === activeReportCtx();
  state.qaLoading = true;
  if (!clarifyReply) input.value = '';
  applyQAAvailability();
  updateReportVersionUi();
  const userBubble = clarifyReply ? null : appendQABubble('user', question, false, null, null, { attachments: labels });
  const reply = appendQABubble('ai', null, true);
  const progress = document.createElement('div');
  progress.className = 'qa-progress';
  progress.setAttribute('role', 'status');
  progress.innerHTML = '<div><span></span><strong></strong></div><progress max="100"></progress>';
  $('qa-messages').insertBefore(progress, reply.parentElement);
  const showProgress = (message, percent) => {
    const value = Math.max(0, Math.min(100, Math.round(Number(percent) || 0)));
    progress.querySelector('span').textContent = message || '正在处理追问…';
    progress.querySelector('strong').textContent = value + '%';
    progress.querySelector('progress').value = value;
  };
  showProgress(clarifyReply ? '正在按你确认的口径继续处理…' : files.length ? '正在读取附件…' : '正在准备报告内容…', 0);
  $('qa-messages').scrollTop = $('qa-messages').scrollHeight;

  try {
    const body = history ? { history_id: reportId, question, version } : { session_id: reportId, question, version };
    if (clarifyReply) body.clarify_reply = clarifyReply;
    if (files.length) body.attachments = await Promise.all(files.map(readQAAttachment));
    if (!sameReport()) return;
    let answer = '';
    let done = false;
    await consumeSSEPost(history ? '/api/history-qa' : '/api/qa', body, ev => {
      if (!sameReport()) return;
      if (ev.type === 'qa_scope') {
        scope = ev.message;
        showProgress(scope, 0);
      }
      if (ev.type === 'qa_progress') showProgress(ev.message, ev.percent);
      if (ev.type === 'qa_meta') meta = ev.qa_meta || ev;
      if (ev.type === 'qa_clarify') clarify = ev.qa_clarify;
      if (ev.type === 'chunk') {
        answer += ev.content;
        // Large evidence lists can arrive as hundreds of chunks in one read.
        pendingRender ??= requestAnimationFrame(() => {
          pendingRender = null;
          if (done || !sameReport()) return;
          renderQAMarkdown(reply, answer);
          reply.scrollIntoView({ block: 'nearest' });
        });
      }
      if (ev.type !== 'qa_done') return;
      clarify = ev.qa_clarify || clarify;
      answer = ev.answer || clarify?.title || answer;
      if (!answer.trim()) throw new Error('未收到回答，请重试');
      if (ev.qa_meta?.badges?.length) meta = ev.qa_meta;
      if (!meta?.badges?.length && scope) meta = { badges: [scope] };
      if (files.length && Array.isArray(ev.attachments) && ev.attachments.length) {
        labels = qaAttachmentLabels(ev.attachments);
        renderQAAttachments(userBubble.querySelector('.qa-attachments'), labels);
      }
      let messages = qaCtx.qaMessages || [];
      if (clarifyReply) {
        const resolved = ev.resolved_clarify;
        if (resolved?.clarify_id !== clarifyReply.clarify_id || resolved.status !== 'resolved') {
          throw new Error('未收到确认结果，请重新打开当前版本核对');
        }
        messages = messages.map(m => m.qa_clarify?.clarify_id === resolved.clarify_id
          ? { ...m, qa_clarify: resolved } : m);
        renderQAClarify(cardBubble, resolved);
      } else {
        messages = [...messages, { role: 'user', content: question, attachments: labels }];
      }
      if (clarify) renderQAClarify(reply, clarify);
      else renderQABubbleAnswer(reply, answer, ev.charts, responseIndex, meta);
      qaCtx.qaMessages = normalizeQAMessages([...messages,
        { role: 'ai', content: answer, charts: ev.charts, qa_meta: meta, qa_clarify: clarify },
      ]);
      done = true;
      showProgress('已完成', 100);
      progress.classList.add('is-complete');
      setTimeout(() => progress.remove(), 300);
      if (!clarifyReply) resetQAAttachments();
      reply.scrollIntoView({ block: clarify || answer.length > 400 ? 'start' : 'nearest' });
    });
    if (!done && sameReport()) throw new Error('连接已中断，未收到完整回答，请重试');
  } catch (e) {
    progress.remove();
    if (!sameReport()) return;
    if (!clarifyReply && !input.value) input.value = question;
    if (String(e.message || '').includes('请先登录飞书')) {
      await refreshFeishuStatus();
      const loginUrl = (state.feishu && state.feishu.login_url) || '/api/feishu/login?next=' + encodeURIComponent(location.pathname);
      reply.innerHTML = '飞书登录态已失效，请<a href="' + esc(loginUrl) + '" style="color:var(--accent)">重新登录</a>后再追问';
      showToast('飞书登录态已失效，请重新登录', 'error', 8000);
    } else {
      const reason = files.length && String(e.message).includes('[object Object]')
        ? '请检查附件的文件类型、内容和大小后重试' : e.message;
      const error = cardBubble?.querySelector('.qa-clarify__error');
      if (error) reply.parentElement.remove();
      const message = '追问失败：' + reason;
      (error || reply).textContent = message;
      if (error) error.scrollIntoView({ block: 'nearest' });
      showToast(message, 'error');
    }
  } finally {
    if (pendingRender != null) cancelAnimationFrame(pendingRender);
    state.qaLoading = false;
    if (sameReport()) saveActiveReportUi();
    applyQAAvailability();
    updateReportVersionUi();
    if (sameReport()) {
      const focus = reply.querySelector('.qa-clarify__choice') || cardBubble?.querySelector('.qa-clarify__submit');
      (focus || input).focus({ preventScroll: true });
    }
  }
}

// A player's original answer or a template heading can contain HTML. Keep only Markdown
// formatting and explicit line breaks, even while receiving a partial response.
function renderQAMarkdown(bubble, text) {
  try {
    const renderer = new marked.Renderer();
    renderer.html = token => {
      const raw = token.text ?? token;
      return /^<br\s*\/?>$/i.test(raw) ? '<br>' : esc(raw);
    };
    renderer.link = (token, title, label) => esc(token.text ?? label ?? '');
    renderer.image = renderer.link;
    bubble.innerHTML = marked.parse(text, { renderer, gfm: true, breaks: true });
  } catch {
    bubble.textContent = text;
  }
}

function qaTableClipboard(tables) {
  const html = [];
  const plain = [];
  for (const table of tables) {
    const rows = Array.from(table.rows, row => Array.from(row.cells, cell => {
      const copy = cell.cloneNode(true);
      copy.querySelectorAll('br').forEach(br => br.replaceWith(' '));
      const value = copy.textContent.replace(/[\r\n\t]+/g, ' ').trim();
      // Pasting untrusted verbatim answers must not execute spreadsheet formulas.
      return /^[=+\-@＝＋－＠]/.test(value) ? "'" + value : value;
    }));
    plain.push(rows.map(row => row.join('\t')).join('\n'));
    html.push('<table>' + rows.map((row, i) => {
      const tag = i ? 'td' : 'th';
      return '<tr>' + row.map(value => '<' + tag + '>' + esc(value) + '</' + tag + '>').join('') + '</tr>';
    }).join('') + '</table>');
  }
  return { text: plain.join('\n\n'), html: html.join('<br>') };
}

async function copyQAContent(text, tables) {
  const payload = tables ? qaTableClipboard(tables) : { text };
  try {
    if (payload.html && window.ClipboardItem && navigator.clipboard?.write) {
      await navigator.clipboard.write([new ClipboardItem({
        'text/plain': new Blob([payload.text], { type: 'text/plain' }),
        'text/html': new Blob([payload.html], { type: 'text/html' }),
      })]);
    } else if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(payload.text);
    } else {
      const temp = document.createElement('textarea');
      temp.value = payload.text;
      temp.style.cssText = 'position:fixed;opacity:0;top:0';
      document.body.append(temp);
      try {
        temp.select();
        if (!document.execCommand('copy')) throw new Error();
      } finally { temp.remove(); }
    }
    showToast(tables ? '已复制表格，可粘贴至飞书或 Excel' : '已复制 Markdown', 'success');
  } catch {
    showToast('复制失败，请检查浏览器剪贴板权限或手动复制', 'error');
  }
}

function renderQABubbleAnswer(bubble, text, charts, index, meta) {
  renderQAMarkdown(bubble, text || '');
  const tables = Array.from(bubble.querySelectorAll('table'));
  if (tables.length) {
    const ctx = activeReportCtx();
    for (const table of tables) {
      const scroll = document.createElement('div');
      scroll.className = 'report-table-scroll';
      table.replaceWith(scroll);
      scroll.append(table);
    }
    window.ReportCharts?.enhance(bubble, {
      mode: ctx.mode,
      selectedVersion: activeVersionNumber(ctx),
      reportCharts: charts,
      qaMessageIndex: index,
    }, activeReportId());
    bubble.classList.toggle('qa-message__bubble--charted', Boolean(bubble.querySelector('.report-chart-block')));
  }
  if (Array.isArray(meta?.badges) && meta.badges.length) {
    const badges = document.createElement('div');
    badges.className = 'qa-meta';
    meta.badges.forEach(label => {
      const badge = document.createElement('span');
      badge.textContent = label;
      badges.append(badge);
    });
    bubble.prepend(badges);
  }
  const actions = document.createElement('div');
  actions.className = 'qa-actions';
  const addCopy = (label, data) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'qa-tool';
    button.textContent = label;
    button.onclick = () => copyQAContent(text, data);
    actions.append(button);
  };
  addCopy('复制 Markdown');
  if (tables.length) addCopy('复制表格', tables);
  bubble.append(actions);
}

function appendQABubble(role, text, isTyping = false, charts, index, message = {}) {
  const container = $('qa-messages');
  const msgDiv = document.createElement('div');
  msgDiv.className = 'qa-message qa-message--' + role;
  msgDiv.setAttribute('aria-label', role === 'user' ? '我的追问' : 'AI 回答');
  const bubble = document.createElement('div');
  bubble.className = 'qa-message__bubble';

  if (isTyping) {
    bubble.innerHTML = '<div class="typing-indicator"><span></span><span></span><span></span></div>';
  } else if (role === 'user') {
    bubble.textContent = text;
    if (message.attachments?.length) {
      const labels = document.createElement('div');
      labels.className = 'qa-attachments';
      renderQAAttachments(labels, message.attachments);
      bubble.append(labels);
    }
  }

  msgDiv.appendChild(bubble);
  container.appendChild(msgDiv);
  if (!isTyping && role !== 'user') {
    if (message.qa_clarify) renderQAClarify(bubble, message.qa_clarify);
    else renderQABubbleAnswer(bubble, text, charts, index, message.qa_meta);
  }
  container.scrollTop = container.scrollHeight;
  if (!isTyping) updateQaBadge();
  return bubble;
}

async function requestReportStop(progress) {
  try {
    const response = await fetch(`/api/report/${state.sessionId}/cancel`, {method: 'POST'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || '停止失败');
    if (data.cancelled === false) throw new Error('服务端未找到正在运行的生成任务，请等待本轮结果');
  } catch (error) {
    if (state.sessionReport.generationProgress !== progress || progress.endedAt) return;
    progress.stopRequested = false;
    renderReportGeneration(progress);
    showToast(error.message, 'error');
  }
}

$('btn-report-cancel').addEventListener('click', () => {
  if (window.ReportJobs?.watching()) {
    window.ReportJobs.cancelWatched();
    return;
  }
  const progress = state.sessionReport.generationProgress;
  if (!state.sessionReport.running || progress.stopRequested) return;
  progress.stopRequested = true;
  renderReportGeneration(progress);
  if (progress.streamOpened) requestReportStop(progress);
});

$('btn-report-regenerate').addEventListener('click',async()=>{
  if(reportInteractionBusy())return;
  const ctx=activeReportCtx();
  if(ctx.reportMode==='quick' && !await ensureQuickRegenerationAllowed())return;
  if(state.viewMode==='history' && !ctx.reportAudit){showToast('请重新上传同一份数据，从重复报告入口生成新版本。','info');return;}
  $('report-regenerate-base').textContent=`沿用 ${reportVersionLabel(activeVersionNumber())} 的题目、背景与报告方式（${reportModeLabel(ctx.reportMode)}），重新生成整份报告。已有版本保留。`;
  $('report-regenerate-instruction').value='';$('report-regenerate-dialog').showModal();
});
$('report-regenerate-close').addEventListener('click',()=>{$('report-regenerate-dialog').close();});
$('report-regenerate-start').addEventListener('click',()=>{
  const options={regenerate:true,baseVersion:activeVersionNumber(),instruction:$('report-regenerate-instruction').value.trim(),...(state.viewMode==='history'?{historyId:state.historyId}:{})};
  $('report-regenerate-dialog').close();runStats(options);
});

// In-place editing of the selected saved version.
function beginReportEdit() {
  updateReportActionAvailability();
  const button = $('btn-report-edit');
  if (button.disabled || button.hidden || state.reportEdit) return;
  if (document.querySelector('#report-toolbar .report-title-edit')) {
    showToast('请先完成报告改名', 'info');
    return;
  }
  const ctx = activeReportCtx();
  const surface = $('report-edit-surface');
  const toolbar = $('report-edit-toolbar');
  const scrollTop = surface.parentElement.scrollTop;
  setPostwriteReviewOpen(false, {restoreFocus: false});
  setComparisonValidationModalOpen(false);
  closeReportExportMenu();
  setReportVersionMenuOpen(false);
  setReportLlmPopoverOpen(false);
  window.QuickReportSources?.mount($('report-content'), null);
  toolbar.hidden = surface.hidden = false;
  $('report-content').hidden = true;
  $('report-pane-report').classList.add('is-editing');
  state.reportEdit = {
    ctx, id: activeReportId(), view: state.viewMode, version: activeVersionNumber(ctx),
    editor: window.ReportEditor.mount(surface, toolbar, ctx.reportMd),
    saving: false,
  };
  surface.parentElement.scrollTop = scrollTop;
  buildTOC();
  updateReportVersionUi();
  applyQAAvailability();
}

function finishReportEdit() {
  state.reportEdit.editor.destroy();
  state.reportEdit = null;
  const surface = $('report-edit-surface');
  const toolbar = $('report-edit-toolbar');
  toolbar.inert = surface.inert = false;
  toolbar.hidden = surface.hidden = true;
  surface.replaceChildren();
  $('btn-report-edit-save').textContent = '保存为手工版';
  $('report-content').hidden = false;
  $('report-pane-report').classList.remove('is-editing');
  renderReportWorkspace(activeReportCtx().reportMd);
}

function discardReportEdit() {
  const edit = state.reportEdit;
  if (!edit) return true;
  if (edit.saving) return false;
  if (edit.editor.dirty() && !window.confirm('正文有未保存的修改，确定放弃本次编辑吗？')) return false;
  finishReportEdit();
  return true;
}

function applySavedManualReport(ctx, data) {
  ctx.manualSaveSerial = (ctx.manualSaveSerial || 0) + 1;
  ctx.reportMd = data.report_md;
  ctx.title = data.title || reportTitleFromMarkdown(data.report_md);
  ctx.comparisonValidation = {};
  ctx.qaMessages = normalizeQAMessages(data.qa_messages);
  ctx.qaHtml = ctx.feishuLinkHtml = '';
  syncReportVersionMeta(ctx, {
    ...data, report_audit: null, report_llm_usage: null,
    input_snapshot: data.report_engine ? {report_engine: data.report_engine} : null,
    report_duration_seconds: null, report_completed_at: '',
  });
}

async function saveReportEdit() {
  const edit = state.reportEdit;
  if (!edit || edit.saving) return;
  const report_md = edit.editor.markdown();
  if (!report_md.trim()) return showToast('正文不能为空，请填写后再保存', 'error');
  const surface = $('report-edit-surface');
  const toolbar = $('report-edit-toolbar');
  edit.saving = toolbar.inert = surface.inert = true;
  $('btn-report-edit-save').textContent = '正在保存…';
  updateReportVersionUi();
  const family = edit.view === 'history' ? 'history' : 'report';
  let data;
  try {
    const resp = await fetch(`/api/${family}/${encodeURIComponent(edit.id)}/manual-edit`, {
      method: 'PUT', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({report_md, base_version: edit.version}),
    });
    data = await resp.json().catch(() => ({}));
    if (!resp.ok || data.kind !== 'manual' || !data.version || !data.report_md) {
      throw new Error(typeof data.detail === 'string' ? data.detail : '未收到保存结果，请重试');
    }
  } catch (error) {
    edit.saving = toolbar.inert = surface.inert = false;
    $('btn-report-edit-save').textContent = '保存为手工版';
    updateReportVersionUi();
    surface.focus({preventScroll: true});
    showToast(`保存未完成，修改已留在编辑区。${error.message}`, 'error', 8000);
    return;
  }
  if (state.reportEdit !== edit) return;
  applySavedManualReport(edit.ctx, data);
  // Keep the other view's explicit selection. Refresh its body only if it
  // already displayed the same editable slot.
  const peer = edit.view === 'session' ? state.historyReport : state.sessionReport;
  const linkedId = edit.view === 'session' ? peer.id : peer.partialRerunHistoryId || state.sessionId;
  if (data.history_id && linkedId === data.history_id && peer.reportMd) {
    if (activeVersionNumber(peer) === data.version) applySavedManualReport(peer, data);
    else {
      peer.versions = normalizeReportVersions(data.versions);
      peer.activeVersion = data.version;
    }
  }
  finishReportEdit();
  showToast('手工版已保存，机器版及其核验记录已保留', 'success');
}

$('btn-report-edit')?.addEventListener('click', beginReportEdit);
$('btn-report-edit-discard')?.addEventListener('click', discardReportEdit);
$('btn-report-edit-save')?.addEventListener('click', saveReportEdit);
$('report-edit-surface')?.addEventListener('input', buildTOCDebounced);
window.addEventListener('beforeunload', event => {
  if (state.reportEdit?.saving || state.reportEdit?.editor.dirty()) {
    event.preventDefault();
    event.returnValue = '';
  }
});
document.addEventListener('click', event => {
  if (!state.reportEdit || !event.target.closest(
    '[data-survey-step], #report-breadcrumb [data-step], [id^="nav-header-"]:not(#nav-header-settings), [data-job-action="watch"], [data-job-action="open"], #btn-report-job-new-analysis'
  )) return;
  if (!discardReportEdit()) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }
}, true);

// Let marked identify blocks (including fenced/indented code), then use the
// editor's pairs for emphasis adjacent to Chinese punctuation and *** runs.
function manualPreviewHtml(markdown) {
  const tokens = marked.lexer(markdown);
  function formatLine(text) {
    let source = '', offset = 0;
    for (const token of window.ReportEditor.inlineTokens(text)) {
      if (!/^[*~_]/.test(token.raw)) continue;
      source += text.slice(offset, token.index) + token.markup;
      offset = token.index + token.raw.length;
    }
    return source + text.slice(offset);
  }
  function format(fragment) {
    const text = fragment.text;
    if (!fragment.tokens || !text || !/[*~_]/.test(text)) return;
    const source = text.split('\n').map(formatLine).join('\n');
    if (source !== text) fragment.tokens = marked.Lexer.lexInline(source);
  }
  marked.walkTokens(tokens, token => {
    if (['paragraph', 'heading', 'text'].includes(token.type)) format(token);
    if (token.type === 'table') {
      token.header.forEach(format);
      token.rows.forEach(row => row.forEach(format));
    }
  });
  return marked.parser(tokens);
}

// External links share the same safe protocols in generated and edited reports.
function secureReportLinks(content) {
  for (const link of content.querySelectorAll('a')) {
    const href = link.getAttribute('href') || '';
    for (const attr of [...link.attributes]) {
      if (/^on/i.test(attr.name)) link.removeAttribute(attr.name);
    }
    if (/^https?:\/\//i.test(href)) {
      try {
        if (!new URL(href).hostname) throw new Error('missing host');
        link.setAttribute('target', '_blank');
        link.setAttribute('rel', 'noopener noreferrer');
        continue;
      } catch { /* Render malformed URLs as inert text. */ }
    }
    if (!href.startsWith('#')) link.removeAttribute('href');
  }
}

// Treat Markdown submitted through the save API as untrusted, even when the
// original edit did not go through the plain-text clipboard handler.
function renderManualBody(content, html) {
  const template = document.createElement('template');
  template.innerHTML = html;
  const allowed = new Set('P DIV SPAN H1 H2 H3 H4 H5 H6 B STRONG I EM U DEL S BR HR OL UL LI BLOCKQUOTE TABLE THEAD TBODY TR TH TD CODE PRE SUP SUB A'.split(' '));
  for (const node of template.content.querySelectorAll('*')) {
    if (!allowed.has(node.tagName)) {
      node.remove();
      continue;
    }
    for (const attr of [...node.attributes]) {
      if (node.tagName === 'A' && attr.name === 'href' && /^https?:\/\//i.test(attr.value)) continue;
      if (node.tagName === 'SPAN' && window.ReportEditor.isColor(attr.name, attr.value)) continue;
      if (['TD', 'TH'].includes(node.tagName) && attr.name === 'align' && /^(center|left|right)$/.test(attr.value)) continue;
      if (node.tagName === 'OL' && attr.name === 'start' && /^\d+$/.test(attr.value)) continue;
      node.removeAttribute(attr.name);
    }
  }
  content.replaceChildren(template.content);
}
