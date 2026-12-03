"""Rate-limit policy tests with an in-memory transport and controlled waits."""
import asyncio
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import io
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.integrations import llm_client as client
from app.services import llm_usage


class RateLimitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.multiple(
            client, LLM_API_BASE="https://fixture.invalid", LLM_REPORT_MAX_ATTEMPTS=3,
            LLM_RATE_LIMIT_BASE_DELAY_SECONDS=2.0, LLM_RATE_LIMIT_MAX_DELAY_SECONDS=20.0,
            LLM_RATE_LIMIT_SOLO_EXTRA_ATTEMPTS=2, LLM_MODEL_MAX_CONCURRENCY=2,
            _model_cooldowns={},
        ))
        self.enterContext(patch.object(client.random, "uniform", side_effect=lambda low, high: high))
        self.now = 0.0
        self.waits = []
        self.enterContext(patch.object(client, "time", SimpleNamespace(
            monotonic=lambda: self.now, perf_counter=time.perf_counter,
        )))

    async def _advance(self, seconds):
        self.waits.append(seconds)
        self.now += seconds

    def test_retry_after_seconds_date_invalid_and_cap(self):
        self.assertEqual(client._parse_retry_after(" 7 "), 7.0)
        self.assertEqual(client._parse_retry_after("580"), 20.0)
        now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        with patch.object(client, "datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            self.assertEqual(client._parse_retry_after(format_datetime(now + timedelta(seconds=12), usegmt=True)), 12)
            self.assertEqual(client._parse_retry_after(format_datetime(now - timedelta(seconds=12), usegmt=True)), 0)
        for value in (None, "", "invalid", "-2", "NaN", "inf"):
            with self.subTest(value=value):
                self.assertIsNone(client._parse_retry_after(value))

    async def test_each_protocol_reads_header_and_excludes_upstream_body(self):
        for model, protocol in (("claude-fixture", "messages"), ("responses-fixture", "responses"), ("chat-fixture", "chat")):
            with self.subTest(protocol=protocol):
                events = []
                transport = httpx.MockTransport(lambda request: httpx.Response(
                    429, headers={"Retry-After": "9"}, text="PRIVATE_UPSTREAM_BODY",
                ))
                fake_client = httpx.AsyncClient(transport=transport)
                with (
                    patch.object(client.httpx, "AsyncClient", return_value=fake_client),
                    patch.object(client, "_protocol_order", return_value=(protocol,)),
                    self.assertRaisesRegex(RuntimeError, "budget exhausted") as failure,
                ):
                    await client.collect_chat_completion(
                        [], models=(model,), api_key="fixture-key",
                        max_http_attempts=1, on_attempt_event=events.append,
                    )
                terminal = events[-1]
                self.assertEqual(terminal["retry_after_seconds"], 9)
                self.assertEqual(terminal["rate_limit_cooldown_seconds"], 9.5)
                self.assertEqual(terminal["http_status"], 429)
                self.assertEqual(terminal["error_category"], "rate_limited")
                self.assertEqual(terminal["attempt_kind"], "initial")
                self.assertGreaterEqual(terminal["elapsed_seconds"], 0)
                self.assertNotIn("PRIVATE_UPSTREAM_BODY", str(failure.exception.__cause__))
                self.assertNotIn("PRIVATE", str(events))
                self.assertEqual(len(events), 2)

    async def test_retry_wait_uses_jitter_retry_after_and_cap(self):
        events = []
        responses = [
            self._limited(),
            self._limited(retry_after=12),
            self._limited(retry_after=20),
            client._LLMResult("recovered"),
        ]
        with patch.object(client, "_request_once", AsyncMock(side_effect=responses)), \
             patch.object(client.asyncio, "sleep", self._advance):
            answer = await client.collect_chat_completion(
                [], models=("solo",), api_key="fixture", on_attempt_event=events.append,
            )
        self.assertEqual(answer, ("recovered", "solo"))
        self.assertEqual(self.waits, [2.5, 13, 20])
        retries = [e for e in events if e["status"] == "started" and e["attempt_kind"] == "retry"]
        self.assertEqual([e["rate_limit_wait_seconds"] for e in retries], self.waits)

    async def test_non_429_keeps_legacy_wait_and_attempt_count(self):
        failure = client._LLMRequestError("synthetic 503", retryable=True, status_code=503)
        request = AsyncMock(side_effect=[failure, failure, failure])
        with patch.object(client, "_request_once", request), \
             patch.object(client.asyncio, "sleep", self._advance), \
             self.assertRaisesRegex(RuntimeError, "generation failed"):
            await client.collect_chat_completion([], models=("solo",), api_key="fixture")
        self.assertEqual(request.await_count, 3)
        self.assertEqual(self.waits, [1, 2])

    async def test_primary_falls_back_after_base_attempts(self):
        events = []
        request = AsyncMock(side_effect=[self._limited()] * 3 + [client._LLMResult("backup result")])
        with patch.object(client, "_request_once", request), \
             patch.object(client.asyncio, "sleep", self._advance):
            answer = await client.collect_chat_completion(
                [], models=("primary", "backup"), api_key="fixture", on_attempt_event=events.append,
            )
        self.assertEqual(answer, ("backup result", "backup"))
        self.assertEqual(request.await_count, 4)
        self.assertEqual(self.waits, [2.5, 5.0])
        self.assertEqual(events[-2]["attempt_kind"], "model_fallback")
        self.assertNotIn("rate_limit_wait_seconds", events[-2])

    async def test_solo_retry_obeys_explicit_http_attempt_cap(self):
        request = AsyncMock(side_effect=self._limited())
        with patch.object(client, "_request_once", request), \
             patch.object(client.asyncio, "sleep", self._advance), \
             self.assertRaisesRegex(RuntimeError, "budget exhausted"):
            await client.collect_chat_completion(
                [], models=("solo",), api_key="fixture", max_http_attempts=4,
            )
        self.assertEqual(request.await_count, 4)
        self.assertEqual(self.waits, [2.5, 5.0, 10.0])

    async def test_same_model_queues_cools_down_and_does_not_block_other_models(self):
        start_first = asyncio.Event()
        release_first = asyncio.Event()
        second_waiting = asyncio.Event()
        release_cooldown = asyncio.Event()
        seen = []
        counts = {}

        async def request(_http, messages, model, *_args, **_kwargs):
            name = messages[0]["content"]
            counts[model] = counts.get(model, 0) + 1
            self.assertLessEqual(counts[model], 1)
            seen.append((name, self.now))
            try:
                if name == "first":
                    start_first.set()
                    await release_first.wait()
                    raise self._limited()
                return client._LLMResult(name)
            finally:
                counts[model] -= 1

        async def wait(seconds):
            second_waiting.set()
            await release_cooldown.wait()
            await self._advance(seconds)

        def run(name, model):
            return client.collect_chat_completion(
                [{"role": "user", "content": name}], models=(model,), api_key="fixture",
                max_http_attempts=1,
            )

        with patch.object(client, "LLM_MODEL_MAX_CONCURRENCY", 1), \
             patch.object(client, "_request_once", request), patch.object(client.asyncio, "sleep", wait):
            async with asyncio.timeout(2):
                first = asyncio.create_task(run("first", "shared"))
                await start_first.wait()
                second = asyncio.create_task(run("second", "shared"))
                try:
                    self.assertEqual(await run("other", "different"), ("other", "different"))
                    self.assertEqual(seen, [("first", 0), ("other", 0)])
                    release_first.set()
                    with self.assertRaisesRegex(RuntimeError, "budget exhausted"):
                        await first
                    await second_waiting.wait()
                    self.assertEqual(len(seen), 2)
                    release_cooldown.set()
                    self.assertEqual(await second, ("second", "shared"))
                finally:
                    for task in (first, second):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(first, second, return_exceptions=True)
        self.assertEqual(seen[-1], ("second", 2.5))

    async def test_rate_limit_attempts_persist_and_log_sanitized_waits(self):
        request = AsyncMock(side_effect=[self._limited(retry_after=4), client._LLMResult("recovered")])
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            from pathlib import Path
            from app.storage import llm_usage as storage
            path = Path(directory) / "usage.json"
            with (
                patch.object(storage, "USER_LLM_USAGE_FILE", str(path)),
                patch.object(client, "_request_once", request),
                patch.object(client.asyncio, "sleep", self._advance),
                redirect_stdout(output),
            ):
                recorder = llm_usage.LLMUsageRecorder("owner", category="survey", action="合成测试")
                await client.collect_chat_completion(
                    [], models=("solo",), api_key="fixture", model_task_key="insight.classify",
                    on_attempt_event=recorder.on_attempt_event,
                )
                payload = path.read_text(encoding="utf-8")
        for field in ("retry_after_seconds", "rate_limit_wait_seconds", "rate_limit_waited",
                      "attempt_kind", "http_status", "elapsed_seconds", "rate_limited"):
            self.assertIn(field, payload)
        self.assertNotIn("PRIVATE_UPSTREAM_BODY", payload)
        for phrase in ("HTTP 状态：429", "服务建议等待秒数：4", "限流等待已结束"):
            self.assertIn(phrase, output.getvalue())
        self.assertNotIn("PRIVATE_UPSTREAM_BODY", output.getvalue())

    @staticmethod
    def _limited(retry_after=None):
        return client._LLMRequestError(
            "PRIVATE_UPSTREAM_BODY", retryable=True, status_code=429, retry_after=retry_after,
        )
