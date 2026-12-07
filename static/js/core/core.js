/* ============================================================
   问卷洞察 Survey Insight — core.js
   前端状态机 + SSE + 题型确认 + 主题 + 抽屉(设置/历史)
   ============================================================ */

'use strict';

// ── 配置 marked ──
marked.setOptions({ breaks: true, gfm: true });

// ── 全局状态 ──
const state = {
  sessionId: null,
  mode: null,         // null=定性(5步) | 'crosstab'=倍市得跑数表(4步)
  surveySource: 'google',
  questionnaireUsed: false,
  currentStep: 1,
  viewStep: 1,        // 当前查看的步骤（可回看已完成步骤，不影响 currentStep）
  reportMode: 'insight', // Product mode; independent of data engine state.mode.
  selectedQuestionKeys: null,
  columnFilter: 'all',
  columnDraftSession: null,
  columns: null,      // Step 2 题型数据
  planData: null,
  reportMd: null,
  qaLoading: false,
  reportVersionLoading: false,
  historyLoading: false,
  reportGenerationSerial: 0,
  viewMode: 'session', // 'session' | 'history'
  historyId: null,     // 当前查看/续聊的历史 id
  reportStyleSelection: { sessionId: null, value: 'full', enabled: true, locked: false },
  sessionReport: {
    reportStyle: 'full',
    id: null,
    reportMd: null,
    reportCharts: null,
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
    comparisonValidation: {},
  },
  historyReport: {
    reportStyle: 'full',
    id: null,
    reportMd: null,
    reportCharts: null,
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
    comparisonValidation: {},
  },
  auditFilters: { start: '', end: '', user: '', feature: '' },
};
window.__surveyState = state;

// ── 题型选项（与后端 ROLE_LABEL_MAP 对齐）──
const ROLE_OPTIONS = [
  ['id', '用户 ID'],
  ['mlbbid', 'MLBB ID'],
  ['single_choice', '单选题'],
  ['multi_choice', '多选题'],
  ['scale', '量表题'],
  ['matrix_scale', '矩阵打分'],
  ['matrix_single', '矩阵单选'],
  ['matrix_multi', '矩阵多选'],
  ['open_text', '开放题'],
  ['ignore', '忽略此列'],
];
const MATRIX_ROLES = ['matrix_scale', 'matrix_single', 'matrix_multi'];
const CHOICE_ROLES = ['single_choice', 'multi_choice', 'matrix_single', 'matrix_multi'];
const PROFILE_ANALYSIS_ROLES = ['single_choice', 'multi_choice', 'scale', 'matrix_scale', 'matrix_single', 'matrix_multi'];
const PROFILE_LABEL_ROLES = [...PROFILE_ANALYSIS_ROLES, 'open_text'];
// PROFILE_ROLE_CONSTANTS_END

// ── DOM 引用 ──
const $ = id => document.getElementById(id);
const panels = [1, 2, 3, 4, 5].map(n => $(`panel-${n}`));

// ── 工具 ──

function showToast(msg, type = 'info', duration = 4000) {
  const tc = $('toast-container');
  const el = document.createElement('div');
  el.className = `toast toast--${type}`;
  el.textContent = msg;
  tc.appendChild(el);
  setTimeout(() => el.remove(), duration);
}

function renderMarkdown(md) {
  if (!md) return '';
  // marked 对 Unicode 序号（①②…）、中文标点紧邻 ** 时不产生 <strong>。
  // 预处理：把所有 **非空内容** 先替换成 <strong>，再交给 marked（marked 会保留已有 HTML）。
  // 不处理 *** 三星（斜体加粗）以免误替换。
  const preprocessed = md.replace(/\*\*(?!\s)(.+?)(?<!\s)\*\*/gs,
    (_, inner) => `<strong>${inner}</strong>`
  );
  return marked.parse(preprocessed);
}

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function shortName(name, max = 20) {
  if (!name) return '';
  return name.length <= max ? name : name.slice(0, max - 1) + '…';
}

