import hashlib
import json
import os
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import DEFAULT_UPLOAD_GUIDE, REPORT_WRITER_READER_FACING_REQUIREMENT
from app.routers import settings_api
from app.schemas.interview_v2_report import (
    InterviewV2ReportApproveRequest,
    InterviewV2ReportResponse,
    InterviewV2ReportSectionMutationResponse,
    InterviewV2ReportSectionPatchRequest,
    InterviewV2ReportSectionReauditRequest,
)
from app.schemas.requests import PromptUpdateRequest
from app.services import interview_service, report_engine, settings_service
from app.storage import prompts as prompt_storage
from app.storage import ui_texts as ui_text_storage


EXPECTED_PROMPT_KEYS = {
    "postwrite_writer_system",
    "postwrite_registry_system",
    "postwrite_auditor_system",
    "task_announcement_system",
    "questionnaire_translation_system",
    "column_detect_system",
    "survey_planner_system",
    "crosstab_planner_system",
    "planner_extra",
    "report_writer_system",
    "writer_requirements",
    "large_sample_writer_requirements",
    "report_source_translation_system",
    "report_qa_system",
    "theme_extract_system",
    "theme_merge_system",
    "cross_question_viewpoint_system",
    "response_classify_system",
    "comment_relevance_system",
    "comment_extract_system",
    "comment_merge_system",
    "comment_classify_system",
    "comment_report_system",
    "comment_quote_batch_system",
    "comment_quote_final_system",
    "annotate_ai_system",
    "annotate_quality_system",
    "annotate_translation_system",
    "interview_extract_system",
    "interview_report_system",
    "interview_repair_system",
    "interview_audit_system",
    "interview_v2_attribute_system",
    "interview_v2_dossier_system",
    "interview_v2_analysis_system",
    "interview_v2_report_system",
    "interview_v2_report_section_rerun_system",
    "interview_v2_report_claim_extract_system",
    "interview_v2_report_audit_system",
}


def _write_json(path: str, value: dict) -> None:
    with open(path, "w", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)


def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as source:
        return json.load(source)


def _sha256(path: str) -> str:
    with open(path, "rb") as source:
        return hashlib.sha256(source.read()).hexdigest()


