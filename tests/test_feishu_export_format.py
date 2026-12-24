import json
import unittest
from copy import deepcopy
from unittest.mock import AsyncMock, patch

import httpx

from app.integrations import feishu_client as feishu
from app.core.config import CORE_END, CORE_START, QUALITATIVE_DISCLAIMER, REPORT_DISCLAIMER
from app.integrations.feishu_client import (
    _BT_BULLET,
    _BT_CALLOUT,
    _BT_ORDERED,
    _BT_QUOTE,
    _FONT_PURPLE,
    _callout_descendants,
    _core_callout_children,
    _markdown_inline_elements,
    _replace_section_with_callout,
)
from app.services.report_render import (
    _extract_feishu_callout_sections,
    _prep_feishu_export_md,
    _prepare_feishu_player_cases,
)


SAMPLE_REPORT = f"""# 测试报告
{REPORT_DISCLAIMER}
{QUALITATIVE_DISCLAIMER}
{CORE_START}
## 核心结论
本次调研共收集 78 份有效回复。
### 总体判断
这是总体判断，包含**关键结论**。
---
### Part 1 玩家画像与聊天意愿：关键发现
1. **样本特征**：玩家整体聊天意愿较高，<u>该判断需要优先关注</u>。
    1. *证据口径*：仅针对有效回答玩家。
1. **交流偏好**：玩家偏好熟人组队。
> *补充说明*：这里是辅助证据，不是新的玩家观点。
### 高信号少数观点与风险
1. **风险信号**：存在需要关注的体验风险。
{CORE_END}
---------------- 以下为详细信息，各位可以按需查看 ----------------
## Part 1 玩家画像与聊天意愿
### 具体题目
正文。
"""


