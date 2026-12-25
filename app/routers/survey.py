"""routers/survey:问卷分析主流程接口（参数解析 + 权限检查 + HTTP 响应）。

业务编排、SSE 流程、session 推进、历史落库全部在 services/survey_service。
跑数表(crosstab)模式复用本组的 plan/stats/report/qa 流程，仅上传入口在 routers/crosstab。
"""
from contextlib import aclosing
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, Query
from fastapi.responses import JSONResponse, StreamingResponse
from app.services.survey_service import has_session_model
from app.core.responses import sse_event

from app.core.config import (
    COOKIE_NAME,
    LLM_COLUMN_MODEL,
    LLM_PLANNER_MODEL,
)
from app.schemas.requests import (
    AnalysisPresetApplyRequest,
    ColumnConfirmRequest,
    HistoryQARequest,
    ManualReportEditRequest,
    PlanConfirmRequest,
    PrepareReportRerunRequest,
    QARequest,
    QualitativeContextRequest,
    ReportVersionRequest,
    ReportSourceTranslationRequest,
    SurveyAnalysisSettingsRequest,
)
from app.services.audit import audit_log
from app.services.auth import _current_login, _login_for_request_logging
from app.schemas.report_jobs import RetryReportJobRequest, StartPartialRerunJobRequest, StartReportJobRequest
from app.services import report_jobs
from app.services.llm_credentials import (
    require_request_llm_api_key,
    run_with_llm_api_key,
    stream_with_llm_api_key,
)
from app.services.llm_usage import UsageUnavailableError, get_report_related_usage_summary
from app.services.session_access import require_session_request_access
from app.services.survey_service import (
    apply_analysis_preset_to_session,
    columns_stream,
    columns_require_llm,
    cancel_report_run,
    get_report_player_dossier,
    get_report_sources,
    translate_report_sources,
    prepare_report_history_session,
    confirm_survey_plan,
    compute_survey_stats,
    delete_session_report_version,
    get_analysis_preset_offer_for_session,
    get_session_report_version,
    get_session_report_versions,
    handle_survey_upload,
    history_qa_stream,
    is_survey_plan_approval,
    plan_revision_stream,
    plan_stream,
    prepare_duplicate_report_rerun,
    prepare_history_qa_context,
    qa_stream,
    report_stream,
    report_style_options,
    save_manual_report_edit,
    save_qualitative_context,
    set_survey_columns,
    set_survey_analysis_settings,
    validate_columns_ready,
    validate_plan_confirm_ready,
    validate_plan_ready,
    validate_qa_ready,
    validate_report_ready,
)

from app.services.feature_access import legacy_route_access, require_permission
from app.services.upload_inspection import inspect_upload_sheets

router = APIRouter(dependencies=[Depends(legacy_route_access)])


@router.post("/api/analysis-settings/{session_id}")
async def update_analysis_settings(
    session_id: str, req: SurveyAnalysisSettingsRequest, request: Request,
):
    await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    return set_survey_analysis_settings(session_id, req.report_focus, report_mode=req.report_mode)


@router.post("/api/upload")
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    source_type: str = Form("google"),
    questionnaire_file: UploadFile | None = File(None),
    sheet_name: str | None = Form(None),
):
    content = await file.read()
    questionnaire_content = (
        await questionnaire_file.read() if questionnaire_file is not None else None
    )
    login = await _current_login(request)
    result = await handle_survey_upload(
        file.filename or "upload.csv",
        content,
        login,
        source_type=source_type,
        questionnaire_filename=(
            questionnaire_file.filename if questionnaire_file is not None else None
        ),
        questionnaire_content=questionnaire_content,
        sheet_name=sheet_name,
    )
    await audit_log(
        request, "survey", "上传数据",
        f"文件：{result['filename']}；样本行数：{result['total_rows']}",
        metadata={
            "session_id": result["session_id"],
            "rows": result["total_rows"],
            "source_type": result["source_type"],
            "questionnaire_used": result["questionnaire_used"],
        },
    )
    return result


