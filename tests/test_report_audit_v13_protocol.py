"""Real versioned lifecycle under the offline runner; no live collectors."""
import asyncio
from contextlib import ExitStack
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import uuid

from scripts.run_report_audit_offline_tests import ensure_offline_environment, PROTOCOL_BASELINE_REF
ensure_offline_environment()
from app.core import config
from app.schemas import report_audit as schema
from app.services import report_audit_jobs as jobs, report_audit_packing as packing
from app.services import report_audit_registration as registration, report_audit_results as results
from app.services import report_history, report_versions, survey_service, llm_usage
from app.services.report_postwrite_inputs import (freeze_inputs, fingerprint, validate_frozen, frozen_target_protocol,
    target_rule_contract, target_rule_descriptor, target_protocol_options, writer_payload)
from app.storage.report_audit_jobs import JobStore
from app.storage.report_postwrite_runs import RunStore
from app.storage import history as history_storage, llm_usage as usage_storage
from tests.test_report_postwrite_audit import session
from tests.test_report_audit_target_contracts import (BODY, packet_fixture, frozen_fixture, registration_fixture,
    validated_items, capabilities, metadata_quantity_fixture)

V12, V13 = schema.TARGET_PROTOCOL, schema.TARGET_PROTOCOL_V13
PROMPTS = {'registration': 'C登记', 'supplement': 'A独立补充', 'verifier': 'B核验'}


def new_frozen():
    frozen = freeze_inputs(session(), target_protocol=V13)
    # This suite protects the already reviewed batch-2 contract, not whatever
    # rule version is selected for newly created M1 tasks.
    frozen['target_protocol_contract'] = target_rule_contract('target-rules-v1.3.1')
    frozen['target_protocol_contract_hash'] = fingerprint(frozen['target_protocol_contract'])
    return frozen


def options(frozen=None):
    frozen = frozen or new_frozen()
    return target_protocol_options(V13, target_rule_descriptor(frozen['target_protocol_contract']))


def baseline(name):
    folder = ensure_offline_environment().root / 'protocol-v13/baseline'
    manifest = json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    assert manifest['ref'] == PROTOCOL_BASELINE_REF
    path = folder/(name+'.py'); content = path.read_bytes()
    assert hashlib.sha256(content).hexdigest() == manifest['source_sha256']['app/services/'+name+'.py']
    namespace = {'__name__': 'retained_baseline_'+name, '__file__': str(path)}
    exec(compile(content, str(path), 'exec'), namespace)
    return namespace


