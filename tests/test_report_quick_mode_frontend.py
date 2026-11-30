"""Executable frontend request contracts; visual acceptance uses the isolated app browser."""
from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / 'static/index.html').read_text(encoding='utf-8')
SOURCES = (ROOT / 'static/js/features/report-sources.js').read_text(encoding='utf-8')
REPORT = (ROOT / 'static/js/features/report.js').read_text(encoding='utf-8')


class QuickReportFrontendTests(unittest.TestCase):
    def test_replaced_late_style_picker_with_three_early_modes(self):
        self.assertNotIn('id="report-style-picker"', HTML)
        self.assertEqual(re.findall(r'data-entry-focus="(\w+)"', HTML), ['quick','insight','statistics'])
        self.assertNotIn('id="report-export-scope"', HTML)
        self.assertEqual(re.findall(r'data-export-format-trigger="(\w+)"', HTML), ['pdf','word','md','feishu'])
        self.assertEqual(HTML.count('data-export-scope="evidence"'), 4)
        self.assertEqual(HTML.count('data-export-scope="body"'), 4)
        self.assertNotIn('evidence_catalog', SOURCES)


    def test_all_new_dialog_elements_exist_before_feature_scripts(self):
        ids = []
        class Parser(HTMLParser):
            def handle_starttag(self, tag, attrs):
                value = dict(attrs).get('id')
                if value: ids.append(value)
        Parser().feed(HTML)
        for node_id in set(re.findall(r"\$\('([^']+)'\)", SOURCES)):
            self.assertEqual(ids.count(node_id), 1, node_id)
            self.assertLess(HTML.index('id="'+node_id+'"'), HTML.index('/static/js/features/report-sources.js'))
        self.assertEqual(len(ids), len(set(ids)), 'duplicate ids break dialog and source routing')


    def test_export_and_sources_use_selected_snapshot(self):
        self.assertIn('activeVersionNumber(ctx)', SOURCES)
        self.assertIn("params.set('history_id',context.historyId)", SOURCES)
        self.assertIn('text.textContent = item.text', SOURCES)
        self.assertIn("target.searchParams.set('scope', scope === 'evidence' ? 'evidence' : 'body')", SOURCES)
        self.assertNotIn("new Blob([state.reportMd", REPORT)
        self.assertIn('reportExportUrl(`/api/export/${type}${history}/', REPORT)


    @unittest.skipUnless(shutil.which('node'), 'Node is required for executable frontend contracts')
    def test_explicit_export_scope_retains_login_and_frozen_version(self):
        script = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const report=fs.readFileSync(process.argv[1],'utf8'),quick=fs.readFileSync(process.argv[2],'utf8');
const calls=[],button={innerHTML:'Feishu',disabled:false},state={viewMode:'history',sessionReport:{},feishu:{configured:true,logged_in:false}};
const sandbox={state,window:{location:{origin:'http://localhost',href:''}},location:{pathname:'/'},URL,
 activeReportInteractionBusy:()=>false,activeReportId:()=> 'history-a',activeVersionNumber:()=>3,confirmComparisonValidationExport:()=>true,
 $:()=>button,showToast(){},showFeishuConfirmModal:async()=>true,showFeishuLink(){},
 navigator:{clipboard:{writeText:async()=>{}}},refreshFeishuStatus:async()=>{},
 fetch:async(url,options)=>{calls.push({url,method:options.method});return {ok:true,json:async()=>({url:'https://example.test/document'})};}};
