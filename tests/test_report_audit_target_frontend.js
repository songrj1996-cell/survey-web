const test = require('node:test');
const assert = require('node:assert/strict');
const review = require('../static/js/features/report-postwrite-review.js');
const fs = require('node:fs');
const vm = require('node:vm');
const nodeCrypto = require('node:crypto');

// Invoked by the retained browser harness with the actual workspace renderer,
// real Document/Range and marked. No DOM emulator or extra dependency required.
async function verifyF4TargetDom({container, load, currentModel, currentBody, expectedBody}) {
  const check = (ok, message) => { if (!ok) throw new Error(message); };
  await load();
  const before = container.textContent;
  for (const id of ['core-cropped', 'core-plain', 'sample', 'player', 'bold-player', 'divider', 'table-number']) {
    const issue = currentModel().issues.find(row => row.itemIds.includes(id));
    check(issue?.canLocate, 'F4 missing mark: ' + id);
    check([...container.querySelectorAll('mark.postwrite-target-mark')].some(mark =>
      JSON.parse(mark.dataset.issueKeys).includes(issue.key)), 'F4 missing DOM mark: ' + id);
  }
  check(currentBody() === expectedBody, 'F4 changed frozen/export body');
  await load();
  check(container.textContent === before, 'F4 repeat render changed copy text');
  return true;
}
module.exports.verifyF4TargetDom = verifyF4TargetDom;

test('F4 formatting helpers leave an unregistered DOM unchanged and never guess offsets', () => {
  const element = {parentNode: null, textContent: '原文'};
  assert.equal(review.sliceTargetText(element, 0, 1), false);
  assert.equal(review.targetTextRange(element, 0, 1), null);
  assert.equal(element.textContent, '原文');
});

test('F4 browser acceptance fails when an actual required mark is missing', async () => {
  await assert.rejects(verifyF4TargetDom({container: {textContent: '原文'}, load: async () => {},
    currentModel: () => ({issues: []}), currentBody: () => '原文', expectedBody: '原文'}), /missing mark: core-cropped/);
});

function reportFunction(name) {
  const source = fs.readFileSync(require.resolve('../static/js/features/report.js'), 'utf8');
  const match = new RegExp('^(?:async )?function ' + name + '\\(', 'm').exec(source);
  assert.ok(match, name + ' is defined');
  const end = /^}/m.exec(source.slice(match.index));
  assert.ok(end, name + ' has a top-level closing brace');
  return source.slice(match.index, match.index + end.index + 1);
}

test('B12 pure JavaScript SHA-256 matches independent UTF-8 and block-boundary vectors', () => {
  assert.equal(typeof review.sha256, 'function');
  const values = ['', 'abc', '中文 🎮 引号"与\\换行\n', '\u2028\u2029', ...[55, 56, 63, 64, 65, 128, 100000].map(n => 'a'.repeat(n))];
  for (const value of values) {
    assert.equal(review.sha256(value), nodeCrypto.createHash('sha256').update(value, 'utf8').digest('hex'));
  }
  const body = '# 🎮报告\n\n玩家认可玩法，但不愿继续。';
  assert.equal(review.sha256(JSON.stringify(body)), nodeCrypto.createHash('sha256').update(JSON.stringify(body), 'utf8').digest('hex'));
});

test('B12 continue and stop send unique operation keys when crypto is unavailable', async () => {
  const requests = [], errors = [], ctx = {reportAudit: {job_id: 'synthetic-job', revision: 3}, selectedVersion: 1};
  let sequence = 0;
  const sandbox = vm.createContext({state: {viewMode: 'session'}, crypto: undefined,
    Math: {random: () => (++sequence) / 10}, Date: {now: () => 123456},
    activeReportCtx: () => ctx, activeVersionNumber: () => 1,
    targetAuditObservation: {key: 'synthetic'}, renderPostwriteAudit() {}, showToast: message => errors.push(message),
    fetch: async (url, options) => {
      requests.push({url, body: JSON.parse(options.body)});
      return {ok: true, json: async () => ({...ctx.reportAudit, revision: ctx.reportAudit.revision + 1})};
    }});
  vm.runInContext(reportFunction('targetAuditAction'), sandbox);
  await sandbox.targetAuditAction(ctx, 'continue');
  await sandbox.targetAuditAction(ctx, 'stop');
  assert.deepEqual(errors, []);
  assert.equal(requests.length, 2);
  assert.notEqual(requests[0].body.idempotency_key, requests[1].body.idempotency_key);
  assert.ok(requests.every(row => typeof row.body.idempotency_key === 'string' && row.body.idempotency_key.length > 0));
  assert.match(requests[0].url, /\/continue$/);
  assert.match(requests[1].url, /\/stop$/);
  assert.equal(requests[0].body.expected_revision, 3);
  assert.equal(requests[1].body.expected_revision, 4);
});

