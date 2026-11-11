"""B21: prove whole-process isolation and fail-closed negative controls."""
import asyncio
import json
import multiprocessing
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

from scripts.run_report_audit_offline_tests import (
    OfflineViolation, REPO, ROOT_ENV, ensure_offline_environment,
)

GUARD = ensure_offline_environment()
RUNNER = REPO / "scripts" / "run_report_audit_offline_tests.py"
_NEGATIVE_PROBE_RECEIPTS = {}


def _negative_probe(name):
    child = subprocess.run([sys.executable, "-B", str(RUNNER), "--probe", name],
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
    if child.returncode != 1:
        raise AssertionError(f"negative probe must fail: {child.returncode}: {child.stderr}")
    result = json.loads(child.stdout)
    if result.get("tests_run") != 1 or result.get("errors") != 1:
        raise AssertionError("negative probe did not fail its real access unittest")
    _NEGATIVE_PROBE_RECEIPTS[name] = result
    return result


def _spawned_isolation_probe(connection):
    guard = ensure_offline_environment()
    from app.core import config
    from app.storage import history, sessions
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "history.json"
        history.HISTORY_FILE = str(target)
        history._save_history([{"id": "synthetic-child"}])
        with guard.expected_block():
            try:
                (REPO / "outside-child-synthetic.txt").write_text("blocked", encoding="utf-8")
            except OfflineViolation:
                blocked = True
            else:
                blocked = False
        with socket.socket() as sock, guard.expected_block():
            try:
                sock.connect(("192.0.2.1", 443))
            except OfflineViolation:
                network_blocked = True
            else:
                network_blocked = False
        connection.send({"data_dir": str(config.DATA_DIR), "temp_dir": folder,
                         "sessions_dir": str(sessions._SESSION_DIR),
                         "outside_write_blocked": blocked,
                         "network_blocked": network_blocked,
                         "locks_exist": (Path(history.DATA_DIR) / "report_history_locks").is_dir()})
    connection.close()
    guard.save_evidence()


class OfflineIsolationTests(unittest.TestCase):
    def test_config_and_all_independent_storage_overrides_are_inside_run(self):
        from app.core import config
        from app.storage import sessions
        for name in ("DATA_DIR", "HISTORY_FILE", "PROMPTS_FILE", "APP_SETTINGS_FILE",
                     "LLM_MODEL_SETTINGS_FILE", "INTERVIEW_V2_DATA_DIR",
                     "RESEARCH_ASSET_STORAGE_DIR", "GOOGLE_FORMS_SERVICE_ACCOUNT_FILE",
                     "USER_LLM_CREDENTIALS_FILE", "USER_LLM_USAGE_FILE"):
            with self.subTest(name=name):
                self.assertTrue(Path(getattr(config, name)).resolve().is_relative_to(GUARD.root))
        self.assertEqual(os.environ[ROOT_ENV], str(GUARD.root))
        self.assertEqual(sessions._SESSION_DIR, Path(config.DATA_DIR) / "sessions")
        self.assertTrue(sys.dont_write_bytecode)
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(Path(folder).resolve().is_relative_to(GUARD.root))

    def test_cold_import_initializes_prompts_settings_and_locks_only_in_sandbox(self):
        child = subprocess.run([sys.executable, "-B", str(RUNNER), "--probe", "cold-config"],
                               capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(child.returncode, 0, child.stderr)
        value = json.loads(child.stdout)
        self.assertTrue(value["initially_empty"])
        self.assertTrue(Path(value["data_dir"]).is_relative_to(GUARD.root))
        self.assertEqual(value["data_dir"], value["history_dir"])
        self.assertEqual(Path(value["sessions_dir"]), Path(value["data_dir"]) / "sessions")
        self.assertTrue(value["prompts_exist"])
        self.assertTrue(value["settings_exist"])
        self.assertTrue(value["locks_exist"])

    def test_write_mkdir_delete_and_replace_cannot_escape_approved_run(self):
        outside = REPO / "outside-synthetic-never-created.txt"
        self.assertFalse(outside.exists())
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.txt"
            source.write_text("synthetic", encoding="utf-8")
            operations = (
                lambda: outside.write_text("blocked", encoding="utf-8"),
                lambda: outside.mkdir(),
                lambda: outside.unlink(),
                lambda: os.replace(source, outside),
                lambda: os.replace(outside, source),
                lambda: os.truncate(outside, 0),
            )
            for operation in operations:
                with GUARD.expected_block(), self.assertRaises(OfflineViolation):
                    operation()
            self.assertEqual(source.read_text(encoding="utf-8"), "synthetic")
        self.assertFalse(outside.exists())

    def test_prefix_sibling_and_parent_traversal_are_not_inside_root(self):
        for outside in (GUARD.root.parent / (GUARD.root.name + "-sibling") / "x",
                        GUARD.root / ".." / "outside-synthetic.txt"):
            with self.subTest(path=outside), GUARD.expected_block(), self.assertRaises(OfflineViolation):
                outside.write_text("blocked", encoding="utf-8")

    def test_default_http_transports_are_blocked_but_mock_transport_still_works(self):
        import httpx
        result = _negative_probe("http-sync")
        self.assertFalse(result["passed"])
        self.assertEqual(result["real_http_requests"], 1)
        self.assertEqual(result["http_transport_attempts"], {"sync": 1, "async": 0})
        self.assertEqual(result["unexpected_blocks"], 1)
        with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"fake": True}))) as client:
            self.assertEqual(client.get("https://offline.invalid/").json(), {"fake": True})

    def test_F6_real_data_file_read_is_blocked_before_open_and_fails_probe(self):
        result = _negative_probe("real-data-read")
        self.assertFalse(result["passed"])
        self.assertEqual(result["role"], "negative-control")
        self.assertEqual(result["real_data_read_attempts"], 1)
        self.assertEqual(result["unexpected_blocks"], 1)
        self.assertEqual(result["blocks"][0]["event"], "real-data-read")

    def test_F6_real_data_directory_read_is_blocked_before_listing_and_fails_probe(self):
        result = _negative_probe("real-data-list")
        self.assertFalse(result["passed"])
        self.assertEqual(result["real_data_read_attempts"], 1)
        self.assertEqual(result["unexpected_blocks"], 1)
        self.assertEqual(result["blocks"][0]["event"], "real-data-list")

    def test_F6_main_repository_data_is_also_blocked_before_open(self):
        result = _negative_probe("main-data-read")
        self.assertFalse(result["passed"])
        self.assertEqual(result["real_data_read_attempts"], 1)
        target = Path(result["blocks"][0]["target"])
        self.assertEqual(target.parents[1].name, "data")
        self.assertTrue((target.parents[2] / ".git").is_dir())

    def test_F6_real_session_functions_only_read_and_write_redirected_directory(self):
        from app.storage import sessions
        sid = sessions.new_session()
        sessions.save_session(sid, {"synthetic": "isolated-session"})
        self.assertEqual(sessions.get_session(sid)["synthetic"], "isolated-session")
        path = sessions._session_path(sid)
        self.assertTrue(path.resolve().is_relative_to(GUARD.root))
        self.assertIn(str(path.resolve()), GUARD.reads)
        self.assertIn(str(path.resolve()), GUARD.writes)

    def test_F6_protected_data_roots_include_current_and_main_worktree(self):
        roots = set(GUARD.data_roots)
        self.assertIn((REPO / "data").resolve(), roots)
        # Registered worktrees share .git metadata. The guard must not protect
        # only this worktree while allowing reads from another checkout's data.
        git_entry = REPO / ".git"
        git_dir = (REPO / git_entry.read_text(encoding="utf-8").strip()[8:]).resolve() if git_entry.is_file() else git_entry
        if not (git_dir / "commondir").exists():
            self.assertIn((git_dir.parent / "data").resolve(), roots)
            return
        common = (git_dir / (git_dir / "commondir").read_text(encoding="utf-8").strip()).resolve()
        self.assertIn((common.parent / "data").resolve(), roots)

    def test_network_dns_and_unguarded_subprocess_are_blocked(self):
        with GUARD.expected_block(), self.assertRaises(OfflineViolation):
            socket.getaddrinfo("offline.invalid", 443)
        with socket.socket() as sock:
            with GUARD.expected_block(), self.assertRaises(OfflineViolation):
                sock.connect(("192.0.2.1", 443))
        with GUARD.expected_block(), self.assertRaises(OfflineViolation):
            subprocess.run([sys.executable, "-c", "raise SystemExit(0)"], check=True)

    def test_spawned_worker_inherits_config_temp_paths_and_write_guard(self):
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        child = context.Process(target=_spawned_isolation_probe, args=(sender,))
        try:
            child.start()
            sender.close()
            self.assertTrue(receiver.poll(30), "synthetic worker did not return isolation evidence")
            value = receiver.recv()
            child.join(timeout=10)
            self.assertFalse(child.is_alive())
            self.assertEqual(child.exitcode, 0)
            self.assertTrue(Path(value["data_dir"]).is_relative_to(GUARD.root))
            self.assertTrue(Path(value["temp_dir"]).is_relative_to(GUARD.root))
            self.assertTrue(Path(value["sessions_dir"]).is_relative_to(GUARD.root))
            self.assertTrue(value["outside_write_blocked"])
            self.assertTrue(value["network_blocked"])
            self.assertTrue(value["locks_exist"])
        finally:
            if child.is_alive():
                child.terminate()
            child.join(timeout=5)
            receiver.close()
            sender.close()


class AsyncOfflineIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_http_transport_is_blocked_and_asyncio_itself_works(self):
        import httpx
        await asyncio.sleep(0)
        result = _negative_probe("http-async")
        self.assertFalse(result["passed"])
        self.assertEqual(result["real_http_requests"], 1)
        self.assertEqual(result["http_transport_attempts"], {"sync": 0, "async": 1})
        self.assertEqual(result["unexpected_blocks"], 1)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200))) as client:
            self.assertEqual((await client.get("https://offline.invalid/")).status_code, 200)


class ZZEvidenceCompletenessTests(unittest.TestCase):
    def _evidence_fixture(self, folder, *, same_pid=False):
        from copy import deepcopy
        from scripts.run_report_audit_offline_tests import NEGATIVE_PROBES
        # This class follows the isolation controls. Reuse their actual stdout
        # receipts and saved guards: no extra HTTP or data-read probes, and no
        # fabricated successful usage evidence. Only fixture PID metadata may
        # be changed to exercise deterministic process-ID reuse.
        self.assertEqual(set(_NEGATIVE_PROBE_RECEIPTS), set(NEGATIVE_PROBES))
        folder = Path(folder)
        paths = {'guards': {}, 'receipts': {}, 'logs': {}}
        for name in NEGATIVE_PROBES:
            receipt = deepcopy(_NEGATIVE_PROBE_RECEIPTS[name])
            source = GUARD.root / f"guard-{receipt['pid']}-{receipt['execution_id']}.json"
            saved = json.loads(source.read_text(encoding='utf-8'))
            test_log = GUARD.root / f"probe-tests-{receipt['pid']}-{receipt['execution_id']}.log"
            for kind, record in (('guard', saved), ('probe', receipt)):
                if same_pid:
                    record['pid'] = os.getpid()
                target = folder / f"{kind}-{record['pid']}-{record['execution_id']}.json"
                target.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
                paths['guards' if kind == 'guard' else 'receipts'][name] = target
            target = folder / f"probe-tests-{receipt['pid']}-{receipt['execution_id']}.log"
            target.write_bytes(test_log.read_bytes())
            paths['logs'][name] = target
        normal = GUARD.snapshot()
        target = folder / f"guard-{normal['pid']}-{normal['execution_id']}.json"
        target.write_text(json.dumps(normal, ensure_ascii=False), encoding='utf-8')
        return paths

    def test_F6_complete_pairs_with_reused_pid_retain_actual_probe_counts(self):
        from scripts.run_report_audit_offline_tests import inspect_evidence
        with tempfile.TemporaryDirectory() as folder:
            self._evidence_fixture(folder, same_pid=True)
            guards, check = inspect_evidence(folder)
            self.assertTrue(check['passed'], check['errors'])
            self.assertEqual(check['paired_negative_executions'], 5)
            self.assertEqual(len(guards), 6)
            self.assertEqual({row['pid'] for row in guards}, {os.getpid()})
            self.assertEqual(len({row['execution_id'] for row in guards}), 6)
            self.assertEqual(sum(row['real_http_requests'] for row in guards), 2)
            self.assertEqual(sum(row['real_data_read_attempts'] for row in guards), 3)

    def test_F6_missing_or_inconsistent_evidence_cannot_pass(self):
        from scripts.run_report_audit_offline_tests import inspect_evidence
        cases = ('missing_guard', 'missing_receipt', 'missing_probe_log', 'overwritten_role',
                 'counter_mismatch', 'duplicate_receipt', 'corrupt_json')
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as folder:
                paths = self._evidence_fixture(folder)
                self.assertTrue(inspect_evidence(folder)[1]['passed'])
                guard = paths['guards']['http-sync']
                receipt = paths['receipts']['http-sync']
                if case == 'missing_guard':
                    guard.unlink()
                elif case == 'missing_receipt':
                    receipt.unlink()
                elif case == 'missing_probe_log':
                    paths['logs']['http-sync'].unlink()
                elif case == 'corrupt_json':
                    guard.write_text('{broken evidence', encoding='utf-8')
                elif case == 'duplicate_receipt':
                    (Path(folder) / 'probe-duplicate.json').write_bytes(receipt.read_bytes())
                else:
                    value = json.loads(guard.read_text(encoding='utf-8'))
                    if case == 'overwritten_role':
                        value['role'] = 'validation'
                    else:
                        value['real_http_requests'] += 1
                    guard.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
                _, check = inspect_evidence(folder)
                self.assertFalse(check['passed'], case)
                self.assertTrue(check['errors'], case)

    def test_F6_same_pid_guard_instances_preserve_all_evidence(self):
        from scripts.run_report_audit_offline_tests import OfflineGuard
        with tempfile.TemporaryDirectory() as folder:
            first = OfflineGuard(folder, role='negative-control')
            second = OfflineGuard(folder, role='validation')
            # Both are real guard instances in this very process: no mocked
            # PID, file writer or result. A recycled process ID has this same
            # collision mechanism across two process lifetimes.
            first.save_evidence()
            second.save_evidence()
            first.save_evidence()  # Updating one's own snapshot stays bounded.
            records = [json.loads(p.read_text(encoding='utf-8')) for p in Path(folder).glob('guard-*.json')]
            self.assertEqual(len(records), 2, 'same-PID executions must not overwrite each other')
            self.assertEqual({row['pid'] for row in records}, {os.getpid()})
            self.assertEqual({row['role'] for row in records}, {'negative-control', 'validation'})
            self.assertEqual(len({row['execution_id'] for row in records}), 2)
