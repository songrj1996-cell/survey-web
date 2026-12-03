"""Selected-version input ownership and real quick orchestration, with mocked models only."""
import asyncio
from contextlib import ExitStack
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, patch

from app.services import report_modes as modes, report_versions as versions, survey_service as service
from app.services import export_download
from app.services import report_history
from app.services import report_engine, report_partial_rerun
from tests.test_survey_report_versions import _event_payloads


def source():
    return {"mode": "standard", "analysis_mode": "qualitative", "report_mode": "quick",
            "owner_key": "email:owner@example.com", "filename": "synthetic.csv",
            "rows": [["ID", "Q2 建议", "Q3 补充"], ["p1", "奖励很好", "有崩溃需核实"], ["p2", "奖励很好", ""]],
            "confirmed_columns": [{"role": "id", "column_indexes": [0]},
                                  {"role": "open_text", "name": "Q2 建议", "column_indexes": [1]},
                                  {"role": "open_text", "name": "Q3 补充", "column_indexes": [2]}],
            "selected_question_keys": ["1", "2"], "qualitative_context": {"background": "活动"}}


def snapshot(sess, title="一版"):
    return {"report_md": "# " + title, "report_style": "full", "report_mode": "quick",
            "input_snapshot": {**modes.freeze_report_inputs(sess), "report_engine": "postwrite-v1"}, "report_status": "complete"}


def profile_source():
    return {"mode": "standard", "report_mode": "quick", "owner_key": "email:owner@example.com",
            "rows": [["record", "uid", "rank", "games", "feedback", "other", "second uid"],
                     [0, "123 45", "Gold", 0, "Repeated feedback", "Freeform other", "private-second-id"],
                     [0, "123 45", "Silver", 1, "Repeated feedback", "A", "private-second-id"]],
            "confirmed_columns": [
                {"role": "id", "name_zh": "记录编号", "column_indexes": [0]},
                {"role": "mlbbid", "name_zh": "玩家编号", "column_indexes": [1]},
                {"role": "single_choice", "use_as_profile": True, "name_zh": "段位", "column_indexes": [2], "value_aliases": {"黄金": ["Gold"]}},
                {"role": "single_choice", "use_as_profile": True, "name_zh": "局数", "column_indexes": [3]},
                {"role": "open_text", "name_zh": "体验", "column_indexes": [4]},
                {"role": "single_choice", "name_zh": "偏好", "column_indexes": [5], "options": ["A", "其他"], "other_text": {"enabled": True}},
                {"role": "mlbbid", "name_zh": "另一编号", "column_indexes": [6]},
            ], "selected_question_keys": ["4", "5"]}


def legacy_profile_snapshot(sess):
    frozen = snapshot(sess)
    for question in frozen["input_snapshot"]["source_questions"]:
        question["sources"] = [{key: item[key] for key in ("response_id", "text", "source_id")}
                               for item in question["sources"]]
    return frozen


