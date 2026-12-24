"""Report inline Markdown shared by the document and HTML renderers."""
from __future__ import annotations

from html.parser import HTMLParser
import re
from xml.etree import ElementTree

from markdown import Markdown
from markdown.extensions import Extension
from markdown.inlinepatterns import SimpleTagInlineProcessor


# Stored Markdown ID -> (Feishu text_element_style ID, exact sRGB).
_FG = {
    "gray": (7, "8F959E"), "red": (1, "D83931"), "orange": (2, "DE7802"),
    "yellow": (3, "DC9B04"), "green": (4, "2EA121"), "blue": (5, "245BDB"),
    "purple": (6, "6425D0"),
}
_BG = {
    "light-gray": (14, "F2F3F5"), "light-red": (1, "FBBFBC"),
    "light-orange": (2, "FED4A4"), "light-yellow": (3, "FFF67A"),
    "light-green": (4, "B7EDB1"), "light-blue": (5, "BACEFD"),
    "light-purple": (6, "CDB2FA"), "gray": (7, "DEE0E3"), "dark-gray": (15, "BBBFC4"),
    "red": (8, "F54A45"), "orange": (9, "F8A035"), "yellow": (10, "F5E427"),
    "green": (11, "62CF56"), "blue": (12, "7BA2FB"), "purple": (13, "AD82F7"),
}
FG_HEX = dict(_FG.values())
BG_HEX = dict(_BG.values())
PALETTE_CSS = "\n".join(
    f'[data-{attr}="{name}"] {{ {prop}: #{rgb.lower()}; }}'
    for attr, prop, palette in (("fg", "color", _FG), ("bg", "background-color", _BG))
    for name, (_, rgb) in palette.items()
) + """
[data-fg] strong, [data-fg] em, [data-fg] u, [data-fg] code, [data-fg] a { color: inherit; }
del, s { text-decoration: line-through; }
u { text-decoration: underline; }
"""


def color_attributes(attrs) -> str:
    """Rebuild both attributes from closed sets. Never copy any raw HTML."""
    values = dict(attrs)
    return "".join(
        f' {key}="{values[key]}"'
        for key, palette in (("data-fg", _FG), ("data-bg", _BG))
        if values.get(key) in palette
    )


class ReportInlineExtension(Extension):
    def extendMarkdown(self, md):
        # After code spans, escapes, links and HTML, before emphasis. Fenced
        # blocks have already been isolated by Markdown's block processors.
        md.ESCAPED_CHARS = [*md.ESCAPED_CHARS, "~"]
        md.inlinePatterns.register(SimpleTagInlineProcessor(
            r"(?<!~)(~~)(?![~\s])(.+?)(?<![~\s])~~(?!~)", "del"
        ), "report_strike", 75)


_FLAGS = {
    "b": "bold", "strong": "bold", "em": "italic", "i": "italic", "u": "underline",
    "del": "strikethrough", "s": "strikethrough", "strike": "strikethrough",
    "code": "inline_code",
}


class _InlineRuns(HTMLParser):
    """Flatten nested inline styles, restoring the outer style at each close."""

    def __init__(self):
        super().__init__()
        self.stack = [("", {})]
        self.runs = []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.handle_data("\n")
            return
        if tag not in _FLAGS and tag not in ("span", "a"):
            return
        style = self.stack[-1][1].copy()
        values = dict(attrs)
        if tag == "span":
            if fg := _FG.get(values.get("data-fg")):
                style["text_color"] = fg[0]
            if bg := _BG.get(values.get("data-bg")):
                style["background_color"] = bg[0]
        elif tag == "a":
            href = values.get("href") or ""
            if re.fullmatch(r"https?://\S+", href, re.I):
                style["link"] = {"url": href}
        else:
            style[_FLAGS[tag]] = True
        self.stack.append((tag, style))

    def handle_endtag(self, tag):
        if len(self.stack) > 1 and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_data(self, data):
        if data:
            self.runs.append((data, self.stack[-1][1]))


def inline_runs(text: str, *, links: bool = True) -> list[tuple[str, dict]]:
    """Parse just one paragraph/cell, never treating its content as a list or heading."""
    if not text:
        return []
    if not re.search(r"[*_~`<&\[\\]", text):
        return [(text, {})]
    md = Markdown(extensions=[ReportInlineExtension()])
    if not links:
        md.inlinePatterns.deregister("link")
    # Run the same inline and HTML-restoration stages as Markdown.convert.
    # Skip block parsing and whitespace stripping for fragments such as " 1. ".
    root = ElementTree.Element("div")
    paragraph = ElementTree.SubElement(root, "p")
    paragraph.text = text.replace("\x02", "").replace("\x03", "")
    md.treeprocessors["inline"].run(root)
    rendered = md.serializer(paragraph)
    for processor in md.postprocessors:
        rendered = processor.run(rendered)
    parser = _InlineRuns()
    parser.feed(rendered)
    parser.close()
    return parser.runs


def inline_text(text: str) -> str:
    """Plain label for a document name or section lookup, without markup."""
    return "".join(value for value, _ in inline_runs(text))
