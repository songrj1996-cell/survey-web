// Chrome acceptance with the real page, local fixtures, and no external requests.
// Run with the existing Playwright installation and REPORT_JOBS_TEST_MARKED
// pointing to the marked@12.0.0 browser asset used by index.html.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const {once} = require('node:events');
const {chromium} = require('playwright');

const staticRoot = path.resolve(__dirname, '../static');
const sandbox = fs.mkdtempSync(path.join(os.tmpdir(), 'survey-report-jobs-chrome-'));
process.env.DATA_DIR = path.join(sandbox, 'data');
fs.mkdirSync(process.env.DATA_DIR);
process.chdir(sandbox);
const markdownAsset = process.env.REPORT_JOBS_TEST_MARKED;
assert(markdownAsset && fs.existsSync(markdownAsset), 'Provide the existing marked 12.0.0 browser asset');
const errors = [];
const now = Math.floor(Date.now() / 1000);
const reports = {
  history: {title: '合成历史报告', report_no: 'R-101'},
  'session-1': {title: '合成任务一', report_no: 'R-102'},
  'session-auto': {title: '合成自动打开报告', report_no: 'R-103'},
  'session-reopen': {title: '合成关页期间完成报告', report_no: 'R-104'},
  'session-linked': {title: '合成关联重跑', report_no: 'R-101', history_id: 'history'},
  'session-expired': {title: '合成过期会话', report_no: 'R-105'},
};
const jobs = new Map();
const connections = new Map();
const calls = [];
let reportGate;

function detail(id, version) {
  const questions = [
    [2, '体验评价', '操作评价', 'ok'], [2, '体验评价', '操作建议', 'missing'],
    [3, '组队反馈', '组队建议', 'degraded'], [4, '新手引导', '引导建议' + 'Q'.repeat(100), 'missing'],
  ].map(([part_index, name, question_name, status], i) => ({
    part_index, part_title: 'Part ' + part_index + ' ' + name,
    scope_key: 'q' + (i + 1), question_name, response_count: 42, theme_status: version === 1 ? status : 'ok',
    theme_status_reason: version === 1 && status === 'missing' ? '逐题分析达到总时间预算' : '',
  }));
  const parts = ['样本概况', '体验评价', '组队反馈', '新手引导'].map((name, i) => {
    const items = questions.filter(q => q.part_index === i + 1);
    const keys = status => items.filter(q => !status || q.theme_status === status).map(q => q.scope_key);
    return {
      part_index: i + 1, part_title: 'Part ' + (i + 1) + ' ' + name, scope_keys: keys(),
      missing_scope_keys: keys('missing'), degraded_scope_keys: keys('degraded'), ok_scope_keys: keys('ok'),
      theme_status: !items.length ? 'objective_only' : keys('missing').length ? 'missing' : keys('degraded').length ? 'degraded' : 'ok',
    };
  });
  return {
    id, ...reports[id], mode: 'survey', report_mode: 'insight',
    version, selected_version: version, active_report_version: version,
    report_versions: [{version, kind: version === 1 ? 'initial' : 'partial_rerun'}],
    version_count: version, max_versions: 5, can_generate_version: true,
    created_at: '2026-01-01T00:00:00Z', filename: '合成问卷.xlsx',
    report_md: '# ' + reports[id].title + '\n\n## 核心结论\n\n合成正文版本 ' + version,
    partial_rerun: {
      available: true, parts, questions, missing_part_indexes: version === 1 ? [2, 4] : [],
      missing_scope_keys: version === 1 ? ['q2', 'q4'] : [], degraded_scope_keys: version === 1 ? ['q3'] : [],
    },
  };
}

function begin(id, sessionId, type = 'report') {
  const job = {
    job_id: id, type, session_id: type === 'report' ? sessionId : '', title: reports[sessionId].title,
    target_history_id: type === 'partial_rerun' ? sessionId : reports[sessionId].history_id,
    status: 'running', report_mode: 'insight', started_at: now,
    base_version: type === 'partial_rerun' ? 1 : null, revision: 1,
    progress: 42, phase: 'writing', phase_title: '正在撰写', phase_index: 1, phase_total: 5,
  };
  jobs.set(id, job);
  return job;
}

