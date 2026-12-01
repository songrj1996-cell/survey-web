const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const review = require('../static/js/features/report-postwrite-review.js');
const sentence = '玩家需要较长时间熟悉卡牌效果。';
const report = '# 报告\n\n## 第四章 玩法体验\n\n### 4.1 上手过程\n\n' + sentence
  + '\n\n## 第五章 建议\n\n### 5.1 再次提及\n\n' + sentence;
function fixture(check, count) {
  const ctx = {reportMd:report, reportAudit:{status:'complete', registration_status:'complete',
    checked_claims:1, registered_claims:1, checks:check ? [check] : [], counts:count ? [count] : [],
    checkpoint:{registry:{claims:[{id:'C001',original:sentence,block_ids:['B0004'],count_task_ids:['T001']}]}}}};
  return ctx;
}
function check(verdict = 'issue', extra = {}) {
  return {id:'C001', original:sentence, verdict, complete:true, reason:'需要确认',
    sources:[{relation:'direct', source:{player:'P00002',source_row:2,question:{translation:'体验评价'},original:'需要一点时间。'}}], ...extra};
}
test('passed source support, reasonable explanations and suggestions produce no problem entries', () => {
  for (const verdict of ['supported','inference','advice']) {
    const ctx = fixture(check(verdict));
    const before = JSON.stringify(ctx);
    assert.equal(review.build(ctx).issues.length, 0);
    assert.equal(JSON.stringify(ctx), before);
  }
});
test('passed cards use saved verdicts, reasons, exact counts and supporting sources', () => {
  const extras = [
    {relation:'unrelated', source:{original:'不相关原文'}},
    {relation:'direct', source:{kind:'python_statistic', original:'内部统计对象'}},
  ];
  for (const [verdict, label] of [['supported','原文直接支持'], ['inference','合理解释'], ['advice','合理建议']]) {
    const result = check(verdict, {reason:'保存的通过依据', sources:[...check().sources, ...extras]});
    const count = {id:'T001', reviewed:true, exact:true, count:2, denominator:10, percent:20, issues:[], members:[
      {player:'R2', count:true, sources:[{relation:'direct', source:{original:'计入的原文'}}]},
      {player:'R3', count:false, sources:[{relation:'direct', source:{original:'未计入的原文'}}]},
    ]};
    const ctx = fixture(result, count);
    ctx.reportAudit.audit_state = 'scoped_partial';
    ctx.reportAudit.completed_claim_ids = ['C001'];
    const original = JSON.stringify(ctx);
    const model = review.build(ctx);
    assert.equal(model.issues.length, 0);
    assert.deepEqual(model.counts, {high:0, low:0, uncertain:0});
    assert.equal(model.passed.length, 1);
    const [item] = model.passed;
    assert.equal(item.original, sentence);
    assert.equal(item.path, '第四章 玩法体验 › 4.1 上手过程');
    assert.deepEqual(item.claimIds, ['C001']);
    assert.equal(item.verdictLabel, label);
    assert.equal(item.reason, '保存的通过依据');
    assert.deepEqual(item.countNotes, ['核对结果为 2 / 10 人（20%）。']);
    assert.deepEqual(item.sources.map(({player, original})=>[player, original]),
      [['原始数据第 2 行玩家', '需要一点时间。'], ['玩家 R2', '计入的原文']]);
    assert.equal(JSON.stringify(ctx), original);
  }
});
test('unfinished and concerned checks do not become passed cards', () => {
  const count = {id:'T001', reviewed:true, exact:true, issues:[]};
  for (const ctx of [
    fixture(check('supported', {complete:false}), count),
    fixture(check('supported', {citation_issues:[{reason:'错引'}]}), count),
    fixture(check('supported'), {...count, reviewed:false}),
    fixture(check('supported'), {...count, exact:false, review_status:'ambiguous'}),
    fixture(check('supported'), {...count, issues:['人数不同']}),
    fixture(check('supported')),
  ]) assert.equal(review.build(ctx).passed.length, 0);
  const pending = fixture(check('supported'), count);
  pending.reportAudit.completed_claim_ids = [];
  assert.equal(review.build(pending).passed.length, 0);
});
test('legacy passed results show saved fields without inventing supporting evidence', () => {
  const ctx = {reportMd:'## 真实章节\n\n唯一原句',
    reportAudit:{status:'complete', checks:[{id:'old', original:'唯一原句', verdict:'inference'}]}};
  const [result] = review.build(ctx).passed;
  assert.equal(result.path, '真实章节');
  assert.equal(result.verdictLabel, '合理解释');
  assert.equal(result.reason, '');
  assert.deepEqual(result.sources, []);
  assert.deepEqual(result.countNotes, []);
});
test('a real citation issue remains visible even when meaning was supported', () => {
  const model = review.build(fixture(check('supported',{citation_issues:[{reason:'引用了其他题的回答'}]})));
  assert.equal(model.issues.length, 1);
  assert.equal(model.issues[0].risk, 'high');
});
test('known unrelated meaning is high risk; ambiguous and unclassified issues are not guessed', () => {
  assert.equal(review.build(fixture(check('issue',{sources:[{relation:'unrelated'}]}))).issues[0].risk,'high');
  assert.equal(review.build(fixture(check('uncertain'))).issues[0].risk,'uncertain');
  assert.equal(review.build(fixture(check('issue',{reason:'完全错误!!!'}))).issues[0].risk,'uncertain');
});
test('only a bounded degree change is low risk; negation, subject and count changes cannot be downgraded', () => {
  const repair = sentence.replace('较长时间','一些时间');
  assert.equal(review.build(fixture(check('issue',{repair}))).issues[0].risk,'low');
  for (const other of [repair.replace('需要','不需要'),repair.replace('玩家','所有玩家'),repair.replace('卡牌','Survival'),repair+'多数人如此。']) {
    assert.notEqual(review.build(fixture(check('issue',{repair:other}))).issues[0].risk,'low');
  }
  assert.equal(review.build(fixture(check('issue',{repair,citation_issues:[{reason:'错引'}]}))).issues[0].risk,'high');
});
test('position follows block binding rather than the first repeated sentence', () => {
  const ctx = fixture(check());
  let issue = review.build(ctx).issues[0];
  assert.equal(issue.path, '第四章 玩法体验 › 4.1 上手过程');
  ctx.reportAudit.checkpoint.registry.claims[0].block_ids = ['B0007'];
  issue = review.build(ctx).issues[0];
  assert.equal(issue.path, '第五章 建议 › 5.1 再次提及');
  assert.equal(issue.locations[0].start, report.lastIndexOf(sentence));
});
test('ambiguous legacy locations and absent paragraphs never invent a chapter', () => {
  const ctx = fixture(check());
  delete ctx.reportAudit.checkpoint;
  assert.equal(review.build(ctx).issues[0].canLocate, false);
  assert.match(review.build(ctx).issues[0].path,/多处/);
  ctx.reportAudit.checks[0].original = '不存在的原句';
  assert.match(review.build(ctx).issues[0].path,/暂未定位/);
});
test('headings inside fenced code do not change the report location', () => {
  const md = '# 报告\n\n## 实际章节\n\n~~~\n## 假标题\n~~~\n\n原句';
  const index = review.blockIndex(md);
  assert.deepEqual(review.locations(index,'原句')[0].path, ['实际章节']);
});
test('section identity follows the exact Markdown heading even when labels repeat', () => {
  const md = '## 观察\n\n### 4.4 环节\n\n第一条。\n\n#### 补充\n\n同一个抽屉组。\n\n### 4.4 环节\n\n另一条。';
  const index = review.blockIndex(md);
  assert.equal(index.sectionAt(md.indexOf('第一条')), md.indexOf('### 4.4'));
  assert.equal(index.sectionAt(md.indexOf('同一个')), md.indexOf('### 4.4'));
  assert.equal(index.sectionAt(md.indexOf('另一条')), md.lastIndexOf('### 4.4'));
});
test('setext headings, table blocks, Unicode and blank-block numbering keep real positions', () => {
  const md = '报告\n===\n\n第四章\n---\n\n\n\n| 玩家 | 意见 |\n| --- | --- |\n| 玩家甲 | 有趣 |';
  const index = review.blockIndex(md);
  assert.deepEqual(index.blocks.map(block=>block.id),['B0001','B0002','B0004']);
  assert.deepEqual(review.locations(index,'玩家甲',['B0004'])[0].path,['第四章']);
});
test('a span crossing unselected blocks is not assigned to a nearby chapter', () => {
  const index = review.blockIndex('## 一\n\n原句\n\n后半句');
  assert.equal(review.locations(index,'原句\n\n后半句',['B0002']).length,0);
});
test('exact correct counts and unchecked work are not content issues', () => {
  for (const count of [{id:'T001',reviewed:true,issues:[],review_status:'reviewed'},
    {id:'T001',reviewed:false,issues:['incomplete'],complete:false}]) {
    assert.equal(review.build(fixture(null,count)).issues.length,0);
  }
});
test('count inflation links to its report sentence and is merged with a meaning issue', () => {
  const ctx = fixture(check('uncertain'),{id:'T001',reviewed:true,issues:['reported_count:报告为20，Python核算为2'],members:[]});
  const model = review.build(ctx);
  assert.equal(model.issues.length,1);
  assert.equal(model.issues[0].risk,'high');
  assert.equal(model.issues[0].path,'第四章 玩法体验 › 4.1 上手过程');
  assert.deepEqual(model.issues[0].kinds,['原意或引用','人数范围']);
});
test('reviewed count ambiguity remains a visible range and is not mistaken for unfinished work', () => {
  const model = review.build(fixture(null,{id:'T001',reviewed:true,complete:false,
    review_status:'ambiguous',count_min:2,count_max:3,denominator:24,issues:[],members:[]}));
  assert.equal(model.issues[0].risk,'uncertain');
  assert.match(model.issues[0].reasons[0], /2—3\/24/);
});

