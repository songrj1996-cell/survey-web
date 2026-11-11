"""Durable normal completion, fencing, attempt bounds and unknown-usage tests."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid
import multiprocessing

from app.core import config
from app.schemas.report_audit import TARGET_PROTOCOL
from app.services.report_audit_jobs import create_job, run_job, claim_job, job_view, _mutate
from app.services.report_audit_jobs import _invoke, authorize_job, continue_job
from app.services.report_audit_packing import route_for, request_messages
from app.schemas.report_audit import AuditActionRequest
from fastapi import HTTPException
from app.services.report_audit_usage import summary, record_event
from app.storage.report_audit_jobs import JobStore, RevisionConflict
from tests.test_report_audit_target_contracts import BODY, frozen_fixture, registration_fixture, capabilities, registration_notes_fixture
from tests.test_report_audit_target_contracts import METADATA_BODY, metadata_packet_fixture, metadata_registration_fixture
from app.services.report_postwrite_inputs import fingerprint
from app.services.report_audit_registration import fragments, STATISTICS_METADATA_REF, REGISTRATION_CONTRACT


def _increment_record(root, identifier, times):
    store = JobStore(root)
    for _ in range(times):
        store.mutate(identifier, lambda record: record.update(counter=record.get("counter", 0) + 1))


def _claim_record(root, identifier, output):
    output.put(claim_job(identifier, store=JobStore(root)))


def create_fixture(store):
    version = {"report_md": BODY, "input_snapshot": frozen_fixture(), "version": 1}
    prompts = {"registration": "C登记", "supplement": "A独立补充", "verifier": "B核验"}
    return create_job(version, history_id="synthetic", login=None, prompts=prompts, writer_state={"draft": BODY, "calls": []}, store=store)


class JobTests(unittest.IsolatedAsyncioTestCase):
    def _b20_job(self, history='synthetic-b20'):
        from app.services import report_audit_jobs as jobs
        from app.storage import llm_usage as usage_storage
        for target, name, value in ((usage_storage, 'USER_LLM_USAGE_FILE', str(self.store.root.parent / 'personal.json')),
                                    (jobs, 'require_permission', lambda *args, **kwargs: None),
                                    (config, 'REPORT_AUDIT_MAX_ATTEMPTS', 1)):
            change = patch.object(target, name, value); change.start(); self.addCleanup(change.stop)
        self.b20_login = {'email': 'offline-b20@example.invalid', 'open_id': 'offline-b20-user', 'name': '离线合成用户'}
        return create_job({'report_md': BODY, 'input_snapshot': frozen_fixture(), 'version': 1}, history_id=history,
            login=self.b20_login, prompts={'registration': 'C', 'supplement': 'A', 'verifier': 'B'},
            writer_state={'draft': BODY, 'calls': []}, store=self.store)

    def _b20_records(self):
        from app.services import llm_usage
        return llm_usage.get_user_llm_usage(self.b20_login, period='all')['records']

    async def test_B20_actual_default_adapter_accounts_C_A_B_without_outer_recorder(self):
        from unittest.mock import AsyncMock
        from app.core.llm_context import bind_llm_attempt_observer
        from app.integrations import llm_client
        job = self._b20_job(); stages = []
        async def request(client, messages, model, protocol, max_tokens, reasoning, observation, **options):
            payload = json.loads(messages[1]['content'])
            if 'owner_fragments' in payload:
                stages.append('C'); value = registration_fixture()
                value['items'][0]['gaps'] = [{'gap_id': 'b20', 'kind': 'core_source_unclear', 'detail': '历史实际用据未明确'}]
            elif 'supplement_id' in payload:
                stages.append('A')
                value = {'supplement_id': payload['supplement_id'], 'known_scope': payload['known_scope'],
                    'disclosure_status': 'unavailable', 'unavailable_reason': '合成来源不可追溯'}
            else:
                stages.append('B')
                value = {'results': [{'task_id': task['task_id'], 'task_snapshot_hash': task['task_snapshot_hash'],
                    'execution_status': 'completed', 'verdict': 'supported', 'risk': 'none', 'reason': '合成允许来源',
                    'source_refs': task['allowed_source_refs'], 'precision': task['precision'], 'citation_issues': []}
                    for task in payload['tasks']]}
            observation.finish_reason = 'end_turn'; observation.http_status = 200
            return llm_client._LLMResult(json.dumps(value, ensure_ascii=False), model,
                {'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12}, True)
        outer = AsyncMock()
        with patch.object(llm_client, '_request_once', side_effect=request), \
                patch.object(llm_client, 'LLM_API_BASE', 'http://synthetic.invalid'), \
                patch.object(llm_client, '_protocol_order', return_value=['messages']), bind_llm_attempt_observer(outer):
            await run_job(job['id'], store=self.store, get_key=lambda _: 'synthetic-key')
        record, = self._b20_records()
        self.assertEqual(sorted(stages), ['A', 'B', 'C'])
        self.assertEqual((record['call_count'], record['total_tokens']), (3, 36))
        self.assertEqual(len(self.store.read(job['id'])['ledger']), 3)
        outer.assert_not_awaited()  # A request-scoped recorder must not double-account a durable job.
        self.assertEqual(self.store.read(job['id'])['body'], BODY)

    async def test_B20_resume_and_process_cache_reset_keep_one_record_and_unknown_usage(self):
        from app.services import report_audit_jobs as jobs
        job = self._b20_job()
        async def fail_B(messages, **options):
            payload = json.loads(messages[1]['content'])
            if 'tasks' not in payload: return await self.collector(messages, **options)
            call_id = uuid.uuid4().hex
            await options['on_attempt_event']({'status': 'started', 'call_id': call_id, 'protocol': 'messages'})
            await options['on_attempt_event']({'status': 'failed', 'call_id': call_id, 'protocol': 'messages',
                                             'usage': None, 'usage_complete': False})
            raise RuntimeError('synthetic failure')
        await run_job(job['id'], store=self.store, collect=fail_B, get_key=lambda _: 'synthetic')
        first, = self._b20_records()
        self.assertEqual((first['call_count'], first['usage_missing_call_count']), (2, 1))
        getattr(jobs, '_PERSONAL_USAGE_SYNC', {}).clear()  # No process-local dedup state survives a restart.
        with patch.object(jobs, 'require_background_llm_api_key', return_value='synthetic'):
            continue_job(job['id'], self.b20_login, AuditActionRequest(version=1, idempotency_key='b20-resume'), store=self.store)
        await run_job(job['id'], store=self.store, collect=self.collector, get_key=lambda _: 'synthetic')
        final, = self._b20_records()
        self.assertEqual(final['id'], first['id'])
        self.assertEqual((final['call_count'], final['total_tokens'], final['usage_missing_call_count']), (3, 240, 1))
        self.assertEqual(final['status'], 'completed')
        await run_job(job['id'], store=self.store, collect=lambda *args, **kwargs: self.fail('no model replay'))
        self.assertEqual(self._b20_records(), [final])

    async def test_B20_duplicate_completed_events_count_once(self):
        job = self._b20_job()
        async def duplicate(messages, **options):
            original = options['on_attempt_event']
            async def forward(event):
                await original(event)
                if event['status'] == 'completed': await original(deepcopy(event))
            return await self.collector(messages, **{**options, 'on_attempt_event': forward})
        await run_job(job['id'], store=self.store, collect=duplicate, get_key=lambda _: 'synthetic')
        record, = self._b20_records()
        self.assertEqual((record['call_count'], record['total_tokens']), (2, 240))

    async def test_B20_terminal_job_reconciles_personal_save_failure_without_model_replay(self):
        from unittest.mock import AsyncMock
        from app.services import report_audit_jobs as jobs, report_history
        from app.storage.llm_usage import UsageStorageError
        job = self._b20_job()
        with patch.object(jobs, 'sync_report_audit_usage', side_effect=UsageStorageError('synthetic storage failure'), create=True):
            await run_job(job['id'], store=self.store, collect=self.collector, get_key=lambda _: 'synthetic')
        done = self.store.read(job['id'])
        self.assertEqual(done['state'], 'ended')
        self.assertEqual(self._b20_records(), [])
        getattr(jobs, '_PERSONAL_USAGE_SYNC', {}).clear()
        async def received():
            while not self._b20_records(): await asyncio.sleep(0.01)
        with patch.object(jobs, 'JobStore', return_value=self.store), \
                patch.object(report_history, 'recover_pending_target_audits', new_callable=AsyncMock), \
                patch.object(jobs, 'run_job', new_callable=AsyncMock) as run:
            async with jobs.audit_jobs_lifespan(None):
                await asyncio.wait_for(received(), timeout=2)
            run.assert_not_awaited()
        record, = self._b20_records()
        self.assertEqual((record['call_count'], record['total_tokens']), (2, 240))
        self.assertEqual(self.store.read(job['id'])['ledger'], done['ledger'])

    async def test_B15_rejected_ambiguous_registration_never_dispatches_B_then_corrects_one_span(self):
        from app.services import report_audit_jobs as jobs
        from tests.test_report_audit_target_contracts import B15OccurrenceContracts
        body, raw = B15OccurrenceContracts().fixture()
        job = create_job({'report_md': body, 'input_snapshot': frozen_fixture(), 'version': 1}, history_id='synthetic',
            login=None, prompts={'registration': 'C登记', 'supplement': 'A补充', 'verifier': 'B核验'},
            writer_state={'draft': body, 'calls': []}, store=self.store)
        token = claim_job(job['id'], store=self.store)
        parent = next(iter(job['registrations']))
        answers = [deepcopy(raw), deepcopy(raw)]
        original = raw['items'][0]['original']; start = body.rfind(original)
        answers[1]['items'][0]['original_span'] = {'start': start, 'end': start + len(original), 'offset_unit': 'unicode_codepoints'}
        calls = []
        async def collect(messages, **options):
            payload = json.loads(messages[1]['content'])
            self.assertIn('owner_fragments', payload)
            calls.append(payload)
            identifier = 'synthetic-C-' + str(len(calls))
            await options['on_attempt_event']({'status': 'started', 'call_id': identifier, 'protocol': 'messages'})
            await options['on_attempt_event']({'status': 'completed', 'call_id': identifier, 'protocol': 'messages',
                'finish_reason': 'end_turn', 'usage_complete': True, 'usage': {'input_tokens': 1, 'output_tokens': 1, 'total_tokens': 2}})
            return json.dumps(answers.pop(0), ensure_ascii=False), options['models'][0]
        await jobs._registration_step(job['id'], token, parent, store=self.store, collect=collect, get_key=lambda _: 'synthetic')
        rejected = self.store.read(job['id'])
        self.assertEqual(rejected['items'], {})
        self.assertEqual(rejected['tasks'], {})
        self.assertIn('唯一位置', json.dumps(rejected['registrations'][parent]['previous'], ensure_ascii=False))
        await jobs._registration_step(job['id'], token, parent, store=self.store, collect=collect, get_key=lambda _: 'synthetic')
        accepted = self.store.read(job['id'])
        self.assertEqual(len(accepted['items']), 1)
        self.assertTrue(accepted['tasks'])
        self.assertEqual(next(iter(accepted['items'].values()))['locations'][0]['start'], start)
        self.assertEqual(accepted['body'], body)
        self.assertEqual(len(calls), 2)

    async def _b01_ready(self):
        """Freeze two independent B tasks without dispatching either of them."""
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        token = claim_job(job['id'], store=self.store)
        parent = next(iter(job['registrations']))
        await jobs._registration_step(job['id'], token, parent, store=self.store,
                                      collect=self.collector, get_key=lambda _: 'synthetic')
        self.store.mutate(job['id'], lambda row: row['lease'].update(expires_at=0))
        return self.store.read(job['id'])

    def _b01_single_batches(self, tasks, policy, route):
        from app.services.report_audit_packing import batch_request
        return [batch_request([task], policy, route) for task in tasks], []

    async def _b01_until(self, predicate):
        async def poll():
            while not predicate():
                await asyncio.sleep(0.01)
        await asyncio.wait_for(poll(), timeout=3)

    async def _b01_stop_while_waiting(self, immediate_resume):
        from app.services import report_audit_jobs as jobs
        job = await self._b01_ready()
        self.store.mutate(jobs._SLOTS_ID, lambda row: row['slots'].update({
            'synthetic-other-report': {'job_id': 'other', 'token': 'other',
                                       'expires_at': jobs._timestamp() + 900}}))
        started, release, requests = asyncio.Event(), asyncio.Event(), []
        previous = set(asyncio.all_tasks())
        async def collect(messages, **options):
            requests.append(json.loads(messages[1]['content'])['tasks'][0]['task_id'])
            observe = options['on_attempt_event']
            async def forward(event):
                await observe(event)
                if event['status'] == 'started':
                    started.set()
                    await release.wait()
            return await self.collector(messages, **{**options, 'on_attempt_event': forward})
        with patch.object(jobs, 'pack_tasks', side_effect=self._b01_single_batches), \
             patch.object(jobs, 'require_background_llm_api_key', return_value='synthetic'):
            worker = asyncio.create_task(run_job(job['id'], store=self.store, collect=collect,
                                                  get_key=lambda _: 'synthetic'))
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                await self._b01_until(lambda: bool(self.store.read(jobs._SLOTS_ID)['waiting']))
                stopped = jobs.stop_job(job['id'], None, store=self.store)
                if immediate_resume:
                    view = continue_job(job['id'], None, AuditActionRequest(version=1,
                        expected_revision=stopped['revision'], idempotency_key='B01-immediate'), store=self.store)
                    self.assertEqual(view['status'], 'cancelled')
                await asyncio.sleep(0.3)
                self.assertFalse(worker.done(), 'executor must await its in-flight response')
                self.assertGreater(self.store.read(job['id'])['lease']['expires_at'], jobs._timestamp())
                self.assertIsNone(claim_job(job['id'], store=self.store, at=jobs._timestamp() + 10000))
                release.set()
                await asyncio.wait_for(asyncio.shield(worker), timeout=3)
                done = self.store.read(job['id'])
                self.assertEqual(done['state'], 'cancelled')
                self.assertEqual(len(requests), 1)
                self.assertFalse(any(row['status'] == 'started' for row in done['ledger']))
                self.assertEqual(sum(t['state'] == 'completed' for t in done['tasks'].values()), 1)
                self.assertTrue(any(c['collection'] == 'tasks' and c.get('response') for c in done['calls']))
                self.assertEqual(done['lease']['expires_at'], 0)
                self.assertEqual(done['body_hash'], job['body_hash'])
                if immediate_resume:
                    finished = {key: deepcopy(task) for key, task in done['tasks'].items() if task['state'] == 'completed'}
                    continue_job(job['id'], None, AuditActionRequest(version=1,
                        expected_revision=done['revision'], idempotency_key='B01-after-drain'), store=self.store)
                    await run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic')
                    restored = self.store.read(job['id'])
                    self.assertEqual(restored['state'], 'ended', restored['reason'])
                    self.assertEqual(len(requests), 2)
                    self.assertEqual(len(set(requests)), 2, 'completed frozen task must not be sent twice')
                    for key, task in finished.items():
                        self.assertEqual(restored['tasks'][key], task)
            finally:
                release.set()
                await asyncio.gather(worker, return_exceptions=True)
                pending = set(asyncio.all_tasks()) - previous - {asyncio.current_task()}
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

    async def test_B01_stop_waiting_slot_then_immediate_continue_dispatches_once(self):
        await self._b01_stop_while_waiting(immediate_resume=True)

    async def test_B01_stopped_inflight_response_is_durably_saved(self):
        await self._b01_stop_while_waiting(immediate_resume=False)

    async def test_B01_step_exception_drains_other_response_before_releasing_lease(self):
        from app.services import report_audit_jobs as jobs
        job = await self._b01_ready()
        started, release = asyncio.Event(), asyncio.Event()
        original_step = jobs._b_step
        calls = []
        async def collect(messages, **options):
            calls.append(messages)
            started.set()
            await release.wait()
            return await self.collector(messages, **options)
        async def step(identifier, token, batch, **options):
            if batch['task_ids'][0] == next(iter(job['tasks'])):
                return await original_step(identifier, token, batch, **options)
            await started.wait()
            raise ValueError('synthetic independent step failure')
        with patch.object(jobs, 'pack_tasks', side_effect=self._b01_single_batches), \
             patch.object(jobs, '_b_step', side_effect=step):
            worker = asyncio.create_task(run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic'))
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                await asyncio.sleep(0.03)
                self.assertFalse(worker.done())
                self.assertGreater(self.store.read(job['id'])['lease']['expires_at'], jobs._timestamp())
            finally:
                release.set()
                await asyncio.gather(worker, return_exceptions=True)
                await asyncio.sleep(0.03)
            done = self.store.read(job['id'])
            self.assertEqual(done['state'], 'blocked')
            self.assertEqual(len(calls), 1)
            self.assertEqual(sum(t['state'] == 'completed' for t in done['tasks'].values()), 1)
            self.assertEqual(done['lease']['expires_at'], 0)

    async def test_B01_stop_between_slot_and_prepare_is_cancelled_without_dispatch(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        original = jobs._platform_slot
        async def stopped_slot(*args, **kwargs):
            ticket = await original(*args, **kwargs)
            jobs.stop_job(job['id'], None, store=self.store)
            return ticket
        async def forbidden(*args, **kwargs):
            self.fail('stopped prepare must not dispatch')
        with patch.object(jobs, '_platform_slot', side_effect=stopped_slot):
            await run_job(job['id'], store=self.store, collect=forbidden, get_key=lambda _: 'synthetic')
        done = self.store.read(job['id'])
        self.assertEqual(done['state'], 'cancelled')
        self.assertEqual(done['calls'], [])

    async def test_B01_stop_then_preflight_error_cannot_overwrite_cancelled(self):
        from app.services import report_audit_jobs as jobs
        for after_slot in (False, True):
            with self.subTest(after_slot=after_slot):
                with tempfile.TemporaryDirectory() as folder:
                    store = JobStore(Path(folder) / 'jobs')
                    job = create_fixture(store)
                    attempts = []
                    def key(_):
                        attempts.append(True)
                        if len(attempts) == (2 if after_slot else 1):
                            jobs.stop_job(job['id'], None, store=store)
                            raise HTTPException(428, 'synthetic permission check failure after stop')
                        return 'synthetic'
                    async def forbidden(*args, **kwargs):
                        self.fail('stopped preflight must not dispatch')
                    await run_job(job['id'], store=store, collect=forbidden, get_key=key)
                    done = store.read(job['id'])
                    self.assertEqual(done['state'], 'cancelled')
                    self.assertIn('已停止安排', done['reason'])
                    self.assertEqual(done['calls'], [])

    async def test_F5_inflight_B_directory_failure_preserves_response_without_redispatch(self):
        from app.storage import report_audit_jobs as storage
        job = await self._b01_ready()
        target = self.store.path(job['id'])
        actual_sync = storage._sync_directory
        started, release = asyncio.Event(), asyncio.Event()
        requests, failures = [], []
        async def collect(messages, **options):
            requests.append(json.loads(messages[1]['content'])['tasks'])
            started.set()
            await release.wait()
            return await self.collector(messages, **options)
        def failed_directory(path):
            current = json.loads(target.read_text(encoding='utf-8'))
            if any(call.get('collection') == 'tasks' and call['state'] == 'received' for call in current['calls']):
                failures.append(True)
                raise OSError('synthetic directory sync failed after B receipt replace')
            return actual_sync(path)
        worker = asyncio.create_task(run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic'))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            with patch.object(storage, '_sync_directory', side_effect=failed_directory):
                release.set()
                await asyncio.wait_for(asyncio.shield(worker), timeout=3)
        finally:
            release.set()
            await asyncio.gather(worker, return_exceptions=True)
        done = self.store.read(job['id'])
        self.assertTrue(failures)
        self.assertEqual(done['state'], 'ended', done['reason'])
        self.assertEqual(len(requests), 1)
        call = next(call for call in done['calls'] if call.get('collection') == 'tasks')
        self.assertEqual(call['state'], 'applied')
        self.assertTrue(call['response'])
        self.assertTrue(all(row['state'] == 'completed' for row in done['tasks'].values()))
        self.assertTrue(all(row['attempts'] == 1 for row in done['tasks'].values()))
        self.assertEqual([row['status'] for row in done['ledger']], ['completed', 'completed'])

    async def test_F5_saved_B_receipt_reclaim_reuses_cache_after_directory_warning(self):
        from app.storage import report_audit_jobs as storage
        job = await self._b01_ready()
        target = self.store.path(job['id'])
        actual_sync, actual_replace = storage._sync_directory, storage.os.replace
        receipt, interrupted, requests = [], [], []
        async def collect(messages, **options):
            requests.append(json.loads(messages[1]['content'])['tasks'])
            return await self.collector(messages, **options)
        def failed_directory(path):
            current = json.loads(target.read_text(encoding='utf-8'))
            call = next((row for row in current['calls'] if row.get('collection') == 'tasks' and row['state'] == 'received'), None)
            if call and not receipt:
                receipt.append(deepcopy(call))
                raise OSError('synthetic directory warning after successful receipt replacement')
            return actual_sync(path)
        def crash_before_apply(source, destination):
            if Path(destination) == target and receipt and not interrupted:
                pending = json.loads(Path(source).read_text(encoding='utf-8'))
                if any(row['logical_id'] == receipt[0]['logical_id'] and row['state'] == 'applied' for row in pending['calls']):
                    interrupted.append(True)
                    # Cancel at the filesystem boundary before applying the
                    # saved receipt. Business functions are never patched.
                    raise asyncio.CancelledError()
            return actual_replace(source, destination)
        with patch.object(storage, '_sync_directory', side_effect=failed_directory), \
                patch.object(storage.os, 'replace', side_effect=crash_before_apply):
            with self.assertRaises(asyncio.CancelledError):
                await run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic')
        saved = self.store.read(job['id'])
        self.assertTrue(receipt)
        self.assertEqual(interrupted, [True])
        self.assertEqual(saved['state'], 'running')
        self.assertFalse(saved['stop_requested'])
        self.assertEqual(saved['lease']['expires_at'], 0)
        call = next(row for row in saved['calls'] if row['logical_id'] == receipt[0]['logical_id'])
        self.assertEqual(call, receipt[0])
        self.assertEqual(call['state'], 'received')
        async def forbidden(*args, **kwargs):
            self.fail('saved B receipt must be reused without another model dispatch')
        await run_job(job['id'], store=JobStore(self.store.root), collect=forbidden, get_key=lambda _: 'synthetic')
        done = self.store.read(job['id'])
        self.assertEqual(done['state'], 'ended')
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(done['calls']), 2)  # Original C plus the one original B.
        self.assertEqual(done['cycle'], job['cycle'])
        self.assertTrue(all(row['attempts'] == 1 for row in done['tasks'].values()))
        self.assertEqual([row['status'] for row in done['ledger']], ['completed', 'completed'])
        self.assertEqual({key: row['snapshot'] for key, row in done['tasks'].items()},
                         {key: row['snapshot'] for key, row in job['tasks'].items()})

    def _f3_coordinator_dependencies(self, store, collect):
        """Use real storage, coordinator and run_job; fake only external boundaries."""
        from contextlib import ExitStack
        from unittest.mock import AsyncMock
        from app.services import report_audit_jobs as jobs, report_history
        stack = ExitStack()
        for replacement in (
            patch.object(jobs, 'JobStore', return_value=store),
            patch.object(jobs, '_LIVE', {}),
            patch.object(jobs, 'collect_chat_completion', side_effect=collect),
            patch.object(jobs, 'require_background_llm_api_key', return_value='synthetic'),
            patch.object(report_history, 'recover_pending_target_audits', new_callable=AsyncMock),
            patch.object(report_history, 'publish_target_audit_job', new_callable=AsyncMock),
        ):
            stack.enter_context(replacement)
        return stack

    async def _f3_wait_for_end(self, store, *identifiers):
        try:
            await self._b01_until(lambda: all(store.read(key).get('state') == 'ended' for key in identifiers))
        except TimeoutError:
            self.fail('healthy or repaired jobs were not actually dispatched and completed')

    async def test_F3_bad_json_and_missing_state_do_not_block_healthy_job(self):
        from app.services import report_audit_jobs as jobs
        for faults in (('json',), ('state',), ('json', 'state')):
            with self.subTest(faults=faults), tempfile.TemporaryDirectory() as directory:
                store = JobStore(Path(directory) / 'jobs')
                job = create_fixture(store)
                bad = {}
                for kind in faults:
                    identifier = ('1' if kind == 'json' else '2') * 32
                    self.assertLess(identifier, job['id'], 'bad record must precede healthy job in the scan')
                    path = store.path(identifier)
                    value = b'{broken synthetic JSON' if kind == 'json' else json.dumps({
                        'id': identifier, 'record_type': 'job', 'lease': {}}).encode('utf-8')
                    path.write_bytes(value)
                    bad[path] = value
                bad_mtimes = {path: path.stat().st_mtime_ns for path in bad}
                requests = []
                async def collect(messages, **options):
                    requests.append(messages)
                    return await self.collector(messages, **options)
                with self._f3_coordinator_dependencies(store, collect), \
                        patch.object(jobs, 'runtime_log', wraps=jobs.runtime_log) as logged:
                    async with jobs.audit_jobs_lifespan(None):
                        await self._f3_wait_for_end(store, job['id'])
                        for path, value in bad.items():
                            self.assertEqual(path.read_bytes(), value, 'coordinator must not repair or erase a bad file')
                        warnings = [row for row in logged.call_args_list if row.kwargs.get('scan_error')]
                        self.assertEqual({row.kwargs['filename'] for row in warnings}, {path.name for path in bad})
                        self.assertEqual(len(warnings), len(bad))
                done = store.read(job['id'])
                self.assertEqual(len(requests), 2, 'real C and B must both execute')
                self.assertTrue(done['tasks'])
                self.assertTrue(all(row['state'] == 'completed' for row in done['tasks'].values()))
                self.assertEqual(done['body'], job['body'])
                for path, value in bad.items():
                    self.assertTrue(path.exists())
                    self.assertEqual(path.read_bytes(), value)
                    self.assertEqual(path.stat().st_mtime_ns, bad_mtimes[path])

    async def test_F3_repaired_record_is_dispatched_on_next_scan_without_restart(self):
        from app.services import report_audit_jobs as jobs
        healthy = create_fixture(self.store)
        bad, originals, identifiers = {}, {}, []
        for kind in ('json', 'state'):
            job = create_job({'report_md': BODY, 'input_snapshot': frozen_fixture(), 'version': 1},
                history_id='synthetic-f3-repair-' + kind, login=None,
                prompts={'registration': 'C', 'supplement': 'A', 'verifier': 'B'},
                writer_state={'draft': BODY, 'calls': []}, store=self.store)
            identifier = job['id']; identifiers.append(identifier)
            path = self.store.path(identifier)
            originals[path] = path.read_bytes()
            if kind == 'json':
                bad[path] = b'{broken synthetic JSON'
            else:
                job.pop('state')
                bad[path] = json.dumps(job, ensure_ascii=False).encode('utf-8')
            path.write_bytes(bad[path])
        requests = []
        async def collect(messages, **options):
            requests.append(messages)
            return await self.collector(messages, **options)
        with self._f3_coordinator_dependencies(self.store, collect), \
                patch.object(jobs, 'runtime_log', wraps=jobs.runtime_log) as logged:
            async with jobs.audit_jobs_lifespan(None):
                await self._f3_wait_for_end(self.store, healthy['id'])
                for path, value in bad.items():
                    self.assertEqual(path.read_bytes(), value)
                self.assertEqual(len([row for row in logged.call_args_list if row.kwargs.get('scan_error')]), 2)
                # Only the test operator repairs these files. Keep this exact
                # coordinator alive and require dispatch on its next scans.
                for path, value in originals.items():
                    path.write_bytes(value)
                await self._f3_wait_for_end(self.store, *identifiers)
                self.assertEqual(len(requests), 6)
                for identifier in identifiers:
                    done = self.store.read(identifier)
                    self.assertTrue(done['tasks'])
                    self.assertEqual(len(done['ledger']), 2)
                    self.assertTrue(all(row['attempts'] == 1 for row in done['tasks'].values()))
                    self.assertTrue(all(row['state'] == 'completed' for row in done['tasks'].values()))

    async def test_F3_bad_record_warnings_are_once_per_failure_episode(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        identifier = '1' * 32
        path = self.store.path(identifier)
        path.write_bytes(b'{first invalid JSON')
        with self._f3_coordinator_dependencies(self.store, self.collector), \
                patch.object(jobs, 'runtime_log', wraps=jobs.runtime_log) as logged:
            def warnings():
                return [row for row in logged.call_args_list if row.kwargs.get('scan_error')]
            async with jobs.audit_jobs_lifespan(None):
                await self._f3_wait_for_end(self.store, job['id'])
                await asyncio.sleep(1.05)  # At least two more real coordinator scans.
                self.assertEqual(len(warnings()), 1)
                path.write_bytes(b'{different error text at a different position')
                await asyncio.sleep(0.55)
                self.assertEqual(len(warnings()), 1, 'changing exception text cannot evade file-based deduplication')
                # A repaired terminal record clears suppression without dispatch.
                repaired = deepcopy(self.store.read(job['id']))
                repaired.update(id=identifier)
                path.write_text(json.dumps(repaired, ensure_ascii=False), encoding='utf-8')
                await asyncio.sleep(0.55)
                final_bad = b'{new failure after a successful scan'
                path.write_bytes(final_bad)
                await self._b01_until(lambda: len(warnings()) == 2)
                self.assertTrue(all(row.kwargs['filename'] == path.name for row in warnings()))
                self.assertEqual(path.read_bytes(), final_bad)
                self.assertEqual(len(self.store.read(job['id'])['calls']), 2, 'completed healthy job must not replay')

    async def test_F2_child_collect_cancellation_reclaim_retries_frozen_B_once(self):
        job = await self._b01_ready()
        frozen = {key: (row['snapshot_hash'], deepcopy(row['snapshot'])) for key, row in job['tasks'].items()}
        requests = []
        async def collect(messages, **options):
            requests.append(deepcopy(json.loads(messages[1]['content'])))
            if len(requests) == 1:
                await options['on_attempt_event']({'status': 'started', 'call_id': uuid.uuid4().hex,
                                                   'protocol': 'messages'})
                raise asyncio.CancelledError()
            return await self.collector(messages, **options)
        with self.assertRaises(asyncio.CancelledError):
            await run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic')
        interrupted = self.store.read(job['id'])
        self.assertEqual(interrupted['state'], 'running')
        self.assertFalse(interrupted['stop_requested'])
        self.assertEqual(interrupted['lease']['expires_at'], 0)
        self.assertTrue(all(row['cycle_attempts'] == 1 for row in interrupted['tasks'].values()))
        self.assertEqual(interrupted['ledger'][-1]['status'], 'unknown')
        # Fresh execution claims the released persisted record, without continue_job.
        await run_job(job['id'], store=JobStore(self.store.root), collect=collect, get_key=lambda _: 'synthetic')
        done = self.store.read(job['id'])
        self.assertEqual(done['state'], 'ended', done['reason'])
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]['tasks'], requests[1]['tasks'])
        self.assertEqual({key: (row['snapshot_hash'], row['snapshot']) for key, row in done['tasks'].items()}, frozen)
        self.assertTrue(all((row['attempts'], row['cycle_attempts']) == (2, 2) for row in done['tasks'].values()))
        self.assertEqual(done['cycle'], job['cycle'])
        self.assertEqual([row['status'] for row in done['ledger']], ['completed', 'unknown', 'completed'])
        self.assertTrue(all(budget['total_attempts'] == budget['cycle_attempts'] for budget in done['attempt_budgets'].values()))

    async def test_F2_repeated_child_interruption_stops_at_original_three_attempts(self):
        job = await self._b01_ready()
        requests = []
        async def cancelled(messages, **options):
            requests.append(json.loads(messages[1]['content'])['tasks'])
            await options['on_attempt_event']({'status': 'started', 'call_id': uuid.uuid4().hex,
                                               'protocol': 'messages'})
            raise asyncio.CancelledError()
        for attempt in range(1, 4):
            with self.assertRaises(asyncio.CancelledError):
                await run_job(job['id'], store=JobStore(self.store.root), collect=cancelled, get_key=lambda _: 'synthetic')
            saved = self.store.read(job['id'])
            self.assertTrue(all(row['cycle_attempts'] == attempt for row in saved['tasks'].values()))
            self.assertTrue(all(row['state'] == 'interrupted' for row in saved['tasks'].values()))
        await run_job(job['id'], store=self.store, collect=cancelled, get_key=lambda _: 'synthetic')
        done = self.store.read(job['id'])
        self.assertEqual(len(requests), 3)
        self.assertTrue(all(request == requests[0] for request in requests))
        self.assertTrue(all((row['attempts'], row['cycle_attempts']) == (3, 3) for row in done['tasks'].values()))
        self.assertEqual(done['state'], 'partial')
        self.assertEqual([row['status'] for row in done['ledger']], ['completed', 'unknown', 'unknown', 'unknown'])

    async def test_B01_executor_cancellation_waits_for_response_and_keeps_terminal_usage(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        started, release = asyncio.Event(), asyncio.Event()
        async def collect(messages, **options):
            observe = options['on_attempt_event']
            async def forward(event):
                await observe(event)
                if event['status'] == 'started':
                    started.set()
                    await release.wait()
            return await self.collector(messages, **{**options, 'on_attempt_event': forward})
        worker = asyncio.create_task(run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic'))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            worker.cancel()
            await asyncio.sleep(0.02)
            worker.cancel()
            await asyncio.sleep(0.02)
            self.assertFalse(worker.done())
            self.assertGreater(self.store.read(job['id'])['lease']['expires_at'], jobs._timestamp())
        finally:
            release.set()
            await asyncio.gather(worker, return_exceptions=True)
        done = self.store.read(job['id'])
        self.assertTrue(worker.cancelled())
        # Executor shutdown is recoverable; only stop_job means user cancel.
        self.assertEqual(done['state'], 'running')
        self.assertFalse(done['stop_requested'])
        self.assertEqual(len(done['calls']), 1)
        self.assertTrue(done['calls'][0].get('response'))
        self.assertEqual(done['ledger'][0]['status'], 'completed')
        self.assertEqual(done['lease']['expires_at'], 0)
        self.assertIsNone(jobs._execution(self.store, job['id']))

    async def test_F1_shutdown_deadline_fences_late_B_and_restarts_frozen_task(self):
        from app.services import report_audit_jobs as jobs
        loop_errors = []
        loop = asyncio.get_running_loop()
        original_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))
        self.addCleanup(loop.set_exception_handler, original_handler)
        job = await self._b01_ready()
        started, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        requests = []
        before_tasks = set(asyncio.all_tasks())
        async def stubborn(messages, **options):
            requests.append(json.loads(messages[1]['content'])['tasks'])
            observe = options['on_attempt_event']
            async def forward(event):
                await observe(event)
                if event['status'] == 'started':
                    started.set()
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        cancelled.set()
                        await release.wait()  # Deliberately ignore transport cancellation.
            return await self.collector(messages, **{**options, 'on_attempt_event': forward})
        async def recovered(messages, **options):
            requests.append(json.loads(messages[1]['content'])['tasks'])
            return await self.collector(messages, **options)
        with patch.object(config, 'REPORT_AUDIT_SHUTDOWN_GRACE_SECONDS', 0.08):
            worker = asyncio.create_task(run_job(job['id'], store=self.store, collect=stubborn, get_key=lambda _: 'synthetic'))
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                old_token = self.store.read(job['id'])['lease']['token']
                began = asyncio.get_running_loop().time()
                worker.cancel()
                await asyncio.sleep(0.025)
                worker.cancel()  # Must not renew the grace deadline.
                results = await asyncio.wait_for(asyncio.gather(worker, return_exceptions=True), timeout=1)
                self.assertIsInstance(results[0], asyncio.CancelledError)
                self.assertLess(asyncio.get_running_loop().time() - began, 0.68)
                await asyncio.wait_for(cancelled.wait(), timeout=1)
                stopped = self.store.read(job['id'])
                self.assertEqual(stopped['state'], 'running')
                self.assertFalse(stopped['stop_requested'])
                self.assertEqual(stopped['lease']['expires_at'], 0)
                self.assertNotEqual(stopped['lease']['token'], old_token)
                self.assertEqual(stopped['ledger'][-1]['status'], 'unknown')
                self.assertIsNone(stopped['ledger'][-1]['usage'])
                self.assertTrue(stopped['calls'][-1]['response_unknown'])
                self.assertFalse(any(row['status'] == 'started' for row in stopped['ledger']))
                with self.assertRaisesRegex(ValueError, '租约'):
                    _mutate(self.store, job['id'], lambda row: row.update(reason='late'), token=old_token)
                await run_job(job['id'], store=JobStore(self.store.root), collect=recovered, get_key=lambda _: 'synthetic')
                done = self.store.read(job['id'])
                self.assertEqual(done['state'], 'ended')
                self.assertEqual(len(requests), 2)
                self.assertEqual(requests[0], requests[1])
                self.assertEqual({key: row['snapshot'] for key, row in done['tasks'].items()},
                                 {key: row['snapshot'] for key, row in job['tasks'].items()})
                self.assertTrue(all(row['attempts'] == 2 for row in done['tasks'].values()))
                # Let the old transport return after the replacement run ends.
                release.set()
                remaining = set(asyncio.all_tasks()) - before_tasks - {asyncio.current_task()}
                await asyncio.wait_for(asyncio.gather(*remaining, return_exceptions=True), timeout=3)
                self.assertEqual(self.store.read(job['id']), done, 'late response must not overwrite recovered state')
                self.assertEqual(loop_errors, [], 'shutdown futures must not leak unhandled exceptions')
            finally:
                release.set()
                await asyncio.gather(worker, return_exceptions=True)

    async def test_F1_shutdown_while_waiting_retry_releases_for_automatic_reclaim(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        self.store.mutate(job['id'], lambda row: [parent.update(state='waiting_retry', next_run_at=jobs._timestamp() + 100)
                                                for parent in row['registrations'].values()])
        worker = asyncio.create_task(run_job(job['id'], store=self.store, collect=self.collector, get_key=lambda _: 'synthetic'))
        await self._b01_until(lambda: bool(jobs._execution(self.store, job['id'])))
        worker.cancel()
        result, = await asyncio.gather(worker, return_exceptions=True)
        self.assertIsInstance(result, asyncio.CancelledError)
        saved = self.store.read(job['id'])
        self.assertEqual(saved['state'], 'running')
        self.assertFalse(saved['stop_requested'])
        self.assertEqual(saved['lease']['expires_at'], 0)
        self.assertEqual(saved['calls'], [])
        self.store.mutate(job['id'], lambda row: [parent.update(next_run_at=0) for parent in row['registrations'].values()])
        await run_job(job['id'], store=self.store, collect=self.collector, get_key=lambda _: 'synthetic')
        self.assertEqual(self.store.read(job['id'])['state'], 'ended')

    async def test_F1_shutdown_during_publish_does_not_reenter_blocked_publisher(self):
        from app.services import report_audit_jobs as jobs
        job = await self._b01_ready()
        started, release = asyncio.Event(), asyncio.Event()
        published = []
        async def publish(record):
            published.append(record['revision'])
            started.set()
            await release.wait()
        worker = asyncio.create_task(run_job(job['id'], store=self.store, collect=self.collector,
                                              get_key=lambda _: 'synthetic', publish=publish))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            worker.cancel()
            result, = await asyncio.wait_for(asyncio.gather(worker, return_exceptions=True), timeout=1)
            self.assertIsInstance(result, asyncio.CancelledError)
            self.assertEqual(len(published), 1)
            saved = self.store.read(job['id'])
            self.assertEqual(saved['state'], 'running')
            self.assertFalse(saved['stop_requested'])
            self.assertEqual(saved['lease']['expires_at'], 0)
            self.assertTrue(all(row['state'] == 'completed' for row in saved['tasks'].values()))
            async def forbidden(*args, **kwargs):
                self.fail('saved completed tasks must not be dispatched again')
            await run_job(job['id'], store=self.store, collect=forbidden, get_key=lambda _: 'synthetic')
            self.assertEqual(self.store.read(job['id'])['state'], 'ended')
        finally:
            release.set()
            await asyncio.gather(worker, return_exceptions=True)
        self.assertIsNone(jobs._execution(self.store, job['id']))

    async def test_F1_real_coordinator_shutdown_and_new_coordinator_automatically_resume(self):
        from unittest.mock import AsyncMock
        from app.services import report_audit_jobs as jobs, report_history
        loop_errors = []
        loop = asyncio.get_running_loop()
        original_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))
        self.addCleanup(loop.set_exception_handler, original_handler)
        job = await self._b01_ready()
        started, release = asyncio.Event(), asyncio.Event()
        requests = []
        async def collect(messages, **options):
            requests.append(json.loads(messages[1]['content'])['tasks'])
            if len(requests) == 1:
                await options['on_attempt_event']({'status': 'started', 'call_id': uuid.uuid4().hex,
                                                   'protocol': 'messages'})
                started.set()
                await release.wait()
            return await self.collector(messages, **options)
        try:
            with patch.object(jobs, 'JobStore', return_value=self.store), \
                 patch.object(jobs, 'collect_chat_completion', side_effect=collect), \
                 patch.object(jobs, 'require_background_llm_api_key', return_value='synthetic'), \
                 patch.object(config, 'REPORT_AUDIT_SHUTDOWN_GRACE_SECONDS', 0.08), \
                 patch.object(report_history, 'recover_pending_target_audits', new_callable=AsyncMock), \
                 patch.object(report_history, 'publish_target_audit_job', new_callable=AsyncMock):
                async with jobs.audit_jobs_lifespan(None):
                    await asyncio.wait_for(started.wait(), timeout=3)
                    began = asyncio.get_running_loop().time()
                self.assertLess(asyncio.get_running_loop().time() - began, 0.68)
                await self._b01_until(lambda: jobs._execution(self.store, job['id']) is None)
                saved = self.store.read(job['id'])
                self.assertEqual(saved['state'], 'running')
                self.assertFalse(saved['stop_requested'])
                self.assertEqual(saved['lease']['expires_at'], 0)
                self.assertEqual(saved['ledger'][-1]['status'], 'unknown')
                async with jobs.audit_jobs_lifespan(None):
                    await self._b01_until(lambda: self.store.read(job['id'])['state'] == 'ended')
                done = self.store.read(job['id'])
                self.assertEqual(len(requests), 2)
                self.assertEqual(requests[0], requests[1])
                self.assertEqual(done['cycle'], job['cycle'])
                self.assertTrue(all(row['attempts'] == 2 for row in done['tasks'].values()))
                self.assertEqual([row['status'] for row in done['ledger']], ['completed', 'unknown', 'completed'])
        finally:
            release.set()
            task = jobs._LIVE.pop(job['id'], None)
            if task:
                await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)
        self.assertEqual(loop_errors, [], 'coordinator shutdown must not leak unhandled exceptions')

    async def test_B01_cancelled_collect_without_terminal_event_is_unknown_not_started(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        async def cancelled(messages, **options):
            await options['on_attempt_event']({'status': 'started', 'call_id': uuid.uuid4().hex,
                                               'protocol': 'messages'})
            raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await run_job(job['id'], store=self.store, collect=cancelled, get_key=lambda _: 'synthetic')
        done = self.store.read(job['id'])
        self.assertEqual(done['state'], 'running')
        self.assertFalse(done['stop_requested'], 'unexpected interruption must remain recoverable')
        self.assertEqual(done['ledger'][0]['status'], 'unknown')
        self.assertIsNone(done['ledger'][0]['usage'])
        self.assertTrue(done['calls'][0]['response_unknown'])
        self.assertEqual(done['registrations'][next(iter(done['registrations']))]['state'], 'interrupted')
        self.assertEqual(done['lease']['expires_at'], 0)
        self.assertIsNone(jobs._execution(self.store, job['id']))

    def test_B01_resume_waits_for_persisted_inflight_lease_without_local_executor(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        def inflight(row):
            row.update(state='cancelled', stop_requested=True)
            row['lease'] = {'token': 'synthetic-live-owner', 'epoch': 1, 'expires_at': jobs._timestamp() + 90}
            row['calls'].append({'logical_id': 'synthetic-inflight', 'phase': 'registration', 'state': 'dispatching'})
        before = self.store.mutate(job['id'], inflight)[0]
        with patch.object(jobs, 'require_background_llm_api_key', side_effect=AssertionError('must wait before credential preflight')):
            view = continue_job(job['id'], None, AuditActionRequest(version=1,
                expected_revision=before['revision'], idempotency_key='B01-persisted'), store=self.store)
        self.assertEqual(view['status'], 'cancelled')
        self.assertEqual(self.store.read(job['id']), before)

    async def test_B02_live_owner_survives_expired_clock_but_replaced_token_stays_fenced(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        started, release = asyncio.Event(), asyncio.Event()
        async def collect(messages, **options):
            started.set()
            await release.wait()
            return await self.collector(messages, **options)
        worker = asyncio.create_task(run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic'))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            before = self.store.read(job['id'])
            token = before['lease']['token']
            self.store.mutate(job['id'], lambda row: row['lease'].update(expires_at=0))
            self.assertIsNone(claim_job(job['id'], store=self.store))
            _mutate(self.store, job['id'], lambda row: None, token=token)
            self.assertGreater(self.store.read(job['id'])['lease']['expires_at'], jobs._timestamp())
            takeover = self.store.mutate(job['id'], lambda row: row['lease'].update(token='different-owner'))[0]
            with self.assertRaisesRegex(ValueError, '租约'):
                _mutate(self.store, job['id'], lambda row: row.update(reason='must never commit'), token=token)
            release.set()
            await asyncio.wait_for(asyncio.shield(worker), timeout=3)
            self.assertEqual(self.store.read(job['id']), takeover)
        finally:
            release.set()
            await asyncio.gather(worker, return_exceptions=True)

    def test_B03_stop_only_changes_active_states(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        for state in sorted(jobs.ACTIVE):
            with self.subTest(state=state):
                self.store.mutate(job['id'], lambda row: row.update(state=state, stop_requested=False))
                view = jobs.stop_job(job['id'], None, store=self.store)
                self.assertEqual(view['status'], 'cancelled')
                self.assertTrue(self.store.read(job['id'])['stop_requested'])

    async def test_B02_one_failed_heartbeat_retries_and_long_response_is_accepted(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        original_write, original_sleep = self.store._write, asyncio.sleep
        failures, successes = [], []
        clock = [jobs._timestamp()]
        first_expiry = clock[0] + 30
        ready = asyncio.Event()
        def write(identifier, value):
            before = self.store._read(identifier)
            renewal = (identifier == job['id'] and before and value.get('calls')
                and value['lease']['expires_at'] > before['lease']['expires_at']
                and not any(c['state'] == 'received' for c in value['calls']))
            if renewal:
                if not failures:
                    failures.append(True)
                    raise PermissionError('synthetic transient heartbeat write')
                successes.append(clock[0])
            result = original_write(identifier, value)
            if len(successes) >= 4:
                ready.set()
            return result
        async def sleep(seconds):
            if seconds == 10:
                await original_sleep(0.01)
                clock[0] += 10
            else:
                await original_sleep(seconds)
        async def collect(messages, **options):
            await asyncio.wait_for(ready.wait(), timeout=3)
            return await self.collector(messages, **options)
        with patch.object(config, 'REPORT_AUDIT_LEASE_SECONDS', 30), \
             patch.object(jobs, '_timestamp', side_effect=lambda: clock[0]), \
             patch.object(jobs.asyncio, 'sleep', side_effect=sleep), \
             patch.object(self.store, '_write', side_effect=write):
            await run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic')
        done = self.store.read(job['id'])
        self.assertEqual(len(failures), 1)
        self.assertGreaterEqual(len(successes), 4)
        self.assertGreater(clock[0], first_expiry)
        self.assertEqual(done['state'], 'ended', done['reason'])
        self.assertTrue(all(row['status'] == 'completed' for row in done['ledger']))

    async def test_B02_repeated_heartbeat_failure_blocks_new_steps_and_preserves_inflight(self):
        from app.services import report_audit_jobs as jobs
        job = await self._b01_ready()
        original_write, original_sleep = self.store._write, asyncio.sleep
        failures, requests = [], []
        threshold = asyncio.Event()
        def write(identifier, value):
            before = self.store._read(identifier)
            if (identifier == job['id'] and before and len(failures) < 3
                    and value['lease']['expires_at'] > before['lease']['expires_at']
                    and len(value['calls']) > len(job['calls'])):
                failures.append(True)
                if len(failures) == 3:
                    threshold.set()
                raise PermissionError('synthetic repeated heartbeat write')
            return original_write(identifier, value)
        async def sleep(seconds):
            await original_sleep(0.01 if seconds == 30 else seconds)
        async def collect(messages, **options):
            requests.append(messages)
            await asyncio.wait_for(threshold.wait(), timeout=3)
            await original_sleep(0.03)
            return await self.collector(messages, **options)
        with patch.object(jobs, 'pack_tasks', side_effect=self._b01_single_batches), \
             patch.object(config, 'REPORT_AUDIT_GLOBAL_CONCURRENCY', 1), \
             patch.object(jobs.asyncio, 'sleep', side_effect=sleep), \
             patch.object(self.store, '_write', side_effect=write):
            await run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic')
        done = self.store.read(job['id'])
        self.assertEqual(len(failures), 3)
        self.assertEqual(len(requests), 1)
        self.assertEqual(done['state'], 'blocked')
        self.assertIn('存储', done['reason'])
        self.assertEqual(sum(t['state'] == 'completed' for t in done['tasks'].values()), 1)
        self.assertFalse(any(row['status'] == 'started' for row in done['ledger']))

    async def test_B02_persistent_storage_outage_keeps_lease_then_recovers_usage_as_unknown(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        original_write, original_sleep = self.store._write, asyncio.sleep
        outage = [False]
        failed_writes, requests = [], []
        threshold = asyncio.Event()
        lease_at_dispatch = []
        def write(identifier, value):
            if identifier == job['id'] and outage[0]:
                failed_writes.append(True)
                if len(failed_writes) >= 3:
                    threshold.set()
                raise PermissionError('synthetic storage remains unavailable')
            return original_write(identifier, value)
        async def sleep(seconds):
            await original_sleep(0.01 if seconds == 30 else seconds)
        async def collect(messages, **options):
            requests.append(messages)
            observe = options['on_attempt_event']
            async def forward(event):
                await observe(event)
                if event['status'] == 'started':
                    lease_at_dispatch.append(deepcopy(self.store.read(job['id'])['lease']))
                    outage[0] = True
                    await asyncio.wait_for(threshold.wait(), timeout=3)
            return await self.collector(messages, **{**options, 'on_attempt_event': forward})
        with patch.object(jobs.asyncio, 'sleep', side_effect=sleep), \
             patch.object(self.store, '_write', side_effect=write):
            await run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic')
        interrupted = self.store.read(job['id'])
        self.assertEqual(len(requests), 1)
        self.assertEqual(interrupted['lease'], lease_at_dispatch[0], 'failed settlement must not claim the lease was released')
        self.assertIsNone(jobs._execution(self.store, job['id']))
        self.assertIsNone(claim_job(job['id'], store=self.store))
        self.assertIsNotNone(claim_job(job['id'], store=self.store, at=jobs._timestamp() + 1000))
        recovered = self.store.read(job['id'])
        self.assertEqual(recovered['ledger'][0]['status'], 'unknown')
        self.assertIsNone(recovered['ledger'][0]['usage'])
        self.assertFalse(recovered['ledger'][0]['usage_complete'])
        self.assertEqual(recovered['calls'], interrupted['calls'])
        self.assertEqual(recovered['body_hash'], job['body_hash'])

    def test_B03_stop_preserves_ended_and_blocked_status_reason_and_revision(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        for state in ('ended', 'blocked', 'partial', 'cancelled'):
            with self.subTest(state=state):
                before = self.store.mutate(job['id'], lambda row: row.update(state=state, reason='synthetic original reason'))[0]
                jobs.stop_job(job['id'], None, store=self.store)
                self.assertEqual(self.store.read(job['id']), before)

    async def test_opted_in_C_fixed_prefix_keeps_native_delivery_proof_and_normal_completion(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import registration_request_payload
        configured = json.loads(capabilities()); configured['registration']['registration_input_cache']='fixed-prefix-5m-v1'
        seen=[]
        async def collect(messages, **options):
            if isinstance(messages[1]['content'], list):
                seen.append(deepcopy(messages))
                payload = registration_request_payload(messages, configured['registration'])
                messages = [messages[0], {'role':'user','content':json.dumps(payload,ensure_ascii=False,separators=(',',':'))}]
            return await self.collector(messages, **options)
        with patch.object(config,'REPORT_AUDIT_CAPABILITIES',json.dumps(configured)):
            job = create_fixture(self.store)
            await run_job(job['id'],store=self.store,collect=collect,get_key=lambda _:'synthetic-key')
            done = self.store.read(job['id'])
            self.assertEqual(done['state'],'ended',done['reason'])
            self.assertEqual(len(seen),1)
            for item in done['items'].values():
                self.assertEqual(jobs._accepted_item_delivery(done,item)['readonly_report'],BODY)
            self.assertTrue(any('是否命中及实际费用以服务回执为准' in e['message'] for e in done['events']))
            self.assertFalse(any('已命中' in e['message'] for e in done['events']))
            before = deepcopy(done)
            await run_job(job['id'],store=self.store,collect=collect,get_key=lambda _:'synthetic-key')
            self.assertEqual(len(seen),1)
            self.assertEqual(self.store.read(job['id'])['tasks'],before['tasks'])

    async def test_cached_C_delivery_proof_rejects_duplicate_fields_even_with_matching_request_hash(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import registration_request_payload
        configured = json.loads(capabilities());configured['registration']['registration_input_cache']='fixed-prefix-5m-v1'
        async def collect(messages, **options):
            if isinstance(messages[1]['content'],list):
                payload=registration_request_payload(messages,configured['registration'])
                messages=[messages[0],{'role':'user','content':json.dumps(payload,ensure_ascii=False)}]
            return await self.collector(messages,**options)
        with patch.object(config,'REPORT_AUDIT_CAPABILITIES',json.dumps(configured)):
            job=create_fixture(self.store)
            await run_job(job['id'],store=self.store,collect=collect,get_key=lambda _:'synthetic-key')
            done=self.store.read(job['id']);self.assertEqual(done['state'],'ended',done['reason'])
            item=next(iter(done['items'].values()));bad=deepcopy(done)
            call=next(c for c in bad['calls'] if c['collection']=='registrations');blocks=call['request'][1]['content']
            dynamic=json.loads(blocks[1]['text']);dynamic['body_hash']=bad['body_hash'];blocks[1]['text']=json.dumps(dynamic,ensure_ascii=False)
            call['request_hash']=fingerprint(call['request'])
            parent=bad['registrations'][call['parent_ids'][0]]
            parent['accepted_deliveries']['1']['request_hash']=call['request_hash']
            with self.assertRaisesRegex(ValueError,'交付证据缺失'):
                jobs._accepted_item_delivery(bad,item)

    async def test_C_window_does_not_change_any_C_B_message_or_frozen_B_snapshot(self):
        async def execute(store):
            requests = []
            async def collect(messages, **options):
                requests.append(deepcopy(messages))
                return await self.collector(messages, **options)
            job = create_fixture(store)
            await run_job(job['id'], store=store, collect=collect, get_key=lambda _: 'synthetic-key')
            result = store.read(job['id'])
            self.assertEqual(result['state'], 'ended', result['reason'])
            return result, requests

        before, before_messages = await execute(self.store)
        configured = json.loads(capabilities())
        configured['registration']['call_seconds'] = 1800
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(configured)):
            after, after_messages = await execute(JobStore(Path(folder) / 'long-C'))
        self.assertEqual(after_messages, before_messages)
        self.assertEqual(after['body'], before['body'])
        self.assertEqual(after['frozen'], before['frozen'])
        self.assertEqual(after['stage_contracts'], before['stage_contracts'])
        self.assertEqual({key: (task['snapshot_hash'], task['snapshot']) for key, task in after['tasks'].items()},
                         {key: (task['snapshot_hash'], task['snapshot']) for key, task in before['tasks'].items()})

    async def test_new_C_window_cannot_silently_change_an_unfinished_existing_C_route(self):
        from app.services.report_audit_packing import CapacityBlocked
        job = create_fixture(self.store)
        token = claim_job(job['id'], store=self.store)
        configured = json.loads(capabilities())
        configured['registration']['call_seconds'] = 1800
        async def forbidden(*args, **kwargs):
            self.fail('旧未完成C时限变化后必须先阻断，不能隐式改路由发送')
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(configured)), \
             self.assertRaises(CapacityBlocked):
            await _invoke(job['id'], token, 'registrations', [next(iter(job['registrations']))], 'registration',
                          request_messages('C', {}, '协议'), job['routes']['registration'],
                          store=self.store, collect=forbidden, get_key=lambda _: 'synthetic-key')
        saved = self.store.read(job['id'])
        self.assertEqual(saved['calls'], [])
        self.assertEqual(saved['routes'], job['routes'])
        self.assertEqual(saved['registrations'], job['registrations'])

    async def test_new_C_window_does_not_block_fixed_B_only_resume_or_repeat_completed_B(self):
        before = await self._legacy_C_complete_with_one_fixed_B_remaining()
        configured = json.loads(capabilities())
        configured['registration']['call_seconds'] = 1800
        completed = next(key for key, task in before['tasks'].items() if task['state'] == 'completed')
        remaining = next(key for key, task in before['tasks'].items() if task['state'] == 'interrupted')
        sent = []
        async def collect(messages, **options):
            payload = json.loads(messages[1]['content'])
            self.assertNotIn('owner_fragments', payload)
            sent.extend(target['task_id'] for target in payload['tasks'])
            return await self.collector(messages, **options)
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(configured)), \
             patch('app.services.report_audit_jobs.require_background_llm_api_key', return_value='synthetic-key'):
            continue_job(before['id'], None, AuditActionRequest(version=1, idempotency_key='new-C-window-B-only'), store=self.store)
            await run_job(before['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic-key')
        after = self.store.read(before['id'])
        self.assertEqual(sent, [remaining])
        self.assertEqual(after['tasks'][completed], before['tasks'][completed])
        self.assertEqual(after['routes'], before['routes'])
        self.assertEqual(after['registrations'], before['registrations'])
        self.assertEqual({key: task['snapshot'] for key, task in after['tasks'].items()},
                         {key: task['snapshot'] for key, task in before['tasks'].items()})
        self.assertEqual(after['state'], 'ended')

    async def test_C_route_window_controls_native_timeout_and_slot_lifetime(self):
        from app.services import report_audit_jobs as jobs
        configured = json.loads(capabilities())
        configured['registration']['call_seconds'] = 1800
        observed_timeouts, slots = [], []

        async def observe_timeout(awaitable, *, timeout):
            observed_timeouts.append(timeout)
            return await awaitable

        async def collect(messages, **options):
            phase = 'registration' if 'owner_fragments' in json.loads(messages[1]['content']) else 'meaning'
            active = self.store.read(jobs._SLOTS_ID)['slots']
            self.assertEqual(len(active), 1)
            slots.append((phase, next(iter(active.values()))['expires_at'] - jobs._timestamp()))
            return await self.collector(messages, **options)

        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(configured)), \
             patch.object(config, 'REPORT_AUDIT_CALL_SECONDS', 480), \
             patch('app.services.report_audit_jobs.asyncio.wait_for', side_effect=observe_timeout):
            job = create_fixture(self.store)
            await run_job(job['id'], store=self.store, collect=collect, get_key=lambda _: 'synthetic-key')
        self.assertEqual(observed_timeouts, [1800, 480])
        for phase, lifetime in slots:
            expected = (1800 if phase == 'registration' else 480) + config.REPORT_AUDIT_LEASE_SECONDS
            self.assertGreater(lifetime, expected - 2)
        saved = self.store.read(job['id'])
        self.assertEqual(saved['state'], 'ended', saved['reason'])
        Ccall = next(call for call in saved['calls'] if call['phase'] == 'registration')
        self.assertEqual(Ccall['call_seconds'], 1800)
        self.assertTrue(any('1800秒' in event['message'] for event in saved['events']))

    async def test_waiting_slot_ticket_renews_without_losing_fifo_behind_long_C(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        token = claim_job(job['id'], store=self.store)
        self.store.create(jobs._SLOTS_ID, {'record_type': 'slots', 'slots': {
            'active-long-C': {'job_id': 'other', 'token': 'other', 'expires_at': 1890}},
            'waiting': [], 'account_blocks': {}})
        clock = {'at': 100, 'ticks': 0}
        observed = {}

        async def advance(_):
            clock['ticks'] += 1
            waiting = self.store.read(jobs._SLOTS_ID)['waiting']
            if clock['ticks'] == 1:
                observed['first_ticket'] = waiting[0]['ticket']
            if clock['ticks'] == 5:
                self.store.mutate(jobs._SLOTS_ID, lambda record: record['waiting'].append({
                    'ticket': 'later-ticket', 'job_id': 'later', 'expires_at': 2500}))
            if clock['ticks'] == 7:
                observed['order_after_old_570second_TTL'] = [row['ticket'] for row in waiting]
                raise asyncio.CancelledError()
            clock['at'] += 100

        with patch.object(config, 'REPORT_AUDIT_GLOBAL_CONCURRENCY', 1), \
             patch.object(config, 'REPORT_AUDIT_CALL_SECONDS', 480), \
             patch('app.services.report_audit_jobs._timestamp', side_effect=lambda: clock['at']), \
             patch('app.services.report_audit_jobs.asyncio.sleep', side_effect=advance), \
             self.assertRaises(asyncio.CancelledError):
            await jobs._platform_slot(self.store, job['id'], token)
        self.assertEqual(observed['order_after_old_570second_TTL'], [observed['first_ticket'], 'later-ticket'])
        self.assertEqual([row['ticket'] for row in self.store.read(jobs._SLOTS_ID)['waiting']], ['later-ticket'])

    async def test_C_deadline_logs_actual_limit_and_never_accepts_missing_terminal_usage(self):
        configured = json.loads(capabilities())
        configured['registration']['call_seconds'] = 1
        calls = []

        async def stalled(messages, **options):
            calls.append(messages)
            event = options['on_attempt_event']
            await event({'status': 'started', 'call_id': 'synthetic-deadline-C', 'protocol': 'messages'})
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                await event({'status': 'failed', 'call_id': 'synthetic-deadline-C', 'http_status': 200,
                             'error_category': 'cancelled', 'usage_complete': False, 'usage': {'input_tokens': 123}})
                raise

        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', json.dumps(configured)), \
             patch.object(config, 'REPORT_AUDIT_CALL_SECONDS', 1):
            job = create_fixture(self.store)
            token = claim_job(job['id'], store=self.store)
            key = next(iter(job['registrations']))
            await _invoke(job['id'], token, 'registrations', [key], 'registration', request_messages('C', {}, '协议'),
                          route_for('registration'), store=self.store, collect=stalled, get_key=lambda _: 'synthetic-key')
        saved = self.store.read(job['id'])
        self.assertEqual(len(calls), 1)
        self.assertEqual(saved['body'], BODY)
        self.assertEqual(saved['tasks'], {})
        self.assertIn('1秒', saved['registrations'][key]['reason'])
        self.assertIn('尚未收到完整结束', saved['registrations'][key]['reason'])
        self.assertEqual(saved['calls'][0]['error_category'], 'call_timeout')
        self.assertTrue(saved['ledger'])
        self.assertTrue(all(row.get('usage_complete') is not True for row in saved['ledger']))

    def legacy_material_job(self, job):
        """Persist an old-parent fixture before executing any model request.

        Unread-material regressions need an actually unread source. They retain
        the exact old input selection and assertions, rather than asserting that
        a source delivered by the new full-prefetch path was never delivered.
        """
        self.assertFalse(job['calls'])
        def old_record(record):
            for parent in record['registrations'].values():
                parent.pop('material_delivery_policy', None)
        self.store.mutate(job['id'], old_record)
        return self.store.read(job['id'])

    async def test_source_list_omission_feedback_only_retries_unfinished_fixed_B(self):
        job = create_fixture(self.store)
        batches, original_targets, originals = [], {}, {}
        bad_id = None
        async def collect(messages, **options):
            nonlocal bad_id
            payload = json.loads(messages[1]["content"])
            text, model = await self.collector(messages, **options)
            if "owner_fragments" in payload:
                return text, model
            value = json.loads(text)
            batches.append([target["task_id"] for target in payload["tasks"]])
            if len(batches) == 1:
                original_targets.update({target["task_id"]: deepcopy(target) for target in payload["tasks"]})
                originals.update({unit["ref"]: deepcopy(unit) for unit in payload["source_pool"]})
                bad_id = value["results"][0]["task_id"]
                value["results"][0].update(reason="q1/r2明确表达该观点。", source_refs=[])
            else:
                self.assertEqual(batches[-1], [bad_id])
                target = deepcopy(payload["tasks"][0])
                feedback = target.pop("response_validation_feedback")
                self.assertIn("来源清单漏列：q1/r2", feedback["reason"])
                self.assertEqual(target, original_targets[bad_id])
                self.assertEqual(payload["source_pool"], [originals[ref] for ref in target["allowed_source_refs"]])
                # Format feedback never dictates whether the report is right.
                value["results"][0].update(verdict="issue", risk="high", reason="q1/r2是合成独立判断的完整依据。")
            return json.dumps(value, ensure_ascii=False), model
        await run_job(job["id"], store=self.store, collect=collect, get_key=lambda _: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(len(batches), 2)
        self.assertFalse(done["supplements"])
        self.assertEqual(done["tasks"][bad_id]["result"]["verdict"], "issue")
        self.assertEqual(sorted(task["attempts"] for task in done["tasks"].values()), [1, 2])
        self.assertEqual(sum(call["phase"] == "registration" for call in done["calls"]), 1)
        before = deepcopy(done)
        await run_job(job["id"], store=self.store, collect=collect, get_key=lambda _: "synthetic-key")
        after = self.store.read(job["id"])
        self.assertEqual(after["tasks"], before["tasks"])
        self.assertEqual(after["calls"], before["calls"])
        self.assertEqual(len(batches), 2)

    async def test_declared_later_support_is_in_first_B_handoff_and_completed_results_do_not_repeat(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        requests = []
        async def collect(messages, **options):
            payload = json.loads(messages[1]["content"])
            text, model = await self.collector(messages, **options)
            if "owner_fragments" in payload:
                value = json.loads(text)
                value["items"][1]["supports_core_ids"] = [value["items"][0]["item_id"]]
                return json.dumps(value, ensure_ascii=False), model
            requests.extend(deepcopy(payload["tasks"]))
            return text, model
        await run_job(job["id"], store=self.store, collect=collect, get_key=lambda _: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended", done["reason"])
        main = next(x for x in done["items"].values() if x["item_id"] == "C2")
        support = next(x for x in done["items"].values() if x["item_id"] == "C3")
        task = next(t for t in done["tasks"].values() if t["snapshot"]["item_id"] == main["id"])
        self.assertEqual(set(task["snapshot"]["allowed_source_refs"]), {"q1/r2", "q2/r3"})
        self.assertEqual(task["snapshot"]["registration_necessary_support"][0]["id"], support["id"])
        self.assertEqual(main["required_source_refs"], ["q1/r2"], "不能替C改原登记")
        original_records = deepcopy(main["source_records"])
        visible = next(row for row in job_view(done)["items"] if row["id"] == main["id"])
        self.assertEqual({row["ref"] for row in visible["sources"]}, {"q1/r2", "q2/r3"})
        self.assertTrue(any(row["provenance"] == "report_internal_link" and "q2/r3" in row["source_refs"]
                            for row in visible["source_records"]))
        self.assertEqual(main["source_records"], original_records)
        self.assertEqual(visible["source_records"], job_view(done)["items"][0]["source_records"])
        self.assertEqual(len(requests), 2)
        before = deepcopy(done)
        # New dependency evidence must never reopen a completed task.
        jobs._admit(done, main)
        self.assertEqual(done, before)
        with patch("app.services.report_audit_jobs.require_background_llm_api_key", return_value="synthetic-key"):
            continue_job(job["id"], None, AuditActionRequest(version=1, idempotency_key="support-completed"), store=self.store)
        await run_job(job["id"], store=self.store, collect=collect, get_key=lambda _: "synthetic-key")
        self.assertEqual(self.store.read(job["id"])["tasks"], before["tasks"])
        self.assertEqual(len(requests), 2)

    def test_support_traversal_is_local_transitive_and_ignores_general_background(self):
        from app.services import report_audit_jobs as jobs
        from tests.test_report_audit_target_contracts import validated_items
        main, child = validated_items()
        child["supports_core_ids"] = [main["item_id"]]
        leaf = deepcopy(child)
        leaf.update(id="leaf-identity", item_id="C4", supports_core_ids=[child["item_id"]])
        background = deepcopy(child)
        background.update(id="background-identity", item_id="C5", supports_core_ids=[])
        main["registration_batch_id"] = "batch"
        record = {"registrations": {"batch": {"revisions": [{"items": [main, child, leaf, background]}]}}}
        self.assertEqual({r["item_id"] for r in jobs._declared_local_supports(record, main)}, {"C3", "C4"})
        # A later batch associating to this main claim cannot backfill its B.
        record["registrations"]["other-batch"] = {"revisions": [{"items": [background]}]}
        self.assertEqual({r["item_id"] for r in jobs._declared_local_supports(record, main)}, {"C3", "C4"})

    def test_support_traversal_rejects_cycle_foreign_body_and_ambiguous_identity(self):
        from app.services import report_audit_jobs as jobs
        from tests.test_report_audit_target_contracts import validated_items
        for case in ("cycle", "foreign", "duplicate"):
            with self.subTest(case=case):
                main, child = validated_items()
                main["registration_batch_id"] = "batch"
                child["supports_core_ids"] = [main["item_id"]]
                rows = [main, child]
                if case == "cycle": main["supports_core_ids"] = [child["item_id"]]
                elif case == "foreign": child["body_hash"] = "foreign"
                else: rows.append(deepcopy(child))
                with self.assertRaises(ValueError):
                    jobs._declared_local_supports({"registrations": {"batch": {"revisions": [{"items": rows}]}}}, main)

    async def test_new_parent_preloads_material_and_keeps_A_B_and_body_fixed(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import decode_registration_context, decode_registration_sources, registration_sources
        job = create_fixture(self.store); parent_id = next(iter(job['registrations']))
        self.assertEqual(job['registrations'][parent_id]['material_delivery_policy'], 'complete-if-fit-v1')
        token = claim_job(job['id'],store=self.store); captured=[]
        async def collect(messages, **options):
            captured.append(decode_registration_context(json.loads(messages[1]['content'])))
            return await self.collector(messages, **options)
        await jobs._registration_step(job['id'],token,parent_id,store=self.store,collect=collect,get_key=lambda _: 'synthetic')
        self.assertEqual(decode_registration_sources(captured[0]), registration_sources(job['frozen']['postwrite_packet']))
        final = self.store.read(job['id'])
        for key in ('body','body_hash','frozen','prompts','routes','stage_contracts'):
            self.assertEqual(final[key],job[key])
        self.assertFalse(final['supplements'])
        self.assertTrue(all(call['phase']=='registration' for call in final['calls']))

    async def test_full_prefetch_normal_C_to_B_and_completed_native_recovery_do_not_repeat(self):
        from app.services import report_audit_jobs as jobs
        job=create_fixture(self.store); requests=[]
        async def collect(messages, **options):
            requests.append(deepcopy(messages))
            return await self.collector(messages,**options)
        await run_job(job['id'],store=self.store,collect=collect,get_key=lambda _: 'synthetic')
        final=self.store.read(job['id'])
        self.assertEqual(final['state'],'ended',final['reason'])
        self.assertEqual([c['phase'] for c in final['calls']],['registration','meaning'])
        self.assertFalse(final['supplements'])
        self.assertTrue(all(t['state']=='completed' for t in final['tasks'].values()))
        before=deepcopy(final['tasks'])
        for task in before.values():
            # Optional prefetch is not permission to attach extra sources to B.
            self.assertEqual(len(task['snapshot']['sources']),1)
        action=AuditActionRequest(version=1,expected_revision=final['revision'],idempotency_key='completed-prefetch')
        continue_job(job['id'],None,action,store=self.store)
        await run_job(job['id'],store=self.store,collect=collect,get_key=lambda _: 'synthetic')
        self.assertEqual(len(requests),2)
        self.assertEqual(self.store.read(job['id'])['tasks'],before)

    async def test_existing_parent_delivery_policy_cannot_be_changed_in_place(self):
        job=create_fixture(self.store)
        parent_id=next(iter(job['registrations']))
        with self.assertRaisesRegex(ValueError,'材料交付规则不得修改'):
            _mutate(self.store,job['id'],lambda j:j['registrations'][parent_id].pop('material_delivery_policy'))
        self.assertEqual(self.store.read(job['id']),job)

    async def test_fitting_initial_parents_prepare_full_material_once_per_parent(self):
        from app.services import report_audit_jobs as jobs
        body='# 批次\n\n'+'\n\n'.join('第'+str(n)+'条完整内容。' for n in range(50))
        with patch.object(jobs,'registration_request',wraps=jobs.registration_request) as requests:
            job=create_job({'report_md':body,'input_snapshot':frozen_fixture(),'version':1},history_id='fast-initial',login=None,
                prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body},store=self.store)
        self.assertEqual(requests.call_count,len(job['registrations']))
        self.assertEqual([len(p['owner_ids']) for p in job['registrations'].values()],[20,20,11])

    async def test_oversized_initial_parent_retains_original_greedy_split_without_losing_fragments(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import CapacityBlocked
        original=jobs.registration_request
        def limited(report,owners,*args,**kwargs):
            if len(owners)>2:raise CapacityBlocked('合成容量边界')
            return original(report,owners,*args,**kwargs)
        body='# 批次\n\n'+'\n\n'.join('第'+str(n)+'条完整内容。' for n in range(6))
        with patch.object(jobs,'registration_request',side_effect=limited):
            job=create_job({'report_md':body,'input_snapshot':frozen_fixture(),'version':1},history_id='fallback-initial',login=None,
                prompts={'registration':'C','supplement':'A','verifier':'B'},writer_state={'draft':body},store=self.store)
        parents=list(job['registrations'].values())
        self.assertEqual([len(p['owner_ids']) for p in parents],[2,2,2,1])
        self.assertEqual([fid for p in parents for fid in p['owner_ids']],[f['id'] for f in fragments(body)])

    def observed_success(self, collector):
        """Make intentionally successful legacy fakes model a completed transport.

        Explicit observations (including incomplete or failed ones) are never
        supplemented, and raising fakes never acquire a success event.
        """
        async def observed(messages, **options):
            events=[];original=options['on_attempt_event']
            async def forward(event):
                events.append(deepcopy(event));await original(event)
            value=await collector(messages,**{**options,'on_attempt_event':forward})
            if not events:
                identifier=uuid.uuid4().hex
                await original({'status':'started','call_id':identifier,'protocol':'messages'})
                await original({'status':'completed','call_id':identifier,'protocol':'messages',
                                'finish_reason':'end_turn','usage':None,'usage_complete':False})
            return value
        return observed

    async def test_complete_JSON_without_any_observation_is_not_accepted(self):
        from app.services import report_audit_jobs as jobs
        job=create_fixture(self.store);token=claim_job(job['id'],store=self.store);pid=next(iter(job['registrations']))
        async def unobserved(messages,**options):
            return json.dumps(registration_fixture()),options['models'][0]
        await jobs._registration_step(job['id'],token,pid,store=self.store,collect=unobserved,get_key=lambda _:'synthetic')
        final=self.store.read(job['id'])
        self.assertFalse(final['items']);self.assertFalse(final['tasks'])
        self.assertEqual(final['calls'][0]['state'],'failed')
        self.assertEqual(final['calls'][0]['error_category'],'response_incomplete')
        self.assertEqual(summary(final['ledger'],final['calls'])['unobserved_dispatches'],1)

    async def test_complete_JSON_without_normal_terminal_cannot_create_C_or_B_results(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import batch_request
        async def incomplete(messages, **options):
            observe = options['on_attempt_event']
            async def omit_terminal(event):
                event = deepcopy(event)
                if event['status']=='completed':event.update(finish_reason=None,usage_complete=False)
                await observe(event)
            return await self.collector(messages, **{**options,'on_attempt_event':omit_terminal})
        for phase in ('registration','meaning'):
            with self.subTest(phase=phase):
                job=create_fixture(self.store)
                if phase=='meaning':
                    # Give this independent fixture a distinct archive locator.
                    version={'report_md':BODY,'input_snapshot':frozen_fixture(),'version':1}
                    job=create_job(version,history_id='terminal-B',login=None,prompts=job['prompts'],writer_state={'draft':BODY,'calls':[]},store=self.store)
                token=claim_job(job['id'],store=self.store);pid=next(iter(job['registrations']))
                if phase=='registration':
                    await jobs._registration_step(job['id'],token,pid,store=self.store,collect=incomplete,get_key=lambda _:'synthetic')
                else:
                    await jobs._registration_step(job['id'],token,pid,store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
                    current=self.store.read(job['id']);tasks=list(current['tasks'].values())
                    batch=batch_request(tasks,current['prompts']['verifier'],current['routes']['meaning'])
                    await jobs._b_step(job['id'],token,batch,store=self.store,collect=incomplete,get_key=lambda _:'synthetic')
                final=self.store.read(job['id']);call=final['calls'][-1]
                self.assertEqual(call['state'],'failed')
                self.assertEqual(call['error_category'],'response_incomplete')
                self.assertTrue(call['unaccepted_response'])
                self.assertNotIn('response',call)
                self.assertFalse(final['ledger'][-1]['usage_complete'])
                if phase=='registration':self.assertFalse(final['items']);self.assertFalse(final['tasks'])
                else:
                    self.assertTrue(all(t['result'] is None for t in final['tasks'].values()))
                    self.assertTrue(all('validation_feedback' not in t and 'retry_batch_limit' not in t for t in final['tasks'].values()))
                self.assertEqual(final['body'],BODY)

    async def test_normal_terminal_with_unknown_usage_completes_content_without_fake_usage(self):
        async def no_usage(messages, **options):
            observe=options['on_attempt_event']
            async def unknown(event):
                event=deepcopy(event)
                if event['status']=='completed':event.update(usage=None,usage_complete=False)
                await observe(event)
            return await self.collector(messages,**{**options,'on_attempt_event':unknown})
        job=create_fixture(self.store)
        await run_job(job['id'],store=self.store,collect=no_usage,get_key=lambda _:'synthetic')
        final=self.store.read(job['id'])
        self.assertEqual(final['state'],'ended')
        self.assertEqual(summary(final['ledger'])['unknown_usage_requests'],2)
        self.assertTrue(all(row['usage'] is None and not row['usage_complete'] for row in final['ledger']))
        self.assertTrue(all(call['transport_completion']['verified'] for call in final['calls']))

    async def test_received_B_without_ending_proof_is_preserved_unaccepted_without_new_dispatch(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import batch_request
        job=create_fixture(self.store);token=claim_job(job['id'],store=self.store);pid=next(iter(job['registrations']))
        await jobs._registration_step(job['id'],token,pid,store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
        current=self.store.read(job['id']);batch=batch_request(list(current['tasks'].values()),current['prompts']['verifier'],current['routes']['meaning'])
        # Simulate a crash after storing a legacy response, before task binding.
        with patch.object(jobs,'_apply_b_response',side_effect=RuntimeError('crash before binding')):
            with self.assertRaises(RuntimeError):
                await jobs._b_step(job['id'],token,batch,store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
        def lose_ending(j):
            call=next(c for c in j['calls'] if c['state']=='received')
            for row in j['ledger']:
                if row['logical_id']==call['logical_id']:row.update(finish_reason=None,usage_complete=False)
            call.pop('transport_completion',None)
            j['lease']['expires_at']=0
        self.store.mutate(job['id'],lose_ending)
        before=self.store.read(job['id']);snapshots={k:deepcopy(t['snapshot']) for k,t in before['tasks'].items()}
        async def forbidden(*args,**kwargs):raise AssertionError('cached response must not trigger another paid call')
        await run_job(job['id'],store=self.store,collect=forbidden,get_key=lambda _:'synthetic')
        final=self.store.read(job['id']);failed=final['calls'][-1]
        self.assertEqual(len(final['calls']),len(before['calls']))
        self.assertEqual(failed['state'],'failed');self.assertTrue(failed['unaccepted_response'])
        self.assertTrue(all(t['result'] is None for t in final['tasks'].values()))
        self.assertEqual({k:t['snapshot'] for k,t in final['tasks'].items()},snapshots)

    def test_transport_completion_is_protocol_specific_and_does_not_require_token_usage(self):
        from app.services.report_audit_jobs import _transport_completion
        for protocol,reason in (('messages','end_turn'),('chat','stop'),('responses','completed')):
            job={'ledger':[{'logical_id':'call','attempt_id':'real','status':'completed','protocol':protocol,'finish_reason':reason,'usage_complete':False}]}
            self.assertTrue(_transport_completion(job,'call',{'protocol':protocol}))
            for invalid in (None,'refusal','max_tokens','tool_use','wrong'):
                job['ledger'][0]['finish_reason']=invalid
                with self.subTest(protocol=protocol,invalid=invalid):
                    self.assertIsNone(_transport_completion(job,'call',{'protocol':protocol}))

    async def test_rejected_C_rows_do_not_discard_its_valid_explicit_material_request(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import decode_registration_sources,decode_registration_context
        job=create_fixture(self.store);token=claim_job(job['id'],store=self.store);parent=next(iter(job['registrations']))
        bad=registration_fixture();bad['items'][0]['importance']='invalid'
        bad['context_requests']={'source_refs':['@question/1']}
        async def initial(messages,**options):
            await self.collector(messages,**options)
            return json.dumps(bad,ensure_ascii=False),options['models'][0]
        await jobs._registration_step(job['id'],token,parent,store=self.store,collect=initial,get_key=lambda _:'synthetic')
        rejected=self.store.read(job['id']);p=rejected['registrations'][parent]
        self.assertEqual(p['attempts'],1)
        self.assertFalse(rejected['items']);self.assertFalse(rejected['tasks']);self.assertFalse(rejected['supplements'])
        self.assertEqual(p['requested']['source_refs'],['q1/r2','q1/r3','q1/r4'])
        self.assertFalse(p['unaccepted_material_requests'][0]['registration_accepted'])
        self.assertEqual(p['previous']['platform_feedback'][0]['candidate']['items'][0]['importance'],'invalid')
        async def repair(messages,**options):
            payload=decode_registration_context(json.loads(messages[1]['content']))
            self.assertIn('q1/r4',{u['ref'] for u in decode_registration_sources(payload)})
            self.assertEqual(payload['registration_reuse_template']['baseline_status'],'unaccepted_candidate')
            await self.collector(messages,**options)
            result=deepcopy(bad);result['context_requests']={}
            result['registration_template_hash']=payload['registration_reuse_template']['hash']
            result['items']=[{'item_id':i['item_id'],'reuse_previous_registration':True,
                **({'changes':{'importance':'core'}} if n==0 else {})} for n,i in enumerate(bad['items'])]
            return json.dumps(result,ensure_ascii=False),options['models'][0]
        await jobs._registration_step(job['id'],token,parent,store=self.store,collect=repair,get_key=lambda _:'synthetic')
        final=self.store.read(job['id'])
        self.assertEqual(final['registrations'][parent]['attempts'],2)
        self.assertEqual(final['registrations'][parent]['state'],'completed')
        self.assertEqual(len(final['registrations'][parent]['revisions']),1)
        self.assertEqual(len(final['calls']),2)
        self.assertTrue(final['tasks'])
        self.assertTrue(all(c['phase']=='registration' for c in final['calls']))
        self.assertEqual(final['body'],job['body']);self.assertEqual(final['frozen'],job['frozen'])

    async def test_rejected_C_bad_material_request_is_never_partially_applied(self):
        from app.services import report_audit_jobs as jobs
        job=create_fixture(self.store);token=claim_job(job['id'],store=self.store);parent=next(iter(job['registrations']))
        bad=registration_fixture();bad['items'][0]['importance']='invalid'
        bad['context_requests']={'source_refs':['q1/r4','q999/r0']}
        async def initial(messages,**options):
            await self.collector(messages,**options)
            return json.dumps(bad,ensure_ascii=False),options['models'][0]
        await jobs._registration_step(job['id'],token,parent,store=self.store,collect=initial,get_key=lambda _:'synthetic')
        rejected=self.store.read(job['id']);p=rejected['registrations'][parent]
        self.assertEqual(p['attempts'],1)
        self.assertFalse(p['requested'])
        self.assertNotIn('unaccepted_material_requests',p)
        self.assertFalse(rejected['items']);self.assertFalse(rejected['tasks'])
        self.assertTrue(any('未应用任何部分请求' in e['message'] for e in rejected['events']))

    async def test_complete_designated_scope_goes_to_B_without_rewriting_raw_C_or_calling_A(self):
        from tests.test_report_audit_target_contracts import bounded_scope_fixture
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import batch_request
        body,packet,raw=bounded_scope_fixture()
        frozen={'report_engine':'postwrite-v1','postwrite_packet':packet,'packet_fingerprint':fingerprint(packet)}
        job=create_job({'report_md':body,'input_snapshot':frozen,'version':1},history_id='bounded-material',login=None,
            prompts={'registration':'C登记','supplement':'A独立补充','verifier':'B核验'},writer_state={'draft':body,'calls':[]},store=self.store)
        token=claim_job(job['id'],store=self.store);parent=next(iter(job['registrations']))
        self.store.mutate(job['id'],lambda j:j['registrations'][parent].update(requested={'question_keys':['1','2']}))
        async def C(messages,**options):
            await self.collector(messages,**options)
            return json.dumps(raw,ensure_ascii=False),options['models'][0]
        await jobs._registration_step(job['id'],token,parent,store=self.store,collect=self.observed_success(C),get_key=lambda _:'synthetic')
        accepted=self.store.read(job['id']);item=next(iter(accepted['items'].values()))
        self.assertEqual(accepted['registrations'][parent]['state'],'completed')
        self.assertEqual(item['quantity']['question_keys'],[])
        self.assertFalse(item['context_complete'])
        self.assertTrue(item['gaps'])
        self.assertFalse(accepted['supplements'])
        self.assertTrue(item['frozen_at'])
        async def B(messages,**options):
            response,model=await self.collector(messages,**options)
            data=json.loads(response);payload=json.loads(messages[1]['content'])
            for result,target in zip(data['results'],payload['tasks']):
                result.update(interval=[len(target['players'])]*2,comparison_intervals=[])
            return json.dumps(data,ensure_ascii=False),model
        batch=batch_request(list(accepted['tasks'].values()),accepted['prompts']['verifier'],accepted['routes']['scope'])
        await jobs._b_step(job['id'],token,batch,store=self.store,collect=self.observed_success(B),get_key=lambda _:'synthetic')
        done=self.store.read(job['id']);view=job_view(done)
        self.assertEqual(view['items'][0]['state'],'completed')
        self.assertEqual(view['items'][0]['scope_result']['verdict'],'supported')
        before=deepcopy(done)
        # A read-only view includes live elapsed time. Compare at the same
        # instant while still asserting that neither stored record changes.
        with patch.object(jobs,'now',return_value=jobs.now()):
            self.assertEqual(job_view(done),job_view(before))
        self.assertEqual(done,before)
        jobs.stop_job(job['id'],None,store=self.store)
        stopped=self.store.read(job['id'])
        with patch.object(jobs,'require_background_llm_api_key',return_value='synthetic'):
            jobs.continue_job(job['id'],None,AuditActionRequest(version=1,expected_revision=stopped['revision'],idempotency_key='scope-no-rerun'),store=self.store)
        resumed=self.store.read(job['id'])
        self.assertEqual(resumed['calls'],done['calls'])
        self.assertEqual(resumed['tasks'],done['tasks'])
        with self.assertRaises(ValueError):
            jobs._mutate(self.store,job['id'],lambda j:j['items'][item['id']]['platform_bounded_scope_material'].update(historical_usage_verified=True))

    async def test_native_resume_readmits_game_label_without_repeating_C_or_completed_B(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import batch_request
        body='# 合成报告\n\nR2玩家认可玩法。\n\n代练、10人对刷等现象被提到。'
        job=create_job({'report_md':body,'input_snapshot':frozen_fixture(),'version':1},history_id='game-label-recovery',login=None,
            prompts={'registration':'C登记','supplement':'A独立补充','verifier':'B核验'},writer_state={'draft':body,'calls':[]},store=self.store)
        token=claim_job(job['id'],store=self.store);parent=next(iter(job['registrations']))
        self.store.mutate(job['id'],lambda row:row['registrations'][parent].update(requested={'question_keys':['1','2']}))
        real_admit=jobs.admit_item
        def old_gate(item,*args,**kwargs):
            if '10人对刷' in item['original']:raise ValueError('范围或主次判断缺必要群体、分母及比较范围')
            return real_admit(item,*args,**kwargs)
        async def initial(messages,**options):
            await self.collector(messages,**options)
            value=registration_fixture(body)
            value['items'][1]['original_citations']=[]
            return json.dumps(value,ensure_ascii=False),options['models'][0]
        with patch.object(jobs,'admit_item',side_effect=old_gate):
            await jobs._registration_step(job['id'],token,parent,store=self.store,collect=initial,get_key=lambda _:'synthetic')
        current=self.store.read(job['id'])
        batch=batch_request(list(current['tasks'].values()),current['prompts']['verifier'],current['routes']['meaning'])
        await jobs._b_step(job['id'],token,batch,store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
        self.store.mutate(job['id'],lambda row:row['registrations'][parent].update(attempts=3))
        jobs.stop_job(job['id'],None,store=self.store)
        before=self.store.read(job['id']);done={key:deepcopy(task) for key,task in before['tasks'].items()}
        self.assertTrue(all(task['state']=='completed' for task in done.values()))
        with patch.object(jobs,'require_background_llm_api_key',return_value='synthetic'):
            jobs.continue_job(job['id'],None,AuditActionRequest(version=1,expected_revision=before['revision'],idempotency_key='game-local'),store=self.store)
        after=self.store.read(job['id'])
        self.assertEqual(after['registrations'][parent]['state'],'completed')
        self.assertEqual(after['registrations'][parent]['attempts'],3)
        self.assertEqual(after['calls'],before['calls'])
        self.assertTrue(all(after['tasks'][key]==task for key,task in done.items()))
        self.assertEqual(len(after['tasks']),len(done)+1)
        self.assertEqual(after['registrations'][parent]['revisions'],before['registrations'][parent]['revisions'])

    async def prior_numeric_admission_job(self, text):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import batch_request
        body = '# 合成报告\n\nR2玩家认可玩法。\n\n' + text
        job = create_job({'report_md':body,'input_snapshot':frozen_fixture(),'version':1},
            history_id='numeric-local-' + uuid.uuid4().hex,login=None,
            prompts={'registration':'C登记','supplement':'A独立补充','verifier':'B核验'},
            writer_state={'draft':body,'calls':[]},store=self.store)
        token=claim_job(job['id'],store=self.store);parent=next(iter(job['registrations']))
        self.store.mutate(job['id'],lambda row:row['registrations'][parent].update(requested={'question_keys':['1','2']}))
        actual_admit=jobs.admit_item
        def previous_numeric_gate(item,*args,**kwargs):
            if item['original']==text:
                raise ValueError('范围或主次判断缺必要群体、分母及比较范围')
            return actual_admit(item,*args,**kwargs)
        async def initial(messages,**options):
            await self.collector(messages,**options)
            raw=registration_fixture(body)
            raw['items'][1].update(item_id='C3',required_source_refs=['q1/r2','q2/r3'],
                original_citations=[{'raw_citation':'R2','source_refs':['q1/r2']},
                                    {'raw_citation':'R3','source_refs':['q2/r3']}])
            raw['coverage'][-1]['item_ids']=['C3']
            return json.dumps(raw,ensure_ascii=False),options['models'][0]
        with patch.object(jobs,'admit_item',side_effect=previous_numeric_gate):
            await jobs._registration_step(job['id'],token,parent,store=self.store,collect=initial,get_key=lambda _:'synthetic')
        current=self.store.read(job['id'])
        batch=batch_request(list(current['tasks'].values()),current['prompts']['verifier'],current['routes']['meaning'])
        await jobs._b_step(job['id'],token,batch,store=self.store,collect=self.collector,get_key=lambda _:'synthetic')
        self.store.mutate(job['id'],lambda row:row['registrations'][parent].update(attempts=3))
        jobs.stop_job(job['id'],None,store=self.store)
        # These steps were called manually, so simulate run_job's finally block
        # after the old executor exits; stop alone must not steal a live lease.
        jobs._mutate(self.store,job['id'],lambda row:row['lease'].update(expires_at=0))
        return self.store.read(job['id']),parent

    async def test_native_resume_readmits_multi_player_winrates_without_C_or_completed_B_repeat(self):
        from app.services import report_audit_jobs as jobs
        before,parent=await self.prior_numeric_admission_job('R2认为50场70%胜率较可信，R3认为1000场51%胜率较弱。')
        completed=deepcopy(before['tasks'])
        self.assertTrue(all(t['state']=='completed' for t in completed.values()))
        with patch.object(jobs,'require_background_llm_api_key',return_value='synthetic'):
            jobs.continue_job(before['id'],None,AuditActionRequest(version=1,
                expected_revision=before['revision'],idempotency_key='winrate-local'),store=self.store)
        after=self.store.read(before['id'])
        self.assertEqual(after['registrations'][parent]['state'],'completed')
        self.assertEqual(after['registrations'][parent]['attempts'],3)
        self.assertEqual(after['registrations'][parent]['revisions'],before['registrations'][parent]['revisions'])
        self.assertEqual(after['calls'],before['calls'])
        self.assertEqual(len(after['tasks']),len(completed)+1)
        self.assertTrue(all(after['tasks'][k]==t for k,t in completed.items()))
        sends=[]
        async def B_only(messages,**options):
            payload=json.loads(messages[1]['content'])
            self.assertNotIn('owner_fragments',payload)
            self.assertNotEqual(messages[0]['content'],'A独立补充')
            self.assertFalse({t['task_id'] for t in payload['tasks']} & set(completed))
            sends.append(payload)
            return await self.collector(messages,**options)
        await run_job(before['id'],store=self.store,collect=B_only,get_key=lambda _:'synthetic')
        done=self.store.read(before['id'])
        self.assertEqual(done['state'],'ended')
        self.assertEqual(len(sends),1)
        self.assertTrue(all(done['tasks'][k]==t for k,t in completed.items()))
        self.assertEqual(done['registrations'][parent]['revisions'],before['registrations'][parent]['revisions'])
        self.assertTrue(any('未再次请求C' in event['message'] for event in done['events']))

    async def test_local_numeric_readmission_does_not_admit_real_population_without_quantity(self):
        from app.services import report_audit_jobs as jobs
        before,parent=await self.prior_numeric_admission_job('R2、R3认为70%的玩家认可这个系统。')
        with patch.object(jobs,'require_background_llm_api_key',return_value='synthetic'):
            jobs.continue_job(before['id'],None,AuditActionRequest(version=1,
                expected_revision=before['revision'],idempotency_key='population-stays-blocked'),store=self.store)
        after=self.store.read(before['id'])
        row=next(x for x in after['items'].values() if '70%' in x['original'])
        self.assertEqual(row['state'],'registration_blocked')
        self.assertFalse(row.get('frozen_at'))
        self.assertEqual(after['tasks'],before['tasks'])
        self.assertEqual(after['calls'],before['calls'])
        self.assertEqual(after['registrations'][parent]['revisions'],before['registrations'][parent]['revisions'])

    async def test_local_winrate_readmission_requires_actual_accepted_delivery_and_complete_context(self):
        from app.services import report_audit_jobs as jobs
        for mode in ('gap','context','missing_receipt','changed_required_source'):
            with self.subTest(mode=mode):
                before,parent=await self.prior_numeric_admission_job('R2认为70%胜率较好，R3认为51%胜率较弱。')
                work=deepcopy(before);item=next(x for x in work['items'].values() if '70%' in x['original'])
                if mode=='gap':item['gaps']=[{'kind':'registration_missing','detail':'真实缺口'}]
                elif mode=='context':item['context_complete']=False
                elif mode=='missing_receipt':work['calls']=[x for x in work['calls'] if x.get('collection')!='registrations']
                else:item['required_source_refs'].append('q1/r4')
                fixed=deepcopy(work)
                jobs._retry_complete_registration_admission(work)
                self.assertEqual(work,fixed)

    async def test_local_game_readmission_never_clears_real_gaps_or_undelivered_sources(self):
        from app.services import report_audit_jobs as jobs
        for change in ({'gaps':[{'kind':'registration_missing','detail':'真实缺口'}]}, {'context_complete':False}):
            item={'id':'x','item_id':'C1','original':'代练、10人对刷等现象被提到。','target':'代练、10人对刷等现象被提到。',
                'kind':'fact','registration_contract':REGISTRATION_CONTRACT,'required_checks':['source','meaning'],
                'state':'registration_blocked','context_complete':True,'gaps':[],
                'reason':'范围或主次判断缺必要群体、分母及比较范围',**change}
            job={'items':{'x':item},'registrations':{}};before=deepcopy(job)
            with patch.object(jobs,'_admit',side_effect=AssertionError('不能跳过真实缺口')):
                jobs._retry_complete_registration_admission(job)
            self.assertEqual(job,before)

    async def test_reused_unfrozen_C_fields_gain_real_delivery_without_repeating_frozen_B(self):
        from app.services import report_audit_jobs as jobs
        body = BODY.replace("# 合成报告", "# 合成报告" + "完整标题" * 250)
        job = create_job({"report_md": body, "input_snapshot": frozen_fixture(), "version": 1}, history_id="reuse-wire",
            login=None, prompts={"registration": "C登记", "supplement": "A独立补充", "verifier": "B核验"},
            writer_state={"draft": body, "calls": []}, store=self.store)
        job = self.legacy_material_job(job)
        token = claim_job(job["id"], store=self.store);batch = next(iter(job["registrations"]))
        raw = registration_fixture(body)
        raw["items"][0]["required_source_refs"] = ["q1/r2", "q1/r4"]
        raw["context_requests"] = {"source_refs": ["q1/r4"]}
        async def initial(messages, **options):
            await self.collector(messages, **options)
            return json.dumps(raw, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, batch, store=self.store, collect=initial, get_key=lambda _: "synthetic")
        before = self.store.read(job["id"])
        self.assertTrue(before["tasks"])
        self.store.mutate(job["id"], lambda j:j["registrations"][batch].update(state="queued"))
        async def compact(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertIn("传输短引用", messages[0]["content"])
            frozen = {i["item_id"]:i["reuse_reference"] for i in payload["readonly_frozen_registration"]["items"]}
            response = deepcopy(raw);response["context_requests"] = {}
            response["registration_template_hash"] = payload["registration_reuse_template"]["hash"]
            response["items"] = [frozen.get(i["item_id"], {"item_id":i["item_id"],"reuse_previous_registration":True}) for i in raw["items"]]
            await self.collector(messages, **options)
            return json.dumps(response, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, batch, store=self.store, collect=compact, get_key=lambda _: "synthetic")
        after = self.store.read(job["id"])
        self.assertEqual(after["registrations"][batch]["state"], "completed")
        self.assertTrue(all(after["tasks"][k] == t for k,t in before["tasks"].items()))
        item = next(i for i in after["items"].values() if i["item_id"] == "C2")
        self.assertFalse(item["gaps"])
        self.assertEqual(jobs._accepted_item_delivery(after, item)["readonly_report"], body)
        self.assertNotIn("reuse_previous_registration", json.dumps(after["registrations"][batch]["previous"]))

    async def test_rejected_transport_feedback_keeps_template_and_bad_wire_explicit(self):
        from app.services import report_audit_jobs as jobs
        from tests.test_report_audit_target_contracts import LosslessCSourceTests, packet_fixture
        payload = LosslessCSourceTests().context_payload()
        candidate = {"items": [{"item_id": "C2", "reuse_previous_registration": True}], "registration_template_hash": "wrong"}
        result = jobs.registration_validation_feedback(candidate, payload["readonly_report"], payload["owner_fragment_ids"], packet_fixture(),
            delivered_refs=[u["ref"] for u in jobs.registration_sources(packet_fixture())],
            previous=payload["previous_registration"], reuse_template=payload["registration_reuse_template"],
            reason="C沿用登记模板哈希不一致，不能沿用过期草稿")
        self.assertEqual(result["items"], payload["previous_registration"]["items"])
        self.assertFalse(result["platform_feedback"][-1]["accepted"])
        self.assertEqual(result["platform_feedback"][-1]["candidate"], candidate)

    async def test_followup_context_sharing_preserves_frozen_B_and_proves_historical_delivery(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import decode_registration_context
        body = BODY.replace("# 合成报告", "# 合成报告" + "完整标题" * 250)
        job = create_job({"report_md": body, "input_snapshot": frozen_fixture(), "version": 1},
            history_id="shared-full-context", login=None,
            prompts={"registration": "C登记", "supplement": "A独立补充", "verifier": "B核验"},
            writer_state={"draft": body, "calls": []}, store=self.store)
        token = claim_job(job["id"], store=self.store)
        batch = next(iter(job["registrations"]))
        first = registration_fixture(body)
        first["items"][0].update(required_source_refs=["q1/r2", "q1/r4"], context_complete=False)
        first["context_requests"] = {"source_refs": ["q1/r4"]}
        async def initial(messages, **options):
            await self.collector(messages, **options)
            return json.dumps(first, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, batch, store=self.store,
            collect=initial, get_key=lambda login: "synthetic-key")
        before = self.store.read(job["id"])
        self.assertTrue(before["tasks"])
        self.store.mutate(job["id"], lambda row: row["registrations"][batch].update(state="queued"))
        observed = []
        async def completed(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertIn("registration_context_format", payload)
            self.assertEqual(decode_registration_context(payload)["readonly_report"], body)
            observed.append(payload)
            await self.collector(messages, **options)
            final = deepcopy(first)
            final["items"][0]["context_complete"] = True
            final["context_requests"] = {}
            return json.dumps(final, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, batch, store=self.store,
            collect=completed, get_key=lambda login: "synthetic-key")
        after = self.store.read(job["id"])
        self.assertTrue(observed)
        self.assertEqual(after["registrations"][batch]["state"], "completed")
        self.assertTrue(all(after["tasks"][key] == task for key, task in before["tasks"].items()))
        item = next(i for i in after["items"].values() if i["item_id"] == "C2")
        self.assertEqual(jobs._accepted_item_delivery(after, item)["readonly_report"], body)
        self.assertEqual(after["calls"][0], before["calls"][0])

    async def test_explicit_C_group_is_fully_expanded_before_freezing_B_materials(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        batch = next(iter(job["registrations"]))
        self.store.mutate(job["id"], lambda row: row["registrations"][batch].update(requested={"question_keys": ["1", "2"]}))
        async def grouped(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertTrue(payload["source_reference_groups"])
            await self.collector(messages, **options)
            value = registration_fixture()
            value["items"][0]["required_source_refs"] = ["@question/1"]
            return json.dumps(value, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, batch, store=self.store,
            collect=grouped, get_key=lambda login: "synthetic-key")
        saved = self.store.read(job["id"])
        self.assertEqual(saved["registrations"][batch]["state"], "completed")
        item = next(i for i in saved["items"].values() if i["item_id"] == "C2")
        self.assertEqual(item["required_source_refs"], ["q1/r2", "q1/r3", "q1/r4"])
        self.assertTrue(saved["tasks"])
        self.assertNotIn("@question/", json.dumps(saved["tasks"]))
        self.assertTrue(jobs._accepted_item_delivery(saved, item))

    async def test_compact_C_receipt_proves_exact_delivery_before_B_handoff(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import decode_registration_sources
        frozen = frozen_fixture()
        packet = frozen["postwrite_packet"]
        for unit in packet["source_units"]:
            unit["column_index"] = int(unit["question_key"])
            unit["question"]["original"] *= 80
        frozen["packet_fingerprint"] = fingerprint(packet)
        job = create_job({"report_md": BODY, "input_snapshot": frozen, "version": 1},
            history_id="lossless-source-proof", login=None,
            prompts={"registration": "C登记", "supplement": "A独立补充", "verifier": "B核验"},
            writer_state={"draft": BODY, "calls": []}, store=self.store)
        token = claim_job(job["id"], store=self.store)
        batch = next(iter(job["registrations"]))
        await jobs._registration_step(job["id"], token, batch, store=self.store,
            collect=self.collector, get_key=lambda login: "synthetic-key")
        saved = self.store.read(job["id"])
        self.assertEqual(saved["registrations"][batch]["state"], "completed")
        self.assertTrue(saved["tasks"])
        delivered = jobs._accepted_item_delivery(saved, next(iter(saved["items"].values())))
        self.assertIn("source_unit_format", delivered)
        original_by_ref = {u["ref"]: u for u in jobs.registration_sources(packet)}
        self.assertTrue(all(original_by_ref[u["ref"]] == u for u in decode_registration_sources(delivered)))
        self.assertEqual(saved["frozen"], job["frozen"])

    async def test_lossless_wire_delivery_is_read_as_full_material_not_missing_sources(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import encode_registration_sources
        from tests.test_report_audit_target_contracts import LosslessCSourceTests
        payload = LosslessCSourceTests().source_payload()
        packet = {"source_units": deepcopy(payload["source_units"]), "questions": [], "statistics": {}}
        encoded = encode_registration_sources(payload)
        item = {"id": "source-delivery", "item_id": "C1", "required_source_refs": ["q1/r0", "q1/r29"], "context_complete": False, "gaps": []}
        self.assertEqual(jobs._unread_item_sources(item, packet, encoded), [])
        self.assertEqual(jobs._pending_c_background_sources(item, packet, encoded,
            {"question_keys": ["1"]}, registration_items=[item]), [])

    async def test_same_scope_material_completion_preserves_completed_work_and_pending_semantic_item(self):
        from app.services import report_audit_jobs as jobs
        from tests.test_report_audit_target_packing import repeated_selection_fixture
        for other_pending in (False, True):
            with self.subTest(other_pending=other_pending):
                body, packet, item, proof = repeated_selection_fixture()
                item['registration_batch_id'] = 'parent'
                parent = {'state': 'waiting_retry', 'previous': {'context_requests': {'question_keys': ['1']}}}
                frozen_old = {'id': 'old-B', 'state': 'completed', 'snapshot': {'fixed': 'unchanged'}, 'result': {'verdict': 'supported'}}
                job = {'body': body, 'frozen': {}, 'prompts': {'verifier': '规则'}, 'items': {item['id']: item},
                    'registrations': {'parent': parent}, 'tasks': {'old-B': frozen_old}, 'events': []}
                if other_pending:
                    job['items']['other'] = {'id': 'other', 'registration_batch_id': 'parent', 'kind': 'fact', 'gaps': [{'kind': 'registration_missing'}]}
                before = deepcopy((proof, frozen_old))
                with patch.object(jobs, 'validate_frozen', return_value=packet), \
                     patch.object(jobs, '_quantity_prerequisites', return_value=[proof]), \
                     patch.object(jobs, '_refresh_supplement_gates'), patch.object(jobs, '_event'):
                    self.assertTrue(jobs._complete_registered_objective_quantities(job))
                    self.assertFalse(jobs._complete_registered_objective_quantities(job))
                self.assertEqual(job['items'][item['id']]['state'], 'completed')
                self.assertEqual(parent['state'], 'waiting_retry' if other_pending else 'completed')
                self.assertEqual((proof, frozen_old), before)
                self.assertEqual(job['tasks'], {'old-B': frozen_old})

    async def test_explicit_link_reuses_actual_C_delivered_quantity_and_completes_without_repeat(self):
        from app.services import report_audit_packing as packing
        from tests.test_report_audit_target_packing import linked_quantity_fixture
        body, packet, raw = linked_quantity_fixture()
        frozen = frozen_fixture()
        frozen.update(postwrite_packet=packet, packet_fingerprint=fingerprint(packet))
        job = create_job({"report_md": body, "input_snapshot": frozen, "version": 1}, history_id="reuse-count", login=None,
            prompts={"registration": "C", "supplement": "A", "verifier": "B"}, writer_state={"draft": body}, store=self.store)
        self.store.mutate(job["id"], lambda r: [p.update(requested={"question_keys": ["1", "2"]}) for p in r["registrations"].values()])
        stages = []
        async def collect(messages, **options):
            answer, model = await self.collector(messages, **options)
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                stages.append("C")
                return json.dumps(raw, ensure_ascii=False), model
            stages.append("B")
            self.assertEqual(len(payload["tasks"]), 1)
            self.assertEqual(payload["tasks"][0]["precomputed_quantities"][0]["computed"]["count"], 3)
            return answer, model
        with patch.object(packing, "exact_quantity", wraps=packing.exact_quantity) as calculate:
            await run_job(job["id"], store=self.store, collect=collect, get_key=lambda login: "synthetic-key")
            self.assertEqual(calculate.call_count, 1)
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(stages, ["C", "B"])
        self.assertTrue(any("未重跑已完成计算" in e["message"] for e in done["events"]))
        before = deepcopy(done)
        await run_job(job["id"], store=self.store, collect=collect, get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(job["id"])["tasks"], before["tasks"])
        self.assertEqual(stages, ["C", "B"])

    def setUp(self):
        # Unit jobs have no archive. Actual archive/version binding has its
        # own integration controls and is never bypassed in production.
        binding = patch("app.services.report_audit_jobs._require_binding")
        binding.start()
        self.addCleanup(binding.stop)
        for name, value in (("FEISHU_LOGIN_REQUIRED", False), ("REPORT_AUDIT_CAPABILITIES", capabilities()),
                            ("REPORT_AUDIT_RETRY_SECONDS", 0)):
            switch = patch.object(config, name, value)
            switch.start()
            self.addCleanup(switch.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = JobStore(Path(folder.name) / "jobs")

    async def collector(self, messages, **options):
        self.assertEqual(options["max_http_attempts"], 1)
        call_id = uuid.uuid4().hex
        event = options["on_attempt_event"]
        await event({"status": "started", "call_id": call_id, "protocol": "messages"})
        payload = json.loads(messages[1]["content"])
        if "owner_fragments" in payload:
            result = registration_fixture()
        else:
            result = {"results": [{"task_id": task["task_id"], "task_snapshot_hash": task["task_snapshot_hash"],
                "execution_status": "completed", "verdict": "supported", "risk": "none", "reason": "原回答支持该判断",
                "source_refs": task["allowed_source_refs"], "precision": task["precision"], "citation_issues": []} for task in payload["tasks"]]}
        await event({"status": "completed", "call_id": call_id, "protocol": "messages", "finish_reason": "end_turn",
                     "usage_complete": True, "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}})
        return json.dumps(result, ensure_ascii=False), options["models"][0]

    async def test_normal_auto_completion_and_duplicate_start_never_repeats(self):
        job = create_fixture(self.store)
        same = create_fixture(self.store)
        self.assertEqual(same["id"], job["id"])
        await run_job(job["id"], store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended", done.get("reason"))
        self.assertEqual(job_view(done)["tiers"]["core"]["completed"], 2)
        self.assertEqual(summary(done["ledger"])["actual_attempts"], 2)
        await run_job(job["id"], store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(job["id"])["calls"], done["calls"])
        self.assertNotIn("synthetic-key", json.dumps(done))

    async def test_literal_C_material_delivery_logs_candidates_and_preserves_originals(self):
        from app.services import report_audit_jobs as jobs
        from tests.test_report_audit_target_contracts import LiteralSourceDeliveryContracts
        body, packet, item = LiteralSourceDeliveryContracts.fixture()
        frozen = frozen_fixture()
        frozen.update(postwrite_packet=packet, packet_fingerprint=fingerprint(packet))
        job = create_job({"report_md": body, "input_snapshot": frozen, "version": 1}, history_id="literal-case", login=None,
            prompts={"registration": "C", "supplement": "A", "verifier": "B"}, writer_state={"draft": body}, store=self.store)
        # This complete report has a title and one claim; create_job owns both.
        batch_id = next(iter(job["registrations"]))
        owners = job["registrations"][batch_id]["owner_ids"]
        item.update(registration_batch_id=batch_id)
        item["id"] = fingerprint({"body": fingerprint(body), "owner_ids": owners, "local_id": item["item_id"]})[:24]
        self.store.mutate(job["id"], lambda r: r["items"].update({item["id"]: deepcopy(item)}))
        token = claim_job(job["id"], store=self.store)
        async def registered(messages, **options):
            payload = json.loads(messages[1]["content"])
            refs = payload["literal_source_candidates"]["additional_source_refs"]
            self.assertEqual(refs, ["q1/r2", "q1/r3", "q1/r4", "q2/r3"])
            _, model = await self.collector(messages, **options)
            raw = registration_fixture(body)
            row = deepcopy(item)
            for key in ("id", "body_hash", "registration_batch_id"):
                row.pop(key)
            row.update(gaps=[], context_complete=True, required_source_refs=refs)
            raw["items"] = [row]
            raw["coverage"][1]["item_ids"] = [row["item_id"]]
            return json.dumps(raw, ensure_ascii=False), model
        await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=registered, get_key=lambda login: "synthetic-key")
        after = self.store.read(job["id"])
        self.assertTrue(any("词面命中不代表支持" in e["message"] for e in after["events"]))
        self.assertEqual(after["registrations"][batch_id]["state"], "completed")
        self.assertEqual(after["supplements"], {})
        self.assertEqual((after["body"], after["frozen"]), (job["body"], job["frozen"]))
        accepted = jobs._accepted_item_delivery(after, after["items"][item["id"]])
        self.assertEqual(accepted["literal_source_candidates"]["additional_source_refs"], ["q1/r2", "q1/r3", "q1/r4", "q2/r3"])

    async def test_registration_notes_auto_deliver_to_B_without_C_A_loop_and_uncertain_is_not_pass(self):
        body, raw = registration_notes_fixture()
        job = create_job({"report_md": body, "input_snapshot": frozen_fixture(), "version": 1},
            history_id="notes", login=None, prompts={"registration": "C", "supplement": "A", "verifier": "B"},
            writer_state={"draft": body}, store=self.store)
        # This case starts with the designated material delivered. A separate
        # negative control proves genuinely unread answers still require C.
        self.store.mutate(job["id"], lambda row: [parent.update(requested={"question_keys": ["1", "2"]})
                                                for parent in row["registrations"].values()])
        stages = []
        async def collector(messages, **options):
            value, model = await self.collector(messages, **options)
            payload = json.loads(messages[1]["content"])
            stages.append("C" if "owner_fragments" in payload else "B")
            if "owner_fragments" in payload:
                return json.dumps(raw, ensure_ascii=False), model
            for task in payload["tasks"]:
                self.assertTrue(task["verification_notes"])
            parsed = json.loads(value)
            for result in parsed["results"]:
                result.update(verdict="uncertain", reason="原答已完整阅读，但主次表达存在真实解释边界")
            return json.dumps(parsed, ensure_ascii=False), model
        await run_job(job["id"], store=self.store, collect=collector, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended", done.get("reason"))
        self.assertEqual(stages, ["C", "B"])
        self.assertFalse(done["supplements"])
        self.assertTrue(all(p["state"] == "completed" for p in done["registrations"].values()))
        tier = job_view(done)["tiers"]["core"]
        self.assertEqual((tier["completed"], tier["uncertain"], tier["unverifiable"]), (2, 2, 0))
        before = deepcopy(done["calls"])
        await run_job(job["id"], store=self.store, collect=collector, get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(job["id"])["calls"], before)

    async def test_unverifiable_B_is_terminal_visible_and_not_backflow_or_high(self):
        job = create_fixture(self.store)
        async def collector(messages, **options):
            value, model = await self.collector(messages, **options)
            parsed = json.loads(value)
            if "results" in parsed:
                parsed["results"][0].update(execution_status="unverifiable", verdict=None, risk=None,
                    missing_context="已读指定材料，无法确定原句所指的经历范围")
            return json.dumps(parsed, ensure_ascii=False), model
        await run_job(job["id"], store=self.store, collect=collector, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended")
        self.assertEqual(job_view(done)["tiers"]["core"]["unverifiable"], 1)
        self.assertFalse(done["supplements"])
        before = deepcopy(done["calls"])
        await run_job(job["id"], store=self.store, collect=collector, get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(job["id"])["calls"], before)

    async def test_frozen_notes_and_comparison_objects_cannot_be_mutated(self):
        job = create_fixture(self.store)
        await run_job(job["id"], store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        before = self.store.read(job["id"])
        identifier = next(iter(before["items"]))
        for field, value in (("verification_notes", [{"field": "wording", "detail": "事后新备注"}]),
                             ("comparison_targets", ["事后替换比较对象"])):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    _mutate(self.store, job["id"], lambda row: row["items"][identifier].update({field: value}))
                self.assertEqual(self.store.read(job["id"]), before)

    def _retention_fixture(self, specs, *, frozen=None, requested=None):
        body = "# 跨轮材料\n\n" + "\n\n".join(spec["original"] for spec in specs)
        blocks = fragments(body)
        raw = {"registration_contract": REGISTRATION_CONTRACT, "items": [], "coverage": [{"fragment_id": blocks[0]["id"], "disposition": "no_claim",
            "item_ids": [], "reason": "标题"}], "context_requests": {"question_keys": ["2"]}}
        template = registration_fixture()["items"][0]
        for block, spec in zip(blocks[1:], specs):
            item = deepcopy(template)
            item.update(original=block["text"], target=block["text"], fragment_ids=[block["id"]], original_citations=[])
            item.update(deepcopy(spec))
            raw["items"].append(item)
            raw["coverage"].append({"fragment_id": block["id"], "disposition": "registered", "item_ids": [item["item_id"]]})
        job = create_job({"report_md": body, "input_snapshot": frozen or frozen_fixture(), "version": 1},
            history_id="retention-" + uuid.uuid4().hex, login=None,
            prompts={"registration": "C", "supplement": "A", "verifier": "B"}, writer_state={"draft": body}, store=self.store)
        job = self.legacy_material_job(job)
        batch_id = next(iter(job["registrations"]))
        self.store.mutate(job["id"], lambda row: row["registrations"][batch_id].update(
            requested=deepcopy(requested or {"source_refs": ["q2/r4"], "question_keys": ["1", "2"]})))
        return self.store.read(job["id"]), raw, batch_id

    async def _retention_step(self, job, raw, batch_id, token=None):
        from app.services import report_audit_jobs as jobs
        token = token or claim_job(job["id"], store=self.store)
        async def candidate(messages, **options):
            return json.dumps(raw, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=self.observed_success(candidate),
                                      get_key=lambda login: "synthetic-key")
        saved = self.store.read(job["id"])
        self.assertTrue(saved["registrations"][batch_id]["revisions"], saved["registrations"][batch_id].get("reason"))
        return saved, token

    async def test_retention_C17_C29_shaped_required_refs_survive_582_to_527_shrink(self):
        from app.services.report_audit_registration import registration_payload
        # Synthetic answers reproduce the observed reference geometry, without
        # embedding the real report or players' answers in the regression suite.
        packet = frozen_fixture()["postwrite_packet"]
        packet["questions"] = [{"key": str(key), "title": "合成题" + str(key), "type": "open_text", "selected": True,
            "definition": {}} for key in (1, 3, 4, 7, 8, 9, 12)]
        packet["source_units"] = [{"ref": f"q{key}/r{row}", "question_key": str(key), "source_row": row,
            "player": f"P{row:05d}", "original": "合成原答", "kind": "open_text",
            "question": {"original": "合成题" + str(key), "type": "open_text"}}
            for key, count in ((1, 312), (3, 77), (4, 77), (7, 78), (8, 78), (9, 78), (12, 35))
            for row in range(2, count + 2)]
        packet["players"] = [f"P{row:05d}" for row in range(2, 314)]
        packet["statistics_markdown"] = "<metadata>总样本: 312, 有效样本: 312</metadata>"
        dropped = {f"q{key}/r{row}" for key, count in ((7, 69), (8, 71), (9, 69)) for row in range(2, count + 2)}
        old = {unit["ref"] for unit in packet["source_units"] if unit["question_key"] in {"1", "7", "8", "9", "12"}}
        C17 = [f"q{key}/r{row}" for key, count in ((7, 7), (8, 2), (9, 5)) for row in range(2, count + 2)]
        C17 += [f"q12/r{row}" for row in range(2, 8)]
        C29 = sorted(ref for ref in old if ref.startswith(("q7/", "q8/", "q9/", "q12/")))
        frozen = {"report_engine": "postwrite-v1", "postwrite_packet": packet, "packet_fingerprint": fingerprint(packet)}
        caps = json.loads(capabilities())
        caps["registration"]["context_tokens"] = 1000000
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(caps)):
            job, raw, batch_id = self._retention_fixture([
                {"item_id": "C17", "original": "一个普通构成观察。", "importance": "supplementary", "required_source_refs": C17,
                 "context_complete": False, "gaps": [{"gap_id": "context", "kind": "registration_missing", "detail": "必要背景待补"}]},
                {"item_id": "C29", "original": "一个群体主次判断。", "kind": "comparison", "required_source_refs": C29,
                 "gaps": [{"gap_id": "scope", "kind": "scope_unclear", "detail": "群体尚待明确", "fields": ["population"]}]}],
                frozen=frozen, requested={"source_refs": sorted(old - dropped), "question_keys": ["1", "7", "8", "9", "12"]})
            raw["context_requests"] = {"question_keys": ["3", "4"]}
            saved, _ = await self._retention_step(job, raw, batch_id)
        parent = saved["registrations"][batch_id]
        delivered = set(parent["accepted_deliveries"]["1"]["source_refs"])
        next_payload = registration_payload(saved["body"], parent["owner_ids"], packet, previous=parent["previous"], requested=parent["requested"])
        next_refs = {unit["ref"] for unit in next_payload["source_units"]}
        definitions = {"metadata/question/" + question["key"] for question in packet["questions"]}
        self.assertLessEqual(definitions, delivered)
        self.assertLessEqual(definitions, next_refs)
        self.assertEqual((len(delivered - definitions), len(dropped), len(set(C17) & dropped), len(set(C29) & dropped)), (582, 209, 14, 209))
        self.assertEqual(len(next_refs - definitions), 736)
        self.assertLessEqual(set(C17) | set(C29), next_refs)
        self.assertEqual(parent["requested"]["question_keys"], ["3", "4"])
        self.assertEqual(parent["requested"]["source_refs"], sorted(old))
        self.assertEqual((saved["supplements"], saved["tasks"]), ({}, {}))

    async def test_retention_supplementary_gap_and_admission_rejection_keep_required_refs(self):
        for mode in ("ordinary_gap", "admission"):
            with self.subTest(mode=mode):
                spec = {"item_id": "C1", "original": "一项普通判断。", "required_source_refs": ["q1/r2"], "importance": "supplementary"}
                if mode == "ordinary_gap":
                    spec["gaps"] = [{"gap_id": "missing", "kind": "registration_missing", "detail": "明确背景尚未读齐"}]
                else:
                    spec.update(kind="comparison", comparison_targets=[])
                job, raw, batch_id = self._retention_fixture([spec])
                saved, _ = await self._retention_step(job, raw, batch_id)
                parent = saved["registrations"][batch_id]
                self.assertEqual(parent["requested"]["source_refs"], ["q1/r2", "q2/r4"])
                self.assertEqual(parent["requested"]["question_keys"], ["2"])
                if mode == "admission":
                    self.assertEqual(next(iter(saved["items"].values()))["state"], "registration_blocked")

    async def test_retention_explicit_necessary_dependencies_not_general_links_or_frozen_independent_items(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import batch_request
        job, raw, batch_id = self._retention_fixture([
            {"item_id": "C1", "original": "仍需补齐的判断。", "required_source_refs": ["q1/r2"],
             "report_internal_links": [{"fragment_ids": [], "source_refs": [], "relationship": "独立背景相关"}],
             "gaps": [{"gap_id": "missing", "kind": "registration_missing", "detail": "范围背景待补"}]},
            {"item_id": "C2", "original": "该判断的必要依据。", "required_source_refs": ["q1/r3"], "supports_core_ids": ["C1"]},
            {"item_id": "C3", "original": "独立背景判断。", "required_source_refs": ["q1/r4"]}])
        raw["items"][0]["report_internal_links"][0]["fragment_ids"] = raw["items"][2]["fragment_ids"]
        saved, token = await self._retention_step(job, raw, batch_id)
        self.assertEqual(saved["registrations"][batch_id]["requested"]["source_refs"], ["q1/r2", "q1/r3", "q2/r4"])
        self.assertTrue(all(item["frozen_at"] for item in saved["items"].values() if item["item_id"] in {"C2", "C3"}))
        before = deepcopy(saved["tasks"])
        for task_id in list(before):
            batch = batch_request([before[task_id]], saved["prompts"]["verifier"], before[task_id]["snapshot"]["route"])
            await jobs._b_step(job["id"], token, batch, store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        completed = deepcopy(self.store.read(job["id"])["tasks"])
        saved, _ = await self._retention_step(job, raw, batch_id, token)
        self.assertEqual(saved["tasks"], completed)
        self.assertTrue(all(task["state"] == "completed" and task["attempts"] == 1 for task in completed.values()))
        self.assertEqual({key: task["snapshot"] for key, task in completed.items()}, {key: task["snapshot"] for key, task in before.items()})

    async def test_retention_pending_scope_keeps_refs_without_replacing_meaning_snapshot(self):
        job, raw, batch_id = self._retention_fixture([{"item_id": "C1", "original": "多数玩家有这一体验。",
            "required_source_refs": ["q1/r2", "q1/r3"], "quantity": {"question_keys": [], "mode": "subjective",
                "count_method": "semantic", "population": "all", "predicate": "有这一体验", "scope_text": "多数", "group": None},
            "gaps": [{"gap_id": "scope", "kind": "scope_unclear", "detail": "计数题待明确", "fields": ["question_keys"], "blocks": "quantity"}]}])
        saved, token = await self._retention_step(job, raw, batch_id)
        item = next(iter(saved["items"].values()))
        self.assertTrue(item["pending_scope"])
        tasks = deepcopy(saved["tasks"])
        self.assertTrue(tasks)
        saved, _ = await self._retention_step(job, raw, batch_id, token)
        self.assertEqual(saved["registrations"][batch_id]["requested"]["source_refs"], ["q1/r2", "q1/r3", "q2/r4"])
        self.assertEqual(saved["tasks"], tasks)
        self.assertTrue(next(iter(saved["items"].values()))["pending_scope"])

    async def test_retention_waiting_A_unavailable_A_and_pure_capacity_are_not_C_roots(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import CapacityBlocked
        job, raw, batch_id = self._retention_fixture([
            {"item_id": "WAIT", "original": "真正来源待写作员说明。", "required_source_refs": ["q1/r2"],
             "gaps": [{"gap_id": "unknown", "kind": "core_source_unclear", "detail": "已读仍来源不明"}]},
            {"item_id": "CAP", "original": "只有容量受阻的判断。", "required_source_refs": ["q1/r3"]},
            {"item_id": "FROZEN", "original": "已完整的独立判断。", "required_source_refs": ["q1/r4"]}])
        raw["context_requests"] = {"question_keys": ["1", "2"]}
        original_admit = jobs.admit_item
        def capacity(item, *args, **kwargs):
            if item["item_id"] == "CAP":
                raise CapacityBlocked("合成固定任务超过已校准容量")
            return original_admit(item, *args, **kwargs)
        with patch.object(jobs, "admit_item", side_effect=capacity):
            saved, token = await self._retention_step(job, raw, batch_id)
            self.assertEqual(saved["registrations"][batch_id]["requested"]["source_refs"], ["q2/r4"])
            self.assertEqual(len(saved["supplements"]), 1)
            A = next(iter(saved["supplements"].values()))
            self.assertEqual((A["state"], A["dispatch_gate"]), ("queued", "ready"))
            async def unavailable(messages, **options):
                request = json.loads(messages[1]["content"])
                return json.dumps({"supplement_id": request["supplement_id"], "disclosure_status": "unavailable", "source_refs": [],
                    "relationship": "", "unavailable_reason": "写作员无法补充", "known_scope": request["known_scope"]}), options["models"][0]
            await jobs._supplement_step(job["id"], token, A["id"], store=self.store, collect=self.observed_success(unavailable), get_key=lambda login: "synthetic-key")
            after_A = self.store.read(job["id"])
            self.assertTrue(after_A["items"][A["item_id"]]["a_supplements"])
            saved, _ = await self._retention_step(job, raw, batch_id, token)
        self.assertEqual(saved["registrations"][batch_id]["requested"]["source_refs"], ["q2/r4"])
        self.assertEqual(saved["supplements"], after_A["supplements"])
        self.assertEqual(next(item for item in saved["items"].values() if item["item_id"] == "CAP")["state"], "capacity_blocked")

    async def test_retention_bad_dependency_or_cycle_blocks_without_guessing_sources(self):
        for fault in ("missing", "cycle"):
            with self.subTest(fault=fault):
                job, raw, batch_id = self._retention_fixture([
                    {"item_id": "C1", "original": "仍需材料的根判断。", "required_source_refs": ["q1/r2"],
                     "gaps": [{"gap_id": "missing", "kind": "registration_missing", "detail": "明确背景待补"}]},
                    {"item_id": "C2", "original": "必要依据判断。", "required_source_refs": ["q1/r3"], "supports_core_ids": ["C1"]}])
                if fault == "missing":
                    raw["items"][1]["supports_core_ids"].append("absent")
                else:
                    raw["items"][0]["supports_core_ids"] = ["C2"]
                saved, _ = await self._retention_step(job, raw, batch_id)
                item = next(item for item in saved["items"].values() if item["item_id"] == "C1")
                self.assertEqual(item.get("state"), "registration_blocked")
                self.assertIn("缺失或不唯一" if fault == "missing" else "循环", item["reason"])
                self.assertNotIn("派发A", item["reason"])
                self.assertEqual(saved["registrations"][batch_id]["requested"]["source_refs"], ["q2/r4"])
                self.assertTrue(saved["registrations"][batch_id]["previous"]["platform_feedback"])
                self.assertEqual(saved["supplements"], {})

    async def test_retention_unchanged_gap_still_stops_without_progress_or_lost_refs(self):
        job, raw, batch_id = self._retention_fixture([{"item_id": "C1", "original": "仍待范围说明。", "required_source_refs": ["q1/r2"],
            "gaps": [{"gap_id": "scope", "kind": "scope_unclear", "detail": "群体范围尚未明确", "fields": ["population"]}]}])
        saved, token = await self._retention_step(job, raw, batch_id)
        first = saved["registrations"][batch_id]
        self.assertEqual(first["requested"]["source_refs"], ["q1/r2", "q2/r4"])
        saved, _ = await self._retention_step(job, raw, batch_id, token)
        last = saved["registrations"][batch_id]
        self.assertEqual((last["state"], last["attempts"]), ("interrupted", 2))
        self.assertEqual((last["gap_signature"], last["requested"]), (first["gap_signature"], first["requested"]))

    async def test_retention_over_capacity_blocks_next_C_without_truncation_or_dispatch(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import registration_payload, REGISTRATION_FORMAT
        from app.services.report_audit_packing import CapacityBlocked, measure
        frozen = frozen_fixture()
        frozen["postwrite_packet"]["source_units"][0]["original"] = "完整合成原答" * 3000
        frozen["packet_fingerprint"] = fingerprint(frozen["postwrite_packet"])
        job, raw, batch_id = self._retention_fixture([{"item_id": "C1", "original": "范围尚待说明。", "required_source_refs": ["q1/r2"],
            "gaps": [{"gap_id": "scope", "kind": "scope_unclear", "detail": "群体仍未知", "fields": ["population"]}]}], frozen=frozen)
        raw["registration_detail"] = "完整已接受登记不能裁剪" * 2000
        saved, token = await self._retention_step(job, raw, batch_id)
        parent = saved["registrations"][batch_id]
        payload = registration_payload(saved["body"], parent["owner_ids"], frozen["postwrite_packet"],
            previous=parent["previous"], requested=parent["requested"])
        sources = {unit["ref"]: unit for unit in payload["source_units"]}
        self.assertIn("q1/r2", sources)
        self.assertEqual(sources["q1/r2"]["original"],
                         frozen["postwrite_packet"]["source_units"][0]["original"])
        with self.assertRaises(CapacityBlocked):
            measure(request_messages(saved["prompts"]["registration"], payload, REGISTRATION_FORMAT), saved["routes"]["registration"])
        async def forbidden(*args, **kwargs):
            self.fail("超容量不得新增C请求")
        await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=self.observed_success(forbidden),
            get_key=lambda login: self.fail("超容量不得读取凭证"))
        after = self.store.read(job["id"])
        self.assertEqual((after["calls"], after["registrations"][batch_id]["attempts"]), (saved["calls"], 1))
        self.assertEqual(after["registrations"][batch_id]["previous"], parent["previous"])
        self.assertEqual(after["registrations"][batch_id]["state"], "interrupted")

    def _known_material_fixture(self):
        body = "# 合成报告\n\n这个玩法值得继续参与。"
        blocks = fragments(body)
        raw = {"items": [{"item_id": "C1", "original": blocks[1]["text"], "target": "核心玩法体验",
            "fragment_ids": [blocks[1]["id"]], "kind": "fact", "importance": "core", "business_role": "核心体验判断",
            "supports_core_ids": [], "original_citations": [], "report_internal_links": [],
            "required_source_refs": ["q1/r2"], "required_checks": ["source", "meaning"],
            "required_context_fragment_ids": [], "context_complete": False,
            "gaps": [{"gap_id": "G1", "kind": "core_source_unclear", "detail": "索引已定位，必要完整原答尚未读到"}],
            "quantity": None}], "coverage": [
                {"fragment_id": blocks[0]["id"], "disposition": "no_claim", "item_ids": [], "reason": "标题"},
                {"fragment_id": blocks[1]["id"], "disposition": "registered", "item_ids": ["C1"]}],
            "context_requests": {"source_refs": ["q1/r2"], "question_keys": ["1"]}}
        job = create_job({"report_md": body, "input_snapshot": frozen_fixture(), "version": 1},
            history_id="known-material", login=None, prompts={"registration": "C", "supplement": "A", "verifier": "B"},
            writer_state={"draft": body}, store=self.store)
        job = self.legacy_material_job(job)
        return job, raw

    async def _legacy_queued_material_A(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import supplement_request
        job, raw = self._known_material_fixture()
        token = claim_job(job["id"], store=self.store)
        async def first_C(messages, **options):
            return json.dumps(raw), options["models"][0]
        await jobs._registration_step(job["id"], token, next(iter(job["registrations"])), store=self.store,
                                      collect=self.observed_success(first_C), get_key=lambda login: "synthetic-key")
        def original_legacy_queue(row):
            item = next(iter(row["items"].values()))
            request = supplement_request(item, row["frozen"]["postwrite_packet"])
            key = request["supplement_id"]
            row["supplements"][key] = {"id": key, "item_id": item["id"], "request": request,
                "stage_parent_id": request["stage_parent_id"], "state": "queued", "attempts": 0,
                "cycle_attempts": 0, "next_run_at": 0}
            next(iter(row["registrations"].values())).pop("accepted_deliveries", None)
        self.store.mutate(job["id"], original_legacy_queue)
        return self.store.read(job["id"]), raw, token

    async def test_background_pending_question_without_item_refs_runs_C_before_A(self):
        job, raw = self._known_material_fixture()
        raw["items"][0]["required_source_refs"] = []
        raw["context_requests"] = {"question_keys": ["1"]}
        stages = []
        async def fill(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertNotIn("supplement_id", payload)
            if "owner_fragments" in payload:
                stages.append("C")
                value = deepcopy(raw)
                if len(stages) == 2:
                    self.assertIn("q1/r2", [unit["ref"] for unit in payload["source_units"]])
                    self.assertEqual(self.store.read(job["id"])["supplements"], {})
                    value["items"][0].update(gaps=[], context_complete=True, required_source_refs=["q1/r2"])
                    value["context_requests"] = {}
                return json.dumps(value), options["models"][0]
            stages.append("B")
            return await self.collector(messages, **options)
        await run_job(job["id"], store=self.store, collect=self.observed_success(fill), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(stages.count("C"), 2)
        self.assertIn("B", stages)
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(done["supplements"], {})
        self.assertEqual(done["body"], job["body"])
        self.assertTrue(any("背景未齐" in str(event) for event in done["events"]))

    async def test_pending_background_is_item_local_not_a_global_C_barrier(self):
        from app.services import report_audit_jobs as jobs
        job, raw = self._dependency_material_fixture(independent=True)
        for item in raw["items"]:
            item["required_source_refs"] = []
        # Only the incoming necessary leaf lacks background. The independent
        # unknown-source claim remains eligible for A despite this C request.
        for item in raw["items"][1:]:
            item["context_complete"] = True
        raw["context_requests"] = {"source_refs": ["q1/r2"]}
        token = claim_job(job["id"], store=self.store)
        async def first(messages, **options):
            return json.dumps(raw), options["models"][0]
        await jobs._registration_step(job["id"], token, next(iter(job["registrations"])), store=self.store,
            collect=self.observed_success(first), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual([done["items"][row["item_id"]]["item_id"] for row in done["supplements"].values()], ["C90"])
        self.assertEqual(next(iter(done["supplements"].values()))["dispatch_gate"], "ready")
        self.assertTrue(done["tasks"])
        before = deepcopy(done["tasks"])
        jobs._mutate(self.store, job["id"], jobs._refresh_supplement_gates, token=token)
        self.assertEqual(self.store.read(job["id"])["tasks"], before)

    async def test_legacy_A_background_wait_preserves_request_then_needs_no_A(self):
        from app.services import report_audit_jobs as jobs
        job, raw = self._dependency_material_fixture()
        for item in raw["items"]:
            item["required_source_refs"] = []
        raw["context_requests"] = {"question_keys": ["1"]}
        with patch.object(self, "_dependency_material_fixture", return_value=(job, raw)):
            before, raw, token = await self._legacy_dependency_A()
        for key in before["supplements"]:
            self.assertFalse(jobs._mutate(self.store, job["id"], lambda row: jobs._supplement_gate(row, key), token=token)[1])
        gated = self.store.read(job["id"])
        self.assertTrue(all(row["dispatch_gate"] == "waiting_for_c" and "背景未齐" in row["reason"]
                            for row in gated["supplements"].values()))
        self.store.mutate(job["id"], lambda row: row["lease"].update(expires_at=0))
        async def fill(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertNotIn("supplement_id", payload)
            if "owner_fragments" in payload:
                value = deepcopy(raw)
                for item in value["items"]:
                    item.update(gaps=[], context_complete=True, required_source_refs=["q1/r2"])
                value["context_requests"] = {}
                return json.dumps(value), options["models"][0]
            return await self.collector(messages, **options)
        await run_job(job["id"], store=self.store, collect=self.observed_success(fill), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(set(done["supplements"]), set(before["supplements"]))
        for key, original in before["supplements"].items():
            saved = done["supplements"][key]
            self.assertEqual(saved["state"], "not_needed_after_c")
            self.assertNotIn("response", saved)
            for field in ("request", "id", "item_id", "stage_parent_id", "attempts", "cycle_attempts", "next_run_at"):
                self.assertEqual(saved[field], original[field])
        self.assertEqual(done["state"], "ended", done["reason"])

    def test_background_wait_requires_incomplete_necessary_context_and_known_undelivered_request(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import registration_sources
        packet = frozen_fixture()["postwrite_packet"]
        item = {"id": "root", "item_id": "C1", "supports_core_ids": [], "context_complete": False}
        for requests, expected in (({"question_keys": ["1"]}, ["metadata/question/1", "q1/r2", "q1/r3", "q1/r4"]),
                                   ({"source_refs": ["q1/r2"]}, ["q1/r2"])):
            with self.subTest(requests=requests):
                self.assertEqual(jobs._pending_c_background_sources(item, packet, {"source_units": []}, requests,
                    registration_items=[item]), expected)
        for requests in ({}, {"question_keys": ["unknown"]}, {"source_refs": ["unknown"]}, {"fragment_ids": ["F0001"]}):
            with self.subTest(requests=requests):
                self.assertEqual(jobs._pending_c_background_sources(item, packet, {"source_units": []}, requests,
                    registration_items=[item]), [])
        self.assertEqual(jobs._pending_c_background_sources(item, packet, {"source_units": registration_sources(packet)},
            {"question_keys": ["1"]}, registration_items=[item]), [])
        complete = dict(item, context_complete=True, verification_notes=[{"detail": "语义需要B判断"}])
        self.assertEqual(jobs._pending_c_background_sources(complete, packet, {"source_units": []},
            {"question_keys": ["1"]}, registration_items=[complete]), [])

    def _dependency_material_fixture(self, *, independent=False):
        _, base = self._known_material_fixture()
        body = "# 合成报告\n\n这个玩法值得继续参与。\n\n整体玩法具有业务价值。\n\n因此建议继续投入。"
        if independent:
            body += "\n\n另一项独立核心判断来源未知。\n\nR3玩家不愿继续参与。"
        blocks = fragments(body)
        first = deepcopy(base["items"][0])
        first["supports_core_ids"] = ["C20"]
        items = [first]
        for number, local, targets in ((2, "C20", ["C21"]), (3, "C21", [])):
            row = deepcopy(first)
            row.update(item_id=local, original=blocks[number]["text"], target=blocks[number]["text"],
                       fragment_ids=[blocks[number]["id"]], required_source_refs=[], supports_core_ids=targets)
            items.append(row)
        if independent:
            row = deepcopy(items[-1])
            row.update(item_id="C90", original=blocks[4]["text"], target="独立未知来源", fragment_ids=[blocks[4]["id"]],
                       context_complete=True)
            items.append(row)
            ready = registration_fixture()["items"][1]
            ready.update(item_id="C91", fragment_ids=[blocks[5]["id"]])
            items.append(ready)
        raw = {"items": items, "coverage": [
            {"fragment_id": blocks[0]["id"], "disposition": "no_claim", "item_ids": [], "reason": "标题"}]
            + [{"fragment_id": row["fragment_ids"][0], "disposition": "registered", "item_ids": [row["item_id"]]} for row in items],
            "context_requests": deepcopy(base["context_requests"])}
        job = create_job({"report_md": body, "input_snapshot": frozen_fixture(), "version": 1}, history_id="explicit-dependency-chain",
            login=None, prompts={"registration": "C", "supplement": "A", "verifier": "B"}, writer_state={"draft": body}, store=self.store)
        job = self.legacy_material_job(job)
        return job, raw

    async def _legacy_dependency_A(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import supplement_request
        job, raw = self._dependency_material_fixture()
        token = claim_job(job["id"], store=self.store)
        async def first(messages, **options):
            return json.dumps(raw), options["models"][0]
        await jobs._registration_step(job["id"], token, next(iter(job["registrations"])), store=self.store,
                                      collect=self.observed_success(first), get_key=lambda login: "synthetic-key")
        def legacy_queue(row):
            for item in row["items"].values():
                if item["item_id"] in {"C20", "C21"}:
                    request = supplement_request(item, row["frozen"]["postwrite_packet"])
                    key = request["supplement_id"]
                    row["supplements"][key] = {"id": key, "item_id": item["id"], "request": request,
                        "stage_parent_id": request["stage_parent_id"], "state": "queued", "attempts": 0,
                        "cycle_attempts": 0, "next_run_at": 0}
            next(iter(row["registrations"].values())).pop("accepted_deliveries", None)
        self.store.mutate(job["id"], legacy_queue)
        return self.store.read(job["id"]), raw, token

    async def test_explicit_incoming_dependency_chain_waits_for_C_without_new_A(self):
        job, raw = self._dependency_material_fixture()
        phases = []
        async def fill(messages, **options):
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                phases.append("C")
                value = deepcopy(raw)
                if phases.count("C") == 2:
                    self.assertEqual(self.store.read(job["id"])["supplements"], {})
                    self.assertIn("q1/r2", [unit["ref"] for unit in payload["source_units"]])
                    for row in value["items"]:
                        row.update(gaps=[], context_complete=True, required_source_refs=["q1/r2"])
                    value["context_requests"] = {}
                return json.dumps(value), options["models"][0]
            self.assertNotIn("supplement_id", payload)
            phases.append("B")
            return await self.collector(messages, **options)
        await run_job(job["id"], store=self.store, collect=self.observed_success(fill), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(phases.count("C"), 2)
        self.assertTrue(all(phase in {"C", "B"} for phase in phases))
        self.assertEqual(done["supplements"], {})
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual({item["item_id"]: item["supports_core_ids"] for item in done["items"].values()},
                         {"C1": ["C20"], "C20": ["C21"], "C21": []})
        self.assertEqual(done["body"], job["body"])

    async def test_legacy_A_for_transitive_core_waits_then_is_not_needed_without_rebuild(self):
        from app.services import report_audit_jobs as jobs
        before, raw, token = await self._legacy_dependency_A()
        for key in before["supplements"]:
            self.assertFalse(jobs._mutate(self.store, before["id"], lambda row: jobs._supplement_gate(row, key), token=token)[1])
        gated = self.store.read(before["id"])
        self.assertTrue(all(row["dispatch_gate"] == "waiting_for_c" for row in gated["supplements"].values()))
        self.store.mutate(before["id"], lambda row: row["lease"].update(expires_at=0))
        async def repaired(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertNotIn("supplement_id", payload)
            if "owner_fragments" in payload:
                value = deepcopy(raw)
                for item in value["items"]:
                    item.update(gaps=[], context_complete=True, required_source_refs=["q1/r2"])
                value["context_requests"] = {}
                return json.dumps(value), options["models"][0]
            return await self.collector(messages, **options)
        await run_job(before["id"], store=self.store, collect=self.observed_success(repaired), get_key=lambda login: "synthetic-key")
        done = self.store.read(before["id"])
        self.assertEqual(set(done["supplements"]), set(before["supplements"]))
        for key, original in before["supplements"].items():
            saved = done["supplements"][key]
            self.assertEqual(saved["state"], "not_needed_after_c")
            self.assertNotIn("response", saved)
            for field in ("request", "id", "item_id", "stage_parent_id", "attempts", "cycle_attempts", "next_run_at"):
                self.assertEqual(saved[field], original[field])
        self.assertEqual(done["cycle"], before["cycle"])
        self.assertEqual(done["state"], "ended")

    async def test_delivered_dependency_material_with_true_gap_keeps_original_A_requests(self):
        before, raw, _ = await self._legacy_dependency_A()
        self.store.mutate(before["id"], lambda row: row["lease"].update(expires_at=0))
        sent = []
        async def still_unknown(messages, **options):
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                value = deepcopy(raw)
                value["context_requests"] = {}
                for item in value["items"]:
                    item["context_complete"] = True
                    if item["item_id"] == "C1":
                        item["gaps"] = []
                return json.dumps(value), options["models"][0]
            if "supplement_id" in payload:
                sent.append(payload)
                return json.dumps({"supplement_id": payload["supplement_id"], "known_scope": payload["known_scope"],
                    "disclosure_status": "unavailable", "unavailable_reason": "材料已读，但该核心来源仍无法明确"}), options["models"][0]
            return await self.collector(messages, **options)
        await run_job(before["id"], store=self.store, collect=self.observed_success(still_unknown), get_key=lambda login: "synthetic-key")
        done = self.store.read(before["id"])
        self.assertEqual({row["supplement_id"] for row in sent}, set(before["supplements"]))
        self.assertEqual(sent, [done["supplements"][row["supplement_id"]]["request"] for row in sent])
        self.assertEqual(len(done["supplements"]), 2)
        self.assertEqual(next(iter(done["registrations"].values()))["attempts"], 2)

    def test_dependency_closure_is_incoming_local_and_rejects_only_connected_bad_graphs(self):
        from app.services import report_audit_jobs as jobs
        root = {"id": "root", "item_id": "C20", "supports_core_ids": ["C21"], "required_source_refs": []}
        leaf = {"id": "leaf", "item_id": "C1", "supports_core_ids": ["C20"], "required_source_refs": ["q1/r2"]}
        final = {"id": "final", "item_id": "C21", "supports_core_ids": [], "required_source_refs": ["q2/r3"]}
        unrelated = {"id": "other", "item_id": "C90", "supports_core_ids": ["unknown"], "required_source_refs": ["q2/r4"]}
        graph = [leaf, root, final, unrelated]
        packet = frozen_fixture()["postwrite_packet"]
        self.assertEqual(jobs._unread_item_sources(root, packet, {"source_units": []}, registration_items=graph), ["q1/r2"])
        self.assertEqual(jobs._unread_item_sources(final, packet, {"source_units": []}, registration_items=graph), ["q1/r2", "q2/r3"])
        self.assertEqual(jobs._unread_item_sources(root, packet, {"source_units": [packet["source_units"][0]]}, registration_items=graph), [])
        with self.assertRaisesRegex(ValueError, "缺失或不唯一"):
            jobs._necessary_registration_items(unrelated, graph)
        with self.assertRaisesRegex(ValueError, "缺失或不唯一"):
            jobs._necessary_registration_items(root, graph + [deepcopy(leaf)])
        cyclic = deepcopy(graph)
        cyclic[2]["supports_core_ids"] = ["C20"]
        with self.assertRaisesRegex(ValueError, "循环"):
            jobs._necessary_registration_items(root, cyclic)
        self.assertEqual(root["required_source_refs"], [])
        self.assertEqual(leaf["supports_core_ids"], ["C20"])

    async def test_bad_dependency_graph_blocks_affected_A_but_other_A_and_fixed_B_survive(self):
        from app.services import report_audit_jobs as jobs
        job, raw = self._dependency_material_fixture(independent=True)
        raw["items"][2]["supports_core_ids"] = ["C20"]
        original = deepcopy(raw)
        token = claim_job(job["id"], store=self.store)
        async def cyclic(messages, **options):
            return json.dumps(raw), options["models"][0]
        await jobs._registration_step(job["id"], token, next(iter(job["registrations"])), store=self.store,
                                      collect=self.observed_success(cyclic), get_key=lambda login: "synthetic-key")
        saved = self.store.read(job["id"])
        self.assertEqual(raw, original)
        self.assertEqual(len(next(iter(saved["registrations"].values()))["revisions"]), 1)
        for local in ("C20", "C21"):
            item = next(row for row in saved["items"].values() if row["item_id"] == local)
            self.assertEqual(item["state"], "registration_blocked")
            self.assertIn("循环", item["reason"])
        self.assertEqual(len(saved["supplements"]), 1)
        A = next(iter(saved["supplements"].values()))
        self.assertEqual(saved["items"][A["item_id"]]["item_id"], "C90")
        self.assertEqual(A["dispatch_gate"], "ready")
        frozen_before = deepcopy(saved["tasks"])
        self.assertTrue(frozen_before)
        jobs._mutate(self.store, job["id"], jobs._refresh_supplement_gates, token=token)
        self.assertEqual(self.store.read(job["id"])["tasks"], frozen_before)

    def test_prior_link_requires_delivered_unique_accepted_identity_without_importing_material(self):
        from app.services import report_audit_jobs as jobs
        prior = {"id": "global-old", "item_id": "C29", "original": "历史核心判断", "target": "历史核心判断",
                 "fragment_ids": ["F0002"], "body_hash": "body", "registration_batch_id": "old-parent",
                 "required_source_refs": ["q99/r99"], "supports_core_ids": []}
        job = {"body_hash": "body", "items": {prior["id"]: prior},
               "registrations": {"old-parent": {"revisions": [{"items": [deepcopy(prior)]}]}}}
        keys = ("id", "item_id", "original", "target", "fragment_ids", "registration_batch_id")
        payload = {"readonly_registered_index": [{key: prior[key] for key in keys}], "source_units": []}
        current = {"id": "global-new", "item_id": "C77", "supports_core_ids": ["C29"],
                   "required_source_refs": ["q1/r2"], "context_complete": False, "gaps": []}
        targets = jobs._prior_registration_targets(job, payload, "new-parent")
        before = deepcopy((job, payload, current))
        self.assertEqual(jobs._necessary_registration_items(current, [current], prior_targets=targets), [current])
        self.assertEqual(jobs._unread_item_sources(current, frozen_fixture()["postwrite_packet"], payload,
            registration_items=[current], prior_targets=targets), ["q1/r2"])
        self.assertEqual((job, payload, current), before)
        for bad in ("not-delivered", "duplicate-index", "changed-target", "missing-parent", "changed-accepted", "body-mismatch"):
            with self.subTest(bad=bad):
                broken, sent = deepcopy(job), deepcopy(payload)
                if bad == "not-delivered": sent["readonly_registered_index"] = []
                elif bad == "duplicate-index": sent["readonly_registered_index"] *= 2
                elif bad == "changed-target": broken["items"][prior["id"]]["target"] = "后来变了"
                elif bad == "missing-parent": broken["registrations"] = {}
                elif bad == "changed-accepted": broken["registrations"]["old-parent"]["revisions"][0]["items"][0]["original"] = "另一原句"
                elif bad == "body-mismatch": broken["items"][prior["id"]]["body_hash"] = "other-body"
                candidates = jobs._prior_registration_targets(broken, sent, "new-parent")
                with self.assertRaises(ValueError):
                    jobs._necessary_registration_items(current, [current], prior_targets=candidates)
        same_local = {**deepcopy(prior), "id": "other-global", "registration_batch_id": "new-parent"}
        with self.assertRaisesRegex(ValueError, "不唯一"):
            jobs._necessary_registration_items(current, [current, same_local], prior_targets=targets)

    async def test_cross_parent_link_reads_missing_C_material_then_B_without_reopening_completed_target(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import batch_request
        caps = json.loads(capabilities())
        caps["registration"]["max_owner_fragments"] = 2
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(caps)):
            body = "# 合成报告\n\nR2玩家认可玩法。\n\n玩家对参与意愿有不同解释。"
            job = create_job({"report_md": body, "input_snapshot": frozen_fixture(), "version": 1},
                history_id="cross-parent", login=None, prompts={"registration": "C", "supplement": "A", "verifier": "B"},
                writer_state={"draft": body}, store=self.store)
            job = self.legacy_material_job(job)
            first, second = list(job["registrations"])
            token = claim_job(job["id"], store=self.store)
            async def candidate(messages, **options):
                payload = json.loads(messages[1]["content"])
                raw = registration_fixture(body)
                owned = set(payload["owner_fragment_ids"])
                raw["items"] = [item for item in raw["items"] if set(item["fragment_ids"]) <= owned]
                raw["coverage"] = [row for row in raw["coverage"] if row["fragment_id"] in owned]
                if "F0003" in owned:
                    item = raw["items"][0]
                    item.update(supports_core_ids=["C2"], original_citations=[], required_source_refs=["q2/r3", "q2/r4"])
                    self.assertEqual([r["item_id"] for r in payload["readonly_registered_index"] if r["registration_batch_id"] == first], ["C2"])
                    if "q2/r4" not in {unit["ref"] for unit in payload["source_units"]}:
                        item.update(context_complete=False, gaps=[{"gap_id": "missing", "kind": "core_source_unclear",
                            "detail": "已定位的必要背景尚未送达"}])
                        raw["context_requests"] = {"question_keys": ["2"]}
                return json.dumps(raw, ensure_ascii=False), options["models"][0]
            await jobs._registration_step(job["id"], token, first, store=self.store, collect=self.observed_success(candidate), get_key=lambda login: "synthetic-key")
            saved = self.store.read(job["id"])
            first_task = next(iter(saved["tasks"].values()))
            batch = batch_request([first_task], saved["prompts"]["verifier"], first_task["snapshot"]["route"])
            await jobs._b_step(job["id"], token, batch, store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
            completed = self.store.read(job["id"])
            fixed_tasks, fixed_item = deepcopy(completed["tasks"]), deepcopy(next(iter(completed["items"].values())))
            await jobs._registration_step(job["id"], token, second, store=self.store, collect=self.observed_success(candidate), get_key=lambda login: "synthetic-key")
            missing = self.store.read(job["id"])
            self.assertFalse(missing["supplements"])
            self.assertEqual(missing["tasks"], fixed_tasks)
            self.assertEqual(missing["registrations"][second]["state"], "waiting_retry")
            self.assertTrue(missing["registrations"][second]["revisions"], missing["registrations"][second].get("reason"))
            self.assertIn("q2/r4", missing["registrations"][second]["requested"]["source_refs"])
            await jobs._registration_step(job["id"], token, second, store=self.store, collect=self.observed_success(candidate), get_key=lambda login: "synthetic-key")
            ready = self.store.read(job["id"])
            self.assertEqual(ready["registrations"][second]["state"], "completed")
            self.assertFalse(ready["supplements"])
            self.assertEqual(ready["items"][fixed_item["id"]], fixed_item)
            self.assertEqual({key: ready["tasks"][key] for key in fixed_tasks}, fixed_tasks)
            new_task = next(task for key, task in ready["tasks"].items() if key not in fixed_tasks)
            self.assertEqual(set(new_task["snapshot"]["allowed_source_refs"]), {"q2/r3", "q2/r4"})
            self.assertTrue(any("历史登记索引确认跨批关联" in event["message"] for event in ready["events"]))
            batch = batch_request([new_task], ready["prompts"]["verifier"], new_task["snapshot"]["route"])
            await jobs._b_step(job["id"], token, batch, store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
            done = self.store.read(job["id"])
            self.assertTrue(all(task["state"] == "completed" for task in done["tasks"].values()))
            self.assertEqual({key: done["tasks"][key] for key in fixed_tasks}, fixed_tasks)

    async def test_dependency_guard_never_resolves_local_ids_from_another_parent(self):
        from app.services import report_audit_jobs as jobs
        before, _, token = await self._legacy_dependency_A()
        key = next(key for key, row in before["supplements"].items() if before["items"][row["item_id"]]["item_id"] == "C20")
        def other_parent(row):
            foreign = deepcopy(next(iter(row["registrations"].values())))
            foreign.update(id="other-parent", owner_ids=["F0001"])
            for revision in foreign["revisions"]:
                for item in revision["items"]:
                    item["required_source_refs"] = ["q2/r3"]
            row["registrations"][foreign["id"]] = foreign
        self.store.mutate(before["id"], other_parent)
        self.assertFalse(jobs._mutate(self.store, before["id"], lambda row: jobs._supplement_gate(row, key), token=token)[1])
        saved = self.store.read(before["id"])
        self.assertEqual(saved["supplements"][key]["dispatch_gate"], "waiting_for_c")
        own = saved["items"][saved["supplements"][key]["item_id"]]
        actual_payload = jobs._accepted_item_delivery(saved, own)
        own_revision = saved["registrations"][own["registration_batch_id"]]["revisions"][-1]
        self.assertEqual(jobs._unread_item_sources(own, saved["frozen"]["postwrite_packet"], actual_payload,
            registration_items=own_revision["items"]), ["q1/r2"])
        missing = deepcopy(own_revision["items"])
        missing[:] = [item for item in missing if item["item_id"] != "C21"]
        with self.assertRaisesRegex(ValueError, "不能跨批猜测"):
            jobs._necessary_registration_items(own, missing)

    async def test_legacy_dependency_A_blocks_bad_delivery_or_changed_supports_without_HTTP(self):
        from app.services import report_audit_jobs as jobs
        before, _, token = await self._legacy_dependency_A()
        key = next(key for key, row in before["supplements"].items() if before["items"][row["item_id"]]["item_id"] == "C20")
        for failure in ("delivery", "changed-supports"):
            with self.subTest(failure=failure):
                def break_evidence(row):
                    row.clear()
                    row.update(deepcopy(before))
                    if failure == "delivery":
                        row["calls"][0]["request_hash"] = "bad-original-delivery"
                    else:
                        row["items"][row["supplements"][key]["item_id"]]["supports_core_ids"] = []
                self.store.mutate(before["id"], break_evidence)
                await jobs._supplement_step(before["id"], token, key, store=self.store,
                    collect=self.observed_success(lambda *args, **kwargs: self.fail("坏证据不得HTTP")), get_key=lambda login: self.fail("坏证据不得读key"))
                after = self.store.read(before["id"])
                self.assertEqual(after["supplements"][key]["dispatch_gate"], "evidence_blocked")
                for field in ("request", "id", "attempts", "cycle_attempts", "next_run_at"):
                    self.assertEqual(after["supplements"][key][field], before["supplements"][key][field])
                self.assertEqual(after["attempt_budgets"], before["attempt_budgets"])

    async def test_legacy_dependency_A_with_exhausted_C_stops_without_spinning(self):
        before, _, _ = await self._legacy_dependency_A()
        def exhausted(row):
            row["lease"]["expires_at"] = 0
            next(iter(row["registrations"].values())).update(state="interrupted", attempts=3, cycle_attempts=3)
            for parent in row["supplements"].values():
                parent["state"] = "waiting_retry"
        self.store.mutate(before["id"], exhausted)
        snapshot = self.store.read(before["id"])
        await asyncio.wait_for(run_job(before["id"], store=self.store,
            collect=lambda *args, **kwargs: self.fail("耗尽后不得C/A"), get_key=lambda login: self.fail("不得读key")), timeout=1)
        done = self.store.read(before["id"])
        self.assertEqual(done["state"], "partial")
        self.assertTrue(all(row["dispatch_gate"] == "waiting_for_c" for row in done["supplements"].values()))
        for field in ("calls", "attempt_budgets", "registrations", "body", "frozen", "tasks"):
            self.assertEqual(done[field], snapshot[field])

    async def test_support_A_new_material_pending_C_cannot_be_hidden_by_old_revision(self):
        from app.services import report_audit_jobs as jobs
        job, raw = self._dependency_material_fixture()
        for item in raw["items"]:
            item["context_complete"] = True
        raw["context_requests"] = {}
        batch_id = next(iter(job["registrations"]))
        self.store.mutate(job["id"], lambda row: row["registrations"][batch_id].update(requested={"source_refs": ["q1/r2"]}))
        token = claim_job(job["id"], store=self.store)
        async def first_C(messages, **options):
            return json.dumps(raw), options["models"][0]
        await jobs._registration_step(job["id"], token, batch_id, store=self.store,
                                      collect=self.observed_success(first_C), get_key=lambda login: "synthetic-key")
        initial = self.store.read(job["id"])
        by_local = {initial["items"][row["item_id"]]["item_id"]: key for key, row in initial["supplements"].items()}
        self.assertEqual(set(by_local), {"C1", "C20", "C21"})
        self.assertTrue(all(row["dispatch_gate"] == "ready" for row in initial["supplements"].values()))
        async def support_A(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertEqual(payload, initial["supplements"][by_local["C1"]]["request"])
            return json.dumps({"supplement_id": payload["supplement_id"], "known_scope": payload["known_scope"],
                "disclosure_status": "provided", "source_refs": ["q2/r2"], "relationship": "新增明确原来源，需C独立核实"}), options["models"][0]
        await jobs._supplement_step(job["id"], token, by_local["C1"], store=self.store,
                                   collect=self.observed_success(support_A), get_key=lambda login: "synthetic-key")
        pending = self.store.read(job["id"])
        support = next(row for row in pending["items"].values() if row["item_id"] == "C1")
        self.assertIn("q2/r2", support["required_source_refs"])
        self.assertIn("q2/r2", pending["registrations"][batch_id]["requested"]["source_refs"])
        self.assertEqual(pending["registrations"][batch_id]["state"], "queued")
        self.assertEqual(pending["supplements"][by_local["C1"]]["state"], "completed")
        for local in ("C20", "C21"):
            await jobs._supplement_step(job["id"], token, by_local[local], store=self.store,
                collect=self.observed_success(lambda *args, **kwargs: self.fail("旧revision不得掩盖支持项新材料后调用目标A")),
                get_key=lambda login: self.fail("新必要材料未由C接受，不得读key"))
        after = self.store.read(job["id"])
        for local in ("C20", "C21"):
            A = after["supplements"][by_local[local]]
            self.assertEqual(A["dispatch_gate"], "evidence_blocked")
            self.assertIn("必要依赖已有新材料", A["reason"])
            for field in ("request", "id", "attempts", "cycle_attempts", "next_run_at"):
                self.assertEqual(A[field], pending["supplements"][by_local[local]][field])
        self.assertEqual(after["supplements"][by_local["C1"]], pending["supplements"][by_local["C1"]])
        for field in ("calls", "attempt_budgets", "registrations", "items", "body", "frozen", "tasks"):
            self.assertEqual(after[field], pending[field])

    async def test_known_unread_source_goes_C_then_B_without_A(self):
        job, raw = self._known_material_fixture()
        phases, payloads = [], []
        async def fill_C(messages, **options):
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                phases.append("C")
                payloads.append(payload)
                value = deepcopy(raw)
                if len(payloads) == 2:
                    self.assertEqual(self.store.read(job["id"])["supplements"], {})
                    value["items"][0].update(gaps=[], context_complete=True)
                    value["context_requests"] = {}
                return json.dumps(value), options["models"][0]
            self.assertNotIn("supplement_id", payload)
            phases.append("B")
            return await self.collector(messages, **options)
        await run_job(job["id"], store=self.store, collect=self.observed_success(fill_C), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(phases, ["C", "C", "B"])
        self.assertNotIn("q1/r2", [unit["ref"] for unit in payloads[0]["source_units"]])
        self.assertIn("q1/r2", [unit["ref"] for unit in payloads[1]["source_units"]])
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(done["supplements"], {})
        self.assertEqual(next(iter(done["registrations"].values()))["attempts"], 2)
        for key in ("body", "body_hash", "frozen", "prompts", "routes", "stage_contracts"):
            self.assertEqual(done[key], job[key])
        before = deepcopy(done)
        await run_job(job["id"], store=self.store, collect=self.observed_success(fill_C), get_key=lambda login: self.fail("不应重取key"))
        after = self.store.read(job["id"])
        for field in ("calls", "tasks", "items", "registrations", "attempt_budgets", "cycle"):
            self.assertEqual(after[field], before[field])

    def test_only_explicit_known_gap_material_counts_as_unread_not_global_context(self):
        from app.services import report_audit_jobs as jobs
        packet = frozen_fixture()["postwrite_packet"]
        payload = {"source_units": [packet["source_units"][0]], "questions": packet["questions"],
                   "readonly_report": BODY}
        item = {"required_source_refs": ["q1/r2"], "target": "q1/r4只是自然语言，不猜必要来源",
                "context_complete": False, "required_context_fragment_ids": ["F0003"],
                "gaps": [{"kind": "registration_missing", "source_refs": ["q2/r3", "q999/r999"]}]}
        before = deepcopy(item)
        self.assertEqual(jobs._unread_item_sources(item, packet, payload), ["q2/r3"])
        self.assertEqual(item, before)
        payload["source_units"].append(next(unit for unit in packet["source_units"] if unit["ref"] == "q2/r3"))
        self.assertEqual(jobs._unread_item_sources(item, packet, payload), [])

    async def test_known_material_still_true_core_gap_after_delivery_uses_A(self):
        job, raw = self._known_material_fixture()
        phases = []
        async def unresolved(messages, **options):
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                phases.append("C")
                value = deepcopy(raw)
                if phases.count("C") == 2:
                    value["items"][0]["context_complete"] = True
                    value["context_requests"] = {}
                return json.dumps(value), options["models"][0]
            self.assertIn("supplement_id", payload)
            phases.append("A")
            self.assertEqual(payload["gaps"], raw["items"][0]["gaps"])
            return json.dumps({"supplement_id": payload["supplement_id"], "known_scope": payload["known_scope"],
                               "disclosure_status": "unavailable", "unavailable_reason": "确实无法追溯原来源"}), options["models"][0]
        await run_job(job["id"], store=self.store, collect=self.observed_success(unresolved), get_key=lambda login: "synthetic-key")
        self.assertEqual(phases, ["C", "C", "A"])
        done = self.store.read(job["id"])
        self.assertEqual(next(iter(done["supplements"].values()))["attempts"], 1)
        self.assertEqual(next(iter(done["items"].values()))["gaps"], raw["items"][0]["gaps"])

    async def test_unknown_core_source_not_gated_by_unrelated_requests_or_target_text(self):
        from app.services import report_audit_jobs as jobs
        job, raw = self._known_material_fixture()
        raw["items"][0].update(required_source_refs=[], context_complete=True, target="需要核对q1/r2所在题目")
        raw["items"][0]["gaps"][0]["detail"] = "来源确实未知；target提及q1/r2不是结构化必要材料"
        token = claim_job(job["id"], store=self.store)
        async def unknown(messages, **options):
            return json.dumps(raw), options["models"][0]
        await jobs._registration_step(job["id"], token, next(iter(job["registrations"])), store=self.store,
                                      collect=self.observed_success(unknown), get_key=lambda login: "synthetic-key")
        saved = self.store.read(job["id"])
        parent = next(iter(saved["registrations"].values()))
        self.assertEqual(parent["state"], "waiting_retry")
        supplement = next(iter(saved["supplements"].values()))
        self.assertEqual(supplement["dispatch_gate"], "ready")
        self.assertEqual(supplement["request"]["gaps"], raw["items"][0]["gaps"])

    async def test_item_local_C_deferral_does_not_block_another_A_or_fixed_B(self):
        from app.services import report_audit_jobs as jobs
        _, base = self._known_material_fixture()
        body = "# 合成报告\n\n这个玩法值得继续参与。\n\n另一个核心判断来源未知。\n\nR3玩家不愿继续参与。"
        blocks = fragments(body)
        unknown = deepcopy(base["items"][0])
        unknown.update(item_id="C2", original=blocks[2]["text"], target="独立未知来源", fragment_ids=[blocks[2]["id"]],
                       required_source_refs=[], context_complete=True)
        unknown["gaps"][0]["detail"] = "该条来源确实未知"
        ready = registration_fixture()["items"][1]
        ready.update(item_id="C3", fragment_ids=[blocks[3]["id"]])
        raw = deepcopy(base)
        raw["items"].extend([unknown, ready])
        raw["coverage"].extend([
            {"fragment_id": blocks[2]["id"], "disposition": "registered", "item_ids": ["C2"]},
            {"fragment_id": blocks[3]["id"], "disposition": "registered", "item_ids": ["C3"]}])
        job = create_job({"report_md": body, "input_snapshot": frozen_fixture(), "version": 1}, history_id="independent-items",
            login=None, prompts={"registration": "C", "supplement": "A", "verifier": "B"}, writer_state={"draft": body}, store=self.store)
        job = self.legacy_material_job(job)
        token = claim_job(job["id"], store=self.store)
        async def mixed_C(messages, **options):
            return json.dumps(raw), options["models"][0]
        await jobs._registration_step(job["id"], token, next(iter(job["registrations"])), store=self.store,
                                      collect=self.observed_success(mixed_C), get_key=lambda login: "synthetic-key")
        saved = self.store.read(job["id"])
        self.assertEqual(len(saved["supplements"]), 1)
        supplement = next(iter(saved["supplements"].values()))
        self.assertEqual(saved["items"][supplement["item_id"]]["item_id"], "C2")
        self.assertEqual(supplement["dispatch_gate"], "ready")
        self.assertEqual({task["snapshot"]["item_id"] for task in saved["tasks"].values()},
                         {next(item["id"] for item in saved["items"].values() if item["item_id"] == "C3")})
        self.assertEqual(next(iter(saved["registrations"].values()))["state"], "waiting_retry")

    async def test_delivered_background_and_refs_do_not_add_C_or_prevent_A(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        raw = registration_fixture()
        item = raw["items"][0]
        item.update(context_complete=False, required_context_fragment_ids=[fragments(BODY)[2]["id"]],
                    gaps=[{"gap_id": "G1", "kind": "core_source_unclear", "detail": "已读原答仍不知道历史来源"}])
        raw["context_requests"] = {"source_refs": ["q1/r2"], "question_keys": ["1"]}
        # This negative control really delivers every requested answer before
        # checking that a true unknown source still permits independent A.
        self.store.mutate(job["id"], lambda row: [parent.update(requested={"question_keys": ["1"]})
                                                for parent in row["registrations"].values()])
        token = claim_job(job["id"], store=self.store)
        async def already_delivered(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertEqual(payload["readonly_report"], BODY)
            self.assertEqual(payload["questions"], job["frozen"]["postwrite_packet"]["questions"])
            return json.dumps(raw), options["models"][0]
        await jobs._registration_step(job["id"], token, next(iter(job["registrations"])), store=self.store,
                                      collect=self.observed_success(already_delivered), get_key=lambda login: "synthetic-key")
        saved = self.store.read(job["id"])
        self.assertEqual(next(iter(saved["supplements"].values()))["dispatch_gate"], "ready")
        self.assertEqual(len(saved["calls"]), 1)
        self.assertTrue(saved["tasks"], "同批齐备条目应直接B")
        self.assertEqual(next(iter(saved["registrations"].values()))["requested"], raw["context_requests"])

    async def test_legacy_queued_A_waits_for_C_then_remains_uncalled_when_gap_clears(self):
        from app.services import report_audit_jobs as jobs
        before, raw, token = await self._legacy_queued_material_A()
        key = next(iter(before["supplements"]))
        self.assertFalse(jobs._mutate(self.store, before["id"], lambda row: jobs._supplement_gate(row, key), token=token)[1])
        gated = self.store.read(before["id"])
        self.assertEqual(gated["supplements"][key]["dispatch_gate"], "waiting_for_c")
        self.assertEqual(gated["supplements"][key]["state"], "queued")
        self.store.mutate(before["id"], lambda row: row["lease"].update(expires_at=0))
        phases = []
        async def repair(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertNotIn("supplement_id", payload)
            if "owner_fragments" in payload:
                phases.append("C")
                self.assertIn("q1/r2", [unit["ref"] for unit in payload["source_units"]])
                value = deepcopy(raw)
                value["items"][0].update(gaps=[], context_complete=True)
                value["context_requests"] = {}
                return json.dumps(value), options["models"][0]
            phases.append("B")
            return await self.collector(messages, **options)
        await run_job(before["id"], store=self.store, collect=self.observed_success(repair), get_key=lambda login: "synthetic-key")
        done = self.store.read(before["id"])
        after_A = done["supplements"][key]
        self.assertEqual(phases, ["C", "B"])
        self.assertEqual(after_A["state"], "not_needed_after_c")
        self.assertNotIn("response", after_A)
        for field in before["supplements"][key]:
            if field != "state":
                self.assertEqual(after_A[field], before["supplements"][key][field])
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(len(done["supplements"]), 1)
        self.assertEqual([call["phase"] for call in done["calls"]], ["registration", "registration", "meaning"])
        self.assertEqual(done["cycle"], before["cycle"])

    async def test_legacy_queued_A_preserves_original_request_if_C_still_has_true_gap(self):
        before, raw, token = await self._legacy_queued_material_A()
        key = next(iter(before["supplements"]))
        self.store.mutate(before["id"], lambda row: row["lease"].update(expires_at=0))
        phases = []
        async def unresolved(messages, **options):
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                phases.append("C")
                value = deepcopy(raw)
                value["items"][0]["context_complete"] = True
                value["items"][0]["gaps"][0]["detail"] = "完整材料读过后仍需独立说明来源"
                value["context_requests"] = {}
                return json.dumps(value), options["models"][0]
            phases.append("A")
            self.assertEqual(payload, before["supplements"][key]["request"])
            return json.dumps({"supplement_id": payload["supplement_id"], "known_scope": payload["known_scope"],
                "disclosure_status": "unavailable", "unavailable_reason": "无法明确提供"}), options["models"][0]
        await run_job(before["id"], store=self.store, collect=self.observed_success(unresolved), get_key=lambda login: "synthetic-key")
        done = self.store.read(before["id"])
        self.assertEqual(phases, ["C", "A"])
        self.assertEqual(list(done["supplements"]), [key])
        self.assertEqual(done["supplements"][key]["request"], before["supplements"][key]["request"])
        self.assertEqual(done["supplements"][key]["attempts"], 1)

    async def test_legacy_delivery_evidence_failures_block_A_without_credentials_or_HTTP(self):
        from app.services import report_audit_jobs as jobs
        before, raw, token = await self._legacy_queued_material_A()
        key = next(iter(before["supplements"]))
        for failure in ("no-calls", "hash", "body", "owner", "changed-unit", "rejected-only", "no-revision", "omitted-item", "ambiguous"):
            with self.subTest(failure=failure):
                def broken(row):
                    row.clear()
                    row.update(deepcopy(before))
                    parent = next(iter(row["registrations"].values()))
                    call = row["calls"][0]
                    if failure == "no-calls":
                        row["calls"] = []
                    elif failure == "hash":
                        call["request_hash"] = "wrong"
                    elif failure in {"body", "owner", "changed-unit"}:
                        payload = json.loads(call["request"][1]["content"])
                        if failure == "body":
                            payload["readonly_report"] = "伪造正文"
                        elif failure == "owner":
                            payload["owner_fragment_ids"] = []
                        else:
                            payload["source_units"] = [deepcopy(row["frozen"]["postwrite_packet"]["source_units"][0])]
                            payload["source_units"][0]["original"] = "伪造原答"
                        call["request"][1]["content"] = json.dumps(payload)
                        call["request_hash"] = fingerprint(call["request"])
                    elif failure == "rejected-only":
                        invalid = deepcopy(raw)
                        invalid["coverage"] = []
                        call["response"] = json.dumps(invalid)
                    elif failure == "no-revision":
                        parent["revisions"] = []
                    elif failure == "omitted-item":
                        parent["revisions"][-1]["items"] = []
                    else:
                        row["calls"].append(deepcopy(call))
                        row["calls"][-1]["logical_id"] = "ambiguous-duplicate"
                self.store.mutate(before["id"], broken)
                blocked = self.store.read(before["id"])
                await jobs._supplement_step(before["id"], token, key, store=self.store,
                    collect=self.observed_success(lambda *args, **kwargs: self.fail("不得HTTP")), get_key=lambda login: self.fail("缺证不得读key"))
                after = self.store.read(before["id"])
                self.assertEqual(after["supplements"][key]["dispatch_gate"], "evidence_blocked")
                for field in ("request", "id", "attempts", "cycle_attempts"):
                    self.assertEqual(after["supplements"][key][field], before["supplements"][key][field])
                self.assertEqual(after["calls"], blocked["calls"])
                self.assertEqual(after["attempt_budgets"], before["attempt_budgets"])

    async def test_legacy_deferred_A_with_exhausted_C_does_not_spin_or_reset_attempts(self):
        before, _, _ = await self._legacy_queued_material_A()
        key = next(iter(before["supplements"]))
        def exhausted(row):
            row["lease"]["expires_at"] = 0
            next(iter(row["registrations"].values())).update(state="interrupted", attempts=3, cycle_attempts=3)
            row["supplements"][key]["state"] = "waiting_retry"
        self.store.mutate(before["id"], exhausted)
        snapshot = self.store.read(before["id"])
        await asyncio.wait_for(run_job(before["id"], store=self.store,
            collect=self.observed_success(lambda *args, **kwargs: self.fail("不得继续A或耗尽C")),
            get_key=lambda login: self.fail("不得读key")), timeout=1)
        done = self.store.read(before["id"])
        self.assertEqual(done["state"], "partial")
        self.assertEqual(done["supplements"][key]["dispatch_gate"], "waiting_for_c")
        self.assertIn("本批登记当前不能继续", done["supplements"][key]["reason"])
        self.assertEqual(done["registrations"], snapshot["registrations"])
        self.assertEqual(done["attempt_budgets"], snapshot["attempt_budgets"])
        self.assertEqual(done["calls"], snapshot["calls"])

    async def test_A_gate_rechecks_latest_evidence_inside_dispatch_transaction(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        raw = registration_fixture()
        raw["items"][0]["gaps"] = [{"gap_id": "G1", "kind": "core_source_unclear", "detail": "已读仍来源不明"}]
        async def unresolved(messages, **options):
            return json.dumps(raw), options["models"][0]
        await jobs._registration_step(job["id"], token, next(iter(job["registrations"])), store=self.store,
                                      collect=self.observed_success(unresolved), get_key=lambda login: "synthetic-key")
        before = self.store.read(job["id"])
        key = next(iter(before["supplements"]))
        original = jobs._mutate
        changed = []
        def corrupt_at_prepare(store, identifier, callback, **options):
            if callback.__name__ == "prepare":
                store.mutate(identifier, lambda row: row["calls"][0].update(request_hash="changed-before-dispatch"))
                changed.append(True)
            return original(store, identifier, callback, **options)
        with patch.object(jobs, "_mutate", side_effect=corrupt_at_prepare):
            await jobs._supplement_step(job["id"], token, key, store=self.store,
                collect=self.observed_success(lambda *args, **kwargs: self.fail("最新事务门禁必须阻断HTTP")), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertTrue(changed)
        self.assertEqual(done["supplements"][key]["dispatch_gate"], "evidence_blocked")
        self.assertEqual(done["supplements"][key]["attempts"], 0)
        self.assertEqual(done["attempt_budgets"], before["attempt_budgets"])
        self.assertEqual(len(done["calls"]), len(before["calls"]))

    async def test_not_needed_A_is_terminal_for_fixed_B_resume_without_false_response(self):
        before = await self._legacy_C_complete_with_one_fixed_B_remaining()
        def no_longer_needed(row):
            row["supplements"]["A-not-called"] = {"id": "A-not-called", "state": "not_needed_after_c",
                "attempts": 0, "cycle_attempts": 0, "request": {"original": "保留旧请求"}}
            row["routes"]["supplement"]["calibration_id"] = "old-unused-A"
            row["stage_contracts"]["supplement"] = "old-unused-A-contract"
        self.store.mutate(before["id"], no_longer_needed)
        before = self.store.read(before["id"])
        with patch("app.services.report_audit_jobs.require_background_llm_api_key", return_value="synthetic-key"):
            continue_job(before["id"], None, AuditActionRequest(version=1, idempotency_key="A-no-longer-needed"), store=self.store)
        phases = []
        async def B_only(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertIn("tasks", payload)
            phases.append("B")
            return await self.collector(messages, **options)
        await run_job(before["id"], store=self.store, collect=B_only, get_key=lambda login: "synthetic-key")
        done = self.store.read(before["id"])
        self.assertEqual(phases, ["B"])
        self.assertEqual(done["supplements"], before["supplements"])
        self.assertEqual(done["state"], "ended")
        for key, task in before["tasks"].items():
            self.assertEqual(done["tasks"][key]["snapshot"], task["snapshot"])
            if task["state"] == "completed":
                self.assertEqual(done["tasks"][key], task)

    async def test_C_structural_rejection_informs_same_parent_before_bounded_success(self):
        job = create_fixture(self.store)
        rejected = registration_fixture()
        rejected["items"][0].update(importance="supplementary", supports_core_ids=["C3"])
        original = deepcopy(rejected)
        c_payloads, phases = [], []
        async def correct_after_feedback(messages, **options):
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                phases.append("C")
                c_payloads.append(deepcopy(payload))
                if len(c_payloads) == 1:
                    self.assertIsNone(payload["previous_registration"])
                    await self.collector(messages, **options)
                    return json.dumps(rejected, ensure_ascii=False), options["models"][0]
                saved = self.store.read(job["id"])
                self.assertEqual((saved["items"], saved["coverage"], saved["tasks"]), ({}, {}, {}))
                feedback = payload["previous_registration"]["platform_feedback"]
                self.assertEqual(len(feedback), 1)
                self.assertIs(feedback[0]["accepted"], False)
                self.assertEqual(feedback[0]["reason"], "核心必要支撑不能登记为普通补充")
                self.assertEqual(feedback[0]["candidate"], original)
                self.assertEqual(feedback[0]["candidate_hash"], fingerprint(original))
            else:
                self.assertNotIn("supplement_id", payload)
                phases.append("B")
            return await self.collector(messages, **options)
        await run_job(job["id"], store=self.store, collect=correct_after_feedback, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(phases, ["C", "C", "B"])
        parent = next(iter(done["registrations"].values()))
        self.assertEqual((parent["attempts"], parent["cycle_attempts"], done["cycle"]), (2, 2, 1))
        self.assertEqual(len(parent["revisions"]), 1)
        self.assertEqual(done["supplements"], {})
        for field in ("readonly_report", "owner_fragment_ids", "source_units", "source_index", "questions", "statistics"):
            self.assertEqual(c_payloads[0][field], c_payloads[1][field])
        for field in ("body", "body_hash", "frozen", "prompts", "routes", "stage_contracts"):
            self.assertEqual(done[field], job[field])
        self.assertEqual(rejected, original)
        self.assertEqual(summary(done["ledger"])["actual_attempts"], 3)
        await run_job(job["id"], store=self.store, collect=correct_after_feedback, get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(job["id"])["calls"], done["calls"])

    async def _frozen_feedback_fixture(self, *, candidate=None):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        batch_id = next(iter(job["registrations"]))
        async def first(messages, **options):
            answer, model = await self.collector(messages, **options)
            return (json.dumps(candidate, ensure_ascii=False) if candidate else answer), model
        await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=first,
                                      get_key=lambda login: "synthetic-key")
        def followup(row):
            parent = row["registrations"][batch_id]
            parent.update(state="queued", requested={"source_refs": ["q1/r2", "q2/r2"]})
            parent["previous"]["context_requests"] = {"source_refs": ["q1/r2", "q2/r2"]}
            parent["previous"]["platform_feedback"] = [{"item_id": "C3", "reason": "原登记反馈"}]
            for task in row["tasks"].values():
                task.update(state="completed", results=[{"reason": "B私有结论不交C", "risk": "none"}])
        self.store.mutate(job["id"], followup)
        return self.store.read(job["id"]), token, batch_id

    async def test_C_frozen_references_preserve_tasks_and_allow_same_parent_completion(self):
        from app.services import report_audit_jobs as jobs
        before, token, batch_id = await self._frozen_feedback_fixture()
        observed = []
        async def reuse(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertNotIn("B私有结论", json.dumps(payload, ensure_ascii=False))
            value = registration_fixture()
            references = {row["item_id"]: row["reuse_reference"]
                          for row in payload["readonly_frozen_registration"]["items"]}
            value["items"] = [references[item["item_id"]] for item in value["items"]]
            self.assertTrue(all(set(item) == {"item_id", "reuse_frozen_registration", "frozen_registration_hash"}
                                for item in value["items"]))
            observed.append(value)
            await self.collector(messages, **options)
            return json.dumps(value, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(before["id"], token, batch_id, store=self.store, collect=reuse,
                                      get_key=lambda login: "synthetic-key")
        after = self.store.read(before["id"])
        self.assertEqual(after["registrations"][batch_id]["state"], "completed")
        self.assertEqual(after["tasks"], before["tasks"])
        self.assertEqual(after["items"], before["items"])
        self.assertEqual(after["body"], before["body"])
        self.assertEqual(after["calls"][-1]["state"], "applied")
        self.assertTrue(observed)
        item = next(iter(after["items"].values()))
        replayed = jobs._accepted_item_delivery(after, item)
        self.assertTrue(replayed["readonly_frozen_registration"]["items"])
        self.assertIn("原冻结登记", after["events"][-1]["message"])

    async def test_C_frozen_reference_does_not_skip_unfinished_other_item(self):
        from app.services import report_audit_jobs as jobs
        initial = registration_fixture()
        initial["items"][1].update(context_complete=False,
            gaps=[{"gap_id": "need", "kind": "registration_missing", "detail": "尚需登记必要背景"}])
        before, token, batch_id = await self._frozen_feedback_fixture(candidate=initial)
        fixed = {k: deepcopy(t) for k,t in before["tasks"].items()}
        self.assertEqual(len(fixed), 1)
        async def finish(messages, **options):
            payload = json.loads(messages[1]["content"])
            value = registration_fixture()
            references = payload["readonly_frozen_registration"]["items"]
            self.assertEqual([row["item_id"] for row in references], ["C2"])
            value["items"][0] = references[0]["reuse_reference"]
            await self.collector(messages, **options)
            return json.dumps(value, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(before["id"], token, batch_id, store=self.store, collect=finish,
                                      get_key=lambda login: "synthetic-key")
        after = self.store.read(before["id"])
        self.assertEqual(after["registrations"][batch_id]["state"], "completed")
        self.assertEqual(len(after["tasks"]), 2)
        self.assertTrue(all(after["tasks"][key] == task for key,task in fixed.items()))
        unfinished = next(i for i in after["items"].values() if i["item_id"] == "C3")
        self.assertTrue(unfinished["context_complete"])
        self.assertEqual(unfinished["gaps"], [])

    async def test_C_frozen_source_conflict_keeps_transaction_and_informs_next_same_parent(self):
        from app.services import report_audit_jobs as jobs
        before, token, batch_id = await self._frozen_feedback_fixture()
        candidate = registration_fixture()
        candidate["items"][0]["required_source_refs"].append("q2/r2")
        original = deepcopy(candidate)
        requests = []
        async def changed(messages, **options):
            requests.append(deepcopy(messages))
            self.assertNotIn("B私有结论", json.dumps(messages, ensure_ascii=False))
            await self.collector(messages, **options)
            return json.dumps(candidate, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(before["id"], token, batch_id, store=self.store, collect=changed,
                                      get_key=lambda login: "synthetic-key")
        rejected = self.store.read(before["id"])
        parent = rejected["registrations"][batch_id]
        feedback = parent["previous"]["platform_feedback"][-1]
        self.assertEqual(feedback["stage"], "registration_frozen_conflict")
        self.assertIs(feedback["accepted"], False)
        self.assertEqual((feedback["item_id"], feedback["fields"]), ("C2", ["required_source_refs"]))
        self.assertEqual(feedback["reason"], "C不得借其他条目纠正修改已经冻结的原句、目标或引用")
        self.assertEqual(feedback["registration_batch_id"], batch_id)
        self.assertEqual(feedback["owner_fragment_ids"], parent["owner_ids"])
        self.assertEqual(feedback["candidate"], original)
        self.assertEqual(feedback["candidate_hash"], fingerprint(original))
        self.assertEqual(feedback["body_hash"], rejected["body_hash"])
        self.assertNotIn("B私有结论", json.dumps(feedback, ensure_ascii=False))
        old_parent = before["registrations"][batch_id]
        for field in ("items", "coverage", "context_requests"):
            self.assertEqual(parent["previous"][field], old_parent["previous"][field])
        self.assertEqual(parent["previous"]["platform_feedback"][:-1], old_parent["previous"]["platform_feedback"])
        for field in ("revisions", "accepted_deliveries", "requested"):
            self.assertEqual(parent[field], old_parent[field])
        for field in ("items", "coverage", "tasks", "supplements", "body", "body_hash", "frozen", "routes", "stage_contracts", "cycle", "lease", "window_started_at"):
            self.assertEqual(rejected.get(field), before.get(field), field)
        self.assertEqual((parent["attempts"], parent["cycle_attempts"]), (old_parent["attempts"] + 1, old_parent["cycle_attempts"] + 1))
        self.assertEqual(len(rejected["calls"]), len(before["calls"]) + 1)
        self.assertEqual(rejected["calls"][-1]["state"], "applied")
        self.assertEqual(summary(rejected["ledger"])["actual_attempts"], summary(before["ledger"])["actual_attempts"] + 1)
        self.assertIn("未接受", rejected["events"][-1]["message"])
        self.assertIn("原任务", rejected["events"][-1]["message"])
        next_messages = []
        async def preserved(messages, **options):
            next_messages.append(deepcopy(messages))
            await self.collector(messages, **options)
            return json.dumps(registration_fixture(), ensure_ascii=False), options["models"][0]
        await jobs._registration_step(before["id"], token, batch_id, store=self.store, collect=preserved,
                                      get_key=lambda login: "synthetic-key")
        after = self.store.read(before["id"])
        self.assertNotEqual(fingerprint(requests[0]), fingerprint(next_messages[0]))
        payload = json.loads(next_messages[0][1]["content"])
        self.assertEqual(payload["previous_registration"]["platform_feedback"][-1]["candidate"], original)
        self.assertTrue(payload["readonly_frozen_registration"]["items"])
        self.assertEqual(after["tasks"], before["tasks"])
        self.assertEqual(after["registrations"][batch_id]["state"], "completed")
        self.assertEqual(candidate, original)

    async def test_C_frozen_real_shaped_six_to_seven_source_additions_never_drop_necessary_refs(self):
        from app.services import report_audit_jobs as jobs
        body = "# 合成冻结来源\n\n同英雄不同卡的玩法体验。\n\n重抽卡牌的体验。"
        frozen = frozen_fixture()
        packet = frozen["postwrite_packet"]
        packet["questions"].append({"key": "4", "title": "合成玩法期待", "type": "open_text", "selected": True, "definition": {}})
        packet["source_units"].append({"ref": "q4/r11", "player": "P00011", "source_row": 11, "question_key": "4",
            "original": "合成背景原答", "kind": "open_text", "question": {"original": "合成玩法期待", "type": "open_text"}})
        frozen["packet_fingerprint"] = fingerprint(packet)
        raw = registration_fixture(body)
        six = [unit["ref"] for unit in packet["source_units"][:-1]]
        for index, local in enumerate(("C30", "C33")):
            raw["items"][index].update(item_id=local, original_citations=[], required_source_refs=deepcopy(six))
            raw["coverage"][index + 1]["item_ids"] = [local]
        job = create_job({"report_md": body, "input_snapshot": frozen, "version": 1}, history_id="frozen-six-to-seven",
            login=None, prompts={"registration": "C登记", "supplement": "A独立补充", "verifier": "B核验"},
            writer_state={"draft": body, "calls": []}, store=self.store)
        token = claim_job(job["id"], store=self.store)
        batch_id = next(iter(job["registrations"]))
        self.store.mutate(job["id"], lambda row: row["registrations"][batch_id].update(requested={"source_refs": six}))
        async def first(messages, **options):
            await self.collector(messages, **options)
            return json.dumps(raw, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=first, get_key=lambda login: "synthetic-key")
        self.store.mutate(job["id"], lambda row: row["registrations"][batch_id].update(state="queued", requested={"source_refs": ["q4/r11"]}))
        before = self.store.read(job["id"])
        self.assertTrue(all(item.get("frozen_at") for item in before["items"].values()))
        changed = deepcopy(raw)
        for item in changed["items"]:
            item["required_source_refs"].append("q4/r11")
        async def additional_necessary(messages, **options):
            await self.collector(messages, **options)
            return json.dumps(changed, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=additional_necessary, get_key=lambda login: "synthetic-key")
        after = self.store.read(job["id"])
        feedback = after["registrations"][batch_id]["previous"]["platform_feedback"][-1]
        self.assertEqual((feedback["item_id"], feedback["fields"]), ("C30", ["required_source_refs"]))
        self.assertEqual(feedback["candidate"], changed)
        self.assertTrue(all(len(item["required_source_refs"]) == 7 for item in feedback["candidate"]["items"]))
        for key in ("items", "coverage", "tasks", "supplements"):
            self.assertEqual(after[key], before[key])
        self.assertNotEqual(after["registrations"][batch_id]["state"], "completed")
        self.assertTrue(all(len(item["required_source_refs"]) == 6 for item in after["items"].values()))

    async def test_C_frozen_conflict_reports_exact_changed_fields_and_fixed_quantity(self):
        from app.services import report_audit_jobs as jobs
        before, token, batch_id = await self._frozen_feedback_fixture()
        raw = registration_fixture()
        first = raw["items"][0]
        cases = [("original", "R2玩家"), ("target", "R2玩家可能认可玩法。"), ("kind", "inference"),
                 ("original_citations", []), ("report_internal_links", [{"fragment_ids": first["fragment_ids"], "source_refs": ["q1/r2"], "relationship": "明确背景"}]),
                 ("required_source_refs", ["q1/r2", "q2/r2"]),
                 ("quantity", {"question_keys": ["1"], "mode": "objective", "count_method": "nonempty", "operation": "count", "population": "all", "group": None, "reported_count": 3, "scope_text": ""})]
        packet = before["frozen"]["postwrite_packet"]
        parent = before["registrations"][batch_id]
        for field, value in cases:
            with self.subTest(field=field):
                candidate = deepcopy(raw)
                candidate["items"][0][field] = value
                validated = jobs.validate_registration(candidate, BODY, parent["owner_ids"], packet,
                    delivered_refs=[unit["ref"] for unit in packet["source_units"]])
                old = before["items"][validated["items"][0]["id"]]
                conflict = jobs._frozen_registration_conflict(old, validated["items"][0])
                self.assertIsInstance(conflict, jobs.FrozenRegistrationConflict)
                self.assertEqual(conflict.fields, [field])
                result = jobs.registration_frozen_feedback(candidate, BODY, parent["owner_ids"], packet,
                    registered_items=list(before["items"].values()), registration_batch_id=batch_id,
                    delivered_refs=[unit["ref"] for unit in packet["source_units"]], previous=parent["previous"], conflict=conflict)
                self.assertEqual(result["platform_feedback"][-1]["fields"], [field])
                self.assertEqual(result["platform_feedback"][-1]["candidate"], candidate)
        self.assertEqual(self.store.read(before["id"]), before)

    async def test_C_frozen_feedback_helper_is_pure_repeatable_and_rejects_unproved_conflicts(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import CapacityBlocked
        before, token, batch_id = await self._frozen_feedback_fixture()
        parent, packet = before["registrations"][batch_id], before["frozen"]["postwrite_packet"]
        candidate = registration_fixture()
        candidate["items"][0]["required_source_refs"].append("q2/r2")
        original = deepcopy(candidate)
        items = list(before["items"].values())
        old_items, previous = deepcopy(items), deepcopy(parent["previous"])
        reason = "C不得借其他条目纠正修改已经冻结的原句、目标或引用"
        conflict = jobs.FrozenRegistrationConflict("C2", ["required_source_refs"], reason)
        options = dict(registered_items=items, registration_batch_id=batch_id,
            delivered_refs=[unit["ref"] for unit in packet["source_units"]], previous=previous, conflict=conflict)
        result = jobs.registration_frozen_feedback(candidate, BODY, parent["owner_ids"], packet, **options)
        self.assertEqual(jobs.registration_frozen_feedback(candidate, BODY, parent["owner_ids"], packet,
            **{**options, "previous": result}), result)
        self.assertEqual((candidate, items, previous), (original, old_items, parent["previous"]))
        result["platform_feedback"][-1]["candidate"]["items"][0]["target"] = "只改副本"
        self.assertEqual(candidate, original)
        for invalid in (ValueError(reason), jobs.FrozenRegistrationConflict("UNKNOWN", ["required_source_refs"], reason),
                        jobs.FrozenRegistrationConflict("C2", ["target"], reason), jobs.FrozenRegistrationConflict("C2", ["required_source_refs"], "不同原因")):
            with self.subTest(invalid=str(invalid)):
                with self.assertRaises(ValueError):
                    jobs.registration_frozen_feedback(candidate, BODY, parent["owner_ids"], packet, **{**options, "conflict": invalid})
        for changed in ([], [{**item, "registration_batch_id": "other-parent"} for item in items],
                        [{**item, "frozen_at": None} for item in items],
                        [{**item, "item_id": "other-local"} for item in items],
                        [{**item, "body_hash": "other-body"} for item in items]):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                jobs.registration_frozen_feedback(candidate, BODY, parent["owner_ids"], packet, **{**options, "registered_items": changed})
        with self.assertRaises(ValueError):
            jobs.registration_frozen_feedback(registration_fixture(), BODY, parent["owner_ids"], packet, **options)
        for error in (CapacityBlocked("容量不足"), OSError("保存失败")):
            with self.subTest(error=type(error).__name__), patch.object(jobs, "validate_registration", side_effect=error):
                with self.assertRaises(type(error)):
                    jobs.registration_frozen_feedback(candidate, BODY, parent["owner_ids"], packet, **options)
        self.assertEqual(self.store.read(before["id"]), before)

    async def test_C_frozen_feedback_full_candidate_capacity_blocks_without_new_dispatch(self):
        from app.services import report_audit_jobs as jobs
        before, token, batch_id = await self._frozen_feedback_fixture()
        candidate = registration_fixture()
        candidate["items"][0]["required_source_refs"].append("q2/r2")
        candidate["complete_candidate_detail"] = "完整冻结冲突草稿不截断🎮" * 20000
        requests, keys = [], []
        async def large(messages, **options):
            requests.append(deepcopy(messages))
            await self.collector(messages, **options)
            return json.dumps(candidate, ensure_ascii=False), options["models"][0]
        options = dict(store=self.store, collect=large, get_key=lambda login: keys.append(True) or "synthetic-key")
        await jobs._registration_step(before["id"], token, batch_id, **options)
        rejected = self.store.read(before["id"])
        feedback = rejected["registrations"][batch_id]["previous"]["platform_feedback"][-1]
        self.assertEqual(feedback["candidate"], candidate)
        key_checks = len(keys)
        await jobs._registration_step(before["id"], token, batch_id, **options)
        after = self.store.read(before["id"])
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(keys), key_checks)
        self.assertEqual(after["calls"], rejected["calls"])
        self.assertEqual(after["registrations"][batch_id]["previous"], rejected["registrations"][batch_id]["previous"])
        self.assertEqual(after["registrations"][batch_id]["state"], "interrupted")
        self.assertEqual(after["tasks"], before["tasks"])

    async def test_C_frozen_feedback_storage_failure_does_not_fake_feedback_or_acceptance(self):
        from app.services import report_audit_jobs as jobs
        before, token, batch_id = await self._frozen_feedback_fixture()
        candidate = registration_fixture()
        candidate["items"][0]["required_source_refs"].append("q2/r2")
        async def changed(messages, **options):
            await self.collector(messages, **options)
            return json.dumps(candidate, ensure_ascii=False), options["models"][0]
        mutate = jobs._mutate
        def unavailable(store, identifier, callback, **options):
            if callback.__name__ == "frozen_rejected":
                raise OSError("合成冻结反馈保存失败")
            return mutate(store, identifier, callback, **options)
        with patch.object(jobs, "_mutate", side_effect=unavailable):
            with self.assertRaises(OSError):
                await jobs._registration_step(before["id"], token, batch_id, store=self.store, collect=changed,
                                              get_key=lambda login: "synthetic-key")
        after = self.store.read(before["id"])
        self.assertEqual(after["registrations"][batch_id]["previous"], before["registrations"][batch_id]["previous"])
        self.assertEqual(after["registrations"][batch_id]["revisions"], before["registrations"][batch_id]["revisions"])
        self.assertEqual(after["calls"][-1]["state"], "received")
        self.assertEqual(after["tasks"], before["tasks"])
        persisted_logs, repeated = [], []
        def verify_persisted_log(*args, **options):
            if "完整未接受草稿已保留" in args[2]:
                durable = self.store.read(before["id"])
                persisted_logs.append(args[2])
                self.assertEqual(durable["registrations"][batch_id]["previous"]["platform_feedback"][-1]["candidate"], candidate)
                self.assertEqual(durable["calls"][-1]["state"], "applied")
        async def no_repeat(*args, **options):
            repeated.append(True)
            self.fail("已收到候选应从原调用缓存恢复，不得重新请求")
        with patch.object(jobs, "runtime_log", side_effect=verify_persisted_log):
            await jobs._registration_step(before["id"], token, batch_id, store=self.store, collect=no_repeat,
                                          get_key=lambda login: "synthetic-key")
        recovered = self.store.read(before["id"])
        self.assertEqual((len(persisted_logs), repeated), (1, []))
        self.assertEqual(len(recovered["calls"]), len(after["calls"]))
        self.assertEqual(recovered["registrations"][batch_id]["attempts"], after["registrations"][batch_id]["attempts"])
        self.assertEqual(recovered["tasks"], before["tasks"])

    async def test_C_frozen_feedback_log_does_not_claim_saved_before_transaction_write(self):
        from app.services import report_audit_jobs as jobs
        before, token, batch_id = await self._frozen_feedback_fixture()
        candidate = registration_fixture()
        candidate["items"][0]["required_source_refs"].append("q2/r2")
        async def changed(messages, **options):
            await self.collector(messages, **options)
            return json.dumps(candidate, ensure_ascii=False), options["models"][0]
        write = self.store._write
        attempted = []
        def unavailable_after_callback(identifier, record):
            if (identifier == before["id"] and any(row.get("stage") == "registration_frozen_conflict"
                    for row in (record["registrations"][batch_id]["previous"] or {}).get("platform_feedback", []))):
                attempted.append(deepcopy(record))
                raise OSError("合成反馈callback后写盘失败")
            return write(identifier, record)
        with patch.object(self.store, "_write", side_effect=unavailable_after_callback), patch.object(jobs, "runtime_log") as logged:
            with self.assertRaises(OSError):
                await jobs._registration_step(before["id"], token, batch_id, store=self.store, collect=changed,
                                              get_key=lambda login: "synthetic-key")
            self.assertFalse(any("完整未接受草稿已保留" in call.args[2] for call in logged.call_args_list))
        self.assertEqual(len(attempted), 1)
        self.assertIn("完整未接受草稿已保留", attempted[0]["events"][-1]["message"])
        self.assertEqual(attempted[0]["registrations"][batch_id]["previous"]["platform_feedback"][-1]["candidate"], candidate)
        after = self.store.read(before["id"])
        self.assertEqual(after["registrations"][batch_id]["previous"], before["registrations"][batch_id]["previous"])
        self.assertEqual(after["registrations"][batch_id]["revisions"], before["registrations"][batch_id]["revisions"])
        self.assertEqual(after["calls"][-1]["state"], "received")
        self.assertEqual(after["tasks"], before["tasks"])

    async def test_C_pending_scope_still_allows_quantity_completion_without_frozen_feedback(self):
        from app.services import report_audit_jobs as jobs
        before, token, batch_id = await self._frozen_feedback_fixture()
        parent = before["registrations"][batch_id]
        candidate = registration_fixture()
        candidate["items"][0]["quantity"] = {"question_keys": ["1"], "mode": "objective", "count_method": "nonempty", "operation": "count", "population": "all", "group": None, "reported_count": 3, "scope_text": ""}
        accepted = jobs.validate_registration(candidate, BODY, parent["owner_ids"], before["frozen"]["postwrite_packet"],
            delivered_refs=[unit["ref"] for unit in before["frozen"]["postwrite_packet"]["source_units"]])
        old = deepcopy(before["items"][accepted["items"][0]["id"]])
        old["pending_scope"] = True
        self.assertIsNone(jobs._frozen_registration_conflict(old, accepted["items"][0]))
        old["pending_scope"] = False
        self.assertIsInstance(jobs._frozen_registration_conflict(old, accepted["items"][0]), jobs.FrozenRegistrationConflict)

    async def test_C_rejected_candidates_never_become_registration_or_reset_attempts(self):
        job = create_fixture(self.store)
        invalid = registration_fixture()
        invalid["items"][0].update(importance="supplementary", supports_core_ids=["C3"])
        async def always_invalid(messages, **options):
            self.assertIn("owner_fragments", json.loads(messages[1]["content"]))
            await self.collector(messages, **options)
            return json.dumps(invalid, ensure_ascii=False), options["models"][0]
        await run_job(job["id"], store=self.store, collect=always_invalid, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        parent = next(iter(done["registrations"].values()))
        self.assertEqual((parent["state"], parent["attempts"], parent["cycle_attempts"]), ("interrupted", 3, 3))
        self.assertEqual((done["items"], done["coverage"], done["tasks"], done["supplements"]), ({}, {}, {}, {}))
        self.assertEqual(parent["revisions"], [])
        self.assertEqual(len(parent["previous"]["platform_feedback"]), 1)
        self.assertEqual(parent["previous"]["platform_feedback"][0]["candidate"], invalid)
        self.assertEqual(done["cycle"], 1)
        self.assertEqual(len(done["calls"]), 3)
        self.assertEqual(done["attempt_budgets"]["registration:" + parent["id"]]["total_attempts"], 3)
        self.assertEqual(done["body"], BODY)

    async def test_C_validation_feedback_preserves_accepted_previous_revisions_and_fixed_B(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        batch_id = next(iter(job["registrations"]))
        await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=self.collector,
                                      get_key=lambda login: "synthetic-key")
        def additional_C_followup(row):
            parent = row["registrations"][batch_id]
            parent.update(state="queued", requested={"source_refs": ["q1/r2"]})
            parent["previous"]["context_requests"] = {"source_refs": ["q1/r2"]}
            parent["previous"]["platform_feedback"] = [{"item_id": "C2", "reason": "既有C口径材料说明"}]
            first = next(iter(row["tasks"].values()))
            first.update(state="completed", results=[{"reason": "B私有结论绝不交给C"}])
        self.store.mutate(job["id"], additional_C_followup)
        before = self.store.read(job["id"])
        invalid = registration_fixture()
        invalid["items"][0].update(importance="supplementary", supports_core_ids=["C3"])
        async def structurally_invalid(messages, **options):
            self.assertNotIn("B私有结论", messages[1]["content"])
            await self.collector(messages, **options)
            return json.dumps(invalid, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=structurally_invalid,
                                      get_key=lambda login: "synthetic-key")
        after = self.store.read(job["id"])
        old, new = before["registrations"][batch_id], after["registrations"][batch_id]
        for field in ("items", "coverage", "context_requests"):
            self.assertEqual(new["previous"][field], old["previous"][field])
        self.assertEqual(new["previous"]["platform_feedback"][:1], old["previous"]["platform_feedback"])
        self.assertEqual(new["previous"]["platform_feedback"][1]["candidate"], invalid)
        self.assertEqual(new["revisions"], old["revisions"])
        self.assertEqual(new["requested"], old["requested"])
        for field in ("items", "coverage", "tasks", "supplements", "body", "body_hash", "frozen", "routes", "stage_contracts", "cycle"):
            self.assertEqual(after[field], before[field])
        self.assertEqual(new["attempts"], old["attempts"] + 1)

    def test_C_validation_feedback_helper_is_pure_repeatable_and_requires_same_rejection(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import CapacityBlocked
        job = create_fixture(self.store)
        parent = next(iter(job["registrations"].values()))
        value = registration_fixture()
        value["items"][0].update(importance="supplementary", supports_core_ids=["C3"])
        previous = registration_fixture()
        previous["platform_feedback"] = [{"item_id": "C3", "reason": "原口径背景反馈"}]
        before_value, before_previous = deepcopy(value), deepcopy(previous)
        packet = job["frozen"]["postwrite_packet"]
        options = {"delivered_refs": [u["ref"] for u in packet["source_units"]],
                   "reason": "核心必要支撑不能登记为普通补充"}
        result = jobs.registration_validation_feedback(value, BODY, parent["owner_ids"], packet, previous=previous, **options)
        self.assertEqual(value, before_value)
        self.assertEqual(previous, before_previous)
        self.assertEqual(result["platform_feedback"][1]["registration_batch_id"], parent["id"])
        self.assertEqual(result["platform_feedback"][1]["owner_fragment_ids"], parent["owner_ids"])
        self.assertEqual(jobs.registration_validation_feedback(value, BODY, parent["owner_ids"], packet, previous=result, **options), result)
        result["platform_feedback"][1]["candidate"]["items"][0]["importance"] = "core"
        result["items"][0]["target"] = "只改返回副本"
        self.assertEqual((value, previous), (before_value, before_previous))
        with self.assertRaisesRegex(ValueError, "合格C候选"):
            jobs.registration_validation_feedback(registration_fixture(), BODY, parent["owner_ids"], packet, **options)
        with self.assertRaisesRegex(ValueError, "原拒收原因"):
            jobs.registration_validation_feedback(value, BODY, parent["owner_ids"], packet,
                **{**options, "reason": "不同错误不能补记"})
        for error in (CapacityBlocked("容量不足"), OSError("落库故障")):
            with self.subTest(error=type(error).__name__), patch.object(jobs, "validate_registration", side_effect=error):
                with self.assertRaises(type(error)):
                    jobs.registration_validation_feedback(value, BODY, parent["owner_ids"], packet, **options)
        self.assertEqual(self.store.read(job["id"]), job)

    async def test_C_validation_feedback_is_not_added_for_network_parse_or_capacity_failures(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_packing import CapacityBlocked
        for failure in ("network", "parse", "capacity", "validator-capacity"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder:
                store = JobStore(Path(folder) / "jobs")
                job = create_fixture(store)
                token = claim_job(job["id"], store=store)
                batch_id = next(iter(job["registrations"]))
                keys, requests = [], []
                async def failing(messages, **options):
                    requests.append(messages)
                    if failure == "network":
                        raise TimeoutError("synthetic network")
                    if failure == "parse":
                        return "this is not JSON", options["models"][0]
                    return await self.collector(messages, **options)
                if failure == "capacity":
                    store.mutate(job["id"], lambda row: row["routes"]["registration"].update(context_tokens=1))
                with patch.object(jobs, "validate_registration", side_effect=CapacityBlocked("独立容量失败")) if failure == "validator-capacity" else patch.object(jobs, "validate_registration", wraps=jobs.validate_registration):
                    await jobs._registration_step(job["id"], token, batch_id, store=store, collect=failing,
                        get_key=lambda login: keys.append(True) or "synthetic-key")
                done = store.read(job["id"])
                self.assertIsNone(done["registrations"][batch_id]["previous"])
                self.assertEqual(done["registrations"][batch_id]["revisions"], [])
                self.assertEqual((done["items"], done["coverage"], done["tasks"]), ({}, {}, {}))
                if failure == "capacity":
                    self.assertEqual((keys, requests, done["calls"]), ([], [], []))

    async def test_C_validation_feedback_full_candidate_blocks_oversized_retry_without_dispatch(self):
        from app.services import report_audit_jobs as jobs
        from app.services.report_audit_registration import registration_payload, REGISTRATION_FORMAT
        from app.services.report_audit_packing import measure, CapacityBlocked
        job = self.legacy_material_job(create_fixture(self.store))
        token = claim_job(job["id"], store=self.store)
        batch_id = next(iter(job["registrations"]))
        invalid = registration_fixture()
        invalid["items"][0].update(importance="supplementary", supports_core_ids=["C3"])
        invalid["complete_candidate_detail"] = "完整候选不能裁剪🎮" * 20000
        keys, requests = [], []
        async def large_invalid(messages, **options):
            requests.append(deepcopy(messages))
            await self.collector(messages, **options)
            return json.dumps(invalid, ensure_ascii=False), options["models"][0]
        options = {"store": self.store, "collect": large_invalid,
                   "get_key": lambda login: keys.append(True) or "synthetic-key"}
        await jobs._registration_step(job["id"], token, batch_id, **options)
        before = self.store.read(job["id"])
        key_checks_before_retry = len(keys)
        parent = before["registrations"][batch_id]
        self.assertEqual(parent["previous"]["platform_feedback"][0]["candidate"], invalid)
        packet = before["frozen"]["postwrite_packet"]
        payload = registration_payload(BODY, parent["owner_ids"], packet, previous=parent["previous"], requested=parent["requested"])
        with self.assertRaises(CapacityBlocked):
            measure(request_messages(before["prompts"]["registration"], payload, REGISTRATION_FORMAT), before["routes"]["registration"])
        await jobs._registration_step(job["id"], token, batch_id, **options)
        after = self.store.read(job["id"])
        self.assertEqual(len(keys), key_checks_before_retry)
        self.assertEqual(len(requests), 1)
        self.assertEqual(after["calls"], before["calls"])
        self.assertEqual(after["registrations"][batch_id]["previous"], parent["previous"])
        self.assertEqual(after["registrations"][batch_id]["attempts"], 1)
        self.assertEqual(after["registrations"][batch_id]["state"], "interrupted")
        first = json.loads(requests[0][1]["content"])
        self.assertEqual((payload["readonly_report"], payload["source_units"], payload["source_index"]),
                         (first["readonly_report"], first["source_units"], first["source_index"]))
        self.assertEqual((after["items"], after["coverage"], after["tasks"]), ({}, {}, {}))

    async def test_C_post_validation_admission_error_does_not_become_candidate_feedback(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        batch_id = next(iter(job["registrations"]))
        with patch.object(jobs, "_admit", side_effect=ValueError("合成的后续准入错误")):
            await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=self.collector,
                                          get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertIsNone(done["registrations"][batch_id]["previous"])
        self.assertEqual(done["registrations"][batch_id]["revisions"], [])
        self.assertEqual((done["items"], done["coverage"], done["tasks"]), ({}, {}, {}))
        self.assertEqual(done["registrations"][batch_id]["reason"], "合成的后续准入错误")

    async def test_C_feedback_storage_failure_is_not_recorded_as_validation_feedback(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        batch_id = next(iter(job["registrations"]))
        invalid = registration_fixture()
        invalid["items"][0].update(importance="supplementary", supports_core_ids=["C3"])
        async def invalid_C(messages, **options):
            await self.collector(messages, **options)
            return json.dumps(invalid, ensure_ascii=False), options["models"][0]
        original_mutate = jobs._mutate
        def unavailable(store, identifier, callback, **options):
            if callback.__name__ == "rejected":
                raise OSError("合成反馈保存故障")
            return original_mutate(store, identifier, callback, **options)
        with patch.object(jobs, "_mutate", side_effect=unavailable):
            with self.assertRaises(OSError):
                await jobs._registration_step(job["id"], token, batch_id, store=self.store, collect=invalid_C,
                                              get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertIsNone(done["registrations"][batch_id]["previous"])
        self.assertEqual((done["items"], done["coverage"], done["tasks"]), ({}, {}, {}))
        self.assertEqual(done["calls"][0]["state"], "received")
        self.assertEqual(done["registrations"][batch_id]["attempts"], 1)

    async def test_B_protocol_retry_receives_only_rejection_and_keeps_valid_task_completed(self):
        job = create_fixture(self.store)
        b_calls, c_calls, first_targets, first_sources = [], [], {}, {}
        failed_id = None
        async def collector(messages, **options):
            nonlocal failed_id
            payload = json.loads(messages[1]["content"])
            answer, model = await self.collector(messages, **options)
            if "owner_fragments" in payload:
                c_calls.append(True)
                return answer, model
            value = json.loads(answer)
            b_calls.append([target["task_id"] for target in payload["tasks"]])
            if len(b_calls) == 1:
                self.assertEqual(len(payload["tasks"]), 2)
                first_targets.update({target["task_id"]: deepcopy(target) for target in payload["tasks"]})
                first_sources.update({unit["ref"]: deepcopy(unit) for unit in payload["source_pool"]})
                failed_id = value["results"][0]["task_id"]
                value["results"][0]["precision"] = "rough"
                value["results"][0]["reason"] = "未接受的旧草稿，不应传给下次B"
            else:
                self.assertEqual(b_calls[-1], [failed_id])
                target = deepcopy(payload["tasks"][0])
                feedback = target.pop("response_validation_feedback")
                self.assertEqual(feedback["reason"], "返回精度与固定任务不一致")
                self.assertEqual(feedback["task_snapshot_hash"], target["task_snapshot_hash"])
                self.assertEqual(target, first_targets[failed_id])
                self.assertNotIn("未接受的旧草稿", messages[1]["content"])
                self.assertEqual(payload["source_pool"], [first_sources[ref] for ref in target["allowed_source_refs"]])
                # The recovery protocol must not force a supported verdict.
                value["results"][0].update(verdict="issue", risk="high", reason="合成独立核验仍允许报告真实问题")
            return json.dumps(value, ensure_ascii=False), model
        await run_job(job["id"], store=self.store, collect=collector, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended")
        self.assertEqual((len(c_calls), len(b_calls)), (1, 2))
        self.assertFalse(done["supplements"])
        self.assertEqual(done["body"], job["body"])
        self.assertEqual(done["tasks"][failed_id]["result"]["verdict"], "issue")
        self.assertEqual(sorted(task["attempts"] for task in done["tasks"].values()), [1, 2])
        before = deepcopy(done["calls"])
        await run_job(job["id"], store=self.store, collect=collector, get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(job["id"])["calls"], before)
        self.assertTrue(any("反馈填写问题" in event["message"] for event in done["events"]))

    async def test_malformed_B_is_saved_and_corrected_with_only_format_feedback(self):
        job = create_fixture(self.store)
        malformed = "not JSON: 合成未接受草稿，不得送作下一次判断依据"
        targets, b_batches, phases = {}, [], []
        async def collector(messages, **options):
            payload = json.loads(messages[1]["content"])
            answer, model = await self.collector(messages, **options)
            if "owner_fragments" in payload:
                phases.append("C")
                return answer, model
            phases.append("B")
            b_batches.append([t["task_id"] for t in payload["tasks"]])
            if len(b_batches) == 1:
                targets.update({t["task_id"]: deepcopy(t) for t in payload["tasks"]})
                return malformed, model
            self.assertEqual(len(payload["tasks"]), 1)
            target = deepcopy(payload["tasks"][0])
            feedback = target.pop("response_validation_feedback")
            self.assertEqual(feedback["reason"], "核验响应必须是JSON对象")
            self.assertEqual(target, targets[target["task_id"]])
            self.assertNotIn(malformed, messages[1]["content"])
            value = json.loads(answer)
            value["results"][0].update(verdict="issue", risk="high", reason="合成独立错误仍应允许报告")
            return json.dumps(value), model
        await run_job(job["id"], store=self.store, collect=collector, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended")
        self.assertEqual((phases.count("C"), phases.count("B")), (1, 3))
        self.assertEqual(sorted(len(batch) for batch in b_batches), [1, 1, 2])
        first = next(c for c in done["calls"] if c["collection"] == "tasks")
        self.assertEqual((first["response"], first["state"]), (malformed, "applied"))
        self.assertTrue(all(t["attempts"] == 2 and t["result"]["verdict"] == "issue" for t in done["tasks"].values()))
        self.assertEqual(done["body"], job["body"])
        self.assertFalse(done["supplements"])
        before = deepcopy(done["calls"])
        await run_job(job["id"], store=self.store, collect=collector, get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(job["id"])["calls"], before)

    async def test_malformed_B_durable_response_is_replayed_before_new_dispatch(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        async def malformed(messages, **options):
            answer, model = await self.collector(messages, **options)
            return (answer if "owner_fragments" in json.loads(messages[1]["content"]) else "[]"), model
        with patch.object(jobs, "bind_results", side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                await run_job(job["id"], store=self.store, collect=malformed, get_key=lambda login: "synthetic-key")
        before = self.store.read(job["id"])
        received = next(c for c in before["calls"] if c["collection"] == "tasks")
        self.assertEqual((received["state"], received["response"]), ("received", "[]"))
        retry_requests = []
        async def corrected(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertNotIn("owner_fragments", payload)
            self.assertTrue(all(t["response_validation_feedback"]["reason"] == "核验响应必须是JSON对象" for t in payload["tasks"]))
            saved = self.store.read(job["id"])
            self.assertEqual(next(c for c in saved["calls"] if c["logical_id"] == received["logical_id"])["state"], "applied")
            retry_requests.append(payload)
            return await self.collector(messages, **options)
        await run_job(job["id"], store=self.store, collect=corrected, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual((done["state"], len(retry_requests)), ("ended", 2))
        self.assertEqual(len(done["calls"]), len(before["calls"]) + 2)
        self.assertTrue(all(t["snapshot"] == before["tasks"][k]["snapshot"] for k,t in done["tasks"].items()))

    async def test_malformed_B_storage_failure_blocks_before_validation_or_retry(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        await jobs._registration_step(job["id"], token, next(iter(job["registrations"])),
            store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        before = self.store.read(job["id"])
        from app.services.report_audit_packing import batch_request
        tasks = list(before["tasks"].values())
        batch = batch_request(tasks, before["prompts"]["verifier"], tasks[0]["snapshot"]["route"])
        sent = []
        async def malformed(messages, **options):
            _, model = await self.collector(messages, **options)
            sent.append(True)
            return "not-json", model
        mutate = jobs._mutate
        def fail_persist(store, identifier, callback, **options):
            if callback.__name__ == "persist":
                raise OSError("合成原响应保存失败")
            return mutate(store, identifier, callback, **options)
        with patch.object(jobs, "_mutate", side_effect=fail_persist):
            await jobs._b_step(job["id"], token, batch, store=self.store, collect=malformed, get_key=lambda login: "synthetic-key")
        after = self.store.read(job["id"])
        self.assertEqual((after["state"], after["stop_requested"], len(sent)), ("blocked", True, 1))
        self.assertTrue(all("validation_feedback" not in t and t["result"] is None for t in after["tasks"].values()))
        self.assertEqual(after["calls"][-1]["state"], "failed")

    async def test_repeated_malformed_B_stops_at_existing_parent_attempt_limit(self):
        job = create_fixture(self.store)
        async def malformed(messages, **options):
            answer, model = await self.collector(messages, **options)
            return (answer if "owner_fragments" in json.loads(messages[1]["content"]) else "not-json"), model
        with patch.object(config, "REPORT_AUDIT_MAX_ATTEMPTS", 2):
            await run_job(job["id"], store=self.store, collect=malformed, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "partial")
        self.assertEqual(len([c for c in done["calls"] if c["collection"] == "tasks"]), 3)
        self.assertTrue(all(t["attempts"] == 2 and t["result"] is None for t in done["tasks"].values()))
        self.assertTrue(all(t["state"] == "interrupted" for t in done["tasks"].values()))
        self.assertFalse(done["supplements"])

    async def test_B_rejection_does_not_feed_back_to_completed_C(self):
        job = create_fixture(self.store)
        phases = []
        async def invalid_B(messages, **options):
            payload = json.loads(messages[1]["content"])
            answer, model = await self.collector(messages, **options)
            if "owner_fragments" in payload:
                phases.append("C")
                return answer, model
            phases.append("B")
            value = json.loads(answer)
            for result in value["results"]:
                result["task_snapshot_hash"] = "wrong-fixed-hash"
            return json.dumps(value), model
        await run_job(job["id"], store=self.store, collect=invalid_B, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        parent = next(iter(done["registrations"].values()))
        self.assertEqual(phases.count("C"), 1)
        self.assertEqual(parent["state"], "completed")
        self.assertEqual(parent["previous"], registration_fixture())
        self.assertEqual(len(parent["revisions"]), 1)
        self.assertEqual(done["supplements"], {})
        self.assertTrue(all(task["attempts"] <= config.REPORT_AUDIT_MAX_ATTEMPTS for task in done["tasks"].values()))

    async def test_complete_C_material_binding_goes_directly_to_B_without_historical_confirmation(self):
        # C can bind the specified player/question without proving A's prior
        # internal source use. Complete material does not require an A round.
        body = BODY.replace("R2玩家认可玩法。", "R2玩家不认可玩法。")
        version = {"report_md": body, "input_snapshot": frozen_fixture(), "version": 1}
        prompts = {"registration": "C登记", "supplement": "A独立补充", "verifier": "B核验"}
        job = create_job(version, history_id="synthetic", login=None, prompts=prompts,
                         writer_state={"draft": body, "calls": []}, store=self.store)
        phases, delivered = [], []
        async def complete_binding(messages, **options):
            payload = json.loads(messages[1]["content"])
            if "supplement_id" in payload:
                self.fail("材料完整时不应请A确认历史实际用据")
            if "owner_fragments" in payload:
                phases.append("C")
                value = registration_fixture(body)
                for item in value["items"]:
                    refs = item["required_source_refs"][:]
                    for citation in item["original_citations"]:
                        citation["source_refs"] = []
                    item["report_internal_links"] = [{"fragment_ids": item["fragment_ids"],
                        "source_refs": refs, "relationship": "C按玩家与题目登记关联，不确认A历史实际用据"}]
                return json.dumps(value, ensure_ascii=False), options["models"][0]
            phases.append("B")
            delivered.extend(deepcopy(payload["tasks"]))
            raw, model = await self.collector(messages, **options)
            result = json.loads(raw)
            by_id = {task["task_id"]: task for task in payload["tasks"]}
            for row in result["results"]:
                if "R2玩家不认可" in by_id[row["task_id"]]["original"]:
                    row.update(verdict="issue", risk="high", reason="合成返回：原回答认可玩法，报告却写成不认可")
            return json.dumps(result, ensure_ascii=False), model
        await run_job(job["id"], store=self.store, collect=self.observed_success(complete_binding), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(phases, ["C", "B"])
        self.assertEqual(done["supplements"], {})
        self.assertEqual(done["state"], "ended")
        self.assertEqual(done["body"], body)
        self.assertEqual(len(delivered), 2)
        self.assertTrue(all(task["historical_usage_verified"] is False for task in delivered))
        self.assertTrue(all(task["audit_mode"] == "bounded_material_support" for task in delivered))
        self.assertTrue(all(any(record["provenance"] == "report_internal_link" for record in task["source_records"])
                            for task in delivered))
        self.assertTrue(any(task["result"]["verdict"] == "issue" for task in done["tasks"].values()))
        self.assertTrue(all(not item.get("a_supplements") for item in done["items"].values()))
        async def no_repeat(*args, **kwargs):
            self.fail("恢复不得重跑已完成项或另问A")
        await run_job(job["id"], store=self.store, collect=self.observed_success(no_repeat), get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(job["id"])["calls"], done["calls"])

    async def test_incomplete_python_comparison_does_not_become_overall_complete(self):
        job = create_fixture(self.store)
        self.store.mutate(job["id"], lambda row: row["comparison_validation"].update(status="failed", error="合成：比较依据未完整保存"))
        await run_job(job["id"], store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "partial")
        self.assertFalse(job_view(done)["comparison_complete"])
        self.assertTrue(all(task["state"] == "completed" for task in done["tasks"].values()))
        self.assertIn("量表比较", done["reason"])

    async def test_explicit_question_definitions_go_C_to_B_and_completed_recovery_does_not_repeat(self):
        from tests.test_report_audit_target_contracts import question_definition_fixture
        body, packet, raw = question_definition_fixture()
        frozen = {"report_engine": "postwrite-v1", "postwrite_packet": packet, "packet_fingerprint": fingerprint(packet)}
        job = create_job({"report_md": body, "input_snapshot": frozen, "version": 1},
                         history_id="question-definitions", login=None,
                         prompts={"registration": "C登记", "supplement": "A独立补充", "verifier": "B核验"},
                         writer_state={"draft": body, "calls": []}, store=self.store)
        phases = []

        async def collect(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertNotIn("supplement_id", payload)
            if "owner_fragments" in payload:
                phases.append("C")
                self.assertIn("metadata/question/1", {u["ref"] for u in payload["source_units"]})
                return json.dumps(raw, ensure_ascii=False), options["models"][0]
            phases.append("B")
            self.assertEqual(payload["tasks"][0]["allowed_source_refs"], ["metadata/question/1"])
            return await self.collector(messages, **options)

        await run_job(job["id"], store=self.store, collect=self.observed_success(collect), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(phases, ["C", "B"])
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(done["body"], body)
        self.assertEqual(done["frozen"], frozen)
        self.assertFalse(done["supplements"])

        async def no_repeat(*args, **kwargs):
            self.fail("已完成题目定义核验不得重跑")
        await run_job(job["id"], store=self.store, collect=self.observed_success(no_repeat), get_key=lambda login: "synthetic-key")
        recovered = self.store.read(job["id"])
        self.assertEqual(recovered["calls"], done["calls"])
        self.assertEqual(recovered["tasks"], done["tasks"])

    async def test_frozen_statistics_go_directly_to_B_and_completed_recovery_never_calls_again(self):
        packet = metadata_packet_fixture()
        frozen = {"report_engine": "postwrite-v1", "postwrite_packet": packet, "packet_fingerprint": fingerprint(packet)}
        before = deepcopy(frozen)
        version = {"report_md": METADATA_BODY, "input_snapshot": frozen, "version": 1}
        prompts = {"registration": "C登记", "supplement": "A独立补充", "verifier": "B核验"}
        job = create_job(version, history_id="metadata", login=None, prompts=prompts,
                         writer_state={"draft": METADATA_BODY, "calls": []}, store=self.store)
        phases, delivered = [], []

        async def collect(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertNotIn("supplement_id", payload, "完整统计材料不得制造A补充")
            if "owner_fragments" not in payload:
                phases.append("B")
                delivered.extend(deepcopy(payload["tasks"]))
                return await self.collector(messages, **options)
            phases.append("C")
            from app.services.report_audit_registration import registration_sources, decode_registration_sources
            self.assertEqual(decode_registration_sources(payload), registration_sources(packet))
            self.assertEqual([unit["ref"] for unit in decode_registration_sources(payload)
                              if unit.get("kind") == "statistics_metadata"], [STATISTICS_METADATA_REF])
            identifier = uuid.uuid4().hex
            await options["on_attempt_event"]({"status": "started", "call_id": identifier,"protocol":"messages"})
            await options["on_attempt_event"]({"status": "completed", "call_id": identifier,"protocol":"messages",
                "finish_reason": "end_turn", "usage_complete": True,
                "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}})
            return json.dumps(metadata_registration_fixture(), ensure_ascii=False), options["models"][0]

        await run_job(job["id"], store=self.store, collect=self.observed_success(collect), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(phases, ["C", "B"])
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(done["supplements"], {})
        self.assertEqual((done["body"], done["body_hash"]), (METADATA_BODY, fingerprint(METADATA_BODY)))
        self.assertEqual(done["frozen"], before)
        self.assertEqual(frozen, before)
        self.assertEqual(delivered[0]["allowed_source_refs"], [STATISTICS_METADATA_REF])
        self.assertEqual(job_view(done)["items"][0]["sources"][0]["kind"], "statistics_metadata")
        self.assertTrue(any("已有冻结统计说明已关联" in row["message"] for row in done["events"]))
        tasks = deepcopy(done["tasks"])

        async def no_repeat(*args, **kwargs):
            self.fail("恢复不得重新登记、补材料或重跑已完成B")
        await run_job(job["id"], store=self.store, collect=self.observed_success(no_repeat), get_key=lambda login: "synthetic-key")
        recovered = self.store.read(job["id"])
        self.assertEqual(recovered["tasks"], tasks)
        self.assertEqual(recovered["calls"], done["calls"])

    async def test_new_registration_parents_obey_both_calibrated_owner_limit_and_capacity(self):
        configured = json.loads(capabilities())
        configured["registration"]["max_owner_fragments"] = 2
        body = "# 合成报告\n\n" + "\n\n".join(f"R2玩家第{number}项完整背景。" for number in range(6))
        frozen = frozen_fixture()
        version = {"report_md": body, "input_snapshot": frozen, "version": 1}
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(configured)):
            job = create_job(version, history_id="bounded", login=None,
                prompts={"registration": "C登记", "supplement": "A独立补充", "verifier": "B核验"},
                writer_state={"draft": body, "calls": []}, store=self.store)
        parents = list(job["registrations"].values())
        self.assertEqual([len(parent["owner_ids"]) for parent in parents], [2, 2, 2, 1])
        self.assertEqual([key for parent in parents for key in parent["owner_ids"]], [row["id"] for row in fragments(body)])
        self.assertEqual(job["routes"]["registration"]["max_owner_fragments"], 2)
        self.assertTrue(all(parent["cycle_attempts"] == parent["attempts"] == 0 for parent in parents))
        self.assertEqual(job["frozen"], frozen)
        self.assertEqual(job["body"], body)
        with self.assertRaisesRegex(ValueError, "不得修改"):
            _mutate(self.store, job["id"], lambda row: row["routes"]["registration"].update(max_owner_fragments=20))

    async def test_uncalibrated_registration_blocks_without_hiding_body_or_calling_A(self):
        configured = json.loads(capabilities())
        configured["registration"].pop("max_owner_fragments")
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(configured)):
            job = create_fixture(self.store)
            async def no_call(*args, **kwargs):
                self.fail("未校准的登记不得发送真实或补充请求")
            await run_job(job["id"], store=self.store, collect=no_call, get_key=lambda login: "synthetic-key")
        saved = self.store.read(job["id"])
        self.assertEqual(saved["state"], "blocked")
        self.assertIn("主负责范围上限尚未校准", saved["reason"])
        self.assertEqual(saved["body"], BODY)
        self.assertEqual(saved["calls"], [])
        self.assertEqual(saved["tasks"], {})

    async def _legacy_C_complete_with_one_fixed_B_remaining(self):
        job = create_fixture(self.store)
        async def partial_B(messages, **options):
            response, model = await self.collector(messages, **options)
            value = json.loads(response)
            if "results" in value:
                value["results"] = value["results"][:1] if len(value["results"]) > 1 else []
            return json.dumps(value, ensure_ascii=False), model
        await run_job(job["id"], store=self.store, collect=partial_B, get_key=lambda login: "synthetic-key")
        saved = self.store.read(job["id"])
        self.assertEqual(saved["state"], "partial")
        self.assertTrue(all(row["state"] == "completed" for row in saved["registrations"].values()))
        self.assertEqual(sorted(row["state"] for row in saved["tasks"].values()), ["completed", "interrupted"])
        def legacy_route(row):
            route = row["routes"]["registration"]
            route.pop("max_owner_fragments")
            route.pop("configuration_hash")
            route["configuration_hash"] = fingerprint(route)
            row["stage_contracts"]["registration"] = "old-completed-C-contract"
        self.store.mutate(job["id"], legacy_route)
        return self.store.read(job["id"])

    async def test_only_fixed_B_remaining_resumes_old_C_without_repeating_completed_B(self):
        before = await self._legacy_C_complete_with_one_fixed_B_remaining()
        completed = next(key for key, task in before["tasks"].items() if task["state"] == "completed")
        remaining = next(key for key, task in before["tasks"].items() if task["state"] == "interrupted")
        request = AuditActionRequest(version=1, idempotency_key="old-B-only")
        with patch("app.services.report_audit_jobs.require_background_llm_api_key", return_value="synthetic-key"):
            view = continue_job(before["id"], None, request, store=self.store)
        self.assertEqual(view["status"], "queued")
        queued = self.store.read(before["id"])
        self.assertEqual(queued["routes"], before["routes"])
        self.assertEqual(queued["tasks"][completed], before["tasks"][completed])
        self.assertEqual(queued["tasks"][remaining]["snapshot_hash"], before["tasks"][remaining]["snapshot_hash"])
        sent = []
        async def remaining_B_only(messages, **options):
            payload = json.loads(messages[1]["content"])
            self.assertNotIn("owner_fragments", payload)
            self.assertNotIn("supplement_id", payload)
            sent.extend(task["task_id"] for task in payload["tasks"])
            return await self.collector(messages, **options)
        await run_job(before["id"], store=self.store, collect=remaining_B_only, get_key=lambda login: "synthetic-key")
        done = self.store.read(before["id"])
        self.assertEqual(sent, [remaining])
        self.assertEqual(done["state"], "ended")
        self.assertEqual(done["tasks"][completed], before["tasks"][completed])
        for key in ("body", "body_hash", "frozen", "routes", "prompts", "stage_contracts"):
            self.assertEqual(done[key], before[key])
        for key, task in before["tasks"].items():
            self.assertEqual(done["tasks"][key]["snapshot"], task["snapshot"])
            self.assertEqual(done["tasks"][key]["snapshot_hash"], task["snapshot_hash"])
        async def no_repeat(*args, **kwargs):
            self.fail("完成后的恢复不得重复C/A/B")
        await run_job(before["id"], store=self.store, collect=no_repeat, get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(before["id"])["calls"], done["calls"])

    async def test_only_fixed_B_remaining_accepts_completed_A_without_changing_its_route(self):
        before = await self._legacy_C_complete_with_one_fixed_B_remaining()
        def completed_A(row):
            row["supplements"]["completed-A"] = {"id": "completed-A", "state": "completed",
                "response": {"disclosure_status": "provided"}}
            row["routes"]["supplement"]["calibration_id"] = "old-completed-A-capability"
            row["stage_contracts"]["supplement"] = "old-completed-A-contract"
        self.store.mutate(before["id"], completed_A)
        before = self.store.read(before["id"])
        with patch("app.services.report_audit_jobs.require_background_llm_api_key", return_value="synthetic-key"):
            continue_job(before["id"], None, AuditActionRequest(version=1, idempotency_key="A-also-done"), store=self.store)
        after = self.store.read(before["id"])
        self.assertEqual(after["state"], "queued")
        self.assertEqual(after["routes"], before["routes"])
        self.assertEqual(after["supplements"], before["supplements"])
        self.assertEqual(after["tasks"], {key: {**task, **({"state": "queued", "cycle_attempts": 0, "next_run_at": 0}
            if task["state"] == "interrupted" else {})} for key, task in before["tasks"].items()})

    async def test_only_fixed_B_remaining_still_rejects_changed_B_routes(self):
        before = await self._legacy_C_complete_with_one_fixed_B_remaining()
        for phase in ("meaning", "scope"):
            with self.subTest(phase=phase):
                configured = json.loads(capabilities())
                configured[phase]["output_tokens"] += 1
                with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(configured)), \
                     patch("app.services.report_audit_jobs.require_background_llm_api_key", return_value="synthetic-key"):
                    with self.assertRaisesRegex(ValueError, "当前配置与冻结能力不兼容"):
                        continue_job(before["id"], None, AuditActionRequest(version=1, idempotency_key="changed-" + phase), store=self.store)
                self.assertEqual(self.store.read(before["id"]), before)

    async def test_resume_keeps_C_checks_until_coverage_and_all_parent_states_complete(self):
        before = await self._legacy_C_complete_with_one_fixed_B_remaining()
        for condition in ("missing-coverage", "queued", "interrupted"):
            with self.subTest(condition=condition):
                def upstream_pending(row):
                    row.clear()
                    row.update(deepcopy(before))
                    if condition == "missing-coverage":
                        row["coverage"].pop(next(iter(row["coverage"])))
                    else:
                        next(iter(row["registrations"].values()))["state"] = condition
                self.store.mutate(before["id"], upstream_pending)
                pending = self.store.read(before["id"])
                with patch("app.services.report_audit_jobs.require_background_llm_api_key", return_value="synthetic-key"):
                    with self.assertRaisesRegex(ValueError, "当前配置与冻结能力不兼容"):
                        continue_job(before["id"], None, AuditActionRequest(version=1, idempotency_key=condition), store=self.store)
                self.assertEqual(self.store.read(before["id"]), pending)

    async def test_resume_keeps_A_checks_while_supplement_is_unfinished(self):
        before = await self._legacy_C_complete_with_one_fixed_B_remaining()
        for state in ("queued", "interrupted", "running"):
            with self.subTest(state=state):
                def pending_A(row):
                    row.clear()
                    row.update(deepcopy(before))
                    # Make C compatible so that this control specifically
                    # reaches the unfinished A route check.
                    row["routes"]["registration"] = route_for("registration")
                    row["routes"]["supplement"]["calibration_id"] = "old-pending-A-capability"
                    row["supplements"]["pending-A"] = {"id": "pending-A", "state": state}
                self.store.mutate(before["id"], pending_A)
                pending = self.store.read(before["id"])
                with patch("app.services.report_audit_jobs.require_background_llm_api_key", return_value="synthetic-key"):
                    with self.assertRaisesRegex(ValueError, "当前配置与冻结能力不兼容"):
                        continue_job(before["id"], None, AuditActionRequest(version=1, idempotency_key="pending-" + state), store=self.store)
                self.assertEqual(self.store.read(before["id"]), pending)

    def _blocked_account_fixture(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        self.store.mutate(job["id"], lambda row: row.update(state="blocked", stop_requested=True))
        block = {"reason": "合成额度故障", "http_status": 403, "at": "old-fault"}
        account = fingerprint("synthetic-key")
        self.store.create(jobs._SLOTS_ID, {"record_type": "slots", "slots": {}, "waiting": [],
            "account_blocks": {account: block, "other-account": {"reason": "其他账号故障"}}})
        return self.store.read(job["id"]), account, block

    def test_failed_resume_revision_conflict_preserves_account_fault_block(self):
        from app.services import report_audit_jobs as jobs
        before, account, block = self._blocked_account_fixture()
        original = self.store.mutate
        def concurrent_progress(identifier, callback, **options):
            if identifier == before["id"]:
                original(identifier, lambda row: row.update(reason="并发更新"))
            return original(identifier, callback, **options)
        with patch.object(jobs, "require_background_llm_api_key", return_value="synthetic-key"), \
             patch.object(self.store, "mutate", side_effect=concurrent_progress):
            with self.assertRaises(RevisionConflict):
                continue_job(before["id"], None, AuditActionRequest(version=1,
                    expected_revision=before["revision"], idempotency_key="raced-resume"), store=self.store)
        after = self.store.read(before["id"])
        self.assertEqual(after["state"], "blocked")
        self.assertNotIn("raced-resume", after["resume_keys"])
        self.assertEqual(self.store.read(jobs._SLOTS_ID)["account_blocks"][account], block)
        self.assertEqual(after["calls"], [])

    def test_failed_resume_job_save_preserves_account_fault_block(self):
        from app.services import report_audit_jobs as jobs
        before, account, block = self._blocked_account_fixture()
        original = self.store._write
        def save_failure(identifier, value):
            if identifier == before["id"]:
                raise PermissionError("合成任务保存失败")
            return original(identifier, value)
        with patch.object(jobs, "require_background_llm_api_key", return_value="synthetic-key"), \
             patch.object(self.store, "_write", side_effect=save_failure):
            with self.assertRaises(PermissionError):
                continue_job(before["id"], None, AuditActionRequest(version=1,
                    expected_revision=before["revision"], idempotency_key="save-failed-resume"), store=self.store)
        self.assertEqual(self.store.read(before["id"]), before)
        self.assertEqual(self.store.read(jobs._SLOTS_ID)["account_blocks"][account], block)

    def test_successful_resume_clears_only_observed_account_fault(self):
        from app.services import report_audit_jobs as jobs
        before, account, block = self._blocked_account_fixture()
        with patch.object(jobs, "require_background_llm_api_key", return_value="synthetic-key"):
            continue_job(before["id"], None, AuditActionRequest(version=1,
                expected_revision=before["revision"], idempotency_key="saved-resume"), store=self.store)
        after = self.store.read(before["id"])
        self.assertEqual(after["state"], "queued")
        self.assertIn("saved-resume", after["resume_keys"])
        self.assertEqual(self.store.read(jobs._SLOTS_ID)["account_blocks"], {"other-account": {"reason": "其他账号故障"}})
        for field in ("body", "body_hash", "frozen", "tasks", "prompts", "routes", "calls"):
            self.assertEqual(after[field], before[field])

    def test_new_account_fault_during_resume_is_retained_and_job_stays_blocked(self):
        from app.services import report_audit_jobs as jobs
        before, account, block = self._blocked_account_fixture()
        original = self.store.mutate
        newer = {**block, "at": "new-fault", "reason": "恢复期间新故障"}
        injected = []
        def new_fault(identifier, callback, **options):
            result = original(identifier, callback, **options)
            if identifier == before["id"] and result[1] is True and not injected:
                injected.append(True)
                original(jobs._SLOTS_ID, lambda row: row["account_blocks"].update({account: newer}))
            return result
        with patch.object(jobs, "require_background_llm_api_key", return_value="synthetic-key"), \
             patch.object(self.store, "mutate", side_effect=new_fault):
            continue_job(before["id"], None, AuditActionRequest(version=1,
                expected_revision=before["revision"], idempotency_key="newer-fault-resume"), store=self.store)
        after = self.store.read(before["id"])
        self.assertEqual(after["state"], "blocked")
        self.assertTrue(after["stop_requested"])
        self.assertIn("新的故障", after["reason"])
        self.assertEqual(self.store.read(jobs._SLOTS_ID)["account_blocks"][account], newer)
        self.assertEqual(after["calls"], [])

    def test_account_unlock_save_failure_stays_blocked_and_can_resume_later(self):
        from app.services import report_audit_jobs as jobs
        before, account, block = self._blocked_account_fixture()
        original = self.store._write
        def save_failure(identifier, value):
            if identifier == jobs._SLOTS_ID:
                raise PermissionError("合成账号标记保存失败")
            return original(identifier, value)
        with patch.object(jobs, "require_background_llm_api_key", return_value="synthetic-key"), \
             patch.object(self.store, "_write", side_effect=save_failure):
            view = continue_job(before["id"], None, AuditActionRequest(version=1,
                expected_revision=before["revision"], idempotency_key="unlock-failed-resume"), store=self.store)
        failed = self.store.read(before["id"])
        self.assertEqual(view["status"], "blocked")
        self.assertTrue(failed["stop_requested"])
        self.assertIn("尚未可靠解除", failed["reason"])
        self.assertEqual(self.store.read(jobs._SLOTS_ID)["account_blocks"][account], block)
        self.assertEqual(failed["calls"], [])
        with patch.object(jobs, "require_background_llm_api_key", return_value="synthetic-key"):
            continue_job(before["id"], None, AuditActionRequest(version=1,
                expected_revision=failed["revision"], idempotency_key="unlock-now-saved"), store=self.store)
        self.assertEqual(self.store.read(before["id"])["state"], "queued")
        self.assertNotIn(account, self.store.read(jobs._SLOTS_ID)["account_blocks"])

    async def test_resume_rechecks_upstream_completion_inside_latest_transaction(self):
        from app.services import report_audit_jobs as jobs
        before = await self._legacy_C_complete_with_one_fixed_B_remaining()
        original_mutate = jobs._mutate
        at_transaction = []
        def changed_before_transaction(store, identifier, callback, **options):
            store.mutate(identifier, lambda row: next(iter(row["registrations"].values())).update(state="interrupted"))
            at_transaction.append(store.read(identifier))
            return original_mutate(store, identifier, callback, **options)
        with patch("app.services.report_audit_jobs.require_background_llm_api_key", return_value="synthetic-key"), \
             patch.object(jobs, "_mutate", side_effect=changed_before_transaction):
            with self.assertRaisesRegex(ValueError, "当前配置与冻结能力不兼容"):
                continue_job(before["id"], None, AuditActionRequest(version=1, idempotency_key="latest-state"), store=self.store)
        self.assertEqual(len(at_transaction), 1)
        self.assertEqual(self.store.read(before["id"]), at_transaction[0])

    async def test_terminal_usage_save_failure_is_unknown_not_a_running_request(self):
        job = create_fixture(self.store)
        original = self.store._write
        failed = []
        requests = []
        def reject_terminal_write(identifier, value):
            calls = [call for call in value.get("calls", []) if call.get("collection") == "tasks"]
            if identifier == job["id"] and len(calls) == 2 and not failed:
                pending = calls[-1]
                if pending["state"] == "dispatching" and any(
                        row.get("logical_id") == pending["logical_id"] and row["status"] == "completed"
                        for row in value["ledger"]):
                    failed.append(True)
                    raise PermissionError("合成最终用量保存失败")
            return original(identifier, value)
        async def partial_then_complete(messages, **options):
            requests.append(deepcopy(messages))
            response, model = await self.collector(messages, **options)
            value = json.loads(response)
            if "results" in value and len(value["results"]) > 1:
                value["results"] = value["results"][:1]
            return json.dumps(value, ensure_ascii=False), model
        with patch.object(self.store, "_write", side_effect=reject_terminal_write):
            await run_job(job["id"], store=self.store, collect=partial_then_complete, get_key=lambda _: "synthetic-key")
        final = self.store.read(job["id"])
        self.assertEqual(final["state"], "blocked")
        self.assertEqual(len(requests), 3)
        self.assertEqual(len(failed), 1)
        self.assertEqual(sum(task["state"] == "completed" for task in final["tasks"].values()), 1)
        self.assertEqual(final["ledger"][-1]["status"], "unknown")
        self.assertIsNone(final["ledger"][-1]["usage"])
        usage = summary(final["ledger"], final["calls"])
        self.assertEqual(usage["unknown_usage_requests"], 1)
        self.assertEqual(usage["known_total_tokens"], 240)
        self.assertEqual(usage["phases"]["meaning"]["running_requests"], 0)
        self.assertFalse(usage["phases"]["meaning"]["usage_complete"])
        for field in ("body", "body_hash", "frozen", "prompts", "routes"):
            self.assertEqual(final[field], job[field])

    async def test_stopped_request_without_terminal_event_retains_unknown_not_running(self):
        job = create_fixture(self.store)
        async def no_terminal(messages, **options):
            await options["on_attempt_event"]({"status": "started", "call_id": uuid.uuid4().hex, "protocol": "messages"})
            raise TimeoutError("合成未收到结束事件")
        await run_job(job["id"], store=self.store, collect=no_terminal, get_key=lambda _: "synthetic-key")
        final = self.store.read(job["id"])
        self.assertEqual(len(final["calls"]), 3)
        self.assertTrue(all(row["status"] == "unknown" and row["usage"] is None for row in final["ledger"]))
        usage = summary(final["ledger"], final["calls"])
        self.assertEqual(usage["unknown_usage_requests"], 3)
        self.assertEqual(usage["phases"]["registration"]["running_requests"], 0)
        self.assertFalse(usage["phases"]["registration"]["usage_complete"])

    async def test_network_failure_is_three_real_attempts_not_nine(self):
        job = create_fixture(self.store)
        count = 0
        async def unavailable(messages, **options):
            nonlocal count
            count += 1
            identifier = uuid.uuid4().hex
            await options["on_attempt_event"]({"status": "started", "call_id": identifier})
            await options["on_attempt_event"]({"status": "failed", "call_id": identifier, "error_category": "connect_timeout"})
            raise TimeoutError()
        await run_job(job["id"], store=self.store, collect=unavailable, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(count, 3)
        self.assertEqual(done["state"], "partial")
        self.assertEqual(summary(done["ledger"])["unknown_usage_requests"], 3)
        self.assertEqual(done["body"], BODY)

    async def test_unverifiable_b_does_not_call_c_or_a_again(self):
        job = create_fixture(self.store)
        count = []
        async def with_gap(messages, **options):
            payload = json.loads(messages[1]["content"])
            count.append("C" if "owner_fragments" in payload else "B")
            if "owner_fragments" in payload:
                return await self.collector(messages, **options)
            response = {"results": [{"task_id": task["task_id"], "task_snapshot_hash": task["task_snapshot_hash"],
                "execution_status": "unverifiable", "verdict": None, "risk": None, "reason": "缺关键跨题背景",
                "missing_context": "缺原因回答", "source_refs": [], "precision": task["precision"]} for task in payload["tasks"]]}
            return json.dumps(response), options["models"][0]
        await run_job(job["id"], store=self.store, collect=self.observed_success(with_gap), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(count, ["C", "B"])
        self.assertEqual(job_view(done)["tiers"]["core"]["unverifiable"], 2)

    async def test_partial_valid_batch_only_retries_missing_task(self):
        job = create_fixture(self.store)
        batches = []
        async def partial(messages, **options):
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                return await self.collector(messages, **options)
            batches.append([target["task_id"] for target in payload["tasks"]])
            answer, model = await self.collector(messages, **options)
            result = json.loads(answer)
            if len(batches) == 1:
                result["results"] = result["results"][:1]
            return json.dumps(result), model
        await run_job(job["id"], store=self.store, collect=partial, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended")
        self.assertEqual(len(batches[0]), 2)
        self.assertEqual(len(batches[1]), 1)
        untouched = set(batches[0]) - set(batches[1])
        self.assertEqual(done["tasks"][untouched.pop()]["attempts"], 1)
        self.assertEqual(summary(done["ledger"])["actual_attempts"], 3)

    async def test_truncated_batch_shrinks_without_changing_frozen_tasks(self):
        job = create_fixture(self.store)
        batches, hashes = [], {}
        async def truncated(messages, **options):
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                return await self.collector(messages, **options)
            batches.append([task["task_id"] for task in payload["tasks"]])
            for task in payload["tasks"]:
                self.assertEqual(hashes.setdefault(task["task_id"], task["task_snapshot_hash"]), task["task_snapshot_hash"])
            if len(batches) == 1:
                identifier = uuid.uuid4().hex
                await options["on_attempt_event"]({"status": "started", "call_id": identifier})
                await options["on_attempt_event"]({"status": "completed", "call_id": identifier, "finish_reason": "max_tokens"})
                return '{"results":[', options["models"][0]
            return await self.collector(messages, **options)
        await run_job(job["id"], store=self.store, collect=truncated, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended")
        self.assertEqual([len(batch) for batch in batches], [2, 1, 1])
        self.assertTrue(all(task["attempts"] == 2 for task in done["tasks"].values()))

    async def test_ready_meaning_runs_while_same_item_scope_is_repaired_before_delivery(self):
        job = create_fixture(self.store)
        c_rounds, delivered, meaning_snapshots = 0, [], {}
        meaning_started, pending_when_dispatched = asyncio.Event(), []
        async def independent(messages, **options):
            nonlocal c_rounds
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                c_rounds += 1
                if c_rounds == 2:
                    await asyncio.wait_for(meaning_started.wait(), timeout=1)
                value = registration_fixture()
                item = value["items"][0]
                item["quantity"] = {"question_keys": [] if c_rounds == 1 else ["1"], "mode": "subjective", "count_method": "semantic",
                    "population": "all", "predicate": "认可玩法", "scope_text": "多数", "group": None, "comparison_targets": []}
                if c_rounds == 1:
                    item["gaps"] = [{"gap_id": "scope", "kind": "scope_unclear", "detail": "尚待补题目范围", "fields": ["question_keys"], "blocks": "quantity"}]
                return json.dumps(value, ensure_ascii=False), options["models"][0]
            if payload["tasks"][0]["stage"] == "meaning":
                pending_when_dispatched.append(any(item.get("pending_scope") for item in self.store.read(job["id"])["items"].values()))
                meaning_started.set()
            answer, model = await self.collector(messages, **options)
            value = json.loads(answer)
            for target, result in zip(payload["tasks"], value["results"]):
                delivered.append(target["task_id"])
                if target["stage"] == "scope":
                    result.update(interval=[len(target["players"]), len(target["players"])], comparison_intervals=[])
                else:
                    meaning_snapshots[target["task_id"]] = target["task_snapshot_hash"]
            return json.dumps(value), model
        await run_job(job["id"], store=self.store, collect=self.observed_success(independent), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(c_rounds, 2)
        self.assertIn(True, pending_when_dispatched)
        self.assertEqual(len(delivered), len(set(delivered)))
        self.assertEqual(len(done["tasks"]), 3)
        self.assertTrue(all(task["attempts"] == 1 for task in done["tasks"].values()))
        for key, digest in meaning_snapshots.items():
            self.assertEqual(done["tasks"][key]["snapshot_hash"], digest)
        item = next(item for item in done["items"].values() if item.get("quantity"))
        self.assertFalse(item["pending_scope"])
        self.assertEqual(len(item["frozen_task_ids"]), 2)
        self.assertTrue(item["scope_result"]["complete"])
        with patch("app.services.report_audit_packing.RESULT_FORMAT", "新核验规则"), \
             patch("app.services.report_audit_jobs.aggregate_scope", side_effect=AssertionError("已完成范围不得换规则重算")):
            view = job_view(done)
        self.assertEqual(next(row for row in view["items"] if row["id"] == item["id"])["scope_result"], item["scope_result"])

    async def test_independent_a_disclosure_does_not_rewrite_original_or_rerun_other_item(self):
        job = create_fixture(self.store)
        c_rounds, phases, b_ids = 0, [], []
        async def with_disclosure(messages, **options):
            nonlocal c_rounds
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                c_rounds += 1
                phases.append("C")
                value = registration_fixture()
                first = value["items"][0]
                first["original_citations"][0]["source_refs"] = []
                if c_rounds == 1:
                    first["required_source_refs"] = []
                    first["gaps"] = [{"gap_id": "G1", "kind": "core_source_unclear", "detail": "具体题目来源未明"}]
                return json.dumps(value), options["models"][0]
            if "supplement_id" in payload:
                phases.append("A")
                return json.dumps({"supplement_id": payload["supplement_id"], "disclosure_status": "provided",
                    "source_refs": ["q1/r2"], "relationship": "此原回答对应玩法评价", "known_scope": payload["known_scope"]}), options["models"][0]
            phases.append("B")
            b_ids.extend(target["item_id"] for target in payload["tasks"])
            return await self.collector(messages, **options)
        await run_job(job["id"], store=self.store, collect=self.observed_success(with_disclosure), get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended", done["reason"])
        self.assertEqual(phases.count("A"), 1)
        self.assertEqual(phases.count("C"), 2)
        self.assertEqual(len(b_ids), len(set(b_ids)))
        self.assertLess(phases.index("B"), phases.index("C", 1))
        supplemented = next(item for item in done["items"].values() if item.get("a_supplements"))
        self.assertEqual(supplemented["original_citations"][0]["source_refs"], [])
        self.assertEqual(supplemented["source_records"][-1]["provenance"], "a_posthoc_supplement")
        self.assertEqual(done["body"], BODY)

    async def test_persisted_model_response_is_replayed_without_new_paid_call_after_crash(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        with patch.object(jobs, "bind_results", side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                await run_job(job["id"], store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        interrupted = self.store.read(job["id"])
        self.assertTrue(any(call["state"] == "received" for call in interrupted["calls"]))
        async def forbidden(*args, **kwargs):
            self.fail("已持久化的响应不能再次调用模型")
        with patch.object(jobs, "pack_tasks", side_effect=AssertionError("应先提交已落盘结果，无需重新装批")):
            await run_job(job["id"], store=self.store, collect=forbidden, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended")
        self.assertEqual(summary(done["ledger"])["actual_attempts"], 2)
        self.assertTrue(all(call["state"] == "applied" for call in done["calls"]))

    async def test_received_response_after_rule_change_is_retained_without_reinterpretation_or_paid_retry(self):
        from app.services import report_audit_jobs as jobs
        job = create_fixture(self.store)
        with patch.object(jobs, "bind_results", side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                await run_job(job["id"], store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        before = self.store.read(job["id"])
        async def forbidden(*args, **kwargs):
            self.fail("规则不兼容时不能重试模型")
        with patch("app.services.report_audit_packing.RESULT_FORMAT", "新B规则"):
            await run_job(job["id"], store=self.store, collect=forbidden, get_key=lambda login: "synthetic-key")
        after = self.store.read(job["id"])
        self.assertEqual(after["state"], "partial")
        self.assertEqual(len(after["calls"]), len(before["calls"]))
        received = next(call for call in before["calls"] if call["state"] == "received")
        retained = next(call for call in after["calls"] if call["logical_id"] == received["logical_id"])
        self.assertEqual(retained["response"], received["response"])
        self.assertEqual(retained["state"], "compatibility_blocked")
        self.assertTrue(all(task["snapshot_hash"] == before["tasks"][key]["snapshot_hash"] for key,task in after["tasks"].items()))

    def test_two_processes_cannot_lose_record_updates(self):
        job = create_fixture(self.store)
        context = multiprocessing.get_context("spawn")
        children = [context.Process(target=_increment_record, args=(str(self.store.root), job["id"], 20)) for _ in range(2)]
        for child in children:
            child.start()
        for child in children:
            child.join(20)
            self.assertEqual(child.exitcode, 0)
        self.assertEqual(self.store.read(job["id"])["counter"], 40)

    def test_two_real_processes_only_one_claims_same_job(self):
        job = create_fixture(self.store)
        context = multiprocessing.get_context("spawn")
        output = context.Queue()
        children = [context.Process(target=_claim_record, args=(str(self.store.root), job["id"], output)) for _ in range(2)]
        for child in children:
            child.start()
        results = [output.get(timeout=20) for _ in children]
        for child in children:
            child.join(20)
            self.assertEqual(child.exitcode, 0)
        output.close()
        output.join_thread()
        self.assertEqual(sum(token is not None for token in results), 1)
        self.assertEqual(self.store.read(job["id"])["lease"]["token"], next(token for token in results if token))

    def test_transient_atomic_replace_retries_same_file_without_repeating_work(self):
        import os
        job = create_fixture(self.store)
        original, count, temporary_paths = os.replace, 0, []
        def busy(source, target):
            nonlocal count
            count += 1
            temporary_paths.append(str(source))
            if count < 3:
                raise PermissionError(13, "synthetic sharing conflict")
            return original(source, target)
        with patch("app.storage.report_audit_jobs.os.replace", side_effect=busy):
            updated, _ = self.store.mutate(job["id"], lambda row: row.update(counter=1))
        self.assertEqual(updated["counter"], 1)
        self.assertEqual(len(set(temporary_paths)), 1)
        self.assertEqual(count, 3)
        self.assertEqual(updated["calls"], [])

    def test_lease_fences_old_coordinator_and_reclaims_expired_one(self):
        job = create_fixture(self.store)
        first = claim_job(job["id"], store=self.store, at=10)
        self.assertIsNotNone(first)
        self.assertIsNone(claim_job(job["id"], store=self.store, at=11))
        second = claim_job(job["id"], store=self.store, at=1000)
        self.assertNotEqual(first, second)
        with self.assertRaisesRegex(ValueError, "租约"):
            _mutate(self.store, job["id"], lambda current: current.update(reason="迟到覆盖"), token=first)

    def test_expired_lease_cannot_commit_even_before_another_coordinator_claims(self):
        import time
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        self.store.mutate(job["id"], lambda current: current["lease"].update(expires_at=time.time() - 1))
        with self.assertRaisesRegex(ValueError, "租约"):
            _mutate(self.store, job["id"], lambda current: current.update(reason="过期写入"), token=token)

    async def test_rotating_supplement_ids_cannot_reset_same_parent_attempts(self):
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        calls = 0
        async def unavailable(messages, **options):
            nonlocal calls
            calls += 1
            await options["on_attempt_event"]({"status": "started", "call_id": uuid.uuid4().hex})
            raise TimeoutError()
        for number in range(5):
            key = "rotated-" + str(number)
            _mutate(self.store, job["id"], lambda current: current["supplements"].update({key: {
                "id": key, "stage_parent_id": "same-frozen-problem", "state": "queued", "attempts": 0,
                "cycle_attempts": 0, "next_run_at": 0}}), token=token)
            await _invoke(job["id"], token, "supplements", [key], "supplement", request_messages("规则", {}, "协议"),
                route_for("supplement"), store=self.store, collect=unavailable, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(calls, 3)
        self.assertEqual(done["supplements"]["rotated-4"]["state"], "interrupted")
        self.assertEqual(done["attempt_budgets"]["supplement:same-frozen-problem"]["total_attempts"], 3)

    async def test_quota_failure_stops_other_jobs_using_same_credential(self):
        first = create_fixture(self.store)
        version = {"report_md": BODY, "input_snapshot": frozen_fixture(), "version": 1}
        second = create_job(version, history_id="another-synthetic-report", login=None,
            prompts={"registration": "C", "supplement": "A", "verifier": "B"}, writer_state={"draft": BODY}, store=self.store)
        calls = 0
        async def quota(messages, **options):
            nonlocal calls
            calls += 1
            identifier = uuid.uuid4().hex
            await options["on_attempt_event"]({"status": "started", "call_id": identifier})
            await options["on_attempt_event"]({"status": "failed", "call_id": identifier,
                "http_status": 429, "error_category": "rate_limited", "upstream_error_code": "insufficient_quota"})
            raise RuntimeError("synthetic quota")
        for job in (first, second):
            await run_job(job["id"], store=self.store, collect=quota, get_key=lambda login: "synthetic-key")
        self.assertEqual(calls, 1)
        self.assertEqual(self.store.read(second["id"])["state"], "blocked")
        self.assertIn("额度不足", self.store.read(second["id"])["reason"])

    async def test_refusal_stops_affected_target_without_blocking_same_credential(self):
        job = create_fixture(self.store)
        calls = 0
        async def refusal(messages, **options):
            nonlocal calls
            calls += 1
            actual = uuid.uuid4().hex
            await options["on_attempt_event"]({"status": "started", "call_id": actual, "protocol": "messages"})
            await options["on_attempt_event"]({"status": "failed", "call_id": actual,
                "protocol": "messages", "http_status": 200, "finish_reason": "refusal", "error_category": "refusal",
                "usage_complete": True, "usage": {"input_tokens": 23, "output_tokens": 7, "total_tokens": 30}})
            raise RuntimeError("合成服务拒绝；不是超时、认证或额度故障")
        await run_job(job["id"], store=self.store, collect=refusal, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(calls, 1)
        parent = next(iter(done["registrations"].values()))
        self.assertEqual(parent["state"], "interrupted")
        self.assertIn("refusal", parent["reason"])
        self.assertIn("具体触发原因尚未确认", parent["reason"])
        self.assertEqual(done["calls"][0]["error_category"], "refusal")
        self.assertTrue(any(row.get("usage_complete") and row.get("usage", {}).get("total_tokens") == 30 for row in done["ledger"]))
        other = create_job({"report_md": BODY, "input_snapshot": frozen_fixture(), "version": 1},
            history_id="independent-after-refusal", login=None, prompts=job["prompts"],
            writer_state={"draft": BODY}, store=self.store)
        await run_job(other["id"], store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        self.assertEqual(self.store.read(other["id"])["state"], "ended")

    async def test_B_refusal_preserves_prior_valid_result_and_only_interrupts_missing_task(self):
        job = create_fixture(self.store)
        b_calls = 0
        saved = {}
        async def partial_then_refusal(messages, **options):
            nonlocal b_calls
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                return await self.collector(messages, **options)
            b_calls += 1
            if b_calls == 1:
                text, model = await self.collector(messages, **options)
                result = json.loads(text)["results"][0]
                saved.update(result)
                return json.dumps({"results": [result]}, ensure_ascii=False), model
            actual = uuid.uuid4().hex
            await options["on_attempt_event"]({"status": "started", "call_id": actual, "protocol": "messages"})
            await options["on_attempt_event"]({"status": "failed", "call_id": actual, "protocol": "messages",
                "http_status": 200, "finish_reason": "refusal", "error_category": "refusal"})
            raise RuntimeError("合成B拒绝输出")
        await run_job(job["id"], store=self.store, collect=partial_then_refusal, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(b_calls, 2)
        kept = done["tasks"][saved["task_id"]]
        self.assertEqual(kept["state"], "completed")
        self.assertEqual(kept["attempts"], 1)
        self.assertEqual(kept["result"]["reason"], saved["reason"])
        self.assertTrue(any(t["state"] == "interrupted" and "refusal" in t["reason"] for t in done["tasks"].values()))

    async def test_403_stops_dispatch_without_guessing_key_failure_and_resume_preserves_completed_B(self):
        job = create_fixture(self.store)
        b_calls = 0
        saved = {}

        async def partial_then_forbidden(messages, **options):
            nonlocal b_calls
            payload = json.loads(messages[1]["content"])
            if "owner_fragments" in payload:
                return await self.collector(messages, **options)
            b_calls += 1
            if b_calls == 1:
                text, model = await self.collector(messages, **options)
                result = json.loads(text)["results"][0]
                saved.update(result)
                return json.dumps({"results": [result]}, ensure_ascii=False), model
            actual = uuid.uuid4().hex
            await options["on_attempt_event"]({"status": "started", "call_id": actual, "protocol": "messages"})
            await options["on_attempt_event"]({"status": "failed", "call_id": actual, "protocol": "messages",
                "http_status": 403, "error_category": "authentication_error", "usage_complete": False})
            raise RuntimeError("合成上游403；不能据状态码证明个人凭证失效")

        await run_job(job["id"], store=self.store, collect=partial_then_forbidden, get_key=lambda login: "synthetic-key")
        blocked = self.store.read(job["id"])
        self.assertEqual(b_calls, 2)
        self.assertEqual(blocked["state"], "blocked")
        self.assertIn("HTTP 403", blocked["reason"])
        self.assertIn("具体原因尚未确认", blocked["reason"])
        self.assertNotIn("请检查当前模型凭证", blocked["reason"])
        kept = deepcopy(blocked["tasks"][saved["task_id"]])
        self.assertEqual(kept["state"], "completed")
        self.assertEqual(kept["attempts"], 1)
        other = create_job({"report_md": BODY, "input_snapshot": frozen_fixture(), "version": 1},
            history_id="403-same-credential-still-stops", login=None, prompts=job["prompts"],
            writer_state={"draft": BODY}, store=self.store)
        await run_job(other["id"], store=self.store, collect=partial_then_forbidden, get_key=lambda login: "synthetic-key")
        self.assertEqual(b_calls, 2)
        self.assertEqual(self.store.read(other["id"])["state"], "blocked")
        with patch("app.services.report_audit_jobs.require_background_llm_api_key", return_value="synthetic-key"):
            continue_job(job["id"], None, AuditActionRequest(version=1,
                expected_revision=blocked["revision"], idempotency_key="synthetic-explicit-403-continue"), store=self.store)
        await run_job(job["id"], store=self.store, collect=self.collector, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended")
        self.assertEqual(done["tasks"][saved["task_id"]], kept)
        self.assertEqual(done["body"], BODY)

    async def test_known_429_retains_retry_after_deadline_without_blind_immediate_retry(self):
        job = create_fixture(self.store)
        token = claim_job(job["id"], store=self.store)
        key = next(iter(job["registrations"]))
        calls = 0
        async def limited(messages, **options):
            nonlocal calls
            calls += 1
            actual = uuid.uuid4().hex
            await options["on_attempt_event"]({"status": "started", "call_id": actual})
            await options["on_attempt_event"]({"status": "failed", "call_id": actual, "http_status": 429,
                "error_category": "rate_limited", "upstream_error_code": "rate_limit_exceeded", "retry_after_seconds": 7.5})
            raise RuntimeError("合成限流")
        with patch("app.services.report_audit_jobs._timestamp", return_value=100):
            await _invoke(job["id"], token, "registrations", [key], "registration", request_messages("C", {}, "协议"),
                route_for("registration"), store=self.store, collect=limited, get_key=lambda login: "synthetic-key")
        parent = self.store.read(job["id"])["registrations"][key]
        self.assertEqual(calls, 1)
        self.assertEqual(parent["state"], "waiting_retry")
        self.assertEqual(parent["next_run_at"], 107.5)

    async def test_429_without_transient_evidence_blocks_instead_of_guessing_temporary_limit(self):
        job = create_fixture(self.store)
        calls = 0
        async def unknown_429(messages, **options):
            nonlocal calls
            calls += 1
            actual = uuid.uuid4().hex
            await options["on_attempt_event"]({"status": "started", "call_id": actual})
            await options["on_attempt_event"]({"status": "failed", "call_id": actual, "http_status": 429, "error_category": "rate_limited"})
            raise RuntimeError("合成未分类429")
        await run_job(job["id"], store=self.store, collect=unknown_429, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(calls, 1)
        self.assertEqual(done["state"], "blocked")
        self.assertIn("尚不能确认", done["reason"])

    async def test_credentials_unavailable_pause_before_any_model_attempt(self):
        job = create_fixture(self.store)
        async def forbidden(*args, **kwargs):
            self.fail("凭证失效时不应调用模型")
        def unavailable(login):
            raise HTTPException(428, "合成：个人模型凭据未配置")
        await run_job(job["id"], store=self.store, collect=forbidden, get_key=unavailable)
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "blocked")
        self.assertEqual(done["calls"], [])
        self.assertIn("模型凭证", done["reason"])

    async def test_deleted_or_inaccessible_report_stops_before_new_model_request(self):
        job = create_fixture(self.store)
        async def forbidden(*args, **kwargs):
            self.fail("所属版本已删除时不得新增模型请求")
        with patch("app.services.report_audit_jobs._require_binding", side_effect=HTTPException(404, "原版本已删除")):
            await run_job(job["id"], store=self.store, collect=forbidden, get_key=lambda login: "synthetic-key")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "blocked")
        self.assertEqual(done["calls"], [])

    def test_invalid_identifier_and_other_users_record_are_not_readable(self):
        job = create_fixture(self.store)
        with self.assertRaises(HTTPException) as invalid:
            authorize_job("../../other", None, store=self.store)
        self.assertEqual(invalid.exception.status_code, 400)
        with patch("app.services.feature_access._is_admin", return_value=False):
            with self.assertRaises(HTTPException) as denied:
                authorize_job(job["id"], {"email": "synthetic-other@example.invalid"}, store=self.store)
            self.assertEqual(denied.exception.status_code, 404)
        public = job_view(self.store.read(job["id"]))
        self.assertNotIn("owner_login", public)
        self.assertNotIn("prompts", public)

    def test_read_only_owner_can_view_but_cannot_continue(self):
        job = create_fixture(self.store)
        self.store.mutate(job["id"], lambda row: row.update(state="partial"))
        login = {"email": "readonly@example.invalid"}
        self.store.mutate(job["id"], lambda row: row.update(owner_key="email:readonly@example.invalid"))
        with patch.object(config, "FEISHU_LOGIN_REQUIRED", True), \
             patch("app.services.feature_access._get_user_permission_levels", return_value={"survey": "read"}):
            self.assertEqual(authorize_job(job["id"], login, store=self.store)["id"], job["id"])
            with self.assertRaises(HTTPException) as denied:
                continue_job(job["id"], login, AuditActionRequest(version=1, idempotency_key="retry"), store=self.store)
            self.assertEqual(denied.exception.status_code, 403)

    def test_compare_and_swap_and_frozen_body_reject_stale_write(self):
        job = create_fixture(self.store)
        _mutate(self.store, job["id"], lambda current: current.update(reason="进度更新"))
        with self.assertRaises(RevisionConflict):
            _mutate(self.store, job["id"], lambda current: None, expected_revision=0)
        with self.assertRaisesRegex(ValueError, "不得修改"):
            _mutate(self.store, job["id"], lambda current: current.update(body="替换正文"))
        self.assertEqual(self.store.read(job["id"])["body"], BODY)


class B19JobDurabilityTests(unittest.TestCase):
    def test_F5_job_directory_failure_returns_saved_revision_and_throttles_warnings(self):
        from app.storage import report_audit_jobs as storage
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(directory); key = 'c' * 32
            store.create(key, {'record_type': 'synthetic', 'value': 'old'})
            with patch.object(storage, '_sync_directory', side_effect=OSError('synthetic directory failure')), \
                    patch.object(storage, 'runtime_log', create=True) as logged:
                for index, value in enumerate(('one', 'two', 'three'), 1):
                    saved, result = store.mutate(key, lambda row: row.update(value=value))
                    self.assertEqual(saved, store.read(key))
                    self.assertEqual((saved['value'], saved['revision']), (value, index))
                    self.assertIsNone(result)
                self.assertEqual(logged.call_count, 1)
                self.assertEqual(logged.call_args.args[1], 'warning')
            store.mutate(key, lambda row: row.update(value='healed'))
            with patch.object(storage, '_sync_directory', side_effect=OSError('new directory failure')), \
                    patch.object(storage, 'runtime_log', create=True) as logged:
                store.mutate(key, lambda row: row.update(value='new-episode'))
                self.assertEqual(logged.call_count, 1)
            self.assertEqual(store.read(key)['value'], 'new-episode')

    def test_F5_job_pre_replace_write_flush_fsync_and_replace_failures_keep_old_bytes(self):
        from contextlib import ExitStack
        from app.storage import report_audit_jobs as storage
        original_open = Path.open
        class FlushFailure:
            def __init__(self, handle): self.handle = handle
            def __enter__(self): return self
            def __exit__(self, *args): return self.handle.__exit__(*args)
            def write(self, value): return self.handle.write(value)
            def fileno(self): return self.handle.fileno()
            def flush(self): raise OSError('synthetic flush failure')
        def opened(path, *args, **kwargs):
            handle = original_open(path, *args, **kwargs)
            return FlushFailure(handle) if path.suffix == '.tmp' else handle
        for stage in ('write', 'flush', 'fsync', 'replace'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as directory:
                store = JobStore(directory); key = 'c' * 32
                store.create(key, {'record_type': 'synthetic', 'value': 'old'})
                path = store.path(key); before = path.read_bytes()
                with ExitStack() as changes:
                    if stage == 'write': changes.enter_context(patch.object(storage.json, 'dump', side_effect=OSError('synthetic write failure')))
                    elif stage == 'flush': changes.enter_context(patch.object(Path, 'open', opened))
                    else: changes.enter_context(patch.object(storage.os, stage, side_effect=OSError('synthetic ' + stage + ' failure')))
                    with self.assertRaises(OSError): store.mutate(key, lambda row: row.update(value='new'))
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse(list(Path(directory).glob('*.tmp')))

    def test_B19_job_file_sync_precedes_replace_then_directory_sync(self):
        from app.storage import report_audit_jobs as storage
        order = []
        original_sync, original_replace = storage.os.fsync, storage.os.replace
        def synced(fd):
            if storage.os.fstat(fd).st_size > 1: order.append('file-sync')
            return original_sync(fd)
        def replaced(*args): order.append('replace'); return original_replace(*args)
        with tempfile.TemporaryDirectory() as directory, patch.object(storage.os, 'fsync', side_effect=synced), \
                patch.object(storage.os, 'replace', side_effect=replaced), \
                patch.object(storage, '_sync_directory', side_effect=lambda path: order.append('directory-sync'), create=True):
            store = JobStore(directory)
            result, created = store.create('c' * 32, {'record_type': 'synthetic'})
            self.assertTrue(created)
            self.assertEqual(store.read(result['id'])['record_type'], 'synthetic')
        self.assertEqual(order, ['file-sync', 'replace', 'directory-sync'])

    def test_B19_sync_helpers_skip_windows_and_close_posix_directory_descriptor(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from app.storage import report_audit_jobs, report_postwrite_runs
        for storage in (report_audit_jobs, report_postwrite_runs):
            with self.subTest(storage=storage.__name__):
                helper = getattr(storage, '_sync_directory', None)
                self.assertIsNotNone(helper)
                fake = SimpleNamespace(name='nt', O_RDONLY=0, O_DIRECTORY=65536,
                    open=Mock(return_value=77), fsync=Mock(), close=Mock())
                with patch.object(storage, 'os', fake):
                    helper(Path('synthetic-directory'))
                    fake.open.assert_not_called()
                    fake.name = 'posix'
                    helper(Path('synthetic-directory'))
                    fake.open.assert_called_once_with(str(Path('synthetic-directory')), fake.O_RDONLY | fake.O_DIRECTORY)
                    fake.fsync.assert_called_once_with(77)
                    fake.close.assert_called_once_with(77)
                    fake.fsync.side_effect = OSError('synthetic directory sync failure')
                    with self.assertRaises(OSError): helper(Path('synthetic-directory'))
                    self.assertEqual(fake.close.call_count, 2)


class B17CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def _cycles(self, count, records, *, recover=None, timeout_type=asyncio.TimeoutError):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from app.services import report_audit_jobs as jobs, report_history
        tick, ready = [0], asyncio.Event()
        async def wait(awaitable, timeout):
            tick[0] += 1
            if tick[0] >= count:
                ready.set()
                return await awaitable
            awaitable.close()
            await asyncio.sleep(0)
            raise timeout_type()
        fake_asyncio = SimpleNamespace(Event=asyncio.Event, create_task=asyncio.create_task,
            gather=asyncio.gather, wait_for=wait, TimeoutError=timeout_type,
            get_running_loop=asyncio.get_running_loop, wait=asyncio.wait,
            sleep=asyncio.sleep, CancelledError=asyncio.CancelledError)
        store = unittest.mock.Mock()
        store.records.side_effect = records
        collect = AsyncMock()
        recovery = AsyncMock(side_effect=recover)
        with patch.object(jobs, 'JobStore', return_value=store), patch.object(jobs, '_LIVE', {}), \
                patch.object(jobs, 'asyncio', fake_asyncio), patch.object(jobs, 'run_job', collect), \
                patch.object(jobs, '_timestamp', side_effect=lambda: tick[0] * 1000), \
                patch.object(jobs, 'time', SimpleNamespace(monotonic=lambda: tick[0] * 0.5)), \
                patch.object(jobs, 'runtime_log') as logged, \
                patch.object(report_history, 'recover_pending_target_audits', recovery):
            async with jobs.audit_jobs_lifespan(None):
                await asyncio.wait_for(ready.wait(), timeout=1)
                await asyncio.sleep(0)
        return store, recovery, collect, logged

    async def test_B17_invalid_JSON_and_ValueError_do_not_end_coordinator(self):
        for error in (json.JSONDecodeError('synthetic corruption', '{', 1),
                      ValueError('synthetic invalid record'), RuntimeError('synthetic ordinary exception')):
            with self.subTest(error=type(error).__name__):
                job = {'record_type': 'job', 'state': 'queued', 'id': 'a' * 32, 'lease': {}}
                store, _, dispatched, logged = await self._cycles(3, [error, [], [job]])
                self.assertEqual(store.records.call_count, 3)
                dispatched.assert_awaited_once()
                self.assertEqual(logged.call_count, 1)
                self.assertEqual(logged.call_args.kwargs['error_type'], type(error).__name__)

    async def test_B17_corrupt_file_can_be_repaired_without_restarting_coordinator(self):
        with tempfile.TemporaryDirectory() as directory:
            disk_store = JobStore(directory)
            path = disk_store.path('b' * 32)
            path.write_text('{corrupt synthetic JSON', encoding='utf-8')
            scans = [0]
            healthy = {'record_type': 'job', 'state': 'queued', 'id': 'b' * 32, 'lease': {}}
            def records(**scan_options):
                scans[0] += 1
                if scans[0] == 2:
                    # Repair is test setup, never automatic deletion or rewriting.
                    path.write_text(json.dumps(healthy), encoding='utf-8')
                return disk_store.records(**scan_options)
            store, _, dispatched, logged = await self._cycles(2, records)
            self.assertEqual(store.records.call_count, 2)
            dispatched.assert_awaited_once()
            self.assertEqual(logged.call_args.kwargs['error_type'], 'JSONDecodeError')
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), healthy)

    async def test_B17_recovery_exception_does_not_end_coordinator(self):
        _, recovery, _, logged = await self._cycles(3, [[], []],
            recover=[ValueError('synthetic recovery failure'), None, None])
        self.assertEqual(recovery.await_count, 3)
        self.assertEqual(logged.call_count, 1)

    async def test_B17_continuous_storage_failure_is_throttled_without_slowing_scans(self):
        store, _, dispatched, logged = await self._cycles(250, [OSError('synthetic storage failure')] * 250)
        self.assertEqual(store.records.call_count, 250)
        dispatched.assert_not_awaited()
        self.assertEqual(logged.call_count, 3)  # t=0, 60, 120 seconds, not every 0.5s.

    async def test_B17_asyncio_timeout_compatibility_keeps_loop_alive(self):
        class LegacyAsyncioTimeout(Exception):
            pass
        for timeout_type in (asyncio.TimeoutError, LegacyAsyncioTimeout):
            with self.subTest(timeout=timeout_type.__name__):
                store, _, _, logged = await self._cycles(3, [[], [], []], timeout_type=timeout_type)
                self.assertEqual(store.records.call_count, 3)
                logged.assert_not_called()


class UsageTests(unittest.TestCase):
    def test_overlapping_attempts_have_distinct_active_wall_and_queue_time(self):
        ledger = []
        for key, start, end in (("one", "00:00:00", "00:00:10"), ("two", "00:00:02", "00:00:12")):
            record_event(ledger, "meaning", [key], {"status": "started", "call_id": key,
                "started_at": "2026-10-23T" + start + "+00:00"}, logical_id=key)
            record_event(ledger, "meaning", [key], {"status": "completed", "call_id": key,
                "completed_at": "2026-10-23T" + end + "+00:00", "elapsed_seconds": 10}, logical_id=key)
        result = summary(ledger, [{"logical_id": key, "phase": "meaning", "queue_wait_seconds": 3} for key in ("one", "two")])
        phase = result["phases"]["meaning"]
        self.assertEqual(phase["active_seconds"], 20)
        self.assertEqual(phase["wall_seconds"], 12)
        self.assertEqual(phase["queue_wait_seconds"], 6)
        ledger[1].pop("completed_at")
        self.assertIsNone(summary(ledger)["phases"]["meaning"]["wall_seconds"])

    def test_unobserved_dispatch_is_attributed_to_phase_without_fake_zero_usage(self):
        result = summary([], [{"logical_id": "unknown", "phase": "scope"}])
        self.assertEqual(result["actual_attempts"], 0)
        self.assertEqual(result["unobserved_dispatches"], 1)
        self.assertEqual(result["phases"]["scope"]["unknown_usage_requests"], 1)
        self.assertFalse(result["phases"]["scope"]["usage_complete"])

    def test_unknown_is_distinct_from_zero_and_duplicates_not_double_counted(self):
        ledger = []
        record_event(ledger, "meaning", ["task"], {"status": "started", "call_id": "actual-1"}, logical_id="logical-1")
        record_event(ledger, "meaning", ["task"], {"status": "failed", "call_id": "actual-1", "usage_complete": False}, logical_id="logical-1")
        record_event(ledger, "meaning", ["task"], {"status": "failed", "call_id": "actual-1", "usage_complete": False}, logical_id="logical-1")
        result = summary(ledger)
        self.assertEqual(result["actual_attempts"], 1)
        self.assertEqual(result["unknown_usage_requests"], 1)
        self.assertFalse(result["phases"]["meaning"]["usage_complete"])
