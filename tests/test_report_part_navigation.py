"""Synthetic coverage for chapter links in report prompts and exports."""
import io
import unittest
from unittest.mock import AsyncMock, patch

from docx import Document

from app.integrations import feishu_client
from app.services import export_service, report_render
from app.services.feishu_evidence_navigation import prepare_wiki_navigation_updates
from app.services.report_engine import _build_writer_core_query, _build_writer_core_review_query
from tests.test_feishu_evidence_navigation import DOC, apply_block_updates, imported_blocks, sample_report, updated_links


URL = f"https://example.invalid/docx/{DOC}"
WIKI_URL = "https://example.invalid/wiki/wiki-test"
REPORT = """# 合成报告

## 核心结论

### 总体判断

**方案 A 是首选**，支持率 **60%**。[查看 Part 3 详情](#part-3)。

### 方案对比

1. 补充依据：[查看 Part 3 案例](#part-3)。

## Part 2 未链接章节

补充内容。

## Part 3 详情

典型玩家案例｜R73：合成案例。
"""


class PartNavigationExportTests(unittest.IsolatedAsyncioTestCase):
    def test_feishu_drops_empty_h1_without_losing_core_lines_or_literal_hashes(self):
        md = (
            "# 报告\n## 核心结论\n第一段\n#\n#   \n   #\t\n第二段\n"
            "## 详细分析\n### 小节\n#标签\n\n```md\n#\n```"
        )
        prepared = report_render._prep_feishu_export_md(md, include_disclaimer=False)
        self.assertEqual(prepared, "## 核心结论\n第一段\n第二段\n## 详细分析\n### 小节\n#标签\n\n```md\n#\n```")
        core, = report_render._extract_feishu_callout_sections(md)
        self.assertEqual(core["lines"], ["第一段", "第二段"])

    def test_empty_imported_h1_keeps_same_text_links_in_their_own_sections(self):
        md = (
            "## 调研背景\n\n调研目的。\n\n*本次调研共收集 8 份有效回复。*\n\n"
            "## 结论一\n\n[查看详情](#part-1)\n\n## 结论二\n\n[查看详情](#part-2)\n\n"
            "## Part 1 分析\n\n## Part 2 案例"
        )
        body, plan = report_render._prepare_feishu_part_navigation(md)
        self.assertIs(plan["allow_partial_resolution"], True)
        blocks = imported_blocks(body.replace("*本次调研", "<h1></h1>\n\n*本次调研"))
        self.assertTrue(any("heading1" in block for block in blocks))
        sources = [b["block_id"] for b in blocks if feishu_client._block_text(b) == "查看详情"]
        targets = [b["block_id"] for b in blocks if feishu_client._block_text(b).startswith("Part ")]
        self.assertEqual(len(sources), 2)
        updates = feishu_client._block_navigation_updates(blocks, DOC, URL, plan)
        self.assertEqual(updated_links(updates), [
            (source, "查看详情", f"{URL}#{target}") for source, target in zip(sources, targets, strict=True)
        ])

    def test_long_report_heading_drift_skips_only_unconfirmed_sources_and_targets(self):
        parts = range(1, 31)
        md = "## 总览\n\n" + "\n\n".join(f"[查看 Part {i}](#part-{i})" for i in parts)
        md += "\n\n" + "\n\n".join(f"## Part {i} 详情" for i in parts)
        body, plan = report_render._prepare_feishu_part_navigation(md)
        body = body.replace("## 总览", "## 导入后的总览").replace("查看 Part 2\n", "文本有改动\n")
        body += "\n\n查看 Part 3\n\n## Part 4 详情\n\n查看  Part 5"
        blocks = imported_blocks(body)
        by_text = {feishu_client._block_text(b): b for b in blocks}
        by_text["查看 Part 5"]["text"]["elements"][0]["text_run"]["content"] = "查看\tPart 5"
        by_text["查看 Part 6"]["text"]["elements"].append({"equation": {}})
        by_text["Part 7 详情"]["heading2"]["elements"].append({"mention_user": {}})
        updates = feishu_client._block_navigation_updates(blocks, DOC, URL, plan)
        self.assertEqual(updated_links(updates), [
            (by_text[f"查看 Part {i}"]["block_id"], f"查看 Part {i}", f"{URL}#{by_text[f'Part {i} 详情']['block_id']}")
            for i in parts if i not in {2, 3, 4, 5, 6, 7}
        ])
        apply_block_updates(blocks, updates)
        self.assertEqual(feishu_client._block_navigation_updates(blocks, DOC, URL, plan), [])

    def test_matching_headings_do_not_make_a_missing_or_duplicate_source_fatal(self):
        md = "## 总览\n\n[查看一](#part-1)\n\n[查看二](#part-1)\n\n## Part 1 详情\n\n查看一"
        body, plan = report_render._prepare_feishu_part_navigation(md)
        for replacement in ("修改后的段落", "查看一\n\n查看一"):
            with self.subTest(replacement=replacement):
                blocks = imported_blocks(body.replace("查看一", replacement, 1))
                updates = feishu_client._block_navigation_updates(blocks, DOC, URL, plan)
                self.assertEqual([label for _, label, _ in updated_links(updates)], ["查看二"])

    def test_heading_drift_does_not_retarget_a_missing_source_to_a_table_cell(self):
        md = (
            "## 总览\n\n[查看一](#part-1)\n\n[查看二](#part-1)\n\n## Part 1 详情\n\n"
            "| 说明 | 内容 |\n| --- | --- |\n| 甲 | 查看一 |"
        )
        body, plan = report_render._prepare_feishu_part_navigation(md)
        blocks = imported_blocks(body.replace("总览", "新增标题").replace("查看一", "改动", 1))
        updates = feishu_client._block_navigation_updates(blocks, DOC, URL, plan)
        self.assertEqual([label for _, label, _ in updated_links(updates)], ["查看二"])

    def test_whitespace_mapping_preserves_runs_and_skips_conflicting_or_missing_links(self):
        md = (
            "## 总览\n\n🧭 说明 [查看一](#part-1)、[查看 Part 2](#part-2)、[查看三](#part-3)。"
            "\n\n## Part 1 甲\n\n## Part 2 乙\n\n## Part 3 丙"
        )
        body, plan = report_render._prepare_feishu_part_navigation(md)
        blocks = imported_blocks(body.replace("Part 3 丙", "其他章节"))
        source = blocks[2]
        other = "https://example.invalid/other"
        source["text"]["elements"] = [
            feishu_client._text_element("  🧭\t  说明  "),
            feishu_client._text_element("查看一", link={"url": other}),
            feishu_client._text_element("、查看  ", bold=True),
            feishu_client._text_element("Part\n2、查看三。 ", italic=True),
        ]
        original = feishu_client._block_text(source)
        target = next(b["block_id"] for b in blocks if feishu_client._block_text(b) == "Part 2 乙")
        updates = feishu_client._block_navigation_updates(blocks, DOC, URL, plan)
        self.assertEqual(updated_links(updates), [
            (source["block_id"], "查看一", other),
            (source["block_id"], "查看  ", f"{URL}#{target}"),
            (source["block_id"], "Part\n2", f"{URL}#{target}"),
        ])
        apply_block_updates(blocks, updates)
        self.assertEqual(feishu_client._block_text(source), original)
        runs = source["text"]["elements"]
        self.assertTrue(runs[3]["text_run"]["text_element_style"]["bold"])
        self.assertTrue(runs[4]["text_run"]["text_element_style"]["italic"])
        self.assertEqual(feishu_client._block_navigation_updates(blocks, DOC, URL, plan), [])

    async def test_no_resolvable_links_logs_only_static_reasons(self):
        md = "## 总览\n\n[查看一](#part-1)\n\n## Part 1 详情"
        body, plan = report_render._prepare_feishu_part_navigation(md)
        blocks = imported_blocks(body.replace("查看一", "private-source"))
        with self.assertRaisesRegex(ValueError, "^no resolvable navigation links$"):
            feishu_client._block_navigation_updates(blocks, DOC, URL, plan)
        with (
            patch.object(feishu_client, "_app_access_token", AsyncMock(return_value="private-token")),
            patch.object(feishu_client.httpx, "AsyncClient"),
            patch.object(feishu_client, "_list_doc_blocks", AsyncMock(side_effect=[blocks, ValueError("private-api-body")])),
            patch.object(feishu_client, "_doc_edit", AsyncMock()) as edit,
            patch.object(feishu_client, "runtime_log") as log,
        ):
            self.assertFalse(await feishu_client.apply_block_navigation(DOC, URL, plan))
            self.assertEqual(log.call_args.kwargs["reason"], "no resolvable navigation links")
            self.assertFalse(await feishu_client.apply_block_navigation(DOC, URL, plan))
            self.assertEqual(log.call_args.kwargs["error"], "ValueError")
            self.assertNotIn("private-", str(log.call_args_list))
            self.assertNotIn(URL, str(log.call_args_list))
            edit.assert_not_awaited()

    async def test_feishu_export_plans_heading_target_alongside_player_cases(self):
        with (
            patch.object(feishu_client, "create_doc_via_bot", AsyncMock(return_value=(URL, DOC, "docx"))) as create,
            patch.object(export_service, "register_exported_navigation", AsyncMock()) as register,
        ):
            self.assertEqual(await export_service._export_to_feishu(REPORT, {}, player_cases=True), URL)

        _, body, _ = create.call_args.args
        options = create.call_args.kwargs
        self.assertTrue(options["player_case_specs"])
        self.assertIn("## Part 3 详情", body)
        self.assertIn("## 未链接章节", body)
        self.assertNotIn("#part-3", body)
        core = next(spec for spec in options["callout_sections"] if spec["kind"] == "core")
        self.assertNotIn("#part-3", "\n".join(core["lines"]))
        register.assert_awaited_once_with(DOC, URL, recipient_open_id="", title="合成报告")

        plan = options["block_navigation"]
        target = next(node for node in plan["nodes"] if node["kind"] == "heading2")
        self.assertEqual(target["text"], "Part 3 详情")
        spans = {
            node["text"][span["start"]:span["end"]]
            for node in plan["nodes"] for span in node["links"] if span["target"] == target["key"]
        }
        self.assertEqual(spans, {"查看 Part 3 详情", "查看 Part 3 案例"})

        # Simulate the final Feishu tree with the core text rebuilt inside a callout.
        blocks = imported_blocks(body)
        document = blocks[0]
        opening = next(i for i, block in enumerate(blocks) if feishu_client._block_text(block) == "核心结论")
        chapter = next(i for i, block in enumerate(blocks) if feishu_client._block_text(block) == "未链接章节")
        callout = {"block_id": "core-callout", "parent_id": DOC, "callout": {}, "children": []}
        core_children = feishu_client._core_callout_children(core["lines"])
        for index, child in enumerate(core_children):
            child.update(block_id=f"core-child-{index}", parent_id=callout["block_id"])
            callout["children"].append(child["block_id"])
        blocks[opening + 1:chapter] = [callout, *core_children]
        document["children"] = [block["block_id"] for block in blocks[1:] if block.get("parent_id") == DOC]

        target_block = next(block for block in blocks if feishu_client._block_text(block) == target["text"])
        updates = feishu_client._block_navigation_updates(blocks, DOC, URL, plan)
        links = updated_links(updates)
        self.assertEqual({label for _, label, _ in links}, spans)
        self.assertEqual({url for _, _, url in links}, {f"{URL}#{target_block['block_id']}"})
        self.assertTrue(all(source in callout["children"] for source, _, _ in links))
        apply_block_updates(blocks, updates)
        wiki_updates = prepare_wiki_navigation_updates(blocks, DOC, URL, WIKI_URL)["updates"]
        self.assertEqual(updated_links(wiki_updates), [
            (source, label, f"{WIKI_URL}#{target_block['block_id']}") for source, label, _ in links
        ])
        apply_block_updates(blocks, wiki_updates)
        self.assertEqual(prepare_wiki_navigation_updates(blocks, DOC, URL, WIKI_URL)["updates"], [])

    async def test_chapter_and_existing_evidence_plans_are_both_passed_to_feishu(self):
        report = sample_report().replace("设计 A 的总体评价更高", "设计 A 的总体评价更高 [查看 Part 3 详情](#part-3)")
        report += "\n## Part 3 详情\n\n详细内容。"
        with (
            patch.object(feishu_client, "create_doc_via_bot", AsyncMock(return_value=(URL, DOC, "docx"))) as create,
            patch.object(export_service, "register_exported_navigation", AsyncMock()) as register,
        ):
            await export_service._export_to_feishu(report, {})
        _, body, _ = create.call_args.args
        evidence_plan, part_plan = create.call_args.kwargs["block_navigation"]
        blocks = imported_blocks(body)
        for plan, label in ((evidence_plan, "[E1]"), (part_plan, "查看 Part 3 详情")):
            updates = feishu_client._block_navigation_updates(blocks, DOC, URL, plan)
            self.assertIn(label, {text for _, text, _ in updated_links(updates)})
            apply_block_updates(blocks, updates)
        wiki_updates = prepare_wiki_navigation_updates(blocks, DOC, URL, WIKI_URL)["updates"]
        shared_block = next(request for request in wiki_updates if "查看 Part 3 详情" in str(request))
        wiki_links = {text: url for _, text, url in updated_links([shared_block])}
        for label in ("[E1]", "查看 Part 3 详情"):
            self.assertTrue(wiki_links[label].startswith(f"{WIKI_URL}#"))
        register.assert_awaited_once()

    def test_table_chapter_link_becomes_text_without_affecting_other_chapter_links(self):
        table = "| 对象 | 核心结论与代表特征 |\n| --- | --- |\n| A | [查看 Part 4 详情](#part-4) |"
        target = "\n\n## Part 4 详情\n\n合成详情。"
        clean_table = table.replace("[查看 Part 4 详情](#part-4)", "查看 Part 4 详情")
        body, plan = report_render._prepare_feishu_part_navigation(table + target)
        self.assertEqual(body, clean_table + target)
        self.assertIsNone(plan)

        source = (
            "## 核心结论\n\n### 方案对比\n\n" + table
            + "\n\n1. **证据** [正文跳转](#part-4)。\n> *合成口径说明。*"
            + target
        )
        prepared = report_render._prep_feishu_export_md(source, include_disclaimer=False)
        body, plan = report_render._prepare_feishu_part_navigation(prepared)
        self.assertIn(clean_table, body)
        self.assertIn("### 方案对比", body)
        self.assertIn("。\n\n> *合成口径说明。*", body)
        updates = feishu_client._block_navigation_updates(imported_blocks(body), DOC, URL, plan)
        self.assertEqual([label for _, label, _ in updated_links(updates)], ["正文跳转"])

    def test_missing_or_ambiguous_targets_keep_the_label_as_text(self):
        source = "## 核心结论\n\n[查看 Part 3 详情](#part-3)"
        for suffix in ("", "\n\n### Part 3 非二级标题", "\n\n## Part 3 第一处\n\n## Part 3 第二处"):
            with self.subTest(suffix=suffix):
                body, plan = report_render._prepare_feishu_part_navigation(source + suffix)
                self.assertIn("查看 Part 3 详情", body)
                self.assertNotIn("#part-3", body)
                self.assertIsNone(plan)


