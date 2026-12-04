// Browser acceptance with the production page and synthetic, loopback responses.
'use strict';
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const {EventEmitter, once} = require('node:events');
const path = require('node:path');

const project = path.resolve(__dirname, '..');
const root = path.join(project, '.test-artifacts', 'quick-postwrite-replacement');
const vendorFile = process.env.QUICK_TEST_MARKED;
assert(vendorFile && fs.statSync(vendorFile).isFile(), 'Supply the existing marked 12.0.0 browser asset');
const vendor = fs.readFileSync(vendorFile);
fs.mkdirSync(root, {recursive: true});
const run = fs.mkdtempSync(path.join(root, 'browser-'));
const temporary = path.join(run, 'tmp');
fs.mkdirSync(temporary);
process.env.TEMP = process.env.TMP = temporary;
const {chromium} = require('playwright');

const id = 'synthetic-quick';
const insightId = 'synthetic-insight';
const duplicateId = 'synthetic-quick-duplicate';
const linkedHistoryId = 'synthetic-history';
const insightMd = '# 合成观点洞察\n\n## 体验观察\n\n合成标准报告正文。';
const completedInsight = '# 合成当前报告\n\n## 调研背景\n\n合成研究背景。\n\n## 核心结论\n\n*本次调研共收集 109 份有效回复。合成样本说明。*\n\n### 总体判断\n\n合成当前结论。';
const legacyInsight = '# 合成历史报告\n\n## 核心结论\n\n> 本次调研共收集 99 份有效回复。\n\n合成标准报告正文。';
const insightVersion = {version: 1, kind: 'initial', report_mode: 'insight', report_status: 'complete'};
const insightPlan = {
  columns: [{index: 1, role: 'open_text', name: '体验'}],
  parts: [{name: '体验观察', column_indexes: [1]}],
};
const quickPlan = {
  ...insightPlan, parts: [{name:'初版快速分析大纲', column_indexes:[1]}],
  analysis_focus: {
    core_question:'合成核心问题', report_organization:'按使用场景组织',
    supporting_analyses:['比较关键体验'], evidence_role:'以原文解释原因',
    expected_deliverables:['给出调整方向'], avoid_structures:['避免逐题罗列'],
  },
};
const revisedPlan = {
  ...quickPlan, parts: [{name:'修订后的快速大纲', column_indexes:[1]}],
  analysis_focus:{...quickPlan.analysis_focus, report_organization:'按体验阶段组织'},
};
const multilingual = '印尼语 "Makan tuh!", 他加禄语 \'Paldo!\'、中文“入口？”都有相近用法。';
const htmlClaim = '另有玩家提及 <em>不同名称</em>。';
const blocks = [
  ['# 合成快速总结', 'title'],
  ['## 三、核心结论', 'title'],
  ['**1.** 本次验证使用合成原文。 合成报告保留第二条结论。', ['本次验证使用合成原文。', '合成报告保留第二条结论。']],
  ['**典型玩家案例｜R2：**合成玩家专用原文。', 'case'],
  ['2. 有序列表主观点。\n   - 有序列表子结论。', ['有序列表主观点。', '- 有序列表子结论。']],
  ['3.', []],
  ['独立编号主观点。', ['独立编号主观点。']],
  [multilingual, [multilingual]],
  ['- 相邻子列表统计有 3 人。\n- 相邻子列表也有结论。', ['- 相邻子列表统计有 3 人。', '- 相邻子列表也有结论。']],
  ['## 体验观察', 'title'],
  ['章节导语也有结论。', ['章节导语也有结论。']],
  ['### 4.4 评分细节', 'title'],
  ['玩家喜欢卡牌设计。 有 7 人给出高分。', ['玩家喜欢卡牌设计。', '有 7 人给出高分。']],
  [htmlClaim, [htmlClaim]],
  ['**典型玩家案例｜R2：**小节里保留的合成玩家原文。', 'case'],
  ['## 其他发现', 'title'],
  ['匹配过程耗时较长。', ['匹配过程耗时较长。']],
];
const reportMd = blocks.map(([markdown]) => markdown).join('\n\n');
const auditIndex = blocks.map(([, entries], i) => {
  const id = 'B' + String(i + 1).padStart(4, '0');
  return Array.isArray(entries) ? {id, sentences: entries.map((original, j) =>
    ({id: id + '-S' + String(j + 1).padStart(3, '0'), original}))} : {id, sentences:[], excluded: entries};
});
const candidates = auditIndex.flatMap(block => block.sentences.map(item => ({...item, block_ids:[block.id]})));
const completed = new Set();
const writerCall = {stage:'writer', actual_model:'合成写作模型', usage_complete:true, usage:{total_tokens:150}};
const auditCalls = [];
let nextAuditGate = null;
const sources = [
  {response_id: 'q1/r2', question_key: '1', question: '体验', text: 'Synthetic answer', ids: {玩家: 'A-147'}, profile: {段位: 'Gold'}},
  {response_id: 'q2/r2', question_key: '2', question: '偏好', text: '偏好一', ids: {}, profile: {}},
];
const input = {
  report_engine: 'postwrite-v1',
  source_questions: sources.map(item => ({question_key: item.question_key, question: item.question, sources: [item]})),
};
const summary = {version: 1, kind: 'initial', report_mode: 'quick', report_status: 'partial'};
const events = [], steps = [], errors = [];
let failed = false, translations = 0, googleAvailable = false;
const familiesPath = '/api/questionnaire-sources/google-forms/families';
const localEntryId = 'synthetic-local-entry';
const externalEntryId = 'synthetic-crosstab-entry';
const googleEntryId = 'synthetic-google-entry';
const columnFixtures = [
  {role:'open_text', column_indexes:[0], name:'Any feedback?', name_zh:'体验建议', response_count:2, low_confidence:true, options:['禁止展示的开放题原文']},
  {role:'single_choice', column_indexes:[1], name:'模式偏好', response_count:2, options:['甲', '乙']},
  {role:'matrix_scale', column_indexes:[2, 3], name:'维度评价', response_count:2, rows:['画面', '音效'], options:['不展示量表数值']},
  {role:'scale', column_indexes:[4], name:'整体满意度', options:['不展示量表数值']},
];
let releaseColumns;
const columnsGate = new Promise(resolve => { releaseColumns = resolve; });
const entryData = (session_id, filename, extra = {}) => ({
  session_id, filename, headers: ['体验建议', '模式偏好', '画面', '音效', '整体满意度'],
  total_rows: 2, mode: 'standard', stats_source:'python', ...extra,
});
const mime = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css'};
const generationFixtures = new Map();
function generationFixture(id) {
  const signals = new EventEmitter();
  const fixture = {
    reportStreams: [],
    stopRequests: 0,
    async connection(index) {
      while (!this.reportStreams[index]) await once(signals, 'report', {signal: AbortSignal.timeout(10000)});
      return this.reportStreams[index];
    },
    async statsConnection() {
      if (!this.stats) await once(signals, 'stats', {signal: AbortSignal.timeout(10000)});
      return this.stats;
    },
    serve(res, action) {
      if (action === 'stats') {
        this.stats = res;
        signals.emit('stats');
      } else if (action === 'cancel') {
        this.stopRequests++;
        res.writeHead(200, {'Content-Type': 'application/json'}).end('{"ok":true,"cancelled":true}');
      } else {
        res.writeHead(200, {'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-cache'});
        const send = event => res.write('data: ' + JSON.stringify(event) + '\n\n');
        send({type:'session_ready', session_id:id});
        this.reportStreams.push({send, close: () => res.end()});
        signals.emit('report');
      }
    },
  };
  generationFixtures.set(id, fixture);
  return fixture;
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://localhost');
  const match = url.pathname.match(/^\/api\/(stats|report)\/(synthetic-step4-[a-z0-9-]+)(\/cancel)?$/);
  if (match && generationFixtures.has(match[2])) {
    return generationFixtures.get(match[2]).serve(res, match[3] ? 'cancel' : match[1]);
  }
  const base = path.join(project, 'static');
  const file = url.pathname === '/' ? path.join(base, 'index.html') : path.resolve(base, '.' + url.pathname.slice('/static'.length));
  if (!file.startsWith(base + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    res.writeHead(404).end();
    return;
  }
  res.writeHead(200, {'Content-Type': (mime[path.extname(file)] || 'application/octet-stream') + '; charset=utf-8'});
  fs.createReadStream(file).pipe(res);
});

function json(route, value) {
  return route.fulfill({json: value});
}
function sse(route, values) {
  return route.fulfill({contentType: 'text/event-stream', body: values.map(value => 'data: ' + JSON.stringify(value) + '\n\n').join('')});
}

function trackBrowserErrors(page, origin) {
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => {
    if (message.type() === 'error' && message.location().url.startsWith(origin + '/static/')) {
      errors.push(message.text());
    }
  });
}

