const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const review = require('../static/js/features/report-postwrite-review.js');
const source = fs.readFileSync(path.join(__dirname, '../static/js/features/report.js'), 'utf8');
function section(from, to) { return source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from))); }
class Element {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.dataset = {}; this.textContent = ''; this.hidden = false;
    this.attrs = {}; this.classes = new Set();
    this.classList = {toggle:(name, on)=>on ? this.classes.add(name) : this.classes.delete(name)};
  }
  setAttribute(name, value) { this.attrs[name] = value; }
  focus() { this.focused = true; }
  scrollIntoView() { this.scrolled = true; }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren() { this.children = []; }
  text() { return this.textContent + this.children.map(c => c.text()).join('\n'); }
}
function descendants(node) { return node.children.flatMap(child => [child, ...descendants(child)]); }
function generationFixture(options = {}) {
  const chip = new Element('span');
  const details = new Element('div');
  const tokens = new Element('span');
  const nodes = {'report-writer-capacity':chip, 'report-generation-detail-body':details, 'report-llm-total':tokens};
  const sessionReport = {running:true};
  const sandbox = vm.createContext({
    $:id=>nodes[id], state:{sessionReport},
    esc:value=>String(value ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'),
  });
  vm.runInContext(section('const REPORT_PHASE_LABELS', 'function renderReportLlmUsage('), sandbox);
  vm.runInContext(section('const REPORT_GENERATION_SAMPLE_THRESHOLD', 'const EMPTY_RERUN_INSTRUCTION'), sandbox);
  const start = overrides => sandbox._createReportTaskProgress({mode:'quick', sampleCount:149, ...options, ...overrides});
  const progress = start();
  return {chip, details, tokens, sandbox, start, progress,
    render:(next = progress)=>sandbox._renderReportGenerationDetails(next),
    apply:event=>sandbox._applyAnalysisProgress(progress, event),
    usage:raw=>{sessionReport.reportLlmUsage = sandbox.normalizeReportLlmUsage(raw);}};
}

test('capacity estimate and model usage share the bottom row, and explanation stays in details', () => {
  const f = generationFixture();
  f.apply({phase:'postwrite', stage:'writer_capacity', writer_capacity:{status:'checking'}});
  f.render();
  assert.equal(f.chip.textContent, '正在估算容量');
  f.apply({phase:'postwrite', stage:'writer_capacity', writer_capacity:{
    status:'sufficient', occupancy_percent:39.7, message:'容量预估：39.7%（含输出预留）',
    impact:'预计可一次完成写作；预估值仅供参考。'}});
  f.render();
  assert.equal(f.chip.textContent, '容量余量充足 · 39.7%');
  assert.match(f.tokens.innerHTML, /模型 \/ Token/);
  assert.match(f.details.innerHTML, /含输出预留.*预估值仅供参考/);
});

test('over-limit and unknown advice never invent zero percent or add controls', () => {
  const f = generationFixture();
  for (const notice of [{status:'over_limit', occupancy_percent:108, message:'容量预估：108%',
    impact:'可能发生截断或生成失败，报告仍继续生成。'},
    {status:'unknown', occupancy_percent:null, message:'容量检查：暂时无法估算容量占用', impact:'报告继续生成。'}]) {
    f.apply({phase:'postwrite', stage:'writer_capacity', writer_capacity:notice});
    f.render();
    assert.match(f.details.innerHTML, /继续生成/);
    assert.doesNotMatch(f.chip.textContent, /(?:^|\D)0%|确认|暂停/);
    assert.doesNotMatch(f.details.innerHTML, /<button/);
  }
  assert.equal(f.chip.textContent, '容量暂时无法估算');
});

test('capacity stays advisory during later events and resets on every new run', () => {
  const f = generationFixture();
  f.apply({phase:'postwrite', stage:'writer_capacity', writer_capacity:{
    status:'unknown', message:'<img src=x onerror=alert(1)>', impact:'<script>bad()</script>'}});
  for (const stage of ['writer', 'comparison', 'meaning']) {
    f.apply({phase:'postwrite', stage, status:'active', message:'正在处理'});
    f.render();
    assert.match(f.details.innerHTML, /&lt;img/);
    assert.doesNotMatch(f.details.innerHTML, /<img|<script/);
  }
  f.render(f.start());
  assert.equal(f.chip.hidden, true);
  assert.equal(f.chip.textContent, '');
  assert.doesNotMatch(f.details.innerHTML, /容量预估/);
});

test('a recovered or completed question clears its retry notice and summary badge', () => {
  const resolutions = [
    [{status:'recovered', impact:'none'}],
    [{status:'recovered', impact:'已继续统计', recovery_strategy:'single_batch_candidate_recovery'}],
    [{status:'completed', impact:'none'}],
    [{status:'completed'}],
    [{status:'active', step:'merging', impact:'none'}],
    [{status:'active', step:'extracting'}, {status:'active', step:'merging'}],
  ];
  for (const events of resolutions) {
    const f = generationFixture({mode:'insight', sampleCount:501});
    const question = {phase:'themes', scope_key:'q1', question_name:'合成体验题'};
    f.apply({...question, step:'extracting', status:'retrying', impact:'格式校验未通过，正在自动重试'});
    f.render();
    assert.equal(f.progress.notices.get('scope:q1').tone, 'info');
    assert.match(f.tokens.innerHTML, /1 项自动重试中/);
    assert.match(f.details.innerHTML, /无需手动干预/);
    for (const event of events) f.apply({...question, ...event});
    f.render();
    assert.equal(f.progress.notices.size, 0, JSON.stringify(events));
    assert.doesNotMatch(f.tokens.innerHTML, /notice-count/);
    assert.doesNotMatch(f.details.innerHTML, /处理提醒|自动重试中/);
  }
});

test('theme phase summary is shown only when no degraded question already explains it', () => {
  const f = generationFixture({mode:'insight', sampleCount:501});
  const summary = {phase:'themes', status:'degraded', impact:'部分题目已改用简化统计'};
  f.apply({phase:'themes', scope_key:'themes', question_name:'合成题三',
    status:'degraded', impact:'有 6 条回答未归入具体主题'});
  f.apply(summary);
  f.render();
  assert.equal(f.progress.notices.size, 2, 'question and phase keys stay distinct');
  assert.match(f.tokens.innerHTML, /1 项处理提醒/);
  assert.match(f.details.innerHTML, /以下 1 道题使用了简化统计/);
  assert.match(f.details.innerHTML, /少量回答未归类.*合成题三/s);
  assert.doesNotMatch(f.details.innerHTML, /部分题目已改用简化统计/);
  assert.equal((f.details.innerHTML.match(/<li class="report-generation-details__notice">/g) || []).length, 1);
  f.apply({phase:'themes', scope_key:'themes', status:'completed'});
  f.render();
  assert.match(f.details.innerHTML, /逐题主题分析.*部分题目已改用简化统计/s);
  assert.doesNotMatch(f.details.innerHTML, /合成题三/);
});

test('an interrupted run stops showing active retries and retains degradation notices', () => {
  const f = generationFixture({mode:'insight', sampleCount:501});
  f.apply({phase:'themes', scope_key:'q1', status:'retrying', impact:'正在自动重试'});
  f.apply({phase:'themes', scope_key:'q2', status:'degraded', impact:'已改用原文直写'});
  f.progress.endedAt = Date.now();
  f.render();
  assert.match(f.tokens.innerHTML, /1 项处理提醒/);
  assert.match(f.details.innerHTML, /已改用原文直写/);
  assert.doesNotMatch(f.details.innerHTML, /自动重试/);
});

test('usage shows a lower bound and a short phase note when billing data is missing', () => {
  const f = generationFixture();
  const usage = {total_tokens:99777, usage_missing_call_count:46};
  f.usage({totals:usage, phases:{writing:usage}});
  f.render();
  assert.match(f.tokens.innerHTML, /已统计 99,777\+ tokens（46 次未返回计费数据，不影响正文）/);
  assert.match(f.details.innerHTML, /99,777\+ tokens（46 次未返回计费数据）/);
  assert.match(f.details.innerHTML, /不代表调用失败/);
  assert.doesNotMatch(f.tokens.innerHTML + f.details.innerHTML, /usage 未返回或不完整/);
  f.usage({totals:{usage_missing_call_count:2}});
  f.render();
  assert.match(f.tokens.innerHTML, /0\+ tokens（2 次未返回计费数据/);
});

test('reported zero usage is visible, while a normal run has no notice section', () => {
  const f = generationFixture();
  const usage = {usage_reported_call_count:1};
  f.usage({totals:usage, phases:{writing:usage}});
  f.render();
  assert.match(f.tokens.innerHTML, /已统计 0 tokens/);
  assert.match(f.details.innerHTML, /模型与用量.*已统计 0 tokens/s);
  assert.doesNotMatch(f.details.innerHTML, /处理提醒|未返回计费数据|<button/);
  assert.doesNotMatch(f.tokens.innerHTML, /notice-count/);
  f.usage({totals:{call_count:1}});
  f.render();
  assert.match(f.tokens.innerHTML, /Token 待统计/);
  assert.doesNotMatch(f.tokens.innerHTML, /0 tokens/);
});

test('notice and usage render dynamic labels and text as escaped content', () => {
  const f = generationFixture();
  const usage = {models_used:['<img src=x>'], total_tokens:20};
  f.usage({totals:usage, phases:{writing:usage}});
  f.apply({phase:'themes', scope_key:0, question_name:'<b>合成题</b>', status:'degraded',
    impact:'<button>查看</button><script>bad()</script>'});
  f.render();
  assert.match(f.details.innerHTML, /&lt;b&gt;合成题&lt;\/b&gt;/);
  assert.match(f.details.innerHTML, /&lt;button&gt;查看&lt;\/button&gt;/);
  assert.match(f.details.innerHTML, /&lt;img src=x&gt;/);
  assert.match(f.tokens.innerHTML, /&lt;img src=x&gt;/);
  assert.doesNotMatch(f.tokens.innerHTML + f.details.innerHTML, /<button|<img|<script|<b>/);
});

function fixture(audit, canEdit = true) {
  const panel = new Element('section'), calls = [];
  const drawer = new Element('div'), trigger = new Element('button'), title = new Element('div'), close = new Element('button');
  drawer.hidden = true;
  const nodes = {'report-postwrite-audit':panel, 'postwrite-review-drawer':drawer,
    'btn-report-postwrite-review':trigger, 'postwrite-review-title':title, 'btn-postwrite-review-close':close};
  const ctx = {id:'history-id', selectedVersion:2, reportAudit:audit, canEdit, versions:[{}, {}], maxVersions:5};
  const doc = {createElement: tag => {const el = new Element(tag); el.ownerDocument = doc; return el;}, activeElement:null, addEventListener(){}};
  panel.ownerDocument = doc;
  close.focus = ()=>{doc.activeElement=close;};
  trigger.focus = ()=>{doc.activeElement=trigger;};
  drawer.querySelectorAll = ()=>[close];
  close.getClientRects = ()=>[{}];
  const sandbox = vm.createContext({document:doc, $:id=>nodes[id],
    activeReportCtx:()=>ctx, activeVersionNumber:()=>ctx.selectedVersion, reportInteractionBusy:()=>false,
    state:{viewMode:'history'}, window:{PostwriteReview:review}, runStats: args => calls.push(args)});
  vm.runInContext(section('function setPostwriteReviewOpen(', 'function renderReportWorkspace('), sandbox);
  vm.runInContext('renderPostwriteAudit()', sandbox);
  return {panel, calls, ctx, drawer, trigger, title, doc, close,
    render:()=>vm.runInContext('renderPostwriteAudit()', sandbox),
    open:claimIds=>sandbox.setPostwriteReviewOpen(true, {claimIds}),
    key:event=>sandbox.handlePostwriteReviewKeydown(event)};
}
test('large-sample progress counts each finished question without completing the whole phase', () => {
  const {progress, sandbox, apply} = generationFixture({mode:'insight', sampleCount:501});
  const event = {phase:'themes', scope_key:'q1', question_name:'合成体验题', item_total:2,
    status:'active', message:'正在提炼主题'};
  apply(event);
  apply({phase:'themes', scope_key:'q1', item_total:2, status:'completed', message:'主题已提炼'});
  assert.equal(progress.current.message, '主题已提炼');
  assert.equal(progress.phases.themes, 'active');
  assert.equal(progress.items.get('q1').status, 'completed');
  assert.equal(progress.items.get('q1').question_name, '合成体验题');
  assert.equal(sandbox._reportProgressPercent(progress, sandbox._reportGenerationTrack(progress)), 13);
  apply({phase:'writing', status:'active', message:'正在写作'});
  assert.deepEqual({...progress.phases}, {themes:'completed', synthesis:'completed', writing:'active'});
});

test('ordinary samples retain the two-step track when the server emits standard phase events', () => {
  const {progress, sandbox, apply} = generationFixture({mode:'statistics', sampleCount:500, statsPending:true});
  assert.equal(sandbox._reportGenerationTrack(progress).index, 0);
  progress.statsPending = false;
  apply({phase:'themes', status:'skipped'});
  apply({phase:'writing', status:'active', message:'正在写作'});
  const track = sandbox._reportGenerationTrack(progress);
  assert.deepEqual([...track.keys], ['stats', 'shortWriter']);
  assert.equal(track.index, 1);
});

test('review lives outside report layout, with a closed dialog and print exclusion', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8');
  const layout = html.slice(html.indexOf('<div class="report-layout">'), html.indexOf('<aside class="qa-side"'));
  assert.doesNotMatch(layout, /report-postwrite-audit/);
  assert.match(html, /id="postwrite-review-drawer" hidden inert aria-hidden="true"/);
  assert.match(html, /role="dialog" aria-modal="true" aria-labelledby="postwrite-review-title"/);
  const css = fs.readFileSync(path.join(__dirname, '../static/style.css'), 'utf8');
  assert.match(css, /@media print\s*\{\s*#postwrite-review-drawer, #btn-report-postwrite-review/);
});
test('review stays closed until opened, escapes with focus return and closes on version change', () => {
  const f = fixture({status:'complete', checks:[]});
  assert.equal(f.drawer.hidden, true);
  assert.equal(f.trigger.hidden, false);
  f.open();
  assert.equal(f.drawer.hidden, false);
  assert.equal(f.drawer.inert, false);
  assert.equal(f.trigger.attrs['aria-expanded'], 'true');
  assert.equal(f.doc.activeElement, f.close);
  let prevented = false;
  f.key({key:'Escape', preventDefault:()=>{prevented=true;}, stopPropagation:()=>{}});
  assert.equal(prevented, true);
  assert.equal(f.drawer.hidden, true);
  assert.equal(f.doc.activeElement, f.trigger);
  f.open(); f.ctx.selectedVersion=1; f.render();
  assert.equal(f.drawer.hidden, true);
  assert.match(f.title.text(), /V1/);
  f.open(); f.ctx.reportAudit=null; f.render();
  assert.equal(f.drawer.hidden, true);
  assert.equal(f.trigger.hidden, true);
});
test('keyboard tab stays inside the independent review panel', () => {
  const f=fixture({status:'complete'}); f.open();
  let prevented=false;
  f.key({key:'Tab',preventDefault:()=>{prevented=true;},stopPropagation:()=>{}});
  assert.equal(prevented,true); assert.equal(f.doc.activeElement,f.close);
});
test('issue advisory preserves original and escapes model text through textContent', () => {
  const {panel} = fixture({status:'complete', checked_claims:1, registered_claims:1, checks:[{
    id:'C1', verdict:'issue', original:'合理解释', reason:'待人工看', sources:[{ref:'q1/r2', meaning:'释义',
      source:{player:'P2', question:{translation:'体验'}, original:'<img src=x onerror=alert(1)>'}}]}]});
  assert.match(panel.text(), /本版核验已完成/);
  assert.match(panel.text(), /<img src=x/);
  assert.equal(panel.children.some(c=>c.tagName === 'img'), false);
  assert.match(panel.text(), /合理解释/);
});
test('passed cards fold below issues and specific details expand and focus their result', () => {
  const passed = {id:'C2', verdict:'supported', original:'第二句通过。', reason:'已保存的通过依据。',
    sources:[{relation:'direct', source:{player:'R4', question:{translation:'体验'}, original:'已保存的玩家原文。'}}]};
  const f = fixture({status:'partial', audit_state:'scoped_partial', completed_claim_ids:['C1','C2'],
    checks:[{id:'C1', verdict:'uncertain', original:'第一句待确认。', reason:'依据不足。'}, passed]});
  f.ctx.reportMd = '## 合成章节\n\n第一句待确认。 第二句通过。';
  f.ctx.reportMode = 'quick';
  f.render();
  const group = descendants(f.panel).find(el=>el.className === 'postwrite-review-passed');
  assert.equal(group.children[0].textContent, '已通过核验（1 条）');
  assert.equal(group.children[0].children.length, 0);
  assert.equal(group.open, false);
  assert.match(f.trigger.textContent, /· 1 项关注/);
  const card = descendants(group).find(el=>el.className?.includes('postwrite-review-passed-card'));
  const [heading, body] = card.children;
  assert.match(heading.children[0].text(), /原文直接支持.*\n合成章节/);
  assert.equal(heading.children[1].tagName, 'strong');
  assert.match(heading.children[1].textContent, /第二句通过/);
  assert.match(body.text(), /通过依据.*\n已保存的通过依据。/);
  assert.match(body.text(), /支撑的玩家原文[\s\S]*已保存的玩家原文。/);
  assert.equal(descendants(body).find(el=>el.dataset.postwriteLocate === 'true').textContent, '定位到报告原句');
  f.open(['C2']);
  assert.equal(descendants(f.panel).find(el=>el.attrs.role === 'tab' && el.textContent === '核验结果').attrs['aria-selected'], 'true');
  assert.equal(group.open, true);
  assert.equal(card.open, true);
  assert.equal(card.classes.has('postwrite-review-result--focused'), true);
  assert.equal(heading.scrolled, true);
  assert.equal(heading.focused, true);
  f.open(['C1']);
  assert.equal(card.classes.has('postwrite-review-result--focused'), false);
  f.ctx.reportAudit.checks = [passed];
  f.render();
  assert.equal(descendants(f.panel).find(el=>el.className === 'postwrite-review-passed').open, true);
});
test('resume binds history and selected version and is not a full regeneration', () => {
  assert.match(source, /async function runStats\(/);
  assert.doesNotMatch(section('function renderPostwriteAudit(', 'function renderReportWorkspace('), /startReport\(/);
  const {panel, calls} = fixture({status:'partial', checks:[]});
  const button = descendants(panel).find(c=>c.dataset.postwriteAction === 'resume');
  button.onclick();
  assert.equal(calls[0].baseVersion, 2);
  assert.equal(calls[0].historyId, 'history-id');
  assert.equal(calls[0].resumeAudit, true);
  assert.equal(calls[0].regenerate, false);
});
test('read-only history has no mutation buttons', () => {
  const {panel} = fixture({status:'partial', checks:[]}, false);
  assert.equal(panel.children.filter(c=>c.tagName === 'button').length, 0);
});
test('switch to legacy clears audit instead of showing newer findings', () => {
  const {panel, ctx, render} = fixture({status:'complete', checks:[]});
  ctx.reportAudit = null;
  render();
  assert.equal(panel.hidden, true);
  assert.equal(panel.children.length, 0);
});
test('metadata binding clears audit when version changes', () => {
  const target = {id:'x', selectedVersion:1, snapshotMetaKey:'x:1', reportAudit:{status:'complete'}};
  const sandbox = vm.createContext({state:{sessionId:'x'}, normalizeReportVersions:x=>x||[],
    toFiniteVersion:x=>Number(x)||null, normalizeReportLlmUsage:x=>x, target});
  vm.runInContext(section('function syncReportVersionMeta(', 'function activeVersionNumber('), sandbox);
  vm.runInContext('syncReportVersionMeta(target, {selected_version:2})', sandbox);
  assert.equal(target.reportAudit, null);
});
test('legacy audit resume uses its own verification and save stages', () => {
  const {sandbox, progress, apply} = generationFixture({mode:'insight', auditResume:true, sampleCount:900});
  apply({phase:'postwrite', stage:'meaning', message:'正在核对原意'});
  assert.equal(progress.message, '正在核对原意');
  assert.deepEqual([...sandbox._reportGenerationTrack(progress).keys], ['audit', 'saveAudit']);
  assert.equal(sandbox._reportGenerationTrack(progress).index, 0);
  apply({phase:'postwrite', stage:'saving', message:'正在保存核验结果'});
  assert.equal(sandbox._reportGenerationTrack(progress).index, 1);
});

test('registered pending notes do not look like completed verification or missing registration', () => {
  const {panel} = fixture({status:'partial', registration_status:'complete', registered_claims:155, checked_claims:0,
    verification_notes:['样本信息待核验', '<script>比较强度未核验</script>'], registration_notes:['报告未写的统计无需登记'],
    usage:{requests:1,tokens:106354,usage_complete:true,model_seconds:343.533},
    checkpoint:{calls:[{stage:'registry', usage:{total_tokens:106354}, usage_complete:true}]}});
  assert.match(panel.text(), /原文已核对/);
  assert.match(panel.text(), /核验尚未完成/);
  assert.match(panel.text(), /0\/155/);
  assert.doesNotMatch(panel.text(), /样本信息待核验/);
  assert.doesNotMatch(panel.text(), /报告未写的统计无需登记/);
  assert.doesNotMatch(panel.text(), /三项核验已完成|登记缺项/);
  assert.equal(panel.children.some(c=>c.tagName === 'script'), false);
  assert.match(panel.text(), /106,354/);
});

test('registration errors remain distinct from deferred verification', () => {
  const {panel} = fixture({status:'partial', registration_status:'incomplete', registration_errors:['B2未登记'],
    verification_notes:['C1尚未核验']});
  assert.match(panel.text(), /核对清单尚未整理完成/);
  assert.match(panel.text(), /尚未整理到核对清单/);
  assert.doesNotMatch(panel.text(), /B2未登记|C1尚未核验|0\/0/);
});

test('reviewed ambiguity shows range and original with no resume button', () => {
  const {panel} = fixture({status:'complete', has_ambiguity:true, counts_reviewed:1, counts_exact:0,
    counts_ambiguous:1, counts_unreviewed:0, counts:[{id:'T1', reviewed:true, complete:false,
      review_status:'ambiguous', count:null, count_min:33, count_max:41, denominator:78,
      members:[{player:'P2',count:null,sources:[{ref:'D2',meaning:'是否满足条件有歧义',source:{original:'原始歧义回答'}}]}]}]});
  assert.match(panel.text(), /本版核验已完成/);
  assert.match(panel.text(), /已核验.*存在歧义/);
  assert.match(panel.text(), /33—41\/78/);
  assert.match(panel.text(), /原始歧义回答/);
  assert.doesNotMatch(panel.text(), /null\/78|尚未核验 1 项/);
  assert.equal(descendants(panel).some(c=>c.dataset.postwriteAction === 'resume'), false);
});

test('real missing task remains unreviewed and resumable', () => {
  const {panel} = fixture({status:'partial', counts:[{id:'T1', reviewed:false, complete:false}]});
  assert.match(panel.text(), /核验尚未完成|尚未完成/);
  assert.equal(descendants(panel).some(c=>c.dataset.postwriteAction === 'resume'), true);
});


test('only regeneration is blocked by the version limit', () => {
  const f = fixture({status:'partial', checks:[]}); f.ctx.versions = [{},{},{},{},{}]; f.render();
  const actions = descendants(f.panel);
  assert.equal(actions.find(node=>node.dataset.postwriteAction === 'resume').disabled, false);
  assert.equal(actions.find(node=>node.dataset.postwriteAction === 'regenerate').disabled, true);
});

test('restoring audit result keeps the same report and follow-up history', () => {
  const session = {running:false, reportMd:'body', qaMessages:[{content:'old'}], qaHtml:'old html'};
  const history = {id:'history', selectedVersion:4, reportMd:'body', qaMessages:[{content:'keep me'}], qaHtml:'saved html'};
  const state = {viewMode:'session', sessionReport:{running:true}, historyReport:history};
  const sandbox = vm.createContext({state, activeReportCtx:()=>state.historyReport,
    syncReportVersionMeta:(target,meta)=>{target.selectedVersion=meta.selected_version;},
    normalizeReportLlmUsage:value=>value, renderReportWorkspace:()=>{}});
  vm.runInContext(section('function restorePostwriteAuditReport(', 'async function runStats('), sandbox);
  sandbox.restorePostwriteAuditReport({viewMode:'history',sessionReport:session,historyReport:history},
    {version:4, report_md:'body',report_audit:{status:'complete'},report_status:'complete'});
  assert.equal(state.viewMode, 'history'); assert.equal(history.selectedVersion, 4);
  assert.equal(history.qaMessages[0].content, 'keep me'); assert.equal(history.qaHtml, 'saved html');
  assert.equal(state.sessionReport.running, false);
});

test('review uses the wider responsive right-side layout and has a local-only module', () => {
  const css = fs.readFileSync(path.join(__dirname, '../static/style.css'),'utf8');
  const html = fs.readFileSync(path.join(__dirname, '../static/index.html'),'utf8');
  assert.match(css, /width: calc\(72vw - 16px\);\s*max-width: calc\(100vw - 32px\)/);
  assert.match(css, /@media \(max-width: 600px\)[\s\S]*?width: 100vw/);
  assert.match(css, /max-width: 900px/);
  assert.match(html, /\/static\/style\.css\?v=\d+"/);
  assert.match(html, /report-postwrite-review\.js\?v=11"/);
  assert.match(html, /features\/report\.js\?v=\d+"/);
  assert.ok(html.indexOf('report-postwrite-review.js') < html.indexOf('features/report.js'));
});

test('review foldouts advertise open and closed states without extra summary elements', () => {
  const css = fs.readFileSync(path.join(__dirname, '../static/style.css'), 'utf8');
  assert.match(css, /\.postwrite-review-passed\s*\{[^}]*border-radius:/);
  assert.match(css, /\.postwrite-review-passed > summary::after\s*\{[^}]*content: '展开查看 ▾'/);
  assert.match(css, /\.postwrite-review-passed\[open\] > summary::after\s*\{[^}]*content: '收起明细 ▴'/);
  assert.match(css, /\.postwrite-review-issue > summary::after\s*\{[^}]*content: '展开依据 ▾'/);
  assert.match(css, /\.postwrite-review-issue\[open\] > summary::after\s*\{[^}]*content: '收起 ▴'/);
});

test('quick review starts on demand and separates no audit, scoped success and interruption', () => {
  for (const [status, expected] of [['not_started','核验全部结论'], ['scoped_partial','核验其余全部'], ['partial','继续核验其余']]) {
    const f = fixture({status:'partial', audit_state:status, checks:[], selection_blocks:[]});
    f.ctx.reportMode = 'quick';
    f.render();
    assert.match(f.title.textContent, /^结论与统计核验 · V2$/);
    const hero = f.panel.children.find(el => el.className === 'postwrite-review-status');
    const elements = descendants(hero);
    assert.equal(elements.find(el => el.dataset.postwriteAction === 'resume').textContent, expected);
    assert.equal(elements.some(el => el.textContent === '回正文按观点/划选'), status === 'not_started');
    assert.equal(elements.some(el => el.className === 'postwrite-review-coverage'), status !== 'not_started');
    for (const label of ['核什么','跳过什么','怎么用']) {
      assert.equal(elements.some(el => el.textContent === label), status === 'not_started');
    }
    assert.equal(f.trigger.dataset.auditState, status);
  }
});

test('quick tabs show only pending groups and keep saved results and legacy usage on the results tab', () => {
  const f = fixture({status:'partial', audit_state:'scoped_partial', checked_claims:1,
    completed_claim_ids:['B0002-S001'],
    selection_blocks:[
      {id:'B0002', sentences:[{id:'B0002-S001', original:'已核原句。'}]},
      {id:'B0004', sentences:[{id:'B0004-S001', original:'待核原句。'}]},
    ],
    checks:[{id:'B0002-S001', original:'已核原句。', verdict:'supported'}]});
  f.ctx.reportMode = 'quick';
  f.ctx.reportMd = '## 已核章节\n\n已核原句。\n\n## 待核章节\n\n待核原句。';
  f.ctx.reportLlmUsage = {phases:{audit:{call_count:2, total_tokens:35, usage_reported_call_count:1}}};
  f.render();
  const nodes = () => descendants(f.panel);
  const tabs = () => nodes().filter(el => el.attrs.role === 'tab');
  const panels = () => nodes().filter(el => el.attrs.role === 'tabpanel');
  assert.deepEqual(tabs().map(el => el.textContent), ['待核验清单','核验结果']);
  assert.deepEqual(panels().map(el => el.hidden), [false,true]);
  assert.match(panels()[0].text(), /待核章节/);
  assert.doesNotMatch(panels()[0].text(), /已核章节/);
  let prevented = false;
  tabs()[0].onkeydown({key:'ArrowRight', preventDefault:()=>{prevented=true;}});
  assert.equal(prevented, true);
  assert.equal(tabs()[1].attrs['aria-selected'], 'true');
  assert.equal(tabs()[1].focused, true);
  assert.match(panels()[1].text(), /已核条数\s*1 条/);
  assert.match(panels()[1].text(), /实际使用模型\s*未记录/);
  assert.match(panels()[1].text(), /35 tokens（用量不完整）/);
  assert.match(panels()[1].text(), /逻辑调用次数\s*未记录（2 次请求）/);
  f.render();
  assert.deepEqual(panels().map(el => el.hidden), [true,false]);
  f.ctx.selectedVersion = 3;
  f.render();
  assert.deepEqual(panels().map(el => el.hidden), [false,true]);
});

test('oversized groups keep sentence access and never offer an invalid group scope', () => {
  const originals = Array.from({length:301}, (_, i) => '合成候选 ' + (i + 1) + '。');
  const f = fixture({status:'partial', audit_state:'not_started', selection_blocks:originals.map((original, i) => {
    const blockId = 'B' + String(i + 2).padStart(4, '0');
    return {id:blockId, sentences:[{id:blockId + '-S001', original}]};
  })});
  f.ctx.reportMode = 'quick';
  f.ctx.reportMd = '## 合成小节\n\n' + originals.join('\n\n');
  f.render();
  const group = descendants(f.panel).find(el => el.className === 'postwrite-review-group');
  assert.match(group.text(), /301 条可核验表述/);
  assert.match(group.text(), /范围较大，可单句或全篇核验/);
  assert.equal(descendants(group).some(el => el.dataset.postwriteAction === 'selection'), false);
  assert.equal(descendants(group).find(el => el.textContent === '查看句子 ▾').attrs['aria-expanded'], 'false');
});

test('quick toolbar shows partial coverage with and without concerns', () => {
  const model = {status:'partial', audit_state:'scoped_partial', checked_claims:3, selection_blocks:[]};
  for (const checks of [[], [{id:'C1', verdict:'uncertain', original:'合成结论。', reason:'证据不足。'}]]) {
    const f = fixture({...model, checks});
    f.ctx.reportMode = 'quick';
    f.ctx.reportMd = '# 报告\n\n合成结论。';
    f.render();
    const concerns = checks.length ? ' · 1 项关注' : '';
    assert.equal(f.trigger.textContent, '结论与统计核验（已局部核验 · 已核 3 条' + concerns + '）');
  }
});

test('issue header contains risk and location, then original and its reason as separate rows', () => {
  const f = fixture({status:'complete', checks:[{id:'C1', verdict:'uncertain', original:'合成结论。', reason:'冻结证据不同。'}]});
  f.ctx.reportMd = '# 报告\n\n## 核心结论\n\n合成结论。';
  f.render();
  const summary = descendants(f.panel).find(el => el.children.some(child => child.className === 'postwrite-review-sentence'));
  assert.equal(summary.children[0].children.length, 2);
  assert.equal(summary.children[1].tagName, 'strong');
  assert.match(summary.children[1].textContent, /合成结论/);
  assert.equal(summary.children[2].className, 'postwrite-review-reason');
  assert(summary.children.every(el => el.dataset.reviewOnly === 'true'));
});
