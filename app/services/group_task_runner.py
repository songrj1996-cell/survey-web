"""Durable fair task scheduler. Browser disconnects cannot cancel a logical run."""
import asyncio
from contextlib import asynccontextmanager, nullcontext
from copy import deepcopy
from datetime import datetime
from time import perf_counter
import uuid

from fastapi import HTTPException

from app.services.llm_model_settings import model_operation, model_operation_scope, resume_model_snapshot, record_model_snapshot
from app.core.llm_context import bind_llm_model_snapshot
from app.core import config
from app.core.llm_context import bind_llm_api_key, bind_llm_attempt_observer
from app.core.llm_limits import AttemptGate, bind_attempt_gate
from app.core.time_utils import BEIJING_TZ, beijing_now, parse_to_beijing
from app.core.runtime_logging import bind_runtime_operator, reset_runtime_operator, runtime_operator_from_login, runtime_log
from app.services import group_tasks as tasks
from app.services.annotate_workflow import annotate_group_feedback, bind_annotate_log_area, group_error_detail
from app.services.feature_access import require_permission
from app.services.group_access import continue_authorized_run, require_record
from app.services.llm_credentials import require_background_llm_api_key
from app.services.llm_usage import start_llm_usage_task
from app.storage import group_workflow as store


@model_operation
async def prepare_run(task_id, request, login):
    """Annotation admission never reads rosters; identity settlement is a later step."""
    return start_run(task_id, request, login)


def start_run(task_id, request, login):
    tasks.load_task(task_id, login, write=True)
    require_permission(login, "annotate", write=True)
    def apply(task):
        require_record(task, login, write=True)
        tasks._ensure_version(task, request.expected_version, allow_busy=True)
        if (task.get("run") or {}).get("status") in tasks.ACTIVE_RUNS:
            return tasks.task_view(task, login)
        if (task.get("run") or {}).get("status") == "paused":
            raise HTTPException(409, "任务已暂停，请使用继续任务；不会新建一轮或重置执行额度")
        tasks._refresh_checks(task)
        issues = tasks.readiness_issues(task)
        if issues:
            raise HTTPException(409, {"message": "请先处理必要输入", "issues": issues})
        stage = request.stage
        if stage == "auto":
            stage = "ai" if task["rules"]["ai_detect"] and not task.get("ai_confirmation_complete") else "quality"
        if stage == "ai" and not task["rules"]["ai_detect"]:
            raise HTTPException(409, "本任务未启用 AI 作答识别，请进行质量打标")
        if stage == "quality" and not tasks.annotation_settings(task)["quality"]:
            raise HTTPException(409, "本任务未选择回答质量打标")
        eligible = tasks.annotation_candidates(task)
        if stage == "quality" and task["rules"]["ai_detect"] and eligible and (not task.get("ai_confirmation_complete") or any(not row.get("ai_complete") for row in eligible)):
            raise HTTPException(409, "请先完成 AI 作答识别并人工确认，再开始质量打标")
        targets = [row["id"] for row in eligible if not tasks.stage_complete(task, row, stage)]
        if request.response_ids is not None:
            requested = set(request.response_ids)
            if not requested <= {row["id"] for row in task["feedback"]}:
                raise HTTPException(422, "重试反馈不属于此任务")
            targets = [identifier for identifier in targets if identifier in requested]
        if not targets:
            raise HTTPException(409, "没有待补齐反馈，已完成结果和人工结论保持不变")
        require_background_llm_api_key(login)
        task.pop("annotation_auto_error", None)
        previous_run = deepcopy(task.get("run") or {})
        if previous_run:
            task["runs"].append(previous_run)
        task["run"] = {"id": uuid.uuid4().hex, "version": task["version"], "stage": stage, "status": "queued",
                       "queued_at": tasks.now(), "schedule_at": tasks.now(), "started_at": None,
                       "target_ids": targets, "attempted_ids": [], "inflight_ids": [], "completed_ids": [],
                       "http_attempts": 0, "attempt_events": [], "error": "",
                       "queue_wait_seconds": 0.0, "execution_seconds": 0.0, "save_seconds": 0.0,
                       "completed_slices": 0, "timing_partial": False,
                       "owner_login": {key: (login or {}).get(key, "") for key in ("open_id", "email", "name")}}
        record_model_snapshot(task["run"])
        # Reopening a skipped AI row can cross an intervening quality run. Continue
        # with the original stage's settings, just as for a same-stage retry.
        if previous_run and previous_run.get("stage") != stage:
            target_ids = set(targets)
            if any(review.get("kind") == "annotation_unskip"
                   for row in eligible if row["id"] in target_ids for review in row.get("reviews", [])):
                previous_run = next((item for item in reversed(task["runs"]) if item.get("stage") == stage), {})
        if previous_run.get("stage") == stage:
            try:
                saved_models = resume_model_snapshot(previous_run)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            if saved_models is not None:
                task["run"]["llm_model_snapshot"] = saved_models
        task["confirmed_version"] = None
        tasks._event(task, login, "启动后台标注", {"run_id": task["run"]["id"], "target_count": len(targets), "only_incomplete": True})
        return tasks.task_view(task, login)
    return store.mutate("tasks", task_id, apply)