test('B12 native randomUUID remains usable for audit actions', async () => {
  const requests = [], ctx = {reportAudit: {job_id: 'synthetic', revision: 1}};
  const sandbox = vm.createContext({state: {viewMode: 'session'}, crypto: {randomUUID: () => 'native-synthetic-id'},
    activeReportCtx: () => ctx, activeVersionNumber: () => 1, targetAuditObservation: {}, renderPostwriteAudit() {},
    showToast: message => assert.fail(message), fetch: async (url, options) => {
      requests.push(JSON.parse(options.body)); return {ok: true, json: async () => ctx.reportAudit};
    }});
  vm.runInContext(reportFunction('targetAuditAction'), sandbox);
  await sandbox.targetAuditAction(ctx, 'continue');
  assert.equal(requests[0].idempotency_key, 'native-synthetic-id');
});

test('catalog-backed audit attachment and continue keep the readable report on step five', async () => {
  const body = '# 已保存的合成报告', navigation = [], requests = [];
  const ctx = {selectedVersion: 1, reportMd: body, qaMessages: [{content: '保留追问'}], running: true,
    reportAudit: {protocol: 'postwrite-target-v1.3', body_hash: 'synthetic-body', status: 'registration_pending'}};
  const sandbox = vm.createContext({state: {viewMode: 'session'}, crypto: {randomUUID: () => 'catalog-action'},
    activeReportCtx: () => ctx, activeVersionNumber: () => 1, targetAuditObservation: {},
    goStep: step => navigation.push(step), runStats: () => assert.fail('继续后台核验不能重新进入生成'),
    showReport: () => assert.fail('附着不能重画正文'), renderPostwriteAudit() {}, renderComparisonValidation() {},
    updateReportActionAvailability() {}, applyQAAvailability() {}, showToast: message => assert.fail(message),
    fetch: async (url, options) => { requests.push({url, body: JSON.parse(options.body)});
      return {ok: true, json: async () => ({...ctx.reportAudit, status: 'queued', revision: 2})}; }});
  vm.runInContext(reportFunction('applyTargetAuditAttachment'), sandbox);
  vm.runInContext(reportFunction('targetAuditAction'), sandbox);
  const audit = {...ctx.reportAudit, job_id: 'catalog-job', version: 1, revision: 1, status: 'queued'};
  assert.equal(sandbox.applyTargetAuditAttachment(ctx, {type: 'report_audit_attached', body_hash: 'synthetic-body',
    version: 1, report_audit: audit}), true);
  await sandbox.targetAuditAction(ctx, 'continue');
  assert.deepEqual(navigation, []);
  assert.equal(ctx.reportMd, body);
  assert.equal(ctx.qaMessages[0].content, '保留追问');
  assert.equal(ctx.running, false);
  assert.match(requests[0].url, /\/api\/report-audit\/catalog-job\/continue$/);
  assert.equal(requests[0].body.version, 1);
});

test('B13 raw source offsets are pending until current DOM mapping succeeds', async () => {
  const model = review.build(fixture());
  assert.equal(model.issues[0].canLocate, false);
  assert.equal(model.issues[0].locationState, 'pending');
  const container = {querySelectorAll: () => []};
  assert.equal(await review.decorateTarget(container, model, () => {}), false);
  assert.equal(model.issues[0].canLocate, false);
  assert.equal(model.issues[0].locationState, 'unlocated');
  const node = tag => ({tag, children: [], dataset: {}, textContent: '', appendChild(n) {this.children.push(n);},
    replaceChildren() {this.children = [];}, setAttribute() {}});
  const panel = node('section'); panel.ownerDocument = {createElement: node};
  review.render(panel, model);
  const flatten = element => [element.textContent, ...element.children.map(flatten)].join('\n');
  assert.match(flatten(panel), /正文位置未能标出/);
  assert.doesNotMatch(flatten(panel), /定位到报告原句/);
});

test('B14 opening a sentence includes all overlapping risks and excludes adjacent locations', () => {
  assert.equal(typeof review.overlappingIssueKeys, 'function');
  const issues = [{key: 'high', risk: 'high', locations: [{start: 4, end: 24}]},
    {key: 'low-clause', risk: 'low', locations: [{start: 10, end: 15}]},
    {key: 'uncertain-clause', risk: 'uncertain', locations: [{start: 18, end: 24}]},
    {key: 'adjacent', risk: 'high', locations: [{start: 24, end: 30}]},
    {key: 'unlocated', risk: 'low', locations: []}];
  assert.deepEqual(review.overlappingIssueKeys(issues, issues[0].locations), ['high', 'low-clause', 'uncertain-clause']);
  assert.deepEqual(review.overlappingIssueKeys(issues, []), []);
});

