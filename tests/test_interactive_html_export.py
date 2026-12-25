"""合成报告、进程内路由与模拟飞书响应。禁止启动 app.main 或访问真实数据。"""
import asyncio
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
    @staticmethod
    def response(data=None, code=0):
        return httpx.Response(200, json={"code": code, "data": data or {}})

    async def test_embedded_doc_binds_the_file_inside_direct_or_wrapped_blocks(self):
        content = "<p>合成引用 R2</p>".encode()
        file = {"block_type": 23, "block_id": "file-id"}
        for child, owner in ((None, None), ("file-id", "synthetic"), (file, "synthetic")):
            block = file if not child else {"block_type": 33, "block_id": "view-id", "children": [child]}
            with (
                self.subTest(child=child),
                patch.object(self.feishu, "_app_access_token", return_value="mock"),
                patch.object(httpx.AsyncClient, "post", side_effect=[
                    self.response({"document": {"document_id": "doc-id"}}),
                    self.response({"children": [block]}),
                    self.response({"file_token": "mock-file"}),
                    self.response(),
                ]) as post,
                patch.object(httpx.AsyncClient, "get", return_value=self.response({"items": []})) as lookup,
                patch.object(httpx.AsyncClient, "patch", side_effect=[self.response(), self.response(code=1)]) as update,
                patch.object(self.feishu, "runtime_log") as log,
            ):
                url, token, kind = await self.feishu.create_html_embedded_doc_via_bot("版本/一", content, owner)
                self.assertTrue(url.endswith("/docx/doc-id"))
                self.assertEqual((token, kind), ("doc-id", "docx"))
                self.assertEqual(post.await_count, 4 if owner else 3)
                create, add, upload = post.await_args_list[:3]
                root = self.feishu.FEISHU_BASE + "/docx/v1/documents"
                blocks = root + "/doc-id/blocks/"
                self.assertEqual(create.args[0], root)
                self.assertEqual(create.kwargs["json"], {"title": "版本/一"})
                self.assertEqual(add.args[0], blocks + "doc-id/children")
                self.assertEqual(add.kwargs["json"], {"children": [{"block_type": 23, "file": {}}]})
                self.assertTrue(upload.args[0].endswith("/drive/v1/medias/upload_all"))
                self.assertEqual(upload.kwargs["data"], {
                    "parent_type": "docx_file", "parent_node": "file-id",
                    "file_name": "版本_一.html", "size": str(len(content)),
                })
                self.assertEqual(upload.kwargs["files"]["file"], ("版本_一.html", content, "text/html; charset=utf-8"))
                bind = update.await_args_list[0]
                self.assertEqual(bind.args[0], blocks + "file-id")
                self.assertEqual(bind.kwargs["json"], {"replace_file": {"token": "mock-file"}})
                self.assertEqual(update.await_count, 2 if child else 1)
                self.assertEqual(lookup.await_count, 0 if child else 1)
                self.assertEqual(log.call_args.args[1], "warning")
                if child:
                    preview = update.await_args_list[1]
                    self.assertEqual(preview.args[0], blocks + "view-id")
                    self.assertEqual(preview.kwargs["json"], {"update_view": {"view_type": 2}})
                    self.assertIn("飞书错误码 1", log.call_args.kwargs["error"])
                else:
                    self.assertIn("未找到", log.call_args.kwargs["error"])
                if owner:
                    transfer = post.await_args_list[-1]
                    self.assertTrue(transfer.args[0].endswith("/drive/v1/permissions/doc-id/members/transfer_owner"))
                    self.assertEqual(transfer.kwargs["params"]["type"], "docx")
                    self.assertEqual(transfer.kwargs["json"], {"member_type": "openid", "member_id": owner})

    async def test_embedded_doc_finds_only_the_bound_files_view_after_binding(self):
        file = {"block_type": 23, "block_id": "file-id", "parent_id": "unconfirmed-parent"}
        other = {"block_type": 33, "block_id": "unrelated", "children": ["other-file"]}
        view = {"block_type": 33, "block_id": "view-id"}
        for items in (
            [{**view, "children": ["file-id"]}],
            [{**view, "children": [file]}],
            [view, {**file, "parent_id": "view-id"}],
        ):
            with (
                self.subTest(items=items),
                patch.object(self.feishu, "_app_access_token", return_value="mock"),
                patch.object(httpx.AsyncClient, "post", side_effect=[
                    self.response({"document": {"document_id": "doc-id"}}),
                    self.response({"children": [file]}),
                    self.response({"file_token": "mock-file"}),
                ]),
                patch.object(httpx.AsyncClient, "patch", return_value=self.response()) as update,
                patch.object(httpx.AsyncClient, "get", side_effect=[
                    self.response({"items": [other], "has_more": True, "page_token": "next"}),
                    self.response({"items": items}),
                ]) as lookup,
                patch.object(self.feishu, "runtime_log") as log,
            ):
                await self.feishu.create_html_embedded_doc_via_bot("合成", b"html")
                blocks = self.feishu.FEISHU_BASE + "/docx/v1/documents/doc-id/blocks"
                first, second = lookup.await_args_list
                self.assertEqual(first.args[0], blocks)
                self.assertEqual(second.kwargs["params"]["page_token"], "next")
                bind, preview = update.await_args_list
                self.assertEqual(bind.kwargs["json"], {"replace_file": {"token": "mock-file"}})
                self.assertEqual(preview.args[0], blocks + "/view-id")
                self.assertEqual(preview.kwargs["json"], {"update_view": {"view_type": 2}})
                log.assert_not_called()

    async def test_embedded_doc_requires_successful_binding_and_transfer_before_notifying(self):
        for bind_error in (True, False):
            with (
                self.subTest(bind_error=bind_error),
                patch.object(self.feishu, "_app_access_token", return_value="mock"),
                patch.object(httpx.AsyncClient, "post", side_effect=[
                    self.response({"document": {"document_id": "doc-id"}}),
                    self.response({"children": [{"block_type": 23, "block_id": "file-id"}]}),
                    self.response({"file_token": "mock-file"}),
                    self.response(code=2),
                ]) as post,
                patch.object(httpx.AsyncClient, "get", return_value=self.response(code=1770002)) as lookup,
                patch.object(httpx.AsyncClient, "patch", return_value=self.response(code=int(bind_error))),
                patch.object(self.feishu, "runtime_log") as log,
                patch.object(self.feishu, "send_message_to_user") as notify,
                patch.object(self.service, "runtime_log"),
                self.assertRaises(HTTPException) as caught,
            ):
                await self.service._export_html_doc_to_feishu(b"html", "测试", {"open_id": "synthetic"})
            self.assertEqual(post.await_count, 3 if bind_error else 4)
            self.assertEqual(lookup.await_count, 0 if bind_error else 1)
            if not bind_error:
                self.assertEqual(log.call_args.args[1], "warning")
                self.assertIn("飞书错误码 1770002", log.call_args.kwargs["error"])
            self.assertEqual(caught.exception.status_code, 502)
            self.assertIn("绑定" if bind_error else "所有权", caught.exception.detail)
            notify.assert_not_awaited()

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

    async def test_feishu_session_and_history_embed_only_for_evidence(self):
        document = ("https://test.invalid/docx/selected", "selected", "docx")
        selected = {**frozen_report("R1"), "report_md": "# 所选版本\n\n引用 R1", "version": 1, "kind": "initial"}
        self.session.return_value["report_versions"][0] = selected
        self.entry.return_value = selected
        for suffix, key in (("", "session_id"), ("-history", "history_id")):
            with (
                self.subTest(key=key),
                patch.object(self.feishu, "create_html_embedded_doc_via_bot", return_value=document) as embed,
                patch.object(self.feishu, "create_doc_via_bot", return_value=document) as plain,
                patch.object(self.service, "register_exported_navigation"),
            ):
                route = f"feishu{suffix}/{key}?version=1"
                self.notify.reset_mock()
                self.audit.reset_mock()
                result = await self.client.post(route + "&scope=evidence")
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json(), {"url": document[0], "title": "所选版本"})
                embed.assert_awaited_once()
                title, content, owner = embed.await_args.args
                self.assertEqual((title, owner), ("所选版本", "synthetic"))
                self.assertIn("<!doctype html>", content.decode())
                self.assertIn("所选版本", content.decode())
                self.assertIn('data-player-ref="R1"', content.decode())
                self.assertNotIn("fake-2", content.decode())
                self.assertNotIn("最新版本", content.decode())
                self.upload.assert_not_awaited()
                plain.assert_not_awaited()
                self.notify.assert_awaited_once()
                self.assertIn(document[0], self.notify.await_args.args[1])
                self.audit.assert_awaited_once()
                self.assertEqual(self.audit.await_args.kwargs["metadata"], {key: key, "version": "1"})
                self.assertIn("HTML", self.audit.await_args.args[2])
                for scope in ("&scope=body", ""):
                    result = await self.client.post(route + scope)
                    self.assertEqual(result.json(), {"url": document[0], "type": "doc"})
                embed.assert_awaited_once()
                self.assertEqual(plain.await_count, 2)
                self.assertEqual(plain.await_args.args[0], "所选版本")
                self.assertIn("引用 R1", plain.await_args.args[1])
                self.assertNotIn("fake-1", plain.await_args.args[1])
                self.assertEqual(self.notify.await_count, 3)
                self.assertEqual(self.audit.await_count, 3)
        self.entry.assert_called_with("history_id", self.login, "1")

    async def test_feishu_evidence_access_and_failure_do_not_send_false_success(self):
        with patch.object(self.feishu, "create_html_embedded_doc_via_bot",
                          side_effect=self.feishu.HtmlFileTransferError("模拟移交失败")) as embed:
            self.access.side_effect = HTTPException(403)
            self.entry.return_value = None
            self.assertEqual((await self.client.post("feishu/session?scope=evidence")).status_code, 403)
            self.assertEqual((await self.client.post("feishu-history/missing?scope=evidence")).status_code, 404)
            embed.assert_not_awaited()
            self.access.side_effect = None
            self.assertEqual((await self.client.post("feishu/session?scope=evidence")).status_code, 502)
            embed.assert_awaited_once()
            self.notify.assert_not_awaited()
            self.audit.assert_not_awaited()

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

    async def test_player_case_cards_keep_clickable_ids_and_clusters(self):
        sample = frozen_report(
            "典型玩家案例 | R4：独立反馈。\n\n"
            "普通分析。\n\n"
            "> 普通引文。\n>\n> **典型玩家案例 | R4：** 也提及（R1、R2、R3）。\n>\n> 后续引文。\n\n"
            "典型玩家案例：偏爱简单玩法。\n\n"
            "- 普通列表项\n- **典型玩家案例**｜R4：列表中的案例。\n"
        )
        sample["input_snapshot"]["source_questions"][0]["sources"].append({
            "response_id": "1/r4", "source_id": "P00004", "text": "合成的第四位玩家答复",
        })
        page, players = await self.render(sample)
        self.assertIn("R4", players)
        cards = re.findall(r'<section class="report-player-case"[^>]*>(.*?)</section>', page, re.S)
        self.assertEqual(len(cards), 4)
        for card in cards:
            self.assertIn('<span class="report-player-case__label">典型玩家案例</span>', card)
            self.assertNotRegex(card, "普通分析|普通引文|后续引文|普通列表项")
        for card in (cards[0], cards[1], cards[3]):
            self.assertRegex(card, r'<button [^>]*data-player-ref="R4"[^>]*>R4</button>')
        self.assertIn('data-cluster="R1,R2,R3"', cards[1])
        self.assertIn("偏爱简单玩法。", cards[2])
        self.assertRegex(page, r"<blockquote>\s*<p>普通引文。</p>\s*</blockquote>")
        self.assertRegex(page, r"<blockquote>\s*<p>后续引文。</p>\s*</blockquote>")

    async def test_p_players_share_dossier_keys_and_keep_first_spelling_in_mixed_clusters(self):
        labels = "P00065, P00097, P00169, P00151"
        sample = frozen_report(
            f"P00065、P65 与 R65。\n\n{labels}。\n\n"
            "（R65/P00065、P00097和R169与P00151及P65等）。\n\n"
            "AP00486 A_P486 P486b P486_A q1/P486 /P486 _P486 p486 "
            "`P00486` [P00486](https://example.invalid/P00486)"
        )
        sample["input_snapshot"]["source_questions"][0]["sources"].extend([
            {"response_id": f"1/r{n}", "source_id": f"P{n:05d}", "text": f"合成玩家答复{n}"}
            for n in (65, 97, 169, 151, 486)
        ])
        original = deepcopy(sample)
        page, players = await self.render(sample)
        self.assertEqual(list(players), ["R65", "R97", "R169", "R151"])
        self.assertEqual(players["R65"]["player_label"], "P00065")
        self.assertEqual(players["R65"]["source_id"], "P00065")
        for spelling in ("P00065", "P65", "R65"):
            self.assertIn(f'data-player-ref="{spelling}"', page)
        self.assertIn('data-cluster="P00065,P00097,P00169,P00151"', page)
        self.assertIn('data-cluster="R65,P00097,R169,P00151"', page)
        self.assertIn("P00065 等4人 ▾", page)
        self.assertIn("4位玩家 ▾", page)
        self.assertEqual(page.count('class="r-cluster-pill"'), 2)
        self.assertNotIn('data-player-ref="P00486"', page)
        self.assertNotIn("R486", players)
        self.assertEqual(sample, original)
        self.model.assert_not_called()

    async def test_p_player_case_cards_cover_standalone_mixed_lists_and_follow_up(self):
        sample = frozen_report(
            "### 典型玩家案例\n\n- P00065：第一位。\n- R97 玩家第二位。\n\n"
            "总体而言，普通分析。\n\n"
            "> **典型玩家案例**\n>\n> P00065：举例：\n>\n> - 具体例子。\n>\n> 这位玩家还补充了一句。\n\n"
            "典型玩家案例\nP00065：换行的案例。\n\n"
            "典型玩家案例\n\n- P00065：混合列表。\n- 这条是分析。\n\n"
            "```text\n典型玩家案例｜P00486：代码。\n```"
        )
        sample["input_snapshot"]["source_questions"][0]["sources"].extend([
            {"response_id": f"1/r{n}", "source_id": f"P{n:05d}", "text": "合成答复"}
            for n in (65, 97)
        ])
        page, players = await self.render(sample)
        cards = re.findall(r'<section class="report-player-case"[^>]*>(.*?)</section>', page, re.S)
        self.assertEqual(len(cards), 3)
        self.assertIn('data-player-ref="P00065"', cards[0])
        self.assertIn('data-player-ref="R97"', cards[0])
        self.assertIn("具体例子。", cards[1])
        self.assertIn("这位玩家还补充了一句。", cards[1])
        self.assertIn("换行的案例。", cards[2])
        self.assertNotRegex("".join(cards), "普通分析|混合列表|代码")
        self.assertEqual(list(players), ["R65", "R97"])

    async def test_unresolved_p_reference_stays_visible_without_hiding_resolved_players(self):
        sample = frozen_report("P00001, P00002, P00486。")
        page, players = await self.render(sample)
        self.assertEqual(list(players), ["R1", "R2"])
        self.assertNotIn('class="r-cluster-pill"', page)
        self.assertIn('data-player-ref="P00001"', page)
        self.assertIn('data-player-ref="P00002"', page)
        self.assertNotIn('data-player-ref="P00486"', page)
        self.assertIn(", P00486。", page)

    def test_p_and_r_keys_agree_with_frozen_source_index_without_numeric_rounding(self):
        for label in ("P00065", "P65", "R00065", "R65"):
            with self.subTest(label=label):
                self.assertEqual(self.html._key(label), "R65")
        large = "123456789012345678901234567890"
        self.assertEqual(self.html._key("P00" + large), "R" + large)

    async def test_standalone_player_case_boundaries_and_ordinary_quotes(self):
        sample = frozen_report(
            "### 典型玩家案例\n\n- R1：第一位。\n- R2 玩家第二位。\n\n"
            "总体而言，普通分析。\n\n"
            "> **典型玩家案例**\n>\n> R1：举例：\n>\n> - 具体例子。\n>\n> 这位玩家还补充了一句。\n\n"
            "典型玩家案例\nR1：换行的案例。\n\n"
            "典型玩家案例\n\n- R1：混合列表。\n- 这条是分析。\n\n"
            "这里只是提到典型玩家案例。\n\n> R1：普通引用。\n\n"
            "```text\n典型玩家案例｜R9：代码。\n```"
        )
        page, players = await self.render(sample)
        cards = re.findall(r'<section class="report-player-case"[^>]*>(.*?)</section>', page, re.S)
        self.assertEqual(len(cards), 3)
        self.assertIn('<h3 id="section-1">', cards[0])
        self.assertIn('href="#section-1"', page)
        self.assertIn("<ul>", cards[0])
        self.assertIn('data-player-ref="R2"', cards[0])
        self.assertIn("具体例子。", cards[1])
        self.assertIn("这位玩家还补充了一句。", cards[1])
        self.assertIn("换行的案例。", cards[2])
        self.assertNotRegex("".join(cards), "普通分析|混合列表|普通引用|代码")
        self.assertNotIn("R9", players)

    def test_suffix_does_not_remove_part_of_a_word(self):
        body = self.html._Body()
        body.feed("<p>_R9，R9_，R01、R2和R3等待补偿。</p>")
        body.close()
        self.assertEqual(list(body.refs.values()), ["R01", "R2", "R3"])
        self.assertIn("▾</button>等待补偿。", body.render(body.refs))

    async def test_full_width_paper_and_collapsed_player_take_no_reserved_space(self):
        page, _ = await self.render(frozen_report("## 标题\n\nR1：合成反馈。"))
        self.assertNotIn("max-width: 780px", page)
        self.assertNotIn("width: 44px", page)
        paper = re.search(r"\.exp-paper\s*\{([^}]*)\}", page)[1]
        self.assertIn("width: 100%", paper)
        self.assertIn("max-width: none", paper)
        self.assertNotIn("margin: 0 auto", paper)
        self.assertRegex(page, r"\.exp-body\s*\{[^}]*flex: 1 1 auto;[^}]*min-width: 0;")
        self.assertRegex(page, r"\.exp-toc\s*\{[^}]*220px[^}]*flex-shrink: 0;")
        self.assertRegex(page, r"\.exp-side\s*\{[^}]*width: 400px;[^}]*flex-shrink: 0;")
        self.assertRegex(page, r'<aside [^>]*id="expSide"[^>]* hidden>')
        self.assertIn("side.hidden = !open", page)
        self.assertIn("[hidden] { display: none !important; }", page)
        self.assertIn("展开玩家档案", page)

    async def test_bulk_pages_overlap_and_queue_time_consumes_neither_page_nor_model_deadline(self):
        from app.core.llm_context import bind_llm_model_snapshot

        answers = [{"question_key": "1", "question": "体验", "response_id": f"1/r{i}",
                    "text_orig": "Long synthetic feedback. " * 60} for i in range(16)]
        started = active = peak = 0
        third = asyncio.Event()

        async def delayed(messages, **kwargs):
            nonlocal started, active, peak
            started += 1
            active += 1
            peak = max(peak, active)
            try:
                if started == 1:
                    await third.wait()  # A slow first page must not block the third.
                if started == 3:
                    third.set()
                await asyncio.sleep(0.05)
                return await self.collect(messages)
            finally:
                active -= 1

        key = "quick.evidence_translation"
        task = {"primary": {"model": "synthetic", "reasoning": "default", "max_tokens": 4096},
                "fallbacks": [], "timeout_seconds": 0.25, "max_http_attempts": 2}
        snapshot = {"version": 1, "configuration": {"tasks": {key: task}, "models": [{"id": "synthetic"}]}}
        self.model.side_effect = delayed
        with (
            bind_llm_model_snapshot(snapshot),
            patch.multiple(self.config, REPORT_SOURCE_TRANSLATION_MAX_ITEMS=1,
                           REPORT_SOURCE_TRANSLATION_PAGE_TIMEOUT_SECONDS=0.08,
                           REPORT_SOURCE_TRANSLATION_CONCURRENCY=2, LLM_MODEL_MAX_CONCURRENCY=0),
        ):
            await self.html._translate(answers, namespace="synthetic/export", task_key=key)
        self.assertEqual(peak, 2)
        self.assertEqual(started, len(answers))
        for item in answers:
            self.assertEqual(item.get("text_zh"), "译文 " + item["response_id"])

    async def test_bulk_call_timeout_keeps_original_and_other_pages_complete(self):
        async def mixed(messages, **kwargs):
            if json.loads(messages[1]["content"])["sources"][0]["response_id"] == "1/r2":
                await asyncio.sleep(3)
            return await self.collect(messages)

        self.model.side_effect = mixed
        with patch.multiple(self.config, REPORT_SOURCE_TRANSLATION_MAX_ITEMS=1,
                            REPORT_SOURCE_TRANSLATION_CALL_TIMEOUT_SECONDS=0.1):
            page, players = await self.render(frozen_report("R2、R3"))
        slow, other = players["R2"]["open_answers"]
        self.assertEqual((slow["translation_status"], slow["text_zh"]), ("failed", "Too slow"))
        self.assertEqual(other["translation_status"], "complete")
        self.assertEqual(players["R3"]["open_answers"][0]["translation_status"], "complete")
        self.assertIn("1 条未译", page)

    async def test_translation_cache_only_referenced_foreign_answers_and_no_mutation(self):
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
        self.assertCountEqual(texts, ["Too slow", "More rewards", "界面 lag", "Choice A", "Choice B"])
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
        sample = frozen_report("R1")
        sample["input_snapshot"]["source_questions"][2]["sources"][0]["text"] = "选项甲"
        with patch.object(self.translation, "translate_report_source_items") as translate:
            _, players = await self.render(sample)
            translate.assert_not_awaited()
        answer = players["R1"]["open_answers"][0]
        self.assertFalse(answer["is_foreign"])
        self.assertEqual(answer["text_zh"], answer["text_orig"])
        self.model.assert_not_awaited()

    async def test_profiles_questions_and_objective_answers_export_and_warm_the_reader_cache(self):
        from app.services import survey_service

        sample = frozen_report("P00001 和 R2")
        questions = sample["input_snapshot"]["source_questions"]
        questions[0]["question"] = "Event feedback"
        questions[2]["question"] = "Favorite mode"
        for source in questions[0]["sources"][:2]:
            source["profile"] = {"Region": "Europe", "年龄": "25", "备注": "中文 mixed"}
            source["ids"] = {"Account ID": "verbatim-account-" + source["source_id"]}
        before = deepcopy(sample)
        page, players = await self.render(sample)
        sent = [item for call in self.model.await_args_list
                for item in json.loads(call.args[0][1]["content"])["sources"]]
        refs = [item["response_id"] for item in sent]
        self.assertEqual(refs.count("question/1"), 1)
        self.assertEqual(refs.count("question/3"), 1)
        self.assertEqual(sum(ref.startswith("profile_key/") for ref in refs), 1)
        self.assertNotIn("verbatim-account", json.dumps(sent))
        self.assertNotIn("Account ID", json.dumps(sent))
        for player in players.values():
            item = player["profile_items"][0]
            self.assertEqual(item["label_zh"], "译文 " + item["label_response_id"])
            self.assertEqual(item["value_zh"], "译文 " + item["value_response_id"])
            self.assertEqual(player["open_answers"][0]["question_translation_zh"], "译文 question/1")
            answer = player["objective_answers"][0]
            self.assertEqual(answer["question_translation_zh"], "译文 question/3")
            self.assertEqual(answer["text_zh"], "译文 " + answer["response_id"])
            self.assertEqual(answer["translation_status"], "complete")
        self.assertIn("translatedText(item.label, item.label_zh", page)
        self.assertEqual(sample, before)
        self.model.reset_mock()
        self.assertEqual(await self.render(sample), (page, players))
        with patch.object(survey_service, "_report_source_snapshot", return_value=sample):
            player = survey_service.get_report_player_dossier("synthetic-id", player="P00001", version=2)
        self.assertEqual(player["profile_items"][0]["value_zh"], players["R1"]["profile_items"][0]["value_zh"])
        self.assertEqual(player["objective_answers"][0]["translation_zh"], "译文 3/r1")
        self.model.assert_not_awaited()

    async def test_pretranslation_warms_the_exact_reader_and_export_cache_without_mutating_the_report(self):
        from app.services import llm_credentials, survey_service

        snapshot = frozen_report("引用 R01、R2、R3。另有 `R9`、q1/R9、[R9](https://test.invalid)。")
        before = deepcopy(snapshot)
        request = object()
        with (
            patch.object(self.config, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(self.html, "require_request_llm_api_key", return_value="synthetic-key"),
            patch.object(llm_credentials, "_usage_recorder_for_request", return_value=None) as usage,
            patch.object(survey_service, "_report_source_snapshot", return_value=snapshot),
        ):
            for repeat in (False, True):
                task = self.html.schedule_referenced_source_pretranslation(
                    snapshot, report_id="synthetic-id", request=request)
                self.assertIsInstance(task, asyncio.Task)
                await task
                if not repeat:
                    texts = [item["text"] for call in self.model.await_args_list
                             for item in json.loads(call.args[0][1]["content"])["sources"]]
                    self.assertCountEqual(texts, ["Too slow", "More rewards", "界面 lag", "Choice A", "Choice B"])
                    self.assertEqual(len(list(self.config.REPORT_SOURCE_TRANSLATIONS_DIR.glob("*.json"))), 5)
                    self.assertEqual(usage.await_args.kwargs["history_id"], "synthetic-id")
                    self.assertEqual(usage.await_args.kwargs["action"], "证据翻译")
                    self.model.reset_mock()
            # The reader selects the archived version rather than the temporary rerun session.
            result = await survey_service.translate_report_sources(
                "rerun-session", history_id="synthetic-id", version=2, response_ids=["1/r2", "1/r3", "2/r2"])
            self.assertEqual([item["translation_zh"] for item in result["items"]],
                             ["译文 1/r2", "译文 1/r3", "译文 2/r2"])
            _, players = await self.render(snapshot, request=request)
            self.assertEqual(players["R2"]["open_answers"][1]["text_zh"], "译文 2/r2")
            self.model.assert_not_awaited()
        self.assertEqual(snapshot, before)

    async def test_pretranslation_skips_other_engines_chinese_and_missing_credentials(self):
        schedule = self.html.schedule_referenced_source_pretranslation
        request = object()
        other = frozen_report("R2")
        other["report_mode"] = "insight"
        legacy = frozen_report("R2")
        legacy["input_snapshot"].pop("report_engine")
        for snapshot in (other, legacy):
            self.assertIsNone(schedule(snapshot, report_id="synthetic-id", request=request))
        with (
            patch.object(self.config, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(self.html, "require_request_llm_api_key", side_effect=HTTPException(428)) as key,
            patch.object(self.translation, "translate_report_source_items") as translate,
        ):
            chinese = frozen_report("R1")
            chinese["input_snapshot"]["source_questions"][2]["sources"][0]["text"] = "选项甲"
            await schedule(chinese, report_id="synthetic-id", request=request)
            key.assert_not_awaited()
            await schedule(frozen_report("R2"), report_id="synthetic-id", request=request)
            key.assert_awaited_once_with(request)
            key.side_effect = HTTPException(503, "模拟敏感内容")
            with patch.object(self.html, "runtime_log") as log:
                await schedule(frozen_report("R2"), report_id="synthetic-id", request=request)
                self.assertEqual(log.call_args.args[1], "warning")
                self.assertNotIn("模拟敏感内容", str(log.call_args))
            translate.assert_not_awaited()
        self.model.assert_not_awaited()

    async def test_rerun_session_reader_and_export_reuse_archived_pretranslation(self):
        from app.services import llm_credentials, survey_service

        snapshot = {**frozen_report("R2"), "kind": "regenerate", "base_version": 1}
        session = {**snapshot, "rerun_target_history_id": "original", "active_report_version": 2,
                   "report_versions": [snapshot]}
        with (
            patch.object(self.config, "FEISHU_LOGIN_REQUIRED", False),
            patch.object(self.html, "require_request_llm_api_key", return_value="synthetic-key"),
            patch.object(llm_credentials, "_usage_recorder_for_request", return_value=None),
            patch.object(survey_service, "get_session", return_value=session),
            patch.object(self.download, "get_session", return_value=session),
        ):
            await self.html.schedule_referenced_source_pretranslation(
                snapshot, report_id="original", request=object())
            self.assertGreater(self.model.await_count, 0)
            self.model.reset_mock()
            result = await survey_service.translate_report_sources("temporary", version=2, response_ids=["1/r2"])
            self.assertEqual(result["items"][0]["translation_zh"], "译文 1/r2")
            content, _, _ = await self.download.prepare_html_download("temporary", version="2", request=object())
            self.assertIn("译文 2/r2", content.decode())
            self.model.assert_not_awaited()

    async def test_pretranslation_failure_is_warning_only_and_does_not_leak_data(self):
        snapshot = frozen_report("R2")
        before = deepcopy(snapshot)
        schedule = self.html.schedule_referenced_source_pretranslation
        with (
            patch.object(self.html, "runtime_log") as log,
            patch.object(self.html, "_prepare", side_effect=ValueError("模拟敏感内容")),
        ):
            await schedule(snapshot, report_id="synthetic-id", request=object())
            self.assertEqual(log.call_args.args[1], "warning")
            self.assertNotIn("模拟敏感内容", str(log.call_args))
            with patch.object(asyncio, "create_task", side_effect=RuntimeError("无法启动")):
                self.assertIsNone(schedule(snapshot, report_id="synthetic-id", request=object()))
            self.assertEqual(log.call_args.args[1], "warning")
        self.assertEqual(snapshot, before)
        self.model.assert_not_awaited()

    async def test_report_done_does_not_wait_for_translation_and_only_archived_reports_start_it(self):
        from app.services import survey_service as survey

        sample = frozen_report("R2")
        session = {"report_mode": "quick", "owner_key": sample["owner_key"]}
        events = []
        jobs = []
        gate = asyncio.Event()

        async def writer(*args, **kwargs):
            await kwargs["on_progress"]({"stage": "writer"})
            return {"draft": sample["report_md"], "audit": {"status": "complete"}, "usage": {}}

        async def blocked(snapshot, report_id, request):
            await gate.wait()

        def schedule(snapshot, **options):
            events.append("scheduled")
            jobs.append(self.html.schedule_referenced_source_pretranslation(snapshot, **options))

        with (
            patch.object(survey, "_current_login", return_value=None),
            patch.object(survey, "current_llm_api_key", return_value="synthetic-key") as bound_key,
            patch.object(survey, "LLM_API_KEY", ""),
            patch.object(survey, "require_session_access", return_value=session),
            patch.object(survey, "_report_checkpoints") as checkpoints,
            patch.object(survey, "validate_frozen"),
            patch.object(survey, "_get_prompt_text", return_value="合成"),
            patch.object(survey, "PostwriteRunStore") as store,
            patch.object(survey, "run_postwrite_pipeline", side_effect=writer),
            patch.object(survey, "build_report_charts", return_value={}),
            patch.object(survey, "postwrite_qa_context", return_value=""),
            patch.object(survey, "_session_report_version_payload", return_value={}),
            patch.object(survey, "save_session", side_effect=lambda *args: events.append("session")),
            patch.object(survey, "save_to_history", side_effect=lambda *args: events.append("history")) as archive,
            patch.object(survey, "schedule_referenced_source_pretranslation", side_effect=schedule) as start,
            patch.object(self.html, "_pretranslate", side_effect=blocked),
        ):
            checkpoints.return_value.get.return_value = {"input_snapshot": sample["input_snapshot"]}
            checkpoints.return_value.event.return_value = {"type": "progress"}
            store.return_value.create.return_value = "mock-run"
            try:
                async with asyncio.timeout(5):
                    frames = [frame async for frame in survey._postwrite_report_stream("test-report", object())]
                self.assertIn("report_done", frames[-1])
                self.assertEqual(events[-3:], ["session", "history", "scheduled"])
                self.assertEqual(start.call_args.kwargs["report_id"], "test-report")
                self.assertEqual(start.call_args.args[0]["owner_key"], sample["owner_key"])
                self.assertEqual(start.call_args.args[0]["version"], 1)
                self.assertFalse(jobs[0].done())
                bound_key.return_value = ""
                frames = [frame async for frame in survey._postwrite_report_stream("test-report", object())]
                self.assertIn("report_done", frames[-1])
                start.assert_called_once()
                bound_key.return_value = "synthetic-key"
                archive.side_effect = OSError("模拟归档失败")
                with self.assertRaises(OSError):
                    async for _ in survey._postwrite_report_stream("test-report", object()):
                        pass
                start.assert_called_once()
            finally:
                gate.set()
                await asyncio.gather(*jobs)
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
                          "追问", "观点核验", "XMLHttpRequest", "sessionStorage", "全部原文",
                          "openAllSourcesBtn", "tabAll", "paneAll", "allSearch", "renderAll"):
            self.assertNotIn(forbidden, page)
        for expected in ("中文目录", "玩家档案", "查看外语原文", "右侧连看全部", "上一位", "下一位", "复制 ID",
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