function renderSideNav() {
  // 已无二级步骤，只维护一级 nav-item active 状态
}

function renderStepBars() {
  document.querySelectorAll('[data-survey-step]').forEach(button => {
    const step = Number(button.dataset.surveyStep);
    const active = step === state.viewStep;
    const done = step < state.viewStep;
    const reached = !active && !done && step <= state.currentStep;
    button.classList.toggle('step-bar__item--active', active);
    button.classList.toggle('step-bar__item--done', done);
    button.classList.toggle('step-bar__item--reached', reached);
    if (active) button.setAttribute('aria-current', 'step');
    else button.removeAttribute('aria-current');
    button.disabled = step > state.currentStep;
    button.querySelector('.step-bar__num').textContent = done ? '✓' : String(step);
  });
  document.dispatchEvent(new Event('survey-step-rendered'));
}

function clearTransientSelection() {
  const selection = window.getSelection?.();
  if (selection?.rangeCount) selection.removeAllRanges();
}

function goStep(n) {
  clearTransientSelection();
  state.currentStep = n;
  state.viewStep = n;
  panels.forEach((p, i) => {
    const showing = i + 1 === n;
    p.classList.toggle('panel--hidden', !showing);
    p.classList.remove('panel--readonly');
  });
  renderStepBars();
  document.querySelector('.main').scrollTo({ top: 0, behavior: 'auto' });
}

function setViewStep(n) {
  if (n > state.currentStep) return;
  if (n <= 4 && state.viewMode === 'history') {
    saveActiveReportUi();
    state.viewMode = 'session';
    state.historyId = null;
    updateReportContextSwitch();
  }
  if (n === 5 && state.viewMode === 'session' && state.sessionReport.reportMd
    && $('report-content')?.dataset.viewMode === 'history') {
    showReport(state.sessionReport.reportMd, { notify: false });
    return;
  }
  clearTransientSelection();
  state.viewStep = n;
  panels.forEach((p, i) => {
    const showing = i + 1 === n;
    p.classList.toggle('panel--hidden', !showing);
    // 回看已完成步骤时加只读遮罩
    if (showing && n < state.currentStep) {
      p.classList.add('panel--readonly');
    } else {
      p.classList.remove('panel--readonly');
    }
  });
  renderStepBars();
  document.querySelector('.main').scrollTo({ top: 0, behavior: 'auto' });
}

// ── 主题切换 ──

function applyTheme(theme) {
  if (theme === 'light') document.documentElement.setAttribute('data-theme', 'light');
  else document.documentElement.removeAttribute('data-theme');
  try { localStorage.setItem('survey-theme', theme); } catch { }
}

(function initTheme() {
  let saved = 'light';
  try { saved = localStorage.getItem('survey-theme') || 'light'; } catch { }
  applyTheme(saved);
})();

$('btn-theme').addEventListener('click', () => {
  const isLight = document.documentElement.getAttribute('data-theme') === 'light';
  applyTheme(isLight ? 'dark' : 'light');
});

// ── SSE consumer (GET / EventSource) ──
function consumeSSE(url, onEvent) {
  return new Promise((resolve, reject) => {
    const es = new EventSource(url);
    es.onmessage = e => {
      try {
        const data = JSON.parse(e.data);
        try {
          onEvent(data);
        } catch (callbackErr) {
          // onEvent（如 showPlanCard）渲染时抛的 JS 错不应被吞掉
          console.error('[SSE] onEvent error:', callbackErr);
          es.close();
          reject(callbackErr);
          return;
        }
        if (data.type === 'error') { es.close(); reject(new Error(data.message || data.msg || '服务端处理失败')); }
        if ([
          'columns_ready', 'plan_ready', 'report_done', 'qa_done', 'cancelled',
          'ai_detect_done', 'quality_done', 'comment_preprocess_done',
          'comment_quotes_done', 'comment_quotes_error',
        ].includes(data.type)) {
          es.close(); resolve(data);
        }
      } catch (parseErr) {
        // JSON parse 失败：数据格式异常，记录但不中断流
        console.warn('[SSE] JSON parse error:', parseErr, e.data?.slice(0, 100));
      }
    };
    es.onerror = () => { es.close(); reject(new Error('连接中断，请刷新重试')); };
  });
}