test('B13 decoration errors become explicit unlocated state and refresh the panel', async () => {
  const audit = {revision: 1}, ctx = {reportAudit: audit};
  const model = {target: true, audit, issues: [{risk: 'high', canLocate: true}]};
  let cleared = 0, rendered = 0;
  const sandbox = vm.createContext({activeReportCtx: () => ctx, $: () => ({}),
    window: {PostwriteReview: {decorateTarget: async () => {throw new Error('synthetic DOM failure');},
      clearTargetMarks: () => {cleared++;}}},
    setPostwriteReviewOpen() {assert.fail('must not open review on failed marking');}});
  vm.runInContext(reportFunction('decorateTargetAudit'), sandbox);
  await sandbox.decorateTargetAudit(ctx, model, () => {rendered++;});
  assert.equal(cleared, 1);
  assert.equal(rendered, 1);
  assert.equal(model.issues[0].canLocate, false);
  assert.equal(model.issues[0].locationState, 'unlocated');
});

test('B13 workspace renders audit controls after all report DOM postprocessing', () => {
  const order = [], content = {textContent: '', innerHTML: ''};
  const ctx = {reportAudit: {protocol: 'postwrite-target-v1.2'}, reportMode: 'insight'};
  const generic = {textContent: '', dataset: {}, style: {}, querySelector: () => null};
  const sandbox = vm.createContext({state: {viewMode: 'session', sessionReport: {}},
    activeReportCtx: () => ctx, activeReportId: () => '', reportTitleFromMarkdown: () => '合成标题',
    $: id => id === 'report-content' ? content : ['feishu-link-box', 'feishu-link-inline'].includes(id) ? null : generic,
    goStep() {}, renderComparisonValidation() {}, normalizeQAMessages: () => [], applyQAAvailability() {},
    updateReportContextSwitch() {}, updateReportVersionUi() {}, renderReportLlmUsage() {},
    applyCoreHighlight: () => order.push('core'), applyPostwritePlayerCases: () => order.push('cases'),
    removeLegacyStatsChartPayloads() {}, enhanceReportTables: () => order.push('tables'),
    renderQuickReportNavigation: () => order.push('navigation'), buildTOC: () => order.push('toc'),
    switchReportTab() {}, renderReportBreadcrumb() {}, updateQaBadge() {},
    renderPostwriteAudit: () => order.push('audit'), decorateTargetAudit: () => order.push('early-decoration'),
    prepareReportMarkdownForPreview: x => x, renderMarkdown: x => x,
    window: {PostwriteReview: {renderTargetMarkdown: () => order.push('markdown'), build: () => ({})}}, console});
  vm.runInContext(reportFunction('renderReportWorkspace'), sandbox);
  sandbox.renderReportWorkspace('# 合成报告');
  assert.equal(order.filter(step => step === 'audit').length, 1);
  assert.ok(order.indexOf('audit') > order.indexOf('tables'));
  assert.ok(order.indexOf('audit') > order.indexOf('toc'));
  assert.equal(order.includes('early-decoration'), false);
});

function fixture() {
  const sentence = '玩家认可玩法，但不愿继续。';
  const report = '# 报告\n\n' + sentence + '\n\n' + sentence;
  const first = report.indexOf(sentence), second = report.lastIndexOf(sentence);
  const item = (id, start, risk = 'high') => ({id, original: sentence, importance: 'core', state: 'completed',
    locations: [{start, end: start + sentence.length}], source_records: [{provenance: 'a_posthoc_supplement'}],
    results: [{execution_status: 'completed', verdict: 'issue', risk, reason: id + '的具体问题', source_refs: ['q1/r2']}], sources: []});
  return {reportMd: report, reportAudit: {protocol: 'postwrite-target-v1.2', status: 'ended', registration_complete: true,
    items: [item('cause', first), item('citation', first, 'low'), item('other-occurrence', second)]}};
}
test('same occurrence groups all issues while repeated sentence has its own exact location', () => {
  const ctx = fixture(), before = JSON.stringify(ctx), model = review.build(ctx);
  assert.equal(model.issues.length, 2);
  assert.deepEqual(model.issues[0].itemIds, ['cause', 'citation']);
  assert.notEqual(model.issues[0].locations[0].start, model.issues[1].locations[0].start);
  assert.equal(model.issues[0].risk, 'high');
  assert.equal(JSON.stringify(ctx), before);
});
test('missing materials are attention records, never a proven high-risk error', () => {
  const ctx = fixture();
  ctx.reportAudit.items = [{...ctx.reportAudit.items[0], state: 'unverifiable', results: [
    {execution_status: 'unverifiable', verdict: null, risk: null, reason: '缺跨题背景', missing_context: '缺意愿回答'}]}];
  const model = review.build(ctx);
  assert.equal(model.issues[0].risk, 'uncertain');
  assert.ok(model.issues[0].reasons.includes('缺意愿回答'));
});

