"""Synthetic in-memory QA uploads, layout contracts and Markdown output."""
import base64
from io import BytesIO
import json
import unittest
from unittest.mock import AsyncMock, patch

import openpyxl
from pydantic import ValidationError

from app.core import config, parsing
from app.schemas.requests import HistoryQARequest, QAAttachment, QARequest
from app.services import qa_templates as templates, qa_workbench


# Blank 1×1 test images. No questionnaire or screenshot data.
_PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4AWJiYGBgAAAAAP//"
        "XRcpzQAAAAZJREFUAwAADwADJDd96QAAAABJRU5ErkJggg==")
_JPEG = ("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgK"
         "CgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/2wBDAQMDAwQDBAgEBAgQCwkL"
         "EBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBD/wAAR"
         "CAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAn/xAAUEAEAAAAAAAAAAAAA"
         "AAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAAAP/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAM"
         "AwEAAhEDEQA/AJVAA//Z")
_WEBP = "UklGRiQAAABXRUJQVlA4IBgAAAAwAQCdASoBAAEAAUAmJaQAA3AA/v02aAA="
_XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_LAYOUT = {"heading": 2, "bullet": "number", "indent": 2, "quote": "block",
           "count": "brackets", "bold": True, "columns": []}


def _image(ext="png", mime="image/png", encoded=_PNG):
    return {"kind": "image", "name": "样式." + ext, "mime_type": mime, "data_base64": encoded}


def _table(content=b"A,B\n", name="demo.csv", mime="text/csv"):
    return {"kind": "table", "name": name, "mime_type": mime,
            "data_base64": base64.b64encode(content).decode("ascii")}


def _workbook():
    book = openpyxl.Workbook()
    output = BytesIO()
    try:
        book.active.append(["核心观点", "人数", "占比", "原话"])
        for _ in range(7):
            book.active.append(["旧模板", 999, "99%", "旧话\n第二行"])
        book.save(output)
        return output.getvalue()
    finally:
        book.close()


