"""合成报告、进程内路由与模拟飞书响应。禁止启动 app.main 或访问真实数据。"""
from copy import deepcopy
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
import httpx


class InteractiveHtmlTestCase(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="html-export-")))
        # 配置模块在首次导入时创建数据目录，其他测试也可能已经导入过它。
        with patch.dict("os.environ", DATA_DIR=str(cls.directory)), patch("dotenv.load_dotenv"):
            from app.core import config
            from app.integrations import feishu_client
            from app.routers import export
            from app.services import export_download, export_history, export_html, export_service
            from app.services import report_source_translation
            from app.storage import sessions

        cls.enterClassContext(patch.object(sessions, "_SESSION_DIR", cls.directory / "sessions"))
        cls.enterClassContext(patch.multiple(
            config, DATA_DIR=str(cls.directory),
            REPORT_SOURCE_TRANSLATIONS_DIR=cls.directory / "translations",
            LLM_MODEL_SETTINGS_FILE=str(cls.directory / "models.json"),
            LLM_MODEL_CATALOG_SYNC_FILE=str(cls.directory / "catalog.json"),
        ))
        cls.config, cls.html, cls.translation = config, export_html, report_source_translation
        cls.router, cls.download, cls.history = export, export_download, export_history
        cls.feishu, cls.service = feishu_client, export_service


class HtmlDriveTests(InteractiveHtmlTestCase):
    async def test_upload_preserves_utf8_bytes_and_transfers_only_with_open_id(self):
        content = "<p>合成数据</p>".encode()
        data = {"file_token": "mock-file", "url": "https://test.invalid/file/mock-file"}
        for owner in ("synthetic", None):
            with (
                self.subTest(owner=owner),
                patch.object(self.feishu, "_app_access_token", return_value="mock"),
                patch.object(httpx.AsyncClient, "post", side_effect=[
                    httpx.Response(200, json={"code": 0, "data": data}),
                    httpx.Response(200, json={"code": 0}),
                ]) as post,
            ):
                result = await self.feishu.upload_html_via_bot("版本/一", content, owner)
                self.assertEqual(result, (data["url"], data["file_token"], "file"))
                self.assertEqual(post.await_count, 2 if owner else 1)
                upload = post.await_args_list[0]
                self.assertTrue(upload.args[0].endswith("/drive/v1/files/upload_all"))
                self.assertEqual(upload.kwargs["files"]["file"], ("版本_一.html", content, "text/html; charset=utf-8"))
                self.assertEqual(upload.kwargs["data"]["size"], str(len(content)))
                if owner:
                    transfer = post.await_args_list[1]
                    self.assertTrue(transfer.args[0].endswith("/permissions/mock-file/members/transfer_owner"))
                    self.assertEqual(transfer.kwargs["params"]["type"], "file")
                    self.assertEqual(transfer.kwargs["json"], {"member_type": "openid", "member_id": owner})

    async def test_transfer_failure_does_not_send_success_message(self):
        with (
            patch.object(self.feishu, "_app_access_token", return_value="mock"),
            patch.object(httpx.AsyncClient, "post", side_effect=[
                httpx.Response(200, json={"code": 0, "data": {"file_token": "mock-file"}}),
                httpx.Response(200, json={"code": 1}),
            ]),
            patch.object(self.service, "runtime_log"),
            patch.object(self.feishu, "send_message_to_user") as notify,
            self.assertRaises(HTTPException) as caught,
        ):
            await self.service._export_html_to_feishu(b"test", "合成", {"open_id": "synthetic"})
        self.assertEqual(caught.exception.status_code, 502)
        notify.assert_not_awaited()


