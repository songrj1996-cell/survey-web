// node tests/test_report_editor_frontend.js
// Uses only Node built-ins and a locally installed Chromium. No app, server or CDN.
'use strict';

const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const vm = require('node:vm');
const read = file => fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
const editor = read('js/features/report-editor.js');
const window = {};
vm.runInNewContext(editor, {window});
const {inlineTokens, isColor} = window.ReportEditor;
assert(isColor('data-fg', 'red'));
assert(isColor('data-bg', 'light-gray'));
for (const id of ['', 'light-red', 'red" onclick="x', 'RED', 'constructor', '__proto__']) {
  assert(!isColor('data-fg', id));
}
assert(!isColor('style', 'red'));
assert.equal(inlineTokens('\x60~~code~~\x60').length, 0);
assert.equal(inlineTokens('**甲***乙*').map(t => t.markup).join(''), '<strong></strong><em></em>');
assert.equal(inlineTokens('<span data-fg="red" data-bg="javascript" style="color:red" onclick="x">文</span>')[0].markup,
  '<span data-fg="red">');

// Run the actual editor against native contenteditable, selection and execCommand.
function browserTests() {
  const toolbar = document.querySelector('#report-edit-toolbar');
  const surface = document.querySelector('#report-edit-surface');
  toolbar.hidden = surface.hidden = false;
  const find = selector => toolbar.querySelector(selector);
  const check = (value, note) => {
    if (!value) throw new Error(note + ' ' + surface.innerHTML);
  };
  let edit;
  function mount(body) {
    edit?.destroy();
    edit = ReportEditor.mount(surface, toolbar, body);
    check(!edit.dirty() && edit.markdown() === body, '初始保真');
  }
  function select(node, start = 0, end = node.length) {
    getSelection().setBaseAndExtent(node, start, node, end);
    document.dispatchEvent(new Event('selectionchange'));
  }
  const button = key => find('[data-format="' + key + '"]');
  const toggle = find('[data-color-toggle]');
  const palette = find('#report-edit-palette');
  function swatch(group, id) {
    return find('[data-palette="' + group + '"] [data-color="' + id + '"]');
  }
  function paint(group, id) {
    toggle.click();
    check(!palette.hidden, '弹出色板');
    swatch(group, id).click();
    check(palette.hidden, '选色后收起');
  }
  const legacy = '  普通 [链接](https://example.invalid)  \n\n| 头 | 尾 |\n| :- | ---: |\n| a\\|b | __未改__ |';
  const all = '<span data-fg="red" data-bg="light-yellow"><u>~~***正文***~~</u></span>';
  mount(legacy + '\n\n正文');
  const formats = ['bold', 'strikeThrough', 'italic', 'underline'];
  const grids = toolbar.querySelectorAll('[data-palette]');
  check(grids[0].children.length === 8 && grids[1].children.length === 16, '色板数量');
  toggle.click();
  document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}));
  check(palette.hidden, 'Esc 关闭');
  toggle.click();
  surface.click();
  check(palette.hidden, '点击外部关闭');
  select(surface.lastChild.firstChild);
  for (const format of formats) button(format).click();
  paint('fg', 'red');
  paint('bg', 'light-yellow');
  check(edit.markdown() === legacy + '\n\n' + all, '嵌套格式及未修改段落、表格保真 ' + edit.markdown());
  mount(edit.markdown());
  select(surface.querySelector('strike strong').firstChild);
  for (const format of formats) check(button(format).ariaPressed === 'true', '重开 ' + format);
  check(swatch('fg', 'red').ariaPressed === 'true' && swatch('bg', 'light-yellow').ariaPressed === 'true', '色板回显');
  const icon = toggle.firstElementChild;
  check(icon.style.color === 'rgb(216, 57, 49)' && icon.style.backgroundColor === 'rgb(255, 246, 122)', '图标回显');
  toggle.click();
  find('[data-color-reset]').click();
  check(edit.markdown() === legacy + '\n\n<u>~~***正文***~~</u>', '恢复颜色保留其他格式');
  for (const format of formats) button(format).click();
  check(edit.markdown() === legacy + '\n\n正文', '可继续取消格式 ' + edit.markdown());

  const series = '<span data-fg="blue" data-bg="dark-gray">甲乙丙</span>';
  mount(series);
  select(surface.querySelector('span').firstChild, 1, 2);
  paint('fg', '');
  check(edit.markdown().includes('<span data-bg="dark-gray">乙</span>'), '仅清除选区字色');
  paint('bg', '');
  check(edit.markdown() === series.replace('乙丙', '') + '乙' + series.replace('甲乙', ''), '仅清除选区底色');

  mount('| 表头 | 参考 |\n| --- | --- |\n| 内容 | __旧__ |');
  select(surface.querySelector('td').firstChild);
  check(find('select').disabled && ['ul', 'ol', 'blockquote'].every(k => button(k).disabled), '表格禁用段落操作');
  for (const format of formats) {
    check(!button(format).disabled, '表格允许 ' + format);
    button(format).click();
  }
  paint('fg', 'red');
  paint('bg', 'light-yellow');
  check(edit.markdown().endsWith('| ' + all.replace('正文', '内容') + ' | __旧__ |'), '表格格式 ' + edit.markdown());
  toggle.click();
  find('[data-color-reset]').click();
  check(!edit.markdown().includes('data-'), '表格新设颜色可清除');

  mount('<s>甲</s><del>乙</del><span data-fg="red" onclick="x" data-bg="bad">丙</span><img src=x onerror="x">');
  check(!surface.querySelector('[onclick],[onerror],img,script,[data-bg]'), '不注入任意标签和属性');
  surface.firstChild.append('末');
  check(edit.markdown().startsWith('~~甲乙~~<span data-fg="red">丙</span>&lt;img'), '安全归一化');
  mount('浏览器标签');
  surface.firstChild.innerHTML = '<font color="#245BDB"><i><b><span style="background-color:rgb(98,207,86)">甲</span></b></i></font>'
    + '<span data-fg="red" data-bg="light-yellow" onclick="x"><u><del>乙</del></u></span>'
    + '<span style="color:#ff00aa;background-color:#123456">丙</span>';
  check(edit.markdown() === '<span data-fg="blue" data-bg="green">***甲***</span>'
    + '<span data-fg="red" data-bg="light-yellow"><u>~~乙~~</u></span>丙', '浏览器颜色和数据属性归一化');
  select(surface.querySelector('del').firstChild);
  toggle.click();
  find('[data-color-reset]').click();
  check(edit.markdown().endsWith('</span><u>~~乙~~</u>丙'), '现有 data-* 节点清色');

  for (const sample of ['## 正文', '> 正文', '1. 正文', '| 正文 |\n| --- |\n| 项目 |']) {
    mount(sample);
    select(surface.querySelector('h2,p,li,th').firstChild);
    for (const key of formats) button(key).click();
    paint('fg', 'red');
    paint('bg', 'light-yellow');
    check(edit.markdown() === sample.replace('正文', all), '标题、引用、列表或表头 ' + sample);
  }
  for (const sample of ['2*3 ~ 5', '| 算式 |\n| --- |\n| 2*3 ~ 5 |']) {
    mount(sample);
    select(surface.querySelector('p,td').firstChild);
    for (const key of formats) button(key).click();
    check(edit.markdown().includes('***2&#42;3 &#126; 5***'), '字面符号转义');
    mount(edit.markdown());
    check(surface.querySelector('u strike em strong').textContent === '2*3 ~ 5', '字面符号重开');
  }
  mount('甲乙丙');
  surface.firstChild.innerHTML = '<b>甲<i>乙</i></b><i>丙</i>';
  mount(edit.markdown());
  check(surface.firstChild.textContent === '甲乙丙' && surface.querySelector('em strong')?.textContent === '乙'
    && surface.querySelectorAll('strong').length === 2 && surface.querySelectorAll('em').length === 2, '相邻、交叠粗斜体');
  mount('甲乙');
  select(surface.firstChild.firstChild, 1, 1);
  for (const key of formats) button(key).click();
  paint('fg', 'red');
  paint('bg', 'light-yellow');
  document.execCommand('insertText', false, '正文');
  check(edit.markdown() === '甲' + all + '乙', '先设样式再输入');

  mount('色板');
  select(surface.firstChild.firstChild);
  for (const group of ['fg', 'bg']) {
    for (const swatch of [...find('[data-palette="' + group + '"]').children].slice(1)) {
      const id = swatch.dataset.color;
      paint(group, id);
      check(edit.markdown() === '<span data-' + group + '="' + id + '">色板</span>', '色值写回 ' + id);
      const reference = document.createElement('span');
      reference.dataset[group] = id;
      surface.append(reference);
      const property = group === 'fg' ? 'color' : 'backgroundColor';
      check(getComputedStyle(reference)[property] === getComputedStyle(surface.querySelector('p span'))[property],
        '预览与编辑颜色一致 ' + id);
      reference.remove();
    }
    paint(group, '');
    check(edit.markdown() === '色板', '恢复颜色 ' + group);
  }
}

