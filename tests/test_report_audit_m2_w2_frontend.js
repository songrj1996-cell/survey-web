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
function harness(protocol) {
  const ctx = {id:'h',title:'旧名',reportMd:'# 旧名\n\n正文。',selectedVersion:1,
    versions:[{version:1,title:'旧名'}],reportAudit:protocol ? {protocol,job_id:'frozen-job',revision:2} : null};
  const state = {sessionId:'s',sessionReport:{},historyReport:ctx,viewMode:'history',historyId:'h',reportMd:ctx.reportMd};
  const env = {state,reportTitleFromMarkdown:md=>/^# (.*)/.exec(md)?.[1] || '',
    replaceReportTitleInMarkdown:(md,title)=>md.replace(/^# .*/, '# '+title),activeReportCtx:()=>ctx,
    saveActiveReportUi(){},renderReportWorkspace(md){assert.equal(md,ctx.reportMd);}};
  vm.createContext(env);
  // Parent failure is an explicit behavior assertion rather than ReferenceError.
  for (const name of ['hasFixedAuditBody','renamedReportBody','applyRenamedReport']) vm.runInContext(code(name),env);
  return {ctx,state,env};
}
test('RENAME-01 frontend preserves fixed body and audit binding while updating names',()=>{
  for(const protocol of ['postwrite-target-v1.2','postwrite-target-v1.3']) {
    const {ctx,state,env}=harness(protocol), before=JSON.stringify(ctx.reportAudit),body=ctx.reportMd;
    env.applyRenamedReport({id:'h',title:'新名',report_md:body});
    assert.equal(ctx.reportMd,body);assert.equal(state.reportMd,body);assert.equal(ctx.title,'新名');
    assert.equal(ctx.versions[0].title,'新名');assert.equal(JSON.stringify(ctx.reportAudit),before);
  }
});
test('RENAME-02 frontend keeps ordinary report H1 renaming',()=>{
  const {ctx,env}=harness(null);env.applyRenamedReport({id:'h',title:'新名'});
  assert.equal(ctx.reportMd,'# 新名\n\n正文。');
});
test('RENAME-03 UI contains fixed-body explanation and selected-version name',()=>{
  assert.match(source,/名称已更新，固定正文及导出正文中的标题仍为原名/);
  assert.match(source,/title\.textContent = `核验审阅[^\n]+ctx\.title/);
});
module.exports={code};
