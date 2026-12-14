"""Offline catalog acceptance. Explicit isolated DATA_DIR and mocked upstream only."""
import asyncio
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import statistics
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
import httpx
from pydantic import ValidationError

from app.core import config, security
from app.core.llm_model_registry import environment_defaults, check_configuration, fingerprint, estimate_candidate_capacity
from app.core.time_utils import BEIJING_TZ
from app.integrations import llm_model_catalog_client as client
from app.routers import admin, settings_api
from app.schemas.llm_model_catalog_sync import ManualPriceRequest, SyncDocument, SyncScheduleRequest
from app.schemas.llm_model_settings import PublishModelSettingsRequest, CheckModelSettingsRequest
from app.services import auth, llm_model_catalog_sync as sync, llm_model_settings as settings
from app.storage import llm_model_catalog_sync as store, llm_model_settings as model_store, sessions


ROOT = Path(__file__).resolve().parents[1]


def upstream(identifier="existing", context=1_000_000, output=128_000, **extra):
    return {"id": identifier, "context": {"max_tokens": 64000, "max_input_tokens": context,
                                         "max_output_tokens": output}, "average_price": 9.949333,
            "health": {"status": "healthy", "calls": 10, "success_rate_pct": 99.5}, **extra}


def configuration():
    result = environment_defaults()
    result["models"] = [{"id": "existing", "name": "已有模型", "efforts": ["default"],
                         "context_tokens": 100_000_000, "max_output_tokens": 128_000,
                         "verified": True, "verification_note": "合成核实依据"}]
    for task in result["tasks"].values():
        task.update(primary={"model": "existing", "reasoning": "default", "max_tokens": 4096},
                    fallbacks=[], timeout_seconds=None, max_http_attempts=None)
    return result


