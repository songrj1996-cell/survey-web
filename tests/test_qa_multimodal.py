"""Synthetic QA pictures. No network or glossary storage is used."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import httpx

from app.integrations import llm_client
from app.services import glossary_service


_DATA = "RklYVFVSRQ=="
_URL = "data:image/png;base64," + _DATA


def _messages():
    return [
        {"role": "system", "content": "只提取格式"},
        {"role": "assistant", "content": "上一轮"},
        {"role": "user", "content": [
            {"type": "text", "text": "SF 模板"},
            {"type": "image_url", "image_url": {"url": _URL}},
            {"type": "text", "text": "“SF”"},
        ]},
    ]


class MultimodalProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def _collect(self, models, replies, *, messages=None):
        self.sent, self.events = [], []

        def respond(request):
            self.sent.append(json.loads(request.content))
            status, payload = replies[len(self.sent) - 1]
            return httpx.Response(status, json=payload)

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with (
            patch.object(llm_client.httpx, "AsyncClient", return_value=client),
            patch.object(llm_client, "LLM_API_BASE", "https://synthetic.invalid"),
            patch.object(llm_client, "LLM_REPORT_MAX_ATTEMPTS", 1),
            patch.object(llm_client, "_model_cooldowns", {}),
        ):
            return await llm_client.collect_chat_completion(
                messages or _messages(), models=models, api_key="mock-credential",
                on_attempt_event=self.events.append, reserve_fallback_attempts=True,
                max_http_attempts=len(models),
            )

    async def test_chat_keeps_blocks_in_order(self):
        messages = _messages()
        original = deepcopy(messages)
        result = await self._collect(["gemini-test"], [
            (200, {"choices": [{"delta": {"content": "ok"}}]}),
        ], messages=messages)
        self.assertEqual(result, ("ok", "gemini-test"))
        self.assertEqual(self.sent[0]["messages"], original)
        self.assertEqual(messages, original)
        self.assertNotIn(_DATA, json.dumps(self.events))

    async def test_messages_uses_anthropic_source(self):
        result = await self._collect(["claude-test"], [
            (200, {"type": "content_block_delta", "delta": {"text": "ok"}}),
        ])
        self.assertEqual(result, ("ok", "claude-test"))
        self.assertEqual(self.sent[0]["system"], "只提取格式")
        self.assertEqual(self.sent[0]["messages"], [
            _messages()[1],
            {"role": "user", "content": [
                {"type": "text", "text": "SF 模板"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/png", "data": _DATA,
                }},
                {"type": "text", "text": "“SF”"},
            ]},
        ])

    async def test_responses_preserves_history_and_multiple_images(self):
        messages = _messages()
        second = _URL.replace("png", "webp")
        messages[-1]["content"].append({"type": "image_url", "image_url": {"url": second}})
        result = await self._collect(["gpt-test"], [(200, {"output_text": "ok"})], messages=messages)
        self.assertEqual(result, ("ok", "gpt-test"))
        self.assertEqual(self.sent[0]["instructions"], "只提取格式")
        self.assertEqual(self.sent[0]["input"], [
            messages[1],
            {"role": "user", "content": [
                {"type": "input_text", "text": "SF 模板"},
                {"type": "input_image", "image_url": _URL},
                {"type": "input_text", "text": "“SF”"},
                {"type": "input_image", "image_url": second},
            ]},
        ])

    async def test_rejection_switches_model_and_rebuilds_protocol(self):
        result = await self._collect(["claude-test", "gpt-test"], [
            (422, {"error": "Model does not support image input", "input": _DATA}),
            (200, {"output_text": "ok"}),
        ])
        self.assertEqual(result, ("ok", "gpt-test"))
        self.assertEqual(self.events[1]["error_category"], "image_input_unsupported")
        self.assertEqual(self.events[2]["attempt_kind"], "model_fallback")
        self.assertEqual(self.sent[1]["input"][-1]["content"][1]["image_url"], _URL)
        self.assertNotIn(_DATA, json.dumps(self.events))

    async def test_all_candidates_rejected_gives_actionable_error(self):
        with self.assertRaisesRegex(llm_client.ImageInputUnsupportedError, "模型管理.*追问.*多模态") as caught:
            await self._collect(["gemini-test", "claude-test", "gpt-test"], [
                (400, {"error": "image_url is only supported by certain models", "input": _URL}),
                (422, {"error": "当前模型不支持图片输入"}),
                (400, {"error": "This is a text-only model."}),
            ])
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn(_DATA, str(caught.exception.__cause__))
        self.assertNotIn(_DATA, json.dumps(self.events))

    async def test_bad_file_and_mixed_failures_do_not_blame_model_capability(self):
        with self.assertRaises(RuntimeError) as caught:
            await self._collect(["gemini-test", "gpt-test"], [
                (422, {"error": "image input unsupported"}),
                (400, {"error": "unsupported image format", "input": _URL}),
            ])
        self.assertNotIsInstance(caught.exception, llm_client.ImageInputUnsupportedError)
        self.assertEqual(self.events[-1]["error_category"], "http_error")
        self.assertNotIn(_DATA, str(caught.exception))
        self.assertNotIn(_DATA, str(caught.exception.__cause__))

    async def test_text_only_request_preserves_existing_error_handling(self):
        with self.assertRaisesRegex(RuntimeError, "image input unsupported"):
            await self._collect(["gpt-test"], [(400, {"error": "image input unsupported"})],
                                messages=[{"role": "user", "content": "文字"}])
        self.assertEqual(self.sent[0]["input"][0]["content"], "文字")
        self.assertEqual(self.events[-1]["error_category"], "http_error")

    async def test_other_bad_parameter_does_not_trigger_vision_warning_when_request_echoed(self):
        with self.assertRaises(RuntimeError) as caught:
            await self._collect(["gemini-test"], [
                (400, {"error": "unsupported parameter: temperature", "messages": _messages()}),
            ])
        self.assertNotIsInstance(caught.exception, llm_client.ImageInputUnsupportedError)
        self.assertNotIn(_DATA, str(caught.exception))

    async def test_stream_error_does_not_expose_picture(self):
        with self.assertRaises(RuntimeError) as caught:
            await self._collect(["claude-test"], [
                (200, {"type": "error", "error": {"message": "bad request", "data": _DATA}}),
            ])
        self.assertEqual(self.events[-1]["error_category"], "upstream_stream_error")
        self.assertNotIn(_DATA, str(caught.exception.__cause__))
        self.assertNotIn(_DATA, json.dumps(self.events))


class MultimodalGlossaryTests(unittest.TestCase):
    def test_only_text_blocks_affect_glossary_and_evidence_is_preserved(self):
        matcher = glossary_service._GlossaryMatcher([
            {"ch": "影魔", "terms_by_lang": {"en": ["SF"]}},
            {"ch": "误命中", "terms_by_lang": {"en": ["png", "base64", _DATA, "image_url"]}},
        ])
        messages = _messages()
        original = deepcopy(messages)
        with patch.object(glossary_service, "_matcher", return_value=matcher):
            result = glossary_service.prepare_glossary_messages(messages)
        self.assertEqual(messages, original)
        self.assertEqual(result[2]["content"][0]["text"], "影魔 模板")
        self.assertEqual(result[2]["content"][1:], original[2]["content"][1:])
        self.assertIn("影魔", result[-1]["content"])
        self.assertNotIn("误命中", result[-1]["content"])
        self.assertNotIn(_DATA, result[-1]["content"])
