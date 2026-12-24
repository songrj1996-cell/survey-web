"""services/report_render:报告渲染与导出前处理。

Markdown 清洗(免责声明注入、核心标记处理)、Markdown→Word、Markdown→PDF、
飞书 callout 区块提取。被 export / 报告生成 等共同调用。
"""
import base64
import html
import io
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import urlopen

import markdown as markdown_lib
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from app.core.config import (
    COMMENT_DISCLAIMER,
    CORE_END,
    CORE_START,
    QUALITATIVE_DISCLAIMER,
    REPORT_DISCLAIMER,
)
from app.core.report_rich_text import (
    BG_HEX, FG_HEX, PALETTE_CSS, ReportInlineExtension, color_attributes, inline_runs, inline_text,
)
from app.core.runtime_logging import runtime_log
from app.services.stats_presentation import fold_categorical_tables


_RESEARCH_BACKGROUND_FIELDS = (
    ("problem", "业务问题/业务痛点/业务规划"),
    ("key_concerns", "本次调研最关心的问题"),
    ("target_users", "产品/功能的目标用户"),
    ("analysis_approach", "分析思路"),
)


def _escape_research_background_text(value: object) -> str:
    """把用户输入转成可安全直接展示的单段 Markdown 文本。"""
    normalized = " ".join(str(value or "").split())
    escaped = html.escape(normalized, quote=False)
    return re.sub(r"([\\`*_{}\[\]#|~])", r"\\\1", escaped)


def _inject_research_background(md: str, qualitative_context: dict | None) -> str:
    """在报告顶部插入用户填写的调研背景与分析思路；无有效输入时保持不变。"""
    fields = []
    for key, label in _RESEARCH_BACKGROUND_FIELDS:
        value = _escape_research_background_text((qualitative_context or {}).get(key, ""))
        if value:
            fields.append(f"**{label}**：{value}")
    if not fields:
        return md

    section = "\n\n".join(["## 调研背景", *fields])
    cleaned = re.sub(
        r"(?ms)^##[ \t]+调研背景[ \t]*\r?\n.*?(?=^##[ \t]+|\Z)",
        "",
        str(md or ""),
    ).strip()
    if not cleaned:
        return section

    lines = cleaned.split("\n")
    insert_at = 0
    for index, line in enumerate(lines):
        if line.startswith("# ") and not line.startswith("## "):
            insert_at = index + 1
            while insert_at < len(lines):
                stripped = lines[insert_at].strip()
                if not stripped or stripped.startswith(">"):
                    insert_at += 1
                    continue
                break
            break

    before = "\n".join(lines[:insert_at]).rstrip()
    after = "\n".join(lines[insert_at:]).lstrip()
    return "\n\n".join(part for part in (before, section, after) if part)


def _inject_disclaimer(md: str, mode: str = "") -> str:
    """在第一行 `# 标题` 之后插入免责声明引用行；幂等；无 H1 则插到最前。

    通用声明 REPORT_DISCLAIMER 三种模式都插。第二条声明按 mode 选择：
      - mode 为 "crosstab" 或 "quantitative"（定量）：不插第二条，并清除历史报告里残留的定性/评论声明
      - mode == "comment"（评论舆情）：插 COMMENT_DISCLAIMER，清除残留的定性声明
      - 其它（定性，默认）：插 QUALITATIVE_DISCLAIMER，清除残留的评论声明
    """
    if not md:
        return md

    # 选定本模式应有的“第二条声明”
    if mode in {"crosstab", "quantitative"}:
        second = None
    elif mode == "comment":
        second = COMMENT_DISCLAIMER
    else:
        second = QUALITATIVE_DISCLAIMER

    # 清除不属于当前模式的历史第二条声明（兼容历史报告 / 模式切换）
    for stale in (QUALITATIVE_DISCLAIMER, COMMENT_DISCLAIMER):
        if stale is not second and stale in md:
            md = md.replace("\n" + stale, "").replace(stale + "\n", "")

    has_report = REPORT_DISCLAIMER in md
    has_second = bool(second) and second in md

    # 已经齐备就不再插
    if has_report and (second is None or has_second):
        return md

    lines = md.split("\n")

    # 已有 REPORT_DISCLAIMER 但缺第二条声明
    if has_report and second and not has_second:
        for i, ln in enumerate(lines):
            if ln.strip() == REPORT_DISCLAIMER:
                lines.insert(i + 1, second)
                return "\n".join(lines)

    for i, ln in enumerate(lines):
        if ln.startswith("# ") and not ln.startswith("## "):
            lines.insert(i + 1, "")
            insert_at = i + 2
            if not has_report:
                lines.insert(insert_at, REPORT_DISCLAIMER)
                insert_at += 1
            if second and not has_second:
                lines.insert(insert_at, second)
            return "\n".join(lines)

    # 没有 H1：插到最前
    prefix = []
    if not has_report:
        prefix.append(REPORT_DISCLAIMER)
    if second and not has_second:
        prefix.append(second)
    return "\n".join(prefix) + "\n\n" + md


def _strip_core_markers(md: str) -> str:
    """移除核心结论包裹标记行（仅飞书导出用于定位高亮块，其它导出不应出现）。"""
    if not md:
        return md
    return "\n".join(ln for ln in md.split("\n") if ln.strip() not in (CORE_START, CORE_END))


def _strip_stats_chart_blocks(md: str) -> str:
    """导出保留图表下方的完整统计表，但移除网页专用 JSON 图表标记。"""
    return re.sub(
        r"(?ms)^```stats-chart\s*$.*?^```\s*$\n?",
        "",
        str(md or ""),
    )


def _prep_export_md(md: str, mode: str = "", *, manual: bool = False) -> str:
    """补免责声明，去掉网页标记，并保留章节链接的显示文案。"""
    prepared = _strip_core_markers(_inject_disclaimer(md, mode=mode))
    prepared = _strip_part_jump_links(_strip_stats_chart_blocks(prepared))
    # A second automatic grouping would discard manually formatted low-share rows.
    return prepared if manual or mode in {"comment", "interview", "annotate"} else fold_categorical_tables(prepared)


def _drop_first_h1(md: str) -> str:
    """飞书文档标题栏已展示 title，正文导入前去掉首个 H1，避免重复标题。"""
    lines = md.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("# ") and not line.startswith("## "):
            del lines[i]
            while i < len(lines) and not lines[i].strip():
                del lines[i]
            return "\n".join(lines).lstrip()
    return md


