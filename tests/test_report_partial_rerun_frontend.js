// Offline interaction check. Only the partial rerun functions and synthetic data enter the VM.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = file => fs.readFileSync(path.join(__dirname, '..', 'static', file), 'utf8');
const report = read('js/features/report.js');
const core = read('js/core/core.js');
const html = read('index.html');
const section = (src, start, end) => {
  const from = src.indexOf(start);
  const to = src.indexOf(end, from);
  assert(from >= 0 && to > from, start);
  return src.slice(from, to);
};

const elements = new Map();
const $ = id => elements.get(id);
const field = suffix => $('report-partial-rerun-' + suffix);
const start = () => $('btn-report-partial-rerun-start').click();
const controls = [];
for (const [, tag, attrs] of html.matchAll(/<(button|input|textarea|div|strong|span|label)\b([^>]*)>/g)) {
  if (!/report-partial-rerun|data-partial-(type|select)/.test(attrs)) continue;
  const el = {
    disabled: attrs.includes(' disabled'), hidden: attrs.includes(' hidden'),
    dataset: {partialType: attrs.match(/data-partial-type="([^"]+)"/)?.[1],
      partialSelect: attrs.match(/data-partial-select="([^"]+)"/)?.[1]},
    addEventListener(name, fn) { this[name] = fn; },
    setAttribute(name, value) { this[name] = value; },
    querySelector() { return this; },
    querySelectorAll() { return controls.filter(item => !item.disabled); },
    focus() {}, scrollIntoView() {},
  };
  const id = attrs.match(/id="([^"]+)"/)?.[1];
  if (id) elements.set(id, el);
  if (['button', 'input', 'textarea'].includes(tag)) controls.push(el);
}
const tab = type => controls.find(button => button.dataset.partialType === type);
const check = (value, checked = true) => field('target').change({target: {value, checked}});
const questions = [
  [2, 'q1', 'ok'], [2, 'q2', 'missing'], [3, 'q3', 'degraded'], [4, 'q4', 'missing'],
  [4, 'q5', 'skipped'], [5, 'q6', 'ok'],
].map(([part_index, scope_key, theme_status]) => ({
  part_index, scope_key, theme_status, response_count: 42, question_name: '<b>题目</b>',
  theme_status_reason: theme_status === 'missing' ? '上次超时' : '',
}));
const parts = ['objective_only', 'missing', 'degraded', 'missing', 'ok'].map((theme_status, i) => ({
  theme_status, part_index: i + 1, part_title: 'Part ' + (i + 1),
  scope_keys: questions.filter(q => q.part_index === i + 1).map(q => q.scope_key),
}));
const capability = {available: true, parts, questions, missing_scope_keys: ['q2', 'q4'],
  missing_part_indexes: [2, 4], degraded_scope_keys: ['q3']};
const historyReport = {id: 'hist'};
const state = {historyReport, historyId: 'hist', viewMode: 'history', sessionReport: {},
  sessionId: 'sess', reportVersionLoading: false, historyLoading: false};
let detail = {partial_rerun: capability};
const requests = [], watching = [], toasts = [], urls = [];
let failStart = false;
const context = vm.createContext({
  $, state, activeQuickAudit: null,
  document: {
    body: {style: {removeProperty() {}}},
    querySelectorAll(selector) {
      if (selector === '[data-partial-type]') return controls.filter(el => el.dataset.partialType);
      if (selector === '[data-partial-select]') return controls.filter(el => el.dataset.partialSelect);
      return [];
    },
  },
  window: {ReportJobs: {
    async startPartial(body) {
      requests.push(structuredClone(body));
      if (failStart) throw new Error('暂时无法启动');
      return {job_id: 'job'};
    },
    async watch(id) { watching.push(id); },
  }},
  fetch: async url => { urls.push(url); return {ok: true, json: async () => detail}; },
  setComparisonValidationModalOpen() {},
  showToast: message => toasts.push(message),
});
vm.runInContext([
  section(core, 'function esc(', 'function shortName('),
  section(report, 'const EMPTY_RERUN_INSTRUCTION', 'async function ensureQuickRegenerationAllowed('),
  section(report, 'function reportInteractionBusy(', 'function reportVersionRevisionText('),
  section(report, 'function activeReportCtx(', 'function saveActiveReportUi('),
  section(report, 'function closePartialRerunModal(', 'async function updateReportTitle('),
].join('\n'), context);