function ambiguousCount(min, max, denominator, task, extra = {}) {
  const direct = original => [{relation: 'direct', source: {original}}];
  return {id: 'T001', reviewed: true, exact: false, complete: false, review_status: 'ambiguous',
    count_min: min, count_max: max, denominator, task, issues: [], members: [
      {player: 'R2', count: true, sources: direct('明确提及的原文')},
      {player: 'R3', count: null, sources: direct('表述较模糊的原文')},
      {player: 'R4', count: false, sources: direct('未计入的原文')},
    ], ...extra};
}

test('supported ranges in new and old snapshots move to passed with only definite count evidence', () => {
  const cases = [
    ['不少玩家', 38, 43, 110], ['不是个别玩家', 31, 37, 110], ['有玩家', 1, 3, 110],
    ['「**不少的受访玩家**」', 1, 2, 5], ['相当一部分的调研玩家', 1, 2, 5], ['相当部分有效样本', 2, 3, 10],
    ['许多玩家', 3, 4, 10], ['_很多受访者_', 2, 3, 6],
  ];
  for (const [scope, lower, upper, den] of cases) {
    for (const saved of [false, true]) {
      const ctx = fixture(check('supported', {sources: []}), ambiguousCount(lower, upper, den, {scope_text: scope},
        saved ? {range_disposition: 'range_supported', scope_supported: true} : {}));
      const before = JSON.stringify(ctx);
      const model = review.build(ctx);
      assert.equal(model.issues.length, 0, scope);
      assert.equal(model.passed.length, 1, scope);
      assert.ok(model.passed[0].countNotes[0].includes('核对 ' + den + ' 份原始回答：明确提及的有 ' + lower + ' 人'));
      assert.ok(model.passed[0].countNotes[0].includes('另有 ' + (upper - lower) + ' 人表述较模糊'));
      assert.match(model.passed[0].countNotes[0], /整个区间均支撑.*无需修改/);
      assert.deepEqual(model.passed[0].sources.map(source => source.original), ['明确提及的原文']);
      assert.equal(JSON.stringify(ctx), before);
    }
  }
});

