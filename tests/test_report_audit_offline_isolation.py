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


def _spawned_isolation_probe(connection):
    guard = ensure_offline_environment()
    from app.core import config
    from app.storage import history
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
                         "outside_write_blocked": blocked,
                         "network_blocked": network_blocked,
                         "locks_exist": (Path(history.DATA_DIR) / "report_history_locks").is_dir()})
    connection.close()
    guard.save_evidence()


class OfflineIsolationTests(unittest.TestCase):
    def test_config_and_all_independent_storage_overrides_are_inside_run(self):
        from app.core import config
        for name in ("DATA_DIR", "HISTORY_FILE", "PROMPTS_FILE", "APP_SETTINGS_FILE",
                     "LLM_MODEL_SETTINGS_FILE", "INTERVIEW_V2_DATA_DIR",
                     "RESEARCH_ASSET_STORAGE_DIR", "GOOGLE_FORMS_SERVICE_ACCOUNT_FILE",
                     "USER_LLM_CREDENTIALS_FILE", "USER_LLM_USAGE_FILE"):
            with self.subTest(name=name):
                self.assertTrue(Path(getattr(config, name)).resolve().is_relative_to(GUARD.root))
        self.assertEqual(os.environ[ROOT_ENV], str(GUARD.root))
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
        with GUARD.expected_block(), self.assertRaises(OfflineViolation):
            with httpx.Client(trust_env=False) as client:
                client.get("https://offline.invalid/")
        with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"fake": True}))) as client:
            self.assertEqual(client.get("https://offline.invalid/").json(), {"fake": True})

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
        with GUARD.expected_block(), self.assertRaises(OfflineViolation):
            async with httpx.AsyncClient(trust_env=False) as client:
                await client.get("https://offline.invalid/")
