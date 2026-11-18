"""D7 checks require actual document rows, resolvable tests and honest statuses."""
import importlib
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


class DeliveryMatrixTests(unittest.TestCase):
    def checker(self):
        self.assertIsNotNone(importlib.util.find_spec('scripts.check_report_audit_m2_delivery'),'必须提供可执行的交付对照表检查')
        return importlib.import_module('scripts.check_report_audit_m2_delivery')

    def text(self):
        root=Path(__file__).resolve().parents[1]
        path=root/'docs/report-audit-behavior-test-matrix.md'
        self.assertTrue(path.is_file(),'必须提交24行行为测试对照表')
        return path.read_text(encoding='utf-8'),(root/'docs/report-audit-target-v1.2-revision-draft.md').read_text(encoding='utf-8')

    def test_24_behavior_groups_keep_exact_old_clause_tracking_and_nonempty_status(self):
        checker=self.checker();text,original=self.text()
        result=checker.validate_document(text,original,resolve=False)
        self.assertTrue(result['passed'],result['errors']);self.assertEqual(result['behavior_rows'],24)

    def test_every_referenced_full_test_name_is_resolvable_to_one_real_unittest(self):
        checker=self.checker();text,original=self.text();result=checker.validate_document(text,original)
        self.assertTrue(result['passed'],result['errors']);self.assertGreater(len(result['test_ids']),30)

    def test_case_index_is_complete_and_uses_actual_commit_ids(self):
        checker=self.checker();text,original=self.text();result=checker.validate_document(text,original,resolve=False)
        self.assertTrue(result['passed'],result['errors']);self.assertEqual(result['case_ids'],len(checker.CASE_IDS))

    def test_removed_referenced_method_is_detected_without_running_other_suites(self):
        checker=self.checker();text,original=self.text()
        module=importlib.import_module('tests.test_report_audit_m2_w5');method=module.W5Tests.test_RANGE_DISCRETE_01_every_integer_at_all_four_population_sizes
        delattr(module.W5Tests,method.__name__)
        try:result=checker.validate_document(text,original)
        finally:setattr(module.W5Tests,method.__name__,method)
        self.assertFalse(result['passed']);self.assertTrue(any('测试不存在' in error for error in result['errors']))


    def test_24_row_guard_is_independent_of_matching_old_tracking_rows(self):
        checker=self.checker();text,original=self.text()
        line=next(line for line in text.splitlines() if line.startswith('| 唯一入口'))
        old_line=next(line for line in original.split('## 7. D7：')[1].splitlines() if line.startswith('| 唯一入口'))
        result=checker.validate_document(text.replace(line+'\n','',1),original.replace(old_line+'\n','',1),resolve=False)
        self.assertFalse(result['passed']);self.assertTrue(any('24行' in error for error in result['errors']))

    def test_missing_acceptance_case_is_rejected_even_with_all_behavior_rows(self):
        checker=self.checker();text,original=self.text()
        line=next(line for line in text.splitlines() if line.startswith('| PERF-01 |'))
        result=checker.validate_document(text.replace(line+'\n','',1),original,resolve=False)
        self.assertFalse(result['passed']);self.assertTrue(any('用例ID' in error for error in result['errors']))
