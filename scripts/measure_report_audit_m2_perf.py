"""Reproducible synthetic PERF-01 workloads; import app only inside the guard."""
from contextlib import ExitStack, contextmanager, redirect_stdout
from copy import deepcopy
import hashlib
import inspect
import io
import json
from pathlib import Path
import re
import statistics
import time
from unittest.mock import patch


def fixture(scale=1):
    if scale not in (1, 3):
        raise ValueError('scale must be 1 or 3')
    blocks, anchors, characters = 248 * scale, 583 * scale, 17878 * scale
    count = blocks - 1
    extra = anchors - count * 2
    paragraphs = ['# 合成报告']
    number = 1001
    for index in range(count):
        n = 3 if index < extra else 2
        paragraphs.append('数值' + '、'.join(str(number + j) for j in range(n)) + '。')
        number += n
    padding = characters - len('\n\n'.join(paragraphs))
    filler = '操作体验与反馈内容用于合成性能检查，描述材料保持完整且来源稳定。'
    for i in range(1, blocks):
        size = padding // count + int(i <= padding % count)
        paragraphs[i] += (filler * (size // len(filler) + 1))[:size]
    body = '\n\n'.join(paragraphs)
    assert len(body) == characters and len(re.findall(r'\d+', body)) == anchors
    return body


def summarize(rows):
    if len(rows) < 5:
        raise ValueError('final measurements require at least five repetitions')
    keys = rows[0].keys()
    return {key: {'median': statistics.median(r[key] for r in rows), 'maximum': max(r[key] for r in rows)} for key in keys}


def receipt(body, registration, ref):
    items, coverage = [], []
    for block in registration.fragments(body):
        if block['text'].startswith('#'):
            coverage.append({'fragment_id':block['id'],'disposition':'no_claim','item_ids':[],'reason':'结构标题'})
            continue
        local = 'C' + str(len(items) + 1)
        mentions = []
        for match in re.finditer(r'\d+', block['text']):
            at = block['start'] + match.start()
            mentions.append({'mention_id':'n'+str(at),'span':{'start':at,'end':at+len(match.group()),'offset_unit':'unicode_codepoints'},
                'text':match.group(),'category':'game_value','quantity_item_id':None,'category_label':'A','population_id':'all',
                'role':'value','category_reason':'合成游戏数值','non_respondent_reason':'游戏数值，不是人数'})
        items.append({'item_id':local,'original':block['text'],'original_span':{'start':block['start'],'end':block['end'],'offset_unit':'unicode_codepoints'},
            'fragment_ids':[block['id']],'target':block['text'],'kind':'fact','importance':'core','business_role':'合成性能判断',
            'supports_core_ids':[],'original_citations':[],'report_internal_links':[],'required_source_refs':[ref],
            'required_checks':['source','meaning'],'context_complete':True,'required_context_fragment_ids':[],
            'gaps':[],'quantity':None,'category_label':'A','population_id':'all','numeric_mentions':mentions,
            'quantifier_mentions':[],'identity_mentions':[],'ranking_mentions':[]})
        coverage.append({'fragment_id':block['id'],'disposition':'registered','item_ids':[local],'reason':'合成业务判断'})
    return {'registration_contract':registration.REGISTRATION_CONTRACT,'items':items,'coverage':coverage,'context_requests':{}}


@contextmanager
def instrumentation(jobs, registration):
    """Wrap original functions for counting only; never substitute results."""
    counts = {}
    def wrap(label, function, predicate=lambda: True):
        def measured(*args, **kwargs):
            active = predicate()
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                if active:
                    row = counts.setdefault(label, {'calls':0,'seconds':0.0})
                    row['calls'] += 1
                    row['seconds'] += time.perf_counter() - started
        return measured
    with ExitStack() as stack:
        for module, name, label in ((jobs,'registration_manifest','manifest'),(registration,'coverage_classifications','coverage')):
            if hasattr(module, name):stack.enter_context(patch.object(module,name,wrap(label,getattr(module,name))))
        original = jobs.fingerprint
        stack.enter_context(patch.object(jobs,'fingerprint',wrap('guard_fingerprints',original,
            lambda: inspect.currentframe().f_back.f_back.f_code.co_name == '_guard')))
        yield counts


def measure(repeats, folder):
    from scripts.run_report_audit_offline_tests import ensure_offline_environment
    guard = ensure_offline_environment()
    from app.core import config
    from app.services import report_audit_jobs as jobs, report_audit_registration as registration
    from app.services.report_postwrite_inputs import freeze_inputs, target_rule_descriptor, validate_frozen, fingerprint
    from app.storage.report_audit_jobs import JobStore
    from tests.test_report_postwrite_audit import session
    from tests.test_report_audit_target_contracts import capabilities
    if repeats < 5:raise ValueError('at least five repetitions required')
    folder = Path(folder);folder.mkdir(parents=True,exist_ok=True)
    frozen = freeze_inputs(session(),target_protocol='postwrite-target-v1.3')
    packet = validate_frozen(frozen)
    descriptor = target_rule_descriptor(frozen['target_protocol_contract'])
    options = {'target_protocol':'postwrite-target-v1.3','protocol_contract':descriptor}
    refs = [u['ref'] for u in registration.registration_sources(packet)]
    report = {'source_file':jobs.__file__,'contract':descriptor,'repetitions':repeats,'fixtures':[],
        'limits':'single machine, sequential synthetic calls, no model or production timing',
        'instrumentation':'original functions wrapped without changing returned values; guard fingerprints count direct _guard calls'}
    with patch.object(config,'REPORT_AUDIT_CAPABILITIES',capabilities()), patch.object(config,'FEISHU_LOGIN_REQUIRED',False):
        for scale in (1,3):
            body = fixture(scale);raw = receipt(body,registration,refs[0]);owners=[b['id'] for b in registration.fragments(body)]
            rows=[];digests=[]
            for repetition in range(repeats):
                metrics={}
                store=JobStore(guard.root/'sandbox'/'perf-jobs'/folder.name/str(scale)/str(repetition))
                with instrumentation(jobs,registration) as counters, redirect_stdout(io.StringIO()):
                    start=time.perf_counter()
                    job=jobs.create_job({'report_md':body,'input_snapshot':frozen,'version':1},history_id='synthetic-perf',login=None,
                        prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body,'calls':[]},store=store)
                    metrics['create_seconds']=time.perf_counter()-start
                    metrics['create_manifest_calls']=counters.get('manifest',{}).get('calls',0)
                    metrics['create_manifest_seconds']=counters.get('manifest',{}).get('seconds',0)
                    metrics['create_guard_fingerprint_calls']=counters.get('guard_fingerprints',{}).get('calls',0)
                    counters.clear();start=time.perf_counter();jobs._guard(job)
                    metrics['guard_seconds']=time.perf_counter()-start
                    metrics['guard_fingerprint_calls']=counters.get('guard_fingerprints',{}).get('calls',0)
                    metrics['guard_fingerprint_seconds']=counters.get('guard_fingerprints',{}).get('seconds',0)
                    validator=getattr(registration,'validate_registration_items',registration.validate_registration)
                    kw={'delivered_refs':refs,**options}
                    if 'body_manifest' in inspect.signature(validator).parameters and 'registration_manifest' in job:
                        kw['body_manifest']=job['registration_manifest']
                    counters.clear();start=time.perf_counter();accepted=validator(raw,body,owners,packet,**kw)
                    metrics['received_validation_seconds']=time.perf_counter()-start
                    metrics['received_coverage_calls']=counters.get('coverage',{}).get('calls',0)
                    metrics['received_coverage_seconds']=counters.get('coverage',{}).get('seconds',0)
                    if len(accepted['items']) != len(raw['items']) or accepted.get('item_errors'):
                        raise AssertionError('synthetic receipt not wholly valid: '+str(accepted.get('item_errors'))[:600])
                    counters.clear();start=time.perf_counter();again=validator(deepcopy(raw),body,owners,packet,**kw)
                    metrics['correction_revalidation_seconds']=time.perf_counter()-start
                    metrics['correction_coverage_seconds']=counters.get('coverage',{}).get('seconds',0)
                    if again != accepted:raise AssertionError('same receipt validation changed')
                rows.append(metrics)
                digests.append({'manifest':fingerprint(job.get('registration_manifest')),'frozen':fingerprint(job['frozen']),
                    'job':fingerprint(job),'accepted':fingerprint(accepted)})
                (folder/f'scale-{scale}-progress.json').write_text(json.dumps({'finished':repetition+1,'rows':rows},indent=2),encoding='utf-8')
            report['fixtures'].append({'scale':scale,'blocks':len(owners),'characters':len(body),'numeric_anchors':len(re.findall(r'\d+',body)),
                'body_sha256':hashlib.sha256(body.encode()).hexdigest(),'rows':rows,'summary':summarize(rows),'digests':digests,
                'validator':validator.__name__,'coverage_available':hasattr(registration,'coverage_classifications')})
    (folder/'measurement.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report


def measure_create_only(repeats, folder):
    """Only create_job changes in the approved cache optimization."""
    from scripts.run_report_audit_offline_tests import ensure_offline_environment
    guard=ensure_offline_environment()
    from app.core import config
    from app.services import report_audit_jobs as jobs, report_audit_registration as registration
    from app.services.report_postwrite_inputs import freeze_inputs,target_rule_contract,fingerprint
    from app.storage.report_audit_jobs import JobStore
    from tests.test_report_postwrite_audit import session
    from tests.test_report_audit_target_contracts import capabilities
    if repeats<5:raise ValueError('at least five repetitions required')
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    frozen=freeze_inputs(session(),target_protocol='postwrite-target-v1.3');contract=target_rule_contract('target-rules-v1.3.5')
    frozen.update(target_protocol_contract=contract,target_protocol_contract_hash=fingerprint(contract))
    report={'contract':'target-rules-v1.3.5','repetitions':repeats,'fixtures':[],
        'jobs_source_sha256':hashlib.sha256(Path(jobs.__file__).read_bytes()).hexdigest(),
        'limits':'developer workstation with concurrent offline checks; create only; no production or model latency'}
    with patch.object(config,'REPORT_AUDIT_CAPABILITIES',capabilities()),patch.object(config,'FEISHU_LOGIN_REQUIRED',False):
        for scale in (1,3):
            body=fixture(scale);rows=[]
            for n in range(repeats):
                store=JobStore(guard.root/'sandbox'/'perf-create-cache'/str(scale)/str(n))
                with instrumentation(jobs,registration) as counters:
                    started=time.perf_counter()
                    job=jobs.create_job({'report_md':body,'input_snapshot':frozen,'version':1},history_id='synthetic-perf-cache',login=None,
                        prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body,'calls':[]},store=store)
                    row={'create_seconds':time.perf_counter()-started,'manifest_calls':counters.get('manifest',{}).get('calls',0),
                         'manifest_seconds':counters.get('manifest',{}).get('seconds',0)}
                rows.append(row)
                (folder/f'scale-{scale}-progress.json').write_text(json.dumps({'finished':n+1,'rows':rows},indent=2),encoding='utf-8')
            report['fixtures'].append({'scale':scale,'rows':rows,'summary':summarize(rows)})
    (folder/'measurement.json').write_text(json.dumps(report,indent=2),encoding='utf-8');return report


def prove_cached_create(folder, before_folder):
    """Compare complete on-disk JSON bytes: no stripping fields or re-hashing substitutes."""
    from scripts.run_report_audit_offline_tests import ensure_offline_environment
    guard=ensure_offline_environment()
    from app.core import config
    from app.services import report_audit_jobs as jobs,report_postwrite_inputs as inputs
    from app.storage.report_audit_jobs import JobStore
    from tests.test_report_audit_target_contracts import capabilities
    from types import SimpleNamespace
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);before_folder=Path(before_folder)
    frozen=json.loads((before_folder/'frozen.json').read_text('utf-8'))
    manifest=json.loads((before_folder/'source-manifest.json').read_text('utf-8'))
    unchanged={p:hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in manifest.items() if p!='app/services/report_audit_jobs.py'}
    rows=[]
    with patch.object(config,'REPORT_AUDIT_CAPABILITIES',capabilities()),patch.object(config,'FEISHU_LOGIN_REQUIRED',False),patch.object(jobs,'now',return_value='2026-11-18T00:00:00.000+00:00'),patch.object(inputs,'time',SimpleNamespace(perf_counter=lambda:0)):
        for scale in (1,3):
            body=fixture(scale);store=JobStore(guard.root/'sandbox'/'cache-after'/str(scale))
            job=jobs.create_job({'report_md':body,'input_snapshot':frozen,'version':1},history_id='synthetic-cache-proof',login=None,
                prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body,'calls':[]},store=store)
            before=(before_folder/f'before-{scale}.json').read_bytes();after=store.path(job['id']).read_bytes()
            (folder/f'after-{scale}.json').write_bytes(after)
            original=json.loads(before)
            rows.append({'scale':scale,'full_job_bytes_equal':before==after,'before_sha256':hashlib.sha256(before).hexdigest(),
                'after_sha256':hashlib.sha256(after).hexdigest(),'manifest_equal':original['registration_manifest']==job['registration_manifest'],
                'frozen_equal':original['frozen']==job['frozen']})
    report={'passed':all(unchanged.values()) and all(r['full_job_bytes_equal'] and r['manifest_equal'] and r['frozen_equal'] for r in rows),
        'unchanged_helpers':unchanged,'rows':rows,'before_folder':str(before_folder),'source_sha256':hashlib.sha256(Path(jobs.__file__).read_bytes()).hexdigest()}
    (folder/'comparison.json').write_text(json.dumps(report,indent=2),encoding='utf-8');return report
