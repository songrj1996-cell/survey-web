
// Browser acceptance against the production report page. All HTTP is intercepted.
'use strict';
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '..');
const staticDir = path.join(root, 'static');
const vendor = process.env.SURVEY_CHART_MARKED;
assert(vendor && fs.statSync(vendor).isFile(), 'Set SURVEY_CHART_MARKED to the app’s existing marked 12.0.0 asset');
const origin = 'http://127.0.0.1:8765';
const claim = '玩家对曲目的选择有明显差异。';
const chartTemp = fs.mkdtempSync(path.join(os.tmpdir(), 'survey-chart-browser-'));
const snapshots = JSON.parse(execFileSync('python', ['-c', `
import asyncio, json
from app.services.report_charts import build_report_charts
from app.services.report_postwrite_inputs import audit_body_index
from app.services.stats_presentation import fold_categorical_tables
from survey_stats import build_scale_distribution_catalog
from tests.test_report_charts import RATINGS, MATRIX, CHOICE, ratings_fixture
from tests.test_stats_presentation import LOW_SHARE_TABLE

async def fixtures():
    md = RATINGS.replace("| 指标", "${claim}\\n\\n| 指标")
    scale = build_scale_distribution_catalog(*ratings_fixture())
    reports = {
        "quick": (md, "quick", "standard", scale),
        "insight": ("# 合成洞察\\n" + MATRIX, "insight", "standard", []),
        "statistics": ("# 合成统计\\n\\n" + CHOICE, "statistics", "quantitative", []),
        "rollup": (fold_categorical_tables("# 合成归并\\n\\n" + LOW_SHARE_TABLE), "statistics", "quantitative", []),
        "crosstab": ("# 合成跑数表\\n\\n" + CHOICE.replace("频数 | 占比", "总体").replace(
            "| --- | --- | --- |", "| --- | --- |").replace("| 12 |", "|").replace("| 8 |", "|"),
            "statistics", "crosstab", []),
    }
    result = {}
    for key, (body, mode, source, pool) in reports.items():
        charts = await build_report_charts(body, scale_distributions=pool, report_mode=mode, use_llm=False)
        report = {"report_md": body, "report_mode": mode, "mode": source, "report_charts": charts,
                  "version": 1, "selected_version": 1, "active_report_version": 1, "can_edit": True}
        if key == "quick":
            report["report_audit"] = {"status": "partial", "audit_state": "not_started",
                                      "selection_blocks": audit_body_index(body)}
            report["input_snapshot"] = {"report_engine": "postwrite-v1"}
        result[key] = report
    result["rollup"]["raw_rollup_fixture"] = "# 合成归并\\n\\n" + LOW_SHARE_TABLE
    print(json.dumps(result, ensure_ascii=False))

asyncio.run(fixtures())
`], {
  cwd: root, encoding: 'utf8',
  env: { ...process.env, PYTHONUTF8: '1', DATA_DIR: chartTemp, LLM_MODEL_SETTINGS_FILE: path.join(chartTemp, 'models.json') },
}).trim().split(/\r?\n/).at(-1));

function version(report, v) {
  return { ...report, version: v, selected_version: v, active_report_version: 2,
    report_versions: [1, 2].map(num => ({ version: num, kind: num === 1 ? 'initial' : 'regenerate',
      report_mode: report.report_mode, report_status: num === 1 ? 'complete' : report.report_audit?.status || 'complete' })) };
}

