"""services/export_history:历史报告导出查询与内容准备（Word / Markdown / PDF / HTML / 飞书）。"""
import asyncio
import re

from fastapi import HTTPException

from app.services.export_html import prepare_html_export
from app.services.report_modes import prepare_report_markdown
from app.services.history_service import get_history_entry
from app.services.report_render import _prep_export_md, markdown_to_docx, report_markdown_to_pdf
from app.services.export_service import prepare_feishu_export_data


def get_history_export_entry(
    history_id: str,
    login: dict | None,
    version=None,
    scope="body",
) -> dict:
    """加载并校验历史记录，找不到则 raise 404。"""
    try:
        entry = get_history_entry(history_id, login, version)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not entry:
        raise HTTPException(status_code=404, detail="历史记录不存在")
    return {**entry, "report_md": prepare_report_markdown(entry, scope)}


def _get_history_report_source(history_id: str, login: dict | None, version=None) -> dict:
    try:
        entry = get_history_entry(history_id, login, version)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not entry:
        raise HTTPException(status_code=404, detail="历史记录不存在")
    if not entry.get("report_md"):
        raise HTTPException(status_code=400, detail="该历史记录没有报告内容")
    return entry


def get_history_feishu_export_data(history_id: str, login: dict | None, version=None, scope="body") -> dict:
    entry = _get_history_report_source(history_id, login, version)
    return prepare_feishu_export_data(entry, scope)


async def prepare_html_history_download(
    history_id: str,
    login: dict | None,
    version=None,
    *,
    request=None,
) -> tuple[bytes, str, str]:
    snapshot = _get_history_report_source(history_id, login, version)
    return await prepare_html_export(snapshot, report_id=history_id, request=request)


async def prepare_word_history_download(
    history_id: str,
    login: dict | None,
    version=None,
    scope="body",
) -> tuple[bytes, str, str]:
    """返回 (docx_bytes, safe_title, title)。"""
    entry = get_history_export_entry(history_id, login, version, scope)
    entry_mode = entry.get("mode") or entry.get("plan", {}).get("mode", "")
    report_md = _prep_export_md(entry.get("report_md", ""), mode=entry_mode, manual=entry.get("kind") == "manual")
    safe = re.sub(r'[\\/:*?"<>|]', "_", entry.get("title", "调研报告"))
    loop = asyncio.get_event_loop()
    docx_bytes = await loop.run_in_executor(None, markdown_to_docx, report_md)
    return docx_bytes, safe, entry.get("title", history_id)


async def prepare_markdown_history_download(
    history_id: str,
    login: dict | None,
    version=None,
    scope="body",
) -> tuple[bytes, str, str]:
    """返回 (md_bytes, safe_title, title)。"""
    entry = get_history_export_entry(history_id, login, version, scope)
    report_md = entry.get("report_md", "")
    if not report_md:
        raise HTTPException(status_code=400, detail="该历史记录没有报告内容")
    entry_mode = entry.get("mode") or entry.get("plan", {}).get("mode", "")
    report_md = _prep_export_md(report_md, mode=entry_mode, manual=entry.get("kind") == "manual")
    safe = re.sub(r'[\\/:*?"<>|]', "_", entry.get("title", "调研报告"))
    return report_md.encode("utf-8"), safe, entry.get("title", history_id)


async def prepare_pdf_history_download(
    history_id: str,
    login: dict | None,
    version=None,
    scope="body",
) -> tuple[bytes, str, str]:
    """返回 (pdf_bytes, safe_title, title)。"""
    entry = get_history_export_entry(history_id, login, version, scope)
    report_md = entry.get("report_md", "")
    if not report_md:
        raise HTTPException(status_code=400, detail="该历史记录没有报告内容")
    entry_mode = entry.get("mode") or entry.get("plan", {}).get("mode", "")
    safe = re.sub(r'[\\/:*?"<>|]', "_", entry.get("title", "调研报告"))
    loop = asyncio.get_event_loop()
    pdf_bytes = await loop.run_in_executor(None, report_markdown_to_pdf, report_md, entry_mode)
    return pdf_bytes, safe, entry.get("title", history_id)
