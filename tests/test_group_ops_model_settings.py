"""Offline announcement model routing, including workspaces predating this setting."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from app.core import config
from app.core.llm_context import bind_llm_model_snapshot
from app.core.llm_model_registry import LEGACY_TASK_INHERITANCE, RETIRED_TASK_KEY, environment_defaults, fingerprint
from app.integrations import group_ops_model
from app.schemas.llm_model_settings import ImportModelSettingsRequest, PublishModelSettingsRequest, RestoreModelSettingsRequest
from app.services import group_ops_translation, llm_model_settings as settings


ANNOUNCEMENT = "group_operations.announcement_translation"
ANNOTATION = "annotate.translation"
DEFAULT = "synthetic-announcement-default"


class GroupAnnouncementModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="model-group-announcement-")))
        self.path = root / "models.json"
        self.enterContext(patch.object(config, "LLM_MODEL_SETTINGS_FILE", str(self.path)))
        self.enterContext(patch.object(config, "LLM_MODEL_CATALOG_SYNC_FILE", str(root / "sync.json")))
        self.enterContext(patch.object(config, "LLM_GROUP_OPS_TRANSLATION_MODEL", DEFAULT))
        self.enterContext(patch.object(config, "LLM_ANNOTATE_TRANSLATION_MODEL", "synthetic-annotation"))
        self.enterContext(patch("httpx.AsyncClient.send", side_effect=AssertionError("Unexpected external request")))
        self.collector = self.enterContext(patch.object(
            group_ops_model, "collect_chat_completion", new=AsyncMock(return_value=('{"en":"Survey"}', "mock"))))

    def seed_legacy(self, *, before_split=False):
        cfg = environment_defaults()
        del cfg["tasks"][ANNOUNCEMENT]
        # The default announcement model was not in this administrator's catalog either.
        cfg["models"] = [m for m in cfg["models"] if m["id"] != DEFAULT]
        cfg["tasks"][ANNOTATION]["timeout_seconds"] = 79
        if before_split:
            for key in LEGACY_TASK_INHERITANCE:
                del cfg["tasks"][key]
            cfg["tasks"][RETIRED_TASK_KEY] = deepcopy(cfg["tasks"]["insight.writer"])
        saved = dict(version=4, configuration=cfg, created_at="2026-10-01T00:00:00+00:00",
                     actor_name="合成管理员", note="旧配置", restored_from=None)
        self.path.write_text(json.dumps(dict(schema_version=1, current=saved, history=[])), encoding="utf-8")
        return cfg

    async def completion(self):
        self.collector.reset_mock()
        await group_ops_translation.managed_completion([{"role": "user", "content": "模拟公告"}])
        self.collector.assert_awaited_once()
        return self.collector.await_args.kwargs

    async def publish(self, state, cfg, **kwargs):
        request = PublishModelSettingsRequest(expected_revision=state["revision"], configuration=cfg, **kwargs)
        return await settings.publish_model_settings(request, "合成管理员")

    async def test_distinct_catalog_entry_and_environment_default(self):
        state = await settings.get_model_settings()
        entries = [row for row in state["tasks"] if row["key"] == ANNOUNCEMENT]
        self.assertEqual([(row["business"], row["label"]) for row in entries], [("群组管理-公告翻译", "公告翻译")])
        self.assertEqual([row["key"] for row in state["tasks"] if row["business"] == "群组管理-质量标注"],
                         ["other.announcement", "annotate.ai", "annotate.quality", ANNOTATION])
        self.assertEqual({row["business"] for row in state["tasks"] if row["key"].startswith("comment.")}, {"评论分析"})
        tasks = state["configuration"]["tasks"]
        self.assertEqual(tasks[ANNOUNCEMENT]["primary"]["model"], DEFAULT)
        self.assertEqual(tasks[ANNOTATION]["primary"]["model"], "synthetic-annotation")
        self.assertEqual((await self.completion())["models"][0], DEFAULT)
        self.assertFalse(self.path.exists())

    async def test_legacy_read_restore_and_snapshot_do_not_migrate_files(self):
        for before_split in (False, True):
            with self.subTest(before_split=before_split):
                original = self.seed_legacy(before_split=before_split)
                before = self.path.read_bytes()
                frozen = dict(version=4, configuration=original, configuration_sha256=fingerprint(original))
                untouched = deepcopy(frozen)
                state = await settings.get_model_settings()
                self.assertTrue(state["check"]["valid"], state["check"]["errors"])
                active = state["configuration"]
                self.assertEqual(active["tasks"][ANNOUNCEMENT]["primary"]["model"], DEFAULT)
                self.assertEqual(active["tasks"][ANNOTATION], original["tasks"][ANNOTATION])
                self.assertEqual(sum(m["id"] == DEFAULT for m in active["models"]), 1)
                if before_split:
                    self.assertNotIn(RETIRED_TASK_KEY, active["tasks"])
                    for new_key, old_key in LEGACY_TASK_INHERITANCE.items():
                        self.assertEqual(active["tasks"][new_key], original["tasks"][old_key])
                restored = await settings.restore_model_settings(
                    4, RestoreModelSettingsRequest(expected_revision=state["revision"]))
                self.assertEqual(restored["configuration"], active)
                self.assertEqual(settings.validate_model_snapshot(frozen), untouched)
                self.assertEqual(frozen, untouched)
                routed = await self.completion()
                self.assertEqual(routed["models"][0], DEFAULT)
                self.assertEqual((routed["max_http_attempts"], routed["timeout_seconds"]), (2, 120))
                self.assertEqual(self.path.read_bytes(), before)

    async def test_publication_changes_only_new_announcements_and_restore_reverts_them(self):
        original = self.seed_legacy()
        state = await settings.get_model_settings()
        prior = await settings.build_model_snapshot()
        untouched = deepcopy(prior)
        cfg = deepcopy(state["configuration"])
        for model, effort in (("notice-primary", "high"), ("notice-backup", "low")):
            cfg["models"].append(dict(id=model, name=model, efforts=["default", effort], verified=True,
                                      verification_note="合成离线测试", context_tokens=32000, max_output_tokens=8192))
        cfg["tasks"][ANNOUNCEMENT] = dict(
            primary=dict(model="notice-primary", reasoning="high", max_tokens=4096),
            fallbacks=[dict(model="notice-backup", reasoning="low", max_tokens=2048)],
            max_http_attempts=2, timeout_seconds=45)
        published = await self.publish(state, cfg)
        self.assertEqual(published["configuration"]["tasks"][ANNOTATION], original["tasks"][ANNOTATION])
        self.assertEqual(json.loads(self.path.read_bytes())["history"][0]["configuration"], original)

        with bind_llm_model_snapshot(prior):
            self.assertEqual((await self.completion())["models"][0], DEFAULT)
        self.assertEqual(prior, untouched)
        routed = await self.completion()
        self.assertEqual(routed["model_task_key"], ANNOUNCEMENT)
        self.assertEqual(routed["model_config_version"], published["version"])
        self.assertEqual((routed["max_http_attempts"], routed["timeout_seconds"]), (2, 45))
        self.assertEqual(tuple(routed["models"]), ("notice-primary", "notice-backup"))
        self.assertEqual((routed["reasoning_effort"], routed["max_tokens"]), ("high", 4096))
        self.assertEqual([(c["model"], c["reasoning"], c["max_tokens"]) for c in routed["candidate_settings"]],
                         [("notice-primary", "high", 4096), ("notice-backup", "low", 2048)])
        annotate = AsyncMock(return_value=("合成译文", "mock"))
        await settings.call_model(annotate, ANNOTATION, [])
        self.assertEqual(annotate.await_args.kwargs["models"][0], "synthetic-annotation")

        before = self.path.read_bytes()
        for scope in ("full", "tasks_only"):
            imported = await settings.import_model_settings_draft(ImportModelSettingsRequest(
                expected_revision=published["revision"], payload=original, scope=scope))
            draft = imported["configuration"]
            self.assertEqual(draft["tasks"][ANNOUNCEMENT], published["configuration"]["tasks"][ANNOUNCEMENT])
            self.assertTrue({"notice-primary", "notice-backup"} <= {m["id"] for m in draft["models"]})
        restored = await settings.restore_model_settings(
            4, RestoreModelSettingsRequest(expected_revision=published["revision"]))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((await self.completion())["models"][0], "notice-primary")
        await self.publish(published, restored["configuration"], restored_from=4)
        self.assertEqual((await self.completion())["models"][0], DEFAULT)
        self.assertEqual(prior, untouched)
