"""Reruns inherit their base version's mode; all persistence uses synthetic data."""
from contextlib import ExitStack
from copy import deepcopy
import json
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.services import report_history, report_versions, survey_service
from app.services.report_modes import freeze_report_inputs, mode_fields
from app.storage import history as history_storage, sessions as session_storage
from app.storage.prompts import DEFAULT_PROMPTS
from tests.test_duplicate_report_flow import (
    LOGIN, TemporaryDuplicateRuntimeMixin, _fingerprint_session, _snapshot,
)
from tests.test_report_postwrite_audit import session
from tests.test_report_postwrite_flow import events, runtime
from tests.test_survey_report_versions import _base_session, _event_payloads, _isolated_report_runtime, _writer


class ReportRerunStyleTests(TemporaryDuplicateRuntimeMixin, unittest.IsolatedAsyncioTestCase):
    def _archive_modes(self, *styles):
        history_id = str(uuid.uuid4())
        source = _fingerprint_session(include_plan=True)
        for index, style in enumerate(styles, 1):
            mode = "quick" if style == "quick" else "insight"
            source.update(mode_fields(mode))
            source.update({"mode": "standard", "analysis_mode": "qualitative"})
            snapshot = {**_snapshot(f"原报告 V{index}"), "report_style": style,
                        "report_mode": mode, "report_status": "complete",
                        "input_snapshot": freeze_report_inputs(source)}
            report_versions.append_report_version(
                source, snapshot, kind="initial" if index == 1 else "regenerate",
                base_version=None if index == 1 else index - 1,
            )
        entry = report_history.save_to_history(history_id, source)
        return history_id, entry

    def _prepare(self, history_id, *, base_version=None, stale_style=None, stale_mode=None, enabled=True):
        fresh = _fingerprint_session()
        if stale_style is not None:
            fresh["pending_report_style"] = stale_style
        if stale_mode is not None:
            fresh.update(mode_fields(stale_mode))
            fresh["analysis_mode"] = "quantitative" if stale_mode == "statistics" else "qualitative"
            fresh["mode"] = "quantitative" if stale_mode == "statistics" else "standard"
        session_id = self._new_session(fresh)
        with patch.object(survey_service, "is_quick_report_enabled", return_value=enabled):
            prepared = survey_service.prepare_duplicate_report_rerun(
                session_id, LOGIN, history_id=history_id, base_version=base_version,
            )
        return session_id, prepared

    def _entry(self, history_id):
        return next(entry for entry in history_storage._load_history() if entry["id"] == history_id)

    async def _generate(self, session_id, *, expected_style, enabled=True, stale_style=None, stale_mode=None,
                        generation_kind="initial", base_version=None):
        ready = session_storage.get_session(session_id)
        ready["stats_md"] = "有效样本(总计):总体=1"
        ready["open_text"] = {}
        if stale_style is not None:
            ready["pending_report_style"] = stale_style
        if stale_mode is not None:
            ready["report_mode"] = stale_mode
        session_storage.save_session(session_id, ready)
        writer = _writer("重生成完整报告")
        runtime = _isolated_report_runtime(ready, writer)
        with runtime, ExitStack() as stack:
            # Keep the model/rendering substitutes, but exercise real isolated
            # session persistence and the atomic append to the same history card.
            stack.enter_context(patch.object(survey_service, "get_session", session_storage.get_session))
            stack.enter_context(patch.object(survey_service, "save_session", session_storage.save_session))
            stack.enter_context(patch.object(survey_service, "is_quick_report_enabled", return_value=enabled))
            stack.enter_context(patch.object(survey_service, "_get_prompt_text", side_effect=lambda key: DEFAULT_PROMPTS[key]["current"]))
            events = _event_payloads([
                event async for event in survey_service.report_stream(session_id, None,
                    generation_kind=generation_kind, base_version=base_version)
            ])
        return events, writer

    async def test_older_insight_version_reuses_its_own_plan_when_active_plan_changed(self):
        history_id, _ = self._archive_modes("full", "full")
        original_plan = deepcopy(report_versions.resolve_report_version(self._entry(history_id), 1)["input_snapshot"]["plan"])
        def change_active_plan(history):
            entry = next(item for item in history if item["id"] == history_id)
            changed = {**deepcopy(entry["plan"]), "analysis_focus": {"core_question": "新版本的研究重点"}}
            entry["plan"] = changed
            entry["report_versions"][1]["input_snapshot"]["plan"] = deepcopy(changed)
        history_storage.mutate_history(change_active_plan)
        session_id, _ = self._prepare(history_id, base_version=1)
        self.assertEqual(session_storage.get_session(session_id)["plan"], original_plan)
        events, _ = await self._generate(session_id, expected_style="full")
        self.assertFalse([event for event in events if event["type"] == "error"], events)
        self.assertEqual(report_versions.resolve_report_version(self._entry(history_id), 3)["input_snapshot"]["plan"], original_plan)

    async def test_legacy_report_without_mode_inherits_full_and_preserves_v1(self):
        history_id, _ = self._archive_modes("full")

        def make_legacy(history):
            entry = next(item for item in history if item["id"] == history_id)
            for field in ("report_versions", "report_style", "report_mode", "input_snapshot", "active_report_version", "next_report_version"):
                entry.pop(field, None)

        history_storage.mutate_history(make_legacy)
        original = report_versions.resolve_report_version(self._entry(history_id), 1)
        session_id, _ = self._prepare(history_id, stale_style="quick", enabled=False)
        self.assertEqual(session_storage.get_session(session_id)["pending_report_style"], "full")
        events, _ = await self._generate(session_id, expected_style="full", enabled=False)
        self.assertFalse([event for event in events if event["type"] == "error"], events)
        after = self._entry(history_id)
        self.assertEqual(report_versions.resolve_report_version(after, 1), original)
        self.assertEqual(report_versions.resolve_report_version(after, 2)["report_style"], "full")

    async def test_new_quick_regeneration_freezes_original_background_and_selected_version(self):
        source = {**session(), "report_mode": "quick",
                  "qualitative_context": {"analysis_approach": "原分析思路"}}
        with runtime(source):
            first = events([event async for event in survey_service.report_stream("rerun-current", None)])
            base = next(event for event in first if event["type"] == "report_done")
            source["qualitative_context"]["analysis_approach"] = "后来编辑的思路"
            second = events([event async for event in survey_service.report_stream(
                "rerun-current", None, generation_kind="regenerate", base_version=1, instruction="补充说明")])
        done = next(event for event in second if event["type"] == "report_done")
        self.assertEqual((done["version"], done["base_version"], done["report_mode"], done["report_style"]),
                         (2, 1, "quick", "full"))
        self.assertEqual(base["input_snapshot"], done["input_snapshot"])
        self.assertEqual(source["report_versions"][0]["report_md"], base["report_md"])
        self.assertEqual(source["report_versions"][1]["instruction"], "补充说明")


if __name__ == "__main__":
    unittest.main()