function findBrowser() {
  const cache = path.join(process.env.LOCALAPPDATA || path.join(os.homedir(), '.cache'), 'ms-playwright');
  const installed = fs.existsSync(cache) ? fs.readdirSync(cache).filter(dir => dir.startsWith('chromium_headless_shell-'))
    .map(dir => path.join(cache, dir, 'chrome-headless-shell-win64/chrome-headless-shell.exe')) : [];
  return [process.env.REPORT_EDITOR_CHROME, ...installed, '/usr/bin/chromium', '/usr/bin/google-chrome',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', 'C:/Program Files/Google/Chrome/Application/chrome.exe']
    .find(exe => exe && fs.existsSync(exe));
}

const chrome = findBrowser();
assert(chrome, '请设置 REPORT_EDITOR_CHROME 指向本机已有 Chromium 可执行文件');
const index = read('index.html');
const controls = index.slice(index.indexOf('<div class="report-edit-toolbar"'), index.indexOf('<div class="comparison-validation-alert"'));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'report-editor-'));
try {
  const file = path.join(dir, 'edit.html');
  fs.writeFileSync(file, '<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
    + 'content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'">'
    + '<style>' + read('style.css') + read('report-sources.css') + '</style>' + controls
    + '<script>' + editor + '\ntry { (' + browserTests + ')(); document.body.textContent="PASS"; }'
    + 'catch(e){ document.body.textContent=e.stack; }</script>');
  const result = spawnSync(chrome, ['--headless', '--js-flags=--jitless', '--disable-background-networking', '--disable-sync',
    '--no-first-run', '--disable-gpu', '--disable-default-apps', '--disable-extensions', '--host-resolver-rules=MAP * ~NOTFOUND',
    '--in-process-gpu', '--single-process', '--user-data-dir=' + path.join(dir, 'profile'), '--dump-dom', pathToFileURL(file).href],
  {cwd: dir, timeout: 15000, windowsHide: true, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024});
  assert.equal(result.status, 0, result.error?.message || result.stderr);
  assert.match(result.stdout.slice(-2000), /<body>PASS<\/body>/);
  console.log('PASS report editor inline tokens and offline Chromium editing');
} finally {
  fs.rmSync(dir, {recursive: true, force: true, maxRetries: 3});
}