test('supported rough scope retains the exact-count limitation outside the risk list and rendered pass state', () => {
  const ctx = fixture();
  const item = {...ctx.reportAudit.items[0], quantity: {reported_count: 23},
    results: [{execution_status: 'completed', verdict: 'supported', risk: 'none'}],
    scope_result: {complete: true, verdict: 'supported', precision: 'rough', reason: '提及范围大体相符；具体23人未作精确核验'}};
  ctx.reportAudit.items = [item];
  const before = JSON.stringify(ctx), model = review.build(ctx);
  assert.equal(model.issues.length, 0);
  assert.deepEqual(model.counts, {high: 0, medium: 0, low: 0, uncertain: 0});
  assert.equal(model.precisionNotices[0].text, '具体23人未作精确核验');
  function node(tag) {
    return {tag, children: [], dataset: {}, textContent: '', appendChild(n) {this.children.push(n);},
      replaceChildren() {this.children = [];}, setAttribute() {}};
  }
  const panel = node('section'); panel.ownerDocument = {createElement: node};
  review.render(panel, model, {canEdit: false});
  const flatten = n => [n.textContent, ...n.children.map(flatten)].join('\n');
  const text = flatten(panel);
  assert.match(text, /核验精度说明（1条）/);
  assert.match(text, /具体23人未作精确核验/);
  assert.match(text, /未发现需要人工关注的问题/);
  assert.doesNotMatch(text, /已完成既定三项核验/);
  assert.equal(JSON.stringify(ctx), before);
});

test('precision notice follows completed rough aggregation, not wording or an unfinished task', () => {
  const ctx = fixture();
  const base = {...ctx.reportAudit.items[0], quantity: {reported_count: 23}, results: []};
  for (const scope_result of [undefined, {complete: false, precision: 'rough'}, {complete: true, precision: 'exact'}]) {
    ctx.reportAudit.items = [{...base, scope_result}];
    assert.equal(review.build(ctx).precisionNotices.length, 0);
  }
  ctx.reportAudit.items = [{...base, quantity: {reported_count: null},
    scope_result: {complete: true, precision: 'rough', verdict: 'supported'}}];
  assert.equal(review.build(ctx).precisionNotices[0].text, '只核对大致范围，不代表精确人数已验证');
});

test('low-only target issues stay low without changing the original results', () => {
  const ctx = fixture();
  ctx.reportAudit.items = [ctx.reportAudit.items[1]];
  const before = JSON.stringify(ctx), model = review.build(ctx);
  assert.equal(model.issues[0].risk, 'low');
  assert.deepEqual(model.counts, {high: 0, medium: 0, low: 1, uncertain: 0});
  assert.equal(JSON.stringify(ctx), before);
});

test('low risk on a core item is a review hint without relabeling its importance as ordinary detail', () => {
  const ctx = fixture();
  ctx.reportAudit.items = [ctx.reportAudit.items[1]];
  const before = JSON.stringify(ctx), issue = review.build(ctx).issues[0];
  assert.equal(issue.risk, 'low');
  assert.deepEqual(issue.importances, ['core']);
  assert.equal(issue.title, '低风险提示，供复核参考');
  assert.doesNotMatch(issue.title, /普通细节|错误需要修正/);
  assert.equal(JSON.stringify(ctx), before);
});

test('incomplete registration does not claim active work when blocked and keeps completed registration distinct', () => {
  const node = tag => ({tag, children: [], dataset: {}, textContent: '', appendChild(n) {this.children.push(n);},
    replaceChildren() {this.children = [];}, setAttribute() {}});
  const flatten = n => [n.textContent, ...n.children.map(flatten)].join('\n');
  for (const status of ['blocked', 'interrupted', 'capacity_blocked', 'registration_pending', 'running']) {
    const ctx = fixture();
    Object.assign(ctx.reportAudit, {status, registration_complete: false});
    const before = JSON.stringify(ctx), panel = node('section');
    panel.ownerDocument = {createElement: node};
    review.render(panel, review.build(ctx), {canEdit: false});
    assert.match(flatten(panel), /登记尚未完成，已登记 3 条；正文可正常阅读/);
    assert.doesNotMatch(flatten(panel), /正在登记或补齐来源/);
    assert.equal(JSON.stringify(ctx), before);
  }
  const ctx = fixture(), panel = node('section');
  panel.ownerDocument = {createElement: node};
  review.render(panel, review.build(ctx), {canEdit: false});
  assert.match(flatten(panel), /登记范围已全部处置/);
  assert.doesNotMatch(flatten(panel), /登记尚未完成，已登记/);
});

