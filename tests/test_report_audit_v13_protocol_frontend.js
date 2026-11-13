const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const review = require('../static/js/features/report-postwrite-review.js');
const V12 = 'postwrite-target-v1.2', V13 = 'postwrite-target-v1.3';

function fixture(protocol = V12) {
  const text = 'R002认为玩法有趣。', body = '# 合成报告\n\n' + text;
  return {reportMd: body, selectedVersion: 1, reportAudit: {protocol, body_hash: 'same', version: 1,
    job_id: 'synthetic', revision: 2, status: 'ended', registration_complete: true, items: [{
      id: 'item', original: text, importance: 'core', state: 'completed',
      locations: [{start: body.indexOf(text), end: body.length}], sources: [], source_records: [],
      results: [{execution_status: 'completed', verdict: 'issue', risk: 'low', reason: '合成问题', source_refs: []}]
    }]}};
}

function reportFunction(name) {
  const source = fs.readFileSync(require.resolve('../static/js/features/report.js'), 'utf8');
  const match = new RegExp('^(?:async )?function ' + name + '\\(', 'm').exec(source);
  assert.ok(match);
  const end = /^}/m.exec(source.slice(match.index));
  assert.ok(end);
  return source.slice(match.index, match.index + end.index + 1);
}

test('v1.2 review model is byte equivalent to retained fa7d57d implementation', () => {
  assert.ok(process.env.SURVEY_AUDIT_OFFLINE_ROOT, 'use the guarded runner');
  const folder = path.join(process.env.SURVEY_AUDIT_OFFLINE_ROOT, 'protocol-v13', 'baseline');
  const manifest = JSON.parse(fs.readFileSync(path.join(folder, 'manifest.json'), 'utf8'));
  const file = path.join(folder, 'report-postwrite-review.js');
  assert.equal(crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex'),
    manifest.source_sha256['static/js/features/report-postwrite-review.js']);
  const baseline = require(file);
  const ctx = fixture(), before = JSON.stringify(ctx);
  assert.equal(JSON.stringify(review.build(ctx)), JSON.stringify(baseline.build(ctx)));
  assert.equal(JSON.stringify(ctx), before);
});

test('v1.3 uses target review schema and preserves the same issues and locations', () => {
  const old = review.build(fixture(V12)), current = review.build(fixture(V13));
  assert.equal(current.issues.length, 1);
  assert.deepEqual(current.issues, old.issues);
  assert.equal(current.audit.protocol, V13);
  assert.deepEqual(current.issues[0].locations, old.issues[0].locations);
});

for (const protocol of [V12, V13]) {
  test(protocol + ' accepts only matching protocol/body/version/job attachments', () => {
    const ctx = fixture(protocol); ctx.reportAudit = {...ctx.reportAudit, status: 'registration_pending', job_id: undefined};
    const sandbox = vm.createContext({activeVersionNumber: () => 1, activeReportCtx: () => null});
    vm.runInContext(reportFunction('applyTargetAuditAttachment'), sandbox);
    const audit = fixture(protocol).reportAudit;
    const event = {type: 'report_audit_attached', version: 1, body_hash: 'same', report_audit: audit};
    for (const bad of [{...audit, protocol: protocol === V12 ? V13 : V12},
      {...audit, protocol: 'postwrite-target-unknown'}, {...audit, version: 2}, {...audit, body_hash: 'wrong'}]) {
      const before = JSON.stringify(ctx);
      assert.equal(sandbox.applyTargetAuditAttachment(ctx, {...event, report_audit: bad}), false);
      assert.equal(JSON.stringify(ctx), before);
    }
    assert.equal(sandbox.applyTargetAuditAttachment(ctx, event), true);
    assert.equal(ctx.reportAudit.protocol, protocol);
    assert.equal(ctx.reportMd, fixture(protocol).reportMd);
  });

  test(protocol + ' observation ignores cross protocol and stale events', () => {
    const ctx = fixture(protocol); ctx.reportAudit.status = 'running';
    const sources = []; let renders = 0;
    class EventSource {constructor(url) {this.url = url; sources.push(this);} close() {this.closed = true;}}
    const sandbox = vm.createContext({EventSource, state: {viewMode: 'history'},
      activeReportCtx: () => ctx, activeVersionNumber: () => 1, targetAuditObservation: {key: '', source: null},
      renderPostwriteAudit: () => renders++, $: () => null});
    vm.runInContext(reportFunction('observeTargetAudit'), sandbox);
    sandbox.observeTargetAudit(ctx);
    assert.equal(sources.length, 1);
    const emit = audit => sources[0].onmessage({data: JSON.stringify({type: 'audit_state', audit})});
    emit({...ctx.reportAudit, protocol: protocol === V12 ? V13 : V12, revision: 3});
    emit({...ctx.reportAudit, revision: 1});
    assert.equal(ctx.reportAudit.revision, 2); assert.equal(renders, 0);
    emit({...ctx.reportAudit, revision: 3});
    assert.equal(ctx.reportAudit.revision, 3); assert.equal(renders, 1);
  });
}

test('unknown protocol never opens a target observation connection', () => {
  const ctx = fixture('postwrite-target-unknown'); ctx.reportAudit.status = 'running';
  const sandbox = vm.createContext({state: {viewMode: 'history'}, activeVersionNumber: () => 1,
    targetAuditObservation: {key: '', source: null}, EventSource: class {constructor() {assert.fail('unknown protocol');}}});
  vm.runInContext(reportFunction('observeTargetAudit'), sandbox);
  sandbox.observeTargetAudit(ctx);
});
