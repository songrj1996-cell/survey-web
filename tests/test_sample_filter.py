from copy import deepcopy
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import survey_plan
import survey_stats
from app.routers import survey as survey_router
from app.services import report_modes, report_partial_rerun, survey_service
from app.services.report_engine import _build_qa_context, _open_text_scopes
from app.services.report_postwrite_inputs import freeze_inputs


def sample_fixture():
    confirmed = [
        {"column_indexes": [0], "role": "single_choice", "name_zh": "地区",
         "options": ["甲", "乙"], "use_as_profile": True, "profile_scope": "analysis"},
        {"column_indexes": [1], "role": "scale", "name_zh": "已玩对局数", "scale_min": 0, "scale_max": 10},
        {"column_indexes": [2], "role": "open_text", "name_zh": "反馈"},
        {"column_indexes": [3], "role": "scale", "name_zh": "方案1评分", "scale_min": 1, "scale_max": 5},
        {"column_indexes": [4], "role": "scale", "name_zh": "方案2评分", "scale_min": 1, "scale_max": 5},
    ]
    plan = {
        "columns": survey_plan.expand_confirmed_to_columns(confirmed),
        "parts": [{"name": "概览", "column_indexes": [0, 1]},
                  {"name": "反馈", "column_indexes": [2, 3, 4]}],
        "sample_filter": {"column_index": 1, "op": "gte", "value": 2, "exclude_blank": True,
                          "description": "仅纳入已玩对局数 ≥ 2 的答卷"},
    }
    rows = [["地区", "已玩对局数", "反馈", "方案1评分", "方案2评分"]] + [
        ["甲" if index % 2 == 0 else "乙", "2", f"纳入答卷 {index}", "5", "4"]
        for index in range(44)
    ]
    for index in (44, 22, 9, 1):
        rows.insert(index, ["甲", "0", "排除答卷原话", "1", "4"])
    return rows, plan, confirmed


