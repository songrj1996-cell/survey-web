// ============================================================
// Restart
// ============================================================

$('btn-restart').addEventListener('click', () => {
  if (typeof surveyEntryBusy === 'function' && surveyEntryBusy()) {
    showToast('当前上传或分析设置正在处理，请稍候', 'info');
    return;
  }
  if (reportInteractionBusy()) {
    showToast('当前报告操作尚未完成，请稍候再重新开始', 'info', 5000);
    return;
  }
  if (!confirm('确定要重新开始吗？当前会话数据将被清除。')) return;
  if (currentMode === 'comment') {
    cmReset();
    showToast('已重置，请重新上传文件', 'info');
    return;
  }
  if (currentMode === 'reward') {
    rrReset();
    showToast('已重置，请重新上传奖励 Excel', 'info');
    return;
  }
  if (currentMode === 'interview') {
    ivReset();
    showToast('已重置，请重新上传文件', 'info');
    return;
  }
  resetSurveyAnalysis();
  showToast('已重置，请重新上传文件', 'info');
});

function resetSurveyAnalysis() {
  window.ReportJobs?.detach();
  if (typeof saveContextDraft === 'function') saveContextDraft();
  state.sessionId = null;
  state.columns = null;
  state.planData = null;
  state.reportMd = null;
  state.qaLoading = false;
  state.reportVersionLoading = false;
  state.viewMode = 'session';
  state.historyId = null;
  state.sessionReport = {
    id: null,
    reportMd: null,
    title: '',
    reportNo: '',
    version: null,
    versions: [],
    activeVersion: null,
    selectedVersion: null,
    nextVersion: null,
    maxVersions: 5,
    canGenerateVersion: true,
    versionInstructions: {},
    qaHtml: '',
    qaMessages: [],
    feishuLinkHtml: '',
    running: false,
    stream: '',
    pendingVersionRequest: null,
    generatingVersion: null,
    lastVersionInstruction: '',
  };
  state.historyReport = {
    id: null,
    reportMd: null,
    title: '',
    reportNo: '',
    version: null,
    versions: [],
    activeVersion: null,
    selectedVersion: null,
    nextVersion: null,
    maxVersions: 5,
    canGenerateVersion: false,
    analystConvId: null,
    qaHtml: '',
    qaMessages: [],
    feishuLinkHtml: '',
    planData: null,
  };
  resetUploadZone();
  clearPlanInput();
  $('qa-input').disabled = false;
  $('btn-qa-send').disabled = false;
  // 回到统一上传入口
  state.mode = null;
  goStep(1);
}

// Questionnaire imports are managed by survey-entry.js.

// ── UI 文案初始化 ──
async function initUiTexts() {
  try {
    const resp = await fetch('/api/ui-texts');
    if (!resp.ok) return;
    const texts = await resp.json();
    Object.entries(texts).forEach(([key, item]) => {
      const el = document.querySelector(`[data-uitext="${key}"]`);
      if (el) el.textContent = item.current;
    });
  } catch { }
}

// ── Init ──
goStep(1);
refreshFeishuStatus();
initUiTexts();

// ============================================================
// 模式切换（问卷分析 ↔ 数据标注）
// ============================================================

const surveyPanels = panels;            // panel-1 ~ panel-5
const annPanelIds = [1, 2, 3, 4, 5, 6];
const annPanels = annPanelIds.map(n => $(`ann-panel-${n}`));

const cmPanels = [1, 2, 3].map(n => $(`cm-panel-${n}`));
const rrPanels = [1, 2, 3, 4].map(n => $(`rr-panel-${n}`));

let currentMode = 'survey'; // 'survey' | 'interview' | 'annotate' | 'comment' | 'reward'

