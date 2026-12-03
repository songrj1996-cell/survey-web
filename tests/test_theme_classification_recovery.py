"""Classification recovery with synthetic model responses."""
import unittest
from unittest.mock import AsyncMock, patch

from app.services import qualitative_viewpoints, report_engine


THEMES = [{"id": "t01", "name": "交互", "description": "界面操作"}]
BATCH = [{"text": f"合成回答-{index}"} for index in range(20)]


def classified(*ids):
    return {"data": {"classifications": [
        {"response_id": str(index), "assignments": [{"theme_id": "t01", "sentiment": "neutral"}]}
        for index in ids
    ]}}


class ClassificationRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_initial_upstream_failure_does_not_split_or_retry_singletons(self):
        for reason in ("rate_limited", "call_failed"):
            with self.subTest(reason=reason):
                response = {"data": None, "error": "合成请求失败", "duration_seconds": 2.5,
                            "attempt_count": 3, "stop_reason": reason}
                with patch.object(report_engine, "_direct_json_call", AsyncMock(return_value=response)) as request:
                    result = await report_engine._classify_batch_direct("反馈", THEMES, BATCH, scope_recovery=True)
                request.assert_awaited_once()
                expected_stop = "rate_limited" if reason == "rate_limited" else "upstream_batch_failed"
                self.assertEqual(result["stop_reason"], expected_stop)
                self.assertEqual(result["classifications"], [])
                self.assertEqual(result["fallback_count"], 20)
                self.assertEqual(result["attempt_count"], 3)
                self.assertEqual(result["error"], response["error"])
                self.assertEqual(result["duration_seconds"], 2.5)
                self.assertEqual(result["repair_attempt_count"], 0)

    async def test_successful_initial_call_repairs_only_missing_rows(self):
        request = AsyncMock(side_effect=[classified(*range(17)), classified(17, 18, 19)])
        with patch.object(report_engine, "_direct_json_call", request):
            result = await report_engine._classify_batch_direct("反馈", THEMES, BATCH)
        self.assertEqual(request.await_count, 2)
        self.assertNotIn("[16]", request.await_args.args[1])
        self.assertIn("[17]", request.await_args.args[1])
        self.assertEqual(result["repaired_count"], 3)
        self.assertEqual(result["fallback_count"], 0)

    async def test_rate_limit_during_repair_keeps_parsed_rows_and_halts_remaining_requests(self):
        request = AsyncMock(side_effect=[
            classified(0), {"data": None, "error": "合成限流", "stop_reason": "rate_limited"},
        ])
        with patch.object(report_engine, "_direct_json_call", request):
            result = await report_engine._classify_batch_direct("反馈", THEMES, BATCH, scope_recovery=True)
        self.assertEqual(request.await_count, 2)
        self.assertEqual(result["stop_reason"], "rate_limited")
        self.assertEqual(result["classifications"], classified(0)["data"]["classifications"])
        self.assertEqual(result["fallback_count"], 19)

    async def test_viewpoint_classification_inherits_deadline_and_discards_incomplete_counts(self):
        open_text = {
            0: [{"respondent_key": "a", "text": "按钮太多"}],
            1: [{"respondent_key": "b", "text": "入口难找"}],
        }
        clustered = {
            index: {"col_name": f"题目{index}", "all_themes": [{
                "id": "t01", "name": "理解成本", "count": 1, "source_quotes": [entries[0]["text"]],
            }]}
            for index, entries in open_text.items()
        }
        plan = {"columns": [{"index": i, "name": f"题目{i}", "role": "open_text"} for i in open_text],
                "parts": [{"name": "交互反馈", "column_indexes": [0, 1]}]}
        selection = {"data": {"status": "completed", "excluded_candidate_ids": [], "viewpoints": [{
            "id": "v01", "name": "理解成本", "description": "不同入口均有理解成本",
            "source_candidate_ids": ["c0001", "c0002"],
        }]}}
        failed = {"classifications": [], "fallback_count": 2, "stop_reason": "rate_limited"}
        with (
            patch.object(report_engine, "_direct_json_call", AsyncMock(return_value=selection)) as select,
            patch.object(report_engine, "_classify_batch_direct", AsyncMock(return_value=failed)) as classify,
        ):
            events = [event async for event in qualitative_viewpoints.build_report_viewpoint_stats(
                clustered, open_text, plan, ["题目0", "题目1"],
            )]
        self.assertEqual(classify.await_args.kwargs["deadline"], select.await_args.kwargs["deadline"])
        self.assertEqual(events[-1], ("result", []))
        diagnostics = next(data for stage, data in events if stage == "diagnostics")
        self.assertEqual(diagnostics["stop_reason"], "rate_limited")
        self.assertEqual(diagnostics["classification_fallback_count"], 2)
        self.assertIn("模型服务限流", events[-2][1]["message"])
