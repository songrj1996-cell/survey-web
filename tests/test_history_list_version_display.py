from copy import deepcopy
import hashlib
import json
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import config, security
from app.routers import history as history_router
from app.services import auth, history_service
from app.services.report_versions import report_version_summaries
from app.storage import history as history_storage


def history_entry(hist_id="survey-1", **fields):
    return {
        "id": hist_id,
        "report_no": "R-001",
        "filename": "survey.xlsx",
        "title": "Synthetic survey",
        "created_at": "2026-12-02T15:25:00+08:00",
        "mode": "survey",
        "report_md": "# Synthetic survey",
        "qa_messages": [],
        **fields,
    }


def version_entry(**fields):
    return history_entry(
        report_mode="insight",
        report_md="# Version two",
        active_report_version="v2",
        report_versions=[
            {
                "version": "V2",
                "kind": "regenerate",
                "base_version": "1",
                "instruction": "补充说明",
                "rerun_details": {"target_label": "主题一", "changed_sections": ["主题一"]},
                "report_md": "# Version two",
                "report_duration_seconds": 12.5,
            },
            {
                "version": 1,
                "kind": "initial",
                "report_mode": "insight",
                "report_md": "# Version one",
                "qa_context_md": "synthetic-context-body",
                "qa_messages": [
                    {"role": "user", "content": "synthetic-question-body"},
                    {"role": "assistant", "content": "synthetic-answer-body"},
                ],
                "input_snapshot": {"marker": "synthetic-frozen-input"},
            },
        ],
        **fields,
    )


