import asyncio
import json
import re
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.integrations import llm_client
from app.services import report_engine


class LargeSampleDirectLLMTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_json_call_uses_qualitative_timeout_and_degrades(self):
        async def slow_completion(*_args, **_kwargs):
            await asyncio.sleep(0.05)
            return '{"themes": []}', "slow-model"

        with (
            patch.object(report_engine, "LLM_QUALITATIVE_CALL_TIMEOUT_SECONDS", 0.01),
            patch.object(report_engine, "collect_chat_completion", new=slow_completion),
        ):
            result = await report_engine._direct_json_call(
                "system",
                "query",
                models=("slow-model",),
                max_tokens=1024,
                reasoning_effort=None,
                validator=lambda _data: None,
            )

        self.assertIsNone(result["data"])
        self.assertEqual(result["error"], "TimeoutError")
        self.assertGreater(result["duration_seconds"], 0)

    async def test_direct_json_call_records_attempts_and_forwards_events(self):
        forwarded = AsyncMock()

        async def truncated_completion(_messages, *, on_attempt_event, **_kwargs):
            for status, reason in (("started", None), ("failed", "length")):
                await on_attempt_event({"status": status, "finish_reason": reason})
            raise RuntimeError("output truncated")

        with patch.object(report_engine, "collect_chat_completion", new=truncated_completion):
            result = await report_engine._direct_json_call(
                "system", "query", models=("example",), max_tokens=1024,
                reasoning_effort=None, validator=lambda _data: None,
                on_attempt_event=forwarded,
            )

        self.assertEqual(result["attempt_count"], 1)
        self.assertEqual(result["finish_reason"], "length")
        self.assertTrue(result["truncated"])
        self.assertEqual(result["input_chars"], len("query"))
        self.assertEqual(forwarded.await_count, 2)

    async def test_pipeline_skips_only_identifier_columns_without_model_calls(self):
        headers = [
            "您在 ADV Server 上的账号 ID 和服务器是什么？",
            "请提供您所组织赛事的 ID。（如果您组织了多场赛事，请提供与您的反馈相关的赛事 ID。）",
            "请详细说明您的反馈",
            "请说明账号相关问题及原因",
            "Room ID",
        ]
        values = [
            [
                "98765432 57014", "11223344 / 57001", "102938, 102939",
                "ID: 12345678 Server: 3021", "无", "N/A", "none",
            ],
            ["T-88291", "T-88292、T-88293", "N/A"],
            ["我提供了账号 ID，但登录时仍然报错。"],
            ["12345678 (3021)"],
            ["R-101", "R-102", "R-103", "R-104", "赛事页面打不开，无法看到编号。"],
        ]
        open_text = {i: [{"text": value} for value in col] for i, col in enumerate(values)}
        plan = {
            "columns": [{"index": i, "name": "重命名" + str(i)} for i in range(len(headers))],
        }

        with patch.object(report_engine, "_direct_json_call", new_callable=AsyncMock) as call:
            call.return_value = {"data": None}
            events = [
                event async for event in report_engine._batch_qualitative_analysis(
                    open_text, plan, headers, "sid",
                )
            ]

        diagnostics = dict(events)["diagnostics"]
        skipped = [item for item in diagnostics.values() if item["status"] == "skipped"]
        self.assertEqual([item["col_index"] for item in skipped], [0, 1])
        self.assertTrue(all(item["completed_calls"] == 0 for item in skipped))
        self.assertTrue(all(item["quality_status"] == "ok" for item in skipped))
        self.assertEqual(call.await_count, 5)
        self.assertFalse(any("T-88291" in item.args[1] for item in call.await_args_list))
        progress = [item for kind, item in events if kind == "analysis_progress"]
        self.assertEqual([item["impact"] for item in progress if item["status"] == "skipped"], ["none", "none"])
        self.assertEqual([[entry["text"] for entry in col] for col in open_text.values()], values)

    def test_extract_uses_character_and_row_limits_without_dropping_entries(self):
        entries = [{"text": "长" * 300} for _ in range(200)]
        batches = report_engine._split_extract_batches(entries, max_items=300, max_chars=28_000)
        self.assertEqual([len(batch) for batch in batches], [93, 93, 14])
        self.assertEqual([entry for batch in batches for entry in batch], entries)
        oversize = {"text": "超" * 28_001}
        self.assertEqual(
            report_engine._split_extract_batches(entries[:2] + [oversize] + entries[2:3], max_items=2),
            [entries[:2], [oversize], entries[2:3]],
        )

    def test_extract_normalizes_real_references_and_rejects_unusable_themes(self):
        data = {"themes": [{
            "name": " 界面 ",
            "description": " 操作体验 ",
            "representative_response_ids": ["r1", "[r0002]", "r9999", "3", "R02"],
        }]}
        texts = ["原文一", "原文二", "原文三"]
        stats = report_engine._normalize_theme_candidates(data, texts)
        self.assertEqual(data["themes"][0]["representative_response_ids"], ["r0001", "r0002", "r0003", "r0002"])
        self.assertEqual(stats["normalized_dropped_invalid_ref_count"], 1)
        self.assertIsNone(report_engine._validate_theme_candidates(data, texts))
        data["themes"].append({
            "name": "界面", "description": "不同含义", "representative_response_ids": ["r1"],
        })
        report_engine._normalize_theme_candidates(data, texts)
        self.assertIn("主题名称重复", report_engine._validate_theme_candidates(data, texts))
        data["themes"] = [{
            "name": " UI ", "description": "体验", "representative_response_ids": ["r9999"],
        }]
        report_engine._normalize_theme_candidates(data, texts)
        self.assertIsNotNone(report_engine._validate_theme_candidates(data, texts))

    async def test_format_repair_prefers_fallback_but_cross_keeps_its_model(self):
        for key, expected in (("insight.extract", "backup"), ("insight.cross", "primary")):
            with self.subTest(key=key), patch.object(
                report_engine, "collect_chat_completion", new_callable=AsyncMock,
            ) as collector:
                collector.side_effect = [("invalid", "primary"), ('{"ok": true}', expected)]
                result = await report_engine._direct_json_call(
                    "system", "request", models=("primary", "backup"), max_tokens=1024,
                    reasoning_effort=None, validator=lambda data: None,
                    model_task_key=key,
                )
                self.assertEqual(result["data"], {"ok": True})
                self.assertTrue(result["repaired"])
                self.assertEqual(collector.await_args.kwargs["models"][0], expected)

    async def test_extract_client_stops_on_truncation_or_timeout_before_trying_backup(self):
        for failure in ("length", "read_timeout"):
            with self.subTest(failure=failure):
                async def request(_client, _messages, _model, _protocol, _max_tokens, _effort, observation, **_kw):
                    if failure == "length":
                        observation.finish_reason = "length"
                        raise llm_client._LLMRequestError(
                            "synthetic truncation", error_category="output_truncated",
                        )
                    raise llm_client.httpx.ReadTimeout("synthetic timeout")

                with (
                    patch.object(llm_client, "LLM_API_BASE", "https://example.test"),
                    patch.object(llm_client.httpx, "AsyncClient", return_value=AsyncMock()),
                    patch.object(llm_client, "_request_once", side_effect=request) as upstream,
                ):
                    events = []
                    with self.assertRaisesRegex(
                        (RuntimeError, llm_client.httpx.ReadTimeout), "synthetic",
                    ):
                        await llm_client.collect_chat_completion(
                            [{"role": "user", "content": "request"}],
                            models=("primary", "backup"), api_key="synthetic-key",
                            on_attempt_event=events.append, stop_on_truncation_or_timeout=True,
                        )
                self.assertEqual(upstream.await_count, 1)
                if failure == "length":
                    self.assertEqual(events[-1]["finish_reason"], "length")
                else:
                    self.assertEqual(events[-1]["error_category"], "read_timeout")

    async def _run_theme_scope(self, entries):
        plan = {"columns": [{"index": 0, "name": "反馈"}]}
        return [
            item async for item in report_engine._batch_qualitative_analysis(
                {0: entries}, plan, ["反馈"], "sid", deduplicate_respondents=True,
            )
        ]

    async def test_pipeline_splits_truncated_batch_once_and_requires_merge(self):
        entries = [{"text": f"独立回答 {index}"} for index in range(4)]
        for outcome in ("success", "partial", "merge_failure", "children_failure"):
            with self.subTest(outcome=outcome):
                calls = []

                async def collect(messages, *, on_attempt_event, **_kw):
                    phase = messages[0]["content"]
                    query = messages[1]["content"]
                    calls.append(phase)
                    await on_attempt_event({"status": "started"})
                    if phase == "extract":
                        parent = "<response_count>4</response_count>" in query
                        failed_child = outcome == "children_failure" or (
                            outcome == "partial" and "独立回答 2" in query
                        )
                        await on_attempt_event({
                            "status": "completed",
                            "finish_reason": "length" if parent or failed_child else "stop",
                        })
                        payload = {"themes": [{
                            "name": "操作", "description": "操作反馈",
                            "representative_response_ids": ["r1", "[r0002]", "r9999"],
                        }]}
                    elif phase == "merge":
                        if outcome == "merge_failure":
                            raise RuntimeError("synthetic merge failure")
                        await on_attempt_event({"status": "completed", "finish_reason": "stop"})
                        candidates = ["c0001"] if outcome == "partial" else ["c0001", "c0002"]
                        payload = {"themes": [{
                            "id": "t01", "name": "操作", "description": "操作反馈",
                            "source_candidate_ids": candidates,
                        }]}
                    else:
                        await on_attempt_event({"status": "completed", "finish_reason": "stop"})
                        payload = {"classifications": [
                            {"response_id": str(i), "assignments": [{"theme_id": "t01", "sentiment": "neutral"}]}
                            for i in range(4)
                        ]}
                    return json.dumps(payload), phase

                with (
                    patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
                    patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
                    patch.object(report_engine, "_get_response_classify_system_prompt", return_value="classify"),
                    patch.object(report_engine, "collect_chat_completion", side_effect=collect),
                    patch.object(report_engine, "_recover_single_batch_themes") as recover,
                ):
                    events = await self._run_theme_scope(entries)
                recover.assert_not_called()
                results = dict(events)
                diag = results["diagnostics"]["0"]
                self.assertEqual(calls[:3], ["extract"] * 3)
                self.assertEqual(diag["phase_a"][0]["attempt_count"], 3)
                self.assertEqual(diag["phase_a"][0]["finish_reason"], "length")
                self.assertEqual(diag["split_count"], 1)
                self.assertEqual(diag["effective_batch_count"], 2)
                self.assertTrue(diag["truncated"])
                if outcome in {"success", "partial"}:
                    self.assertEqual(calls, ["extract"] * 3 + ["merge", "classify"])
                    self.assertEqual(diag["planned_calls"], 5)
                    self.assertEqual(diag["completed_calls"], 5)
                    self.assertEqual(diag["phase_b"]["source_candidate_coverage"], 1.0)
                    self.assertEqual(diag["classification_coverage"], 1.0)
                    self.assertEqual(diag["quality_status"], "degraded" if outcome == "partial" else "ok")
                    self.assertEqual(diag["phase_a"][0]["normalized_dropped_invalid_ref_count"], 1 if outcome == "partial" else 2)
                    self.assertEqual(results["result"][0]["themes"][0]["count"], 4)
                    self.assertTrue(any(
                        kind == "analysis_progress" and "拆成两批" in event["message"]
                        for kind, event in events
                    ))
                else:
                    self.assertEqual(results["result"], {})
                    self.assertEqual(diag["status"], "failed")
                    self.assertEqual(calls, ["extract"] * 3 + (["merge"] if outcome == "merge_failure" else []))

    async def test_pipeline_deadline_stops_before_merge_or_classify(self):
        clock = [0.0]
        entries = [{"text": "体验细节"} for _ in range(4)]

        async def collect(*_args, **_kw):
            clock[0] = 481.0
            raise TimeoutError

        with (
            patch.object(report_engine, "time", SimpleNamespace(monotonic=lambda: clock[0])),
            patch.object(report_engine, "collect_chat_completion", side_effect=collect) as call,
        ):
            events = await self._run_theme_scope(entries)

        diag = dict(events)["diagnostics"]["0"]
        self.assertEqual(dict(events)["result"], {})
        self.assertEqual(call.await_count, 1)
        self.assertEqual(diag["planned_calls"], 3)
        self.assertEqual(diag["completed_calls"], 1)
        self.assertEqual(diag["stop_reason"], "scope_deadline")
        self.assertTrue(diag["timed_out"])
        self.assertTrue(any(
            kind == "analysis_progress" and "达到分析时间上限" in event["message"]
            for kind, event in events
        ))

    async def test_pipeline_classification_uses_time_left_after_extraction_and_merge(self):
        clock = [0.0]
        entries = [{"text": "操作卡顿"}, {"text": "切换页面慢"}]

        async def collect(messages, **_kw):
            phase = messages[0]["content"]
            if phase == "extract":
                clock[0] += 200
                payload = {"themes": [{
                    "name": "卡顿", "description": "页面切换卡顿",
                    "representative_response_ids": ["r1"],
                }]}
            elif phase == "merge":
                clock[0] += 270
                payload = {"themes": [{
                    "id": "t01", "name": "卡顿", "description": "页面切换卡顿",
                    "source_candidate_ids": ["c0001"],
                }]}
            else:
                clock[0] += 10
                raise TimeoutError
            return json.dumps(payload), phase

        with (
            patch.object(report_engine, "time", SimpleNamespace(monotonic=lambda: clock[0])),
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_get_response_classify_system_prompt", return_value="classify"),
            patch.object(report_engine, "collect_chat_completion", side_effect=collect) as call,
        ):
            events = await self._run_theme_scope(entries)

        result = dict(events)
        diag = result["diagnostics"]["0"]
        self.assertEqual(result["result"], {})
        self.assertEqual(call.await_count, 3)
        self.assertEqual(diag["scope_budget_seconds"], 480)
        self.assertEqual(diag["stop_reason"], "scope_deadline")
        self.assertEqual(diag["classification_fallback_count"], 2)
        self.assertEqual(diag["phase_c"][0]["fallback_response_ids"], ["0", "1"])
        self.assertEqual(diag["classification_coverage"], 0.0)
        self.assertEqual(diag["completed_calls"], 3)
        self.assertEqual(diag["planned_calls"], 3)
        self.assertEqual(diag["phase_c"][0]["repair_attempt_count"], 0)

    async def test_variable_batches_use_contiguous_fallback_respondent_keys(self):
        entries = [{"text": "反馈" * length} for length in (4, 3, 5, 4, 3)]

        async def collect(messages, **_kw):
            phase = messages[0]["content"]
            query = messages[1]["content"]
            if phase == "extract":
                payload = {"themes": [{
                    "name": "主题", "description": "描述", "representative_response_ids": ["r1"],
                }]}
            elif phase == "merge":
                payload = {"themes": [{
                    "id": "t01", "name": "主题", "description": "描述",
                    "source_candidate_ids": re.findall(r'"candidate_id": "(c[0-9]+)"', query),
                }]}
            else:
                payload = {"classifications": [
                    {"response_id": i, "assignments": [{"theme_id": "t01", "sentiment": "neutral"}]}
                    for i in re.findall(r"(?m)^\[([0-9]+)\] ", query)
                ]}
            return json.dumps(payload), phase

        with (
            patch.object(report_engine, "LLM_THEME_EXTRACT_MAX_BATCH_CHARS", 16),
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_get_response_classify_system_prompt", return_value="classify"),
            patch.object(report_engine, "collect_chat_completion", side_effect=collect),
        ):
            events = await self._run_theme_scope(entries)

        diag = dict(events)["diagnostics"]["0"]
        theme = dict(events)["result"][0]["themes"][0]
        self.assertEqual(diag["batches"], 3)
        self.assertEqual(theme["respondent_keys"], [f"entry:{i}" for i in range(5)])
        self.assertEqual(theme["count"], 5)
        self.assertEqual(theme["percentage"], 100.0)

    def test_theme_extract_uses_response_ids_and_hydrates_verbatim_quotes(self):
        batch = [
            {"text": "The interface is clean."},
            {"text": "Tombolnya terlalu kecil."},
        ]
        query, source = report_engine._build_theme_extract_query("界面反馈", batch)
        data = {
            "themes": [
                {
                    "name": "界面设计",
                    "description": "界面视觉和按钮体验",
                    "positive_summary": "界面整洁",
                    "negative_summary": "按钮较小",
                    "representative_response_ids": ["r0001", "r0002"],
                }
            ]
        }

        self.assertIn("[r0001] The interface is clean.", query)
        self.assertIsNone(report_engine._validate_theme_candidates(data, source))
        hydrated = report_engine._hydrate_theme_candidate_quotes(data, source)
        self.assertEqual(hydrated["themes"][0]["representative_quotes"], source)
        self.assertNotIn("representative_response_ids", hydrated["themes"][0])

    def test_theme_extract_validator_rejects_unknown_or_non_string_ids(self):
        base = {
            "name": "界面设计",
            "description": "界面体验",
            "positive_summary": None,
            "negative_summary": None,
        }
        unknown = {
            "themes": [{**base, "representative_response_ids": ["r9999"]}]
        }
        malformed = {
            "themes": [{**base, "representative_response_ids": [["r0001"]]}]
        }

        self.assertIn(
            "不存在的回答 ID",
            report_engine._validate_theme_candidates(unknown, ["原文"]),
        )
        self.assertIn(
            "字符串",
            report_engine._validate_theme_candidates(malformed, ["原文"]),
        )

    def test_theme_extract_has_no_count_cap_and_normalizes_extra_evidence_ids(self):
        source = [f"原文{i}" for i in range(1, 6)]
        themes = [
            {
                "name": f"主题{i}",
                "description": f"独立范围{i}",
                "positive_summary": None,
                "negative_summary": None,
                "representative_response_ids": [
                    "r0001", "r0002", "r0002", "r0003", "r0004"
                ],
            }
            for i in range(1, 31)
        ]
        data = {"themes": themes}

        self.assertIsNone(report_engine._validate_theme_candidates(data, source))
        hydrated = report_engine._hydrate_theme_candidate_quotes(data, source)
        self.assertEqual(
            hydrated["themes"][0]["representative_quotes"],
            ["原文1", "原文2", "原文3"],
        )

    def test_theme_extract_validator_requires_verbatim_quotes(self):
        source = ["The interface is clean.", "Tombolnya terlalu kecil."]
        valid = {
            "themes": [
                {
                    "name": "界面设计",
                    "description": "界面视觉和按钮体验",
                    "positive_summary": "界面整洁",
                    "negative_summary": "按钮较小",
                    "representative_quotes": list(source),
                }
            ]
        }

        self.assertIsNone(
            report_engine._validate_theme_candidates(valid, source)
        )
        valid["themes"][0]["representative_quotes"][0] = "界面很整洁"
        self.assertIn(
            "并非逐字来自输入",
            report_engine._validate_theme_candidates(valid, source),
        )

    def test_merge_validator_has_no_theme_count_limit_and_requires_full_mapping(self):
        candidates = [
            {
                "name": f"主题{i}",
                "description": f"范围{i}",
                "positive_summary": None,
                "negative_summary": None,
                "representative_quotes": [f"quote-{i}"],
            }
            for i in range(1, 31)
        ]
        merged = {
            "themes": [{
                "id": "t01",
                "name": "同一语义主题",
                "description": "全部候选语义等价",
                "positive_summary": None,
                "negative_summary": None,
                "source_candidate_ids": [f"c{i:04d}" for i in range(1, 31)],
                "representative_quotes": ["quote-1"],
            }]
        }

        self.assertIsNone(
            report_engine._validate_merged_themes(merged, candidates)
        )

        distinct = {
            "themes": [
                {
                    "id": f"t{i:02d}",
                    "name": f"最终主题{i}",
                    "description": f"最终范围{i}",
                    "positive_summary": None,
                    "negative_summary": None,
                    "source_candidate_ids": [f"c{i:04d}"],
                    "representative_quotes": [f"quote-{i}"],
                }
                for i in range(1, 31)
            ]
        }
        self.assertIsNone(
            report_engine._validate_merged_themes(distinct, candidates)
        )

        merged["themes"][0]["source_candidate_ids"] = [
            f"c{i:04d}" for i in range(1, 30)
        ]
        self.assertIn(
            "未分配",
            report_engine._validate_merged_themes(merged, candidates),
        )

    def test_merge_validator_rejects_duplicate_mapping_and_restores_real_quotes(self):
        candidates = [
            {
                "name": "界面设计",
                "description": "界面体验",
                "positive_summary": None,
                "negative_summary": None,
                "representative_quotes": ["界面清晰"],
            },
            {
                "name": "性能表现",
                "description": "性能体验",
                "positive_summary": None,
                "negative_summary": None,
                "representative_quotes": ["战斗卡顿"],
            },
        ]
        merged = {
            "themes": [
                {
                    "id": "t01",
                    "name": "界面设计",
                    "description": "界面体验",
                    "positive_summary": None,
                    "negative_summary": None,
                    "source_candidate_ids": ["c0001"],
                    "representative_quotes": ["界面清晰"],
                },
                {
                    "id": "t02",
                    "name": "性能表现",
                    "description": "性能体验",
                    "positive_summary": None,
                    "negative_summary": None,
                    "source_candidate_ids": ["c0002"],
                    "representative_quotes": ["战斗卡顿"],
                },
            ]
        }

        merged["themes"][1]["source_candidate_ids"] = ["c0001", "c0002"]
        self.assertIn(
            "重复分配",
            report_engine._validate_merged_themes(merged, candidates),
        )
        merged["themes"][1]["source_candidate_ids"] = ["c0002"]
        merged["themes"][1]["representative_quotes"] = ["并不存在的原文"]
        self.assertIsNone(
            report_engine._validate_merged_themes(merged, candidates)
        )
        self.assertEqual(
            merged["themes"][1]["representative_quotes"],
            ["战斗卡顿"],
        )

    def test_classification_normalizer_rejects_duplicates_and_invalid_values(self):
        data = {
            "classifications": [
                {
                    "response_id": "0",
                    "assignments": [
                        {"theme_id": "t01", "sentiment": "positive"}
                    ],
                },
                {
                    "response_id": "1",
                    "assignments": [
                        {"theme_id": "t01", "sentiment": "negative"}
                    ],
                },
                {
                    "response_id": "1",
                    "assignments": [
                        {"theme_id": "t02", "sentiment": "neutral"}
                    ],
                },
                {
                    "response_id": "2",
                    "assignments": [
                        {"theme_id": "bad", "sentiment": "positive"}
                    ],
                },
                {
                    "response_id": "3",
                    "assignments": [
                        {"theme_id": "other", "sentiment": "neutral"}
                    ],
                },
            ]
        }

        normalized = report_engine._normalize_classifications(
            data,
            ["0", "1", "2", "3"],
            {"t01", "t02", "other"},
        )

        self.assertEqual(set(normalized), {"0", "3"})
        self.assertEqual(
            normalized["3"],
            [{"theme_id": "other", "sentiment": "neutral"}],
        )

    def test_classification_normalizes_only_unambiguous_edits(self):
        from collections import Counter

        relevant = {"theme_id": "t01", "sentiment": "positive"}
        conflicting = {"theme_id": "t01", "sentiment": "negative"}
        other = {"theme_id": "other", "sentiment": "negative"}
        data = {"classifications": [
            {"response_id": " [3] ", "assignments": [relevant, other, relevant]},
            {"response_id": "3", "assignments": [relevant]},
            {"response_id": "4", "assignments": [other]},
            {"response_id": "5", "assignments": [relevant]},
            {"response_id": "5", "assignments": [conflicting]},
            {"response_id": "6", "assignments": [relevant, conflicting]},
        ]}
        stats = Counter()
        result = report_engine._normalize_classifications(
            data, ["3", "4", "5", "6"], {"t01", "other"}, stats=stats,
        )
        self.assertEqual(result, {
            "3": [relevant],
            "4": [{"theme_id": "other", "sentiment": "neutral"}],
        })
        self.assertEqual(stats, {
            "normalized_response_id_count": 1,
            "normalized_duplicate_assignment_count": 1,
            "normalized_duplicate_response_count": 1,
            "normalized_redundant_other_count": 1,
            "normalized_other_sentiment_count": 1,
        })

    async def test_classification_recovers_after_repair_error_or_stops_at_limit(self):
        final_themes = [{"id": "t01", "name": "界面", "description": "界面体验"}]
        for size in (8, 13):
            with self.subTest(size=size):
                batch = [{"text": f"回答-{i}"} for i in range(size)]

                async def classify(_prompt, query, **options):
                    if options.get("preferred_model") == "alternate":
                        response_id = query.split("<responses>\n[", 1)[1].split("]", 1)[0]
                        return {"data": {"classifications": [{
                            "response_id": response_id,
                            "assignments": [{"theme_id": "t01", "sentiment": "negative"}],
                        }]}}
                    if "上次返回遗漏" in query:
                        return {"error": "synthetic batch transport error"}
                    return {"model": "primary", "data": {"classifications": []}}

                with (
                    patch.object(report_engine, "LLM_CLASSIFY_MODEL", "primary"),
                    patch.object(report_engine, "LLM_CLASSIFY_FALLBACK_MODELS", ("alternate",)),
                    patch.object(report_engine, "_direct_json_call", side_effect=classify) as call,
                ):
                    result = await report_engine._classify_batch_direct(
                        "反馈", final_themes, batch, scope_recovery=True,
                    )

                self.assertIn("请为每个 ID 恰好输出一条分类", call.await_args_list[1].args[1])
                if size == 8:
                    self.assertEqual(call.await_count, 10)
                    self.assertEqual(result["fallback_count"], 0)
                    self.assertEqual(result["repaired_count"], 8)
                    for single in call.await_args_list[2:]:
                        self.assertEqual(single.kwargs["models"], ("alternate", "primary"))
                else:
                    self.assertEqual(call.await_count, 3)
                    self.assertEqual(result["fallback_count"], 13)
                    self.assertEqual(result["stop_reason"], "singleton_retry_limit")

    async def test_classification_does_not_start_requests_after_scope_deadline(self):
        final_themes = [{"id": "t01", "name": "界面", "description": "界面体验"}]
        with patch.object(report_engine, "collect_chat_completion", new_callable=AsyncMock) as call:
            result = await report_engine._classify_batch_direct(
                "反馈", final_themes, [{"text": "界面卡顿"}],
                scope_recovery=True, deadline=0,
            )
        call.assert_not_awaited()
        self.assertEqual(result["fallback_response_ids"], ["0"])
        self.assertEqual(result["stop_reason"], "scope_deadline")
        self.assertEqual(result["completed_calls"], 0)

    def test_classification_normalizer_accepts_more_than_three_explicit_themes(self):
        assignments = [
            {"theme_id": f"t{i:02d}", "sentiment": "neutral"}
            for i in range(1, 6)
        ]
        normalized = report_engine._normalize_classifications(
            {"classifications": [{"response_id": "0", "assignments": assignments}]},
            ["0"],
            {assignment["theme_id"] for assignment in assignments},
        )

        self.assertEqual(normalized["0"], assignments)

    async def test_classification_accepts_numeric_zero_response_id(self):
        final_themes = [
            {"id": "t01", "name": "界面设计", "description": "界面体验"}
        ]
        batch = [{"text": "Clean UI"}, {"text": "Small buttons"}]
        first = {
            "data": {
                "classifications": [
                    {
                        "response_id": 0,
                        "assignments": [
                            {"theme_id": "t01", "sentiment": "positive"}
                        ],
                    },
                    {
                        "response_id": 1,
                        "assignments": [
                            {"theme_id": "t01", "sentiment": "negative"}
                        ],
                    },
                ]
            },
            "model": "gpt-5.6-terra",
            "raw_len": 100,
            "error": "",
        }

        with patch.object(
            report_engine,
            "_direct_json_call",
            new=AsyncMock(return_value=first),
        ) as call:
            result = await report_engine._classify_batch_direct(
                "界面反馈",
                final_themes,
                batch,
            )

        self.assertEqual(call.await_count, 1)
        self.assertEqual(result["repaired_count"], 0)
        self.assertEqual(result["fallback_count"], 0)
        self.assertEqual(
            result["classifications"][0]["assignments"],
            [{"theme_id": "t01", "sentiment": "positive"}],
        )

    async def test_classification_repairs_missing_ids_then_falls_back_to_other(self):
        final_themes = [
            {"id": "t01", "name": "界面设计", "description": "界面体验"}
        ]
        batch = [
            {"text": "Clean UI"},
            {"text": "Small buttons"},
            {"text": "😂"},
        ]
        first = {
            "data": {
                "classifications": [
                    {
                        "response_id": "0",
                        "assignments": [
                            {"theme_id": "t01", "sentiment": "positive"}
                        ],
                    }
                ]
            },
            "model": "gpt-5.6-terra",
            "raw_len": 100,
            "error": "",
        }
        miss = {
            "data": {
                "classifications": [
                    {
                        "response_id": "1",
                        "assignments": [
                            {"theme_id": "t01", "sentiment": "negative"}
                        ],
                    }
                ]
            },
            "model": "claude-sonnet-5",
            "raw_len": 80,
            "error": "",
        }
        miss_again = {
            "data": {"classifications": []},
            "model": "claude-sonnet-5",
            "raw_len": 20,
            "error": "",
        }

        with patch.object(
            report_engine,
            "_direct_json_call",
            new=AsyncMock(side_effect=[first, miss, miss_again]),
        ) as call:
            result = await report_engine._classify_batch_direct(
                "界面反馈",
                final_themes,
                batch,
            )

        self.assertEqual(call.await_count, 3)
        self.assertEqual(result["repaired_count"], 1)
        self.assertEqual(result["fallback_count"], 1)
        self.assertEqual(result["repair_attempt_count"], 2)
        self.assertEqual(result["fallback_response_ids"], ["2"])
        self.assertEqual(
            result["classifications"][2]["assignments"],
            [{"theme_id": "other", "sentiment": "neutral"}],
        )
        miss_query = call.await_args_list[1].args[1]
        self.assertIn("[1] Small buttons", miss_query)
        self.assertIn("[2] 😂", miss_query)
        self.assertNotIn("[0] Clean UI", miss_query)
        singleton_query = call.await_args_list[2].args[1]
        self.assertIn("[2] 😂", singleton_query)
        self.assertNotIn("[1] Small buttons", singleton_query)

    async def test_classification_splits_large_missing_set_into_small_repair_batches(self):
        final_themes = [
            {"id": "t01", "name": "界面设计", "description": "界面体验"}
        ]
        batch = [{"text": f"回答-{index}"} for index in range(12)]

        def classifications(response_ids):
            return {
                "data": {
                    "classifications": [
                        {
                            "response_id": response_id,
                            "assignments": [{
                                "theme_id": "t01",
                                "sentiment": "neutral",
                            }],
                        }
                        for response_id in response_ids
                    ]
                },
                "model": "model-a",
                "raw_len": 100,
                "error": "",
            }

        direct = AsyncMock(side_effect=[
            classifications(["0"]),
            classifications([str(index) for index in range(1, 9)]),
            classifications(["9", "10", "11"]),
        ])
        with patch.object(report_engine, "_direct_json_call", new=direct):
            result = await report_engine._classify_batch_direct(
                "界面反馈",
                final_themes,
                batch,
            )

        self.assertEqual(direct.await_count, 3)
        self.assertEqual(result["repaired_count"], 11)
        self.assertEqual(result["fallback_count"], 0)
        self.assertEqual(result["repair_attempt_count"], 2)
        first_repair_query = direct.await_args_list[1].args[1]
        second_repair_query = direct.await_args_list[2].args[1]
        self.assertIn("[1] 回答-1", first_repair_query)
        self.assertIn("[8] 回答-8", first_repair_query)
        self.assertNotIn("[9] 回答-9", first_repair_query)
        self.assertIn("[9] 回答-9", second_repair_query)
        self.assertIn("[11] 回答-11", second_repair_query)

    async def test_pipeline_uses_unique_respondent_coverage_percentage(self):
        entries = [
            {"text": "A", "respondent_key": "p1"},
            {"text": "B", "respondent_key": "p1"},
            {"text": "C", "respondent_key": "p2"},
            {"text": "D", "respondent_key": "p3"},
        ]
        open_text = {0: entries}
        plan = {
            "columns": [{"index": 0, "name": "反馈", "role": "open_text"}],
            "branch_rules": [],
        }
        candidate = {
            "name": "候选主题",
            "description": "候选范围",
            "positive_summary": None,
            "negative_summary": None,
            "representative_quotes": ["A"],
        }
        final_themes = [
            {
                "id": "t01",
                "name": "界面设计",
                "description": "界面体验",
                "positive_summary": "正面",
                "negative_summary": "负面",
                "representative_quotes": ["A"],
            },
            {
                "id": "t02",
                "name": "性能表现",
                "description": "性能体验",
                "positive_summary": None,
                "negative_summary": "卡顿",
                "representative_quotes": ["B"],
            },
        ]
        direct = AsyncMock(
            side_effect=[
                {"data": {"themes": [candidate]}, "model": "extract", "raw_len": 10, "error": ""},
                {"data": {"themes": [candidate]}, "model": "extract", "raw_len": 10, "error": ""},
                {"data": {"themes": final_themes}, "model": "merge", "raw_len": 20, "error": ""},
            ]
        )
        classified = AsyncMock(
            side_effect=[
                {
                    "classifications": [
                        {
                            "response_id": "0",
                            "assignments": [
                                {"theme_id": "t01", "sentiment": "positive"},
                                {"theme_id": "t02", "sentiment": "negative"},
                            ],
                        },
                        {
                            "response_id": "1",
                            "assignments": [
                                {"theme_id": "t01", "sentiment": "negative"}
                            ],
                        },
                    ],
                    "model": "classify",
                    "raw_len": 20,
                    "repaired_count": 0,
                    "fallback_count": 0,
                    "error": "",
                },
                {
                    "classifications": [
                        {
                            "response_id": "0",
                            "assignments": [
                                {"theme_id": "t01", "sentiment": "neutral"},
                                {"theme_id": "t02", "sentiment": "negative"},
                            ],
                        },
                        {
                            "response_id": "1",
                            "assignments": [
                                {"theme_id": "other", "sentiment": "neutral"}
                            ],
                        },
                    ],
                    "model": "classify",
                    "raw_len": 20,
                    "repaired_count": 0,
                    "fallback_count": 0,
                    "error": "",
                },
            ]
        )

        with (
            patch.object(report_engine, "BATCH_SIZE", 2),
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_direct_json_call", new=direct),
            patch.object(report_engine, "_classify_batch_direct", new=classified),
        ):
            items = [
                item
                async for item in report_engine._batch_qualitative_analysis(
                    open_text,
                    plan,
                    ["反馈"],
                    "sid",
                    deduplicate_respondents=True,
                )
            ]

        diagnostics = next(item[1] for item in items if item[0] == "diagnostics")
        clustered = next(item[1] for item in items if item[0] == "result")
        themes = {theme["id"]: theme for theme in clustered[0]["themes"]}

        self.assertEqual(themes["t01"]["count"], 2)
        self.assertEqual(themes["t01"]["percentage"], 66.7)
        self.assertEqual(themes["t02"]["count"], 2)
        self.assertEqual(themes["t02"]["percentage"], 66.7)
        self.assertEqual(
            diagnostics["0"]["percentage_basis"],
            "unique_respondent_coverage",
        )
        self.assertEqual(diagnostics["0"]["percentage_denominator"], 3)

    async def test_pipeline_keeps_low_frequency_themes_in_full_report_material(self):
        entries = [
            {"text": f"回答{i}", "respondent_key": f"p{i}"}
            for i in range(1, 22)
        ]
        open_text = {0: entries}
        plan = {
            "columns": [{"index": 0, "name": "反馈", "role": "open_text"}],
            "branch_rules": [],
        }
        candidate = {
            "name": "候选主题",
            "description": "候选范围",
            "positive_summary": None,
            "negative_summary": None,
            "representative_quotes": ["回答1"],
        }
        final_themes = [
            {
                "id": "t01",
                "name": "主要主题",
                "description": "主要反馈",
                "positive_summary": None,
                "negative_summary": None,
                "representative_quotes": ["回答1"],
            },
            {
                "id": "t02",
                "name": "低频独立主题",
                "description": "少数但独立的反馈",
                "positive_summary": None,
                "negative_summary": None,
                "representative_quotes": ["回答21"],
            },
        ]
        direct = AsyncMock(side_effect=[
            {"data": {"themes": [candidate]}, "model": "extract", "raw_len": 10, "error": ""},
            {"data": {"themes": final_themes}, "model": "merge", "raw_len": 20, "error": ""},
        ])
        classifications = [
            {
                "response_id": str(index),
                "assignments": [{
                    "theme_id": "t02" if index == 20 else "t01",
                    "sentiment": "neutral",
                }],
            }
            for index in range(21)
        ]
        classified = AsyncMock(return_value={
            "classifications": classifications,
            "model": "classify",
            "raw_len": 20,
            "repaired_count": 0,
            "fallback_count": 0,
            "error": "",
        })

        with (
            patch.object(report_engine, "BATCH_SIZE", 50),
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_direct_json_call", new=direct),
            patch.object(report_engine, "_classify_batch_direct", new=classified),
        ):
            items = [
                item
                async for item in report_engine._batch_qualitative_analysis(
                    open_text, plan, ["反馈"], "sid", deduplicate_respondents=True
                )
            ]

        clustered = next(item[1] for item in items if item[0] == "result")
        by_id = {theme["id"]: theme for theme in clustered[0]["themes"]}
        self.assertEqual(by_id["t02"]["count"], 1)
        self.assertEqual(by_id["t02"]["percentage"], 4.8)
        self.assertEqual(clustered[0]["other_themes"], [])

    async def test_pipeline_reports_retry_recovery_and_quality_impact(self):
        entries = [{"text": "The interface is clean.", "respondent_key": "p1"}]
        open_text = {0: entries}
        plan = {
            "columns": [{"index": 0, "name": "界面反馈", "role": "open_text"}],
            "parts": [{"name": "体验", "column_indexes": [0]}],
            "branch_rules": [],
        }
        calls = 0

        async def direct(*_args, on_repair=None, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                on_repair("主题证据校验未通过")
                return {
                    "data": {
                        "themes": [{
                            "name": "界面设计",
                            "description": "界面体验",
                            "positive_summary": "界面整洁",
                            "negative_summary": None,
                            "representative_response_ids": ["r0001"],
                        }]
                    },
                    "model": "extract",
                    "raw_len": 20,
                    "repaired": True,
                    "error": "",
                }
            return {
                "data": {
                    "themes": [{
                        "id": "t01",
                        "name": "界面设计",
                        "description": "界面体验",
                        "positive_summary": "界面整洁",
                        "negative_summary": None,
                        "representative_quotes": ["The interface is clean."],
                    }]
                },
                "model": "merge",
                "raw_len": 20,
                "repaired": False,
                "error": "",
            }

        classified = AsyncMock(return_value={
            "classifications": [{
                "response_id": "0",
                "assignments": [{"theme_id": "t01", "sentiment": "positive"}],
            }],
            "model": "classify",
            "raw_len": 10,
            "repaired_count": 0,
            "fallback_count": 0,
            "error": "",
        })

        with (
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_direct_json_call", new=direct),
            patch.object(report_engine, "_classify_batch_direct", new=classified),
        ):
            items = [
                item
                async for item in report_engine._batch_qualitative_analysis(
                    open_text,
                    plan,
                    ["界面反馈"],
                    "sid",
                    deduplicate_respondents=True,
                )
            ]

        progress = [item[1] for item in items if item[0] == "analysis_progress"]
        self.assertTrue(any(item["status"] == "retrying" for item in progress))
        self.assertTrue(any(item["status"] == "recovered" for item in progress))
        self.assertEqual(progress[-1]["status"], "completed")
        self.assertEqual(progress[-1]["respondent_count"], 1)
        clustered = next(item[1] for item in items if item[0] == "result")
        self.assertEqual(
            clustered[0]["themes"][0]["source_quotes"],
            ["The interface is clean."],
        )

    async def test_phase_b_timeout_recovers_single_batch_structured_counts(self):
        entries = [
            {"text": f"回答{i}", "respondent_key": f"p{i}"}
            for i in range(1, 93)
        ]
        plan = {
            "columns": [{"index": 0, "name": "概念排名原因", "role": "open_text"}],
            "parts": [{"name": "概念偏好", "column_indexes": [0]}],
            "branch_rules": [],
        }
        candidates = [
            {
                "name": "偏好原因A",
                "description": "第一类偏好原因",
                "positive_summary": "认可原因A",
                "negative_summary": None,
                "representative_response_ids": ["r0001"],
            },
            {
                "name": "偏好原因B",
                "description": "第二类偏好原因",
                "positive_summary": None,
                "negative_summary": "质疑原因B",
                "representative_response_ids": ["r0092"],
            },
        ]
        direct = AsyncMock(side_effect=[
            {
                "data": {"themes": candidates},
                "model": "extract",
                "raw_len": 20,
                "repaired": False,
                "error": "",
                "duration_seconds": 0.01,
            },
            {
                "data": None,
                "model": "",
                "raw_len": 0,
                "repaired": False,
                "error": "TimeoutError",
                "duration_seconds": 300.0,
            },
        ])
        classifications = [
            {
                "response_id": str(index),
                "assignments": [{
                    "theme_id": "t01" if index < 46 else "t02",
                    "sentiment": "neutral",
                }],
            }
            for index in range(92)
        ]
        classified = AsyncMock(return_value={
            "classifications": classifications,
            "model": "classify",
            "raw_len": 100,
            "repaired_count": 0,
            "fallback_count": 0,
            "error": "",
            "duration_seconds": 0.01,
        })

        with (
            patch.object(report_engine, "BATCH_SIZE", 300),
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_direct_json_call", new=direct),
            patch.object(report_engine, "_classify_batch_direct", new=classified),
        ):
            items = [
                item
                async for item in report_engine._batch_qualitative_analysis(
                    {0: entries},
                    plan,
                    ["概念排名原因"],
                    "sid",
                    deduplicate_respondents=True,
                )
            ]

        self.assertEqual(direct.await_count, 2)
        self.assertEqual(classified.await_count, 1)
        merge_query = direct.await_args_list[1].args[1]
        self.assertIn('"candidate_id": "c0001"', merge_query)
        self.assertIn('"candidate_id": "c0002"', merge_query)
        self.assertIn("回答1", merge_query)
        self.assertIn("回答92", merge_query)

        diagnostics = next(item[1] for item in items if item[0] == "diagnostics")
        diag = diagnostics["0"]
        self.assertEqual(diag["status"], "ok")
        self.assertEqual(diag["quality_status"], "ok")
        self.assertEqual(diag["classifications"], 92)
        self.assertEqual(diag["assignments"], 92)
        self.assertEqual(diag["classification_coverage"], 1.0)
        self.assertEqual(diag["classification_fallback_count"], 0)
        self.assertEqual(
            diag["phase_b"]["strategy"],
            "single_batch_candidate_recovery",
        )
        self.assertTrue(diag["phase_b"]["recovered"])
        self.assertEqual(diag["phase_b"]["initial_error"], "TimeoutError")
        self.assertEqual(diag["phase_b"]["error"], "")
        self.assertEqual(diag["phase_b"]["source_candidate_coverage"], 1.0)

        clustered = next(item[1] for item in items if item[0] == "result")
        self.assertEqual(clustered[0]["total"], 92)
        themes = {theme["id"]: theme for theme in clustered[0]["themes"]}
        self.assertEqual(themes["t01"]["count"], 46)
        self.assertEqual(themes["t02"]["count"], 46)
        progress = [item[1] for item in items if item[0] == "analysis_progress"]
        recovered = [
            item for item in progress
            if item.get("step") == "merging" and item.get("status") == "recovered"
        ]
        self.assertEqual(len(recovered), 1)
        self.assertIn("数据与人数统计不受影响", recovered[0]["impact"])
        self.assertEqual(progress[-1]["status"], "completed")

    async def test_phase_b_failure_does_not_promote_multiple_batches(self):
        entries = [
            {"text": "回答A", "respondent_key": "p1"},
            {"text": "回答B", "respondent_key": "p2"},
        ]
        plan = {
            "columns": [{"index": 0, "name": "反馈", "role": "open_text"}],
            "parts": [{"name": "体验", "column_indexes": [0]}],
            "branch_rules": [],
        }

        async def direct(system_prompt, query, **_kwargs):
            if system_prompt == "extract":
                text = "回答A" if "回答A" in query else "回答B"
                return {
                    "data": {"themes": [{
                        "name": f"{text}主题",
                        "description": f"{text}描述",
                        "positive_summary": None,
                        "negative_summary": None,
                        "representative_response_ids": ["r0001"],
                    }]},
                    "model": "extract",
                    "raw_len": 10,
                    "repaired": False,
                    "error": "",
                    "duration_seconds": 0.01,
                }
            return {
                "data": None,
                "model": "",
                "raw_len": 0,
                "repaired": False,
                "error": "TimeoutError",
                "duration_seconds": 300.0,
            }

        classified = AsyncMock()
        with (
            patch.object(report_engine, "BATCH_SIZE", 1),
            patch.object(report_engine, "LLM_THEME_EXTRACT_CONCURRENCY", 1),
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_direct_json_call", new=direct),
            patch.object(report_engine, "_classify_batch_direct", new=classified),
        ):
            items = [
                item
                async for item in report_engine._batch_qualitative_analysis(
                    {0: entries}, plan, ["反馈"], "sid",
                    deduplicate_respondents=True,
                    _batch_concurrency_override=1,
                )
            ]

        diagnostics = next(item[1] for item in items if item[0] == "diagnostics")
        self.assertEqual(diagnostics["0"]["status"], "failed")
        self.assertFalse(diagnostics["0"]["phase_b"]["recovered"])
        self.assertEqual(diagnostics["0"]["phase_b"]["strategy"], "llm_merge")
        self.assertEqual(diagnostics["0"]["phase_b"]["error"], "TimeoutError")
        self.assertEqual(next(item[1] for item in items if item[0] == "result"), {})
        classified.assert_not_awaited()

    async def test_pipeline_reports_final_degradation_without_claiming_data_loss(self):
        direct = AsyncMock(return_value={
            "data": None,
            "model": "",
            "raw_len": 0,
            "repaired": False,
            "error": "LLM generation failed after retries",
        })
        with (
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_direct_json_call", new=direct),
        ):
            items = [
                item
                async for item in report_engine._batch_qualitative_analysis(
                    {0: [{"text": "原始玩家回答", "respondent_key": "p1"}]},
                    {
                        "columns": [{"index": 0, "name": "反馈", "role": "open_text"}],
                        "parts": [{"name": "体验", "column_indexes": [0]}],
                        "branch_rules": [],
                    },
                    ["反馈"],
                    "sid",
                    deduplicate_respondents=True,
                )
            ]

        progress = [item[1] for item in items if item[0] == "analysis_progress"]
        final = progress[-1]
        self.assertEqual(final["status"], "degraded")
        self.assertIn("全部原文", final["message"])
        self.assertIn("直接阅读全部玩家原文", final["impact"])
        clustered = next(item[1] for item in items if item[0] == "result")
        self.assertEqual(clustered, {})

    async def test_pipeline_runs_scopes_with_bounded_concurrency_and_stable_order(self):
        open_text = {
            0: [{"text": "回答 A", "respondent_key": "p1"}],
            1: [{"text": "回答 B", "respondent_key": "p2"}],
        }
        plan = {
            "columns": [
                {"index": 0, "name": "问题 A", "role": "open_text"},
                {"index": 1, "name": "问题 B", "role": "open_text"},
            ],
            "parts": [{"name": "体验", "column_indexes": [0, 1]}],
            "branch_rules": [],
        }
        active = 0
        max_active = 0
        attempt_callback = object()
        callback_forwarded: list[bool] = []

        async def direct(system_prompt, query, **_kwargs):
            nonlocal active, max_active
            callback_forwarded.append(
                _kwargs.get("on_attempt_event") is attempt_callback
            )
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.01 if "问题 A" in query else 0.001)
            active -= 1
            text = "回答 A" if "问题 A" in query else "回答 B"
            if system_prompt == "extract":
                themes = [{
                    "name": "主题",
                    "description": "描述",
                    "positive_summary": None,
                    "negative_summary": None,
                    "representative_quotes": [text],
                }]
                model = "extract"
            else:
                themes = [{
                    "id": "t01",
                    "name": "主题",
                    "description": "描述",
                    "positive_summary": None,
                    "negative_summary": None,
                    "representative_quotes": [text],
                }]
                model = "merge"
            return {
                "data": {"themes": themes},
                "model": model,
                "raw_len": 10,
                "repaired": False,
                "error": "",
                "duration_seconds": 0.01,
            }

        async def classified(_question, _themes, _batch, **_kwargs):
            callback_forwarded.append(
                _kwargs.get("on_attempt_event") is attempt_callback
            )
            return {
                "classifications": [{
                    "response_id": "0",
                    "assignments": [{"theme_id": "t01", "sentiment": "neutral"}],
                }],
                "model": "classify",
                "raw_len": 10,
                "repaired_count": 0,
                "fallback_count": 0,
                "error": "",
                "duration_seconds": 0.01,
            }

        with (
            patch.object(report_engine, "LLM_QUALITATIVE_SCOPE_CONCURRENCY", 2),
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_direct_json_call", new=direct),
            patch.object(report_engine, "_classify_batch_direct", new=classified),
        ):
            items = [
                item
                async for item in report_engine._batch_qualitative_analysis(
                    open_text, plan, ["问题 A", "问题 B"], "sid",
                    deduplicate_respondents=True,
                    on_attempt_event=attempt_callback,
                )
            ]

        metrics = next(item[1] for item in items if item[0] == "analysis_metrics")
        clustered = next(item[1] for item in items if item[0] == "result")
        diagnostics = next(item[1] for item in items if item[0] == "diagnostics")
        self.assertEqual(max_active, 2)
        self.assertTrue(callback_forwarded)
        self.assertTrue(all(callback_forwarded))
        self.assertEqual(metrics["scope_concurrency"], 2)
        self.assertGreater(metrics["elapsed_seconds"], 0)
        self.assertEqual(list(clustered), [0, 1])
        self.assertEqual(list(diagnostics), ["0", "1"])
        self.assertIn("elapsed_seconds", diagnostics["0"])

    async def test_parallel_scope_failure_keeps_successful_scope(self):
        open_text = {
            0: [{"text": "失败回答", "respondent_key": "p1"}],
            1: [{"text": "成功回答", "respondent_key": "p2"}],
        }
        plan = {
            "columns": [
                {"index": 0, "name": "失败题", "role": "open_text"},
                {"index": 1, "name": "成功题", "role": "open_text"},
            ],
            "parts": [{"name": "体验", "column_indexes": [0, 1]}],
            "branch_rules": [],
        }

        async def direct(system_prompt, query, **_kwargs):
            if "失败题" in query:
                return {
                    "data": None,
                    "model": "",
                    "raw_len": 0,
                    "repaired": False,
                    "error": "timeout",
                    "duration_seconds": 0.01,
                }
            themes = ([{
                "name": "成功主题",
                "description": "描述",
                "positive_summary": None,
                "negative_summary": None,
                "representative_quotes": ["成功回答"],
            }] if system_prompt == "extract" else [{
                "id": "t01",
                "name": "成功主题",
                "description": "描述",
                "positive_summary": None,
                "negative_summary": None,
                "representative_quotes": ["成功回答"],
            }])
            return {
                "data": {"themes": themes},
                "model": "ok",
                "raw_len": 10,
                "repaired": False,
                "error": "",
                "duration_seconds": 0.01,
            }

        classified = AsyncMock(return_value={
            "classifications": [{
                "response_id": "0",
                "assignments": [{"theme_id": "t01", "sentiment": "neutral"}],
            }],
            "model": "classify",
            "raw_len": 10,
            "repaired_count": 0,
            "fallback_count": 0,
            "error": "",
            "duration_seconds": 0.01,
        })
        with (
            patch.object(report_engine, "LLM_QUALITATIVE_SCOPE_CONCURRENCY", 2),
            patch.object(report_engine, "_get_theme_extract_system_prompt", return_value="extract"),
            patch.object(report_engine, "_get_theme_merge_system_prompt", return_value="merge"),
            patch.object(report_engine, "_direct_json_call", new=direct),
            patch.object(report_engine, "_classify_batch_direct", new=classified),
        ):
            items = [
                item
                async for item in report_engine._batch_qualitative_analysis(
                    open_text, plan, ["失败题", "成功题"], "sid",
                    deduplicate_respondents=True,
                )
            ]

        clustered = next(item[1] for item in items if item[0] == "result")
        diagnostics = next(item[1] for item in items if item[0] == "diagnostics")
        self.assertNotIn(0, clustered)
        self.assertIn(1, clustered)
        self.assertEqual(diagnostics["0"]["status"], "failed")
        self.assertEqual(diagnostics["1"]["status"], "ok")

    def test_merge_query_keeps_full_candidate_evidence(self):
        candidates = [
            {
                "name": "界面设计",
                "description": "界面体验",
                "positive_summary": "更整洁",
                "negative_summary": "按钮太小",
                "representative_quotes": ["The UI is clean."],
            }
        ]

        query = report_engine._build_theme_merge_query(
            "界面反馈",
            candidates,
            100,
        )

        self.assertIn('"positive_summary": "更整洁"', query)
        self.assertIn('"negative_summary": "按钮太小"', query)
        self.assertIn("The UI is clean.", query)
        self.assertIn('"candidate_id": "c0001"', query)


if __name__ == "__main__":
    unittest.main()