test('ordinary explicit reversal keeps medium risk, readable reason and its own filter', () => {
  const ctx=fixture();
  ctx.reportAudit.items=[{...ctx.reportAudit.items[0],importance:'supplementary',results:[
    {execution_status:'completed',verdict:'issue',risk:'medium',reason:'原答翻页慢且不方便，正文反写为快且方便'}]}];
  const before=JSON.stringify(ctx),model=review.build(ctx);
  assert.equal(model.issues[0].risk,'medium');
  assert.equal(model.issues[0].title,'明确的原意错误需要修正');
  assert.deepEqual(model.counts,{high:0,medium:1,low:0,uncertain:0});
  function node(tag) {return {tag,children:[],dataset:{},textContent:'',appendChild(n){this.children.push(n);},
    replaceChildren(){this.children=[];},setAttribute(){}};}
  const panel=node('section');panel.ownerDocument={createElement:node};
  review.render(panel,model,{canEdit:false});
  const all=n=>[n,...n.children.flatMap(all)],nodes=all(panel);
  const medium=nodes.find(n=>n.dataset.riskFilter==='medium');
  assert.equal(medium.textContent,'中风险 1');
  medium.onclick();
  assert.ok(nodes.some(n=>n.textContent==='中风险'));
  assert.equal(JSON.stringify(ctx),before);
});

test('scope slice high never overrides an uncertain complete aggregate or exposes its precise repair', () => {
  const ctx=fixture();
  ctx.reportAudit.items=[{...ctx.reportAudit.items[0],quantity:{question_keys:[]},
    platform_bounded_scope_material:{original_count_questions_unconfirmed:true},
    gaps:[{detail:'必要背景尚未齐备'}],execution_details:[{task_id:'slice',stage:'scope',state:'completed'}],
    results:[{task_id:'slice',execution_status:'completed',verdict:'issue',risk:'high',reason:'模型原始过度确定',suggestion:'约三成明确，至多约半数'}],
    scope_result:{complete:true,verdict:'uncertain',precision:'rough',interval:[35,62],denominator:120,
      reason:'粗范围边界尚不能区分',scope_material_basis:{original_count_questions_unconfirmed:true}}}];
  const before=JSON.stringify(ctx),model=review.build(ctx);
  assert.deepEqual(model.counts,{high:0,medium:0,low:0,uncertain:1});
  assert.deepEqual(model.issues[0].repairs,[]);
  assert.ok(!model.issues[0].reasons.includes('模型原始过度确定'));
  assert.match(model.precisionNotices[0].text,/原计题未披露/);
  assert.equal(JSON.stringify(ctx),before);
});

test('scope aggregation still reports confirmed errors, missing slices and independent citation defects', () => {
  const ctx=fixture(),base={...ctx.reportAudit.items[0],
    execution_details:[{task_id:'slice',stage:'scope',state:'completed'}],
    results:[{task_id:'slice',execution_status:'completed',verdict:'issue',risk:'high',reason:'分片意见'}]};
  ctx.reportAudit.items=[{...base,scope_result:{complete:true,verdict:'issue',precision:'rough',reason:'完整范围明确不符'}}];
  assert.equal(review.build(ctx).issues[0].risk,'high');
  ctx.reportAudit.items=[{...base,scope_result:{complete:false,precision:'rough',reason:'必要分片尚未完成'}}];
  assert.equal(review.build(ctx).issues[0].risk,'uncertain');
  assert.match(review.build(ctx).issues[0].reasons.join('；'),/必要分片尚未完成/);
  ctx.reportAudit.items=[{...base,results:[{...base.results[0],citation_issues:[{source_refs:['q1/r2'],reason:'正文确实引错玩家'}]}],
    scope_result:{complete:true,verdict:'uncertain',precision:'rough',reason:'范围不确定'}}];
  assert.equal(review.build(ctx).issues[0].risk,'high');
  assert.match(review.build(ctx).issues[0].reasons.join('；'),/正文确实引错玩家/);
});

test('a supported bounded material result preserves unknown count origin without reopening C registration', () => {
  const ctx=fixture();
  ctx.reportAudit.items=[{...ctx.reportAudit.items[0],results:[],gaps:[{detail:'必要背景尚未齐备'}],
    platform_bounded_scope_material:{original_count_questions_unconfirmed:true},
    scope_result:{complete:true,verdict:'supported',precision:'rough',scope_material_basis:{original_count_questions_unconfirmed:true}}}];
  const model=review.build(ctx);
  assert.equal(model.issues.length,0);
  assert.match(model.precisionNotices[0].text,/原计题未披露/);
});

test('target risk grouping preserves high and uncertain precedence in either order', () => {
  for (const other of ['high', 'uncertain']) {
    for (const reverse of [false, true]) {
      const ctx = fixture(), low = ctx.reportAudit.items[1];
      const additional = {...ctx.reportAudit.items[0], results: [{execution_status: 'completed',
        verdict: other === 'high' ? 'issue' : 'uncertain', risk: other === 'high' ? 'high' : 'none', reason: '另一项'}]};
      ctx.reportAudit.items = reverse ? [additional, low] : [low, additional];
      const model = review.build(ctx);
      assert.equal(model.issues.length, 1);
      assert.equal(model.issues[0].risk, other);
      assert.equal(model.issues[0].reasons.length, 2);
    }
  }
});