@router.get("/api/columns/{session_id}")
async def get_columns(session_id: str, request: Request):
    await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    validate_columns_ready(session_id)
    if columns_require_llm(session_id) and not has_session_model(session_id, "columns", (LLM_COLUMN_MODEL,)):
        raise HTTPException(status_code=500, detail="未配置题型识别 LLM 分发服务")
    api_key = await require_request_llm_api_key(request)
    return StreamingResponse(
        stream_with_llm_api_key(
            columns_stream(session_id, request),
            api_key,
            request=request,
            category="survey",
            action="题型识别",
            reference_id=session_id,
        ),
        media_type="text/event-stream",
    )


@router.post("/api/columns/{session_id}/confirm")
async def confirm_columns(session_id: str, req: ColumnConfirmRequest, request: Request):
    login = await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    set_survey_columns(session_id, req.columns, req.selected_question_keys)
    if login is None:
        login = await _current_login(request)
    preset_offer = get_analysis_preset_offer_for_session(session_id, login)
    await audit_log(
        request, "survey", "确认数据列",
        f"会话：{session_id}；确认列数：{len(req.columns)}",
        metadata={"session_id": session_id, "columns": len(req.columns)},
    )
    return {"ok": True, "analysis_preset_offer": preset_offer}


@router.post("/api/analysis-presets/{session_id}/apply")
async def apply_analysis_preset_route(
    session_id: str,
    req: AnalysisPresetApplyRequest,
    request: Request,
):
    login = await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    if login is None:
        login = await _current_login(request)
    preset = apply_analysis_preset_to_session(session_id, login, req.preset_id)
    await audit_log(
        request,
        "survey",
        "复用分析思路",
        f"会话：{session_id}",
        metadata={"session_id": session_id, "preset_id": req.preset_id},
    )
    return {"ok": True, "preset": preset}


@router.post("/api/survey-context/{session_id}")
async def submit_survey_context(session_id: str, req: QualitativeContextRequest, request: Request):
    login = await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    if login is None:
        login = await _current_login(request)
    duplicate_report = save_qualitative_context(session_id, req, login)
    await audit_log(
        request, "survey", "提交业务上下文",
        f"会话：{session_id}",
        metadata={"session_id": session_id},
    )
    return {"ok": True, "duplicate_report": duplicate_report}


@router.get("/api/plan/{session_id}")
async def get_plan(session_id: str, request: Request):
    await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    validate_plan_ready(session_id)
    if not has_session_model(session_id, "plan", (LLM_PLANNER_MODEL,)):
        raise HTTPException(status_code=500, detail="未配置方案规划 LLM 分发服务")
    api_key = await require_request_llm_api_key(request)
    return StreamingResponse(
        stream_with_llm_api_key(
            plan_stream(session_id, request),
            api_key,
            request=request,
            category="survey",
            action="方案规划",
            reference_id=session_id,
        ),
        media_type="text/event-stream",
    )


@router.post("/api/plan/confirm")
async def confirm_plan(req: PlanConfirmRequest, request: Request):
    login = await require_session_request_access(
        request, req.session_id, login_resolver=_current_login,
    )
    validate_plan_confirm_ready(req.session_id)
    if is_survey_plan_approval(req.user_text):
        if login is None:
            login = await _current_login(request)
        result = confirm_survey_plan(req.session_id, login, report_style=req.report_style, plan=req.plan)
        await audit_log(
            request, "survey", "确认分析方案",
            f"会话：{req.session_id}", metadata={"session_id": req.session_id},
        )
        return JSONResponse(result)
    api_key = await require_request_llm_api_key(request)
    return StreamingResponse(
        stream_with_llm_api_key(
            plan_revision_stream(req.session_id, req.user_text, request),
            api_key,
            request=request,
            category="survey",
            action="方案调整",
            reference_id=req.session_id,
        ),
        media_type="text/event-stream",
    )


