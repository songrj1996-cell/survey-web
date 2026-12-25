"""Synthetic announcement translations: no model traffic, credentials, or data files."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Request, Response
from pydantic import ValidationError

from app.integrations import group_ops_model
from app.routers import group_operations as route
from app.schemas.group_operations import TaskCopyTranslation
from app.services import group_ops_translation as service
from app.services.group_ops_validation import validate_state


class TaskTranslationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.login = {"email": "operator@example.test", "name": "测试账号"}
        self.workspace = service.ops._key(self.login)
        self.enterContext(patch.object(service.config, "GROUP_OPS_SANDBOX", False))
        self.enterContext(patch.object(service.config, "FEISHU_LOGIN_REQUIRED", True))
        self.grants = self.enterContext(patch.object(service.ops, "_get_user_permission_levels", return_value={
            "roster": "use", "reward": "use", "annotate": "use",
        }))
        self.credential = self.enterContext(patch.object(service, "require_background_llm_api_key",
                                                        return_value="offline-placeholder"))
        self.model = self.enterContext(patch.object(group_ops_model, "collect_chat_completion"))

    def body(self, text="问卷", targets=("en", "id")):
        return TaskCopyTranslation(text=text, targets=list(targets), workspace=self.workspace)

    async def failure(self, body, code):
        with self.assertRaises(HTTPException) as exc:
            await service.translate_task_copy(body, self.login)
        self.assertEqual(exc.exception.status_code, code)
        self.assertNotIn("secret", str(exc.exception.detail))

    def test_schema_rejects_ambiguous_requests(self):
        for text, targets in [(" ", ["id"]), ("字" * 8001, ["en"]), ("公告", []),
                              ("公告", ["en", "en"]), ("公告", ["zh"])]:
            with self.assertRaises(ValidationError):
                self.body(text, targets)

    async def test_sandbox_permissions_and_workspace_precede_credentials(self):
        with patch.object(service.config, "GROUP_OPS_SANDBOX", True):
            await self.failure(self.body(), 503)
        await self.failure(self.body().model_copy(update={"workspace": "0" * 64}), 403)
        self.grants.return_value["annotate"] = "read"
        await self.failure(self.body(), 403)
        self.credential.assert_not_called()
        self.model.assert_not_called()

    async def test_missing_credentials_and_unavailable_service(self):
        self.credential.side_effect = HTTPException(428, "secret")
        await self.failure(self.body(), 428)
        self.credential.side_effect = None
        self.credential.return_value = ""
        await self.failure(self.body(), 503)
        self.model.assert_not_called()
        self.credential.return_value = "offline-placeholder"
        self.model.side_effect = TimeoutError("secret")
        await self.failure(self.body(), 504)
        self.model.side_effect = RuntimeError("secret")
        await self.failure(self.body(), 502)

    async def test_protected_values_and_language_selection(self):
        source = "## 问卷\n\n- <@123> 请在 <t:1796378400:f> 前填写 {link} https://example.test/secret"
        rendered = "\n\n- [[G0]] [[G1]] [[G2]] [[G3]]"
        self.model.return_value = (json.dumps({"en": "## Survey" + rendered, "id": "## Survei" + rendered}), "mock")
        result = await service.translate_task_copy(self.body(source), self.login)
        self.model.assert_awaited_once()
        request = self.model.await_args.args[0][1]["content"]
        self.assertEqual(self.model.await_args.kwargs["models"], (service.config.LLM_GROUP_OPS_TRANSLATION_MODEL,))
        self.assertEqual(self.model.await_args.kwargs["max_http_attempts"], 2)
        for value in ("secret", "<@123>", "1796378400", "{link}"):
            self.assertNotIn(value, request)
            for translation in result["translations"].values():
                self.assertIn(value, translation)
        self.assertTrue(result["translations"]["id"].startswith("## Survei\n\n- "))
        self.model.return_value = ('{"id":"Survei"}', "mock")
        result = await service.translate_task_copy(self.body(targets=["id"]), self.login)
        self.assertEqual(result, {"translations": {"id": "Survei"}})

    async def test_incomplete_or_invented_values_fail_closed(self):
        for output in ('not JSON secret', '{"en":"secret"}', '{"en":"Survey","id":"Survei"}',
                       '{"en":"Survey [[G0]] https://example.test/secret","id":"Survei [[G0]]"}'):
            self.model.return_value = (output, "mock")
            await self.failure(self.body("问卷 <t:123:f>"), 502)

    async def test_full_width_survey_placeholder_is_preserved(self):
        body = self.body("填写【问卷链接】或[链接]", targets=["en"])
        self.model.return_value = ('{"en":"Fill in [[G0]] or [[G1]]"}', "mock")
        result = await service.translate_task_copy(body, self.login)
        self.assertNotIn("问卷链接", self.model.await_args.args[0][1]["content"])
        self.assertEqual(result["translations"]["en"], "Fill in 【问卷链接】 or [链接]")
        self.model.return_value = ('{"en":"Fill in [[G1]] or [[G0]]"}', "mock")
        await self.failure(body, 502)

    async def test_memory_translation_is_local_opt_in_only_and_masks_links(self):
        self.enterContext(patch.object(service.config, "GROUP_OPS_SANDBOX", True))
        complete = AsyncMock(return_value='{"en":"Survey [[G0]] [[G1]]","id":"Survei [[G0]] [[G1]]"}')
        app = SimpleNamespace(state=SimpleNamespace(group_ops_translator=complete))
        host = b"127.0.0.1:8895"
        body = self.body("问卷 【问卷链接】 https://example.test/secret")

        def local(origin=b"http://"+host, peer="127.0.0.1", extra=()):
            return Request(dict(type="http", app=app, method="POST", scheme="http",
                                client=(peer, 50000), headers=[(b"host", host), (b"origin", origin), *extra]))

        for request in (local(b"http://localhost"), local(peer="192.0.2.1"),
                        local(extra=[(b"x-forwarded-host", host)]),
                        local(extra=[(b"sec-fetch-site", b"cross-site")])):
            with self.assertRaises(HTTPException) as exc:
                await service.translate_task_copy(body, self.login, request=request)
            self.assertEqual(exc.exception.status_code, 403)
        complete.assert_not_called()
        result = await service.translate_task_copy(body, self.login, request=local())
        self.assertEqual(result["translations"]["id"], "Survei 【问卷链接】 https://example.test/secret")
        complete.assert_awaited_once()
        self.assertNotIn("secret", str(complete.await_args))
        self.assertNotIn(body.workspace, str(complete.await_args))
        self.credential.assert_not_called()
        self.model.assert_not_called()

    async def test_model_availability_never_exposes_server_config_or_runs_translation(self):
        self.enterContext(patch.object(service.config, "GROUP_OPS_SANDBOX", True))
        self.enterContext(patch.object(route, "_current_login", AsyncMock(return_value=None)))
        self.enterContext(patch.object(service.ops, "read", side_effect=lambda *_: {"version": 1}))
        app = SimpleNamespace(state=SimpleNamespace())
        request = Request(dict(type="http", app=app, method="GET"))
        self.assertFalse((await route.workspace(request, Response()))["platformTranslation"])
        app.state.group_ops_translator = AsyncMock()
        self.assertEqual(await route.workspace(request, Response()), {"version": 1, "platformTranslation": True})
        self.assertEqual(await route.workspace(request, Response(), True), {"version": 1})
        app.state.group_ops_translator.assert_not_called()
        self.credential.assert_not_called()

    def test_indonesian_language_is_not_a_record_identifier(self):
        old = service.ops.empty_state()
        task = dict(id="T1", groups=["g1"], title="公告", audience=[], parts=[], responses=[],
                    localizations={"id": {"text": "Survei", "link": ""}})
        changes = {"tasks": [task]}
        validate_state(old, {**old, **changes}, changes)
        task["extra"] = {"id": {"text": "invalid"}}
        with self.assertRaises(ValueError):
            validate_state(old, {**old, **changes}, changes)
