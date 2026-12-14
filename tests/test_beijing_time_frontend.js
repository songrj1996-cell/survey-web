'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const read = file => readFileSync(path.join(__dirname, '..', 'static/js', file), 'utf8');

function setup() {
  const context = vm.createContext({
    marked: { setOptions() {} },
    window: {},
    document: {
      documentElement: { setAttribute() {} },
      getElementById: id => id === 'btn-theme' ? { addEventListener() {} } : null,
      querySelector: () => null,
    },
  });
  for (const script of ['time.js', 'core.js', 'feature-permissions.js']) {
    vm.runInContext(read(`core/${script}`), context);
  }
  return context;
}

function loadFunction(context, file, name) {
  const source = read(`features/${file}.js`);
  const start = source.indexOf(`function ${name}(`);
  const end = source.indexOf('\n}', start);
  assert.ok(start >= 0 && end > start, `${name} is present in ${file}.js`);
  vm.runInContext(source.slice(start, end + 2), context);
}

test('offset-aware and legacy UTC timestamps resolve to Beijing across midnight', () => {
  const { formatBeijingTime, window } = setup();
  for (const input of [
    '2026-12-14T16:38:25', '2026-12-14 16:38:25', '2026-12-14T16:38:25Z',
    '2026-12-14 16:38:25+00:00', '2026-12-15T00:38:25+08:00', '2026-12-15T00:38:25+0800',
    '2026-12-14T11:38:25-05:00',
  ]) {
    assert.equal(formatBeijingTime(input), '2026-12-15 00:38:25');
    assert.equal(window.workflowTime(input), '2026-12-15 00:38:25 UTC+8');
  }
  assert.equal(formatBeijingTime('2026-12-14T16:38:25.123456', { seconds: false }), '2026-12-15 00:38');
  assert.equal(formatBeijingTime('2026-12-15T00:00+08:00'), '2026-12-15 00:00:00');
  for (const bad of ['', null, 'invalid', '2026-02-30T12:00:00', '2026-12-15T24:00:00']) {
    assert.equal(formatBeijingTime(bad, { fallback: '--' }), '--');
  }
});

test('audit, report history, interview and profile share the same Beijing date', () => {
  const context = setup();
  for (const [file, name] of [
    ['settings', 'formatAuditTime'], ['history', 'historyDateKey'], ['history', 'formatTime'],
    ['history', 'filterHistoryList'],
    ['interview-v2', 'ivV2FormatTime'], ['profile', 'profileUsageDate'],
  ]) loadFunction(context, file, name);

  const legacy = '2026-12-14 16:01:59';
  assert.equal(context.formatAuditTime(legacy), '2026-12-15 00:01:59');
  assert.equal(context.formatTime(legacy), '2026-12-15 00:01');
  assert.equal(context.historyDateKey(legacy), '2026-12-15');
  assert.equal(context.historyDateKey('2026-12-14T15:59:59Z'), '2026-12-14');
  assert.equal(context.historyDateKey('invalid'), '');
  assert.equal(context.ivV2FormatTime(legacy), '2026-12-15 00:01:59');
  assert.equal(context.profileUsageDate(legacy), '2026-12-15 00:01');
  context.historyState = { filters: { type: 'all', from: '2026-12-15', to: '2026-12-15' } };
  context.historyTypeKey = () => 'survey';
  const inRange = { created_at: legacy };
  const before = { created_at: '2026-12-14T15:59:59Z' };
  assert.deepEqual(context.filterHistoryList([inRange, before]), [inRange]);
});

test('progress log uses Beijing time for the same instant', () => {
  const context = setup();
  const status = {};
  context.document.getElementById = id => id === 'progress-status-text' ? status : null;
  vm.runInContext(`
    Date = class extends Date { constructor() { super('2026-12-14T16:00:00Z'); } };
    _updateProgressStatus('生成中');
  `, context);
  assert.equal(status.textContent, '00:00:00  生成中');
});