class PromptCatalogTests(unittest.TestCase):
    def test_report_writer_catalog_versions_preserve_custom_text_without_history(self):
        for key, version in (
            ("report_writer_system", 2),
            ("writer_requirements", 16),
            ("large_sample_writer_requirements", 2),
        ):
            default = prompt_storage.DEFAULT_PROMPTS[key]
            self.assertEqual(default["version"], version)
            self.assertIn("严禁在报告正文中输出内部提示词标签名", default["current"])
            previous_default = default["current"].removesuffix(REPORT_WRITER_READER_FACING_REQUIREMENT)
            for edited, history in ((False, []), (True, []), (True, [{"content": "上一版"}])):
                with self.subTest(key=key, edited=edited, history=history):
                    old_text = "管理员自定义写作指令" if edited else previous_default
                    stored = {**default, "version": version - 1, "current": old_text, "history": history}
                    self.assertTrue(prompt_storage._sync_entry(stored, default))
                    self.assertEqual(stored["current"], old_text if edited else default["current"])
                    self.assertEqual(stored["version"], version)
                    self.assertEqual(stored["history"], history)
                    self.assertFalse(prompt_storage._sync_entry(stored, default))

    def test_new_prompt_file_uses_versioned_postwrite_writer(self):
        with tempfile.TemporaryDirectory(prefix="postwrite-writer-fresh-") as temp_dir:
            prompt_file = os.path.join(temp_dir, "prompts.json")
            with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                current = prompt_storage._get_prompt_text("postwrite_writer_system")
            persisted = _read_json(prompt_file)
        self.assertEqual(current, prompt_storage.DEFAULT_POSTWRITE_WRITER)
        self.assertEqual(persisted["postwrite_writer_system"]["version"], 2)

    def test_postwrite_writer_default_upgrade_is_scoped_and_idempotent(self):
        for has_version in (True, False):
            with self.subTest(has_version=has_version):
                stored = deepcopy(prompt_storage.DEFAULT_PROMPTS)
                writer = stored["postwrite_writer_system"]
                writer.update(current=prompt_storage.DEFAULT_POSTWRITE_WRITER_V1, version=1)
                if not has_version:
                    writer.pop("version")
                stored["future_prompt"] = {"current": "leave this custom entry alone"}
                untouched = {key: value for key, value in stored.items() if key != "postwrite_writer_system"}
                with tempfile.TemporaryDirectory(prefix="postwrite-writer-upgrade-") as temp_dir:
                    prompt_file = os.path.join(temp_dir, "prompts.json")
                    _write_json(prompt_file, stored)
                    with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                        first = prompt_storage._load_prompts()
                        first_hash = _sha256(prompt_file)
                        second = prompt_storage._load_prompts()
                    self.assertEqual(first_hash, _sha256(prompt_file))
                self.assertEqual(first, second)
                self.assertEqual(first["postwrite_writer_system"]["current"], prompt_storage.DEFAULT_POSTWRITE_WRITER)
                self.assertEqual(first["postwrite_writer_system"]["version"], 2)
                self.assertEqual(first["postwrite_writer_system"]["history"], [])
                self.assertEqual({key: first[key] for key in untouched}, untouched)

    def test_postwrite_writer_upgrade_preserves_custom_or_explicit_history(self):
        history = [{"ts": "2026-10-01", "content": "previous selection", "note": "manual choice"}]
        for current, prior_history in (
            ("CUSTOM_WRITER_WITHOUT_HISTORY", []),
            ("CUSTOM_WRITER_WITH_HISTORY", history),
            (prompt_storage.DEFAULT_POSTWRITE_WRITER_V1, history),
        ):
            with self.subTest(current=current, history=bool(prior_history)):
                entry = deepcopy(prompt_storage.DEFAULT_PROMPTS["postwrite_writer_system"])
                entry.update(current=current, history=deepcopy(prior_history), version=1)
                with tempfile.TemporaryDirectory(prefix="postwrite-writer-custom-") as temp_dir:
                    prompt_file = os.path.join(temp_dir, "prompts.json")
                    _write_json(prompt_file, {"postwrite_writer_system": entry})
                    with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                        selected = prompt_storage._get_prompt_text("postwrite_writer_system")
                        first_hash = _sha256(prompt_file)
                        again = prompt_storage._get_prompt_text("postwrite_writer_system")
                    saved = _read_json(prompt_file)["postwrite_writer_system"]
                    self.assertEqual(first_hash, _sha256(prompt_file))
                self.assertEqual(selected, current)
                self.assertEqual(again, current)
                self.assertEqual(saved["history"], prior_history)
                self.assertEqual(saved["version"], 2)

    def test_catalog_has_41_current_non_dify_entries_in_seven_groups(self):
        catalog = prompt_storage.DEFAULT_PROMPTS

        self.assertEqual(set(catalog), EXPECTED_PROMPT_KEYS)
        self.assertEqual(len(catalog), 39)
        self.assertNotIn("upload_guide", catalog)
        self.assertNotIn("quick_writer_requirements", catalog)
        self.assertEqual(
            {entry["group"] for entry in catalog.values()},
            {
                "问卷理解与规划",
                "报告生成与追问",
                "大样本开放题",
                "评论分析",
                "数据标注",
                "访谈报告",
                "报告写作与核验",
            },
        )
        for key, entry in catalog.items():
            self.assertEqual(entry["key"], key)
            self.assertTrue(entry["editable"])
            self.assertIn(entry["kind"], {"system", "instruction"})
            self.assertTrue(entry["current"].strip())
            self.assertNotIn("dify_app", entry)
            self.assertNotIn("dify_url", entry)

    def test_legacy_prompt_file_migrates_metadata_versions_and_is_idempotent(self):
        legacy = {
            "column_detect_system": {
                "key": "column_detect_system",
                "label": "旧题型识别",
                "description": "旧说明",
                "editable": True,
                "current": "OLD_COLUMN",
                "history": [],
                "version": 1,
                "dify_app": "retired",
                "dify_url": "https://retired.invalid",
            },
            "survey_planner_system": {
                "key": "survey_planner_system",
                "current": "OLD_PLANNER",
                "history": [],
                "version": 1,
            },
            "writer_requirements": {
                "key": "writer_requirements",
                "current": "OLD_WRITER",
                "history": [],
                "version": 10,
            },
            "planner_extra": {
                "key": "planner_extra",
                "current": "CUSTOM_PLANNER_EXTRA",
                "history": [{"ts": "2026-01-01", "content": "old", "note": "custom"}],
                "version": 2,
            },
            "future_prompt": {"current": "keep me"},
            "dify_analyst_system": {"current": "retired but retained by generic loader"},
        }
        with tempfile.TemporaryDirectory(prefix="prompt-catalog-test-") as temp_dir:
            prompt_file = os.path.join(temp_dir, "prompts.json")
            _write_json(prompt_file, legacy)
            with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                migrated = prompt_storage._load_prompts()
                first_hash = _sha256(prompt_file)
                second = prompt_storage._load_prompts()
                second_hash = _sha256(prompt_file)

        self.assertEqual(first_hash, second_hash)
        self.assertEqual(migrated, second)
        self.assertTrue(EXPECTED_PROMPT_KEYS.issubset(migrated))
        self.assertEqual(
            migrated["column_detect_system"]["current"],
            prompt_storage.DEFAULT_PROMPTS["column_detect_system"]["current"],
        )
        self.assertEqual(migrated["column_detect_system"]["version"], 4)
        self.assertEqual(migrated["survey_planner_system"]["version"], 10)
        self.assertEqual(migrated["writer_requirements"]["version"], 16)
        self.assertEqual(migrated["annotate_quality_system"]["version"], 12)
        self.assertEqual(migrated["theme_extract_system"]["version"], 3)
        self.assertEqual(migrated["theme_merge_system"]["version"], 2)
        self.assertEqual(migrated["response_classify_system"]["version"], 2)
        self.assertEqual(migrated["interview_v2_report_system"]["version"], 2)
        self.assertEqual(
            migrated["interview_v2_report_claim_extract_system"]["version"], 2
        )
        self.assertEqual(migrated["writer_requirements"]["current"], "OLD_WRITER")
        self.assertEqual(migrated["planner_extra"]["current"], "CUSTOM_PLANNER_EXTRA")
        self.assertEqual(migrated["planner_extra"]["version"], 3)
        self.assertEqual(len(migrated["planner_extra"]["history"]), 1)
        self.assertNotIn("dify_app", migrated["column_detect_system"])
        self.assertNotIn("dify_url", migrated["column_detect_system"])
        self.assertEqual(migrated["future_prompt"]["current"], "keep me")
        self.assertIn("dify_analyst_system", migrated)

    def test_retired_quick_prompts_stay_in_storage_but_out_of_the_catalog(self):
        keys = {"quick_writer_requirements", "quick_question_summary_system",
                "quick_batch_summary_system", "quick_question_merge_system"}
        archived = {key: {"current": "合成旧提示词", "history": [], "version": 1} for key in keys}
        with tempfile.TemporaryDirectory(prefix="quick-prompt-isolation-") as temp_dir:
            prompt_file = os.path.join(temp_dir, "prompts.json")
            _write_json(prompt_file, archived)
            with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                saved = prompt_storage._load_prompts()
                self.assertTrue(keys.isdisjoint(prompt_storage.DEFAULT_PROMPTS))
                self.assertEqual({key: saved[key] for key in keys}, archived)
                self.assertEqual(prompt_storage._get_prompt_text("postwrite_writer_system"),
                                 prompt_storage.DEFAULT_POSTWRITE_WRITER)

    def test_retired_insight_prompts_stay_on_disk_and_out_of_writer_context(self):
        from app.services import report_engine
        archived = {
            "insight_writer_requirements": {"current": "OLD_INSIGHT_PART", "history": [], "version": 1},
            "insight_core_requirements": {"current": "OLD_INSIGHT_CORE", "history": [], "version": 1},
        }
        with tempfile.TemporaryDirectory(prefix="insight-prompt-isolation-") as temp_dir:
            prompt_file = os.path.join(temp_dir, "prompts.json")
            _write_json(prompt_file, {**deepcopy(prompt_storage.DEFAULT_PROMPTS), **archived})
            before = _sha256(prompt_file)
            plan = {"columns": [], "parts": [{"name": "概念", "column_indexes": []}]}
            with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                saved = prompt_storage._load_prompts()
                parts = report_engine._writer_parts_meta(plan, [])
                queries = [
                    report_engine._build_writer_part_context_query(
                        parts[0], part_stats_md="", open_text={}, plan=plan, headers=[],
                    ),
                    report_engine._build_writer_part_context_query(
                        parts[0], part_stats_md="", open_text={}, plan=plan, headers=[], clustered_themes={},
                    ),
                    report_engine._build_writer_core_context_query(
                        parts, [], stats_md="", viewpoint_stats_md="", bug_section="",
                    ),
                ]
                self.assertTrue(archived.keys().isdisjoint(prompt_storage.DEFAULT_PROMPTS))
                self.assertEqual({key: saved[key] for key in archived}, archived)
                for query in queries:
                    self.assertNotIn("OLD_INSIGHT_", query)
                self.assertEqual(_sha256(prompt_file), before)

    def test_version_bumps_refresh_defaults_but_preserve_custom_content(self):
        for key, previous_version in (
            ("column_detect_system", 3),
            ("survey_planner_system", 3),
            ("survey_planner_system", 5),
            ("survey_planner_system", 6),
            ("annotate_quality_system", 4),
            ("annotate_quality_system", 5),
            ("annotate_quality_system", 6),
            ("annotate_quality_system", 7),
            ("annotate_quality_system", 8),
            ("annotate_quality_system", 9),
            ("annotate_quality_system", 10),
            ("annotate_quality_system", 11),
            ("theme_extract_system", 2),
            ("theme_merge_system", 1),
            ("response_classify_system", 1),
            ("interview_v2_report_system", 1),
            ("interview_v2_report_claim_extract_system", 1),
        ):
            for customized in (False, True):
                with self.subTest(key=key, previous_version=previous_version, customized=customized):
                    stored = deepcopy(prompt_storage.DEFAULT_PROMPTS[key])
                    prior_history = [{
                        "ts": "2026-01-01",
                        "content": "earlier content",
                        "note": "customized",
                    }] if customized else []
                    old_content = f"CUSTOM_{key}" if customized else "OUTDATED_DEFAULT"
                    stored.update({
                        "current": old_content,
                        "history": prior_history,
                        "version": previous_version,
                    })
                    with tempfile.TemporaryDirectory(prefix="prompt-version-migration-") as temp_dir:
                        prompt_file = os.path.join(temp_dir, "prompts.json")
                        _write_json(prompt_file, {key: stored})
                        with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                            migrated = prompt_storage._load_prompts()
                            first_hash = _sha256(prompt_file)
                            second = prompt_storage._load_prompts()
                            second_hash = _sha256(prompt_file)
                        persisted = _read_json(prompt_file)

                    expected_content = (
                        old_content if customized else prompt_storage.DEFAULT_PROMPTS[key]["current"]
                    )
                    self.assertEqual(migrated[key]["current"], expected_content)
                    self.assertEqual(
                        migrated[key]["version"],
                        prompt_storage.DEFAULT_PROMPTS[key]["version"],
                    )
                    self.assertEqual(migrated[key]["history"], prior_history)
                    self.assertEqual(persisted[key], migrated[key])
                    self.assertEqual(migrated, second)
                    self.assertEqual(first_hash, second_hash)

    def test_sample_filter_prompt_upgrade_preserves_custom_versions_without_history(self):
        for previous_version in (7, 8, 9):
            with self.subTest(previous_version=previous_version):
                custom = {"survey_planner_system": {"current": "已定制的方案提示词", "version": previous_version}}
                with tempfile.TemporaryDirectory(prefix="survey-filter-prompt-") as temp_dir:
                    prompt_file = os.path.join(temp_dir, "prompts.json")
                    _write_json(prompt_file, custom)
                    with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                        migrated = prompt_storage._load_prompts()["survey_planner_system"]
                self.assertEqual(migrated["version"], 10)
                self.assertEqual(migrated["current"], custom["survey_planner_system"]["current"])

    def test_survey_planner_prompt_forbids_profile_as_cross_tab_question(self):
        prompt = prompt_storage.DEFAULT_PROMPTS["survey_planner_system"]["current"]

        self.assertIn("question_index", prompt)
        self.assertIn("不得指向任何 use_as_profile=true 的列", prompt)
        self.assertIn("禁止生成“画像 × 画像”", prompt)

    def test_qualitative_prompts_use_semantic_boundaries_without_count_caps(self):
        extract_prompt = prompt_storage.DEFAULT_PROMPTS["theme_extract_system"]["current"]
        merge_prompt = prompt_storage.DEFAULT_PROMPTS["theme_merge_system"]["current"]
        cross_prompt = prompt_storage.DEFAULT_PROMPTS[
            "cross_question_viewpoint_system"
        ]["current"]
        classify_prompt = prompt_storage.DEFAULT_PROMPTS["response_classify_system"]["current"]

        self.assertNotIn("5–15", extract_prompt)
        self.assertNotIn("10–25", merge_prompt)
        self.assertNotIn("1–3 个不同主题", classify_prompt)
        self.assertIn("不设置候选主题数量目标", extract_prompt)
        self.assertIn("最终主题不设置最少或最多数量", merge_prompt)
        self.assertIn("source_candidate_ids", merge_prompt)
        self.assertIn("筛选真正跨题重复出现", cross_prompt)
        self.assertIn("excluded_candidate_ids", cross_prompt)
        self.assertNotIn("最终主题不设置最少或最多数量", cross_prompt)
        self.assertIn("不设置上限", classify_prompt)

    def test_interview_v2_claim_extract_prompt_only_extracts_single_section(self):
        prompt = prompt_storage.DEFAULT_PROMPTS[
            "interview_v2_report_claim_extract_system"
        ]["current"]

        self.assertIn("单章节", prompt)
        self.assertIn("不得改写、补写、删减或重新排列正文", prompt)
        self.assertIn("evidence_roles", prompt)
        self.assertIn("support、counterexample、observation", prompt)
        self.assertIn('只返回 JSON：{"claims"', prompt)
        self.assertNotIn('只返回 JSON：{"sections"', prompt)
        with patch.object(
            prompt_storage,
            "_get_prompt_text",
            return_value="CLAIM_EXTRACT_PROMPT",
        ) as get_prompt_text:
            self.assertEqual(
                prompt_storage._get_interview_v2_report_claim_extract_system_prompt(),
                "CLAIM_EXTRACT_PROMPT",
            )
        get_prompt_text.assert_called_once_with(
            "interview_v2_report_claim_extract_system"
        )

    def test_interview_v2_section_rerun_prompt_only_rewrites_target_section(self):
        prompt = prompt_storage.DEFAULT_PROMPTS[
            "interview_v2_report_section_rerun_system"
        ]["current"]

        self.assertIn("只能重写 target_section", prompt)
        self.assertIn("不得改变章节身份", prompt)
        self.assertIn("精确 start/end", prompt)
        self.assertIn("evidence_roles", prompt)
        self.assertIn('只返回 JSON：{"section_key"', prompt)
        with patch.object(
            prompt_storage,
            "_get_prompt_text",
            return_value="SECTION_RERUN_PROMPT",
        ) as get_prompt_text:
            self.assertEqual(
                prompt_storage._get_interview_v2_report_section_rerun_system_prompt(),
                "SECTION_RERUN_PROMPT",
            )
        get_prompt_text.assert_called_once_with(
            "interview_v2_report_section_rerun_system"
        )

    def test_catalog_api_filters_unknown_and_legacy_entries(self):
        with tempfile.TemporaryDirectory(prefix="prompt-api-test-") as temp_dir:
            prompt_file = os.path.join(temp_dir, "prompts.json")
            persisted = deepcopy(prompt_storage.DEFAULT_PROMPTS)
            persisted["future_prompt"] = {"current": "hidden"}
            persisted["dify_planner_system"] = {"current": "hidden"}
            _write_json(prompt_file, persisted)
            with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                visible = settings_service.get_all_prompts()

        self.assertEqual(set(visible), EXPECTED_PROMPT_KEYS)
        report_prompt = visible["report_writer_system"]
        self.assertEqual(
            report_prompt["revision"],
            hashlib.sha256(report_prompt["current"].encode("utf-8")).hexdigest(),
        )

    def test_upload_guide_uses_code_default_and_preserves_legacy_files(self):
        scenarios = [
            ({"current": "OLD_DEFAULT", "history": []}, DEFAULT_UPLOAD_GUIDE),
            (
                {
                    "current": "CUSTOM_GUIDE",
                    "history": [{"ts": "2026-01-01", "content": "old", "note": "custom"}],
                },
                DEFAULT_UPLOAD_GUIDE,
            ),
        ]
        for legacy_entry, expected in scenarios:
            with self.subTest(expected=expected):
                with tempfile.TemporaryDirectory(prefix="upload-guide-test-") as temp_dir:
                    prompt_file = os.path.join(temp_dir, "prompts.json")
                    ui_file = os.path.join(temp_dir, "ui_texts.json")
                    _write_json(prompt_file, {"upload_guide": legacy_entry})
                    _write_json(ui_file, {})
                    with patch("builtins.open", side_effect=AssertionError("Fixed copy must not access legacy files")):
                        loaded = ui_text_storage._load_ui_texts()
                    first_hash = _sha256(ui_file)
                    loaded["upload_guide"]["current"] = "CALLER_CHANGE"
                    self.assertEqual(ui_text_storage._load_ui_texts()["upload_guide"]["current"], expected)
                    second_hash = _sha256(ui_file)

                self.assertEqual(first_hash, second_hash)

    def test_prompt_update_is_atomic_and_rejects_empty_or_noop_content(self):
        with tempfile.TemporaryDirectory(prefix="prompt-update-test-") as temp_dir:
            prompt_file = os.path.join(temp_dir, "prompts.json")
            with patch.object(prompt_storage, "PROMPTS_FILE", prompt_file):
                prompt_storage._load_prompts()
                old_value = prompt_storage._load_prompts()["report_writer_system"]["current"]
                old_revision = settings_service._prompt_revision(old_value)
                settings_service.update_prompt(
                    "report_writer_system",
                    old_value + "\n新增约束",
                    "单元测试",
                    expected_revision=old_revision,
                )
                changed = _read_json(prompt_file)
                changed_hash = _sha256(prompt_file)
                with self.assertRaises(HTTPException) as conflict:
                    settings_service.update_prompt(
                        "report_writer_system",
                        old_value + "\n过期草稿",
                        "不应覆盖",
                        expected_revision=old_revision,
                    )
                conflict_hash = _sha256(prompt_file)
                with self.assertRaises(HTTPException) as noop:
                    settings_service.update_prompt(
                        "report_writer_system",
                        old_value + "\n新增约束",
                        "不应写入",
                    )
                noop_hash = _sha256(prompt_file)
                with self.assertRaises(HTTPException) as empty:
                    settings_service.update_prompt("report_writer_system", "   ", "")

        self.assertEqual(noop.exception.status_code, 409)
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertEqual(empty.exception.status_code, 422)
        self.assertEqual(changed_hash, conflict_hash)
        self.assertEqual(changed_hash, noop_hash)
        self.assertEqual(changed["report_writer_system"]["history"][0]["content"], old_value)
        self.assertEqual(changed["report_writer_system"]["history"][0]["note"], "单元测试")

    def test_runtime_builders_read_configurable_prompt_getters(self):
        with patch.object(
            report_engine,
            "_get_large_sample_writer_requirements_base",
            return_value="CONFIGURABLE_BASE",
        ):
            large_requirements = report_engine._get_large_sample_writer_requirements(
                has_satisfaction=True,
                has_business_context=True,
            )
        self.assertTrue(large_requirements.startswith("CONFIGURABLE_BASE"))
        self.assertIn("满意度优先原则", large_requirements)
        self.assertIn("用户已提供", large_requirements)

        getter_names = (
            "_get_interview_extract_system_prompt",
            "_get_interview_report_system_prompt",
            "_get_interview_repair_system_prompt",
            "_get_interview_audit_system_prompt",
        )
        patches = [
            patch.object(interview_service, name, return_value=name)
            for name in getter_names
        ]
        for item in patches:
            item.start()
        try:
            messages = [
                interview_service._extract_messages("source", ""),
                interview_service._module_messages({}, [], [], ""),
                interview_service._module_repair_messages("report", {}, [], []),
                interview_service._audit_messages("report", {}),
            ]
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertEqual(
            [items[0]["content"] for items in messages],
            list(getter_names),
        )


