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
