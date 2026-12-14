
"""Survey chart numbers, bounded recommendations, version ownership and exports."""

import asyncio
from copy import deepcopy
import io
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

from fastapi import HTTPException

import survey_stats
from app.services import export_download, history_service, report_charts, report_history
from app.services import report_render, report_versions, survey_service
from app.services.report_engine import _build_qa_context
from app.services.report_postwrite_inputs import qa_context as postwrite_qa_context
from app.services.stats_presentation import CATEGORY_ROLLUP_NOTE, fold_categorical_tables
from app.storage import history as history_storage
from tests.test_report_postwrite_flow import quick_plan_fixture, runtime
from tests.test_survey_report_versions import _base_session, _event_payloads, _isolated_report_runtime, _writer
from tests.test_stats_presentation import LOW_SHARE_NOTE, LOW_SHARE_TABLE


RATINGS = """# 合成报告

## 4.1 评分对比

| 指标 | 曲目 A | 曲目 B | 曲目 C |
| --- | --- | --- | --- |
| 样本量 | 125 | 125 | 125 |
| 均值 | 3.82 | 3.84 | 4.11 |
| 4–5 分占比 | 67.2% | 68.8% | 77.6% |
| 5 分占比 | 26.4% | 26.4% | 44.0% |
"""
MATRIX = """
## 4.2 排名对比

子项排名

| 子项 | 第 1 名 | 第 2 名 | 第 3 名 | 回答人数 |
| --- | --- | --- | --- | --- |
| 曲目 A | 30 (30%) | 40 (40%) | 30 (30%) | 100 |
| 曲目 B | 50 (50%) | 20 (20%) | 30 (30%) | 100 |
"""
CHOICE = """## 功能偏好

| 选项 | 频数 | 占比 |
| --- | --- | --- |
| 甲 | 12 | 60% |
| 乙 | 8 | 40% |
"""


def ratings_fixture():
    frequencies = [(4, 6, 31, 51, 33), (3, 8, 28, 53, 33), (4, 5, 19, 42, 55)]
    scores = [[score for score, count in enumerate(counts, 1) for _ in range(count)] for counts in frequencies]
    labels = ["曲目 A", "曲目 B", "曲目 C"]
    rows = [labels, *map(list, zip(*scores))]
    plan = {
        "columns": [{"index": i, "role": "scale", "min": 1, "max": 5, "name": label}
                    for i, label in enumerate(labels)],
        "parts": [{"name": "评分对比", "column_indexes": [0, 1, 2]}],
    }
    return rows, plan


def types(result, index=0):
    return [view["type"] for view in result["items"][index]["recommended"]]


class ScaleDistributionTests(unittest.TestCase):
    def test_reproduces_prototype_tukey_statistics_and_counts(self):
        distributions = survey_stats.build_scale_distribution_catalog(*ratings_fixture())
        a, b, c = distributions
        self.assertEqual([(d["n"], d["q1"], d["median"], d["q3"]) for d in distributions],
                         [(125, 3, 4, 5), (125, 3, 4, 5), (125, 4, 4, 5)])
        self.assertEqual([d["mean"] for d in distributions], [3.824, 3.84, 4.112])
        self.assertEqual((c["whisker_low"], c["whisker_high"], c["outliers"]), (3, 5, {"1": 4, "2": 5}))
        self.assertEqual((a["top2_pct"], b["top1_pct"], c["counts"]["5"]), (67.2, 26.4, 55))

    def test_part_filter_and_small_sample(self):
        rows = [["选择", "评分"], ["甲", 1], ["乙", 5], ["甲", 2], ["甲", 5], ["甲", "invalid"]]
        plan = {"columns": [{"index": 0, "role": "single_choice"},
                            {"index": 1, "role": "matrix_scale", "matrix_group": "体验", "matrix_row": "画面"}],
                "parts": [{"name": "甲组", "column_indexes": [1],
                           "filter": {"column_index": 0, "allowed_options": ["甲"]}}]}
        item, = survey_stats.build_scale_distribution_catalog(rows, plan)
        self.assertEqual((item["n"], item["short_label"], item["scale_min"], item["scale_max"]), (3, "画面", 1, 5))
        self.assertEqual(item["counts"], {"1": 1, "2": 1, "3": 0, "4": 0, "5": 1})
        self.assertFalse(item["boxplot_eligible"])