class FeishuExportFormatTests(unittest.TestCase):
    def test_feishu_markdown_uses_quotes_and_cleans_part_titles(self):
        prepared = _prep_feishu_export_md(SAMPLE_REPORT)

        self.assertNotIn("# 测试报告", prepared)
        self.assertIn(f"> *{REPORT_DISCLAIMER.removeprefix('> ')}*", prepared)
        self.assertIn(f"> *{QUALITATIVE_DISCLAIMER.removeprefix('> ')}*", prepared)
        self.assertIn("*本次调研共收集 78 份有效回复。*", prepared)
        self.assertEqual(prepared.count("本次调研共收集"), 1)
        self.assertNotIn("### 总体判断", prepared)
        self.assertIn("**玩家画像与聊天意愿**", prepared)
        self.assertIn("## 玩家画像与聊天意愿", prepared)
        self.assertNotIn("Part 1", prepared)

    def test_only_core_body_is_extracted_for_callout(self):
        sections = _extract_feishu_callout_sections(SAMPLE_REPORT)

        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0]["title"], "核心结论")
        joined = "\n".join(sections[0]["lines"])
        self.assertNotIn("本次调研共收集", joined)
        self.assertNotIn("## 核心结论", joined)
        self.assertIn("### Part 1 玩家画像与聊天意愿：关键发现", joined)

    def test_bold_opening_section_headings_use_plain_callout_titles(self):
        report = (
            "## **一、调研背景**\n\n背景正文。\n\n"
            "## **核心结论**\n\n核心正文。\n\n"
            "## **正文**\n\n分析内容。"
        )
        background, core = _extract_feishu_callout_sections(report)

        self.assertEqual((background["kind"], background["title"]), ("background", "一、调研背景"))
        self.assertEqual((core["kind"], core["title"]), ("core", "核心结论"))
        self.assertEqual([line for line in core["lines"] if line], ["核心正文。"])
        self.assertIn("## **核心结论**", _prep_feishu_export_md(report, include_disclaimer=False))

    def test_callout_children_are_body_blocks_with_rich_group_titles(self):
        lines = _extract_feishu_callout_sections(SAMPLE_REPORT)[0]["lines"]
        children = _core_callout_children(lines)

        self.assertTrue(children)
        self.assertTrue(all("heading" not in key for block in children for key in block))
        group = next(
            block for block in children
            if block.get("text", {}).get("elements", [{}])[0]
            .get("text_run", {}).get("content") == "玩家画像与聊天意愿"
        )
        style = group["text"]["elements"][0]["text_run"]["text_element_style"]
        self.assertTrue(style["bold"])
        self.assertEqual(style["text_color"], _FONT_PURPLE)
        self.assertTrue(any(block["block_type"] == _BT_QUOTE for block in children))
        group_index = children.index(group)
        first, second = children[group_index + 1:group_index + 3]
        top_level_items = [block for block in children if block["block_type"] == _BT_ORDERED]
        self.assertEqual(top_level_items[:2], [first, second])
        self.assertEqual(len(top_level_items), 3)
        self.assertTrue(feishu._block_text(second).startswith("交流偏好"))
        nested, = first["children"]
        self.assertEqual(nested["block_type"], _BT_ORDERED)
        self.assertEqual(feishu._block_text(nested), "证据口径：仅针对有效回答玩家。")
        self.assertEqual(_BT_CALLOUT, 19)

    def test_core_conclusions_keep_bullets_nested_in_callout_descendants(self):
        children = _core_callout_children([
            "1. **主结论甲**。",
            "    - 子要点甲一。",
            "        - 细节甲一。",
            "    - 子要点甲二。",
            "1. **主结论乙**。",
            "    - 子要点乙。",
            "1. **主结论丙**。",
            "    - 子要点丙。",
        ])

        self.assertEqual([block["block_type"] for block in children], [_BT_ORDERED] * 3)
        for block, expected_points in zip(children, [
            ["子要点甲一。", "子要点甲二。"], ["子要点乙。"], ["子要点丙。"],
        ]):
            lead = block["ordered"]["elements"][0]["text_run"]
            self.assertEqual(lead["text_element_style"], {"bold": True, "text_color": _FONT_PURPLE})
            self.assertEqual(
                [(point["block_type"], feishu._block_text(point)) for point in block["children"]],
                [(_BT_BULLET, point) for point in expected_points],
            )

        descendants = _callout_descendants("core", children)
        callout, first, first_point, detail, extra_point, second, second_point, third, third_point = descendants
        self.assertEqual(callout["block_type"], _BT_CALLOUT)
        self.assertEqual(
            [feishu._block_text(block) for block in descendants[1:]],
            ["主结论甲。", "子要点甲一。", "细节甲一。", "子要点甲二。",
             "主结论乙。", "子要点乙。", "主结论丙。", "子要点丙。"],
        )
        for parent, points in [
            (callout, [first, second, third]), (first, [first_point, extra_point]),
            (first_point, [detail]), (second, [second_point]), (third, [third_point]),
        ]:
            self.assertEqual(parent["children"], [point["block_id"] for point in points])
        self.assertEqual(detail["block_type"], _BT_BULLET)
        self.assertEqual(detail["children"], [])

    def test_non_list_blocks_reset_core_list_nesting(self):
        for separator in ("### 总体判断", "### 小标题", "普通正文。", "> 引用。", "**典型玩家案例**"):
            with self.subTest(separator=separator):
                children = _core_callout_children(
                    ["1. 主结论。", separator, "    - 独立要点。"], player_cases=True,
                )
                self.assertFalse(children[0].get("children"))
                self.assertEqual(children[-1]["block_type"], _BT_BULLET)
                self.assertEqual(feishu._block_text(children[-1]), "独立要点。")

    def test_inline_styles_preserve_bold_italic_underline_and_combinations(self):
        elements = _markdown_inline_elements(
            "普通 **加粗** *斜体* <u>下划线</u> <u>**组合强调**</u>"
        )
        runs = {
            element["text_run"]["content"]: element["text_run"].get(
                "text_element_style", {}
            )
            for element in elements
            if element["text_run"]["content"].strip()
        }

        self.assertTrue(runs["加粗"]["bold"])
        self.assertTrue(runs["斜体"]["italic"])
        self.assertTrue(runs["下划线"]["underline"])
        self.assertTrue(runs["组合强调"]["underline"])
        self.assertTrue(runs["组合强调"]["bold"])

    def test_sample_moves_to_background_once_and_stays_out_of_core(self):
        note = "本次调研共收集 109 份有效回复。四项满意度评分分别以各题有效回复为准。"
        background = "## 一、调研背景\n\n**分析思路**：保留字段。\n\n"
        for wrapped in [f"*{note}*", f"> **{note}**", f"> {note}"]:
            with self.subTest(wrapped=wrapped):
                report = SAMPLE_REPORT.replace(CORE_START, background + CORE_START).replace(
                    "本次调研共收集 78 份有效回复。", wrapped,
                )
                prepared = _prep_feishu_export_md(report)
                self.assertIn(f"**分析思路**：保留字段。\n\n*{note}*", prepared)
                self.assertLess(prepared.index(note), prepared.index("## 核心结论"))
                self.assertEqual(prepared.count(note), 1)
                self.assertEqual(_prep_feishu_export_md(prepared, include_disclaimer=False).count(note), 1)
                intro, core = _extract_feishu_callout_sections(report)
                self.assertEqual(intro["kind"], "background")
                self.assertEqual(core["kind"], "core")
                self.assertEqual("\n".join(intro["lines"]).count(note), 1)
                self.assertNotIn(note, "\n".join(core["lines"]))
                self.assertNotIn(note, repr(_core_callout_children([wrapped, "核心正文。"])))

    def test_business_topics_exclude_labels_tables_cases_code_and_appendix(self):
        labels = ("本节总结：", "观点：需要改进", "分析推断：原因", "提及情况：3人",
                  "跨题提及情况：2人", "相关具体信息引用：", "典型玩家案例")
        source = "## Part 1 体验\n\n**新卡解锁节奏与门槛**\n\n补充正文。\n\n"
        source += "\n\n".join(f"**{label}**\n\n普通内容。" for label in labels)
        source += ("\n\n**满意度评分**\n\n| 指标 | 频数 |\n\n**统计声明前的标题**\n\n> 样本量 5。"
                   "\n\n**均值前的标题**\n\n- **均值：** 4.2"
                   "\n\n~~~text\n**代码示例**\n## 伪章节\n~~~")
        appendix = "## 原文附录\n\n**附录加粗**\n\n## Part 2 原话"
        prepared = _prep_feishu_export_md(f"{source}\n\n{appendix}")
        self.assertIn("### 新卡解锁节奏与门槛", prepared)
        self.assertIn("## 体验", prepared)
        for label in (*labels, "满意度评分", "统计声明前的标题", "均值前的标题", "代码示例"):
            self.assertIn(f"**{label}**", prepared)
        self.assertTrue(prepared.endswith(appendix))

    def test_quick_outline_keeps_existing_subheadings_and_emphasis(self):
        md = ("## 四、要点分析\n\n### 4.4 执行难度\n\n**（一）明确分工，且有先后顺序。**\n\n"
              "**分歧一：两类观点。**\n\n**章节中的加粗文字**\n\n正文。")
        self.assertEqual(_prep_feishu_export_md(md, include_disclaimer=False), md)
        standard = "## Part 1 体验\n\n**新卡解锁节奏与门槛**\n\n**分歧一：两类观点**\n\n正文。"
        rendered = _prep_feishu_export_md(standard, include_disclaimer=False)
        self.assertIn("### 新卡解锁节奏与门槛", rendered)
        self.assertIn("**分歧一：两类观点**", rendered)

    def test_core_orders_both_markdown_forms_and_colors_only_the_leading_clause(self):
        children = _core_callout_children([
            "**1. 主句。** 展开 *说明*。", "2. **下一条。** 正文 **仍加粗**。",
        ])
        self.assertEqual([child["block_type"] for child in children], [_BT_ORDERED, _BT_ORDERED])
        first, second = [[element["text_run"] for element in child["ordered"]["elements"]] for child in children]
        for run, title in [(first[0], "主句。"), (second[0], "下一条。")]:
            self.assertEqual(run, {"content": title, "text_element_style": {"bold": True, "text_color": 6}})
        self.assertEqual(first[2]["text_element_style"], {"italic": True})
        self.assertEqual(second[2]["text_element_style"], {"bold": True})

    def test_core_colors_only_leading_bold_runs_in_paragraphs(self):
        paragraph, subtitle, quote = _core_callout_children([
            "**结论首句。**__补充判断。__ 普通正文 **行内强调**。",
            "**通用配乐的取舍建议与依据**",
            "> **引语强调**。",
        ])
        purple_bold = {"bold": True, "text_color": _FONT_PURPLE}

        runs = [element["text_run"] for element in paragraph["text"]["elements"]]
        self.assertEqual(runs[:2], [
            {"content": "结论首句。", "text_element_style": purple_bold},
            {"content": "补充判断。", "text_element_style": purple_bold},
        ])
        self.assertEqual(runs[2], {"content": " 普通正文 "})
        self.assertEqual(runs[3], {"content": "行内强调", "text_element_style": {"bold": True}})
        self.assertEqual(subtitle["text"]["elements"], [
            {"text_run": {"content": "通用配乐的取舍建议与依据", "text_element_style": purple_bold}},
        ])
        self.assertEqual(quote["quote"]["elements"][0]["text_run"]["text_element_style"], {"bold": True})


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200
        self.text = ""

    def json(self):
        return self._payload


class FeishuCalloutApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_background_callout_removes_empty_heading_and_keeps_full_sample_note(self):
        note = "本次调研共收集 109 份有效回复。各题按实际作答人数计算。"
        blocks = [
            {"block_id": "background", "parent_id": "doc", "heading2": {"elements": [feishu._text_element("调研背景")]}},
            {"block_id": "field", "parent_id": "doc", **feishu._text_block("**分析思路**：按反馈归类。")},
            {"block_id": "empty", "parent_id": "doc", "block_type": 3, "heading1": {"elements": []}},
            {"block_id": "sample", "parent_id": "doc", **feishu._text_block(f"*{note}*")},
            {"block_id": "core", "parent_id": "doc", "heading2": {"elements": [feishu._text_element("核心结论")]}},
        ]
        client = AsyncMock()
        client.get.return_value = _FakeResponse({"code": 0, "data": {"items": blocks}})
        client.request.side_effect = [
            _FakeResponse({"code": 0, "data": {"children": [{"block_id": "card"}]}}),
            _FakeResponse({"code": 0}),
        ]
        self.assertTrue(await _replace_section_with_callout(client, {}, "doc", "调研背景", [], kind="background"))

        create, delete = client.request.await_args_list
        payload = create.kwargs["json"]
        self.assertEqual(payload["index"], 1)
        card, field, sample = payload["descendants"]
        self.assertEqual(card["block_type"], _BT_CALLOUT)
        self.assertEqual(card["children"], [field["block_id"], sample["block_id"]])
        self.assertEqual(field["text"], blocks[1]["text"])
        self.assertEqual(sample["text"]["elements"], [
            feishu._text_element(note, italic=True, text_color=feishu._FONT_GRAY),
        ])
        # After inserting the card, delete field, empty heading and sample only.
        self.assertEqual(delete.args[0], "DELETE")
        self.assertEqual(delete.kwargs["json"], {"start_index": 2, "end_index": 5})

    async def test_core_ignores_empty_headings_without_deleting_a_leading_sample_note(self):
        blocks = [
            {"block_id": "core", "parent_id": "doc", "heading2": {"elements": [feishu._text_element("核心结论")]}},
            {"block_id": "before", "parent_id": "doc", "heading1": {"elements": []}},
            {"block_id": "sample", "parent_id": "doc", **feishu._text_block("本次调研共收集 8 份有效回复。")},
            {"block_id": "first", "parent_id": "doc", **feishu._text_block("第一段")},
            {"block_id": "middle", "parent_id": "doc", "heading1": {"elements": [feishu._text_element(" ")]}},
            {"block_id": "last", "parent_id": "doc", **feishu._text_block("第二段")},
            {"block_id": "rich", "parent_id": "doc", "heading1": {"elements": [{"mention_user": {}}]}},
        ]
        with (
            patch.object(feishu, "_list_doc_blocks", AsyncMock(return_value=blocks)),
            patch.object(feishu, "_replace_report_blocks", AsyncMock(return_value=True)) as replace,
        ):
            self.assertTrue(await _replace_section_with_callout(AsyncMock(), {}, "doc", "核心结论", ["第一段", "第二段"]))
        self.assertEqual(replace.await_args.args[3:], (3, blocks[3:6]))
        self.assertEqual([feishu._block_text(b) for b in replace.await_args.kwargs["descendants"][1:]], ["第一段", "第二段"])

    async def test_core_heading_and_sample_stay_outside_callout(self):
        blocks = [
            {
                "block_id": "core-heading",
                "parent_id": "doc",
                "heading2": {"elements": [{"text_run": {"content": "核心结论"}}]},
            },
            {
                "block_id": "sample",
                "parent_id": "doc",
                "quote": {"elements": [{"text_run": {"content": "本次调研共收集 78 份有效回复。"}}]},
            },
            {
                "block_id": "old-1",
                "parent_id": "doc",
                "text": {"elements": [{"text_run": {"content": "总体判断正文"}}]},
            },
            {
                "block_id": "old-2",
                "parent_id": "doc",
                "bullet": {"elements": [{"text_run": {"content": "旧要点"}}]},
            },
            {
                "block_id": "divider",
                "parent_id": "doc",
                "text": {"elements": [{"text_run": {"content": "以下为详细信息，各位可以按需查看"}}]},
            },
            {
                "block_id": "detail-heading",
                "parent_id": "doc",
                "heading2": {"elements": [{"text_run": {"content": "玩家画像"}}]},
            },
        ]
        requests = []

        async def request(method, url, headers=None, json=None):
            requests.append((method, url, json))
            if method == "POST" and url.endswith("/descendant"):
                return _FakeResponse({"code": 0, "data": {"children": [{"block_id": "callout"}]}})
            return _FakeResponse({"code": 0, "data": {"children": []}})

        client = AsyncMock()
        client.request.side_effect = request
        with patch(
            "app.integrations.feishu_client._list_doc_blocks",
            new=AsyncMock(return_value=blocks),
        ):
            section, = _extract_feishu_callout_sections(
                "## **核心结论**\n\n### 总体判断\n正文\n### Part 1 玩家画像：关键发现\n- **要点**：内容"
            )
            changed = await _replace_section_with_callout(
                client,
                {"Authorization": "Bearer test"},
                "doc",
                **section,
            )

        self.assertTrue(changed)
        create_callout = requests[0][2]
        self.assertEqual(create_callout["index"], 2)
        self.assertEqual(create_callout["descendants"][0]["block_type"], _BT_CALLOUT)
        self.assertEqual(create_callout["descendants"][0]["callout"],
                         {"background_color": 6, "border_color": 6, "emoji_id": "pushpin"})
        delete_payload = next(payload for method, _, payload in requests if method == "DELETE")
        self.assertEqual(delete_payload, {"start_index": 3, "end_index": 5})

    async def test_original_blocks_are_kept_if_replacement_delete_is_rejected(self):
        original = {"block_id": "old", "parent_id": "doc", **feishu._text_block("原正文")}
        replacement = {"block_id": "new", "parent_id": "doc", **feishu._text_block("替代正文")}
        client = AsyncMock()
        client.request.side_effect = [
            _FakeResponse({"code": 0, "data": {"children": [replacement]}}),
            _FakeResponse({"code": 400}),
            _FakeResponse({"code": 0}),
        ]
        client.get.return_value = _FakeResponse({"code": 0, "data": {"items": [replacement, original]}})
        self.assertFalse(await feishu._replace_report_blocks(
            client, {}, "doc", 0, [original], children=[replacement],
        ))
        self.assertEqual(client.request.await_args.kwargs["json"], {"start_index": 0, "end_index": 1})

    async def test_core_divider_is_inserted_once_before_next_chapter(self):
        blocks = [
            {"block_id": "h", "parent_id": "doc", "heading2": {"elements": [feishu._text_element("三、核心结论")]}},
            {"block_id": "c", "parent_id": "doc", "block_type": 19, "callout": {}},
            {"block_id": "p", "parent_id": "doc", **feishu._text_block("下一节正文")},
        ]
        with patch.object(feishu, "_list_doc_blocks", AsyncMock(return_value=blocks)), \
             patch.object(feishu, "_doc_edit", AsyncMock(return_value={"code": 0})) as edit:
            self.assertTrue(await feishu._ensure_core_bottom_divider(AsyncMock(), {}, "doc"))
            self.assertEqual(edit.await_args.args[4], {"index": 2, "children": [{"block_type": 22, "divider": {}}]})
            blocks.insert(2, {"block_id": "d", "parent_id": "doc", "block_type": 22, "divider": {}})
            edit.reset_mock()
            self.assertTrue(await feishu._ensure_core_bottom_divider(AsyncMock(), {}, "doc"))
            edit.assert_not_awaited()

    async def test_native_report_styles_and_export_survive_rejected_header_property(self):
        root, by_id, patches, posts = [], {}, [], []

        def add(block_id, block, parent="doc"):
            by_id[block_id] = {"block_id": block_id, "parent_id": parent, **block}
            if parent == "doc":
                root.append(block_id)
            return block_id

        def heading(block_id, text):
            add(block_id, {"block_type": 4, "heading2": {"elements": [feishu._text_element(text)]}})

        add("disclaimer", feishu._text_block("合成声明。", 15))
        add("opening_container", {"block_type": 34, "children": ["translation"], "quote_container": {}})
        add("translation", feishu._text_block("**合成译文说明。**"), "opening_container")
        heading("background", "一、调研背景")
        add("background_list", {**feishu._text_block("调研样本", 13), "children": ["background_nested"]})
        add("background_nested", feishu._text_block("调研样本的子项", 12), "background_list")
        add("field", feishu._text_block("**分析思路**：按反馈归类。"))
        note = "本次调研共收集 109 份有效回复。样本口径。"
        add("sample", feishu._text_block(note))
        heading("core", "三、核心结论")
        add("conclusion", feishu._text_block("核心正文。"))
        add("divider", feishu._text_block(f"-------- {feishu._DETAIL_DIVIDER_TEXT} --------"))
        heading("chapter", "体验")
        add("summary", feishu._text_block("本节总结："))
        add("list", {**feishu._text_block("**保留加粗**，保留原序号", 13, block_style={"sequence": "1"}),
                     "children": ["nested"]})
        add("nested", feishu._text_block("保留子项", 12), "list")
        semantic = {
            "view": feishu._text_block("观点：保留原文和标记"),
            "analysis": feishu._text_block("**分析推断：这是标题**\n正文保持普通"),
            "mention": feishu._text_block("跨题提及情况：有七项", 12),
            "quote": feishu._text_block("相关具体信息引用："),
        }
        for block_id, block in semantic.items():
            add(block_id, block)
        add("ordinary_quote", feishu._text_block("保留引用原样。", 15))
        add("case_label", feishu._text_block("**典型玩家案例**"))
        add("case_text", feishu._text_block("R90：**合成案例**。"))
        for priority in range(3):
            add(f"p{priority}", feishu._text_block(f"**P{priority}｜建议主句** 继续说明。", (2, 12, 13)[priority]))

        def table(table_id, names):
            cell_ids = [f"{table_id}_cell_{i}" for i in range(len(names))]
            add(table_id, {"block_type": 31, "children": cell_ids,
                           "table": {"cells": cell_ids, "property": {"column_size": len(names)}}})
            for cell, name in zip(cell_ids, names):
                add(cell, {"block_type": 32, "children": [f"{cell}_p"]}, table_id)
                add(f"{cell}_p", feishu._text_block(name), cell)

        table("players", ["玩家 ID", "原文", "中文翻译"])
        table("bugs", ["问题类型", "待确认问题", "频数", "详情"])
        table("matrix", ["子项", "均值", "中位数", "样本", "标准差"])
        table("distribution", ["选项", "频数", "占比"])
        table("other", ["名称", "结果"])
        heading("appendix", "原文附录")
        add("appendix-view", semantic["view"])
        add("appendix-priority", feishu._text_block("P0｜原文优先级。"))
        table("appendix-table", ["玩家ID", "原文", "中文翻译"])

        def handler(request):
            path = request.url.path
            payload = json.loads(request.content) if request.content and "json" in request.headers.get("content-type", "") else {}
            data = {}
            if path.endswith("/files/upload_all"):
                data = {"file_token": "fake-file"}
            elif path.endswith("/import_tasks"):
                data = {"ticket": "fake-ticket"}
            elif path.endswith("/import_tasks/fake-ticket"):
                data = {"result": {"job_status": 0, "token": "doc", "type": "docx", "url": "https://example.invalid/docx/doc"}}
            elif path.endswith("/blocks"):
                data = {"items": [{"block_id": "doc", "children": list(root)}, *by_id.values()]}
            elif path.endswith(("/descendant", "/children")):
                posts.append(deepcopy(payload))
                if path.endswith("/descendant"):
                    source = payload["descendants"]
                    ids = {block["block_id"]: f"new_{len(posts)}_{i}" for i, block in enumerate(source)}
                    parents = {child: node["block_id"] for node in source for child in node["children"]}
                    for block in source:
                        temporary_id = block["block_id"]
                        block_id = ids[temporary_id]
                        by_id[block_id] = {
                            **block, "block_id": block_id, "parent_id": ids.get(parents.get(temporary_id), "doc"),
                            "children": [ids[child] for child in block["children"]],
                        }
                    created = [ids[child] for child in payload["children_id"]]
                else:
                    created = [f"new_{len(posts)}_{i}" for i in range(len(payload["children"]))]
                    for block_id, block in zip(created, payload["children"]):
                        by_id[block_id] = {"block_id": block_id, "parent_id": "doc", **block}
                root[payload["index"]:payload["index"]] = created
                data = {"children": [by_id[block_id] for block_id in created]}
            elif path.endswith("/batch_delete"):
                for block_id in root[payload["start_index"]:payload["end_index"]]:
                    by_id.pop(block_id)
                del root[payload["start_index"]:payload["end_index"]]
            elif path.endswith("/batch_update"):
                patches.extend(payload["requests"])
                if any("header_row" in req.get("update_table_property", {}) for req in payload["requests"]):
                    return httpx.Response(400, json={"code": 1770001, "msg": "synthetic rejected header"})
            else:
                raise AssertionError(f"Unexpected mock request {path}")
            return httpx.Response(200, json={"code": 0, "data": data})

        real_client = httpx.AsyncClient
        sections = [{"kind": "background", "title": "一、调研背景", "lines": [note]},
                    {"kind": "core", "title": "三、核心结论", "lines": ["核心正文。", f"*{note}*"]}]
        _, case_specs = _prepare_feishu_player_cases("## 体验\n\n典型玩家案例｜R90：**合成案例**。")
        with patch.object(feishu, "_app_access_token", AsyncMock(return_value="synthetic")), \
             patch.object(feishu.httpx, "AsyncClient", side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(handler))), \
             patch.object(feishu, "runtime_log") as log:
            url, _, _ = await feishu.create_doc_via_bot(
                "合成报告", "合成正文", callout_sections=sections, apply_report_format=True,
                player_case_specs=case_specs,
            )
        self.assertEqual(url, "https://example.invalid/docx/doc")
        self.assertTrue(any("warning" in call.args and "表头高亮" in str(call.args) for call in log.call_args_list))
        callouts = {post["descendants"][0]["callout"]["emoji_id"]: post["descendants"]
                    for post in posts if "descendants" in post}
        for emoji, color in {"clipboard": 7, "pushpin": 6, "bookmark_tabs": 5, "speech_balloon": 7}.items():
            self.assertEqual(callouts[emoji][0]["callout"],
                             {"background_color": color, "border_color": color, "emoji_id": emoji})
        sample_row = next(row for row in callouts["clipboard"] if feishu._block_text(row) == note)
        self.assertEqual(sample_row["text"]["elements"][0]["text_run"]["text_element_style"],
                         {"italic": True, "text_color": 7})
        self.assertNotIn(note, repr(callouts["pushpin"]))
        self.assertNotIn("case_text", root)
        self.assertEqual(feishu._block_text(callouts["speech_balloon"][2]), "R90：合成案例。")
        self.assertIn("调研样本的子项", repr(callouts["clipboard"]))
        self.assertIn("保留子项", repr(callouts["bookmark_tabs"]))
        listing = next(row for row in callouts["bookmark_tabs"] if "ordered" in row)
        self.assertEqual(listing["ordered"]["style"]["sequence"], "1")
        self.assertTrue(listing["ordered"]["elements"][0]["text_run"]["text_element_style"]["bold"])
        separators = next(post["children"] for post in posts if "children" in post)
        self.assertEqual([block["block_type"] for block in separators], [22, 2, 22])
        self.assertEqual(separators[1]["text"]["style"], {"align": 2})
        self.assertEqual(separators[1]["text"]["elements"][0]["text_run"]["text_element_style"], {"text_color": 7})

        self.assertEqual([block["block_type"] for block in (by_id[block_id] for block_id in root)].count(22), 2)
        text_updates = {request["block_id"]: request["update_text_elements"]["elements"]
                        for request in patches if "update_text_elements" in request}
        for block_id in ("disclaimer", "translation"):
            style = text_updates[block_id][0]["text_run"]["text_element_style"]
            self.assertTrue(style["italic"])
            self.assertEqual(style["text_color"], 7)
        self.assertTrue(text_updates["translation"][0]["text_run"]["text_element_style"]["bold"])
        self.assertEqual(text_updates["ordinary_quote"][0]["text_run"]["text_element_style"],
                         {"italic": True, "text_color": feishu._FONT_GRAY})
        for priority, color in enumerate((1, 6, 7)):
            runs = [element["text_run"] for element in text_updates[f"p{priority}"]]
            self.assertEqual(runs[0]["content"], f"P{priority}｜")
            self.assertEqual(runs[0]["text_element_style"], {"bold": True, "text_color": color})
            self.assertEqual(runs[1]["text_element_style"], {"bold": True})
            self.assertNotIn("text_element_style", runs[2])
        for block_id, color in {"view": 6, "analysis": 2, "mention": 2, "quote": 7}.items():
            runs = [element["text_run"] for element in text_updates[block_id]]
            self.assertEqual("".join(run["content"] for run in runs), feishu._block_text(semantic[block_id]))
            self.assertEqual(runs[0]["text_element_style"]["text_color"], color)
        self.assertNotIn("text_color", text_updates["analysis"][-1]["text_run"].get("text_element_style", {}))
        self.assertTrue(text_updates["players_cell_2_p"][0]["text_run"]["text_element_style"]["bold"])
        props = [(request["block_id"], request["update_table_property"])
                 for request in patches if "update_table_property" in request]
        for table_id, widths in {"players": [136, 106, 518], "bugs": [106, 213, 137, 304],
                                 "matrix": [304, 114, 114, 114, 114], "distribution": [426, 167, 167]}.items():
            actual = {prop["column_index"]: prop["column_width"] for block_id, prop in props
                      if block_id == table_id and "column_width" in prop}
            self.assertEqual(actual, dict(enumerate(widths)))
        self.assertEqual([prop for block_id, prop in props if block_id == "other"], [{"header_row": True}])
        self.assertFalse(any(request["block_id"].startswith("appendix") for request in patches))

    async def test_core_table_keeps_native_heading_list_and_quote_styles(self):
        doc = "doc"
        external_link = {"url": "https://example.invalid/docx/doc#detail"}

        def block(block_id, content, parent=doc):
            return {"block_id": block_id, "parent_id": parent, **content}

        def heading(text, level):
            return {f"heading{level}": {"elements": [feishu._text_element(text)]}}

        paragraph = feishu._text_block("**首选 A**，其他内容保持原样。")
        paragraph["text"]["elements"][0]["text_run"]["text_element_style"]["link"] = external_link
        quote = feishu._text_block("*要得到逐英雄人数，请查看明细。*")
        quote["text"]["elements"][0]["text_run"]["text_element_style"]["link"] = external_link
        roots = [
            block("core", heading("核心结论", 2)),
            block("group", heading("方案对比", 3)),
            block("paragraph", paragraph),
            block("table", {"block_type": feishu._BT_TABLE, "table": {"property": {"header_row": True}}}),
            block("item", {**feishu._text_block("**证据要点**，以及补充内容。", _BT_ORDERED), "children": ["quote"]}),
            block("note", feishu._text_block("*合成口径说明。*")),
            block("chapter", heading("Part 4 详情", 2)),
            block("detail_group", heading("章节小标题", 3)),
            block("mixed", feishu._text_block("*局部斜体*保留原格式。")),
        ]
        blocks = [
            {"block_id": doc, "children": [item["block_id"] for item in roots]},
            *roots,
            block("quote", {"block_type": feishu._BT_QUOTE_CONTAINER, "quote_container": {},
                            "children": ["quote_text"]}, "item"),
            block("quote_text", quote, "quote"),
        ]
        original = deepcopy(blocks)
        with (
            patch.object(feishu, "_list_doc_blocks", AsyncMock(return_value=blocks)),
            patch.object(feishu, "_app_access_token", AsyncMock(return_value="synthetic")),
            patch.object(feishu, "_doc_edit", AsyncMock(return_value={"code": 0})) as edit,
        ):
            self.assertFalse(await _replace_section_with_callout(
                AsyncMock(), {}, doc, "核心结论", ["### 方案对比", "| A | 结论 |"],
            ))
            edit.assert_not_awaited()
            self.assertTrue(await feishu.apply_report_styles(doc))

        self.assertEqual(blocks, original)
        self.assertTrue(all(call.args[1] == "PATCH" for call in edit.await_args_list))
        updates = {request["block_id"]: request["update_text_elements"]["elements"]
                   for call in edit.await_args_list for request in call.args[4]["requests"]}
        self.assertEqual(set(updates), {"group", "paragraph", "item", "quote_text", "note"})
        for name in ("group", "paragraph", "item"):
            runs = [item["text_run"] for item in updates[name]]
            self.assertEqual(runs[0]["text_element_style"]["text_color"], _FONT_PURPLE)
            self.assertTrue(runs[0]["text_element_style"]["bold"])
            if len(runs) > 1:
                self.assertNotIn("text_color", runs[1].get("text_element_style", {}))
        for name in ("quote_text", "note"):
            style = updates[name][0]["text_run"]["text_element_style"]
            self.assertTrue(style["italic"])
            self.assertEqual(style["text_color"], feishu._FONT_GRAY)
        for name in ("quote_text", "paragraph"):
            self.assertEqual(updates[name][0]["text_run"]["text_element_style"]["link"], external_link)