async function verifySurveyEntry(context, origin) {
  const fresh = async () => {
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    trackBrowserErrors(page, origin);
    await page.setViewportSize({width:1440, height:950});
    await page.goto(origin);
    return page;
  };
  const file = name => ({name, mimeType:'application/octet-stream', buffer: Buffer.from('synthetic')});
  const setFile = (page, field, name) => page.locator('#qe-' + field).setInputFiles(file(name));
  const local = await fresh();
  const picker = local.locator('#qe-entry-picker');
  const title = local.locator('#qe-entry-title');
  const blocked = local.locator('#qe-link-tab');
  const statistics = local.locator('[data-entry-focus="statistics"]');
  const quick = local.locator('[data-entry-focus="quick"]');
  const optionalFiles = local.locator('#qe-optional-files');
  const upload = local.locator('#qe-upload');
  await local.waitForFunction(() => document.getElementById('qe-link-status').textContent.includes('仍在适配中'));
  const titleOffset = () => title.evaluate(heading =>
    heading.getBoundingClientRect().top - heading.closest('#panel-1').getBoundingClientRect().top);
  const pickerTitleY = await titleOffset();
  await local.screenshot({animations:'disabled', path:path.join(run, 'entry-picker-light.png')});
  assert.equal(await blocked.getAttribute('aria-disabled'), 'true');
  // ARIA-disabled prevents Playwright's default click, so send real pointer input.
  const disabledBox = await blocked.boundingBox();
  await local.mouse.click(disabledBox.x + disabledBox.width / 2, disabledBox.y + 32);
  assert(await picker.isVisible());
  assert.match(await local.locator('#qe-upload-status').innerText(), /仍在适配中/);
  await local.locator('#qe-local-tab').click();
  assert(Math.abs(await titleOffset() - pickerTitleY) < 1, 'Subview heading starts at the same height');
  assert.equal(await optionalFiles.getAttribute('open'), null);
  assert.equal(await local.locator('.required-dropzone').count(), 1);
  assert(await upload.isDisabled());
  await local.locator('#qe-focus-preview > summary').click();
  assert(await local.locator('#qe-focus-outline').isVisible());
  await local.evaluate(() => document.querySelector('.main').scrollTop = 0);
  await local.screenshot({animations:'disabled', path:path.join(run, 'entry-local-light.png')});
  await local.setViewportSize({width:390, height:880});
  await local.evaluate(() => applyTheme('dark'));
  assert(await local.locator('#qe-focus-panel').evaluate(el =>
    el.scrollWidth === el.clientWidth && getComputedStyle(el.querySelector('.qe-focus-options')).gridTemplateColumns.split(' ').length === 1));
  await local.screenshot({animations:'disabled', path:path.join(run, 'entry-local-dark-mobile.png')});
  await local.setViewportSize({width:1440, height:950});
  await local.evaluate(() => applyTheme('light'));
  await setFile(local, 'responses', 'synthetic.xlsx');
  assert(await upload.isEnabled(), 'responses alone are enough');
  await local.locator('#qe-platform').selectOption('bested');
  assert.notEqual(await optionalFiles.getAttribute('open'), null);
  await quick.click();
  await setFile(local, 'statistics', 'crosstab.xlsx');
  assert(await upload.isDisabled());
  assert(await local.locator('#qe-upload-rule').isVisible());
  assert.equal(await statistics.getAttribute('aria-checked'), 'true');
  assert(await quick.isDisabled());
  await setFile(local, 'questionnaire', 'questionnaire.xlsx');
  assert(await upload.isEnabled());
  assert(await local.locator('#qe-platform').isDisabled());
  await local.locator('#qe-unlock-statistics').click();
  assert.equal(await quick.getAttribute('aria-checked'), 'true', 'restores the previous report preference');
  await local.locator('#qe-back-picker').click();
  assert(await picker.isVisible());
  await local.locator('#qe-local-tab').click();
  assert.equal(await local.locator('[data-entry-name="questionnaire"]').innerText(), 'questionnaire.xlsx');
  await upload.click();
  const loader = local.locator('#qe-columns-status');
  await loader.waitFor();
  assert(await local.locator('#qe-columns-panel').isHidden());
  const fields = local.locator('#context-form-wrap textarea');
  for (let index = 0; index < 4; index++) await fields.nth(index).fill('识别期间输入 ' + index);
  assert.equal(await local.locator('#qe-confirm-focus').innerText(), '快速总结');
  await local.locator('#qe-change-focus').click();
  await statistics.click();
  assert.equal(await local.locator('#qe-confirm-focus').innerText(), '统计解读');
  await local.locator('#qe-change-focus').click();
  await fields.last().focus();
  releaseColumns();
  await loader.waitFor({state:'hidden'});
  assert(await fields.last().evaluate(field => field === document.activeElement));
  for (let index = 0; index < 4; index++) assert.equal(await fields.nth(index).inputValue(), '识别期间输入 ' + index);
  const row = local.locator('.col-row--pending');
  assert.match(await row.innerText(), /原表头：Any feedback\?/);
  assert.equal(await row.locator('.qe-question-preview').count(), 0);
  assert.equal(await row.locator('[data-question-type] option').count(), 10);
  assert(await row.locator('.qe-response-count').evaluate(count =>
    count.matches('.qe-question-controls > :first-child') && count.nextElementSibling.matches('.qe-type-toggle')));
  assert.match(await local.locator('.col-row--role-single_choice .qe-question-preview').innerText(), /甲/);
  assert.match(await local.locator('.col-row--role-matrix_scale .qe-question-preview').innerText(), /画面/);
  assert.equal(await local.locator('.col-row--role-scale .qe-question-preview').count(), 0);
  await local.evaluate(() => document.querySelector('.main').scrollTop = 0);
  await local.screenshot({animations:'disabled', path:path.join(run, 'entry-confirmation-light.png')});
  await row.getByRole('button', {name:'编辑'}).click();
  await local.locator('#qe-editor-discard').click();
  await row.getByRole('button', {name:'编辑'}).click();
  await local.locator('#qe-editor-save').click();
  await local.locator('#qe-column-editor').waitFor({state:'hidden'});
  await local.locator('#step-bar-2 [data-survey-step="1"]').click();
  assert(await local.locator('#qe-entry-content').evaluate(el => el.inert));
  const reached = local.locator('#step-bar-1 .step-bar__item--reached');
  assert.equal(await reached.locator('.step-bar__num').innerText(), '2');
  await reached.click();
  assert.equal(await local.locator('#step-bar-2 .step-bar__item--done .step-bar__num').innerText(), '✓');
  await local.close();

  const external = await fresh();
  await external.locator('#qe-local-tab').click();
  await setFile(external, 'responses', 'synthetic.xlsx');
  await setFile(external, 'questionnaire', 'questionnaire.xlsx');
  await setFile(external, 'statistics', 'crosstab.xlsx');
  await external.locator('#qe-upload').click();
  const unlock = external.locator('#qe-return-upload');
  await unlock.waitFor();
  assert.equal(await external.locator('#qe-confirm-focus').innerText(), '统计解读');
  assert(await external.locator('#qe-change-focus').isHidden());
  assert(await external.locator('#qe-columns-status').isHidden());
  await external.locator('#ctx-problem').fill('跑数表背景草稿');
  await unlock.click();
  assert(await external.locator('#qe-local-panel').isVisible());
  await external.locator('#qe-unlock-statistics').click();
  assert.equal(await external.locator('[data-entry-name="responses"]').innerText(), 'synthetic.xlsx');
  assert.equal(await external.locator('[data-entry-name="questionnaire"]').innerText(), 'questionnaire.xlsx');
  await external.locator('#qe-upload').click();
  await external.locator('#btn-start-plan').waitFor();
  assert.equal(await external.locator('#ctx-problem').inputValue(), '跑数表背景草稿');
  await external.close();

  googleAvailable = true;
  const google = await fresh();
  await google.waitForFunction(() => document.getElementById('qe-link-badge').textContent === '可连接');
  await google.locator('#qe-link-tab').click();
  assert.equal(await google.locator('#qe-link-panel #qe-focus-panel').count(), 1);
  await google.evaluate(() => Object.defineProperty(navigator.clipboard, 'writeText', {
    configurable:true, value: async text => { window.copiedServiceAccount = text; },
  }));
  await google.locator('#qe-copy-account').click();
  assert.equal(await google.evaluate(() => window.copiedServiceAccount), await google.locator('#qe-service-account').innerText());
  await google.locator('#qsrc-title').fill('合成多语言调研');
  await google.locator('#qsrc-add-variant').click();
  await google.locator('[data-qsrc-field="source_label"]').first().fill('英文核心群');
  for (const [index, formId] of ['synthetic-core', 'synthetic-social'].entries()) {
    await google.locator('[data-qsrc-field="form_url"]').nth(index).fill('https://docs.google.com/forms/d/' + formId + '/edit');
  }
  await google.locator('#qsrc-save-family').click();
  await google.getByText('已通过', {exact:true}).waitFor();
  await google.locator('[data-entry-focus="quick"]').click();
  await google.locator('#qe-link-continue').getByRole('button', {name:'读取回答并进入数据确认'}).click();
  await google.waitForFunction(() => !document.getElementById('btn-start-plan').disabled);
  assert.equal(await google.locator('#qe-confirm-source').innerText(), 'Google Form Link');
  assert.equal(await google.locator('#qe-confirm-focus').innerText(), '快速总结');
  await google.close();
  steps.push('Import picker, both sources, report preferences, external lock, column loading and background recovery');
}

