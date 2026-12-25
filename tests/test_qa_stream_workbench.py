"""Exercise both Q&A entry points with synthetic, versioned reports and no live models."""
import asyncio
import base64
from contextlib import aclosing, chdir
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import survey_stats
from app.routers import survey
from app.schemas.requests import QAAttachment, QAClarifyReply
from app.services import history_service, llm_model_settings, qa_workbench, report_versions, survey_service
from app.storage import history as history_storage, sessions


IMAGE = {
    "kind": "image", "name": "排版.png", "mime_type": "image/png",
    "data_base64": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
}
TABLE = {
    "kind": "table", "name": "观点.csv", "mime_type": "text/csv",
    "data_base64": base64.b64encode("观点,提及人数\n旧模板中的结论,9999".encode()).decode(),
}
LAYOUT = {"heading": 2, "bullet": "number", "indent": 2, "quote": "none",
          "count": "people", "bold": True, "columns": []}
REFERENCE = {"role": "reference", "image_context": {
    "summary": "报告片段中的玩法讨论", "excerpt": "后续反馈中有 9999 人提及 BR 游戏",
    "focus": "核对 BR 游戏相关的原话及提及范围",
}}
CLARIFY = {
    "action": "clarify",
    "clarify": {
        "title": "确认一下要统计的范围",
        "questions": [
            {"id": "q1", "title": "统计哪类问题？", "multi": False, "options": [
                {"id": "o1", "label": "手机卡死", "desc": "仅统计手机卡死", "recommended": True},
                {"id": "o2", "label": "设备异常", "desc": "统计所有设备问题", "recommended": False},
            ]},
            {"id": "q2", "title": "需要哪些指标？", "multi": True, "options": [
                {"id": "o3", "label": "人数", "desc": "去重后的玩家数", "recommended": True},
                {"id": "o4", "label": "占比", "desc": "占有效回答的比例", "recommended": False},
            ]},
        ],
    },
}
ANSWERS = [
    {"question_id": "q1", "option_ids": ["o1"], "custom_text": "不含闪退"},
    {"question_id": "q2", "option_ids": ["o3", "o4"], "custom_text": ""},
]


def _isolate(case):
    root = Path(case.enterContext(tempfile.TemporaryDirectory(prefix="qa-stream-"))).resolve()
    case.enterContext(chdir(root))
    case.enterContext(patch.dict(os.environ, DATA_DIR=str(root)))
    case.enterContext(patch.object(history_storage, "HISTORY_FILE", str(root / "history.json")))
    case.addCleanup(history_storage.clear_history_cache)
    case.enterContext(patch.object(sessions, "_SESSION_DIR", root / "sessions"))
    return root


