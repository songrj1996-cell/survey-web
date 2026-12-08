"""Run survey report engines independently of the HTTP connection."""

import asyncio
import json
import re
import time
import uuid
from contextlib import aclosing, suppress
from contextvars import Context
from dataclasses import dataclass
from ipaddress import ip_address, ip_network

from fastapi import HTTPException

from app.core.llm_context import bind_llm_api_key
from app.core.runtime_logging import (
    bind_runtime_operator,
    reset_runtime_operator,
    runtime_log,
    runtime_operator_from_login,
)
from app.core.security import _history_owner_key
from app.schemas.report_jobs import (
    ReportJobDetail,
    ReportJobStatus as Status,
    ReportJobSummary,
    ReportJobType as Kind,
    StartPartialRerunJobRequest,
    StartReportJobRequest,
)
from app.services import survey_service
from app.services.auth import _BackgroundJobRequest
from app.services.feature_access import history_feature, owner_identity, require_permission
from app.services.llm_credentials import require_background_llm_api_key, stream_with_llm_api_key
from app.services.report_checkpoints import checkpoint_info
from app.services.report_modes import resolve_report_mode
from app.services.report_versions import resolve_report_version
from app.services.session_access import require_session_access
from app.storage.history import _load_history
from app.storage.report_jobs import (
    delete_report_job as delete_record,
    list_report_jobs,
    load_report_job,
    mutate_report_job,
    save_report_job,
    sweep_expired_report_jobs,
)
from app.storage.sessions import get_session, touch_session

MAX_CONCURRENT_REPORT_JOBS_PER_USER = 2
SERVER_BOOT_ID = uuid.uuid4().hex
TERMINAL_VISIBILITY_SECONDS = 24 * 60 * 60
SAVE_INTERVAL_SECONDS = 1.5
SESSION_TOUCH_SECONDS = 60
INTERRUPTED = "服务已重启，后台生成已中断"
INCOMPLETE = "生成结束时未收到报告保存确认"
NOT_FOUND = "后台任务不存在"
RETRYABLE = {Status.CANCELLED, Status.INTERRUPTED, Status.FAILED}


@dataclass
class _RunningJob:
    record: dict
    task: asyncio.Task | None = None
    executing: bool = False
    last_saved: float = 0.0
    saved_revision: int = 0


_ACTIVE_JOB_TASKS: dict[str, _RunningJob] = {}
_JOB_SUBSCRIBERS: dict[str, set[asyncio.Queue]] = {}

_PHASES = {
    "stats": (1, "计算统计数据"),
    "validate": (1, "校验基础报告"),
    "themes": (2, "提炼题目主题"),
    "synthesis": (3, "整理跨题观点"),
    "writing": (3, "撰写报告"),
    "postwrite": (3, "撰写报告"),
    "comparison": (4, "校验量表与统计"),
    "finalize": (5, "保存报告"),
}
_PROGRESS_TYPES = {"status", "progress", "phase", "analysis_progress", "partial_rerun_progress"}
_SECRET_LABEL = re.compile(
    r"(?i)\b(api[_-]?key|authorization|cookie|set-cookie|access[_-]?token|"
    r"refresh[_-]?token|login[_-]?token|token|secret)\s*[:=]\s*"
    r"""(?:Bearer\s+)?(?:"[^"]*"|'[^']*'|[^\s,;]+)"""
)
_SECRET_KEYS = {
    "apikey", "llmapikey", "authorization", "cookie", "setcookie", "token",
    "accesstoken", "refreshtoken", "logintoken", "secret", "refresh", "access",
}


def _sanitizer(api_key, login, cookies):
    # Only the identity snapshot reaches the report engines. Match known credentials
    # defensively in free text before exposing or persisting any job data.
    secret_values = {api_key, *cookies}
    secret_values.update(
        value for key, value in (login or {}).items()
        if re.sub(r"[^a-z]", "", key.lower()) in _SECRET_KEYS and isinstance(value, str)
    )
    secrets = sorted((value for value in secret_values if value), key=len, reverse=True)

    def clean(value):
        if isinstance(value, str):
            for secret in secrets:
                value = value.replace(secret, "***")
            return _SECRET_LABEL.sub(r"\1=***", value)
        if isinstance(value, dict):
            return {
                clean(key): clean(item) for key, item in value.items()
                if re.sub(r"[^a-z]", "", str(key).lower()) not in _SECRET_KEYS
            }
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    return clean


