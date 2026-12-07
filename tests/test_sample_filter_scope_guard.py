from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import survey_plan
import survey_stats
from app.core.config import DEFAULT_SURVEY_PLANNER_SYSTEM_PROMPT
from app.routers import survey as survey_router
from app.services import report_partial_rerun, survey_service
from app.services.report_engine import _open_text_scopes
from app.services.report_postwrite_inputs import freeze_inputs
from app.storage import prompts
from tests.test_sample_filter import sample_fixture


WARNING = {
    "code": "multi_subject_single_metric",
    "detected_subjects": ["娜塔莉亚", "玛莎"],
    "filter_column_index": 1,
    "filter_column_name": "已玩对局数",
    "requested_condition": "已玩对局数小于 2 不纳入考量",
    "reason": "数据表仅提供 1 个核对列，直接设为全局排除可能误删玛莎的有效答卷。",
    "suggested_actions": [
        "仅对娜塔莉亚相关章节应用已玩对局数 ≥ 2，玛莎保留全量",
        "我确认该列适用于所有模块，请按已玩对局数 ≥ 2 全局排除",
        "暂不执行样本排除，全篇按全部答卷分析",
    ],
}


def scoped_fixture():
    rows, plan, confirmed = sample_fixture()
    local_rule = plan.pop("sample_filter")
    confirmed.extend([
        {"column_indexes": [5], "role": "open_text", "name_zh": "玛莎反馈"},
        {"column_indexes": [6], "role": "single_choice", "name_zh": "旧选项筛选题目", "options": ["支持"]},
    ])
    rows[0].extend(["玛莎反馈", "旧选项筛选题目"])
    for ordinal, row in enumerate(rows[1:], 1):
        row.extend([f"玛莎反馈 {ordinal}", "支持"])
    plan["columns"] = survey_plan.expand_confirmed_to_columns(confirmed)
    plan["parts"] = [
        {"name": "总体样本", "column_indexes": [0, 1]},
        {"name": "娜塔莉亚表现", "column_indexes": [2, 3], "filter": local_rule},
        {"name": "玛莎表现", "column_indexes": [4, 5]},
        {"name": "旧选项筛选", "column_indexes": [6],
         "filter": {"column_index": 0, "allowed_options": ["甲"]}},
    ]
    return rows, plan, confirmed


