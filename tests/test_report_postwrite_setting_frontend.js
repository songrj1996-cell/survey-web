'use strict';
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('settings omit both retired report switches', () => {
  const source = readFileSync(path.join(__dirname, '../static/js/features/settings.js'), 'utf8');
  assert.doesNotMatch(source, /setting-report-quick-mode|report_quick_mode_enabled|开放快速总结/);
  assert.doesNotMatch(source, /setting-report-postwrite|report_postwrite_enabled/);
});

test('a failed options request preserves the session default or last confirmed availability', async () => {
  const source = readFileSync(path.join(__dirname, '../static/js/features/survey-entry.js'), 'utf8');
  const state = {sessionId: 'first', reportStyleSelection: {}};
  let options = null;
  const sandbox = {state, fetch: async () => {
    if (!options) throw new Error('offline');
    return {ok: true, json: async () => options};
  }};
  vm.createContext(sandbox);
  vm.runInContext(source.slice(source.indexOf('let reportStyleRequestSerial'), source.indexOf('const surveyEntry')), sandbox);

  assert.equal(await sandbox.loadReportStyleOptions(), null);
  assert.equal(state.reportStyleSelection.enabled, true);
  options = {quick_enabled: false, fixed_mode: 'statistics'};
  assert.equal(await sandbox.loadReportStyleOptions(), options);
  assert.equal(state.reportStyleSelection.enabled, false);
  options = null;
  assert.equal(await sandbox.loadReportStyleOptions(), null);
  assert.equal(state.reportStyleSelection.enabled, false);
  state.sessionId = 'next';
  assert.equal(await sandbox.loadReportStyleOptions(), null);
  assert.equal(state.reportStyleSelection.enabled, true);
});