class ProtocolContracts(unittest.TestCase):
    def test_legacy_bytes_hashes_and_stage_contracts_match_retained_fa7d57d(self):
        old_inputs, old_registration, old_packing = [baseline(name) for name in
            ('report_postwrite_inputs', 'report_audit_registration', 'report_audit_packing')]
        source = session()
        self.assertEqual(freeze_inputs(source), old_inputs['freeze_inputs'](source))
        packet = packet_fixture(); owners = [b['id'] for b in registration.fragments(BODY)]
        self.assertEqual(registration.registration_payload(BODY, owners, packet),
                         old_registration['registration_payload'](BODY, owners, packet))
        for phase in ('registration', 'supplement', 'meaning', 'scope'):
            self.assertEqual(packing.stage_contract(phase), old_packing['stage_contract'](phase))
        item = validated_items()[0]
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            actual = packing.admit_item(item, BODY, packet, '固定规则')
            expected = old_packing['admit_item'](item, BODY, packet, '固定规则')
            self.assertEqual(actual, expected)
            self.assertEqual(packing.batch_request(actual[0], '固定规则', actual[0][0]['snapshot']['route']),
                             old_packing['batch_request'](expected[0], '固定规则', expected[0][0]['snapshot']['route']))
        old_results = baseline('report_audit_results')
        task = {'id': 'count', 'mode': 'objective', 'question_keys': ['1'], 'population': 'all',
                'count_method': 'nonempty', 'reported_count': 3}
        players, units = results.quantity_scope(task, packet)
        self.assertEqual(results.exact_quantity(task, packet, players, units)['input_hash'],
                         old_results['exact_quantity'](task, packet, players, units)['input_hash'])

    def test_rule_definitions_are_frozen_metadata_and_future_selector_does_not_reinterpret_saved_contract(self):
        old, new = freeze_inputs(session()), new_frozen()
        self.assertEqual(old['packet_fingerprint'], new['packet_fingerprint'])
        self.assertEqual(validate_frozen(old), validate_frozen(new))
        self.assertNotIn('target_protocol_contract', old)
        contract = new['target_protocol_contract']
        self.assertIn('玩家', contract['units']); self.assertIn('受访者', contract['units'])
        self.assertIn('最', contract['ranking']['extreme'])
        self.assertIn('超过一半', contract['quantifiers']); self.assertIn('X成', contract['quantifiers'])
        self.assertEqual(contract['range_aliases'], {'所有': '全部', '大多数': '多数'})
        self.assertEqual(schema.RegistrationFieldsV13.__required_keys__, frozenset())
        self.assertNotIn('target_protocol_contract', writer_payload(new))
        before = fingerprint(new)
        with patch.object(schema, 'CURRENT_TARGET_RULES_CONTRACT', 'future-not-published'):
            self.assertEqual(frozen_target_protocol(new), V13)
            self.assertEqual(options(new), options(json.loads(json.dumps(new))))
            with self.assertRaises(ValueError): new_frozen()
        self.assertEqual(fingerprint(new), before)

    def test_unknown_partial_or_changed_protocol_contract_fails_closed_without_upgrading_legacy(self):
        frozen = new_frozen()
        for field in ('target_protocol_contract', 'target_protocol_contract_hash', 'writer_target_protocol'):
            changed = deepcopy(frozen); del changed[field]
            with self.subTest(field=field), self.assertRaises(ValueError): frozen_target_protocol(changed)
        changed = deepcopy(frozen); changed['target_protocol_contract']['units'].remove('玩家')
        changed['target_protocol_contract_hash'] = fingerprint(changed['target_protocol_contract'])
        with self.assertRaises(ValueError): frozen_target_protocol(changed)
        changed['target_protocol_contract']['version'] = []
        with self.assertRaises(ValueError): frozen_target_protocol(changed)
        self.assertEqual(frozen_target_protocol(frozen_fixture()), V12)
        with self.assertRaises(ValueError): target_protocol_options('postwrite-target-future')

    def test_registration_new_fields_are_not_required_and_reuse_templates_cannot_cross_protocols(self):
        packet = packet_fixture(); owners = [b['id'] for b in registration.fragments(BODY)]
        raw = registration_fixture(); before = deepcopy(raw)
        new = registration.registration_payload(BODY, owners, packet, previous=raw, **options())
        old = registration.registration_payload(BODY, owners, packet, previous=raw)
        self.assertEqual(new['protocol'], V13)
        self.assertNotEqual(new['registration_reuse_template']['hash'], old['registration_reuse_template']['hash'])
        self.assertEqual(registration.validate_registration(raw, BODY, owners, packet,
            delivered_refs=[u['ref'] for u in packet['source_units']], **options())['items'], validated_items())
        reused = {**deepcopy(raw), 'registration_template_hash': new['registration_reuse_template']['hash'],
                  'items': [{'item_id': item['item_id'], 'reuse_previous_registration': True} for item in raw['items']]}
        accepted = registration.validate_registration(reused, BODY, owners, packet,
            delivered_refs=[u['ref'] for u in packet['source_units']], previous_registration=raw,
            reuse_template=new['registration_reuse_template'], **options())
        self.assertEqual(accepted['items'], validated_items())
        with self.assertRaises(ValueError):
            registration.validate_registration(reused, BODY, owners, packet,
                delivered_refs=[u['ref'] for u in packet['source_units']], previous_registration=raw,
                reuse_template=old['registration_reuse_template'], **options())
        self.assertEqual(raw, before)

    def test_packing_protocol_hashes_integer_actor_comparison_and_mixed_batch_rejection(self):
        packet = packet_fixture(); item = validated_items()[0]
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            old = packing.admit_item(item, BODY, packet, '固定规则')[0][0]
            new = packing.admit_item(item, BODY, packet, '固定规则', **options())[0][0]
            self.assertNotEqual(old['snapshot_hash'], new['snapshot_hash'])
            self.assertEqual(new['snapshot']['protocol'], V13)
            self.assertEqual(new['snapshot']['rules_version'], V13)
            with self.assertRaises(ValueError): packing.batch_request([old, new], '固定规则', old['snapshot']['route'])
            body = '# 合成报告\n\nR2玩家认为增益只有5%。'
            personal = validated_items(body)[0]; personal['target'] = 'R002认为增益只有5%。'
            with self.assertRaises(ValueError): packing.admit_item(personal, body, packet, '固定规则')
            self.assertTrue(packing.admit_item(personal, body, packet, '固定规则', **options())[0])
            forged = deepcopy(new); forged['snapshot']['protocol_contract']['fingerprint'] = 'wrong'
            forged['snapshot_hash'] = fingerprint(forged['snapshot'])
            with self.assertRaises(ValueError): packing.validate_snapshot(forged)

    def test_local_quantity_and_metadata_inputs_record_their_actual_protocol(self):
        packet = packet_fixture()
        task = {'id': 'count', 'mode': 'objective', 'question_keys': ['1'], 'population': 'all',
                'count_method': 'nonempty', 'reported_count': 3}
        players, units = results.quantity_scope(task, packet)
        old = results.exact_quantity(task, packet, players, units)
        new = results.exact_quantity(task, packet, players, units, **options())
        self.assertEqual(old['computed'], new['computed'])
        self.assertEqual(new['input_snapshot']['rules'], V13)
        self.assertNotEqual(old['input_hash'], new['input_hash'])
        packet, body, raw = metadata_quantity_fixture()
        item = registration.validate_registration(raw, body, [b['id'] for b in registration.fragments(body)], packet,
            delivered_refs=[u['ref'] for u in registration.registration_sources(packet)])['items'][0]
        quantity = {**item['quantity'], 'id': item['id']}
        self.assertEqual(results.exact_metadata_quantity(quantity, packet, **options())['input_snapshot']['rules'], V13)


class ProtocolLifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.store = JobStore(self.folder/'jobs')
        for obj, name, value in ((config, 'FEISHU_LOGIN_REQUIRED', False),
                (config, 'REPORT_AUDIT_CAPABILITIES', capabilities()), (config, 'REPORT_AUDIT_RETRY_SECONDS', 0),
                (history_storage, 'HISTORY_FILE', str(self.folder/'history.json')),
                (history_storage, 'DATA_DIR', str(self.folder)),
                (usage_storage, 'USER_LLM_USAGE_FILE', str(self.folder/'usage.json'))):
            self.stack.enter_context(patch.object(obj, name, value))
        self.seen = []

    def create(self, protocol=V13, name=None, *, body=BODY, frozen=None):
        frozen = frozen or (new_frozen() if protocol == V13 else freeze_inputs(session()))
        entry = {'id': name or uuid.uuid4().hex, 'mode': 'standard', 'report_mode': 'insight',
                 'owner_key': 'local:anonymous', 'owner_name': '本地操作者'}
        version = report_versions.append_report_version(entry, {'report_mode': 'insight', 'report_style': 'full',
            'report_md': body, 'input_snapshot': frozen, 'report_audit': {'protocol': protocol}}, kind='initial')
        history_storage.mutate_history(lambda rows: rows.append(entry))
        return jobs.create_job(version, history_id=entry['id'], login=None, prompts=PROMPTS,
            writer_state={'draft': body, 'calls': []}, store=self.store)

    async def collect(self, messages, **kwargs):
        payload = json.loads(messages[1]['content']); self.seen.append(deepcopy(payload))
        call_id = uuid.uuid4().hex
        await kwargs['on_attempt_event']({'status': 'started', 'call_id': call_id, 'protocol': 'messages'})
        if 'owner_fragments' in payload:
            value = registration_fixture()
        else:
            value = {'results': [{'task_id': t['task_id'], 'task_snapshot_hash': t['task_snapshot_hash'],
                'execution_status': 'completed', 'verdict': 'supported', 'risk': 'none', 'reason': '合成固定材料',
                'source_refs': t['allowed_source_refs'], 'precision': t['precision'], 'citation_issues': []}
                for t in payload['tasks']]}
        await kwargs['on_attempt_event']({'status': 'completed', 'call_id': call_id, 'protocol': 'messages',
            'finish_reason': 'end_turn', 'usage_complete': True,
            'usage': {'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12}})
        return json.dumps(value, ensure_ascii=False), kwargs['models'][0]

    async def test_actual_mixed_jobs_publish_and_recover_without_mutating_saved_tasks_or_recalling_completed_work(self):
        old, new = self.create(V12), self.create(V13)
        for job in (old, new):
            await jobs.run_job(job['id'], store=self.store, collect=self.collect, get_key=lambda _: 'synthetic',
                               publish=report_history.publish_target_audit_job)
            done = self.store.read(job['id'])
            self.assertEqual(done['state'], 'ended', done['reason'])
            self.assertEqual(jobs.job_view(done)['protocol'], job['protocol'])
            self.assertTrue(all(t['snapshot']['protocol'] == job['protocol'] for t in done['tasks'].values()))
            self.assertEqual(report_history.require_target_audit_binding(done, None)['report_audit']['job_id'], job['id'])
        before = deepcopy(self.store.read(old['id']))
        calls = len(self.seen)
        with patch.object(schema, 'CURRENT_TARGET_RULES_CONTRACT', 'future-not-published'):
            for job in (old, new):
                await jobs.run_job(job['id'], store=JobStore(self.store.root), collect=self.collect, get_key=lambda _: 'synthetic')
        self.assertEqual(len(self.seen), calls)
        after = self.store.read(old['id'])
        # An explicit run may renew execution metadata/revision, as before.
        # Frozen work, completed results and usage must remain byte-equivalent.
        for field in ('protocol', 'body', 'body_hash', 'frozen', 'prompts', 'routes', 'tasks', 'items',
                      'ledger', 'calls', 'stage_contracts', 'comparison_validation'):
            self.assertEqual(after[field], before[field], field)
        self.assertEqual({p['protocol'] for p in self.seen}, {V12, V13})

    async def test_actual_resume_keeps_completed_results_and_unknown_spend(self):
        from app.schemas.report_audit import AuditActionRequest
        job = self.create(); failed = False
        async def partial(messages, **kwargs):
            nonlocal failed
            payload = json.loads(messages[1]['content'])
            if 'tasks' in payload and not failed:
                failed = True
                call = uuid.uuid4().hex
                await kwargs['on_attempt_event']({'status': 'started', 'call_id': call, 'protocol': 'messages'})
                await kwargs['on_attempt_event']({'status': 'failed', 'call_id': call, 'protocol': 'messages', 'usage_complete': False})
                raise RuntimeError('合成断线')
            return await self.collect(messages, **kwargs)
        with patch.object(config, 'REPORT_AUDIT_MAX_ATTEMPTS', 1):
            await jobs.run_job(job['id'], store=self.store, collect=partial, get_key=lambda _: 'synthetic')
        first = self.store.read(job['id']); tasks = deepcopy(first['tasks'])
        with patch.object(jobs, 'require_background_llm_api_key', return_value='synthetic'):
            jobs.continue_job(job['id'], None, AuditActionRequest(version=1, idempotency_key='v13-resume'), store=self.store)
        await jobs.run_job(job['id'], store=JobStore(self.store.root), collect=self.collect, get_key=lambda _: 'synthetic')
        final = self.store.read(job['id'])
        self.assertEqual(final['state'], 'ended', final['reason'])
        self.assertEqual(sum('owner_fragments' in p for p in self.seen), 1)
        for key, task in tasks.items(): self.assertEqual(final['tasks'][key]['snapshot_hash'], task['snapshot_hash'])
        self.assertTrue(any(row['usage'] is None and not row['usage_complete'] for row in final['ledger']))

    async def test_existing_scope_execution_and_aggregation_use_v13_contract_without_enabling_new_thresholds(self):
        body = '# 合成报告\n\n多数玩家认可玩法。'
        frozen = new_frozen(); frozen['postwrite_packet'] = packet_fixture()
        frozen['packet_fingerprint'] = fingerprint(frozen['postwrite_packet'])
        raw = registration_fixture(body); item = raw['items'][0]
        item.update(kind='quantity', original_citations=[], required_checks=['source', 'quantity'],
            required_source_refs=['q1/r2', 'q1/r3', 'q1/r4'], quantity={'question_keys': ['1'], 'mode': 'subjective',
                'count_method': 'semantic', 'population': 'all', 'predicate': '认可玩法', 'scope_text': '多数',
                'comparison_targets': []})
        job = self.create(body=body, frozen=frozen)
        async def collect(messages, **kwargs):
            payload = json.loads(messages[1]['content'])
            answer, model = await self.collect(messages, **kwargs)
            if 'owner_fragments' in payload: return json.dumps(raw, ensure_ascii=False), model
            value = json.loads(answer)
            for row, task in zip(value['results'], payload['tasks']):
                if task['stage'] == 'scope': row.update(interval=[2, 2], comparison_intervals=[])
            return json.dumps(value, ensure_ascii=False), model
        await jobs.run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic')
        done = self.store.read(job['id'])
        self.assertEqual(done['state'], 'ended', done['reason'])
        scope_tasks = [t for t in done['tasks'].values() if t['snapshot']['stage'] == 'scope']
        self.assertTrue(scope_tasks)
        self.assertTrue(all(t['snapshot']['stage_contract_hash'] == packing.stage_contract('scope', **options(frozen))
                            for t in scope_tasks))
        aggregate = next(iter(done['items'].values()))['scope_result']
        self.assertTrue(aggregate['complete']); self.assertEqual(aggregate['interval'], [2, 2])
        self.assertEqual(aggregate['stage_contract_hash'], packing.stage_contract('scope', **options(frozen)))

    async def test_resume_dispatches_only_the_missing_B_item_and_preserves_completed_receipt(self):
        from app.schemas.report_audit import AuditActionRequest
        job = self.create(); first_b = True
        async def partial(messages, **kwargs):
            nonlocal first_b
            raw, model = await self.collect(messages, **kwargs)
            if 'tasks' in json.loads(messages[1]['content']) and first_b:
                first_b = False; value = json.loads(raw); value['results'] = value['results'][:1]
                return json.dumps(value, ensure_ascii=False), model
            return raw, model
        with patch.object(config, 'REPORT_AUDIT_MAX_ATTEMPTS', 1):
            await jobs.run_job(job['id'], store=self.store, collect=partial, get_key=lambda _: 'synthetic')
        saved = self.store.read(job['id'])
        completed = {key: deepcopy(t) for key, t in saved['tasks'].items() if t['state'] == 'completed'}
        self.assertEqual(len(completed), 1)
        seen = len(self.seen)
        with patch.object(jobs, 'require_background_llm_api_key', return_value='synthetic'):
            jobs.continue_job(job['id'], None, AuditActionRequest(version=1, idempotency_key='missing-only'), store=self.store)
        await jobs.run_job(job['id'], store=self.store, collect=self.collect, get_key=lambda _: 'synthetic')
        final = self.store.read(job['id'])
        self.assertEqual(final['state'], 'ended', final['reason'])
        for key, task in completed.items(): self.assertEqual(final['tasks'][key], task)
        self.assertTrue(self.seen[seen:])
        self.assertFalse(any(t['task_id'] in completed for p in self.seen[seen:] for t in p.get('tasks', [])))

    async def test_new_entry_uses_labels_but_saved_legacy_base_keeps_original_protocol(self):
        from tests.test_report_postwrite_flow import runtime, events
        source = session(); frozen_calls = []; requests = []
        original = survey_service.freeze_postwrite_inputs
        # Capture an input boundary while executing the actual freeze function.
        def freezing(*args, **kwargs):
            frozen_calls.append(deepcopy(kwargs)); return original(*args, **kwargs)
        async def writer(messages, **kwargs):
            requests.append(deepcopy(messages)); return BODY, config.LLM_POSTWRITE_MODEL
        with runtime(source, writer), patch.object(survey_service, '_use_target_audit', return_value=True), \
                patch.object(survey_service, 'freeze_postwrite_inputs', side_effect=freezing), \
                patch.object(survey_service, '_get_prompt_text', side_effect=lambda key:
                    config.DEFAULT_POSTWRITE_WRITER_V13 if key == 'postwrite_v13_writer_system' else '合成规则'), \
                patch('app.services.report_audit_jobs.JobStore', side_effect=lambda: self.store), \
                patch('app.services.report_audit_jobs.create_job', wraps=jobs.create_job):
            output = events([e async for e in survey_service.report_stream('new-target-entry', None)])
        done = next(e for e in output if e['type'] == 'report_done')
        self.assertEqual(frozen_calls, [{'target_protocol': V13}])
        self.assertEqual(done['report_audit']['protocol'], V13)
        self.assertIn('player_report_labels', json.loads(requests[0][1]['content']))
        self.assertIn('R006认为', requests[0][0]['content'])
        # Existing v1.2 versions never acquire the new freeze argument/table.
        old = self.create(V12)
        self.assertEqual(frozen_target_protocol(old['frozen']), V12)
        self.assertNotIn('player_report_labels', writer_payload(old['frozen']))

    async def test_pending_saved_bodies_of_both_protocols_attach_without_rewriting_writer_runs(self):
        from app.storage import report_postwrite_runs as runs, report_audit_jobs as job_storage
        writer_runs = RunStore(self.folder/'report_postwrite_runs'); expected = {}
        for protocol in (V12, V13):
            job = self.create(protocol)
            record = writer_runs.create({'frozen': job['frozen'], 'protocol': protocol}, {'draft': BODY, 'calls': []})
            before = writer_runs.load(record); expected[record] = before
            def pending(rows):
                entry = next(e for e in rows if e['id'] == job['locator']['history_id'])
                report_versions.update_report_version(entry, 1, report_audit={'protocol': protocol,
                    'writer_run_id': record, 'target_prompts': PROMPTS, 'status': 'registration_pending'})
            history_storage.mutate_history(pending)
        with patch.object(runs, 'DATA_DIR', str(self.folder)), patch.object(job_storage, 'DATA_DIR', str(self.folder)):
            await report_history.recover_pending_target_audits()
        for record, before in expected.items(): self.assertEqual(writer_runs.load(record), before)
        for entry in history_storage._load_history():
            audit = report_versions.resolve_report_version(entry)['report_audit']
            self.assertTrue(audit['job_id']); self.assertIn(audit['protocol'], (V12, V13))

    def test_binding_guards_reject_cross_protocol_downgrade_and_stale_history_cannot_erase_newer_audit(self):
        job = self.create(); before = self.store.read(job['id'])
        with self.assertRaises(ValueError): jobs._mutate(self.store, job['id'], lambda row: row.update(protocol=V12))
        self.assertEqual(self.store.read(job['id']), before)
        altered = deepcopy(job); altered['frozen'] = freeze_inputs(session())
        with self.assertRaises(ValueError): jobs._guard(altered)
        altered = deepcopy(job)
        del altered['frozen']['target_protocol_contract']; del altered['frozen']['target_protocol_contract_hash']
        with self.assertRaises(ValueError): jobs._guard(altered)
        source = history_storage._load_history()[0]
        wrong = {'protocol': V12, 'job_id': job['id'], 'revision': 1, 'status': 'queued'}
        with self.assertRaises(ValueError): report_versions.update_target_audit_version(source, 1, wrong,
            body_hash=job['body_hash'], job_id=job['id'])
        newer = {'report_audit': {'protocol': V13, 'job_id': job['id'], 'revision': 5}}
        older = {'report_audit': {'protocol': V13, 'job_id': job['id'], 'revision': 2}}
        self.assertTrue(report_history._history_has_newer_target_audit(newer, older))
        self.assertTrue(report_history._history_has_newer_target_audit(newer, {'report_audit': wrong}))

    def test_usage_projection_is_idempotent_for_both_protocols_and_preserves_unknown_usage(self):
        from app.core.security import _owner_from_login
        login = {'email': 'protocol-offline@example.invalid', 'open_id': 'protocol-offline', 'name': '合成用户'}
        for protocol, identifier in ((V12, 'a'*32), (V13, 'b'*32)):
            job = {'id': identifier, 'protocol': protocol, 'revision': 2, 'owner_login': login,
                'owner_key': _owner_from_login(login)['owner_key'], 'state': 'ended', 'calls': [],
                'ledger': [{'phase': 'meaning', 'attempt_id': identifier, 'logical_id': identifier,
                            'status': 'failed', 'usage_complete': False, 'usage': None}]}
            llm_usage.sync_report_audit_usage(job); llm_usage.sync_report_audit_usage(job)
        records = llm_usage.get_user_llm_usage(login, period='all')['records']
        self.assertEqual(len(records), 2)
        self.assertTrue(all(row['usage_missing_call_count'] == 1 for row in records))


def write_browser_fixture(destination):
    """Self-contained real-DOM acceptance, no CDN, application, or user data."""
    guard = ensure_offline_environment(); destination = Path(destination).resolve()
    if not destination.is_relative_to(guard.root): raise ValueError('合成页面必须隔离')
    destination.mkdir(parents=True, exist_ok=True)
    repo = Path(__file__).resolve().parents[1]
    review = (repo/'static/js/features/report-postwrite-review.js').read_text(encoding='utf-8')
    report = (repo/'static/js/features/report.js').read_text(encoding='utf-8')
    match = re.search(r'^function applyTargetAuditAttachment\(.*?^}', report, re.M | re.S)
    if not match: raise ValueError('实际挂载函数缺失')
    body = '# 合成报告\n\nR002认为玩法有趣。'
    script = '''const checks=[]; const check=(value,name)=>{if(!value)throw Error(name);checks.push(name)};
    let current=null; const activeVersionNumber=()=>1, activeReportCtx=()=>current;
    function renderPostwriteAudit(ctx){PostwriteReview.render(document.querySelector('#panel'),PostwriteReview.build(ctx))}
    const renderComparisonValidation=()=>{},updateReportActionAvailability=()=>{},applyQAAvailability=()=>{};
    try { for(const protocol of ['postwrite-target-v1.2','postwrite-target-v1.3']) {
      const body=BODY; document.querySelector('#body').textContent=body;
      current={reportMd:body,reportAudit:{protocol,body_hash:'same',status:'registration_pending',items:[]}};
      const audit={protocol,body_hash:'same',version:1,job_id:'synthetic',revision:2,status:'ended',registration_complete:true,items:[]};
      check(!applyTargetAuditAttachment(current,{type:'report_audit_attached',body_hash:'same',version:1,
        report_audit:{...audit,protocol:protocol.endsWith('1.2')?'postwrite-target-v1.3':'postwrite-target-v1.2'}}),protocol+' rejects mixed attachment');
      check(applyTargetAuditAttachment(current,{type:'report_audit_attached',body_hash:'same',version:1,report_audit:audit}),protocol+' attaches');
      check(document.querySelector('#panel').textContent.length>0,protocol+' renders real DOM');
      check(document.querySelector('#body').textContent===body,protocol+' preserves body');
    } window.PROTOCOL_DOM_RESULT={passed:true,checks}; document.querySelector('#status').textContent='PASS '+checks.length;
    } catch(error) {window.PROTOCOL_DOM_RESULT={passed:false,checks,error:String(error)};document.querySelector('#status').textContent='FAIL '+error}'''
    script = script.replace('const body=BODY;', 'const body='+json.dumps(body, ensure_ascii=False)+';')
    html = '<!doctype html><meta charset="utf-8"><title>协议隔离合成验收</title><h1 id="status">运行中</h1><pre id="body"></pre><section id="panel"></section>'
    for code in (review, match.group(), script): html += '<script>'+code.replace('</script', '<\\/script')+'</script>'
    (destination/'index.html').write_text(html, encoding='utf-8')
    (destination/'fixture-source-sha256.json').write_text(json.dumps({'review': fingerprint(review), 'report': fingerprint(report)}, indent=2), encoding='utf-8')
    return {'path': str(destination/'index.html'), 'real_model_calls': 0}