async function verifyReportResizer(page) {
  await page.setViewportSize({width:1440, height:900});
  const divider = page.locator('#report-resizer');
  const qa = page.locator('#qa-side');
  const report = page.locator('#panel-5 .report-document');
  const pill = divider.locator('.report-resizer__pill');
  await divider.waitFor();
  const initialWidth = (await qa.boundingBox()).width;
  const target = await divider.boundingBox();
  const y = target.y + target.height / 2;
  await page.mouse.move(target.x + target.width / 2, y);
  await page.mouse.down();
  await page.mouse.move(8, y, {steps:8});
  assert.match(await pill.innerText(), /报告 \d+% ｜ 追问 \d+%/);
  assert(Math.abs((await report.boundingBox()).width - 360) <= 1);
  await page.mouse.move(1420, y, {steps:8});
  assert(Math.abs((await qa.boundingBox()).width - 260) <= 1);
  await page.mouse.up();
  assert(await pill.isHidden());
  await divider.dblclick();
  await page.waitForFunction(width => Math.abs(document.getElementById('qa-side').getBoundingClientRect().width - width) < 1, initialWidth);
  assert.equal(await qa.evaluate(el => el.style.width), '');
  await page.screenshot({animations:'disabled', path:path.join(run, 'report-divider-desktop.png')});
  await divider.press('Home');
  await page.waitForFunction(() => document.getElementById('qa-side').getBoundingClientRect().width > 500);
  await page.setViewportSize({width:1080, height:900});
  await page.waitForFunction(() => document.querySelector('#panel-5 .report-document').getBoundingClientRect().width >= 359.5);
  await page.locator('#btn-qa-wide').click();
  await divider.waitFor({state:'hidden'});
  await page.waitForFunction(() => {
    const side = document.getElementById('qa-side');
    return Math.abs(side.getBoundingClientRect().width - side.parentElement.clientWidth) < 1;
  });
  await page.locator('#btn-qa-wide').click();
  await divider.waitFor();
  await page.locator('#btn-qa-collapse').click();
  await divider.waitFor({state:'hidden'});
  await page.locator('#btn-qa-collapse').click();
  await divider.waitFor();
  await page.setViewportSize({width:900, height:900});
  await divider.waitFor({state:'hidden'});
  await page.waitForFunction(() => document.getElementById('qa-side').style.width === '');
  await page.waitForFunction(() => {
    const side = document.getElementById('qa-side');
    return Math.abs(side.getBoundingClientRect().width - side.parentElement.clientWidth) < 1;
  });
  steps.push('Pointer capture, split minimum widths, double-click, resize, full-width and collapsed follow-up');
}

