"""routers/history:历史记录列表 / 详情 / 改名（HTTP 壳）。

列表查询与详情在 services/history_service，改名在 services/report_history。
"""
import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.schemas.requests import (
    HistoryTitleUpdateByIdRequest,
    HistoryTitleUpdateRequest,
    ManualReportEditRequest,
    PartialReportRerunRequest,
)
from app.services.audit import audit_log
from app.services.auth import _current_login
from app.services.history_service import get_history_entry, get_history_list
from app.services.report_history import _update_history_title_by_id
from app.services.survey_service import (
    delete_owned_history_report_version,
    partial_report_rerun_stream,
    save_manual_report_edit,
)

from app.services.feature_access import legacy_route_access

router = APIRouter(dependencies=[Depends(legacy_route_access)])


@router.get("/api/history")
async def get_history(request: Request, mode: str = ""):
    login = await _current_login(request)
    result = await asyncio.to_thread(get_history_list, login, mode)
    await audit_log(request, "report", "查看历史记录", f"历史报告数：{len(result)}")
    return result


@router.get("/api/history/{hist_id}")
async def get_history_item(
    hist_id: str,
    request: Request,
    version: str | None = None,
):
    login = await _current_login(request)
    try:
        entry = await asyncio.to_thread(get_history_entry, hist_id, login, version)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not entry:
        raise HTTPException(status_code=404, detail="历史记录不存在")
    await audit_log(
        request,
        "report",
        "打开历史报告",
        f"报告：{entry.get('title', hist_id)}",
        metadata={
            "history_id": hist_id,
            "version": entry.get("version"),
        },
    )
    return entry


@router.put("/api/history/{hist_id}/manual-edit")
async def save_history_manual_edit(hist_id: str, req: ManualReportEditRequest, request: Request):
    result = save_manual_report_edit(
        hist_id, await _current_login(request), report_md=req.report_md, base_version=req.base_version,
        from_history=True,
    )
    await audit_log(
        request, "report", "保存历史报告手工版", f"报告：{hist_id}；基于 V{result['base_version']}",
        metadata={"history_id": hist_id, "version": result["version"], "base_version": result["base_version"]},
    )
    return result


@router.post("/api/history/{hist_id}/partial-rerun")
async def partial_rerun_history_version(
    hist_id: str,
    req: PartialReportRerunRequest,
    request: Request,
):
    return StreamingResponse(
        partial_report_rerun_stream(
            hist_id,
            request,
            base_version=req.base_version,
            target_type=req.target_type,
            target_key=req.target_key,
            instruction=req.instruction,
        ),
        media_type="text/event-stream",
    )


@router.delete("/api/history/{hist_id}/versions/{version}")
async def delete_history_version(
    hist_id: str,
    version: int | Literal["manual"],
    request: Request,
):
    login = await _current_login(request)
    result = delete_owned_history_report_version(hist_id, version, login)
    await audit_log(
        request,
        "report",
        "删除历史报告版本",
        f"报告：{hist_id}；版本：V{version}",
        metadata={"history_id": hist_id, "version": version},
    )
    return result


@router.patch("/api/history-title")
async def update_history_title_by_body(req: HistoryTitleUpdateByIdRequest, request: Request):
    login = await _current_login(request)
    result = _update_history_title_by_id(req.id, req.title, login)
    await audit_log(request, "report", "修改报告名称", f"{req.id} → {result.get('title', req.title)}", metadata={"history_id": req.id})
    return result


@router.post("/api/history-title")
async def update_history_title_by_body_post(req: HistoryTitleUpdateByIdRequest, request: Request):
    login = await _current_login(request)
    result = _update_history_title_by_id(req.id, req.title, login)
    await audit_log(request, "report", "修改报告名称", f"{req.id} → {result.get('title', req.title)}", metadata={"history_id": req.id})
    return result


@router.patch("/api/history/{hist_id}/title")
async def update_history_title(hist_id: str, req: HistoryTitleUpdateRequest, request: Request):
    login = await _current_login(request)
    result = _update_history_title_by_id(hist_id, req.title, login)
    await audit_log(request, "report", "修改报告名称", f"{hist_id} → {result.get('title', req.title)}", metadata={"history_id": hist_id})
    return result


@router.post("/api/history/{hist_id}/title")
async def update_history_title_post(hist_id: str, req: HistoryTitleUpdateRequest, request: Request):
    login = await _current_login(request)
    result = _update_history_title_by_id(hist_id, req.title, login)
    await audit_log(request, "report", "修改报告名称", f"{hist_id} → {result.get('title', req.title)}", metadata={"history_id": hist_id})
    return result
