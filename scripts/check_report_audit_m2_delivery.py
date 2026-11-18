"""Read-only delivery-document checks; never loads real runtime data."""
import argparse
import json
from pathlib import Path
import re
import unittest
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CASE_IDS = ({'REG-ITEM-01','REG-ITEM-02','NUM-UNIT-01','NUM-OTHER-01','RANGE-THRESHOLD-01','RANGE-DISCRETE-01','MODE-OFF-01','PERF-01'}
    | {f'IDENTITY-{i:02d}' for i in range(1,4)} | {f'RANK-{i:02d}' for i in range(1,7)}
    | {f'ALL-{i:02d}' for i in (1,2,10,100)} | {f'MERGE-{i:02d}' for i in range(1,7)}
    | {f'QUANT-{i:02d}' for i in (1,2)} | {f'RANGE-GATE-{i:02d}' for i in range(1,4)}
    | {f'RENAME-{i:02d}' for i in range(1,4)} | {f'REVISION-{i:02d}' for i in range(1,4)}
    | {f'PAUSE-{i:02d}' for i in range(1,8)})
TEST_PATTERN = r'tests\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+\.test_[A-Za-z0-9_]+'


def rows(section):
    return [[cell.strip() for cell in line.strip('|').split('|')] for line in section.splitlines()
            if line.startswith('| ')][1:]


def validate_document(text, original, *, resolve=True):
    errors=[]
    behavior=rows(text.split('## 验收用例 ID 索引')[0])
    old=rows(original.split('## 7. D7：')[1].split('## 8.')[0])
    if len(behavior)!=24:errors.append('行为组必须恰好24行')
    if [row[:2] for row in behavior]!=[row[:2] for row in old]:errors.append('行为组或旧条款追踪不完整')
    statuses=('离线测试已覆盖（含测试名）','仅部分覆盖（','需人工验收（','需真实运行验证（未执行）','无')
    for row in behavior:
        if len(row)!=5 or not row[-1] or not row[-1].startswith(statuses):errors.append('行为状态缺失或不合法')
        if len(row)<4 or (not re.search(TEST_PATTERN,row[2]) and row[3]=='无'):errors.append('行为缺具体测试或人工验收ID')
    index=rows(text.split('## 验收用例 ID 索引')[-1].split('## 验证边界')[0])
    ids=[row[0] for row in index]
    if set(ids)!=CASE_IDS or len(ids)!=len(CASE_IDS):errors.append('验收用例ID索引缺失或重复')
    for row in index:
        if len(row)!=3 or not re.fullmatch(r'[a-f0-9]{7,40}',row[-1]):errors.append('索引缺实际提交')
    referenced=set(re.findall(TEST_PATTERN,text))
    if resolve:
        for name in sorted(referenced):
            loader=unittest.TestLoader();suite=loader.loadTestsFromName(name)
            if loader.errors or suite.countTestCases()!=1:errors.append('测试不存在或不能唯一加载: '+name)
    return {'passed':not errors,'errors':errors,'behavior_rows':len(behavior),'case_ids':len(ids),'test_ids':sorted(referenced)}


def check(root=None, *, resolve=True):
    root=Path(root or Path(__file__).resolve().parents[1])
    matrix=root/'docs/report-audit-behavior-test-matrix.md'
    draft=root/'docs/report-audit-target-v1.2-revision-draft.md'
    if not matrix.is_file():return {'passed':False,'errors':['行为测试对照表不存在']}
    return validate_document(matrix.read_text(encoding='utf-8'),draft.read_text(encoding='utf-8'),resolve=resolve)



def evidence_records(text):
    pattern=r'^\| W[0-6][^|]* \| ([a-f0-9]{40}) \| (\.verification/[^ |]+/summary.json) \| (\.verification/[^ |]+/commit-readback.json) \|'
    return [{'commit':commit,'summary':summary,'readback':readback}
            for commit,summary,readback in re.findall(pattern,text,re.M)]


def audit_evidence(text, evidence_root, *, summary_validator=None):
    """Explicit, read-only local delivery audit; absent evidence fails closed."""
    if summary_validator is None:
        from scripts.run_report_audit_offline_tests import valid_offline_summary
        summary_validator=valid_offline_summary
    records=evidence_records(text);errors=[];checked=0
    if len(records)<8:errors.append('交接缺至少8组历史证据定位')
    root=Path(evidence_root).resolve()
    prefix=Path('.verification/postwrite-target-offline/validation')
    for record in records:
        try:
            paths={}
            for field in ('summary','readback'):
                relative=Path(record[field])
                if relative.is_absolute() or '..' in relative.parts:
                    raise ValueError('证据路径不是受限的相对路径')
                path=(root/relative.relative_to(prefix)).resolve()
                if not path.is_relative_to(root):raise ValueError('证据路径越出指定目录')
                paths[field]=path
            values={key:json.loads(path.read_text(encoding='utf-8')) for key,path in paths.items()}
        except (OSError,ValueError,TypeError) as exc:
            errors.append('证据缺失或不可读：'+record['summary']+'（'+type(exc).__name__+'）')
            continue
        summary,readback=values['summary'],values['readback']
        if not isinstance(summary,dict) or not isinstance(readback,dict):
            errors.append('证据须为JSON对象：'+record['summary']);continue
        if not summary_validator(summary):
            errors.append('离线汇总未通过：'+record['summary'])
        matches=readback.get('source_hashes_match',readback.get('source_hashes'))
        if (readback.get('passed') is not True or readback.get('commit')!=record['commit']
                or not isinstance(matches,dict) or not matches or not all(value is True for value in matches.values())
                or not isinstance(summary.get('source_sha256'),dict) or set(matches)!=set(summary['source_sha256'])):
            errors.append('提交回读与汇总不一致：'+record['readback'])
        checked+=1
    return {'executed':True,'passed':not errors,'errors':errors,'records':len(records),'checked':checked}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence-root',type=Path,help='显式审计本地validation目录；缺证据报失败')
    args=parser.parse_args(argv)
    from scripts.run_report_audit_offline_tests import ensure_offline_environment
    ensure_offline_environment()
    result=check()
    if args.evidence_root is not None:
        text=(Path(__file__).resolve().parents[1]/'docs/report-audit-m2-handoff.md').read_text(encoding='utf-8')
        result['evidence_audit']=audit_evidence(text,args.evidence_root)
        result['passed']=result['passed'] and result['evidence_audit']['passed']
    else:result['evidence_audit']={'executed':False,'reason':'未请求本机历史证据审计'}
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0 if result['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
