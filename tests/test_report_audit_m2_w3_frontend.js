const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../static/js/features/report.js'), 'utf8');
function code(name) {
  const start = new RegExp('^function ' + name + '\\(', 'm').exec(source);
  assert.ok(start, name + ' must exist');
  const end = /^}/m.exec(source.slice(start.index));
  return source.slice(start.index, start.index + end.index + 1);
}
function context() {
  const original = {protocol:'postwrite-target-v1.2',job_id:'old-job',version:1,body_hash:'fixed',revision:100,items:[]};
  const revised = {protocol:'postwrite-target-v1.3',job_id:'new-job',version:1,body_hash:'fixed',audit_revision_id:'revision-id',revision:1,items:[]};
  return {reportMd:'# 原文\n\nR2认为操作清楚。',reportAudit:original,selectedVersion:1,
    auditRevisionData:{history_id:'history',version:1,source_job_id:'old-job',original_audit:original,
      active_revision_id:'revision-id',can_create:true,target_rule_version:'target-rules-v1.3.5',
      source_items:{'old-platform-id':{id:'old-platform-id',original:'R2认为操作清楚。',item_id:'C1',required_source_refs:['q1/r2']}},
      revisions:[{id:'revision-id',reason:'平台缺陷修订',audit:revised}]}};
}
test('REVISION-01 selecting a fresh revision never inherits the old job counter, body or ledger',()=>{
  const ctx=context(),body=ctx.reportMd;
  const env={renderPostwriteAudit(){},activeReportCtx:()=>ctx,targetAuditObservation:{source:null,key:''}};
  vm.createContext(env);vm.runInContext(code('selectAuditRevision'),env);
  assert.equal(env.selectAuditRevision(ctx,'revision-id'),true);
  assert.equal(ctx.reportAudit.job_id,'new-job');assert.equal(ctx.reportAudit.revision,1);
  assert.equal(ctx.reportMd,body);assert.equal(ctx.auditRevisionData.original_audit.job_id,'old-job');
  assert.equal(env.selectAuditRevision(ctx,'original'),true);assert.equal(ctx.reportAudit.job_id,'old-job');
  assert.equal(env.selectAuditRevision(ctx,'unknown'),false);
});
test('REVISION-03 supplement requests carry per-old-item additive plans and no replacement evidence',()=>{
  const ctx=context(),env={};vm.createContext(env);vm.runInContext(code('auditRevisionRequest'),env);
  const request=env.auditRevisionRequest(ctx,{defect_id:'DEFECT',reason:'补缺字段',registration_mode:'supplement_fields',affected_item_ids:['old-platform-id']});
  assert.equal(request.changes.length,4);
  for(const change of request.changes) {
    assert.equal(change.source_item_id,'old-platform-id');assert.equal(change.new_value.state,'awaiting_C');
    assert.ok(['numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions'].includes(change.field));
  }
  assert.equal(request.history_id,'history');assert.equal(request.version,1);
  assert.throws(()=>env.auditRevisionRequest(ctx,{defect_id:'',reason:'x',registration_mode:'reuse',affected_item_ids:['old-platform-id']}));
  assert.throws(()=>env.auditRevisionRequest(ctx,{defect_id:'D',reason:'x',registration_mode:'reuse',affected_item_ids:['unknown']}));
});
test('REVISION-02 ordinary users cannot submit from the frontend capability state',()=>{
  const ctx=context();ctx.auditRevisionData.can_create=false;
  const env={};vm.createContext(env);vm.runInContext(code('auditRevisionRequest'),env);
  assert.throws(()=>env.auditRevisionRequest(ctx,{defect_id:'D',reason:'x',registration_mode:'reuse',affected_item_ids:['old-platform-id']}));
});
test('revision-aware decoration keys include the immutable job and revision identities',()=>{
  const review=fs.readFileSync(require.resolve('../static/js/features/report-postwrite-review.js'),'utf8');
  assert.match(review,/decorationKey/);assert.match(review,/audit_revision_id/);
  assert.match(source,/平台缺陷修订/);assert.match(source,/查看原核验/);
});