def _elapsed_since(started_at: datetime | None, finished_at: datetime) -> float:
    return max(0.0, (finished_at - started_at).total_seconds()) if started_at else 0.0


def _run_elapsed(run):
    elapsed = _elapsed_since(parse_to_beijing(run.get("started_at")), beijing_now())
    return max(0.0, elapsed - run.get("paused_seconds", 0.0))


def _control_log(level, message, login, **fields):
    token = bind_runtime_operator(runtime_operator_from_login(login, anonymous_label="本地操作者"))
    try:
        runtime_log("群组质量标注", level, message, **fields)
    finally:
        reset_runtime_operator(token)


def _mark_paused(task, login):
    run = task["run"]
    run.update(status="paused", paused_at=tasks.now(), pause_requested=True)
    tasks._event(task, run.get("pause_login") or login, "任务已暂停", {"run_id": run["id"]})


def _control_run(task_id, request, login, *, resume):
    messages = []
    try:
        tasks.load_task(task_id, login, write=True)
        require_permission(login, "annotate", write=True)

        def apply(task):
            require_record(task, login, write=True)
            tasks._ensure_version(task, request.expected_version, allow_busy=True)
            run = task.get("run") or {}
            if run.get("id") != request.run_id or run.get("version") != task["version"]:
                raise HTTPException(409, "任务运行轮次已变化，请刷新后再操作")
            if resume:
                if run.get("status") in tasks.ACTIVE_RUNS and not run.get("pause_requested"):
                    return tasks.task_view(task, login)  # Repeated resume is idempotent.
                if run.get("status") != "paused":
                    raise HTTPException(409, "当前尚未暂停完成，请等待后刷新；未启动新任务")
                require_background_llm_api_key(login)
                # Validate the saved snapshot; never adopt newly published model settings.
                try:
                    snapshot = resume_model_snapshot(run)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                if snapshot is not None:
                    run["llm_model_snapshot"] = deepcopy(snapshot)
                paused = _elapsed_since(parse_to_beijing(run.get("paused_at")), beijing_now())
                # A run paused before its first claim has no execution clock to suspend.
                if run.get("started_at"):
                    run["paused_seconds"] = run.get("paused_seconds", 0.0) + paused
                run.update(status="queued", pause_requested=False, paused_at=None, schedule_at=tasks.now(), resumed_at=tasks.now(),
                           owner_login={key: (login or {}).get(key, "") for key in ("open_id", "email", "name")})
                tasks._event(task, login, "继续后台标注", {"run_id": run["id"], "preserved_budget": True})
                messages.append("任务已继续，重新排队处理剩余反馈；已有结果和已用执行额度保留")
            else:
                if run.get("status") == "paused" or run.get("pause_requested"):
                    return tasks.task_view(task, login)
                # Also fence the narrow gap between AI completion and automatic quality admission.
                between_stages = (run.get("status") == "completed" and run.get("stage") == "ai"
                                  and tasks.annotation_settings(task)["quality"]
                                  and not tasks.annotation_status(task)["quality_complete"])
                if run.get("status") not in tasks.ACTIVE_RUNS and not between_stages:
                    raise HTTPException(409, "当前任务未在排队或运行，请刷新查看最新状态")
                run.update(pause_requested=True, pause_requested_at=tasks.now(),
                           pause_login={key: (login or {}).get(key, "") for key in ("open_id", "email", "name")})
                tasks._event(task, login, "申请暂停后台标注", {"run_id": run["id"]})
                if run["status"] == "running":
                    messages.append("暂停申请已接受，当前已开始的反馈保存后暂停；期间仍可能调用模型")
                else:
                    if run["status"] == "queued":
                        run["queue_wait_seconds"] = run.get("queue_wait_seconds", 0.0) + _elapsed_since(
                            tasks.queued_at(run), beijing_now())
                    _mark_paused(task, login)
                    messages.append("任务已暂停，不再开始后续反馈；点击继续任务后恢复")
            task["updated_at"] = tasks.now()
            return tasks.task_view(task, login)

        result = store.mutate("tasks", task_id, apply)
        for message in messages:
            _control_log("info", message, login)
        return result
    except HTTPException as exc:
        _control_log("warning", "继续任务未完成，请核对页面提示后重试" if resume else "暂停任务未完成，请刷新核对页面提示后重试", login,
                     http_status=exc.status_code, path=f"/api/group-tasks/{task_id}/{'resume' if resume else 'pause'}")
        raise
    except OSError as exc:
        _control_log("error", "任务操作未能确认保存，请刷新核对状态后重试", login)
        raise HTTPException(503, "任务操作未能确认保存，请刷新核对当前状态后重试") from exc


