"""M2 review fixes: deterministic metadata audit and explicit Git baseline selection."""
import ast
from copy import deepcopy
import importlib
import json
from pathlib import Path
import re
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
PREFIX=Path('.verification/postwrite-target-offline/validation')


def load_runner_function(case,name):
    tree=ast.parse((ROOT/'scripts/run_report_audit_offline_tests.py').read_text('utf-8'))
    functions=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name==name]
    case.assertEqual(len(functions),1,'需要显式且可事后复现的证据基线选择')
    namespace={'re':re}
    exec(compile(ast.Module(body=functions,type_ignores=[]),'reviewed-runner-helper','exec'),namespace)
    return namespace[name]


class N2Tests(unittest.TestCase):
    def delivery(self):
        module=importlib.import_module('scripts.check_report_audit_m2_delivery')
        self.assertTrue(hasattr(module,'audit_evidence'),'证据对账必须是显式交付检查，不依赖本机文件的默认回归')
        return module

    def fixture(self,root):
        lines=[];records=[]
        for index in range(8):
            commit=f'{index+1:040x}';base=PREFIX/f'synthetic-{index}'
            summary_path=base/'summary.json';readback_path=base/'commit-readback.json'
            lines.append(f'| W{index%7} | {commit} | {summary_path.as_posix()} | {readback_path.as_posix()} | 1 |')
            summary={'passed':True,'real_http_requests':0,'real_data_read_attempts':0,'real_model_tokens':0,'unexpected_blocks':0,
                'checks':{'source_unchanged':True},'source_sha256':{'synthetic.py':'a'*64}}
            readback={'passed':True,'commit':commit,'source_hashes_match':{'synthetic.py':True}}
            for relative,value in ((summary_path,summary),(readback_path,readback)):
                path=root/relative.relative_to(PREFIX);path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(json.dumps(value),encoding='utf-8')
            records.append((summary_path,readback_path,summary,readback))
        return chr(10).join(lines),records

    def test_N2_real_evidence_audit_is_explicit_and_accepts_complete_synthetic_records(self):
        delivery=self.delivery()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);text,records=self.fixture(root)
            result=delivery.audit_evidence(text,root)
            self.assertTrue(result['passed'],result['errors']);self.assertEqual(result['checked'],8)

    def test_N2_missing_evidence_fails_explicit_audit_without_becoming_a_default_suite_dependency(self):
        delivery=self.delivery()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);text,records=self.fixture(root)
            (root/records[0][0].relative_to(PREFIX)).unlink()
            result=delivery.audit_evidence(text,root)
            self.assertFalse(result['passed']);self.assertTrue(result['errors'])

    def test_N2_nonoffline_failed_or_mismatched_evidence_cannot_pass_delivery(self):
        delivery=self.delivery()
        for field in ('real_http_requests','real_data_read_attempts','real_model_tokens','unexpected_blocks','passed','commit','source_hashes_match'):
            with self.subTest(field=field),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);text,records=self.fixture(root);summary_path,readback_path,summary,readback=records[0]
                if field in ('commit','source_hashes_match'):
                    readback[field]='f'*40 if field=='commit' else {'synthetic.py':False};path=root/readback_path.relative_to(PREFIX);value=readback
                else:
                    summary[field]=False if field=='passed' else 1;path=root/summary_path.relative_to(PREFIX);value=summary
                path.write_text(json.dumps(value),encoding='utf-8')
                result=delivery.audit_evidence(text,root);self.assertFalse(result['passed'],field)

    def test_N2_default_W7_regression_uses_no_uncommitted_history_evidence(self):
        from tests.test_report_audit_m2_w7 import FinalDeliveryTests
        case=FinalDeliveryTests('test_past_evidence_is_offline_passed_and_matches_its_own_commit_readback')
        try:case.test_past_evidence_is_offline_passed_and_matches_its_own_commit_readback()
        except FileNotFoundError:self.fail('默认W7回归不得读取工作树专属历史证据；干净检出也须可跑')

    def selector(self):return load_runner_function(self,'select_m2_evidence_reference')

    def resolve(self,reference):
        return {'HEAD':'a'*40,'a'*40:'a'*40,'a'*40+'^':'b'*40,'BASE':'c'*40}[reference]

    def test_N2_evidence_mode_must_be_explicit_and_unambiguous(self):
        select=self.selector()
        for kwargs in ({},{'parent':'BASE','subject':'HEAD'}):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):
                select(**kwargs,resolver=self.resolve,verifier=lambda _:None)

    def test_N2_committed_subject_uses_its_actual_parent_and_verifies_source(self):
        select=self.selector();verified=[]
        result=select(subject='HEAD',resolver=self.resolve,verifier=verified.append)
        self.assertEqual(result,{'mode':'subject','subject_ref':'a'*40,'parent_ref':'b'*40})
        self.assertEqual(verified,['a'*40])

    def test_N2_changed_subject_source_is_rejected_instead_of_mislabelled(self):
        select=self.selector()
        def changed(_):raise ValueError('合成源码已变化')
        with self.assertRaisesRegex(ValueError,'源码已变化'):
            select(subject='HEAD',resolver=self.resolve,verifier=changed)

    def test_N2_precommit_parent_is_preserved_without_guessing_subject(self):
        select=self.selector();verified=[]
        result=select(parent='BASE',resolver=self.resolve,verifier=verified.append)
        self.assertEqual(result,{'mode':'parent','subject_ref':None,'parent_ref':'c'*40});self.assertEqual(verified,[])


