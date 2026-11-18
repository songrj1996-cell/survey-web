"""N3 protects two existing guards; parent code should pass identical tests."""
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from app.core import security
from app.services import report_audit_jobs as jobs, report_history as history, report_versions as versions
from app.services.report_audit_revisions import validate_difference_plan
from app.services.report_postwrite_inputs import fingerprint
from app.storage import history as history_storage
from app.storage.report_audit_revisions import AuditRevisionStore
from tests import test_report_audit_m1_b3 as b3, test_report_audit_m2_w3 as w3


BODY='# 合成原报告\n\nR2认为操作体验清楚。'
PROTOCOLS=('postwrite-target-v1.2','postwrite-target-v1.3')


class PendingRenameTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        b3.ItemAcceptanceTests.setUp(self)
        self.history_path=self.store.root.parent/'history.json'
        for obj,key,value in ((security,'FEISHU_LOGIN_REQUIRED',False),(history_storage,'HISTORY_FILE',str(self.history_path))):
            switch=patch.object(obj,key,value);switch.start();self.addCleanup(switch.stop)

    def pending(self,protocol):
        frozen=b3.frozen() if protocol==PROTOCOLS[1] else b3.frozen_fixture()
        audit={'protocol':protocol,'status':'registration_pending','body_hash':fingerprint(BODY),
            'writer_run_id':'a'*32,'target_prompts':{'registration':'合成C','supplement':'合成冻结A','verifier':'合成B'},
            'reason':'正文已保存，等待挂载'}
        snapshot={'version':1,'title':'合成原报告','report_md':BODY,'input_snapshot':frozen,'report_mode':'insight',
            'report_audit':audit,'report_status':'partial'}
        entry={'id':'synthetic-n3-rename','mode':'standard','owner_key':'local:anonymous'}
        versions.append_report_version(entry,snapshot);history_storage._save_history([entry])
        self.assertNotIn('job_id',versions.resolve_report_version(entry,1)['report_audit'])
        return entry,snapshot

    def rename(self,entry):
        live=deepcopy(entry)
        with patch.object(history,'get_session',return_value=live),patch.object(history,'save_session') as saved:
            result=history._update_history_title_by_id(entry['id'],'合成新名称',None)
        saved.assert_called_once_with(entry['id'],live)
        return result,live

    def assert_pending(self,source,snapshot):
        selected=versions.resolve_report_version(source,1)
        self.assertEqual(selected['title'],'合成新名称')
        self.assertEqual(selected['report_md'],BODY)
        self.assertEqual(source['report_md'],BODY)
        self.assertEqual(fingerprint(selected['report_md']),snapshot['report_audit']['body_hash'])
        self.assertEqual(selected['input_snapshot'],snapshot['input_snapshot'])
        self.assertEqual(selected['report_audit'],snapshot['report_audit'])
        self.assertNotIn('job_id',selected['report_audit'])

    def test_N3_pending_protocol_without_job_preserves_history_and_session_body(self):
        self.assertEqual(list(self.store.records()),[])
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                entry,snapshot=self.pending(protocol);result,live=self.rename(entry)
                self.assertEqual(result['title'],'合成新名称');self.assertEqual(result['report_md'],BODY)
                self.assert_pending(history_storage._load_history()[0],snapshot)
                self.assert_pending(live,snapshot)
                self.assertEqual(list(self.store.records()),[],'重命名不能提前创建核验任务')

    def test_N3_flat_protocol_without_job_preserves_body(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                source={'mode':'comment','title':'合成原报告','report_md':BODY,
                    'report_audit':{'protocol':protocol,'status':'registration_pending','body_hash':fingerprint(BODY)}}
                audit=deepcopy(source['report_audit']);history._rename_report_source(source,'合成新名称')
                self.assertEqual(source['title'],'合成新名称');self.assertEqual(source['report_md'],BODY)
                self.assertEqual(source['report_audit'],audit);self.assertNotIn('job_id',source['report_audit'])

    async def test_N3_pending_rename_can_later_create_publish_and_bind_original_job(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                entry,snapshot=self.pending(protocol);self.rename(entry)
                selected=versions.resolve_report_version(history_storage._load_history()[0],1)
                self.assert_pending(history_storage._load_history()[0],snapshot)
                before=len(list(self.store.records()))
                job=jobs.create_job(selected,history_id=entry['id'],login=None,prompts=snapshot['report_audit']['target_prompts'],
                    writer_state={'draft':BODY,'calls':[]},store=self.store)
                self.assertEqual(len(list(self.store.records())),before+1)
                self.assertEqual(job['body'],BODY);self.assertEqual(job['frozen'],snapshot['input_snapshot'])
                self.assertEqual(job['body_hash'],snapshot['report_audit']['body_hash'])
                self.assertEqual(history.require_target_audit_binding(job,None)['report_md'],BODY)
                await history.publish_target_audit_job(job)
                bound=history.require_target_audit_binding(job,None)
                self.assertEqual(bound['report_audit']['job_id'],job['id']);self.assertEqual(bound['report_md'],BODY)
                self.assertEqual(bound['title'],'合成新名称')
                self.assertEqual(job['calls'],[]);self.assertEqual(job['ledger'],[])


class SupplementGuardTests(unittest.IsolatedAsyncioTestCase):
    setUp=w3.W3Tests.setUp
    source=w3.W3Tests.source
    service=w3.W3Tests.service
    request=w3.W3Tests.request
    create=w3.W3Tests.create

    def test_N3_difference_plan_rejects_each_nonempty_classification_but_allows_missing_null_empty(self):
        # Unit boundary: the guard treats saved classification records as opaque;
        # this fixture does not claim to be four fully validated C deliveries.
        for field in ('numeric_mentions','quantifier_mentions','identity_mentions','ranking_mentions'):
            existing=[{'mention_id':'saved-'+field,'text':'合成已保存登记'}]
            for state in ('nonempty','missing','null','empty'):
                with self.subTest(field=field,state=state):
                    item={} if state=='missing' else {field:{'nonempty':existing,'null':None,'empty':[]}[state]}
                    item['item_id']='C1'
                    source={'items':{'item':item}};before=deepcopy(source)
                    plan=[{'source_item_id':'item','field':field,'old_value':deepcopy(item.get(field)),
                        'new_value':{'state':'awaiting_C'},'reason':'合成新字段补登记'}]
                    if state=='nonempty':
                        with self.assertRaisesRegex(ValueError,'补字段修订不得替换已有非空分类或来源'):
                            validate_difference_plan(source,'supplement_fields',plan)
                    else:self.assertEqual(validate_difference_plan(source,'supplement_fields',plan),plan)
                    self.assertEqual(source,before)

    async def test_N3_native_revision_rejects_existing_identity_without_any_persisted_change(self):
        source=await self.source();key=next(iter(source['items']));item=source['items'][key]
        self.assertTrue(item['identity_mentions'],'原生C回执必须已有非空身份分类')
        revisions=AuditRevisionStore();before_revisions=list(revisions.records())
        before_jobs={row['id']:self.store.path(row['id']).read_bytes() for row in self.store.records()}
        before_history=Path(history_storage.HISTORY_FILE).read_bytes()
        plan=[{'source_item_id':key,'field':'identity_mentions','old_value':deepcopy(item['identity_mentions']),
            'new_value':{'state':'awaiting_C'},'reason':'合成尝试替换已有分类，必须拒绝'}]
        request=self.request(source,'supplement_fields',plan)
        with self.assertRaisesRegex(ValueError,'补字段修订不得替换已有非空分类或来源'):
            self.create(source,request)
        self.assertEqual(list(revisions.records()),before_revisions)
        self.assertEqual({row['id']:self.store.path(row['id']).read_bytes() for row in self.store.records()},before_jobs)
        self.assertEqual(Path(history_storage.HISTORY_FILE).read_bytes(),before_history)