class PartLinkRenderingTests(unittest.TestCase):
    def test_word_and_pdf_render_the_label_as_plain_text(self):
        doc = Document(io.BytesIO(report_render.markdown_to_docx(REPORT)))
        docx_text = "\n".join(paragraph.text for paragraph in doc.paragraphs)
        self.assertIn("查看 Part 3 详情", docx_text)
        self.assertNotIn("[查看 Part 3 详情]", docx_text)
        self.assertNotIn("#part-3", docx_text)
        with patch.object(report_render, "html_to_pdf_bytes", return_value=b"%PDF-test") as render:
            self.assertEqual(report_render.report_markdown_to_pdf(REPORT), b"%PDF-test")
        html = render.call_args.args[0]
        self.assertIn("查看 Part 3 详情。", html)
        self.assertNotIn("#part-3", html)
        self.assertNotIn(">查看 Part 3 详情</a>", html)

    def test_markdown_export_keeps_external_links_and_literal_code(self):
        link = "[查看 Part 3 详情](#part-3)"
        source = f"{REPORT}\n[外部来源](https://example.invalid)\n\n`{link}`\n\n```md\n{link}\n```"
        md = report_render._prep_export_md(source)
        self.assertIn("支持率 **60%**。查看 Part 3 详情。", md)
        self.assertIn("[外部来源](https://example.invalid)", md)
        self.assertEqual(md.count(link), 2)


class PartLinkPromptTests(unittest.TestCase):
    def test_draft_and_review_prompts_require_highlights_and_chapter_links(self):
        draft = _build_writer_core_query([{"i": 3, "name": "详情"}], has_bug=False)
        review = _build_writer_core_review_query(None, has_bug=False)
        for prompt in (draft, review):
            with self.subTest(prompt=prompt[:40]):
                self.assertIn("`### 总体判断` 每段用 `**加粗**`", prompt)
                self.assertIn("首选/排除对象和关键支撑指标", prompt)
                self.assertIn("不得整段加粗", prompt)
                self.assertIn("超过 5 项", prompt)
                self.assertIn("不得整串罗列", prompt)
                self.assertIn("Top 2~3 高频方向", prompt)
                self.assertIn("2~3 个有证据的代表案例", prompt)
                self.assertIn("多个并列对象", prompt)
                self.assertIn("优先使用简洁的 Markdown 对比表格", prompt)
                self.assertIn("| 对象 | 核心结论与代表特征 |", prompt)
                self.assertIn("表格单元格同样不得整串罗列长名单", prompt)
                self.assertIn("[查看 Part 6 完整名单与听感](#part-6)", prompt)
                self.assertIn("正文中真实存在", prompt)
