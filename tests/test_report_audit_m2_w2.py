"""RENAME-01/02/03 exercise real title writes, frozen binding and downloads."""
from copy import deepcopy
import hashlib
import json
import multiprocessing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from app.core import config, security
from app.services import report_history as history, report_versions as versions, report_audit_jobs as jobs
from app.services import export_download, export_history
from app.services.report_postwrite_inputs import fingerprint
from app.storage import history as history_storage
from app.storage.report_audit_jobs import JobStore
from tests import test_report_audit_m1_b3 as b3


BODY='# 原报告\n\nR2认为操作体验清楚。'


def reload_binding(history_path, jobs_path, job_id, result_path):
    """Actual spawned process; no mocked binding validator."""
    record=JobStore(jobs_path).read(job_id)
    with patch.object(config,'FEISHU_LOGIN_REQUIRED',False),patch.object(security,'FEISHU_LOGIN_REQUIRED',False):
        version=history.require_target_audit_binding(record,None,history_loader=lambda:json.loads(Path(history_path).read_text('utf-8')))
    Path(result_path).write_text(json.dumps({'body':version['report_md'],'title':version['title'],'job_id':record['id']}),encoding='utf-8')


class W2Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        b3.ItemAcceptanceTests.setUp(self)
        self.addCleanup(patch.stopall)
        patch.object(security,'FEISHU_LOGIN_REQUIRED',False).start()
        self.history_path=self.store.root.parent/'history.json'
        patch.object(history_storage,'HISTORY_FILE',str(self.history_path)).start()

    def fixture(self,protocol='postwrite-target-v1.3'):
        frozen=b3.frozen() if protocol.endswith('v1.3') else b3.frozen_fixture()
        snapshot={'version':1,'title':'原报告','report_md':BODY,'input_snapshot':frozen,'report_mode':'insight',
            'report_audit':{'protocol':protocol},'report_status':'partial','created_at':'2026-11-18T12:00:00+08:00'}
        job=jobs.create_job(snapshot,history_id='synthetic-rename',login=None,prompts={'registration':'C','supplement':'A','verifier':'B'},
            writer_state={'draft':BODY,'calls':[]},store=self.store)
        snapshot['report_audit']['job_id']=job['id']
        entry={'id':'synthetic-rename','mode':'standard','owner_key':'local:anonymous'}
        versions.append_report_version(entry,snapshot)
        history_storage._save_history([entry])
        return entry,job

    def rename(self,title='新名称',session=None):
        if session is None:
            with patch.object(history,'get_session',side_effect=HTTPException(404,'expired')):
                return history._update_history_title_by_id('synthetic-rename',title,None)
        with patch.object(history,'get_session',return_value=session),patch.object(history,'save_session') as saved:
            result=history._update_history_title_by_id('synthetic-rename',title,None)
            self.assertEqual(saved.call_count,1)
            return result

    def assert_binding(self,job):
        try:return history.require_target_audit_binding(job,None)
        except HTTPException as exc:self.fail('重命名后固定核验必须仍可读取，不得409：'+str(exc.detail))

    def test_RENAME_01_target_body_binding_job_and_session_stay_fixed(self):
        for protocol in ('postwrite-target-v1.2','postwrite-target-v1.3'):
            with self.subTest(protocol=protocol):
                entry,job=self.fixture(protocol);live=deepcopy(entry)
                before=self.store.path(job['id']).read_bytes();self.assert_binding(job)
                result=self.rename(session=live)
                self.assertEqual(result['report_md'],BODY)
                for source in (history_storage._load_history()[0],live):
                    selected=versions.resolve_report_version(source,1)
                    self.assertEqual(selected['title'],'新名称');self.assertEqual(selected['report_md'],BODY)
                    self.assertEqual(fingerprint(selected['input_snapshot']),fingerprint(job['frozen']))
                    self.assertEqual(selected['report_audit']['job_id'],job['id'])
                self.assert_binding(job);self.assertEqual(self.store.path(job['id']).read_bytes(),before)

    def test_RENAME_01_real_process_reload_keeps_binding_and_selected_name(self):
        entry,job=self.fixture();self.rename()
        output=self.store.root.parent/'reloaded.json'
        process=multiprocessing.get_context('spawn').Process(target=reload_binding,
            args=(str(self.history_path),str(self.store.root),job['id'],str(output)))
        process.start();process.join(30);self.assertEqual(process.exitcode,0)
        reloaded=json.loads(output.read_text('utf-8'))
        self.assertEqual(reloaded,{'body':BODY,'title':'新名称','job_id':job['id']})

    def test_RENAME_02_mixed_target_and_quick_versions_follow_their_own_rules(self):
        for active in (1,2):
            with self.subTest(active=active):
                entry,job=self.fixture()
                versions.append_report_version(entry,{'title':'快报旧名','report_md':'# 快报旧名\n\n快报正文。','report_mode':'quick'},kind='regenerate',base_version=1)
                entry['active_report_version']=active;versions.sync_active_report_version(entry)
                history._rename_report_source(entry,'统一名称')
                self.assertEqual(versions.resolve_report_version(entry,1)['report_md'],BODY)
                self.assertEqual(versions.resolve_report_version(entry,2)['report_md'],'# 统一名称\n\n快报正文。')
                self.assertEqual(entry['report_md'],BODY if active==1 else '# 统一名称\n\n快报正文。')
                self.assertTrue(all(v['title']=='统一名称' for v in entry['report_versions']))

    async def test_RENAME_03_history_filename_new_session_filename_old_bodies_equal(self):
        entry,job=self.fixture();live=deepcopy(entry);self.rename(session=live)
        with patch.object(export_download,'get_session',return_value=live):
            session_body,session_name,_=await export_download.prepare_markdown_download(entry['id'],1)
        history_body,history_name,_=await export_history.prepare_markdown_history_download(entry['id'],None,1)
        self.assertEqual(history_name,'新名称');self.assertEqual(session_name,'原报告')
        self.assertEqual(history_body,session_body);self.assertIn('# 原报告',history_body.decode('utf-8'))
        self.assert_binding(job)

    def test_target_binding_without_protocol_still_protects_body(self):
        source={'mode':'comment','title':'原报告','report_md':BODY,'report_audit':{'job_id':'a'*32}}
        history._rename_report_source(source,'新名称')
        self.assertEqual(source['report_md'],BODY);self.assertEqual(source['title'],'新名称')

    def test_plain_legacy_rename_and_sanitization_keep_original_behavior(self):
        source={'mode':'standard','title':'原报告','report_md':BODY}
        clean=history._sanitize_report_title('  新/名:\\*?"<>|\t ')
        self.assertEqual(clean,'新_名________')
        history._rename_report_source(source,clean)
        self.assertEqual(source['report_md'],'# '+clean+'\n\nR2认为操作体验清楚。')

    async def test_completed_results_and_running_lease_are_never_renamed(self):
        import uuid
        from tests.test_report_audit_m1_b5 import response
        entry,job=self.fixture()
        async def collect(messages,**kwargs):
            event=kwargs['on_attempt_event'];call=uuid.uuid4().hex
            await event({'status':'started','call_id':call,'protocol':'messages'})
            await event({'status':'completed','call_id':call,'protocol':'messages','finish_reason':'end_turn','usage_complete':True,
                'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
            content=messages[1]['content'];payload=json.loads(''.join(p['text'] for p in content) if isinstance(content,list) else content)
            value={'results':[response(t,t['task_snapshot_hash']) for t in payload['tasks']]} if 'tasks' in payload else b3.receipt(BODY)
            return json.dumps(value,ensure_ascii=False),kwargs['models'][0]
        await jobs.run_job(job['id'],store=self.store,collect=collect,get_key=lambda _:'synthetic')
        completed=self.store.read(job['id'])
        self.assertTrue(any(t.get('result',{}).get('verdict')=='supported' for t in completed['tasks'].values()))
        job=jobs._mutate(self.store,job['id'],lambda r:r.update(lease={'token':'frozen','expires_at':9999999999},state='running'))[0]
        before=hashlib.sha256(self.store.path(job['id']).read_bytes()).hexdigest()
        self.rename();self.assert_binding(job)
        self.assertEqual(hashlib.sha256(self.store.path(job['id']).read_bytes()).hexdigest(),before)

    def test_RENAME_01_continue_entry_uses_the_real_binding_without_a_model_call(self):
        from app.schemas.report_audit import AuditActionRequest
        entry,job=self.fixture();self.rename()
        with patch.object(jobs,'_require_binding',history.require_target_audit_binding), \
                patch.object(jobs,'require_background_llm_api_key',return_value='synthetic'):
            try:
                jobs.stop_job(job['id'],None,store=self.store)
                current=self.store.read(job['id'])
                view=jobs.continue_job(job['id'],None,AuditActionRequest(version=1,idempotency_key='rename-resume',expected_revision=current['revision']),store=self.store)
            except HTTPException as exc:self.fail('重命名后的真实继续入口不得409：'+str(exc.detail))
        self.assertEqual(view['status'],'queued')
        saved=self.store.read(job['id']);self.assertEqual(saved['body'],BODY)
        self.assertEqual(saved['ledger'],[]);self.assertEqual(saved['calls'],[])


def write_browser_fixture(destination):
    import re
    from scripts.run_report_audit_offline_tests import ensure_offline_environment
    destination=Path(destination).resolve();guard=ensure_offline_environment()
    if not destination.is_relative_to(guard.root):raise ValueError('isolated browser directory required')
    destination.mkdir(parents=True,exist_ok=True)
    source=(Path(__file__).resolve().parents[1]/'static/js/features/report.js').read_text('utf-8')
    names=('hasFixedAuditBody','renamedReportBody','applyRenamedReport','renderReportWorkspace','renderPostwriteAudit')
    functions='\n'.join(re.search(r'^function '+name+r'\(.*?^}',source,re.M|re.S).group() for name in names)
    stubs='showReportPanelPreservingProgress goStep renderComparisonValidation saveActiveReportUi applyQAAvailability updateReportContextSwitch updateReportVersionUi renderReportLlmUsage applyCoreHighlight applyPostwritePlayerCases removeLegacyStatsChartPayloads enhanceReportTables renderQuickReportNavigation buildTOC switchReportTab renderReportBreadcrumb updateQaBadge observeTargetAudit setPostwriteReviewOpen decorateTargetAudit'.split()
    script='\n'.join('function '+name+'(){}' for name in stubs)+r'''
      const $=id=>document.getElementById(id), original='# 原报告\n\n完整原文。';
      const ctx={id:'h',title:'原报告',reportMd:original,selectedVersion:1,versions:[{version:1,title:'原报告'}],
        reportAudit:{protocol:'postwrite-target-v1.3',job_id:'fixed-job',revision:3,body_hash:'fixed-hash',status:'running'}};
      const state={sessionId:'s',sessionReport:{},historyReport:ctx,viewMode:'history',historyId:'h'};
      const activeReportCtx=()=>ctx,activeVersionNumber=()=>1,activeReportId=()=>ctx.id,normalizeQAMessages=()=>[];
      const reportTitleFromMarkdown=md=>/^# (.*)/.exec(md)?.[1]||'',reportInteractionBusy=()=>false;
      const replaceReportTitleInMarkdown=(md,title)=>md.replace(/^# .*/,'# '+title),prepareReportMarkdownForPreview=md=>md;
      const renderMarkdown=md=>md.split('\n\n').map(p=>p.startsWith('# ')?'<h1>'+p.slice(2)+'</h1>':'<p>'+p+'</p>').join('');
      const checks=[],check=(ok,name)=>{if(!ok)throw Error(name);checks.push(name)};
      try {
        renderReportWorkspace(original);
        const proof=JSON.stringify(ctx.reportAudit);
        applyRenamedReport({id:'h',title:'新名称',report_md:original});
        check(ctx.reportMd===original&&state.reportMd===original,'frozen and export markdown unchanged');
        check(document.querySelector('#report-content h1').textContent==='原报告','actual workspace H1 stays old');
        check($('report-title-display').textContent==='新名称','workspace title updated');
        check($('postwrite-review-title').textContent.includes('新名称'),'review name follows selected version');
        check(document.querySelector('.report-title-freeze-notice').textContent.includes('固定正文及导出正文中的标题仍为原名'),'persistent explanation displayed');
        check(JSON.stringify(ctx.reportAudit)===proof,'job version and audit revision unchanged');
        renderReportWorkspace(ctx.reportMd);
        check(document.querySelectorAll('.report-title-freeze-notice').length===1,'rerender does not duplicate explanation');
        ctx.reportAudit=null;applyRenamedReport({id:'h',title:'普通名称'});
        check(ctx.reportMd.startsWith('# 普通名称'),'ordinary report retains H1 rename');
        check(!document.querySelector('.report-title-freeze-notice'),'ordinary report removes fixed-title explanation');
        window.M2_DOM_RESULT={passed:true,checks};
      }catch(error){window.M2_DOM_RESULT={passed:false,checks,error:String(error),stack:error.stack}}
      $('status').textContent=JSON.stringify(window.M2_DOM_RESULT);
    '''
    html='<!doctype html><meta charset="utf-8"><title>M2重命名合成验收</title><div class="report-title-row"><span id="report-title-display"></span><button id="btn-report-rename">重命名</button></div><pre id="status"></pre><div id="postwrite-review-title"></div><div id="report-audit-live-status"></div><div id="report-content"></div><div id="qa-messages"></div><section id="report-postwrite-audit"></section>'
    (destination/'index.html').write_text(html+'<script>'+functions+script+'</script>',encoding='utf-8')
    (destination/'source-sha256.json').write_text(json.dumps({'static/js/features/report.js':hashlib.sha256(source.encode()).hexdigest()}),encoding='utf-8')
    return {'path':str(destination/'index.html'),'real_model_calls':0}
