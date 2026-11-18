"""PERF-01 validates reproducibility and measurement arithmetic, without live calls."""
import unittest
import importlib
import importlib.util


class W1Tests(unittest.TestCase):
    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('scripts.measure_report_audit_m2_perf'),'必须提供可复现的离线性能夹具和统计')
        return importlib.import_module('scripts.measure_report_audit_m2_perf')
    def test_fixture_has_exact_blocks_characters_and_minimum_anchors(self):
        import re
        fixture=self.module().fixture
        for scale in (1,3):
            body=fixture(scale)
            self.assertEqual(len(body.split('\n\n')),248*scale)
            self.assertEqual(len(body),17878*scale)
            self.assertEqual(len(re.findall(r'\d+',body)),583*scale)
            self.assertEqual(body,fixture(scale))

    def test_measurement_uses_median_and_maximum_of_all_five_runs(self):
        summarize=self.module().summarize
        self.assertEqual(summarize([{'seconds':v} for v in (1,2,3,4,100)]),{'seconds':{'median':3,'maximum':100}})

    def test_fewer_than_five_repetitions_cannot_be_final_evidence(self):
        summarize=self.module().summarize
        for count in range(5):
            with self.subTest(count=count),self.assertRaises(ValueError):summarize([{'seconds':1}]*count)

    def test_unapproved_fixture_scale_is_rejected(self):
        fixture=self.module().fixture
        with self.assertRaises(ValueError):fixture(2)


class CachePreservationTests(unittest.TestCase):
    def setUp(self):
        from tests import test_report_audit_m1_b3 as b3
        b3.ItemAcceptanceTests.setUp(self)

    def create(self):
        from app.services import report_audit_jobs as jobs
        from tests import test_report_audit_m1_b6 as b6
        body='# 合成缓存检查\n\n'+'\n\n'.join('合成观点'+chr(65+n)+'，保持完整材料。' for n in range(6))
        frozen=b6.frozen()
        return jobs.create_job({'report_md':body,'input_snapshot':frozen,'version':1},history_id='synthetic-cache-unit',login=None,
            prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body,'calls':[]},store=self.store)

    def test_create_computes_the_body_manifest_once_without_changing_native_content(self):
        from app.services import report_audit_jobs as jobs,report_audit_registration as registration
        from app.services.report_postwrite_inputs import fingerprint
        from unittest.mock import patch
        with patch.object(jobs,'registration_manifest',wraps=jobs.registration_manifest) as counter:job=self.create()
        self.assertEqual(counter.call_count,1,'create_job只能创建一次固定正文清单，不能按候选重复计算')
        expected=registration.registration_manifest(job['body'],protocol_contract=job['protocol_contract'])
        self.assertEqual(job['registration_manifest'],expected)
        self.assertEqual(job['registration_manifest_hash'],fingerprint(expected));jobs._guard(job)

    def test_capacity_fallback_reuses_the_same_complete_manifest_once(self):
        from app.services import report_audit_jobs as jobs
        from unittest.mock import patch
        original=jobs.measure;attempts=[]
        def measured(*args,**kwargs):
            attempts.append(1)
            if len(attempts)==1:raise jobs.CapacityBlocked('合成首次候选超过容量，检查贪心回退')
            return original(*args,**kwargs)
        with patch.object(jobs,'measure',side_effect=measured),patch.object(jobs,'registration_manifest',wraps=jobs.registration_manifest) as counter:
            job=self.create()
        self.assertGreater(len(attempts),2);self.assertEqual(counter.call_count,1,'回退候选也不得重复计算固定清单')
        jobs._guard(job)

    def test_guard_still_rechecks_body_hash_and_the_full_frozen_packet(self):
        from app.services import report_audit_jobs as jobs
        from copy import deepcopy
        job=self.create();body=deepcopy(job);body['body']+='变化'
        with self.assertRaises(ValueError):jobs._guard(body)
        frozen=deepcopy(job);frozen['frozen']['postwrite_packet']['source_units'][0]['original']='合成错误替换'
        with self.assertRaises(ValueError):jobs._guard(frozen)
        self.assertEqual(self.store.read(job['id']),job)

    def test_manifest_hash_and_frozen_inputs_remain_separately_protected(self):
        from app.services import report_audit_jobs as jobs
        from copy import deepcopy
        job=self.create();bad=deepcopy(job);bad['registration_manifest']['blocks'][0]['text']='合成篡改'
        with self.assertRaises(ValueError):jobs._guard(bad)
        self.assertEqual(self.store.read(job['id']),job)
