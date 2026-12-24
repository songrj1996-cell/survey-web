from copy import deepcopy
import unittest

from pydantic import ValidationError

from app.schemas.report_jobs import StartPartialRerunJobRequest
from app.services.report_partial_rerun import (
    build_partial_rerun_source,
    partial_rerun_capability,
    partial_theme_status,
    resolve_partial_rerun_target,
    verify_partial_rerun_source,
)


class PartialTargetTests(unittest.TestCase):
    def setUp(self):
        self.plan = {
            "parts": [
                {"name": "评分", "column_indexes": [1]},
                {"name": "体验", "column_indexes": [3, 4, 2, 5]},
                {"name": "建议", "column_indexes": [6]},
                {"name": "其他", "column_indexes": [7, 8]},
            ],
            "columns": [{"index": i, "name": f"问题{i}"} for i in range(1, 9)],
        }
        self.source = build_partial_rerun_source({
            "plan": self.plan,
            "open_text": {i: [{"text": "合成回答"}] for i in range(2, 9)},
            "stats_md": "## Part 1 评分",
        })
        self.artifacts = {
            "source_fingerprint": self.source["source_fingerprint"],
            "plan_fingerprint": self.source["plan_fingerprint"],
            "clustered_themes": {
                2: {"themes": [{"name": "主题"}]},
                "3": {"all_themes": [{"name": "主题"}]},
                "6": {"themes": [{"name": "主题"}]},
                "7": {"themes": [{"name": "主题"}]},
            },
            "open_text_cluster_diagnostics": {
                "2": {"status": "completed"},
                "3": {"quality_status": "degraded"},
                "4": {"status": "failed", "reason": "模型服务限流"},
                "5": {"status": "skipped", "skipped_reason": "无有效回答"},
                "6": {"quality_status": "degraded"},
                "8": {"stop_reason": "no_responses"},
            },
        }

    def resolve(self, **selection):
        return resolve_partial_rerun_target(self.plan, self.source, artifacts=self.artifacts, **selection)

    def test_status_and_summary_follow_frozen_version_without_modifying_it(self):
        snapshot = {
            "input_snapshot": {"plan": self.plan, "partial_rerun_source": self.source},
            "analysis_artifacts": self.artifacts,
        }
        before = deepcopy(snapshot)
        result = partial_rerun_capability({"plan": {}}, snapshot)
        self.assertEqual(snapshot, before)
        self.assertTrue(verify_partial_rerun_source(self.source))
        self.assertEqual(result["missing_scope_keys"], ["4"])
        self.assertEqual(result["degraded_scope_keys"], ["3", "6"])
        self.assertEqual(result["missing_part_indexes"], [2])
        self.assertEqual(
            [part["theme_status"] for part in result["parts"]],
            ["objective_only", "missing", "degraded", "ok"],
        )
        mixed = result["parts"][1]
        self.assertEqual(mixed["scope_keys"], ["3", "4", "2", "5"])
        self.assertEqual(mixed["ok_scope_keys"], ["2"])
        self.assertEqual(mixed["missing_scope_keys"], ["4"])
        self.assertEqual(mixed["degraded_scope_keys"], ["3"])
        questions = {q["scope_key"]: q for q in result["questions"]}
        self.assertEqual(questions["2"]["theme_status_reason"], "已有 1 个主题统计")
        self.assertIn("兜底", questions["3"]["theme_status_reason"])
        self.assertEqual(questions["4"]["theme_status_reason"], "模型服务限流")
        self.assertEqual(questions["5"]["theme_status_reason"], "无有效回答")
        self.assertEqual(questions["8"]["theme_status"], "skipped")

    def test_empty_themes_and_skips_and_raw_merge_errors(self):
        for payload in ({}, {"themes": [], "all_themes": []}):
            status, reason = partial_theme_status("2", {"2": payload}, {})
            self.assertEqual(status, "missing")
            self.assertIn("已回退原文", reason)
        for stop in ("identifier_column", "no_responses"):
            status, _ = partial_theme_status("2", {"2": {"themes": [{}]}}, {"2": {"stop_reason": stop}})
            self.assertEqual(status, "skipped")
        _, reason = partial_theme_status("2", {}, {"2": {"reason": "主题合并失败：private upstream body"}})
        self.assertNotIn("private", reason)

    def test_multi_part_selection_retries_only_incomplete_in_plan_order(self):
        result = self.resolve(target_type="part", target_keys=["3", "2", "2"], only_incomplete_scopes=True)
        self.assertEqual(result["target_keys"], ["2", "3"])
        self.assertEqual(result["part_indexes"], [2, 3])
        self.assertEqual(result["part_titles"], ["Part 2 体验", "Part 3 建议"])
        self.assertEqual(result["scope_keys"], ["3", "4", "6"])
        self.assertEqual(result["reused_ok_scope_keys"], ["2"])
        self.assertTrue(result["only_incomplete_scopes"])

    def test_complete_and_objective_parts_remain_explicit_targets(self):
        result = self.resolve(target_type="part", target_keys=["4", "1"], only_incomplete_scopes=True)
        self.assertEqual(result["part_indexes"], [1, 4])
        self.assertEqual(result["scope_keys"], ["7", "8"])
        self.assertEqual(result["reused_ok_scope_keys"], [])
        objective = self.resolve(target_type="part", target_key="1", only_incomplete_scopes=True)
        self.assertEqual(objective["part_index"], 1)
        self.assertEqual(objective["scope_keys"], [])

    def test_multiple_questions_bind_parts_without_adding_sibling_questions_to_retry(self):
        result = self.resolve(target_type="question", target_keys=["7", "2", " 3 ", "7"])
        self.assertEqual(result["target_keys"], ["3", "2", "7"])
        self.assertEqual(result["scope_keys"], ["3", "2", "7"])
        self.assertEqual(result["part_indexes"], [2, 4])
        self.assertEqual([p["part_title"] for p in result["target_parts"]], result["part_titles"])
        self.assertEqual(result["target_parts"][0]["scope_keys"], ["3", "4", "2", "5"])
        for kind in ("part", "question"):
            with self.assertRaisesRegex(ValueError, "不属于当前基础版本"):
                self.resolve(target_type=kind, target_keys=["2", "99"])

    def test_old_single_key_without_artifacts_keeps_old_fields(self):
        result = resolve_partial_rerun_target(self.plan, self.source, target_type="question", target_key="2")
        self.assertEqual(result["target_label"], "问题2")
        self.assertEqual(result["target_key"], "2")
        self.assertEqual(result["part_index"], 2)
        self.assertEqual(result["part_title"], "Part 2 体验")
        self.assertEqual(result["scope_keys"], ["2"])

    def test_job_request_accepts_old_and_new_keys_and_rejects_empty_targets(self):
        common = {"history_id": "history", "base_version": 1, "target_type": "part"}
        legacy = StartPartialRerunJobRequest(**common, target_key=" 2 ")
        self.assertEqual(legacy.target_key, "2")
        self.assertFalse(legacy.only_incomplete_scopes)
        multi = StartPartialRerunJobRequest(**common, target_keys=["3", " 2 ", "", "2", " "])
        self.assertEqual(multi.target_keys, ["3", "2"])
        for selection in ({}, {"target_keys": [" "], "target_key": "  "}):
            with self.assertRaises(ValidationError):
                StartPartialRerunJobRequest(**common, **selection)
