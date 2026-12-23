"""Synthetic report blocks only. The import protocol is simulated entirely in memory."""
import json
import unittest
from copy import deepcopy
from unittest.mock import AsyncMock, patch

import httpx

with patch("dotenv.load_dotenv"):
    from app.integrations import feishu_client as feishu


EMPHASIS = '<span data-fg="red" data-bg="light-yellow"><u>~~***重点***~~</u></span>'
FULL_STYLE = {
    "text_color": 1, "background_color": 3, "bold": True,
    "italic": True, "underline": True, "strikethrough": True,
}


def _runs(block):
    key = next(key for key in feishu._TEXT_BLOCK_KEYS if key in block)
    return [element["text_run"] for element in block[key]["elements"]]


class RichTextTests(unittest.TestCase):
    def test_inline_nested_styles_and_whitelist(self):
        content = (
            '前<span data-fg="green" data-bg="dark-gray">外' + EMPHASIS + '后</span>'
            '<span data-fg="bad" data-bg="bad" onclick="bad()">无色</span>'
        )
        runs = feishu._markdown_inline_elements(content)
        self.assertEqual(runs, [
            feishu._text_element("前"),
            feishu._text_element("外", text_color=4, background_color=15),
            feishu._text_element("重点", **FULL_STYLE),
            feishu._text_element("后", text_color=4, background_color=15),
            feishu._text_element("无色"),
        ])
        self.assertEqual(feishu._markdown_inline_elements(EMPHASIS, {"text_color": 7}), [
            feishu._text_element("重点", **FULL_STYLE),
        ])

    def test_all_foreground_and_background_ids(self):
        names = ["red", "orange", "yellow", "green", "blue", "purple"]
        foreground = [*names, "gray"]
        background = [*(f"light-{name}" for name in names), "gray", *names, "light-gray", "dark-gray"]
        for attribute, key, palette in (
            ("data-fg", "text_color", foreground),
            ("data-bg", "background_color", background),
        ):
            for number, color in enumerate(palette, 1):
                with self.subTest(attribute=attribute, color=color):
                    elements = feishu._markdown_inline_elements(f'<span {attribute}="{color}">色</span>')
                    self.assertEqual(elements, [feishu._text_element("色", **{key: number})])

    def test_original_markdown_and_literal_code_are_untouched(self):
        markdown = (
            "正文 **粗体**\r\n\r\n> *整段斜体声明*\r\n"
            "~~~text\r\n~~字面内容~~\r\n~~~\r\n`~~示例~~`"
        )
        self.assertEqual(feishu._prepare_rich_import(markdown), (markdown, {}))

    def test_split_and_combined_markers_do_not_overwrite_adjacent_runs(self):
        markdown, replacements = feishu._prepare_rich_import("  - *文字*\n> 1. ~~文字~~")
        left, right = replacements
        self.assertEqual(markdown, f"  - {left}\n> 1. {right}")
        elements = [
            feishu._text_element("前" + left[:10], bold=True),
            feishu._text_element(left[10:] + " " + right + "后", underline=True),
        ]
        block = {"block_id": "a", "text": {"elements": elements}}
        update, = feishu._rich_import_updates([block], replacements)
        self.assertEqual(update["update_text_elements"]["elements"], [
            feishu._text_element("前", bold=True), feishu._text_element("文字", italic=True),
            feishu._text_element(" ", underline=True), feishu._text_element("文字", strikethrough=True),
            feishu._text_element("后", underline=True),
        ])
        for blocks in ([], [block, block]):
            with self.assertRaises(RuntimeError):
                feishu._rich_import_updates(blocks, replacements)

    def test_semantic_styles_never_replace_explicit_colors(self):
        content = '<span data-fg="blue" data-bg="light-gray">P0｜优先</span>'
        block = {"block_id": "p", **feishu._text_block(content)}
        updated = feishu._apply_semantic_text_styles(block)["update_text_elements"]["elements"]
        self.assertEqual(updated, [
            feishu._text_element("P0｜", text_color=5, background_color=14, bold=True),
            feishu._text_element("优先", text_color=5, background_color=14),
        ])
        label = feishu._report_label(feishu._text_block(
            '<span data-fg="red" data-bg="light-yellow">本节总结：</span>'
        ), "本节总结：", 5)
        self.assertEqual(_runs(label)[0]["text_element_style"], {
            "text_color": 1, "background_color": 3, "bold": True,
        })