class _CasePlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append(" ")


def _case_plain_text(md: str) -> str:
    parser = _CasePlainText()
    parser.feed(markdown_lib.markdown(md, extensions=[ReportInlineExtension()]))
    return " ".join("".join(parser.parts).split())


_CASE_LABEL = "典型玩家案例"
_CASE_PERSON = re.compile(r"^R[0-9]+(?:\s*[:：｜|]|\s*(?:号)?玩家|\s+)", re.IGNORECASE)
_CASE_FOLLOW_UP = re.compile(
    r"^(?:该玩家|这位玩家|这名玩家)\s*(?:(?:也|还|又|进一步|特别|另外|再次)\s*)*"
    r"(?:说|解释|说明|补充|提到|表示|指出|强调|回忆|描述|反馈|分享)"
)
_CASE_EXAMPLE_LEAD = re.compile(r"(?:例如|比如|如下|举例)\s*[:：]$")
_CASE_ANALYSIS = re.compile(
    r"^(?:(?:(?:从|由)\s*)?(?:这个|该|本|这一)(?:玩家)?案例|总体(?:而言|来看)|综上|"
    r"本节小结|(?:小结|分析|结论|建议)\s*[:：])"
)
_CASE_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*(?:\s+#+)?\s*$")
_CASE_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
_CASE_LIST_ITEM = re.compile(r"^([ \t]*)([-+*]|\d+[.)])[ \t]+(.+)$")
_CASE_INLINE_LABEL = re.compile(r"(?=(?:\*\*|__)?典型玩家案例(?:\*\*|__)?\s*[:：｜|]\s*(?:\*\*|__)?R[0-9]+)")
_CASE_PROTECTED_INLINE = re.compile(r'\x60+[^\x60]*\x60+|\[[^\]\n]+\]\([^\n]*?\)|“[^”]*”|「[^」]*」|‘[^’]*’|『[^』]*』|"[^"\n]*"')
_CASE_TABLE_DIVIDER = re.compile(r"^ {0,3}\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?\s*$")
_PART_HEADING = re.compile(r"^Part\s+([0-9]+)\b")
_PART_ANCHOR = re.compile(r"#part-[0-9]+")
_PART_JUMP_LINK = re.compile(r"(?<![\\!])\[(?P<label>[^\]\r\n]+)\]\(#(?P<target>part-[0-9]+)\)")
_PART_INLINE_TOKEN = re.compile(r"(?P<ticks>`+).*?(?<!`)(?P=ticks)(?!`)|" + _PART_JUMP_LINK.pattern)


def _part_jump_links(md: str):
    """Find report chapter links while leaving literal code examples intact."""
    if not _PART_JUMP_LINK.search(md):
        return
    fence = ""
    offset = 0
    for line in md.splitlines(keepends=True):
        marker = _CASE_FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        else:
            for match in _PART_INLINE_TOKEN.finditer(line):
                if not match["ticks"]:
                    yield offset + match.start(), offset + match.end(), match["label"], match["target"]
        offset += len(line)


def _strip_part_jump_links(md: str) -> str:
    pieces = []
    cursor = 0
    for start, end, label, _ in _part_jump_links(md):
        pieces.extend((md[cursor:start], label))
        cursor = end
    if not pieces:
        return md
    pieces.append(md[cursor:])
    return "".join(pieces)


class _PartLinkText(_CasePlainText):
    def __init__(self):
        super().__init__()
        self.length = 0
        self.link = None
        self.links = []

    def handle_data(self, data):
        super().handle_data(data)
        self.length += len(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.handle_data(" ")
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if _PART_ANCHOR.fullmatch(href):
                self.link = {"start": self.length, "target": href[1:]}

    def handle_endtag(self, tag):
        if tag == "a" and self.link is not None:
            if self.length > self.link["start"]:
                self.links.append({**self.link, "end": self.length})
            self.link = None


def _part_link_text(fragment: str) -> tuple[str, list[dict]]:
    parser = _PartLinkText()
    parser.feed(markdown_lib.markdown(fragment, extensions=[ReportInlineExtension()]))
    plain = "".join(parser.parts)
    leading = len(plain) - len(plain.lstrip())
    return plain.strip(), [
        dict(link, start=link["start"] - leading, end=link["end"] - leading)
        for link in parser.links
    ]


def _prepare_feishu_part_navigation(md: str) -> tuple[str, dict | None]:
    """Plan links for text blocks and keep table-cell link labels as plain text."""
    clean = _strip_part_jump_links(md)
    if clean == md:
        return md, None

    headings, sources = [], []
    targets: dict[str, list[dict]] = {}

    def add_source(kind: str, fragment: str, key: str):
        section = len(headings) - 1
        text, links = _part_link_text(fragment)
        node = {"key": key, "section": section, "kind": kind, "text": text, "links": links}
        if links:
            sources.append(node)
        return node

    for start, _, kind, raw in _feishu_case_blocks(md):
        if kind == "heading":
            heading = _CASE_HEADING.match(raw)
            if heading:
                level, title = len(heading[1]), heading[2]
            else:
                title, underline = raw.splitlines()
                level = 1 if underline.lstrip().startswith("=") else 2
            heading_kind = f"heading{level}"
            headings.append({"kind": heading_kind, "text": ""})
            node = add_source(heading_kind, title, f"heading:{len(headings) - 1}")
            headings[-1]["text"] = node["text"]
            if level == 2 and (part := _PART_HEADING.match(node["text"])):
                targets.setdefault(f"part-{part[1]}", []).append(node)
        elif kind == "paragraph" and _PART_JUMP_LINK.search(raw):
            add_source("text", raw, f"paragraph:{start}")
        elif kind == "list" and _PART_JUMP_LINK.search(raw):
            items = []
            for line in raw.splitlines():
                if item := _CASE_LIST_ITEM.match(line):
                    items.append(("ordered" if item[2][0].isdigit() else "bullet", [item[3]]))
                elif line.strip() and items and not line.lstrip().startswith(">"):
                    items[-1][1].append(line.strip())
            for index, (item_kind, lines) in enumerate(items):
                fragment = "\n".join(lines)
                if _PART_JUMP_LINK.search(fragment):
                    add_source(item_kind, fragment, f"item:{start}:{index}")

    unique_targets = {key: nodes[0] for key, nodes in targets.items() if len(nodes) == 1}
    nodes = {}
    for source in sources:
        links = [
            dict(link, target=unique_targets[link["target"]]["key"])
            for link in source["links"] if link["target"] in unique_targets
            and 0 <= link["start"] < link["end"] <= len(source["text"])
        ]
        if links:
            nodes[source["key"]] = dict(source, links=links)
    if not nodes:
        return clean, None
    used = {link["target"] for node in nodes.values() for link in node["links"]}
    for target in unique_targets.values():
        if target["key"] in used:
            nodes.setdefault(target["key"], dict(target, links=[]))
    return clean, {
        "headings": headings, "nodes": list(nodes.values()),
        "include_nested": True, "allow_partial_resolution": True,
    }


def _case_inline_body(raw: str) -> str:
    """Remove the label while keeping formatting on the player's side."""
    raw = raw.strip()
    match = re.match(r"^(\*\*|__)?典型玩家案例[ \t]*(\*\*|__)?[ \t]*(?:[:：｜|]|\r?\n)\s*", raw)
    if not match:
        return ""
    opening, close_label = match.groups()
    body = raw[match.end():]
    if opening and not close_label:
        if body.startswith(opening):
            return body[len(opening):].lstrip()
        if opening in body:
            return opening + body
    return body


def _feishu_case_blocks(md: str) -> list[tuple[int, int, str, str]]:
    """Identify root Markdown blocks without reserializing surrounding material."""
    lines = md.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    def table_start(index: int) -> bool:
        return index + 1 < len(lines) and bool(_CASE_TABLE_DIVIDER.fullmatch(lines[index + 1]))

    blocks = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        start = i
        opening = _CASE_FENCE.match(line)
        if opening:
            kind = "other"
            i += 1
            while i < len(lines):
                closing = _CASE_FENCE.match(lines[i])
                i += 1
                if closing and closing[1].startswith(opening[1]) and not closing[2].strip():
                    break
        elif line.lstrip().startswith("<!--"):
            kind = "other"
            i += 1
            while "-->" not in lines[i - 1] and i < len(lines):
                i += 1
        elif _CASE_HEADING.match(line):
            kind = "heading"
            i += 1
        elif i + 1 < len(lines) and re.fullmatch(r" {0,3}(?:=+|-+)\s*", lines[i + 1]):
            kind = "heading"
            i += 2
        elif table_start(i) or line.lstrip().startswith("|"):
            kind = "other"
            i += 1
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                i += 1
        elif (item := _CASE_LIST_ITEM.match(line)) and len(item[1]) <= 3 and "\t" not in item[1]:
            kind = "list"
            marker = item[2][-1]
            indent = len(item[1])
            i += 1
            while i < len(lines):
                next_item = _CASE_LIST_ITEM.match(lines[i])
                if next_item and len(next_item[1]) <= indent and next_item[2][-1] != marker:
                    break
                if next_item or re.match(r"^[ \t]+\S", lines[i]):
                    i += 1
                elif not lines[i].strip() and i + 1 < len(lines):
                    following = _CASE_LIST_ITEM.match(lines[i + 1])
                    if following and len(following[1]) <= indent and following[2][-1] != marker:
                        break
                    if not following and not re.match(r"^[ \t]+\S", lines[i + 1]):
                        break
                    i += 1
                else:
                    break
        else:
            kind = "other" if line.startswith(("    ", "\t")) or line.lstrip().startswith(">") else "paragraph"
            i += 1
            while i < len(lines) and lines[i].strip() and not (
                _CASE_HEADING.match(lines[i]) or _CASE_LIST_ITEM.match(lines[i]) or _CASE_FENCE.match(lines[i])
                or kind == "paragraph" and lines[i].lstrip().startswith((">", "|", "<!--"))
                or table_start(i)
            ):
                i += 1
        raw = md[offsets[start]:offsets[i]].rstrip("\r\n")
        paragraph = 0
        if kind == "paragraph" and _CASE_LABEL in raw:
            protected = [match.span() for match in _CASE_PROTECTED_INLINE.finditer(raw)]
            for label in _CASE_INLINE_LABEL.finditer(raw):
                pos = label.start()
                preceding = raw[:pos].rstrip(" \t")
                if not preceding or preceding[-1] not in "。！？!?」”’）)":
                    continue
                if any(left <= pos < right for left, right in protected):
                    continue
                blocks.append((offsets[start] + paragraph, offsets[start] + pos, kind, raw[paragraph:pos].rstrip()))
                paragraph = pos
        blocks.append((offsets[start] + paragraph, offsets[i], kind, raw[paragraph:]))
    return blocks


def _case_list_entries(raw: str) -> tuple[list[dict], list[str]]:
    """Describe root list items and retain nested text for boundary checks."""
    roots, items = [], []
    root_indent = len(_CASE_LIST_ITEM.match(raw.splitlines()[0])[1])
    root_lines: list[str] = []
    root_kind = ""
    at_root = True
    for line in raw.splitlines():
        item = _CASE_LIST_ITEM.match(line)
        if item:
            items.append(_case_plain_text(item[3]))
            at_root = len(item[1]) <= root_indent
            if at_root:
                if root_lines:
                    roots.append({"kind": root_kind, "plain": _case_plain_text("\n".join(root_lines))})
                root_kind = "ordered" if item[2][0].isdigit() else "bullet"
                root_lines = [item[3]]
        elif root_lines and line.strip():
            continuation = line.strip()
            if at_root:
                root_lines.append(continuation)
            items.append(_case_plain_text(continuation))
    if root_lines:
        roots.append({"kind": root_kind, "plain": _case_plain_text("\n".join(root_lines))})
    return roots, items


def _prepare_feishu_player_cases(md: str, *, quote_body: bool = False) -> tuple[str, list[dict]]:
    """Keep readable Markdown fallbacks and describe the imported case roots."""
    blocks = _feishu_case_blocks(md)
    output, specs, cursor = [], [], 0
    heading = ""
    in_core = False
    i = 0
    while i < len(blocks):
        start, end, kind, raw = blocks[i]
        plain = _case_plain_text(raw) if kind == "heading" or kind == "paragraph" and _CASE_LABEL in raw else ""
        if kind == "heading" and plain == "原文附录":
            break
        label_only = bool(re.fullmatch(r"典型玩家案例\s*[:：]?", plain))
        inline = _case_inline_body(raw) if kind == "paragraph" and plain.startswith(_CASE_LABEL) else ""
        if inline and not _CASE_PERSON.match(_case_plain_text(inline)):
            inline = ""
        if not label_only and not inline:
            if kind == "heading":
                atx = _CASE_HEADING.match(raw)
                if not atx or len(atx[1]) in (1, 2):
                    in_core = bool(_FEISHU_CORE_TITLE.fullmatch(plain))
                if not atx or len(atx[1]) <= 3:
                    heading = plain
            i += 1
            continue

        body = [inline] if inline else []
        entries = [{"kind": "text", "plain": _case_plain_text(inline)}] if inline else []
        expects_examples = bool(inline and _CASE_EXAMPLE_LEAD.search(entries[0]["plain"]))
        j = i + 1
        while j < len(blocks):
            _, block_end, block_kind, content = blocks[j]
            if block_kind == "paragraph":
                text = _case_plain_text(content)
                if not (_CASE_PERSON.match(text) or body and _CASE_FOLLOW_UP.match(text)):
                    break
                entries.append({"kind": "text", "plain": text})
                expects_examples = bool(_CASE_EXAMPLE_LEAD.search(text))
            elif block_kind == "list":
                roots, items = _case_list_entries(content)
                players = all(_CASE_PERSON.match(item["plain"]) for item in roots)
                examples = expects_examples and all(
                    item and not (_CASE_PERSON.match(item) or item.startswith(_CASE_LABEL) or _CASE_ANALYSIS.match(item))
                    for item in items
                )
                if not (players or examples):
                    break
                entries.extend(roots)
                expects_examples = False
            else:
                break
            body.append(content)
            end = block_end
            j += 1
        if not body:
            i += 1
            continue
        prefix = md[cursor:start]
        if prefix and not prefix.endswith(("\n\n", "\r\n\r\n")):
            prefix = prefix.rstrip() + "\n\n"
        output.extend((prefix, f"**{_CASE_LABEL}**\n\n"))
        if quote_body:
            body = ["\n".join(f"> {line.strip()}" if line.strip() else ">" for line in part.splitlines()) for part in body]
        output.append("\n\n".join(body))
        if end < len(md):
            output.append("\n" if md[end:].startswith(("\n", "\r\n")) else "\n\n")
        elif md.endswith(("\n", "\r")):
            output.append("\n")
        if not in_core:
            specs.append({"heading": heading, "blocks": [{"kind": "text", "plain": _CASE_LABEL}, *entries]})
        cursor = end
        i = j
    output.append(md[cursor:])
    return "".join(output), specs


_FEISHU_SAMPLE_NOTE_RE = re.compile(r"^本次调研共收集\s*\d+\s*份有效(?:回复|回答)")
_FEISHU_BACKGROUND_TITLE = re.compile(r"^(?:[一二三四五六七八九十\d]+[、.．)）]\s*)?调研背景$")
_FEISHU_CORE_TITLE = re.compile(r"^(?:[一二三四五六七八九十\d]+[、.．)）]\s*)?核心结论$")
_FEISHU_DETAIL_DIVIDER = re.compile(r"^(?:-{3,}\s*)?以下为详细信息，各位可以按需查看(?:\s*-{3,})?$")
_FEISHU_TOPIC_EXCLUDED = re.compile(
    r"^(?:(?:本节总结|本章总结|章节总结|本部分总结)\s*[:：]?$|"
    r"(?:观点|分析推断)\s*[:：]|相关具体信息引用|提及情况|跨题提及情况|典型玩家案例)"
)
_FEISHU_STATS_LINE = re.compile(
    r"^(?:[|>]|[-*+]\s*(?:\*\*)?(?:均值|平均值|中位数|标准差|样本量|有效样本量|频数|占比)(?:\*\*)?\s*[:：])"
)


def _strip_sample_note_markup(line: str) -> str:
    text = line.strip().removeprefix(">").strip()
    for marker in ("**", "*"):
        if len(text) > len(marker) * 2 and text.startswith(marker) and text.endswith(marker):
            return text[len(marker):-len(marker)].strip()
    return text


def _is_sample_note_line(line: str) -> bool:
    # The imported block is matched by visible text. Use the same text here
    # so a colored note isn't also rebuilt inside the core conclusions.
    text = line.strip().removeprefix(">").strip()
    return "份" in text and bool(_FEISHU_SAMPLE_NOTE_RE.match(inline_text(text)))


def _feishu_section_ranges(lines: list[str]) -> tuple[list[tuple[int, int, str, str]], set[int]]:
    """Find top-level body sections and protect literal lines inside fenced blocks."""
    sections, literal = [], set()
    section = None
    fence = ""
    for i, line in enumerate(lines):
        stripped = line.strip()
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            literal.add(i)
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
            literal.add(i)
            continue
        heading = re.match(r"^ {0,3}(#{1,2})[ \t]+(\S.*?)\s*$", line)
        if not (heading or stripped in (CORE_START, CORE_END) or _FEISHU_DETAIL_DIVIDER.fullmatch(stripped)):
            continue
        if section:
            start, title, kind = section
            sections.append((start, i, title, kind))
            section = None
        if heading and heading[1] == "##":
            title = heading[2]
            if title == "原文附录":
                literal.update(range(i, len(lines)))
                break
            plain_title = inline_text(title).strip()
            kind = "chapter"
            if _FEISHU_BACKGROUND_TITLE.fullmatch(plain_title):
                kind = "background"
            elif _FEISHU_CORE_TITLE.fullmatch(plain_title):
                kind = "core"
            section = (i, plain_title if kind != "chapter" else title, kind)
    if section:
        start, title, kind = section
        sections.append((start, len(lines), title, kind))
    return sections, literal


def _feishu_sample_notes(lines: list[str], start: int, end: int, literal: set[int]) -> dict[int, str]:
    return {
        i: _strip_sample_note_markup(lines[i])
        for i in range(start + 1, end)
        if i not in literal and _is_sample_note_line(lines[i])
    }


def _prep_feishu_export_md(
    md: str, mode: str = "", *, include_disclaimer: bool = True, manual: bool = False,
) -> str:
    """Prepare Feishu headings, opening sections and sample notes for import."""
    if not md:
        return md

    prepared = _inject_disclaimer(md, mode=mode) if include_disclaimer else md
    if not manual and mode not in {"comment", "interview", "annotate"}:
        prepared = fold_categorical_tables(prepared)
    linked_parts = {target for _, _, _, target in _part_jump_links(prepared)}
    lines = prepared.splitlines()
    sections, literal = _feishu_section_ranges(lines)
    background = next((section for section in sections if section[3] == "background"), None)
    core = next((section for section in sections if section[3] == "core"), None)
    # Native tables keep the imported body outside the core callout.
    core_has_table = bool(core and any(
        i not in literal and i + 1 not in literal and "|" in lines[i] and _CASE_TABLE_DIVIDER.fullmatch(lines[i + 1])
        for i in range(core[0] + 1, core[1] - 1)
    ))
    notes = _feishu_sample_notes(lines, core[0], core[1], literal) if core else {}
    insert_at = None
    if notes:
        insert_at = background[1] if background else core[0] + 1
        while background and insert_at > background[0] + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
    background_notes = _feishu_sample_notes(lines, background[0], background[1], literal) if background else {}

    def note_markdown(index, note):
        original = lines[index].strip().removeprefix(">").strip()
        return original if manual and original.startswith("*") else f"*{note}*"

    new_notes = list(dict.fromkeys(
        note_markdown(index, note) for index, note in notes.items() if note not in background_notes.values()
    ))
    section_kinds = {
        i: kind for start, end, _, kind in sections for i in range(start + 1, end)
    }
    topic_boundaries = {
        i: end
        for start, end, _, kind in sections
        if kind == "chapter" and not any(
            j not in literal and re.match(r"^ {0,3}###[ \t]+", lines[j]) for j in range(start + 1, end)
        )
        for i in range(start + 1, end)
    }
    output: list[str] = []
    disclaimer_texts = {
        REPORT_DISCLAIMER.removeprefix("> ").strip(),
        QUALITATIVE_DISCLAIMER.removeprefix("> ").strip(),
        COMMENT_DISCLAIMER.removeprefix("> ").strip(),
    }
    part_heading_re = re.compile(
        r"^(#{2,6})\s+Part\s*\d+\s*[:：.、-]?\s*(.+?)\s*$",
        re.IGNORECASE,
    )

    for i, line in enumerate(lines):
        if i == insert_at and new_notes:
            for note in new_notes:
                output.extend(("", note))
            if line.strip():
                output.append("")
        if i in literal:
            output.append(line)
            continue
        stripped = line.strip()
        if stripped in (CORE_START, CORE_END) or i in notes:
            continue
        if re.match(r"^ {0,3}#(?:\s|$)", line):
            # Feishu's document name is plain text. Keep a formatted H1 in
            # the body as well so its runs can be restored after import.
            title = stripped[1:].lstrip()
            if any(style for _, style in inline_runs(title)):
                output.append(line)
            continue
        if i in background_notes:
            output.append(note_markdown(i, background_notes[i]))
            continue

        quote_text = stripped.removeprefix(">").strip()
        if quote_text in disclaimer_texts:
            output.append(f"> *{quote_text}*")
            continue
        if stripped.startswith(">") and i > 0 and _CASE_LIST_ITEM.match(lines[i - 1]):
            output.extend(("", line))
            continue

        kind = section_kinds.get(i)
        if kind == "core":
            if stripped == "---":
                continue
            heading = re.match(r"^(#{3,6})\s+(.+?)\s*$", stripped)
            if heading:
                marker, title = heading.groups()
                if core_has_table:
                    output.append(f"{marker} {_clean_core_group_title(title)}")
                    continue
                if title == "总体判断":
                    continue
                title = _clean_core_group_title(title)
                output.append(f"{marker} {title}" if manual else f"**{title}**")
                continue

        part_heading = part_heading_re.match(stripped)
        if part_heading and kind != "core":
            numbered = _PART_HEADING.match(stripped[len(part_heading[1]):].lstrip())
            if part_heading[1] == "##" and numbered and f"part-{numbered[1]}" in linked_parts:
                output.append(line)
                continue
            output.append(f"{part_heading.group(1)} {part_heading.group(2).strip()}")
            continue
        if i in topic_boundaries:
            topic = re.fullmatch(r" {0,3}\*\*([^*\n]{2,40})\*\*[ \t]*", line)
            if topic:
                title = topic[1].strip()
                following = next((part.strip() for part in lines[i + 1:topic_boundaries[i]] if part.strip()), "")
                if not (
                    _FEISHU_TOPIC_EXCLUDED.match(title)
                    or re.search(r"[。！？!?]$", title)
                    or re.match(r"^(?:[（(][一二三四五六七八九十\d]+[)）]|分歧[一二三四五六七八九十\d]+\s*[:：])", title)
                    or _FEISHU_STATS_LINE.match(following)
                ):
                    output.append(f"### {stripped if manual else title}")
                    continue
        output.append(line)
    if insert_at == len(lines) and new_notes:
        output.extend(["", *new_notes])
    return "\n".join(output).lstrip("\n")


def _clean_core_group_title(title: str) -> str:
    """把核心结论内的 ``Part X 标题：关键发现`` 清理为业务标题。"""
    clean = re.sub(
        r"^Part\s*\d+\s*[:：.、-]?\s*",
        "",
        str(title or "").strip(),
        flags=re.IGNORECASE,
    )
    clean = re.sub(r"\s*[:：]\s*关键发现\s*$", "", clean)
    return clean.strip() or str(title or "").strip()


def _extract_feishu_callout_sections(md: str, *, player_cases: bool = False) -> list[dict]:
    """Keep opening headings in the outline and specify each callout's body."""
    lines = md.splitlines()
    sections, literal = _feishu_section_ranges(lines)
    core = next((section for section in sections if section[3] == "core"), None)
    notes = _feishu_sample_notes(lines, core[0], core[1], literal) if core else {}
    result = []
    for kind in ("background", "core"):
        section = next((section for section in sections if section[3] == kind), None)
        if not section:
            continue
        start, end, title, _ = section
        body = _strip_part_jump_links("\n".join(
            lines[i] for i in range(start + 1, end)
            if i not in notes and (i in literal or not re.fullmatch(r" {0,3}#\s*", lines[i]))
        )).split("\n")
        if kind == "background":
            existing = _feishu_sample_notes(lines, start, end, literal)
            body.extend(f"*{note}*" for note in dict.fromkeys(notes.values()) if note not in existing.values())
        if not any(line.strip() and line.strip() != "---" for line in body):
            continue
        spec = {"title": title, "kind": kind, "lines": body, "occurrence": 1}
        if kind == "core" and player_cases:
            formatted, cases = _prepare_feishu_player_cases("\n".join(body), quote_body=True)
            if cases:
                spec.update(lines=formatted.splitlines(), player_cases=True)
        result.append(spec)
    return result


def _add_formatted_run(paragraph, text: str, *, header: bool = False):
    # Keep ordinary Markdown link addresses visible, as in earlier Word exports.
    for content, style in inline_runs(text, links=False):
        run = paragraph.add_run(content)
        if header or style.get("bold"):
            run.bold = True
        if style.get("italic"):
            run.italic = True
        if style.get("underline"):
            run.underline = True
        if style.get("strikethrough"):
            run.font.strike = True
        if style.get("inline_code"):
            run.font.name = "Courier New"
        if fg := FG_HEX.get(style.get("text_color")):
            run.font.color.rgb = RGBColor.from_string(fg)
        if bg := BG_HEX.get(style.get("background_color")):
            # Word's highlight palette is limited; run shading supports exact RGB.
            shading = OxmlElement("w:shd")
            shading.set(qn("w:val"), "clear")
            shading.set(qn("w:color"), "auto")
            shading.set(qn("w:fill"), bg)
            run._r.get_or_add_rPr().append(shading)


def _parse_md_table(lines: list[str]) -> list[list[str]]:
    result = []
    for index, line in enumerate(lines):
        if index == 1 and re.match(r'^\|[\s\-|:]+\|$', line.strip()):
            continue
        # Match the editor's escaped pipes and backslashes before parsing styles.
        cells = [""]
        for piece in re.split(r"(\\[\\|]|\|)", line.strip().removeprefix("|")):
            if piece == "|":
                cells.append("")
            else:
                cells[-1] += piece[1:] if piece in ("\\|", "\\\\") else piece
        if len(cells) > 1 and not cells[-1]:
            cells.pop()
        result.append([cell.strip() for cell in cells])
    return result


def markdown_to_docx(md_text: str) -> bytes:
    md_text = _strip_part_jump_links(md_text)
    doc = Document()
    section = doc.sections[0]
    section.page_width = Inches(8.27)
    section.page_height = Inches(11.69)
    section.left_margin = Inches(1.18)
    section.right_margin = Inches(1.18)
    section.top_margin = Inches(0.98)
    section.bottom_margin = Inches(0.98)

    style = doc.styles['Normal']
    style.font.name = 'Calibri'
    style.font.size = Pt(11)
    style.element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')

    lines = md_text.split('\n')
    i = 0
    fence = ""
    while i < len(lines):
        line = lines[i]

        marker = _CASE_FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            else:
                doc.add_paragraph().add_run(line).font.name = "Courier New"
        elif marker:
            fence = marker[1]
        elif heading := _CASE_HEADING.match(line):
            _add_formatted_run(doc.add_heading(level=len(heading[1])), heading[2])
        elif line.startswith('|'):
            table_lines = []
            while i < len(lines) and lines[i].startswith('|'):
                table_lines.append(lines[i]); i += 1
            table_data = _parse_md_table(table_lines)
            if table_data:
                num_cols = max(len(r) for r in table_data)
                tbl = doc.add_table(rows=len(table_data), cols=num_cols)
                tbl.style = 'Table Grid'
                for ri, row_data in enumerate(table_data):
                    for ci, content in enumerate(row_data):
                        paragraph = tbl.cell(ri, ci).paragraphs[0]
                        _add_formatted_run(paragraph, content, header=ri == 0)
            continue
        elif line.startswith('- ') or line.startswith('* '):
            p = doc.add_paragraph(style='List Bullet'); p.clear()
            _add_formatted_run(p, line[2:].strip())
        elif re.match(r'^\d+\.\s', line):
            p = doc.add_paragraph(style='List Number'); p.clear()
            _add_formatted_run(p, re.sub(r'^\d+\.\s', '', line).strip())
        elif line.startswith('> '):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.5)
            _add_formatted_run(p, line[2:].strip())
        elif line.strip() in ('---', '***', '___'):
            doc.add_paragraph()
        elif not line.strip():
            pass
        else:
            p = doc.add_paragraph(); _add_formatted_run(p, line.strip())

        i += 1

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.read()


class _PdfBody(HTMLParser):
    """Keep printable Markdown structure, never execute submitted HTML or fetch embeds."""

    _tags = frozenset(
        "h1 h2 h3 h4 h5 h6 p strong b em i u s del span br hr ol ul li blockquote "
        "pre code table thead tbody tfoot tr th td sup sub a div dl dt dd abbr".split()
    )

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = ""

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in ("script", "style", "template", "iframe", "noscript"):
            self.skip = tag
            return
        if tag not in self._tags:
            return
        safe = color_attributes(attrs) if tag == "span" else ""
        values = dict(attrs)
        if tag == "a" and re.fullmatch(r"https?://\S+", values.get("href") or "", re.I):
            safe = f' href="{html.escape(values["href"])}"'
        elif tag == "ol" and (values.get("start") or "").isdigit():
            safe = f' start="{values["start"]}"'
        elif tag in ("th", "td"):
            align = re.fullmatch(r"text-align:\s*(left|center|right);?", values.get("style") or "")
            if align:
                safe = f' style="text-align: {align[1]}"'
        self.parts.append(f"<{tag}{safe}>")

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip == tag:
                self.skip = ""
        elif tag in self._tags and tag not in ("br", "hr"):
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(html.escape(data, quote=False))

    def handle_comment(self, data):
        if not self.skip and data in ("CORE_START", "CORE_END"):
            self.parts.append(f"<!--{data}-->")


def report_markdown_to_pdf(md_text: str, mode: str = "") -> bytes:
    md_text = _strip_part_jump_links(_inject_disclaimer(md_text or "", mode=mode))
    body = markdown_lib.markdown(
        md_text,
        extensions=["extra", "sane_lists", "nl2br", ReportInlineExtension()],
        output_format="html5",
    )
    safe_body = _PdfBody()
    safe_body.feed(body)
    safe_body.close()
    body = _wrap_report_highlights("".join(safe_body.parts))
    title_m = re.search(r"^#\s+(.+?)$", md_text, re.MULTILINE)
    title = inline_text(title_m.group(1).strip()) if title_m else "调研报告"
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>{html.escape(title)}</title>
  <style>{PDF_CSS}</style>
</head>
<body>{body}</body>
</html>"""
    return html_to_pdf_bytes(doc)


def _html_to_pdf_with_weasyprint(doc: str) -> bytes:
    from weasyprint import HTML  # type: ignore

    html_obj = HTML(string=doc)
    rendered = html_obj.render()
    pages = getattr(rendered, "pages", []) or []
    if len(pages) <= 1:
        runtime_log("PDF 导出", "success", "PDF 已使用排版引擎生成单页文件")
        return rendered.write_pdf()

    total_height_px = sum(float(getattr(page, "height", 14 * 96) or 14 * 96) for page in pages)
    total_height_in = min(max(total_height_px / 96 + 1.0, 14.0), 500.0)
    runtime_log(
        "PDF 导出", "progress",
        "首次排版产生多页，正在调整页面高度后重新生成单页文件",
        pages=len(pages), target_height_inches=f"{total_height_in:.2f}",
    )
    return HTML(string=_set_pdf_page_height(doc, total_height_in)).write_pdf()


def _find_pdf_browser() -> str:
    candidates = [
        os.getenv("PDF_BROWSER_PATH", "").strip(),
        shutil.which("google-chrome"),
        shutil.which("google-chrome-stable"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("microsoft-edge"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/snap/bin/chromium",
        "/usr/lib/chromium/chromium",
        "/usr/lib/chromium-browser/chromium-browser",
        "/opt/google/chrome/chrome",
        "/usr/bin/microsoft-edge",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    raise RuntimeError("未找到可用于生成 PDF 的 Chrome/Edge/Chromium，请安装浏览器或设置 PDF_BROWSER_PATH")


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_cdp_target(port: int, timeout_seconds: float = 10.0) -> str:
    deadline = time.time() + timeout_seconds
    last_err = ""
    while time.time() < deadline:
        try:
            with urlopen(f"http://127.0.0.1:{port}/json", timeout=0.5) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return target["webSocketDebuggerUrl"]
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.1)
    raise RuntimeError(f"等待浏览器调试端口超时：{last_err}")


def _html_to_pdf_with_browser(doc: str) -> bytes:
    browser = _find_pdf_browser()
    last_err: Exception | None = None
    for headless_arg in ("--headless=new", "--headless"):
        try:
            return _html_to_pdf_with_browser_cmd(doc, browser, headless_arg)
        except Exception as exc:
            last_err = exc
            runtime_log(
                "PDF 导出", "warning",
                "浏览器排版方式本次尝试失败，正在尝试其他启动方式",
                browser_mode=headless_arg, error=exc,
            )
    raise RuntimeError(f"浏览器 PDF 生成失败：{last_err}")


def _html_to_pdf_with_browser_cmd(doc: str, browser: str, headless_arg: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="survey_pdf_") as tmp:
        tmp_path = Path(tmp)
        html_path = tmp_path / "report.html"
        profile_path = tmp_path / "profile"
        html_path.write_text(doc, encoding="utf-8")

        port = _free_local_port()
        cmd = [
            browser,
            headless_arg,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_path}",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--hide-scrollbars",
            "--window-size=960,800",
            html_path.as_uri(),
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            ws_url = _wait_for_cdp_target(port)
            from websockets.sync.client import connect

            with connect(ws_url, open_timeout=10, max_size=None) as ws:
                msg_id = 0

                def cdp(method: str, params: dict | None = None) -> dict:
                    nonlocal msg_id
                    msg_id += 1
                    ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
                    while True:
                        data = json.loads(ws.recv())
                        if data.get("id") != msg_id:
                            continue
                        if "error" in data:
                            raise RuntimeError(f"{method} failed: {data['error']}")
                        return data.get("result", {})

                cdp("Page.enable")
                cdp("Runtime.evaluate", {
                    "expression": (
                        "new Promise(resolve => {"
                        " if (document.readyState === 'complete') resolve(true);"
                        " else window.addEventListener('load', () => resolve(true), {once:true});"
                        "})"
                    ),
                    "awaitPromise": True,
                    "returnByValue": True,
                })
                height_result = cdp("Runtime.evaluate", {
                    "expression": (
                        "Math.ceil(Math.max("
                        "document.body.scrollHeight,"
                        "document.documentElement.scrollHeight,"
                        "document.body.offsetHeight,"
                        "document.documentElement.offsetHeight"
                        "))"
                    ),
                    "returnByValue": True,
                })
                height_px = int(height_result.get("result", {}).get("value") or 1200)
                width_in = 10.0
                height_in = round(max(6.0, min((height_px + 24) / 96, 500.0)), 2)
                page_rule = f"@page {{ size: {width_in:g}in {height_in:g}in; margin: 0; }}"
                cdp("Runtime.evaluate", {
                    "expression": (
                        "(() => {"
                        " const previous = document.getElementById('survey-pdf-long-page');"
                        " if (previous) previous.remove();"
                        " const style = document.createElement('style');"
                        " style.id = 'survey-pdf-long-page';"
                        f" style.textContent = {json.dumps(page_rule)};"
                        " document.head.appendChild(style);"
                        " return true;"
                        "})()"
                    ),
                    "returnByValue": True,
                })
                pdf_params = {
                    "printBackground": True,
                    "paperWidth": width_in,
                    "paperHeight": height_in,
                    "marginTop": 0,
                    "marginBottom": 0,
                    "marginLeft": 0,
                    "marginRight": 0,
                    "preferCSSPageSize": True,
                    "scale": 1,
                    "generateDocumentOutline": True,
                }
                try:
                    pdf_result = cdp("Page.printToPDF", pdf_params)
                except RuntimeError as exc:
                    if "generateDocumentOutline" not in str(exc):
                        raise
                    pdf_params.pop("generateDocumentOutline", None)
                    pdf_result = cdp("Page.printToPDF", pdf_params)
                return base64.b64decode(pdf_result["data"])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def html_to_pdf_bytes(doc: str) -> bytes:
    renderer = os.getenv("PDF_RENDERER", "").strip().lower()
    if renderer == "browser":
        try:
            return _html_to_pdf_with_browser(doc)
        except Exception as exc:
            runtime_log(
                "PDF 导出", "warning",
                "指定的浏览器排版失败，正在改用备用排版引擎",
                error=exc,
            )

    try:
        return _html_to_pdf_with_weasyprint(doc)
    except Exception as exc:
        runtime_log(
            "PDF 导出", "warning",
            "默认排版引擎失败，正在改用浏览器方式重试",
            error=exc,
        )

    try:
        return _html_to_pdf_with_browser(doc)
    except Exception as exc:
        runtime_log(
            "PDF 导出", "error",
            "备用浏览器排版也失败，PDF 未能生成",
            error=exc,
        )
        raise


PDF_PAGE_RULE = "@page { size: 10in 14in; margin: 0; }"


PDF_CSS = PDF_PAGE_RULE + PALETTE_CSS + """
* { box-sizing: border-box; print-color-adjust: exact; -webkit-print-color-adjust: exact; }
html {
  margin: 0;
  background: #fff;
}
body {
  font-family: "Noto Sans CJK SC", "Noto Sans CJK", "WenQuanYi Micro Hei", "Microsoft YaHei", "PingFang SC", "Source Han Sans SC", Arial, sans-serif;
  font-size: 13px;
  line-height: 1.75;
  color: #222;
  background: #fff;
  width: auto;
  max-width: 900px;
  margin: 0 auto;
  padding: 36px 44px 48px;
}
h1 {
  font-size: 22px;
  font-weight: 700;
  color: #1a1a1a;
  border-bottom: 2px solid #7c3aed;
  padding-bottom: 8px;
  margin: 0 0 18px;
}
h2 {
  font-size: 17px;
  font-weight: 600;
  color: #2d2d2d;
  margin: 24px 0 10px;
  border-left: 4px solid #7c3aed;
  padding-left: 10px;
  page-break-after: avoid;
}
h3 { font-size: 14.5px; color: #444; margin: 18px 0 8px; page-break-after: avoid; }
h4 { font-size: 13.5px; color: #555; margin: 14px 0 6px; page-break-after: avoid; }
p { margin: 0 0 9px; }
ul, ol { margin: 6px 0 12px 22px; padding: 0; }
li { margin-bottom: 4px; }
blockquote {
  border-left: 3px solid #999;
  padding: 6px 14px;
  margin: 10px 0;
  color: #666;
  font-style: italic;
  background: #f9f9f9;
}
table {
  border-collapse: collapse;
  width: 100%;
  max-width: 100%;
  margin: 14px 0;
  font-size: 11.5px;
  line-height: 1.55;
  page-break-inside: avoid;
  table-layout: auto;
}
thead { display: table-header-group; }
tr { page-break-inside: avoid; }
th {
  background: #f0ebff;
  color: #3d1d8a;
  font-weight: 600;
  padding: 7px 10px;
  border: 1px solid #d6c8ff;
  text-align: left;
  white-space: normal;
  overflow-wrap: anywhere;
  word-break: normal;
}
th:first-child, td:first-child { min-width: 72px; }
td {
  padding: 6px 10px;
  border: 1px solid #e0e0e0;
  vertical-align: top;
  white-space: normal;
  word-break: normal;
  overflow-wrap: anywhere;
}
tr:nth-child(even) td { background: #fafafa; }
img { max-width: 100%; height: auto; }
code { background: #f3f0ff; color: #5b21b6; padding: 1px 5px; border-radius: 3px; font-size: 12px; }
pre { background: #f5f5f5; padding: 12px; border-radius: 4px; overflow-wrap: break-word; white-space: pre-wrap; }
code, pre { font-family: "Noto Sans Mono CJK SC", "Noto Sans CJK SC", "WenQuanYi Micro Hei", "Microsoft YaHei", monospace; }
strong { color: #111; font-weight: 600; }
hr { border: none; border-top: 1px solid #e0e0e0; margin: 20px 0; }
.core-highlight-box {
  background: rgba(139, 92, 246, 0.07);
  border: 1.5px solid rgba(139, 92, 246, 0.22);
  border-radius: 10px;
  padding: 14px 18px 10px;
  margin: 10px 0 16px;
  page-break-inside: avoid;
}
.core-highlight-box h2,
.core-highlight-box h3,
.core-highlight-box h4 { margin-top: 0; }
.core-highlight-box h3 {
  margin: 14px 0 8px;
  padding: 5px 9px;
  border-radius: 7px;
  background: rgba(139, 92, 246, 0.10);
  color: #5b21b6;
  font-size: 14px;
}
.core-highlight-box li { margin-bottom: 8px; }
"""


def _set_pdf_page_height(doc: str, height_in: float) -> str:
    height_in = max(6.0, min(float(height_in), 500.0))
    return doc.replace(PDF_PAGE_RULE, f"@page {{ size: 10in {height_in:.2f}in; margin: 0; }}", 1)


def _wrap_report_highlights(html_text: str) -> str:
    html_text = re.sub(r"<!--CORE_START-->\s*", '<div class="core-highlight-box">', html_text)
    html_text = re.sub(r"\s*<!--CORE_END-->", "</div>", html_text)

    summary_title = r"(?:本章总结|本节总结|章节总结|本部分总结)"
    heading_pat = re.compile(
        rf"(<h[34][^>]*>\s*{summary_title}\s*[:：]?\s*</h[34]>)(.*?)(?=<h[1-6][^>]*>|$)",
        re.S,
    )
    html_text = heading_pat.sub(r'<div class="core-highlight-box">\1\2</div>', html_text)

    paragraph_pat = re.compile(
        rf"(<p>\s*{summary_title}\s*[:：].*?</p>(?:(?!<h[1-6][^>]*>|<table|<pre|<div).)*?)"
        rf"(?=<h[1-6][^>]*>|$)",
        re.S,
    )
    return paragraph_pat.sub(r'<div class="core-highlight-box">\1</div>', html_text)
