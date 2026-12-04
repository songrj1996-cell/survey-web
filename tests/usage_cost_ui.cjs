/* Real cost endpoints and page scripts, with synthetic identity and zero external traffic. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const net = require('node:net');
const {spawn} = require('node:child_process');
const {chromium} = require('playwright');

const project = path.resolve(__dirname, '..');
const validation = process.env.QUICK_VERIFICATION_ROOT;
assert(validation && fs.statSync(validation).isDirectory(), 'Use an isolated validation directory');
const data = fs.mkdtempSync(path.join(validation, 'cost-browser-'));
const marked = process.env.COST_TEST_MARKED || require.resolve('marked').replace(/marked\.cjs$|marked\.esm\.js$/, 'marked.umd.js');
const reportId = '1'.repeat(32);

async function main() {
  const socket = net.createServer();
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port;
  await new Promise(resolve => socket.close(resolve));
  const origin = 'http://127.0.0.1:' + port;
  const code = `
import asyncio, os, sys
from pathlib import Path
import dotenv
dotenv.load_dotenv = lambda *a, **k: False
root = Path(os.environ["DATA_DIR"]).resolve()
def guard(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in ("127.0.0.1", "::1", "localhost"):
        raise AssertionError("External network forbidden")
    targets = []
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)) and (args[2] or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
        targets = [args[0]]
    elif event in ("os.remove", "os.rmdir", "os.mkdir", "os.chmod"):
        targets = [args[0]]
    elif event in ("os.rename", "os.replace"):
        targets = list(args[:2])
    for target in targets:
        if isinstance(target, (str, bytes, os.PathLike)) and not Path(os.fsdecode(target)).resolve().is_relative_to(root):
            raise PermissionError("Fixture write outside isolated directory")
sys.addaudithook(guard)
import uvicorn
from tests.test_llm_cost_tracking import make_browser_app
app = asyncio.run(make_browser_app(Path(os.environ["COST_TEST_MARKED"])))
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["COST_TEST_PORT"]), log_level="error")
`;
  const server = spawn('python', ['-B', '-c', code], {cwd: data, windowsHide: true,
    env: {...process.env, PYTHONPATH: project, DATA_DIR: data, TEMP: data, TMP: data,
      PYTHON_DOTENV_DISABLED: '1', PYTHONIOENCODING: 'utf-8', PYTHONDONTWRITEBYTECODE: '1',
      COST_TEST_MARKED: marked, COST_TEST_PORT: String(port),
      LLM_MODEL_CATALOG_SYNC_FILE: path.join(data, 'prices.json'),
      LLM_MODEL_SETTINGS_FILE: path.join(data, 'models.json'),
      LLM_PRICE_CURRENCY: 'USD', LLM_PRICE_UNIT_TOKENS: '1000000',
      LLM_API_BASE: 'https://offline.invalid/v1', LLM_API_KEY: 'synthetic-offline-key'},
    stdio: ['ignore', 'pipe', 'pipe']});
  let serverOutput = '';
  server.stdout.on('data', data => { serverOutput += data.toString(); });
  server.stderr.on('data', data => { serverOutput += data.toString(); });
  let browser;
  const errors = [];
  const external = [];
  const checks = [];
  try {
    let ready = false;
    for (let attempt = 0; attempt < 100; attempt++) {
      if (server.exitCode !== null) throw new Error('Fixture exited\n' + serverOutput);
      try { if ((await fetch(origin + '/')).ok) { ready = true; break; } } catch {}
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    assert(ready, serverOutput);
    browser = await chromium.launch({channel: 'chrome', headless: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}, acceptDownloads: true});
    page.setDefaultTimeout(7500);
    await page.emulateMedia({reducedMotion: 'reduce'});
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
    page.on('response', response => { if (response.status() >= 400) errors.push(`${response.status()} ${response.url()}`); });
    await page.route('**/*', route => {
      if (route.request().url().startsWith(origin + '/')) return route.continue();
      external.push(route.request().url());
      return route.abort();
    });
    async function asRole(role) {
      await page.context().addCookies([{name: 'fixture_role', value: role, url: origin}]);
      await page.goto(origin);
      await page.evaluate(async () => {
        const response = await fetch('/api/feishu/me');
        PlatformPermissions.apply(await response.json());
      });
    }
    async function widthCheck(selector) {
      const sizes = await page.locator(selector).evaluate(node => ({
        client: node.clientWidth, scroll: node.scrollWidth,
        left: node.getBoundingClientRect().left, right: node.getBoundingClientRect().right,
        viewport: innerWidth, document: document.documentElement.scrollWidth,
      }));
      assert(sizes.client > 0 && sizes.scroll <= sizes.client + 1, JSON.stringify({selector, ...sizes}));
      assert(sizes.left >= -1 && sizes.right <= sizes.viewport + 1 && sizes.document <= sizes.viewport + 1,
        JSON.stringify({selector, ...sizes}));
    }

    await asRole('member');
    assert.equal(await page.evaluate(() => PlatformPermissions.canOpenTab('usage_cost')), false);
    assert.equal(await page.locator('#stab-usage_cost-nav').evaluate(node => node.style.display), 'none');
    await page.evaluate(() => openProfileModal());
    await page.locator('[data-profile-tab="usage"]').click();
    await page.locator('.profile-usage-record').first().waitFor();
    assert.equal(await page.locator('.profile-usage-summary--cost .profile-usage-card').count(), 5);
    await page.locator('[data-profile-period="all"]').click();
    await page.getByText('历史未分拆模型', {exact: true}).waitFor();
    const records = page.locator('.profile-usage-record');
    const shown = await records.allTextContents();
    for (const expected of ['历史反算', '历史未分拆模型', '缺单价待同步', '≥ $0.80', '$2.40']) {
      assert(shown.some(text => text.includes(expected)), expected);
    }
    assert.equal(await page.locator('.profile-usage-record img').count(), 0);
    await page.locator('.profile-usage-record').filter({hasText: '$1.00'}).locator('summary').click();
    const splitTable = page.locator('.profile-usage-record[open] .profile-usage-model-table');
    assert.equal(await splitTable.locator('tbody tr').count(), 2);
    assert.deepEqual(await splitTable.locator('tbody td:nth-child(2)').allTextContents(), ['报告写作', '报告写作']);
    await page.screenshot({animations: 'disabled', path: path.join(data, 'profile-desktop.png')});
    await splitTable.screenshot({animations: 'disabled', path: path.join(data, 'profile-model-table.png')});
    await page.locator('[data-profile-usage-view="report"]').click();
    await page.locator('.profile-usage-group > summary').first().click();
    assert.equal(await page.locator('.profile-usage-group[open] .profile-usage-record').count(), 8);
    for (const width of [736, 390]) {
      await page.setViewportSize({width, height: 844});
      await page.evaluate(() => document.documentElement.removeAttribute('data-theme'));
      await widthCheck('.profile-modal__dialog');
    }
    await page.screenshot({animations: 'disabled', path: path.join(data, 'profile-mobile.png')});
    await page.locator('#btn-profile-close').click();
    checks.push('个人中心五卡、费用五态、分模型展开、报告汇总和窄屏');

    await page.evaluate(id => {
      state.sessionId = id;
      state.viewMode = 'session';
      state.sessionReport.reportMode = 'insight';
      const phase = {models_used: ['primary'], call_count: 1, input_tokens: 100, output_tokens: 10,
        total_tokens: 110, usage_reported_call_count: 1, cost_status: 'estimated', estimated_cost_usd: 0.8};
      state.sessionReport.reportLlmUsage = {phases: {writing: phase}, totals: phase};
      showReport('# 合成报告\n\n这是合成报告正文。', {notify: false});
    }, reportId);
    assert.match(await page.locator('#report-cost-badge').textContent(), /\$0\.80/);
    await page.locator('#btn-report-llm-usage').click();
    await page.locator('#report-related-cost dl').waitFor();
    assert.equal(await page.locator('#report-toolbar-llm-total').textContent(), '当前版本阶段消耗（$0.80）');
    assert.match(await page.locator('#report-related-cost').textContent(), /当前账号累计关联费用.*含多版本产出\/核验\/追问/s);
    for (const label of ['前置规划', '报告产出', '原意核验', '报告追问', '证据翻译']) {
      assert.equal(await page.locator('#report-related-cost dt').getByText(label, {exact: true}).count(), 1);
    }
    assert.match(await page.locator('#report-related-cost').textContent(), /≥/);
    assert.match(await page.locator('#report-toolbar-llm-phases').textContent(), /估算费用 \$0\.80/);
    await widthCheck('#report-toolbar-llm');
    await page.screenshot({animations: 'disabled', path: path.join(data, 'report-mobile.png')});
    await page.setViewportSize({width: 1440, height: 1000});
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'));
    await widthCheck('#report-toolbar-llm');
    await page.screenshot({animations: 'disabled', path: path.join(data, 'report-desktop.png')});
    await page.evaluate(() => {
      state.sessionReport.reportLlmUsage = null;
      renderReportLlmUsage();
    });
    assert.equal(await page.locator('#report-toolbar-llm-total').textContent(), '当前版本阶段消耗（历史未分拆）');
    checks.push('报告浮层区分当前版本与账户累计费用，历史版本有提示，五个分桶可见');

    await asRole('admin');
    assert.equal(await page.evaluate(() => PlatformPermissions.canOpenTab('usage_cost')), true);
    await page.evaluate(() => openDrawer('settings-drawer'));
    await page.locator('#stab-usage_cost-nav').click();
    await page.locator('.admin-cost-kpis').waitFor();
    assert.equal(await page.locator('.admin-cost-kpis .profile-usage-card').count(), 4);
    assert.equal(await page.locator('#admin-cost-retry').isVisible(), false);
    assert(await page.locator('.admin-cost-models progress').count() >= 2);
    await page.locator('[data-cost-period="all"]').click();
    await page.locator('.admin-cost-kpis').waitFor();
    const categoryFilter = page.locator('#admin-cost-category');
    await categoryFilter.selectOption('survey');
    const budgetRows = page.locator('.admin-cost-budget-row');
    await budgetRows.first().waitFor();
    assert.equal(await budgetRows.count(), 3);
    assert.equal(await budgetRows.filter({hasText: '继续核验'}).count(), 0);
    const reportBudget = budgetRows.filter({hasText: '报告生成'});
    const qaBudget = budgetRows.filter({hasText: '报告追问'});
    const budgetTotal = page.locator('#admin-cost-budget-total');
    await reportBudget.locator('input').fill('10');
    await qaBudget.locator('input').fill('5000');
    assert.equal(await reportBudget.locator('[data-budget-subtotal]').textContent(), '$17.00');
    assert.equal(await qaBudget.locator('[data-budget-price]').textContent(), '$0.00016');
    assert.equal(await qaBudget.locator('[data-budget-subtotal]').textContent(), '$0.80');
    assert.equal(await budgetTotal.textContent(), '预计总预算 USD · $17.80');
    await page.locator('#admin-cost-basis').selectOption('p90_usd');
    assert.equal(await reportBudget.locator('[data-budget-subtotal]').textContent(), '$22.60');
    assert.equal(await budgetTotal.textContent(), '预计总预算 USD · $23.40');
    await qaBudget.locator('input').fill('1.5');
    assert.equal(await budgetTotal.textContent(), '预计总预算 USD · —');
    assert.equal(await page.locator('#admin-cost-budget-invalid').isVisible(), true);
    await qaBudget.locator('input').fill('5000');
    await categoryFilter.selectOption('comment');
    await page.getByText('该范围暂无完整计费样本。').waitFor();
    assert.equal(await budgetRows.count(), 0);
    assert.equal(await budgetTotal.textContent(), '预计总预算 USD · —');
    await categoryFilter.selectOption('survey');
    await budgetRows.first().waitFor();
    assert.equal(await reportBudget.locator('input').inputValue(), '10');
    assert.equal(await qaBudget.locator('input').inputValue(), '5000');
    assert.equal(await budgetTotal.textContent(), '预计总预算 USD · $23.40');
    const [download] = await Promise.all([page.waitForEvent('download'), page.locator('#admin-cost-export').click()]);
    assert.equal(download.suggestedFilename(), 'llm-cost-overview.csv');
    assert.equal(fs.readFileSync(await download.path()).subarray(0, 3).toString('hex'), 'efbbbf');
    await page.locator('.admin-cost-budget').scrollIntoViewIfNeeded();
    await page.screenshot({animations: 'disabled', path: path.join(data, 'admin-desktop.png')});
    await page.locator('.admin-cost-budget').screenshot({animations: 'disabled', path: path.join(data, 'budget-desktop.png')});
    for (const width of [736, 390]) {
      await page.setViewportSize({width, height: 844});
      await page.evaluate(() => document.documentElement.removeAttribute('data-theme'));
      await widthCheck('#stab-content-usage_cost');
    }
    await page.locator('.admin-cost-budget').scrollIntoViewIfNeeded();
    await page.screenshot({animations: 'disabled', path: path.join(data, 'admin-mobile.png')});
    await page.locator('.admin-cost-budget').screenshot({animations: 'disabled', path: path.join(data, 'budget-mobile.png')});
    checks.push('管理员菜单、业务筛选、模型占比、多项均值与 P90 小计和总预算、CSV 下载');

    assert((await page.request.post(origin + '/fixture/no-login')).ok());
    await asRole('anonymous');
    assert.equal(await page.evaluate(() => PlatformPermissions.canOpenTab('perms')), false);
    assert.equal(await page.evaluate(() => PlatformPermissions.canOpenTab('usage_cost')), true);
    await page.evaluate(() => openDrawer('settings-drawer'));
    await page.locator('#stab-usage_cost-nav').click();
    await page.locator('.admin-cost-kpis').waitFor();
    assert((await page.request.get(origin + '/api/admin/llm-cost-overview/export.csv')).ok());
    checks.push('免登录模式可浏览费用面板并导出 CSV，成员管理仍隐藏');
    assert.deepEqual(errors, []);
    assert.deepEqual(external, []);
    console.log(JSON.stringify({checks, errors, external, screenshots: data}, null, 2));
  } catch (error) {
    console.error(JSON.stringify({checks, errors, external, artifacts: data, serverOutput}, null, 2));
    throw error;
  } finally {
    await browser?.close();
    server.kill();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