def _masked_ip(client_ip: str) -> str:
    try:
        address = ip_address(client_ip)
    except ValueError:
        return ""
    bits = 24 if address.version == 4 else 48
    return str(ip_network((address, bits), strict=False))


def _owner(login) -> str:
    return owner_identity(login)["owner_key"]


def _owned_source(record, login):
    key = _history_owner_key(record)
    owner = _owner(login)
    if not record or (key != owner and not (not key and owner == "local:anonymous")):
        raise HTTPException(404, "原报告或会话不存在")
    if history_feature(record) != "survey":
        raise HTTPException(400, "此类型不支持后台写报告")
    return record


def _owned_history(history_id, login):
    entry = next((item for item in _load_history() if item.get("id") == history_id), None)
    return _owned_source(entry, login)


def _job_view(job: dict, *, detail=False) -> dict:
    model = ReportJobDetail if detail else ReportJobSummary
    result = model.model_validate(job).model_dump(mode="json")
    end = result["finished_at"] or time.time()
    result["elapsed_seconds"] = max(0, int(end - result["started_at"]))
    return result


def _terminal_checkpoint_fields(record, status):
    if status not in RETRYABLE:
        return {**checkpoint_info({}), "can_continue": False, "can_restart": False}
    if not record.get("session_id"):
        return {**checkpoint_info({}), "can_continue": bool(record.get("_options")), "can_restart": False}
    try:
        session = get_session(record["session_id"])
    except (HTTPException, OSError, ValueError):
        return {**checkpoint_info({}), "can_continue": False, "can_restart": False}
    return {
        **checkpoint_info(session, record["job_id"]),
        "can_continue": bool(record.get("_options")),
        "can_restart": survey_service.can_restart_report_session(session),
    }


def _recover(record: dict) -> dict:
    job_id = record["job_id"]
    if record["status"] != Status.RUNNING:
        if record["status"] in RETRYABLE and "can_restart" not in record:
            return mutate_report_job(job_id, lambda current: {
                **current, **_terminal_checkpoint_fields(current, current["status"]),
            }) or record
        return record
    active = _ACTIVE_JOB_TASKS.get(job_id)
    if record.get("boot_id") == SERVER_BOOT_ID and active:
        if active.record["status"] != Status.RUNNING:
            # Retry a transient terminal write without misreporting an archived
            # result as interrupted or keeping a per-user slot occupied.
            if _flush(active):
                _ACTIVE_JOB_TASKS.pop(job_id, None)
            return active.record
        if not active.task.done():
            return active.record

    def interrupt(current):
        if current["status"] != Status.RUNNING:
            return None
        return {
            **current, "status": Status.INTERRUPTED, "finished_at": time.time(),
            **_terminal_checkpoint_fields(current, Status.INTERRUPTED),
            "error": INTERRUPTED, "cancel_requested": False,
            "revision": current.get("revision", 0) + 1,
        }

    return mutate_report_job(job_id, interrupt) or record


def _records() -> list[dict]:
    sweep_expired_report_jobs()
    return [_recover(record) for record in list_report_jobs()]


def _get_owned_record(job_id: str, login) -> dict:
    owner = _owner(login)
    record = load_report_job(job_id)
    if not record or record["_owner_key"] != owner:
        raise HTTPException(404, NOT_FOUND)
    return _recover(record)


def list_user_report_jobs(login) -> list[dict]:
    owner = _owner(login)
    require_permission(login, "survey")
    cutoff = time.time() - TERMINAL_VISIBILITY_SECONDS
    return [
        _job_view(record) for record in sorted(_records(), key=lambda item: item["started_at"], reverse=True)
        if record["_owner_key"] == owner and not record.get("_restarted")
        and (record["status"] == Status.RUNNING or (record.get("finished_at") or 0) >= cutoff)
    ]


def get_user_report_job(job_id, login) -> dict:
    record = _get_owned_record(job_id, login)
    require_permission(login, "survey")
    return _job_view(record, detail=True)


def _check_target_idle(session_id, history_id, running):
    targets = {value for value in (session_id, history_id) if value}
    if any(targets.intersection((record["session_id"], record["target_history_id"])) for record in running):
        raise HTTPException(409, "这份报告已在后台生成，请查看现有任务")
    if session_id and session_id in survey_service._REPORT_CANCEL_EVENTS:
        raise HTTPException(409, "这份报告正在生成，请等待本次生成完成")
    if session_id and survey_service._report_generation_lock(session_id).locked():
        raise HTTPException(409, "这份报告正在生成，请等待本次生成完成")
    if any(survey_service._report_rerun_target_lock(target).locked() for target in targets):
        raise HTTPException(409, "这份报告正在生成新版本，请等待本次生成完成")