class HtmlRouteTests(InteractiveHtmlTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(self.router.router)
        app.dependency_overrides[self.router.legacy_route_access] = lambda: None
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api/export/",
        ))
        self.login = {"open_id": "synthetic"}
        self.access = self.enterContext(patch.object(self.router, "require_session_request_access", return_value=self.login))
        self.current = self.enterContext(patch.object(self.router, "_current_login", return_value=self.login))
        self.configured = self.enterContext(patch.object(self.router, "require_feishu_configured"))
        self.audit = self.enterContext(patch.object(self.router, "audit_log"))
        self.enterContext(patch.object(self.service, "runtime_log"))
        self.url = "https://test.invalid/file/example"
        self.upload = self.enterContext(patch.object(self.feishu, "upload_html_via_bot", return_value=(self.url, "t", "file")))
        self.notify = self.enterContext(patch.object(self.feishu, "send_message_to_user"))
        initial = {"version": 1, "kind": "initial", "report_md": "# 所选版本", "owner_key": "owner"}
        active = {"version": 2, "kind": "regenerate", "report_md": "# 最新版本"}
        self.session = self.enterContext(patch.object(self.download, "get_session", return_value={
            "report_md": active["report_md"], "report_versions": [initial, active], "active_report_version": 2,
        }))
        self.entry = self.enterContext(patch.object(self.history, "get_history_entry", return_value=initial))

    async def test_four_routes_export_selected_version_audit_and_notify(self):
        for module, suffix, key in ((self.download, "", "session_id"), (self.history, "-history", "history_id")):
            with (
                self.subTest(key=key),
                patch.object(module, "prepare_html_export", return_value=(b"<p>v1</p>", "v1", "所选版本")) as render,
            ):
                path = f"html{suffix}/{key}?version=1"
                local = await self.client.get(path)
                self.assertEqual(local.status_code, 200)
                self.assertEqual(local.content, b"<p>v1</p>")
                self.assertEqual(local.headers["content-type"], "text/html; charset=utf-8")
                self.assertIn("attachment;", local.headers["content-disposition"])
                self.assertIn("v1.html", local.headers["content-disposition"])
                if suffix:
                    self.notify.side_effect = RuntimeError("模拟通知失败")
                drive = await self.client.post("feishu-" + path)
                self.assertEqual(drive.status_code, 200)
                self.assertEqual(drive.json(), {"title": "所选版本", "type": "file", "url": self.url})
                self.assertEqual(render.await_count, 2)
                for call in render.await_args_list:
                    self.assertEqual(call.args[0]["report_md"], "# 所选版本")
                    self.assertEqual(call.kwargs["report_id"], key)
                for call in self.audit.await_args_list[-2:]:
                    self.assertEqual(call.kwargs["metadata"], {key: key, "version": "1"})
        self.assertEqual(self.audit.await_count, 4)
        self.assertEqual(self.access.await_count, 2)
        self.assertEqual(self.configured.call_count, 2)
        self.assertEqual(self.entry.call_count, 2)
        self.entry.assert_called_with("history_id", self.login, "1")
        self.assertEqual(self.upload.await_count, 2)
        self.upload.assert_awaited_with("所选版本", b"<p>v1</p>", "synthetic")
        self.assertEqual(self.notify.await_count, 2)
        self.assertEqual(self.notify.await_args.args[0], "synthetic")
        self.assertIn(self.url, self.notify.await_args.args[1])

    async def test_access_login_and_history_visibility_precede_export(self):
        self.access.side_effect = HTTPException(403)
        self.entry.return_value = None
        self.assertEqual((await self.client.get("html/session")).status_code, 403)
        self.assertEqual((await self.client.post("feishu-html/session")).status_code, 403)
        self.assertEqual((await self.client.get("html-history/missing")).status_code, 404)
        self.assertEqual((await self.client.post("feishu-html-history/missing")).status_code, 404)
        self.access.side_effect = None
        self.access.return_value = self.current.return_value = None
        for route in ("feishu-html", "feishu-html-history"):
            self.assertEqual((await self.client.post(f"{route}/sample")).status_code, 401)
        self.session.assert_not_called()
        self.assertEqual(self.entry.call_count, 2)
        self.upload.assert_not_awaited()
        self.audit.assert_not_awaited()


def frozen_report(body):
    def question(key, kind, answers):
        return {
            "question_key": key, "question": "合成题目" + key, "question_type": kind,
            "sources": [
                {"response_id": f"{key}/r{n}", "source_id": f"P{n:05d}", "text": text,
                 "ids": {"账号": f"fake-{n}"}, "profile": {"区服": "合成区"}}
                for n, text in answers.items()
            ],
        }

    return {
        "report_md": "# 调研/测试\n\n" + body, "report_mode": "quick", "version": 2,
        "owner_key": "synthetic-owner", "report_audit": {"draft": "未公开记录 R9"},
        "input_snapshot": {
            "report_engine": "postwrite-v1",
            "source_questions": [
                question("1", "open_text", {1: "反馈很好", 2: "Too slow", 3: "界面 lag", 9: "excluded player"}),
                question("2", "open_text", {2: "More rewards", 3: "不错"}),
                question("3", "single_choice", {1: "Choice A", 2: "Choice B", 9: "excluded choice"}),
            ],
        },
    }