test('unknown execution and null risk still display uncertainty rather than low', () => {
  const ctx = fixture();
  ctx.reportAudit.items = [{...ctx.reportAudit.items[0], results: [
    {execution_status: 'unverifiable', verdict: null, risk: null, reason: '无法核对'}]}, ctx.reportAudit.items[1]];
  assert.equal(review.build(ctx).issues[0].risk, 'uncertain');
});

test('version-loading locate buttons recover for read-only users without enabling editing actions', () => {
  const source = fs.readFileSync(require.resolve('../static/js/features/report.js'), 'utf8');
  const helper = source.slice(source.indexOf('function updateReportActionAvailability('), source.indexOf('function syncReportVersionMeta('));
  const locate = {disabled: true}, resume = {disabled: true}, exportButton = {disabled: true};
  const ctx = {canEdit: false};
  let loading = true;
  const sandbox = vm.createContext({
    activeReportInteractionBusy: () => loading, reportInteractionBusy: () => loading,
    activeReportCtx: () => ctx, activeReportId: () => 'saved-report', $: () => null,
    state: {sessionId: '', sessionReport: {}},
    document: {querySelectorAll: selector => selector === '[data-postwrite-locate]' ? [locate]
      : selector === '[data-postwrite-action]' ? [resume]
      : selector === '[data-report-export], [data-export-format-trigger]' ? [exportButton] : []},
  });
  vm.runInContext(helper, sandbox);
  sandbox.updateReportActionAvailability();
  assert.equal(locate.disabled, true);
  loading = false;
  sandbox.updateReportActionAvailability();
  assert.equal(locate.disabled, false);
  assert.equal(resume.disabled, true);
  assert.equal(exportButton.disabled, false);
  loading = true;
  sandbox.updateReportActionAvailability();
  assert.equal(locate.disabled, true);
});

test('unverified core supplementary and undetermined content have distinct importance prompts without high', () => {
  for (const [importance, title] of [['core','核心判断尚未核实'], ['supplementary','补充内容尚未核实'], ['undetermined','待定必查内容尚未核实']]) {
    const ctx = fixture();
    ctx.reportAudit.items = [{...ctx.reportAudit.items[0], importance,
      results:[{execution_status:'completed',verdict:'uncertain',risk:'none',reason:'原答完整但比较边界未明'}]}];
    const model = review.build(ctx);
    assert.equal(model.issues[0].title,title);
    assert.deepEqual(model.issues[0].importances,[importance]);
    assert.equal(model.counts.high,0);
    assert.equal(model.complete,true);
    assert.match(review.targetStatus(ctx.reportAudit),/无法核对/);
  }
});

test('a gap without B result is visible as unfinished registration rather than a B verdict', () => {
  const ctx = fixture();
  ctx.reportAudit.items = [{...ctx.reportAudit.items[0],state:'registration_pending',results:[],
    gaps:[{kind:'registration_missing',detail:'必要原答确实尚未送达'}]}];
  const issue = review.build(ctx).issues[0];
  assert.equal(issue.title,'核心判断登记尚未完成');
  assert.equal(issue.risk,'uncertain');
  assert.match(issue.reasons.join('；'),/登记尚未完成.*尚未送达/);
});

test('C verification notes alone do not become unsupported risk marks after a supported B result', () => {
  const ctx = fixture();
  ctx.reportAudit.items = [{...ctx.reportAudit.items[0],verification_notes:[{field:'wording',detail:'部分未定义比例'}],
    results:[{execution_status:'completed',verdict:'supported',risk:'none',reason:'完整原答支持存在性表达'}]}];
  assert.equal(review.build(ctx).issues.length,0);
});

