// Offline browser check. Use the existing Chromium executable and the application's marked 12 asset.
// SURVEY_QA_CHROMIUM=<path> SURVEY_CHART_MARKED=<path> node tests/test_qa_workbench_frontend.js
'use strict';

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { test } = require('node:test');

async function runInBrowser() {
  const result = $('qa-result');
  const panel = $('qa-side');
  const input = $('qa-input');
  const checks = [];
  function check(ok, label) {
    if (!ok) throw new Error(label);
    checks.push(label);
  }
  try {
    document.body.append(panel);
    panel.style.cssText = 'position:fixed;left:0;top:0;width:480px;min-width:0;max-width:none;height:670px';
    const question = '请整理 Q13';
    const answer = '| 分类 | 人数 | 玩家原话 |\n| --- | --- | --- |\n| 卡死 | 5 | =1+1 |\n| 闪退 | 4 | <img src=x onerror=alert(1)> |';
    const copies = [], requests = [];
    let mode = 'ok', progressSeen = false;
    Object.defineProperty(navigator, 'clipboard', { value: {
      writeText: async text => copies.push(text),
      write: async items => copies.push(items[0]),
    } });
    window.fetch = async (url, request) => {
      const body = JSON.parse(request.body);
      requests.push({ url, body });
      const attachments = (body.attachments || []).map(({ kind, name }) => ({
        kind, name, columns: kind === 'table' ? ['分类', '人数', '玩家原话'] : undefined,
      }));
      if (mode === 'error') return new Response(JSON.stringify({ detail: '模板校验失败' }), { status: 400 });
      const stream = new ReadableStream({ start(controller) {
        const send = event => controller.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(event) + '\n\n'));
        send({ type: 'qa_scope', message: '仅包含报告和统计' });
        send({ type: 'qa_progress', message: '核对全量样本', percent: 45 });
        setTimeout(() => {
          progressSeen = panel.querySelector('.qa-progress progress')?.value === 45
            && panel.querySelector('.qa-progress').textContent.includes('核对全量样本');
          if (mode !== 'abort') {
            if (mode !== 'direct') send({ type: 'qa_meta', badges: ['Q13 · N=9'] });
            send({ type: 'chunk', content: answer });
            send({ type: 'qa_done', answer, attachments, charts: { items: [] } });
          }
          controller.close();
        }, 30);
      } });
      return new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } });
    };
    const pngData = document.createElement('canvas').toDataURL('image/png').split(',')[1];
    const png = new File([Uint8Array.from(atob(pngData), c => c.charCodeAt(0))], '合成截图.png', { type: 'image/png' });
    const csv = new File(['分类,人数,玩家原话'], '表格.csv', { type: 'text/csv' });
    state.sessionId = 's';
    Object.assign(state.sessionReport, { reportMd: '合成报告', selectedVersion: 2 });
    applyQAAvailability();
    const clip = new DataTransfer();
    clip.items.add(png);
    input.dispatchEvent(new ClipboardEvent('paste', { clipboardData: clip, bubbles: true, cancelable: true }));
    const thumb = $('qa-attachments').querySelector('img');
    check(!requests.length && thumb, 'clipboard is a draft');
    for (let i = 0; i < 100 && !thumb.complete; i++) {
      await new Promise(done => setTimeout(done, 5));
    }
    check(thumb.naturalWidth > 0, 'image preview decodes');
    function choose(kind, files) {
      const selection = new DataTransfer();
      files.forEach(file => selection.items.add(file));
      const picker = $('qa-' + kind + '-input');
      picker.files = selection.files;
      picker.dispatchEvent(new Event('change'));
    }
    choose('image', [png, png, png]);
    choose('table', [csv]);
    choose('table', [csv]);
    check(!requests.length && $('qa-attachments').children.length === 4, '3 images + 1 table limit');
    $('qa-attachments').querySelector('button').click();
    check($('qa-attachments').children.length === 3, 'remove preview');
    input.value = question;
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true }));
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true }));
    check(!state.qaLoading, 'ignore IME and Shift+Enter');
    await sendQA();
    const req = requests[0];
    check(req?.url === '/api/qa' && req.body.version === 2 && req.body.session_id === 's'
      && req.body.attachments[0].data_base64 === pngData, 'versioned session POST');
    check(progressSeen, 'SSE progress');
    check(panel.querySelector('.qa-meta')?.textContent === 'Q13 · N=9', 'badge from qa_meta');
    check(panel.querySelectorAll('table tbody tr').length === 2 && !panel.querySelector('.qa-message--ai img'), 'GFM table and inert HTML');
    check(panel.querySelector('.qa-message--user .qa-attachments')?.children.length === 3, 'sent labels');
    check(!JSON.stringify(state).includes(pngData) && !$('qa-attachments').children.length, 'no base64 in report state');
    panel.querySelectorAll('.qa-actions button').forEach(button => button.click());
    check(copies[0] === answer, 'copy Markdown');
    const tsv = await (await copies[1].getType('text/plain')).text();
    const rich = await (await copies[1].getType('text/html')).text();
    check(tsv.includes("卡死\t5\t'=1+1") && rich.includes('<th>分类</th>') && !rich.includes('<img'), 'safe TSV + HTML copy');
    renderQAMessages(state.sessionReport.qaMessages);
    check(panel.querySelector('.qa-meta') && panel.querySelector('.qa-message--user .qa-attachment:last-child').title.includes('分类'), 'history replay');
    for (const width of [260, 300, 480]) {
      panel.style.width = width + 'px';
      const tools = panel.querySelector('.qa-tools');
      check(tools.scrollWidth <= tools.clientWidth + 1 && tools.offsetHeight < 45
        && $('qa-messages').scrollWidth <= $('qa-messages').clientWidth + 1, 'layout ' + width + 'px');
    }
    choose('table', [csv]);
    state.sessionReport.selectedVersion = 3;
    applyQAAvailability();
    check(!$('qa-attachments').children.length, 'new version clears draft');
    state.viewMode = 'history';
    state.historyId = 'h';
    Object.assign(state.historyReport, { canEdit: false, reportMd: '合成历史报告', selectedVersion: 4 });
    applyQAAvailability();
    check(input.disabled && $('qa-add-image').disabled && $('qa-add-table').disabled && $('btn-qa-send').disabled, 'view-only blocked');
    state.historyReport.canEdit = true;
    applyQAAvailability();
    input.value = question;
    choose('table', [csv]);
    mode = 'error';
    await sendQA();
    check(input.value === question && $('qa-attachments').children.length === 1 && panel.textContent.includes('模板校验失败'), 'failure retains draft');
    mode = 'ok';
    await sendQA();
    check(requests.at(-1).url === '/api/history-qa' && requests.at(-1).body.history_id === 'h'
      && requests.at(-1).body.version === 4, 'versioned history POST');
    mode = 'direct';
    input.value = question;
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
    for (let i = 0; i < 100 && state.qaLoading; i++) {
      await new Promise(done => setTimeout(done, 5));
    }
    check(!requests.at(-1).body.attachments, 'next turn has no attachments');
    check(state.historyReport.qaMessages.at(-1).qa_meta.badges[0] === '仅包含报告和统计', 'direct answer scope');
    input.value = question;
    mode = 'abort';
    await sendQA();
    check(input.value === question && panel.textContent.includes('未收到完整回答'), 'reject incomplete SSE');
    mode = 'ok';
    for (const name of ['quick', 'insight', 'statistics', 'crosstab']) {
      state.historyReport.mode = state.historyId = name;
      applyQAAvailability();
      input.value = question;
      await sendQA();
      check(requests.at(-1).body.history_id === name && panel.querySelector('table') && panel.querySelector('.qa-meta'), 'mode ' + name);
    }
    const chart = '| 指标 | 玩家 A | 玩家 B |\n| --- | --- | --- |\n| 均值 | 3 | 4 |\n| 样本量 | 5 | 6 |';
    renderQAMessages([{ role: 'assistant', content: chart }]);
    check(panel.querySelector('.report-chart-block') && panel.querySelectorAll('.qa-actions button').length === 2, 'legacy chart enhancement');
    check(!window.testErrors.length, 'no page errors ' + window.testErrors.join(', '));
    result.textContent = 'OK ' + checks.length;
  } catch (error) {
    result.textContent = 'FAIL ' + error.stack;
  }
}

