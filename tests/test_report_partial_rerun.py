import json
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
import survey_stats

from app.services import (
    history_service,
    report_history,
    report_partial_rerun,
    report_versions,
    survey_service,
)
from app.storage import history as history_storage


def _login():
    return {
        "email": "partial-rerun@example.com",
        "open_id": "",
        "name": "Partial Rerun Tester",
    }


def _plan():
    return {
        "columns": [
            {"index": 0, "name": "玩家ID", "role": "id"},
            {"index": 1, "name": "总体评分", "role": "scale"},
            {"index": 2, "name": "概念排名原因", "role": "open_text"},
            {"index": 3, "name": "其他建议", "role": "open_text"},
        ],
        "parts": [
            {"name": "概念评价", "column_indexes": [1, 2]},
            {"name": "补充反馈", "column_indexes": [3]},
        ],
        "cross_tabs": [],
        "open_questions": [2, 3],
    }


def _stats_md():
    return """## Part 1 概念评价

### 总体评分

- 均值: 4.00

| 评分 | 人数 | 占比 |
|---|---:|---:|
| 4 | 2 | 100.0% |

## Part 2 补充反馈
"""


def _open_text():
    return {
        2: [
            {
                "respondent_key": "玩家ID=A",
                "ids": {"玩家ID": "A"},
                "profile": {"地区": "中国"},
                "segments": {},
                "text": "概念一更清楚。",
                "ignored_extra": "must not persist",
            },
            {
                "respondent_key": "玩家ID=B",
                "ids": {"玩家ID": "B"},
                "profile": {"地区": "印尼"},
                "segments": {},
                "text": "概念二更有新鲜感。",
            },
        ],
        3: [
            {
                "respondent_key": "玩家ID=A",
                "ids": {"玩家ID": "A"},
                "profile": {"地区": "中国"},
                "segments": {},
                "text": "希望教程更短。",
            }
        ],
    }


def _theme(scope_key, col_idx, part_index, part_name, name):
    return {
        "column_index": col_idx,
        "part_index": part_index,
        "part_name": part_name,
        "filter_desc": "",
        "col_name": "概念排名原因" if col_idx == 2 else "其他建议",
        "total": 2 if col_idx == 2 else 1,
        "count_unit": "players",
        "themes": [
            {
                "id": f"T{scope_key}",
                "name": name,
                "description": name,
                "count": 1,
                "percentage": 50.0 if col_idx == 2 else 100.0,
                "quotes": ["代表原文"],
                "respondent_keys": ["玩家ID=A"],
            }
        ],
        "all_themes": [
            {
                "id": f"T{scope_key}",
                "name": name,
                "description": name,
                "count": 1,
                "percentage": 50.0 if col_idx == 2 else 100.0,
                "quotes": ["代表原文"],
                "respondent_keys": ["玩家ID=A"],
            }
        ],
        "other_themes": [],
    }


def _base_report():
    return """# 概念研究报告

<!--CORE_START-->
## 核心结论

### 总体判断

旧核心判断。
<!--CORE_END-->

---------------- 以下为详细信息，各位可以按需查看 ----------------

## Part 1 概念评价

**本节总结：**

1. **旧总结**：旧内容。

## Part 2 补充反馈

**本节总结：**

1. **保持原样**：教程反馈。

## 行动建议

1. **旧建议**（优先级：中）
   - **核心判断：** 旧判断
"""


def _entry(*, ratings=False):
    plan = _plan()
    sess = {
        "mode": "",
        "plan": plan,
        "rows": [
            ["玩家ID", "总体评分", "概念排名原因", "其他建议"],
            ["A", "4", "概念一更清楚。", "希望教程更短。"],
            ["B", "4", "概念二更有新鲜感。", ""],
        ],
        "open_text": _open_text(),
        "stats_md": _stats_md(),
        "stats_source": "python",
        "qualitative_context": {"problem": "选择更好的概念"},
        "file_sha256": "file-hash",
        "questionnaire_sha256": "questionnaire-hash",
    }
    if ratings:
        names = [f"曲目 {letter} 作为高光视频配乐的评分" for letter in "ABCD"]
        for index, name in enumerate(names, 4):
            plan["columns"].append({"index": index, "name": name, "role": "scale", "min": 1, "max": 5})
            plan["parts"][0]["column_indexes"].append(index)
        sess["rows"] = [
            [*sess["rows"][0], "配乐评分一", "配乐评分一", "配乐评分二", "配乐评分二"],
            *[[str(i), 4, "好", "", a, b, c, d] for i, (a, b, c, d) in enumerate([
                (1, 1, 2, 3), (4, 2, 4, 3), (4, 3, 4, 4),
                (5, 4, 4, 4), (5, 4, 5, 5), (5, 5, 5, 5),
            ])],
        ]
        sess["stats_md"], _ = survey_stats.compute(sess["rows"], plan)
        sess["scale_distributions"] = survey_stats.build_scale_distribution_catalog(sess["rows"], plan)
    source = report_partial_rerun.build_partial_rerun_source(sess)
    themes = {
        "2": _theme("2", 2, 1, "概念评价", "旧概念主题"),
        "3": _theme("3", 3, 2, "补充反馈", "教程建议"),
    }
    artifacts = report_partial_rerun.build_analysis_artifacts(
        source,
        use_large_mode=False,
        clustered_themes=themes,
        report_viewpoints=[],
        viewpoint_stats_md="<subjective_viewpoint_stats>旧目录</subjective_viewpoint_stats>",
        cluster_diagnostics={"2": {"status": "completed"}, "3": {"status": "completed"}},
        cluster_metrics={"scope_count": 2, "elapsed_seconds": 12},
    )
    snapshot = {
        "version": 1,
        "kind": "initial",
        "base_version": None,
        "instruction": "",
        "created_at": "2026-08-31T10:00:00",
        "report_md": _base_report(),
        "title": "概念研究报告",
        "qa_context_md": "<qa_context>\n<report>\n旧报告\n</report>\n<rows>\n保留原始上下文\n</rows>\n</qa_context>",
        "qa_messages": [],
        "qa_provider": "",
        "qa_model": "",
        "report_writer_provider": "direct_llm",
        "report_writer_model": "writer-old",
        "analyst_conv_id": "",
        "analyst_app": "standard",
        "comparison_validation": {},
        "analysis_artifacts": artifacts,
    }
    return {
        "id": "11111111-1111-1111-1111-111111111111",
        "owner_key": "email:partial-rerun@example.com",
        "owner_email": "partial-rerun@example.com",
        "owner_open_id": "",
        "owner_name": "Partial Rerun Tester",
        "report_no": "R-010",
        "filename": "survey.xlsx",
        "title": "概念研究报告",
        "created_at": "2026-08-31T10:00:00",
        "mode": "",
        "plan": plan,
        "stats_md": sess["stats_md"],
        "qualitative_context": sess["qualitative_context"],
        "partial_rerun_source": source,
        "report_md": _base_report(),
        "report_versions": [snapshot],
        "active_report_version": 1,
        "next_report_version": 2,
    }