function finish(id, version) {
  const running = jobs.get(id);
  const historyId = running.target_history_id || running.session_id;
  const job = {...running, status: 'completed', revision: running.revision + 1, progress: 100,
    finished_at: now + 8, elapsed_seconds: 8, result_history_id: historyId,
    result_version: version, result_report_no: reports[historyId].report_no};
  jobs.set(id, job);
  for (const res of connections.get(id) || []) writeEvent(res, job);
}

function interrupt(id, status = 'interrupted') {
  const running = jobs.get(id);
  const job = {
    ...running, status, revision: running.revision + 1, phase: 'synthesis',
    checkpoint_phases: ['stats', 'themes'], checkpoint_phase: 'themes',
    checkpoint_label: '逐题主题分析', can_resume: true, can_continue: true, can_restart: true,
    finished_at: now + 4, elapsed_seconds: 4,
  };
  jobs.set(id, job);
  for (const res of connections.get(id) || []) writeEvent(res, job);
}

function writeEvent(response, job) {
  response.write('data: ' + JSON.stringify({type: 'job_snapshot', job}) + '\n\n');
}

const server = http.createServer((req, res) => {
  const {pathname} = new URL(req.url, 'http://localhost');
  const stream = pathname.match(/^\/api\/report-jobs\/([^/]+)\/events$/);
  if (stream) {
    const id = stream[1];
    res.writeHead(200, {'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache'});
    writeEvent(res, jobs.get(id));
    const listeners = connections.get(id) || new Set();
    connections.set(id, listeners);
    listeners.add(res);
    res.once('close', () => listeners.delete(res));
    return;
  }
  const file = pathname === '/' ? 'index.html' : pathname === '/favicon.ico'
    ? 'web-icon.jpg' : pathname.slice('/static/'.length);
  const source = path.resolve(staticRoot, file);
  if (!source.startsWith(staticRoot + path.sep) || !fs.existsSync(source)) {
    res.writeHead(404).end();
    return;
  }
  const types = {'.js': 'text/javascript', '.html': 'text/html', '.css': 'text/css', '.jpg': 'image/jpeg'};
  res.writeHead(200, {'Content-Type': (types[path.extname(source)] || 'application/octet-stream') + '; charset=utf-8'});
  fs.createReadStream(source).pipe(res);
});

