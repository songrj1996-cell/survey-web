const test = require('node:test');
const assert = require('node:assert/strict');
const review = require('../static/js/features/report-postwrite-review.js');

function fixture(protocol = 'postwrite-target-v1.3') {
  const body = '# 🎮合成报告\n\n23人认可玩法。', start = [...body.slice(0, body.indexOf('23'))].length;
  return {reportMd: body, reportAudit: {protocol, status: 'interrupted', registration_complete: false, items: [],
    registration_gaps: [{key: 'fixed-key', start, end: start + 2, offset_unit: 'unicode_codepoints', text: '23',
      block_id: 'F0002', registration_type: 'numeric', reason: '数字完全漏登记', total_attempts: 3}]}};
}

test('B3 wholly omitted numeric gap is visible without a C item or B verdict', () => {
  const ctx = fixture(), before = JSON.stringify(ctx), model = review.build(ctx);
  assert.equal(model.issues.length, 1);
  const issue = model.issues[0];
  assert.equal(issue.registrationPending, true);
  assert.equal(issue.risk, 'uncertain');
  assert.match(issue.title, /登记尚未完成/);
  assert.ok(issue.reasons.includes('数字完全漏登记'));
  assert.equal(ctx.reportMd.slice(issue.locations[0].start, issue.locations[0].end), '23');
  assert.equal(JSON.stringify(ctx), before);
  assert.equal(model.registrationComplete, false);
});

test('B3 a gap never creates a high risk finding or completes verification', () => {
  const ctx = fixture(); ctx.reportAudit.status = 'running';
  const model = review.build(ctx);
  assert.equal(model.counts.high, 0);
  assert.equal(model.complete, false);
});

test('legacy receipts ignore newly named fields and retain old display', () => {
  const ctx = fixture('postwrite-target-v1.2');
  const before = review.build(ctx); delete ctx.reportAudit.registration_gaps;
  assert.deepEqual(review.build(ctx), {...before, audit: ctx.reportAudit});
  assert.equal(before.issues.length, 0);
});

test('resolving a gap removes its pending marker without changing report text', () => {
  const ctx = fixture(), body = ctx.reportMd;
  assert.equal(review.build(ctx).issues.length, 1);
  ctx.reportAudit.registration_gaps = [];
  assert.equal(review.build(ctx).issues.length, 0);
  assert.equal(ctx.reportMd, body);
});

test('B4 unknown quantifier is visible without inventing a report error', () => {
  const body = '# 报告\n\n很多认可玩法。', original = '很多认可玩法。', start = body.indexOf(original);
  const ctx = {reportMd: body, reportAudit: {protocol: 'postwrite-target-v1.3', protocol_contract: {version: 'target-rules-v1.3.3'},
    status: 'ended', registration_complete: true, items: [{id: 'scope', original, importance: 'core', state: 'completed',
      locations: [{start, end: start + original.length, offset_unit: 'unicode_codepoints'}], results: [],
      quantifier_mentions: [{text: '很多', range_rule_state: 'rule_not_covered'}]}]}};
  const before = JSON.stringify(ctx), model = review.build(ctx);
  assert.equal(model.issues.length, 1);
  assert.equal(model.issues[0].title, '范围规则未覆盖');
  assert.equal(model.counts.high, 0);
  assert.match(model.issues[0].reasons.join('；'), /很多/);
  assert.equal(JSON.stringify(ctx), before);
  ctx.reportAudit.protocol_contract.version = 'target-rules-v1.3.2';
  assert.equal(review.build(ctx).issues.length, 0);
});

test('B4 a B classification error stays a finding independently of C gaps', () => {
  const ctx = fixture(); ctx.reportAudit.registration_gaps = []; ctx.reportAudit.registration_complete = true;
  ctx.reportAudit.items = [{id: 'classification', original: '23人认可玩法。', importance: 'core', state: 'completed',
    locations: [{start: [...ctx.reportMd.slice(0, ctx.reportMd.indexOf('23'))].length, end: [...ctx.reportMd].length, offset_unit: 'unicode_codepoints'}],
    results: [{execution_status: 'completed', verdict: 'issue', risk: 'low', reason: '受访者人数被误分成游戏数值',
      classification_checks: [{mention_id: 'n', verdict: 'incorrect', reason: '实际是人数'}]}]}];
  const model = review.build(ctx);
  assert.equal(model.issues.length, 1);
  assert.equal(model.issues[0].registrationPending, false);
  assert.match(model.issues[0].reasons.join('；'), /误分/);
  assert.equal(ctx.reportAudit.registration_gaps.length, 0);
});