test('shared occurrence keeps core unverified importance and independent real high risk', () => {
  const ctx = fixture(), core = ctx.reportAudit.items[0], ordinary = ctx.reportAudit.items[1];
  core.results = [{execution_status:'completed',verdict:'uncertain',risk:'none',reason:'核心比较未核实'}];
  ordinary.importance = 'supplementary';
  ordinary.results = [{execution_status:'completed',verdict:'issue',risk:'high',reason:'另一独立引用明确反写'}];
  ctx.reportAudit.items = [core,ordinary];
  const model = review.build(ctx);
  assert.equal(model.issues.length,1);
  assert.equal(model.issues[0].risk,'high');
  assert.deepEqual(model.issues[0].importances,['core','supplementary']);
  assert.ok(model.issues[0].reasons.includes('核心比较未核实'));
});
test('frozen statistical evidence has its own label and preserves the exact readable original', () => {
  const ctx = fixture();
  ctx.reportAudit.items = [ctx.reportAudit.items[0]];
  ctx.reportAudit.items[0].sources = [
    {ref:'metadata/statistics/sample',kind:'statistics_metadata',player:null,
      question:{translation:'样本情况'},original:'总样本: 3, 有效样本: 3'},
    {ref:'q1/r2',kind:'open_text',player:'P00002',source_row:2,
      question:{original:'玩法评价'},original:'我认可玩法'}];
  const before = JSON.stringify(ctx), sources = review.build(ctx).issues[0].sources;
  assert.equal(sources[0].player,'冻结统计说明');
  assert.equal(sources[0].question,'样本情况');
  assert.equal(sources[0].original,'总样本: 3, 有效样本: 3');
  assert.equal(sources[1].player,'原始数据第 2 行玩家');
  assert.equal(sources[1].original,'我认可玩法');
  assert.equal(JSON.stringify(ctx),before);
});
test('metadata HTML remains literal evidence text instead of becoming rendered markup', () => {
  const ctx = fixture(), hostile = '<img src=x onerror="globalThis.metadataExecuted=true">总样本: 3';
  ctx.reportAudit.items = [ctx.reportAudit.items[0]];
  ctx.reportAudit.items[0].sources = [{ref:'metadata/statistics/sample',kind:'statistics_metadata',
    player:null,question:{original:'冻结统计说明'},original:hostile}];
  assert.equal(review.build(ctx).issues[0].sources[0].original,hostile);
  assert.equal(globalThis.metadataExecuted,undefined);
});

test('question definitions are shown as frozen non-player evidence without changing the body', () => {
  const ctx = fixture(), original = '{"title":"<script>unexpected()</script>","options":["喜欢","不喜欢"]}';
  ctx.reportAudit.items = [ctx.reportAudit.items[0]];
  ctx.reportAudit.items[0].sources = [{ref:'metadata/question/1',kind:'question_definition',player:null,
    question:{original:'玩法评价'},original}];
  const before = JSON.stringify(ctx), sources = review.build(ctx).issues[0].sources;
  assert.equal(sources[0].player,'冻结题目定义');
  assert.equal(sources[0].question,'玩法评价');
  assert.equal(sources[0].original,original);
  assert.equal(JSON.stringify(ctx),before);
});
test('invalid raw offsets retain review record without inventing a location', () => {
  const ctx = fixture(); ctx.reportAudit.items[0].locations = [{start: 0, end: 1}];
  const model = review.build(ctx);
  const issue = model.issues.find(i => i.itemIds.includes('cause'));
  assert.equal(issue.canLocate, false);
  assert.equal(issue.locations.length, 0);
});
test('provenance remains posthoc and ended does not say all passed', () => {
  const ctx = fixture(), model = review.build(ctx);
  assert.deepEqual(model.issues[0].provenances, ['A事后补充']);
  assert.match(review.targetStatus(ctx.reportAudit), /无法核对/);
  assert.doesNotMatch(review.targetStatus(ctx.reportAudit), /全部通过/);
});
test('inline source leaves follow parser raw positions rather than first full-text match', () => {
  const raw = '文字**文字**与`代码`';
  const tokens = [{type: 'paragraph', raw, tokens: [
    {type: 'text', raw: '文字', text: '文字'},
    {type: 'strong', raw: '**文字**', tokens: [{type: 'text', raw: '文字', text: '文字'}]},
    {type: 'text', raw: '与', text: '与'}, {type: 'codespan', raw: '`代码`', text: '代码'}]}];
  const leaves = review.textLeaves(tokens, raw);
  assert.deepEqual(leaves.map(leaf => leaf.start), [0, 4, 8, 9]);
  for (const leaf of leaves) assert.equal(raw.slice(leaf.start, leaf.end), leaf.raw);
});
test('Python codepoint offsets map correctly after emoji to JavaScript DOM offsets', () => {
  const report = '# 🎮报告\n\n玩家认可玩法。', original = '玩家认可玩法。';
  const pointStart = [...report.slice(0, report.indexOf(original))].length;
  const ctx = {reportMd: report, reportAudit: {protocol:'postwrite-target-v1.2',offset_unit:'unicode_codepoints',status:'ended',
    items:[{id:'emoji',original,state:'completed',importance:'core',locations:[{start:pointStart,end:pointStart+[...original].length}],
      results:[{execution_status:'completed',verdict:'issue',risk:'high',reason:'合成反例'}]}]}};
  const issue = review.build(ctx).issues[0];
  assert.equal(issue.canLocate, false);
  assert.equal(issue.locationState, 'pending');
  assert.equal(issue.locations[0].start, report.indexOf(original));
});