// ── SSE consumer (GET / fetch) ──
// EventSource does not expose a failed HTTP response body. Annotation retries use
// this reader so validation errors can be shown without changing existing callers.
async function consumeSSEGet(url, onEvent, doneTypes = []) {
  const resp = await fetch(url, { method: 'GET', headers: { Accept: 'text/event-stream' } });
  if (!resp.ok) {
    const text = await resp.text();
    let detail = text;
    try {
      const parsed = JSON.parse(text);
      detail = typeof parsed.detail === 'string' ? parsed.detail
        : parsed.detail ? JSON.stringify(parsed.detail) : text;
    } catch { }
    throw new Error(detail || `请求失败（${resp.status}）`);
  }

  const contentType = resp.headers.get('Content-Type') || '';
  if (!contentType.includes('text/event-stream') || !resp.body) {
    throw new Error('服务端未返回实时处理结果');
  }

  const terminalTypes = new Set(doneTypes);
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  const handleBlock = block => {
    const raw = block.split(/\r?\n/)
      .filter(line => line.startsWith('data:'))
      .map(line => line.slice(5).trimStart())
      .join('\n')
      .trim();
    if (!raw) return null;
    let data;
    try {
      data = JSON.parse(raw);
    } catch {
      throw new Error('服务端返回了无法解析的实时数据');
    }
    onEvent(data);
    if (data.type === 'error') {
      throw new Error(data.message || data.msg || '服务端处理失败');
    }
    return terminalTypes.has(data.type) ? data : null;
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      let boundary;
      while ((boundary = buffer.match(/\r?\n\r?\n/))) {
        const block = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        const terminal = handleBlock(block);
        if (terminal) {
          await reader.cancel().catch(() => {});
          return terminal;
        }
      }
      if (done) break;
    }

    if (buffer.trim()) {
      const terminal = handleBlock(buffer);
      if (terminal) return terminal;
    }
    throw new Error('连接已结束，尚未收到完整结果；已有结果会保留');
  } catch (error) {
    await reader.cancel().catch(() => {});
    throw error;
  }
}

// ── SSE from POST (fetch + ReadableStream) ──
async function consumeSSEPost(url, body, onEvent) {
  const resp = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });

  if (!resp.ok) {
    const text = await resp.text();
    let detail = text;
    try { detail = JSON.parse(text).detail || text; } catch { }
    throw new Error(detail);
  }

  const ct = resp.headers.get('Content-Type') || '';
  if (!ct.includes('text/event-stream')) {
    const data = await resp.json();
    onEvent({ type: 'json', ...data });
    return data;
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const lines = buf.split('\n');
    buf = lines.pop();
    for (const line of lines) {
      if (!line.startsWith('data:')) continue;
      const raw = line.slice(5).trim();
      if (!raw) continue;
      try {
        const data = JSON.parse(raw);
        onEvent(data);
        if (data.type === 'error') throw new Error(data.message);
        if (['plan_ready', 'report_done', 'qa_done', 'cancelled'].includes(data.type)) return data;
      } catch (parseErr) {
        if (parseErr.message !== 'JSON') throw parseErr;
      }
    }
  }
}

// ── 进度状态栏（长耗时阶段显示"最后更新时间 + 当前进度"）──
function _updateProgressStatus(msg) {
  const el = $('progress-status-text');
  if (!el) return;
  if (!msg) { el.textContent = ''; return; }
  const t = new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  el.textContent = `${t}  ${msg}`;
}
