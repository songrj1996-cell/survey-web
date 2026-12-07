const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/js/features/survey.js'), 'utf8');
const rule = { column_index: 1, op: 'gte', value: 2, description: '仅纳入已玩对局数至少为 2 的答卷' };
const headers = ['地区', '已玩对局数'];

function createPlanPage(openingOptions = Promise.resolve(null)) {
  const nodes = new Map();
  const getNode = id => {
    if (!nodes.has(id)) {
      nodes.set(id, {
        value: '', style: {}, disabled: false, listeners: {},
        setAttribute() {},
        addEventListener(event, listener) { this.listeners[event] = listener; },
      });
    }
    return nodes.get(id);
  };
  const context = vm.createContext({
    $: getNode, state: { sessionId: 'synthetic' },
    esc: value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
    loadReportStyleOptions: () => openingOptions,
    document: { addEventListener() {} }, window: { addEventListener() {} },
  });
  vm.runInContext(source, context);
  return { context, getNode };
}

function show(page, kept, excluded, ruleForCase = rule) {
  const preview = {
    kept_rows: kept, excluded_rows: excluded, total_rows: 48, blank_rows: 0,
    column_name: '已玩对局数', excluded_value_counts: excluded ? [{ value: '0', count: excluded }] : [],
  };
  const plan = {
    columns: [], parts: [],
    analysis_focus: { core_question: '确认对局体验' },
    ...(ruleForCase ? { sample_filter: ruleForCase } : {}),
  };
  page.context.state.planData = plan;
  page.context.showPlanCard(plan, headers, preview);
  return page.getNode('plan-card-content').innerHTML;
}

test('five prototype states, card placement and approval availability', () => {
  const page = createPlanPage();
  const normal = show(page, 44, 4);
  assert.match(normal, /纳入 44 \/ 48 份/);
  assert.match(normal, /已排除 4 份/);
  assert.match(normal, /排除明细：0（4 份）/);
  assert.match(normal, /已玩对局数 ≥ 2/);
  assert.ok(normal.indexOf('plan-focus-card') < normal.indexOf('plan-sample-filter-card'));
  assert.ok(normal.indexOf('plan-sample-filter-card') < normal.indexOf('plan-section'));
  assert.equal(page.getNode('btn-plan-ok').disabled, false);

  const neutral = show(page, 48, 0);
  assert.match(neutral, /plan-sample-filter-card is-neutral/);
  assert.match(neutral, /排除明细：无/);
  assert.equal(page.getNode('btn-plan-ok').disabled, false);

  const low = show(page, 3, 45);
  assert.match(low, /plan-sample-filter-card is-warning/);
  assert.match(low, /仅纳入 3 \/ 48 份/);
  assert.equal(page.getNode('btn-plan-ok').disabled, false);
  assert.match(show(page, 4, 0), /plan-sample-filter-card is-warning/);
  assert.doesNotMatch(show(page, 5, 43), /plan-sample-filter-card is-warning/);

  const danger = show(page, 0, 48);
  assert.match(danger, /plan-sample-filter-card is-danger/);
  assert.match(danger, /无法生成报告/);
  const input = page.getNode('plan-input');
  const confirm = page.getNode('btn-plan-ok');
  assert.equal(confirm.disabled, true);
  confirm.listeners.click(); // A programmatic click at zero must also stop.
  input.value = '取消全局样本筛选';
  input.listeners.input();
  assert.equal(confirm.disabled, true);
  assert.equal(page.getNode('btn-plan-revise').disabled, false);
  input.value = '';
  input.listeners.input();
  assert.equal(confirm.disabled, true);

  const withoutFilter = show(page, 0, 0, null);
  assert.doesNotMatch(withoutFilter, /plan-sample-filter-card/);
  assert.equal(confirm.disabled, false);
});

test('asynchronous plan repaint retains the zero-sample block and escapes sample text', async () => {
  const page = createPlanPage(Promise.resolve({ postwrite_opening_sections: ['样本说明'] }));
  show(page, 0, 48, { ...rule, description: '<img src=x>' });
  await new Promise(resolve => setImmediate(resolve));
  const html = page.getNode('plan-card-content').innerHTML;
  assert.match(html, /plan-sample-filter-card is-danger/);
  assert.match(html, /样本说明/);
  assert.match(html, /&lt;img src=x&gt;/);
  assert.doesNotMatch(html, /<img src=x>/);
  assert.equal(page.getNode('btn-plan-ok').disabled, true);
});