async function switchMode(mode, {home=false,rewardBatchId=null,fromSurveyNav=false}={}) {
  const leavingPage=mode!==currentMode||home||Boolean(rewardBatchId);
  if (leavingPage && window.rosterHasDraft?.() && !await window.rosterMayLeave()) return;
  if (leavingPage && window.groupWorkflowHasDraft?.() && !await window.groupWorkflowMayLeave()) return;
  if (window.membersHasDraft?.() && !await window.membersMayLeave()) return;
  if (window.PlatformPermissions && state.feishu.feature_catalog && !PlatformPermissions.allowed(mode)) return;
  if (currentMode === 'survey' && mode !== 'survey' && reportInteractionBusy()) {
    showToast('当前报告操作尚未完成，请稍候再切换功能', 'info', 5000);
    return;
  }
  if (leavingPage) window.ReportJobs?.detach();
  currentMode = mode;
  const isSurvey = mode === 'survey';
  const isInterview = mode === 'interview';
  const isAnnotate = mode === 'annotate';
  const isComment = mode === 'comment';
  const isReward = mode === 'reward';

  // 一级导航激活状态
  $('nav-survey').classList.toggle('nav-item--active', isSurvey);
  $('nav-survey').classList.toggle('nav-item--expanded', isSurvey);
  $('nav-interview').classList.toggle('nav-item--active', isInterview);
  $('nav-interview').classList.toggle('nav-item--expanded', isInterview);
  $('nav-annotate').classList.toggle('nav-item--active', isAnnotate);
  $('nav-annotate').classList.toggle('nav-item--expanded', isAnnotate);
  $('nav-comment').classList.toggle('nav-item--active', isComment);
  $('nav-reward').classList.toggle('nav-item--active', isReward);
  $('nav-settings').classList.remove('nav-item--active');

  // 历史记录是全局入口，不随当前功能模块切换
  $('btn-open-history').style.display = '';

  surveyPanels.forEach(p => p.classList.add('panel--hidden'));
  ivPanels.forEach(p => p && p.classList.add('panel--hidden'));
  annPanels.forEach(p => p.classList.add('panel--hidden'));
  cmPanels.forEach(p => p && p.classList.add('panel--hidden'));
  rrPanels.forEach(p => p && p.classList.add('panel--hidden'));
  ['group-tasks-panel','roster-sources-panel','reward-batches-panel'].forEach(id => $(id)?.classList.add('panel--hidden'));
  $('nav-roster')?.classList.toggle('nav-item--active', mode === 'roster');
  $('btn-restart').style.display = ['annotate','reward','roster'].includes(mode) ? 'none' : '';
  if (isSurvey) {
    if (window.ReportJobs?.watching()) {
      window.ReportJobs.showCurrent();
    } else if (fromSurveyNav && window.ReportJobs?.currentSessionJob()) {
      // Opening a history report also switches modes and must retain its return context.
      resetSurveyAnalysis();
    } else {
      goStep(state.currentStep);
    }
  } else if (isInterview) {
    ivGoStep(ivState.currentStep);
  } else if (isAnnotate) {
    await window.GroupTasks.open({home});
  } else if (isComment) {
    cmGoStep(cmState.currentStep);
  } else if (mode === 'reward') {
    await window.RewardBatches.open({home,batchId:rewardBatchId});
  } else if (mode === 'roster') {
    await window.RosterSources.open({home});
  }
  if(home&&!rewardBatchId)document.querySelector('.main').scrollTop=0;
}

// 一级导航点击
$('nav-header-survey').addEventListener('click', () => switchMode('survey', {fromSurveyNav: true}));
$('nav-header-interview').addEventListener('click', () => switchMode('interview'));
$('nav-header-annotate').addEventListener('click', () => switchMode('annotate',{home:true}));
$('nav-header-comment').addEventListener('click', () => switchMode('comment'));
$('nav-header-reward').addEventListener('click', () => switchMode('reward',{home:true}));
$('nav-header-roster').addEventListener('click', () => switchMode('roster',{home:true}));

// 设置入口
$('nav-header-settings').addEventListener('click', async () => {
  if (!PlatformPermissions.canOpenSettings()) return;
  if (window.membersHasDraft?.() && !await window.membersMayLeave()) return;
  openDrawer('settings-drawer');
  loadActiveSettingsTab();
});

// 步骤条点击（问卷分析和数据标注）—— 已完成步骤可回看
document.addEventListener('click', e => {
  const btn = e.target.closest('[data-survey-step]');
  if (btn) {
    const n = +btn.dataset.surveyStep;
    if (currentMode === 'survey' && n <= state.currentStep) setViewStep(n);
    return;
  }
  // 数据标注步骤条（标注流程不支持回看，忽略点击）
});

