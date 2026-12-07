const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const surveyScript = readFileSync(join(__dirname, '../static/js/features/survey.js'), 'utf8');
const headers = ['已玩对局数', '玩娜塔莉亚的体验', '玩玛莎的体验'];
const condition = { column_index: 0, op: 'gte', value: 2, description: '仅纳入已玩对局数至少为 2 的答卷' };
const warning = {
  code: 'multi_subject_single_metric',
  detected_subjects: ['娜塔莉亚', '玛莎'],
  filter_column_index: 0,
  filter_column_name: '已玩对局数',
  requested_condition: '已玩对局数 < 2 不纳入考量',
  reason: '数据表仅提供 1 个核对列，无法确认是否涵盖全部对象，可能误删有效答卷。',
  suggested_actions: ['明确“已进行游戏场数”对应的英雄，并仅在该英雄章节筛选'],
};
const preview = {
  kept_rows: 44, total_rows: 48, excluded_rows: 4,
  column_name: '已玩对局数', condition_text: '≥ 2',
  excluded_value_counts: [{ value: '0', count: 4 }],
};

function page(openingOptions = null) {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) {
      elements.set(id, {
        id, value: '', style: {}, listeners: {}, disabled: false,
        setAttribute() {},
        focus() { this.focused = true; },
        addEventListener(event, listener) { this.listeners[event] = listener; },
      });
    }
    return elements.get(id);
  };
  const context = vm.createContext({
    $: element, state: { sessionId: 'synthetic' }, MATRIX_ROLES: [],
    esc: text => String(text).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
    loadReportStyleOptions: () => Promise.resolve(openingOptions),
    document: { addEventListener() {} }, window: { addEventListener() {} },
  });
  vm.runInContext(surveyScript, context);
  let submits = 0;
  context.confirmPlan = () => { submits++; };
  const content = element('plan-card-content');
  return {
    element, content, submits: () => submits,
    show(overrides = {}, partFilter = null, partPreviews = undefined, globalPreview = undefined) {
      const plan = {
        columns: headers.map((name, index) => ({ index, name, role: index ? 'open_text' : 'scale' })),
        parts: [
          { name: '样本与对局数分布', column_indexes: [0] },
          { name: '娜塔莉亚体验', column_indexes: [1], ...(partFilter ? { filter: partFilter } : {}) },
          { name: '玛莎体验', column_indexes: [2] },
        ],
        analysis_focus: { core_question: '分别分析两位英雄的体验' },
        ...overrides,
      };
      context.state.planData = plan;
      context.showPlanCard(plan, headers, globalPreview, partPreviews, 48);
      return content.innerHTML;
    },
    clickSuggestion(index) {
      content.listeners.click({
        target: { closest: () => ({ dataset: { planFilterSuggestion: String(index) } }) },
      });
    },
  };
}