def _check_capacity(owner: str, session_id: str, history_id: str) -> None:
    running = [record for record in _records() if record["status"] == Status.RUNNING]
    _check_target_idle(session_id, history_id, running)
    if sum(record["_owner_key"] == owner for record in running) >= MAX_CONCURRENT_REPORT_JOBS_PER_USER:
        raise HTTPException(409, "当前已有 2 份报告在后台生成，请等待其中一份完成或停止后再发起")


def _start(*, kind, login, api_key, client_ip, cookies, source, options, session_id="", history_id="", previous=None):
    clean = _sanitizer(api_key, login, cookies)
    request = _BackgroundJobRequest(
        login={key: login[key] for key in ("email", "open_id", "name") if key in login} if login else None,
        client_ip=_masked_ip(client_ip),
    )
    previous = previous or {}
    options = {**options, "instruction": clean(options["instruction"])}
    record = {
        "job_id": previous.get("job_id") or uuid.uuid4().hex, "type": kind, "status": Status.RUNNING,
        "_owner_key": _owner(login), "boot_id": SERVER_BOOT_ID,
        "session_id": session_id, "target_history_id": history_id,
        "started_at": time.time(), "revision": previous.get("revision", -1) + 1,
        "title": clean(str(source.get("title") or source.get("filename") or "问卷分析报告")),
        "report_mode": resolve_report_mode(source), "base_version": options.get("base_version"),
        "phase_title": "正在准备局部重做" if kind == Kind.PARTIAL_RERUN else "正在准备报告内容",
        "_options": options,
        "can_continue": True,
    }
    if session_id:
        touch_session(session_id)
    save_report_job(record)
    active = _RunningJob(record)
    _ACTIVE_JOB_TASKS[record["job_id"]] = active
    # Do not inherit HTTP request ContextVars, including admin read scope or credentials.
    active.task = asyncio.create_task(_run(active, request, api_key, clean, options), context=Context())
    return _job_view(record)


def start_report_job(req: StartReportJobRequest, login, *, client_ip="", cookies=()) -> dict:
    owner = _owner(login)
    require_permission(login, "survey", write=True)
    kind = req.generation_kind or "initial"
    session_id = req.session_id
    history_id = req.history_id or ""
    if history_id:
        if kind != "regenerate":
            raise HTTPException(400, "历史报告仅支持选择版本后重新生成")
        source = _owned_history(history_id, login)
        _check_capacity(owner, "", history_id)
    else:
        source = _owned_source(require_session_access(session_id, login), login)
        history_id = source.get("rerun_target_history_id") or ""
        if history_id:
            history = _owned_history(history_id, login)
            if kind == "regenerate":
                source = history
        _check_capacity(owner, session_id, history_id)
        if kind == "initial" and resolve_report_mode(source) != "quick" and not (source.get("plan") and source.get("rows")):
            raise HTTPException(400, "请先确认数据与分析方案")
    api_key = require_background_llm_api_key(login)
    if kind == "regenerate":
        try:
            selected = resolve_report_version(source, req.base_version)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    else:
        selected = source
    if req.history_id:
        session_id = survey_service.prepare_report_history_session(history_id, login, selected["version"])
    return _start(
        kind=Kind.REPORT, login=login, api_key=api_key, client_ip=client_ip, cookies=cookies,
        session_id=session_id, history_id=history_id, source={**source, **selected},
        options={
            "instruction": req.instruction, "generation_kind": kind,
            "base_version": selected["version"] if kind == "regenerate" else source.get("rerun_base_version"),
            "resume": req.resume,
        },
    )