test('ranges that require attention show specific titles, evidence, and requested action', () => {
  const cases = [
    [ambiguousCount(1, 2, 3, {scope_text: '多数', reported_count: 2}),
      'number_boundary', '报告具体数字处在模糊回答边界，需确认是否计入', /报告写了具体数值（2 人）.*请结合下方原文确认/],
    [ambiguousCount(3, 4, 10, {scope_text: '很多', reported_percent: 35}),
      'number_boundary', '报告具体数字处在模糊回答边界，需确认是否计入', /报告写了具体数值（35%）/],
    [ambiguousCount(52, 58, 110, {scope_text: '过半玩家'}),
      'scope_boundary', '人数处于“过半玩家”临界边界（实测 52—58/110 人），建议确认措辞', /请确认是否调整措辞/],
    [ambiguousCount(0, 2, 110, {scope_text: '有玩家'}),
      'scope_boundary', '人数处于“有玩家”临界边界（实测 0—2/110 人），建议确认措辞', /请确认是否调整措辞/],
    [ambiguousCount(8, 10, 110, {scope_text: '不少玩家'}),
      'qualitative_confirm', '原句未写具体人数（实测 8—10/110 人），确认符合“不少玩家”即可忽略', /若认为该占比符合原句表述，无需修改/],
    [ambiguousCount(15, 20, 110, {scope_text: '部分玩家'}),
      'qualitative_confirm', '原句未写具体人数（实测 15—20/110 人），确认符合“部分玩家”即可忽略', /若认为该占比符合原句表述，无需修改/],
    [ambiguousCount(1, 2, 6, {scope_text: '不少玩家'}),
      'qualitative_confirm', '原句未写具体人数（实测 1—2/6 人），确认符合“不少玩家”即可忽略', /16.7%—33.3%/],
    [ambiguousCount(2, 3, 10, {scope_text: '许多玩家'}),
      'qualitative_confirm', '原句未写具体人数（实测 2—3/10 人），确认符合“许多玩家”即可忽略', /20%—30%/],
    [ambiguousCount(3, 4, 10, {scope_text: '很多玩家', reported_percent: 35, scope_unresolved: true}),
      'qualitative_confirm', '统计范围尚未明确（实测 3—4/10 人），建议确认口径', /请先确认统计口径/],
    [ambiguousCount(2, 3, 24),
      'legacy_ambiguous', '部分边缘回答计入存在歧义（实测 2—3/24 人），可按需复核', /另有 1 人表述较模糊/],
    [ambiguousCount(2, 3, 24, {reported_count: 12}, {issues: ['reported_count:报告为12，不在已核验人数范围2—3内']}),
      'issue', '人数或比例与原始数据不符，建议修改', /报告人数：报告为12/],
  ];
  for (const [count, mode, title, reason] of cases) {
    for (const saved of [false, true]) {
      const ctx = fixture(check('supported'), {...count, ...(saved ? {range_disposition: mode} : {})});
      const before = JSON.stringify(ctx);
      const model = review.build(ctx);
      assert.equal(model.passed.length, 0);
      assert.equal(model.issues.length, 1);
      const [issue] = model.issues;
      assert.equal(issue.title, title);
      assert.equal(issue.risk, mode === 'issue' ? 'high' : 'uncertain');
      assert.match(issue.reasons[0], /已核验但部分回答是否计入存在歧义/);
      assert.ok(issue.reasons[0].includes('原始回答中明确提及的有 ' + count.count_min + ' 人'));
      assert.ok(issue.reasons[0].includes(count.count_min + '—' + count.count_max + '/' + count.denominator));
      assert.match(issue.reasons[0], reason);
      assert.equal(JSON.stringify(ctx), before);
    }
  }
});

