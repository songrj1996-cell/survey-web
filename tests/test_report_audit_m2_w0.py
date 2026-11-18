"""Independent defenses from Claude T4/T6; all receipts use real offline paths."""
from copy import deepcopy
import ast
import json
from pathlib import Path
import unittest
import uuid

from app.services import report_audit_jobs as jobs, report_audit_registration as registration
from app.services.report_postwrite_inputs import validate_frozen
from tests import test_report_audit_m1_b3 as b3, test_report_audit_m1_b5 as b5


class W0Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):b3.ItemAcceptanceTests.setUp(self)

    def test_O1_protocol_baseline_and_each_historical_parent_are_separate(self):
        from scripts.run_report_audit_offline_tests import SOURCE_REPO
        tree=ast.parse((SOURCE_REPO/'scripts/run_report_audit_offline_tests.py').read_text('utf-8'))
        assignments={target.id:node.value for node in tree.body if isinstance(node,ast.Assign)
            for target in node.targets if isinstance(target,ast.Name)}
        self.assertIn('M1_EVIDENCE_PARENT_REFS',assignments,'历史证据必须按批次选择其实际父提交')
        expected={'3':'9d80c9eef8792c2e805f5bf14cb4040ef1ce56e9','4':'520159583516fc5c08d28b283623b975770db517',
            '5':'22b8af6bb1ef356ea0c376df78570a9e94592a2d','6':'2a984db1a96f0577b738b6f094e3ce743022dce2',
            'review':'7e132aea8b62c94be2d0bce999aa367902b5a65a'}
        self.assertEqual(ast.literal_eval(assignments['M1_EVIDENCE_PARENT_REFS']),expected)
        self.assertEqual(ast.literal_eval(assignments['PROTOCOL_BASELINE_REF']),expected['6'])
        helper=next((node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='historical_evidence_parent'),None)
        self.assertIsNotNone(helper,'证据父提交选择须与协议基线分开')
        namespace={'M1_EVIDENCE_PARENT_REFS':expected}
        exec(compile(ast.Module(body=[helper],type_ignores=[]),'actual-evidence-helper','exec'),namespace)
        for batch in (3,4,5,6):self.assertEqual(namespace['historical_evidence_parent'](batch),expected[str(batch)])
        self.assertEqual(namespace['historical_evidence_parent'](3,review=True),expected['review'])
        main=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='main')
        self.assertTrue(any(isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=='historical_evidence_parent'
                            for node in ast.walk(main)),'实际证据入口必须使用独立父提交选择器')

    async def accepted(self):
        body='# 报告\n\nR2认为操作清楚。\n\nR2认为奖励不足。'
        job,token,parent=b3.ItemAcceptanceTests.create(self,body)
        raw=b3.receipt(body);raw['items'][1].pop('target')
        saved=await b3.ItemAcceptanceTests.step(self,job,token,parent,raw)
        self.assertEqual(len(saved['items']),1)
        return body,job,token,parent,saved

    def validate(self,body,raw,saved):
        return registration.validate_registration_items(raw,body,[b['id'] for b in registration.fragments(body)],validate_frozen(saved['frozen']),
            delivered_refs=[u['ref'] for u in registration.registration_sources(validate_frozen(saved['frozen']))],
            accepted_items=list(saved['items'].values()),accepted_coverage=saved['coverage'],
            body_manifest=saved['registration_manifest'],**jobs._protocol_options(saved))

    async def test_T6a_local_ID_cannot_relocate_an_accepted_item_to_an_uncovered_sentence(self):
        body,job,token,parent,saved=await self.accepted()
        raw=b3.receipt(body);raw['items']=[raw['items'][1]];raw['items'][0]['item_id']='C1'
        raw['coverage']=[{'fragment_id':'F0003','disposition':'registered','item_ids':['C1']}]
        output=self.validate(body,raw,saved)
        self.assertEqual(output['items'],[])
        self.assertTrue(any('已接收条目不在本轮纠正对象内' in e['reason'] for e in output['item_errors']))

    async def test_T6a_new_ID_cannot_cover_an_accepted_item_even_without_pending_targets(self):
        body,job,token,parent,saved=await self.accepted()
        raw=b3.receipt(body);raw['items']=raw['items'][:1];raw['items'][0]['item_id']='replacement'
        raw['coverage']=[{'fragment_id':'F0002','disposition':'registered','item_ids':['replacement']}]
        output=self.validate(body,raw,saved)
        self.assertEqual(output['items'],[])
        self.assertTrue(any('换编号也不允许' in e['reason'] for e in output['readonly_rejections']))

    async def test_T6a_frozen_item_mutation_is_rejected_after_registration(self):
        body,job,token,parent,saved=await self.accepted()
        item=next(iter(saved['items']))
        self.assertTrue(saved['items'][item].get('frozen_at'))
        with self.assertRaises(ValueError):
            jobs._mutate(self.store,job['id'],lambda value:value['items'][item].update(target='changed'),token=token)

    def test_T6b_original_span_narrows_ambiguous_candidates_to_the_second_occurrence(self):
        original='R2认为重复。';body='# 🎮报告\n\n'+original+'随后再次记录：'+original
        blocks=registration.fragments(body);at=body.rfind(original)
        raw={'original':original,'fragment_ids':['F0002'],'original_span':{'start':at,'end':at+len(original),'offset_unit':'unicode_codepoints'}}
        found=registration.candidate_positions(raw,body,blocks,['F0002'])
        self.assertEqual(len(found),1);self.assertEqual((found[0]['start'],found[0]['end']),(at,at+len(original)))
        self.assertEqual(found[0]['registration_type'],'item')

    def test_T6b_candidate_search_does_not_stop_at_first_unselected_occurrence(self):
        original='R2认为重复。';body='# 报告\n\n'+original+'\n\n'+original
        at=body.rfind(original);raw={'original':original,'fragment_ids':['F0002','F0003'],
            'original_span':{'start':at,'end':at+len(original),'offset_unit':'unicode_codepoints'}}
        found=registration.candidate_positions(raw,body,registration.fragments(body),['F0002','F0003'])
        self.assertEqual([(r['block_id'],r['start']) for r in found],[('F0003',at)])

    async def test_T6c_delivery_hash_alone_is_checked_when_the_registered_revision_is_unchanged(self):
        body,job,token,parent,saved=await self.accepted();bad=deepcopy(saved)
        proof=bad['registrations'][parent]['accepted_deliveries']['1'];proof['accepted_registration_hash']='0'*64
        with self.assertRaisesRegex(ValueError,'交付证明'):jobs._guard(bad)
        jobs._guard(saved)

    async def test_T6c_manifest_hash_alone_is_checked_when_body_and_blocks_are_unchanged(self):
        body,job,token,parent,saved=await self.accepted();bad=deepcopy(saved);bad['registration_manifest_hash']='0'*64
        with self.assertRaisesRegex(ValueError,'正文块清单'):jobs._guard(bad)
        jobs._guard(saved)

    async def test_T4_coordinator_retains_complete_local_identity_issue_contents(self):
        body='# 报告\n\nR006认为操作复杂。';raw=b5.receipt(body,bindings={'R006':['q1/r7']})
        job,_,parent=b5.IdentityTests.create(self,body,claim=False)
        async def collect(messages,**kwargs):
            event=kwargs['on_attempt_event'];call=uuid.uuid4().hex
            await event({'status':'started','call_id':call,'protocol':'messages'})
            await event({'status':'completed','call_id':call,'protocol':'messages','finish_reason':'end_turn','usage_complete':True,
                'usage':{'input_tokens':3,'output_tokens':2,'total_tokens':5}})
            content=messages[1]['content'];payload=json.loads(''.join(p['text'] for p in content) if isinstance(content,list) else content)
            value={'results':[b5.response(t,t['task_snapshot_hash']) for t in payload['tasks']]} if 'tasks' in payload else raw
            return json.dumps(value,ensure_ascii=False),kwargs['models'][0]
        await jobs.run_job(job['id'],store=self.store,collect=collect,get_key=lambda _:'synthetic')
        view=jobs.job_view(self.store.read(job['id']));item=view['items'][0]
        local=next(r for r in item['local_results'] if r['kind']=='source_identity')
        self.assertEqual(local['issues'],item['source_identity_issues'])
        self.assertEqual(len(local['issues']),1)
        self.assertEqual(local['issues'][0]['source_ref'],'q1/r7')
        self.assertEqual(local['issues'][0]['report_source_row'],6)
        self.assertEqual(local['issues'][0]['source_row'],7)
        self.assertTrue(local['issues'][0]['reason'])
        self.assertEqual(item['results'][0]['verdict'],'supported')
