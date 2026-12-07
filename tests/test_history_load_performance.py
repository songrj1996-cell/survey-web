"""Synthetic regression checks for history reads and audit persistence."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import statistics
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx

from app.core import config, security
from app.routers import history as history_router
from app.services import audit, auth, history_service, report_versions
from app.storage import audit_store, history
from tests.test_history_list_version_display import history_entry, version_entry


class HistoryLoadPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.history_file = self.directory / "history.json"
        self.audit_file = self.directory / "audit" / "audit_logs.json"
        self.enterContext(patch.object(history, "HISTORY_FILE", self.history_file))
        self.enterContext(patch.object(audit_store, "AUDIT_LOG_FILE", self.audit_file))
        history.clear_history_cache()
        self.addCleanup(history.clear_history_cache)

    def write_history(self, entries):
        self.history_file.write_text(json.dumps(entries, indent=2), encoding="utf-8")

    def test_cache_reload_commit_and_rollback(self):
        original = [history_entry()]
        self.write_history(original)
        with patch.object(history.json, "load", wraps=json.load) as load:
            cached = history._load_history()
            self.assertIs(history._load_history(), cached)
            self.assertIs(history._load_history_with_report_numbers(), cached)
            self.assertEqual(load.call_count, 1)

            external = [history_entry(title="External replacement")]
            replacement_path = self.history_file.with_suffix(".tmp")
            replacement_path.write_text(json.dumps(external), encoding="utf-8")
            replacement_path.replace(self.history_file)
            self.assertEqual(history._load_history(), external)
            self.assertEqual(load.call_count, 2)
            revision, before_commit = history.get_history_cache_token()

            def update(rows):
                rows[0]["qa_messages"].append({"role": "user", "content": "Committed"})
                rows[0]["legacy_metadata"] = {1: ("one", "two")}
                return rows[0]

            returned = history.mutate_history(update)
            returned["qa_messages"].clear()
            new_revision, committed = history.get_history_cache_token()
            self.assertGreater(new_revision, revision)
            self.assertEqual(before_commit, external)
            self.assertEqual(load.call_count, 3)
            self.assertIs(history._load_history(), committed)
            self.assertEqual(load.call_count, 3)

            bytes_before_failure = self.history_file.read_bytes()
            self.assertNotIn(b"\n  ", bytes_before_failure)
            self.assertEqual(json.loads(bytes_before_failure), committed)

            def fail(rows):
                rows[0]["qa_messages"].clear()
                raise RuntimeError("abort")

            with self.assertRaisesRegex(RuntimeError, "abort"):
                history.mutate_history(fail)
            self.assertEqual(history.get_history_cache_token(), (new_revision, committed))
            self.assertEqual(self.history_file.read_bytes(), bytes_before_failure)
            self.assertIn("Committed", committed[0]["qa_messages"][0]["content"])

    def test_backfill_and_patched_path_use_current_snapshot(self):
        entry = history_entry(report_no="")
        self.write_history([entry])
        with patch.object(history.json, "load", wraps=json.load) as load:
            original = history._load_history()
            numbered = history._load_history_with_report_numbers()
            self.assertEqual(original[0]["report_no"], "")
            self.assertEqual(numbered[0]["report_no"], "R-001")
            self.assertIs(history._load_history_with_report_numbers(), numbered)
            self.assertEqual(load.call_count, 1)
            with patch.object(history, "HISTORY_FILE", self.directory / "other.json"):
                self.assertEqual(history._load_history(), [])
            self.assertEqual(history._load_history(), numbered)
            self.assertEqual(load.call_count, 2)

    def test_list_caches_only_visible_metadata_and_isolates_permissions(self):
        alice = {"email": "alice@example.test"}
        bob = {"email": "bob@example.test"}
        admin = {"email": "admin@example.test"}
        versioned = version_entry(owner_key="email:alice@example.test")
        records = [
            versioned,
            history_entry("legacy", owner_key="email:bob@example.test"),
            history_entry("comment", mode="comment", owner_key="email:alice@example.test"),
            history_entry("interview", mode="interview", owner_key="email:alice@example.test"),
            history_entry("annotation", mode="annotate", owner_key="email:alice@example.test",
                          annotate_completion={"partial": True, "total": 2, "complete": 1, "missing_ids": ["a"]}),
            history_entry("retired", report_style="quick", owner_key="email:alice@example.test"),
        ]
        self.write_history(records)
        levels = {
            alice["email"]: {"survey": "use", "comment": "read", "interview": "use", "annotate": "use"},
            bob["email"]: {"survey": "read"},
            admin["email"]: {"survey": "use"},
        }
        with (
            patch.object(config, "FEISHU_LOGIN_REQUIRED", True),
            patch.object(security, "FEISHU_LOGIN_REQUIRED", True),
            patch.object(security, "FEISHU_ADMIN_EMAILS", [admin["email"]]),
            patch.object(history_service, "_get_user_permission_levels", side_effect=lambda login: levels[login["email"]]),
            patch.object(history_service, "_build_history_list_row", wraps=history_service._build_history_list_row) as build,
        ):
            alice_rows = history_service.get_history_list(alice)
            self.assertEqual([item["id"] for item in alice_rows], ["survey-1", "comment", "interview", "annotation"])
            self.assertEqual([item["can_edit"] for item in alice_rows], [True, False, True, True])
            self.assertEqual(alice_rows[0]["report_versions"], report_versions.report_version_summaries(versioned))
            self.assertEqual(alice_rows[0]["report_duration_seconds"], 12.5)
            alice_rows[0]["report_versions"][1]["rerun_details"]["changed_sections"].clear()
            self.assertTrue(alice_rows[0]["versions"][1]["rerun_details"]["changed_sections"])
            self.assertTrue(alice_rows[0]["version_cards"][1]["rerun_details"]["changed_sections"])
            alice_rows[0]["version_cards"].clear()
            alice_rows[3]["annotate_completion"]["complete"] = 0

            warm_rows = history_service.get_history_list(alice)
            self.assertTrue(warm_rows[0]["version_cards"])
            self.assertTrue(warm_rows[0]["report_versions"][1]["rerun_details"]["changed_sections"])
            self.assertEqual(warm_rows[3]["annotate_completion"]["complete"], 1)
            self.assertEqual(build.call_count, 5)
            self.assertEqual([item["id"] for item in history_service.get_history_list(alice, "comment")], ["comment"])
            self.assertEqual(build.call_count, 5)

            bob_rows = history_service.get_history_list(bob)
            self.assertEqual([(item["id"], item["can_edit"]) for item in bob_rows], [("legacy", False)])
            admin_rows = history_service.get_history_list(admin)
            self.assertEqual(
                [(item["id"], item["can_edit"]) for item in admin_rows], [("survey-1", False), ("legacy", False)]
            )
            self.assertEqual(build.call_count, 6)

            def rename(rows):
                rows[0]["title"] = "Committed title"

            history.mutate_history(rename)
            self.assertEqual(history_service.get_history_list(alice)[0]["title"], "Committed title")

            with patch.object(history_service, "_load_history_with_report_numbers", return_value=(versioned,)):
                self.assertEqual(len(history_service.get_history_list(alice)), 1)
                versioned["report_versions"][0]["report_duration_seconds"] = 39
                self.assertEqual(history_service.get_history_list(alice)[0]["report_duration_seconds"], 39)

    def test_summaries_and_selected_version_never_copy_other_payloads(self):
        class ReadOnlyPayload(dict):
            def __deepcopy__(self, memo):
                raise AssertionError("unexpected large payload copy")

        entry = version_entry()
        newest, oldest = entry["report_versions"]
        newest.update(
            input_snapshot=ReadOnlyPayload(large=[1] * 10000),
            analysis_artifacts=ReadOnlyPayload(large=[2] * 10000),
            report_audit=ReadOnlyPayload(large=[3] * 10000),
            qa_context_md="q" * 100_000,
            report_md="# Version two\n" + "r" * 100_000,
            base_version=None,
        )
        entry["partial_rerun_source"] = ReadOnlyPayload(large=[1] * 10000)
        expected = [
            {"report_mode": "insight", "report_status": "complete", "version": 1, "kind": "initial",
             "base_version": None, "instruction": "", "created_at": entry["created_at"], "title": "Version one"},
            {"report_mode": "insight", "report_status": "complete", "version": 2, "kind": "regenerate",
             "base_version": 1, "instruction": newest["instruction"], "created_at": entry["created_at"],
             "title": "Version two", "rerun_details": newest["rerun_details"]},
        ]
        self.assertEqual(json.dumps(report_versions.report_version_summaries(entry)), json.dumps(expected))
        with (
            patch.object(history_service, "_load_history_with_report_numbers", return_value=[entry]),
            patch.object(config, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(auth, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(security, "FEISHU_LOGIN_REQUIRED", False),
        ):
            self.assertEqual(history_service.get_history_list(None)[0]["report_versions"], expected)
            result = history_service.get_history_entry(entry["id"], None, version=1)
        self.assertEqual(result["report_md"], oldest["report_md"])
        result["input_snapshot"].clear()
        result["qa_messages"].clear()
        self.assertTrue(oldest["input_snapshot"])
        self.assertTrue(oldest["qa_messages"])
        self.assertNotIn("partial_rerun_source", result)

    def test_charts_are_copied_only_for_the_selected_version(self):
        copied = []

        class TrackedCharts(dict):
            def __deepcopy__(self, memo):
                copied.append(self["items"][0]["id"])
                return deepcopy(dict(self), memo)

        entry = version_entry()
        second, first = entry["report_versions"]
        first["report_charts"] = TrackedCharts(items=[{"id": "first", "data": {"values": [10]}}])
        second["report_charts"] = TrackedCharts(items=[{"id": "second", "data": {"values": [20]}}])
        entry["report_charts"] = second["report_charts"]
        entry["report_versions"].append({"version": 3, "kind": "regenerate", "report_md": "# No charts"})

        with (
            patch.object(history_service, "_load_history_with_report_numbers", return_value=[entry]),
            patch.object(config, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(auth, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(security, "FEISHU_LOGIN_REQUIRED", False),
        ):
            summaries = report_versions.report_version_summaries(entry)
            row, = history_service.get_history_list(None)
            self.assertEqual(row["report_versions"], summaries)
            self.assertNotIn("report_charts", row)
            for versions in (summaries, row["versions"], row["version_cards"]):
                for version in versions:
                    self.assertNotIn("report_charts", version)
            self.assertEqual(copied, [])

            first_detail = history_service.get_history_entry(entry["id"], None, version=1)
            self.assertEqual(first_detail["selected_version"], 1)
            self.assertEqual(first_detail["report_charts"], first["report_charts"])
            first_detail["report_charts"]["items"][0]["data"]["values"].clear()
            self.assertEqual(first["report_charts"]["items"][0]["data"]["values"], [10])
            self.assertEqual(copied, ["first"])

            second_detail = history_service.get_history_entry(entry["id"], None, version=2)
            self.assertEqual(second_detail["selected_version"], 2)
            self.assertEqual(second_detail["report_charts"], second["report_charts"])
            self.assertEqual(copied, ["first", "second"])

            third_detail = history_service.get_history_entry(entry["id"], None, version=3)
            self.assertEqual(third_detail["selected_version"], 3)
            self.assertNotIn("report_charts", third_detail)
            self.assertEqual(copied, ["first", "second"])

    def test_unselected_invalid_version_is_still_rejected(self):
        source = version_entry()
        for key, invalid in [
            ("version", "bad"), ("kind", "bad"), ("base_version", "bad"),
            ("qa_messages", {}), ("comparison_validation", []), ("input_snapshot", []),
            ("report_audit", []), ("llm_model_snapshot", []), ("report_llm_usage", []),
        ]:
            with self.subTest(key=key):
                broken = deepcopy(source)
                broken["report_versions"][0][key] = invalid
                with self.assertRaises(ValueError) as baseline:
                    report_versions.normalize_report_versions(broken)
                with self.assertRaises(ValueError) as selected:
                    report_versions.resolve_report_version(broken, version=1)
                self.assertEqual(str(selected.exception), str(baseline.exception))

    def test_detail_and_list_routes_read_history_once_and_wait_for_audit(self):
        entry = version_entry()
        self.write_history([entry])
        app = FastAPI()
        app.include_router(history_router.router)
        with (
            patch.object(config, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(auth, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(security, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(auth, "_current_login", new_callable=AsyncMock, return_value=None),
            patch.object(history, "_load_history_from_disk_unlocked", wraps=history._load_history_from_disk_unlocked) as read,
            TestClient(app) as client,
        ):
            response = client.get("/api/history/survey-1")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["selected_version"], 2)
            self.assertEqual(response.json()["report_md"], "# Version two")
            self.assertEqual(read.call_count, 1)
            self.assertEqual(len(audit_store._load_audit_logs()), 1)

            response = client.get("/api/history/survey-1?version=1")
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual(data["selected_version"], 1)
            self.assertEqual(data["report_md"], "# Version one")
            self.assertEqual(data["qa_messages"], entry["report_versions"][1]["qa_messages"])
            self.assertEqual(data["input_snapshot"], entry["report_versions"][1]["input_snapshot"])
            self.assertEqual(data["report_versions"], report_versions.report_version_summaries(entry))
            self.assertEqual(client.get("/api/history").status_code, 200)
            self.assertEqual(client.get("/api/history/survey-1?version=9").status_code, 404)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(len(audit_store._load_audit_logs()), 3)

    def test_audit_concurrent_append_trim_and_external_invalidation(self):
        self.audit_file.parent.mkdir()
        self.audit_file.write_text('{"logs":[{"id":"legacy"}]}', encoding="utf-8")
        with (
            patch.object(audit_store, "MAX_AUDIT_LOGS", 65),
            patch.object(audit_store.json, "load", wraps=json.load) as load,
            ThreadPoolExecutor(max_workers=8) as pool,
        ):
            list(pool.map(lambda number: audit_store._append_audit_log({"id": number, "metadata": {"items": [1]}}), range(64)))
            cached = audit_store._load_audit_logs()
            self.assertEqual({entry["id"] for entry in cached}, {*range(64), "legacy"})
            self.assertEqual(load.call_count, 1)
            cached[0]["metadata"]["items"].clear()
            cached.clear()
            self.assertEqual(audit_store._load_audit_logs()[0]["metadata"]["items"], [1])
            with patch.object(audit_store, "MAX_AUDIT_LOGS", 2):
                audit_store._append_audit_log({"id": "newest"})
            self.assertEqual(audit_store._load_audit_logs()[0]["id"], "newest")
            self.assertEqual(len(audit_store._load_audit_logs()), 2)
            self.assertNotIn(b"\n  ", self.audit_file.read_bytes())
            self.assertEqual(load.call_count, 1)
            self.audit_file.write_text('[{"id":"external-change"}]', encoding="utf-8")
            self.assertEqual(audit_store._load_audit_logs(), [{"id": "external-change"}])
            self.assertEqual(load.call_count, 2)

    def test_audit_retry_preserves_the_event_after_temporary_file_contention(self):
        replace = audit_store.os.replace
        transient = PermissionError("temporary sharing conflict")
        transient.winerror = 32
        with (
            patch.object(audit_store.os, "replace") as atomic_replace,
            patch.object(audit_store.time, "sleep"),
        ):
            calls = []

            def replace_after_contention(source, target):
                calls.append(target)
                if len(calls) == 1:
                    raise transient
                replace(source, target)

            atomic_replace.side_effect = replace_after_contention
            audit_store._append_audit_log({"id": "kept"})
        self.assertEqual(atomic_replace.call_count, 2)
        self.assertEqual(json.loads(self.audit_file.read_bytes()), [{"id": "kept"}])
        self.assertEqual(list(self.audit_file.parent.iterdir()), [self.audit_file])

    def test_large_synthetic_history_hot_list_under_50_ms(self):
        entries = []
        for index in range(59):
            entry = version_entry()
            entry.update(id=f"synthetic-{index}", row_count=250)
            for version in entry["report_versions"]:
                version["input_snapshot"] = {"rows": [list(range(40)) for _ in range(400)]}
                version["analysis_artifacts"] = {"sections": [{"text": "x" * 3000} for _ in range(25)]}
                version["report_audit"] = {"checks": [{"content": "y" * 1000} for _ in range(20)]}
                version["qa_context_md"] = "context\n" * 4000
            entries.append(entry)
        self.write_history(entries)
        with patch.object(history_service, "_get_user_permission_levels", return_value={"survey": "use"}):
            started = time.perf_counter()
            self.assertEqual(len(history_service.get_history_list(None)), 59)
            cold_ms = (time.perf_counter() - started) * 1000
            samples = []
            with patch.object(history, "_load_history_from_disk_unlocked", side_effect=AssertionError("cold read")):
                for _ in range(30):
                    started = time.perf_counter()
                    self.assertEqual(len(history_service.get_history_list(None)), 59)
                    samples.append((time.perf_counter() - started) * 1000)
        hot_ms = statistics.median(samples)
        print(f"\nSynthetic history: {self.history_file.stat().st_size / 1024**2:.2f} MiB, "
              f"cold {cold_ms:.2f} ms, warm median {hot_ms:.2f} ms, warm max {max(samples):.2f} ms")
        self.assertLess(hot_ms, 50)


class HistoryEventLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_history_read_and_audit_leave_loop_available(self):
        app = FastAPI()
        app.include_router(history_router.router)

        @app.get("/probe")
        async def probe():
            return {"ready": True}

        for blocked, url in (
            ("history read", "/api/history"),
            ("history read", "/api/history/survey-1"),
            ("audit append", "/api/history/survey-1"),
        ):
            with self.subTest(blocked=blocked, url=url), tempfile.TemporaryDirectory() as folder:
                history_file = Path(folder) / "history.json"
                history_file.write_text(json.dumps([version_entry()]), encoding="utf-8")
                audit_file = Path(folder) / "audit_logs.json"
                entered = threading.Event()
                release = threading.Event()
                loop_thread = threading.get_ident()
                threads = []
                target = history if blocked == "history read" else audit
                name = "_load_history_from_disk_unlocked" if blocked == "history read" else "_audit_log_from_login"
                original = getattr(target, name)

                def slow_operation(*args, **kwargs):
                    threads.append(threading.get_ident())
                    entered.set()
                    release.wait(3)
                    return original(*args, **kwargs)

                with (
                    patch.object(history, "HISTORY_FILE", history_file),
                    patch.object(audit_store, "AUDIT_LOG_FILE", audit_file),
                    patch.object(config, "FEISHU_LOGIN_REQUIRED", False),
                    patch.object(auth, "FEISHU_LOGIN_REQUIRED", False),
                    patch.object(security, "FEISHU_LOGIN_REQUIRED", False),
                    patch.object(auth, "_current_login", new_callable=AsyncMock, return_value=None),
                    patch.object(target, name, side_effect=slow_operation),
                ):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated.test") as client:
                        pending = asyncio.create_task(client.get(url))
                        try:
                            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                            response = await asyncio.wait_for(client.get("/probe"), timeout=1)
                            self.assertEqual(response.json(), {"ready": True})
                            self.assertFalse(pending.done())
                            self.assertEqual(len(threads), 1)
                            self.assertNotEqual(threads[0], loop_thread)
                        finally:
                            release.set()
                            response = await pending
                        self.assertEqual(response.status_code, 200, response.text)
                        self.assertTrue(audit_file.exists())
