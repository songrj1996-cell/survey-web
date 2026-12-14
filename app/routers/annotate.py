"""routers/annotate:数据标注接口（参数解析 + 权限检查 + HTTP 响应）。

业务编排、SSE 流程、session 推进、历史落库全部在 services/annotate_workflow。
"""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, Query
from fastapi.responses import StreamingResponse

from app.core.responses import _make_download_response
from app.schemas.requests import (
    AnnotateConfirmAIRequest,
    AnnotateConfirmRequest,
    AnnotateQualityReviewRequest,
)
from app.services.annotate_workflow import (
    ai_detect_stream,
    annotate_apply_quality_review,
    annotate_set_column_config,
    annotate_set_confirmed_ai,
    build_and_save_annotate_download,
    get_annotate_history_file,
    handle_annotate_upload,
    peek_annotate_session,
    validate_annotate_session_for_ai,
    validate_annotate_session_for_quality,
    validate_annotate_retry_ids,
)
from app.services.audit import audit_log
from app.services.auth import _current_login, _login_for_request_logging, _require_feature
from app.services.llm_credentials import (
    require_request_llm_api_key,
    run_with_llm_api_key,
    stream_with_llm_api_key,
)
from app.services.session_access import require_session_request_access
from app.services.upload_inspection import inspect_upload_sheets


async def _require_annotate_access(request: Request):
    return await _require_feature(request, "annotate")


from app.services.feature_access import legacy_route_access, require_permission

router = APIRouter(dependencies=[Depends(_require_annotate_access), Depends(legacy_route_access)])
_ANNOTATE_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


@router.post("/api/annotate/upload")
async def annotate_upload(
    request: Request,
    file: UploadFile = File(...),
    sheet_name: str | None = Form(None),
):
    content = await file.read()
    login = await _current_login(request)
    api_key = await require_request_llm_api_key(request)
    result = await run_with_llm_api_key(
        handle_annotate_upload(file.filename or "upload.csv", content, login, sheet_name=sheet_name),
        api_key,
        request=request,
        category="annotate",
        action="上传翻译与识别",
        title=file.filename or "upload.csv",
    )
    await audit_log(
        request, "annotate", "上传标注数据",
        f"文件：{result['filename']}；样本行数：{result['total_rows']}",
        metadata={"session_id": result["session_id"], "rows": result["total_rows"]},
    )
    return result


@router.post("/api/annotate/{sid}/confirm-columns")
async def annotate_confirm_columns(sid: str, req: AnnotateConfirmRequest, request: Request):
    await require_session_request_access(
        request,
        sid,
        login_resolver=_current_login,
        loader=peek_annotate_session,
    )
    task_names = annotate_set_column_config(sid, req.id_col, req.open_text_cols, req.tasks, req.background)
    await audit_log(
        request, "annotate", "确认标注任务",
        f"会话：{sid}；主观题列数：{len(req.open_text_cols)}；任务：{', '.join(task_names) or '未选择'}",
        metadata={"session_id": sid, "open_text_cols": len(req.open_text_cols), "tasks": req.tasks},
    )
    return {"ok": True}


@router.get("/api/annotate/{sid}/run-ai-detect")
async def annotate_run_ai_detect(sid: str, request: Request, retry_ids: list[str] | None = Query(default=None)):
    await require_session_request_access(
        request,
        sid,
        login_resolver=_current_login,
        loader=peek_annotate_session,
    )
    selected = validate_annotate_retry_ids(sid, retry_ids)
    validate_annotate_session_for_ai(sid)
    api_key = await require_request_llm_api_key(request)
    return StreamingResponse(
        stream_with_llm_api_key(
            ai_detect_stream(sid, request, retry_ids=selected),
            api_key,
            request=request,
            category="annotate",
            action="AI 作答识别",
            reference_id=sid,
        ),
        media_type="text/event-stream",
        headers=_ANNOTATE_SSE_HEADERS,
    )


@router.post("/api/annotate/{sid}/confirm-ai")
async def annotate_confirm_ai(sid: str, req: AnnotateConfirmAIRequest, request: Request):
    await require_session_request_access(
        request,
        sid,
        login_resolver=_current_login,
        loader=peek_annotate_session,
    )
    await annotate_set_confirmed_ai(sid, req.confirmed_ai_ids, request)
    await audit_log(
        request, "annotate", "确认 AI 作答结果",
        f"会话：{sid}；确认 AI 作答数：{len(req.confirmed_ai_ids)}",
        metadata={"session_id": sid, "confirmed_count": len(req.confirmed_ai_ids)},
    )
    return {"ok": True, "confirmed_count": len(req.confirmed_ai_ids)}


@router.post("/api/annotate/{sid}/quality-review")
async def annotate_quality_review(
    sid: str,
    req: AnnotateQualityReviewRequest,
    request: Request,
):
    await require_session_request_access(
        request,
        sid,
        login_resolver=_current_login,
        loader=peek_annotate_session,
    )
    result = await annotate_apply_quality_review(
        sid,
        req.player_id,
        req.column_index,
        req.label,
        request,
    )
    await audit_log(
        request,
        "annotate",
        "人工调整回答质量标签",
        f"会话：{sid}；玩家：{req.player_id}；列：{req.column_index}；标签：{req.label}",
        metadata={
            "session_id": sid,
            "player_id": req.player_id,
            "column_index": req.column_index,
            "label": req.label,
        },
    )
    return {"ok": True, **result}


@router.get("/api/annotate/{sid}/run-quality")
async def annotate_run_quality(sid: str, request: Request, retry_ids: list[str] | None = Query(default=None)):
    from app.services.annotate_workflow import quality_stream
    await require_session_request_access(
        request,
        sid,
        login_resolver=_current_login,
        loader=peek_annotate_session,
    )
    selected = validate_annotate_retry_ids(sid, retry_ids)
    validate_annotate_session_for_quality(sid)
    api_key = await require_request_llm_api_key(request)
    return StreamingResponse(
        stream_with_llm_api_key(
            quality_stream(sid, request, retry_ids=selected),
            api_key,
            request=request,
            category="annotate",
            action="回答质量识别",
            reference_id=sid,
        ),
        media_type="text/event-stream",
        headers=_ANNOTATE_SSE_HEADERS,
    )


@router.get("/api/annotate/{sid}/download")
async def annotate_download(sid: str, request: Request):
    await require_session_request_access(
        request,
        sid,
        login_resolver=_current_login,
        loader=peek_annotate_session,
    )
    excel_bytes, download_name = await build_and_save_annotate_download(sid, request)
    await audit_log(
        request, "annotate", "下载标注结果",
        f"会话：{sid}", metadata={"session_id": sid},
    )
    return _make_download_response(
        excel_bytes,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        download_name,
    )


@router.get("/api/annotate-history/{history_id}/download")
async def annotate_history_download(history_id: str, request: Request):
    login = await _current_login(request)
    file_bytes, download_name = get_annotate_history_file(history_id, login)
    await audit_log(
        request, "annotate", "下载历史标注结果",
        f"历史记录：{history_id}；",
        metadata={"history_id": history_id},
    )
    return _make_download_response(
        file_bytes,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        download_name,
    )


annotate_router = router
router = APIRouter()
router.include_router(annotate_router)


@router.post("/api/annotate/inspect-sheets")
async def inspect_annotate_sheets(request: Request, file: UploadFile = File(...)):
    require_permission(_login_for_request_logging(request), "annotate", write=True)
    try:
        return await inspect_upload_sheets(file.filename or "", await file.read())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