async function verifyReportGeneration(context, origin) {
  const names = page => page.locator('#report-phase-track strong').allTextContents();
  const previewText = page => page.locator('#report-stream-content').innerText();
  const stateIs = (page, state) => page.locator(`#report-generation-card[data-state="${state}"]`).waitFor();
  const start = async (width, mode, sampleCount, suffix = mode) => {
    const id = `synthetic-step4-${width}-${suffix}`;
    const fixture = generationFixture(id);
    const page = await context.newPage();
    trackBrowserErrors(page, origin);
    page.setDefaultTimeout(10000);
    await page.setViewportSize({width, height:900});
    await page.goto(origin);
    await page.evaluate(({id, mode, sampleCount}) => {
      state.sessionId = id;
      state.mode = 'standard';
      state.reportMode = mode;
      state.sessionReport.sampleCount = sampleCount;
      void runStats();
    }, {id, mode, sampleCount});
    await stateIs(page, 'running');
    return {page, fixture, id};
  };

  const checkLayout = async (page, count, width) => {
    const layout = await page.locator('#panel-4').evaluate(panel => {
      const box = id => document.getElementById(id).getBoundingClientRect();
      const headings = box('report-generation-title');
      const action = box(document.getElementById('btn-report-retry').hidden ? 'btn-report-cancel' : 'btn-report-retry');
      const card = box('report-generation-card');
      const preview = box('report-stream-container');
      const phases = [...panel.querySelectorAll('.report-phase')];
      const phaseColumns = new Set(phases.map(node => Math.round(node.getBoundingClientRect().left))).size;
      return {
        aligned: Math.abs(card.left - preview.left) < 1 && Math.abs(card.width - preview.width) < 1,
        buttonAligned: Math.abs(headings.top - action.top) < 4 && Math.abs(action.right - card.right) < 1,
        fits: panel.scrollWidth <= panel.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth + 1,
        phaseColumns,
      };
    });
    assert.deepEqual(layout, {aligned:true, buttonAligned:true, fits:true, phaseColumns:width < 600 ? 1 : count});
  };
  const standard = (phase, message, extra = {}) => ({type:'analysis_progress', phase, message, status:'active', ...extra});
  const reportDone = {type:'report_done', report_md:insightMd, ...insightVersion, versions:[insightVersion]};

  for (const width of [1440, 390]) {
    const {page, fixture} = await start(width, 'quick', 149);
    const stream = await fixture.connection(0);
    const skeleton = page.locator('#report-preview-skeleton');
    assert.equal(await skeleton.isVisible(), true);
    assert.equal(await previewText(page), '');
    assert.equal(await page.locator('#report-preview-status').innerText(), '等待首段内容输出…');
    assert.match(await page.locator('#report-generation-elapsed').innerText(), /^已等待 \d+:\d{2}$/);
    assert.deepEqual(await names(page), ['整份写作', 'Python 自动量表校验']);
    stream.send(standard('postwrite', '容量预估已结束，报告继续生成', {
      stage:'writer_capacity', writer_capacity:{status:'sufficient', occupancy_percent:39.7,
        message:'容量预估：39.7%（含输出预留）', impact:'预估值仅供参考。'},
    }));
    stream.send(standard('postwrite', '正在写作的运行日志', {stage:'writer'}));
    const writingUsage = {models_used:['合成写作模型'], call_count:1, total_tokens:150, usage_reported_call_count:1};
    stream.send({type:'report_llm_status', report_llm_usage:{totals:writingUsage, phases:{writing:writingUsage}}});
    await page.locator('#report-writer-capacity').getByText('容量余量充足 · 39.7%').waitFor();
    await page.locator('#report-llm-total').getByText(/合成写作模型.*150/).waitFor();
    await page.locator('#report-generation-details summary').click();
    await page.locator('#report-generation-detail-body').getByText('预估值仅供参考。').waitFor();
    assert.match(await page.locator('#report-generation-detail-body').innerText(), /合成写作模型[\s\S]*150/);
    assert.equal(await previewText(page), '');
    await page.locator('#report-generation-details summary').click();
    await checkLayout(page, 2, width);
    await page.screenshot({animations:'disabled', path:path.join(run, `step4-${width}-quick-waiting.png`)});

    await page.locator('#step-bar-4 [data-survey-step="3"]').click();
    await page.locator('#panel-3').waitFor();
    await page.locator('#step-bar-3 [data-survey-step="4"]').click();
    await stateIs(page, 'running');
    assert.equal(await skeleton.isVisible(), true);

    stream.send({type:'chunk', content:'\n\n'});
    assert.equal(await skeleton.isVisible(), true);
    stream.send({type:'chunk', content:'## 合成核心结论\n\n首段正文。'});
    await page.locator('#report-stream-content h2').getByText('合成核心结论').waitFor();
    await stateIs(page, 'streaming');
    assert.match(await page.locator('#report-generation-elapsed').innerText(), /^已耗时 /);
    assert.equal(await skeleton.isVisible(), false);
    await page.screenshot({animations:'disabled', path:path.join(run, `step4-${width}-quick-streaming.png`)});

    await page.evaluate(() => openHistoryEntry('synthetic-step4-history'));
    await page.locator('#report-content').getByText('合成标准报告正文。').waitFor();
    stream.send({type:'chunk', content:'\n\n切页期间生成的正文。'});
    await page.locator('#btn-report-back-session').click();
    await stateIs(page, 'streaming');
    await page.locator('#report-stream-content').getByText('切页期间生成的正文。').waitFor();
    assert.match(await previewText(page), /首段正文/);
    assert.doesNotMatch(await previewText(page), /容量预估|写作的运行日志/);

    stream.send(standard('postwrite', '正在运行 Python 校验', {stage:'comparison'}));
    await page.locator('#report-stream-count').getByText('第 2 / 2 步').waitFor();
    stream.send({type:'error', message:'模型响应超时'});
    stream.close();
    await stateIs(page, 'interrupted');
    assert.match(await page.locator('#report-stream-status-title').innerText(), /模型响应超时/);
    assert.equal(await page.locator('#toast-container').getByText(/模型响应超时/).count(), 0);
    assert.match(await page.locator('#report-generation-elapsed').innerText(), /^中断于 /);
    assert.match(await previewText(page), /首段正文/);
    assert.equal(await page.locator('#btn-report-cancel').isVisible(), false);
    assert.equal(await page.locator('#report-generation-details summary').evaluate(summary => {
      const toggle = summary.querySelector('.report-generation-details__toggle').getBoundingClientRect();
      return Math.abs(toggle.right - summary.getBoundingClientRect().right) < 1;
    }), true);
    await checkLayout(page, 2, width);
    await page.screenshot({animations:'disabled', path:path.join(run, `step4-${width}-interrupted.png`)});
    await page.locator('#btn-report-retry').click();
    const retry = await fixture.connection(1);
    await stateIs(page, 'running');
    assert.equal(await page.locator('#report-writer-capacity').isVisible(), false);
    assert.equal(await previewText(page), '');
    retry.send({type:'chunk', content:'重试后生成的合成正文。'});
    await page.locator('#report-stream-content').getByText('重试后生成的合成正文。').waitFor();
    const cancelResult = page.waitForResponse(response => response.url().endsWith('/cancel'));
    await page.locator('#btn-report-cancel').click();
    await cancelResult;
    assert.equal(fixture.stopRequests, 1);
    assert.equal(await page.locator('#btn-report-cancel').isDisabled(), true);
    retry.send({type:'cancelled', message:'已停止生成'});
    retry.close();
    await stateIs(page, 'interrupted');
    assert.match(await page.locator('#report-stream-status-title').innerText(), /已停止生成/);
    assert.match(await previewText(page), /重试后生成/);
    await page.close();

    for (const [mode, sampleCount] of [['insight', 500], ['statistics', 501]]) {
      const large = sampleCount > 500;
      const {page, fixture} = await start(width, mode, sampleCount);
      const stats = await fixture.statsConnection();
      assert.deepEqual(await names(page), large
        ? ['逐题主题分析', '跨题观点归纳', '报告撰写', '校验并保存']
        : ['计算统计数据', 'AI 逐章撰写报告']);
      assert.equal(await page.locator('#report-stream-status-title').innerText(), '正在计算统计数据');
      await checkLayout(page, large ? 4 : 2, width);
      stats.writeHead(200, {'Content-Type':'application/json'}).end('{}');
      const stream = await fixture.connection(0);
      stream.send(standard('themes', '逐题提炼正在运行', {status:large ? 'active' : 'skipped'}));
      if (large) {
        await page.locator('#report-stream-count').getByText('第 1 / 4 阶段').waitFor();
        stream.send(standard('synthesis', '正在归纳共同观点'));
        await page.locator('#report-stream-count').getByText('第 2 / 4 阶段').waitFor();
      }
      stream.send(standard('writing', '准备分章写作'));
      stream.send({type:'progress', message:'分章生成 2/4：合成体验章节'});
      stream.send({type:'chunk', content:insightMd});
      await page.locator('#report-stream-content').getByText('合成标准报告正文。').waitFor();
      await page.locator('#report-stream-count').getByText(large ? '第 3 / 4 阶段' : '第 2 / 2 步').waitFor();
      assert.equal(await page.locator('.report-phase--completed').count(), large ? 2 : 1);
      assert.doesNotMatch(await previewText(page), /准备分章写作|正在撰写报告|正在归纳共同观点/);
      await page.screenshot({animations:'disabled', path:path.join(run, `step4-${width}-${large ? 'large' : 'standard'}.png`)});
      stream.send(standard('finalize', '核对引用并保存'));
      await page.locator('#report-stream-count').getByText(large ? '第 4 / 4 阶段' : '第 2 / 2 步').waitFor();
      await page.evaluate(() => openHistoryEntry('synthetic-step4-history'));
      await page.locator('#report-content').getByText('合成标准报告正文。').waitFor();
      assert.equal(await page.locator('#btn-report-postwrite-review').evaluate(button =>
        button.hidden && getComputedStyle(button).display === 'none'), true);
      assert.equal(await page.locator('#report-content h2 + .core-sample-note + .core-summary-box').count(), 1);
      await page.evaluate(() => setViewStep(4));
      assert.deepEqual(await page.evaluate(() => [state.viewMode, state.historyId]), ['session', null]);
      if (large) await page.evaluate(() => { state.viewMode = 'history'; });
      stream.send({...reportDone, report_mode:mode, report_md:completedInsight});
      stream.close();
      await page.locator('#panel-5 #report-content').getByText('合成当前结论。').waitFor();
      assert.deepEqual(await page.evaluate(() => [state.viewMode, state.currentStep, state.viewStep]), ['session', 5, 5]);
      const note = page.locator('#report-content .core-sample-note--under-bg');
      assert.equal(await note.count(), 1);
      assert.deepEqual(await note.evaluate(element => {
        const heading = element.nextElementSibling;
        const box = heading.nextElementSibling;
        const style = getComputedStyle(element);
        return [heading.textContent, heading.parentElement.id, box.classList.contains('core-summary-box'),
          style.fontSize, style.fontStyle, style.borderTopStyle,
          getComputedStyle(box.firstElementChild).marginTop];
      }), ['核心结论', 'report-content', true, '12.5px', 'italic', 'solid', '0px']);
      if (!large) {
        await page.locator('#report-content').screenshot({
          animations: 'disabled', path: path.join(run, 'report-opening-' + width + '.png'),
        });
      }
      await page.evaluate(() => openHistoryEntry('synthetic-step4-history'));
      await page.locator('#report-content').getByText('合成标准报告正文。').waitFor();
      await page.evaluate(() => { setViewStep(4); setViewStep(5); });
      await page.locator('#report-content').getByText('合成当前结论。').waitFor();
      await page.close();
    }
  }

  const {page, fixture} = await start(390, 'statistics', 500, 'cancel-stats');
  const stats = await fixture.statsConnection();
  await page.locator('#btn-report-cancel').click();
  assert.equal(await page.locator('#btn-report-cancel').innerText(), '正在停止…');
  stats.writeHead(200, {'Content-Type':'application/json'}).end('{}');
  await stateIs(page, 'interrupted');
  assert.equal(fixture.reportStreams.length, 0);
  assert.equal(fixture.stopRequests, 0);
  assert.equal(await page.locator('#report-preview-status').innerText(), '中断前尚未生成正文');
  await page.close();
  steps.push('Step 4 desktop and narrow: waiting, streaming, capacity and model usage, history and step restoration, timeout retry, active cancellation, 500/501 sample layouts, and stop before writing');
}