class RichImportTests(unittest.IsolatedAsyncioTestCase):
    async def test_bot_import_restores_blocks_before_cards_styles_and_transfer(self):
        markdown = (
            f"## 核心结论\n\n### {EMPHASIS}\n\n1. {EMPHASIS}\n\n"
            f"## {EMPHASIS}\n\n正文{EMPHASIS}\n\n- {EMPHASIS}\n\n"
            '> <span data-fg="blue" data-bg="gray">~~引语~~</span>\n\n'
            '| <span data-fg="purple" data-bg="dark-gray">表头</span> | 普通列 |\n'
            '| --- | --- |\n'
            f"| {EMPHASIS} | <u>A\\|B</u> |\n"
        )
        # Keep table and quote descendants separate, as in Feishu's flat block listing.
        blocks = {}
        uploaded = []
        transferred = []

        def add(name, key, content, parent="doc"):
            blocks[name] = {"block_id": name, "parent_id": parent,
                            key: {"elements": [feishu._text_element(content)]}}

        def handler(request):
            path = request.url.path
            data = {}
            if path.endswith("/files/upload_all"):
                body = request.content.decode("utf-8")
                uploaded.append(body)
                tags = feishu._IMPORT_MARKER.findall(body)
                add("core", "heading2", "核心结论")
                add("sub", "text", tags[0])
                add("ordered", "ordered", tags[1])
                add("chapter", "heading2", tags[2])
                add("paragraph", "text", tags[3])
                add("bullet", "bullet", tags[4])
                blocks["quote"] = {"block_id": "quote", "parent_id": "doc", "quote_container": {}}
                add("quoted", "text", tags[5], "quote")
                blocks["table"] = {
                    "block_id": "table", "parent_id": "doc", "block_type": 31,
                    "table": {"property": {"column_size": 2}, "cells": ["a", "b", "c", "d"]},
                }
                for cell, text in zip("abcd", [tags[6], "普通列", tags[7], tags[8]]):
                    blocks[cell] = {"block_id": cell, "parent_id": "table", "block_type": 32}
                    add("p" + cell, "text", text, cell)
                data = {"file_token": "mockfile"}
            elif path.endswith("/import_tasks"):
                data = {"ticket": "mockticket"}
            elif path.endswith("/import_tasks/mockticket"):
                data = {"result": {"job_status": 0, "token": "doc", "type": "docx"}}
            elif path.endswith("/blocks"):
                data = {"items": list(blocks.values())}
            elif path.endswith("/batch_update"):
                for change in json.loads(request.content)["requests"]:
                    if "update_text_elements" in change:
                        block = blocks[change["block_id"]]
                        key = next(k for k in feishu._TEXT_BLOCK_KEYS if k in block)
                        block[key]["elements"] = change["update_text_elements"]["elements"]
            elif path.endswith("/transfer_owner"):
                transferred.append(deepcopy(blocks))
            else:
                raise AssertionError(path)
            return httpx.Response(200, json={"code": 0, "data": data})

        client = httpx.AsyncClient
        sections = [{"title": "核心结论", "lines": [f"### {EMPHASIS}", f"1. {EMPHASIS}"]}]
        with (
            patch.object(feishu, "_app_access_token", AsyncMock(return_value="mock")),
            patch.object(feishu.httpx, "AsyncClient",
                         side_effect=lambda **_: client(transport=httpx.MockTransport(handler))),
            patch.object(feishu, "_replace_report_blocks", AsyncMock(return_value=True)) as replace,
            patch.object(feishu, "runtime_log"),
        ):
            await feishu.create_doc_via_bot(
                "合成报告", markdown, "mock-owner", callout_sections=sections, apply_report_format=True,
            )
        self.assertNotRegex(uploaded[0], r"</?(?:span|u)\b|~~|\*\*\*")
        self.assertIn("| --- | --- |", uploaded[0])
        self.assertEqual(len(transferred), 1)
        self.assertNotRegex(repr(transferred), r"ReportRun|</?(?:span|u)\b")
        for name in ("sub", "ordered", "chapter", "paragraph", "bullet", "pc"):
            self.assertEqual(_runs(blocks[name])[-1], feishu._text_element("重点", **FULL_STYLE)["text_run"])
        self.assertEqual(feishu._block_text(blocks["paragraph"]), "正文重点")
        self.assertEqual(_runs(blocks["quoted"])[0]["text_element_style"], {
            "text_color": 5, "background_color": 7, "strikethrough": True, "italic": True,
        })
        self.assertEqual(_runs(blocks["pa"])[0]["text_element_style"], {
            "text_color": 6, "background_color": 15, "bold": True,
        })
        self.assertEqual(_runs(blocks["pd"]), [feishu._text_element("A|B", underline=True)["text_run"]])
        card, heading, item = replace.await_args.kwargs["descendants"]
        self.assertIn("callout", card)
        for child in (heading, item):
            self.assertEqual(_runs(child)[0]["text_element_style"], FULL_STYLE)

    async def test_rejected_or_unconfirmed_update_stops_export(self):
        imported, replacements = feishu._prepare_rich_import(EMPHASIS)
        block = {"block_id": "a", "text": {"elements": [feishu._text_element(imported)]}}
        for code in (1770001, 0):
            with (
                self.subTest(code=code),
                patch.object(feishu.httpx, "AsyncClient", return_value=AsyncMock()),
                patch.object(feishu, "_list_doc_blocks", AsyncMock(return_value=[block])),
                patch.object(feishu, "_doc_edit", AsyncMock(return_value={"code": code})),
                patch.object(feishu, "runtime_log") as log,
                self.assertRaisesRegex(RuntimeError, "文字格式未能完整恢复"),
            ):
                await feishu._restore_rich_import("doc", "mock", replacements)
            self.assertNotIn(imported, repr(log.call_args_list))
            self.assertNotIn("重点", repr(log.call_args_list))

    async def test_user_import_accepts_equivalent_split_runs(self):
        async def upload(token, name, content):
            marker = content.decode("utf-8")
            block = {"block_id": "id", "text": {"elements": [feishu._text_element(marker)]}}
            restored = {"block_id": "id", "text": {"elements": [
                feishu._text_element(letter, **FULL_STYLE) for letter in "重点"
            ]}}
            listing.side_effect = [[block], [restored]]
            return "mockfile"

        with (
            patch.object(feishu, "_upload_md", side_effect=upload),
            patch.object(feishu, "_import_task", AsyncMock(return_value="ticket")),
            patch.object(feishu, "_poll_import", AsyncMock(return_value={"token": "doc"})),
            patch.object(feishu.httpx, "AsyncClient", return_value=AsyncMock()),
            patch.object(feishu, "_list_doc_blocks", new_callable=AsyncMock) as listing,
            patch.object(feishu, "_doc_edit", AsyncMock(return_value={"code": 0})),
            patch.object(feishu, "runtime_log"),
        ):
            _, doc = await feishu.create_doc_as_user("合成", EMPHASIS, "mock")
            self.assertEqual(doc, "doc")