class InterviewV2ReportReviewContractTests(unittest.TestCase):
    def test_section_patch_is_strict_and_defaults_to_locked(self):
        payload = InterviewV2ReportSectionPatchRequest.model_validate({
            "base_section_revision": 2,
            "content": "保留原文并重新审计。",
        })
        self.assertTrue(payload.locked)
        self.assertIsNone(payload.edit_reason)

        invalid_payloads = (
            {"base_section_revision": 0, "content": "正文"},
            {"base_section_revision": "2", "content": "正文"},
            {"base_section_revision": 2, "content": "   "},
            {"base_section_revision": 2, "content": "正文", "locked": False},
            {"base_section_revision": 2, "content": "正文", "locked": 1},
            {"base_section_revision": 2, "content": "正文", "locked": "true"},
            {"base_section_revision": 2, "content": "字" * 30001},
            {
                "base_section_revision": 2,
                "content": "正文",
                "edit_reason": "字" * 501,
            },
            {"base_section_revision": 2, "content": "正文", "unexpected": True},
        )
        for invalid in invalid_payloads:
            with self.subTest(payload=invalid):
                with self.assertRaises(ValidationError):
                    InterviewV2ReportSectionPatchRequest.model_validate(invalid)

    def test_reaudit_and_approve_requests_enforce_ids_and_decisions(self):
        report_id = "report_" + "a" * 32
        job_id = "job_" + "b" * 32
        reaudit = InterviewV2ReportSectionReauditRequest.model_validate({
            "base_section_revision": 3,
            "reaudit_job_id": job_id,
        })
        self.assertEqual(reaudit.reaudit_job_id, job_id)
        approval = InterviewV2ReportApproveRequest.model_validate({
            "base_report_version_id": report_id,
            "decision": "approved",
            "note": "证据审计通过",
        })
        self.assertEqual(approval.decision, "approved")

        for model, invalid in (
            (
                InterviewV2ReportSectionReauditRequest,
                {"base_section_revision": 3, "reaudit_job_id": "job_bad"},
            ),
            (
                InterviewV2ReportSectionReauditRequest,
                {"base_section_revision": True, "reaudit_job_id": job_id},
            ),
            (
                InterviewV2ReportApproveRequest,
                {"base_report_version_id": "report_bad", "decision": "approved"},
            ),
            (
                InterviewV2ReportApproveRequest,
                {"base_report_version_id": report_id, "decision": "rejected"},
            ),
            (
                InterviewV2ReportApproveRequest,
                {
                    "base_report_version_id": report_id,
                    "decision": "approved",
                    "note": "字" * 501,
                },
            ),
        ):
            with self.subTest(model=model.__name__, payload=invalid):
                with self.assertRaises(ValidationError):
                    model.model_validate(invalid)

    def test_review_responses_expose_current_approval_and_section_hash(self):
        report = InterviewV2ReportResponse.model_validate({
            "project_id": "project_1",
            "report_version_id": "report_" + "a" * 32,
            "report_version_number": 4,
            "status": "approved",
            "audit_status": "audit_passed",
            "is_current_version": True,
            "approved_by": "email:reviewer@example.com",
            "approved_at": "2026-09-02T10:00:00Z",
        })
        self.assertTrue(report.is_current_version)
        self.assertEqual(report.approved_by, "email:reviewer@example.com")

        section = InterviewV2ReportSectionMutationResponse.model_validate({
            "project_id": "project_1",
            "report_version_id": "report_" + "a" * 32,
            "report_version_number": 4,
            "section_id": "section_" + "b" * 32,
            "section_revision": 2,
            "status": "pending_reaudit",
            "audit_status": "pending_reaudit",
            "locked": True,
            "reaudit_job_id": "job_" + "c" * 32,
            "content_sha256": "d" * 64,
        })
        self.assertEqual(section.content_sha256, "d" * 64)
        completed_payload = section.model_dump(mode="json")
        completed_payload["reaudit_job_id"] = None
        completed = InterviewV2ReportSectionMutationResponse.model_validate(
            completed_payload
        )
        self.assertIsNone(completed.reaudit_job_id)


class PromptApiAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_get_and_put_require_feature_access(self):
        request = object()
        require_admin = AsyncMock(return_value={"email": "admin@example.com"})
        with (
            patch.object(settings_api, "_require_settings_access", new=require_admin),
            patch.object(settings_api, "get_all_prompts", return_value={"ok": {}}),
        ):
            result = await settings_api.get_prompts(request)
        self.assertEqual(result, {"ok": {}})
        require_admin.assert_awaited_once_with(request)

        require_admin.reset_mock()
        with (
            patch.object(settings_api, "_require_settings_access", new=require_admin),
            patch.object(settings_api, "update_prompt") as update_prompt,
            patch.object(settings_api, "audit_log", new=AsyncMock()) as audit_log,
        ):
            result = await settings_api.update_prompt_endpoint(
                "report_writer_system",
                PromptUpdateRequest(content="new prompt", note="test"),
                request,
                expected_revision="revision-1",
            )
        self.assertTrue(result["ok"])
        require_admin.assert_awaited_once_with(request)
        update_prompt.assert_called_once_with(
            "report_writer_system",
            "new prompt",
            "test",
            expected_revision="revision-1",
        )
        audit_log.assert_awaited_once()

    async def test_ui_text_put_requires_admin_and_reports_retirement_without_audit_success(self):
        request = object()
        require_admin = AsyncMock(return_value={"email": "admin@example.com"})
        with (
            patch.object(settings_api, "_require_admin", new=require_admin),
            patch.object(settings_api, "audit_log", new=AsyncMock()) as audit_log,
        ):
            with self.assertRaises(HTTPException) as caught:
                await settings_api.update_ui_text_endpoint(
                    "upload_guide", settings_api.UiTextUpdateRequest(content="safe guide"), request,
                )
        self.assertEqual(caught.exception.status_code, 410)
        self.assertIn("请刷新页面", caught.exception.detail)
        require_admin.assert_awaited_once_with(request)
        audit_log.assert_not_called()

    async def test_prompt_get_stops_before_storage_when_admin_check_fails(self):
        denied = HTTPException(status_code=403, detail="需要管理员权限")
        with (
            patch.object(settings_api, "_require_settings_access", new=AsyncMock(side_effect=denied)),
            patch.object(settings_api, "get_all_prompts") as get_all_prompts,
        ):
            with self.assertRaises(HTTPException) as caught:
                await settings_api.get_prompts(object())

        self.assertEqual(caught.exception.status_code, 403)
        get_all_prompts.assert_not_called()


if __name__ == "__main__":
    unittest.main()
