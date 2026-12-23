"""Synthetic report versions only. No ASGI startup, browser, network or PDF process."""
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from app.core.report_rich_text import PALETTE_CSS, inline_runs


def setUpModule():
    global feishu_client, export_download, export_history, export_html, export_service, report_render, report_versions
    root = unittest.enterModuleContext(tempfile.TemporaryDirectory(prefix="rich-exports-"))
    with patch.dict("os.environ", DATA_DIR=root), patch("dotenv.load_dotenv"):
        from app.integrations import feishu_client
        from app.services import export_download, export_history, export_html, export_service, report_render
        from app.services import report_versions


RICH = '<span data-fg="red" data-bg="light-yellow"><u>~~***重点***~~</u></span>'
DOCUMENT = "\n\n".join((
    "# " + RICH, "## 核心结论", "正文" + RICH, "- " + RICH, "> " + RICH,
    "| 项目 | 备注 |\n| --- | --- |\n| " + RICH + " | 其他 |",
    '`~~行内代码~~`', '~~~text\n~~围栏代码~~\n~~~',
    '<span data-fg="unknown" data-bg="blue" style="color:pink" onclick="bad()">蓝底</span>',
    '<span data-fg="green" data-bg="bad" id="bad">绿字</span>',
    '<u onmouseover="bad()">下划线</u><s>删除</s>',
    '<script>bad()</script>', '<img src="https://example.invalid/" onerror="bad()">',
))


class RichExportTests(unittest.TestCase):
    def test_styles_follow_nested_scope_and_literal_code(self):
        self.assertEqual(inline_runs(
            '**前<u>~~*<span data-bg="blue">中</span>*~~</u>后**'
            '<br>`<u>~~原文~~</u>`&lt;'
        ), [
            ("前", {"bold": True}),
            ("中", {"bold": True, "italic": True, "underline": True,
                   "strikethrough": True, "background_color": 12}),
            ("后", {"bold": True}), ("\n", {}), ("<u>~~原文~~</u>", {"inline_code": True}), ("<", {}),
        ])
        self.assertEqual(inline_runs("普通 [*链接*](https://example.invalid)"), [
            ("普通 ", {}), ("链接", {"italic": True, "link": {"url": "https://example.invalid"}}),
        ])

    def test_palette_matches_platform_stylesheet(self):
        css = Path(__file__).resolve().parents[1].joinpath("static/report-sources.css").read_text(encoding="utf-8")
        rules = [line for line in PALETTE_CSS.splitlines() if line.startswith(('[data-fg="', '[data-bg="'))]
        self.assertEqual(len(rules), 22)
        for rule in rules:
            self.assertIn(rule, css)

    def _check_html(self, page):
        self.assertIn(PALETTE_CSS, page)
        body = page.split("</style>", 1)[-1].split("<script", 1)[0]
        self.assertEqual(body.count('<span data-fg="red" data-bg="light-yellow">'), 5)
        self.assertEqual(body.count("<del>"), 5)
        self.assertEqual(len(re.findall(r"<(?:em|strong)><(?:em|strong)>重点", body)), 5)
        self.assertIn("<u><del>", body)
        self.assertIn("~~行内代码~~", body)
        self.assertIn("~~围栏代码~~", body)
        self.assertIn('<span data-bg="blue">蓝底</span>', body)
        self.assertIn('<span data-fg="green">绿字</span>', body)
        self.assertIn("<u>下划线</u><s>删除</s>", body)
        for unsafe in ('onclick=', 'onmouseover=', 'onerror=', 'id="bad"', 'bad()', 'color:pink', '<img ', 'example.invalid'):
            self.assertNotIn(unsafe, page)

    def test_offline_html_preserves_inert_markup_and_has_no_external_resources(self):
        title, body, players = export_html._prepare({"report_md": DOCUMENT, "kind": "manual"})
        self.assertEqual(title, "重点")
        self._check_html(export_html._document(title, "manual", body, players, 0).decode())

    def test_pdf_uses_safe_printable_body_and_real_palette(self):
        with patch.object(report_render, "html_to_pdf_bytes", side_effect=lambda page: page):
            page = report_render.report_markdown_to_pdf(DOCUMENT)
        self._check_html(page)
        self.assertIn("<title>重点</title>", page)
        self.assertIn("print-color-adjust: exact;", page)
        self.assertIn("-webkit-print-color-adjust: exact;", page)

    def test_formatted_opening_headings_and_tables_reach_feishu_bridge(self):
        md = DOCUMENT.replace("## 核心结论", '## <span data-fg="blue">核心结论</span>')
        section, = report_render._extract_feishu_callout_sections(md)
        self.assertEqual((section["kind"], section["title"]), ("core", "核心结论"))
        body = report_render._prep_feishu_export_md(md)
        imported, replacements = feishu_client._prepare_rich_import(body)
        self.assertNotRegex(imported, r"</?(?:u|span)\b")
        self.assertRegex(imported, r"^# ReportRun")
        self.assertIn("| ReportRun", imported)
        self.assertEqual(sum(item["text_run"]["content"] == "重点"
                             for runs in replacements.values() for item in runs), 5)

    def test_manual_sample_note_is_preserved_once_outside_the_rebuilt_core(self):
        note = '<span data-fg="red">本次调研共收集 10 份有效回复。</span>'
        md = "## 核心结论\n\n" + note + "\n\n**主结论**"
        core, = report_render._extract_feishu_callout_sections(md)
        self.assertNotIn(note, "\n".join(core["lines"]))
        body = report_render._prep_feishu_export_md(md, manual=True, include_disclaimer=False)
        self.assertEqual(body.count(note), 1)
        _, marks = feishu_client._prepare_rich_import(body, preserve_emphasis=True)
        runs = {el["text_run"]["content"]: el["text_run"]["text_element_style"]
                for elements in marks.values() for el in elements}
        self.assertEqual(runs["主结论"], {"bold": True})
        self.assertEqual(runs["本次调研共收集 10 份有效回复。"]["text_color"], 1)


class ManualDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_manual_version_and_both_markdown_downloads(self):
        source = {"report_md": "# 原稿\n\n原文", "mode": "survey"}
        table = ('| 选项 | 占比 |\n| --- | --- |\n| 普通 | 99.5% |\n'
                 '| <span data-fg="green">甲</span> | 0.2% |\n| **乙** | 0.3% |')
        md = "# " + RICH + "\n\n" + RICH + "\n\n" + table
        manual = report_versions.upsert_manual_report_version(source, report_md=md)
        self.assertEqual(manual["title"], "重点")
        selected = report_versions.resolve_report_version(source, "manual")
        self.assertEqual(selected["report_md"], md)
        payload = export_service.prepare_feishu_export_data(selected)
        self.assertTrue(payload["manual"])
        self.assertEqual(payload["report_md"], md)
        self.assertIn(table, report_render._prep_feishu_export_md(md, manual=True))
        self.assertIn('<span data-fg="green">甲</span>', export_html._prepare(selected)[1].render({}))
        with (
            patch.object(export_download, "_get_session_report_source", return_value=selected),
            patch.object(export_history, "get_history_entry", return_value=selected),
        ):
            for data, filename, title in (
                await export_download.prepare_markdown_download("synthetic", "manual"),
                await export_history.prepare_markdown_history_download("synthetic", None, "manual"),
            ):
                self.assertEqual(data.decode().count(RICH), 2)
                self.assertIn(table, data.decode())
                self.assertEqual((filename, title), ("重点", "重点"))
