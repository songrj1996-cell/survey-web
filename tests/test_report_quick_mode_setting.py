"""Quick summaries are available independently of retired platform settings."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.routers import settings_api, survey as survey_router
from app.services import report_versions, survey_service
from app.storage import settings as settings_storage
from tests.test_report_postwrite_audit import session
from tests.test_report_postwrite_flow import events, runtime
from tests.test_survey_report_versions import _base_session


class QuickReportAvailabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="quick-platform-setting-")
        self.addCleanup(temporary.cleanup)
        self.settings_file = Path(temporary.name) / "app_settings.json"
        self.enterContext(patch.object(settings_storage, "APP_SETTINGS_FILE", str(self.settings_file)))

    def test_options_default_open_and_ignore_old_values_and_environment(self):
        sess = _base_session()
        with patch.object(survey_service, "get_session", return_value=sess):
            self.assertTrue(survey_service.report_style_options("session")["quick_enabled"])
            self.assertFalse(self.settings_file.exists())
            for env_value, old_value in (("true", False), ("false", False), ("false", True)):
                with self.subTest(env=env_value, old=old_value), patch.dict(
                    os.environ, {"REPORT_QUICK_MODE_ENABLED": env_value}
                ):
                    self.settings_file.write_text(json.dumps({"report_quick_mode_enabled": old_value}), encoding="utf-8")
                    before = self.settings_file.read_bytes()
                    self.assertTrue(survey_service.report_style_options("session")["quick_enabled"])
                    self.assertEqual(self.settings_file.read_bytes(), before)
            self.assertEqual(survey_service._validate_report_style("full"), "full")
            with self.assertRaises(HTTPException):
                survey_service._validate_report_style("quick")

    def test_switching_from_statistics_to_quick_is_allowed_for_survey(self):
        sess = {**session(), "report_mode": "statistics", "mode": "quantitative",
                "analysis_mode": "quantitative", "pending_report_style": "full"}
        with patch.object(survey_service, "get_session", return_value=sess), patch.object(
            survey_service, "save_session"
        ) as save:
            self.assertTrue(survey_service.report_style_options("session")["quick_enabled"])
            result = survey_service.set_survey_analysis_settings("session", report_mode="quick")
            self.assertEqual(result["report_mode"], "quick")
            self.assertEqual(result["analysis_mode"], "qualitative")
            self.assertEqual(result["pending_report_style"], "full")
            save.assert_called_once()

    def test_external_statistics_and_non_survey_modes_do_not_offer_quick(self):
        for fields, fixed, status in (
            ({"mode": "crosstab"}, "statistics", 409),
            ({"mode": "standard", "stats_source": "external_crosstab"}, "statistics", 409),
            ({"mode": "comment"}, None, 400),
            ({"mode": "interview"}, None, 400),
            ({"mode": "annotate"}, None, 400),
        ):
            sess = {**_base_session(), **fields}
            with self.subTest(fields=fields), patch.object(survey_service, "get_session", return_value=sess):
                options = survey_service.report_style_options("session")
                self.assertFalse(options["quick_enabled"])
                self.assertEqual(options["fixed_mode"], fixed)
                with self.assertRaises(HTTPException) as denied:
                    survey_service.set_survey_analysis_settings("session", report_mode="quick")
                self.assertEqual(denied.exception.status_code, status)

    def test_stale_admin_client_cannot_reconfigure_quick_through_settings_api(self):
        settings_storage._save_app_settings({**settings_storage.DEFAULT_APP_SETTINGS, "report_quick_mode_enabled": False})
        app = FastAPI()
        app.include_router(settings_api.router)
        app.include_router(survey_router.router)
        app.dependency_overrides[survey_router.legacy_route_access] = lambda: None
        with TestClient(app) as client, ExitStack() as stack:
            stack.enter_context(patch.object(settings_api, "_require_settings_access", new=AsyncMock(return_value=None)))
            audit = stack.enter_context(patch.object(settings_api, "audit_log", new=AsyncMock()))
            stack.enter_context(patch.object(survey_router, "require_session_request_access", new=AsyncMock()))
            stack.enter_context(patch.object(survey_service, "get_session", return_value=_base_session()))
            self.assertNotIn("report_quick_mode_enabled", client.get("/api/app-settings").json())
            response = client.patch("/api/app-settings", json={"report_quick_mode_enabled": True})
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("report_quick_mode_enabled", response.json())
            options = client.get("/api/report/session/options")
            self.assertEqual(options.status_code, 200)
            self.assertTrue(options.json()["quick_enabled"])
            self.assertEqual(audit.await_args.args[3], "平台设置未变更")
        self.assertIs(json.loads(self.settings_file.read_text(encoding="utf-8"))["report_quick_mode_enabled"], False)

    async def test_old_disabled_value_allows_confirmation_generation_and_rerun(self):
        self.settings_file.write_text(json.dumps({"report_quick_mode_enabled": False}), encoding="utf-8")
        before = self.settings_file.read_bytes()
        sess = {**session(), "report_mode": "quick"}
        with runtime(sess), patch.object(survey_service, "save_analysis_preset", return_value=None):
            self.assertEqual(survey_service.validate_plan_ready("quick"), "standard")
            survey_service.validate_plan_confirm_ready("quick")
            confirmed = survey_service.confirm_survey_plan("quick", None)
            self.assertTrue(confirmed["approved"])
            self.assertFalse(survey_service.validate_report_ready("quick"))
            initial = events([event async for event in survey_service.report_stream("quick", None)])
            regenerated = events([event async for event in survey_service.report_stream(
                "quick", None, generation_kind="regenerate", base_version=1)])
        for version, result in enumerate((initial, regenerated), 1):
            self.assertFalse([event for event in result if event["type"] == "error"], result)
            done = next(event for event in result if event["type"] == "report_done")
            self.assertEqual((done["version"], done["report_mode"], done["report_style"]), (version, "quick", "full"))

        history = {**sess, "id": "history-quick", "owner_key": "email:owner@example.com"}
        with (
            patch.object(survey_service, "_load_history", return_value=[history]),
            patch.object(survey_service, "new_session", return_value="historical-rerun"),
            patch.object(survey_service, "save_session") as save,
        ):
            sid = survey_service.prepare_report_history_session(
                "history-quick", {"email": "owner@example.com"}, base_version=1)
        self.assertEqual(sid, "historical-rerun")
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0], sid)
        reopened = save.call_args.args[1]
        self.assertEqual((reopened["report_mode"], reopened["rerun_base_version"]), ("quick", 1))
        self.assertEqual(
            report_versions.resolve_report_version(reopened, 1)["input_snapshot"],
            report_versions.resolve_report_version(history, 1)["input_snapshot"],
        )
        self.assertEqual(self.settings_file.read_bytes(), before)
