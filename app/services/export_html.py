"""Render a single, offline Chinese reader from an authorized report version."""
from __future__ import annotations

import asyncio
from contextvars import Context
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from string import Template
from xml.etree import ElementTree as ET

from fastapi import HTTPException
import markdown

from app.core import config
from app.core.report_rich_text import PALETTE_CSS, ReportInlineExtension, color_attributes
from app.core.runtime_logging import runtime_log
from app.services import report_source_translation as translation
from app.services.auth import _current_login
from app.services.feature_access import require_permission, require_record
from app.services.llm_credentials import require_request_llm_api_key, run_with_llm_api_key
from app.services.llm_model_settings import business_model_key, model_operation
from app.services.report_modes import (
    _source_player_number,
    is_retired_quick_report,
    prepare_report_markdown,
    report_player_dossier, dossier_translation_bindings,
)
from app.services.report_postwrite_inputs import is_postwrite
from app.services.question_detect import extract_attachment_urls
from app.services.report_render import (
    _CASE_ANALYSIS, _CASE_EXAMPLE_LEAD, _CASE_FOLLOW_UP, _CASE_LABEL,
    _prep_export_md,
)


# Match report-sources.js. A slash is valid *between* references, never in q1/R2.
_SEQUENCE = re.compile(
    r"(?<![A-Za-z0-9_/])[RP]([0-9]+)(?![A-Za-z0-9_])(?:\s*[、，,/和与及]\s*[RP][0-9]+(?![A-Za-z0-9_]))*"
)
_PLAYER = re.compile(r"[RP][0-9]+")
_TRAILING_DENG = re.compile(r"\s*等(?=$|[\s，。、；：！？,.!?:;）)])")
_CORE = re.compile(r"^(?:[一二三四五六七八九十0-9]+[、.．)）]\s*)?核心结论[:：]?$")
_CASE_PREFIX = re.compile(r"^\s*典型玩家案例(?:\s*[:：｜|]\s*(?=\S)|\s*\n\s*(?=[RP]\d+)|(?:\s*[:：])?\s*$)")
# Match report.js here without changing other export formats' case grouping.
_CASE_PERSON = re.compile(r"^[RP][0-9]+(?:\s*[:：｜|]|\s*(?:号)?玩家|\s+)", re.IGNORECASE)
_TAGS = frozenset(
    "h1 h2 h3 h4 h5 h6 p strong b em i del s u span br hr ul ol li blockquote pre code "
    "table thead tbody tr th td sup sub a".split()
)
_SOURCE_ONLY = re.compile(r"<!-- sources -->(.*?)<!-- /sources -->", re.S)
_PRETRANSLATIONS: set[asyncio.Task] = set()


def _key(label: str) -> str:
    return "R" + (label[1:].lstrip("0") or "0")


@dataclass
class _Citation:
    original: str
    labels: list[str]
    wrapped: bool

    def render(self, players: dict) -> str:
        # Leave unresolved references visible. Never hide them in an incomplete group.
        if len(self.labels) >= 3 and all(_key(label) in players for label in self.labels):
            count = len(self.labels)
            caption = f"{count}位玩家" if self.wrapped else f"{self.labels[0]} 等{count}人"
            return (
                f'<button type="button" class="r-cluster-pill" data-cluster="{",".join(self.labels)}" '
                f'title="包含：{"、".join(self.labels)}" data-original="{escape(self.original)}" '
                'aria-haspopup="dialog" aria-expanded="false">'
                f'{caption} ▾</button>'
            )

        def single(match):
            label = match[0]
            if _key(label) not in players:
                return label
            return (f'<button type="button" class="r-player-ref" data-player-ref="{label}" '
                    f'title="点击查看 {label} 玩家信息与原文">{label}</button>')

        return _PLAYER.sub(single, escape(self.original))


def _strip_case_prefix(element, length):
    """Consume only the leading label, even when emphasis spans the player ID."""
    text = element.text or ""
    element.text = text[length:]
    length -= len(text)
    for child in list(element):
        if length <= 0:
            break
        length = _strip_case_prefix(child, length)
        if length >= 0:
            tail = child.tail or ""
            element.remove(child)
            element.text = tail[length:]
            length -= len(tail)
    # The prefix can end immediately before a button inside <strong>.
    return -1 if length == 0 and len(element) else length


