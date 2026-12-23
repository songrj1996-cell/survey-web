"""services/export_download:会话报告下载内容准备（Word / Markdown / PDF / HTML）。"""
import asyncio
import re

from fastapi import HTTPException

from app.core.report_rich_text import inline_text
from app.services.export_html import prepare_html_export
from app.services.report_history import _supports_report_versions, postwrite_session_version_source
from app.services.report_render import _prep_export_md, markdown_to_docx, report_markdown_to_pdf
from app.services.report_modes import MODE_SNAPSHOT_FIELDS, is_retired_quick_report, prepare_report_markdown
from app.services.report_versions import normalize_report_versions, resolve_report_version
from app.storage.sessions import get_session
from app.services.export_service import prepare_feishu_export_data


def _extract_title(report_md: str) -> tuple[str, str]:
    """从 Markdown 提取标题，返回 (title, safe_title)。"""
    m = re.search(r"^#\s+(.+?)$", report_md, re.MULTILINE)
    title = inline_text(m.group(1).strip()) if m else "调研报告"
    safe = re.sub(r'[\\/:*?"<>|]', "_", title)
    return title, safe


def _get_session_report_source(session_id: str, version=None) -> dict:
    sess = get_session(session_id)
    if is_retired_quick_report(sess):
        raise HTTPException(status_code=409, detail="旧版逐题快速报告已停用，请使用原始数据重新生成")
    try:
        if not _supports_report_versions(sess) or not normalize_report_versions(sess):
            return sess
        sess = postwrite_session_version_source(session_id, sess)
        selected = resolve_report_version(
            sess,
            None if version in (None, "") else version,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {**{k: v for k, v in sess.items() if k not in MODE_SNAPSHOT_FIELDS}, **selected}


async def prepare_word_download(
    session_id: str,
    version=None,
    scope="body",
) -> tuple[bytes, str, str]:
    """返回 (docx_bytes, safe_title, title)。"""
    sess = _get_session_report_source(session_id, version)
    report_md = prepare_report_markdown(sess, scope)
    if not report_md:
        raise HTTPException(status_code=400, detail="还没有生成报告")
    report_md = _prep_export_md(report_md, mode=sess.get("mode") or "", manual=sess.get("kind") == "manual")
    title, safe = _extract_title(report_md)
    loop = asyncio.get_event_loop()
    docx_bytes = await loop.run_in_executor(None, markdown_to_docx, report_md)
    return docx_bytes, safe, title


async def prepare_markdown_download(
    session_id: str,
    version=None,
    scope="body",
) -> tuple[bytes, str, str]:
    """返回 (md_bytes, safe_title, title)。"""
    sess = _get_session_report_source(session_id, version)
    report_md = prepare_report_markdown(sess, scope)
    if not report_md:
        raise HTTPException(status_code=400, detail="还没有生成报告")
    report_md = _prep_export_md(report_md, mode=sess.get("mode") or "", manual=sess.get("kind") == "manual")
    title, safe = _extract_title(report_md)
    return report_md.encode("utf-8"), safe, title


async def prepare_pdf_download(
    session_id: str,
    version=None,
    scope="body",
) -> tuple[bytes, str, str]:
    """返回 (pdf_bytes, safe_title, title)。"""
    sess = _get_session_report_source(session_id, version)
    report_md = prepare_report_markdown(sess, scope)
    if not report_md:
        raise HTTPException(status_code=400, detail="还没有生成报告")
    title, safe = _extract_title(report_md)
    loop = asyncio.get_event_loop()
    pdf_bytes = await loop.run_in_executor(
        None, report_markdown_to_pdf, report_md, sess.get("mode") or ""
    )
    return pdf_bytes, safe, title


async def prepare_html_download(session_id: str, version=None, *, request=None) -> tuple[bytes, str, str]:
    snapshot = _get_session_report_source(session_id, version)
    if not snapshot.get("report_md"):
        raise HTTPException(status_code=400, detail="还没有生成报告")
    return await prepare_html_export(snapshot, report_id=session_id, request=request)


def get_session_export_data(session_id: str, version=None, scope="body") -> tuple[str, str]:
    """返回 (report_md, mode)，供飞书导出使用。"""
    sess = _get_session_report_source(session_id, version)
    report_md = prepare_report_markdown(sess, scope)
    if not report_md:
        raise HTTPException(status_code=400, detail="还没有生成报告")
    return report_md, sess.get("mode") or ""


def get_session_feishu_export_data(session_id: str, version=None, scope="body") -> dict:
    source = _get_session_report_source(session_id, version)
    if not source.get("report_md"):
        raise HTTPException(status_code=400, detail="还没有生成报告")
    return prepare_feishu_export_data(source, scope)