class N1Tests(unittest.IsolatedAsyncioTestCase):
    from tests.test_report_audit_m2_w3 import W3Tests as _W3
    service=_W3.service
    request=_W3.request
    create=_W3.create

    def setUp(self):
        self._W3.setUp(self)
        from app.storage import prompts
        from unittest.mock import patch
        self.prompt_store=prompts
        switch=patch.object(prompts,'PROMPTS_FILE',str(self.store.root.parent/'synthetic-prompts.json'))
        switch.start();self.addCleanup(switch.stop)

    def expected(self,number):
        suffix='' if number<=1 else '_v13'+str(number)
        return {'registration':self.prompt_store._get_prompt_text('audit_target_registration'+suffix+'_system'),
            'verifier':self.prompt_store._get_prompt_text('audit_target_verifier'+(suffix if number>=3 else '')+'_system')}

    async def source(self,number=4):
        from tests import test_report_audit_m2_w3 as w3
        from tests import test_report_audit_m1_b5 as b5
        from app.services import report_audit_jobs as jobs
        from app.services.report_postwrite_inputs import target_rule_contract,fingerprint
        from unittest.mock import patch
        original_frozen=b5.frozen;original_create=jobs.create_job;original_receipt=b5.receipt
        def frozen():
            value=original_frozen();contract=target_rule_contract('target-rules-v1.3.'+str(number))
            value.update(target_protocol_contract=contract,target_protocol_contract_hash=fingerprint(contract));return value
        def receipt(*args,**kwargs):
            value=original_receipt(*args,**kwargs)
            if number==3:
                for row in value['items']:
                    row.pop('identity_mentions',None);row.pop('ranking_mentions',None)
            return value
        def create(*args,**kwargs):
            kwargs['prompts']={**self.expected(number),'supplement':self.prompt_store._get_prompt_text('audit_target_supplement_system')+'\n合成原冻结A'}
            return original_create(*args,**kwargs)
        with patch.object(b5,'frozen',side_effect=frozen),patch.object(b5,'receipt',side_effect=receipt),patch.object(jobs,'create_job',side_effect=create):
            return await w3.W3Tests.source(self,legacy=number==0)

    def revise(self,source,number,mode='reuse'):
        fields=(['numeric_mentions','quantifier_mentions'] if number>=3 else [])
        if number>=4:fields.append('identity_mentions')
        if number>=5:fields.append('ranking_mentions')
        changes=[{'source_item_id':key,'field':field,'old_value':item.get(field),
            'new_value':{'state':'awaiting_C'},'reason':'合成补齐目标版本必填分类'}
            for key,item in source['items'].items() for field in fields if item.get(field) in (None,[])] if mode=='supplement_fields' else []
        request=self.request(source,mode,changes);request.target_rule_version='target-rules-v1.3.'+str(number)
        result=self.create(source,request)
        return self.store.read(result['audit']['job_id'])

    async def native(self,frozen_input):
        import time
        from unittest.mock import patch
        from app.services import survey_service as service
        from app.storage.report_postwrite_runs import RunStore
        writer_prompts={'writer':'合成已冻结首次A，不得改写'};received=[]
        async def writer(*args,**kwargs):
            received.append(deepcopy(kwargs['prompts']))
            return {'draft':'# 合成报告\n\nR006谈到操作。','calls':[],'usage':{'requests':0,'usage_complete':False}}
        with tempfile.TemporaryDirectory() as folder, \
             patch('app.services.report_postwrite_pipeline.write_target_body',side_effect=writer), \
             patch.object(service,'require_session_access',return_value={'report_mode':'insight'}), \
             patch.object(service,'save_session'),patch.object(service,'save_to_history'), \
             patch.object(service,'PostwriteRunStore',side_effect=lambda:RunStore(folder)), \
             patch('app.services.report_audit_jobs.create_job') as create:
            stream=service._target_postwrite_save_and_start('a'*32,login=None,frozen=frozen_input,
                prompts=writer_prompts,instruction='',base=None,target_id='',started=time.perf_counter())
            try:
                async for event in stream:
                    value=json.loads(event.removeprefix('data: ').strip())
                    if value['type']=='report_done':
                        self.assertFalse(create.called);self.assertEqual(received,[writer_prompts])
                        return value['report_audit']['target_prompts']
            finally:await stream.aclose()
        self.fail('生产写作入口必须保存目标提示词')

    def assert_target(self,revised,number):
        expected=self.expected(number)
        for key,value in expected.items():
            self.assertGreater(len(value),100,'使用真实版本化提示词正文')
            self.assertEqual(revised['prompts'][key],value,'修订C/B必须采用目标契约对应正文：'+key)

    async def test_N1_reuse_to_v135_and_v136_matches_native_report_templates(self):
        source=await self.source()
        for number in (5,6):
            with self.subTest(target=number):
                revised=self.revise(source,number);self.assert_target(revised,number)
                native=await self.native(revised['frozen'])
                self.assertEqual({key:native[key] for key in ('registration','verifier')},self.expected(number))

    async def test_N1_v12_supplement_to_v134_v135_uses_real_target_templates(self):
        source=await self.source(0)
        for number in (4,5):
            with self.subTest(target=number):self.assert_target(self.revise(source,number,'supplement_fields'),number)

    async def test_N1_v133_supplement_to_v134_v135_uses_real_target_templates(self):
        source=await self.source(3)
        for number in (4,5):
            with self.subTest(target=number):self.assert_target(self.revise(source,number,'supplement_fields'),number)

    async def test_N1_saved_custom_target_C_B_are_used_without_rewriting_catalog(self):
        source=await self.source();catalog=self.prompt_store._load_prompts()
        for role in ('registration','verifier'):
            key='audit_target_'+role+'_v135_system'
            catalog[key]={'version':1,'current':self.expected(5)[role]+'\n合成已保存自定义值'}
        self.prompt_store._save_prompts(catalog)
        before=Path(self.prompt_store.PROMPTS_FILE).read_bytes()
        revised=self.revise(source,5);self.assert_target(revised,5)
        self.assertEqual(Path(self.prompt_store.PROMPTS_FILE).read_bytes(),before)
        native=await self.native(revised['frozen'])
        for role in ('registration','verifier'):self.assertEqual(native[role],revised['prompts'][role])

    async def test_N1_frozen_supplement_A_old_job_body_inputs_routes_and_lifetime_budgets_stay_exact(self):
        source=await self.source();old=self.store.path(source['id']).read_bytes()
        revised=self.revise(source,5)
        self.assertEqual(revised['prompts']['supplement'],source['prompts']['supplement'])
        self.assertNotEqual(revised['prompts']['supplement'],self.prompt_store._get_prompt_text('audit_target_supplement_system'))
        self.assertEqual(self.store.path(source['id']).read_bytes(),old)
        for key in ('body','body_hash','routes','owner_key'):self.assertEqual(revised[key],source[key])
        self.assertEqual(revised['frozen']['postwrite_packet'],source['frozen']['postwrite_packet'])
        for key,budget in source['registration_item_budgets'].items():
            self.assertEqual(revised['registration_item_budgets'][key]['total_attempts'],budget['total_attempts'])
            self.assertEqual(revised['registration_item_budgets'][key]['attempt_ids'],budget['attempt_ids'])
        self.assertEqual(revised['calls'],[]);self.assertEqual(revised['ledger'],[])
        self.assert_target(revised,5)

    async def test_N1_new_report_legacy_and_all_six_versions_keep_their_templates_while_revision_switches(self):
        from tests import test_report_audit_m1_b3 as b3
        for number in range(7):
            with self.subTest(version=number):
                frozen=b3.frozen('target-rules-v1.3.'+str(number)) if number else b3.frozen_fixture()
                native=await self.native(frozen)
                self.assertEqual({key:native[key] for key in ('registration','verifier')},self.expected(number))
                self.assertEqual(native['supplement'],self.prompt_store._get_prompt_text('audit_target_supplement_system'))
        source=await self.source();self.assert_target(self.revise(source,5),5)