async function run() {
  const browser = await chromium.launch({channel: 'chrome', headless: true, downloadsPath: chartTemp,
    args: ['--disable-background-networking']});
  try {
    const page = await browser.newPage({ viewport: {width: 1440, height: 940}, acceptDownloads: true });
    page.setDefaultTimeout(8000);
    const errors = [];
    const background = {
      job_id: 'chart-background', type: 'report', status: 'running', report_mode: 'statistics',
      phase: 'finalize', phase_index: 4, phase_title: '整理结果', title: '合成跑数表', revision: 1,
      started_at: Date.now() / 1000, phase_details: {},
    };
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.hostname === 'cdn.jsdelivr.net' && url.pathname === '/npm/marked@12.0.0/marked.min.js') {
        return route.fulfill({path: vendor, contentType: 'text/javascript'});
      }
      if (url.origin !== origin) return route.abort('blockedbyclient');
      if (url.pathname === '/') return route.fulfill({path: path.join(staticDir, 'index.html')});
      if (url.pathname.startsWith('/static/')) {
        const file = path.resolve(staticDir, url.pathname.slice('/static/'.length));
        if (file.startsWith(staticDir + path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) {
          return route.fulfill({path: file});
        }
        return route.fulfill({status: 404, body: ''});
      }
      const match = url.pathname.match(/^\/api\/history\/(quick|insight|statistics|crosstab|rollup)(?:\/versions\/(\d+))?$/);
      if (match) {
        const active = snapshots[match[1]];
        const v = Number(match[2] || url.searchParams.get('version') || 2);
        const legacy = { ...active, report_charts: undefined, report_audit: undefined, report_status: 'complete' };
        if (match[1] === 'quick') {
          legacy.report_md = legacy.report_md.replace('67.2% | 68.8% | 77.6%', '67.2% (84 人) | 68.8%（86人） | 77.6% (97)');
        } else if (match[1] === 'insight') {
          legacy.report_md = legacy.report_md.replace('30 (30%) | 40 (40%) | 30 (30%)', '67.2% (84 人) | 32.8%（41份） | 0% (0)')
            .replace('50 (50%)', '50人次（50％）');
        } else if (match[1] === 'rollup') {
          legacy.report_md = active.raw_rollup_fixture;
        }
        return route.fulfill({json: version(v === 2 ? active : legacy, v)});
      }
      if (url.pathname === '/api/report/chart-session' && url.searchParams.get('version') === '1') {
        return route.fulfill({json: version(snapshots.statistics, 1)});
      }
      if (url.pathname === '/api/feishu/me') return route.fulfill({json: {
        logged_in: true, permission_levels: {survey: 'use'},
        feature_catalog: [{key: 'research', label: '调研', children: [{key: 'survey', label: '问卷分析'}]}],
      }});
      if (url.pathname === '/api/report-jobs/chart-background') return route.fulfill({json: background});
      if (url.pathname === '/api/report-jobs/chart-background/events') {
        const job = {...background, status: 'completed', revision: 2, finished_at: Date.now() / 1000,
          result_history_id: 'crosstab', result_version: 2};
        return route.fulfill({contentType: 'text/event-stream',
          body: 'data: ' + JSON.stringify({type: 'job_snapshot', job}) + '\n\n'});
      }
      if (url.pathname.endsWith('/report-jobs')) return route.fulfill({json: []});
      return route.fulfill({json: {}});
    });

    await page.goto(origin, {waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => typeof openHistoryEntry === 'function' && Boolean(window.ReportCharts));
    const open = async id => {
      await page.waitForFunction(() => window.PlatformPermissions?.canUse('survey'));
      assert.equal(await page.evaluate(id => openHistoryEntry(id, 2), id), true);
      await page.locator('.report-chart-block').first().waitFor();
    };
    const block = page.locator('.report-chart-block').first();
    const view = name => block.getByRole('button', {name, exact: true});
    const pressed = async name => assert.equal(await view(name).getAttribute('aria-pressed'), 'true');
    const verifySvg = async () => {
      await page.waitForFunction(() => {
        const plot = document.querySelector('.report-chart-block .report-chart-plot');
        const svg = plot?.querySelector('svg');
        return svg && Number(svg.getAttribute('width')) === Math.max(520, Math.min(760, plot.clientWidth));
      });
      const specs = await block.locator('.report-chart-plot svg').evaluate(svg => ({
        width: Number(svg.getAttribute('width')), viewBox: svg.viewBox.baseVal.width,
        actual: svg.getBoundingClientRect().width,
        labels: [...svg.querySelectorAll('text')].map(label => label.getAttribute('font-size')),
        height: Number(svg.getAttribute('height')),
      }));
      assert.equal(specs.width, specs.viewBox);
      assert(specs.actual <= specs.width + 1);
      assert(specs.labels.length && specs.labels.every(size => size === '12'));
      return specs;
    };

    await open('quick');
    await pressed('箱型图');
    assert.equal(await block.locator('.report-chart-switch button').count(), 4);
    assert.equal(await block.locator('table').count(), 1);
    assert(await block.locator('table').isHidden());
    assert.equal(await block.locator('.report-chart-plot .box-hover-bg').count(), 0);
    await verifySvg();
    const mean = block.locator('svg .report-chart-mark').last();
    await mean.focus();
    assert.match(await block.locator('.report-chart-tooltip').innerText(), /离群值 1 分（4 人）、2 分（5 人）/);
    await mean.evaluate(node => node.blur());
    if (process.env.SURVEY_CHART_SCREENSHOTS) {
      await page.evaluate(() => document.documentElement.removeAttribute('data-theme'));
      await block.screenshot({path: path.join(process.env.SURVEY_CHART_SCREENSHOTS, 'boxplot-dark.png')});
      await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'));
      await block.screenshot({path: path.join(process.env.SURVEY_CHART_SCREENSHOTS, 'boxplot-light.png')});
    }
    const {width, height} = await verifySvg();
    const copy = block.locator('.report-chart-download');
    const copyStatus = block.locator('.report-chart-status');
    const assertCardPng = bytes => {
      assert.equal(bytes.subarray(1, 4).toString(), 'PNG');
      assert.equal(bytes.readUInt32BE(16), (width + 30) * 2, 'Card width includes padding and border at 2×');
      assert(bytes.readUInt32BE(20) > (height + 52) * 2, 'PNG includes a header above the chart with padding and a legend');
    };
    await page.evaluate(() => {
      window.ClipboardItem = class {
        constructor(data) { this.data = data; }
      };
      Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
        async write(items) {
          window.clipboardItems = items;
          await new Promise(resolve => { window.finishChartCopy = resolve; });
          window.chartClipboardPng = await items[0].data['image/png'];
        },
      }});
    });
    await view('复制图片').click();
    await view('复制中…').waitFor();
    assert(await copy.isDisabled());
    await page.evaluate(() => window.finishChartCopy());
    await view('已复制').waitFor();
    assert.match(await copy.getAttribute('class'), /\bis-copied\b/);
    assert.equal(await copyStatus.textContent(), '图片已复制到剪贴板。');
    const clipboard = await page.evaluate(async () => ({
      count: window.clipboardItems.length,
      type: window.chartClipboardPng.type,
      header: [...new Uint8Array(await window.chartClipboardPng.slice(0, 24).arrayBuffer())],
    }));
    assert.equal(clipboard.count, 1);
    assert.equal(clipboard.type, 'image/png');
    assertCardPng(Buffer.from(clipboard.header));
    await view('复制图片').waitFor();
    assert.doesNotMatch(await copy.getAttribute('class'), /\bis-copied\b/);

    await view('复制图片').click();
    await page.evaluate(() => window.finishChartCopy());
    await view('已复制').waitFor();
    await view('分值堆叠图').click();
    assert.equal(await copy.textContent(), '复制图片');
    assert.doesNotMatch(await copy.getAttribute('class'), /\bis-copied\b/);
    assert.equal(await copyStatus.textContent(), '');

    await view('箱型图').click();
    await page.evaluate(() => {
      navigator.clipboard.write = async () => { throw new Error('Clipboard write denied'); };
    });
    await view('复制图片').click();
    await block.getByText('复制图片失败，可以再试一次。', {exact: true}).waitFor();
    assert(await view('复制图片').isEnabled());

    for (const missing of ['ClipboardItem', 'clipboard.write']) {
      await page.evaluate(missing => {
        if (missing === 'ClipboardItem') {
          window.chartClipboardItem = window.ClipboardItem;
          window.ClipboardItem = undefined;
        } else {
          window.ClipboardItem = window.chartClipboardItem;
          navigator.clipboard.write = undefined;
        }
      }, missing);
      const [download] = await Promise.all([page.waitForEvent('download'), view('复制图片').click()]);
      assert.match(download.suggestedFilename(), /评分对比-箱型图\.png$/);
      assertCardPng(fs.readFileSync(await download.path()));
      await block.getByText('当前环境不支持剪贴板写入图片，已改为下载 PNG。', {exact: true}).waitFor();
    }
    await view('分值堆叠图').click();
    await verifySvg();
    await view('均值与好评对比').click();
    await verifySvg();
    await view('原表格').click();
    await pressed('原表格');
    assert(await block.locator('table').isVisible());
    assert(await view('复制图片').isDisabled());
    await page.reload({waitUntil: 'domcontentloaded'});
    await open('quick');
    await pressed('原表格');

    await view('箱型图').click();
    assert(await page.locator('#btn-report-postwrite-review').isVisible());
    await page.evaluate(claim => {
      const content = document.getElementById('report-content');
      const paragraph = [...content.querySelectorAll('p')].find(node => node.textContent.includes(claim));
      const walker = document.createTreeWalker(paragraph, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const node = walker.currentNode;
        const start = node.textContent.indexOf(claim);
        if (start < 0) continue;
        const range = document.createRange();
        range.setStart(node, start);
        range.setEnd(node, start + claim.length);
        const selection = getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        PostwriteReview.updateSelection(content);
        break;
      }
    }, claim);
    assert(await page.getByRole('button', {name: '核验所选', exact: true}).isVisible());
    await page.evaluate(() => getSelection().removeAllRanges());
    await page.setViewportSize({width: 390, height: 850});
    await page.waitForFunction(() => document.querySelector('.report-chart-plot svg').getAttribute('width') === '520');
    const mobile = await verifySvg();
    assert(mobile.actual < 390);
    await page.setViewportSize({width: 1440, height: 940});

    assert.equal(await page.evaluate(() => loadHistoryReportVersion(1)), true);
    await pressed('均值与好评对比');
    assert.deepEqual(await block.locator('.report-chart-switch button').allTextContents(),
      ['均值与好评对比', '分组柱状图', '横向条形图', '原表格']);
    assert.deepEqual(await block.locator('svg g[aria-label]').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label'))), [
      '曲目 A，平均分 3.82，4–5 分占比 67.2%，5 分占比 26.4%',
      '曲目 B，平均分 3.84，4–5 分占比 68.8%，5 分占比 26.4%',
      '曲目 C，平均分 4.11，4–5 分占比 77.6%，5 分占比 44%',
    ]);
    for (const name of ['分组柱状图', '横向条形图']) {
      await view(name).click();
      await verifySvg();
    }
    await view('原表格').click();
    assert.match(await block.locator('table').innerText(), /67\.2% \(84 人\)/);

    const meanOnly = await page.evaluate(() => {
      const scratch = document.createElement('div');
      document.body.append(scratch);
      scratch.innerHTML = renderMarkdown(`| 比较项目 | 曲目 A | 曲目 B | 曲目 C |
| --- | --- | --- | --- |
| 平均值 | 3.82 分 | 3.84 | — |
| 高分占比 | 67.2% (84 人) | 101% (86 人) | — |`);
      ReportCharts.enhance(scratch, {reportCharts: null}, 'legacy-mean-only');
      const choices = [...scratch.querySelectorAll('.report-chart-switch button')].map(button => button.textContent);
      ReportCharts.enhance(scratch, {reportCharts: {items: []}}, 'legacy-mean-only');
      scratch.remove();
      return choices;
    });
    assert.deepEqual(meanOnly, ['横向条形图', '纵向柱状图', '原表格']);

    await open('insight');
    await pressed('百分比堆叠图');
    for (const name of ['分组柱状图', '热力图']) {
      await view(name).click();
      await pressed(name);
      await verifySvg();
    }
    assert.equal(await page.evaluate(() => loadHistoryReportVersion(1)), true);
    await pressed('百分比堆叠图');
    await view('热力图').click();
    for (const label of ['曲目 A · 第 1 名 · 67.2%（84人）', '曲目 A · 第 2 名 · 32.8%（41人）',
      '曲目 A · 第 3 名 · 0%（0人）', '曲目 B · 第 1 名 · 50%（50人）']) {
      assert.equal(await block.locator(`svg g[aria-label="${label}"]`).count(), 1);
    }
    assert.equal(await page.evaluate(() => loadHistoryReportVersion(2)), true);
    await pressed('热力图');

    await open('statistics');
    await pressed('横向条形图');
    for (const name of ['环形图', '纵向柱状图']) {
      await view(name).click();
      await verifySvg();
    }
    assert.equal(await page.evaluate(async () => {
      state.sessionId = 'chart-session';
      return await loadSessionReportVersion(1);
    }), true);
    await pressed('横向条形图');
    assert.equal(await page.evaluate(() => state.viewMode), 'session');

    await page.evaluate(() => ReportJobs.watch('chart-background'));
    await page.waitForFunction(() => state.historyId === 'crosstab' && document.querySelector('.report-chart-block'));
    await pressed('横向条形图');
    assert.equal(await view('箱型图').count(), 0);
    assert.equal(await view('环形图').count(), 0);
    await view('棒棒糖图').click();
    await verifySvg();

    await open('rollup');
    const rollupNote = '所有占比低于 0.5% 的选项已汇入“其他”（共 2 项，合计 0.3%）；完整明细可以通过追问功能获取。';
    for (const versionNumber of [2, 1]) {
      assert.equal(await page.evaluate(v => loadHistoryReportVersion(v), versionNumber), true);
      for (const name of ['横向条形图', '纵向柱状图', '棒棒糖图', '环形图']) {
        await view(name).click();
        assert.equal(await block.locator('.report-chart-card .report-chart-rollup-note').innerText(), rollupNote);
        assert.equal(await block.locator('svg g[aria-label="其他（占比 < 0.5% 项） · 0.3%"]').count(), 1);
      }
      await view('原表格').click();
      assert.equal(await block.locator('.report-chart-original .report-chart-rollup-note').innerText(), rollupNote);
      const rows = await block.locator('tbody tr').allTextContents();
      assert.equal(rows.length, 4);
      assert.match(rows.at(-1), /其他（占比 < 0\.5% 项）\s*3\s*0\.3%/);
    }
    await view('横向条形图').click();
    await page.evaluate(() => {
      window.rollupPngText = [];
      const draw = CanvasRenderingContext2D.prototype.fillText;
      CanvasRenderingContext2D.prototype.fillText = function (value, ...args) {
        window.rollupPngText.push(value);
        return draw.call(this, value, ...args);
      };
      navigator.clipboard.write = async items => {
        window.rollupPng = await (items[0].data ? items[0].data['image/png'] : items[0].getType('image/png'));
      };
    });
    await view('复制图片').click();
    await view('已复制').waitFor();
    assert(await page.evaluate(() => window.rollupPng.type === 'image/png'));
    assert.match(await page.evaluate(() => window.rollupPngText.join('')), /合计 0\.3%.*完整明细可以通过追问功能获取/);

    // Wrong index is recoverable via contents. Matching headings and headers
    // alongside different figures must leave the table alone.
    const binding = await page.evaluate(({report_md, report_charts}) => {
      const scratch = document.createElement('div');
      document.body.append(scratch);
      const item = report_charts.items[0];
      const payload = {reportCharts:{items:[{...item, table_index: 99}]}};
      scratch.innerHTML = renderMarkdown(report_md);
      ReportCharts.enhance(scratch, payload, 'binding-test');
      const recovered = scratch.querySelectorAll('.report-chart-block').length;
      scratch.innerHTML = renderMarkdown(report_md.replace('60%', '61%'));
      ReportCharts.enhance(scratch, payload, 'binding-test');
      const rejected = scratch.querySelectorAll('.report-chart-block').length;
      scratch.innerHTML = '';
      ReportCharts.enhance(scratch, payload, 'binding-test');
      scratch.remove();
      return {recovered, rejected};
    }, snapshots.statistics);
    assert.deepEqual(binding, {recovered: 1, rejected: 0});
    assert.deepEqual(errors, []);
    console.log('PASS: ten chart views, legacy scale and percentage cells, exact-version recovery, quick selection, responsive SVG and full-card PNG copy/download');
  } finally {
    await browser.close();
  }
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
