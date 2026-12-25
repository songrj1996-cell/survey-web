"""Product entry and frozen inputs for the replacement, using synthetic data."""
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.core.llm_model_registry import check_configuration, environment_defaults, fingerprint
from app.schemas.llm_model_settings import ModelConfiguration
from app.schemas.requests import ReportVersionRequest
from app.services import llm_model_settings, report_history, report_modes, report_versions, survey_service
from app.services.report_postwrite_inputs import freeze_inputs, qa_context, validate_frozen
from tests.test_report_postwrite_audit import session
from tests.test_report_postwrite_flow import events, fake_collect, quick_plan_fixture, runtime


BACKGROUND = {
    "problem": "Synthesized background",
    "key_concerns": "Investigate entry friction",
    "target_users": "New respondents",
    "analysis_approach": "Compare within each selected question",
}


class QuickPostwriteTest(unittest.IsolatedAsyncioTestCase):
    async def test_new_quick_writes_with_confirmed_plan_and_selected_sources_only(self):
        current = {**session(), "report_mode": "quick", "qualitative_context": BACKGROUND,
                   "selected_question_keys": ["1", "3"]}
        current["plan"] = quick_plan_fixture(current, [
            {"name": "体验场景", "column_indexes": [1]},
            {"name": "评分比较", "column_indexes": [3]},
        ])
        current["plan_approved_at"] = "2026-11-25T13:00:00"
        calls = []

        async def collect(messages, **kwargs):
            calls.append(deepcopy(messages))
            return await fake_collect(messages, **kwargs)

        with runtime(current, collect), patch.object(survey_service, "_full_report_stream") as full:
            result = events([e async for e in survey_service.report_stream("quick-synthetic", None,
                                                                          generation_kind="initial")])
        full.assert_not_called()
        self.assertEqual([event["message"] for event in result if event["type"] == "error"], [])
        done = next(event for event in result if event["type"] == "report_done")
        self.assertEqual((done["report_mode"], done["report_style"], done["version"]), ("quick", "full", 1))
        frozen = done["input_snapshot"]
        packet = frozen["postwrite_packet"]
        self.assertEqual(frozen["report_engine"], "postwrite-v1")
        self.assertEqual(packet["research_task"], BACKGROUND)
        self.assertEqual(packet["plan"], frozen["plan"])
        self.assertEqual(packet["plan"]["analysis_focus"], current["plan"]["analysis_focus"])
        self.assertIn("评分比较", packet["statistics_markdown"])
        self.assertEqual({unit["question_key"] for unit in packet["source_units"]}, {"1", "3"})
        self.assertEqual(len(calls), 1)
        self.assertEqual(json.loads(calls[0][-1]["content"]), {**packet, "instruction": ""})
        self.assertEqual(calls[0][0]["role"], "system")
        self.assertEqual(
            calls[0][0]["content"],
            survey_service.postwrite_config.DEFAULT_POSTWRITE_WRITER
            + "\n\n"
            + survey_service.postwrite_config.POSTWRITE_OPENING_REQUIREMENTS,
        )
        self.assertEqual(done["report_audit"]["status"], "partial")
        self.assertEqual(done["report_audit"]["registration_status"], "not_started")
        self.assertEqual(done["report_audit"]["audit_state"], "not_started")
        self.assertEqual(done["report_audit"]["stop_reason"], "")
        self.assertEqual(done["comparison_validation"]["status"], "not_applicable")
        checkpoint = done["report_audit"]["checkpoint"]
        for field in ("draft", "draft_fingerprint", "prompts", "identity", "calls", "usage", "llm_model_snapshot"):
            self.assertIn(field, checkpoint)
        self.assertEqual(done["llm_model_snapshot"], checkpoint["llm_model_snapshot"])
        qa = done["qa_context_md"]
        self.assertIn("<question_catalog>", qa)
        self.assertIn("评分比较", qa)
        self.assertNotIn("source_units", qa)
        self.assertNotIn('"audit":', qa)
        self.assertNotIn("quick_summary", done)

    async def test_initial_quick_requires_plan_but_accepts_optional_analysis_focus(self):
        current = {**session(), "report_mode": "quick"}
        current.pop("plan")
        collect = AsyncMock(side_effect=fake_collect)
        with runtime(current, collect), patch.object(survey_service, "has_task_model", return_value=True):
            with self.assertRaises(HTTPException) as blocked:
                survey_service.validate_report_ready("unapproved")
            self.assertEqual(blocked.exception.status_code, 400)
            self.assertIn("请先确认分析方案", blocked.exception.detail)
            collect.assert_not_awaited()
            self.assertNotIn("postwrite_run_id", current)

            current["plan"] = quick_plan_fixture(current)
            current["plan"].pop("analysis_focus")
            self.assertNotIn("plan_approved_at", current)
            self.assertFalse(survey_service.validate_report_ready("quick-with-plan"))
            output = events([event async for event in survey_service.report_stream(
                "quick-with-plan", None, generation_kind="initial")])

        self.assertEqual([event["message"] for event in output if event["type"] == "error"], [])
        done = next(event for event in output if event["type"] == "report_done")
        self.assertNotIn("analysis_focus", done["input_snapshot"]["postwrite_packet"]["plan"])
        collect.assert_awaited_once()

    async def test_other_new_modes_enter_only_the_original_generator(self):
        for mode in ("insight", "statistics"):
            current = {**session(), "report_mode": mode}
            calls = []

            async def full(sid, request, **options):
                calls.append((sid, options))
                yield survey_service.sse_event({"type": "report_done"})

            with self.subTest(mode=mode), runtime(current, mode=mode), patch.object(
                survey_service, "_full_report_stream", new=full
            ), patch.object(survey_service, "_postwrite_report_stream") as postwrite:
                result = events([e async for e in survey_service.report_stream(mode, None)])
            self.assertEqual(len(calls), 1)
            self.assertEqual(result[-1]["type"], "report_done")
            postwrite.assert_not_called()

    async def test_pure_objective_quick_still_calls_writer(self):
        current = {**session(), "report_mode": "quick", "selected_question_keys": ["2"]}
        current["confirmed_columns"] = [
            {"role": "single_choice", "name": "选择", "options": ["A", "B"], "column_indexes": [2]},
        ]
        current["rows"] = [["支持", "备注", "选择"], ["", "", "A"], ["", "", "B"]]
        current["plan"] = quick_plan_fixture(current)
        current["plan_approved_at"] = "2026-11-25T13:00:00"
        with runtime(current, AsyncMock(side_effect=RuntimeError("synthetic writer failure"))):
            result = events([e async for e in survey_service.report_stream(
                "objective-only", None, generation_kind="initial")])
        self.assertEqual(result[-1]["type"], "error")
        self.assertIn("初稿未完成", result[-1]["message"])
        self.assertFalse(current.get("report_versions"))
        self.assertTrue(current.get("postwrite_run_id"))

    async def test_quick_retry_reuses_frozen_statistics_after_writer_failure(self):
        current = {**session(), "report_mode": "quick"}
        current["plan"] = quick_plan_fixture(current)
        with (
            runtime(current, AsyncMock(side_effect=RuntimeError("synthetic writer failure"))),
            patch.object(survey_service, "freeze_postwrite_inputs", wraps=freeze_inputs) as freeze,
        ):
            first = events([e async for e in survey_service.report_stream("quick-resume", None, generation_kind="initial")])
            self.assertEqual(first[-1]["type"], "error")
            self.assertEqual(list(current["report_checkpoints"]["stages"]), ["stats"])
            with patch.object(survey_service, "collect_chat_completion", new=fake_collect):
                resumed = events([e async for e in survey_service.report_stream(
                    "quick-resume", None, generation_kind="initial", resume=True,
                )])
            self.assertTrue(any(e.get("phase") == "stats" and e.get("reused") for e in resumed))
            self.assertEqual(resumed[-1]["type"], "report_done")
            freeze.assert_called_once()
            self.assertNotIn("report_checkpoints", current)

    async def test_retired_quick_body_cannot_be_regenerated(self):
        current = {**session(), "report_md": "# 旧逐题报告", "report_style": "quick"}
        with runtime(current), patch.object(survey_service, "_full_report_stream") as full:
            result = events([e async for e in survey_service.report_stream(
                "retired", None, generation_kind="regenerate", base_version=1)])
        self.assertEqual(result[-1]["type"], "error")
        self.assertIn("旧版逐题快速报告已停用", result[-1]["message"])
        full.assert_not_called()
        self.assertFalse(current.get("postwrite_run_id"))

    def test_selected_open_answers_choice_other_and_branches_keep_original_positions(self):
        source = {
            "report_mode": "quick", "rows": [["Visit", "Feedback", "Score", "Omitted"],
                ["Other: Trail", "My original text", 3, "Excluded from packet"],
                ["A", "", 1, "Excluded as well"]],
            "confirmed_columns": [
                {"role": "single_choice", "name": "Visit", "column_indexes": [0],
                 "options": ["A", "Other"], "other_text": {"enabled": True}},
                {"role": "open_text", "name": "Feedback", "column_indexes": [1]},
                {"role": "scale", "name": "Score", "column_indexes": [2], "scale_min": 1, "scale_max": 3},
                {"role": "open_text", "name": "Omitted", "column_indexes": [3]},
            ],
            "selected_question_keys": ["0", "1", "2"],
            "branch_rules": [{"parent_name": "Visit", "allowed_options": ["Other"], "targets": [{"indexes": [1]}]}],
        }
        packet = freeze_inputs(source)["postwrite_packet"]
        self.assertEqual(packet["branches"], source["branch_rules"])
        self.assertEqual([row["selected"] for row in packet["questions"]], [True, True, True, False])
        self.assertEqual({(unit["column_index"], unit["source_row"], unit["original"])
                          for unit in packet["source_units"]}, {
            (0, 2, "Other: Trail"), (0, 3, "A"), (1, 2, "My original text"), (2, 2, "3"), (2, 3, "1"),
        })
        self.assertIn("有效数字回答: 2 条", packet["statistics_markdown"])

    def test_professional_statistical_upload_stays_fixed(self):
        source = {"mode": "crosstab", "stats_source": "external_crosstab", "report_mode": "statistics"}
        with patch.object(survey_service, "get_session", return_value=source):
            options = survey_service.report_style_options("external")
        self.assertFalse(options["quick_enabled"])
        self.assertEqual(options["fixed_mode"], "statistics")

    def test_selected_source_fields_use_exact_rows_without_changing_any_writer_input(self):
        source = {**session(), "report_mode": "quick"}
        source["rows"][0].append("Synthetic ID")
        for i, row in enumerate(source["rows"][1:], 1):
            row.append(f"A-{i}")
        source["confirmed_columns"].append(
            {"role": "id", "name": "Synthetic ID", "column_indexes": [len(source["rows"][0]) - 1]})
        frozen = freeze_inputs(source)
        original_packet = deepcopy(frozen["postwrite_packet"])
        report_modes.freeze_source_player_fields(frozen, source)
        self.assertEqual(frozen["postwrite_packet"], original_packet)
        page = report_modes.report_source_page({"input_snapshot": frozen}, limit=1)
        self.assertEqual(page["items"][0]["ids"]["Synthetic ID"], "A-1")

    def test_qa_context_maps_frozen_player_ids_without_changing_writer_packet(self):
        discord = "What is your Discord UserID?"
        adv = "What is your account for ADV server?"
        source = {
            "report_mode": "quick",
            "rows": [["Feedback", discord, adv], ["Synthetic feedback", "000123", "ADV-A"],
                     ["More synthetic feedback", "", "ADV-B"]],
            "confirmed_columns": [
                {"role": "open_text", "name": "Feedback", "column_indexes": [0]},
                {"role": "id", "name": discord, "column_indexes": [1]},
                {"role": "mlbbid", "name": adv, "column_indexes": [2]},
            ],
        }
        frozen = freeze_inputs(source)
        original_packet = deepcopy(frozen["postwrite_packet"])
        report_modes.freeze_source_player_fields(frozen, source)
        self.assertEqual(validate_frozen(frozen), original_packet)
        before_qa = deepcopy(frozen)
        report = "# 合成报告\n\n玩家 P00002 提供了反馈。"
        audit = {"status": "partial"}
        for quick in (True, False):
            with self.subTest(quick=quick):
                intro, raw_payload = qa_context(report, frozen, audit, quick=quick).split("\n", 1)
                self.assertIn("sources.source_units 中的 player", intro)
                self.assertIn("player_ids", intro)
                expected = {"report": report, "sources": original_packet,
                            "player_ids": {"P00002": {discord: "000123", adv: "ADV-A"},
                                           "P00003": {adv: "ADV-B"}}}
                if not quick:
                    expected["audit"] = audit
                self.assertEqual(json.loads(raw_payload), expected)
        self.assertEqual(frozen, before_qa)
        self.assertEqual(validate_frozen(frozen), original_packet)

    def test_qa_context_merges_nonempty_player_ids_across_questions(self):
        frozen = {"postwrite_packet": {}, "source_questions": [
            {"sources": [{"source_id": "P00002", "ids": {"Discord": "000123"}}]},
            {"sources": [{"source_id": "P00002", "ids": {
                "Discord": "", "ADV": "ADV-A", "Blank": "  ", "Number": 123, "Missing": None,
            }}]},
        ]}
        payload = json.loads(qa_context("# 合成报告", frozen, quick=True).split("\n", 1)[1])
        self.assertEqual(payload["player_ids"], {"P00002": {"Discord": "000123", "ADV": "ADV-A"}})

    def test_qa_context_accepts_old_snapshots_without_player_ids(self):
        packet = freeze_inputs(session())["postwrite_packet"]
        snapshots = (
            {"postwrite_packet": packet},
            {"postwrite_packet": packet, "source_questions": [{"sources": [
                {"source_id": "P00002"}, {"source_id": "P00003", "ids": {}},
            ]}]},
        )
        for frozen in snapshots:
            for quick in (True, False):
                with self.subTest(has_source_questions="source_questions" in frozen, quick=quick):
                    intro, raw_payload = qa_context("# 合成报告", frozen, quick=quick).split("\n", 1)
                    self.assertNotIn("player_ids", intro)
                    expected = {"report": "# 合成报告", "sources": packet}
                    if not quick:
                        expected["audit"] = None
                    self.assertEqual(json.loads(raw_payload), expected)

    def test_retired_catalog_key_is_readable_only_in_an_exact_frozen_configuration(self):
        configuration = ModelConfiguration.model_validate(environment_defaults()).model_dump()
        before = deepcopy(configuration)
        configuration["tasks"]["quick.summary"] = deepcopy(configuration["tasks"]["insight.writer"])
        snapshot = {"version": 1, "configuration": configuration, "configuration_sha256": fingerprint(configuration)}
        self.assertEqual(llm_model_settings.validate_model_snapshot(snapshot), snapshot)
        self.assertFalse(check_configuration(configuration, configuration)["valid"])
        self.assertEqual(llm_model_settings.active_model_configuration(configuration), before)
        configuration["tasks"]["unknown.task"] = deepcopy(configuration["tasks"]["insight.writer"])
        snapshot["configuration_sha256"] = fingerprint(configuration)
        with self.assertRaises(ValueError):
            llm_model_settings.validate_model_snapshot(snapshot)

    def test_retired_snapshot_is_rejected_without_old_projection(self):
        source = {"report_md": "# retired", "report_style": "quick", "quick_summary": {"questions": []}}
        self.assertTrue(report_modes.is_retired_quick_report(source))
        with self.assertRaisesRegex(ValueError, "旧版逐题"):
            report_versions.resolve_report_version(source)
        with self.assertRaisesRegex(ValueError, "旧版逐题"):
            report_modes.prepare_report_markdown(source)

    def test_duplicate_filter_rejects_different_product_and_retired_quick(self):
        unrelated = {"mode": "standard", "report_mode": "insight"}
        old_quick = {"mode": "standard", "report_mode": "quick", "report_style": "quick"}
        current = {"mode": "standard", "report_mode": "quick"}
        with patch.object(report_history, "_has_complete_survey_duplicate_fingerprint") as check:
            self.assertFalse(report_history._is_exact_survey_duplicate(unrelated, current, None))
            self.assertFalse(report_history._is_exact_survey_duplicate(old_quick, current, None))
            check.assert_not_called()


class QuickManualAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_not_started_report_refreshes_candidates_before_the_first_audit(self):
        await self._selection_and_full(legacy_started=False)

    async def test_interrupted_legacy_report_keeps_ids_and_reuses_results(self):
        await self._selection_and_full(legacy_started=True)

    async def _selection_and_full(self, *, legacy_started):
        import json
        from tests.test_report_postwrite_audit import response

        from app.services.report_postwrite_inputs import audit_body_index

        first = "有两名玩家提及熟悉规则。"
        second = "可以继续降低入口的查找成本。"
        third = "建议突出玩法入口。"
        draft = ("# 合成调研\n\n## 核心结论\n\n**1.**\n" + first + " " + second
                 + " 典型玩家案例｜R2：案例专用文字。\n\n**典型玩家案例**\n\nR3：案例专用介绍。例如："
                 + "\n\n- 案例专用分点一。\n- 案例专用分点二。\n\n该玩家特别说明，这是案例专用补充。"
                 + "\n\n## 建议\n\n" + third)
        calls = []

        async def collect(messages, **kwargs):
            payload = json.loads(messages[-1]["content"])
            calls.append(payload)
            cb = kwargs["on_attempt_event"]
            await cb({"status": "started", "model": "fake", "attempt": 1})
            await cb({"status": "completed", "model": "fake", "attempt": 1, "usage_complete": True,
                      "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}})
            if "candidates" in payload:
                task = {"id": "T001", "predicate": "提及熟悉规则", "mode": "subjective", "population": "all",
                        "question_keys": ["1"], "reported_count": 2}
                ignored = {item["id"] for item in payload["candidates"]
                           if item["original"] == "**1.**" or "案例专用" in item["original"]}
                claims = [{**item, "kind": "fact", "review_refs": ["q1/r4"],
                           "count_task_ids": ["T001"] if item["original"] == first else []}
                          for item in payload["candidates"] if item["id"] not in ignored]
                result = {"claims": claims,
                          "ignored_candidate_ids": [item["id"] for item in payload["candidates"]
                                                    if item["id"] in ignored],
                          "tasks": [task] if any(c["count_task_ids"] for c in claims) else []}
            elif "targets" in payload:
                result = {"checks": [response(item) for item in payload["targets"]]}
            elif "tasks" in payload:
                result = {"tasks": [{"id": item["id"], "members": [
                    {"player": player, "count": False, "sources": []} for player in item["players"]]}
                    for item in payload["tasks"]]}
            else:
                return draft, "fake"
            return json.dumps(result, ensure_ascii=False), "fake"

        current = session()
        async def invoke(**options):
            result = events([e async for e in survey_service.report_stream("scoped", None, **options)])
            return next(e for e in result if e["type"] == "report_done")

        with runtime(current, collect):
            initial = await invoke()
            self.assertEqual(initial["report_audit"]["audit_state"], "not_started")
            self.assertEqual(len(calls), 1)
            self.assertEqual(initial["report_audit"]["selection_blocks"][2]["sentences"][0]["original"], first)
            legacy = deepcopy(initial["report_audit"])
            legacy["checkpoint"]["selection_blocks"] = audit_body_index(draft, legacy=True)
            legacy.pop("selection_blocks")
            if legacy_started:
                for state in (legacy, legacy["checkpoint"]):
                    state.update(audit_state="partial", stop_reason="cancelled")
            report_versions.update_report_version(current, 1, report_audit=legacy,
                                                  qa_messages=[{"role": "user", "content": "合成追问"}])
            before = deepcopy(current)
            projected = report_versions.resolve_report_version(current, 1)["report_audit"]
            index = projected["selection_blocks"]
            legacy_examples = [s for b in legacy["checkpoint"]["selection_blocks"] for s in b["sentences"]
                               if "案例专用" in s["original"]]
            self.assertEqual(len(legacy_examples), 3)
            self.assertEqual([s for b in index for s in b["sentences"] if "案例专用" in s["original"]],
                             legacy_examples if legacy_started else [])
            ordinal_offset = int(legacy_started)
            claim_id = f"B0003-S{ordinal_offset + 1:03d}"
            self.assertEqual(index[2]["sentences"][ordinal_offset], {"id": claim_id, "original": first})
            self.assertEqual(projected["checkpoint"]["selection_blocks"][2]["sentences"][0]["original"], "**1.**")
            self.assertEqual(current, before)
            scope = {"mode": "selection", "block_ids": ["B0003"], "selected_text": "有两名玩家"}
            if not legacy_started:
                scope.update(candidate_ids=[claim_id], selected_text=first)
            scope = ReportVersionRequest(audit_scope=scope).audit_scope.model_dump()
            local = await invoke(resume_audit=True, base_version=1, audit_scope=scope)
            self.assertEqual(local["report_audit"]["audit_state"], "scoped_partial")
            self.assertEqual(local["report_audit"]["checked_claims"], 1)
            self.assertEqual(local["report_audit"]["selection_blocks"], index)
            self.assertEqual(local["report_audit"]["checkpoint"]["selection_blocks"], index)
            self.assertEqual(local["report_audit"]["completed_claim_ids"], [claim_id])
            self.assertEqual([t["original"] for t in calls[2]["targets"]], [first])
            self.assertEqual(calls[2]["report"], first)
            self.assertNotIn("案例专用文字", json.dumps(calls[1], ensure_ascii=False))
            count = local["report_audit"]["counts"][0]
            self.assertTrue(count["reviewed"])

            interrupted = deepcopy(local["report_audit"])
            for state in (interrupted, interrupted["checkpoint"]):
                state.update(audit_state="partial", stop_reason="cancelled", last_scope={"mode": "full"})
            report_versions.update_report_version(current, 1, report_audit=interrupted)
            before = deepcopy(current)
            with (
                patch.object(survey_service, "PostwriteRunStore") as store,
                patch.object(survey_service, "save_session") as save,
                patch.object(survey_service, "_get_prompt_text") as prompts,
            ):
                unchanged = await invoke(resume_audit=True, base_version=1, audit_scope=scope)
            store.assert_not_called()
            save.assert_not_called()
            prompts.assert_not_called()
            self.assertTrue(unchanged["audit_unchanged"])
            self.assertNotIn("audit_updated", unchanged)
            self.assertEqual(unchanged["report_audit"], interrupted)
            self.assertEqual(current, before)
            self.assertEqual(len(calls), 4)

            full = await invoke(resume_audit=True, base_version=1)
        self.assertEqual(len(calls), 6)
        self.assertEqual([c["original"] for c in calls[4]["candidates"]],
                         ([c["original"] for c in legacy_examples] if legacy_started else []) + [third])
        self.assertEqual([c["original"] for c in calls[5]["targets"]], [second, third])
        self.assertEqual(full["report_audit"]["audit_state"], "complete")
        self.assertEqual(full["report_audit"]["counts"], [count])
        self.assertEqual(full["version_count"], 1)
        self.assertEqual(full["qa_messages"][0]["content"], "合成追问")
        self.assertEqual(full["report_md"], draft)
        self.assertEqual(full["qa_context_md"], initial["qa_context_md"])
        phases = full["report_llm_usage"]["phases"]
        self.assertEqual((phases["writing"]["total_tokens"], phases["audit"]["total_tokens"]), (6, 30))

    async def test_manual_deadline_preserves_writer_and_completed_registry(self):
        import asyncio
        import json
        from app.core import config

        async def slow_meaning(messages, **kwargs):
            if "targets" in json.loads(messages[-1]["content"]):
                await asyncio.sleep(10)
            return await fake_collect(messages, **kwargs)

        current = session()
        with runtime(current, slow_meaning):
            initial = events([e async for e in survey_service.report_stream("deadline", None)])[-1]
            with patch.object(config, "POSTWRITE_MANUAL_AUDIT_MAX_SECONDS", .15):
                timed = events([e async for e in survey_service.report_stream(
                    "deadline", None, resume_audit=True, base_version=1)])[-1]
        self.assertEqual(timed["report_audit"]["audit_state"], "partial")
        self.assertIn("时间预算", timed["report_audit"]["stop_reason"])
        self.assertEqual(timed["report_md"], initial["report_md"])
        checkpoint = timed["report_audit"]["checkpoint"]
        self.assertEqual(checkpoint["registry"]["candidate_ids"], ["B0002-S001"])
        self.assertEqual(checkpoint["manual_audit"]["planned_calls"]["meaning"], 1)

    async def test_invalid_scope_is_rejected_before_a_new_model_call(self):
        current = session()
        with runtime(current):
            async for _ in survey_service.report_stream("invalid-scope", None):
                pass
        before = deepcopy(report_versions.resolve_report_version(current, 1))
        forbidden = AsyncMock(side_effect=AssertionError("invalid scope must not call the model"))
        scopes = [
            {"mode": "selection", "block_ids": ["B0001"], "selected_text": "合成报告"},
            {"mode": "selection", "block_ids": ["B0002"], "selected_text": "合成报告",
             "candidate_ids": ["B0002-S999"]},
            {"mode": "selection", "block_ids": ["B0002"], "selected_text": "伪造正文。",
             "candidate_ids": ["B0002-S001"]},
        ]
        with runtime(current, forbidden):
            for scope in scopes:
                with self.subTest(scope=scope):
                    request = ReportVersionRequest(audit_scope=scope)
                    trip = events([e async for e in survey_service.report_stream(
                        "invalid-scope", None, resume_audit=True, base_version=1,
                        audit_scope=request.audit_scope.model_dump())])
                    forbidden.assert_not_called()
                    self.assertEqual(trip[-1]["type"], "error")
                    self.assertEqual(report_versions.resolve_report_version(current, 1), before)