vm.createContext(sandbox);
vm.runInContext(quick.slice(quick.indexOf('function reportExportUrl('),quick.indexOf('let reportSourceContext')),sandbox);
vm.runInContext(report.slice(report.indexOf('function downloadReportFile('),report.indexOf('// ── 飞书登录状态')),sandbox);
vm.runInContext(report.slice(report.indexOf('async function exportFeishu('),report.indexOf('function showFeishuLink(')),sandbox);
(async()=>{
for(const format of ['pdf','word','md'])for(const scope of ['body','evidence']) {
 sandbox.downloadReportFile(format,scope);
 const type=format==='md'?'markdown':format;
 assert.equal(sandbox.window.location.href,`/api/export/${type}-history/history-a?version=3&scope=${scope}`);
}
await sandbox.exportFeishu('evidence');assert.equal(calls.length,0);assert(sandbox.window.location.href.startsWith('/api/feishu/login?'));
state.feishu.logged_in=true;
await sandbox.exportFeishu('evidence');assert.deepEqual(calls,[{url:'/api/export/feishu-history/history-a?version=3&scope=evidence',method:'POST'}]);
console.log('All formats preserve explicit scope, selected version and Feishu login');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run([shutil.which('node'), '-e', script, str(ROOT/'static/js/features/report.js'), str(ROOT/'static/js/features/report-sources.js')], capture_output=True,text=True,encoding='utf-8',timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)


    @unittest.skipUnless(shutil.which('node'), 'Node is required for executable frontend contracts')
    def test_partial_metadata_is_retained_only_for_same_snapshot(self):
        script = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8');
const state={sessionId:'s',sessionReport:{}};
const sandbox={state,normalizeReportVersions:v=>v||[],toFiniteVersion:v=>v?Number(v):null,normalizeReportLlmUsage:v=>v};
vm.createContext(sandbox);vm.runInContext(source.slice(source.indexOf('function syncReportVersionMeta('),source.indexOf('function activeVersionNumber(')),sandbox);
const target={id:'s',versions:[],versionInstructions:{}};
const summary={source_questions:[{question_key:'2'}],report_engine:'postwrite-v1'};
sandbox.syncReportVersionMeta(target,{version:2,selected_version:2,report_mode:'quick',report_status:'partial',input_snapshot:summary});
sandbox.syncReportVersionMeta(target,{versions:[{version:2,report_style:'full',report_mode:'quick',report_status:'partial'}],selected_version:2});
assert.equal(target.inputSnapshot,summary);assert.equal(target.reportStatus,'partial');
sandbox.syncReportVersionMeta(target,{version:1,selected_version:1,report_mode:'quick'});
assert.equal(target.inputSnapshot,null,'a different version must not borrow current sources');
target.id='another-history';sandbox.syncReportVersionMeta(target,{version:1,selected_version:1});assert.equal(target.inputSnapshot,null);
console.log('Snapshot metadata and source isolation passed');
"""
        result = subprocess.run([shutil.which('node'), '-e', script, str(ROOT/'static/js/features/report.js')], capture_output=True,text=True,encoding='utf-8',timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)


    @unittest.skipUnless(shutil.which('node'), 'Node is required for executable frontend contracts')
    def test_export_hover_then_click_keeps_scope_menu_open(self):
        script = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8'),nodes=new Map();
function node(){return {events:{},dataset:{},attributes:{},classList:{toggle(){},add(){},remove(){}},addEventListener(name,fn){this.events[name]=fn;},setAttribute(name,value){this.attributes[name]=value;},getAttribute(name){return this.attributes[name];}};}
const trigger=node();trigger.dataset.exportFormatTrigger='pdf';trigger.closest=selector=>selector==='[data-export-format-trigger]'?trigger:null;
const submenu={hidden:true,querySelector(){return {focus(){}};}};
const group=node();group.dataset.exportFormat='pdf';group.querySelector=selector=>selector==='[data-export-format-trigger]'?trigger:submenu;
const sandbox={document:{querySelectorAll:()=>[group],addEventListener(){}},$:id=>{if(!nodes.has(id))nodes.set(id,node());return nodes.get(id);},setComparisonValidationModalOpen(){},setReportLlmPopoverOpen(){},setReportVersionMenuOpen(){}};
vm.createContext(sandbox);vm.runInContext(source.slice(source.indexOf('function setReportExportFormat('),source.indexOf("$('btn-qa-send').addEventListener")),sandbox);
group.events.pointerenter({pointerType:'mouse'});
assert.equal(submenu.hidden,false);
nodes.get('export-dropdown-menu').events.click({target:trigger,stopPropagation(){}});
assert.equal(submenu.hidden,false,'click after hover must not toggle the submenu closed');
assert.equal(trigger.attributes['aria-expanded'],'true');
sandbox.closeReportExportMenu();assert.equal(submenu.hidden,true);
nodes.get('export-dropdown-menu').events.click({target:trigger,stopPropagation(){}});
assert.equal(submenu.hidden,false,'click without hover also opens submenu');
console.log('Hover then click, close, and click-only export sequences passed');
"""
        result = subprocess.run([shutil.which('node'), '-e', script, str(ROOT/'static/js/features/report.js')], capture_output=True,text=True,encoding='utf-8',timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)


    @unittest.skipUnless(shutil.which('node'), 'Node is required for executable frontend contracts')
    def test_availability_does_not_silently_change_user_mode(self):
        script = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8');
const elements=new Map();let response={quick_enabled:true};
const state={sessionId:'a',reportMode:'quick',reportStyleSelection:{}};
const sandbox={state,URL,URLSearchParams,console,window:{location:{origin:'http://localhost'}},document:{querySelectorAll:()=>[]},
 $:id=>{if(!elements.has(id))elements.set(id,{addEventListener(){}});return elements.get(id);},
 fetch:async()=>({ok:true,json:async()=>response}),renderSurveyFocus(){}};
vm.createContext(sandbox);vm.runInContext(source.slice(source.indexOf('let reportStyleRequestSerial'),source.indexOf('const surveyEntry')),sandbox);
(async()=>{await sandbox.loadReportStyleOptions();assert.equal(state.reportStyleSelection.enabled,true);
response={quick_enabled:false};await sandbox.loadReportStyleOptions();assert.equal(state.reportStyleSelection.enabled,false);assert.equal(state.reportMode,'quick');assert.equal(sandbox.selectedReportStyle(),'full');
console.log('Availability and version-scoped exports passed');})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run([shutil.which('node'), '-e', script, str(ROOT/'static/js/features/survey-entry.js')], capture_output=True,text=True,encoding='utf-8',timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