function identityFixture() {
  const body = '# 报告\n\nR006认为操作复杂。', original = 'R006认为操作复杂。', start = body.indexOf(original);
  return {reportMd: body, reportAudit: {protocol: 'postwrite-target-v1.3', protocol_contract: {version: 'target-rules-v1.3.4'},
    status: 'ended', registration_complete: true, items: [{id: 'who', original, importance: 'core', state: 'completed',
      locations: [{start, end: start+original.length, offset_unit: 'unicode_codepoints'}],
      results: [{task_id: 'meaning', execution_status: 'completed', verdict: 'supported', risk: 'none', reason: '指定材料支持操作复杂'}],
      local_results: [{kind: 'source_identity', issues: [{reason: '正文R006绑定来源行7', source_ref: 'q1/r7'}]}]}]}};
}

test('B5 source identity mismatch survives a supported meaning without automatic high risk', () => {
  const ctx = identityFixture(), before = JSON.stringify(ctx), model = review.build(ctx);
  assert.equal(model.issues.length, 1);
  assert.equal(model.issues[0].title, '来源归属编号不一致');
  assert.equal(model.issues[0].sourceIdentityIssues.length, 1);
  assert.match(model.issues[0].reasons.join('；'), /来源归属/);
  assert.match(model.issues[0].reasons.join('；'), /原意核验：指定材料支持/);
  assert.equal(model.counts.high, 0);
  assert.equal(JSON.stringify(ctx), before);
});

test('B5 source identity result survives unverifiable meaning and missing material', () => {
  const ctx = identityFixture(); ctx.reportAudit.items[0].results[0] = {execution_status: 'unverifiable', missing_context: '必要材料缺失', risk: null};
  const issue = review.build(ctx).issues[0];
  assert.equal(issue.title, '来源归属编号不一致');
  assert.match(issue.reasons.join('；'), /来源行7/);
  assert.match(issue.reasons.join('；'), /必要材料缺失/);
});

test('B5 older contracts do not reinterpret future identity fields', () => {
  const ctx = identityFixture(); ctx.reportAudit.protocol_contract.version = 'target-rules-v1.3.3';
  assert.equal(review.build(ctx).issues.length, 0);
});

test('B5 persisted identity facts stay visible before B admission when C material is missing', () => {
  const ctx = identityFixture(), item = ctx.reportAudit.items[0];
  item.source_identity_issues = item.local_results[0].issues;
  item.local_results = []; item.results = []; item.state = 'registration_blocked';
  item.gaps = [{detail: '必要原答尚未送达登记员'}];
  const model = review.build(ctx);
  assert.equal(model.issues.length, 1);
  assert.match(model.issues[0].reasons.join('；'), /来源行7/);
  assert.match(model.issues[0].reasons.join('；'), /必要原答尚未送达/);
  assert.equal(model.counts.high, 0);
});

test('B6 frozen v135 keeps source identity findings alongside supported meaning', () => {
  const ctx = identityFixture(); ctx.reportAudit.protocol_contract.version = 'target-rules-v1.3.5';
  const model = review.build(ctx);
  assert.equal(model.issues.length, 1);
  assert.equal(model.issues[0].sourceIdentityIssues.length, 1);
  assert.equal(model.counts.high, 0);
});

test('B6 ranking classification errors stay findings with the actual B risk', () => {
  const ctx = identityFixture();ctx.reportAudit.protocol_contract.version = 'target-rules-v1.3.5';
  const item = ctx.reportAudit.items[0];item.local_results = [];
  item.results = [{execution_status: 'completed', verdict: 'issue', risk: 'low', reason: '主次分类错误',
    classification_checks: [{mention_id: 'rank', verdict: 'incorrect', reason: '实际为群体主次'}]}];
  const before = JSON.stringify(ctx), model = review.build(ctx);
  assert.equal(model.issues.length, 1);assert.equal(model.counts.low, 1);assert.equal(model.counts.high, 0);
  assert.match(model.issues[0].reasons.join('；'), /主次分类错误/);
  assert.equal(JSON.stringify(ctx), before);
});

test('B6 quantifier notices remain independent of ranking support', () => {
  const ctx = identityFixture();ctx.reportAudit.protocol_contract.version = 'target-rules-v1.3.5';
  const item = ctx.reportAudit.items[0];item.local_results = [];
  item.quantifier_mentions = [{text: '很多', range_rule_state: 'rule_not_covered'}];
  const model = review.build(ctx);
  assert.equal(model.issues.length, 1);assert.match(model.issues[0].reasons.join('；'), /范围规则未覆盖/);
  assert.equal(model.counts.high, 0);
});