@router.post("/api/stats/{session_id}")
async def compute_stats(session_id: str, request: Request):
    await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    stats_md = await compute_survey_stats(session_id, request)
    return {"stats_md": stats_md}


@router.post("/api/report/{session_id}/prepare-rerun")
async def prepare_report_rerun(
    session_id: str,
    req: PrepareReportRerunRequest,
    request: Request,
):
    login = await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    if login is None:
        login = await _current_login(request)
    result = prepare_duplicate_report_rerun(
        session_id,
        login,
        history_id=req.history_id,
        instruction=req.instruction,
        base_version=req.base_version,
    )
    await audit_log(
        request,
        "survey",
        "准备重新生成报告",
        f"会话：{session_id}；原报告：{req.history_id}",
        metadata={
            "session_id": session_id,
            "history_id": req.history_id,
            "base_version": result["base_version"],
            "target_version": result["target_version"],
        },
    )
    return result


@router.get("/api/report/{session_id}/options")
async def get_report_options(session_id: str, request: Request):
    await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    return report_style_options(session_id)


@router.get("/api/report/{session_id}")
async def generate_report(
    session_id: str,
    request: Request,
    version: int | Literal["manual"] | None = None,
    resume: bool = False,
):
    login = await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    if version is not None:
        return get_session_report_version(session_id, version, login or await _current_login(request))
    validate_report_ready(session_id, allow_uncomputed=True)
    api_key = await require_request_llm_api_key(request)
    return StreamingResponse(
        stream_with_llm_api_key(
            report_stream(session_id, request, generation_kind="initial", resume=resume),
            api_key,
            request=request,
            category="survey",
            action="报告生成",
            reference_id=session_id,
            history_id=session_id,
        ),
        media_type="text/event-stream",
    )


@router.get("/api/report/{session_id}/versions")
async def list_report_versions(session_id: str, request: Request):
    await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    return get_session_report_versions(session_id)


@router.put("/api/report/{session_id}/manual-edit")
async def save_session_manual_edit(session_id: str, req: ManualReportEditRequest, request: Request):
    result = save_manual_report_edit(
        session_id, await _current_login(request), report_md=req.report_md, base_version=req.base_version,
    )
    await audit_log(
        request, "report", "保存手工版", f"会话：{session_id}；基于 V{result['base_version']}",
        metadata={"session_id": session_id, "history_id": result.get("history_id"),
                  "version": result["version"], "base_version": result["base_version"]},
    )
    return result


@router.post("/api/report/{session_id}/versions")
async def generate_report_version(
    session_id: str,
    req: ReportVersionRequest,
    request: Request,
):
    return await _report_rerun_response(session_id, req, request, resume_audit=False)


async def _report_rerun_response(session_id, req, request, *, resume_audit):
    if req.history_id:
        login = await _current_login(request)
        session_id = prepare_report_history_session(req.history_id, login, req.base_version, resume_audit=resume_audit)
    else:
        await require_session_request_access(request, session_id, login_resolver=_current_login)
    api_key = await require_request_llm_api_key(request)
    scope = {"audit_scope": req.audit_scope.model_dump()} if resume_audit and req.audit_scope is not None else {}
    if req.resume and not resume_audit:
        scope["resume"] = True
    return StreamingResponse(
        stream_with_llm_api_key(
            report_stream(session_id, request, instruction=req.instruction,
                          base_version=req.base_version, generation_kind="regenerate", resume_audit=resume_audit, **scope),
            api_key, request=request, category="survey", action="继续核验" if resume_audit else "重新生成报告",
            reference_id=session_id, history_id=req.history_id or session_id,
        ), media_type="text/event-stream",
    )


@router.post("/api/report/{session_id}/audit/resume")
async def resume_report_audit(session_id: str, req: ReportVersionRequest, request: Request):
    return await _report_rerun_response(session_id, req, request, resume_audit=True)


@router.post("/api/report/{session_id}/cancel")
async def cancel_report(session_id: str, request: Request):
    await require_session_request_access(request, session_id, login_resolver=_current_login)
    return cancel_report_run(session_id)