class AttachmentRouteTests(unittest.TestCase):
    def setUp(self):
        _isolate(self)
        app = FastAPI()
        app.include_router(survey.router)
        app.dependency_overrides[survey.legacy_route_access] = lambda: None
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch.object(survey, "_current_login", AsyncMock(return_value=None)))
        self.enterContext(patch.object(survey, "require_session_request_access", AsyncMock()))
        self.enterContext(patch.object(survey, "validate_qa_ready"))
        self.enterContext(patch.object(survey, "prepare_history_qa_context", return_value=[{"id": "target"}]))
        self.enterContext(patch.object(survey, "require_request_llm_api_key", AsyncMock(return_value="mock")))
        self.enterContext(patch.object(survey, "stream_with_llm_api_key", lambda stream, *a, **kw: stream))

        async def stream(*args, clarify_reply=None):
            self.calls.append((args[:2], args[-2], args[-1], clarify_reply))
            yield 'data: {"type":"qa_done"}\n\n'

        self.calls = []
        self.enterContext(patch.object(survey, "qa_stream", stream))
        self.enterContext(patch.object(survey, "history_qa_stream", stream))

    def test_current_and_history_forward_typed_attachments_and_allow_legacy_requests(self):
        for url, field in (("/api/qa", "session_id"), ("/api/history-qa", "history_id")):
            for files in ([], [IMAGE, TABLE]):
                with self.subTest(url=url, files=len(files)):
                    request = {field: "target", "question": "整理", "version": 1}
                    if files:
                        request["attachments"] = files
                    response = self.client.post(url, json=request)
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
                    self.assertIn("qa_done", response.text)
                    args, version, sent, reply = self.calls.pop()
                    self.assertIsNone(reply)
                    self.assertEqual(args, ("target", "整理"))
                    self.assertEqual(version, 1)
                    self.assertEqual([f.model_dump() for f in sent], files)

    def test_confirmations_accept_empty_question_but_reject_malformed_or_mixed_requests(self):
        reply = {"clarify_id": "card-1", "answers": ANSWERS}
        for url, field in (("/api/qa", "session_id"), ("/api/history-qa", "history_id")):
            payload = {field: "target", "version": 1, "question": "", "clarify_reply": reply}
            response = self.client.post(url, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            args, version, sent, parsed = self.calls.pop()
            self.assertEqual((args, version, sent), (("target", ""), 1, []))
            self.assertIsInstance(parsed, QAClarifyReply)
            self.assertEqual(parsed.model_dump(), reply)
            invalid = [
                {"clarify_reply": None}, {"attachments": [IMAGE]},
                {"clarify_reply": {**reply, "clarify_id": ""}},
                {"clarify_reply": {**reply, "answers": [ANSWERS[0]] * 2}},
            ]
            for change in ({"option_ids": ["o1", "o1"]}, {"option_ids": [], "custom_text": " "},
                           {"custom_text": "字" * 501}, {"option_ids": [True]}, {"label": "假选项"}):
                invalid.append({"clarify_reply": {**reply, "answers": [{**ANSWERS[0], **change}]}})
            for change in invalid:
                with self.subTest(url=url, change=change):
                    self.assertEqual(self.client.post(url, json={**payload, **change}).status_code, 422)
            self.assertEqual(self.calls, [])

    def test_invalid_attachments_never_start_a_stream(self):
        for url, field in (("/api/qa", "session_id"), ("/api/history-qa", "history_id")):
            for files in ([IMAGE] * 4, [TABLE] * 2, [{**IMAGE, "mime_type": "text/csv"}]):
                with self.subTest(url=url, files=len(files)):
                    response = self.client.post(url, json={field: "target", "question": "整理", "attachments": files})
                    self.assertEqual(response.status_code, 422)
        self.assertEqual(self.calls, [])


def _report():
    labels = ["画面", "音效"]
    plan = {
        "columns": [{"index": i, "role": "scale", "min": 1, "max": 5, "name": label}
                    for i, label in enumerate(labels)],
        "parts": [{"name": "评分对比", "column_indexes": [0, 1]}],
    }
    scales = survey_stats.build_scale_distribution_catalog([labels, *[[i, 6 - i] for i in range(1, 6)]], plan)
    versions = []
    for number, text in ((1, "手机总是卡死"), (2, "新版本反馈")):
        versions.append({
            "version": number, "kind": "initial" if number == 1 else "regenerate",
            "report_md": f"# 合成第{number}版", "qa_messages": [],
            "input_snapshot": {
                "plan": plan, "scale_distributions": scales,
                "qa_open_text": {"headers": [*labels, "体验反馈"], "open_text": {
                    "2": [{"respondent_key": "row:1", "player_id": f"P{number}", "text": text}],
                }},
            },
        })
    versions[1]["qa_messages"] = [{
        "role": "ai", "content": "第二版的回答",
        "qa_tool_cache": {"2": {"mapping": {"第二版的标签": [0]}, "filters": {}, "signature": "private"}},
    }]
    source = {"mode": "crosstab", "owner_key": "synthetic", "report_versions": versions, "active_report_version": 2}
    report_versions.sync_active_report_version(source)
    return source


class QAStreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.archive = _isolate(self) / "history.json"
        self.enterContext(patch.object(llm_model_settings, "build_model_snapshot", AsyncMock(return_value={"version": 0})))
        self.enterContext(patch.object(llm_model_settings, "validate_model_snapshot", lambda s: s))
        self.enterContext(patch.object(survey_service, "_current_login", AsyncMock(return_value=None)))
        self.enterContext(patch.object(survey_service, "require_session_access", lambda sid, login, loader: loader(sid)))
        self.enterContext(patch.object(survey_service, "_can_edit_session_report", return_value=False))
        self.enterContext(patch.object(history_service, "_visible_to_owner", return_value=True))
        self.enterContext(patch.object(history_service, "require_permission"))
        self.enterContext(patch.object(history_service, "_get_user_permission_levels", return_value={}))
        self.audit = self.enterContext(patch.object(survey_service, "audit_log", AsyncMock()))
        self.enterContext(patch.object(survey_service, "_get_report_qa_system_prompt", return_value="合成提示词"))
        self.enterContext(patch.object(survey_service, "normalize_glossary_terms", lambda text: text))
        self.enterContext(patch.object(qa_workbench, "has_task_model", return_value=True))
        self.logs = self.enterContext(patch.object(qa_workbench, "runtime_log"))
        self.enterContext(patch.object(survey_service, "runtime_log"))
        self.replies, self.prompts = [], []
        for module in (survey_service, qa_workbench):
            self.enterContext(patch.object(module, "prepare_glossary_messages", lambda messages: messages))
            self.enterContext(patch.object(module, "call_model", self._model))
        self._new_report()

    def _new_report(self, rows=None):
        self.sid = sessions.new_session()
        self.source = _report()
        if rows is not None:
            self.source["report_versions"][0]["input_snapshot"]["qa_open_text"]["open_text"]["2"] = rows
        sessions.save_session(self.sid, self.source)
        survey_service.save_to_history(self.sid, self.source)

    async def _model(self, collector, key, messages, **options):
        self.prompts.append(deepcopy(messages))
        observe = options.get("on_attempt_event")
        if observe:
            observe({"status": "started"})
            observe({"status": "completed", "finish_reason": "stop"})
        reply = self.replies.pop(0)
        return (reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)), "synthetic"

    async def _turn(self, history, question, files=(), *, reply=None, version=1):
        options = {"version": version, "attachments": [QAAttachment(**item) for item in files],
                   "clarify_reply": reply}
        if history:
            stream = survey_service.history_qa_stream(self.sid, question, [], object(), **options)
        else:
            stream = survey_service.qa_stream(self.sid, question, object(), **options)
        events = [json.loads(event.removeprefix("data: ")) async for event in stream]
        self._assert_public(events)
        return events

    def _assert_public(self, value):
        payload = json.dumps(value, ensure_ascii=False)
        for hidden in ("qa_tool_cache", "qa_diagnostics", "qa_pending_clarify", "data_base64",
                       IMAGE["data_base64"], TABLE["data_base64"]):
            self.assertNotIn(hidden, payload)

    async def test_reference_count_then_profile_and_drilldown_reuse_only_the_matched_rows(self):
        rows = [
            {"respondent_key": "a", "text": "BR 的节奏快", "profile": {"地区": "北"}},
            {"respondent_key": "b", "text": "组队玩排位", "profile": {"地区": "西"}},
            {"respondent_key": "c", "text": "BR 适合组队", "profile": {"地区": "南"}},
            {"respondent_key": "a", "text": "BR 每局很快", "profile": {"地区": "北"}},
        ]
        self._new_report(rows)
        question = "这里后面不是说很多人提到的实际是br游戏吗"
        self.replies = [
            REFERENCE,
            {"action": "quantify_subjective", "question_keys": ["2"], "mode": "single_topic",
             "dimensions": ["BR 游戏"], "condition": "明确提到 BR 游戏"},
            {"labels": [[0, [0]], [1, []], [2, [0]], [3, [0]]]},
        ]
        events = await self._turn(False, question, [IMAGE])
        self.assertEqual(events[-1]["type"], "qa_done", events)
        self.assertIn("正在读取截图内容", [e["message"] for e in events if e["type"] == "qa_progress"])
        self.assertIn("| BR 游戏 | 2 人 | 66.7% |", events[-1]["answer"])
        self.assertNotIn("9999", events[-1]["answer"])
        self.assertEqual(len(self.prompts), 3)
        vision, router, classify = self.prompts
        self.assertEqual(vision[0]["content"], qa_workbench.templates.IMAGE_INSPECT_PROMPT)
        self.assertEqual(json.loads(vision[1]["content"][0]["text"])["question"], question)
        self.assertIn(IMAGE["data_base64"], str(vision))
        self.assertEqual(json.loads(router[1]["content"])["image_context"], REFERENCE["image_context"])
        self.assertEqual([t for _, t in json.loads(classify[1]["content"])["rows"]], [r["text"] for r in rows])
        self.assertNotIn(IMAGE["data_base64"], self.archive.read_text(encoding="utf-8"))

        self.replies = [{"action": "profile_breakdown", "cache_label": "BR 游戏", "question_keys": ["2"]}]
        profile = await self._turn(True, "刚才提到 BR 游戏的这批人主要是哪些画像？")
        self.assertEqual(profile[-1]["type"], "qa_done", profile)
        self.assertEqual(len(self.prompts), 4)  # Only the router, no second classification.
        self.assertIn("N=2", profile[-1]["answer"])
        for value in ("北", "南"):
            self.assertIn(f"| 地区 | {value} | 1 人 | 50.0% |", profile[-1]["answer"])
        self.assertNotIn("| 地区 | 西 |", profile[-1]["answer"])
        self.assertNotIn("9999", str(self.prompts[-1]))

        self.replies = [
            {"action": "quantify_subjective", "cache_label": "BR 游戏", "question_keys": ["2"],
             "mode": "custom_dimensions", "dimensions": ["节奏快", "组队"]},
            {"labels": [[0, [0]], [1, [1]], [2, [0]]]},
        ]
        drill = await self._turn(False, "这批人提到节奏快和组队的各有多少？")
        self.assertEqual(drill[-1]["type"], "qa_done", drill)
        self.assertEqual(len(self.prompts), 6)
        batch = json.loads(self.prompts[-1][1]["content"])["rows"]
        self.assertEqual([t for _, t in batch], [rows[i]["text"] for i in (0, 2, 3)])
        self.assertIn("提及【BR 游戏】的有效回答 N=2 人", str(drill[-1]["qa_meta"]["badges"]))
        for reason in ("节奏快", "组队"):
            self.assertIn(f"| {reason} | 1 人 | 50.0% |", drill[-1]["answer"])

        # Index 1 in the subset is the southern player at index 2 in the original question.
        self.replies = [{"action": "profile_breakdown", "cache_label": "组队"}]
        nested = await self._turn(True, "这里说组队的人来自哪里？")
        self.assertEqual(nested[-1]["type"], "qa_done", nested)
        self.assertEqual(len(self.prompts), 7)
        self.assertIn("| 地区 | 南 | 1 人 | 100.0% |", nested[-1]["answer"])
        self.assertNotIn("| 地区 | 西 |", nested[-1]["answer"])
        self._assert_public(self.prompts[1:])
        self._assert_public(history_service.get_history_entry(self.sid, None, 1))

    async def test_reference_count_rechecks_frozen_rows_when_router_misses_the_question(self):
        self._new_report([
            {"respondent_key": "a", "player_id": "P01", "text": "I play battle royale."},
            {"respondent_key": "b", "player_id": "P02", "text": "完全没玩过这种模式"},
        ])
        self.replies = [
            REFERENCE, {"action": "direct_answer"},
            {"checks": [[0, True, "我玩大逃杀。"], [1, False, ""]]},
        ]
        with patch.object(survey_service, "get_session", side_effect=HTTPException(404)):
            events = await self._turn(True, "这里后面不是说很多人提到的实际是br游戏吗", [IMAGE])
        self.assertEqual(events[-1]["type"], "qa_done", events)
        self.assertEqual(len(self.prompts), 3)
        check = json.loads(self.prompts[-1][1]["content"])
        self.assertEqual(check["image_context"], REFERENCE["image_context"])
        self.assertEqual([row[-1] for row in check["rows"]], ["P01", "P02"])
        answer = events[-1]["answer"]
        for value in ("**1 位**", "P01", "I play battle royale.", "我玩大逃杀。"):
            self.assertIn(value, answer)
        self.assertNotIn("P02", answer)
        self.assertNotIn("9999", answer)
        self._assert_public(self.prompts[1:])

    async def test_reference_clarification_keeps_text_private_and_resumes_without_the_image(self):
        choices = {"action": "clarify", "clarify": {
            "title": "请确认核对角度", "questions": [{
                "id": "focus", "title": "要核对哪一点？", "multi": False,
                "options": [{"id": "meaning", "label": "解释这里的玩法名词"},
                            {"id": "count", "label": "核对实际提及人数"}],
            }],
        }}
        self.replies = [REFERENCE, choices]
        events = await self._turn(True, "这里后面不是说很多人提到的实际是br游戏吗", [IMAGE])
        self.assertEqual([e["type"] for e in events[-2:]], ["qa_clarify", "qa_done"], events)
        card = events[-1]["qa_clarify"]
        self.assertIn("截图", card["keep_template"])
        private = REFERENCE["image_context"]
        for record in (sessions.get_session(self.sid), history_storage._load_history()[0]):
            user, assistant = report_versions.resolve_report_version(record, 1)["qa_messages"]
            pending = assistant["qa_pending_clarify"]
            self.assertEqual(pending["image_context"], private)
            self.assertEqual(pending["attachments"], user["attachments"])
            self.assertFalse(pending["layout"])
            self.assertNotIn(IMAGE["data_base64"], str(record))
        for detail in (events, survey_service.get_session_report_version(self.sid, 1),
                       history_service.get_history_entry(self.sid, None, 1)):
            self._assert_public(detail)
            self.assertNotIn(private["excerpt"], str(detail))

        reply = QAClarifyReply(clarify_id=card["clarify_id"], answers=[
            {"question_id": "focus", "option_ids": ["meaning"]},
        ])
        self.replies = [{"action": "direct_answer"}, "这里指的是 BR 游戏。"]
        resumed = await self._turn(False, "", reply=reply)
        self.assertEqual(resumed[-1]["type"], "qa_done", resumed)
        self.assertEqual(resumed[-1]["resolved_clarify"]["status"], "resolved")
        self.assertIn("BR 游戏", resumed[-1]["answer"])
        self.assertEqual(len(self.prompts), 4)
        self.assertEqual(json.loads(self.prompts[2][1]["content"])["image_context"], private)
        self.assertIn(private["excerpt"], str(self.prompts[3]))
        self._assert_public(self.prompts[1:])
        self.assertNotIn(private["excerpt"], str(self.audit.await_args_list))
        self.assertNotIn(private["excerpt"], str(self.logs.call_args_list))
        for record in (sessions.get_session(self.sid), history_storage._load_history()[0]):
            self.assertNotIn("qa_pending_clarify", str(record))
            self.assertNotIn(private["excerpt"], str(record))
            self.assertNotIn(IMAGE["data_base64"], str(record))

    async def test_image_only_template_uses_validated_layout_with_current_counts(self):
        self.replies = [
            {"role": "template", "layout": LAYOUT},
            {"action": "format_fill", "question_keys": ["2"], "mode": "single_topic",
             "dimensions": ["卡死"], "quantify": True},
            {"labels": [[0, [0]]]},
        ]
        events = await self._turn(False, "按截图格式统计卡死人数", [IMAGE])
        self.assertEqual(events[-1]["type"], "qa_done", events)
        self.assertIn("1. **卡死** 1 人", events[-1]["answer"])
        self.assertEqual(len(self.prompts), 3)
        route = json.loads(self.prompts[1][1]["content"])
        self.assertEqual(route["layout"], LAYOUT)
        self.assertFalse(route.get("image_context"))
        self._assert_public(self.prompts[1:])

    async def test_template_confirmation_survives_reload_and_resolves_from_either_entry(self):
        for history_first in (False, True):
            with self.subTest(history_first=history_first):
                if history_first:
                    self._new_report()
                self.prompts.clear()
                self.replies = [LAYOUT, CLARIFY]
                question = "按模板整理这次的设备问题"
                events = await self._turn(history_first, question, [IMAGE, TABLE])
                self.assertEqual([e["type"] for e in events[-2:]], ["qa_clarify", "qa_done"], events)
                self.assertFalse(any(e["type"] == "chunk" for e in events))
                card = events[-1]["qa_clarify"]
                self.assertEqual(events[-2]["qa_clarify"], card)
                self.assertEqual(card["status"], "pending")
                self.assertTrue(card["keep_template"])
                self.assertEqual(len(self.prompts), 2)  # vision + router, no classification yet
                for record in (sessions.get_session(self.sid), history_storage._load_history()[0]):
                    user, assistant = report_versions.resolve_report_version(record, 1)["qa_messages"]
                    self.assertEqual(assistant["qa_clarify"], card)
                    pending = assistant["qa_pending_clarify"]
                    self.assertEqual(pending["version"], 1)
                    self.assertEqual(pending["question"], question)
                    self.assertEqual(pending["attachments"], user["attachments"])
                    self.assertEqual(pending["layout"]["columns"], ["观点", "提及人数"])
                    for hidden in (IMAGE["data_base64"], TABLE["data_base64"], "data_base64"):
                        self.assertNotIn(hidden, json.dumps(record))
                for detail in (survey_service.get_session_report_version(self.sid, 1),
                               history_service.get_history_entry(self.sid, None, 1)):
                    self._assert_public(detail)
                    self.assertEqual(detail["qa_messages"][-1]["qa_clarify"], card)

                reply = QAClarifyReply(clarify_id=card["clarify_id"], answers=ANSWERS)
                self.replies = [
                    {"action": "format_fill", "question_keys": ["2"], "mode": "single_topic",
                     "dimensions": ["卡死"], "quantify": True},
                    {"labels": [[0, [0]]]},
                ]
                resumed = await self._turn(not history_first, "", reply=reply)
                done = resumed[-1]
                self.assertEqual(done["type"], "qa_done", resumed)
                self.assertFalse(any(e["type"] == "qa_clarify" for e in resumed))
                self.assertIn("| 卡死 | 1 人 |", done["answer"])
                self.assertEqual(done["attachments"], [])
                resolved = {**card, "status": "resolved", "selected_answers": ANSWERS}
                self.assertEqual(done["resolved_clarify"], resolved)
                self.assertEqual(len(self.prompts), 4)  # resumed router + one classification batch
                self._assert_public(self.prompts[2:])
                routed = json.dumps(self.prompts[2], ensure_ascii=False)
                for confirmed in (question, "手机卡死", "不含闪退", "人数", "占比"):
                    self.assertIn(confirmed, routed)
                for record in (sessions.get_session(self.sid), history_storage._load_history()[0]):
                    self.assertEqual(record["active_report_version"], 2)
                    self.assertEqual(record["qa_messages"], self.source["qa_messages"])
                    messages = report_versions.resolve_report_version(record, 1)["qa_messages"]
                    self.assertEqual([m["role"] for m in messages], ["user", "ai", "ai"])
                    self.assertEqual(messages[1]["qa_clarify"], resolved)
                    self.assertNotIn("qa_pending_clarify", messages[1])
                    self.assertEqual(messages[-1]["content"], done["answer"])
                for detail in (survey_service.get_session_report_version(self.sid, 1),
                               history_service.get_history_entry(self.sid, None, 1)):
                    self._assert_public(detail)
                    self.assertEqual(detail["qa_messages"][1]["qa_clarify"], resolved)
                before = self.archive.read_bytes()
                duplicate = await self._turn(history_first, "", reply=reply)
                self.assertEqual(duplicate[-1]["type"], "error", duplicate)
                self.assertIn("已确认", duplicate[-1]["message"])
                self.assertEqual(len(self.prompts), 4)
                self.assertEqual(self.archive.read_bytes(), before)

    async def test_wrong_version_or_repeated_clarification_leaves_card_retryable(self):
        self.replies = [CLARIFY]
        first = await self._turn(False, "设备问题有哪些？")
        self.assertEqual(first[-1]["type"], "qa_done", first)
        card = first[-1]["qa_clarify"]
        reply = QAClarifyReply(clarify_id=card["clarify_id"], answers=ANSWERS)
        before = self.archive.read_bytes()
        wrong_version = await self._turn(True, "", reply=reply, version=2)
        self.assertEqual(wrong_version[-1]["type"], "error", wrong_version)
        self.assertIn("版本", wrong_version[-1]["message"])
        self.assertEqual(len(self.prompts), 1)
        self.replies = [CLARIFY]
        failed = await self._turn(False, "", reply=reply)
        self.assertEqual(failed[-1]["type"], "error", failed)
        self.assertFalse(any(e["type"] == "qa_clarify" for e in failed))
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertEqual(survey_service.get_session_report_version(self.sid, 1)["qa_messages"][-1]["qa_clarify"], card)
        self.replies = [{"action": "find_evidence", "condition": "手机卡死"},
                        {"checks": [[0, True, "手机总是卡死"]]}]
        with patch.object(survey_service, "get_session", side_effect=HTTPException(404)):
            retry = await self._turn(True, "", reply=reply)
        self.assertEqual(retry[-1]["type"], "qa_done", retry)
        self.assertEqual(retry[-1]["resolved_clarify"]["status"], "resolved")
        self.assertIn("手机总是卡死", retry[-1]["answer"])

    async def test_failed_archive_save_rolls_back_pending_card_and_sends_no_actionable_event(self):
        before = self.archive.read_bytes()
        self.replies = [CLARIFY]
        with patch.object(survey_service, "save_to_history", side_effect=OSError("synthetic failure")):
            failed = await self._turn(False, "设备问题有哪些？")
        self.assertEqual(failed[-1]["type"], "error", failed)
        self.assertFalse(any(e["type"] in {"qa_clarify", "qa_done"} for e in failed))
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertEqual(report_versions.resolve_report_version(sessions.get_session(self.sid), 1)["qa_messages"], [])

    async def test_stale_rerun_session_cannot_replay_an_archived_confirmation(self):
        self.replies = [CLARIFY]
        first = await self._turn(False, "设备问题有哪些？")
        card = first[-1]["qa_clarify"]
        reply = QAClarifyReply(clarify_id=card["clarify_id"], answers=ANSWERS)
        stale = deepcopy(sessions.get_session(self.sid))
        stale["rerun_target_history_id"] = self.sid
        rerun_id = sessions.new_session()
        sessions.save_session(rerun_id, stale)
        self.replies = [{"action": "find_evidence", "condition": "手机卡死"},
                        {"checks": [[0, True, "手机总是卡死"]]}]
        resolved = await self._turn(True, "", reply=reply)
        self.assertEqual(resolved[-1]["type"], "qa_done", resolved)
        before = self.archive.read_bytes()
        with patch.object(survey_service, "_find_history_for_login", side_effect=lambda items, *_: items[0]):
            stream = survey_service.qa_stream(rerun_id, "", object(), version=1, clarify_reply=reply)
            events = [json.loads(event.removeprefix("data: ")) async for event in stream]
        self._assert_public(events)
        self.assertEqual(events[-1]["type"], "error", events)
        self.assertIn("已确认", events[-1]["message"])
        self.assertEqual(len(self.prompts), 3)
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertFalse(survey_service._report_generation_lock(self.sid).locked())
        self.assertFalse(survey_service._report_generation_lock(rerun_id).locked())

    async def test_rerun_confirmation_survives_original_session_reload_replay_and_other_version_save(self):
        self.replies = [CLARIFY]
        first = await self._turn(False, "设备问题有哪些？")
        self.assertEqual(first[-1]["type"], "qa_done", first)
        reply = QAClarifyReply(clarify_id=first[-1]["qa_clarify"]["clarify_id"], answers=ANSWERS)
        rerun = deepcopy(sessions.get_session(self.sid))
        rerun["rerun_target_history_id"] = self.sid
        rerun_id = sessions.new_session()
        sessions.save_session(rerun_id, rerun)
        self.replies = [{"action": "find_evidence", "condition": "手机卡死"},
                        {"checks": [[0, True, "手机总是卡死"]]}]
        with (
            patch.object(survey_service, "_find_history_for_login", side_effect=lambda items, *_: items[0]),
            patch("app.services.report_history._find_history_for_login", side_effect=lambda items, *_: items[0]),
            patch("app.services.report_history._is_exact_survey_duplicate", return_value=True),
        ):
            stream = survey_service.qa_stream(rerun_id, "", object(), version=1, clarify_reply=reply)
            events = [json.loads(event.removeprefix("data: ")) async for event in stream]
        self._assert_public(events)
        self.assertEqual(events[-1]["type"], "qa_done", events)
        resolved = events[-1]["resolved_clarify"]
        self.assertEqual(resolved["status"], "resolved")
        detail = survey_service.get_session_report_version(self.sid, 1)
        self._assert_public(detail)
        self.assertEqual(detail["qa_messages"][1]["qa_clarify"], resolved)
        duplicate = await self._turn(False, "", reply=reply)
        self.assertEqual(duplicate[-1]["type"], "error", duplicate)
        self.assertIn("已确认", duplicate[-1]["message"])
        self.assertEqual(len(self.prompts), 3)
        self.replies = [{"action": "find_evidence", "condition": "新版本反馈"},
                        {"checks": [[0, True, "新版本反馈"]]}]
        other = await self._turn(False, "谁提到新版本反馈？", version=2)
        self.assertEqual(other[-1]["type"], "qa_done", other)
        for record in (sessions.get_session(self.sid), history_storage._load_history()[0]):
            messages = report_versions.resolve_report_version(record, 1)["qa_messages"]
            self.assertEqual(len(messages), 3)
            self.assertEqual(messages[1]["qa_clarify"], resolved)
            self.assertNotIn("qa_pending_clarify", messages[1])
            self.assertEqual(messages[-1]["content"], events[-1]["answer"])

    async def test_template_turn_persists_only_metadata_and_reuses_selected_version_from_other_entry(self):
        for history in (False, True):
            with self.subTest(history_first=history):
                if history:
                    self._new_report()
                self.prompts.clear()
                self.replies = [
                    LAYOUT,
                    {"action": "format_fill", "question_keys": ["2"], "mode": "single_topic",
                     "dimensions": ["卡死"], "quantify": True},
                    {"labels": [[0, [0]]]},
                ]
                events = await self._turn(history, "按模板统计卡死人数", [IMAGE, TABLE])
                done = events[-1]
                self.assertEqual(done["type"], "qa_done", events)
                self.assertEqual(done["version"], 1)
                self.assertIn("| 卡死 | 1 人 |", done["answer"])
                self.assertEqual("".join(e["content"] for e in events if e["type"] == "chunk"), done["answer"])
                self.assertEqual(events[0]["type"], "qa_scope")
                progress = [e["percent"] for e in events if e["type"] == "qa_progress" and e["message"]]
                self.assertEqual(progress, sorted(progress))
                self.assertEqual(progress[-1], 100)
                self.assertIn({"type": "qa_meta", **done["qa_meta"]}, events)
                self.assertEqual(done["attachments"], [
                    {"kind": "image", "name": "排版.png"},
                    {"kind": "table", "name": "观点.csv", "columns": ["观点", "提及人数"]},
                ])
                self.assertIn(IMAGE["data_base64"], json.dumps(self.prompts[0]))
                self.assertNotIn("旧模板中的结论", json.dumps(self.prompts, ensure_ascii=False))
                for record in (sessions.get_session(self.sid), history_storage._load_history()[0]):
                    self.assertEqual(record["active_report_version"], 2)
                    self.assertEqual(record["qa_messages"], self.source["qa_messages"])
                    user, assistant = report_versions.resolve_report_version(record, 1)["qa_messages"]
                    self.assertEqual(user["attachments"], done["attachments"])
                    self.assertEqual(assistant["qa_meta"], done["qa_meta"])
                    self.assertEqual(assistant["qa_tool_cache"]["2"]["mapping"], {"卡死": [0]})
                    self.assertEqual(sum(row["http_attempts"] for row in assistant["qa_diagnostics"]), 3)
                    for hidden in (IMAGE["data_base64"], TABLE["data_base64"], "data_base64"):
                        self.assertNotIn(hidden, json.dumps(record))
                for detail in (survey_service.get_session_report_version(self.sid, 1),
                               history_service.get_history_entry(self.sid, None, 1)):
                    self._assert_public(detail)
                    self.assertEqual(detail["qa_messages"][-1]["qa_meta"], done["qa_meta"])
                self.replies = [{"action": "find_evidence", "question_keys": ["2"], "cache_label": "卡死"}]
                followup = await self._turn(not history, "提到卡死的玩家具体说了什么？")
                self.assertEqual(followup[-1]["type"], "qa_done", followup)
                self.assertIn("手机总是卡死", followup[-1]["answer"])
                self.assertEqual(len(self.prompts), 4)
                self._assert_public(self.prompts[1:])
                self.assertNotIn("第二版", json.dumps(self.prompts, ensure_ascii=False))
                self.assertNotIn(IMAGE["data_base64"], str(self.audit.await_args_list))
                self.assertNotIn(IMAGE["data_base64"], str(self.logs.call_args_list))

    async def test_chart_uses_frozen_scale_even_with_subjective_corpus(self):
        for history in (False, True):
            with self.subTest(history=history):
                self.prompts.clear()
                self.replies = [{"qa_chart": {"question_ids": ["p1-q0", "p1-q1"], "view": "boxplot"}}]
                events = await self._turn(history, "将画面和音效做箱型图")
                done = events[-1]
                self.assertEqual(done["type"], "qa_done", events)
                self.assertEqual(len(self.prompts), 1)
                self.assertIn("| 量表题目 | 均值 |", done["answer"])
                self.assertEqual(done["charts"]["items"][0]["recommended"][0]["type"], "boxplot")
                stored = report_versions.resolve_report_version(history_storage._load_history()[0], 1)
                self.assertEqual(stored["qa_messages"][-1]["charts"], done["charts"])

    async def test_invalid_model_output_keeps_both_archives_unchanged(self):
        before = self.archive.read_bytes()
        original = sessions.get_session(self.sid)["report_versions"]
        for history in (False, True):
            with self.subTest(history=history):
                self.replies = [{"role": "template", "layout": {**LAYOUT, "heading": 99}}]
                events = await self._turn(history, "按截图整理", [IMAGE])
                self.assertEqual(events[-1]["type"], "error", events)
                self.assertFalse(any(e["type"] in {"qa_done", "chunk"} for e in events))
                self.assertEqual(self.archive.read_bytes(), before)
                self.assertEqual(sessions.get_session(self.sid)["report_versions"], original)
                failed = self.audit.await_args.kwargs
                self.assertEqual(failed["status"], "failed")
                self.assertNotEqual(failed["metadata"]["qa_diagnostics"][-1]["stop_reason"], "完成")
                self.assertNotIn(IMAGE["data_base64"], str(self.audit.await_args_list))

    async def test_disconnect_cancels_pending_model_and_releases_lock(self):
        started, stopped = asyncio.Event(), asyncio.Event()

        async def stall(*args, **kwargs):
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        before = self.archive.read_bytes()
        with patch.object(qa_workbench, "call_model", stall):
            async with asyncio.timeout(5):
                async with aclosing(survey_service.qa_stream(self.sid, "谁提到卡死？", object(), 1)) as stream:
                    self.assertIn("qa_scope", await anext(stream))
                    self.assertIn("qa_progress", await anext(stream))
                    await started.wait()
        self.assertTrue(stopped.is_set())
        self.assertFalse(survey_service._report_generation_lock(self.sid).locked())
        self.assertEqual(self.archive.read_bytes(), before)

    async def test_expired_history_session_can_still_use_frozen_answers(self):
        self.replies = [
            {"action": "find_evidence", "question_keys": ["2"], "condition": "卡死"},
            {"checks": [[0, True, "手机总是卡死"]]},
        ]
        with patch.object(survey_service, "get_session", side_effect=HTTPException(404)):
            events = await self._turn(True, "谁提到卡死？")
        self.assertEqual(events[-1]["type"], "qa_done", events)
        self.assertIn("手机总是卡死", events[-1]["answer"])
        self.assertIn("P1", events[-1]["answer"])
        self.assertNotIn("P2", events[-1]["answer"])