async function routeFixtures(context, origin) {
  await context.route('**/*', async route => {
    const req = route.request();
    const url = new URL(req.url());
    const endpoint = url.pathname;
    const json = value => route.fulfill({json: value});
    if (url.hostname === 'cdn.jsdelivr.net' && endpoint === '/npm/marked@12.0.0/marked.min.js') {
      return route.fulfill({path: markdownAsset, contentType: 'text/javascript'});
    }
    if (url.hostname === 'fonts.googleapis.com') {
      return route.fulfill({contentType: 'text/css', body: ''});
    }
    if (url.origin !== origin) return route.abort('blockedbyclient');
    if (!endpoint.startsWith('/api/') || endpoint.endsWith('/events')) return route.continue();
    calls.push(endpoint + url.search);
    if (endpoint === '/api/feishu/me') {
      const features = ['survey', 'annotate', 'reward'];
      return json({logged_in: true, permission_levels: Object.fromEntries(features.map(key => [key, 'use'])),
        feature_catalog: [{key: 'work', label: '合成测试', children: features.map(key => ({key, label: key}))}]});
    }
    if (endpoint === '/api/plan/confirm') {
      return route.fulfill({contentType: 'text/event-stream', body: 'data: {"type":"json","approved":true}\n\n'});
    }
    if (endpoint === '/api/report-jobs/start') {
      const {session_id: id, generation_kind, base_version, history_id} = req.postDataJSON();
      if (generation_kind === 'regenerate') {
        assert.deepEqual([id, base_version, history_id], ['session-auto', 1, undefined]);
        return json(begin('regenerate', id));
      }
      return json(begin(id, id));
    }
    if (endpoint === '/api/report-jobs/partial-rerun') {
      const {history_id, base_version, target_type, target_key, target_keys, only_incomplete_scopes} = req.postDataJSON();
      assert.deepEqual([history_id, base_version, target_type, target_key], ['history', 1, 'question', 'q2']);
      assert.deepEqual(target_keys, ['q2', 'q4']);
      assert.equal(only_incomplete_scopes, false);
      return json(begin('partial', history_id, 'partial_rerun'));
    }
    if (endpoint === '/api/report-jobs') return json([...jobs.values()]);
    const jobAction = endpoint.match(/^\/api\/report-jobs\/([^/]+)(?:\/(retry|restart))?$/);
    if (jobAction?.[2] === 'retry') {
      assert.deepEqual(req.postDataJSON(), {resume: true});
      const prior = jobs.get(jobAction[1]);
      const resumed = {
        ...prior, status: 'running', revision: prior.revision + 1, finished_at: null,
        phase_details: {
          stats: {phase: 'stats', status: 'completed', reused: true},
          themes: {phase: 'themes', status: 'completed', reused: true},
          synthesis: {phase: 'synthesis', status: 'active'},
        },
      };
      jobs.set(prior.job_id, resumed);
      return json(resumed);
    }
    if (jobAction?.[2] === 'restart') {
      const job = jobs.get(jobAction[1]);
      jobs.delete(job.job_id);
      return json({
        session_id: job.session_id, mode: 'standard', report_mode: 'insight', stats_source: 'python',
        filename: '合成问卷.xlsx', total_rows: 2, headers: ['体验', '建议'],
        columns: [
          {index: 0, name: '体验', role: 'open_text', response_count: 2},
          {index: 1, name: '建议', role: 'open_text', response_count: 2},
        ],
        selected_question_keys: ['1'],
      });
    }
    if (jobAction && req.method() === 'DELETE') {
      jobs.delete(jobAction[1]);
      return route.fulfill({status: 204});
    }
    if (endpoint.startsWith('/api/report-jobs/')) return json(jobs.get(endpoint.split('/').at(-1)));
    if (endpoint === '/api/history') return json([detail('history', 1)]);
    const report = endpoint.match(/^\/api\/(?:history|report)\/([^/]+)$/);
    if (report && reports[report[1]]) {
      if (reportGate && endpoint === reportGate.endpoint) await reportGate.promise;
      const version = Number(url.searchParams.get('version'));
      if (endpoint.startsWith('/api/report/')) {
        assert(version > 0, 'session read must specify a version to avoid starting a generation');
        if (report[1] === 'session-expired') return route.fulfill({status: 404, json: {detail: '会话已过期'}});
        return json({...detail(report[1], version), active_version: version,
          versions: Array.from({length: version}, (_, i) => ({version: i + 1}))});
      }
      return json(detail(report[1], version || 1));
    }
    if (endpoint === '/api/group-tasks') return json({tasks: []});
    if (endpoint === '/api/group-tasks/groups') return json({groups: []});
    return json({});
  });
}

async function trackPage(context, origin) {
  const page = await context.newPage();
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => {
    if (message.type() !== 'error') return;
    if (message.location().url === origin + '/api/report/session-expired?version=2' && message.text().includes('404')) return;
    errors.push(message.text());
  });
  const initialJobs = page.waitForResponse(response => response.url() === origin + '/api/report-jobs');
  await page.goto(origin);
  await initialJobs;
  await page.evaluate(() => ReportJobs.refresh());
  return page;
}

async function seedDraft(page, id, step) {
  await page.evaluate(({id, step}) => {
    state.sessionId = id;
    state.planData = {columns: [], parts: [{name: '体验章节', column_indexes: []}]};
    goStep(step);
    if (step === 3) {
      document.getElementById('plan-card').style.display = 'block';
      document.getElementById('plan-thinking').style.display = 'none';
      document.getElementById('plan-input').disabled = false;
      clearPlanInput();
    }
  }, {id, step});
}

async function expectCount(page, text) {
  await page.waitForFunction(expected => document.getElementById('report-jobs-count').textContent === expected, text);
}

async function expectReport(page, id, version) {
  await page.waitForFunction(({id, version}) => state.viewStep === 5 && state.historyId === id
    && Number(state.historyReport.selectedVersion) === version, {id, version});
  assert.match(await page.locator('#report-content').innerText(), new RegExp('合成正文版本 ' + version));
}