@router.post("/api/report/{session_id}/restart")
async def restart_foreground_report(session_id: str, request: Request):
    context = report_jobs.reset_foreground_generation(session_id, await _current_login(request), restart=True)
    await audit_log(request, "survey", "返回数据确认重新开始", metadata={"session_id": session_id})
    return context


@router.post("/api/report/{session_id}/abandon", status_code=204)
async def abandon_foreground_report(session_id: str, request: Request):
    report_jobs.reset_foreground_generation(session_id, await _current_login(request), restart=False)
    await audit_log(request, "survey", "放弃生成报告", metadata={"session_id": session_id})


@router.get("/api/report/{session_id}/sources")
async def report_sources(session_id: str, request: Request, version: int | None = Query(None, ge=1),
                         history_id: str = "", question_key: str = "", offset: int = Query(0, ge=0),
                         limit: int = Query(50, ge=1, le=200), q: str = Query("", max_length=500),
                         player: str = Query("", max_length=64)):
    login = await _current_login(request)
    return get_report_sources(session_id, version=version, history_id=history_id, login=login,
                              question_key=question_key, offset=offset, limit=limit, q=q, player=player)


@router.get("/api/report/{session_id}/sources/player/{player_ref}")
async def report_player(session_id: str, player_ref: str, request: Request,
                        version: int | None = Query(None, ge=1), history_id: str = ""):
    login = await _current_login(request)
    return get_report_player_dossier(session_id, player=player_ref, version=version, history_id=history_id, login=login)


@router.post("/api/report/{session_id}/sources/translate")
async def translate_report_sources_route(session_id: str, req: ReportSourceTranslationRequest, request: Request):
    login = await _current_login(request)
    api_key = await require_request_llm_api_key(request)
    return await run_with_llm_api_key(
        translate_report_sources(session_id, version=req.version, response_ids=req.response_ids,
                                 history_id=req.history_id or "", login=login),
        api_key, request=request, category="survey", action="证据翻译",
        reference_id=session_id, history_id=req.history_id or session_id,
    )


@router.get("/api/report/{session_id}/usage-summary")
async def report_usage_summary(session_id: str, request: Request, history_id: str = ""):
    # The shared route dependency verifies the selected history or session and its feature permission.
    login = await _current_login(request)
    if not login:
        raise HTTPException(401, "请先登录飞书")
    try:
        return get_report_related_usage_summary(login, session_id=session_id, history_id=history_id)
    except UsageUnavailableError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.delete("/api/report/{session_id}/versions/{version}")
async def delete_report_version_route(session_id: str, version: int | Literal["manual"], request: Request):
    login = await require_session_request_access(
        request, session_id, login_resolver=_current_login,
    )
    if login is None:
        login = await _current_login(request)
    return delete_session_report_version(session_id, version, login)


@router.post("/api/qa")
async def qa(req: QARequest, request: Request):
    await require_session_request_access(
        request, req.session_id, login_resolver=_current_login,
    )
    validate_qa_ready(req.session_id, req.version)
    api_key = await require_request_llm_api_key(request)
    return StreamingResponse(
        stream_with_llm_api_key(
            qa_stream(req.session_id, req.question, request, req.version, req.attachments, clarify_reply=req.clarify_reply),
            api_key,
            request=request,
            category="survey",
            action="报告追问",
            reference_id=req.session_id,
            history_id=req.session_id,
        ),
        media_type="text/event-stream",
    )


@router.post("/api/history-qa")
async def history_qa(req: HistoryQARequest, request: Request):
    login = await _current_login(request)
    history = prepare_history_qa_context(req.history_id, login, req.version)
    api_key = await require_request_llm_api_key(request)
    return StreamingResponse(
        stream_with_llm_api_key(
            history_qa_stream(
                req.history_id,
                req.question,
                history,
                request,
                req.version,
                req.attachments,
                clarify_reply=req.clarify_reply,
            ),
            api_key,
            request=request,
            category="survey",
            action="历史报告追问",
            reference_id=req.history_id,
            title=next(
                (str(entry.get("title") or "") for entry in history
                 if entry.get("id") == req.history_id),
                "",
            ),
            history_id=req.history_id,
        ),
        media_type="text/event-stream",
    )