class SampleFilterScopeGuardTests(unittest.TestCase):
    def test_warning_schema_exclusivity_and_confirmation(self):
        rows, plan, _ = scoped_fixture()
        plan["sample_filter_warning"] = deepcopy(WARNING)
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))
        self.assertIn(WARNING["reason"], plan["open_questions"])
        for update in (
            {"code": "arbitrary"}, {"code": []}, {"detected_subjects": ["娜塔莉亚"]},
            {"detected_subjects": ["玛莎", " 玛莎 "]}, {"detected_subjects": ["娜塔莉亚", " "]},
            {"filter_column_index": True}, {"filter_column_index": -1}, {"filter_column_index": 2},
            {"filter_column_name": ""}, {"requested_condition": " "}, {"reason": None},
            {"suggested_actions": []}, {"suggested_actions": ["意见"] * 5},
            {"suggested_actions": ["意见", 2]},
        ):
            with self.subTest(update=update):
                invalid = deepcopy(plan)
                invalid["sample_filter_warning"].update(update)
                self.assertIn("sample_filter_warning", survey_plan._validate_plan(invalid, len(rows[0])))
        invalid = deepcopy(plan)
        invalid["sample_filter_warning"] = None
        self.assertIn("must be an object", survey_plan._validate_plan(invalid, len(rows[0])))
        plan["sample_filter"] = deepcopy(plan["parts"][1]["filter"])
        self.assertIn("mutually exclusive", survey_plan._validate_plan(plan, len(rows[0])))
        plan.pop("sample_filter_warning")
        plan["sample_filter"]["confirmed_multi_subject"] = "true"
        self.assertIn("must be boolean", survey_plan._validate_plan(plan, len(rows[0])))
        plan["sample_filter"]["confirmed_multi_subject"] = False
        _, error = survey_plan.parse_plan_from_llm(
            json.dumps(plan), len(rows[0]), require_confirmation_for_global=True,
        )
        self.assertIn("requires confirmed_multi_subject", error)
        plan["sample_filter"]["confirmed_multi_subject"] = True
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))
        _, error = survey_plan.parse_plan_from_llm(
            json.dumps(plan), len(rows[0]), allow_confirmed_multi_subject=False,
        )
        self.assertIn("requires explicit confirmation", error)

    def test_warning_can_list_individual_actions_for_more_than_four_subjects(self):
        rows, plan, _ = scoped_fixture()
        warning = deepcopy(WARNING)
        warning["detected_subjects"] = ["娜塔莉亚", "玛莎", "莱拉", "米娅", "古辛"]
        warning["suggested_actions"] = [
            f"「已玩对局数」仅对应{subject}，请仅在{subject}相关章节纳入至少 2 局的答卷。"
            for subject in warning["detected_subjects"]
        ]
        plan["sample_filter_warning"] = warning
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))

    def test_scope_matches_statistics_charts_open_text_and_frozen_quick_sources(self):
        rows, plan, confirmed = scoped_fixture()
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))
        markdown, pool = survey_stats.compute(rows, plan)
        self.assertIn("有效样本: 48", markdown)
        self.assertIn("有效数字回答: 48 条", markdown.split("## Part 2")[0])
        self.assertIn("本 Part 有效人群 44 人", markdown)
        self.assertIn("开放题，44 条非空回答", markdown)
        self.assertIn("开放题，48 条非空回答", markdown)
        self.assertIn("本 Part 有效人群 26 人", markdown)
        self.assertEqual(pool, survey_stats.collect_open_text(rows, plan))
        self.assertEqual(
            {index: len(entries) for _, index, _, _, entries in _open_text_scopes(pool, plan)},
            {2: 44, 5: 48},
        )
        self.assertEqual(survey_stats.summarize_part_filters(rows, plan)["2"], {
            "total_rows": 48, "kept_rows": 44, "excluded_rows": 4,
            "excluded_value_counts": [{"value": "0", "count": 4}],
            "column_name": "已玩对局数", "condition_text": "≥ 2",
            "description": plan["parts"][1]["filter"]["description"],
        })
        self.assertEqual(
            {item["col_index"]: item["n"] for item in survey_stats.build_scale_distribution_catalog(rows, plan)},
            {1: 48, 3: 44, 4: 48},
        )
        facts = survey_stats.build_comparison_fact_catalog(rows, plan)
        self.assertEqual(
            {item["column_index"]: item["sample_size"] for group in facts for item in group["members"]},
            {3: 44, 4: 48},
        )
        packet = freeze_inputs({"confirmed_columns": confirmed, "plan": plan, "rows": rows})["postwrite_packet"]
        self.assertEqual([item["kept_rows"] for item in packet["part_sample_scopes"]], [48, 44, 48, 26])
        for index, count in ((2, 44), (5, 48)):
            units = [unit for unit in packet["source_units"] if unit["column_index"] == index]
            self.assertEqual(len(units), count)
            self.assertEqual([unit["original"] for unit in units], [
                row[index] for row in rows[1:] if index == 5 or row[1] == "2"
            ])

    def test_global_and_local_filters_intersect_and_partial_rerun_freezes_the_plan(self):
        rows, plan, _ = scoped_fixture()
        plan["sample_filter"] = {"column_index": 0, "op": "in", "values": ["甲"], "description": "仅甲地区"}
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))
        markdown, pool = survey_stats.compute(rows, plan)
        preview = survey_stats.summarize_part_filters(rows, plan)["2"]
        self.assertEqual([preview[key] for key in ("total_rows", "kept_rows", "excluded_rows")], [26, 22, 4])
        source = report_partial_rerun.build_partial_rerun_source(
            {"rows": rows, "plan": plan, "stats_md": markdown, "open_text": pool},
        )
        snapshot = {
            "input_snapshot": {"plan": plan, "partial_rerun_source": source},
            "analysis_artifacts": {key: source[key] for key in ("plan_fingerprint", "source_fingerprint")},
        }
        self.assertTrue(report_partial_rerun.partial_rerun_capability({}, snapshot)["available"])
        self.assertEqual(
            {index: len(entries) for _, index, _, _, entries in _open_text_scopes(source["open_text"], plan)},
            {2: 22, 5: 26},
        )
        changed = deepcopy(snapshot)
        changed["input_snapshot"]["plan"]["parts"][1]["filter"]["value"] = 3
        self.assertFalse(report_partial_rerun.partial_rerun_capability({}, changed)["available"])

    def test_part_alias_blank_and_multi_choice_matchers(self):
        rows, plan, confirmed = scoped_fixture()
        confirmed[1]["value_aliases"] = {"2": ["两局"]}
        rows[next(i for i, row in enumerate(rows) if row[1] == "2")][1] = "两局"
        plan = survey_plan.merge_confirmed_into_plan(plan, confirmed)
        self.assertEqual(survey_stats.summarize_part_filters(rows, plan)["2"]["kept_rows"], 44)
        multi = plan["columns"][0]
        multi.update(role="multi_choice", delimiter=";", value_aliases={"甲": ["A"]})
        plan["parts"].pop()
        plan["parts"][0]["column_indexes"].append(6)
        plan["parts"][1]["filter"] = {
            "column_index": 0, "op": "not_in", "values": ["甲"],
            "exclude_blank": False, "description": "排除选择甲的答卷",
        }
        rows[1][0] = "乙;A"
        rows[2][0] = ""
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))
        preview = survey_stats.summarize_part_filters(rows, plan)["2"]
        self.assertEqual(preview["kept_rows"], 23)
        scoped = next(items for _, index, _, _, items in _open_text_scopes(survey_stats.collect_open_text(rows, plan), plan)
                      if index == 2)
        self.assertEqual(len(scoped), 23)

    def test_mixed_schemas_rejected_and_missing_filter_column_cleared(self):
        rows, plan, confirmed = scoped_fixture()
        plan["sample_filter_warning"] = deepcopy(WARNING)
        self.assertIsNone(survey_plan._validate_plan(plan, len(rows[0])))
        retained = survey_plan.merge_confirmed_into_plan(deepcopy(plan), confirmed)
        self.assertEqual(retained["sample_filter_warning"], WARNING)
        broken = deepcopy(plan)
        broken["parts"][1]["filter"]["allowed_options"] = ["2"]
        self.assertIn("cannot be combined", survey_plan._validate_plan(broken, len(rows[0])))
        broken = deepcopy(plan)
        broken["parts"][2]["column_indexes"].append(2)
        self.assertIn("multiple", survey_plan._validate_plan(broken, len(rows[0])))
        confirmed[1]["role"] = "ignore"
        cleaned = survey_plan.merge_confirmed_into_plan(plan, confirmed)
        self.assertNotIn("sample_filter_warning", cleaned)
        self.assertNotIn(WARNING["reason"], cleaned["open_questions"])
        self.assertNotIn("filter", cleaned["parts"][1])
        self.assertIn("filter", cleaned["parts"][3])
        self.assertIsNone(survey_plan._validate_plan(cleaned, len(rows[0])))

    def test_sample_scope_change_invalidates_cached_outputs(self):
        rows, plan, _ = scoped_fixture()
        cached = ("open_text", "stats_md", "stats_blocks", "scale_distributions", "rows_fed", "plan_approved_at")
        for changes_local_rule in (True, False):
            with self.subTest(changes_local_rule=changes_local_rule):
                session = {"rows": rows, "plan": deepcopy(plan), **dict.fromkeys(cached, "cached")}
                next_plan = deepcopy(plan)
                if changes_local_rule:
                    next_plan["parts"][1]["filter"]["value"] = 3
                else:
                    next_plan["sample_filter_warning"] = deepcopy(WARNING)
                survey_service._set_sample_scoped_plan(session, next_plan, [])
                for key in cached:
                    self.assertNotIn(key, session)


class SampleFilterScopeServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_zero_chapter_rows_rejected_by_confirm_and_stats(self):
        rows, plan, confirmed = scoped_fixture()
        plan["parts"][1]["filter"]["value"] = 99
        session = {"rows": rows, "plan": plan, "confirmed_columns": confirmed}
        app = FastAPI()
        app.include_router(survey_router.router)
        app.dependency_overrides[survey_router.legacy_route_access] = lambda: None
        sid = "00000000-0000-0000-0000-000000000001"
        with (
            patch.object(survey_service, "require_session_access", return_value=session),
            patch.object(survey_service, "get_session", return_value=session),
            patch.object(survey_service, "save_session") as save,
            patch.object(survey_router, "require_session_request_access", new_callable=AsyncMock, return_value={}),
        ):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                approval = await client.post("/api/plan/confirm", json={"session_id": sid, "user_text": "ok", "plan": plan})
                stats = await client.post(f"/api/stats/{sid}")
            for response in (approval, stats):
                self.assertEqual(response.status_code, 400)
                self.assertIn("章节「娜塔莉亚表现」筛选后没有可用答卷", response.json()["detail"])
            save.assert_not_called()

    async def test_pending_warning_blocks_confirmation_statistics_and_quick_report_until_resolved(self):
        rows, plan, confirmed = scoped_fixture()
        plan["parts"][1].pop("filter")
        unresolved = {**deepcopy(plan), "sample_filter_warning": deepcopy(WARNING)}
        session = {"rows": rows, "plan": unresolved, "confirmed_columns": confirmed, "report_mode": "quick"}
        app = FastAPI()
        app.include_router(survey_router.router)
        app.dependency_overrides[survey_router.legacy_route_access] = lambda: None
        sid = "00000000-0000-0000-0000-000000000001"
        detail = "存在待确认的样本筛选范围冲突，请先通过修改意见明确仅筛特定模块、全局排除或暂不筛选。"
        with (
            patch.object(survey_service, "require_session_access", return_value=session),
            patch.object(survey_service, "get_session", return_value=session),
            patch.object(survey_service, "save_session") as save,
            patch.object(survey_service, "save_analysis_preset", return_value=None) as save_preset,
            patch.object(survey_router, "audit_log", new_callable=AsyncMock),
            patch.object(survey_router, "require_session_request_access", new_callable=AsyncMock, return_value={}),
            patch.object(survey_router, "require_request_llm_api_key", new_callable=AsyncMock) as require_model_key,
        ):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                approval = {"session_id": sid, "user_text": "ok"}
                for payload in (approval, {**approval, "plan": unresolved}, {**approval, "plan": plan}):
                    response = await client.post("/api/plan/confirm", json=payload)
                    self.assertEqual((response.status_code, response.json()["detail"]), (400, detail))
                for response in (await client.post(f"/api/stats/{sid}"), await client.get(f"/api/report/{sid}")):
                    self.assertEqual((response.status_code, response.json()["detail"]), (400, detail))
                save.assert_not_called()
                save_preset.assert_not_called()
                require_model_key.assert_not_awaited()
                self.assertNotIn("plan_approved_at", session)

                survey_service._set_sample_scoped_plan(session, plan, [])
                response = await client.post("/api/plan/confirm", json=approval)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()["approved"])
                save.assert_called_once()

    async def test_custom_prompts_and_mocked_planner_scope_transitions(self):
        rows, chapter_plan, confirmed = scoped_fixture()
        clean = deepcopy(chapter_plan)
        clean["parts"][1].pop("filter")
        warning_plan = {**clean, "sample_filter_warning": deepcopy(WARNING)}
        global_plan = {**deepcopy(clean), "sample_filter": {
            **chapter_plan["parts"][1]["filter"], "confirmed_multi_subject": True,
        }}
        session = {
            "rows": rows, "confirmed_columns": confirmed, "analysis_mode": "quantitative",
            "qualitative_context": {"analysis_approach": WARNING["requested_condition"]},
        }
        collect = AsyncMock(side_effect=[
            (json.dumps(candidate), "mock-model") for candidate in (warning_plan, chapter_plan, global_plan, clean)
        ])
        custom_prompt = "已保存的自定义问卷方案提示词"
        with TemporaryDirectory(prefix="part-filter-prompt-") as directory:
            path = Path(directory) / "prompts.json"
            path.write_text(json.dumps({"survey_planner_system": {"current": custom_prompt, "version": 8}}),
                            encoding="utf-8")
            with (
                patch.object(prompts, "PROMPTS_FILE", str(path)),
                patch.object(survey_service, "get_session", return_value=session),
                patch.object(survey_service, "save_session"),
                patch.object(survey_service, "audit_log", new=AsyncMock()),
                patch.object(survey_service, "collect_chat_completion", new=collect),
            ):
                streams = [survey_service.plan_stream("synthetic", object())]
                streams.extend(
                    survey_service.plan_revision_stream("synthetic", text, object())
                    for text in WARNING["suggested_actions"]
                )
                ready = []
                for stream in streams:
                    events = [event async for event in stream]
                    ready.append(next(json.loads(event.removeprefix("data: ")) for event in events
                                      if '"type": "plan_ready"' in event))
                stored = json.loads(path.read_text(encoding="utf-8"))["survey_planner_system"]
        self.assertEqual((stored["current"], stored["version"]), (custom_prompt, 10))
        for call in collect.await_args_list:
            system, user = call.args[0][:2]
            self.assertIn(custom_prompt, system["content"])
            for message in (system["content"], user["content"], DEFAULT_SURVEY_PLANNER_SYSTEM_PROMPT):
                for marker in ("multi_subject_single_metric", "confirmed_multi_subject", "part.filter", "每个"):
                    self.assertIn(marker, message)
        self.assertIn("sample_filter_warning", ready[0]["plan"])
        self.assertNotIn("sample_filter", ready[0]["plan"])
        self.assertEqual(ready[0]["sample_scope_total_rows"], 48)
        self.assertEqual(ready[1]["part_filter_previews"]["2"]["kept_rows"], 44)
        self.assertNotIn("sample_filter_warning", ready[1]["plan"])
        self.assertNotIn("sample_filter", ready[1]["plan"])
        self.assertTrue(ready[2]["plan"]["sample_filter"]["confirmed_multi_subject"])
        self.assertEqual(ready[2]["sample_filter_preview"]["kept_rows"], 44)
        self.assertNotIn("sample_filter", ready[3]["plan"])
        self.assertNotIn("sample_filter_warning", ready[3]["plan"])


if __name__ == "__main__":
    unittest.main()
