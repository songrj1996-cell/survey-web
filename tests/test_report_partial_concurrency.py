import asyncio
import unittest
from unittest.mock import patch

from app.services import report_engine
from app.services.report_partial_rerun import scope_tuples_for_keys


class PartialRerunConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_scopes_share_limit_and_emit_one_ordered_summary(self):
        names = ["已复用题", "慢题", "失败题", "快题"]
        plan = {
            "columns": [
                {"index": i, "name": name, "role": "open_text"}
                for i, name in enumerate(names)
            ],
            "parts": [{"name": name, "column_indexes": [i]} for i, name in enumerate(names)],
        }
        source = {"open_text": {
            str(i): [{"text": name + "回答", "respondent_key": "p1"}]
            for i, name in enumerate(names)
        }}
        scopes = scope_tuples_for_keys(plan, source, ["3", "2", "1"])
        fast_classified = asyncio.Event()
        active = peak = 0
        callback = object()

        async def direct(prompt, query, **kwargs):
            nonlocal active, peak
            self.assertIs(kwargs["on_attempt_event"], callback)
            self.assertNotIn("已复用题", query)
            if prompt == "extract":
                active += 1
                peak = max(peak, active)
                # The first scope waits until the third scope has used the slot
                # released by the second. Serial execution cannot pass this gate.
                if "慢题" in query:
                    await fast_classified.wait()
                else:
                    await asyncio.sleep(0)
                active -= 1
                if "失败题" in query:
                    return {"data": None, "error": "timeout", "attempt_count": 1}
            topic = "慢题" if "慢题" in query else "快题"
            theme = {"name": topic, "representative_quotes": [topic + "回答"]}
            if prompt == "merge":
                theme["id"] = "t01"
            return {"data": {"themes": [theme]}, "attempt_count": 1}

        async def classify(question, themes, batch, **kwargs):
            self.assertIs(kwargs["on_attempt_event"], callback)
            if question == "快题":
                fast_classified.set()
            return {
                "classifications": [{
                    "response_id": "0",
                    "assignments": [{"theme_id": "t01", "sentiment": "neutral"}],
                }],
                "attempt_count": 1,
            }

        with (
            patch.object(report_engine, "LLM_QUALITATIVE_SCOPE_CONCURRENCY", 2),
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_direct_json_call", new=direct),
            patch.object(report_engine, "_classify_batch_direct", new=classify),
        ):
            async with asyncio.timeout(5):
                events = [
                    event async for event in report_engine._batch_qualitative_analysis(
                        source["open_text"], plan, names, "partial-test",
                        _scopes_override=scopes, deduplicate_respondents=True,
                        on_attempt_event=callback,
                    )
                ]

        self.assertEqual(peak, 2)
        self.assertEqual(
            [kind for kind, _ in events if kind not in {"heartbeat", "analysis_progress"}],
            ["analysis_metrics", "diagnostics", "result"],
        )
        starts = {
            payload["scope_key"]: (payload["item_index"], payload["item_total"])
            for kind, payload in events
            if kind == "analysis_progress" and payload["step"] == "started"
        }
        self.assertEqual(starts, {"1": (1, 3), "2": (2, 3), "3": (3, 3)})
        metrics, diagnostics, result = (payload for _, payload in events[-3:])
        self.assertEqual(metrics["scope_count"], 3)
        self.assertEqual(metrics["scope_concurrency"], 2)
        self.assertGreaterEqual(metrics["elapsed_seconds"], 0)
        self.assertEqual(list(diagnostics), ["1", "2", "3"])
        self.assertEqual(diagnostics["2"]["status"], "failed")
        self.assertEqual(diagnostics["2"]["attempt_count"], 1)
        self.assertEqual(list(result), [1, 3])
        for key in result:
            self.assertEqual(diagnostics[str(key)]["attempt_count"], 3)
            self.assertEqual(result[key]["themes"][0]["name"], names[key])
            self.assertEqual(result[key]["count_unit"], "players")