// QA 收起/展开按钮
function updateQAPanelButtons() {
  const side = $('qa-side');
  const wideBtn = $('btn-qa-wide');
  const collapseBtn = $('btn-qa-collapse');
  if (!side) return;
  if (wideBtn) {
    wideBtn.title = side.classList.contains('qa-side--wide') ? '缩小追问面板' : '展开追问面板';
  }
  if (collapseBtn) {
    const collapsed = side.classList.contains('qa-side--collapsed');
    collapseBtn.title = collapsed ? '展开追问面板' : '收起追问面板';
    collapseBtn.setAttribute('aria-expanded', String(!collapsed));
  }
  syncReportResizer();
}

const btnQaWide = $('btn-qa-wide');
if (btnQaWide) {
  btnQaWide.addEventListener('click', () => {
    const side = $('qa-side');
    if (!side) return;
    side.classList.remove('qa-side--collapsed');
    side.classList.toggle('qa-side--wide');
    updateQAPanelButtons();
  });
}

const btnQaCollapse = $('btn-qa-collapse');
if (btnQaCollapse) {
  btnQaCollapse.addEventListener('click', () => {
    const side = $('qa-side');
    if (!side) return;
    side.classList.remove('qa-side--wide');
    side.classList.toggle('qa-side--collapsed');
    updateQAPanelButtons();
  });
}
// Keep this breakpoint aligned with the bottom-docked report layout in style.css.
const reportDockedBottom = window.matchMedia('(max-width: 900px), (max-aspect-ratio: 1/1) and (max-width: 1280px)');

function initializeReportResizer() {
  const divider = $('report-resizer');
  const side = $('qa-side');
  if (!divider || !side) return () => {};
  const layout = divider.parentElement;
  const pill = divider.querySelector('.report-resizer__pill');
  const dividerSize = 12;
  const horizontal = { dimension: 'width', position: 'clientX', extent: 'clientWidth',
    minQa: 260, minReport: 360, growKey: 'ArrowLeft', shrinkKey: 'ArrowRight', preferred: null };
  const vertical = { dimension: 'height', position: 'clientY', extent: 'clientHeight',
    minQa: 180, minReport: 220, growKey: 'ArrowUp', shrinkKey: 'ArrowDown', preferred: null };
  let split = reportDockedBottom.matches ? vertical : horizontal;
  let drag = null;

  function availableSize() {
    return layout[split.extent] - dividerSize;
  }

  function maxQa() {
    return Math.max(split.minQa, availableSize() - split.minReport);
  }

  function clampQa(size) {
    return Math.min(maxQa(), Math.max(split.minQa, size));
  }

  function dividerHidden() {
    return divider.classList.contains('report-resizer--hidden');
  }

  function applyPreferredSize() {
    const size = split.preferred === null || dividerHidden() ? '' : clampQa(split.preferred) + 'px';
    side.classList.toggle('qa-side--resized', split === horizontal && !!size);
    side.style.width = split === horizontal ? size : '';
    side.style.height = split === vertical ? size : '';
    side.style.flexBasis = size;
  }

  function measureQa() {
    return side.getBoundingClientRect()[split.dimension];
  }

  function updateRatio(size = measureQa()) {
    const available = availableSize();
    if (available <= 0) return;
    const percent = value => Math.round(value / available * 100);
    const qa = percent(size);
    divider.setAttribute('aria-valuemin', String(percent(split.minQa)));
    divider.setAttribute('aria-valuemax', String(percent(maxQa())));
    divider.setAttribute('aria-valuenow', String(qa));
    pill.textContent = '报告 ' + (100 - qa) + '% ｜ 追问 ' + qa + '%';
    divider.setAttribute('aria-valuetext', pill.textContent);
  }

  function endDrag() {
    if (!drag) return;
    const pointerId = drag.id;
    drag = null;
    if (divider.hasPointerCapture(pointerId)) divider.releasePointerCapture(pointerId);
    layout.classList.remove('report-layout--resizing', 'report-layout--resizing-v');
    side.classList.remove('qa-side--resizing');
    pill.hidden = true;
  }

  function sync() {
    const nextSplit = reportDockedBottom.matches ? vertical : horizontal;
    if (split !== nextSplit) endDrag();
    split = nextSplit;
    divider.setAttribute('aria-orientation', split === vertical ? 'horizontal' : 'vertical');
    const hidden = side.classList.contains('qa-side--wide')
      || side.classList.contains('qa-side--collapsed')
      || availableSize() < split.minReport + split.minQa;
    if (hidden) endDrag();
    divider.classList.toggle('report-resizer--hidden', hidden);
    applyPreferredSize();
    if (!hidden) updateRatio();
  }

  function setSize(size) {
    split.preferred = clampQa(size);
    applyPreferredSize();
    updateRatio(split.preferred);
  }

  divider.addEventListener('pointerdown', event => {
    if (event.button !== 0 || !event.isPrimary || drag || dividerHidden()) return;
    event.preventDefault();
    divider.focus({ preventScroll: true });
    drag = { id: event.pointerId, startPos: event[split.position], startSize: measureQa() };
    divider.setPointerCapture(event.pointerId);
    layout.classList.add('report-layout--resizing');
    if (split === vertical) layout.classList.add('report-layout--resizing-v');
    side.classList.add('qa-side--resizing');
    updateRatio(drag.startSize);
    pill.hidden = false;
  });
  divider.addEventListener('pointermove', event => {
    if (event.pointerId === drag?.id) setSize(drag.startSize + drag.startPos - event[split.position]);
  });
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    divider.addEventListener(type, event => {
      if (event.pointerId === drag?.id) endDrag();
    });
  }

  function resetSize() {
    if (dividerHidden()) return;
    split.preferred = null;
    sync();
  }

  divider.addEventListener('dblclick', resetSize);
  divider.addEventListener('keydown', event => {
    if (dividerHidden()) return;
    switch (event.key) {
      case split.growKey: setSize(clampQa(split.preferred ?? measureQa()) + 24); break;
      case split.shrinkKey: setSize(clampQa(split.preferred ?? measureQa()) - 24); break;
      case 'Home': setSize(maxQa()); break;
      case 'End': setSize(split.minQa); break;
      case 'Enter': resetSize(); break;
      default: return;
    }
    event.preventDefault();
  });
  side.addEventListener('transitionend', () => {
    if (!dividerHidden()) updateRatio();
  });
  side.querySelector('.qa-side__header').addEventListener('click', event => {
    if (!reportDockedBottom.matches || !side.classList.contains('qa-side--collapsed') || event.target.closest('button')) return;
    side.classList.remove('qa-side--collapsed');
    updateQAPanelButtons();
  });
  reportDockedBottom.addEventListener('change', sync);
  new ResizeObserver(sync).observe(layout);
  return sync;
}