class PlayerCaseFormattingTests(unittest.TestCase):
    def test_inline_case_splits_after_sentence_and_keeps_rich_markdown(self):
        md = ("## 体验\n\n### 4.4 评分\n\n受访者说“有爽感”。典型玩家案例｜R73：**合成案例**，"
              "见[证据](https://example.invalid/source)。\n\n普通分析仍在外面。")
        formatted, specs = _prepare_feishu_player_cases(md)
        self.assertEqual(specs, [{"heading": "4.4 评分", "blocks": [
            {"kind": "text", "plain": "典型玩家案例"},
            {"kind": "text", "plain": "R73：合成案例，见证据。"},
        ]}])
        self.assertIn("受访者说“有爽感”。\n\n**典型玩家案例**\n\nR73：**合成案例**", formatted)
        self.assertIn("[证据](https://example.invalid/source)。\n\n普通分析仍在外面。", formatted)

    def test_standalone_labels_collect_only_adjacent_players_and_their_examples(self):
        for label in ["**典型玩家案例**", "#### 典型玩家案例", "典型玩家案例：", "典型玩家案例\n---"]:
            md = (label + "\n\nR73：合成经历。\n\n这位玩家还提到，例如：\n\n"
                  "- 一种玩法。\n  - 子项。\n- 另一种玩法。\n\n"
                  "1. R74：另一位玩家。\n2. R75号玩家选择放弃。\n\n"
                  "分析边界。\n\nR90：未标记，不属于案例。")
            formatted, specs = _prepare_feishu_player_cases(md)
            self.assertEqual(len(specs), 1, label)
            actual = [(item["kind"], item["plain"]) for item in specs[0]["blocks"]]
            self.assertEqual(actual, [
                ("text", "典型玩家案例"), ("text", "R73：合成经历。"),
                ("text", "这位玩家还提到，例如："), ("bullet", "一种玩法。"), ("bullet", "另一种玩法。"),
                ("ordered", "R74：另一位玩家。"), ("ordered", "R75号玩家选择放弃。"),
            ])
            self.assertIn("  - 子项。", formatted)
            self.assertTrue(formatted.endswith("分析边界。\n\nR90：未标记，不属于案例。"))

    def test_negative_controls_do_not_become_cases(self):
        samples = [
            "下面通过典型玩家案例说明差异。\n\nR73：原文。",
            "R73：没有标签的玩家段落。",
            "典型玩家案例\n\n总体而言需要改进。\n\nR73：不跨越分析段落。",
            "典型玩家案例\n\n- R73：案例。\n- 这是分析，不是玩家。",
            "典型玩家案例\n\n## 下个章节\n\nR73：原文。",
            "R7：玩家说“左键没有反应。典型玩家案例｜R73：这句话在引号内。”",
            "普通正文含行内代码 \x60没有反应。典型玩家案例｜R73：仍是代码。\x60。",
            "\x60\x60\x60text\n典型玩家案例｜R73：已存在的代码块。\n\x60\x60\x60",
            "> 典型玩家案例｜R73：证据引用中的标签。\n> 后续引用。",
            "    典型玩家案例｜R73：缩进代码。",
            "| 典型玩家案例 | 其他 |\n| --- | --- |\n| R73 | 表格。典型玩家案例｜R79：表格内 |",
            "典型玩家案例 | 其他\n--- | ---\n表格。典型玩家案例｜R79：表格内 | 原值",
            "## 原文附录\n\n### 原话\n\n典型玩家案例｜R73：原文。",
        ]
        for md in samples:
            with self.subTest(md=md):
                self.assertEqual(_prepare_feishu_player_cases(md), (md, []))

    def test_separate_cases_handle_line_breaks_and_bold_markers(self):
        md = ("典型玩家案例\nR73：第一位。\n\n"
              "普通结论。\n\n**典型玩家案例：R74：第二位含 \x60代码\x60。**")
        formatted, specs = _prepare_feishu_player_cases(md)
        self.assertEqual([case["blocks"][1]["plain"] for case in specs], ["R73：第一位。", "R74：第二位含 代码。"])
        self.assertIn("**R74：第二位含 \x60代码\x60。**", formatted)
        self.assertIn("普通结论", formatted)
        formatted, specs = _prepare_feishu_player_cases("**典型玩家案例｜** **R90**：仍有**加粗**。")
        self.assertIn("**R90**：仍有**加粗**。", formatted)
        self.assertEqual(specs[0]["blocks"][1]["plain"], "R90：仍有加粗。")

    def test_core_case_uses_label_and_quote_without_reformatting_unrelated_blocks(self):
        md = ("## 三、核心结论\n\n### 主题\n\n\x60\x60\x60text\n普通代码块\n\x60\x60\x60\n\n"
              "典型玩家案例\n\nR73：**合成案例** [示例](https://example.invalid)。\n\n普通结论。")
        self.assertEqual(_prepare_feishu_player_cases(md)[1], [])
        section = _extract_feishu_callout_sections(md, player_cases=True)[0]
        children = _core_callout_children(section["lines"], player_cases=section["player_cases"])
        original = _core_callout_children(["### 主题", "\x60\x60\x60text", "普通代码块", "\x60\x60\x60"])
        self.assertEqual(children[:len(original)], original)
        label, quote, conclusion = children[len(original):]
        self.assertEqual(label, feishu._text_block("典型玩家案例", element_style={"bold": True, "text_color": 7}))
        self.assertEqual(quote["block_type"], _BT_QUOTE)
        self.assertEqual(feishu._block_text(quote), "R73：合成案例 示例。")
        self.assertEqual(quote["quote"]["elements"][3]["text_run"]["text_element_style"]["link"],
                         {"url": "https://example.invalid"})
        self.assertEqual(feishu._block_text(conclusion), "普通结论。")


