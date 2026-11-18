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
