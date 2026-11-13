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
