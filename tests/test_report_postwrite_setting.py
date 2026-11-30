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
    def test_retired_flag_is_inert_and_preserved_on_other_setting_saves(self):
        for old in (True, False):
            with self.subTest(old=old), tempfile.TemporaryDirectory() as directory:
                file = Path(directory) / "app_settings.json"
                file.write_text(json.dumps({"report_postwrite_enabled": old}), encoding="utf-8")
                with patch.object(settings, "APP_SETTINGS_FILE", str(file)):
                    self.assertNotIn("report_postwrite_enabled", settings_service.get_app_settings_for_display())
                    self.assertFalse(settings_service.is_quick_report_enabled())
                    updated, _ = settings_service.update_app_settings(AppSettingsPatch(report_quick_mode_enabled=True))
                    self.assertNotIn("report_postwrite_enabled", updated)
                    self.assertTrue(settings_service.is_quick_report_enabled())
                self.assertIs(json.loads(file.read_text(encoding="utf-8"))["report_postwrite_enabled"], old)

    def test_request_schema_has_no_independent_postwrite_switch(self):
        self.assertNotIn("report_postwrite_enabled", AppSettingsPatch.model_fields)
