import asyncio
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook

import annotate
from app.core import config
from app.schemas.group_tasks import (TaskRules, FeedbackMapping, DuplicateDecision, QualityOverride,
                                     FeedbackCorrection, TaskSettingsUpdate, AIReviewDecision, ConfirmAI,
                                     RunTask, SkipFeedbackRequest)
from app.services import annotate_workflow, group_operations as ops, group_tasks as tasks
from app.storage import group_workflow as store

LOGIN = {"email": "owner@example.test", "name": "研究员甲"}


def entry(player="1234567890123456789", ori="818043063(6389)", source="group_a", eligible=True):
    return {"key": source+"_2", "source_id": source, "group_name": "测试群甲", "row_number": 2,
            "source_revision": 1, "player_id": player, "ori": ori, "status": "群内人员" if eligible else "已退群",
            "eligible": eligible, "nickname": "测试玩家", "identity_error": "", "status_error": ""}


def snapshot(entries=None):
    entries=entries or [entry()]
    sources=[{"id": source, "revision": 1, "name": "测试群"} for source in sorted({r["source_id"] for r in entries})]
    return {"id":"snapshot_test", "provider":"platform", "read_at":tasks.now(), "sources":sources, "entries":entries,
            "fingerprint":tasks.fingerprint({"sources": {s["id"]:s["revision"] for s in sources}, "entries":entries})}


class WorkflowCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=config.DATA_DIR)
        self.patch = patch.object(config, "GROUP_WORKFLOW_DATA_DIR", Path(self.tmp.name)/"workflow")
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.tmp.cleanup)
        store.create("operations", ops.SHARED_ID, ops._fresh())

    def simulate_group_options(self):
        # Only for settings tests simulating renamed and retired groups.
        def options(login):
            return [{"id": row["id"], "name": row["name"]}
                    for row in store.list_records("sources") if row.get("enabled")]
        self.enterContext(patch("app.services.roster_sources.group_options", options))

    def make_task(self, labels=("优秀反馈","优秀反馈","有效反馈","无效反馈"), requires_count=False, repeat=True, counts=None,
                  alternate_ids=None):
        created=tasks.create_task(TaskRules(name="合成体验任务", payout_date="2026-10-14", base_reward=100, excellent_reward=100,
                                          allow_repeat=repeat,requires_count=requires_count,min_count=3 if requires_count else None,ai_detect=False), LOGIN)
        rows=["playerid,回答,实际次数,ADV"]+[f"1234567890123456789,完整回答{i},{(counts or [3]*len(labels))[i]}," for i in range(len(labels))]
        if alternate_ids is not None:
            rows = [f"{line},{value}" for line, value in zip(rows, ("备用身份", *alternate_ids), strict=True)]
        created=tasks.upload_feedback(created["id"],created["version"],"feedback.csv","\n".join(rows).encode("utf-8-sig"),LOGIN)
        created=tasks.set_mapping(created["id"],created["version"],FeedbackMapping(id_col=0,open_text_cols=[1],count_col=2,adv_col=3),LOGIN)
        def seed(task):
            task["roster_snapshot"]=snapshot()
            for row,label in zip(task["feedback"],labels):
                if label:
                    row.update(quality={"overall":label,"overall_reason":"合成测试的完整判断依据",
                                        "q_labels":{"col_1":label}},quality_complete=True)
            tasks._refresh_checks(task)
        store.mutate("tasks",created["id"],seed)
        return store.read("tasks",created["id"])


class SyntheticSettlementCase(WorkflowCase):
    """Match the mocked snapshots in settlement tests at the final revision check."""

    def setUp(self):
        super().setUp()

        def revisions(login):
            return {row["id"]: row["revision"] for row in store.list_records("sources") if row.get("enabled")}

        self.enterContext(patch("app.services.reward_batches.current_revisions", revisions))


class GroupTranslationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.answer = "Free Fire, PUBG"
        self.row = {"id": "response_2", "cells": ["P1", self.answer], "gate": {"status": "pass"}}
        self.task = {
            "id": "synthetic", "headers": ["ID", "Games"], "mapping": {"open_text_cols": [1]},
            "rules": {"ai_detect": True}, "run": {"stage": "ai"}, "feedback": [self.row],
        }
        self.ai = {
            "id": self.row["id"], "ai_prob": 100, "polish_prob": 5, "reason": "模拟需人工复核的判断",
            "evidence": self.answer, "counter_evidence": "", "translations": {},
        }

    async def test_normalized_game_list_is_saved_without_translation_retry(self):
        translated = [{"id": self.row["id"], "key": "col_1", "translation": "Free Fire、PUBG"}]
        with (
            patch.object(annotate_workflow, "_run_ai_direct_batch", AsyncMock(return_value=([self.ai], ""))),
            patch.object(annotate_workflow, "_call_translation_model", AsyncMock(return_value=(translated, ""))) as translate,
        ):
            await annotate_workflow.annotate_group_feedback(self.task, self.row, self.row.update)
        translate.assert_awaited_once()
        self.assertTrue(self.row["ai_complete"])
        self.assertEqual(self.row["ai"]["translations"]["col_1"], "Free Fire、PUBG")
        self.assertNotIn("translation_warning", self.row["ai"])
        self.assertEqual(self.row["model_error"], "")

    async def test_empty_translation_allows_review_and_quality_without_rejudging_ai(self):
        quality = {
            "id": self.row["id"], "q_labels": {"col_1": "有效反馈"},
            "q_reasons": {"col_1": "列出了两款游戏"}, "q_evidence": {"col_1": self.answer},
            "q_checks": {"col_1": {"requirement": "direct_answer", "support": "answer"}},
            "overall": "有效反馈", "overall_reason": "回答了常玩的游戏名称", "translations": {},
        }
        with (
            patch.object(annotate_workflow, "_run_ai_direct_batch", AsyncMock(return_value=([self.ai], ""))) as detect,
            patch.object(annotate_workflow, "_call_translation_model", AsyncMock(return_value=([], ""))) as translate,
            patch.object(annotate_workflow, "_call_quality_model", AsyncMock(return_value=([quality], ""))) as label,
        ):
            await annotate_workflow.annotate_group_feedback(self.task, self.row, self.row.update)
            self.assertTrue(self.row["ai_complete"])
            self.assertEqual(self.row["model_error"], "")
            self.assertIn("原文", self.row["ai"]["translation_warning"])
            self.assertEqual(self.row["ai"]["originals"]["col_1"], self.answer)
            self.assertEqual(tasks.annotation_status(self.task, issues=[])["phase"], "ai_review")
            # Some older saved judgments have a null translation map.
            self.row["ai"]["translations"] = None
            saved = deepcopy(self.row["ai"])
            await annotate_workflow.annotate_group_feedback(self.task, self.row, self.row.update)
            self.task["run"]["stage"] = "quality"
            with self.assertRaises(HTTPException):
                await annotate_workflow.annotate_group_feedback(self.task, self.row, self.row.update)
            self.task["ai_confirmation_complete"] = True
            self.assertEqual(tasks.annotation_status(self.task, issues=[])["phase"], "quality_progress")
            await annotate_workflow.annotate_group_feedback(self.task, self.row, self.row.update)
            self.assertTrue(self.row["quality_complete"])
            self.assertEqual(self.row["model_error"], "")
            self.assertEqual(self.row["ai"], saved)
            self.assertEqual(tasks.annotation_status(self.task, issues=[])["phase"], "results")
            self.assertTrue(tasks.stage_complete(self.task, self.row, "quality"))
            detect.assert_awaited_once()
            label.assert_awaited_once()
            self.assertEqual(translate.await_count, 2)

    async def test_translation_timeout_recovers_old_checkpoint_without_replacing_ai(self):
        self.row.update(ai=deepcopy(self.ai), ai_complete=False, model_error="中文翻译缺失")
        self.row["ai"]["translations"] = ["bad schema"]
        with (
            patch.object(annotate_workflow, "_run_ai_batch_checked", AsyncMock()) as detect,
            patch.object(annotate_workflow, "_call_translation_model", AsyncMock(side_effect=TimeoutError())) as translate,
            patch.object(annotate_workflow, "runtime_log"),
        ):
            await annotate_workflow.annotate_group_feedback(self.task, self.row, self.row.update)
        detect.assert_not_awaited()
        translate.assert_awaited()
        self.assertTrue(self.row["ai_complete"])
        self.assertEqual(self.row["model_error"], "")
        self.assertTrue(tasks.stage_complete(self.task, self.row, "ai"))
        for key, value in self.ai.items():
            self.assertEqual(self.row["ai"][key], value)

    async def test_missing_ai_judgment_still_blocks_review(self):
        with (
            patch.object(annotate_workflow, "_run_ai_direct_batch", AsyncMock(return_value=([], "LLM"))),
            patch.object(annotate_workflow, "_call_translation_model", AsyncMock()) as translate,
        ):
            await annotate_workflow.annotate_group_feedback(self.task, self.row, self.row.update)
        self.assertFalse(self.row["ai_complete"])
        self.assertTrue(self.row["model_error"])
        self.assertEqual(tasks.annotation_status(self.task, issues=[])["phase"], "ai_progress")
        translate.assert_not_awaited()


