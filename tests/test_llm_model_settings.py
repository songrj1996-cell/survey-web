"""A/B tests: isolated configuration persistence, no application startup or models."""
import asyncio
from copy import deepcopy
import multiprocessing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from app.core import config
from app.core.feature_permissions import permission_levels
from app.core.llm_context import bind_llm_model_snapshot, current_llm_model_snapshot
from app.core.llm_model_registry import LEGACY_TASK_INHERITANCE, RETIRED_TASK_KEY, environment_defaults, fingerprint, task_catalog
from app.schemas.llm_model_settings import (
    CheckModelSettingsRequest, ImportModelSettingsRequest, PublishModelSettingsRequest, RestoreModelSettingsRequest,
)
from app.services import llm_model_settings as service
from app.storage import llm_model_settings as storage


def _publish_in_process(path, payload, output):
    config.LLM_MODEL_SETTINGS_FILE = path
    try:
        asyncio.run(service.publish_model_settings(PublishModelSettingsRequest(**payload), "隔离测试"))
        output.put(200)
    except HTTPException as exc:
        output.put(exc.status_code)


class ModelSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_unused_model_keeps_snapshots_and_restores_history(self):
        state = await service.get_model_settings()
        cfg = deepcopy(state['configuration'])
        unused = {'id': 'synthetic-unused', 'name': '未引用模型', 'efforts': ['default'],
                  'context_tokens': None, 'max_output_tokens': None, 'verified': False, 'verification_note': ''}
        cfg['models'].append(unused)
        first = await self.publish(state, cfg)
        snapshot = await service.build_model_snapshot()
        deleted = deepcopy(first['configuration'])
        deleted['models'] = [m for m in deleted['models'] if m['id'] != unused['id']]
        checked = await service.check_model_settings(CheckModelSettingsRequest(
            expected_revision=first['revision'], configuration=deleted))
        self.assertTrue(checked['valid'])
        second = await self.publish(first, deleted)
        self.assertEqual(second['configuration']['tasks'], first['configuration']['tasks'])
        self.assertNotIn(unused, second['configuration']['models'])
        self.assertIn(unused, second['history'][1]['configuration']['models'])
        self.assertEqual(service.validate_model_snapshot(snapshot), snapshot)
        self.assertIn(unused, snapshot['configuration']['models'])
        with self.assertRaises(HTTPException) as error:
            await self.publish(first, deleted)
        self.assertEqual(error.exception.status_code, 409)
        before = self.path.read_bytes()
        restored = await service.restore_model_settings(1, RestoreModelSettingsRequest(expected_revision=second['revision']))
        self.assertEqual(self.path.read_bytes(), before)
        third = await self.publish(second, restored['configuration'], restored_from=1)
        self.assertIn(unused, third['configuration']['models'])
        self.assertEqual([h['version'] for h in third['history']], [3, 2, 1])

    async def test_deleting_a_primary_or_fallback_reference_cannot_publish(self):
        state = await service.get_model_settings()
        for role in ('primary', 'fallback'):
            cfg = deepcopy(state['configuration'])
            task = cfg['tasks']['insight.writer']
            referenced = task['primary']['model']
            if role == 'fallback':
                referenced = next(m['id'] for m in cfg['models'] if m['id'] != referenced)
                task['fallbacks'] = [{'model': referenced, 'reasoning': 'default', 'max_tokens': 1024}]
                task['max_http_attempts'] = 2
            cfg['models'] = [m for m in cfg['models'] if m['id'] != referenced]
            checked = await service.check_model_settings(CheckModelSettingsRequest(expected_revision=state['revision'], configuration=cfg))
            self.assertFalse(checked['valid'])
            self.assertTrue(any('所选模型不在目录中' in e for e in checked['errors']))
            with self.assertRaises(HTTPException) as error:
                await self.publish(state, cfg)
            self.assertEqual(error.exception.status_code, 422)
            self.assertFalse(self.path.exists())

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="model-settings-", dir=config.DATA_DIR)
        self.path = Path(self.directory.name) / "models.json"
        self.patcher = patch.object(config, "LLM_MODEL_SETTINGS_FILE", str(self.path))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.directory.cleanup)

    async def draft(self):
        state = await service.get_model_settings()
        value = deepcopy(state["configuration"])
        value["models"][0]["name"] += "（测试）"
        return state, value

    async def publish(self, state, value, **kwargs):
        return await service.publish_model_settings(PublishModelSettingsRequest(
            expected_revision=state["revision"], configuration=value, **kwargs), "测试管理员")

    async def test_read_and_check_never_create_files(self):
        state = await service.get_model_settings()
        result = await service.check_model_settings(CheckModelSettingsRequest(
            expected_revision=state["revision"], configuration=state["configuration"]))
        self.assertTrue(result["valid"])
        self.assertFalse(self.path.exists())
        self.assertEqual(list(Path(self.directory.name).iterdir()), [])
        self.assertTrue(state["runtime_active"])
        self.assertEqual(state["version"], 0)

    async def import_draft(self, state, payload, scope="full"):
        return await service.import_model_settings_draft(ImportModelSettingsRequest(
            expected_revision=state["revision"], scope=scope, payload=payload))

    async def test_import_accepts_all_three_formats_without_creating_files(self):
        state, configuration = await self.draft()
        inputs = (
            ({"export_format": "survey_model_settings_v1", "source_version": 9,
              "from_draft": True, "configuration": configuration}, 9),
            ({"schema_version": 1, "current": {"version": 3, "configuration": configuration,
              "actor_name": "合成管理员", "note": "合成历史"}, "history": []}, 3),
            (configuration, None),
        )
        with patch.object(storage, "update_document", side_effect=AssertionError("Import cannot write")):
            for payload, version in inputs:
                with self.subTest(source_version=version):
                    result = await self.import_draft(state, payload)
                    self.assertEqual(result["source_version"], version)
                    self.assertEqual(result["configuration"], configuration)
                    self.assertEqual(result["revision"], state["revision"])
                    self.assertFalse(result["no_change"])
                    self.assertTrue(result["check"]["valid"])
                    self.assertNotIn("合成管理员", str(result))
                    self.assertNotIn("合成历史", str(result))
        self.assertEqual(list(Path(self.directory.name).iterdir()), [])
        result = await self.import_draft(state, state["configuration"])
        self.assertTrue(result["no_change"])

    async def test_import_scope_compatibility_and_missing_model_in_target(self):
        state, configuration = await self.draft()
        configuration["tasks"]["survey.plan"]["timeout_seconds"] = 75
        del configuration["tasks"]["quick.plan"]
        del configuration["tasks"]["survey.columns"]
        configuration["tasks"][RETIRED_TASK_KEY] = deepcopy(configuration["tasks"]["survey.plan"])
        changed = await self.import_draft(state, configuration)
        self.assertEqual(changed["configuration"]["models"], configuration["models"])
        result = await self.import_draft(state, configuration, "tasks_only")
        tasks = result["configuration"]["tasks"]
        self.assertEqual(result["configuration"]["models"], state["configuration"]["models"])
        self.assertEqual(tasks["quick.plan"]["timeout_seconds"], 75)
        self.assertEqual(tasks["survey.columns"], state["configuration"]["tasks"]["survey.columns"])
        self.assertNotIn(RETIRED_TASK_KEY, tasks)
        notes = "\n".join(result["compatibility_notes"])
        self.assertIn("已沿用", notes)
        self.assertIn("已保留当前环境配置", notes)
        self.assertIn(RETIRED_TASK_KEY, notes)

        configuration["models"].append({
            "id": "import-model-test", "name": "导入模型", "efforts": ["default"],
            "verified": True, "verification_note": "合成核实依据",
        })
        configuration["tasks"]["survey.plan"]["primary"]["model"] = "import-model-test"
        configuration["tasks"]["survey.plan"]["primary"]["reasoning"] = "default"
        self.assertTrue((await self.import_draft(state, configuration))["check"]["valid"])
        with self.assertRaises(HTTPException) as error:
            await self.import_draft(state, configuration, "tasks_only")
        self.assertEqual(error.exception.status_code, 422)
        self.assertIn("所选模型不在目录中", "\n".join(error.exception.detail["errors"]))

    async def test_import_rejects_malformed_or_unsupported_configuration(self):
        state, configuration = await self.draft()
        bad_task = deepcopy(configuration)
        bad_task["tasks"]["unknown.task"] = bad_task["tasks"]["survey.plan"]
        bad_tokens = deepcopy(configuration)
        bad_tokens["tasks"]["survey.plan"]["primary"]["max_tokens"] = 1000
        bad_model = deepcopy(configuration)
        bad_model["models"].append({"id": "import-unverified", "name": "待核实", "efforts": ["default"]})
        nested_secret = deepcopy(configuration)
        nested_secret["models"][0]["api_key"] = "synthetic-secret-value"
        cases = (
            (bad_task, "unknown.task"),
            (bad_tokens, "max_tokens"),
            (bad_model, "核实模型能力"),
            (nested_secret, "未知字段"),
            ({**configuration, "token": "synthetic-secret-value"}, "未知字段"),
            ({"configuration": {**configuration, "secret": "synthetic-secret-value"}}, "额外字段"),
            ({"configuration": configuration, "export_format": "survey_model_settings_v2"}, "不支持此导出格式"),
        )
        for payload, expected in cases:
            with self.subTest(expected=expected), self.assertRaises(HTTPException) as error:
                await self.import_draft(state, payload)
            self.assertEqual(error.exception.status_code, 422)
            self.assertIn(expected, "\n".join(error.exception.detail["errors"]))
            self.assertNotIn("synthetic-secret-value", str(error.exception.detail))
        self.assertFalse(self.path.exists())

    async def test_all_default_stages_and_postwrite_rules_preserved(self):
        state = await service.get_model_settings()
        self.assertEqual(len({s["key"] for s in task_catalog()}), len(task_catalog()))
        self.assertEqual(len(state["tasks"]), 45)
        cfg = state["configuration"]["tasks"]["insight.writer"]
        self.assertEqual(cfg["primary"]["model"], config.LLM_POSTWRITE_MODEL)
        self.assertEqual(cfg["primary"]["max_tokens"], config.POSTWRITE_WRITER_OUTPUT_TOKENS)
        self.assertEqual(cfg["fallbacks"], [])
        self.assertEqual(cfg["max_http_attempts"], 1)
        self.assertTrue(all(m["context_tokens"] is None for m in state["configuration"]["models"]))

    async def test_player_translation_catalog_and_published_options_reach_the_model(self):
        from app.services import report_source_translation as translation

        state = await service.get_model_settings()
        stages = {"evidence.translation": "观点洞察", "quick.evidence_translation": "快速总结",
                  "quant.evidence_translation": "统计解读"}
        self.assertEqual({t["key"]: t["business"] for t in state["tasks"] if t["label"] == "玩家原文翻译"},
                         {key: f"问卷分析-{mode}" for key, mode in stages.items()})
        configuration = deepcopy(state["configuration"])
        for name in ("synthetic-primary", "synthetic-backup"):
            configuration["models"].append({"id": name, "name": name, "efforts": ["default", "medium", "high"],
                                            "verified": True, "verification_note": "合成测试"})
        for i, key in enumerate(stages):
            configuration["tasks"][key].update(
                primary={"model": "synthetic-primary", "reasoning": "medium", "max_tokens": 4096 + i},
                fallbacks=[{"model": "synthetic-backup", "reasoning": "high", "max_tokens": 2048 + i}],
                timeout_seconds=30 + i, max_http_attempts=2,
            )
        saved = await self.publish(state, configuration)
        self.assertEqual(saved["configuration"]["tasks"]["insight.writer"],
                         state["configuration"]["tasks"]["insight.writer"])
        self.enterContext(patch.object(config, "REPORT_SOURCE_TRANSLATIONS_DIR", self.path.parent / "cache"))
        self.enterContext(patch.object(translation, "_get_prompt_text", return_value="合成翻译提示"))
        source = {"response_id": "q1/r1", "question_key": "1", "text": "Trail"}
        response = json.dumps({"schema_version": 1, "translations": [
            {**source, "offset": 0, "end_offset": 5, "translation_zh": "小径"}]})
        for i, key in enumerate(stages):
            with self.subTest(key=key):
                collect = AsyncMock(return_value=response)
                result = await translation.translate_report_source_items(
                    [source], namespace=f"synthetic/{key}/v1", task_key=key, collect=collect)
                self.assertEqual(result[0]["translation_zh"], "小径")
                collect.assert_awaited_once()
                options = collect.await_args.kwargs
                self.assertEqual(options["model_task_key"], key)
                self.assertEqual(options["model_config_version"], saved["version"])
                self.assertEqual(options["models"], ("synthetic-primary", "synthetic-backup"))
                self.assertEqual(options["timeout_seconds"], 30 + i)
                self.assertEqual((options["reasoning_effort"], options["max_tokens"]), ("medium", 4096 + i))
                backup = options["candidate_settings"][1]
                self.assertEqual((backup["reasoning"], backup["max_tokens"]), ("high", 2048 + i))


    def legacy_configuration(self, *, retired=False):
        configuration = environment_defaults()
        configuration["tasks"].pop("group_operations.announcement_translation")
        for key in LEGACY_TASK_INHERITANCE:
            del configuration["tasks"][key]
        configuration["tasks"]["survey.plan"]["timeout_seconds"] = 77
        if retired:
            configuration["tasks"][RETIRED_TASK_KEY] = deepcopy(configuration["tasks"]["insight.writer"])
        return configuration

    def write_legacy_document(self, configuration):
        entry = {"version": 4, "configuration": configuration, "created_at": "2026-11-29T00:00:00+00:00",
                 "actor_name": "合成管理员", "note": "", "restored_from": None}
        self.path.write_text(json.dumps({"schema_version": 1, "current": entry, "history": []}), encoding="utf-8")
        return self.path.read_bytes()

    async def test_legacy_document_projects_on_read_and_restores_without_migration(self):
        for retired in (False, True):
            with self.subTest(retired=retired):
                original = self.legacy_configuration(retired=retired)
                self.assertEqual(len(original["tasks"]), 37 + retired)
                before = self.write_legacy_document(original)
                state = await service.get_model_settings()
                active = state["configuration"]
                self.assertTrue(state["check"]["valid"])
                self.assertEqual(len(active["tasks"]), 45)
                self.assertNotIn(RETIRED_TASK_KEY, active["tasks"])
                for new_key, old_key in LEGACY_TASK_INHERITANCE.items():
                    self.assertEqual(active["tasks"][new_key], original["tasks"][old_key])
                    self.assertIsNot(active["tasks"][new_key], active["tasks"][old_key])
                restored = await service.restore_model_settings(
                    4, RestoreModelSettingsRequest(expected_revision=state["revision"]))
                self.assertEqual(restored["configuration"], active)
                self.assertEqual(self.path.read_bytes(), before)

                with self.assertRaises(HTTPException) as unchanged:
                    await self.publish(state, active)
                self.assertEqual(unchanged.exception.status_code, 409)
                self.assertEqual(self.path.read_bytes(), before)
                modified = deepcopy(active)
                modified["tasks"]["quick.plan"]["timeout_seconds"] = 99
                saved = await self.publish(state, modified)
                self.assertEqual(saved["configuration"]["tasks"]["survey.plan"]["timeout_seconds"], 77)
                self.assertEqual(saved["configuration"]["tasks"]["quick.plan"]["timeout_seconds"], 99)
                on_disk = json.loads(self.path.read_bytes())
                self.assertEqual(on_disk["history"][0]["configuration"], original)
                self.assertEqual(len(on_disk["current"]["configuration"]["tasks"]), 45)
                published_restore = await self.publish(saved, restored["configuration"], restored_from=4)
                self.assertEqual(published_restore["configuration"], active)


    async def test_catalog_sync_projects_the_old_baseline_and_keeps_history(self):
        from app.integrations.llm_model_catalog_client import parse_catalog
        from app.services import llm_model_catalog_sync as sync
        from tests.test_llm_model_catalog_sync import upstream

        original = self.legacy_configuration(retired=True)
        for trigger, identifier in (("manual", "synthetic-sync-one"), ("weekly", "synthetic-sync-two")):
            with self.subTest(trigger=trigger):
                self.write_legacy_document(original)
                reply = parse_catalog({"data": [upstream(identifier)]})
                with patch.object(config, "LLM_MODEL_CATALOG_SYNC_FILE", str(self.path.with_name("sync.json"))), \
                        patch.object(sync, "fetch_catalog", AsyncMock(return_value=reply)):
                    saved = await sync.synchronize_catalog(trigger=trigger)
                self.assertEqual(saved["version"], 5)
                self.assertTrue(saved["check"]["valid"])
                self.assertIn(identifier, {model["id"] for model in saved["configuration"]["models"]})
                on_disk = json.loads(self.path.read_bytes())
                self.assertEqual(len(on_disk["current"]["configuration"]["tasks"]), 45)
                self.assertEqual(on_disk["history"][0]["configuration"], original)

    async def test_incomplete_old_and_new_catalogs_fail_read_only(self):
        for configuration, missing in (
            (self.legacy_configuration(), "survey.plan"),
            (environment_defaults(), "quick.plan"),
        ):
            with self.subTest(missing=missing):
                configuration["tasks"].pop(missing)
                before = self.write_legacy_document(configuration)
                with self.assertRaises(HTTPException) as damaged:
                    await service.get_model_settings()
                self.assertEqual(damaged.exception.status_code, 503)
                self.assertEqual(self.path.read_bytes(), before)

    async def test_legacy_snapshot_resolves_split_keys_without_rehashing(self):
        original = self.legacy_configuration()
        before = self.write_legacy_document(original)
        frozen = {"version": 4, "configuration": original, "configuration_sha256": fingerprint(original)}
        self.assertEqual(service.validate_model_snapshot(frozen), frozen)
        for new_key, old_key in LEGACY_TASK_INHERITANCE.items():
            legacy = original["tasks"][old_key]
            self.assertEqual(service.has_task_model(new_key, ()), bool(legacy["primary"]["model"] or legacy["fallbacks"]))
            with bind_llm_model_snapshot(frozen):
                self.assertEqual(service.task_model_settings(new_key), legacy)
                self.assertEqual(service.has_task_model(new_key, ()), bool(legacy["primary"]["model"] or legacy["fallbacks"]))
        self.assertEqual(frozen["configuration_sha256"], fingerprint(frozen["configuration"]))
        self.assertEqual(self.path.read_bytes(), before)

    async def test_publish_and_optimistic_conflict_preserve_file(self):
        state, value = await self.draft()
        saved = await self.publish(state, value)
        before = self.path.read_bytes()
        with self.assertRaises(HTTPException) as caught:
            await self.publish(state, value)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(saved["version"], 1)
        self.assertTrue(saved["runtime_active"])
        self.assertEqual(saved["history"][0]["actor_name"], "测试管理员")

    async def test_concurrent_publish_only_one_wins(self):
        state, value = await self.draft()
        results = await asyncio.gather(self.publish(state, value), self.publish(state, value), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, dict) for r in results), 1)
        self.assertEqual([r.status_code for r in results if isinstance(r, HTTPException)], [409])

    async def test_changed_environment_invalidates_unsaved_initial_revision(self):
        state, value = await self.draft()
        with patch.object(config, "LLM_PLANNER_MODEL", "new-environment-model"):
            with self.assertRaises(HTTPException) as caught:
                await self.publish(state, value)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertFalse(self.path.exists())

    async def test_unwritable_parent_reports_safe_failure(self):
        state, value = await self.draft()
        with patch.object(storage.Path, "mkdir", side_effect=PermissionError("private path")):
            with self.assertRaises(HTTPException) as caught:
                await self.publish(state, value)
        self.assertEqual(caught.exception.status_code, 503)
        self.assertNotIn("private path", str(caught.exception.detail))
        self.assertFalse(self.path.exists())

    async def test_cross_process_publication_is_serialized(self):
        state, value = await self.draft()
        payload = {"expected_revision": state["revision"], "configuration": value}
        context = multiprocessing.get_context("spawn")
        output = context.Queue()
        processes = [context.Process(target=_publish_in_process, args=(str(self.path), payload, output)) for _ in range(2)]
        for process in processes:
            process.start()
        for process in processes:
            await asyncio.to_thread(process.join, 15)
            self.assertFalse(process.is_alive())
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(sorted([output.get(timeout=3), output.get(timeout=3)]), [200, 409])
        output.close()

    async def test_restore_is_read_only_and_republish_appends(self):
        initial, one = await self.draft()
        v1 = await self.publish(initial, one, note="第一次")
        two = deepcopy(one)
        two["models"][0]["name"] += "第二次"
        v2 = await self.publish(v1, two)
        before = self.path.read_bytes()
        restored = await service.restore_model_settings(1, RestoreModelSettingsRequest(expected_revision=v2["revision"]))
        self.assertEqual(self.path.read_bytes(), before)
        v3 = await self.publish(v2, restored["configuration"], restored_from=1)
        self.assertEqual([h["version"] for h in v3["history"]], [3, 2, 1])
        self.assertEqual(v3["configuration"], one)
        self.assertEqual(v3["history"][0]["restored_from"], 1)

    async def test_restore_provenance_cannot_be_forged(self):
        state, value = await self.draft()
        v1 = await self.publish(state, value)
        value["models"][0]["name"] += "extra"
        with self.assertRaises(HTTPException) as caught:
            await self.publish(v1, value, restored_from=1)
        self.assertEqual(caught.exception.status_code, 409)

    async def test_restore_retains_previously_saved_unverified_legacy_values(self):
        state, original = await self.draft()
        first = await self.publish(state, original)
        modified = deepcopy(original)
        m = next(m for m in modified["models"] if m["id"] == modified["tasks"]["insight.writer"]["primary"]["model"])
        m.update(verified=True, context_tokens=1000000, max_output_tokens=100000, verification_note="合成测试依据")
        modified["tasks"]["insight.writer"]["primary"]["max_tokens"] = 1024
        second = await self.publish(first, modified)
        checked = await service.check_model_settings(CheckModelSettingsRequest(
            expected_revision=second["revision"], configuration=original, restored_from=1))
        self.assertTrue(checked["valid"])
        third = await self.publish(second, original, restored_from=1)
        self.assertEqual(third["configuration"], original)
        original_model = original["tasks"]["insight.writer"]["primary"]["model"]
        self.assertFalse(next(m for m in third["configuration"]["models"] if m["id"] == original_model)["verified"])

    async def test_unknown_capability_blocks_new_call_settings(self):
        state = await service.get_model_settings()
        value = deepcopy(state["configuration"])
        value["tasks"]["insight.writer"]["primary"]["max_tokens"] += 1
        result = await service.check_model_settings(CheckModelSettingsRequest(expected_revision=state["revision"], configuration=value))
        self.assertFalse(result["valid"])
        self.assertTrue(any("先在模型目录核实" in e for e in result["errors"]))
        self.assertFalse(self.path.exists())

    async def test_verified_unknown_capacities_require_note_only_and_can_be_newly_selected(self):
        state = await service.get_model_settings()
        for context, output in ((None, None), (1000000, None), (None, 64000)):
            cfg = deepcopy(state["configuration"])
            cfg["models"].append({"id": "verified-no-capacity", "name": "已确认的合成模型", "efforts": ["default"],
                                  "context_tokens": context, "max_output_tokens": output,
                                  "verified": True, "verification_note": "合成来源依据"})
            cfg["tasks"]["insight.writer"]["primary"] = {"model": "verified-no-capacity", "reasoning": "default", "max_tokens": 1024}
            request = CheckModelSettingsRequest(expected_revision=state["revision"], configuration=cfg)
            self.assertTrue((await service.check_model_settings(request))["valid"])
            cfg["models"][-1]["verification_note"] = " "
            missing = await service.check_model_settings(CheckModelSettingsRequest(expected_revision=state["revision"], configuration=cfg))
            self.assertFalse(missing["valid"])
            self.assertIn("verified-no-capacity：标记已核实前，请填写核实依据", missing["errors"])
        self.assertFalse(self.path.exists())

    async def test_verified_candidate_settings_are_independent(self):
        state = await service.get_model_settings()
        value = deepcopy(state["configuration"])
        for m in value["models"]:
            m.update(context_tokens=1000000, max_output_tokens=100000, efforts=["default", "medium", "high"], verified=True, verification_note="合成测试资料")
        r = value["tasks"]["insight.writer"]
        other = next(m for m in value["models"] if m["id"] != r["primary"]["model"])
        r["primary"]["reasoning"] = "high"
        r["fallbacks"] = [{"model": other["id"], "reasoning": "medium", "max_tokens": 4096}]
        r["max_http_attempts"] = 2
        saved = await self.publish(state, value)
        self.assertEqual(saved["configuration"]["tasks"]["insight.writer"], r)

    async def test_invalid_semantic_combinations_are_rejected(self):
        state = await service.get_model_settings()
        cases = []
        duplicate = deepcopy(state["configuration"])
        duplicate["models"].append(deepcopy(duplicate["models"][0]))
        cases.append(duplicate)
        missing = deepcopy(state["configuration"])
        missing["tasks"].pop("survey.columns")
        cases.append(missing)
        duplicate_call = deepcopy(state["configuration"])
        duplicate_call["tasks"]["insight.writer"]["fallbacks"] = [deepcopy(duplicate_call["tasks"]["insight.writer"]["primary"])]
        cases.append(duplicate_call)
        for value in cases:
            with self.subTest():
                with self.assertRaises(HTTPException) as caught:
                    await self.publish(state, value)
                self.assertEqual(caught.exception.status_code, 422)
                self.assertFalse(self.path.exists())

    async def test_corrupt_json_and_shapes_never_get_repaired(self):
        for data in (b"{bad-json", b"[]", b'{"schema_version":99}'):
            self.path.write_bytes(data)
            with self.assertRaises(HTTPException) as caught:
                await service.get_model_settings()
            self.assertEqual(caught.exception.status_code, 503)
            self.assertEqual(self.path.read_bytes(), data)

    async def test_semantically_corrupt_saved_configuration_is_not_overwritten(self):
        state, value = await self.draft()
        saved = await self.publish(state, value)
        document = json.loads(self.path.read_text(encoding="utf-8"))
        document["current"]["configuration"]["tasks"].pop("survey.columns")
        self.path.write_text(json.dumps(document), encoding="utf-8")
        before = self.path.read_bytes()
        for operation in (service.get_model_settings(), self.publish(saved, value)):
            with self.assertRaises(HTTPException) as caught:
                await operation
            self.assertEqual(caught.exception.status_code, 503)
            self.assertEqual(self.path.read_bytes(), before)

    async def test_atomic_replace_failure_retains_previous_version(self):
        state, value = await self.draft()
        saved = await self.publish(state, value)
        before = self.path.read_bytes()
        value["models"][0]["name"] += " next"
        with patch.object(storage.os, "replace", side_effect=OSError("synthetic private details")):
            with self.assertRaises(HTTPException) as caught:
                await self.publish(saved, value)
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn("synthetic", str(caught.exception.detail))
        self.assertFalse(list(self.path.parent.glob("*.tmp")))

    async def test_history_retention_and_unchanged_publish(self):
        with patch.object(config, "LLM_MODEL_SETTINGS_HISTORY_LIMIT", 2):
            state, value = await self.draft()
            for i in range(3):
                value["models"][0]["name"] = f"合成版本 {i}"
                state = await self.publish(state, value)
            self.assertEqual([h["version"] for h in state["history"]], [3, 2])
            with self.assertRaises(HTTPException) as caught:
                await self.publish(state, value)
            self.assertEqual(caught.exception.status_code, 409)

    async def test_snapshot_isolated_across_concurrent_tasks_and_nested_binding(self):
        before = environment_defaults()
        snapshot = await service.build_model_snapshot()
        with bind_llm_model_snapshot(snapshot):
            snapshot["version"] = 999
            self.assertEqual(current_llm_model_snapshot()["version"], 0)
            exposed = current_llm_model_snapshot()
            exposed["version"] = 777
            self.assertEqual(current_llm_model_snapshot()["version"], 0)
            async def child(version):
                with bind_llm_model_snapshot({"version": version}):
                    await asyncio.sleep(0)
                    return current_llm_model_snapshot()["version"]
            self.assertEqual(await asyncio.gather(child(4), child(5)), [4, 5])
            self.assertEqual(current_llm_model_snapshot()["version"], 0)
        self.assertIsNone(current_llm_model_snapshot())
        self.assertEqual(environment_defaults(), before)

    async def test_strict_types_and_admin_only_permission(self):
        state = await service.get_model_settings()
        for field, value in (("max_tokens", True), ("max_tokens", "4096")):
            cfg = deepcopy(state["configuration"])
            cfg["tasks"]["insight.writer"]["primary"][field] = value
            with self.assertRaises(ValidationError):
                CheckModelSettingsRequest(expected_revision=state["revision"], configuration=cfg)
        bad = deepcopy(state["configuration"])
        bad["api_key"] = "never accepted"
        with self.assertRaises(ValidationError):
            CheckModelSettingsRequest(expected_revision=state["revision"], configuration=bad)
        self.assertNotIn("model_settings", permission_levels({"perms": ["model_settings"]}))