test('Chinese-adjacent bold text keeps raw source offsets when the lexer returns plain text', () => {
  const source = fs.readFileSync(require.resolve('../static/js/features/report-postwrite-review.js'), 'utf8');
  const start = source.indexOf('  function literalPoints('), end = source.indexOf('  function renderTargetMarkdown(', start);
  const literalPoints = vm.runInNewContext(source.slice(start, end) + '; literalPoints;');
  const raw = '**2. 最受认可的价值是"每局都不一样"。**玩家认可的具体点包括：';
  const mapped = literalPoints({raw, start: 1066, type: 'text'}, {});
  assert.equal(mapped.text, '2. 最受认可的价值是"每局都不一样"。玩家认可的具体点包括：');
  for (let i = 0; i < mapped.text.length; i++) assert.equal(raw[mapped.points[i] - 1066], mapped.text[i]);
  assert.equal(mapped.points[mapped.text.indexOf('最受认可')], 1066 + raw.indexOf('最受认可'));
  const repeated = literalPoints({raw: '**同句**紧邻**同句**', start: 80, type: 'text'}, {});
  assert.equal(repeated.text, '同句紧邻同句');
  assert.deepEqual(Array.from(repeated.points), [82,83,86,87,90,91]);
  const code = literalPoints({raw: '`**不是加粗**`', start: 10, type: 'codespan'}, {});
  assert.equal(code.text, '**不是加粗**');
  assert.equal(code.points[0], 11);
  const unmatched = literalPoints({raw: '**未闭合', start: 20, type: 'text'}, {});
  assert.equal(unmatched.text, '**未闭合');
});

test('supported overall meaning still displays independently confirmed citation issue', () => {
  const ctx = fixture();
  for (const item of ctx.reportAudit.items) item.results = [];
  ctx.reportAudit.items[0].results = [{execution_status:'completed',verdict:'supported',risk:'high',
    reason:'整体原意得到其他指定材料支持',citation_issues:[{source_refs:['q1/r2'],reason:'这条引用与所写内容相反'}]}];
  const model = review.build(ctx);
  assert.equal(model.issues[0].risk,'high');
  assert.ok(model.issues[0].reasons.includes('这条引用与所写内容相反'));
});

test('audit attachment updates only matching metadata and preserves saved body, QA and newer results', () => {
  const source = fs.readFileSync(require.resolve('../static/js/features/report.js'),'utf8');
  const helper = source.slice(source.indexOf('function applyTargetAuditAttachment('), source.indexOf('function observeTargetAudit('));
  const ctx = {selectedVersion:1,reportMd:'固定正文',qaMessages:[{content:'新追问'}],running:true,
    reportAudit:{protocol:'postwrite-target-v1.2',body_hash:'same',status:'registration_pending'}};
  const sandbox = vm.createContext({activeVersionNumber:c=>c.selectedVersion,activeReportCtx:()=>ctx,
    renderPostwriteAudit(){},renderComparisonValidation(){},updateReportActionAvailability(){},applyQAAvailability(){},
    showReport(){throw Error('附着元数据不能重画正文');}});
  vm.runInContext(helper,sandbox);
  const audit = {protocol:'postwrite-target-v1.2',body_hash:'same',version:1,job_id:'job',revision:2,status:'queued'};
  const event = {type:'report_audit_attached',body_hash:'same',version:1,report_audit:audit};
  assert.equal(sandbox.applyTargetAuditAttachment(ctx,{...event,version:2}),false);
  assert.equal(ctx.running,true);
  assert.equal(sandbox.applyTargetAuditAttachment(ctx,event),true);
  assert.equal(ctx.running,false);
  assert.equal(ctx.reportMd,'固定正文');
  assert.equal(ctx.qaMessages[0].content,'新追问');
  ctx.reportAudit = {...audit,revision:5,status:'ended'};
  sandbox.applyTargetAuditAttachment(ctx,event);
  assert.equal(ctx.reportAudit.revision,5);
  sandbox.applyTargetAuditAttachment(ctx,{...event,type:'report_audit_attachment_failed',message:'附着失败'});
  assert.equal(ctx.reportAudit.status,'ended');
});

test('a complete saved target body is not described as an incomplete report while audit waits', () => {
  const source = fs.readFileSync(require.resolve('../static/js/features/report.js'),'utf8');
  const helper = source.slice(source.indexOf('function showReport('),source.indexOf('function switchReportContext('));
  const ctx={reportStatus:'partial',reportAudit:{protocol:'postwrite-target-v1.2',status:'registration_pending'}};
  const messages=[];
  const sandbox=vm.createContext({activeReportCtx:()=>ctx,reportTitleFromMarkdown:x=>x,renderReportWorkspace(){},state:{viewMode:'session'},showToast:x=>messages.push(x)});
  vm.runInContext(helper,sandbox);
  sandbox.showReport('完整正文');
  assert.equal(ctx.reportMd,'完整正文');
  assert.match(messages[0],/正文已保存/);
  assert.doesNotMatch(messages[0],/部分报告|重试未完成题目/);
});