class HtmlContentTests(InteractiveHtmlTestCase):
    def setUp(self):
        self.enterContext(patch.object(self.html, "runtime_log"))
        self.enterContext(patch.object(self.translation, "_get_prompt_text", return_value="模拟翻译"))
        self.enterContext(patch.object(self.config, "REPORT_SOURCE_TRANSLATIONS_DIR", self.directory / self._testMethodName))
        self.model = self.enterContext(patch.object(self.translation, "collect_chat_completion", side_effect=self.collect))

    @staticmethod
    async def collect(messages, **kwargs):
        fragments = json.loads(messages[1]["content"])["sources"]
        return json.dumps({"schema_version": 1, "translations": [
            {**fragment, "translation_zh": "译文 " + fragment["response_id"]} for fragment in reversed(fragments)
        ]}), "fake"

    async def render(self, snapshot, **kwargs):
        content, safe, title = await self.html.prepare_html_export(snapshot, report_id="synthetic-id", **kwargs)
        self.assertEqual((safe, title), ("调研_测试", "调研/测试"))
        page = content.decode("utf-8")
        embedded = re.search(r'<script id="player-data" type="application/json">(.*?)</script>', page, re.S)
        return page, json.loads(embedded[1]) if embedded else {}

    async def test_visible_text_boundaries_first_spelling_grouping_and_anchors(self):
        sample = frozen_report(
            "## 一、核心结论\n\nR01、R1 与 R2。图示（R3　/R01，R1及R2等）。\n\n"
            "### 体验\n\nR2和R3与R1等。\n\n### 体验\n\n"
            "AR9 A_R9 R9b R9_A q1/R9 r9 `R9` [R9](https://example.invalid/R9)\n\n"
            "- 第一点\n- 第二点\n\n| 题目 | 内容 |\n| --- | --- |\n| 测试 | R01 |\n"
        )
        page, players = await self.render(sample)
        self.assertEqual(list(players), ["R1", "R2", "R3"])
        self.assertEqual(players["R1"]["player_label"], "R01")
        self.assertIn('data-player-ref="R01"', page)
        self.assertIn('data-player-ref="R1"', page)
        self.assertIn('data-cluster="R3,R01,R2"', page)
        self.assertIn("3位玩家 ▾", page)
        self.assertIn("R2 等3人 ▾</button>。", page)
        self.assertEqual(page.count('class="r-cluster-pill"'), 2)
        self.assertIn('class="exp-callout"', page)
        self.assertIn("<table>", page)
        self.assertIn("<ul>", page)
        for i in range(1, 4):
            self.assertEqual(page.count(f'id="section-{i}"'), 1)
            self.assertIn(f'href="#section-{i}"', page)
        self.assertNotIn("fake-9", page)

    def test_suffix_does_not_remove_part_of_a_word(self):
        body = self.html._Body()
        body.feed("<p>_R9，R9_，R01、R2和R3等待补偿。</p>")
        body.close()
        self.assertEqual(list(body.refs.values()), ["R01", "R2", "R3"])
        self.assertIn("▾</button>等待补偿。", body.render(body.refs))

    async def test_translation_cache_only_referenced_foreign_open_answers_and_no_mutation(self):
        snapshot = frozen_report("引用 R01/R2/R3。")
        before = deepcopy(snapshot)
        with patch.object(self.config, "REPORT_SOURCE_TRANSLATION_MAX_ITEMS", 2):
            page, players = await self.render(snapshot)
            calls = self.model.await_count
            self.assertGreaterEqual(calls, 2)
            self.assertEqual(await self.render(snapshot), (page, players))
            self.assertEqual(self.model.await_count, calls)
        self.assertEqual(snapshot, before)
        texts = [fragment["text"] for call in self.model.await_args_list
                 for fragment in json.loads(call.args[0][1]["content"])["sources"]]
        self.assertCountEqual(texts, ["Too slow", "More rewards", "界面 lag"])
        self.assertNotIn("excluded", page)
        self.assertNotIn("未公开记录", page)
        self.assertNotIn("synthetic-owner", page)
        self.assertEqual(players["R1"]["objective_answers"][0]["text"], "Choice A")
        self.assertEqual(players["R2"]["ids"], {"账号": "fake-2"})
        self.assertEqual(players["R2"]["source_row"], 2)
        for answer in players["R2"]["open_answers"]:
            self.assertTrue(answer["is_foreign"])
            self.assertEqual(answer["text_zh"], "译文 " + answer["response_id"])
        self.assertEqual(players["R2"]["open_answers"][0]["text_orig"], "Too slow")
        self.assertTrue(players["R3"]["open_answers"][0]["is_foreign"])
        snapshot["version"] = 3
        await self.render(snapshot)
        self.assertGreater(self.model.await_count, calls)

    async def test_chinese_does_not_even_enter_translation_service(self):
        with patch.object(self.translation, "translate_report_source_items") as translate:
            _, players = await self.render(frozen_report("R1"))
            translate.assert_not_awaited()
        answer = players["R1"]["open_answers"][0]
        self.assertFalse(answer["is_foreign"])
        self.assertEqual(answer["text_zh"], answer["text_orig"])
        self.model.assert_not_awaited()

    async def test_partial_failure_keeps_original_and_reports_status(self):
        async def partial(messages, **kwargs):
            payload, model = await self.collect(messages)
            output = json.loads(payload)
            output["translations"] = [t for t in output["translations"] if t["response_id"] != "2/r2"]
            return json.dumps(output), model

        self.model.side_effect = partial
        page, players = await self.render(frozen_report("R2"))
        first, second = players["R2"]["open_answers"]
        self.assertEqual((first["translation_status"], first["text_zh"]), ("complete", "译文 1/r2"))
        self.assertEqual((second["translation_status"], second["text_zh"]), ("failed", "More rewards"))
        self.assertIn("1 条未译", page)

    async def test_no_credentials_use_existing_cache_without_calling_model(self):
        snapshot = frozen_report("R2")
        await self.render(snapshot)
        self.model.reset_mock()
        snapshot["report_md"] += " 和 R3"
        with (
            patch.object(self.config, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(self.html, "require_request_llm_api_key", side_effect=HTTPException(401)),
        ):
            _, players = await self.render(snapshot, request=object())
        self.model.assert_not_awaited()
        self.assertEqual(players["R2"]["open_answers"][0]["text_zh"], "译文 1/r2")
        self.assertEqual(players["R3"]["open_answers"][0]["translation_status"], "failed")

    async def test_read_only_viewer_never_starts_a_paid_translation(self):
        with (
            patch.object(self.config, "FEISHU_LOGIN_REQUIRED", True),
            patch.object(self.html, "_current_login", return_value={"open_id": "reader"}),
            patch.object(self.html, "require_record", side_effect=HTTPException(404)) as owner,
            patch.object(self.html, "require_request_llm_api_key") as credential,
        ):
            _, players = await self.render(frozen_report("R2"), request=object())
        self.assertTrue(owner.call_args.kwargs["write"])
        credential.assert_not_awaited()
        self.model.assert_not_awaited()
        self.assertEqual(players["R2"]["open_answers"][0]["translation_status"], "failed")

    async def test_selected_version_uses_the_same_cache_scope_and_request_key_as_reading_page(self):
        from app.core.llm_context import current_llm_api_key
        from app.services import llm_credentials

        snapshot = frozen_report("R2")
        seen = []

        async def translate(items, **kwargs):
            seen.append((current_llm_api_key(), json.loads(kwargs["namespace"]), kwargs["task_key"]))
            return [{**item, "translation_status": "complete", "translation_zh": "中文测试"} for item in items]

        with (
            patch.object(self.config, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(self.html, "require_request_llm_api_key", return_value="synthetic-key"),
            patch.object(llm_credentials, "_usage_recorder_for_request", return_value=None) as usage,
            patch.object(self.translation, "translate_report_source_items", side_effect=translate),
        ):
            await self.render(snapshot, request=object())
        self.assertEqual(seen, [("synthetic-key", {
            "owner": "synthetic-owner", "report": "synthetic-id", "version": 2,
        }, "quick.evidence_translation")])
        self.assertEqual(usage.await_args.kwargs["title"], "调研/测试")
        self.model.assert_not_awaited()

    async def test_static_reader_escapes_json_and_removes_executable_markdown(self):
        snapshot = frozen_report(
            "## 阅读\n\nR1、R2、R3\n\n<script>bad()</script>\n\n"
            '<img src="https://test.invalid/a" onerror="bad()">\n\n[文字](javascript:bad)'
        )
        hostile = '</script><script>bad()</script><img src=x onerror=bad()>'
        snapshot["input_snapshot"]["source_questions"][0]["sources"][0]["profile"]["昵称"] = hostile
        page, players = await self.render(snapshot)
        self.assertEqual(players["R1"]["profile"]["昵称"], hostile)
        self.assertIn(r"\u003c/script>", page)
        self.assertEqual(page.count("</script>"), 2)
        for forbidden in ("<script>bad()", "<img ", "javascript:", "https://", "fetch(", "innerHTML",
                          "追问", "观点核验", "XMLHttpRequest", "sessionStorage"):
            self.assertNotIn(forbidden, page)
        for expected in ("中文目录", "全部原文", "查看外语原文", "右侧连看全部", "上一位", "下一位", "复制 ID",
                         "客观题作答记录", "r-cluster-popover", "togglePicker", "textContent"):
            self.assertIn(expected, page)

    async def test_no_dossier_omits_entire_source_pane_and_code(self):
        for mode, label in (("insight", "R2"), ("statistics", "R1"), ("quick", "R999")):
            sample = frozen_report("## 正文\n\n" + label)
            sample["report_mode"] = mode
            page, players = await self.render(sample)
            self.assertFalse(players)
            self.assertIn("中文目录", page)
            self.assertIn(label, page)
            for forbidden in ("player-data", "exp-side", "全部原文", "r-player-ref", "togglePicker", "fake-"):
                self.assertNotIn(forbidden, page)
        self.model.assert_not_awaited()