class PartialRerunContractTests(unittest.TestCase):
    def test_source_is_minimal_and_fingerprinted(self):
        entry = _entry()
        source = entry["partial_rerun_source"]
        self.assertNotIn("rows", source)
        self.assertNotIn("ignored_extra", source["open_text"]["2"][0])
        self.assertTrue(source["plan_fingerprint"])
        self.assertTrue(source["source_fingerprint"])

    def test_capability_maps_questions_to_stable_parts(self):
        entry = _entry()
        snapshot = report_versions.resolve_report_version(entry, 1)
        capability = report_partial_rerun.partial_rerun_capability(entry, snapshot)
        self.assertTrue(capability["available"])
        self.assertEqual(capability["questions"][0]["scope_key"], "2")
        self.assertEqual(capability["questions"][0]["part_title"], "Part 1 概念评价")
        self.assertEqual(capability["parts"][0]["scope_keys"], ["2"])

    def test_legacy_or_drifted_version_is_not_eligible(self):
        entry = _entry()
        snapshot = report_versions.resolve_report_version(entry, 1)
        snapshot.pop("analysis_artifacts")
        self.assertFalse(
            report_partial_rerun.partial_rerun_capability(entry, snapshot)["available"]
        )
        snapshot = report_versions.resolve_report_version(entry, 1)
        entry["plan"]["parts"][0]["name"] = "变化后的标题"
        result = report_partial_rerun.partial_rerun_capability(entry, snapshot)
        self.assertFalse(result["available"])
        self.assertIn("指纹不一致", result["reason"])

        entry = _entry()
        snapshot = report_versions.resolve_report_version(entry, 1)
        entry["partial_rerun_source"]["open_text"]["2"][0]["text"] = "被篡改"
        result = report_partial_rerun.partial_rerun_capability(entry, snapshot)
        self.assertFalse(result["available"])
        self.assertIn("指纹不一致", result["reason"])

    def test_part_validation_and_replacement_are_strict(self):
        good = "## Part 1 概念评价\n\n**本节总结：** 新内容"
        replaced = report_partial_rerun.replace_h2_section(
            _base_report(), "Part 1 概念评价", good
        )
        self.assertIn("新内容", replaced)
        self.assertIn("**保持原样**：教程反馈。", replaced)
        with self.assertRaisesRegex(ValueError, "不得夹带"):
            report_partial_rerun.validate_single_part(
                good + "\n\n## Part 2 补充反馈\n污染", "Part 1 概念评价"
            )
        with self.assertRaisesRegex(ValueError, "必须且只能"):
            report_partial_rerun.validate_single_part(
                "## Part 1 错误标题\n内容", "Part 1 概念评价"
            )

    def test_history_detail_exposes_targets_but_not_persisted_raw_source(self):
        entry = _entry()
        with patch.object(
            history_service,
            "_load_history_with_report_numbers",
            return_value=[deepcopy(entry)],
        ):
            detail = history_service.get_history_entry(entry["id"], _login(), 1)
        self.assertNotIn("partial_rerun_source", detail)
        self.assertNotIn("analysis_artifacts", detail)
        self.assertTrue(detail["partial_rerun"]["available"])
        self.assertEqual(detail["partial_rerun"]["questions"][0]["scope_key"], "2")
        self.assertEqual(detail["partial_rerun"]["questions"][0]["theme_status"], "ok")
        self.assertEqual(detail["partial_rerun"]["missing_part_indexes"], [])

    def test_session_toolbar_follows_selected_version_and_omits_frozen_material(self):
        entry = _entry()
        older = entry["report_versions"][0]
        current = deepcopy(older)
        current.update(version=2, kind="regenerate", base_version=1)
        entry["report_versions"].append(current)
        entry["active_report_version"] = 2
        older["analysis_artifacts"]["clustered_themes"].pop("2")
        with patch.object(survey_service, "get_session", return_value=entry):
            active = survey_service.get_session_report_versions(entry["id"])
            selected = survey_service.get_session_report_version(entry["id"], 1)
        self.assertEqual(active["partial_rerun"]["missing_scope_keys"], [])
        self.assertEqual(selected["active_version"], 2)
        self.assertEqual(selected["partial_rerun"]["missing_scope_keys"], ["2"])
        self.assertNotIn("questions", selected["partial_rerun"])
        self.assertNotIn("source_fingerprint", selected["partial_rerun"])


class PartialIntentTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_subjective_retry_and_objective_limits_precede_model(self):
        with (
            patch.object(survey_service, "collect_chat_completion", new_callable=AsyncMock) as model,
            patch.object(survey_service, "runtime_log"),
        ):
            for instruction in (
                "请补齐 Part 2、Part 4 的主观题观点统计",
                "重新整理开放题主题归类、观点量级、提及人数和占比",
                "保持原样本筛选，只统计提及观点的玩家人数与占比",
                "重跑主观题观点统计并重写正文",
            ):
                with self.subTest(instruction=instruction):
                    spec, diag = await survey_service._parse_partial_stats_intent(instruction, {}, {}, None)
                    self.assertEqual(spec, {"action": "unchanged"})
                    self.assertEqual(diag["logical_calls"], 0)
                    self.assertEqual(diag["retry_only"], "重写正文" not in instruction)
            for instruction in (
                "重跑观点量级，同时新增地区交叉分组",
                "只统计付费玩家的主观题观点", "补跑主观题观点统计，并按地区统计各组人数",
                "主观题照旧，修改样本筛选", "按年龄拆分评分", "把 Part 2 和 Part 4 量表合并",
                "强合不同量程的评分", "新增满意度均值的置信区间", "合并比较两道量表题",
            ):
                with self.subTest(instruction=instruction):
                    spec, _ = await survey_service._parse_partial_stats_intent(instruction, {}, {}, None)
                    self.assertEqual(spec, {"action": "unsupported"})
            model.assert_not_awaited()

    async def test_empty_catalog_rejects_a_model_generated_comparison(self):
        response = json.dumps({
            "action": "combine", "question_ids": ["p1-q1", "p2-q2"],
            "keep_single": False, "keep_cross": True,
        })
        with (
            patch.object(survey_service, "collect_chat_completion", AsyncMock(return_value=(response, "fake"))),
            patch.object(survey_service, "runtime_log"),
        ):
            spec, _ = await survey_service._parse_partial_stats_intent("横向看一下 A 和 B", {}, {}, None)
        self.assertEqual(spec, {"action": "unsupported"})


class PartialRerunAtomicHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="partial-rerun-history-")
        self.history_path = Path(self.temp_dir.name) / "history.json"
        self.history_patch = patch.object(history_storage, "HISTORY_FILE", str(self.history_path))
        self.history_patch.start()
        history_storage._save_history([_entry()])

    def tearDown(self):
        self.history_patch.stop()
        self.temp_dir.cleanup()

    def test_fingerprint_failure_preserves_original_bytes(self):
        before = self.history_path.read_bytes()
        with self.assertRaises(HTTPException):
            report_history.append_partial_rerun_to_history(
                _entry()["id"],
                {"report_md": "# 不应保存"},
                base_version=1,
                expected_plan_fingerprint="wrong",
                expected_source_fingerprint="wrong",
                instruction="test",
                login=_login(),
            )
        self.assertEqual(self.history_path.read_bytes(), before)

    def test_success_appends_without_mutating_base_version(self):
        entry = _entry()
        source = entry["partial_rerun_source"]
        snapshot = deepcopy(report_versions.resolve_report_version(entry, 1))
        snapshot["report_md"] = snapshot["report_md"].replace("旧内容", "新内容")
        snapshot["rerun_details"] = {"target_label": "概念排名原因"}
        stored, committed = report_history.append_partial_rerun_to_history(
            entry["id"],
            snapshot,
            base_version=1,
            expected_plan_fingerprint=source["plan_fingerprint"],
            expected_source_fingerprint=source["source_fingerprint"],
            instruction="局部更新",
            login=_login(),
        )
        self.assertEqual(committed["version"], 2)
        self.assertEqual(report_versions.resolve_report_version(stored, 1)["report_md"], _base_report())
        self.assertIn("新内容", report_versions.resolve_report_version(stored, 2)["report_md"])


class PartialRerunStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_only_calls_target_scope_and_commits_expected_sections(self):
        await self._assert_target_rerun()

    async def test_new_version_rebuilds_chart_data_without_a_live_session(self):
        await self._assert_target_rerun(track_charts=True)

    async def test_insight_rerun_updates_action_with_full_writer(self):
        await self._assert_target_rerun(insight=True)

    async def test_legacy_insight_rerun_appends_missing_action_after_bug(self):
        await self._assert_target_rerun(insight=True, missing_action=True)

    async def test_stream_discards_stale_target_themes_on_identifier_skip_or_budget_stop(self):
        for reason in ("identifier_column", "scope_deadline", "split_failed"):
            with self.subTest(reason=reason):
                await self._assert_target_rerun(stop_reason=reason)

    async def test_stream_repairs_only_target_part_and_falls_back_on_repair_failure(self):
        for repair in ("accepted", "exception"):
            with self.subTest(repair=repair):
                await self._assert_target_rerun(repair=repair, insight=True)

    async def test_background_partial_rerun_archives_usage_from_each_phase(self):
        await self._assert_target_rerun(track_usage=True)

    async def test_partial_rerun_regroups_four_scores_and_preserves_core_summary_table(self):
        await self._assert_target_rerun(stats_mode="combine")

    async def test_partial_rerun_without_explicit_spec_uses_default_semantic_groups(self):
        await self._assert_target_rerun(stats_mode="default")

    async def test_partial_rerun_stops_before_writing_when_frozen_data_cannot_supply_dimension(self):
        await self._assert_target_rerun(stats_mode="unsupported")

    async def test_partial_rerun_repairs_extra_stats_tables_once_and_injects_python_stats(self):
        for stats_repair in ("table", "block"):
            with self.subTest(stats_repair=stats_repair):
                await self._assert_target_rerun(stats_mode="combine", stats_repair=stats_repair)

    async def test_partial_rerun_preserves_original_when_stats_repair_is_invalid(self):
        for stats_repair in ("tamper", "invalid_part"):
            with self.subTest(stats_repair=stats_repair):
                await self._assert_target_rerun(stats_mode="combine", stats_repair=stats_repair)

    async def _assert_target_rerun(self, *, stop_reason="", insight=False, missing_action=False, repair="",
                                   track_usage=False, track_charts=False, stats_mode="", stats_repair=""):
        entry = _entry(ratings=stats_mode in {"combine", "default"})
        base = entry["report_versions"][0]
        if stats_mode in {"combine", "default"}:
            source = entry["partial_rerun_source"]
            base["report_md"] = survey_service.inject_qualitative_stats(
                base["report_md"], "", entry["plan"],
                scale_distributions=source["scale_distributions"], comparison_catalog=source["comparison_catalog"],
            )
            self.assertEqual(base["report_md"].count("| 量表题目 | 均值 |"), 2)
            entry["report_md"] = base["report_md"]
        core_summary_table = ""
        if stats_mode == "combine":
            core_summary_table = (
                "| 推荐项 | 均值 | 标准差 | 推荐结论 |\n"
                "| --- | ---: | ---: | --- |\n"
                "| 曲目 A | 4.00 | 1.41 | 保留作候选 |\n"
                "| 曲目 B | 3.17 | 1.34 | 继续观察 |"
            )
            base["report_md"] = base["report_md"].replace(
                "\n<!--CORE_END-->", f"\n\n{core_summary_table}\n<!--CORE_END-->",
            ).replace(
                "\n## Part 2",
                "\n### 旧量表汇总\n\n"
                "| 量表题目 | 均值 | 有效回答 |\n| --- | --- | --- |\n| 曲目 A | 2.91 | 91 |\n\n"
                "**相关具体信息引用：**\n\n"
                "| 选项 | 频数 | 占比 |\n| --- | --- | --- |\n| 旧选择 | 91 | 91.0% |\n\n"
                "<table><tr><td>旧 HTML 统计</td></tr></table>\n\n"
                "旧文字解读仍可查阅。\n\n"
                "| 玩家ID | 中文翻译 |\n| --- | --- |\n| B | 旧引用仍可查阅 |\n\n"
                "## Part 2",
            )
            entry["report_md"] = base["report_md"]
        if insight:
            base.update(report_mode="insight", input_snapshot={
                "report_mode": "insight",
                "plan": deepcopy(entry["plan"]),
                "partial_rerun_source": deepcopy(entry["partial_rerun_source"]),
            })
        if missing_action:
            base["report_md"] = base["report_md"].split("## 行动建议", 1)[0] + "## Bug 或待确认问题\n\n旧问题。"
        captured = {"rounds": [], "repair_messages": []}
        draft = (
            "## Part 1 概念评价\n\n"
            "**本节总结：**\n\n"
            "1. **新总结**：玩家的决策标准已更新。\n\n"
            "**观点：清晰度标准**\n\n"
            "- **主要发现：** 1名玩家提到清晰度。\n"
            "**相关具体信息引用：**\n| 玩家ID | 画像信息 | 中文翻译 |\n| A | — | 概念一更清楚 |"
        )
        mention = "- **提及情况：** 1名玩家提及，占本题2名有效回答玩家的50.0%。"
        if track_charts:
            from tests.test_report_charts import CHOICE

            draft += "\n\n" + CHOICE.replace("## 功能偏好", "### 功能偏好")
            base["report_charts"] = {"schema_version": 1, "items": []}
        part_draft = draft.replace("**相关具体信息引用：**", f"{mention}\n**相关具体信息引用：**")
        model_stats_table = "| 量表题目 | 均值 |\n| --- | --- |\n| 曲目 A | 999 |"
        tampered_draft = f"{part_draft}\n\n{model_stats_table}"

        def emit_usage(options):
            callback = options.get("on_attempt_event")
            if not track_usage or not callback:
                return
            attempt = {"model": "writer-test", "call_id": uuid4().hex}
            callback({**attempt, "status": "started"})
            callback({
                **attempt, "status": "completed", "usage_complete": True,
                "usage": {"input_tokens": 85000, "output_tokens": 15000, "total_tokens": 100000},
            })

        async def fake_batch(*args, **kwargs):
            emit_usage(kwargs)
            scopes = kwargs.get("_scopes_override") or []
            captured["scope_keys"] = [str(scope[0]) for scope in scopes]
            yield ("analysis_metrics", {"scope_count": 1, "elapsed_seconds": 3.5})
            if stop_reason:
                yield ("diagnostics", {"2": {
                    "status": "skipped" if stop_reason == "identifier_column" else "failed",
                    "stop_reason": stop_reason,
                    "split_count": int(stop_reason == "split_failed"),
                }})
                yield ("result", {})
            else:
                yield ("diagnostics", {"2": {"status": "completed"}})
                yield ("result", {"2": _theme("2", 2, 1, "概念评价", "新决策标准")})

        async def fake_viewpoints(themes, *_args, **_kwargs):
            emit_usage(_kwargs)
            captured["synthesis_scopes"] = set(themes)
            yield ("result", [])

        async def fake_completion(messages, **_kwargs):
            if messages[0]["content"].startswith("仅解析局部重做要求"):
                captured["intent_catalog"] = json.loads(messages[-1]["content"])["catalog"]
                spec = {"action": "unsupported"} if stats_mode == "unsupported" else {"action": "unchanged"}
                if stats_mode == "combine":
                    spec = {"action": "combine", "question_ids": ["p1-q4", "p1-q5", "p1-q6", "p1-q7"],
                            "keep_single": False, "keep_cross": True}
                return json.dumps(spec), "writer-test"
            emit_usage(_kwargs)
            last = next(
                message["content"]
                for message in reversed(messages)
                if message.get("role") == "user"
            )
            if "个观点块缺少独立的提及情况行" in last:
                captured["repair_messages"].append(deepcopy(messages))
                if repair == "exception":
                    raise RuntimeError("mock repair failure")
                return part_draft, "writer-test"
            if "请仅删除所有客观统计表" in last:
                captured["rounds"].append("stats_repair")
                dialogue = [message for message in messages if message["role"] in {"user", "assistant"}]
                self.assertEqual(dialogue, [
                    {"role": "user", "content": captured["part_query"]},
                    {"role": "assistant", "content": captured["first_part_output"]},
                    {"role": "user", "content": last},
                ])
                self.assertIn("保留完整的文字解读和正确的引用", last)
                if stats_repair == "tamper":
                    return tampered_draft, "writer-test"
                if stats_repair == "invalid_part":
                    return f"{part_draft}\n\n## Part 2 补充反馈\n\n误写了其他章节。", "writer-test"
                return part_draft, "writer-test"
            if "<part_theme_catalog>" in last:
                captured["part_query"] = last
                captured["rounds"].append("part")
                if stats_repair:
                    stats_block = last.split("<stats>\n", 1)[1].split("\n</stats>", 1)[0]
                    captured["first_part_output"] = (
                        f"{part_draft}\n\n{stats_block}" if stats_repair == "block" else tampered_draft
                    )
                    return captured["first_part_output"], "writer-test"
            if "核心结论覆盖与表达复核" in last:
                captured["rounds"].append("core_review")
                return "PASS", "writer-test"
            if "行动建议" in last and "只重新输出行动建议" in last:
                captured["rounds"].append("action")
                return "待修正的行动建议", "writer-test"
            if "上一轮已经完成行动建议内容" in last:
                captured["rounds"].append("action_repair")
                return (
                    "## 行动建议\n\n"
                    "1. **验证新概念**（优先级：高）\n"
                    "   - **核心判断：** 新判断\n"
                    "   - **产品动作：** 做测试\n"
                    "   - **验证方式：** A/B\n"
                    "   - **依据：** 新主题\n"
                    "   - **不确定性/前提：** 样本有限",
                    "writer-test",
                )
            if "<!--CORE_START-->" in last and "核心结论覆盖与表达复核" not in last:
                captured["rounds"].append("core")
                core = "<!--CORE_START-->\n## 核心结论\n\n### 总体判断\n\n新核心判断。"
                if core_summary_table:
                    self.assertIn(core_summary_table, last)
                    core += f"\n\n{core_summary_table}"
                return f"{core}\n<!--CORE_END-->", "writer-test"
            return (draft if repair else part_draft), "writer-test"

        request = object()
        with (
            tempfile.TemporaryDirectory(prefix="partial-rerun-stream-") as folder,
            patch.object(history_storage, "HISTORY_FILE", str(Path(folder) / "history.json")),
            patch.object(survey_service, "_current_login", AsyncMock(return_value=_login())),
            patch.object(survey_service, "get_session", side_effect=HTTPException(404)),
            patch.object(survey_service, "_batch_qualitative_analysis", fake_batch),
            patch.object(survey_service, "build_report_viewpoint_stats", fake_viewpoints),
            patch.object(survey_service, "collect_chat_completion", fake_completion),
            patch("app.services.report_charts.collect_chat_completion", AsyncMock(side_effect=TimeoutError)),
            patch.object(survey_service, "audit_log", AsyncMock()),
            patch.object(survey_service, "runtime_log") as runtime_log,
            patch.object(survey_service.llm_cost, "catalog_prices", return_value={"writer-test": (8, "manual")}),
        ):
            history_path = Path(history_storage.HISTORY_FILE)
            history_storage._save_history([entry])
            history_before = history_path.read_bytes()
            events = []
            async for raw in survey_service.partial_report_rerun_stream(
                entry["id"],
                request,
                base_version=1,
                target_type="question",
                target_key="2",
                instruction={
                    "combine": "把 ABCD 四首曲目的评分放在一起比较",
                    "default": "",
                    "unsupported": "按未采集的国家拆分曲目的评分",
                }.get(stats_mode, "强调决策标准"),
                usage_tracker=survey_service._ReportLLMUsageTracker() if track_usage else None,
            ):
                payload = str(raw).split("data: ", 1)[-1].strip()
                events.append(json.loads(payload))
            history_after = history_path.read_bytes()
            stored, = json.loads(history_after)

        repair_progress = [event for event in events if "正在尝试一次删表纠错" in event.get("message", "")]
        self.assertEqual(len(repair_progress), int(bool(stats_repair)))
        if stats_mode == "unsupported" or stats_repair in {"tamper", "invalid_part"}:
            self.assertEqual(events[-1]["type"], "error", events)
            if stats_mode == "unsupported":
                self.assertIn("缺少可核验的数据", events[-1]["message"])
                self.assertEqual(captured["rounds"], [])
            else:
                self.assertEqual(events[-1]["message"], "模型改写了应由 Python 生成的客观统计表，本次保留原报告。")
                self.assertEqual(captured["rounds"], ["part", "stats_repair"])
            self.assertEqual(history_after, history_before)
            return
        self.assertEqual(events[-1]["type"], "partial_rerun_done", events)
        self.assertEqual(events[-1]["version"], 2)
        self.assertEqual(stored["active_report_version"], 2)
        snapshot = report_versions.resolve_report_version(stored, 2)
        self.assertEqual(captured["scope_keys"], ["2"])
        self.assertEqual(len(captured["repair_messages"]), 1 if repair else 0)
        self.assertNotIn("[QVIEW:3:", captured["part_query"])
        if repair:
            messages = [item for item in captured["repair_messages"][0] if item["role"] != "system"]
            self.assertIn("[QVIEW:2:T2]", messages[-3]["content"])
            self.assertEqual(messages[-2], {"role": "assistant", "content": draft})
            self.assertEqual(
                [call.args[1] for call in runtime_log.call_args_list if call.kwargs.get("step") == "part_mention_repair"],
                ["info" if repair == "accepted" else "warning"],
            )
        if track_charts:
            done = next(event for event in events if event["type"] == "partial_rerun_done")
            self.assertEqual(base["report_charts"]["items"], [])
            self.assertEqual(done["report_charts"], snapshot["report_charts"])
            self.assertEqual(snapshot["report_charts"]["items"][0]["data"]["categories"][0]["pct"], 60)
        if repair == "accepted":
            self.assertIn(mention, snapshot["report_md"])
        elif repair == "exception":
            self.assertNotIn(mention, snapshot["report_md"])
        expected_scopes = {"3"} if stop_reason else {"2", "3"}
        self.assertEqual(captured["synthesis_scopes"], expected_scopes)
        self.assertEqual(set(snapshot["analysis_artifacts"]["clustered_themes"]), expected_scopes)
        if stop_reason:
            self.assertNotIn("旧概念主题", captured["part_query"])
            self.assertIn("概念一更清楚。", captured["part_query"])
            self.assertIn("2", entry["report_versions"][0]["analysis_artifacts"]["clustered_themes"])
        part_rounds = ["part", "stats_repair"] if stats_repair else ["part"]
        self.assertEqual(captured["rounds"], [*part_rounds, "core", "core_review", "action", "action_repair"])
        self.assertIn("必须立即单独写", captured["part_query"])
        self.assertEqual(snapshot["report_md"].count("## 行动建议"), 1)
        if missing_action:
            self.assertLess(snapshot["report_md"].index("## Bug 或待确认问题"),
                            snapshot["report_md"].index("## 行动建议"))
        else:
            self.assertNotIn("旧建议", snapshot["report_md"])
        self.assertIn("新总结", snapshot["report_md"])
        self.assertIn("新核心判断", snapshot["report_md"])
        self.assertIn("验证新概念", snapshot["report_md"])
        self.assertIn("**保持原样**：教程反馈。", snapshot["report_md"])
        if stats_mode == "combine":
            self.assertEqual(report_versions.resolve_report_version(stored, 1)["report_md"], base["report_md"])
            part_query = captured["part_query"]
            base_part = part_query.split("<base_part>\n", 1)[1].split("\n</base_part>", 1)[0]
            self.assertNotRegex(base_part, r"均值|有效回答|频数|占比|2\.91|91\.0%|旧 HTML 统计|<table")
            self.assertIn("旧文字解读仍可查阅。", base_part)
            self.assertIn("| B | 旧引用仍可查阅 |", base_part)
            self.assertIn("原 Part 的旧客观统计表已由系统移除", part_query)
            stats_block = part_query.split("<stats>\n", 1)[1].split("\n</stats>", 1)[0]
            saved_part = report_partial_rerun.extract_h2_section(snapshot["report_md"], "Part 1 概念评价")
            self.assertEqual(saved_part.count(stats_block), 1)
            self.assertIn("| A | — | 概念一更清楚 |", saved_part)
            self.assertNotIn(model_stats_table, saved_part)
            self.assertIn("| 4.00 | 4.5 |", stats_block)
            self.assertEqual(saved_part.count("| 量表题目 | 均值 |"), 1)
            self.assertIn("**评分横向对比**", saved_part)
            self.assertNotIn("### 量表评分对比", saved_part)
            saved_core = report_partial_rerun.extract_h2_section(snapshot["report_md"], "核心结论")
            self.assertIn(core_summary_table, saved_core)
            self.assertTrue(all(set(item) == {"id", "part", "question", "short_label", "aliases"}
                                for item in captured["intent_catalog"]))
            comparison, = [item for item in snapshot["report_charts"]["items"] if item["data"]["title"] == "评分横向对比"]
            self.assertEqual(len(comparison["data"]["boxplot_series"]), 4)
            self.assertEqual(comparison["data"]["boxplot_series"][0]["outliers"], {"1": 1})
            self.assertEqual(comparison["data"]["stacked_rows"][0]["pct"]["5"], 50)
            self.assertNotIn("**曲目 A 作为高光视频配乐的评分**", snapshot["report_md"])
            self.assertIn("标准差 | 有效回答 |", snapshot["report_md"])
        elif stats_mode == "default":
            saved_part = report_partial_rerun.extract_h2_section(snapshot["report_md"], "Part 1 概念评价")
            self.assertEqual(saved_part.count("| 量表题目 | 均值 |"), 2)
            comparisons = [item for item in snapshot["report_charts"]["items"]
                           if item["data"]["title"].startswith("评分横向对比｜")]
            self.assertEqual(len({item["data"]["title"] for item in comparisons}), 2)
            self.assertEqual([len(item["data"]["boxplot_series"]) for item in comparisons], [2, 2])
        else:
            stats_block = survey_service.render_qualitative_stats_by_part(
                _stats_md(), _plan()
            )["Part 1 概念评价"]
            self.assertEqual(snapshot["report_md"].count(stats_block), 1)
        details = snapshot["rerun_details"]
        self.assertFalse(details["full_report_rerun"])
        self.assertEqual(details["scope_keys"], ["2"])
        self.assertEqual(
            details["changed_sections"],
            ["Part 1 概念评价", "核心结论", "行动建议"],
        )
        self.assertEqual(details["token_usage"]["available"], track_usage)
        if track_usage:
            usage = snapshot["report_llm_usage"]
            self.assertEqual(
                [usage["phases"][phase]["estimated_cost_usd"] for phase in ("themes", "synthesis", "writing")],
                [0.8, 0.8, 4.0],
            )
            self.assertEqual(usage["totals"]["estimated_cost_usd"], 5.6)
        else:
            self.assertNotIn("report_llm_usage", snapshot)


class MultiPartialRerunTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        entry = self.entry = _entry()
        plan = entry["plan"]
        plan["parts"][1]["column_indexes"].append(4)
        plan["parts"].extend([
            {"name": "基本信息", "column_indexes": [0]},
            {"name": "新手引导", "column_indexes": [5]},
        ])
        answers = _open_text()
        for index, name in ((4, "操作建议"), (5, "引导建议")):
            plan["open_questions"].append(index)
            plan["columns"].append({"index": index, "role": "open_text", "name": name})
            answers[index] = [{"text": name + "的原文", "respondent_key": "玩家ID=A"}]
        source = report_partial_rerun.build_partial_rerun_source({
            "plan": plan, "open_text": answers, "stats_md": _stats_md(),
        })
        entry["partial_rerun_source"] = source
        base = entry["report_versions"][0]
        base["report_md"] = entry["report_md"] = _base_report().replace(
            "## 行动建议", "## Part 3 基本信息\n\n原样保留。\n\n## Part 4 新手引导\n\n旧引导反馈。\n\n## 行动建议",
        )
        base["report_mode"] = "insight"
        base["input_snapshot"] = {"plan": plan, "partial_rerun_source": source}
        artifacts = base["analysis_artifacts"]
        artifacts["source_fingerprint"] = source["source_fingerprint"]
        artifacts["plan_fingerprint"] = source["plan_fingerprint"]
        # A legacy empty result is also missing. Dropping it cannot count as recovery.
        artifacts["clustered_themes"]["4"] = {"themes": []}
        for key in ("4", "5"):
            artifacts["open_text_cluster_diagnostics"][key] = {"status": "failed"}

    async def run_selection(self, *, successes=("4", "5"), target_type="part", instruction="", invalid=False,
                            targets=None, part_tables=None):
        self.rounds, self.batches, self.syntheses, self.queries = [], [], [], {}
        if targets is None:
            targets = ["4", "2", "4"] if target_type == "part" else ["5", "4", "5"]

        async def batch(*args, **kwargs):
            scopes = kwargs["_scopes_override"]
            self.batches.append([str(scope[0]) for scope in scopes])
            yield "analysis_metrics", {"elapsed_seconds": 1.5, "scope_concurrency": 2}
            yield "diagnostics", {
                str(key): ({"status": "completed"} if str(key) in successes else
                           {"status": "failed", "reason": "逐题分析达到总时间预算"})
                for key, *_ in scopes
            }
            yield "result", {
                int(key): _theme(key, col, index, part["name"], "恢复主题" + str(key))
                for key, col, index, part, _ in scopes if str(key) in successes
            }

        async def synthesis(themes, *args, **kwargs):
            self.syntheses.append(list(themes))
            yield "diagnostics", {"status": "completed_empty", "stop_reason": "no_shared_viewpoints"}
            yield "result", []

        async def complete(messages, **kwargs):
            query = next(m["content"] for m in reversed(messages) if m["role"] == "user")
            if messages[0]["content"].startswith("仅解析局部重做要求"):
                self.assertEqual(json.loads(query)["catalog"], [])
                return '{"action":"unchanged"}', "test"
            if "<part_theme_catalog>" in query:
                title = query.split("<base_part>\n## ", 1)[1].split("\n", 1)[0]
                answer = f"## {title}\n\n**本节总结：** 已更新{title}。"
                if table := (part_tables or {}).get(title):
                    answer += f"\n\n{table}"
                if invalid and title.startswith("Part 4"):
                    answer += "\n\n## Part 1 概念评价\n\n错误标题。"
            elif "请仅删除所有客观统计表" in query:
                # Repeat the offending draft so a real comparison still fails closed.
                title = "删表纠错"
                answer = next(m["content"] for m in reversed(messages) if m["role"] == "assistant")
            elif "核心结论覆盖与表达复核" in query:
                title, answer = "复核", "PASS"
            elif "只重新输出行动建议" in query:
                title, answer = "建议", "## 行动建议\n\n1. **验证操作**（优先级：高）\n   - **核心判断：** 复核。"
            elif "只重新输出核心结论" in query:
                title, answer = "核心", "<!--CORE_START-->\n## 核心结论\n\n### 总体判断\n\n新结论。\n<!--CORE_END-->"
            else:
                raise AssertionError("非预期的额外写作请求")
            self.rounds.append(title)
            self.queries[title] = query
            return answer, "test"

        with (
            tempfile.TemporaryDirectory(prefix="partial-multi-") as temp,
            patch.object(history_storage, "HISTORY_FILE", str(Path(temp) / "history.json")),
            patch.object(survey_service, "_current_login", AsyncMock(return_value=_login())),
            patch.object(survey_service, "get_session", side_effect=HTTPException(404)),
            patch.object(survey_service, "_batch_qualitative_analysis", batch),
            patch.object(survey_service, "build_report_viewpoint_stats", synthesis),
            patch.object(survey_service, "collect_chat_completion", complete),
            patch.object(survey_service, "build_report_charts", AsyncMock(return_value={"items": []})),
            patch.object(survey_service, "audit_log", AsyncMock()),
            patch.object(survey_service, "runtime_log"),
        ):
            history_storage._save_history([self.entry])
            path = Path(history_storage.HISTORY_FILE)
            before = path.read_bytes()
            self.events = [
                json.loads(raw.split("data: ", 1)[-1])
                async for raw in survey_service.partial_report_rerun_stream(
                    self.entry["id"], object(), base_version=1, target_type=target_type,
                    target_keys=targets, only_incomplete_scopes=target_type == "part", instruction=instruction,
                )
            ]
            after = path.read_bytes()
        self.last = self.events[-1]
        if self.last["type"] == "error":
            self.assertEqual(after, before)
            return
        self.assertEqual(self.last["type"], "partial_rerun_done")
        stored, = json.loads(after)
        self.assertEqual(len(stored["report_versions"]), 2)
        self.assertEqual(stored["report_versions"][0]["report_md"], self.entry["report_md"])
        self.snapshot = report_versions.resolve_report_version(stored, 2)
        self.details = self.snapshot["rerun_details"]
        self.assertEqual(self.last["partial_rerun"], report_partial_rerun.partial_rerun_capability(stored, self.snapshot))

    async def test_two_parts_or_questions_recover_once_with_isolated_evidence_and_one_version(self):
        for mode in ("part", "question"):
            with self.subTest(mode=mode):
                await self.run_selection(target_type=mode)
                self.assertEqual(self.last["type"], "partial_rerun_done", self.last)
                self.assertEqual(self.batches, [["4", "5"]])
                self.assertEqual(self.syntheses, [["2", "3", "4", "5"]])
                self.assertEqual(self.rounds, ["Part 2 补充反馈", "Part 4 新手引导", "核心", "复核", "建议"])
                details = self.details
                self.assertEqual(details["target_keys"], ["2", "4"] if mode == "part" else ["4", "5"])
                self.assertEqual(details["target_key"], details["target_keys"][0])
                self.assertEqual(details["target_parts"], self.rounds[:2])
                self.assertEqual(details["only_incomplete_scopes"], mode == "part")
                self.assertEqual(details["reused_ok_scope_keys"], ["3"])
                self.assertEqual(details["recovered_scope_keys"], ["4", "5"])
                self.assertEqual(details["failed_scope_keys"], [])
                self.assertEqual(details["changed_sections"], [*self.rounds[:2], "核心结论", "行动建议"])
                self.assertEqual(self.last["partial_rerun"]["missing_scope_keys"], [])
                diagnostics = self.snapshot["viewpoint_diagnostics"]
                self.assertEqual(diagnostics["catalog"]["question_viewpoint_count"], 4)
                self.assertTrue(diagnostics["writer_context"]["included"])
                self.assertEqual(diagnostics["synthesis"]["stop_reason"], "no_shared_viewpoints")
                part2 = self.queries["Part 2 补充反馈"]
                self.assertIn("操作建议的原文", part2)
                self.assertIn("教程建议", part2)
                self.assertNotIn("引导建议的原文", part2)
                self.assertNotIn("操作建议的原文", self.queries["Part 4 新手引导"])
                self.assertIn("本轮已补齐", part2)
                self.assertIn("精确提及人数与占比", self.queries["核心"])
                self.assertIn("已更新Part 4", self.queries["核心"])
                self.assertIn("新结论", self.queries["建议"])
                self.assertIn("原样保留。", self.snapshot["report_md"])

    async def test_subjective_tables_survive_multi_part_rerun_without_stats_repair(self):
        header = "| 观点 | 提及人数 | 占比 |\n|---|---:|---:|"
        old_table = f"{header}\n| 教程建议 | 1 | 100.0% |"
        base = self.entry["report_versions"][0]
        base["report_md"] = self.entry["report_md"] = base["report_md"].replace(
            "\n## Part 3", f"\n{old_table}\n\n## Part 3",
        )
        tables = {
            "Part 2 补充反馈": f"{header}\n| 恢复主题4 | 1 | 100.0% |",
            "Part 4 新手引导": f"{header}\n| 恢复主题5 | 1 | 100.0% |",
        }
        await self.run_selection(part_tables=tables)

        self.assertEqual(self.last["type"], "partial_rerun_done", self.last)
        self.assertEqual(self.last["version"], 2)
        self.assertEqual(self.rounds, [*tables, "核心", "复核", "建议"])
        self.assertFalse(any("删表纠错" in event.get("message", "") for event in self.events))
        self.assertIn(old_table, self.queries["Part 2 补充反馈"])
        for title, table in tables.items():
            self.assertIn("本 Part 无可注入的客观统计表", self.queries[title])
            self.assertNotIn("原 Part 的旧客观统计表已由系统移除", self.queries[title])
            section = report_partial_rerun.extract_h2_section(self.snapshot["report_md"], title)
            self.assertEqual(section.count(table), 1)

    async def test_multi_part_still_rejects_a_copied_stats_block_without_comparison(self):
        self.entry = _entry()
        title = "Part 1 概念评价"
        block = survey_service.render_qualitative_stats_by_part(_stats_md(), self.entry["plan"])[title]
        await self.run_selection(targets=["1", "2"], successes=("2", "3"), part_tables={title: block})
        self.assertEqual(self.last["type"], "error", self.last)
        self.assertEqual(self.rounds, [title])
        self.assertIn("已拒绝重复插表", self.last["message"])

    async def test_inherited_comparison_still_rejects_a_repeated_model_stats_table(self):
        self.entry = _entry(ratings=True)
        title = "Part 1 概念评价"
        self.entry["report_versions"][0]["rerun_details"] = {"stats_layouts": {title: {
            "action": "combine", "question_ids": ["p1-q4", "p1-q5"],
            "keep_single": False, "keep_cross": True,
        }}}
        for targets in (["1"], ["1", "2"]):
            with self.subTest(targets=targets):
                await self.run_selection(
                    targets=targets, successes=("2", "3"),
                    part_tables={title: "| 量表题目 | 均值 |\n|---|---:|\n| 曲目 A | 999 |"},
                )
                self.assertEqual(self.last["type"], "error", self.last)
                self.assertEqual(self.rounds, [title, "删表纠错"])
                self.assertIn("原 Part 的旧客观统计表已由系统移除", self.queries[title])
                self.assertIn("模型改写了应由 Python 生成的客观统计表", self.last["message"])

    async def test_all_missing_failures_do_not_write_or_consume_a_version(self):
        for instruction in ("", "补跑主观题观点统计"):
            with self.subTest(instruction=instruction):
                await self.run_selection(successes=(), instruction=instruction)
                self.assertEqual(self.last["type"], "error")
                for message in ("操作建议", "引导建议", "逐题分析达到总时间预算", "不占用新版本"):
                    self.assertIn(message, self.last["message"])
                self.assertEqual(self.syntheses, [])
                self.assertEqual(self.rounds, [])

    async def test_partial_recovery_preserves_failed_part(self):
        await self.run_selection(successes=("4",))
        self.assertEqual(self.last["type"], "partial_rerun_done", self.last)
        self.assertEqual(self.rounds, ["Part 2 补充反馈", "核心", "复核", "建议"])
        self.assertEqual(self.details["changed_sections"], ["Part 2 补充反馈", "核心结论", "行动建议"])
        self.assertEqual(self.details["failed_scope_keys"], ["5"])
        self.assertEqual(self.last["partial_rerun"]["missing_part_indexes"], [4])
        self.assertIn("## Part 4 新手引导\n\n旧引导反馈。", self.snapshot["report_md"])
        self.assertTrue(any(event.get("scope_key") == "5" and event.get("status") == "degraded"
                            and "时间预算" in event["impact"] for event in self.events))

    async def test_explicit_writing_request_survives_empty_recovery(self):
        await self.run_selection(successes=(), instruction="请重写正文，强调操作痛点")
        self.assertEqual(self.last["type"], "partial_rerun_done", self.last)
        self.assertEqual(self.syntheses, [])
        self.assertEqual(self.details["failed_scope_keys"], ["4", "5"])
        self.assertEqual(self.rounds, ["Part 2 补充反馈", "Part 4 新手引导", "核心", "复核", "建议"])

    async def test_cross_part_comparison_rejected_before_clustering(self):
        await self.run_selection(instruction="补齐主观题统计并合并两个 Part 的量表评分")
        self.assertEqual(self.last["type"], "error")
        self.assertIn(survey_service.SCALE_SCOPE_LIMIT + "本次保留原报告。", self.last["message"])
        self.assertEqual(self.batches, [])

    async def test_statistics_mode_refreshes_question_catalog_without_cross_question_calls(self):
        self.entry["report_versions"][0]["report_mode"] = "statistics"
        await self.run_selection()
        self.assertEqual(self.last["type"], "partial_rerun_done", self.last)
        self.assertEqual(self.syntheses, [])
        self.assertIn("[QVIEW:4:T4]", self.queries["核心"])
        self.assertNotIn("旧目录", self.queries["核心"])
        self.assertEqual(self.snapshot["viewpoint_diagnostics"]["synthesis"]["status"], "skipped")

    async def test_bad_second_part_does_not_commit_the_first_part(self):
        await self.run_selection(invalid=True)
        self.assertEqual(self.last["type"], "error")
        self.assertIn("不得夹带", self.last["message"])
        self.assertEqual(self.rounds, ["Part 2 补充反馈", "Part 4 新手引导"])