test('range support preserves independent evidence issues, hard count issues, and unfinished work', () => {
  const count = ambiguousCount(1, 2, 5, {scope_text: '不少玩家'}, {range_disposition: 'range_supported'});
  const badCitation = check('supported', {citation_issues: [{reason: '原资料无法支持这处引用'}]});
  const withCitation = review.build(fixture(badCitation, count));
  assert.equal(withCitation.passed.length, 0);
  assert.equal(withCitation.issues.length, 1);
  assert.deepEqual(withCitation.issues[0].kinds, ['原意或引用']);

  const hardConflict = {...count, issues: ['报告人数超出核验范围']};
  const combined = review.build(fixture(badCitation, hardConflict));
  assert.equal(combined.issues[0].title, '原意或人数统计与原始数据不符，建议修改');

  const unchecked = review.build(fixture(check('supported'), {...count, reviewed: false}));
  assert.equal(unchecked.passed.length, 0);
  assert.equal(unchecked.issues.length, 0);
  const unlinked = review.build(fixture(null, {...count, id: 'T999'}));
  assert.equal(unlinked.issues.length, 1);
  assert.equal(unlinked.issues[0].canLocate, false);
});

test('an unlinked count issue is retained without fabricating an original sentence', () => {
  const ctx = fixture(null,{id:'T999',reviewed:true,issues:['分母不同'],members:[]});
  assert.equal(review.build(ctx).issues[0].original,'');
  assert.equal(review.build(ctx).issues[0].canLocate,false);
});
test('internal codes in explanations become plain labels, with source text preserved exactly', () => {
  const ctx = fixture(check('issue',{reason:'C001引用B0004，T001 scope_unresolved，见q1/r2和source_index'}));
  const issue = review.build(ctx).issues[0];
  assert.doesNotMatch(issue.reasons[0],/C001|B0004|T001|scope_unresolved|q1\/r2|source_index/);
  assert.equal(issue.sources[0].player,'原始数据第 2 行玩家');
  assert.equal(issue.sources[0].original,'需要一点时间。');
});
test('registration notes do not become content issues or disappear from the original record', () => {
  const ctx = fixture(check('inference'));
  ctx.reportAudit.verification_notes=['C001登记后待检查'];
  ctx.reportAudit.registration_notes=['标题无需登记'];
  const original = JSON.stringify(ctx);
  assert.equal(review.build(ctx).issues.length,0);
  assert.equal(JSON.stringify(ctx),original);
});
test('old results with no registry still locate a unique actual original', () => {
  const ctx = {reportMd:'# 报告\n\n## 真实章节\n\n唯一原句',
    reportAudit:{status:'complete',checks:[{id:'old',original:'唯一原句',verdict:'issue',reason:'待确认'}]}};
  assert.equal(review.build(ctx).issues[0].path,'真实章节');
  assert.equal(review.build(ctx).issues[0].canLocate,true);
});
test('presentation code cannot call models or network services and cannot rewrite a verdict', () => {
  const text = fs.readFileSync(path.join(__dirname,'../static/js/features/report-postwrite-review.js'),'utf8');
  assert.doesNotMatch(text, /\b(?:fetch|XMLHttpRequest|WebSocket)\s*\(/);
  assert.doesNotMatch(text, /\.verdict\s*=(?!=)/);
});


test('the audit footer excludes the writer ledger and uses the recorded audit model names', () => {
  const writer = {stage:'writer', actual_model:'writer-only', usage_complete:true, usage:{total_tokens:100}};
  const ctx = {reportMode:'quick', reportAudit:{audit_state:'not_started', usage:{requests:1, tokens:100},
    checkpoint:{calls:[writer]}}, reportLlmUsage:{phases:{writing:{models_used:['writer-only']}}}};
  assert.equal(review.build(ctx).usage, null);
  ctx.reportAudit.audit_state = 'scoped_partial';
  ctx.reportAudit.checkpoint.calls.push(
    {stage:'registry', actual_model:'ledger-registry', usage_complete:true, usage:{total_tokens:16}},
    {stage:'meaning:1', actual_model:'ledger-audit', usage_complete:true, usage:{input_tokens:5, output_tokens:2}},
    {stage:'quantity:1', usage_complete:false},
  );
  ctx.reportLlmUsage.phases.audit = {models_used:['audit-real'], fallback_models_used:['audit-real','audit-fallback']};
  assert.deepEqual(review.build(ctx).usage, {
    models:['audit-real','audit-fallback'], requests:3, logical:true, tokens:23, incomplete:true,
  });
  delete ctx.reportLlmUsage.phases.audit;
  assert.deepEqual(review.build(ctx).usage.models, ['ledger-registry','ledger-audit']);
});

test('historical usage does not invent model names, audit totals or logical request counts', () => {
  const ctx = {reportAudit:{status:'partial', usage:{requests:3, tokens:2000}}};
  assert.equal(review.build(ctx).usage, null);
  ctx.reportLlmUsage = {phases:{audit:{call_count:2, total_tokens:33, usage_reported_call_count:1}}};
  assert.deepEqual(review.build(ctx).usage, {models:[], requests:2, logical:false, tokens:33, incomplete:true});
  delete ctx.reportLlmUsage;
  ctx.reportAudit.checkpoint = {calls:[{stage:'registry', usage_complete:true, usage:{total_tokens:4}}]};
  assert.deepEqual(review.build(ctx).usage, {models:[], requests:1, logical:true, tokens:4, incomplete:false});
});

test('scope contains ordered candidate IDs, block bindings and exact sentence originals', () => {
  assert.deepEqual(review.scopeFor([
    {id:'B0003-S001', blockId:'B0003', original:'结论一。'},
    {id:'B0003-S002', blockId:'B0003', original:'结论二。'},
    {id:'B0005-S001', blockId:'B0005', original:'统计一。'},
  ]), {mode:'selection', block_ids:['B0003','B0005'],
    candidate_ids:['B0003-S001','B0003-S002','B0005-S001'], selected_text:'结论一。\n\n结论二。\n\n统计一。'});
});

function renderQuickReviewText(audit, actions, markdown = report) {
  const createElement = () => ({
    children: [], dataset: {},
    appendChild(child) { this.children.push(child); },
    replaceChildren() { this.children = []; },
    setAttribute() {},
  });
  const panel = {...createElement(), ownerDocument: {createElement}};
  const model = review.build({reportMd: markdown, reportMode: 'quick', reportAudit: {
    status: 'partial', audit_state: 'partial', registration_status: 'complete',
    counts: [{id: 'T001', reviewed: false}, {id: 'T002', reviewed: false}],
    counts_reviewed: 0, ...audit,
  }});
  review.render(panel, {...model, groups: []}, actions);
  function read(item) {
    return [item.textContent, ...item.children.flatMap(read)].filter(Boolean);
  }
  return read(panel).join('\n');
}

test('paused clean results show the seven completed claims and require a manual restart', () => {
  const sentences = Array.from({length: 107}, (_, i) => ({
    id: 'B0002-S' + String(i + 1).padStart(3, '0'), original: '合成结论 ' + (i + 1) + '。',
  }));
  const completed = sentences.slice(0, 7);
  const audit = {
    audit_state: 'scoped_partial',
    selection_blocks: [{id: 'B0002', sentences}],
    completed_claim_ids: completed.map(item => item.id),
    checks: completed.map(item => ({...item, verdict: 'supported'})),
    counts: [],
  };
  const text = renderQuickReviewText(audit, {running: false}, '# 报告\n\n' + sentences.map(item => item.original).join(' '));
  assert.match(text, /核验进度 · 7 \/ 107 条/);
  assert.match(text, /未在运行 · 不消耗 Token/);
  assert.match(text, /已核验的 7 条结论均未发现需关注的问题/);
  assert.match(text, /当前没有正在运行的核验任务.*仅在你手动点击核验后才会检查/);
  assert.match(text, /已通过核验（7 条）/);
  assert.doesNotMatch(text, /处理完成后显示|实时更新/);
});

test('complete clean results show evidence guidance only when passed cards are available', () => {
  const audit = {status: 'complete', audit_state: 'complete', counts: []};
  for (const checks of [[check('supported')], []]) {
    const text = renderQuickReviewText({...audit, checks}, {running: false});
    assert.match(text, /已全部完成/);
    assert.match(text, /本版可核验结论已全部检查，未发现需人工关注的问题/);
    assert.ok(text.includes(checks.length ? '下方可展开查看已通过核验的结论与支撑依据。'
      : '已完成本版可核验结论与统计的检查。'));
    assert.doesNotMatch(text, /处理完成后显示|实时更新/);
  }
});

test('idle results distinguish an interruption with zero completed items from an untouched report', () => {
  const interrupted = renderQuickReviewText({}, {running: false});
  assert.match(interrupted, /未在运行 · 不消耗 Token/);
  assert.match(interrupted, /当前没有正在运行的核验任务，暂无已完成的单句结果/);
  assert.match(interrupted, /请点击上方核验按钮或回正文按需选择/);
  const untouched = renderQuickReviewText({audit_state: 'not_started'}, {running: false});
  assert.match(untouched, /本版暂无已保存的核验结果/);
  assert.doesNotMatch(untouched, /未在运行 · 不消耗 Token/);
  assert.doesNotMatch(interrupted + untouched, /处理完成后显示|实时更新/);
});

test('running clean results advertise live updates even before the first saved result', () => {
  for (const audit_state of ['partial', 'not_started']) {
    const text = renderQuickReviewText({audit_state}, {running: true});
    assert.match(text, /核验运行中/);
    assert.match(text, /正在核验中，已完成条目暂未发现需关注的问题/);
    assert.match(text, /新完成的核验结果会实时更新在此处/);
    assert.doesNotMatch(text, /未在运行 · 不消耗 Token|本版暂无已保存的核验结果/);
  }
});

test('a paused audit shows saved player-batch progress and the safe failure reason', () => {
  const audit = {stop_reason: '人数批次返回不完整', quantity_progress: {
    reviewed_step_units: 8, reviewed_member_slots: 160, completed_batches: 4, total_batches: 6,
    total_member_slots: 240, failed_reasons: ['明确提及缺少直接来源'],
  }};
  const idle = renderQuickReviewText(audit, {running: false});
  assert.match(idle, /本次核验已停止，后台未在继续消耗 Token/);
  assert.match(idle, /人数已检查 0\/2 项（分批已保存 4\/6 批 · 已核实 160\/240 人次）/);
  assert.match(idle, /卡点原因：明确提及缺少直接来源.*继续核验只处理未完成部分/);
  const running = renderQuickReviewText(audit, {running: true});
  assert.match(running, /核验进行中/);
  assert.doesNotMatch(running, /未在继续消耗 Token|上次核验中断|卡点原因/);
  const scoped = renderQuickReviewText({quantity_progress: {...audit.quantity_progress, completed_batches: 1,
    total_batches: 2, total_member_slots: 80, planned_reviewed_member_slots: 40}}, {running: false});
  assert.match(scoped, /本轮范围内，分批已保存 1\/2 批 · 已核实 40\/80 人次/);
});

test('old saved quantity steps are counted without guessing a denominator', () => {
  const old = renderQuickReviewText({checkpoint: {steps: {
    'members:T001:saved': {reviewed: true, members: [{}, {}]},
    'members:T002:old': {complete: true, members: [{}]},
    'members:T002:failed': {reviewed: false, members: [{}, {}]},
    'members:obsolete:old': {reviewed: true, members: [{}, {}, {}]},
  }}}, {running: false});
  assert.match(old, /人数已检查 0\/2 项（已保存 2 个完成分批 · 已核实 3 人次）/);
  const absent = renderQuickReviewText({}, {running: false});
  assert.match(absent, /人数已检查 0\/2 项/);
  assert.doesNotMatch(absent, /人次|undefined/);
});

test('a quantity repair is included in the saved audit request count and tokens', () => {
  const ctx = fixture();
  ctx.reportAudit.checkpoint.calls = [
    {stage: 'writer', usage_complete: true, usage: {total_tokens: 40}},
    {stage: 'quantity:original', usage_complete: true, usage: {total_tokens: 12}},
    {stage: 'quantity:repair:targeted', usage_complete: true, usage: {total_tokens: 7}},
  ];
  assert.deepEqual(review.build(ctx).usage, {models: [], requests: 2, logical: true, tokens: 19, incomplete: false});
});

function selectionFixture(paragraphs, completed = []) {
  const requests = [];
  let currentRange, offset = 0;
  const makeRange = (start, end) => ({
    start, end,
    cloneRange() { return makeRange(this.start, this.end); },
    collapse(toStart) {
      if (toStart) this.end = this.start;
      else this.start = this.end;
    },
    compareBoundaryPoints(how, other) {
      if (how === 0) return this.start - other.start;
      assert.equal(how, 2);
      return this.end - other.end;
    },
    setStart(node, i) { this.start = node.offset + i; },
    setEnd(node, i) { this.end = node.offset + i; },
    getBoundingClientRect() { return {left:0, bottom:0}; },
  });
  const elements = paragraphs.map(() => {
    const element = {tagName:'P', closest:selector => selector === 'p,li' ? element : null};
    return element;
  });
  const nodes = paragraphs.map(({text}, i) => {
    const node = {data:text, length:text.length, offset, parentElement:elements[i]};
    offset += text.length + 1;
    return node;
  });
  const prompt = {
    children: [], style:{}, classList:{toggle() {}},
    replaceChildren(...children) { this.children = children; },
    append(child) { this.children.push(child); },
  };
  const doc = {
    createRange:() => makeRange(0, 0),
    createElement:tag => ({tag, dataset:{}}),
    createTreeWalker() {
      const walk = nodes.values();
      return {nextNode:() => walk.next().value};
    },
    getElementById:() => prompt,
    getSelection:() => ({
      rangeCount:1, isCollapsed:false, anchorNode:nodes[0], focusNode:nodes.at(-1),
      getRangeAt:() => currentRange, toString:() => '', removeAllRanges() {},
    }),
  };
  const content = {
    ownerDocument:doc, contains:node => nodes.includes(node),
    querySelectorAll:selector => selector === '[data-review-only]' ? [] : elements,
  };
  const blocks = paragraphs.map(({originals}, i) => {
    const id = 'B' + String(i + 1).padStart(4, '0');
    return {id, sentences:originals.map((original, n) => ({
      id: id + '-S' + String(n + 1).padStart(3, '0'), original,
    }))};
  });
  const report = paragraphs.map(p => p.originals.join(' ')).join('\n\n');
  const candidates = blocks.flatMap(block => block.sentences.map(item => ({...item, blockId:block.id})));
  review.decorate(content, {
    quick:true, index:review.blockIndex(report), candidates, issues:[],
    audit:{selection_blocks:blocks, completed_claim_ids:completed},
  }, {canEdit:true, onResume:scope => requests.push(scope)});
  return {
    requests,
    select(start = 0, end = offset - 1) {
      currentRange = makeRange(start, end);
      review.updateSelection(content);
      return {label:prompt.children[0].textContent, button:prompt.children.find(item => item.tag === 'button')};
    },
  };
}

test('only complete sentences can be submitted or opened in detail from a text selection', () => {
  const first = '第一条结论。', second = '第二条结论。';
  const paragraph = {text:first + ' ' + second, originals:[first, second]};
  const fixture = selectionFixture([paragraph]);
  for (const end of [2, first.length - 1, first.length + 2]) {
    const selected = fixture.select(0, end);
    assert.match(selected.label, /请完整选中句子/);
    assert.equal(selected.button, undefined);
  }
  assert.deepEqual(fixture.requests, []);
  const valid = fixture.select(0, first.length);
  assert.equal(valid.button.textContent, '核验所选');
  valid.button.onclick();
  assert.deepEqual(fixture.requests, [{
    mode:'selection', block_ids:['B0001'], candidate_ids:['B0001-S001'], selected_text:first,
  }]);
  const completed = selectionFixture([paragraph], ['B0001-S001']);
  assert.equal(completed.select(0, first.length).button.textContent, '查看详情');
  assert.equal(completed.select(0, first.length - 1).button, undefined);
});

test('selections beyond the paragraph, text or candidate limit have no audit action', () => {
  const sentence = '结论。';
  const many = Array(1001).fill(sentence);
  const long = '长'.repeat(30000) + '。';
  for (const paragraphs of [
    Array.from({length:301}, () => ({text:sentence, originals:[sentence]})),
    [{text:long, originals:[long]}],
    [{text:many.join(' '), originals:many}],
  ]) {
    const fixture = selectionFixture(paragraphs);
    const selected = fixture.select();
    assert.match(selected.label, /所选范围较大/);
    assert.equal(selected.button, undefined);
    assert.deepEqual(fixture.requests, []);
  }
});

test('inline HTML, common entities and Markdown escapes bind to the untouched original', () => {
  const original = '玩家提到 <em>不同名称</em>，同时写下 1\\. 与 \\(2\\)、A &amp; B 及 3 &lt; 5。';
  const fixture = selectionFixture([{
    text:'玩家提到 不同名称，同时写下 1. 与 (2)、A & B 及 3 < 5。', originals:[original],
  }]);
  const selected = fixture.select();
  assert.equal(selected.button.textContent, '核验所选');
  selected.button.onclick();
  assert.deepEqual(fixture.requests, [{
    mode:'selection', block_ids:['B0001'], candidate_ids:['B0001-S001'], selected_text:original,
  }]);
});