def retry_report_job(job_id, login, *, resume=False, client_ip="", cookies=()):
    record = _get_owned_record(job_id, login)
    require_permission(login, "survey", write=True)
    if record["status"] not in RETRYABLE or record.get("_restarted"):
        raise HTTPException(409, "只有已停止、中断或失败的任务可以继续")
    options = record.get("_options")
    if not options:
        raise HTTPException(409, "该任务缺少生成设置，请从原分析重新发起")
    sid, hid = record["session_id"], record["target_history_id"]
    history = _owned_history(hid, login) if hid else None
    source = _owned_source(require_session_access(sid, login), login) if sid else history
    _check_capacity(_owner(login), sid, hid)
    if record["type"] == Kind.REPORT:
        options = {**options, "resume": resume}
        if options["generation_kind"] == "regenerate":
            source = {**source, "report_mode": record["report_mode"]}
    return _start(
        kind=record["type"], login=login, api_key=require_background_llm_api_key(login),
        client_ip=client_ip, cookies=cookies, source=source,
        options=options, session_id=sid, history_id=hid, previous=record,
    )


def restart_report_job(job_id, login):
    record = _get_owned_record(job_id, login)
    require_permission(login, "survey", write=True)
    sid = record["session_id"]
    if record["status"] not in RETRYABLE or not sid or record.get("_restarted"):
        raise HTTPException(409, "当前任务没有可编辑的原问卷")
    session = _owned_source(require_session_access(sid, login), login)
    _check_target_idle(sid, record["target_history_id"], [r for r in _records() if r["status"] == Status.RUNNING])
    context = survey_service.reset_report_generation(sid, session, restart=True, job_id=job_id)
    mutate_report_job(job_id, lambda current: {
        **current, **checkpoint_info({}), "_restarted": True,
        "can_continue": False, "can_restart": False,
        "revision": current.get("revision", 0) + 1,
    })
    return context


def reset_foreground_generation(session_id, login, *, restart):
    require_permission(login, "survey", write=True)
    try:
        session = _owned_source(require_session_access(session_id, login), login)
    except HTTPException as exc:
        if exc.status_code == 404 and not restart:
            return None
        raise
    _check_target_idle(session_id, session.get("rerun_target_history_id"), [
        r for r in _records() if r["status"] == Status.RUNNING
    ])
    return survey_service.reset_report_generation(session_id, session, restart=restart)


def start_partial_rerun_job(req: StartPartialRerunJobRequest, login, *, client_ip="", cookies=()) -> dict:
    owner = _owner(login)
    require_permission(login, "survey", write=True)
    entry = _owned_history(req.history_id, login)
    _check_capacity(owner, "", req.history_id)
    try:
        base = resolve_report_version(entry, req.base_version)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _start(
        kind=Kind.PARTIAL_RERUN, login=login, api_key=require_background_llm_api_key(login),
        client_ip=client_ip, cookies=cookies, history_id=req.history_id,
        source={**entry, **base}, options=req.model_dump(exclude={"history_id"}),
    )


def _publish(record: dict, changes: dict) -> None:
    message = {"type": "job_update", "job": {"job_id": record["job_id"], "revision": record["revision"], **changes}}
    for queue in _JOB_SUBSCRIBERS.get(record["job_id"], ()):
        if queue.full():
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait({"type": "job_snapshot", "job": _job_view(record, detail=True)})
        else:
            queue.put_nowait(message)


def _flush(active: _RunningJob) -> bool:
    active.last_saved = time.monotonic()
    try:
        save_report_job(active.record)
    except OSError:
        runtime_log("问卷报告", "warning", "后台任务进度暂时无法保存，将再次尝试",
                    run_id=active.record["job_id"])
        return False
    active.saved_revision = active.record["revision"]
    return True


def _update(active: _RunningJob, changes: dict, *, immediate=False, preview=None, phase_detail=None) -> None:
    record = active.record
    public = dict(changes)
    if preview is not None:
        previous = record.get("preview_md", "")
        if preview != previous:
            if preview.startswith(previous):
                public["preview_delta"] = preview[len(previous):]
            else:
                public["preview_md"] = preview
            record["preview_md"] = preview
    if phase_detail:
        record.setdefault("phase_details", {}).update(phase_detail)
        public["phase_detail"] = phase_detail
    record.update(changes)
    if not public:
        return
    record["revision"] += 1
    record["elapsed_seconds"] = max(0, int((record.get("finished_at") or time.time()) - record["started_at"]))
    stamp = time.monotonic()
    if immediate or stamp - active.last_saved >= SAVE_INTERVAL_SECONDS:
        _flush(active)
    _publish(record, {**public, "elapsed_seconds": record["elapsed_seconds"]})