class ChartRecommendationTests(unittest.IsolatedAsyncioTestCase):
    async def test_rollup_views_agree_for_raw_and_folded_report_tables(self):
        raw = "## 功能偏好\n\n" + LOW_SHARE_TABLE
        folded = fold_categorical_tables(raw)
        for report in (raw, folded):
            charts = await report_charts.build_report_charts(report, use_llm=False)
            item = charts["items"][0]
            self.assertEqual(set(types(charts)), {"horizontal_bar", "vertical_bar", "lollipop", "donut"})
            self.assertEqual(item["data"]["category_rollup_note"], LOW_SHARE_NOTE)
            self.assertEqual([row["label"] for row in item["data"]["categories"]][:3], ["主选项", "其他", "边界"])
            self.assertEqual(item["data"]["categories"][-1],
                             {"label": "其他（占比 < 0.5% 项）", "pct": 0.3, "count": 3, "rolled_up": True})
        self.assertIn(f"<stats>\n{raw}\n</stats>", _build_qa_context({"stats_md": raw}, folded))
        postwrite = postwrite_qa_context(folded, {"postwrite_packet": {"statistics_markdown": raw}}, quick=True)
        self.assertEqual(json.loads(postwrite.split("\n", 1)[1])["sources"]["statistics_markdown"], raw)

        generic = await report_charts.build_report_charts(folded.replace(LOW_SHARE_NOTE, CATEGORY_ROLLUP_NOTE), use_llm=False)
        self.assertEqual(generic["items"][0]["data"]["category_rollup_note"], CATEGORY_ROLLUP_NOTE)

    async def test_low_share_scale_scores_are_all_charted(self):
        markdown = "| 取值 | 频数 | 占比 |\n| --- | --- | --- |\n| 1 | 2 | 0.2% |\n| 2 | 3 | 0.3% |\n| 3 | 10 | 1.0% |\n| 4 | 10 | 1.0% |\n| 5 | 975 | 97.5% |"
        charts = await report_charts.build_report_charts(markdown, use_llm=False)
        data = charts["items"][0]["data"]
        self.assertNotIn("category_rollup_note", data)
        self.assertEqual([row["label"] for row in data["categories"]], ["1", "2", "3", "4", "5"])

    async def test_abbreviated_rating_names_require_matching_sample_mean_and_unique_part(self):
        pool = survey_stats.build_scale_distribution_catalog(*ratings_fixture())
        for dist in pool:
            dist["question_name"] += " 作为高光视频配乐的评分"
            dist["short_label"] = dist["question_name"]
        other = {**pool[0], "part_name": "另一组", "part_index": 2, "col_index": 10}
        self.assertIsNone(report_charts._match_scale([*pool, other], "曲目 A", (), 125, mean=3.82))
        self.assertIsNone(report_charts._match_scale(pool, "曲目 A", (), 124, mean=3.82))
        self.assertIsNone(report_charts._match_scale(pool, "曲目 A", (), 125, mean=3.76))
        self.assertIsNone(report_charts._match_scale(pool, "曲目 A", (), 125))
        report = RATINGS.replace("## 4.1 评分对比", "## Part 1 评分对比")
        result = await report_charts.build_report_charts(report, scale_distributions=[*pool, other], use_llm=False)
        self.assertIn("rating_stacked", types(result))
        self.assertEqual([row["label"] for row in result["items"][0]["data"]["boxplot_series"]],
                         ["曲目 A", "曲目 B", "曲目 C"])

    def test_percentage_cell_formats_and_bounds(self):
        for cell, expected in (
            ("67.2%", (67.2, None)), ("67.2％", (67.2, None)),
            ("84 (67.2%)", (67.2, 84)), ("84 人 (67.2%)", (67.2, 84)),
            ("84人次（67.2％）", (67.2, 84)), ("67.2% (84 人)", (67.2, 84)),
            ("67.2%（84人）", (67.2, 84)), ("67.2% (84)", (67.2, 84)),
            ("67.2%（1,084 份）", (67.2, 1084)), ("84条 (67.2%)", (67.2, 84)),
            ("0% (0 人)", (0, 0)), ("100％", (100, None)),
            ("-0.1%", (None, None)), ("101% (84 人)", (None, None)),
            ("84 人 (101%)", (None, None)), ("67.2% (84 人", (None, None)),
        ):
            with self.subTest(cell=cell):
                self.assertEqual(report_charts._percentage(cell), expected)

    async def test_chart_tables_read_percentages_followed_by_counts(self):
        ratings = RATINGS.replace("67.2% | 68.8% | 77.6%", "67.2% (84 人) | 68.8%（86人） | 77.6% (97)")
        matrix = MATRIX.replace("30 (30%) | 40 (40%) | 30 (30%)", "67.2% (84 人) | 32.8%（41份） | 0% (0)")
        result = await report_charts.build_report_charts(ratings + matrix, use_llm=False)
        self.assertEqual(types(result), ["mean_top2_bar", "grouped_bar", "horizontal_bar"])
        self.assertEqual(types(result, 1), ["stacked_bar_100", "grouped_bar", "heatmap"])
        scale_data = result["items"][0]["data"]
        self.assertEqual([row["top2_pct"] for row in scale_data["kpi_rows"]], [67.2, 68.8, 77.6])
        self.assertEqual(scale_data["kpi_rows"][0]["top1_pct"], 26.4)
        matrix_data = result["items"][1]["data"]["matrix"]
        self.assertEqual(matrix_data["values"][0], [67.2, 32.8, 0])
        self.assertEqual(matrix_data["counts"][0], [84, 41, 0])

    async def test_scale_comparison_categories_use_sample_size_and_markers(self):
        markdown = """## 分组量表

| 画像取值 | 有效样本 | 均值 |
| --- | --- | --- |
| 甲 | 2* | 4.5 |
| 乙 | 3 | 3.1 |
| 丙 | 2 人 | 3.6 |
| 丁 | 5 人 | 4.0 |
| 戊 | 9* | 4.1 |
| 己 | < 5 | 2.8 |
"""
        result = await report_charts.build_report_charts(markdown, use_llm=False)
        self.assertEqual(types(result), ["horizontal_bar", "vertical_bar"])
        self.assertEqual(result["items"][0]["data"]["categories"], [
            {"label": "甲", "value": 4.5, "n": 2, "low_sample": True},
            {"label": "乙", "value": 3.1, "n": 3, "low_sample": True},
            {"label": "丙", "value": 3.6, "n": 2, "low_sample": True},
            {"label": "丁", "value": 4.0, "n": 5},
            {"label": "戊", "value": 4.1, "n": 9, "low_sample": True},
            {"label": "己", "value": 2.8, "low_sample": True},
        ])

    async def test_profile_mean_comparison_builds_score_matrix_with_grouped_bar_first(self):
        markdown = """## Part 1 音乐

**按「最常玩的英雄职业」分组（量表均值对比）**

| 画像取值 | 样本量 | 曲目 A 均值 | 曲目 B 均值 | 曲目 C 均值 |
| --- | --- | --- | --- | --- |
| 坦克 | 5 | 2.00 | 3.00 | 5.00 |
| 法师 | 5 | 4.00 | 3.20 | 2.00 |
| 辅助 | 2* | 4.00 | 3.00 | 4.00 |
"""
        with patch.object(report_charts, "collect_chat_completion", AsyncMock()) as rank:
            result = await report_charts.build_report_charts(markdown)
        rank.assert_not_awaited()
        item, = result["items"]
        self.assertEqual(types(result), ["grouped_bar", "heatmap"])
        self.assertEqual(item["data"]["unit"], "分")
        self.assertEqual(item["data"]["matrix"], {
            "rows": ["坦克", "法师", "辅助"],
            "cols": ["曲目 A 均值", "曲目 B 均值", "曲目 C 均值"],
            "values": [[2.0, 3.0, 5.0], [4.0, 3.2, 2.0], [4.0, 3.0, 4.0]],
            "counts": [[5, 5, 5], [5, 5, 5], [2, 2, 2]],
        })

    async def test_profile_mean_comparison_uses_per_track_counts_and_missing_values(self):
        markdown = """## 分组量表

| 职业 | 样本量（曲目 A） | 曲目 A 均值 | 样本量（曲目 B） | 曲目 B 均值 |
| --- | --- | --- | --- | --- |
| 坦克 | 5 | 2.00 | 4* | 3.00 |
| 法师 | 2* | 4.00 | — | — |
"""
        result = await report_charts.build_report_charts(markdown, use_llm=False)
        self.assertEqual(types(result), ["grouped_bar", "heatmap"])
        matrix = result["items"][0]["data"]["matrix"]
        self.assertEqual(matrix["cols"], ["曲目 A 均值", "曲目 B 均值"])
        self.assertEqual(matrix["values"], [[2.0, 3.0], [4.0, None]])
        self.assertEqual(matrix["counts"], [[5, 4], [2, None]])

    async def test_categorical_comparison_reads_samples_separately_from_counts(self):
        markdown = """## 分类对比

| 类别 | 频数 | 占比 | 回答人数 |
| --- | --- | --- | --- |
| 甲 | 16 | 80% | 2 人* |
| 乙 | 4 | 20% | 12 人 |
"""
        result = await report_charts.build_report_charts(markdown, use_llm=False)
        self.assertEqual(result["items"][0]["data"]["categories"], [
            {"label": "甲", "count": 16, "pct": 80, "n": 2, "low_sample": True},
            {"label": "乙", "count": 4, "pct": 20, "n": 12},
        ])

    async def test_classifies_prototype_comparison_and_rank_table(self):
        distributions = survey_stats.build_scale_distribution_catalog(*ratings_fixture())
        result = await report_charts.build_report_charts(RATINGS + MATRIX, scale_distributions=distributions, use_llm=False)
        self.assertEqual(types(result), ["boxplot", "rating_stacked", "mean_top2_bar"])
        self.assertEqual(types(result, 1), ["stacked_bar_100", "grouped_bar", "heatmap"])
        self.assertEqual(result["items"][0]["data"]["boxplot_series"][2]["outliers"], {"1": 4, "2": 5})
        self.assertEqual(result["items"][1]["data"]["matrix"]["counts"][1], [50, 20, 30])
        for pool in ([], [{**d, "scale_max": 10} if i == 0 else d for i, d in enumerate(distributions)],
                     [{**d, "boxplot_eligible": False} if i == 0 else d for i, d in enumerate(distributions)]):
            result = await report_charts.build_report_charts(RATINGS, scale_distributions=pool, use_llm=False)
            self.assertEqual(types(result), ["mean_top2_bar", "grouped_bar", "horizontal_bar"])

    async def test_exact_single_scale_counts_are_required(self):
        rows = [["满意度"], [1], [2], [3], [4], [5], [5]]
        plan = {"columns": [{"index": 0, "role": "scale", "name": "满意度", "min": 1, "max": 5}],
                "parts": [{"name": "体验", "column_indexes": [0]}]}
        markdown, _ = survey_stats.compute(rows, plan)
        catalog = survey_stats.build_scale_distribution_catalog(rows, plan)
        for text, expected in ((markdown, "boxplot"), (markdown.replace("| 1 | 1 |", "| 1 | 2 |"), "vertical_bar")):
            result = await report_charts.build_report_charts(text, scale_distributions=catalog, use_llm=False)
            self.assertEqual(types(result)[0], expected)

    async def test_kpi_does_not_render_a_mid_score_as_part_of_top_scores(self):
        result = await report_charts.build_report_charts(RATINGS.replace("| 5 分占比 |", "| 3 分占比 |"), use_llm=False)
        kpi = result["items"][0]["data"]["kpi_rows"]
        self.assertTrue(all(row["top1_pct"] is None for row in kpi))
        self.assertEqual(kpi[0]["top2_pct"], 67.2)

    async def test_skips_non_chart_tables_and_does_not_stack_overlapping_groups(self):
        raw = """# 合成
| 说明 | 内容 |
| --- | --- |
| 甲 | 测试 |
| 乙 | 测试 |

| 建议内容 | 优先级 | 产品动作 | 验证方式 | 依据 | 不确定性/前提 |
| --- | --- | --- | --- | --- | --- |
| 甲 | 高 | 测试 | 复核 | 示例 | — |
| 乙 | 中 | 测试 | 复核 | 示例 | — |

~~~md
""" + CHOICE + "\n~~~\n" + CHOICE.replace("功能偏好", "多选题").replace("频数", "选择人数") + """
## 跑数表分组

| 选项 | 总体 | 甲组 |
| --- | --- | --- |
| 甲 | 60% | 40% |
| 乙 | 40% | 60% |
"""
        result = await report_charts.build_report_charts(raw, use_llm=False)
        self.assertEqual([item["table_index"] for item in result["items"]], [2, 3])
        self.assertEqual(types(result), ["horizontal_bar", "vertical_bar", "lollipop"])
        self.assertEqual(types(result, 1), ["grouped_bar", "heatmap"])
        single = await report_charts.build_report_charts(CHOICE, use_llm=False)
        self.assertIn("donut", types(single))
        multi = await report_charts.build_report_charts(CHOICE.replace("60%", "80%"), use_llm=False)
        self.assertNotIn("donut", types(multi))

    async def test_single_batched_call_filters_invalid_types_and_fills_from_rules(self):
        events = []
        async def rank(messages, **kwargs):
            self.assertEqual(kwargs["max_http_attempts"], 1)
            self.assertLessEqual(kwargs["max_tokens"], 1200)
            tables = json.loads(messages[-1]["content"])
            self.assertEqual(len(tables), 2)
            self.assertNotIn("曲目 A", str(tables[1]["rows"]))
            await kwargs["on_attempt_event"]({"status": "started"})
            return json.dumps({"items": [{"block_id": tables[1]["block_id"], "recommended": [
                {"type": "boxplot", "label": "非法类型"}, {"type": "heatmap", "label": "热力图"},
                {"type": "heatmap"}, {"type": []},
            ]}]}), "synthetic"

        collector = AsyncMock(side_effect=rank)
        with patch.object(report_charts, "collect_chat_completion", collector):
            result = await report_charts.build_report_charts(CHOICE + MATRIX, on_attempt_event=events.append)
        collector.assert_awaited_once()
        self.assertEqual(len(events), 1)
        self.assertEqual(result["diagnostics"]["http_attempts"], 1)
        self.assertEqual(result["diagnostics"]["reason"], "partial_model_ranking")
        self.assertEqual(types(result, 1), ["heatmap", "stacked_bar_100", "grouped_bar"])
        self.assertEqual(result["items"][0]["source"], "rule_fallback")

    async def test_timeout_uses_rules_without_retry(self):
        async def stall(*args, **kwargs):
            await asyncio.sleep(5)
        collector = AsyncMock(side_effect=stall)
        with patch.object(report_charts, "collect_chat_completion", collector):
            result = await report_charts.build_report_charts(CHOICE, timeout_seconds=0.01)
        collector.assert_awaited_once()
        self.assertEqual(result["diagnostics"]["reason"], "timeout")
        self.assertEqual(types(result), ["horizontal_bar", "donut", "vertical_bar"])


class ChartLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_qa_streams_include_frozen_charts_and_preserve_selected_version(self):
        rows, plan = ratings_fixture()
        pool = survey_stats.build_scale_distribution_catalog(rows, plan)
        snapshot = {
            "version": 1, "kind": "initial", "report_md": RATINGS,
            "input_snapshot": {"plan": plan, "partial_rerun_source": {"scale_distributions": pool}},
            "qa_context_md": "<qa_context>合成报告</qa_context>",
            "qa_messages": [{"role": "ai", "content": "旧纯文本回答"}],
        }
        other = {
            "version": 2, "kind": "regenerate", "report_md": "# 另一版",
            "input_snapshot": {"plan": plan, "scale_distributions": []},
        }
        question = "把曲目 A 和曲目 C 放在一起做箱型图"
        choice = '{"qa_chart":{"question_ids":["p1-q0","p1-q2"],"view":"boxplot"}}'
        for history in (False, True):
            with self.subTest(history=history), tempfile.TemporaryDirectory(prefix="survey-qa-charts-") as tmp:
                source = {
                    "id": f"synthetic-qa-{history}", "mode": "standard",
                    "report_versions": [deepcopy(snapshot), deepcopy(other)], "active_report_version": 2,
                }
                source_id = source["id"]
                original_other = report_versions.resolve_report_version(source, 2)
                fake_model = AsyncMock(return_value=(choice, "synthetic-model"))
                with (
                    patch.object(history_storage, "HISTORY_FILE", str(Path(tmp) / "history.json")),
                    patch.object(survey_service, "call_model", fake_model),
                    patch.object(survey_service, "_current_login", AsyncMock(return_value=None)),
                    patch.object(survey_service, "_report_session_version_source", return_value=source),
                    patch.object(survey_service, "require_session_access", return_value=source),
                    patch.object(survey_service, "get_session", side_effect=HTTPException(404)),
                    patch.object(survey_service, "save_session") as save_session,
                    patch.object(survey_service, "save_to_history"),
                    patch.object(survey_service, "audit_log", AsyncMock()),
                ):
                    if history:
                        history_storage._save_history([source])
                        stream = survey_service.history_qa_stream(source_id, question, [source], object(), version=1)
                    else:
                        stream = survey_service.qa_stream(source_id, question, object(), version=1)
                    events = _event_payloads([event async for event in stream])
                    stored = history_storage._load_history()[0] if history else save_session.call_args.args[1]
                self.assertEqual(events[-1]["type"], "qa_done", events)
                self.assertEqual(events[-1]["version"], 1)
                self.assertIn("| 量表题目 | 均值 |", events[-1]["answer"])
                charts = events[-1]["charts"]
                self.assertEqual(types(charts), ["boxplot", "rating_stacked", "vertical_bar"])
                first, last = charts["items"][0]["data"]["boxplot_series"]
                for item, frozen in ((first, pool[0]), (last, pool[2])):
                    for field in ("q1", "q3", "whisker_low", "whisker_high", "outliers"):
                        self.assertEqual(item[field], frozen[field])
                saved = report_versions.resolve_report_version(stored, 1)["qa_messages"]
                self.assertEqual(saved[0], snapshot["qa_messages"][0])
                self.assertEqual(saved[-1]["charts"], charts)
                self.assertEqual(saved[-1]["content"], events[-1]["answer"])
                self.assertEqual(report_versions.resolve_report_version(stored, 2), original_other)
                fake_model.assert_awaited_once()
                prompt = "\n".join(m["content"] for m in fake_model.await_args.args[2])
                self.assertIn('"id":"p1-q2"', prompt)
                self.assertIn('"boxplot":true', prompt)

    async def test_qa_replaces_model_table_numbers_and_explains_missing_frozen_scope(self):
        rows, plan = ratings_fixture()
        pool = survey_stats.build_scale_distribution_catalog(rows, plan)
        source = {"input_snapshot": {"plan": plan, "scale_distributions": pool}}
        text, charts = await survey_service._finalize_qa_charts(
            source, "评分对比", RATINGS.replace("3.82", "999").replace("| 125 |", "| 888 |"),
        )
        self.assertIn("| 曲目 A | 3.82 |", text)
        self.assertNotIn("999", text)
        self.assertNotIn("888", text)
        self.assertEqual(types(charts)[0], "boxplot")
        text, charts = await survey_service._finalize_qa_charts(
            {"version": 2, "plan": plan, "scale_distributions": pool},
            "生成箱型图", '{"qa_chart":{"question_ids":["p1-q0"],"view":"boxplot"}}',
        )
        self.assertIn("缺少可核验的数据", text)
        self.assertIsNone(charts)

    async def test_quick_freezes_and_saves_charts_and_preserves_audit_body_index(self):
        rows, plan = ratings_fixture()
        sess = {"mode": "standard", "report_mode": "quick", "rows": rows,
                "confirmed_columns": [{**col, "column_indexes": [col["index"]]} for col in plan["columns"]],
                "selected_question_keys": ["0", "1", "2"]}
        sess["plan"] = quick_plan_fixture(sess, plan["parts"])
        body = RATINGS + "\n结论需要结合有效样本解读。\n"
        with runtime(sess, AsyncMock(return_value=(body, "writer"))), patch.object(
            report_charts, "collect_chat_completion", AsyncMock(side_effect=TimeoutError)
        ) as rank:
            events = _event_payloads([event async for event in survey_service.report_stream("chart-quick", None)])
        self.assertFalse([event for event in events if event["type"] == "error"], events)
        done = next(event for event in events if event["type"] == "report_done")
        self.assertEqual(done["report_md"].strip(), body.strip())
        self.assertEqual(done["report_audit"]["checkpoint"]["draft"], done["report_md"])
        self.assertNotIn("scale_distributions", done["input_snapshot"]["postwrite_packet"])
        self.assertEqual(types(done["report_charts"])[0], "boxplot")
        self.assertEqual(sess["report_versions"][0]["report_charts"], done["report_charts"])
        rank.assert_awaited_once()
        checkpoint = deepcopy(done["report_audit"]["checkpoint"])
        with runtime(sess), patch.object(survey_service, "run_postwrite_pipeline", AsyncMock(return_value=checkpoint)), patch.object(
            report_charts, "collect_chat_completion", AsyncMock()
        ) as resume_rank:
            events = _event_payloads([event async for event in survey_service.report_stream(
                "chart-quick", None, resume_audit=True, base_version=1)])
        saved = next(event for event in events if event["type"] == "report_done")
        self.assertTrue(saved["audit_updated"])
        self.assertEqual(saved["report_charts"], done["report_charts"])
        resume_rank.assert_not_awaited()

    async def test_full_generation_statistics_sources_and_insight_publish_charts(self):
        for mode, external in (("insight", False), ("statistics", False), ("statistics", True)):
            with self.subTest(mode=mode, external=external):
                sess = _base_session()
                sess.update(report_mode=mode, mode="crosstab" if external else (
                    "quantitative" if mode == "statistics" else "standard"),
                    analysis_mode="quantitative" if mode == "statistics" else "qualitative",
                    stats_source="external_crosstab" if external else "python")
                if external:
                    sess["crosstab_parsed"] = {"segments": [{"label": "总体"}], "questions": [
                        {"name": "功能偏好", "options": [{"label": "甲", "values": {"总体": 0.6}},
                                                         {"label": "乙", "values": {"总体": 0.4}}]},
                    ]}
                    sess["crosstab_md"] = "有效样本(总计):总体=20"
                    writer = AsyncMock(return_value=("# 跑数表报告\n\n## 核心结论\n\n两类统计结果。", "writer"))
                else:
                    sess.update(rows=[["功能偏好"], ["甲"], ["乙"], ["乙"]],
                                confirmed_columns=[{"role": "single_choice", "column_indexes": [0], "name": "功能偏好"}])
                    sess["plan"] = quick_plan_fixture(sess)
                    writer = _writer("客观统计")
                    title, bug, core, review, action = writer.side_effect
                    part = "## Part 1 合成分析大纲\n\n" + (CHOICE if mode == "insight" else "乙是有效答案之一。")
                    writer.side_effect = [title, (part, "writer"), bug, core, review, action]

                with _isolated_report_runtime(sess, writer), patch.object(
                    report_charts, "collect_chat_completion", AsyncMock(side_effect=RuntimeError)
                ):
                    await survey_service.compute_survey_stats("chart-full", None)
                    events = _event_payloads([event async for event in survey_service.report_stream("chart-full", None)])
                self.assertFalse([event for event in events if event["type"] == "error"], events)
                done = next(event for event in events if event["type"] == "report_done")
                self.assertTrue(done["report_charts"]["items"])
                self.assertEqual(sess["report_versions"][0]["report_charts"], done["report_charts"])
                if external:
                    self.assertEqual(sess["scale_distributions"], [])
                    self.assertNotIn("boxplot", types(done["report_charts"]))

    async def test_initial_generation_publishes_one_multi_series_scale_chart_without_model_ranking(self):
        sess = _base_session()
        rows, plan = ratings_fixture()
        # Duplicate source headers can describe a repeated metric; confirmed labels identify the tracks.
        rows[0] = ["适合作为配乐的程度"] * 3
        sess.update(
            rows=rows, plan=plan, report_mode="insight", mode="standard", analysis_mode="qualitative",
            confirmed_columns=[{**column, "column_indexes": [column["index"]]} for column in plan["columns"]],
        )
        writer = _writer("音乐合成报告")
        title, bug, core, review, action = writer.side_effect
        writer.side_effect = [title, ("## Part 1 评分对比\n\n本节比较曲目反馈。", "writer"), bug, core, review, action]
        inject = survey_service.inject_qualitative_stats
        with (
            _isolated_report_runtime(sess, writer),
            patch.object(survey_service, "inject_qualitative_stats", wraps=inject),
            patch.object(report_charts, "collect_chat_completion", AsyncMock(side_effect=RuntimeError)) as rank,
        ):
            events = _event_payloads([event async for event in survey_service.report_stream(
                "chart-scale-initial", None, generation_kind="initial",
            )])

        self.assertFalse([event for event in events if event["type"] == "error"], events)
        done = next(event for event in events if event["type"] == "report_done")
        report = sess["report_versions"][0]["report_md"]
        self.assertEqual(report.count("| 量表题目 | 均值 |"), 1)
        self.assertIn("**评分横向对比**", report)
        self.assertNotIn("### 量表评分对比", report)
        self.assertTrue(any("**评分横向对比**" in call.args[1] for call in writer.await_args_list))
        item, = done["report_charts"]["items"]
        self.assertEqual(item["heading"], "Part 1 评分对比")  # Browser table anchor remains the Part heading.
        self.assertEqual(item["data"]["title"], "评分横向对比")
        self.assertEqual(types(done["report_charts"])[:2], ["boxplot", "rating_stacked"])
        self.assertEqual([series["label"] for series in item["data"]["boxplot_series"]], ["曲目 A", "曲目 B", "曲目 C"])
        self.assertEqual(item["data"]["stacked_rows"][2]["pct"]["5"], 44.0)
        self.assertEqual(done["report_charts"]["diagnostics"]["logical_calls"], 0)
        rank.assert_not_awaited()

    async def test_history_session_and_export_use_exact_version(self):
        owner = {"email": "owner@example.com"}
        sess = {**_base_session(), "mode": "standard", "owner_email": owner["email"]}
        charts = await report_charts.build_report_charts(CHOICE, use_llm=False)
        report_versions.append_report_version(sess, {"report_md": "# 合成报告\n\n" + CHOICE, "report_charts": charts},
                                              kind="initial")
        report_versions.append_report_version(sess, {"report_md": "# 第二版\n\n无表格"}, kind="regenerate", base_version=1)
        self.assertNotIn("report_charts", sess)
        self.assertNotIn("report_charts", report_versions.resolve_report_version(sess, 2))
        with tempfile.TemporaryDirectory() as folder, patch.object(history_storage, "HISTORY_FILE", str(Path(folder) / "history.json")):
            report_history.save_to_history("chart-history", sess)
            self.assertEqual(history_service.get_history_entry("chart-history", owner, 1)["report_charts"], charts)
            self.assertNotIn("report_charts", history_service.get_history_entry("chart-history", owner))
        with patch.object(survey_service, "get_session", return_value=sess):
            self.assertEqual(survey_service.get_session_report_version("chart-session", 1)["report_charts"], charts)
            self.assertNotIn("report_charts", survey_service.get_session_report_version("chart-session", 2))
        with patch.object(export_download, "get_session", return_value=sess):
            markdown, _, _ = await export_download.prepare_markdown_download("chart-session", 1)
            word, _, _ = await export_download.prepare_word_download("chart-session", 1)
            with patch.object(report_render, "html_to_pdf_bytes", return_value=b"%PDF") as pdf:
                await export_download.prepare_pdf_download("chart-session", 1)
            feishu = export_download.get_session_feishu_export_data("chart-session", 1)
        with ZipFile(io.BytesIO(word)) as zipped:
            word_xml = zipped.read("word/document.xml").decode()
        self.assertIn("<w:tbl>", word_xml)
        self.assertIn("<table>", pdf.call_args.args[0])
        for output in (markdown.decode(), feishu["report_md"]):
            self.assertIn(CHOICE.strip(), output)
        for output in (word_xml, pdf.call_args.args[0], markdown.decode(), feishu["report_md"]):
            self.assertNotIn("report_charts", output)
            self.assertNotIn("horizontal_bar", output)


if __name__ == "__main__":
    unittest.main()
