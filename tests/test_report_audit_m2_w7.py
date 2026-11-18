"""M2 final-delivery checks: evidence must stay bounded and traceable."""
import ast
import json
from pathlib import Path
import re
import unittest
import tempfile


ROOT=Path(__file__).resolve().parents[1]
TEST_RE=r'tests\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+\.test_[A-Za-z0-9_]+'




class FinalDeliveryTests(unittest.TestCase):
    def summary_validator(self):
        tree=ast.parse((ROOT/'scripts/run_report_audit_offline_tests.py').read_text(encoding='utf-8'))
        functions=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='valid_offline_summary']
        self.assertEqual(len(functions),1,'运行器必须提供可复核的离线汇总门禁')
        namespace={}
        exec(compile(ast.Module(body=functions,type_ignores=[]),'retained-delivery-summary-validator','exec'),namespace)
        return namespace['valid_offline_summary']

    def documents(self):
        handoff=ROOT/'docs/report-audit-m2-handoff.md';matrix=ROOT/'docs/report-audit-m2-requirements-tests.md'
        self.assertTrue(handoff.is_file(),'必须提供M2总交接文档')
        self.assertTrue(matrix.is_file(),'必须提供M2总需求与测试对照')
        h=handoff.read_text(encoding='utf-8');m=matrix.read_text(encoding='utf-8')
        self.assertNotRegex(h+m,r'PENDING|TODO|尚待填写','交付不得带未填占位符')
        return h,m

    def test_all_work_items_have_individual_requirement_tables_and_explicit_no_go_boundaries(self):
        handoff,matrix=self.documents()
        self.assertEqual(re.findall(r'^## (W[0-7])\b',matrix,re.M),[f'W{i}' for i in range(8)])
        for text in ('NO-GO','零真实模型调用','未合入','未推送','未部署','未操作真实 data/',
            'REPORT_AUDIT_RANGE_ENABLED=false','范围夸大未验证','生产关停宽限','中途取消','POSIX','版本字段'):
            self.assertIn(text,handoff)
        self.assertGreaterEqual(len(re.findall(r'^\| W[0-7]-',matrix,re.M)),40)

    def test_every_requirement_references_a_real_method_and_states_its_actual_parent_outcome(self):
        _,matrix=self.documents();names=set(re.findall(TEST_RE,matrix));self.assertGreater(len(names),40)
        for name in names:
            loader=unittest.TestLoader();suite=loader.loadTestsFromName(name)
            self.assertFalse(loader.errors,name);self.assertEqual(suite.countTestCases(),1,name)
        for line in matrix.splitlines():
            if re.match(r'^\| W[0-7]-',line):
                cells=[cell.strip() for cell in line.strip('|').split('|')]
                self.assertEqual(len(cells),5,line)
                self.assertRegex(cells[2],TEST_RE)
                self.assertTrue(cells[3].startswith(('业务断言失败','通过：旧行为回归保护')),line)
                self.assertEqual(cells[4],'通过',line)

    def test_past_evidence_is_offline_passed_and_matches_its_own_commit_readback(self):
        handoff,_=self.documents()
        from scripts import check_report_audit_m2_delivery as delivery
        self.assertTrue(hasattr(delivery,'audit_evidence'),'本机历史证据审计须独立于默认回归')
        records=delivery.evidence_records(handoff)
        self.assertGreaterEqual(len(records),8)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);prefix=Path('.verification/postwrite-target-offline/validation')
            for record in records:
                summary={'passed':True,'real_http_requests':0,'real_data_read_attempts':0,'real_model_tokens':0,
                    'unexpected_blocks':0,'checks':{'synthetic':True},'source_sha256':{'synthetic.py':'a'*64}}
                readback={'passed':True,'commit':record['commit'],'source_hashes_match':{'synthetic.py':True}}
                for field,value in (('summary',summary),('readback',readback)):
                    path=root/Path(record[field]).relative_to(prefix);path.parent.mkdir(parents=True,exist_ok=True)
                    path.write_text(json.dumps(value),encoding='utf-8')
            result=delivery.audit_evidence(handoff,root,summary_validator=self.summary_validator())
            self.assertTrue(result['passed'],result['errors']);self.assertEqual(result['checked'],len(records))

    def test_offline_summary_cannot_hide_http_data_model_or_source_changes(self):
        self.documents()
        valid={'passed':True,'real_http_requests':0,'real_data_read_attempts':0,'real_model_tokens':0,'unexpected_blocks':0,
            'checks':{'source_unchanged_during_validation':True,'evidence_complete':True}}
        valid_offline_summary=self.summary_validator()
        self.assertTrue(valid_offline_summary(valid))
        for field in ('real_http_requests','real_data_read_attempts','real_model_tokens','unexpected_blocks'):
            with self.subTest(field=field):self.assertFalse(valid_offline_summary({**valid,field:1}))
        self.assertFalse(valid_offline_summary({**valid,'passed':False}))
        self.assertFalse(valid_offline_summary({**valid,'checks':{'source_unchanged_during_validation':False}}))
