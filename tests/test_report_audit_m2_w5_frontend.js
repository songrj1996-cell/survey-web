const test=require('node:test'),assert=require('node:assert/strict');
const review=require('../static/js/features/report-postwrite-review.js');
function fixture(word='多数') {
  const body=word+'玩家认可操作。';
  return {reportMd:body,reportAudit:{protocol:'postwrite-target-v1.3',protocol_contract:{version:'target-rules-v1.3.6'},
    audit_features:{range_enabled:false},status:'ended',registration_complete:true,
    items:[{id:'item',original:body,importance:'core',state:'completed',quantity:{scope_text:word},
      locations:[{start:0,end:body.length,offset_unit:'unicode_codepoints'}],
      results:[{task_id:'meaning',stage:'meaning',execution_status:'completed',verdict:'supported',risk:'none',reason:'指定原答支持原意'}],
      execution_details:[{task_id:'meaning',stage:'meaning',state:'completed'}],
      range_check:{state:'not_evaluated',reason:'feature_disabled',verdict:null},
      source_records:[{provenance:'report_internal_link',source_refs:['q1/r2']}],
      sources:[{ref:'q1/r2',player:'P00002',source_row:2,question_key:'1',question:{original:'操作感受'},original:'合成原答'}]}]}};
}
test('B16 disabled range is visibly unevaluated rather than genuine ambiguity or support',()=>{
  const model=review.build(fixture());assert.equal(model.rangeVersion,true);
  assert.ok(model.rangeNotices.some(row=>row.text.includes('范围核验未启用，仅核原意')));
  assert.equal(model.counts.uncertain,0);assert.equal(model.counts.not_evaluated,1);
  assert.equal(model.issues[0].risk,'not_evaluated');assert.equal(model.categoryCounts.feature_disabled,1);
});
test('B16 uncovered, material-missing, execution-incomplete and genuine ambiguity remain separate',()=>{
  const cases=[['rule_not_covered',{range_check:{state:'not_evaluated',reason:'rule_not_covered',verdict:null}},'范围规则未覆盖'],
    ['material_missing',{range_check:null,state:'unverifiable',results:[{execution_status:'unverifiable',reason:'指定原材料缺失'}]},'材料缺失无法核对'],
    ['execution_incomplete',{range_check:null,state:'interrupted',results:[],reason:'执行未完成'},'执行未完成'],
    ['uncertain',{range_check:null,results:[{execution_status:'completed',verdict:'uncertain',reason:'实际语义无法唯一判断'}]},'核验有歧义']];
  for(const [category,fields,title] of cases){
    const ctx=fixture(category==='rule_not_covered'?'超过一半':'多数');ctx.reportAudit.audit_features.range_enabled=true;Object.assign(ctx.reportAudit.items[0],fields);
    const model=review.build(ctx);assert.equal(model.rangeVersion,true);assert.equal(model.categoryCounts[category],1,category);
    assert.match(model.issues[0].title,new RegExp(title));
  }
});
test('unevaluated range cannot hide an independently established meaning or citation problem',()=>{
  const ctx=fixture();ctx.reportAudit.items[0].results=[{execution_status:'completed',verdict:'issue',risk:'high',reason:'原意相反',
    citation_issues:[{reason:'原引用错人',source_refs:['q1/r2']}]}];
  const model=review.build(ctx);assert.equal(model.rangeVersion,true);assert.equal(model.issues[0].risk,'high');
  assert.ok(model.issues[0].reasons.includes('原意相反'));assert.ok(model.issues[0].reasons.includes('原引用错人'));
  assert.equal(model.categoryCounts.feature_disabled,1);
});
test('bounded-material support is attached to its source nature, not every verdict',()=>{
  const ctx=fixture(),model=review.build(ctx);assert.equal(model.rangeVersion,true);
  assert.ok(model.issues[0].provenanceNotices.some(row=>row.kind==='report_internal_link'&&row.text.includes('限定材料支持')));
  ctx.reportAudit.items[0].source_records=[{provenance:'original_citation',source_refs:['q1/r2']}];
  const original=review.build(ctx);assert.ok(original.issues[0].provenanceNotices.every(row=>!row.text.includes('限定材料支持')));
});
test('old published review payloads retain their original presentation contract',()=>{
  const ctx=fixture();ctx.reportAudit.protocol_contract.version='target-rules-v1.3.5';delete ctx.reportAudit.audit_features;
  delete ctx.reportAudit.items[0].range_check;const model=review.build(ctx);
  assert.equal(model.rangeVersion,undefined);assert.equal(model.categoryCounts,undefined);assert.equal(model.issues.length,0);
});


test('disabled range keeps D3 delivery gaps and comparison non-evaluation explicit',()=>{
  const ctx=fixture();Object.assign(ctx.reportAudit.items[0],{gaps:[{detail:'D3完整比较集合尚未交齐'}],
    comparison_result:{state:'not_evaluated',reason:'feature_disabled',verdict:null}});
  const model=review.build(ctx);assert.equal(model.rangeVersion,true);
  assert.ok(model.issues[0].reasons.some(text=>text.includes('D3完整比较集合尚未交齐')));
  assert.ok(model.rangeNotices.some(row=>row.text.includes('尚未形成比较结论')));
});
