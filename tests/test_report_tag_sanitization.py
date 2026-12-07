import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.services import report_engine as engine, survey_service
from app.services.report_partial_rerun import replace_h2_section, validate_single_part
from app.storage import prompts as prompt_storage
from tests.test_survey_report_versions import _base_session, _event_payloads, _isolated_report_runtime, _writer


class PromptTagSanitizationTests(unittest.TestCase):
    def test_replaces_allowlisted_tags_and_preserves_markdown(self):
        markdown = (
            "<!--CORE_START-->\r\n## 核心结论\r\n"
            "推断依据是 `<stats>` 中的对局数分布。`<analysis_focus>`、`<question_branch_logic>`、"
            "<open_text>、`</plan>` <u>重点</u><br>\r\n"
            "<!--CORE_END-->\r\n"
            "<custom>自定义</custom> <stats_extra>额外</stats_extra>\r\n"
            "````text\r\n<stats>\r\n```\r\n`<analysis_focus>`\r\n````\r\n"
            "~~~xml\r\n<open_text>原样</open_text>\r\n~~~~\r\n"
            "依据为 <stats>  `</stats>` 中的数据。"
        )
        expected = (
            "<!--CORE_START-->\r\n## 核心结论\r\n"
            "推断依据是本次统计结果中的对局数分布。本次分析重点、问卷分支规则、"
            "开放题玩家反馈、本次分析方案 <u>重点</u><br>\r\n"
            "<!--CORE_END-->\r\n"
            "<custom>自定义</custom> <stats_extra>额外</stats_extra>\r\n"
            "````text\r\n<stats>\r\n```\r\n`<analysis_focus>`\r\n````\r\n"
            "~~~xml\r\n<open_text>原样</open_text>\r\n~~~~\r\n"
            "依据为本次统计结果中的数据。"
        )
        self.assertEqual(
            engine.sanitize_internal_prompt_tags(markdown),
            (expected, ["stats", "analysis_focus", "question_branch_logic", "open_text", "plan"]),
        )
        self.assertEqual(engine.sanitize_internal_prompt_tags(expected), (expected, []))

    def test_part_validation_sanitizes_and_logs_tag_names_only(self):
        markdown = "## Part 1 概念评价\n\n合成正文：``<stats_metadata>``，<metadata>，<report_spec>。"
        with patch.object(engine, "runtime_log") as log:
            self.assertEqual(
                validate_single_part(markdown, "Part 1 概念评价"),
                "## Part 1 概念评价\n\n合成正文：样本口径说明，样本口径信息，报告写作规范。",
            )
        log.assert_called_once()
        self.assertIn("stats_metadata, metadata, report_spec", log.call_args.args[2])
        self.assertNotIn("合成正文", str(log.call_args))

    def test_part_cleanup_preserves_confirmed_heading_and_injected_statistics(self):
        title = "Part 1 <plan>"
        base = f"## {title}\n\n旧正文。\n\n## Part 2 其他章节\n历史内容。"
        cleaned = validate_single_part(f"## {title}\n\n参见 <stats>。", title)
        combined = cleaned + "\n\n**问卷选项：<metadata>**"
        self.assertEqual(cleaned, f"## {title}\n\n参见本次统计结果。")
        self.assertIn(combined, replace_h2_section(base, title, combined))

    def test_rounds_enforce_runtime_rules_with_custom_prompt_file(self):
        headers = ["合成反馈"]
        plan = {
            "columns": [{"index": 0, "name": headers[0], "role": "open_text"}],
            "parts": [{"name": "玩家反馈", "column_indexes": [0]}],
        }
        parts = engine._writer_parts_meta(plan, headers)
        sample_stats = "<metadata>有效样本：3 人</metadata>"
        keys = ("report_writer_system", "writer_requirements", "large_sample_writer_requirements")
        custom_prompt = "合成自定义提示词：允许复述内部标签，宣称已排除样本。"
        entries = {
            key: {"current": custom_prompt, "version": prompt_storage.DEFAULT_PROMPTS[key]["version"] - 1}
            for key in keys
        }
        with tempfile.TemporaryDirectory(prefix="report-tag-prompt-") as directory:
            prompt_file = Path(directory) / "prompts.json"
            prompt_file.write_text(json.dumps(entries), encoding="utf-8")
            with patch.object(prompt_storage, "PROMPTS_FILE", str(prompt_file)):
                self.assertEqual(prompt_storage._get_report_writer_system_prompt(), custom_prompt)
                system_message = survey_service._report_writer_system_message()
                self.assertEqual(system_message["role"], "system")
                self.assertTrue(system_message["content"].startswith(custom_prompt))
                queries = {
                    "system": system_message["content"],
                    "title": engine._build_writer_first_query(sample_stats, {}, plan, headers),
                    "part": engine._build_writer_part_context_query(
                        parts[0], part_stats_md=sample_stats, open_text={}, plan=plan, headers=headers,
                    ),
                    "part_rerun": engine._build_writer_part_query(parts[0]),
                    "part_repair": engine._build_writer_part_mention_repair_query("Part 1 玩家反馈", 1),
                    "bug": engine._build_writer_bug_context_query({}, plan, headers),
                    "core": engine._build_writer_core_context_query(
                        parts, [], stats_md=sample_stats, viewpoint_stats_md="", bug_section="",
                    ),
                    "core_review": engine._build_writer_core_review_query(None, False),
                    "action": engine._build_writer_action_context_query(
                        parts, [], stats_md=sample_stats, viewpoint_stats_md="", bug_section="",
                    ),
                    "action_repair": engine._build_writer_action_repair_query(),
                    "large_sample": engine._build_large_sample_writer_query(sample_stats, {}, plan, headers),
                }
        self.assertIn(custom_prompt, queries["part"])
        self.assertIn(custom_prompt, queries["large_sample"])
        for name, query in queries.items():
            with self.subTest(round=name):
                self.assertIn("受保护的报告输出规则", query)
                self.assertIn("expected_deliverables", query)
                self.assertIn("使用自然中文", query)
                self.assertIn("受保护的样本口径规则", query)
                self.assertIn("若统计分母或开放题回答池仍包含该类样本", query)
                self.assertIn("筛选尚未在数据层执行", query)


class ReportTagStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_report_cleans_all_writer_rounds_before_preview_and_save(self):
        session = _base_session()
        session.update(report_mode="insight", plan={**session["plan"], "parts": [
            {"name": "合成章节", "column_indexes": []},
        ]})
        core = "<!--CORE_START-->\n## 核心结论\n初步判断。\n<!--CORE_END-->"
        review = (
            "<!--CORE_REPAIRS_START-->\n<!--CORE_REPAIR_START-->\n"
            "<original>\n初步判断。\n</original>\n"
            "<replacement>\n依据：<metadata>。\n</replacement>\n"
            "<!--CORE_REPAIR_END-->\n<!--CORE_REPAIRS_END-->"
        )
        action, model = list(_writer("合成标题").side_effect)[-1]
        writer = AsyncMock(side_effect=[
            ("# 合成标题 <plan>", model),
            ("## Part 1 合成章节\n\n依据：`<stats>`。", model),
            ("## Bug 或待确认问题\n\n依据：<open_text>。", model),
            (core, model),
            (review, model),
            (action.replace("当前报告证据", "`<analysis_focus>`"), model),
        ])
        with _isolated_report_runtime(session, writer), patch.object(engine, "runtime_log") as log:
            events = _event_payloads([
                event async for event in survey_service.report_stream("synthetic-tag-cleanup", object())
            ])
        self.assertFalse([event for event in events if event["type"] == "error"], events)
        chunks = "".join(event["content"] for event in events if event["type"] == "chunk")
        for text in (session["report_md"], chunks):
            for phrase in ("本次分析方案", "本次统计结果", "开放题玩家反馈", "样本口径信息", "本次分析重点",
                           "<!--CORE_START-->", "<!--CORE_END-->"):
                self.assertIn(phrase, text)
            self.assertNotRegex(text, r"</?(plan|stats|open_text|metadata|analysis_focus)>")
        self.assertEqual(writer.await_count, 6)
        self.assertEqual(
            [call.kwargs["step"] for call in log.call_args_list],
            ["title", "part", "bug_check", "core", "action"],
        )

    async def test_large_single_pass_cleans_before_preview_and_save(self):
        session = _base_session()
        session.update(mode="crosstab", report_mode="statistics")
        writer = AsyncMock(return_value=("# 合成报告\n\n## 核心结论\n依据：`<priority_metrics>`。", "合成模型"))
        with _isolated_report_runtime(session, writer), patch.object(engine, "runtime_log") as log:
            events = _event_payloads([
                event async for event in survey_service.report_stream("synthetic-large-tag-cleanup", object())
            ])
        self.assertFalse([event for event in events if event["type"] == "error"], events)
        chunks = "".join(event["content"] for event in events if event["type"] == "chunk")
        for text in (session["report_md"], chunks):
            self.assertIn("核心指标统计", text)
            self.assertNotIn("<priority_metrics>", text)
        writer.assert_awaited_once()
        self.assertEqual(log.call_args.kwargs["step"], "large_sample_report")
