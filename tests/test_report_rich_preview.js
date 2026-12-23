// Offline page smoke test with the repository's existing browser test runtime.
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const {chromium} = require('playwright');

const read = file => fs.readFileSync(path.join(__dirname, '..', 'static', file), 'utf8');
const report = read('js/features/report.js');
const marked = process.env.REPORT_MARKED_PATH || path.join(path.dirname(require.resolve('marked')), 'marked.umd.js');
const preview = report.slice(report.indexOf('function manualPreviewHtml('));
const prepare = report.slice(report.indexOf('function prepareReportMarkdownForPreview('),
  report.indexOf('function removeLegacyStatsChartPayloads('));
const highlight = report.slice(report.indexOf('function applyCoreHighlight('),
  report.indexOf('// POSTWRITE_PLAYER_CASES_START'));

let browser;
test.before(async () => {
  browser = await chromium.launch({headless: true, executablePath: process.env.REPORT_TEST_BROWSER,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND']});
});
test.after(async () => browser?.close());

async function show(t, md) {
  const page = await browser.newPage();
  t.after(() => page.close());
  await page.route('**/*', route => route.abort());
  await page.setContent('<main id="report-content" data-manual="true" class="report-content markdown-body"></main>');
  await page.addStyleTag({content: read('style.css') + '\n' + read('report-sources.css')});
  await page.addScriptTag({path: marked});
  await page.addScriptTag({content: read('js/features/report-editor.js')});
  await page.addScriptTag({content: 'const $ = id => document.getElementById(id);' +
    'marked.setOptions({gfm: true, breaks: true});' + prepare + highlight + preview});
  await page.evaluate(md => {
    renderManualBody($('report-content'), manualPreviewHtml(prepareReportMarkdownForPreview(md)));
    applyCoreHighlight();
  }, md);
  return page;
}

test('manual preview retains six simultaneous styles through heading, core, list, quote and table decoration', async t => {
  const rich = '<span data-fg="red" data-bg="light-yellow"><u>~~***重点。***~~</u></span>';
  const page = await show(t, ['# ' + rich, '## 核心结论', '### ' + rich, '正文' + rich + '后文',
    '- ' + rich, '> ' + rich, '| 项目 |\n| --- |\n| ' + rich + ' |'].join('\n\n'));
  const actual = await page.locator('[data-fg]').evaluateAll(spans => spans.map(span => {
    const deepest = span.querySelector('strong em, em strong');
    return [span.parentElement.tagName, span.textContent, getComputedStyle(span).backgroundColor,
      getComputedStyle(deepest).color, getComputedStyle(deepest).fontStyle,
      Number(getComputedStyle(deepest).fontWeight) >= 600, getComputedStyle(deepest).webkitTextFillColor,
      getComputedStyle(span.querySelector('u')).textDecorationLine, getComputedStyle(span.querySelector('del')).textDecorationLine];
  }));
  assert.deepEqual(actual, ['H1', 'H3', 'P', 'LI', 'P', 'TD'].map(tag =>
    [tag, '重点。', 'rgb(255, 246, 122)', 'rgb(216, 57, 49)', 'italic', true,
      'rgb(216, 57, 49)', 'underline', 'line-through']));
});

test('untrusted styles and attributes are inert, inline and fenced code stay literal', async t => {
  const page = await show(t, [
    '<span data-fg="green" data-bg="unknown" onclick="bad()" style="background:red" align="left">允许</span>',
    '<span data-fg="constructor" data-bg="dark-gray" id="bad">底色</span>',
    '<img src=x onerror="bad()"><script>bad()</script><a href="javascript:bad()">禁用</a>',
    '<s>原有</s> <del>删除</del> <u onclick="bad()">下划线</u> 3~5',
    '`~~**代码**~~`', '~~~\n~~***原样***~~\n~~~',
  ].join('\n\n'));
  const article = page.locator('#report-content');
  assert.equal(await article.locator('script,img,[onclick],[style],[align],[id],[href]').count(), 0);
  assert.deepEqual(await article.locator('span').evaluateAll(nodes => nodes.map(n => n.outerHTML)), [
    '<span data-fg="green">允许</span>', '<span data-bg="dark-gray">底色</span>',
  ]);
  assert.deepEqual(await article.locator('s,del,u').allTextContents(), ['原有', '删除', '下划线']);
  assert.deepEqual((await article.locator('code').allTextContents()).map(s => s.trim()),
    ['~~**代码**~~', '~~***原样***~~']);
});