def pause_run(task_id, request, login):
    return _control_run(task_id, request, login, resume=False)


async def resume_run(task_id, request, login):
    try:
        current = tasks.load_task(task_id, login, write=True)
        async with model_operation_scope((current.get("run") or {}).get("llm_model_snapshot"), resume=True):
            return _control_run(task_id, request, login, resume=True)
    except ValueError as exc:
        _control_log("warning", "原模型设置未能核验，任务保持暂停；请查看页面提示", login)
        raise HTTPException(409, str(exc)) from exc
    except OSError as exc:
        _control_log("error", "继续任务未能确认当前状态，请刷新核对后重试", login)
        raise HTTPException(503, "继续任务未能确认当前状态，请刷新核对后重试") from exc


def _fenced(task, run_id, version):
    run = task.get("run") or {}
    if run.get("id") != run_id or run.get("version") != version or task["version"] != version or run.get("status") not in tasks.ACTIVE_RUNS:
        raise RuntimeError("任务运行版本已失效，已拒绝迟到结果")
    return run


def recover_interrupted_runs(task_ids=None):
    for task in store.list_records("tasks"):
        if task_ids is not None and task["id"] not in task_ids:
            continue
        if (task.get("run") or {}).get("status") == "running":
            def recover(current):
                run = current.get("run") or {}
                if run.get("status") != "running":
                    return
                run.update(status="incomplete", ended_at=tasks.now(),
                           timing_partial=True,
                           error="服务中断，已保存的结果可继续使用；未确认完成的远端请求需人工重试，可能产生重复模型费用")
                stage = run.get("stage", "quality")
                for row in current["feedback"]:
                    if row["id"] in run.get("inflight_ids", []) and not tasks.stage_complete(current, row, stage):
                        row["model_error"] = run["error"]
                        row["model_error_detail"] = group_error_detail(current, row, stage, run["error"], row_error=True)
                run["inflight_ids"] = []
                if run.get("pause_requested"):
                    _mark_paused(current, run.get("owner_login") or None)
                    # The service cannot reconstruct in-flight time; do not charge downtime
                    # after the durable pause request against the execution timeout.
                    run["paused_at"] = run.get("pause_requested_at") or run["paused_at"]
                current["updated_at"] = tasks.now()
                return run.get("status") == "paused"
            paused = store.mutate("tasks", task["id"], recover)
            if paused:
                _control_log("warning", "服务中断后保持任务暂停，已保存结果保留；未确认的远端请求在继续时可能产生重复模型费用", (task.get("run") or {}).get("pause_login"))