async function expectCurrentReport(page, id, version) {
  await page.waitForFunction(v => state.viewStep === 5 && activeVersionNumber() === v, version);
  assert.deepEqual(await page.evaluate(() => [state.viewMode, state.sessionId, state.historyId,
    state.currentStep, state.sessionReport.selectedVersion, ReportJobs.watching()]),
    ['session', id, null, 5, version, false]);
  assert(await page.locator('#btn-report-session.report-context-switch__btn--active').isVisible());
  assert.equal(await page.locator('#report-version-value').innerText(), 'V' + version);
  assert.match(await page.locator('#report-content').innerText(), new RegExp('合成正文版本 ' + version));
}

async function openHistory(page) {
  await page.locator('#btn-report-jobs-history').click();
  await page.locator('[data-hist-id="history"]').click();
  await expectReport(page, 'history', 1);
}

async function expectReportLayout(page) {
  await page.locator('#panel-5').evaluate(panel =>
    Promise.all(panel.getAnimations().map(animation => animation.finished)));
  for (const width of [1440, 901, 900, 641, 640, 390, 320]) {
    await page.setViewportSize({width, height: 950});
    for (const theme of ['dark', 'light']) {
      await page.evaluate(theme => applyTheme(theme), theme);
      const bounds = await page.evaluate(() => {
        const bar = document.getElementById('report-jobs-bar');
        const panel = document.getElementById('panel-5');
        const toolbar = document.getElementById('report-toolbar');
        const main = document.querySelector('.main');
        const rect = el => el.getBoundingClientRect();
        const toolbarStyle = getComputedStyle(toolbar);
        return {
          edges: [rect(bar).left - rect(panel).left, rect(bar).right - rect(panel).right,
            rect(bar).top - rect(main).top, rect(panel).top - rect(bar).bottom,
            rect(toolbar).top - rect(bar).bottom],
          inner: [rect(bar.firstElementChild).left - rect(toolbar).left
            - parseFloat(toolbarStyle.paddingLeft) - parseFloat(toolbarStyle.borderLeftWidth),
          rect(bar.lastElementChild).right - rect(toolbar).right
            + parseFloat(toolbarStyle.paddingRight) + parseFloat(toolbarStyle.borderRightWidth)],
          border: [getComputedStyle(bar).borderLeftWidth, getComputedStyle(bar).borderRightWidth,
            getComputedStyle(bar).borderRadius, toolbarStyle.borderTopWidth],
          overflow: [main.scrollWidth - main.clientWidth, bar.scrollWidth - bar.clientWidth,
            ...[...bar.querySelectorAll('button')].map(button => button.scrollWidth - button.clientWidth)],
        };
      });
      assert(bounds.edges.every(delta => Math.abs(delta) < 1), JSON.stringify({width, theme, bounds}));
      // At narrow widths the management button flows to the right of the first row.
      assert(bounds.inner.every(delta => Math.abs(delta) < 1), JSON.stringify({width, theme, bounds}));
      assert.deepEqual(bounds.border, ['0px', '0px', '0px', '0px']);
      assert(bounds.overflow.every(delta => delta <= 1), JSON.stringify({width, theme, bounds}));
    }
  }
  await page.setViewportSize({width: 1440, height: 950});
}