def _progress(record, event):
    phase = str(event.get("phase") or record.get("phase") or "writing")
    if phase == "postwrite" and event.get("stage") == "comparison":
        phase = "comparison"
    index, title = _PHASES.get(phase, (max(1, record.get("phase_index", 0)), "生成报告"))
    total = event.get("phase_total") or 5
    index = event.get("phase_index") or index
    current = event.get("progress")
    if not isinstance(current, (float, int)):
        offset = 0.9 if event.get("status") == "completed" else 0.15
        current = 100 * (index - 1 + offset) / max(1, total)
    return {
        "phase": phase,
        "phase_title": str(event.get("phase_title") or event.get("title") or title),
        "phase_meta": str(event.get("phase_meta") or event.get("message") or ""),
        "phase_index": index, "phase_total": total,
        "progress": min(99, max(record.get("progress", 0), int(current))),
    }


def _phase_detail(event, clean):
    phase = event.get("phase")
    if not phase or event["type"] not in {"analysis_progress", "partial_rerun_progress"}:
        return None
    fields = (
        "phase", "stage", "step", "status", "message", "impact", "scope_key", "question_name",
        "part_name", "part_index", "item_index", "item_total", "elapsed_seconds", "writer_capacity", "reused",
    )
    details = clean({key: event[key] for key in fields if key in event})
    key = details.get("scope_key") or details.get("stage") or details["phase"]
    return {str(key): details}


def _completion(record, event, login):
    history_id = event.get("history_id") or record["target_history_id"] or record["session_id"]
    entry = _owned_history(history_id, login)
    version = resolve_report_version(entry, event.get("version"))
    return {
        "title": version.get("title") or entry.get("title") or record["title"],
        "result_history_id": history_id,
        "result_report_no": entry.get("report_no") or event.get("report_no") or "",
        "result_version": version["version"],
        "progress": 100,
        "phase_title": "报告已生成并归档",
        "phase_meta": "",
        "llm_usage": event.get("report_llm_usage") or version.get("report_llm_usage") or record.get("llm_usage"),
    }


async def _touch_session_while_running(session_id):
    while True:
        await asyncio.sleep(SESSION_TOUCH_SECONDS)
        touch_session(session_id)


async def _engine_events(active, request, api_key, options):
    record = active.record
    session_id = record["session_id"]
    history_id = record["target_history_id"]
    partial_usage = None
    if record["type"] == Kind.PARTIAL_RERUN:
        partial_usage = survey_service._ReportLLMUsageTracker()
        engine = survey_service.partial_report_rerun_stream(history_id, request, usage_tracker=partial_usage, **options)
        action = "后台局部重做报告"
    else:
        if options["generation_kind"] == "initial":
            survey_service.validate_report_ready(session_id, allow_bound_api_key=True, allow_uncomputed=True)
        engine = survey_service.report_stream(session_id, request, checkpoint_job_id=record["job_id"], **options)
        action = "后台生成报告"
    stream = stream_with_llm_api_key(
        engine, api_key, request=request, category="survey", action=action,
        reference_id=session_id or history_id, history_id=history_id or session_id,
    )
    async with aclosing(stream):
        async for frame in stream:
            if partial_usage and partial_usage.consume_change():
                yield {"type": "report_llm_status", "report_llm_usage": partial_usage.snapshot()}
            for line in frame.split("\n"):
                if line.startswith("data:"):
                    yield json.loads(line[5:])