class HistoryListVersionDisplayTests(unittest.TestCase):
    def setUp(self):
        for module in (config, security, auth):
            self.enterContext(patch.object(module, "FEISHU_LOGIN_REQUIRED", False))

    def get_list(self, *entries):
        before = deepcopy(entries)
        with patch.object(history_service, "_load_history_with_report_numbers", return_value=entries):
            result = history_service.get_history_list(None)
        self.assertEqual(entries, before)
        return result

    def test_legacy_single_version_report_mode_uses_explicit_mode_then_statistics_fallback(self):
        cases = [
            ({"report_mode": "quick", "input_snapshot": {"report_engine": "postwrite-v1"}}, "quick"),
            ({"report_mode": "insight", "report_focus": "statistics"}, "insight"),
            ({"report_mode": "statistics"}, "statistics"),
            ({"mode": "crosstab"}, "statistics"),
            ({"mode": "quantitative"}, "statistics"),
            ({"report_focus": "statistics"}, "statistics"),
            ({"report_mode": "old"}, "legacy"),
            ({}, "legacy"),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                item, = self.get_list(history_entry(**fields))
                self.assertEqual(item["display_report_mode"], expected)
                card, = item["version_cards"]
                self.assertEqual(card["display_report_mode"], expected)
                self.assertTrue(card["is_active"])

    def test_unversioned_entries_have_empty_display_fields(self):
        entries = [history_entry(mode=mode) for mode in ("comment", "interview", "annotate")]
        entries.append(history_entry(report_md=""))
        for item in self.get_list(*entries):
            self.assertEqual(item["display_report_mode"], "")
            self.assertEqual(item["version_cards"], [])
            self.assertEqual(item["qa_versions"], [])
            self.assertEqual(item["source_group_key"], "")
            self.assertEqual(item["source_group_label"], "")

    def test_version_cards_are_safe_and_qa_in_old_versions_does_not_change_active_qa(self):
        entry = version_entry()
        item, = self.get_list(entry)
        self.assertEqual(item["display_report_mode"], "legacy")
        self.assertFalse(item["has_qa"])
        self.assertEqual(item["qa_count"], 0)
        self.assertEqual(item["qa_versions"], [1])
        v1, v2 = item["version_cards"]
        self.assertEqual(v1, {
            "version": 1,
            "kind": "initial",
            "base_version": None,
            "display_report_mode": "insight",
            "created_at": entry["created_at"],
            "report_duration_seconds": None,
            "instruction": "",
            "rerun_details": {},
            "qa_count": 1,
            "has_qa": True,
            "is_active": False,
        })
        self.assertEqual(v2, {
            "version": 2,
            "kind": "regenerate",
            "base_version": 1,
            "display_report_mode": "legacy",
            "created_at": entry["created_at"],
            "report_duration_seconds": 12.5,
            "instruction": "补充说明",
            "rerun_details": {"target_label": "主题一", "changed_sections": ["主题一"]},
            "qa_count": 0,
            "has_qa": False,
            "is_active": True,
        })
        self.assertEqual(item["report_duration_seconds"], 12.5)
        self.assertEqual(item["report_versions"], report_version_summaries(entry))
        self.assertEqual(item["versions"], item["report_versions"])
        v2["rerun_details"]["changed_sections"].clear()
        self.assertEqual(entry["report_versions"][0]["rerun_details"]["changed_sections"], ["主题一"])
        cards_json = json.dumps(item["version_cards"])
        for excluded in (
            "report_md", "qa_context_md", "qa_messages", "input_snapshot",
            "synthetic-context-body", "synthetic-question-body", "synthetic-answer-body", "synthetic-frozen-input",
        ):
            self.assertNotIn(excluded, cards_json)

    def test_metadata_in_each_snapshot_takes_precedence_over_entry_fallback(self):
        entry = version_entry(mode="quantitative")
        entry["report_versions"].insert(0, {
            "version": 3,
            "kind": "regenerate",
            "report_mode": "quick",
            "report_md": "# Version three",
            "input_snapshot": {"report_engine": "postwrite-v1"},
            "analyst_conv_id": "synthetic-conversation",
        })
        item, = self.get_list(entry)
        self.assertEqual(item["display_report_mode"], "statistics")
        self.assertEqual(
            [card["display_report_mode"] for card in item["version_cards"]],
            ["insight", "statistics", "quick"],
        )
        self.assertEqual(item["qa_versions"], [1, 3])
        self.assertTrue(item["version_cards"][2]["has_qa"])
        self.assertEqual(item["version_cards"][2]["qa_count"], 0)

    def test_entry_qa_keeps_existing_semantics_for_legacy_single_version(self):
        entry = history_entry(qa_messages=[{"role": "assistant", "content": "Synthetic answer"}])
        item, = self.get_list(entry)
        self.assertTrue(item["has_qa"])
        self.assertEqual(item["qa_count"], 0)
        self.assertEqual(item["qa_versions"], [])
        entry["analyst_conv_id"] = "synthetic-conversation"
        item, = self.get_list(entry)
        self.assertEqual(item["qa_versions"], [1])

    def test_group_keys_use_family_then_hash_then_name_then_entry(self):
        file_sha = "a" * 64
        family = "fam_synthetic-identifier"
        entries = [
            history_entry("file-1", filename="a.xlsx", file_sha256=file_sha),
            history_entry("file-2", filename="b.xlsx", file_sha256=file_sha, questionnaire_family_ref={"family_id": " "}),
            history_entry("family-1", file_sha256=file_sha, questionnaire_family_ref={"family_id": family}),
            history_entry("family-2", file_sha256="b" * 64, questionnaire_family_ref={"family_id": family}),
            history_entry("name-1", filename=" Survey.XLSX ", file_sha256="invalid"),
            history_entry("name-2", filename="survey.xlsx"),
            history_entry("unknown-1", filename="unknown"),
            history_entry("unknown-2", filename=" Unknown "),
            history_entry("empty", filename=""),
        ]
        items = self.get_list(*entries)
        keys = [
            "file:" + file_sha, "file:" + file_sha, "family:" + family, "family:" + family,
            "name:survey.xlsx", "name:survey.xlsx", "entry:unknown-1", "entry:unknown-2", "entry:empty",
        ]
        for item, raw_key in zip(items, keys, strict=True):
            expected = "grp_" + hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:16]
            self.assertEqual(item["source_group_key"], expected)
        self.assertEqual(items[0]["source_group_label"], "a.xlsx")
        self.assertEqual(items[-1]["source_group_label"], "文件未记录")
        self.assertNotIn(file_sha, json.dumps(items))
        self.assertNotIn(family, json.dumps(items))

    def test_existing_version_detail_route_uses_explicit_selection_and_original_summary_contract(self):
        entry = version_entry()
        app = FastAPI()
        app.include_router(history_router.router)
        with (
            patch.object(history_service, "_load_history_with_report_numbers", return_value=[entry]),
            patch.object(history_storage, "_load_history", return_value=[entry]),
            patch.object(history_router, "audit_log", new_callable=AsyncMock),
            TestClient(app) as client,
        ):
            listed = client.get("/api/history")
            selected = client.get("/api/history/survey-1?version=1")
            default = client.get("/api/history/survey-1")
            missing = client.get("/api/history/survey-1?version=99")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()[0]["qa_versions"], [1])
        self.assertEqual(selected.status_code, 200)
        self.assertEqual(selected.json()["selected_version"], 1)
        self.assertEqual(selected.json()["active_report_version"], 2)
        self.assertEqual(selected.json()["report_md"], "# Version one")
        self.assertEqual(selected.json()["qa_messages"], entry["report_versions"][1]["qa_messages"])
        self.assertEqual(default.status_code, 200)
        self.assertEqual(default.json()["selected_version"], 2)
        self.assertEqual(default.json()["report_md"], "# Version two")
        self.assertEqual(missing.status_code, 404)
        expected_summaries = report_version_summaries(entry)
        self.assertEqual(listed.json()[0]["report_versions"], expected_summaries)
        self.assertEqual(selected.json()["report_versions"], expected_summaries)
        self.assertEqual(set(expected_summaries[1]), {"version", "kind", "base_version", "instruction", "created_at", "title", "rerun_details"})
