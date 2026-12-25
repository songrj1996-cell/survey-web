"""Offline checks for optional image capability declarations in model settings."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.core import config
from app.core.llm_model_registry import check_configuration, fingerprint, task_catalog
from app.schemas.llm_model_catalog_sync import InterfaceModel, SyncDocument
from app.schemas.llm_model_settings import (
    CheckModelSettingsRequest, ImportModelSettingsRequest, ModelConfiguration,
    PublishModelSettingsRequest, RestoreModelSettingsRequest,
)
from app.services import llm_model_catalog_sync, llm_model_settings as service


def _fixture():
    models = [{"id": key, "name": key, "efforts": ["default"], "context_tokens": None,
               "max_output_tokens": None, "verified": True, "verification_note": "合成核实依据"}
              for key in ("main-demo", "backup-demo")]
    primary, backup = [{"model": m["id"], "reasoning": "default", "max_tokens": 2048} for m in models]
    tasks = {s["key"]: {"primary": primary.copy(), "fallbacks": [backup.copy()],
                        "timeout_seconds": None, "max_http_attempts": None} for s in task_catalog()}
    return {"models": models, "tasks": tasks}


class QAVisionSettingsTests(unittest.IsolatedAsyncioTestCase):
    def test_only_qa_tasks_show_capability_hint(self):
        tasks = task_catalog()
        expected = {"quick.qa", "survey.qa", "quant.qa"}
        self.assertEqual({s["key"] for s in tasks if s["requires_vision"]}, expected)
        for s in tasks:
            if s["key"] in expected:
                self.assertIn("图片识别", s["capability_hint"])
            else:
                self.assertEqual(s["capability_hint"], "")

    def test_legacy_snapshot_preserves_original_shape_and_fingerprint(self):
        old = _fixture()
        self.assertEqual(ModelConfiguration.model_validate(old).model_dump(), old)
        snapshot = {"configuration": old, "configuration_sha256": fingerprint(old), "version": 3}
        self.assertEqual(service.validate_model_snapshot(snapshot), snapshot)
        altered = deepcopy(snapshot)
        altered["configuration"]["models"][0]["supports_vision"] = True
        with self.assertRaises(ValueError):
            service.validate_model_snapshot(altered)

    def test_vision_is_strict_and_advisory_for_both_candidates(self):
        cfg = _fixture()
        for declaration in (None, False, True):
            cfg["models"][0]["supports_vision"] = declaration
            checked = ModelConfiguration.model_validate(cfg).model_dump()
            self.assertEqual(checked, cfg)
            result = check_configuration(checked, checked)
            self.assertTrue(result["valid"])
            self.assertEqual(len(result["vision_warnings"]), 3)
            for warning in result["vision_warnings"]:
                self.assertIn(warning, result["warnings"])
                self.assertIn("备用模型 1 backup-demo", warning)
                self.assertEqual("主模型 main-demo" in warning, declaration is not True)
        cfg["models"][1]["supports_vision"] = True
        self.assertEqual(check_configuration(cfg, cfg)["warnings"], [])
        for invalid in (1, "false"):
            cfg["models"][0]["supports_vision"] = invalid
            with self.assertRaises(ValidationError):
                ModelConfiguration.model_validate(cfg)

    def test_catalog_sync_preserves_manual_vision_declaration(self):
        cfg = _fixture()
        cfg["models"][0]["supports_vision"] = True
        cfg["models"][1]["supports_vision"] = False
        updated, _, _ = llm_model_catalog_sync._calculate(
            cfg, SyncDocument().model_dump(),
            {"main-demo": InterfaceModel(input_capabilities=["text"]).model_dump(),
             "backup-demo": InterfaceModel(input_capabilities=["image"]).model_dump()},
            [], "2026-01-02T10:00:00+08:00")
        self.assertEqual([m["supports_vision"] for m in updated["models"]], [True, False])

    async def test_publish_import_and_restore_keep_declarations_without_blocking(self):
        with (TemporaryDirectory() as folder,
              patch.object(config, "LLM_MODEL_SETTINGS_FILE", str(Path(folder) / "models.json")),
              patch.object(config, "LLM_MODEL_CATALOG_SYNC_FILE", str(Path(folder) / "sync.json")),
              patch.object(service, "environment_defaults", side_effect=_fixture),
              patch.object(service, "runtime_log")):
            original = await service.get_model_settings()
            draft = deepcopy(original["configuration"])
            draft["models"][0]["supports_vision"] = True
            draft["models"][1]["supports_vision"] = False
            args = {"expected_revision": original["revision"], "configuration": draft}
            check = await service.check_model_settings(CheckModelSettingsRequest(**args))
            self.assertTrue(check["valid"])
            self.assertEqual(len(check["vision_warnings"]), 3)
            await service.publish_model_settings(PublishModelSettingsRequest(**args), "合成管理员")
            saved = await service.get_model_settings()
            self.assertEqual(saved["configuration"], draft)
            imported = await service.import_model_settings_draft(ImportModelSettingsRequest(
                expected_revision=saved["revision"], payload={"configuration": draft}))
            self.assertTrue(imported["no_change"])
            self.assertEqual(imported["configuration"], draft)
            changed = deepcopy(draft)
            changed["models"][1]["supports_vision"] = True
            published = await service.publish_model_settings(PublishModelSettingsRequest(
                expected_revision=saved["revision"], configuration=changed), "合成管理员")
            self.assertEqual(published["check"]["vision_warnings"], [])
            restored = await service.restore_model_settings(
                1, RestoreModelSettingsRequest(expected_revision=published["revision"]))
            self.assertEqual(restored["configuration"], draft)