test('paused warning blocks approval and replaces vague model actions with concrete choices', async () => {
  const p = page({ postwrite_opening_sections: ['样本说明'] });
  const firstQuestion = '是否需要按常用位置细分？';
  const secondQuestion = '是否单独讨论组排反馈？';
  const html = p.show({
    sample_filter_warning: warning,
    open_questions: [warning.reason, firstQuestion, warning.reason, secondQuestion],
  });
  assert.ok(html.indexOf('报告分析大纲') < html.indexOf('待确认的分析思路'));
  assert.match(html, /<div class="plan-section">\s*<div class="plan-section__title">[^]*?待确认的分析思路\s*<\/div>\s*<section class="plan-filter-warning-card"/);
  assert.match(html, /<\/section>\s*<div class="plan-questions">/);
  assert.equal(html.split(warning.reason).length, 2);
  assert.match(html, /class="plan-question__num">Q1<\/span>\s*<span>是否需要按常用位置细分？<\/span>/);
  assert.match(html, /class="plan-question__num">Q2<\/span>\s*<span>是否单独讨论组排反馈？<\/span>/);
  assert.doesNotMatch(html, /class="plan-question__num">Q3/);
  assert.match(html, /已暂停自动全局筛选/);
  assert.match(html, /当前按全量 48 份预览/);
  assert.match(html, /class="scope-chip">娜塔莉亚/);
  assert.match(html, /class="scope-chip">玛莎/);
  assert.match(html, /scope-chip--col">已玩对局数（仅 1 列）/);
  assert.match(html, /已玩对局数 &lt; 2/);
  assert.match(html, /仅筛「娜塔莉亚」章节/);
  assert.match(html, /仅筛「玛莎」章节/);
  assert.match(html, /全部模块统一按此列筛选/);
  assert.match(html, /暂不筛选，按全量分析/);
  assert.match(html, /已暂停“确认方案”/);
  assert.doesNotMatch(html, /class="plan-sample-filter-card|明确“已进行游戏场数”对应的英雄/);
  const approval = p.element('btn-plan-ok');
  assert.equal(approval.disabled, true);
  approval.listeners.click();
  assert.equal(p.submits(), 0);
  await new Promise(resolve => setImmediate(resolve));
  const instructions = [
    '「已玩对局数」仅对应娜塔莉亚，请仅对娜塔莉亚相关章节按“已玩对局数 < 2 不纳入考量”筛选，其他模块章节保留全量不排除',
    '「已玩对局数」仅对应玛莎，请仅对玛莎相关章节按“已玩对局数 < 2 不纳入考量”筛选，其他模块章节保留全量不排除',
    '我确认「已玩对局数」适用于娜塔莉亚、玛莎全部模块，请对全篇统一按“已玩对局数 < 2 不纳入考量”执行全局筛选',
    '暂不执行样本筛选，全篇按全部 48 份答卷分析',
  ];
  for (const [index, instruction] of instructions.entries()) {
    p.clickSuggestion(index);
    assert.equal(p.element('plan-input').value, instruction);
    assert.equal(p.element('plan-input').focused, true);
    assert.equal(p.element('btn-plan-revise').disabled, false);
    assert.equal(approval.disabled, true);
    assert.equal(p.submits(), 0);
  }
  const input = p.element('plan-input');
  input.value = '';
  input.listeners.input();
  assert.equal(approval.disabled, true);
  p.show();
  assert.equal(approval.disabled, false);
  approval.listeners.click();
  assert.equal(p.submits(), 1);
});

test('warning bounds named choices and keeps the global instruction explicit', () => {
  const p = page();
  const three = ['娜塔莉亚', '玛莎', '<img src=x>'];
  const withThree = p.show({ sample_filter_warning: { ...warning, detected_subjects: three } });
  assert.equal([...withThree.matchAll(/data-plan-filter-suggestion="\d+"/g)].length, 5);
  assert.match(withThree, /仅筛「&lt;img src=x&gt;」章节/);
  assert.doesNotMatch(withThree, /<img src=x>/);
  const four = [...three, '莱拉'];
  const withFour = p.show({ sample_filter_warning: { ...warning, detected_subjects: four } });
  assert.equal([...withFour.matchAll(/data-plan-filter-suggestion="\d+"/g)].length, 4);
  assert.doesNotMatch(withFour, /仅筛「莱拉」章节/);
  assert.match(withFour, /仅筛其他对象时，请在修改意见中写明对象名称和筛选条件/);
  p.clickSuggestion(2);
  assert.ok(p.element('plan-input').value.includes(`${four.join('、')}全部模块`));
  assert.equal(p.submits(), 0);
});

test('warning keeps the pending questions section visible when there are no other questions', () => {
  const p = page();
  for (const openQuestions of [[], [warning.reason]]) {
    const html = p.show({ sample_filter_warning: warning, open_questions: openQuestions });
    assert.match(html, /待确认的分析思路\s*<\/div>\s*<section class="plan-filter-warning-card"/);
    assert.doesNotMatch(html, /class="plan-questions"|class="plan-question__num"/);
  }
});

test('chapter filter previews 44 for its own section and keeps other sections at 48', async () => {
  const p = page({ postwrite_opening_sections: ['调研背景'] });
  const html = p.show({}, condition, { 2: preview });
  assert.match(html, /本章样本筛选/);
  assert.match(html, /「已玩对局数」≥ 2（仅纳入 44 \/ 48 份，排除 4 份：0=4 份）/);
  assert.match(html, /本章统计与开放题观点均基于 44 份有效答卷/);
  assert.equal((html.match(/保留全量 48 份答卷/g) || []).length, 2);
  assert.doesNotMatch(html, /plan-filter-warning-card|class="plan-sample-filter-card/);
  await new Promise(resolve => setImmediate(resolve));
  assert.match(p.content.innerHTML, /Part 3<\/span>\s*<span[^>]+>娜塔莉亚体验/);
  assert.match(p.content.innerHTML, /纳入 44 \/ 48 份/);
});

test('explicit global confirmation uses amber while ordinary filters stay green', () => {
  const p = page();
  const confirmed = p.show({ sample_filter: { ...condition, confirmed_multi_subject: true } }, null, {}, preview);
  assert.match(confirmed, /class="plan-sample-filter-card is-warning"/);
  assert.match(confirmed, /已按用户指令生效于全部模块/);
  assert.match(confirmed, /纳入 44 \/ 48 份/);
  assert.equal(p.element('btn-plan-ok').disabled, false);
  const ordinary = p.show({ sample_filter: condition }, null, {}, preview);
  assert.match(ordinary, /全局样本筛选（生效于全部统计、开放题与追问）/);
  assert.doesNotMatch(ordinary, /is-warning|plan-filter-warning-card/);
});

test('zero chapter responses block confirmation and reset on clean plan', () => {
  const p = page();
  const html = p.show({}, condition, { 2: {
    ...preview, kept_rows: 0, excluded_rows: 48, excluded_value_counts: [{ value: '<空值>', count: 48 }],
  } });
  assert.match(html, /part-filter-bar--empty" role="alert"/);
  assert.match(html, /本章筛选后无可用样本/);
  assert.match(html, /&lt;空值&gt;=48 份/);
  const approval = p.element('btn-plan-ok');
  assert.equal(approval.disabled, true);
  approval.listeners.click();
  assert.equal(p.submits(), 0);
  const clean = p.show();
  assert.doesNotMatch(clean, /plan-filter-warning-card|plan-sample-filter-card|part-filter-bar/);
  assert.equal(approval.disabled, false);
});
