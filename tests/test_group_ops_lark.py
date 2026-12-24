"""Synthetic inputs only. No login, network requests, CLI process or app startup."""
import json
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Request, Response

from app.integrations import group_ops_lark as cli
from app.routers import group_operations as route
from app.services import group_ops_lark as service


WORKSPACE = "a" * 64
HOST = "127.0.0.1:8895"
ORIGIN = "http://" + HOST


def lookup(query="测试", **overrides):
    args = dict(workspace=WORKSPACE, expected_workspace=WORKSPACE, sandbox=True,
                client_host="127.0.0.1", scheme="http", host=HOST, origin=ORIGIN)
    return service.search_contacts(query, **{**args, **overrides})


class LocalContactTest(unittest.TestCase):
    def setUp(self):
        self.binary = self.enterContext(patch.object(cli, "_executable", return_value="fake-cli"))
        self.run_cli = self.enterContext(patch.object(cli.subprocess, "run"))

    def failed(self, status, *args, **kwargs):
        with self.assertRaises(service.LocalLarkError) as exc:
            lookup(*args, **kwargs)
        self.assertEqual(exc.exception.status_code, status)
        self.assertNotIn("secret", exc.exception.detail)

    def test_search_is_guarded_even_outside_fastapi(self):
        for overrides in [
            {"workspace": "wrong"}, {"expected_workspace": None}, {"sandbox": False},
            {"client_host": "192.0.2.1"}, {"client_host": None},
            {"host": "127.0.0.1.example", "origin": "http://127.0.0.1.example"},
            {"origin": None}, {"origin": "null"}, {"origin": ORIGIN + ".example"},
            {"origin": "http://127.0.0.1:8896"}, {"scheme": "https"},
            {"host": "localhost:70000", "origin": "http://localhost:70000"},
        ]:
            with self.subTest(overrides=overrides):
                self.failed(403, **overrides)
        for query in ["", "  ", "x" * 51, "--as bot", "@file", "x\r\n", "x|secret", "x&secret", None]:
            self.failed(422, query)
        self.binary.assert_not_called()
        self.run_cli.assert_not_called()

    def test_search_uses_one_user_request_and_only_returns_picker_fields(self):
        user = {"open_id": "ou_fake", "localized_name": "候选", "department": "团队",
                "is_cross_tenant": False, "email": "secret", "signature": "secret", "p2p_chat_id": "secret"}
        rows = [user, user, {**user, "open_id": "ou_other", "is_cross_tenant": True},
                {"open_id": "ou_another", "localized_name": "候选"}, {"open_id": "bad", "localized_name": "secret"}]
        self.run_cli.return_value = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps({"ok": True, "identity": "user", "data": {"users": rows}}).encode())
        self.assertEqual(lookup("  候选  "), {"contacts": [
            {"id": "ou_fake", "name": "候选", "department": "团队"}, {"id": "ou_another", "name": "候选"},
        ]})
        self.run_cli.assert_called_once()
        args = self.run_cli.call_args.args[0]
        self.assertEqual(args[:5], ["fake-cli", "contact", "+search-user", "--as", "user"])
        self.assertIn("--query=候选", args)
        self.assertIn("--exclude-external-users", args)
        self.assertIs(self.run_cli.call_args.kwargs["shell"], False)
        self.assertTrue(self.run_cli.call_args.kwargs["timeout"])

    def test_no_bot_fallback_or_unsanitized_cli_diagnostics(self):
        self.binary.return_value = None
        self.failed(503)
        self.binary.return_value = "fake-cli"
        for body, status in [(b"secret", 502), (b'{"ok":true,"identity":"bot","data":{"users":[]}}', 403),
                             (b'{"ok":true,"identity":"user","data":{"users":null}}', 502)]:
            self.run_cli.return_value = subprocess.CompletedProcess([], 0, stdout=body)
            self.failed(status)
        for error, status in [(b'{"error":{"type":"authorization","hint":"secret"}}', 403),
                              (b'secret\n{"error":{"type":"authentication"}}', 403), (b"secret", 502)]:
            self.run_cli.return_value = subprocess.CompletedProcess([], 2, stderr=error)
            self.failed(status)
        self.run_cli.side_effect = subprocess.TimeoutExpired("secret", 1)
        self.failed(504)
        self.assertEqual(self.run_cli.call_count, 7)


class LocalContactRouteTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(route.config, "GROUP_OPS_SANDBOX", True))
        self.enterContext(patch.object(route, "_current_login", AsyncMock(return_value={})))
        self.grant = self.enterContext(patch.object(route.operations, "_authorize"))
        self.enterContext(patch.object(route.operations, "_key", return_value=WORKSPACE))
        self.search = self.enterContext(patch.object(cli, "search_users", return_value=[]))

    async def post(self, *, enabled=False, extra_headers=(), **body):
        headers = [(b"host", HOST.encode()), (b"origin", ORIGIN.encode()), *extra_headers]
        app = SimpleNamespace(state=SimpleNamespace())
        if enabled:
            app.state.allow_local_contacts = True
        data = {"workspace": WORKSPACE, "query": "测试", **body}
        request = Request(dict(type="http", app=app, headers=headers, method="POST", scheme="http",
                               client=("127.0.0.1", 50000)),
                          receive=AsyncMock(return_value={"type": "http.request", "body": json.dumps(data).encode()}))
        self.response = Response()
        return await route.contacts(request, self.response)

    async def test_explicit_opt_in_and_workspace_match(self):
        for options, code in [
            ({}, 403),
            ({"enabled": True, "workspace": "b" * 64}, 403),
            ({"enabled": True, "query": "secret" * 12}, 422),
            ({"enabled": True, "extra_headers": [(b"origin", b"http://example.test")]}, 403),
            ({"enabled": True, "extra_headers": [(b"x-forwarded-for", b"192.0.2.1")]}, 403),
            ({"enabled": True, "extra_headers": [(b"sec-fetch-site", b"cross-site")]}, 403),
        ]:
            with self.assertRaises(HTTPException) as exc:
                await self.post(**options)
            self.assertEqual(exc.exception.status_code, code)
            self.assertNotIn("secret", exc.exception.detail)
        self.search.assert_not_called()
        self.assertEqual(await self.post(enabled=True), {"contacts": []})
        self.search.assert_called_once_with("测试")
        self.assertEqual(self.response.headers["Cache-Control"], "no-store")

    async def test_sandbox_and_permissions_are_required(self):
        with patch.object(route.config, "GROUP_OPS_SANDBOX", False):
            with self.assertRaises(HTTPException) as exc:
                await self.post(enabled=True)
            self.assertEqual(exc.exception.status_code, 403)
        self.grant.side_effect = HTTPException(403, "unavailable")
        with self.assertRaises(HTTPException):
            await self.post(enabled=True)
        self.search.assert_not_called()