# Existing survey endpoints retain their legacy access dependencies. Jobs have
# their own strict owner check, including for admins and users with read access.
survey_router = router
router = APIRouter()
router.include_router(survey_router)


@router.post("/api/upload/inspect-sheets")
async def inspect_survey_sheets(request: Request, file: UploadFile = File(...)):
    require_permission(_login_for_request_logging(request), "survey", write=True)
    try:
        return await inspect_upload_sheets(file.filename or "", await file.read())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/report-jobs/start", status_code=202)
async def start_report_job(req: StartReportJobRequest, request: Request):
    login = await _current_login(request)
    job = report_jobs.start_report_job(
        req, login, client_ip=request.client.host if request.client else "",
        cookies=(request.cookies.get(COOKIE_NAME, ""),),
    )
    await audit_log(request, "survey", "启动后台生成报告", metadata={"job_id": job["job_id"]})
    return job


@router.post("/api/report-jobs/partial-rerun", status_code=202)
async def start_partial_rerun_job(req: StartPartialRerunJobRequest, request: Request):
    login = await _current_login(request)
    job = report_jobs.start_partial_rerun_job(
        req, login, client_ip=request.client.host if request.client else "",
        cookies=(request.cookies.get(COOKIE_NAME, ""),),
    )
    await audit_log(request, "survey", "启动后台局部重做", metadata={"job_id": job["job_id"]})
    return job


@router.get("/api/report-jobs")
async def list_report_jobs(request: Request):
    return report_jobs.list_user_report_jobs(await _current_login(request))


@router.get("/api/report-jobs/{job_id}")
async def get_report_job(job_id: str, request: Request):
    return report_jobs.get_user_report_job(job_id, await _current_login(request))


@router.get("/api/report-jobs/{job_id}/events")
async def get_report_job_events(job_id: str, request: Request):
    login = await _current_login(request)
    report_jobs.get_user_report_job(job_id, login)

    async def events():
        async with aclosing(report_jobs.report_job_events(job_id, login)) as subscription:
            async for event in subscription:
                yield sse_event(event)

    return _ReportJobEventResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class _ReportJobEventResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        # A disconnect can arrive while Starlette sends a chunk, while the
        # iterator is suspended at yield. Always release the subscription.
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()


@router.post("/api/report-jobs/{job_id}/cancel")
async def cancel_report_job(job_id: str, request: Request):
    result = report_jobs.cancel_report_job(job_id, await _current_login(request))
    await audit_log(
        request, "survey", "请求停止后台生成报告",
        metadata={"job_id": job_id, "status": result["status"], "cancel_requested": result["cancel_requested"]},
    )
    return result


@router.post("/api/report-jobs/{job_id}/retry", status_code=202)
async def retry_report_job(job_id: str, req: RetryReportJobRequest, request: Request):
    job = report_jobs.retry_report_job(
        job_id, await _current_login(request), resume=req.resume,
        client_ip=request.client.host if request.client else "",
        cookies=(request.cookies.get(COOKIE_NAME, ""),),
    )
    await audit_log(request, "survey", "继续后台生成报告", metadata={"job_id": job_id, "resume": req.resume})
    return job


@router.post("/api/report-jobs/{job_id}/restart")
async def restart_report_job(job_id: str, request: Request):
    context = report_jobs.restart_report_job(job_id, await _current_login(request))
    await audit_log(request, "survey", "返回数据确认重新开始", metadata={"job_id": job_id})
    return context


@router.delete("/api/report-jobs/{job_id}", status_code=204)
async def delete_report_job(job_id: str, request: Request):
    report_jobs.delete_report_job(job_id, await _current_login(request))
    await audit_log(request, "survey", "移除后台报告任务提示", metadata={"job_id": job_id})