class AnnotationSkipTests(WorkflowCase):
    def skip(self, task, *ids):
        return tasks.skip_stuck_feedback(task["id"], SkipFeedbackRequest(
            expected_version=task["version"], response_ids=list(ids), note="人工核对后跳过"), LOGIN)

    def run_stage(self, task, stage):
        from app.services import group_task_runner as runner
        with (patch.object(runner, "require_background_llm_api_key", return_value="synthetic"),
              patch("app.services.annotate_workflow.collect_chat_completion", side_effect=AssertionError("offline only")) as upstream,
              patch.object(runner, "start_llm_usage_task", return_value=None)):
            runner.start_run(task["id"], RunTask(expected_version=task["version"], stage=stage), LOGIN)
            asyncio.run(runner._run_slice(task["id"], asyncio.Semaphore(1)))
            upstream.assert_not_called()
        return store.read("tasks", task["id"])

    def export_rows(self, task):
        content, _ = tasks.annotation_download(task["id"], LOGIN)
        book = load_workbook(BytesIO(content))
        try:
            rows = list(book.active.values)
            return [dict(zip(rows[0], row)) for row in rows[1:]]
        finally:
            book.close()

    def test_ai_error_detail_persists_and_successful_retry_clears_it(self):
        from app.services import annotate_workflow as workflow
        task = self.make_task(labels=(None,))
        rid = task["feedback"][0]["id"]
        original = "A long synthetic answer " * 12

        def seed(current):
            current["rules"]["ai_detect"] = True
            current["mapping"].update(open_text_cols=[3, 1], adv_col=None)
            current["headers"][3] = "补充建议"
            row = current["feedback"][0]
            row["cells"] = [*row["cells"][:3], original]

        store.mutate("tasks", task["id"], seed)
        with patch.object(workflow, "_run_ai_batch_checked", AsyncMock(return_value=(
                1, [], {rid}, set(), "AI 原文证据无效"))):
            saved = self.run_stage(task, "ai")
        row = saved["feedback"][0]
        self.assertEqual(row["model_error_detail"], {
            "stage": "ai", "reason": "AI 原文证据无效", "details": [
                {"col_index": 3, "col_name": "补充建议", "content": original[:160], "issue": "整行异常，以下为首个非空主观题预览"}]})
        self.assertEqual(tasks.annotation_status(saved)["stuck_ids"], [rid])

        ai = {"id": rid, "ai_prob": 5, "translations": {"col_1": "完整回答0", "col_3": "合成译文"}}
        with patch.object(workflow, "_run_ai_batch_checked", AsyncMock(return_value=(
                1, [ai], set(), set(), ""))):
            retried = self.run_stage(saved, "ai")["feedback"][0]
        self.assertTrue(retried["ai_complete"])
        self.assertFalse(retried.get("model_error_detail"))
        self.assertFalse(retried.get("model_error"))

    def test_single_then_bulk_skip_keeps_real_ai_review_and_only_runs_remaining_quality(self):
        from app.services import annotate_workflow as workflow
        task = self.make_task(labels=(None,) * 4)
        first, second, third, candidate = [row["id"] for row in task["feedback"]]

        def seed(current):
            current["rules"]["ai_detect"] = True
            current["annotation_options"] = {"ai_detect": True, "quality": True, "background": ""}
            for row in current["feedback"]:
                row.update(ai={"ai_prob": 99, "polish_prob": 67, "evidence": "合成证据"})
                if row["id"] == candidate:
                    row["ai_complete"] = True
                else:
                    row["model_error"] = "模型调用失败"  # legacy task without structured details

        store.mutate("tasks", task["id"], seed)
        partial = self.skip(task, first)
        self.assertFalse(partial["annotation"]["ai_complete"])
        self.assertEqual(partial["annotation"]["stuck_ids"], [second, third])
        self.assertEqual(partial["feedback"][0]["reviews"][-1]["kind"], "annotation_skip")
        self.assertEqual(partial["feedback"][0]["annotation_skipped"]["detail"]["details"][0]["col_name"], "回答")
        with self.assertRaises(HTTPException):
            self.skip(partial, second, candidate)
        skipped = self.skip(partial, second, third)
        self.assertEqual(skipped["annotation"]["phase"], "ai_review")
        self.assertEqual(skipped["annotation"]["review_ids"], [candidate])
        self.assertEqual(skipped["annotation"]["skipped_count"], 3)
        reviewed = tasks.review_ai(task["id"], candidate, AIReviewDecision(
            expected_version=skipped["version"], is_ai=False), LOGIN)
        with self.assertRaises(HTTPException):
            tasks.confirm_ai(task["id"], ConfirmAI(expected_version=reviewed["version"], response_ids=[first]), LOGIN)
        confirmed = tasks.confirm_ai(task["id"], ConfirmAI(expected_version=reviewed["version"], response_ids=[]), LOGIN)
        self.assertEqual(confirmed["annotation"]["quality_total"], 1)
        quality = {"id": candidate, "overall": "有效反馈", "q_labels": {"col_1": "有效反馈"}}
        with patch.object(workflow, "_run_one_quality_batch_strict", AsyncMock(
                return_value=(1, [quality], set(), ""))) as model:
            saved = self.run_stage(confirmed, "quality")
        model.assert_awaited_once()
        self.assertEqual(saved["run"]["target_ids"], [candidate])
        view = tasks.task_view(saved, LOGIN)
        self.assertEqual(view["annotation"]["phase"], "results")
        self.assertTrue(view["annotation"]["complete"])
        self.assertTrue(view["workflow"]["annotation_complete"])
        self.assertEqual(view["workflow"]["max_step"], 5)
        exported = self.export_rows(task)
        self.assertEqual(exported[3]["整体反馈质量"], "有效反馈")
        for row in exported[:3]:
            self.assertEqual(row["AI作答标签"], "已跳过（未做任何校验）")
            self.assertIn("模型调用失败", row["整体质量原因"])
            self.assertIsNone(row["AI内容生成概率"])
            self.assertIsNone(row["AI原文证据"])
            self.assertIsNone(row["[回答]质量标注"])
            self.assertTrue(row["回答"].startswith("完整回答"))

    def test_quality_skip_blocks_both_reward_paths_until_manual_or_excluded(self):
        from app.services import annotate_workflow as workflow, reward_batches, task_records
        task = self.make_task(labels=(None, "优秀反馈"))
        rid = task["feedback"][0]["id"]
        bad = {"id": rid, "overall": "优秀反馈", "q_labels": {"col_1": "未知等级"}}
        # Exercise real validation and normalization, including rejection of a
        # label before it can disappear from the retained checkpoint.
        with patch.object(workflow, "_call_quality_model", AsyncMock(return_value=([bad], ""))):
            failed = self.run_stage(task, "quality")
        detail = failed["feedback"][0]["model_error_detail"]
        self.assertEqual((detail["stage"], detail["details"][0]["issue"]), ("quality", "标签非法"))
        skipped = self.skip(failed, rid)
        self.assertTrue(skipped["annotation"]["quality_complete"])
        self.assertEqual(skipped["feedback"][0]["outcome"]["source"], "skipped")
        self.assertIsNone(skipped["feedback"][0]["outcome"]["label"])
        self.assertEqual(self.export_rows(task)[0]["整体反馈质量"], "已跳过（未做任何校验）")
        self.assertFalse(skipped["reward_ready"])
        self.assertFalse(tasks.reward_ready(skipped))
        self.assertFalse(tasks.task_view(tasks.reward_source_task(skipped), LOGIN, summary=True)["reward_ready"])
        with self.assertRaises(HTTPException) as caught:
            tasks.confirm_task(task["id"], skipped["version"], LOGIN)
        self.assertIn("1 条已跳过未校验", caught.exception.detail["message"])
        with self.assertRaises(HTTPException):
            tasks.override_quality(task["id"], rid, QualityOverride(
                expected_version=skipped["version"], column_index=1, label="有效反馈", note="不能逐题绕过"), LOGIN)
        updated = tasks.override_quality(task["id"], rid, QualityOverride(
            expected_version=skipped["version"], label="有效反馈", note="人工已核对原文"), LOGIN)
        self.assertTrue(updated["reward_ready"])
        self.assertEqual(updated["annotation"]["skipped_count"], 0)
        self.assertEqual(updated["players"][0]["total"], 300)
        self.assertEqual(updated["feedback"][0]["outcome"]["source"], "human")
        exported = self.export_rows(updated)[0]
        self.assertEqual(exported["整体反馈质量"], "有效反馈")
        self.assertIn("人工判定", exported["整体质量原因"])
        self.assertIsNone(exported["[回答]质量标注"])
        self.assertEqual(tasks.confirm_task(task["id"], updated["version"], LOGIN)["workflow"]["max_step"], 6)
        with self.assertRaises(HTTPException):
            tasks.unskip_feedback(task["id"], rid, updated["version"], LOGIN)
        restored = tasks.override_quality(task["id"], rid, QualityOverride(
            expected_version=updated["version"], restore=True, note="撤销人工补标"), LOGIN)
        self.assertFalse(restored["reward_ready"])
        excluded = tasks.correct_feedback(task["id"], rid, FeedbackCorrection(
            expected_version=restored["version"], reward_excluded=True), LOGIN)
        self.assertTrue(excluded["reward_ready"])
        self.assertTrue(excluded["feedback"][0]["reward_excluded"])
        self.assertFalse(excluded["feedback"][1]["reward_excluded"])
        self.assertEqual(excluded["annotation"]["skipped_count"], 1)
        self.assertEqual(tasks.confirm_task(task["id"], excluded["version"], LOGIN)["workflow"]["max_step"], 6)
        players = task_records.aggregate_players(tasks.reward_source_task(excluded))
        self.assertFalse(players[0]["reward_excluded"])
        self.assertEqual(players[0]["total"], 200)
        selection = {"dates": [task["rules"]["payout_date"]], "task_versions": {task["id"]: excluded["version"]},
                     "other_reward_ids": [], "imported_session_ids": []}
        rows, _, _ = reward_batches._collect_sources(selection, LOGIN)
        self.assertEqual(rows[0]["total_reward"], 200)
        restored = tasks.correct_feedback(task["id"], rid, FeedbackCorrection(
            expected_version=excluded["version"], reward_excluded=False), LOGIN)
        self.assertFalse(restored["reward_ready"])
        self.assertIsNone(restored["confirmed_version"])

    def test_skip_http_guards_all_skipped_and_reopen(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.routers import group_tasks as router
        from app.services import group_task_runner as runner
        task = self.make_task(labels=(None,))
        rid = task["feedback"][0]["id"]
        app = FastAPI()
        app.include_router(router.router)
        url = f"/api/group-tasks/{task['id']}"
        payload = {"expected_version": task["version"], "response_ids": [rid]}
        with patch.object(router, "_current_login", AsyncMock(return_value=LOGIN)), TestClient(app) as client:
            self.assertEqual(client.post(url + "/skip-stuck", json=payload).status_code, 409)
            self.assertEqual(client.post(url + "/skip-stuck", json={**payload, "response_ids": []}).status_code, 422)
            store.mutate("tasks", task["id"], lambda current: current["rules"].update(ai_detect=True))
            with patch.object(runner, "annotate_group_feedback", AsyncMock(side_effect=TimeoutError("private"))):
                failed = self.run_stage(task, "ai")
            detail = failed["feedback"][0]["model_error_detail"]
            self.assertIn("超时", detail["reason"])
            self.assertNotIn("private", str(detail))
            self.assertEqual(detail["details"][0]["content"], "完整回答0")
            with patch.object(tasks, "_require_task_outside_reward_batch", side_effect=HTTPException(409, "锁定")):
                self.assertEqual(client.post(url + "/skip-stuck", json=payload).status_code, 409)
            result = client.post(url + "/skip-stuck", json=payload)
            self.assertEqual(result.status_code, 200, result.text)
            skipped = result.json()
            self.assertEqual(skipped["annotation"]["phase"], "results")
            self.assertEqual(skipped["annotation"]["quality_total"], 0)
            self.assertEqual(client.post(url + "/skip-stuck", json=payload).status_code, 409)
            excluded = tasks.correct_feedback(task["id"], rid, FeedbackCorrection(
                expected_version=skipped["version"], reward_excluded=True), LOGIN)
            self.assertTrue(excluded["players"][0]["reward_excluded"])
            self.assertTrue(tasks.reward_ready(excluded))
            response = client.post(url + f"/feedback/{rid}/unskip", json={"expected_version": excluded["version"]})
            self.assertEqual(response.status_code, 200, response.text)
            reopened = response.json()
            self.assertEqual(reopened["annotation"]["phase"], "ai_progress")
            self.assertFalse(reopened["reward_ready"])
            self.assertTrue(reopened["feedback"][0]["reward_excluded"])
            self.assertNotIn("annotation_skipped", reopened["feedback"][0])
            self.assertEqual(reopened["feedback"][0]["reviews"][-1]["kind"], "annotation_unskip")
            self.assertEqual(reopened["feedback"][0]["model_error_detail"], detail)

    def test_ai_only_skip_and_manual_label_cannot_enable_settlement(self):
        task = self.make_task(labels=(None,))
        rid = task["feedback"][0]["id"]

        def seed(current):
            current["rules"]["ai_detect"] = True
            current["annotation_options"] = {"ai_detect": True, "quality": False, "background": ""}
            current["feedback"][0]["model_error"] = "模型调用失败"

        store.mutate("tasks", task["id"], seed)
        skipped = self.skip(task, rid)
        self.assertTrue(skipped["annotation"]["complete"])
        self.assertTrue(skipped["ai_confirmation_complete"])
        self.assertEqual(self.export_rows(task)[0]["AI作答标签"], "已跳过（未做任何校验）")
        labeled = tasks.override_quality(task["id"], rid, QualityOverride(
            expected_version=skipped["version"], label="有效反馈", note="人工核对"), LOGIN)
        self.assertFalse(labeled["workflow"]["annotation_complete"])
        self.assertFalse(labeled["reward_ready"])
        with self.assertRaises(HTTPException):
            tasks.confirm_task(task["id"], labeled["version"], LOGIN)

    def test_roster_only_duplicate_cannot_hide_unresolved_skip_from_rewards(self):
        task = self.make_task(labels=(None, "有效反馈"))
        first, other = task["feedback"]

        def seed(current):
            current["rules"]["allow_repeat"] = False
            current["feedback"][0]["model_error"] = "质量判断缺失"
            current["feedback"][1]["cells"][0] = "another-id"
            current["roster_snapshot"] = snapshot([entry(), entry(player="another-id", source="group_b")])

        store.mutate("tasks", task["id"], seed)
        skipped = self.skip(task, first["id"])
        group = skipped["duplicate_groups"][0]
        self.assertTrue(group["roster_only"])
        with self.assertRaises(HTTPException):
            tasks.resolve_duplicate(task["id"], DuplicateDecision(expected_version=skipped["version"],
                                    group_id=group["id"], keep_response_id=other["id"]), LOGIN)
        excluded = tasks.correct_feedback(task["id"], first["id"], FeedbackCorrection(
            expected_version=skipped["version"], reward_excluded=True), LOGIN)
        self.assertFalse(excluded["duplicate_groups"])
        self.assertTrue(excluded["reward_ready"])


class GroupTaskTests(WorkflowCase):
    def test_id_detection_prefers_explicit_discord_id_over_username(self):
        headers = ["时间戳", "你的Discord用户名是什么？", "你的Discord ID是什么？", "体验反馈"]
        rows = [headers, ["2026-10-14", "testname", "1234567890123456789", "合成反馈"],
                ["2026-10-15", "anothername", "1234567890123456788", "合成反馈"]]
        self.assertEqual(annotate.detect_id_column(headers, rows), 2)
        self.assertEqual(tasks._mapping_guess(headers, rows)["id_col"], 2)

    def test_id_detection_ranks_samples_and_matches_strong_headers_without_rows(self):
        for header in ("devid", "Dev ID", "Discord_ID", "player id", "WhatsAppId", "MLBB ID", "用户id", "Respondent ID"):
            with self.subTest(header=header):
                self.assertEqual(tasks._mapping_guess(["Discord", header])["id_col"], 1)

        headers = ["Discord ID", "Dev ID"]
        rows = [headers, ["testname", "001234567890"], ["anothername"], ["someone", "001234567891"]]
        self.assertEqual(annotate.detect_id_column(headers, rows), 1)
        self.assertEqual(tasks._mapping_guess(headers, rows)["id_col"], 1)
        headers = ["Enter a valid Discord username", "WhatsApp", "Respondent"]
        rows = [headers, ["123456789012", "testname", "001234567890"]]
        self.assertEqual(annotate.detect_id_column(headers, rows), 2)
        self.assertEqual(annotate.detect_id_column(["日期", "编号"], [["日期", "编号"]]), 1)

    def test_hidden_formatting_matches_both_sides_without_rewriting_sources(self):
        plain = entry()['player_id']
        for roster_id, feedback_id in (('\u202a' + plain + '\u202c', plain),
                                       (plain, '\ufeff' + plain + '\u200b'),
                                       ('\u2066' + plain + '\u2069', '\u200e' + plain)):
            with self.subTest(roster_id=ascii(roster_id), feedback_id=ascii(feedback_id)):
                task = self.make_task(labels=('有效反馈',))
                task['feedback'][0]['cells'][0] = feedback_id
                task['roster_snapshot'] = snapshot([entry(player=roster_id)])
                before = deepcopy(task)
                tasks._refresh_checks(task)
                self.assertEqual(task['feedback'][0]['identity']['player_id'], roster_id)
                self.assertEqual(task['feedback'][0]['identity_selection'], 'automatic')
                self.assertEqual(task['feedback'][0]['cells'], before['feedback'][0]['cells'])
                self.assertEqual(task['roster_snapshot'], before['roster_snapshot'])
                self.assertFalse(tasks.readiness_issues(task, settlement=True))

    def test_identity_key_only_removes_explicit_formatting(self):
        from app.core.player_identity import player_identity_key
        formatting = '\u200b\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff'
        self.assertEqual(player_identity_key(formatting + '00123' + formatting), '00123')
        for value in ('00123', '+628123', '123.0', '12 3', '12-3', '12\u200c3', '12\u200d3'):
            self.assertEqual(player_identity_key(value), value)
        self.assertNotEqual(player_identity_key('83866270215'), player_identity_key('83866370215'))

    def test_roster_identity_index_matches_only_ascii_number_variants_on_exact_miss(self):
        from app.core.player_identity import PlayerIdentityIndex

        index = PlayerIdentityIndex((value, value) for value in ('0123', '123', '00', '87_player', '+87', '１２３'))
        self.assertEqual(index.matches('0123'), ['0123'])
        self.assertEqual(index.matches('123'), ['123'])
        self.assertEqual(index.matches('00123'), ['0123', '123'])
        self.assertEqual(index.matches('0'), ['00'])
        self.assertEqual(index.matches('87_player'), ['87_player'])
        for value in ('087_player', '+087', '０１２３', '0123.0', '12-3', '', ' '):
            with self.subTest(value=value):
                self.assertEqual(index.matches(value), [])
        self.assertEqual(PlayerIdentityIndex([('０123', 'non-ASCII')]).matches('123'), [])

    def test_quality_roster_matches_both_directions_without_rewriting_ids(self):
        for feedback_id, roster_id in (('087881982316', '87881982316'), ('87881982316', '087881982316')):
            with self.subTest(feedback_id=feedback_id):
                task = self.make_task(labels=('有效反馈',))
                row = task['feedback'][0]
                row['cells'][0] = feedback_id
                identity = entry(player=roster_id)
                task['roster_snapshot'] = snapshot([identity])
                tasks._refresh_checks(task)
                self.assertEqual(row['player_id'], feedback_id)
                self.assertEqual(row['cells'][0], feedback_id)
                self.assertEqual(row['identity'], identity)
                self.assertEqual(row['identity_selection'], 'automatic')
                self.assertFalse(tasks.readiness_issues(task, settlement=True))

    def test_quality_roster_prefers_exact_player_even_if_alternative_is_active(self):
        task = self.make_task(labels=('有效反馈',))
        row = task['feedback'][0]
        row['cells'][0] = '0123'
        exact = entry(player='0123', eligible=False)
        alternative = entry(player='123', source='group_b')
        task['roster_snapshot'] = snapshot([alternative, exact])
        tasks._refresh_checks(task)
        self.assertEqual(row['identity_candidates'], [exact])
        self.assertIsNone(row['identity'])
        self.assertTrue(row['reward_exclusion_available'])

    def test_hidden_formatting_collision_and_empty_ids_cannot_automatch(self):
        plain = entry()['player_id']
        task = self.roster_task([entry(), entry(player='\u202a' + plain + '\u202c', source='group_b')])
        self.assertIsNone(task['feedback'][0]['identity'])
        self.assertEqual(len(task['feedback'][0]['identity_choices']), 2)
        task = self.make_task(labels=('有效反馈',))
        task['feedback'][0]['cells'][0] = '\u202a\u202c'
        task['roster_snapshot'] = snapshot([entry(player='\u200b')])
        tasks._refresh_checks(task)
        self.assertIsNone(task['feedback'][0]['identity'])
        self.assertTrue(any(issue['kind'] == 'identity' for issue in task['feedback'][0]['issues']))

    def roster_task(self, entries, labels=('优秀反馈', '有效反馈')):
        task = self.make_task(labels=labels)
        def seed(current):
            current['roster_snapshot'] = snapshot(entries)
            tasks._refresh_checks(current)
        store.mutate('tasks', task['id'], seed)
        return tasks.task_view(store.read('tasks', task['id']), LOGIN)

    def test_only_active_identity_is_automatic_regardless_of_order_or_old_choice(self):
        active, retired = entry(), entry(source='group_b', eligible=False)
        active['status'] = '群内成员'
        for entries in ([active, retired], [retired, active]):
            task = self.roster_task(entries)
            task = store.read('tasks', task['id'])
            for row in task['feedback']:
                row['corrections']['candidate_key'] = retired['key']
            tasks._refresh_checks(task)
            self.assertTrue(all(row['identity']['key'] == active['key'] for row in task['feedback']))
            self.assertTrue(all(row['identity_selection'] == 'automatic' for row in task['feedback']))
            self.assertFalse(tasks.readiness_issues(task, settlement=True))
            self.assertEqual(tasks.task_view(task, LOGIN)['players'][0]['total'], 300)

    def test_multiple_active_identities_require_choice_and_save_without_note(self):
        first, second, retired = entry(), entry(source='group_b'), entry(source='group_c', eligible=False)
        task = self.roster_task([first, second, retired], labels=('有效反馈',))
        row = task['feedback'][0]
        self.assertIsNone(row['identity'])
        self.assertEqual([c['key'] for c in row['identity_choices']], [first['key'], second['key']])
        with self.assertRaises(HTTPException):
            tasks.confirm_task(task['id'], task['version'], LOGIN)
        updated = tasks.correct_feedback(task['id'], row['id'], FeedbackCorrection(
            expected_version=task['version'], candidate_key=second['key']), LOGIN)
        self.assertEqual(updated['feedback'][0]['identity']['key'], second['key'])
        self.assertEqual(updated['feedback'][0]['reviews'][-1]['note'], '')
        self.assertFalse(updated['confirmation_issues'])
        tasks.confirm_task(updated['id'], updated['version'], LOGIN)

    def test_identity_http_endpoint_accepts_no_note_and_rejects_stale_version(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.routers import group_tasks as router
        task = self.roster_task([entry(), entry(source='group_b')], labels=('有效反馈',))
        app = FastAPI()
        app.include_router(router.router)
        url = f"/api/group-tasks/{task['id']}/feedback/{task['feedback'][0]['id']}"
        with patch.object(router, '_current_login', AsyncMock(return_value=LOGIN)), TestClient(app) as client:
            payload = {'expected_version': task['version'], 'candidate_key': entry()['key']}
            result = client.put(url, json=payload)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(client.put(url, json=payload).status_code, 409)

    def test_no_active_identity_offers_exclusion_not_arbitrary_group(self):
        for entries in ([entry(eligible=False)], [entry(eligible=False), entry(source='group_b', eligible=False)]):
            task = self.roster_task(entries)
            row = task['feedback'][0]
            self.assertIsNone(row['identity'])
            self.assertTrue(row['reward_exclusion_available'])
            self.assertTrue(task['confirmation_issues'])

    def test_exclusion_covers_all_feedback_persists_and_restores_without_losing_quality(self):
        task = self.roster_task([entry(eligible=False), entry(source='group_b', eligible=False)])
        before = deepcopy(task['feedback'])
        row = before[0]
        excluded = tasks.correct_feedback(task['id'], row['id'], FeedbackCorrection(
            expected_version=task['version'], reward_excluded=True), LOGIN)
        self.assertTrue(all(r['reward_excluded'] for r in excluded['feedback']))
        self.assertEqual(excluded['summary']['base'] + excluded['summary']['excellent'], 0)
        self.assertFalse(excluded['confirmation_issues'])
        for old, new in zip(before, excluded['feedback']):
            for key in ('cells', 'quality', 'quality_complete'):
                self.assertEqual(old[key], new[key])
            self.assertEqual(old['outcome']['label'], new['outcome']['label'])
            self.assertFalse(new['excluded'])
        confirmed = tasks.confirm_task(task['id'], excluded['version'], LOGIN)
        reread = tasks.task_view(store.read('tasks', task['id']), LOGIN)
        self.assertTrue(reread['players'][0]['reward_excluded'])
        self.assertEqual(reread['events'][-2]['action'], '排除玩家奖励')
        restored = tasks.correct_feedback(task['id'], row['id'], FeedbackCorrection(
            expected_version=confirmed['version'], reward_excluded=False), LOGIN)
        self.assertFalse(restored['players'][0]['reward_excluded'])
        self.assertEqual(restored['players'][0]['total'], 300)
        self.assertTrue(restored['confirmation_issues'])
        self.assertIsNone(restored['confirmed_version'])

    def test_unmatched_player_can_exclude_all_rewards_and_restore(self):
        task = self.roster_task([entry(player='different')])
        before = deepcopy(task['feedback'])
        self.assertTrue(all(row['reward_exclusion_available'] for row in before))
        self.assertIn('名单中找不到 playerid', before[0]['issues'][0]['message'])
        updated = tasks.correct_feedback(task['id'], before[0]['id'], FeedbackCorrection(
            expected_version=task['version'], reward_excluded=True), LOGIN)
        self.assertTrue(all(row['reward_excluded'] for row in updated['feedback']))
        self.assertFalse(updated['confirmation_issues'])
        self.assertEqual(updated['players'][0]['total'], 0)
        decision = store.read('tasks', task['id'])['reward_exclusions'][before[0]['player_id']]
        self.assertEqual(decision['reason'], '名单中找不到 playerid')
        self.assertEqual(decision['snapshot_id'], 'snapshot_test')
        self.assertIn('owner_name', decision)
        for old, new in zip(before, updated['feedback']):
            for key in ('cells', 'quality', 'quality_complete'):
                self.assertEqual(old[key], new[key])
            self.assertEqual(old['outcome']['label'], new['outcome']['label'])
        confirmed = tasks.confirm_task(task['id'], updated['version'], LOGIN)
        restored = tasks.correct_feedback(task['id'], before[0]['id'], FeedbackCorrection(
            expected_version=confirmed['version'], reward_excluded=False), LOGIN)
        self.assertTrue(restored['confirmation_issues'])
        self.assertIsNone(restored['confirmed_version'])
        self.assertEqual(restored['players'][0]['total'], 300)
        self.assertFalse(restored['players'][0]['reward_excluded'])

    def test_unmatched_exclusion_endpoint_rejects_stale_and_read_only_access(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.routers import group_tasks as router
        task = self.roster_task([entry(player='different')], labels=('有效反馈',))
        app = FastAPI()
        app.include_router(router.router)
        url = f"/api/group-tasks/{task['id']}/feedback/{task['feedback'][0]['id']}"
        payload = {'expected_version': task['version'], 'reward_excluded': True}
        with patch.object(router, '_current_login', AsyncMock(return_value=LOGIN)), TestClient(app) as client:
            self.assertEqual(client.put(url, json=payload).status_code, 200)
            self.assertEqual(client.put(url, json=payload).status_code, 409)
        from app.services import feature_access
        with patch.object(router, '_current_login', AsyncMock(return_value=LOGIN)), \
             patch.object(config, 'FEISHU_LOGIN_REQUIRED', True), \
             patch.object(feature_access, '_get_user_permission_levels', return_value={'annotate': 'read'}), TestClient(app) as client:
            payload['expected_version'] += 1
            self.assertEqual(client.put(url, json=payload).status_code, 403)

    def test_exclusion_cannot_bypass_active_unknown_empty_or_failed_roster(self):
        unknown = entry(eligible=False)
        unknown.update(eligible=None, status='待核实', status_error='未知状态')
        for entries in ([entry()], [unknown], [entry(), entry(source='group_b')]):
            task = self.roster_task(entries)
            with self.assertRaises(HTTPException):
                tasks.correct_feedback(task['id'], task['feedback'][0]['id'], FeedbackCorrection(
                    expected_version=task['version'], reward_excluded=True), LOGIN)
        task = self.roster_task([entry(eligible=False)])
        store.mutate('tasks', task['id'], lambda current: current.update(roster_error='合成读取失败'))
        with self.assertRaises(HTTPException):
            tasks.correct_feedback(task['id'], task['feedback'][0]['id'], FeedbackCorrection(
                expected_version=task['version'], reward_excluded=True), LOGIN)

        for snapshot_value, raw_id, cell_issues in ((None, entry()['player_id'], {}),
                (snapshot([entry(player='different')]), '', {}),
                (snapshot([entry(player='different')]), entry()['player_id'], {'0': '身份数值已丢失精度'})):
            task = self.make_task(labels=('有效反馈',))
            def seed(current):
                current['roster_snapshot'] = snapshot_value
                current['feedback'][0]['cells'][0] = raw_id
                current['feedback'][0]['cell_issues'] = cell_issues
            store.mutate('tasks', task['id'], seed)
            with self.assertRaises(HTTPException):
                tasks.correct_feedback(task['id'], task['feedback'][0]['id'], FeedbackCorrection(
                    expected_version=task['version'], reward_excluded=True), LOGIN)

    def test_refresh_logs_automatic_count_and_invalidates_old_member_choice(self):
        task = self.roster_task([entry(), entry(source='group_b')], labels=('有效反馈',))
        row = task['feedback'][0]
        task = tasks.correct_feedback(task['id'], row['id'], FeedbackCorrection(
            expected_version=task['version'], candidate_key=entry(source='group_b')['key']), LOGIN)
        with patch('app.services.roster_sources.read_roster_snapshot', AsyncMock(
                return_value=snapshot([entry(), entry(source='group_b', eligible=False)]))):
            task = asyncio.run(tasks.refresh_roster(task['id'], task['version'], LOGIN))['task']
        self.assertEqual(task['feedback'][0]['identity']['source_id'], 'group_a')
        self.assertEqual(task['events'][-1]['details']['自动匹配玩家数'], 1)

    def test_multiple_group_settings_preserve_annotation_identity_and_rewards(self):
        from app.schemas.group_tasks import TaskSettingsUpdate
        task = self.make_task(labels=('有效反馈',))
        task = tasks.override_quality(task['id'], task['feedback'][0]['id'],
            QualityOverride(expected_version=task['version'], label='优秀反馈', note='人工复核'), LOGIN)
        request = dict(name=task['rules']['name'], payout_date=task['rules']['payout_date'],
                       base_reward=100, excellent_reward=100)
        updated = tasks.update_settings(task['id'], TaskSettingsUpdate(expected_version=task['version'],
            group_source_ids=['ops-g1', 'ops-g2', 'ops-g1'], **request), LOGIN)
        self.assertEqual(updated['rules']['group_source_ids'], ['ops-g1', 'ops-g2'])
        self.assertEqual(updated['rules']['group_names'], ['UE Discord 1.0', 'UE Discord 2.0'])
        self.assertEqual(updated['rules']['group_name'], 'UE Discord 1.0、UE Discord 2.0')
        self.assertEqual(updated['rules']['group_source_id'], 'ops-g1')
        self.assertEqual(updated['feedback'], task['feedback'])
        self.assertEqual(updated['players'], task['players'])
        self.assertEqual(tasks.load_task(task['id'], LOGIN)['rules'], updated['rules'])
        # Omitting the optional group field must preserve the full selection.
        unchanged = tasks.update_settings(task['id'], TaskSettingsUpdate(expected_version=updated['version'], **request), LOGIN)
        self.assertEqual(unchanged['rules']['group_source_ids'], ['ops-g1', 'ops-g2'])
        cleared = tasks.update_settings(task['id'], TaskSettingsUpdate(expected_version=unchanged['version'],
            group_source_ids=[], **request), LOGIN)
        self.assertEqual(cleared['rules']['group_source_ids'], [])
        self.assertEqual(cleared['rules']['group_names'], [])
        self.assertEqual(cleared['rules']['group_source_id'], '')
        self.assertEqual(cleared['rules']['group_name'], '')

    def test_group_multiselect_legacy_and_inactive_sources(self):
        self.simulate_group_options()
        from app.schemas.group_tasks import TaskSettingsUpdate
        task = self.make_task(labels=('有效反馈',))
        # Simulate an old record without changing it during reads.
        def legacy(record):
            record['rules'].pop('group_source_ids', None)
            record['rules'].pop('group_names', None)
            record['rules'].update(group_source_id='old_group', group_name='历史归属群')
        store.mutate('tasks', task['id'], legacy)
        before = store.read('tasks', task['id'])
        tasks.task_view(before, LOGIN)
        self.assertEqual(store.read('tasks', task['id']), before)
        store.create('sources', 'new_group', {'id': 'new_group', 'name': '新群', 'enabled': True})
        request = dict(name=task['rules']['name'], payout_date=task['rules']['payout_date'], base_reward=100, excellent_reward=100)
        updated = tasks.update_settings(task['id'], TaskSettingsUpdate(expected_version=before['version'],
            group_source_ids=['old_group', 'new_group'], **request), LOGIN)
        self.assertEqual(updated['rules']['group_names'], ['历史归属群', '新群'])
        store.mutate('sources', 'new_group', lambda record: record.update(enabled=False))
        kept = tasks.update_settings(task['id'], TaskSettingsUpdate(expected_version=updated['version'],
            group_source_ids=['old_group', 'new_group'], **request), LOGIN)
        self.assertEqual(kept['rules']['group_names'], ['历史归属群', '新群'])
        for identifiers in (['unknown_group'], ['new_group']):
            with self.assertRaises(HTTPException) as caught:
                tasks.create_task(TaskRules(group_source_ids=identifiers), LOGIN)
            self.assertEqual(caught.exception.status_code, 422)
        # Old clients can still clear or replace the single-group field.
        legacy_update = tasks.update_settings(task['id'], TaskSettingsUpdate(expected_version=kept['version'],
            group_source_id='', **request), LOGIN)
        self.assertEqual(legacy_update['rules']['group_source_ids'], [])

    def test_group_multiselect_creation_derives_names_and_accepts_long_display(self):
        self.simulate_group_options()
        names = ['群甲' * 70, '群乙' * 70]
        for identifier, name in zip(['group_1', 'group_2'], names):
            store.create('sources', identifier, {'id': identifier, 'name': name, 'enabled': True})
        task = tasks.create_task(TaskRules(group_source_ids=['group_1', 'group_2'],
                                         group_names=['伪造名称'], group_name='伪造合并名称'), LOGIN)
        self.assertEqual(task['rules']['group_names'], names)
        self.assertGreater(len(task['rules']['group_name']), 200)
        roundtrip = tasks.update_rules(task['id'], task['version'], TaskRules(**task['rules']), LOGIN)
        self.assertEqual(roundtrip['rules']['group_names'], names)
        from pydantic import ValidationError
        for identifiers in ([''], ['x' * 129]):
            with self.assertRaises(ValidationError):
                TaskRules(group_source_ids=identifiers)

    def test_settings_preserve_annotations_and_lock_analysis_rules(self):
        task=self.make_task(labels=('有效反馈',))
        task=tasks.override_quality(task['id'],task['feedback'][0]['id'],QualityOverride(expected_version=task['version'],label='优秀反馈',note='人工复核'),LOGIN)
        updated=tasks.update_settings(task['id'],TaskSettingsUpdate(expected_version=task['version'],name='改名',payout_date='2026-11-01',base_reward=150,excellent_reward=80,group_source_id='ops-g1'),LOGIN)
        self.assertEqual(updated['feedback'][0]['quality'],task['feedback'][0]['quality'])
        self.assertEqual(updated['feedback'][0]['manual_quality'],task['feedback'][0]['manual_quality'])
        self.assertEqual(updated['players'][0]['total'],230)
        self.assertEqual(updated['players'][0]['source_id'],'group_a')
        for key,value in [('requires_count',True),('allow_repeat',False),('announcement','改变标注依据'),('ai_detect',True)]:
            with self.assertRaises(HTTPException):
                tasks.update_rules(task['id'],updated['version'],TaskRules(**{**updated['rules'],key:value}),LOGIN)

    def test_change_id_column_preserves_annotation_and_rechecks_inputs(self):
        new_ids = ("123456789000001", "123456789000001", "123456789000002", "")
        task = self.make_task(repeat=False, requires_count=True, alternate_ids=new_ids)

        def seed_completed(current):
            current["rules"]["ai_detect"] = True
            current["ai_confirmation_complete"] = True
            current["run"] = {"id": "finished", "status": "completed", "stage": "quality", "completed_ids": []}
            for index, row in enumerate(current["feedback"]):
                row.update(ai={"ai_prob": 25, "reason": "合成检测"}, ai_complete=True,
                           ai_reviewed=True, ai_decision={"is_ai": False}, confirmed_ai=False)
                if index == 0:
                    row["corrections"].update(player_id="legacy-player-id", count=4, adv="manual-adv",
                                              candidate_key="group_a_2")
                    row["manual_quality"] = {"label": "有效反馈", "note": "人工复核"}
                    row["reviews"] = [{"kind": "quality", "note": "人工复核"}]
            tasks._refresh_checks(current)

        store.mutate("tasks", task["id"], seed_completed)
        task = store.read("tasks", task["id"])
        old_group = task["duplicate_groups"][0]
        tasks.resolve_duplicate(task["id"], DuplicateDecision(expected_version=task["version"],
                                group_id=old_group["id"], keep_response_id=task["feedback"][1]["id"]), LOGIN)
        store.mutate("tasks", task["id"], lambda current: current.update(
            roster_error="旧名单读取错误", confirmed_version=current["version"]))
        before = store.read("tasks", task["id"])
        self.assertTrue(tasks.annotation_complete(before))
        self.assertTrue(before["duplicate_decisions"])
        self.assertTrue(before["roster_snapshot"])

        fields = {key: before["rules"][key] for key in ("name", "payout_date", "base_reward", "excellent_reward")}
        view = tasks.update_settings(task["id"], TaskSettingsUpdate(expected_version=before["version"], id_col=4, **fields), LOGIN)
        current = store.read("tasks", task["id"])

        self.assertEqual(view["version"], before["version"] + 1)
        self.assertEqual(current["version"], view["version"])
        self.assertEqual(current["mapping"], {**before["mapping"], "id_col": 4})
        self.assertEqual(current["duplicate_decisions"], {})
        self.assertIsNone(current["roster_snapshot"])
        self.assertEqual(current["roster_error"], "")
        self.assertIsNone(current["confirmed_version"])
        self.assertEqual([row["player_id"] for row in view["feedback"]], list(new_ids))
        self.assertEqual(len(view["duplicate_groups"]), 1)
        group = view["duplicate_groups"][0]
        self.assertEqual(set(group["response_ids"]), {row["id"] for row in current["feedback"][:2]})
        self.assertNotEqual(group["id"], old_group["id"])
        self.assertIsNone(group["keep_response_id"])
        self.assertFalse(any(row["excluded"] or row["identity"] for row in view["feedback"]))
        self.assertIn("duplicate", {issue["kind"] for issue in view["input_issues"]})
        self.assertTrue(any(issue["kind"] == "identity" and issue["response_id"] == current["feedback"][-1]["id"]
                            for issue in view["input_issues"]))

        for row, original in zip(current["feedback"], before["feedback"], strict=True):
            for key in ("ai", "ai_complete", "ai_reviewed", "ai_decision", "confirmed_ai", "quality",
                        "quality_complete", "manual_quality", "reviews", "judgment_history", "cells"):
                self.assertEqual(row.get(key), original.get(key), key)
            self.assertEqual(row["corrections"],
                             {key: value for key, value in original["corrections"].items() if key != "player_id"})
        self.assertEqual(current["feedback"][0]["count"], 4)
        self.assertEqual(current["feedback"][0]["adv"], "manual-adv")
        self.assertTrue(current["ai_confirmation_complete"])
        self.assertEqual(current["run"], before["run"])

    def test_id_column_settings_http_validation_and_locks(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.routers import group_tasks as routes

        task = self.make_task(labels=("有效反馈",), alternate_ids=("123456789000001",))
        app = FastAPI()
        app.include_router(routes.router)
        url = f"/api/group-tasks/{task['id']}/settings"
        payload = {key: task["rules"][key] for key in ("name", "payout_date", "base_reward", "excellent_reward")}
        payload.update(expected_version=task["version"], id_col=4)

        with patch.object(routes, "_current_login", AsyncMock(return_value=LOGIN)), TestClient(app) as client:
            for bad_index in (-1, 1, 2, 3, len(task["headers"]), True, "4", None):
                with self.subTest(id_col=bad_index):
                    response = client.put(url, json={**payload, "id_col": bad_index, "name": "不应部分保存"})
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertEqual(store.read("tasks", task["id"]), task)

            for run in ({"status": "queued"}, {"status": "running"},
                        {"status": "running", "pause_requested": True}, {"status": "pausing"}, {"status": "paused"}):
                with self.subTest(run=run):
                    store.mutate("tasks", task["id"], lambda current: current.update(run=run))
                    response = client.put(url, json=payload)
                    self.assertEqual(response.status_code, 409, response.text)
                    self.assertIn("暂时不能修改", response.json()["detail"])
                    self.assertEqual(store.read("tasks", task["id"])["mapping"]["id_col"], 0)

            store.mutate("tasks", task["id"], lambda current: current.update(run=None))
            batch = {"status": "pending", "task_versions": {task["id"]: {"version": task["version"]}}}
            store.create("ledger", "payouts", {"batches": {"batch_test": batch}, "claims": {f"task:{task['id']}": "batch_test"}})
            response = client.put(url, json=payload)
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()["detail"]["code"], "quality_edit_locked")
            self.assertIn("未作废的奖励批次", response.json()["detail"]["message"])
            self.assertEqual(store.read("tasks", task["id"]), task)

            store.mutate("ledger", "payouts", lambda ledger: ledger["batches"]["batch_test"].update(status="voided"))
            response = client.put(url, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["mapping"]["id_col"], 4)
            self.assertEqual(response.json()["version"], task["version"] + 1)
            self.assertEqual(client.put(url, json=payload).status_code, 409)

    def test_upload_is_immutable_even_before_model_runs(self):
        task=self.make_task(labels=(None,))
        with self.assertRaises(HTTPException):
            tasks.upload_feedback(task['id'],task['version'],'replacement.csv',b'playerid,answer\np1,new',LOGIN)
        self.assertEqual(store.read('tasks',task['id']),task)
        self.assertEqual(len(list((Path(self.tmp.name)/'workflow/uploads').glob('*.bin'))),1)

    def test_delete_backups_are_complete_and_access_is_revoked(self):
        task=self.make_task()
        tasks.delete_task(task['id'],task['version'],LOGIN)
        self.assertNotIn(task['id'],[item['id'] for item in tasks.list_tasks(LOGIN)])
        with self.assertRaises(HTTPException):tasks.load_task(task['id'],LOGIN)
        archive=Path(config.GROUP_WORKFLOW_DATA_DIR)/'deleted_tasks'/f"{task['id']}-v{task['version']}"
        import json
        self.assertEqual(json.loads((archive/'task.json').read_text(encoding='utf-8')),task)
        self.assertEqual((archive/f"{task['uploads'][0]['id']}.bin").read_bytes(),store.read_blob(task['uploads'][0]['id']))
        with self.assertRaises(HTTPException):tasks.update_rules(task['id'],task['version'],TaskRules(**task['rules']),LOGIN)

    def test_delete_refuses_other_owner_busy_stale_and_failed_backup(self):
        task=self.make_task()
        for version,login in [(1,LOGIN),(task['version'],{'email':'other@example.test'})]:
            with self.assertRaises(HTTPException):tasks.delete_task(task['id'],version,login)
        store.mutate('tasks',task['id'],lambda t:t.update(run={'status':'running'}))
        with self.assertRaises(HTTPException):tasks.delete_task(task['id'],task['version'],LOGIN)
        store.mutate('tasks',task['id'],lambda t:t.update(run=None))
        before=store.read('tasks',task['id'])
        with patch.object(store,'read_blob',return_value=b'corrupt'):
            with self.assertRaises(HTTPException):tasks.delete_task(task['id'],task['version'],LOGIN)
        self.assertEqual(store.read('tasks',task['id']),before)

    def test_settings_http_contract_rejects_extra_fields_and_deletes(self):
        import httpx
        from fastapi import FastAPI
        from app.routers import group_tasks as routes
        task=self.make_task()
        app=FastAPI();app.include_router(routes.router)
        payload={'expected_version':task['version'],'name':'API 设置','payout_date':'2026-10-20','base_reward':50,'excellent_reward':10,'group_source_id':''}
        async def check():
            with patch.object(routes,'_current_login',AsyncMock(return_value=LOGIN)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    response=await client.put(f"/api/group-tasks/{task['id']}/settings",json={**payload,'requires_count':True})
                    self.assertEqual(response.status_code,422)
                    response=await client.put(f"/api/group-tasks/{task['id']}/settings",json=payload)
                    self.assertEqual(response.status_code,200)
                    response=await client.request('DELETE',f"/api/group-tasks/{task['id']}",json={'expected_version':response.json()['version']})
                    self.assertEqual(response.status_code,200)
                    self.assertEqual((await client.get(f"/api/group-tasks/{task['id']}")).status_code,404)
        asyncio.run(check())

    def test_four_feedback_500_and_version_invalidation(self):
        task=self.make_task()
        view=tasks.confirm_task(task["id"],task["version"],LOGIN)
        player=view["players"][0]
        self.assertEqual((player["feedback_count"],player["base"],player["excellent"],player["total"]),(4,300,200,500))
        changed=tasks.update_rules(task["id"],view["version"],TaskRules(**{**task["rules"],"base_reward":150}),LOGIN)
        self.assertIsNone(changed["confirmed_version"])
        self.assertEqual(changed["players"][0]["total"],650)
        self.assertEqual(changed["feedback"][0]["quality"],task["feedback"][0]["quality"])

    def test_gate_before_ai_and_missing_not_zero(self):
        task=self.make_task(labels=(None,None,None),requires_count=True,counts=[2,"",3])
        results=[tasks.effective_result(task,row) for row in task["feedback"]]
        self.assertEqual((results[0]["label"],results[0]["base"],results[0]["source"]),("无效反馈",0,"rule"))
        self.assertIsNone(task["feedback"][1]["count"])
        self.assertIsNone(results[1]["base"])
        self.assertFalse(results[2]["complete"])
        with self.assertRaises(HTTPException):tasks.confirm_task(task["id"],task["version"],LOGIN)

    def test_duplicates_are_kept_for_audit_excluded_from_count(self):
        task=self.make_task(repeat=False)
        group=task["duplicate_groups"][0]
        self.assertTrue(tasks.readiness_issues(task))
        result=tasks.resolve_duplicate(task["id"],DuplicateDecision(expected_version=task["version"],group_id=group["id"],keep_response_id=task["feedback"][0]["id"]),LOGIN)
        self.assertEqual(len(result["feedback"]),4)
        self.assertEqual(result["summary"]["feedback_count"],1)
        self.assertEqual(result["players"][0]["total"],200)

    def test_manual_override_restore_and_audit(self):
        task=self.make_task(labels=("有效反馈",))
        rid=task["feedback"][0]["id"]
        result=tasks.override_quality(task["id"],rid,QualityOverride(expected_version=task["version"],label="优秀反馈",note="完整反馈包含可用建议"),LOGIN)
        self.assertEqual(result["players"][0]["total"],200)
        self.assertEqual(result["feedback"][0]["quality"]["overall"],"有效反馈")
        result=tasks.override_quality(task["id"],rid,QualityOverride(expected_version=result["version"],restore=True,note="复核后恢复原判断"),LOGIN)
        self.assertEqual(result["players"][0]["total"],100)
        self.assertEqual(len(result["feedback"][0]["reviews"]),2)

    def test_legacy_snapshot_requires_new_read_only_for_unconfirmed_tasks(self):
        from test_group_operations import person
        task = self.make_task(labels=("优秀反馈",))

        def legacy(current):
            current["roster_snapshot"].pop("provider")
            current["roster_snapshot"]["sources"][0]["spreadsheet"] = "historical"

        store.mutate("tasks", task["id"], legacy)
        before = store.read("tasks", task["id"])
        view = tasks.task_view(before, LOGIN)
        self.assertIn("重新读取平台名单", view["confirmation_issues"][0]["message"])
        self.assertIsNone(view["feedback"][0]["identity"])
        with self.assertRaises(HTTPException) as caught:
            tasks.confirm_task(task["id"], task["version"], LOGIN)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(store.read("tasks", task["id"]), before)
        historical = tasks.task_view({**before, "confirmed_version": task["version"]}, LOGIN)
        self.assertFalse(historical["confirmation_issues"])
        self.assertEqual(historical["feedback"][0]["identity"]["source_id"], "group_a")

        member = dict(person(), id=entry()["player_id"], groups=["g1"], groupChats={"g1": 0})
        store.mutate("operations", ops.SHARED_ID, lambda doc: doc["state"].update(players=[member]))
        refreshed = asyncio.run(tasks.refresh_roster(task["id"], task["version"], LOGIN))
        self.assertTrue(refreshed["ok"])
        confirmed = tasks.confirm_task(task["id"], refreshed["task"]["version"], LOGIN)
        self.assertEqual(confirmed["feedback"][0]["identity"]["source_id"], "ops-g1")

    def test_failed_roster_read_retains_snapshot_and_blocks_confirmation(self):
        task=self.make_task()
        with patch("app.services.roster_sources.read_roster_snapshot",AsyncMock(side_effect=HTTPException(403,"无名单权限"))):
            result=asyncio.run(tasks.refresh_roster(task["id"],task["version"],LOGIN))
        self.assertFalse(result["ok"])
        saved=store.read("tasks",task["id"])
        self.assertEqual(saved["roster_snapshot"],task["roster_snapshot"])
        self.assertFalse(tasks.readiness_issues(saved))
        self.assertTrue(tasks.readiness_issues(saved, settlement=True))

    def test_long_excel_number_rejected_but_original_text_kept(self):
        book=Workbook();sheet=book.active;sheet.append(["playerid","回答"]);sheet.append([1234567890123456789,"示例完整回答"])
        content=BytesIO();book.save(content)
        task=tasks.create_task(TaskRules(name="精度检查",payout_date="2026-10-15",base_reward=0,excellent_reward=0),LOGIN)
        task=tasks.upload_feedback(task["id"],task["version"],"precision.xlsx",content.getvalue(),LOGIN)
        self.assertIn("0",task["feedback"][0]["cell_issues"])
        self.assertEqual(store.read_blob(task["uploads"][0]["id"]),content.getvalue())

    def test_stale_version_and_busy_inputs_cannot_mutate(self):
        task=self.make_task()
        with self.assertRaises(HTTPException) as caught:tasks.update_rules(task["id"],1,TaskRules(**task["rules"]),LOGIN)
        self.assertEqual(caught.exception.status_code,409)
        store.mutate("tasks",task["id"],lambda t:t.update(run={"status":"queued"}))
        with self.assertRaises(HTTPException):tasks.update_rules(task["id"],task["version"],TaskRules(**task["rules"]),LOGIN)

    def test_ori_collision_detected_for_distinct_playerids(self):
        task=self.make_task(labels=("有效反馈","优秀反馈"),repeat=False)
        def change(t):
            t["feedback"][1]["corrections"]["player_id"]="other-player"
            second=entry("other-player");second["key"]="group_a_3"
            t["roster_snapshot"]=snapshot([entry(),second]);tasks._refresh_checks(t)
        store.mutate("tasks",task["id"],change)
        task=store.read("tasks",task["id"])
        self.assertEqual(len(task["duplicate_groups"]),1)

    def test_original_count_cannot_be_changed_in_existing_task(self):
        task=self.make_task(labels=('有效反馈',),requires_count=True)
        with self.assertRaises(HTTPException):
            tasks.correct_feedback(task['id'],task['feedback'][0]['id'],FeedbackCorrection(expected_version=task['version'],count=None,note='原始次数无法核实'),LOGIN)
        self.assertEqual(store.read('tasks',task['id']),task)

    def test_announcement_only_keeps_typed_evidenced_suggestions(self):
        from app.services import task_announcement as announcement
        import json
        original='活动甲，基础奖励100钻，优秀额外50钻。10月20日截止。'
        response={'name':{'value':'活动甲','evidence':'活动甲'},'base_reward':{'value':100,'evidence':'基础奖励100钻'},'excellent_reward':{'value':50,'evidence':'优秀额外50钻'},'requires_count':{'value':True,'evidence':'不存在的句子'},'min_count':{'value':True,'evidence':'100'},'payout_date':'2026-10-20'}
        with patch.object(announcement,'collect_chat_completion',AsyncMock(return_value=(json.dumps(response),None))),patch.object(announcement,'require_background_llm_api_key',return_value='test'),patch.object(announcement,'start_llm_usage_task',return_value=None):
            result=asyncio.run(announcement.extract_announcement(original,LOGIN))
        self.assertEqual(set(result['suggestions']),{'name','base_reward','excellent_reward'})
        self.assertIn('payout_date',result['needs_confirmation'])