class AttachmentTests(unittest.TestCase):
    def test_both_endpoints_preserve_old_payload_and_apply_per_kind_limits(self):
        images = [_image(), _image("JPG", "image/jpeg", _JPEG), _image("webp", "image/webp", _WEBP)]
        for request, key in ((QARequest, "session_id"), (HistoryQARequest, "history_id")):
            args = {key: "synthetic", "question": "按这个格式整理"}
            old = request(**args)
            self.assertIsNone(old.version)
            self.assertEqual(old.attachments, [])
            current = request(**args, version=2, attachments=images + [_table()])
            self.assertEqual(current.version, 2)
            self.assertEqual(len(current.attachments), 4)
            for invalid in (images + [_image()], [_table(), _table()], images + [_table(), _table()]):
                with self.subTest(request=request.__name__, total=len(invalid)), self.assertRaises(ValidationError):
                    request(**args, attachments=invalid)

    def test_rejects_bad_signatures_mime_paths_base64_and_extra_fields(self):
        invalid = [
            _image("png", "image/jpeg"), _image("gif"), _image("jpg", "image/jpeg", _PNG),
            _image("png", "image/png", "bm90LWFuLWltYWdl"), _image(encoded="%%%"), _image(encoded=""),
            _image(encoded="data:image/png;base64," + _PNG), {**_image(), "name": "../test.png"},
            {**_image(), "unexpected": "ignored?"}, {**_image(), "kind": "table"},
            _table(b"\x00not-csv"), _table(b"not-a-workbook", "fake.xlsx", _XLSX_TYPE),
            _table(b"A", "bad.xls", "application/vnd.ms-excel"),
        ]
        for i, value in enumerate(invalid):
            with self.subTest(example=i), self.assertRaises(ValidationError):
                QAAttachment.model_validate(value)

    def test_decoded_byte_limit_applies_even_when_base64_lengths_match(self):
        limit = config.QA_ATTACHMENT_MAX_BYTES
        self.assertEqual(limit, 5 * 1024 * 1024)
        allowed = _table(b"A,B\n" * (limit // 4))
        oversized = _table(b"A,B\n" * (limit // 4) + b"\n")
        self.assertEqual(len(allowed["data_base64"]), len(oversized["data_base64"]))
        QAAttachment.model_validate(allowed)
        with self.assertRaises(ValidationError):
            QAAttachment.model_validate(oversized)
        large_image = base64.b64encode(base64.b64decode(_PNG) + bytes(limit)).decode("ascii")
        with self.assertRaises(ValidationError):
            QAAttachment.model_validate(_image(encoded=large_image))

    def test_only_names_types_and_column_labels_are_in_attachment_metadata(self):
        request = QARequest(session_id="synthetic", question="填表", attachments=[
            _image(), _table(_workbook(), "模板.XLSX", _XLSX_TYPE)])
        meta, images, template = templates.parse_attachments(request.attachments)
        self.assertEqual(meta, [{"kind": "image", "name": "样式.png"},
                                {"kind": "table", "name": "模板.XLSX", "columns": template["columns"]}])
        self.assertEqual(images, [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + _PNG}}])
        self.assertNotIn(_PNG, repr(request))
        self.assertEqual(templates.parse_attachments([]), ([], [], {}))


class ImageInspectionResponseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.logs = self.enterContext(patch.object(qa_workbench, "runtime_log"))
        self.model = self.enterContext(patch.object(qa_workbench, "call_model", new_callable=AsyncMock))
        self.enterContext(patch.object(qa_workbench, "prepare_glossary_messages", lambda messages: messages))
        self.enterContext(patch.object(qa_workbench, "business_model_key", return_value="survey.qa"))
        self.work = qa_workbench.QAWorkbench({}, "核对截图", progress=lambda *_: None, direct=None)

    async def test_ask_unwraps_paired_fences_and_preserves_strict_json_validation(self):
        fence = "\x60" * 3
        payload = {"role": "reference", "excerpt": f"BR {fence} 游戏"}
        raw = json.dumps(payload)
        for text in (raw, f"{fence}\n{raw}\n{fence}", f"  {fence}JSON\r\n{raw}\r\n{fence}  ", f"{fence}json {raw} {fence}"):
            self.model.return_value = (text, "synthetic")
            with self.work.stage("读取截图内容", 1) as diag:
                self.assertEqual(await self.work.ask(templates.IMAGE_INSPECT_PROMPT, {}, diag), payload)
        for text in (f"{fence}json\n{raw}", f"说明\n{fence}{raw}{fence}", f'{fence}json\n{{"x":1,"x":2}}\n{fence}'):
            self.model.return_value = (text, "synthetic")
            with self.assertRaisesRegex(ValueError, "未返回完整结构"), self.work.stage("读取截图内容", 1) as diag:
                await self.work.ask(templates.IMAGE_INSPECT_PROMPT, {}, diag)

    async def test_inspection_failure_logs_only_fixed_codes_and_no_image_data(self):
        for payload, code in (
            ({"role": "私密文字"}, "bad_role"),
            ({"role": "reference", "focus": "私密文字"}, "empty_content"),
            ({"role": "reference", "summary": "私密文字", "excerpt": _PNG}, "blocked_encoding"),
            ({"role": "template", "layout": {**_LAYOUT, "columns": ["私密文字 999 人"]}}, "bad_layout"),
        ):
            self.model.return_value = (json.dumps(payload, ensure_ascii=False), "synthetic")
            with self.assertRaises(templates.ImageInspectionError):
                await self.work.run([QAAttachment(**_image())])
            self.assertEqual(self.logs.call_args.kwargs["code"], code)
        for secret in ("私密文字", _PNG, "data:image"):
            self.assertNotIn(secret, str(self.logs.call_args_list))


class TemplateTests(unittest.TestCase):
    def test_reference_inspection_preserves_claim_and_focus_as_plain_text(self):
        context = {"summary": "报告局部截图", "excerpt": "图中写着 23 人\n提到 BR 游戏。",
                   "focus": "是否实际指 BR 游戏而非其他玩法？"}
        result = templates.validate_image_inspection({"role": "reference", "image_context": context})
        self.assertEqual(result, {"role": "reference", "image_context": {
            **context, "excerpt": "图中写着 23 人 提到 BR 游戏。"}})
        self.assertNotIn("layout", result)
        for key, length in (("summary", 300), ("excerpt", 1200), ("focus", 240)):
            expected = {"role": "reference", "image_context": {
                **context, "excerpt": "图中写着 23 人 提到 BR 游戏。", key: "字" * length}}
            for suffix in ("", "超出"):
                maximum = {"role": "reference", "image_context": {**context, key: "字" * length + suffix}}
                self.assertEqual(templates.validate_image_inspection(maximum), expected)
            for invalid in (23, {}, _PNG, "data:image", "base64,abc", "[链接](javascript:void(0))",
                            '<a href="data:text/html,abc">链接</a>', "java&#x73;cript:alert(1)",
                            "图\x00片", "字" * length + "data:image/png;base64,abc"):
                with self.subTest(field=key, kind=type(invalid)), self.assertRaises(ValueError):
                    templates.validate_image_inspection({"role": "reference", "image_context": {**context, key: invalid}})

    def test_flat_and_nested_references_fill_missing_fields_without_inventing_quotes(self):
        excerpt = "BR 游戏和搜打撤的区别" * 20
        for fields, expected in (
            ({"summary": "核对玩法"}, {"summary": "核对玩法", "excerpt": "", "focus": "核对玩法"}),
            ({"excerpt": excerpt, "focus": " \n "},
             {"summary": excerpt[:150], "excerpt": excerpt, "focus": excerpt[:120]}),
            ({"summary": "字" * 301, "excerpt": "原文", "focus": None},
             {"summary": "字" * 300, "excerpt": "原文", "focus": "字" * 240}),
            ({"summary": "对比", "excerpt": "<b>BR</b> &lt;3 [玩法](说明)", "focus": "核对人数"},
             {"summary": "对比", "excerpt": "BR <3 [玩法](说明)", "focus": "核对人数"}),
        ):
            for payload in (fields, {"image_context": fields}):
                result = templates.validate_image_inspection({"role": "reference", **payload})
                self.assertEqual(result, {"role": "reference", "image_context": expected})

    def test_empty_or_focus_only_reference_has_no_readable_source(self):
        for fields in ({}, {"focus": "这是真的吗？"}, {"summary": " \n ", "excerpt": "<br>"}):
            with self.assertRaises(templates.ImageInspectionError) as failure:
                templates.validate_image_inspection({"role": "reference", "image_context": fields})
            self.assertEqual(failure.exception.code, "empty_content")

    def test_inspection_keeps_template_and_reference_contracts_disjoint(self):
        context = {"summary": "旧报告", "excerpt": "旧样本 999 人", "focus": "核对人数"}
        reference = {"role": "reference", "image_context": context}
        template = {"role": "template", "layout": {**_LAYOUT, "columns": ["观点", "提及人数"]}}
        result = templates.validate_image_inspection(template)
        self.assertEqual(result, template)
        self.assertEqual(templates.render_layout(result["layout"], [{"label": "体验", "people": "2 人"}]),
                         "| 观点 | 提及人数 |\n| --- | --- |\n| 体验 | 2 人 |")
        for invalid in (None, [], {}, _LAYOUT, {**reference, "role": "answer"},
                        {**reference, "layout": _LAYOUT}, {**reference, "image_context": "BR"},
                        {**reference, "summary": "不能混用两种结构"},
                        {**reference, "image_context": {**context, "data_base64": _PNG}},
                        {**template, "image_context": context}, {**template, "layout": None},
                        {**template, "layout": {**_LAYOUT, "columns": ["旧样本 999 人"]}},
                        {**template, "layout": {**_LAYOUT, "excerpt": "旧样本 999 人"}}):
            with self.assertRaises(ValueError):
                templates.validate_image_inspection(invalid)

    def test_csv_and_xlsx_examples_are_type_only_and_capped_without_changing_default_parser(self):
        text = '核心观点,人数,占比,原话\n' + '旧模板,999,99%,"旧话\n第二行"\n' * 7
        for name, content in [("demo.csv", text.encode("utf-8-sig")), ("demo.CSV", text.encode("gbk")),
                              ("demo.xlsx", _workbook())]:
            with self.subTest(name=name):
                self.assertEqual(len(parsing._parse_file(name, content)), 8)
                self.assertEqual(templates.parse_table_template(name, content), {
                    "columns": ["核心观点", "人数", "占比", "原话"],
                    "examples": [["文本", "数字", "百分比", "多行文本"]] * 5,
                })

    def test_rejects_invalid_headers_corrupt_or_oversized_workbooks(self):
        for content in (b"", b" , ", b"A,,C", b"X" * 129, b",".join([b"A"] * (config.QA_TEMPLATE_MAX_COLUMNS + 1))):
            with self.assertRaises(ValueError):
                templates.parse_table_template("bad.csv", content)
        with self.assertRaises(ValueError):
            templates.parse_table_template("fake.xlsx", b"PK\x03\x04not-a-workbook")
        with patch.object(config, "QA_XLSX_EXPANDED_BYTES", 1), patch.object(parsing, "_parse_file") as parse:
            with self.assertRaises(ValueError):
                templates.parse_table_template("demo.xlsx", _workbook())
            parse.assert_not_called()

    def test_layout_is_a_closed_contract_and_selects_required_tools(self):
        self.assertEqual(templates.validate_layout(_LAYOUT.copy()), _LAYOUT)
        for changes in ({"heading": True}, {"heading": 7}, {"indent": -1}, {"indent": 9}, {"bold": 1},
                        {"bullet": "old content"}, {"count": "999人"}, {"quote": "html"}, {"columns": ["旧数据999"]},
                        {"columns": ["<img>"]}, {"sample": "旧样例"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                templates.validate_layout({**_LAYOUT, **changes})
        self.assertEqual(templates.needs_tools(_LAYOUT, "按截图整理"), (True, True))
        self.assertEqual(templates.needs_tools({"columns": ["观点", "人数/占比", "原话"]}, ""), (True, True))
        self.assertEqual(templates.needs_tools({}, "找遗漏观点"), (True, False))
        self.assertEqual(templates.needs_tools({}, "找玩家 ID 和译文"), (False, True))
        self.assertEqual(templates.needs_tools({}, "总结"), (False, False))

    def test_known_columns_override_writer_values_and_escape_markdown(self):
        columns = ["一级分类", "核心观点", "提及人数/占比", "代表原话(含ID)"]
        records = [{"label": "反馈|建议", "both": "2 人 / 50%", "quotes": "P01 <b>\nP02 *原话*"}]
        self.assertTrue(templates.needs_writing({"columns": columns}, records))
        self.assertFalse(templates.needs_writing({"columns": columns[1:]}, records))
        extra = templates.validate_fill({"rows": [["体验", "错误标签", "错误数字", "错误引用"]]},
                                        columns, records, "2 人 / 50%")
        self.assertEqual(templates.render_layout({"columns": columns}, records, extra),
                         "| 一级分类 | 核心观点 | 提及人数/占比 | 代表原话(含ID) |\n"
                         "| --- | --- | --- | --- |\n"
                         r"| 体验 | 反馈\|建议 | 2 人 / 50% | P01 &lt;b&gt;<br>P02 \*原话\* |")

    def test_table_and_sections_have_separate_validators_and_reject_unverified_numbers(self):
        columns, evidence = ["结论", "比例"], "首选占比 25%"
        rows = [["首选", "25%"]]
        self.assertEqual(templates.validate_fill({"rows": rows}, columns, [], evidence), rows)
        for payload in ({"rows": []}, {"rows": rows * 2}, {"rows": [["缺列"]]}, {"rows": [["旧值", "98%"]]},
                        {"rows": [["data:image/png;base64,XX", "25%"]]}, {"sections": []}):
            with self.assertRaises(ValueError):
                templates.validate_fill(payload, columns, [{}], evidence)
        sections = {"sections": [{"title": "总结", "items": ["首选占比 25%"]}]}
        self.assertEqual(templates.validate_fill(sections, [], [], evidence),
                         [{"title": "总结", "label": "首选占比 25%"}])
        for payload in ({"rows": rows}, {"sections": []}, {"sections": [{"title": "旧", "items": ["98%"]}]}):
            with self.assertRaises(ValueError):
                templates.validate_fill(payload, [], [], evidence)

    def test_screenshot_layout_renders_hierarchy_counts_and_quoted_lines(self):
        records = [{"title": "体验", "label": "卡顿", "people": "2 人", "quotes": "P01 慢\nP02 卡"},
                   {"title": "体验", "label": "操作", "people": "1 人"},
                   {"title": "建议", "label": "优化", "people": "3 人"}]
        self.assertEqual(templates.render_layout(_LAYOUT, records),
                         "## 体验\n\n1. **卡顿** （2 人）\n\n  > P01 慢\n\n  > P02 卡\n\n"
                         "2. **操作** （1 人）\n\n## 建议\n\n1. **优化** （3 人）")
