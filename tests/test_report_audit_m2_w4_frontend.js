const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(require.resolve('../static/js/features/settings.js'),'utf8');
function code(name) {
  const start=new RegExp('^function '+name+'\\(','m').exec(source);assert.ok(start,name+' must exist');
  const end=/^}/m.exec(source.slice(start.index));return source.slice(start.index,start.index+end.index+1);
}
test('PAUSE-05 frontend requires an explicit reason and sends the saved CAS version',()=>{
  const env={};vm.createContext(env);vm.runInContext(code('auditPauseRequest'),env);
  const value=env.auditPauseRequest({paused:false,change_version:7},true,'  合成原因  ');
  assert.equal(value.paused,true);assert.equal(value.expected_version,7);assert.equal(value.reason,'合成原因');
  assert.throws(()=>env.auditPauseRequest({change_version:7},true,''));
  assert.throws(()=>env.auditPauseRequest({change_version:-1},false,'恢复'));
});
test('pause UI distinguishes in-flight calls, first writing and future audit dispatch',()=>{
  const env={esc:v=>String(v).replaceAll('<','&lt;').replaceAll('>','&gt;')};vm.createContext(env);
  vm.runInContext(code('auditPauseMarkup'),env);
  const html=env.auditPauseMarkup({paused:true,change_version:4,reason:'<合成>',operator:{owner_name:'管理员'},changed_at:'2026-11-18T12:00:00+08:00'});
  assert.match(html,/在途请求/);assert.match(html,/正文写作/);assert.match(html,/恢复/);
  assert.match(html,/&lt;合成&gt;/);assert.doesNotMatch(html,/<合成>/);
  assert.match(html,/4/);
});
test('settings loads the admin-only saved state without persisting page-load defaults',()=>{
  assert.match(source,/\/api\/report-audit-control/);
  const start=source.indexOf('async function loadAuditPauseControl(');assert.ok(start>=0);
  const end=/^}/m.exec(source.slice(start));const body=source.slice(start,start+end.index+1);
  assert.doesNotMatch(body,/method:\s*['"](?:PATCH|POST)['"]/);
  assert.match(body,/403/);
});
