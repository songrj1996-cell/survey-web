'use strict';
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = readFileSync(path.join(__dirname, '../static/js/features/survey-entry.js'), 'utf8');
const handler = source.slice(
  source.indexOf("$('qe-copy-account').addEventListener"),
  source.indexOf('function entryInitializeSession'),
);
const email = 'service-account@example.com';
const successToast = ['服务账号已复制', 'success'];
const manualToast = ['无法自动复制，请选中邮箱手动复制', 'info'];

function setup({clipboard, execCommand = () => true} = {}) {
  const account = {textContent: `  ${email}\n`};
  const toasts = [];
  const copyAttempts = [];
  const textarea = {
    style: {},
    select() { this.selected = true; },
    setSelectionRange(start, end) { this.range = [start, end]; },
    remove() { mounted = null; },
  };
  let mounted = null;
  let selectedAccount;
  let click;
  const nodes = {
    'qe-copy-account': {addEventListener: (name, callback) => {
      assert.equal(name, 'click');
      click = callback;
    }},
    'qe-service-account': account,
  };
  vm.runInNewContext(handler, {
    $: id => nodes[id],
    navigator: {clipboard},
    document: {
      createElement(tag) {
        assert.equal(tag, 'textarea');
        return textarea;
      },
      body: {appendChild: node => { mounted = node; }},
      execCommand(command) {
        copyAttempts.push({command, mounted, selected: textarea.selected, range: textarea.range});
        return execCommand();
      },
      getSelection: () => ({selectAllChildren: node => { selectedAccount = node; }}),
    },
    showToast: (...args) => { toasts.push({args, mounted}); },
  });
  return {click, account, textarea, copyAttempts, toasts, selectedAccount: () => selectedAccount};
}

test('copies with the Clipboard API when available', async () => {
  const written = [];
  const clipboard = {async writeText(text) { assert.equal(this, clipboard); written.push(text); }};
  const page = setup({clipboard});
  await page.click();

  assert.deepEqual(written, [email]);
  assert.deepEqual(page.copyAttempts, []);
  assert.deepEqual(page.toasts, [{args: successToast, mounted: null}]);
});

test('uses a selected, off-screen textarea when the Clipboard API is absent', async () => {
  const page = setup();
  await page.click();

  assert.equal(page.textarea.value, email);
  assert.equal(page.textarea.readOnly, true);
  assert.equal(page.textarea.style.position, 'fixed');
  assert.ok(parseFloat(page.textarea.style.left) < 0);
  assert.deepEqual(page.copyAttempts, [{
    command: 'copy', mounted: page.textarea, selected: true, range: [0, email.length],
  }]);
  assert.deepEqual(page.toasts, [{args: successToast, mounted: null}]);
});

const deniedClipboard = {async writeText() { throw new Error('Permission denied'); }};

test('falls back when the Clipboard API rejects', async () => {
  const page = setup({clipboard: deniedClipboard});
  await page.click();

  assert.equal(page.copyAttempts.length, 1);
  assert.deepEqual(page.toasts, [{args: successToast, mounted: null}]);
});

test('prompts for manual copying when the fallback returns false or throws', async () => {
  for (const execCommand of [() => false, () => { throw new Error('Copy denied'); }]) {
    const page = setup({clipboard: deniedClipboard, execCommand});
    await page.click();

    assert.equal(page.copyAttempts.length, 1);
    assert.deepEqual(page.toasts, [{args: manualToast, mounted: null}]);
    assert.equal(page.selectedAccount(), page.account);
  }
});