async function main() {
  const sync = meta => {
    context.syncReportVersionMeta(context.activeReportCtx(), meta);
    context.updateReportActionAvailability();
  };
  const open = () => $('btn-report-partial-rerun').click();
  sync({selected_version: 1, partial_rerun: capability});
  assert.equal(field('badge').textContent, '2 题缺统计');
  assert.equal(field('badge').hidden, false);
  sync({selected_version: 1});
  assert.equal(field('badge').hidden, false);
  sync({selected_version: 2});
  assert.equal(field('badge').hidden, true);
  await open();
  assert.equal(field('badge').hidden, false);
  assert.equal(urls[0], '/api/history/hist?version=2');
  assert.equal(tab('part')['aria-pressed'], 'true');
  assert.match(field('target').innerHTML, /仅客观题/);
  assert.match(field('target').innerHTML, /统计完整/);
  assert.match(field('impact').innerHTML, /待跑 2 道主观题，复用 1 道完整统计/);
  assert.match(field('impact').innerHTML, /Part 2、Part 4、核心结论、行动建议/);
  assert.match(field('impact').innerHTML, /不占用新版本/);
  assert.match(field('warning').textContent, /不能合并量表/);
  assert.equal(field('protect').hidden, false);
  field('skip-ok').checked = false;
  field('skip-ok').change();
  assert.match(field('impact').innerHTML, /待跑 4 道主观题/);
  field('clear').click();
  assert.equal($('btn-report-partial-rerun-start').disabled, true);
  check('1');
  assert.match(field('impact').innerHTML, /不重跑主观题/);
  assert.match(field('warning').textContent, /同量程/);
  field('missing').click();
  assert.equal(field('skip-ok').checked, true);
  field('instruction').value = '  补跑提及人数  ';
  failStart = true;
  await start();
  assert.equal(toasts.pop(), '暂时无法启动');
  assert.equal(field('modal').hidden, false);
  assert.equal($('btn-report-partial-rerun-start').disabled, false);
  failStart = false;
  await start();
  assert.deepEqual(requests.at(-1), {history_id: 'hist', base_version: 2, target_type: 'part',
    target_key: '2', target_keys: ['2', '4'], only_incomplete_scopes: true, instruction: '补跑提及人数'});
  assert.equal(field('modal').hidden, true);
  assert.deepEqual(watching, ['job']);

  await open();
  tab('question').click();
  assert.match(field('target').innerHTML, /42 条回答 · 上次超时/);
  assert.match(field('target').innerHTML, /&lt;b&gt;题目/);
  assert.match(field('target').innerHTML, /已跳过/);
  assert.equal(field('protect').hidden, true);
  field('incomplete').click();
  assert.match(field('summary').textContent, /已选 3 道主观题/);
  check('q2', false);
  check('q1');
  tab('part').click();
  tab('question').click();
  await start();
  assert.deepEqual(requests.at(-1), {history_id: 'hist', base_version: 2, target_type: 'question',
    target_key: 'q1', target_keys: ['q1', 'q3', 'q4'], only_incomplete_scopes: false, instruction: ''});

  state.viewMode = 'session';
  sync({selected_version: 1, report_mode: 'statistics', partial_rerun: capability, history_id: 'linked'});
  detail = {partial_rerun: {available: true, parts: [parts[4]], questions: [questions[5]]}};
  await open();
  assert.equal(urls.at(-1), '/api/history/linked?version=1');
  assert.equal(field('badge').hidden, true);
  assert.equal(field('alert').hidden, true);
  assert.equal($('btn-report-partial-rerun-start').disabled, true);
  check('5');
  assert.match(field('impact').innerHTML, /统计解读模式不执行跨题归纳/);
  sync({selected_version: 2});
  await start();
  assert.equal(requests.length, 3, 'stale selection must not start a job');
  assert.equal(field('modal').hidden, true);
  detail = {partial_rerun: capability, version_count: 5};
  await open();
  assert.equal(urls.at(-1), '/api/history/linked?version=2');
  assert.match(toasts.pop(), /上限/);
  assert.equal(field('modal').hidden, true);
  detail = {partial_rerun: capability};
  state.sessionId = 'next-session';
  sync({selected_version: 1});
  const pending = open();
  assert.equal(urls.at(-1), '/api/history/next-session?version=1');
  sync({selected_version: 3});
  await pending;
  assert.equal(field('modal').hidden, true);
  assert.equal(field('badge').hidden, true);
  console.log('Partial rerun frontend interactions passed');
}

main().catch(error => { console.error(error); process.exitCode = 1; });