def _case_box(first, prefix):
    _strip_case_prefix(first, prefix.end())
    label = ET.Element("span", {"class": "report-player-case__label"})
    label.text, label.tail, first.text = _CASE_LABEL, first.text, None
    first.insert(0, label)
    return ET.Element("section", {"class": "report-player-case", "aria-label": _CASE_LABEL})


def _case_list(block, examples):
    items = ["".join(item.itertext()).strip() for item in block.findall("li")]
    if items and all(_CASE_PERSON.match(text) for text in items):
        return True
    if not examples or not items:
        return False
    for item in block.iter("li"):
        text = "".join(item.itertext()).strip()
        if not text or _CASE_PERSON.match(text) or text.startswith(_CASE_LABEL):
            return False
        if any(_CASE_ANALYSIS.match(line.strip()) for line in text.splitlines()):
            return False
    return True


def _case_end(parent, end, inline):
    has_player = bool(_CASE_PERSON.match(inline))
    examples = has_player and _CASE_EXAMPLE_LEAD.search(inline)
    while end < len(parent):
        block = parent[end]
        if block.tag == "p":
            text = "".join(block.itertext()).strip()
            if not (_CASE_PERSON.match(text) or has_player and _CASE_FOLLOW_UP.match(text)):
                break
            examples = _CASE_EXAMPLE_LEAD.search(text)
        elif block.tag in ("ol", "ul") and _case_list(block, examples):
            examples = False
        else:
            break
        has_player = True
        end += 1
    return end


def _group_player_cases(parent):
    i = 0
    while i < len(parent):
        first = parent[i]
        i += 1
        if first.tag == "blockquote":
            _group_player_cases(first)
            if not any(child.get("class") == "report-player-case" for child in first):
                continue
            # Preserve runs of ordinary quotations on either side of a marked case.
            parts = []
            quote = ET.Element("blockquote")
            quote.text = first.text
            for child in first:
                if child.get("class") == "report-player-case":
                    if len(quote) or (quote.text or "").strip():
                        parts.append(quote)
                    parts.append(child)
                    quote = ET.Element("blockquote")
                else:
                    quote.append(child)
            if len(quote):
                parts.append(quote)
            parts[-1].tail = (parts[-1].tail or "") + (first.tail or "")
            parent[i - 1:i] = parts
            i += len(parts) - 1
        elif first.tag == "section":
            _group_player_cases(first)
        elif first.tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6"):
            text = "".join(first.itertext())
            if not (prefix := _CASE_PREFIX.match(text)):
                continue
            inline = text[prefix.end():].strip()
            end = _case_end(parent, i, inline)
            if inline or end > i:
                box = _case_box(first, prefix)
                box.extend(parent[i - 1:end])
                parent[i - 1:end] = [box]


def _player_case_html(content):
    if _CASE_LABEL not in content:
        return content
    # Only parse the inert output of _Body, never raw Markdown or user HTML.
    xhtml = re.sub(r"<br>\n?", "<br/>\n", content).replace("<hr>", "<hr/>")
    try:
        root = ET.fromstring(f"<article>{xhtml}</article>")
    except ET.ParseError:
        return content
    _group_player_cases(root)
    for item in root.findall(".//li"):
        first = item[0] if len(item) and item[0].tag == "p" else item
        # A nested list item cannot supply its parent's label.
        text = first.text or ""
        for child in first:
            if child.tag in ("ul", "ol", "p", "blockquote", "table", "pre"):
                break
            text += "".join(child.itertext()) + (child.tail or "")
        if (prefix := _CASE_PREFIX.match(text)) and text[prefix.end():].strip():
            box = _case_box(first, prefix)
            box.text, item.text = item.text, None
            box.extend(item)
            item[:] = [box]
            item.set("class", "report-player-case-list-item")
    if root.find(".//section[@class='report-player-case']") is None:
        return content
    return ET.tostring(root, encoding="unicode", method="html").removeprefix("<article>").removesuffix("</article>")