class PlayerCaseExportTests(unittest.IsolatedAsyncioTestCase):
    async def test_export_transforms_body_only_and_never_exports_audit_prompts(self):
        from app.services import export_service as service
        md = "# 合成报告\n\n典型玩家案例｜R73：报告案例。"
        annex = "\n\n## 原文附录\n\n典型玩家案例｜R90：原始证据，不转换。"
        for enabled in [False, True]:
            with self.subTest(enabled=enabled), patch.object(service.feishu_export, "create_doc_via_bot", new=AsyncMock(return_value=("synthetic-url", "doc", "docx"))) as create:
                await service._export_to_feishu(md, {}, player_cases=enabled, evidence_md=annex)
                args, options = create.call_args
                self.assertTrue(args[1].endswith(annex))
                self.assertEqual("player_case_specs" in options, enabled)
                self.assertNotIn("```text", args[1])
                self.assertEqual("**典型玩家案例**" in args[1], enabled)
                self.assertNotIn("R90", repr(options.get("player_case_specs", [])))

    async def test_case_preparation_failure_retains_body_and_logs_no_source(self):
        from app.services import export_service as service
        md = "# 合成报告\n\n典型玩家案例｜R73：敏感合成内容。"
        with patch.object(service, "_prepare_feishu_player_cases", side_effect=ValueError("secret-source")), patch.object(service, "runtime_log") as log, patch.object(service.feishu_export, "create_doc_via_bot", new=AsyncMock(return_value=("synthetic-url", "doc", "docx"))) as create:
            await service._export_to_feishu(md, {}, player_cases=True)
        self.assertEqual(create.call_args.args[1], _prep_feishu_export_md(md))
        self.assertNotIn("player_case_specs", create.call_args.kwargs)
        warnings = [call for call in log.call_args_list if "warning" in call.args]
        self.assertEqual(len(warnings), 1)
        self.assertNotIn("secret-source", repr(warnings))
        self.assertNotIn("敏感合成内容", repr(warnings))

    async def test_wraps_exact_cases_in_reverse_order_and_preserves_rich_children(self):
        _, specs = _prepare_feishu_player_cases(
            "## 同名以外的章节\n\n不匹配。\n\n## 体验\n\n典型玩家案例｜R73：**经历** [内容](https://example.invalid)。\n\n"
            "- R74：玩家。\n  - 子项。\n\n普通分析。\n\n典型玩家案例｜R90：合成文字。"
        )
        blocks = []

        def add(block_id, block, parent="doc"):
            blocks.append({"block_id": block_id, "parent_id": parent, **block})

        def heading(block_id, text):
            add(block_id, {"block_type": 4, "heading2": {"elements": [feishu._text_element(text)]}})

        heading("other", "同名以外的章节")
        add("false_label", feishu._text_block("典型玩家案例"))
        add("false_body", feishu._text_block("R90：合成文字。"))
        heading("chapter", "体验")
        add("label1", feishu._text_block("典型玩家案例"))
        add("body1", feishu._text_block("R73：**经历** [内容](https://example.invalid)。"))
        add("list", {**feishu._text_block("R74：玩家。", 12), "children": ["nested"]})
        add("nested", feishu._text_block("子项。", 12), "list")
        add("analysis", feishu._text_block("普通分析。"))
        add("label2", feishu._text_block("典型玩家案例"))
        add("body2", feishu._text_block("R90：合成文字。"))
        heading("appendix", "原文附录")
        add("appendix_label", feishu._text_block("典型玩家案例"))
        add("appendix_body", feishu._text_block("R90：合成文字。"))
        before = deepcopy(blocks)

        with patch.object(feishu, "_list_doc_blocks", AsyncMock(return_value=blocks)), \
             patch.object(feishu, "_replace_report_blocks", AsyncMock(return_value=True)) as replace:
            self.assertTrue(await feishu._wrap_player_cases_as_callout(AsyncMock(), {}, "doc", specs))
        self.assertEqual([[b["block_id"] for b in call.args[4]] for call in replace.await_args_list],
                         [["label2", "body2"], ["label1", "body1", "list"]])
        card, label, body, listing, nested = replace.await_args_list[1].kwargs["descendants"]
        self.assertEqual(card["callout"], {"background_color": 7, "border_color": 7, "emoji_id": "speech_balloon"})
        self.assertEqual(label["text"]["elements"][0]["text_run"]["text_element_style"],
                         {"bold": True, "text_color": 7})
        runs = [elem["text_run"] for elem in body["text"]["elements"]]
        self.assertEqual(runs[0], {"content": "R73", "text_element_style": {"bold": True}})
        self.assertEqual(runs[2]["text_element_style"], {"bold": True})
        self.assertEqual(runs[4]["text_element_style"]["link"], {"url": "https://example.invalid"})
        self.assertEqual(listing["children"], [nested["block_id"]])
        self.assertEqual(blocks, before)

    async def test_missing_rejected_or_timed_out_case_leaves_readable_fallback_and_redacts_log(self):
        _, specs = _prepare_feishu_player_cases("典型玩家案例｜R73：秘密合成原文。")
        blocks = [
            {"block_id": "label", "parent_id": "doc", **feishu._text_block("典型玩家案例")},
            {"block_id": "case", "parent_id": "doc", **feishu._text_block("R73：秘密合成原文。")},
        ]
        for imported, result in (([], False), (blocks, False), (blocks, TimeoutError("秘密合成原文"))):
            with self.subTest(matched=bool(imported), result=type(result)), \
                 patch.object(feishu, "_list_doc_blocks", AsyncMock(return_value=imported)), \
                 patch.object(feishu, "_replace_report_blocks", AsyncMock(side_effect=[result])) as replace, \
                 patch.object(feishu, "runtime_log") as log:
                self.assertFalse(await feishu._wrap_player_cases_as_callout(AsyncMock(), {}, "doc", specs))
                self.assertEqual(replace.await_count, int(bool(imported)))
                self.assertTrue(any("warning" in call.args for call in log.call_args_list))
                self.assertNotIn("秘密合成原文", repr(log.call_args_list))

    async def test_already_wrapped_case_needs_no_second_write(self):
        _, specs = _prepare_feishu_player_cases("典型玩家案例｜R73：合成案例。")
        blocks = [
            {"block_id": "card", "parent_id": "doc", "children": ["label", "case"],
             "callout": {"emoji_id": "speech_balloon"}},
            {"block_id": "label", "parent_id": "card", **feishu._text_block("典型玩家案例")},
            {"block_id": "case", "parent_id": "card", **feishu._text_block("**R73**：合成案例。")},
        ]
        with patch.object(feishu, "_list_doc_blocks", AsyncMock(return_value=blocks)), \
             patch.object(feishu, "_replace_report_blocks", AsyncMock()) as replace:
            self.assertTrue(await feishu._wrap_player_cases_as_callout(AsyncMock(), {}, "doc", specs))
        replace.assert_not_awaited()

    async def test_import_passes_case_styles_before_navigation_and_ownership(self):
        from app.integrations import feishu_client as client_module
        calls = []
        client = AsyncMock()
        client.__aenter__.return_value = client
        async def post(url, **kwargs):
            if url.endswith('/files/upload_all'):
                return _FakeResponse({"code": 0, "data": {"file_token": "file"}})
            if url.endswith('/import_tasks'):
                return _FakeResponse({"code": 0, "data": {"ticket": "ticket"}})
            calls.append('owner')
            return _FakeResponse({"code": 0})
        client.post.side_effect = post
        client.get.return_value = _FakeResponse({"code": 0, "data": {"result": {"job_status": 0, "token": "doc", "type": "docx", "url": "synthetic-url"}}})
        async def styles(*args, **kwargs):
            calls.append('styles')
            self.assertEqual(kwargs['player_case_specs'], ['case'])
        async def navigation(*args):
            calls.append('navigation')
        with patch.object(client_module, "_app_access_token", new=AsyncMock(return_value="synthetic")), patch.object(client_module.httpx, "AsyncClient", return_value=client), patch.object(client_module, "apply_report_styles", new=styles), patch.object(client_module, "apply_block_navigation", new=navigation):
            await client_module.create_doc_via_bot('合成报告', '正文', 'synthetic-owner', apply_report_format=True, player_case_specs=['case'], block_navigation={"nodes": []})
        self.assertEqual(calls, ['styles', 'navigation', 'owner'])

    async def test_style_timeout_is_best_effort_and_does_not_retry_per_case(self):
        from app.integrations import feishu_client as client_module
        with patch.object(client_module, "_app_access_token", new=AsyncMock(return_value="synthetic")), patch.object(client_module, "_wrap_player_cases_as_callout", new=AsyncMock(side_effect=TimeoutError("secret"))) as apply, patch.object(client_module, "_replace_report_divider", new=AsyncMock(return_value=True)), patch.object(client_module, "_list_doc_blocks", new=AsyncMock(return_value=[])), patch.object(client_module, "runtime_log") as log:
            self.assertFalse(await client_module.apply_report_styles("doc", player_case_specs=["case"]))
        apply.assert_awaited_once()
        self.assertNotIn("secret", repr(log.call_args_list))


if __name__ == "__main__":
    unittest.main()