class SampleFilterTests(unittest.TestCase):
    def test_numeric_filter_has_original_row_numbers_and_rule_counts(self):
        rows, plan, _ = sample_fixture()
        original = deepcopy(rows)
        kept, summary = survey_stats.apply_sample_filter(rows, plan)
        self.assertEqual(len(kept), 45)
        self.assertEqual(kept[0], rows[0])
        self.assertEqual(rows, original)
        self.assertEqual((summary["total_rows"], summary["blank_rows"], summary["kept_rows"],
                          summary["excluded_rows"]), (48, 0, 44, 4))
        self.assertEqual(summary["excluded_value_counts"], [{"value": "0", "count": 4}])
        self.assertEqual(kept[1:], [rows[number - 1] for number in summary["kept_row_numbers"]])
        self.assertNotIn(2, summary["kept_row_numbers"])

    def test_numeric_operators_blank_values_and_strict_parsing(self):
        _, plan, _ = sample_fixture()
        rows = [["地区", "对局数"], ["甲", "1"], ["甲", 2], ["甲", "+3.0"], ["乙", "二"],
                ["乙", ""], [], ["乙"], ["乙", "2局"], ["乙", "1_000"], ["乙", "NaN"], ["乙", True]]
        plan["columns"][1]["value_aliases"] = {"2": ["二"]}
        rule = plan["sample_filter"]
        for operator, expected in (("gt", [4]), ("gte", [3, 4, 5]), ("lt", [2]), ("lte", [2, 3, 5])):
            with self.subTest(operator=operator):
                rule.update(op=operator, exclude_blank=True)
                _, summary = survey_stats.apply_sample_filter(rows, plan)
                self.assertEqual(summary["kept_row_numbers"], expected)
                self.assertEqual(summary["blank_rows"], 1)
                self.assertEqual(summary["excluded_value_counts"][0], {"value": "（空值）", "count": 2})
                rule["exclude_blank"] = False
                _, summary = survey_stats.apply_sample_filter(rows, plan)
                self.assertEqual(summary["kept_row_numbers"], expected + [6, 8])

    def test_option_operators_preserve_confirmed_aliases_and_delimiter_vocabulary(self):
        rule = {"column_index": 0, "op": "in", "values": [" YES "], "description": "仅纳入选择该项的答卷"}
        column = {"index": 0, "role": "single_choice", "options": ["是, 确认", "否"],
                  "value_aliases": {"是, 确认": ["Yes"], "否": ["No"]}}
        plan = {"columns": [column], "parts": [{"name": "选择", "column_indexes": [0]}], "sample_filter": rule}
        rows = [["选项"], ["yes"], ["No"]]
        self.assertIsNone(survey_plan._validate_plan(plan, 1))
        self.assertEqual(rule["values"], ["是, 确认"])
        self.assertEqual(survey_stats.apply_sample_filter(rows, plan)[0], rows[:2])
        column.update(role="multi_choice", delimiter=",")
        rows = [["选项"], ["What, YES"], ["No, 是, 确认"], ["NO"]]
        self.assertEqual(survey_stats.apply_sample_filter(rows, plan)[0], rows[:3])
        rule["op"] = "not_in"
        self.assertEqual(survey_stats.apply_sample_filter(rows, plan)[0], [rows[0], rows[3]])

    def test_confirmed_scale_alias_uses_the_same_scope_in_eligibility_and_charts(self):
        rows, plan, confirmed = sample_fixture()
        confirmed[1]["value_aliases"] = {"2": ["两局"]}
        rows[2][1] = "两局"
        merged = survey_plan.merge_confirmed_into_plan(plan, confirmed)
        self.assertNotIn("value_aliases", survey_plan.expand_confirmed_to_columns(confirmed)[1])
        _, summary = survey_stats.apply_sample_filter(rows, merged)
        scale = survey_stats.build_scale_distribution_catalog(rows, merged)[0]
        self.assertEqual((summary["kept_rows"], scale["n"], scale["mean"]), (44, 44, 2))
        self.assertEqual(rows[2][1], "两局")

    def test_counts_open_text_charts_and_report_sources_use_same_rows(self):
        rows, plan, confirmed = sample_fixture()
        markdown, pool = survey_stats.compute(rows, plan)
        self.assertTrue(markdown.startswith(
            "<metadata>原始样本: 48, 规则排除: 4 条（仅纳入已玩对局数 ≥ 2 的答卷；排除明细：0=4人）, 有效样本: 44</metadata>"
        ))
        self.assertIn("全局样本筛选：原始样本: 48", markdown)
        self.assertIn("## 画像维度概览\n\n### 地区\n", markdown)
        self.assertIn("| 甲 | 22 | 50.0% |", markdown)
        self.assertIn("（开放题，44 条非空回答", markdown)
        self.assertEqual(pool, survey_stats.collect_open_text(rows, plan))
        self.assertEqual(len(pool[2]), 44)
        distributions = survey_stats.build_scale_distribution_catalog(rows, plan)
        self.assertEqual([score["n"] for score in distributions], [44, 44, 44])
        facts = survey_stats.build_comparison_fact_catalog(rows, plan)
        self.assertTrue(facts)
        self.assertIn(5, [member["value"] for group in facts for member in group["members"]])
        self.assertEqual({member["sample_size"] for group in facts for member in group["members"]}, {44})
        frozen = report_modes.freeze_report_inputs({"rows": rows, "plan": plan, "confirmed_columns": confirmed})
        self.assertEqual(len(frozen["source_questions"][0]["sources"]), 44)

    def test_global_filter_intersects_part_scope_from_same_pool(self):
        rows, plan, _ = sample_fixture()
        plan["parts"][1]["filter"] = {"column_index": 0, "allowed_options": ["甲"]}
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))
        markdown, pool = survey_stats.compute(rows, plan)
        self.assertIn("本 Part 有效人群 22 人", markdown)
        self.assertIn("（开放题，22 条非空回答", markdown)
        self.assertEqual(len(pool[2]), 44)
        self.assertEqual([len(entries) for _, index, _, _, entries in _open_text_scopes(pool, plan) if index == 2], [22])

    def test_schema_rejects_invalid_rules_and_drops_unavailable_confirmed_column(self):
        rows, plan, confirmed = sample_fixture()
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))
        for change in (
            {"column_index": True}, {"column_index": -1}, {"column_index": 2}, {"op": []}, {"op": "eq"},
            {"value": True}, {"value": None}, {"value": float("nan")}, {"value": float("inf")},
            {"value": "2"}, {"values": ["甲"]}, {"exclude_blank": "false"}, {"description": "   "},
        ):
            with self.subTest(change=change):
                invalid = deepcopy(plan)
                invalid["sample_filter"].update(change)
                self.assertIn("sample_filter", survey_plan._validate_plan(invalid, len(rows[0])))
        for values in ([], ["未知"], [2], None):
            invalid = deepcopy(plan)
            invalid["sample_filter"] = {"column_index": 0, "op": "in", "values": values, "description": "选择甲"}
            self.assertIn("sample_filter", survey_plan._validate_plan(invalid, len(rows[0])))
        self.assertIn("sample_filter", survey_plan.merge_confirmed_into_plan(deepcopy(plan), confirmed))
        confirmed[1]["role"] = "ignore"
        self.assertNotIn("sample_filter", survey_plan.merge_confirmed_into_plan(deepcopy(plan), confirmed))
        self.assertNotIn("sample_filter", survey_plan.merge_confirmed_into_plan(deepcopy(plan), [confirmed[0], *confirmed[2:]]))

    def test_legacy_plan_preserves_rows_and_existing_metadata(self):
        rows, plan, _ = sample_fixture()
        rows.insert(2, [])
        plan.pop("sample_filter")
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))
        self.assertIs(survey_stats.apply_sample_filter(rows, plan)[0], rows)
        markdown, pool = survey_stats.compute(rows, plan)
        self.assertTrue(markdown.startswith("<metadata>总样本: 49, 有效样本: 48, 全空被排除: 1 条</metadata>"))
        self.assertEqual(len(pool[2]), 48)

    def test_frozen_quick_sources_keep_excel_rows_and_qa_has_no_rejected_rows(self):
        rows, plan, confirmed = sample_fixture()
        rows.insert(3, [])
        source = {"rows": rows, "plan": plan, "confirmed_columns": confirmed, "report_mode": "quick"}
        frozen = freeze_inputs(source)
        packet = frozen["postwrite_packet"]
        units = [unit for unit in packet["source_units"] if unit["column_index"] == 2]
        kept = [number for number, row in enumerate(rows[1:], 2) if len(row) > 1 and row[1] == "2"]
        self.assertEqual([unit["source_row"] for unit in units], kept)
        self.assertEqual(packet["players"], [f"P{number:05d}" for number in kept])
        self.assertEqual([unit["ref"] for unit in units], [f"q2/r{number}" for number in kept])
        self.assertIn("有效样本: 44", packet["statistics_markdown"])
        context = _build_qa_context(source)
        self.assertIn("<sample_filter_scope>", context)
        self.assertIn("纳入答卷 1", context)
        self.assertNotIn("排除答卷原话", context)

    def test_partial_rerun_uses_source_scope_and_rejects_different_filter(self):
        rows, plan, _ = sample_fixture()
        markdown, pool = survey_stats.compute(rows, plan)
        source = report_partial_rerun.build_partial_rerun_source(
            {"rows": rows, "plan": plan, "stats_md": markdown, "open_text": pool},
        )
        self.assertEqual(source["sample_filter"], plan["sample_filter"])
        self.assertEqual(len(source["open_text"]["2"]), 44)
        self.assertTrue(report_partial_rerun.verify_partial_rerun_source(source))
        snapshot = {
            "input_snapshot": {"plan": plan, "partial_rerun_source": source},
            "analysis_artifacts": {key: source[key] for key in ("plan_fingerprint", "source_fingerprint")},
        }
        self.assertTrue(report_partial_rerun.partial_rerun_capability({}, snapshot)["available"])
        changed = deepcopy(snapshot)
        changed["input_snapshot"]["plan"]["sample_filter"]["value"] = 5
        self.assertFalse(report_partial_rerun.partial_rerun_capability({}, changed)["available"])


class SampleFilterServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_zero_rows_rejected_by_approval_and_statistics_without_persistence(self):
        rows, plan, confirmed = sample_fixture()
        plan["sample_filter"]["value"] = 99
        session = {"rows": rows, "plan": plan, "confirmed_columns": confirmed}
        app = FastAPI()
        app.include_router(survey_router.router)
        app.dependency_overrides[survey_router.legacy_route_access] = lambda: None
        session_id = "00000000-0000-0000-0000-000000000001"
        with (
            patch.object(survey_service, "require_session_access", return_value=session),
            patch.object(survey_service, "get_session", return_value=session),
            patch.object(survey_service, "save_session") as save,
            patch.object(survey_router, "require_session_request_access", new_callable=AsyncMock, return_value={}),
        ):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                approval = await client.post(
                    "/api/plan/confirm", json={"session_id": session_id, "user_text": "ok", "plan": plan},
                )
                stats = await client.post(f"/api/stats/{session_id}")
            for response in (approval, stats):
                self.assertEqual(response.status_code, 400)
                self.assertIn("调整筛选条件或取消筛选", response.json()["detail"])
            save.assert_not_called()

    async def test_statistics_recomputes_branches_and_reports_filtered_count(self):
        rows, plan, confirmed = sample_fixture()
        session = {"rows": rows, "plan": plan, "confirmed_columns": confirmed, "branch_rules": []}
        with (
            patch.object(survey_service, "get_session", return_value=session),
            patch.object(survey_service, "save_session"),
            patch.object(survey_service, "audit_log", new_callable=AsyncMock) as audit,
            patch.object(survey_service, "infer_branch_rules", return_value=[]) as infer,
        ):
            markdown = await survey_service.compute_survey_stats("sid", object())
        self.assertEqual(len(infer.call_args.args[0]), 45)
        self.assertEqual(len(session["open_text"][2]), 44)
        self.assertIn("有效样本: 44", markdown)
        self.assertEqual(audit.await_args.kwargs["metadata"]["rows"], 44)
        self.assertEqual(len(session["rows"]), 49)

    def test_canceling_filter_invalidates_stale_stats_and_recomputes_raw_branches(self):
        rows, plan, confirmed = sample_fixture()
        session = {"rows": rows, "plan": plan, "confirmed_columns": confirmed,
                   "branch_rules": [], "stats_md": "旧口径", "open_text": {2: []}}
        revised = deepcopy(plan)
        revised.pop("sample_filter")
        with patch.object(survey_service, "infer_branch_rules", return_value=[]) as infer:
            survey_service._set_sample_scoped_plan(session, revised, [])
        self.assertNotIn("stats_md", session)
        self.assertNotIn("open_text", session)
        self.assertEqual(infer.call_args.args[0], rows)
