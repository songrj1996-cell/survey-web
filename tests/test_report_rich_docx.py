"""Check the actual in-memory Word package without starting the web application."""
from io import BytesIO
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from docx.oxml.ns import qn


def setUpModule():
    global markdown_to_docx
    root = unittest.enterModuleContext(tempfile.TemporaryDirectory(prefix="rich-docx-"))
    with patch.dict("os.environ", DATA_DIR=root), patch("dotenv.load_dotenv"):
        from app.services.report_render import markdown_to_docx


def _document(markdown):
    with ZipFile(BytesIO(markdown_to_docx(markdown))) as package:
        return ElementTree.fromstring(package.read("word/document.xml"))


def _runs(root):
    return {
        "".join(t.text or "" for t in run.iter(qn("w:t"))): run
        for run in root.iter(qn("w:r"))
    }


class RichWordExportTests(unittest.TestCase):
    def test_nested_formats_in_blocks_and_escaped_table_cells(self):
        def rich(text):
            return f'**~~*<u><span data-fg="red" data-bg="light-yellow">{text}</span></u>*~~**'

        document = _document("\n".join([
            "# " + rich("标题"), "前文" + rich("正文") + "后文",
            "- " + rich("列表"), "1. " + rich("编号"), "> " + rich("引用"),
            '| <span data-fg="blue">表头</span> | 说明 |', "| --- | --- |",
            "| | |", "| " + rich(r"甲\|乙") + " | 默认 |",
        ]))
        runs = _runs(document)
        self.assertEqual(len(list(document.iter(qn("w:tc")))), 6)
        self.assertIn("甲|乙", _runs(document.find(".//" + qn("w:tbl"))))
        for label in ("标题", "正文", "列表", "编号", "引用", "甲|乙"):
            with self.subTest(label=label):
                props = runs[label].find(qn("w:rPr"))
                for tag in ("w:b", "w:i", "w:u", "w:strike"):
                    self.assertIsNotNone(props.find(qn(tag)))
                    self.assertNotIn(props.find(qn(tag)).get(qn("w:val")), ("0", "false", "none"))
                self.assertEqual(props.find(qn("w:color")).get(qn("w:val")), "D83931")
                self.assertEqual(props.find(qn("w:shd")).attrib, {
                    qn("w:val"): "clear", qn("w:color"): "auto", qn("w:fill"): "FFF67A",
                })
        self.assertIsNotNone(runs["表头"].find(".//" + qn("w:b")))
        self.assertEqual(runs["表头"].find(".//" + qn("w:color")).get(qn("w:val")), "245BDB")
        for label in ("前文", "后文", "默认"):
            self.assertIsNone(runs[label].find(qn("w:rPr")))

    def test_exact_palette_and_disallowed_colors(self):
        foregrounds = {
            "gray": "8F959E", "red": "D83931", "orange": "DE7802", "yellow": "DC9B04",
            "green": "2EA121", "blue": "245BDB", "purple": "6425D0",
        }
        backgrounds = {
            "light-gray": "F2F3F5", "light-red": "FBBFBC", "light-orange": "FED4A4",
            "light-yellow": "FFF67A", "light-green": "B7EDB1", "light-blue": "BACEFD",
            "light-purple": "CDB2FA", "gray": "DEE0E3", "dark-gray": "BBBFC4", "red": "F54A45",
            "orange": "F8A035", "yellow": "F5E427", "green": "62CF56", "blue": "7BA2FB", "purple": "AD82F7",
        }
        for key, palette, tag, attr in (
            ("fg", foregrounds, "w:color", "w:val"), ("bg", backgrounds, "w:shd", "w:fill"),
        ):
            markdown = "\n".join(f'<span data-{key}="{name}">{name}</span>' for name in palette)
            runs = _runs(_document(markdown))
            for name, expected in palette.items():
                with self.subTest(channel=key, color=name):
                    self.assertEqual(runs[name].find(".//" + qn(tag)).get(qn(attr)), expected)
        invalid = _document('<span data-fg="light-blue" data-bg="#123456" style="color:red">无效</span>')
        self.assertIn("无效", _runs(invalid))
        self.assertIsNone(invalid.find(".//" + qn("w:color")))
        self.assertIsNone(invalid.find(".//" + qn("w:shd")))

    def test_color_scope_and_literal_code(self):
        document = _document(
            '<span data-fg="purple">外层<span data-bg="gray">内层</span>尾部</span>\n'
            '`~~原样~~`\n~~~\n<span data-fg="red">**源码**</span>\n~~~\n'
            '~~结束~~'
        )
        runs = _runs(document)
        for label in ("外层", "内层", "尾部"):
            self.assertEqual(runs[label].find(".//" + qn("w:color")).get(qn("w:val")), "6425D0")
            self.assertEqual(runs[label].find(".//" + qn("w:shd")) is not None, label == "内层")
        for literal in ("~~原样~~", '<span data-fg="red">**源码**</span>'):
            self.assertEqual(runs[literal].find(".//" + qn("w:rFonts")).get(qn("w:ascii")), "Courier New")
            self.assertIsNone(runs[literal].find(".//" + qn("w:color")))
            self.assertIsNone(runs[literal].find(".//" + qn("w:strike")))
        self.assertIsNotNone(runs["结束"].find(".//" + qn("w:strike")))