class FrozenModeTests(unittest.TestCase):
    def test_quick_stats_and_followup_share_confirmed_report_parts(self):
        import json
        from app.services.report_postwrite_inputs import freeze_inputs, qa_context
        from tests.test_report_postwrite_flow import quick_plan_fixture

        live = source()
        live["rows"] = [["ID", "满意度", "首选功能"], ["p1", "满意", "甲"], ["p2", "一般", "乙"]]
        live["confirmed_columns"][1].update(role="single_choice", name="满意度", options=["满意", "一般"])
        live["confirmed_columns"][2].update(role="single_choice", name="首选功能", options=["甲", "乙"])
        live["plan"] = quick_plan_fixture(live, [
            {"name": "体验评价", "column_indexes": [1]},
            {"name": "产品偏好", "column_indexes": [2]},
        ])
        live["plan_approved_at"] = "2026-11-25T13:00:00"
        frozen = freeze_inputs(live)
        packet = frozen["postwrite_packet"]
        self.assertEqual(frozen["plan"], packet["plan"])
        self.assertIn("体验评价", packet["statistics_markdown"])
        self.assertIn("产品偏好", packet["statistics_markdown"])
        live["plan"]["analysis_focus"]["core_question"] = "后改的重点"
        version_context = json.loads(qa_context("# 合成正文", frozen, quick=True).split("\n", 1)[1])
        self.assertNotEqual(version_context["sources"]["plan"]["analysis_focus"], live["plan"]["analysis_focus"])
        self.assertNotIn("audit", version_context)

    def test_unselected_label_profile_scope_survives_background_restore(self):
        sess = {
            "rows": [
                ["熟练英雄", "体验反馈"],
                ["Layla, Miya", "操作顺手"],
            ],
            "confirmed_columns": [
                {
                    "role": "open_text",
                    "use_as_profile": True,
                    "profile_scope": "label",
                    "name_zh": "熟练英雄",
                    "column_indexes": [0],
                },
                {"role": "open_text", "name_zh": "体验反馈", "column_indexes": [1]},
            ],
            "selected_question_keys": ["1"],
        }
        before = deepcopy(sess)

        analysis = modes.analysis_columns(sess)
        self.assertEqual(analysis[0]["role"], "ignore")
        self.assertFalse(analysis[0]["use_as_profile"])
        self.assertEqual(analysis[0]["profile_scope"], "label")

        questions = modes.collect_source_questions(sess)

        self.assertEqual(questions[0]["sources"][0]["profile"], {"熟练英雄": "Layla, Miya"})
        self.assertEqual(sess, before)

    def test_all_confirmed_profile_and_id_fields_are_retained_when_not_selected(self):
        sess = profile_source()
        before = deepcopy(sess)
        questions = modes.collect_source_questions(sess)
        self.assertEqual([question["question_key"] for question in questions], ["4", "5"])
        first, second = questions[0]["sources"]
        self.assertEqual(first["profile"], {"段位": "Gold", "局数": "0"})
        self.assertEqual(second["profile"], {"段位": "Silver", "局数": "1"})
        self.assertEqual(first["ids"], {"记录编号": "0", "玩家编号": "123 45", "另一编号": "private-second-id"})
        self.assertEqual(first["source_id"], second["source_id"])
        self.assertNotEqual(first["response_id"], second["response_id"])
        self.assertEqual(questions[1]["sources"][0]["profile"], first["profile"])
        self.assertEqual(sess, before)
        self.assertEqual([c["role"] for c in modes.analysis_columns(sess)][2:4], ["ignore", "ignore"])

    def test_duplicate_confirmed_metadata_names_do_not_drop_columns(self):
        sess = profile_source()
        sess["confirmed_columns"][6]["name_zh"] = "玩家编号"
        ids = modes.collect_source_questions(sess)[0]["sources"][0]["ids"]
        self.assertEqual(ids["玩家编号（列2）"], "123 45")
        self.assertEqual(ids["玩家编号（列7）"], "private-second-id")

    def test_legacy_metadata_uses_frozen_columns_and_exact_row_identity(self):
        sess = profile_source()
        old = legacy_profile_snapshot(sess)
        before = deepcopy(old)
        sess["confirmed_columns"][2].update(role="ignore", name_zh="当前错误名称")
        enriched = modes.enrich_source_metadata(old, sess)
        rows = modes.report_source_page(enriched, question_key="4")["items"]
        self.assertEqual(rows[0]["profile"], {"段位": "Gold", "局数": "0"})
        self.assertEqual(rows[1]["profile"], {"段位": "Silver", "局数": "1"})
        self.assertEqual(old, before)
        self.assertNotIn("当前错误名称", str(rows))

    def test_legacy_metadata_requires_fingerprint_and_every_source_identity_field(self):
        sess = profile_source()
        original = legacy_profile_snapshot(sess)
        for field in ("response_id", "text", "source_id"):
            old = deepcopy(original)
            old["input_snapshot"]["source_questions"][0]["sources"][0][field] += "-different"
            enriched = modes.enrich_source_metadata(old, sess)
            rows = modes.report_source_page(enriched, question_key="4")["items"]
            self.assertEqual(rows[0]["profile"], {}, field)
            self.assertEqual(rows[1]["profile"]["段位"], "Silver", field)
        old = deepcopy(original)
        old["input_snapshot"]["source_questions"][0]["question_key"] = "not-this-question"
        self.assertEqual(modes.report_source_page(modes.enrich_source_metadata(old, sess))["items"][0]["profile"], {})
        for remove in ("source_fingerprint", "confirmed_columns"):
            old = deepcopy(original)
            old["input_snapshot"].pop(remove)
            self.assertEqual(modes.report_source_page(modes.enrich_source_metadata(old, sess))["items"][0]["profile"], {})
        for owner_source in ({}, {**sess, "rows": []}, {**sess, "rows": [sess["rows"][0], *reversed(sess["rows"][1:])]}):
            self.assertEqual(modes.report_source_page(modes.enrich_source_metadata(original, owner_source))["items"][0]["profile"], {})

    def test_stored_metadata_is_authoritative_and_not_sent_to_quick_qa(self):
        sess = profile_source()
        stored = snapshot(sess)
        sources = stored["input_snapshot"]["source_questions"][0]["sources"]
        sources[0]["profile"]["数值"] = 0
        sess["rows"][1][2] = "Changed rank"
        page = modes.report_source_page(modes.enrich_source_metadata(stored, sess))
        self.assertEqual(page["items"][0]["profile"]["数值"], 0)
        from app.services.report_postwrite_inputs import freeze_inputs, qa_context
        context = qa_context("# Report", freeze_inputs(profile_source()), {})
        for private in ("private-second-id", "123 45", '"profile"', '"ids"'):
            self.assertNotIn(private, context)
        self.assertIn("Repeated feedback", context)

    def test_retired_report_is_rejected_without_mutating_source(self):
        old = {"report_mode": "quick", "report_md": "# 旧版逐题报告", "report_style": "quick"}
        before = deepcopy(old)
        with self.assertRaisesRegex(ValueError, "旧版逐题"):
            modes.prepare_report_markdown(old)
        self.assertEqual(old, before)

    def test_source_markdown_cannot_inject_active_markup(self):
        sess = source()
        sess["rows"][1][1] = '![tracking](https://invalid.example/image)\n# fake heading\n<script>bad</script>'
        exported = modes.prepare_report_markdown(snapshot(sess), "evidence")
        self.assertNotIn('![tracking](', exported)
        self.assertNotIn('\n# fake heading', exported)
        self.assertNotIn('<script>', exported)

    def test_branch_boundary_is_present_in_each_question_input(self):
        sess = source()
        sess["branch_rules"] = [{"parent_name": "是否参与", "allowed_options": ["是"], "targets": [{"indexes": [1]}]}]
        self.assertIn("是否参与", modes.collect_source_questions(sess)[0]["question"])

    def test_older_insight_retains_its_partial_source_after_current_plan_changes(self):
        from tests.test_report_partial_rerun import _entry
        entry = _entry()
        original = entry["report_versions"][0]
        original["input_snapshot"] = {"plan": deepcopy(entry["plan"]), "partial_rerun_source": deepcopy(entry["partial_rerun_source"])}
        entry["plan"]["parts"][0]["name"] = "新计划"
        entry["partial_rerun_source"] = {}
        capability = report_partial_rerun.partial_rerun_capability(entry, original)
        self.assertTrue(capability["available"])
        self.assertEqual(capability["parts"][0]["part_title"], "Part 1 概念评价")

    def test_selection_masks_analysis_without_losing_editor_definitions(self):
        sess = source()
        sess["selected_question_keys"] = ["2"]
        before = deepcopy(sess)
        actual = modes.analysis_columns(sess)
        self.assertEqual([c["role"] for c in actual], ["id", "ignore", "open_text"])
        self.assertEqual(sess, before)
        self.assertEqual([q["question_key"] for q in modes.collect_source_questions(sess)], ["2"])

    def test_default_selection_and_invalid_keys(self):
        columns = source()["confirmed_columns"]
        self.assertEqual(modes.selected_question_keys(columns), ["1", "2"])
        with self.assertRaises(ValueError):
            modes.selected_question_keys(columns, ["0"])

    def test_version_source_export_never_uses_current_editor_state(self):
        sess = source()
        versions.append_report_version(sess, snapshot(sess), kind="initial")
        sess["rows"][1][1] = "新版本原文"
        versions.append_report_version(sess, snapshot(sess, "二版"), kind="regenerate", base_version=1)
        with patch.object(export_download, "get_session", return_value=sess):
            original = export_download._get_session_report_source("id", 1)
        self.assertIn("奖励很好", modes.prepare_report_markdown(original, "evidence"))
        self.assertNotIn("新版本原文", modes.prepare_report_markdown(original, "evidence"))
        self.assertNotIn("奖励很好", modes.prepare_report_markdown(original))
        page = modes.report_source_page(original, question_key="1", offset=1, limit=1, q="奖励")
        self.assertEqual(page["total"], 2)
        self.assertEqual(page["items"][0]["response_id"], "1/r2")

    def test_legacy_version_does_not_borrow_new_versions_evidence(self):
        sess = source()
        versions.append_report_version(sess, {"report_md": "# legacy", "report_mode": "insight"}, kind="initial")
        versions.append_report_version(sess, snapshot(sess), kind="regenerate", base_version=1)
        with patch.object(export_download, "get_session", return_value=sess):
            original = export_download._get_session_report_source("id", 1)
        self.assertEqual(modes.report_source_page(original)["total"], 0)
        self.assertEqual(modes.resolve_report_mode(original), "insight")

    def test_inheritance_checks_source_then_restores_selected_configuration(self):
        sess = source()
        frozen = snapshot(sess)
        sess["selected_question_keys"] = ["2"]
        sess["report_mode"] = "statistics"
        restored = modes.inherit_report_inputs(sess, frozen)
        self.assertEqual(restored["report_mode"], "quick")
        self.assertEqual(restored["selected_question_keys"], ["1", "2"])
        sess["rows"][1][1] = "different"
        with self.assertRaises(ValueError):
            modes.inherit_report_inputs(sess, frozen)

class ExistingInsightLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_standard_insight_uses_complete_writer_and_report_structure(self):
        await self._assert_full_insight(large=False)

    async def test_large_insight_uses_large_writer_requirements_and_full_structure(self):
        await self._assert_full_insight(large=True)

    def test_large_insight_keeps_subjective_scope_notice_in_objective_only_part(self):
        from tests.test_report_partial_rerun import _open_text, _plan, _theme

        plan = _plan()
        plan["parts"][1]["column_indexes"] = [1]
        headers = ["玩家ID", "总体评分", "概念排名原因", "其他建议"]
        part = report_engine._writer_parts_meta(plan, headers)[1]
        query = report_engine._build_writer_part_context_query(
            part,
            part_stats_md="",
            open_text=_open_text(),
            plan=plan,
            headers=headers,
            clustered_themes={"2": _theme("2", 2, 1, "概念评价", "概念清晰度")},
        )
        self.assertIn("<open_text>（本 Part 没有开放题", query)
        self.assertNotIn("本问卷没有开放题", query)
        self.assertNotIn("概念一更清楚。", query)

    async def _assert_full_insight(self, *, large):
        from app.services import report_render, stats_presentation
        from tests.test_report_partial_rerun import _open_text, _plan, _stats_md, _theme
        from tests.test_survey_report_versions import _base_session, _isolated_report_runtime, _writer

        sess = _base_session()
        sess.update(
            mode="standard", report_mode="insight", analysis_mode="qualitative",
            plan=_plan(), stats_md=_stats_md(), open_text=_open_text(),
            rows=[["玩家ID", "总体评分", "概念排名原因", "其他建议"], ["A", "4", "合成反馈", ""]],
            qualitative_context={"problem": "合成活动背景"},
        )
        if large:
            sess["open_text"][2] *= service.LARGE_SAMPLE_THRESHOLD + 1
        viewpoint_titles = ["合成大样本主题"]
        if large:
            viewpoint_titles.extend(f"测试观点 {index}" for index in range(2, 16))

        async def fake_themes(*_args, **_kwargs):
            clustered = _theme("2", 2, 1, "概念评价", "合成大样本主题")
            for item in clustered["themes"]:
                item.update(positive_summary="", positive_count=0, negative_summary="", negative_count=0)
                item["quote_evidence"] = [{"source": "玩家ID=A；地区=中国", "quote": "概念一更清楚。"}]
            for index, name in enumerate(viewpoint_titles[1:], 2):
                extra = {**clustered["themes"][0], "id": f"T{index + 2}", "name": name}
                clustered["all_themes"].append(extra)
                clustered["themes"].append(extra)
            yield ("result", {"2": clustered})

        async def fake_viewpoints(*_args, **_kwargs):
            yield ("result", [])

        title, _, core, review, action = _writer("洞察").side_effect
        viewpoints = "\n\n".join(
            f"**观点：{name}**\n\n"
            "- **提及情况：** 1名玩家提及，占本题2名有效回答玩家的50.0%。\n"
            "**相关具体信息引用：**\n\n"
            "| 玩家ID | 画像信息 | 中文翻译 |\n|---|---|---|\n| A | 中国 | 概念一更清楚。 |"
            for name in viewpoint_titles
        )
        part = (
            "## Part 1 概念评价\n\n**本节总结：**\n\n1. **合成发现**：概念表达更清楚。\n\n"
            + viewpoints
        )
        draft = "\n".join(line for line in part.splitlines() if not line.startswith("- **提及情况：**")) if large else part
        writer = AsyncMock(side_effect=[
            title, (draft, "writer-model"),
            *([(part, "writer-model")] if large else []),
            ("## Part 2 补充反馈\n\n**本节总结：**\n\n教程反馈", "writer-model"),
            ("## Bug 或待确认问题\n\n合成问题", "writer-model"),
            core, review, ("格式待修复", "writer-model"), action,
        ])
        with (
            _isolated_report_runtime(sess, writer),
            patch.object(service, "_batch_qualitative_analysis", fake_themes),
            patch.object(service, "build_report_viewpoint_stats", fake_viewpoints),
            patch.object(service, "inject_qualitative_stats", stats_presentation.inject_qualitative_stats),
            patch.object(service, "_inject_research_background", report_render._inject_research_background),
            patch.object(service, "_report_writer_attempt_callback", wraps=service._report_writer_attempt_callback) as callback,
        ):
            events = _event_payloads([event async for event in service.report_stream("full-insight", None)])
        self.assertFalse([event for event in events if event["type"] == "error"], events)
        expected_steps = ["title", "part", "part", "bug_check", "core", "core_review", "action", "action_repair"]
        if large:
            expected_steps.insert(2, "part_mention_repair")
        self.assertEqual([call.kwargs["step"] for call in callback.call_args_list], expected_steps)
        part_query = writer.await_args_list[1].args[1]
        self.assertIn("<report_spec>", part_query)
        self.assertIn("**本节总结：**", part_query)
        self.assertIn("观点自己的 1–5 条", part_query)
        self.assertNotIn("不写本节总结", part_query)
        self.assertNotIn("不生成逐观点引用表", part_query)
        if large:
            self.assertIn("主观题原文展示（关键）", part_query)
            self.assertIn("确定性插入", part_query)
            self.assertIn("合成大样本主题", part_query)
            self.assertIn("玩家ID=A；地区=中国", part_query)
            self.assertIn("15 个观点块缺少独立的提及情况行", writer.await_args_list[2].args[1])
            self.assertNotIn("合成大样本主题", writer.await_args_list[3].args[1])
            streamed = "".join(event["content"] for event in events if event["type"] == "chunk")
            self.assertEqual(streamed.count("## Part 1 概念评价"), 1)
            self.assertIn(part, streamed)

        report = sess["report_md"]
        stats_block = service.render_qualitative_stats_by_part(_stats_md(), _plan())["Part 1 概念评价"]
        self.assertEqual(report.count(stats_block), 1)
        for expected in ("## 调研背景", "合成活动背景", "以下为详细信息", "## Bug 或待确认问题",
                         "## 行动建议", "相关具体信息引用", "| A | 中国 | 概念一更清楚。 |"):
            self.assertIn(expected, report)


class PartMentionRepairLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_report_only_publishes_the_final_part(self):
        from tests.test_report_partial_rerun import _open_text, _plan, _stats_md, _theme
        from tests.test_survey_report_versions import _base_session, _isolated_report_runtime

        original = (
            "## Part 1 概念评价\n\n"
            "**观点：名称清晰**\n- **提及情况：** 1名玩家提及，占本题有效回答玩家的50.0%\n\n"
            "**观点：概念辨认**\n- **主要发现：** 1名玩家认为概念清楚。\n"
            "**相关具体信息引用：**\n| 玩家ID | 画像信息 | 中文翻译 |\n| A | — | 概念清楚 |"
        )
        repaired = original.replace(
            "**相关具体信息引用：**",
            "- **提及情况：** 1名玩家提及，占本题有效回答玩家的50.0%\n**相关具体信息引用：**",
        )
        stats_block = service.render_qualitative_stats_by_part(_stats_md(), _plan())["Part 1 概念评价"]
        scenarios = (
            ("complete", repaired, None, True, 0, repaired),
            ("accepted", original, repaired, True, 1, repaired),
            ("unchanged", original, original, True, 1, original),
            ("exception", original, RuntimeError(), True, 1, original),
            ("timeout", original, "timeout", True, 1, original),
            ("no_catalog", original, None, False, 0, original),
            ("wrong_heading", original, repaired.replace("## Part 1", "## Part 3"), True, 1, original),
            ("dropped_viewpoint", original, original.split("\n\n**观点：概念辨认", 1)[0], True, 1, original),
            ("copied_stats", original, f"{repaired}\n\n{stats_block}", True, 1, original),
        )

        for name, draft, repair_result, catalog_available, calls, expected in scenarios:
            with self.subTest(name=name):
                sess = _base_session()
                sess.update(
                    rows=[["玩家ID", "总体评分", "概念排名原因", "其他建议"], ["A", 4, "概念清楚", "建议"]],
                    plan=_plan(), stats_md=_stats_md(), open_text=_open_text() if catalog_available else {},
                )
                if not catalog_available:
                    sess["plan"]["parts"][0]["column_indexes"] = [1]
                repair_messages = []

                async def batch(*_args, **_kwargs):
                    yield ("result", {"2": _theme("2", 2, 1, "概念评价", "概念辨认")})

                async def synthesize(*_args, **_kwargs):
                    yield ("result", [])

                async def write(messages, query, **_kwargs):
                    if "个观点块缺少独立的提及情况行" in query:
                        repair_messages.append(deepcopy(messages))
                        if repair_result == "timeout":
                            await asyncio.sleep(60)
                        if isinstance(repair_result, Exception):
                            raise repair_result
                        return repair_result, "mock"
                    if "现在**只**写 `## Part 1 概念评价`" in query:
                        answer = draft
                    elif "现在**只**写 `## Part 2 补充反馈`" in query:
                        answer = "## Part 2 补充反馈\n合成反馈。"
                    elif "只**输出报告的一级标题" in query:
                        answer = "# 测试报告"
                    elif "核心结论覆盖与表达复核" in query:
                        answer = "PASS"
                    elif "撰写 `## 行动建议` 模块" in query:
                        answer = "## 行动建议\n\n1. **核实反馈**。"
                    elif "<!--CORE_START-->" in query and "## 核心结论" in query:
                        answer = "<!--CORE_START-->\n## 核心结论\n合成结论。\n<!--CORE_END-->"
                    else:
                        answer = "NONE"
                    messages.extend([{"role": "user", "content": query}, {"role": "assistant", "content": answer}])
                    return answer, "mock"

                with (
                    _isolated_report_runtime(sess, AsyncMock(side_effect=write)),
                    patch.object(service, "_batch_qualitative_analysis", batch),
                    patch.object(service, "build_report_viewpoint_stats", synthesize),
                    patch.object(service, "_PART_MENTION_REPAIR_TIMEOUT_SECONDS", 0.03),
                    patch.object(service, "runtime_log") as log,
                ):
                    events = _event_payloads([
                        event async for event in service.report_stream("part-repair", None)
                    ])
                self.assertFalse([item for item in events if item["type"] == "error"])
                self.assertTrue(any(item["type"] == "report_done" for item in events))
                self.assertEqual(len(repair_messages), calls)
                if repair_messages:
                    self.assertIn("[QVIEW:2:T2]", repair_messages[0][-2]["content"])
                    self.assertEqual(repair_messages[0][-1], {"role": "assistant", "content": draft})
                streamed = "".join(item["content"] for item in events if item["type"] == "chunk")
                self.assertEqual(streamed.count("## Part 1 概念评价"), 1)
                self.assertIn(expected, streamed)
                self.assertIn(expected, sess["report_md"])
                self.assertEqual(
                    [call.args[1] for call in log.call_args_list if call.kwargs.get("step") == "part_mention_repair"],
                    ([] if not calls else ["info" if name == "accepted" else "warning"]),
                )


if __name__ == "__main__":
    unittest.main()