async def _run(active, request, api_key, clean, options):
    record = active.record
    active.executing = True
    token = bind_runtime_operator(runtime_operator_from_login(request.login, anonymous_label="本地操作者"))
    runtime_log("问卷报告", "info", "后台报告任务已开始", run_id=record["job_id"])
    keep_alive = None
    status, error = Status.FAILED, INCOMPLETE
    raw_preview = ""
    try:
        if record.get("cancel_requested"):
            raise asyncio.CancelledError
        if record["session_id"]:
            keep_alive = asyncio.create_task(_touch_session_while_running(record["session_id"]))
        with bind_llm_api_key(api_key):
            events = _engine_events(active, request, api_key, options)
            async with aclosing(events):
                async for event in events:
                    event_type = event.get("type")
                    if event_type in _PROGRESS_TYPES:
                        changes = clean(_progress(record, event))
                        checkpoint = {key: event[key] for key in checkpoint_info({}) if key in event}
                        changes.update(clean(checkpoint))
                        _update(active, changes, immediate=bool(checkpoint) or changes["phase"] != record.get("phase"),
                                phase_detail=_phase_detail(event, clean))
                    elif event_type in {"report_llm_status", "llm_usage"}:
                        _update(active, {"llm_usage": clean(event.get("report_llm_usage") or event.get("llm_usage"))})
                    elif event_type in {"chunk", "delta", "report_preview"}:
                        fragment = event.get("content") or event.get("delta") or ""
                        raw_preview = (event.get("preview_md") or event.get("report_md") or fragment
                                       if event_type == "report_preview" else raw_preview + fragment)
                        _update(active, {}, preview=clean(raw_preview))
                    elif event_type in {"report_done", "partial_rerun_done"}:
                        _update(active, clean(_completion(record, event, request.login)),
                                preview=clean(event.get("report_md") or raw_preview))
                        status, error = Status.COMPLETED, ""
                    elif event_type == "error" and status != Status.COMPLETED:
                        status, error = Status.FAILED, clean(str(event.get("message") or INCOMPLETE))[:500]
                    elif event_type == "cancelled" and status != Status.COMPLETED:
                        status, error = Status.CANCELLED, "已停止生成"
    except asyncio.CancelledError:
        if status != Status.COMPLETED:
            status = Status.CANCELLED if record.get("cancel_requested") else Status.INTERRUPTED
            error = "已停止生成" if status == Status.CANCELLED else INTERRUPTED
    except Exception as exc:
        if status != Status.COMPLETED:
            detail = exc.detail if isinstance(exc, HTTPException) else INCOMPLETE
            error = clean(str(detail))[:500]
    finally:
        if keep_alive:
            keep_alive.cancel()
            with suppress(asyncio.CancelledError, OSError):
                await keep_alive
        try:
            _update(active, {
                "status": status, "error": error,
                **_terminal_checkpoint_fields(record, status),
                "finished_at": time.time(), "cancel_requested": False,
            }, immediate=True)
            labels = {
                Status.COMPLETED: "后台报告已完成并归档",
                Status.FAILED: "后台报告生成失败，可在任务详情查看原因和已保存进度",
                Status.CANCELLED: "后台报告已停止",
                Status.INTERRUPTED: "后台报告因服务退出而中断",
            }
            runtime_log("问卷报告", "info" if status == Status.COMPLETED else "warning",
                        labels[status], run_id=record["job_id"], elapsed_seconds=record["elapsed_seconds"])
        finally:
            if active.saved_revision == record["revision"]:
                _ACTIVE_JOB_TASKS.pop(record["job_id"], None)
            reset_runtime_operator(token)


async def report_job_events(job_id, login):
    queue = asyncio.Queue(maxsize=32)
    try:
        snapshot = get_user_report_job(job_id, login)
    except HTTPException as exc:
        if exc.status_code == 404:
            return  # It was removed after the route completed its access check.
        raise
    subscribers = _JOB_SUBSCRIBERS.setdefault(job_id, set())
    subscribers.add(queue)
    try:
        yield {"type": "job_snapshot", "job": snapshot}
        if snapshot["status"] != Status.RUNNING:
            return
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=15)
            except TimeoutError:
                yield {"type": "heartbeat"}
                continue
            yield message
            if message["job"].get("status", Status.RUNNING) != Status.RUNNING:
                return
    finally:
        subscribers.discard(queue)
        if not subscribers:
            _JOB_SUBSCRIBERS.pop(job_id, None)


def cancel_report_job(job_id, login) -> dict:
    record = _get_owned_record(job_id, login)
    require_permission(login, "survey", write=True)
    if record["status"] != Status.RUNNING or record.get("cancel_requested"):
        return _job_view(record)
    active = _ACTIVE_JOB_TASKS.get(job_id)
    if active is None:
        return _job_view(_get_owned_record(job_id, login))
    _update(active, {"cancel_requested": True}, immediate=True)
    if active.executing:
        if not record["session_id"] or not survey_service.cancel_report_run(record["session_id"])["cancelled"]:
            active.task.cancel()
    return _job_view(record)


def delete_report_job(job_id, login) -> None:
    record = _get_owned_record(job_id, login)
    require_permission(login, "survey", write=True)
    if record["status"] == Status.RUNNING:
        raise HTTPException(409, "后台任务仍在运行，请先停止")
    sid = record.get("session_id")
    if sid and record["status"] in RETRYABLE:
        try:
            session = _owned_source(require_session_access(sid, login), login)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
        else:
            survey_service.reset_report_generation(sid, session, job_id=job_id)
    delete_record(job_id)
    _ACTIVE_JOB_TASKS.pop(job_id, None)