function initializeReportTocToggle() {
  const toc = $('report-toc');
  const collapse = $('btn-report-toc-collapse');
  const reopen = $('btn-report-toc-reopen');
  if (!toc || !collapse || !reopen) return;
  const report = toc.parentElement;
  const storageKey = 'report-toc-collapsed';

  function setReportTocCollapsed(collapsed, { persist = true, focus = false } = {}) {
    const moveFocus = focus || (collapsed && toc.contains(document.activeElement));
    report.classList.toggle('report-document--toc-collapsed', collapsed);
    toc.classList.toggle('report-toc--collapsed', collapsed);
    toc.inert = collapsed;
    for (const button of [collapse, reopen]) {
      button.setAttribute('aria-expanded', String(!collapsed));
    }
    if (persist) {
      try { localStorage.setItem(storageKey, collapsed ? '1' : '0'); } catch {}
    }
    if (moveFocus) (collapsed ? reopen : collapse).focus({ preventScroll: true });
  }

  let collapsed = false;
  try { collapsed = localStorage.getItem(storageKey) === '1'; } catch {}
  setReportTocCollapsed(collapsed, { persist: false });
  collapse.addEventListener('click', () => setReportTocCollapsed(true, { focus: true }));
  reopen.addEventListener('click', () => setReportTocCollapsed(false, { focus: true }));
  window.addEventListener('survey:sidebar-toggled', event => {
    if (reportDockedBottom.matches && !event.detail.collapsed && !toc.inert) {
      setReportTocCollapsed(true, { persist: false });
    }
  });
}

const syncReportResizer = initializeReportResizer();
updateQAPanelButtons();
initializeReportTocToggle();
