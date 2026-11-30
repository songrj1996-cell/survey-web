'use strict';
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const test = require('node:test');

test('settings retain the quick entry switch and retire the separate audit switch', () => {
  const source = readFileSync(path.join(__dirname, '../static/js/features/settings.js'), 'utf8');
  assert.match(source, /setting-report-quick-mode/);
  assert.match(source, /report_quick_mode_enabled/);
  assert.doesNotMatch(source, /setting-report-postwrite|report_postwrite_enabled/);
});