async function main() {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = 'http://127.0.0.1:' + server.address().port;
  begin('old', 'history');
  finish('old', 1);
  const browser = await chromium.launch({channel: 'chrome', args: [
    '--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
  ]});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 950}});
    await routeFixtures(context, origin);
    let page = await trackPage(context, origin);
    const bar = () => page.locator('#report-jobs-bar');
    const tab = id => page.locator('#report-jobs-tabs [data-job-id="' + id + '"]');
    const card = id => page.locator('#report-jobs-notifications [data-job-id="' + id + '"]');
    const surveyNav = () => page.locator('#nav-header-survey').click();
    const annotateNav = () => page.locator('#nav-header-annotate').click();

    assert(await bar().isHidden(), 'old completion should not populate a fresh browser');
    assert.equal(await card('old').count(), 0);
    await seedDraft(page, 'session-1', 3);
    await page.locator('#btn-plan-ok').click();
    await page.locator('#panel-4').waitFor();
    await expectCount(page, '后台生成中 (1/2)');
    await surveyNav();
    assert(await page.locator('#panel-4').isVisible(), 'survey with a watched job stays on Step 4');
    await openHistory(page);
    await expectReportLayout(page);
    await annotateNav();
    await openHistory(page);
    await page.locator('#btn-report-back-session').click();
    await page.locator('#panel-4').waitFor();
    assert.equal(await tab('session-1').getAttribute('aria-pressed'), 'true');
    await openHistory(page);
    assert.equal(await page.locator('#report-partial-rerun-badge').innerText(), '2 题缺统计');
    await page.locator('#btn-report-partial-rerun').click();
    await page.locator('#report-partial-rerun-modal').waitFor();
    const checked = () => page.locator('#report-partial-rerun-target input:checked').evaluateAll(items => items.map(i => i.value));
    assert.deepEqual(await checked(), ['2', '4']);
    const protection = page.locator('#report-partial-rerun-skip-ok');
    assert(await protection.isChecked());
    await protection.uncheck();
    assert.match(await page.locator('#report-partial-rerun-impact').innerText(), /待跑 3 道主观题/);
    await page.locator('#report-partial-rerun-incomplete').click();
    assert(await protection.isChecked());
    assert.deepEqual(await checked(), ['2', '3', '4']);
    await page.locator('[data-partial-type="question"]').click();
    assert.match(await page.locator('#report-partial-rerun-target').innerText(), /逐题分析达到总时间预算/);
    await page.locator('[data-partial-select="clear"]').click();
    assert(await page.locator('#btn-report-partial-rerun-start').isDisabled());
    await page.locator('#report-partial-rerun-missing').click();
    for (const width of [640, 480, 320, 1440]) {
      await page.setViewportSize({width, height: 950});
      for (const theme of ['dark', 'light']) {
        await page.evaluate(theme => applyTheme(theme), theme);
        const overflow = await page.locator('#report-partial-rerun-modal').evaluate(modal =>
          [...modal.querySelectorAll('.modal-shell__dialog,.modal-shell__body,.modal-shell__footer,.report-partial-rerun-targets')]
            .some(el => el.scrollWidth > el.clientWidth + 1));
        assert(!overflow, 'partial rerun dialog overflows at ' + width + ' in ' + theme);
      }
    }
    await page.locator('#btn-report-partial-rerun-start').click();
    await page.locator('#panel-4').waitFor();
    await expectCount(page, '后台生成中 (2/2)');
    assert.equal(await tab('partial').getAttribute('aria-pressed'), 'true');
    await annotateNav();
    assert(await page.locator('#group-tasks-panel').isVisible());
    assert.equal(await bar().evaluate(el => getComputedStyle(el).borderRadius), '10px');

    finish('session-1', 1);
    await page.evaluate(() => ReportJobs.refresh());
    await expectCount(page, '后台生成中 (1/2)');
    assert.match(await tab('session-1').innerText(), /✓.*合成任务一.*观点洞察.*已完成 · 去查看/s);
    await card('session-1').waitFor();
    await surveyNav();
    await page.locator('#qe-entry-picker').waitFor();
    assert.equal(await page.evaluate(() => state.sessionId), null);
    reportGate = {endpoint: '/api/history/session-1', ...Promise.withResolvers()};
    const opening = page.waitForRequest(req => req.url().endsWith('/api/history/session-1?version=1'));
    await tab('session-1').click();
    await opening;
    assert(await tab('session-1').isVisible());
    assert(await card('session-1').isVisible());
    reportGate.resolve();
    reportGate = null;
    await expectReport(page, 'session-1', 1);
    assert.equal(await tab('session-1').count(), 0);
    assert.equal(await card('session-1').count(), 0);
    assert(await tab('partial').isVisible());

    await annotateNav();
    finish('partial', 2);
    await page.evaluate(() => ReportJobs.refresh());
    await expectCount(page, '后台已完成 (1)');
    assert.equal(await page.locator('#report-jobs-count').evaluate(el => getComputedStyle(el, '::before').animationName), 'none');
    assert.match(await tab('partial').innerText(), /局部重做 · 基于 V1/);
    await card('partial').getByRole('button', {name:'立即查看报告'}).click();
    await expectReport(page, 'history', 2);
    assert(await page.locator('#report-partial-rerun-badge').isHidden());
    assert.equal(await card('partial').count(), 0);
    assert(await bar().isHidden());
    assert(calls.includes('/api/history/history?version=2'));

    for (const step of [2, 3]) {
      await seedDraft(page, 'draft-' + step, step);
      await page.evaluate(step => {
        document.getElementById('plan-input').value = '合成草稿 ' + step;
        state.columns = [{name: '尚未提交的题目'}];
      }, step);
      await annotateNav();
      await surveyNav();
      assert(await page.locator('#panel-' + step).isVisible());
      assert.deepEqual(await page.evaluate(() => [state.sessionId, state.columns[0].name,
        document.getElementById('plan-input').value]), ['draft-' + step, '尚未提交的题目', '合成草稿 ' + step]);
    }

    await seedDraft(page, 'session-auto', 3);
    await page.locator('#btn-plan-ok').click();
    await page.locator('#panel-4').waitFor();
    finish('session-auto', 1);
    await expectCurrentReport(page, 'session-auto', 1);
    assert(calls.includes('/api/report/session-auto?version=1'));
    assert(!calls.includes('/api/history/session-auto?version=1'));
    assert(await bar().isHidden(), 'a watched completion is marked visited after the automatic jump');
    assert.equal(await card('session-auto').count(), 0);

    await page.locator('#btn-report-partial-rerun').click();
    await page.locator('#report-partial-rerun-modal').waitFor();
    assert.equal(await page.locator('#report-partial-rerun-base').innerText(), '基础版本 V1');
    await page.locator('#btn-report-partial-rerun-cancel').click();
    await page.locator('#btn-report-regenerate').click();
    await page.locator('#report-regenerate-dialog').waitFor();
    assert.match(await page.locator('#report-regenerate-base').innerText(), /沿用 V1/);
    await page.locator('#report-regenerate-start').click();
    await page.locator('#panel-4').waitFor();
    finish('regenerate', 2);
    await expectCurrentReport(page, 'session-auto', 2);
    assert(await page.locator('#report-partial-rerun-badge').isHidden());
    await page.locator('#btn-report-partial-rerun').click();
    await page.locator('#report-partial-rerun-modal').waitFor();
    assert.equal(await page.locator('#report-partial-rerun-base').innerText(), '基础版本 V2');
    await page.locator('#btn-report-partial-rerun-cancel').click();

    await page.locator('#report-version-trigger').click();
    await page.locator('[data-report-version-option="1"]').click();
    await expectCurrentReport(page, 'session-auto', 1);
    assert.equal(await page.locator('#report-partial-rerun-badge').innerText(), '2 题缺统计');

    // A slow automatic load must yield to a history entry the user chooses in the meantime.
    reportGate = {endpoint: '/api/report/session-auto', ...Promise.withResolvers()};
    const url = origin + '/api/report/session-auto?version=3';
    begin('slow', 'session-auto');
    await page.evaluate(() => ReportJobs.watch('slow'));
    const loading = page.waitForRequest(url);
    finish('slow', 3);
    await loading;
    await openHistory(page);
    reportGate.resolve();
    reportGate = null;
    await card('slow').waitFor();
    await expectReport(page, 'history', 1);
    assert.equal(await page.evaluate(() => state.sessionReport.selectedVersion), 1);
    await page.locator('#btn-report-session').click();
    await expectCurrentReport(page, 'session-auto', 1);
    reportGate = {endpoint: '/api/report/session-auto', ...Promise.withResolvers()};
    const reopening = page.waitForRequest(url);
    await tab('slow').click();
    await reopening;
    assert(await page.locator('#btn-report-regenerate').isDisabled());
    assert(await page.locator('#btn-report-partial-rerun').isDisabled());
    reportGate.resolve();
    reportGate = null;
    await expectCurrentReport(page, 'session-auto', 3);
    assert(await page.locator('#btn-report-regenerate').isEnabled());
    assert(await page.locator('#btn-report-partial-rerun').isEnabled());
    assert(await bar().isHidden());

    // An exact rerun has its own session but partial reruns still target the original archive.
    await page.evaluate(() => resetSurveyAnalysis());
    await seedDraft(page, 'session-linked', 3);
    begin('linked', 'session-linked');
    await page.evaluate(() => ReportJobs.watch('linked'));
    await annotateNav();
    finish('linked', 3);
    await page.evaluate(() => ReportJobs.refresh());
    await card('linked').getByRole('button', {name: '立即查看报告'}).click();
    await expectCurrentReport(page, 'session-linked', 3);
    const partialDetail = page.waitForRequest(origin + '/api/history/history?version=3');
    await page.locator('#btn-report-partial-rerun').click();
    await partialDetail;
    await page.locator('#btn-report-partial-rerun-cancel').click();

    await page.evaluate(() => resetSurveyAnalysis());
    await seedDraft(page, 'session-expired', 3);
    begin('expired', 'session-expired');
    await page.evaluate(() => ReportJobs.watch('expired'));
    finish('expired', 2);
    await expectReport(page, 'session-expired', 2);
    assert(calls.includes('/api/report/session-expired?version=2'));
    assert(calls.includes('/api/history/session-expired?version=2'));
    assert(await bar().isHidden());

    await page.evaluate(() => resetSurveyAnalysis());
    await seedDraft(page, 'session-reopen', 3);
    await page.locator('#btn-plan-ok').click();
    await page.locator('#panel-4').waitFor();
    await annotateNav();
    await surveyNav();
    await page.locator('#qe-entry-picker').waitFor();
    assert.equal(await page.evaluate(() => state.sessionId), null);
    await expectCount(page, '后台生成中 (1/2)');
    await page.close();
    finish('session-reopen', 1);
    page = await trackPage(context, origin);
    await expectCount(page, '后台已完成 (1)');
    await card('session-reopen').getByRole('button', {name:'稍后在历史看'}).click();
    assert(await tab('session-reopen').isVisible(), 'dismissing the notice leaves the completion unread');
    await page.reload();
    await expectCount(page, '后台已完成 (1)');
    assert.equal(await card('session-reopen').count(), 0, 'the same notification does not pop up again');
    await tab('session-reopen').click();
    await expectReport(page, 'session-reopen', 1);
    await page.reload();
    await page.evaluate(() => ReportJobs.refresh());
    assert(await bar().isHidden(), 'visited completion stays cleared after reload');

    begin('resume-case', 'session-1');
    interrupt('resume-case');
    await page.evaluate(() => ReportJobs.refresh());
    await page.locator('#btn-open-history').click();
    const recovery = page.locator('.report-job-card').filter({has: page.locator('[data-job-id="resume-case"]')});
    assert.match(await recovery.innerText(), /已保存至「逐题主题分析」/);
    await recovery.getByRole('button', {name: '继续生成'}).click();
    await page.locator('#panel-4').waitFor();
    await page.getByText('已复用已完成产物', {exact: true}).first().waitFor();
    assert.equal(await page.getByText('已复用已完成产物', {exact: true}).count(), 2);

    interrupt('resume-case', 'cancelled');
    await page.locator('#report-phase-track [data-report-phase="synthesis"].report-phase--failed').waitFor();
    await page.reload();
    await page.locator('#report-phase-track [data-report-phase="synthesis"].report-phase--failed').waitFor();
    assert.match(await page.locator('#report-stream-status-meta').innerText(), /已保存至「逐题主题分析」/);
    await page.locator('#btn-report-restart').click();
    await page.locator('#panel-2').waitFor();
    assert.deepEqual(await page.evaluate(() => [state.sessionId, state.selectedQuestionKeys]), ['session-1', ['1']]);
    assert.equal(jobs.has('resume-case'), false);

    begin('abandon-case', 'session-1');
    interrupt('abandon-case', 'failed');
    await page.evaluate(() => ReportJobs.watch('abandon-case'));
    await page.locator('#btn-report-abandon').click();
    await page.locator('#panel-1').waitFor();
    assert.equal(await page.evaluate(() => state.sessionId), null);
    assert.equal(jobs.has('abandon-case'), false);
    assert.deepEqual(errors, [], 'Chrome console errors or uncaught exceptions');
    console.log('Chrome passed: current analysis, rerun actions, version selection, stale loads, archive fallback, report geometry, background navigation, reload recovery, checkpoint reuse, Step 2 restart, and Step 1 abandonment.');
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => {
  server.closeAllConnections();
  server.close();
});