def make_catalog_ui_app():
    """Real settings routes with an in-process mock transport; no external requests."""
    from tests.test_llm_model_settings_routes import make_model_settings_ui_app
    app = make_model_settings_ui_app()
    raw = [upstream(output=32768), upstream("gpt-test", input_capabilities=["image"]),
           upstream("vendor/vision", input_capabilities=["vision"]),
           upstream("retired", deprecated_at="2026-01-01"), upstream("unknown", context=None, output=None)]
    raw += [upstream(f"synthetic-{i:03}") for i in range(95)]
    for item in raw[5:]:
        item["context"]["max_tokens"] = 128000
    original = httpx.AsyncClient
    def handler(request):
        assert request.url.host == "catalog.invalid", "Real upstream forbidden"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        return httpx.Response(200, json={"data": raw})
    async def fetch():
        with patch.object(client.httpx, "AsyncClient", side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw)):
            return await client.fetch_catalog()
    sync.fetch_catalog = fetch
    config.LLM_MODEL_CATALOG_SYNC_URL = "https://catalog.invalid/models?include=context"
    baseline = configuration()
    baseline["tasks"][next(iter(baseline["tasks"]))]["primary"]["max_tokens"] = 65536
    model_store.update_document(lambda _: {"schema_version": 1,
        "current": {"version": 1, "configuration": baseline, "created_at": "2026-01-01T00:00:00+00:00",
                    "actor_name": "合成管理员", "note": "界面合成基线", "restored_from": None}, "history": []})
    return app


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(config.DATA_DIR).resolve()
        self.assertTrue(root.is_relative_to(ROOT / ".test-tmp") or root.is_relative_to(ROOT / ".test-artifacts"),
                        "Tests require explicit isolated DATA_DIR inside worktree")
        self.directory = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        for key, value in {"LLM_MODEL_SETTINGS_FILE": str(self.folder / "models.json"),
                           "LLM_MODEL_CATALOG_SYNC_FILE": str(self.folder / "sync.json"),
                           "LLM_MODEL_CATALOG_SYNC_URL": "https://catalog.invalid/models?include=context"}.items():
            self.stack.enter_context(patch.object(config, key, value))
        self.stack.enter_context(patch.object(sync, "_write_failure", None))
        self.gateway = self.stack.enter_context(patch("app.integrations.llm_client.collect_chat_completion", AsyncMock(side_effect=AssertionError("No model calls"))))
        self.addCleanup(self.gateway.assert_not_called)
        self.cfg = configuration()
        self.seed()

    def seed(self, cfg=None, version=1):
        model_store.update_document(lambda _: {"schema_version": 1, "current": {
            "version": version, "configuration": cfg or self.cfg, "actor_name": "合成管理员", "note": "合成基线",
            "created_at": "2026-01-01T00:00:00+00:00", "restored_from": None}, "history": []})

    async def run_sync(self, rows=None, actor="测试管理员", trigger="manual"):
        parsed = client.parse_catalog({"data": rows or [upstream()]})
        with patch.object(sync, "fetch_catalog", AsyncMock(return_value=parsed)):
            return await sync.synchronize_catalog(actor, trigger)

    async def test_parse_shapes_and_output_policy(self):
        rows = [upstream(), upstream("no-input", context=None), upstream("no-output", output=None),
                upstream("null-price", average_price=None), upstream("embedding", capabilities=[]),
                upstream("gone", deprecated_at="2026-02-01"), {"id": "?bad"}, {}, "bad"]
        parsed, invalid = client.parse_catalog({"data": rows})
        self.assertEqual(parsed["existing"]["context"]["max_output_tokens"], 128000)
        self.assertIsNone(client.capacity_values(parsed["no-output"])[0]["max_output_tokens"])
        result = await self.run_sync(rows)
        self.assertEqual(next(m for m in result["configuration"]["models"] if m["id"] == "existing")["max_output_tokens"], 128000)
        self.assertTrue(result["report"]["max_tokens_mismatch"])
        self.assertGreaterEqual(len(invalid), 3)
        self.assertEqual(len(result["configuration"]["models"]), 6)
        self.assertTrue(next(m for m in result["configuration"]["models"] if m["id"] == "no-output")["verified"])

    async def test_first_override_then_manual_protection_and_equal_applied(self):
        first = await self.run_sync()
        self.assertEqual(first["report"]["updated"][0], {"id": "existing", "field": "context_tokens", "old": 100_000_000, "new": 1_000_000})
        self.assertEqual(first["configuration"]["models"][0]["name"], "已有模型")
        self.assertEqual(first["configuration"]["models"][0]["verification_note"], "合成核实依据")
        cfg = deepcopy(first["configuration"]); cfg["models"][0]["context_tokens"] = 8_000_000
        await settings.publish_model_settings(PublishModelSettingsRequest(expected_revision=first["revision"], configuration=cfg), "人工")
        second = await self.run_sync([upstream(context=2_000_000, output=64000)])
        self.assertEqual(second["configuration"]["models"][0]["context_tokens"], 8_000_000)
        self.assertEqual(second["configuration"]["models"][0]["max_output_tokens"], 64000)
        self.assertEqual(second["report"]["kept_manual"][0]["interface_value"], 2_000_000)
        third = await self.run_sync([upstream(context=8_000_000, output=64000)])
        self.assertEqual(store.read_document()["models"]["existing"]["applied"]["context_tokens"], 8_000_000)
        self.assertEqual(third["version"], second["version"])

    async def test_output_limit_clamps_task_and_preserves_other_settings(self):
        cfg = deepcopy(self.cfg); cfg["tasks"][next(iter(cfg["tasks"]))]["primary"]["max_tokens"] = 65536
        self.seed(cfg)
        result = await self.run_sync([upstream(context=2_000_000, output=32768), upstream("added")])
        self.assertEqual(result["configuration"]["models"][0]["max_output_tokens"], 32768)
        expected = deepcopy(cfg["tasks"])
        expected[next(iter(expected))]["primary"]["max_tokens"] = 32768
        self.assertEqual(result["configuration"]["tasks"], expected)
        self.assertEqual(result["report"]["skipped_by_check"], [])
        self.assertEqual(len(result["report"]["adjusted_tasks"]), 1)
        self.assertEqual(result["report"]["adjusted_tasks"][0]["old_max_tokens"], 65536)
        self.assertEqual(result["report"]["adjusted_tasks"][0]["new_max_tokens"], 32768)
        self.assertIn("调整环节输出长度 1 项", result["history"][0]["note"])
        self.assertEqual(result["report"]["added"], [{"id": "added"}])
        self.assertEqual(store.read_document()["models"]["existing"]["applied"]["context_tokens"], 2_000_000)

    async def test_all_referencing_primary_and_fallback_outputs_adjust_and_snapshot_stays_old(self):
        cfg = deepcopy(self.cfg)
        cfg["models"].append({**deepcopy(cfg["models"][0]), "id": "other", "name": "其他模型"})
        keys = list(cfg["tasks"])
        cfg["tasks"][keys[0]]["primary"]["max_tokens"] = 65536
        cfg["tasks"][keys[1]].update(primary={"model": "other", "reasoning": "default", "max_tokens": 8192},
                                      fallbacks=[{"model": "existing", "reasoning": "default", "max_tokens": 65536}],
                                      timeout_seconds=120, max_http_attempts=3)
        cfg["tasks"][keys[2]]["primary"]["max_tokens"] = 65536
        cfg["tasks"][keys[3]]["primary"] = {"model": "other", "reasoning": "default", "max_tokens": 65536}
        self.seed(cfg)
        old_snapshot = await settings.build_model_snapshot()
        expected = deepcopy(cfg["tasks"])
        expected[keys[0]]["primary"]["max_tokens"] = 32768
        expected[keys[1]]["fallbacks"][0]["max_tokens"] = 32768
        expected[keys[2]]["primary"]["max_tokens"] = 32768
        result = await self.run_sync([upstream(output=32768)])
        self.assertEqual(result["configuration"]["tasks"], expected)
        self.assertEqual(len(result["report"]["adjusted_tasks"]), 3)
        self.assertEqual({a["candidate"] for a in result["report"]["adjusted_tasks"]}, {"主模型", "备用模型 1"})
        self.assertTrue(all(a["task_label"] and a["model"] == "existing" for a in result["report"]["adjusted_tasks"]))
        self.assertEqual(len(result["sync"]["last_report"]["adjusted_tasks"]), 3)
        self.assertEqual(settings.validate_model_snapshot(old_snapshot), old_snapshot)
        self.assertEqual(settings.resume_model_snapshot({"llm_model_snapshot": old_snapshot}), old_snapshot)
        self.assertEqual(old_snapshot["configuration"]["tasks"], cfg["tasks"])

    async def test_kept_manual_output_does_not_adjust_tasks(self):
        state = await self.run_sync()
        cfg = deepcopy(state["configuration"])
        cfg["models"][0]["max_output_tokens"] = 200000
        cfg["tasks"][next(iter(cfg["tasks"]))]["primary"]["max_tokens"] = 65536
        await settings.publish_model_settings(PublishModelSettingsRequest(expected_revision=state["revision"], configuration=cfg), "人工编辑")
        result = await self.run_sync([upstream(output=32768)])
        self.assertEqual(result["configuration"]["models"][0]["max_output_tokens"], 200000)
        self.assertEqual(result["configuration"]["tasks"], cfg["tasks"])
        self.assertEqual(result["report"]["adjusted_tasks"], [])
        self.assertEqual(result["report"]["kept_manual"][0]["field"], "max_output_tokens")

    async def test_reverted_model_and_task_adjustments_retry_without_false_manual_detection(self):
        cfg = deepcopy(self.cfg)
        cfg["tasks"][next(iter(cfg["tasks"]))]["primary"]["max_tokens"] = 65536
        self.seed(cfg)
        actual_check = sync.check_configuration
        def conflict(configuration, baseline):
            result = actual_check(configuration, baseline)
            if next(m for m in configuration["models"] if m["id"] == "existing")["context_tokens"] == 2_000_000:
                result["valid"] = False
                result["errors"].append("合成的其他配置检查冲突")
            return result
        with patch.object(sync, "check_configuration", conflict):
            first = await self.run_sync([upstream(context=2_000_000, output=32768), upstream("added")])
        self.assertEqual(first["configuration"]["models"][0], cfg["models"][0])
        self.assertEqual(first["configuration"]["tasks"], cfg["tasks"])
        self.assertEqual(first["report"]["adjusted_tasks"], [])
        self.assertEqual(first["report"]["skipped_by_check"][0]["id"], "existing")
        self.assertEqual(first["report"]["added"], [{"id": "added"}])
        self.assertIsNone(store.read_document()["models"]["existing"]["applied"]["context_tokens"])
        self.assertIsNone(store.read_document()["models"]["existing"]["applied"]["max_output_tokens"])
        second = await self.run_sync([upstream(context=2_000_000, output=32768), upstream("added")])
        self.assertEqual(second["configuration"]["models"][0]["max_output_tokens"], 32768)
        self.assertEqual(second["report"]["kept_manual"], [])
        self.assertEqual(len(second["report"]["adjusted_tasks"]), 1)
        self.assertEqual(store.read_document()["models"]["existing"]["applied"]["max_output_tokens"], 32768)

    async def test_interface_confirms_missing_capacities_and_new_selection_is_valid(self):
        result = await self.run_sync([upstream(), upstream("no-output", output=None),
                                      upstream("vector", context=None, output=None, capabilities=["embedding"])])
        for identifier, missing in (("no-output", "接口未提供最大输出"), ("vector", "接口未提供上下文/最大输出")):
            definition = next(m for m in result["configuration"]["models"] if m["id"] == identifier)
            self.assertTrue(definition["verified"])
            self.assertIn(missing, definition["verification_note"])
            cfg = deepcopy(result["configuration"])
            cfg["tasks"][next(iter(cfg["tasks"]))]["primary"] = {"model": identifier, "reasoning": "default", "max_tokens": 65536}
            checked = await settings.check_model_settings(CheckModelSettingsRequest(expected_revision=result["revision"], configuration=cfg))
            self.assertTrue(checked["valid"], checked)
        estimate = estimate_candidate_capacity([{"role": "user", "content": "合成内容"}], model="vector", context_tokens=None, output_tokens=65536)
        self.assertEqual(estimate["status"], "unknown")
        self.assertIn("暂时无法估算", estimate["message"])
        self.assertIn("不阻断", estimate["impact"])
        self.assertEqual(result["configuration"]["models"][0]["verification_note"], "合成核实依据")

    async def test_only_interface_returned_models_are_promoted_and_price_placeholder_is_not_interface_confirmed(self):
        cfg = deepcopy(self.cfg)
        cfg["models"].append({**deepcopy(cfg["models"][0]), "id": "manual-only", "verified": False, "verification_note": ""})
        self.seed(cfg)
        await sync.update_manual_price("manual-only", ManualPriceRequest(manual_price=1))
        state = await settings.get_model_settings()
        self.assertFalse(state["sync"]["models"]["manual-only"]["interface_confirmed"])
        result = await self.run_sync()
        self.assertFalse(next(m for m in result["configuration"]["models"] if m["id"] == "manual-only")["verified"])
        self.assertTrue(result["sync"]["models"]["existing"]["interface_confirmed"])

    async def test_existing_unverified_model_is_confirmed_with_missing_capacity_note(self):
        cfg = deepcopy(self.cfg)
        cfg["models"][0].update(verified=False, context_tokens=None, max_output_tokens=None, verification_note="旧的未核实说明")
        self.seed(cfg)
        result = await self.run_sync([upstream(context=None, output=None)])
        model = result["configuration"]["models"][0]
        self.assertTrue(model["verified"])
        self.assertIn("来源：内部模型接口", model["verification_note"])
        self.assertIn("接口未提供上下文/最大输出", model["verification_note"])

    async def test_invalid_low_interface_output_never_clamps_below_token_minimum(self):
        cfg = deepcopy(self.cfg)
        cfg["tasks"][next(iter(cfg["tasks"]))]["primary"]["max_tokens"] = 65536
        self.seed(cfg)
        result = await self.run_sync([upstream(output=100)])
        self.assertEqual(result["configuration"]["models"][0]["max_output_tokens"], 128000)
        self.assertEqual(result["configuration"]["tasks"], cfg["tasks"])
        self.assertEqual(result["report"]["adjusted_tasks"], [])
        self.assertTrue(any("max_output_tokens" in item["reason"] for item in result["report"]["invalid_records"]))

    async def test_invalid_capacity_pair_and_numbers_do_not_corrupt_catalog(self):
        result = await self.run_sync([upstream(context=64000, output=128000),
                                      upstream("bad-values", context=True, output="128000")])
        self.assertEqual(result["configuration"]["models"][0], self.cfg["models"][0])
        self.assertTrue(any("不小于" in r["reason"] for r in result["report"]["invalid_records"]))
        self.assertIsNone(next(m for m in result["configuration"]["models"] if m["id"] == "bad-values")["max_output_tokens"])

    async def test_no_change_history_actor_and_weekly_attribution(self):
        with patch.object(config, "LLM_MODEL_SETTINGS_HISTORY_LIMIT", 2):
            first = await self.run_sync()
            before = Path(config.LLM_MODEL_SETTINGS_FILE).read_bytes()
            second = await self.run_sync()
            self.assertEqual(second["version"], first["version"])
            self.assertEqual(Path(config.LLM_MODEL_SETTINGS_FILE).read_bytes(), before)
            self.assertEqual(second["sync"]["last_status"], "no_change")
            third = await self.run_sync([upstream(context=2_000_000)], "系统同步（每周）", "weekly")
            self.assertEqual(third["version"], first["version"] + 1)
            self.assertEqual(third["history"][0]["actor_name"], "系统同步（每周）")
            self.assertIsNone(third["history"][0]["restored_from"])
            self.assertIn("同步", third["history"][0]["note"])
            self.assertEqual(len(third["history"]), 2)

    async def test_no_change_v0_does_not_create_models_file(self):
        Path(config.LLM_MODEL_SETTINGS_FILE).unlink()
        defaults = environment_defaults()
        for model in defaults["models"]:
            model.update(verified=True, verification_note="合成环境已核实，容量未知")
        with patch.object(settings, "environment_defaults", return_value=defaults):
            state = await settings.get_model_settings()
            identifier = state["configuration"]["models"][0]["id"]
            result = await self.run_sync([upstream(identifier, context=None, output=None)])
        self.assertEqual(result["version"], 0)
        self.assertFalse(Path(config.LLM_MODEL_SETTINGS_FILE).exists())

    async def test_all_types_deprecated_cap_and_missing(self):
        rows = [upstream("image", capabilities=["image"]), upstream("video", capabilities=["video"]),
                upstream("vector", capabilities=["embedding"]), upstream("retired", deprecated_at="2026-01-01")]
        rows += [upstream(f"extra-{i}") for i in range(210)]
        result = await self.run_sync(rows)
        self.assertEqual(len(result["configuration"]["models"]), 200)
        self.assertTrue(result["report"]["skipped_by_check"])
        self.assertTrue(store.read_document()["models"]["existing"]["missing_since"])
        self.assertTrue(any(m["id"] == "retired" for m in result["configuration"]["models"]))
        original_missing = store.read_document()["models"]["existing"]["missing_since"]
        await self.run_sync(rows)
        self.assertEqual(store.read_document()["models"]["existing"]["missing_since"], original_missing)

    async def test_deprecated_in_use_does_not_modify_tasks(self):
        result = await self.run_sync([upstream(deprecated_at="2026-01-01")])
        self.assertEqual(result["configuration"]["tasks"], self.cfg["tasks"])
        self.assertEqual(result["report"]["deprecated_in_use"], [{"id": "existing"}])

    async def test_old_snapshot_validates_and_resumes_after_sync(self):
        snapshot = await settings.build_model_snapshot()
        await self.run_sync()
        self.assertEqual(settings.validate_model_snapshot(snapshot), snapshot)
        self.assertEqual(settings.resume_model_snapshot({"llm_model_snapshot": snapshot}), snapshot)
        async with settings.model_operation_scope(snapshot, resume=True) as recovered:
            self.assertEqual(recovered["version"], 1)
            self.assertEqual(recovered["configuration_sha256"], fingerprint(self.cfg))
        self.assertNotIn("sync", snapshot["configuration"])

    async def test_http_failures_are_bounded_and_unauthenticated(self):
        original = httpx.AsyncClient
        def timeout(request):
            raise httpx.ReadTimeout("secret must not appear", request=request)
        cases = [timeout, lambda r: httpx.Response(503), lambda r: httpx.Response(302, headers={"Location": "https://forbidden.invalid"}),
                 lambda r: httpx.Response(200, content=b"not JSON"), lambda r: httpx.Response(200, json={"data": []}),
                 lambda r: httpx.Response(200, json={"data": {}}), lambda r: httpx.Response(200, content=b"x" * (2*1024*1024+1))]
        await self.run_sync()
        before = Path(config.LLM_MODEL_SETTINGS_FILE).read_bytes()
        models_before = store.read_document()["models"]
        for handler in cases:
            requests = []
            def wrapped(request):
                requests.append(request)
                self.assertNotIn("authorization", request.headers); self.assertNotIn("cookie", request.headers)
                return handler(request)
            with self.subTest(handler=handler), patch.object(client.httpx, "AsyncClient", side_effect=lambda **kw: original(transport=httpx.MockTransport(wrapped), **kw)):
                with self.assertRaises(HTTPException) as error:
                    await sync.synchronize_catalog()
                self.assertEqual(error.exception.status_code, 502)
                self.assertNotIn("secret", error.exception.detail)
                self.assertEqual(len(requests), 1)
                self.assertEqual(Path(config.LLM_MODEL_SETTINGS_FILE).read_bytes(), before)
                self.assertEqual(store.read_document()["last_status"], "failed")
                self.assertEqual(store.read_document()["models"], models_before)

    async def test_manual_automatic_mutex_and_admin_publication_conflict(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def fetch():
            entered.set(); await release.wait()
            return client.parse_catalog({"data": [upstream()]})
        with patch.object(sync, "fetch_catalog", fetch):
            first = asyncio.create_task(sync.synchronize_catalog())
            await entered.wait()
            with self.assertRaises(HTTPException) as error:
                await sync.synchronize_catalog("系统同步（每周）", "weekly")
            self.assertEqual(error.exception.status_code, 409)
            state = await settings.get_model_settings()
            cfg = deepcopy(state["configuration"]); cfg["models"][0]["name"] = "并发人工版本"
            await settings.publish_model_settings(PublishModelSettingsRequest(expected_revision=state["revision"], configuration=cfg), "另一管理员")
            release.set()
            with self.assertRaises(HTTPException) as error:
                await first
            self.assertEqual(error.exception.status_code, 409)
            self.assertEqual((await settings.get_model_settings())["configuration"], cfg)

    async def test_metadata_write_failure_after_publication_recovers_without_new_version(self):
        original = store.update_document
        calls = 0
        def fail_complete(update):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise store.CatalogStorageError("synthetic write failure")
            return original(update)
        with patch.object(store, "update_document", fail_complete):
            with self.assertRaises(HTTPException):
                await self.run_sync()
        self.assertEqual(store.read_document()["last_status"], "failed")
        version = model_store.read_document()["current"]["version"]
        result = await self.run_sync()
        self.assertEqual(result["version"], version)
        self.assertEqual(store.read_document()["models"]["existing"]["applied"]["context_tokens"], 1_000_000)

    async def test_corruption_does_not_break_existing_get_or_overwrite_file(self):
        path = Path(config.LLM_MODEL_CATALOG_SYNC_FILE); path.write_text("{broken", encoding="utf-8")
        state = await settings.get_model_settings()
        self.assertEqual(state["version"], 1)
        self.assertEqual(state["sync"]["models"], {})
        with self.assertRaises(HTTPException):
            await self.run_sync()
        self.assertEqual(path.read_text(), "{broken")

    async def test_metadata_whitelist_and_atomic_failure_preserve_previous(self):
        row = upstream(extra="discard")
        row["context"]["secret"] = "discard"
        await self.run_sync([row])
        value = store.read_document()
        self.assertNotIn("extra", value["models"]["existing"]["interface"])
        self.assertNotIn("secret", value["models"]["existing"]["interface"]["context"])
        before = Path(config.LLM_MODEL_CATALOG_SYNC_FILE).read_bytes()
        with patch.object(store.os, "replace", side_effect=OSError("synthetic")):
            with self.assertRaises(store.CatalogStorageError):
                store.update_document(lambda d: {**d, "last_error": "changed"})
        self.assertEqual(Path(config.LLM_MODEL_CATALOG_SYNC_FILE).read_bytes(), before)
        self.assertEqual(list(self.folder.glob("*.tmp")), [])

    async def test_price_permissions_range_clear_and_slash_model(self):
        await self.run_sync([upstream(), upstream("vendor/model")])
        login = {"email": "admin@example.test", "name": "管理员"}
        with patch.object(security, "FEISHU_ADMIN_EMAILS", {login["email"]}), patch.object(auth, "_current_login", AsyncMock(side_effect=lambda _: login)), patch.object(settings_api, "audit_log", AsyncMock()) as audit:
            app = FastAPI(); app.include_router(settings_api.router)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://isolated.test") as http:
                version = (await http.get("/api/model-settings")).json()["version"]
                url = "/api/model-settings/sync/models/vendor/model/price"
                result = await http.put(url, json={"manual_price": 12.3, "note": "人工说明"})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["sync"]["models"]["vendor/model"]["price"], 12.3)
                self.assertEqual(result.json()["version"], version)
                for price in (-1, 1_000_001, "12", True):
                    self.assertEqual((await http.put(url, json={"manual_price": price})).status_code, 422)
                for price in (float("nan"), float("inf")):
                    with self.assertRaises(ValidationError):
                        ManualPriceRequest(manual_price=price)
                cleared = await http.put(url, json={"manual_price": None})
                self.assertFalse(cleared.json()["sync"]["models"]["vendor/model"]["price_is_manual"])
                self.assertEqual(audit.await_count, 2)
                login = {"email": "member@example.test", "name": "普通成员"}
                self.assertEqual((await http.put(url, json={"manual_price": 1})).status_code, 403)
                self.assertEqual((await http.post("/api/model-settings/sync")).status_code, 403)

    async def test_price_saved_during_fetch_is_not_lost(self):
        async def fetch():
            await sync.update_manual_price("existing", ManualPriceRequest(manual_price=7, note="并发价格"))
            return client.parse_catalog({"data": [upstream()]})
        with patch.object(sync, "fetch_catalog", fetch):
            result = await sync.synchronize_catalog()
        self.assertEqual(result["sync"]["models"]["existing"]["price"], 7)

    async def test_legacy_schedule_falls_back_per_field_without_rewriting_file(self):
        stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        path = Path(config.LLM_MODEL_CATALOG_SYNC_FILE)
        old = json.dumps({"last_attempt_at": stamp.isoformat(), "last_status": "success"})
        path.write_text(old, encoding="utf-8")
        with patch.object(config, "LLM_MODEL_CATALOG_SYNC_ENABLED", True), \
                patch.object(config, "LLM_MODEL_CATALOG_SYNC_INTERVAL_HOURS", 72):
            summary = sync.catalog_sync_status_summary()
            self.assertTrue(summary["enabled"])
            self.assertEqual(summary["source"], "env")
            self.assertEqual(summary["interval_hours"], 72)
            self.assertEqual(summary["next_attempt_at"], (stamp + timedelta(hours=72)).astimezone(BEIJING_TZ).isoformat())
            self.assertEqual(sync.effective_schedule({"schedule": {"enabled": False}}),
                             {"enabled": False, "interval_hours": 72, "source": "ui"})
            self.assertEqual(sync.effective_schedule({"schedule": {"interval_hours": 24}}),
                             {"enabled": True, "interval_hours": 24, "source": "ui"})
        self.assertEqual(path.read_text(encoding="utf-8"), old)

    async def test_schedule_routes_permissions_validation_and_price_summary(self):
        app = FastAPI()
        app.include_router(settings_api.router)
        app.include_router(admin.router)
        login = {"email": "admin@example.test", "name": "测试管理员"}
        original_models = Path(config.LLM_MODEL_SETTINGS_FILE).read_bytes()
        stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        sync_path = Path(config.LLM_MODEL_CATALOG_SYNC_FILE)
        sync_path.write_text(json.dumps({"last_attempt_at": stamp.isoformat(),
                                         "last_success_at": stamp.isoformat(), "last_status": "success"}), encoding="utf-8")
        schedule = {"enabled": True, "interval_hours": 24}
        schedule_url = "/api/model-settings/sync/schedule"
        with patch.object(security, "FEISHU_ADMIN_EMAILS", {login["email"]}), \
                patch.object(auth, "_current_login", AsyncMock(side_effect=lambda _: login)), \
                patch.object(auth, "_get_user_perms", return_value=["platform"]), \
                patch.object(settings_api, "audit_log", AsyncMock()) as audit:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
                for invalid in ({"interval_hours": 5}, {"interval_hours": 8761}, {"interval_hours": "24"},
                                {"interval_hours": True}, {"enabled": 1}, {"extra": True}):
                    self.assertEqual((await http.put(schedule_url, json={**schedule, **invalid})).status_code, 422)
                saved = await http.put(schedule_url, json=schedule)
                self.assertEqual(saved.status_code, 200, saved.text)
                summary = saved.json()
                self.assertEqual(summary["source"], "ui")
                self.assertEqual(summary["next_attempt_at"], (stamp + timedelta(hours=24)).astimezone(BEIJING_TZ).isoformat())
                persisted = store.read_document()["schedule"]
                self.assertEqual(persisted["enabled"], True)
                self.assertEqual(persisted["interval_hours"], 24)
                self.assertEqual(persisted["updated_by"], "测试管理员")
                self.assertIsNotNone(datetime.fromisoformat(persisted["updated_at"]).tzinfo)
                self.assertEqual(Path(config.LLM_MODEL_SETTINGS_FILE).read_bytes(), original_models)
                state = (await http.get("/api/model-settings")).json()
                self.assertEqual(state["version"], 1)
                self.assertEqual({key: state["sync"][key] for key in summary}, summary)
                self.assertEqual((await http.get("/api/app-settings")).json()["model_catalog_sync"], summary)
                overview_url = "/api/admin/llm-cost-overview"
                overview = await http.get(overview_url)
                self.assertEqual(overview.status_code, 200, overview.text)
                self.assertEqual(overview.json()["catalog_sync"], summary)

                sync_path.write_text("{bad json", encoding="utf-8")
                overview = await http.get(overview_url)
                self.assertEqual(overview.status_code, 200, overview.text)
                degraded = overview.json()["catalog_sync"]
                self.assertEqual(degraded["source"], "env")
                self.assertIsNone(degraded["next_attempt_at"])
                self.assertTrue(degraded["last_error"])
                self.assertTrue(degraded["auto_blocked_reason"])
                self.assertEqual((await http.put(schedule_url, json=schedule)).status_code, 503)
                self.assertEqual(sync_path.read_text(encoding="utf-8"), "{bad json")

                login = {"email": "member@example.test", "name": "普通成员"}
                member = await http.get("/api/app-settings")
                self.assertEqual(member.status_code, 200, member.text)
                self.assertNotIn("model_catalog_sync", member.json())
                self.assertEqual((await http.put(schedule_url, json=schedule)).status_code, 403)
        audit.assert_awaited_once()
        self.assertEqual(audit.call_args.args[2], "修改模型自动同步设置")

    async def test_disabled_lifespan_wakes_on_enable_and_stays_quiet_after_disable(self):
        completed = asyncio.Event()
        run_sync = sync.synchronize_catalog

        async def synchronize(*args):
            result = await run_sync(*args)
            completed.set()
            return result

        async def fetch():
            # A schedule save can overlap a fetch. Completion must keep the new schedule.
            await sync.update_sync_schedule(SyncScheduleRequest(enabled=False, interval_hours=72), "测试管理员")
            return client.parse_catalog({"data": [upstream()]})

        with patch.object(config, "LLM_MODEL_CATALOG_SYNC_ENABLED", False), \
                patch.object(sync, "synchronize_catalog", synchronize), \
                patch.object(sync, "fetch_catalog", AsyncMock(side_effect=fetch)) as mocked_fetch:
            async with sync.catalog_sync_lifespan(None):
                await asyncio.sleep(.03)
                mocked_fetch.assert_not_called()
                await sync.update_sync_schedule(SyncScheduleRequest(enabled=True, interval_hours=24), "测试管理员")
                await asyncio.wait_for(completed.wait(), timeout=5)
                await asyncio.sleep(.03)
                mocked_fetch.assert_awaited_once()
                summary = sync.catalog_sync_status_summary()
                self.assertEqual(summary["source"], "ui")
                self.assertFalse(summary["enabled"])
                self.assertEqual(summary["interval_hours"], 72)
                self.assertIsNone(summary["next_attempt_at"])

    async def test_enabling_while_at_v0_keeps_automatic_sync_blocked(self):
        Path(config.LLM_MODEL_SETTINGS_FILE).unlink()
        checked = asyncio.Event()
        with patch.object(config, "LLM_MODEL_CATALOG_SYNC_ENABLED", False), \
                patch.object(sync, "fetch_catalog", AsyncMock()) as fetch, \
                patch.object(sync, "runtime_log", side_effect=lambda *args, **kwargs: checked.set()):
            async with sync.catalog_sync_lifespan(None):
                summary = await sync.update_sync_schedule(SyncScheduleRequest(enabled=True, interval_hours=24), "测试管理员")
                await asyncio.wait_for(checked.wait(), timeout=5)
                self.assertTrue(summary["auto_blocked_reason"])
                self.assertIsNone(summary["next_attempt_at"])
                self.assertIsNone(summary["last_attempt_at"])
                fetch.assert_not_called()

    async def test_restart_respects_persisted_refresh_and_failure_retry(self):
        await self.run_sync()
        await sync.update_sync_schedule(SyncScheduleRequest(enabled=True, interval_hours=24), "测试管理员")
        with patch.object(config, "LLM_MODEL_CATALOG_SYNC_ENABLED", False), \
                patch.object(sync, "fetch_catalog", AsyncMock(side_effect=AssertionError("Must not sync after restart"))) as fetch:
            for _ in range(2):
                async with sync.catalog_sync_lifespan(None):
                    await asyncio.sleep(.03)
            fetch.assert_not_called()
        current = datetime.now(timezone.utc)
        failed = {"last_attempt_at": current.isoformat(), "last_status": "failed", "schedule": {"interval_hours": 24}}
        self.assertEqual(sync.next_attempt(failed), current + timedelta(hours=6))

    async def test_v0_auto_skip_does_not_write_then_manual_initialization_allows_due_weekly_sync(self):
        Path(config.LLM_MODEL_SETTINGS_FILE).unlink()
        stop = asyncio.Event()
        with patch.object(config, "LLM_MODEL_CATALOG_SYNC_ENABLED", True), patch.object(sync, "fetch_catalog", AsyncMock()) as fetch, \
                patch.object(sync, "runtime_log", side_effect=lambda *args, **kwargs: stop.set()) as log:
            await sync._worker(stop, asyncio.Event())
            fetch.assert_not_called()
            self.assertIn("尚未保存模型配置，自动同步已跳过", log.call_args.args[2])
            state = await settings.get_model_settings()
            self.assertTrue(state["sync"]["auto_blocked_reason"])
            self.assertIsNone(state["sync"]["last_attempt_at"])
            self.assertFalse(Path(config.LLM_MODEL_SETTINGS_FILE).exists())
            self.assertFalse(Path(config.LLM_MODEL_CATALOG_SYNC_FILE).exists())
        identifier = state["configuration"]["models"][0]["id"]
        manual = await self.run_sync([upstream(identifier)])
        self.assertEqual(manual["version"], 1)
        self.assertEqual(manual["sync"]["auto_blocked_reason"], "")
        stop = asyncio.Event()
        async def fetch_after_manual():
            stop.set()
            return client.parse_catalog({"data": [upstream(identifier)]})
        with patch.object(config, "LLM_MODEL_CATALOG_SYNC_ENABLED", True), \
                patch.object(config, "LLM_MODEL_CATALOG_SYNC_INTERVAL_HOURS", 168), \
                patch.object(sync, "now", return_value=datetime.now(timezone.utc)+timedelta(hours=169)), \
                patch.object(sync, "fetch_catalog", fetch_after_manual):
            await sync._worker(stop, asyncio.Event())
        self.assertEqual(store.read_document()["last_trigger"], "weekly")
        self.assertEqual(store.read_document()["last_status"], "no_change")

    async def test_automatic_due_after_failure_waits_six_hours_and_uses_system_actor(self):
        stamp = datetime.now(timezone.utc)
        def failed(document):
            document.update(last_attempt_at=(stamp-timedelta(hours=7)).isoformat(), last_status="failed")
            return document
        store.update_document(failed)
        stop = asyncio.Event()
        async def fetch():
            stop.set()
            return client.parse_catalog({"data": [upstream()]})
        with patch.object(config, "LLM_MODEL_CATALOG_SYNC_ENABLED", True), \
                patch.object(sync, "fetch_catalog", fetch):
            await sync._worker(stop, asyncio.Event())
        document = model_store.read_document()
        self.assertEqual(document["current"]["actor_name"], "系统自动同步")
        self.assertEqual(store.read_document()["last_trigger"], "weekly")
        self.assertGreater(sync.next_attempt(store.read_document()), stamp+timedelta(hours=167))

    async def test_pending_io_cancellation_does_not_unlock_while_write_is_running(self):
        import threading
        entered, release = threading.Event(), threading.Event()
        real_update = model_store.update_document
        def blocked_update(update):
            entered.set()
            self.assertTrue(release.wait(5), "test writer must be released")
            return real_update(update)
        with patch.object(model_store, "update_document", blocked_update), patch.object(sync, "fetch_catalog", AsyncMock(return_value=client.parse_catalog({"data": [upstream()]}))):
            pending = asyncio.create_task(sync.synchronize_catalog())
            await asyncio.to_thread(entered.wait, 5)
            pending.cancel(); await asyncio.sleep(.01)
            self.assertTrue(sync._sync_lock.locked())
            with self.assertRaises(HTTPException) as error:
                await sync.synchronize_catalog()
            self.assertEqual(error.exception.status_code, 409)
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await pending
        self.assertFalse(sync._sync_lock.locked())
        self.assertEqual(store.read_document()["last_status"], "failed")
        # A cancelled response may have committed a version; retry reconciles it.
        result = await self.run_sync()
        self.assertEqual(result["version"], 2)

    async def test_total_metadata_write_failure_is_visible_without_corrupting_files(self):
        await self.run_sync()
        before = Path(config.LLM_MODEL_CATALOG_SYNC_FILE).read_bytes()
        with patch.object(store, "update_document", side_effect=store.CatalogStorageError("synthetic denied")):
            with self.assertRaises(HTTPException):
                await self.run_sync()
        view = (await settings.get_model_settings())["sync"]
        self.assertEqual(view["last_status"], "failed")
        self.assertEqual(Path(config.LLM_MODEL_CATALOG_SYNC_FILE).read_bytes(), before)
        await self.run_sync()
        self.assertEqual((await settings.get_model_settings())["sync"]["last_status"], "no_change")

    async def test_bad_urls_fail_without_http_and_record_failed_status(self):
        for url in ("file:///secret", "https://[bad", "https://catalog.invalid:invalid/models", "https://user:password@catalog.invalid/models"):
            with self.subTest(url=url), patch.object(config, "LLM_MODEL_CATALOG_SYNC_URL", url), patch.object(client.httpx, "AsyncClient") as http:
                with self.assertRaises(HTTPException) as result:
                    await sync.synchronize_catalog()
                self.assertEqual(result.exception.status_code, 502)
                self.assertNotIn("password", result.exception.detail)
                http.assert_not_called()
                self.assertEqual(store.read_document()["last_status"], "failed")

    async def test_success_sync_keeps_get_fields_and_stale_publication_returns_409(self):
        before = await settings.get_model_settings()
        result = await self.run_sync()
        self.assertEqual(set(before), set(result)-{"report"})
        for key in ("tasks", "runtime_active", "source", "message"):
            self.assertEqual(before[key], result[key])
        cfg = deepcopy(before["configuration"]); cfg["models"][0]["name"] = "过期草稿"
        with self.assertRaises(HTTPException) as failure:
            await settings.publish_model_settings(PublishModelSettingsRequest(expected_revision=before["revision"], configuration=cfg), "管理员")
        self.assertEqual(failure.exception.status_code, 409)

    async def test_valid_url_http_connection_error_and_all_invalid_list_are_safe(self):
        original = httpx.AsyncClient
        def disconnected(request):
            raise httpx.ConnectError("internal secret", request=request)
        before = Path(config.LLM_MODEL_SETTINGS_FILE).read_bytes()
        with patch.object(client.httpx, "AsyncClient", side_effect=lambda **kw: original(transport=httpx.MockTransport(disconnected), **kw)):
            with self.assertRaises(HTTPException) as failure:
                await sync.synchronize_catalog()
            self.assertNotIn("internal secret", failure.exception.detail)
        self.assertEqual(Path(config.LLM_MODEL_SETTINGS_FILE).read_bytes(), before)
        with self.assertRaises(client.CatalogClientError):
            client.parse_catalog({"data": [{"id": "invalid?"}]})

    async def test_streaming_has_total_timeout_not_only_per_read_timeout(self):
        class SlowStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                await asyncio.sleep(.1)
                yield b'{"data": []}'
        original = httpx.AsyncClient
        handler = lambda _: httpx.Response(200, stream=SlowStream())
        with patch.object(config, "LLM_MODEL_CATALOG_SYNC_TIMEOUT_SECONDS", .01), patch.object(
                client.httpx, "AsyncClient", side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw)):
            with self.assertRaises(HTTPException) as failure:
                await sync.synchronize_catalog()
        self.assertEqual(failure.exception.status_code, 502)
        self.assertIn("超时", failure.exception.detail)
        self.assertEqual(store.read_document()["last_status"], "failed")

    async def test_new_version_must_not_publish_invalid_environment_configuration(self):
        cfg = deepcopy(self.cfg)
        key = next(iter(cfg["tasks"]))
        cfg["tasks"][key]["fallbacks"] = [deepcopy(cfg["tasks"][key]["primary"])]
        Path(config.LLM_MODEL_SETTINGS_FILE).unlink()
        with patch.object(settings, "environment_defaults", return_value=cfg):
            with self.assertRaises(HTTPException):
                await self.run_sync([upstream("new-model")])
        self.assertFalse(Path(config.LLM_MODEL_SETTINGS_FILE).exists())

    async def test_snapshot_size_and_actual_session_save_timing(self):
        asyncio.get_running_loop().set_debug(False)
        # Match the code-default catalog count without reading production data.
        baseline_count = len(environment_defaults()["models"])
        baseline = deepcopy(self.cfg)
        for index in range(1, baseline_count):
            baseline["models"].append({**deepcopy(baseline["models"][0]), "id": f"baseline-{index}"})
        self.seed(baseline)
        small = await settings.build_model_snapshot()
        async def build_timings():
            durations = []
            for _ in range(30):
                start = time.perf_counter()
                await settings.build_model_snapshot()
                durations.append((time.perf_counter()-start)*1000)
            return {"snapshot_build_median_ms": round(statistics.median(durations), 3),
                    "snapshot_build_p95_ms": round(sorted(durations)[28], 3), "build_samples": len(durations)}
        build_before = await build_timings()
        rows = [upstream(m["id"]) for m in baseline["models"]]
        rows += [upstream(f"benchmark-{i:03}") for i in range(100-baseline_count)]
        await self.run_sync(rows)
        large = await settings.build_model_snapshot()
        build_after = await build_timings()
        metrics = {}
        with patch.object(sessions, "_SESSION_DIR", self.folder / "sessions"):
            for label, snapshot in (("before", small), ("after_100_models", large)):
                record = {"report": "合成研究材料。" * 3000, "llm_model_snapshot": snapshot}
                timings = []
                for _ in range(40):
                    start = time.perf_counter()
                    sessions.save_session("a"*32, deepcopy(record))
                    timings.append((time.perf_counter()-start)*1000)
                metrics[label] = {"model_count": len(snapshot["configuration"]["models"]),
                                  "snapshot_utf8_bytes": len(json.dumps(snapshot, ensure_ascii=False).encode()),
                                  "session_bytes": (self.folder / "sessions" / ("a"*32+".json")).stat().st_size,
                                  "save_median_ms": round(statistics.median(timings), 3),
                                  "save_p95_ms": round(sorted(timings)[37], 3), "samples": len(timings),
                                  **(build_before if label == "before" else build_after)}
        target = ROOT / ".test-artifacts" / "model-catalog-sync"
        target.mkdir(parents=True, exist_ok=True)
        (target / "performance.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        self.assertGreater(metrics["after_100_models"]["snapshot_utf8_bytes"], metrics["before"]["snapshot_utf8_bytes"])