async function main() {
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  const origin = 'http://127.0.0.1:' + server.address().port;
  const browser = await chromium.launch({channel: 'chrome', headless: true,
    downloadsPath: path.join(run, 'downloads'), args: ['--disable-background-networking']});
  try {
    const context = await browser.newContext({viewport: {width: 390, height: 880}, locale: 'zh-CN'});
    await context.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.hostname === 'cdn.jsdelivr.net' && url.pathname === '/npm/marked@12.0.0/marked.min.js') {
        return route.fulfill({body: vendor, contentType: 'text/javascript'});
      }
      if (url.origin !== origin) return route.abort('blockedbyclient');
      // This fixture exercises the original foreground stream and audit resume.
      // The detached report transport uses its own server-backed browser smoke.
      if (url.pathname === '/static/js/features/report-jobs.js') {
        return route.fulfill({body: '', contentType: 'text/javascript'});
      }
      if (url.pathname === '/api/history/synthetic-step4-history') {
        return json(route, {mode:'survey', report_md:legacyInsight, report_mode:'insight', version:1});
      }
      if (/^\/api\/(stats|report)\/synthetic-step4-/.test(url.pathname)) return route.continue();
      if (!url.pathname.startsWith('/api/')) return route.continue();
      events.push({method: req.method(), path: url.pathname, query: url.search, body: req.postData()});
      if (url.pathname === '/api/questionnaire-sources/capabilities') {
        return json(route, {google_forms_connection: true, google_forms_unified_analysis: googleAvailable});
      }
      if (url.pathname === familiesPath) {
        if (req.method() === 'GET') return json(route, {items:[]});
        return json(route, {family_id:'synthetic-family', status:'ready', variant_count:2, languages:[], source_labels:['英文核心群','合成社媒问卷'],
          canonical_question_count:5, diagnostics:[]});
      }
      if (url.pathname === familiesPath + '/synthetic-family/analysis-sessions') {
        return json(route, entryData(googleEntryId, '合成多语言调研', {questionnaire_family_id:'synthetic-family', languages:[]}));
      }
      if (url.pathname === '/api/upload/crosstab') {
        return json(route, entryData(externalEntryId, 'synthetic.xlsx', {mode:'crosstab', source_type:'bested',
          stats_source:'external_crosstab', crosstab_questions:5, crosstab_segments:['总体']}));
      }
      if (url.pathname === '/api/upload') return json(route, entryData(localEntryId, 'synthetic.xlsx'));
      for (const session of [localEntryId, externalEntryId, googleEntryId]) {
        if (url.pathname === '/api/report/' + session + '/options') return json(route, {quick_enabled:true});
        if (url.pathname === '/api/columns/' + session) {
          if (session === localEntryId) await columnsGate;
          return sse(route, [{type:'columns_ready', columns:columnFixtures}]);
        }
      }
      const duplicateReport = '/api/report/' + duplicateId;
      if (url.pathname === '/api/analysis-settings/' + duplicateId) {
        return json(route, {mode:'standard', report_mode:'quick', stats_source:'python'});
      }
      if (url.pathname === '/api/survey-context/' + duplicateId) {
        return json(route, {duplicate_report:{history_id:linkedHistoryId, title:'合成旧快速总结', active_version:1}});
      }
      if (url.pathname === duplicateReport + '/options') return json(route, {quick_enabled:true, report_mode:'quick'});
      if (url.pathname === duplicateReport + '/prepare-rerun') {
        return json(route, {skip_plan:false, history_id:linkedHistoryId, report_mode:'quick', plan:revisedPlan,
          headers:['ID','体验'], base_version:1, target_version:2, instruction:'补充旧版场景'});
      }
      if (url.pathname === '/api/plan/confirm' && req.postDataJSON().session_id === duplicateId) {
        return json(route, {approved:true});
      }
      if (url.pathname === duplicateReport && req.method() === 'GET') {
        const version = {...summary, version:2, base_version:1, kind:'regenerate'};
        return sse(route, [{type:'report_done', report_md:'# 合成历史重跑\n\n已按确认方案写作。', ...version,
          history_id:linkedHistoryId, active_version:2, selected_version:2, versions:[summary, version]}]);
      }
      const insight = '/api/report/' + insightId;
      if (url.pathname === insight + '/options') return json(route, {quick_enabled: true, report_mode: 'insight'});
      if (url.pathname === '/api/analysis-settings/' + insightId) {
        return json(route, {mode: 'standard', report_mode: 'insight', stats_source: 'python'});
      }
      if (url.pathname === '/api/plan/confirm' && req.postDataJSON().session_id === insightId) {
        return json(route, {approved: true});
      }
      if (url.pathname === '/api/stats/' + insightId && req.method() === 'POST') return json(route, {});
      if (url.pathname === insight && req.method() === 'GET') {
        const progress = (phase, phase_index, message, extra = {}) =>
          ({type:'analysis_progress', phase, phase_index, phase_total:4, message, status:'active', ...extra});
        const question = {scope_key:'q1', question_name:'体验', item_total:1, item_index:1};
        return sse(route, [
          {type:'session_ready', session_id:insightId},
          progress('themes', 1, '正在提炼合成主题', question),
          progress('themes', 1, '合成主题已完成', {...question, status:'completed'}),
          progress('synthesis', 2, '正在归纳合成观点', {status:'completed'}),
          progress('writing', 3, '正在生成合成章节', {status:'completed'}),
          {type:'chunk', content:insightMd},
          progress('finalize', 4, '合成报告已保存', {status:'completed'}),
          {type:'report_done', report_md:insightMd, ...insightVersion, active_version:1, selected_version:1, versions:[insightVersion]},
        ]);
      }
      const report = '/api/report/' + id;
      const done = {type: 'report_done', report_md: reportMd, input_snapshot: {...input, plan:revisedPlan}, ...summary,
        versions: [summary], active_version: 1, selected_version: 1,
        report_llm_usage: {phases:{writing:{models_used:['合成写作模型'], total_tokens:150, call_count:1}}},
        report_audit: {status: 'partial', audit_state: 'not_started', registration_status: 'not_started',
          selection_blocks: auditIndex, usage:{requests:1, tokens:150},
          checkpoint: {calls:[writerCall]}}};
      if (url.pathname === report + '/options') return json(route, {quick_enabled: true, report_mode: 'quick'});
      const planEvent = plan => ({type:'plan_ready', plan, headers:['ID','体验']});
      if (url.pathname === '/api/plan/' + id) return sse(route, [planEvent(quickPlan)]);
      if (url.pathname === '/api/plan/confirm') {
        const body = req.postDataJSON();
        if (body.session_id === id) {
          if (body.user_text === 'ok') return json(route, {approved:true});
          return sse(route, [planEvent(revisedPlan)]);
        }
      }
      if (url.pathname === report && req.method() === 'GET') {
        if (!failed) {
          failed = true;
          return sse(route, [{type: 'error', message: '合成初稿失败，请重试'}]);
        }
        return sse(route, [{type: 'session_ready', session_id: id}, {type: 'analysis_progress', phase: 'postwrite', stage: 'comparison', message: '自动量表比较校验'}, done]);
      }
      if (url.pathname === report + '/audit/resume') {
        const scope = req.postDataJSON().audit_scope;
        const gate = nextAuditGate;
        nextAuditGate = null;
        if (gate) await gate;
        auditCalls.push({stage:'meaning:' + auditCalls.length, actual_model:'合成核验模型',
          usage_complete:true, usage:{total_tokens:40}});
        const scoped = scope.mode === 'selection';
        const status = scoped ? 'scoped_partial' : 'complete';
        for (const claim of candidates) {
          if (!scoped || scope.candidate_ids.includes(claim.id)) {
            completed.add(claim.id);
          }
        }
        const claims = candidates.filter(claim => completed.has(claim.id));
        const checks = claims.map(claim => ({id:claim.id, complete:true, verdict:claim.original === '玩家喜欢卡牌设计。' ? 'uncertain' : 'supported',
          reason: '对应回答支持这条结论。',
          sources:[{relation:'direct', source:{player:'R2', question:'体验', original:'合成支撑原文。'}}]}));
        return sse(route, [{type: 'session_ready', session_id: id},
          {type:'analysis_progress', stage:'meaning', message:'正在核对所选结论'},
          {...done, audit_updated: true, report_status: scoped ? 'partial' : 'complete',
            report_llm_usage: {phases:{audit:{models_used:['合成核验模型'], fallback_models_used:['合成核验备选模型']}}},
            report_audit: {status: scoped ? 'partial' : 'complete', audit_state: status, selection_blocks: auditIndex, checks,
              registered_candidate_ids: [...completed], completed_claim_ids: [...completed], checked_claims: completed.size,
              checkpoint:{registry:{claims}, calls:[writerCall, ...auditCalls]}}}]);
      }
      if (url.pathname === report + '/sources') {
        const matching = sources.filter(item => (!url.searchParams.get('question_key') || item.question_key === url.searchParams.get('question_key'))
          && item.text.toLowerCase().includes((url.searchParams.get('q') || '').toLowerCase()));
        return json(route, {total: matching.length, items: matching, offset: 0, limit: 50});
      }
      if (url.pathname === report + '/sources/translate') {
        translations += 1;
        const request = req.postDataJSON();
        return json(route, {version: request.version, items: request.response_ids.map(response_id => ({
          ...sources.find(item => item.response_id === response_id), response_id, translation_status: translations === 1 ? 'failed' : 'complete',
          translation_zh: translations === 1 ? '' : '合成译文',
        }))});
      }
      if (url.pathname === '/api/analysis-settings/' + id) {
        return json(route, {mode: 'standard', report_mode: 'quick', stats_source: 'python'});
      }
      if (url.pathname === '/api/feishu/me') {
        return json(route, {logged_in: true, permission_levels: {survey: 'use'},
          feature_catalog: [{key: 'research', label: '调研', children: [{key: 'survey', label: '问卷分析'}]}]});
      }
      if (url.pathname === '/api/app-settings') return json(route, {report_quick_mode_enabled: true});
      return json(route, {});
    });
    await verifySurveyEntry(context, origin);
    await verifyReportGeneration(context, origin);
    const page = await context.newPage();
    trackBrowserErrors(page, origin);
    page.setDefaultTimeout(10000);
    await page.goto(origin);
    await page.evaluate(({id}) => {
      state.sessionId = id;
      state.mode = 'standard';
      state.columns = [{role: 'open_text', column_indexes: [1], name: '体验'}];
      state.selectedQuestionKeys = ['1'];
      state.contextForm = {};
      state.reportStyleSelection = {enabled: true, sessionId: id, locked: false};
      surveyEntry.preferredFocus = 'insight';
      goStep(2);
      renderSurveyFocus();
    }, {id});
    await page.locator('#qe-change-focus').click();
    const quick = page.getByRole('radio', {name: /快速总结/});
    await quick.focus();
    await page.keyboard.press('Space');
    assert.equal(await quick.getAttribute('aria-checked'), 'true');
    assert.equal(await page.locator('[data-entry-focus]').count(), 3);
    const contextFields = {
      problem: 'ctx-problem', key_concerns: 'ctx-key-concerns',
      target_users: 'ctx-target-users', analysis_approach: 'ctx-analysis-approach',
    };
    for (const [key, field] of Object.entries(contextFields)) {
      const input = page.locator('#' + field);
      assert.equal(await input.isVisible(), true, field);
      await input.fill('合成 ' + key);
    }
    assert.equal(await page.evaluate(() => state.reportMode), 'quick');
    steps.push('Three modes, keyboard selection and four context fields');
    await page.screenshot({animations: 'disabled', path: path.join(run, 'confirmation-light.png')});

    assert.equal(await page.locator('#qe-confirm-action').innerText(), '确认并生成分析方案');
    assert(await page.locator('[data-survey-step="3"]').evaluateAll(steps =>
      steps.length > 0 && steps.every(step => !step.hidden && step.querySelector('.step-bar__num').textContent === '3')));
    await page.locator('#btn-start-plan').click();
    const planPanel = page.locator('#panel-3');
    const focus = planPanel.getByRole('region', {name:'本次分析重点'});
    await focus.getByText('合成核心问题', {exact:true}).waitFor();
    await planPanel.getByText('报告分析大纲', {exact:true}).waitFor();
    await planPanel.getByText('初版快速分析大纲', {exact:true}).waitFor();
    assert(!events.some(event => event.path === '/api/report/' + id));
    assert.deepEqual(JSON.parse(events.find(event => event.path === '/api/columns/' + id + '/confirm').body).selected_question_keys, ['1']);
    await page.locator('#plan-input').fill('按体验阶段组织');
    await page.locator('#btn-plan-revise').click();
    await focus.getByText('按体验阶段组织', {exact:true}).waitFor();
    await planPanel.getByText('修订后的快速大纲', {exact:true}).waitFor();
    assert(!events.some(event => event.path === '/api/report/' + id));
    await page.screenshot({animations:'disabled', path:path.join(run, 'quick-plan-revised.png')});
    await page.locator('#btn-plan-ok').click();
    await page.getByText('合成初稿失败，请重试', {exact: false}).first().waitFor();
    assert.equal(await page.locator('[data-report-phase=quickWriter] strong').innerText(), '整份写作');
    assert.equal(await page.locator('[data-report-phase=comparison] strong').innerText(), 'Python 自动量表校验');
    assert.match(await page.locator('[data-report-phase=quickWriter]').getAttribute('class'), /report-phase--failed/);
    await page.locator('#btn-report-retry').click();
    await page.locator('#report-content').getByText('本次验证使用合成原文。').waitFor();
    assert.equal(await page.locator('#panel-5').isVisible(), true);
    assert(!events.some(event => event.path === '/api/stats/' + id));
    const flow = events.filter(event => ['/api/plan/' + id, '/api/plan/confirm', '/api/report/' + id].includes(event.path));
    assert.deepEqual(flow.map(event => [event.method, event.path]), [
      ['GET', '/api/plan/' + id], ['POST', '/api/plan/confirm'], ['POST', '/api/plan/confirm'],
      ['GET', '/api/report/' + id], ['GET', '/api/report/' + id],
    ]);
    assert.equal(JSON.parse(flow[1].body).user_text, '按体验阶段组织');
    assert.equal(JSON.parse(flow[2].body).user_text, 'ok');
    assert.deepEqual(JSON.parse(flow[2].body).plan, revisedPlan);
    const saved = events.find(event => event.path === '/api/survey-context/' + id);
    assert.deepEqual(JSON.parse(saved.body), Object.fromEntries(
      Object.keys(contextFields).map(key => [key, '合成 ' + key])));
    steps.push('Quick plan focus, outline, revision, confirmation and writer retry without separate stats');

    await page.getByRole('button', {name: '查看回答原文'}).click();
    const drawer = page.getByRole('dialog', {name: '回答原文'});
    await drawer.waitFor();
    await drawer.getByText('Synthetic answer', {exact: true}).waitFor();
    await drawer.getByText('A-147', {exact: true}).waitFor();
    await drawer.locator('article').filter({hasText: 'Synthetic answer'}).getByRole('button', {name: '重试翻译'}).click();
    await drawer.getByText('合成译文', {exact: true}).waitFor();
    await drawer.getByRole('combobox', {name: '筛选题目'}).selectOption('2');
    await drawer.getByText('偏好一', {exact: true}).waitFor();
    assert(events.some(event => event.path.endsWith('/sources') && /version=1.*question_key=2/.test(event.query)));
    await page.keyboard.press('Escape');
    assert.equal(await drawer.isVisible(), false);
    steps.push('Selected-version sources, player fields, translation retry, filter and Escape');

    const content = page.locator('#report-content');
    const tools = '.report-audit-group-tools';
    const core = content.locator('.core-summary-box');
    assert.equal(await content.locator(':scope > h2').filter({hasText:'三、核心结论'}).innerText(), '三、核心结论');
    assert.equal(await core.locator('h2').count(), 0);
    assert.equal(await core.locator(tools).count(), 3);
    assert.equal(await core.locator('p').filter({hasText:'独立编号主观点'}).locator(':scope > ' + tools).count(), 1);
    assert.equal(await core.locator('ol > li').filter({hasText:'有序列表主观点'}).locator(tools).count(), 1);
    assert.equal(await core.locator('ul li ' + tools).count(), 0);
    assert.equal(await content.locator('h3 + ' + tools).count(), 1);
    assert.equal(await content.locator('h2 + ' + tools).count(), 1);
    assert.equal(await content.locator('h3').filter({hasText:'评分细节'}).innerText(), '4.4 评分细节');
    assert.equal(await content.locator('.report-player-case ' + tools).count(), 0);
    assert.equal(await content.locator('.report-audit-block-tools').count(), 0);
    const auditDrawer = page.locator('#postwrite-review-drawer');
    const drawerPanel = auditDrawer.locator('.drawer__panel');
    const groups = auditDrawer.locator('.postwrite-review-group');
    const hero = auditDrawer.locator('.postwrite-review-status');
    const pendingTab = auditDrawer.getByRole('tab', {name:'待核验清单'});
    const resultsTab = auditDrawer.getByRole('tab', {name:'核验结果'});
    const resultsPane = auditDrawer.locator('#report-postwrite-audit-results');
    const stats = resultsPane.locator('.postwrite-review-result-stats');
    const auditTrigger = page.locator('#btn-report-postwrite-review');
    await page.setViewportSize({width:1440, height:880});
    const usageButton = page.locator('#btn-report-llm-usage');
    await usageButton.click();
    await page.locator('#report-toolbar-llm').getByText(/合成写作模型/).waitFor();
    await usageButton.click();
    await page.locator('#btn-export-dropdown').click();
    for (const format of ['pdf', 'word', 'md', 'feishu']) {
      await page.locator('[data-export-format-trigger="' + format + '"]').hover();
      const submenu = page.locator('#report-export-' + format + '-options');
      await submenu.getByRole('menuitem', {name:'正文', exact:true}).waitFor();
      await submenu.getByRole('menuitem', {name:'正文 + 证据', exact:true}).waitFor();
    }
    await page.locator('#btn-export-dropdown').click();
    steps.push('Model name in usage popover and two export scopes for all formats');
    await auditTrigger.click();
    const drawerWidth = () => drawerPanel.evaluate(el => el.getBoundingClientRect().width);
    assert(Math.abs(await drawerWidth() - (1440 * .72 - 16)) < 1);
    await page.setViewportSize({width:1920, height:880});
    assert(Math.abs(await drawerWidth() - (1920 * .72 - 16)) < 1);
    await page.setViewportSize({width:820, height:880});
    assert.equal(await drawerWidth(), 796);
    await page.setViewportSize({width:1440, height:880});
    assert.match(await hero.innerText(), /6 组观点\/章节/);
    assert.match(await hero.innerText(), new RegExp(candidates.length + ' 条可核验表述'));
    for (const title of ['核什么', '跳过什么', '怎么用']) await hero.getByText(title, {exact:true}).waitFor();
    assert.equal(await groups.count(), 6);
    assert.equal(await groups.filter({hasText:'4.4 评分细节'}).count(), 1);
    assert.match(await groups.filter({hasText:'4.4 评分细节'}).innerText(), /3 条可核验表述/);
    assert.match(await groups.filter({hasText:'独立编号主观点'}).innerText(), /核心观点 3.*4 条可核验表述/s);
    assert.equal(await groups.locator('.postwrite-review-group__sentence').count(), 0);
    assert.equal(await hero.locator('progress').count(), 0);
    assert.equal(await pendingTab.getAttribute('aria-selected'), 'true');
    assert.equal(await resultsPane.isVisible(), false);
    await pendingTab.press('ArrowRight');
    assert.equal(await resultsTab.getAttribute('aria-selected'), 'true');
    assert.match(await stats.innerText(), /暂无核验调用记录/);
    await pendingTab.click();
    await page.screenshot({animations:'disabled', path:path.join(run, 'review-drawer-desktop.png')});

    await page.setViewportSize({width:390, height:880});
    assert.equal(await drawerPanel.evaluate(el => el.getBoundingClientRect().width), 390);
    assert.equal(await auditDrawer.locator('.drawer__body').evaluate(el => el.scrollWidth <= el.clientWidth), true);
    await page.screenshot({animations:'disabled', path:path.join(run, 'review-drawer-mobile.png')});
    const beforeReturn = await content.evaluate(el => el.getBoundingClientRect().top);
    await hero.getByRole('button', {name:'回正文按观点/划选'}).click();
    await auditDrawer.waitFor({state:'hidden'});
    assert.equal(await content.evaluate(el => el.getBoundingClientRect().top), beforeReturn);
    await page.getByText('可点击正文观点或小节旁的核验按钮，也可划选想核验的句子。', {exact:true}).waitFor();
    assert.equal(auditCalls.length, 0);

    const readView = await page.evaluate(() => ({step: state.currentStep, mode: state.viewMode}));
    async function selectText(selector, length) {
      await page.locator(selector).evaluate((element, length) => {
        const range = document.createRange();
        const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
          let node; do { node = walker.nextNode(); } while (node && !node.data.trim());
        range.setStart(node, 0); range.setEnd(node, Math.min(length || node.length, node.length));
        const selection = document.getSelection(); selection.removeAllRanges(); selection.addRange(range);
      }, length);
    }
    const selection = page.locator('#report-audit-selection');
    const multilingualSelector = '#report-content .core-summary-box p:has-text("Makan tuh!")';
    await selectText(multilingualSelector, 3);
    await selection.getByText('请完整选中句子后再核验', {exact:false}).waitFor();
    assert.equal(await selection.getByRole('button', {name:'核验所选'}).count(), 0);
    assert.equal(events.filter(event => event.path.endsWith('/audit/resume')).length, 0);
    await selectText(multilingualSelector);
    await selection.getByRole('button', {name:'核验所选'}).waitFor();
    await page.locator('#report-content p:has-text("不同名称")').evaluate(element => {
      const range = document.createRange();
      range.selectNodeContents(element);
      const selected = document.getSelection();
      selected.removeAllRanges(); selected.addRange(range);
    });
    await selection.getByRole('button', {name:'核验所选'}).waitFor();
    await selectText('#report-content .core-summary-box .report-player-case');
    await selection.waitFor();
    assert.match(await selection.innerText(), /典型玩家案例无需发起 AI 核验/);
    assert.equal(await selection.locator('button').count(), 0);
    await page.locator('#report-content').evaluate(content => {
      const paragraph = [...content.querySelectorAll('p')].find(el => el.textContent.includes('本次验证'));
      const text = [...paragraph.childNodes].find(node => node.nodeType === Node.TEXT_NODE && node.data.includes('合成报告保留第二条结论'));
      const quote = content.querySelector('.report-player-case');
      const walker = document.createTreeWalker(quote, NodeFilter.SHOW_TEXT);
      let quoteText;
      do { quoteText = walker.nextNode(); } while (quoteText && !quoteText.data.trim());
      const range = document.createRange();
      range.setStart(text, text.data.indexOf('合成报告保留第二条结论'));
      range.setEnd(quoteText, quoteText.length);
      const selected = document.getSelection();
      selected.removeAllRanges(); selected.addRange(range);
    });
    await selection.getByRole('button', {name:'核验所选'}).click();
    await page.waitForFunction(() => state.sessionReport.reportAudit?.audit_state === 'scoped_partial');
    assert.deepEqual(await page.evaluate(() => ({step:state.currentStep, mode:state.viewMode})), readView);
    const paragraph = page.locator('#report-content p').filter({hasText:'合成报告保留第二条结论'});
    const partialGroup = paragraph.locator(tools);
    assert.match(await partialGroup.innerText(), /已核 1\/2 条/);
    await auditTrigger.click();
    assert.equal(await hero.locator('progress').evaluate(bar => bar.value), 1);
    assert.equal(await hero.locator('progress').evaluate(bar => bar.max), candidates.length);
    assert.equal(await hero.locator('.postwrite-review-guide').count(), 0);
    assert.equal(await pendingTab.getAttribute('aria-selected'), 'true');
    const firstGroup = groups.filter({hasText:'本次验证使用合成原文。'});
    await firstGroup.getByRole('button', {name:'查看结果', exact:true}).click();
    assert.equal(await resultsTab.getAttribute('aria-selected'), 'true');
    assert.match(await stats.innerText(), /已核条数\s*1 条/);
    assert.match(await stats.innerText(), /实际使用模型\s*合成核验模型、合成核验备选模型/);
    assert.match(await stats.innerText(), /Token 用量\s*40 tokens/);
    assert.match(await stats.innerText(), /逻辑调用次数\s*1 次/);
    await pendingTab.click();
    await firstGroup.getByRole('button', {name:'查看句子 ▾', exact:true}).click();
    const rows = firstGroup.locator('.postwrite-review-group__sentence');
    assert.equal(await rows.count(), 2);
    assert.match(await rows.filter({hasText:'合成报告保留第二条结论。'}).innerText(), /已通过/);
    await rows.filter({hasText:'合成报告保留第二条结论。'}).getByRole('button', {name:'看详情'}).click();
    assert.equal(await resultsTab.getAttribute('aria-selected'), 'true');
    assert.equal(await resultsPane.locator('.postwrite-review-result--focused').count(), 1);
    await pendingTab.click();
    let releaseAudit;
    nextAuditGate = new Promise(resolve => { releaseAudit = resolve; });
    try {
      await rows.filter({hasText:'本次验证使用合成原文。'}).getByRole('button', {name:'仅核此句'}).click();
      await page.locator('#report-audit-progress').waitFor();
      await auditTrigger.click();
      await auditDrawer.waitFor();
      assert.match(await hero.innerText(), /核验进行中/);
      assert.equal(await hero.getByRole('button', {name:'核验其余全部'}).isDisabled(), true);
      await firstGroup.getByRole('button', {name:'查看句子 ▾', exact:true}).click();
      assert.equal(await rows.getByRole('button', {name:'仅核此句'}).isDisabled(), true);
      await resultsTab.click();
      assert.match(await stats.innerText(), /已核条数\s*1 条/);
      assert.equal(await resultsPane.getByRole('button', {name:'定位到报告原句'}).isDisabled(), true);
      assert.equal(auditCalls.length, 1);
    } finally {
      releaseAudit();
    }
    await page.waitForFunction(() => state.sessionReport.reportAudit?.checked_claims === 2);
    assert.equal(await auditDrawer.isVisible(), true);
    assert.equal(await resultsTab.getAttribute('aria-selected'), 'true');
    assert.match(await stats.innerText(), /已核条数\s*2 条/);
    await pendingTab.click();
    assert.equal(await firstGroup.count(), 0);
    await groups.filter({hasText:'独立编号主观点。'}).getByRole('button', {name:'核验本组', exact:true}).click();
    await page.waitForFunction(() => state.sessionReport.reportAudit?.checked_claims === 6);
    await content.locator('h3 + ' + tools).getByRole('button', {name:'核验本节'}).click();
    await page.waitForFunction(() => state.sessionReport.reportAudit?.checked_claims === 9);

    await page.evaluate(() => {
      state.sessionReport.canEdit = false;
      renderPostwriteAudit();
    });
    await auditTrigger.click();
    assert.equal(await auditDrawer.locator('.postwrite-review-passed').evaluate(el => el.open), false);
    assert.equal(await auditDrawer.locator('[data-postwrite-action]').count(), 0);
    assert.equal(await groups.filter({hasText:'评分细节'}).count(), 0);
    assert.equal(await firstGroup.count(), 0);
    await resultsTab.click();
    await resultsPane.getByText('“玩家喜欢卡牌设计。”', {exact:true}).waitFor();
    await auditDrawer.locator('.postwrite-review-passed > summary').click();
    const focused = auditDrawer.locator('.postwrite-review-passed-card.postwrite-review-result--focused');
    assert.equal(await focused.count(), 0);
    await page.keyboard.press('Escape');
    await page.evaluate(() => {
      state.sessionReport.canEdit = true;
      renderPostwriteAudit();
    });
    const auditRequests = events.filter(event => event.path.endsWith('/audit/resume')).length;
    await paragraph.evaluate(el => {
      const node = [...el.childNodes].find(node => node.nodeType === Node.TEXT_NODE && node.data.includes('合成报告保留第二条结论'));
      const range = document.createRange();
      const start = node.data.indexOf('合成报告保留第二条结论');
      range.setStart(node, start);
      range.setEnd(node, node.length);
      const selected = document.getSelection();
      selected.removeAllRanges(); selected.addRange(range);
    });
    await selection.getByText('所选结论已核验').waitFor();
    assert.equal(await selection.getByRole('button', {name:'核验所选'}).count(), 0);
    await selection.getByRole('button', {name:'查看详情'}).click();
    await auditDrawer.waitFor();
    assert.equal(await resultsTab.getAttribute('aria-selected'), 'true');
    assert.equal(await auditDrawer.locator('.postwrite-review-passed').evaluate(el => el.open), true);
    assert.equal(await focused.count(), 1);
    const selectedCard = focused.filter({hasText:'合成报告保留第二条结论。'});
    assert.equal(await selectedCard.getByText('对应回答支持这条结论。', {exact:true}).isVisible(), true);
    assert.equal(await selectedCard.locator('summary').evaluate(el => document.activeElement === el), true);
    assert.equal(events.filter(event => event.path.endsWith('/audit/resume')).length, auditRequests);
    await page.keyboard.press('Escape');

    await partialGroup.getByRole('button', {name:'详情', exact:true}).click();
    assert.equal(await focused.count(), 2);
    const target = focused.filter({hasText:'本次验证使用合成原文。'});
    assert.equal(await target.getByText('原文直接支持', {exact:true}).isVisible(), true);
    assert.equal(await target.getByText('对应回答支持这条结论。', {exact:true}).isVisible(), true);
    assert.equal(await target.getByText('合成支撑原文。', {exact:true}).isVisible(), true);
    assert.equal(await target.locator('summary').evaluate(el => document.activeElement === el), true);
    assert.equal(events.filter(event => event.path.endsWith('/audit/resume')).length, 4);
    await target.getByRole('button', {name:'定位到报告原句'}).click();
    await paragraph.locator('mark.postwrite-report-highlight').filter({hasText:'本次验证使用合成原文。'}).waitFor();
    await page.locator('#btn-report-postwrite-review').click();
    steps.push('Grouped core and section actions, scoped payloads, and passed-card details without a new request');
    await page.getByRole('button', {name:'核验其余全部', exact:true}).click();
    await page.waitForFunction(() => state.sessionReport.reportAudit?.status === 'complete');
    assert.equal(await page.evaluate(() => state.sessionReport.versions.length), 1);
    const scopes = events.filter(event => event.path.endsWith('/audit/resume')).map(event => JSON.parse(event.body));
    assert.deepEqual(scopes, [
      {base_version:1, audit_scope:{mode:'selection', block_ids:['B0003'], candidate_ids:['B0003-S002'],
        selected_text:'合成报告保留第二条结论。'}},
      {base_version:1, audit_scope:{mode:'selection', block_ids:['B0003'], candidate_ids:['B0003-S001'],
        selected_text:'本次验证使用合成原文。'}},
      {base_version:1, audit_scope:{mode:'selection', block_ids:['B0007','B0008','B0009'],
        candidate_ids:['B0007-S001','B0008-S001','B0009-S001','B0009-S002'],
        selected_text:['独立编号主观点。', multilingual, '- 相邻子列表统计有 3 人。', '- 相邻子列表也有结论。'].join('\n\n')}},
      {base_version:1, audit_scope:{mode:'selection', block_ids:['B0013','B0014'],
        candidate_ids:['B0013-S001','B0013-S002','B0014-S001'],
        selected_text:['玩家喜欢卡牌设计。', '有 7 人给出高分。', htmlClaim].join('\n\n')}},
      {base_version:1, audit_scope:{mode:'full'}},
    ]);
    assert.deepEqual(await page.evaluate(() => ({step:state.currentStep, mode:state.viewMode})), readView);
    assert.equal(await page.evaluate(() => state.reportMd), reportMd);
    assert.equal(await page.locator('#quick-retry-status').count(), 0);
    assert(await page.locator('#report-content [data-review-only="true"]').count() > 0);
    await page.emulateMedia({media:'print'});
    assert(await page.locator('#report-content [data-review-only="true"]').evaluateAll(nodes =>
      nodes.every(node => getComputedStyle(node).display === 'none')));
    await page.emulateMedia({media:'screen'});
    const toolbar = await page.locator('#report-toolbar').evaluate(el => {
      const bounds = el.getBoundingClientRect();
      const action = el.querySelector('.report-toolbar__actions'), style = getComputedStyle(action);
      return {client:el.clientWidth, scroll:el.scrollWidth,
        tag:el.querySelector('#btn-report-postwrite-review')?.dataset.quickAudit,
        direction:getComputedStyle(el).flexDirection, actionDirection:style.flexDirection,
        wrap:style.flexWrap, width:style.width, maxWidth:style.maxWidth, overflow:[...el.querySelectorAll('*')].filter(node => {
        const rect = node.getBoundingClientRect();
        return rect.width > 0 && rect.right > bounds.right + 1;
      }).map(node => node.id || node.className).slice(0, 15)};
    });
    assert(toolbar.scroll <= toolbar.client, JSON.stringify(toolbar));
    steps.push('Selection excludes player cases, preserves workspace, and supports full review and clean print');
    await page.evaluate(() => applyTheme('dark'));
    await page.screenshot({animations: 'disabled', path: path.join(run, 'report-dark.png')});
    const repeat = await context.newPage();
    trackBrowserErrors(repeat, origin);
    repeat.setDefaultTimeout(10000);
    await repeat.goto(origin);
    await repeat.evaluate(({duplicateId}) => {
      state.sessionId = duplicateId;
      state.mode = 'standard';
      state.columns = [{role:'open_text', column_indexes:[1], name:'体验'}];
      state.selectedQuestionKeys = ['1'];
      state.reportStyleSelection = {enabled:true, sessionId:duplicateId, locked:false};
      surveyEntry.preferredFocus = 'quick';
      goStep(2);
      renderSurveyFocus();
    }, {duplicateId});
    await repeat.locator('#btn-start-plan').click();
    await repeat.locator('#duplicate-report-instruction').fill('补充旧版场景');
    await repeat.locator('#btn-duplicate-report-rerun').click();
    await repeat.locator('#panel-3').getByText('修订后的快速大纲', {exact:true}).waitFor();
    assert(!events.some(e => e.path === '/api/plan/' + duplicateId || e.path === '/api/report/' + duplicateId));
    await repeat.locator('#btn-plan-ok').click();
    await repeat.locator('#report-content').getByText('已按确认方案写作。', {exact:true}).waitFor();
    assert.deepEqual(await repeat.evaluate(() => ({
      version:state.sessionReport.selectedVersion, instruction:state.sessionReport.versionInstructions[2],
    })), {version:2, instruction:'补充旧版场景'});
    const repeatConfirm = events.find(e => e.path === '/api/plan/confirm' && JSON.parse(e.body).session_id === duplicateId);
    assert.deepEqual(JSON.parse(repeatConfirm.body).plan, revisedPlan);
    assert(!events.some(e => e.path === '/api/stats/' + duplicateId));
    steps.push('Exact duplicate preserves its base version, confirms a reused quick plan and writes V2');

    const insightPage = await context.newPage();
    trackBrowserErrors(insightPage, origin);
    insightPage.setDefaultTimeout(10000);
    await insightPage.goto(origin);
    await insightPage.evaluate(({insightId, insightPlan}) => {
      state.sessionId = insightId;
      state.mode = 'standard';
      state.reportMode = 'insight';
      state.planData = insightPlan;
      goStep(3);
      showPlanCard(insightPlan, []);
    }, {insightId, insightPlan});
    await insightPage.locator('#btn-plan-ok').click();
    const insightContent = insightPage.locator('#report-content');
    await insightContent.getByText('合成标准报告正文。', {exact:true}).waitFor();
    assert.equal(await insightPage.evaluate(() => state.reportMd), insightMd);
    assert.equal(await insightPage.evaluate(() => state.sessionReport.reportMode), 'insight');
    assert.equal(await insightPage.locator('#panel-5').isVisible(), true);
    assert.equal(await insightPage.locator('#report-generation-card').getAttribute('data-state'), 'completed');
    assert.equal(await insightPage.locator('#report-generation-progress').getAttribute('aria-valuenow'), '100');
    assert.deepEqual(events.filter(event => [
      '/api/stats/' + insightId, '/api/report/' + insightId,
    ].includes(event.path) || (event.path === '/api/plan/confirm' && JSON.parse(event.body).session_id === insightId))
      .map(({method, path}) => [method, path]), [
      ['POST', '/api/plan/confirm'],
      ['POST', '/api/stats/' + insightId],
      ['GET', '/api/report/' + insightId],
    ]);
    steps.push('Insight confirmation, standard streamed progress and report completion with one generation request');
    await verifyReportResizer(insightPage);
    assert.deepEqual(errors, []);
  } finally {
    releaseColumns();
    await browser.close();
  }
}

main().catch(error => { errors.push(error.stack); process.exitCode = 1; }).finally(() => {
  server.close();
  fs.writeFileSync(path.join(run, 'manifest.json'), JSON.stringify({steps, events, errors,
    marked_sha256: crypto.createHash('sha256').update(vendor).digest('hex'),
    outputs: [...fs.readdirSync(run), 'manifest.json']}, null, 2));
  console.log(run);
  for (const error of errors) console.error(error);
});