def _attempt_reservation(task_id, run_id, version, mutate=store.mutate):
    def reserve(task):
        run = _fenced(task, run_id, version)
        if _run_elapsed(run) >= config.GROUP_RUN_TIMEOUT_SECONDS:
            raise RuntimeError("本轮已达到总耗时限制，请核对未完成反馈后重试")
        if run["http_attempts"] >= config.GROUP_RUN_MAX_HTTP_ATTEMPTS:
            raise RuntimeError("本轮已达到模型请求预算，请核对未完成反馈后重试")
        run["http_attempts"] += 1
    mutate("tasks", task_id, reserve)


async def _run_slice(task_id, slots):
    current = store.read("tasks", task_id)
    login = ((current or {}).get("run") or {}).get("owner_login")
    token = bind_runtime_operator(runtime_operator_from_login(login))
    try:
        return await _run_slice_impl(task_id, slots)
    finally:
        reset_runtime_operator(token)


async def _run_slice_impl(task_id, slots):
    save_seconds = 0.0
    execution_started = perf_counter()
    claim_requested_at = beijing_now()

    def measured_mutate(*args, **kwargs):
        nonlocal save_seconds
        started = perf_counter()
        try:
            return store.mutate(*args, **kwargs)
        finally:
            # Includes lock wait, read/modify and durable write; no network work.
            save_seconds += perf_counter() - started

    def claim(task):
        run = task.get("run") or {}
        if run.get("status") != "queued":
            return None
        remaining = [identifier for identifier in run["target_ids"] if identifier not in run["attempted_ids"]]
        picked = remaining[:config.GROUP_TASK_REQUEST_CONCURRENCY]
        run.update(status="running", inflight_ids=picked)
        run["queue_wait_seconds"] = run.get("queue_wait_seconds", 0.0) + _elapsed_since(
            tasks.queued_at(run), claim_requested_at)
        run["started_at"] = run.get("started_at") or tasks.now()
        return deepcopy(task)
    task = measured_mutate("tasks", task_id, claim)
    if task is None:
        return
    run = task["run"]
    login = run["owner_login"] or None
    if not any((login or {}).values()):
        login = None
    run_id, version = run["id"], run["version"]
    gate = AttemptGate(slots, config.GROUP_TASK_REQUEST_CONCURRENCY,
                       lambda: _attempt_reservation(task_id, run_id, version, measured_mutate))
    recorder = None
    failure = ""
    slice_failed = False
    try:
        require_permission(login, "annotate", write=True)
        async with model_operation_scope(run.get("llm_model_snapshot"),
                                         resume=bool(run.get("llm_model_snapshot") or run.get("attempted_ids"))) as snapshot:
            run["llm_model_snapshot"] = deepcopy(snapshot)
        def save_snapshot(current):
            active = _fenced(current, run_id, version)
            active["llm_model_snapshot"] = deepcopy(snapshot)
        measured_mutate("tasks", task_id, save_snapshot)
        key = require_background_llm_api_key(login)
        recorder = start_llm_usage_task(login, category="annotate", action="质量标注后台任务",
                                         reference_id=task_id, title=task["rules"]["name"])

        async def observe(event):
            if recorder:
                await recorder.on_attempt_event(event)
            # Never persist messages, API keys, raw exceptions or HTTP headers.
            safe = {key: event[key] for key in ("call_id", "status", "model", "attempt_kind", "started_at", "duration_ms", "usage", "fallback", "model_config_version", "model_task_key", "reasoning_effort") if key in event}
            def save(current):
                active = _fenced(current, run_id, version)
                active["attempt_events"].append(safe)
            measured_mutate("tasks", task_id, save)

        async def one(row):
            nonlocal slice_failed
            def checkpoint(update, *, row_error=False):
                def save(current):
                    active = _fenced(current, run_id, version)
                    saved = tasks._row(current, row["id"])
                    for field in ("quality", "quality_complete", "ai", "ai_complete", "model_error"):
                        if field in update:
                            saved[field] = deepcopy(update[field])
                    stage = active.get("stage", "quality")
                    if tasks.stage_complete(current, saved, stage):
                        saved["model_error"] = ""
                        saved.pop("model_error_detail", None)
                        if row["id"] not in active["completed_ids"]:
                            active["completed_ids"].append(row["id"])
                    elif update.get("model_error"):
                        saved["model_error_detail"] = deepcopy(update.get("model_error_detail")) or group_error_detail(
                            current, saved, stage, saved["model_error"], row_error=row_error)
                    current["updated_at"] = tasks.now()
                measured_mutate("tasks", task_id, save)
            try:
                remaining_time = config.GROUP_RUN_TIMEOUT_SECONDS - _run_elapsed(run)
                async with asyncio.timeout(max(0, remaining_time)):
                    await annotate_group_feedback(task, row, checkpoint)
            except asyncio.CancelledError:
                checkpoint({"model_error": "服务中断，未确认完成的请求需人工重试，可能产生重复模型费用"}, row_error=True)
                raise
            except Exception as exc:
                reason = "本份标注超时" if isinstance(exc, TimeoutError) else "本份标注执行失败"
                checkpoint({"model_error": reason + "，已保存成功部分，可重试此份或全部待补齐反馈"}, row_error=True)
            finally:
                def finish_row(current):
                    active = _fenced(current, run_id, version)
                    incomplete = row["id"] not in active["completed_ids"]
                    if incomplete:
                        saved = tasks._row(current, row["id"])
                        stage = active.get("stage", "quality")
                        if not saved.get("model_error") or (saved.get("model_error_detail") or {}).get("stage") != stage:
                            saved["model_error"] = "AI 识别结果不完整" if stage == "ai" else "质量打标结果不完整"
                            saved["model_error_detail"] = group_error_detail(current, saved, stage, saved["model_error"])
                    if row["id"] not in active["attempted_ids"]:
                        active["attempted_ids"].append(row["id"])
                    return incomplete
                if measured_mutate("tasks", task_id, finish_row):
                    slice_failed = True
        with (
            bind_llm_model_snapshot(snapshot),
            bind_llm_api_key(key),
            bind_llm_attempt_observer(observe),
            bind_attempt_gate(gate),
            bind_annotate_log_area("群组质量标注"),
        ):
            await asyncio.gather(*(one(row) for row in task["feedback"] if row["id"] in run["inflight_ids"]))
    except asyncio.CancelledError:
        failure = "服务已停止；成功结果已保存，未完成的远端调用状态不确定，重试可能产生重复模型费用"
        raise
    except HTTPException as exc:
        detail = exc.detail
        failure = detail.get("message", "权限或个人模型凭据不可用") if isinstance(detail, dict) else str(detail)
    except Exception:
        failure = "后台执行遇到异常，已保存成功结果，请检查平台运行日志并重试"
    finally:
        if recorder:
            recorder.finish("failed" if failure or slice_failed else "completed")
        def finish(current):
            active = _fenced(current, run_id, version)
            active["inflight_ids"] = []
            expired = _run_elapsed(active) >= config.GROUP_RUN_TIMEOUT_SECONDS
            exhausted = active["http_attempts"] >= config.GROUP_RUN_MAX_HTTP_ATTEMPTS
            remaining = set(active["target_ids"]) - set(active["attempted_ids"])
            complete = len(active["completed_ids"]) == len(active["target_ids"])
            if active.get("pause_requested") and not (complete and active.get("stage") == "quality"):
                active["error"] = failure or active.get("error", "")
                _mark_paused(current, login)
            elif remaining and not failure and not expired and not exhausted:
                # Round robin: put this task behind already waiting tasks after a bounded slice.
                active.update(status="queued", schedule_at=tasks.now())
            else:
                active.update(status="completed" if complete else "incomplete", ended_at=tasks.now(),
                              error=failure or ("本轮达到执行预算，剩余反馈可明确重试" if expired or exhausted else ""))
                active["pause_requested"] = False
            current["updated_at"] = tasks.now()
            return deepcopy(active) if active.get("status") == "paused" else None
        paused_run = measured_mutate("tasks", task_id, finish)
        if paused_run:
            _control_log("info", "当前反馈已保存，任务已暂停；不会自动开始后续反馈", paused_run.get("pause_login") or login)
        elapsed = perf_counter() - execution_started

        def save_timing(current):
            active = current.get("run") or {}
            if active.get("id") != run_id or current["version"] != version:
                return
            # Execution is elapsed slice time (not summed per concurrent request).
            # Save time is a separate measured subset, not an additive phase.
            active["execution_seconds"] = active.get("execution_seconds", 0.0) + elapsed
            active["save_seconds"] = active.get("save_seconds", 0.0) + save_seconds
            active["completed_slices"] = active.get("completed_slices", 0) + 1
        # Exclude this diagnostics-only write from save_seconds to avoid recursion.
        store.mutate("tasks", task_id, save_timing)
        # Match the historical flow: no AI candidates means no manual review step.
        # Continue a selected quality stage in the durable queue, even if the page closed.
        latest = store.read("tasks", task_id)
        if latest.get("annotation_options") and latest["version"] == version and latest["run"]["id"] == run_id and latest["run"]["status"] == "completed" and latest["run"]["stage"] == "ai":
            state = tasks.annotation_status(latest)
            if state["ai_complete"] and not state["review_ids"]:
                def auto_confirm(current):
                    if current["version"] == version and current["run"]["id"] == run_id and current["run"]["status"] == "completed" and not current["run"].get("pause_requested"):
                        current["ai_confirmation_complete"] = True
                        current["updated_at"] = tasks.now()
                store.mutate("tasks", task_id, auto_confirm)
                if state["options"]["quality"] and not state["quality_complete"]:
                    from app.schemas.group_tasks import RunTask
                    try:
                        continuation_models = bind_llm_model_snapshot(snapshot) if latest["run"].get("resumed_at") else nullcontext()
                        with continue_authorized_run(), continuation_models:
                            start_run(task_id, RunTask(expected_version=version, stage="quality"), login)
                    except HTTPException as exc:
                        def save_next_error(current):
                            if current["version"] == version and current["run"]["status"] != "paused":
                                current["annotation_auto_error"] = str(exc.detail)
                        store.mutate("tasks", task_id, save_next_error)


