"""Retired settings are inert, including when already stored."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.schemas.requests import AppSettingsPatch
from app.services import settings_service
from app.storage import settings


class PostwriteSettingRetirementTests(unittest.TestCase):
    def test_retired_flags_are_hidden_and_preserved_on_other_setting_saves(self):
        for old in (True, False):
            with self.subTest(old=old), tempfile.TemporaryDirectory() as directory:
                file = Path(directory) / "app_settings.json"
                retired = {"report_postwrite_enabled": old, "report_quick_mode_enabled": old}
                file.write_text(json.dumps({**settings.DEFAULT_APP_SETTINGS, **retired}), encoding="utf-8")
                before = file.read_bytes()
                with patch.object(settings, "APP_SETTINGS_FILE", str(file)):
                    displayed = settings_service.get_app_settings_for_display()
                    self.assertTrue(retired.keys().isdisjoint(displayed))
                    self.assertEqual(file.read_bytes(), before)
                    updated, detail = settings_service.update_app_settings(
                        AppSettingsPatch(google_forms_entry_enabled=True, report_quick_mode_enabled=not old)
                    )
                self.assertTrue(retired.keys().isdisjoint(updated))
                self.assertIs(updated["google_forms_entry_enabled"], True)
                self.assertEqual(detail, "Google Link 入口：开启")
                persisted = json.loads(file.read_text(encoding="utf-8"))
                self.assertEqual(persisted, {**settings.DEFAULT_APP_SETTINGS, **retired, "google_forms_entry_enabled": True})

    def test_request_schema_has_no_retired_switches(self):
        self.assertNotIn("report_postwrite_enabled", AppSettingsPatch.model_fields)
        self.assertNotIn("report_quick_mode_enabled", AppSettingsPatch.model_fields)
