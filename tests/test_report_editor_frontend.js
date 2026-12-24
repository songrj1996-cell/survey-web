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

  mount('8. **甲**\n\n乙\n\n丙\n\n丁');
  select(surface.querySelector('p').firstChild, 0, 0);
  button('ol').click();
  check(surface.firstChild.children.length === 2, '光标所在段落接续相邻编号');
  getSelection().setBaseAndExtent(surface.querySelector('p').firstChild, 0, surface.lastChild.firstChild, 1);
  document.dispatchEvent(new Event('selectionchange'));
  button('ol').click();
  check(surface.children.length === 1 && edit.markdown() === '8. **甲**\n9. 乙\n10. 丙\n11. 丁',
    '选中多段接续编号并保留原列表格式 ' + edit.markdown());
  mount('甲\n乙\n丙');
  select(surface.firstChild.firstChild);
  button('ol').click();
  check(edit.markdown() === '1. 甲\n\n乙\n丙', '编号后的普通正文不被阅读页并入列表');
  mount('8. 甲\n\n乙\n\n5. __丙__\n   4. 丁');
  getSelection().setBaseAndExtent(surface.querySelector('p').firstChild, 0, surface.querySelector('strong').firstChild, 0);
  document.dispatchEvent(new Event('selectionchange'));
  button('ol').click();
  check(edit.markdown() === '8. 甲\n9. 乙\n\n5) __丙__\n   4. 丁', '只合并上方列表，保留下方独立编号及嵌套原文');
  mount('1. 甲');
  select(surface.querySelector('li').firstChild);
  button('ol').click();
  check(!surface.querySelector('ol,ul') && edit.markdown() === '甲', '再次点击编号取消列表');

  const item = text => [...surface.querySelectorAll('li')].find(li => li.firstChild?.textContent === text);
  const menu = () => document.querySelector('.report-edit-number-menu');
  const menuOpen = () => !!menu()?.getClientRects().length;
  function mouse(li, type, offset = -12) {
    const rect = li.getBoundingClientRect();
    const clientX = rect.left + offset, clientY = rect.top + 8;
    const target = document.elementFromPoint(clientX, clientY);
    const event = new MouseEvent(type, {clientX, clientY, bubbles: true, cancelable: true,
      button: type === 'contextmenu' ? 2 : 0});
    target.dispatchEvent(event);
    return event;
  }
  function openNumberMenu(li) {
    check(getComputedStyle(mouse(li, 'mousemove').target).cursor === 'pointer', '悬停序号显示手型');
    check(mouse(li, 'mousedown').defaultPrevented && menuOpen(), '按下序号打开菜单并阻止选区跳动');
    mouse(li, 'mouseup');
    mouse(li, 'click');
    check(menuOpen(), '松开左键后编号菜单仍然打开');
    return {
      restart: menu().querySelector('[data-action="restart"]'),
      resume: menu().querySelector('[data-action="continue"]'),
      input: menu().querySelector('input[type="number"]'),
    };
  }
  mount('8) 甲\n9) 乙\n10) 丙');
  select(item('甲').firstChild);
  check(!mouse(item('乙'), 'mousedown', 6).defaultPrevented && !menuOpen(), '正文点击不触发编号菜单');
  const actions = openNumberMenu(item('乙'));
  check(actions.resume.disabled && getSelection().toString() === '甲' && !edit.dirty(), '无上方编号，打开菜单不修改选区或原文');
  check(getComputedStyle(mouse(item('乙'), 'mousemove', 6).target).cursor !== 'pointer', '离开序号恢复正文光标');
  actions.restart.click();
  check(!menuOpen() && surface.children.length === 2 && surface.lastChild.start === 1, '从中间重新编号');
  mount(edit.markdown());
  check(surface.firstChild.start === 8 && surface.lastChild.start === 1 && surface.lastChild.textContent === '乙丙',
    '拆分重开后保留两个独立编号');
  const adjacent = openNumberMenu(item('乙'));
  check(adjacent.restart.disabled && adjacent.resume.textContent.includes('接续为 9.'), '首项禁用重复重启并提示续号');
  adjacent.resume.click();
  check(surface.children.length === 1 && surface.firstChild.children.length === 3, '紧邻上方列表直接合并');
  openNumberMenu(item('甲')).restart.click();
  check(!surface.firstChild.hasAttribute('start') && edit.markdown() === '1. 甲\n2. 乙\n3. 丙', '首项重启移除 start');

  mount('8. 甲\n   - 子项\n9. 乙\n\n### 标题\n\n1. 丙\n2. 丁');
  const separated = openNumberMenu(item('丙'));
  check(separated.resume.textContent.includes('接续为 10.'), '跨标题接续时只计同级编号');
  separated.resume.click();
  check(surface.children[1].tagName === 'H3' && surface.lastChild.start === 10 && edit.markdown().endsWith('10. 丙\n11. 丁'),
    '跨标题保留独立列表并更新 Markdown');
  const start = openNumberMenu(item('丁')).input;
  check(start.min === '0' && start.value === '11', '起始编号显示当前序号');
  start.value = '0';
  start.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}));
  check(!menuOpen() && surface.lastChild.start === 0, '回车拆分并允许从零开始');
  mount(edit.markdown());
  check(item('丙').parentElement.start === 10 && item('丁').parentElement.start === 0, '相邻自定义起始值重开');
  mount('4. 甲\n\n说明\n\n8. 乙\n9. 丙\n10. 丁');
  openNumberMenu(item('丙')).resume.click();
  mount(edit.markdown());
  check(item('乙').parentElement.start === 8 && item('丙').parentElement.start === 5
    && item('丙').nextElementSibling === item('丁'), '跨正文从中间项拆分接续');

  mount('1. 父\n   补充\n   1. 子\n   2. 次子\n2. 同级');
  const childStart = openNumberMenu(item('子')).input;
  childStart.value = '6';
  childStart.dispatchEvent(new Event('change', {bubbles: true}));
  openNumberMenu(item('次子')).restart.click();
  mount(edit.markdown());
  check(item('子').parentElement.start === 6 && item('次子').parentElement.start === 1
    && item('父').querySelectorAll(':scope > ol').length === 2 && surface.children.length === 1,
    '带补充段落的列表拆分子级后保持缩进与两个起始值');

  function tab(text, shiftKey = false) {
    select(item(text).firstChild, 0, 0);
    const event = new KeyboardEvent('keydown', {key: 'Tab', shiftKey, bubbles: true, cancelable: true});
    surface.dispatchEvent(event);
    check(event.defaultPrevented, '列表内拦截 Tab');
  }
  const markerStyle = text => getComputedStyle(item(text)).listStyleType;
  mount('- 甲\n- 乙\n- 丙');
  tab('乙');
  check(markerStyle('甲') === 'disc' && markerStyle('乙') === 'circle'
    && getSelection().anchorNode === item('乙').firstChild, '圆点列表缩进后保留光标和子级样式');
  tab('乙', true);
  check(!edit.dirty(), '反缩进回到原圆点列表');
  mount('1. \n2. 子');
  tab('子');
  mount(edit.markdown());
  check(surface.querySelector('ol > li > ol > li') === item('子'), '父项为空时仍保留子级');
  mount('9. 甲\n10. 乙\n11. 丙\n12. 丁\n13. 戊');
  for (const text of ['乙', '丙', '丁', '丙']) tab(text);
  check(markerStyle('甲') === 'decimal' && markerStyle('乙') === 'lower-alpha' && markerStyle('丙') === 'lower-roman',
    '连续缩进进入同一子列表及三级编号');
  mount(edit.markdown());
  check(surface.querySelector('ol ol ol > li') === item('丙'), '三级编号重开');
  tab('丙', true);
  tab('乙', true);
  check(!item('甲').querySelector('ol') && item('乙').querySelector('ol')?.textContent === '丙丁', '反缩进保留后续子项并移除空列表');
  select(item('丙').firstChild);
  button('ul').click();
  check(button('ul').ariaPressed === 'true' && button('ol').ariaPressed === 'false' && markerStyle('丙') === 'circle',
    '只激活当前层的圆点列表按钮');
  check(edit.markdown() === '9. 甲\n10. 乙\n    - 丙\n    - 丁\n11. 戊', '整层切换保留兄弟项与父级');
  mount(edit.markdown());
  check(item('乙').querySelector('ul')?.textContent === '丙丁', '混合列表重开');
  select(item('丙').firstChild);
  button('ol').click();
  const nested = openNumberMenu(item('丙')).input;
  nested.value = '4';
  nested.dispatchEvent(new Event('change', {bubbles: true}));
  mount(edit.markdown());
  const sublist = item('乙').querySelector('ol');
  check(surface.firstChild.start === 9 && sublist?.start === 4 && sublist.textContent === '丙丁', '子级切回编号并修改起始值后重开');
  check(mouse(item('丙'), 'contextmenu', 6).defaultPrevented && menuOpen(), '右键打开编号菜单');
  document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}));
  check(!menuOpen(), 'Esc 关闭编号菜单');
  surface.style.position = 'fixed';
  surface.style.inset = 'auto 0 0';
  surface.style.minHeight = '0';
  openNumberMenu(item('戊'));
  check(menu().getBoundingClientRect().bottom <= item('戊').getBoundingClientRect().top, '窗口底部向上弹出不遮挡鼠标');
  document.body.click();
  surface.removeAttribute('style');
  openNumberMenu(item('甲'));
  surface.click();
  check(!menuOpen(), '点击外部关闭编号菜单');
  openNumberMenu(item('甲'));
  edit.destroy();
  check(!menu() && !mouse(item('甲'), 'mousedown').defaultPrevented && !menu(), '销毁移除菜单和事件监听');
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
