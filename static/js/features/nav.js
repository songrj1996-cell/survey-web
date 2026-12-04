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
    collapseBtn.title = side.classList.contains('qa-side--collapsed') ? '展开追问面板' : '收起追问面板';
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
function initializeReportResizer() {
  const divider = $('report-resizer');
  const side = $('qa-side');
  if (!divider || !side) return () => {};
  const layout = divider.parentElement;
  const pill = divider.querySelector('.report-resizer__pill');
  const stacked = window.matchMedia('(max-width: 900px)');
  const minQa = 260;
  const minReport = 360;
  const dividerWidth = 12;
  let preferredWidth = null;
  let drag = null;

  function maxQa() {
    return Math.max(minQa, layout.clientWidth - minReport - dividerWidth);
  }

  function applyPreferredWidth() {
    const hidden = divider.classList.contains('report-resizer--hidden');
    const width = preferredWidth === null || hidden
      ? '' : Math.min(maxQa(), Math.max(minQa, preferredWidth)) + 'px';
    side.classList.toggle('qa-side--resized', !!width);
    side.style.width = width;
    side.style.flexBasis = width;
  }

  function updateRatio(width = side.getBoundingClientRect().width) {
    const available = layout.clientWidth - dividerWidth;
    if (available <= 0) return;
    const qa = Math.round(width / available * 100);
    divider.setAttribute('aria-valuemin', String(Math.round(minQa / available * 100)));
    divider.setAttribute('aria-valuemax', String(Math.round(maxQa() / available * 100)));
    divider.setAttribute('aria-valuenow', String(qa));
    pill.textContent = '报告 ' + (100 - qa) + '% ｜ 追问 ' + qa + '%';
    divider.setAttribute('aria-valuetext', pill.textContent);
  }

  function endDrag() {
    if (!drag) return;
    const pointerId = drag.id;
    drag = null;
    if (divider.hasPointerCapture(pointerId)) divider.releasePointerCapture(pointerId);
    layout.classList.remove('report-layout--resizing');
    side.classList.remove('qa-side--resizing');
    pill.hidden = true;
  }

  function sync() {
    const hidden = stacked.matches
      || side.classList.contains('qa-side--wide')
      || side.classList.contains('qa-side--collapsed')
      || layout.clientWidth < minReport + minQa + dividerWidth;
    if (hidden) endDrag();
    divider.classList.toggle('report-resizer--hidden', hidden);
    applyPreferredWidth();
    if (!hidden) updateRatio();
  }

  function setWidth(width) {
    preferredWidth = Math.min(maxQa(), Math.max(minQa, width));
    applyPreferredWidth();
    updateRatio(preferredWidth);
  }

  divider.addEventListener('pointerdown', event => {
    if (event.button !== 0 || !event.isPrimary || drag || divider.classList.contains('report-resizer--hidden')) return;
    event.preventDefault();
    divider.focus({ preventScroll: true });
    drag = { id: event.pointerId, x: event.clientX, width: side.getBoundingClientRect().width };
    divider.setPointerCapture(event.pointerId);
    layout.classList.add('report-layout--resizing');
    side.classList.add('qa-side--resizing');
    updateRatio(drag.width);
    pill.hidden = false;
  });
  divider.addEventListener('pointermove', event => {
    if (event.pointerId === drag?.id) setWidth(drag.width + drag.x - event.clientX);
  });
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    divider.addEventListener(type, event => {
      if (event.pointerId === drag?.id) endDrag();
    });
  }

  function resetWidth() {
    preferredWidth = null;
    sync();
  }

  divider.addEventListener('dblclick', resetWidth);
  divider.addEventListener('keydown', event => {
    if (divider.classList.contains('report-resizer--hidden')) return;
    const width = side.getBoundingClientRect().width;
    switch (event.key) {
      case 'ArrowLeft': setWidth(width + 24); break;
      case 'ArrowRight': setWidth(width - 24); break;
      case 'Home': setWidth(maxQa()); break;
      case 'End': setWidth(minQa); break;
      case 'Enter': resetWidth(); break;
      default: return;
    }
    event.preventDefault();
  });
  side.addEventListener('transitionend', () => {
    if (!divider.classList.contains('report-resizer--hidden')) updateRatio();
  });
  stacked.addEventListener('change', sync);
  new ResizeObserver(sync).observe(layout);
  return sync;
}

const syncReportResizer = initializeReportResizer();
updateQAPanelButtons();