const browser = process.env.SURVEY_QA_CHROMIUM;
const vendor = process.env.SURVEY_CHART_MARKED;
test('offline report QA sidebar', {
  skip: !browser || !vendor ? 'Set SURVEY_QA_CHROMIUM and SURVEY_CHART_MARKED' : false,
}, () => {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'qa-panel-smoke-'));
  const read = file => fs.readFileSync(path.resolve(__dirname, '../static', file), 'utf8');
  const html = read('index.html').replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '').replace(/<(link|img)\b[^>]*>/gi, '');
  const css = ['style.css', 'report-sources.css', 'css/qa.css', 'survey-entry.css'].map(read).join('\n');
  const csp = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src blob:">';
  const markedSource = fs.readFileSync(vendor, 'utf8');
  assert.match(markedSource.slice(0, 150), /marked v12\.0\.0/);
  const scripts = [
    'window.testErrors=[]; window.onerror=e=>window.testErrors.push(e); window.fetch=async()=>{throw new Error("unexpected fetch")};',
    markedSource, read('js/core/core.js'), read('js/features/report-charts.js'), read('js/features/report.js'),
    '(' + runInBrowser.toString() + ')()',
  ].map(script => '<script>' + script.replace(/<\/script>/gi, '<\\/script>') + '</script>').join('\n');
  const file = path.join(temp, 'offline.html');
  fs.writeFileSync(file, html.replace('<head>', () => '<head>' + csp + '<style>' + css + '</style>')
    .replace('</body>', () => '<pre id="qa-result">pending</pre>' + scripts + '</body>'));
  const output = execFileSync(browser, [
    '--headless', '--user-data-dir=' + path.join(temp, 'profile'), '--disable-gpu', '--disable-background-networking',
    '--in-process-gpu', '--single-process', '--virtual-time-budget=4500', '--dump-dom', pathToFileURL(file).href,
  ], { cwd: temp, encoding: 'utf8', timeout: 15000, windowsHide: true, maxBuffer: 8e6 });
  const result = output.match(/<pre id="qa-result">([\s\S]*?)<\/pre>/)?.[1] || 'Missing browser result';
  assert.match(result, /^OK /, result);
  console.log(result + ' browser assertions');
});