class _Body(HTMLParser):
    """Rebuild Markdown using inert tags only. Read IDs from the same visible text we render."""

    def __init__(self):
        super().__init__()
        self.parts: list[str | _Citation] = []
        self.refs: dict[str, str] = {}
        self.toc: list[str] = []
        self.title = ""
        self.heading = None
        self.literal = 0
        self.skip = ""
        self.core = False

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in ("script", "style", "template", "iframe", "noscript"):
            self.skip = tag
            return
        if tag in ("a", "pre", "code"):
            self.literal += 1
        if tag not in _TAGS:
            return
        if tag in ("h1", "h2") and self.core:
            self.parts.append("</section>")
            self.core = False
        if tag in ("h1", "h2", "h3"):
            self.heading = (tag, len(self.parts), [])
            if tag != "h1":
                self.parts.append(f'<{tag} id="section-{len(self.toc) + 1}">')
                return
        safe_attrs = color_attributes(attrs) if tag == "span" else ""
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if re.match(r"^https?://", href, re.I) and extract_attachment_urls(href) == [href]:
                safe_attrs = f' href="{escape(href)}" target="_blank" rel="noopener noreferrer"'
        self.parts.append(f"<{tag}{safe_attrs}>")

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.skip = ""
            return
        if tag in ("a", "pre", "code"):
            self.literal = max(0, self.literal - 1)
        if tag not in _TAGS or tag in ("br", "hr"):
            return
        if self.heading and self.heading[0] == tag:
            _, start, text = self.heading
            self.heading = None
            label = "".join(text).strip()
            if tag == "h1":
                self.title = self.title or label
            else:
                sub = " sub" if tag == "h3" else ""
                self.toc.append(f'<li><a class="exp-toc__link{sub}" href="#section-{len(self.toc) + 1}">'
                                f'{escape(label)}</a></li>')
                if tag == "h2" and _CORE.fullmatch(label):
                    self.parts.insert(start, '<section class="exp-callout">')
                    self.core = True
        self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if self.skip:
            return
        if self.heading:
            self.heading[2].append(data)
        if self.literal:
            self.parts.append(escape(data))
            return
        cursor = 0
        for match in re.finditer(r"https?://[^\s<>\"'，,；;、]+", data, re.I):
            urls = extract_attachment_urls(match[0])
            if not urls:
                continue
            self._append_player_text(data[cursor:match.start()])
            url = urls[0]
            self.parts.append(f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{escape(url)}</a>')
            cursor = match.start() + len(url)
        self._append_player_text(data[cursor:])

    def _append_player_text(self, data):
        cursor = 0
        for match in _SEQUENCE.finditer(data):
            labels = {}
            for label in _PLAYER.findall(match[0]):
                key = _key(label)
                labels.setdefault(key, label)
                self.refs.setdefault(key, label)
            start, end = match.span()
            wrapped = False
            if len(labels) >= 3:
                left = re.search(r"[（(]\s*$", data[cursor:start])
                right = left and re.match(r"\s*(?:等\s*)?[）)]", data[end:])
                if right:
                    start -= len(left[0])
                    end += len(right[0])
                    wrapped = True
                elif suffix := _TRAILING_DENG.match(data, end):
                    end = suffix.end()
            self.parts.append(escape(data[cursor:start]))
            self.parts.append(_Citation(data[start:end], list(labels.values()), wrapped))
            cursor = end
        self.parts.append(escape(data[cursor:]))

    def render(self, players):
        content = "".join(part if isinstance(part, str) else part.render(players) for part in self.parts)
        return _player_case_html(content + ("</section>" if self.core else ""))


def _dossiers(snapshot, refs):
    """Index the frozen answers once, then use the platform's exact dossier rules."""
    if not refs or snapshot.get("report_mode") != "quick":
        return {}
    frozen = snapshot.get("input_snapshot") or {}
    indexed = {}
    for question in frozen.get("source_questions") or []:
        if not isinstance(question, dict) or not all(question.get(k) for k in ("question_key", "question")):
            continue
        groups = {}
        for source in question.get("sources") or []:
            if not isinstance(source, dict) or not source.get("response_id") or not isinstance(source.get("text"), str):
                continue
            key = f"R{_source_player_number(source)}"
            if key in refs:
                groups.setdefault(key, []).append(source)
        for key, sources in groups.items():
            indexed.setdefault(key, []).append({**question, "sources": sources})

    players = {}
    for key, spelling in refs.items():
        scoped = {"input_snapshot": {**frozen, "source_questions": indexed.get(key, [])}}
        player = report_player_dossier(scoped, key)
        if player["found"]:
            players[key] = {
                "player_label": spelling,
                **{field: player[field] for field in (
                    "source_id", "source_row", "ids", "profile", "profile_items", "open_answers", "objective_answers", "unattached_attachments"
                )},
            }
    return players


def _prepare(snapshot):
    mode = snapshot.get("mode") or (snapshot.get("plan") or {}).get("mode", "")
    md = _prep_export_md(prepare_report_markdown(snapshot, "body"), mode=mode, manual=snapshot.get("kind") == "manual")
    body = _Body()
    body.feed(markdown.markdown(md, extensions=[
        "tables", "sane_lists", "fenced_code", "nl2br", ReportInlineExtension(),
    ]))
    body.close()
    players = _dossiers(snapshot, body.refs)
    title = str(snapshot.get("title") or body.title or "调研报告").strip() or "调研报告"
    return title, body, players


async def _cache_only(*args, **kwargs):
    # A read-only viewer may reuse translations but must not incur a model call.
    raise PermissionError("仅可使用已有译文")


@model_operation
async def _translate(answers, *, namespace, task_key, cache_only=False, background=False):
    # Leave room for long answers split across multiple model inputs.
    size = min(config.REPORT_SOURCE_TRANSLATION_MAX_ITEMS,
               max(1, config.REPORT_SOURCE_TRANSLATION_MAX_BATCHES // 2))

    async def translate_page(batch):
        try:
            sources = [
                {"question_key": item["question_key"], "question": item["question"],
                 "response_id": item["response_id"], "text": item["text_orig"]}
                for item in batch
            ]
            results = await translation.translate_report_source_items(
                sources, namespace=namespace, task_key=task_key, bulk=True,
                collect=_cache_only if cache_only else None,
            )
        except Exception as exc:
            runtime_log("玩家原文预翻译" if background else "HTML 导出", "warning",
                        "本批译文暂不可用，已保留原文", error_type=type(exc).__name__)
            return
        for answer, result in zip(batch, results):
            if result.get("translation_status") == "complete" and result.get("translation_zh"):
                answer["text_zh"] = result["translation_zh"]
                answer["translation_status"] = "complete"
                for target, field in answer.get("_destinations", []):
                    target[field] = "complete" if field == "translation_status" else result["translation_zh"]

    await asyncio.gather(*(translate_page(answers[start:start + size])
                           for start in range(0, len(answers), size)))


def _foreign_answers(players):
    """Annotate detached display data and deduplicate shared labels/questions."""
    foreign = {}
    for player in players.values():
        # Export labels may preserve P00014; translation IDs always use canonical R14.
        canonical = {**player, "player_label": f"R{_source_player_number(player)}"}
        bindings = dossier_translation_bindings(canonical)
        player["profile_items"] = canonical["profile_items"]
        for answer in player["open_answers"] + player["objective_answers"]:
            text = answer["text"]
            is_foreign = not translation._already_chinese(text)
            answer.update(text_orig=text, text_zh=answer.get("translation_zh") or text, is_foreign=is_foreign,
                          translation_status="failed" if is_foreign else "complete")
        for source, target, field in bindings:
            ref = source["response_id"]
            entry = foreign.setdefault(ref, {**source, "text_orig": source["text"],
                                            "translation_status": "failed", "_destinations": []})
            entry["_destinations"].append((target, field))
            if field == "translation_zh":
                entry["_destinations"].append((target, "text_zh"))
                # Keep the legacy answer status used by the offline viewer.
                entry["_destinations"].append((target, "translation_status"))
    return list(foreign.values())


async def _translation_key(snapshot, request):
    if config.FEISHU_LOGIN_REQUIRED:
        login = await _current_login(request)
        require_record(snapshot, login, write=True)
        require_permission(login, "survey", write=True)
    return await require_request_llm_api_key(request)


async def _fill_translations(players, snapshot, report_id, title, request, *, background=False):
    foreign = await asyncio.to_thread(_foreign_answers, players)
    if not foreign:
        return 0

    # Identical owner, version, question and task scope to translate_report_sources.
    version = snapshot.get("version") or snapshot.get("selected_version") or 1
    namespace = translation.translation_namespace(snapshot, report_id, version)
    options = dict(namespace=namespace, task_key=business_model_key("evidence_translation", snapshot),
                   background=background)
    if not background:
        runtime_log("HTML 导出", "progress", f"正在检查译文缓存，补齐 {len(foreign)} 条玩家档案外语内容的中文译文")
    try:
        if request is None:
            await _translate(foreign, **options)
        else:
            try:
                api_key = await _translation_key(snapshot, request)
            except HTTPException as exc:
                if background:
                    if exc.status_code >= 500:
                        runtime_log("玩家原文预翻译", "warning", "无法取得翻译凭据，已跳过后台翻译",
                                    http_status=exc.status_code)
                    return 0
                await _translate(foreign, cache_only=True, **options)
            else:
                await run_with_llm_api_key(
                    _translate(foreign, **options), api_key, request=request, category="survey",
                    action="证据翻译",
                    reference_id=report_id, history_id=snapshot.get("rerun_target_history_id") or report_id, title=title,
                )
    except Exception as exc:
        if background:
            raise
        runtime_log("HTML 导出", "warning", "无法补齐全部译文，缺失处已保留原文", error_type=type(exc).__name__)
    failed = sum(answer["translation_status"] == "failed" for answer in foreign)
    if failed and background:
        runtime_log("玩家原文预翻译", "warning", f"{failed} 条玩家档案内容未能提前翻译，查看或导出时可重试")
    elif failed:
        runtime_log("HTML 导出", "warning", f"{failed} 条玩家档案内容没有可用译文，已保留原文")
    return failed


async def _pretranslate(snapshot, report_id, request):
    try:
        title, _, players = await asyncio.to_thread(_prepare, snapshot)
        await _fill_translations(players, snapshot, report_id, title, request, background=True)
    except Exception as exc:
        runtime_log("玩家原文预翻译", "warning", "后台翻译未完成，报告已保存，查看或导出时可重试",
                    error_type=type(exc).__name__)


def schedule_referenced_source_pretranslation(snapshot, *, report_id, request):
    """Warm the same versioned cache as the reader, independent of the report stream."""
    try:
        if (request is None or not report_id or snapshot.get("report_mode") != "quick"
                or not is_postwrite(snapshot) or not snapshot.get("report_md")):
            return None
        work = _pretranslate(snapshot, report_id, request)
        try:
            # Don't inherit the writer's credentials, usage observer or model budget.
            task = asyncio.create_task(work, context=Context())
        except Exception:
            work.close()
            raise
        _PRETRANSLATIONS.add(task)
        task.add_done_callback(_PRETRANSLATIONS.discard)
        return task
    except Exception as exc:
        runtime_log("玩家原文预翻译", "warning", "后台翻译未能启动，报告已保存，查看或导出时可重试",
                    error_type=type(exc).__name__)
        return None


def _document(title, version, body, players, failed):
    template = Path(__file__).with_name("export_html_template.html").read_text(encoding="utf-8")
    template = _SOURCE_ONLY.sub(r"\1" if players else "", template)
    embedded = json.dumps(players, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    meta = ["手工版" if version == "manual" else f"V{version}", "只读交互式中文 HTML"]
    if players:
        meta.append(f"引用玩家 {len(players)} 位")
    if failed:
        meta.append(f"{failed} 条未译，已保留原文")
    toc = "".join(body.toc) or '<li><a class="exp-toc__link" href="#report">报告正文</a></li>'
    return Template(template).substitute(
        title=escape(title), meta=escape(" · ".join(meta)), toc=toc, body=body.render(players),
        players=embedded, palette_css=PALETTE_CSS,
    ).encode("utf-8")


async def prepare_html_export(snapshot: dict, *, report_id: str, request=None) -> tuple[bytes, str, str]:
    """Return HTML bytes, safe filename stem and display title for the selected version."""
    if is_retired_quick_report(snapshot):
        raise HTTPException(409, "旧版逐题快速报告已停用，请使用原始数据重新生成")
    version = snapshot.get("version") or snapshot.get("selected_version") or 1
    if snapshot.get("kind") == "manual":
        version = "manual"
    title, body, players = await asyncio.to_thread(_prepare, snapshot)
    failed = await _fill_translations(players, snapshot, report_id, title, request)
    content = await asyncio.to_thread(_document, title, version, body, players, failed)
    safe = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", title)[:120]
    runtime_log("HTML 导出", "success", f"已生成交互式中文 HTML，内含 {len(players)} 位玩家的档案")
    return content, safe, title
