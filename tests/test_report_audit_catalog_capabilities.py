"""Synthetic catalog admission and frozen-route controls; no upstream calls."""
from copy import deepcopy
import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from scripts.run_report_audit_offline_tests import ensure_offline_environment
ensure_offline_environment()

from app.core import config
from app.schemas.llm_model_catalog_sync import SyncDocument
from app.services import report_audit_capabilities as capacity
from app.services.report_audit_packing import route_for, measure, validate_route_compatibility, CapacityBlocked
from app.services.report_postwrite_inputs import fingerprint
from tests.test_report_audit_target_contracts import capabilities
CATALOG_READER = capacity.catalog_storage.read_document


def catalog_fixture():
    stamp = "2026-11-19T08:00:00+00:00"
    models = {model: {"last_seen_at": stamp, "interface": {"context": {
        "max_input_tokens": 1000000, "max_output_tokens": 128000, "max_tokens": 2048}}}
        for model in {config.LLM_POSTWRITE_MODEL, config.LLM_AUDIT_REGISTRATION_MODEL, config.LLM_AUDIT_VERIFIER_MODEL}}
    return SyncDocument(source_url=config.LLM_MODEL_CATALOG_SYNC_URL,
                        last_success_at=stamp, last_status="success", models=models).model_dump()


def strategy_fixture():
    return {phase: {"protocol": "messages", "output_tokens": 64000 if phase == "registration" else 16000,
                    "margin_tokens": 131072, **({"max_owner_fragments": 20} if phase == "registration" else {})}
            for phase in ("registration", "supplement", "meaning", "scope")}


class CatalogCapacityTests(unittest.TestCase):
    def setUp(self):
        self.document, self.strategies = catalog_fixture(), strategy_fixture()
        for switch in (patch.object(config, "REPORT_AUDIT_CAPACITY_SOURCE", "catalog"),
                       patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(self.strategies)),
                       patch.object(capacity.catalog_storage, "read_document", side_effect=lambda: deepcopy(self.document))):
            switch.start()
            self.addCleanup(switch.stop)

    def entry(self):
        return self.document["models"][config.LLM_AUDIT_VERIFIER_MODEL]

    def test_interface_limits_and_request_budgets_are_separate_and_traceable(self):
        before = deepcopy(self.document)
        for phase, output in (("registration", 64000), ("meaning", 16000), ("supplement", 16000), ("scope", 16000)):
            route = route_for(phase)
            self.assertEqual((route["context_tokens"], route["model_output_tokens"], route["output_tokens"]), (1000000, 128000, output))
            self.assertNotIn("calibration_id", route)
            self.assertEqual(route["capacity_evidence"]["last_success_at"], before["last_success_at"])
            self.assertEqual(route["capacity_evidence"]["source_url_hash"], fingerprint(config.LLM_MODEL_CATALOG_SYNC_URL))
            result = measure([{"role": "user", "content": "合成材料"}], route)
            self.assertEqual(result["method"], "utf8_bytes")
            self.assertEqual(result["capacity_source"], "catalog")
        self.assertEqual(self.document, before)

    def test_missing_or_invalid_interface_limits_do_not_use_max_tokens(self):
        original = deepcopy(self.document)
        for field in ("max_input_tokens", "max_output_tokens"):
            for value in (None, 0):
                with self.subTest(field=field, value=value):
                    self.document = deepcopy(original)
                    self.entry()["interface"]["context"][field] = value
                    self.entry()["interface"]["context"]["max_tokens"] = 99999999
                    with self.assertRaises(CapacityBlocked):
                        route_for("meaning")

    def test_wrong_source_missing_model_and_invalid_timestamps_block(self):
        original = deepcopy(self.document)
        for kind in ("source", "model", "removed", "sync_time", "seen_time"):
            with self.subTest(kind=kind):
                self.document = deepcopy(original)
                if kind == "source": self.document["source_url"] = "https://synthetic.invalid/wrong"
                if kind == "model": self.document["models"].clear()
                if kind == "removed": self.entry()["missing_since"] = self.document["last_success_at"]
                if kind == "sync_time": self.document["last_success_at"] = "2026-11-19T08:00:00"
                if kind == "seen_time": self.entry()["last_seen_at"] = None
                with self.assertRaises(CapacityBlocked): route_for("meaning")

    def test_corrupt_catalog_and_unknown_capacity_source_block(self):
        with patch.object(capacity.catalog_storage, "read_document", side_effect=capacity.catalog_storage.CatalogStorageError("synthetic corrupt")):
            with self.assertRaises(CapacityBlocked): route_for("meaning")
        with patch.object(config, "REPORT_AUDIT_CAPACITY_SOURCE", "unknown"):
            with self.assertRaises(CapacityBlocked): route_for("meaning")

    def test_output_budget_above_interface_and_manual_capacity_fields_block(self):
        for key, value in (("output_tokens", 128001), ("output_tokens", True), ("context_tokens", 2000000),
                           ("calibration_id", "not-a-real-calibration")):
            with self.subTest(key=key):
                values = deepcopy(self.strategies)
                values["meaning"][key] = value
                with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(values)):
                    with self.assertRaises(CapacityBlocked): route_for("meaning")

    def test_refresh_and_capacity_increase_preserve_frozen_route(self):
        frozen = route_for("meaning"); before = deepcopy(frozen)
        self.document["last_success_at"] = self.entry()["last_seen_at"] = "2026-11-19T09:00:00+00:00"
        validate_route_compatibility("meaning", frozen)
        self.entry()["interface"]["context"]["max_input_tokens"] = 2000000
        validate_route_compatibility("meaning", frozen)
        self.assertEqual(frozen, before)
        self.assertEqual(route_for("meaning")["context_tokens"], 2000000)
        with self.assertRaises(CapacityBlocked): measure([{"content": "x" * 900000}], frozen)

    def test_capacity_shrink_checks_complete_request_before_dispatch(self):
        frozen = route_for("meaning"); before = deepcopy(frozen)
        self.entry()["interface"]["context"]["max_input_tokens"] = 500000
        validate_route_compatibility("meaning", frozen, [{"content": "合成小请求"}])
        with self.assertRaises(CapacityBlocked):
            validate_route_compatibility("meaning", frozen, [{"content": "x" * 400000}])
        self.assertEqual(frozen, before)
        self.entry()["interface"]["context"]["max_output_tokens"] = 8000
        with self.assertRaises(CapacityBlocked): validate_route_compatibility("meaning", frozen)

    def test_changed_policy_or_tampered_frozen_evidence_cannot_resume(self):
        frozen = route_for("meaning")
        changed = deepcopy(frozen); changed["context_tokens"] += 1
        with self.assertRaises(CapacityBlocked): validate_route_compatibility("meaning", changed)
        values = deepcopy(self.strategies); values["meaning"]["output_tokens"] = 17000
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(values)):
            with self.assertRaises(CapacityBlocked): validate_route_compatibility("meaning", frozen)

    def test_manual_route_keeps_original_wire_and_strict_compatibility(self):
        configured = json.loads(capabilities())
        with patch.object(config, "REPORT_AUDIT_CAPACITY_SOURCE", "manual"), \
                patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(configured)):
            route = route_for("meaning")
            expected = deepcopy(configured["meaning"]); expected["configuration_hash"] = fingerprint(expected)
            self.assertEqual(route, expected)
            self.assertIn("calibration_id", measure([], route))
            validate_route_compatibility("meaning", route)
            configured["meaning"]["context_tokens"] += 1
            with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(configured)):
                with self.assertRaises(CapacityBlocked): validate_route_compatibility("meaning", route)

    def test_real_storage_reader_uses_only_isolated_catalog_without_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "catalog.json"
            target.write_text(json.dumps(self.document), encoding="utf-8"); before = target.read_bytes()
            with patch.object(config, "LLM_MODEL_CATALOG_SYNC_FILE", str(target)), \
                    patch.object(capacity.catalog_storage, "read_document", new=CATALOG_READER):
                started = time.perf_counter()
                for _ in range(20):
                    self.assertEqual(route_for("meaning")["context_tokens"], 1000000)
                print("catalog local read/admission: 20 iterations, %.6fs" % (time.perf_counter() - started))
            self.assertEqual(target.read_bytes(), before)


class CatalogDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_capacity_shrink_while_queued_blocks_before_actual_collector(self):
        from app.services import report_audit_jobs as jobs
        from app.storage.report_audit_jobs import JobStore
        from tests.test_report_audit_target_contracts import BODY, frozen_fixture
        document = catalog_fixture()
        original_slot = jobs._platform_slot
        async def after_queue(*args, **kwargs):
            ticket = await original_slot(*args, **kwargs)
            for entry in document["models"].values():
                entry["interface"]["context"]["max_input_tokens"] = 500000
            return ticket
        with tempfile.TemporaryDirectory() as folder:
            store = JobStore(Path(folder) / "jobs")
            collector = AsyncMock(side_effect=AssertionError("容量收紧后不得进入模型collector"))
            with patch.object(config, "FEISHU_LOGIN_REQUIRED", False), \
                 patch.object(config, "REPORT_AUDIT_CAPACITY_SOURCE", "catalog"), \
                 patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(strategy_fixture())), \
                 patch.object(capacity.catalog_storage, "read_document", side_effect=lambda: deepcopy(document)), \
                 patch.object(jobs, "_require_binding"), \
                 patch.object(jobs, "_platform_slot", side_effect=after_queue):
                job = jobs.create_job({"version": 1, "report_md": BODY, "input_snapshot": frozen_fixture()},
                    history_id="synthetic-queued-shrink", login=None,
                    prompts={"registration": "x" * 400000, "supplement": "A", "verifier": "B"},
                    writer_state={"draft": BODY, "calls": []}, store=store)
                self.assertEqual(job["state"], "queued")
                await asyncio.wait_for(jobs.run_job(job["id"], store=store, collect=collector,
                    get_key=lambda _: "synthetic-key"), timeout=5)
                final = store.read(job["id"])
                collector.assert_not_awaited()
                self.assertEqual(final["body"], BODY)
                self.assertEqual(final["ledger"], [])
                self.assertNotEqual(final["state"], "ended")
                self.assertEqual(final["routes"], job["routes"])