async def _scheduler():
    active = {}
    slots = asyncio.Semaphore(config.GROUP_MODEL_CONCURRENCY)
    try:
        while True:
            # Other web workers can take over after this process releases its lease.
            with store.runner_lease() as acquired:
                if not acquired:
                    await asyncio.sleep(1)
                    continue
                try:
                    recover_interrupted_runs()
                    while True:
                        for identifier, running in list(active.items()):
                            if running.done():
                                try:
                                    running.result()
                                except Exception:
                                    recover_interrupted_runs({identifier})
                                del active[identifier]
                        latest = datetime.max.replace(tzinfo=BEIJING_TZ)
                        queued = sorted((t for t in store.list_records("tasks") if (t.get("run") or {}).get("status") == "queued" and t["id"] not in active),
                                        key=lambda t: (tasks.queued_at(t["run"]) or latest, t["run"]["id"]))
                        for task in queued[:max(0, config.GROUP_TASK_CONCURRENCY - len(active))]:
                            active[task["id"]] = asyncio.create_task(_run_slice(task["id"], slots))
                        await asyncio.sleep(0.25)
                finally:
                    for running in active.values():
                        running.cancel()
                    if active:
                        await asyncio.gather(*active.values(), return_exceptions=True)
                    active.clear()
    finally:
        for running in active.values():
            running.cancel()
        if active:
            await asyncio.gather(*active.values(), return_exceptions=True)


@asynccontextmanager
async def group_workflow_lifespan(app):
    scheduler = asyncio.create_task(_scheduler())
    try:
        yield
    finally:
        scheduler.cancel()
        await asyncio.gather(scheduler, return_exceptions=True)
