"""Observe survey progress without changing generation, stored results or retries."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from functools import wraps
import json
import math
import re
import time

from app.core import config
from app.core.llm_context import (
    bind_llm_attempt_observer, current_llm_attempt_observer, current_llm_model_snapshot,
)
from app.core.llm_model_registry import capacity_estimate_metadata, task_catalog
from app.core.runtime_logging import runtime_log
from app.integrations.llm_client import _attempt_error_category


_CURRENT = ContextVar("survey_runtime_progress", default=None)
_STAGES = {
    "prepare": "准备生成报告",
    "columns": "识别问卷题型",
    "plan": "制定分析方案",
    "plan_revision": "调整分析方案",
    "themes": "整理回答主题",
    "synthesis": "综合分析各项发现",
    "writing": "撰写报告",
    "writer": "撰写初稿",
    "writer_capacity": "检查写作容量",
    "comparison": "运行 Python 量表比较校验",
    "registry": "整理报告中需要核对的内容",
    "meaning": "核对原意和引用",
    "quantity": "核对人数范围",
    "finalize": "整理最终结果",
    "saving": "保存报告结果",
}
_MODEL_STAGES = {item["key"]: item["label"] for item in task_catalog()}
_ATTEMPT_KINDS = {"initial", "retry", "model_fallback", "protocol_fallback", "usage_compatibility"}


def model_attempt_details(event, *, infer_snapshot=True):
    """Only request metadata may enter logs/usage; never copy arbitrary event fields."""
    if not isinstance(event, dict):
        return {}
    model = event.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}", model):
        return {}
    snapshot = (current_llm_model_snapshot() or {}) if infer_snapshot else {}
    version = event.get("model_config_version")
    if version is None:
        version = snapshot.get("version")
    version = version if type(version) is int and version >= 0 else None
    key = event.get("model_task_key")
    key = key if isinstance(key, str) and key in _MODEL_STAGES else None
    effort = event.get("reasoning_effort")
    effort = effort if isinstance(effort, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", effort) else None
    cap = event.get("max_output_tokens")
    cap = cap if type(cap) is int and cap > 0 else None
    protocol = event.get("protocol")
    protocol = protocol if isinstance(protocol, str) and protocol in {"responses", "chat", "messages"} else None
    fallback = event.get("fallback") is True
    # Manual candidate loops call the client with one model at a time. Compare
    # only against the matching frozen version, never the latest publication.
    if key and snapshot.get("version") == version:
        settings = snapshot.get("configuration", {}).get("tasks", {}).get(key, {})
        fallback = fallback or model in {c["model"] for c in settings.get("fallbacks", [])}
    result = {"model_config_version": version, "model_task_key": key, "model": model,
              "reasoning_effort": effort, "max_output_tokens": cap, "protocol": protocol,
              "fallback": fallback}
    response_model = event.get("response_model")
    if isinstance(response_model, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}", response_model):
        result["response_model"] = response_model
    return result


def _logging_only(method):
    @wraps(method)
    def guarded(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Exception:
            return None
    return guarded


def _failure_explanation(category, http_status=None):
    if category == "cancelled":
        return "本次模型请求已取消，远端处理和用量可能尚未结束", "请先核对任务保留结果和本轮用量，再决定是否重试"
    if category == "already_running":
        return "同一任务已经在生成报告", "请回到当前任务查看进度，不要重复启动"
    if category == "source_unavailable":
        return "原报告不存在或当前账号无权访问", "请检查所选历史记录和账号权限"
    if category == "output_truncated":
        return "模型输出达到本次长度上限，内容被截断", "请联系维护人员检查输出上限和本轮记录，再决定是否重新生成"
    if category == "authentication_error":
        return "模型服务拒绝了认证", "请检查个人模型凭据，必要时联系管理员"
    if category == "rate_limited" or http_status == 429:
        return "模型服务限制了本次请求", "请稍后再试；持续出现时联系管理员检查服务额度或并发限制"
    if category in {"timeout", "connect_timeout", "read_timeout", "write_timeout", "pool_timeout"}:
        return "在本次等待时限内未取得完整结果", "请检查页面结果和本轮记录后再决定是否重试；超时不代表没有产生模型费用"
    if category in {"transport_error", "server_error", "http_error"}:
        return "与模型服务通信未成功，具体故障原因尚未确认", "请稍后检查服务连接和本轮记录，必要时联系管理员"
    if category in {"empty_output", "incomplete_output", "protocol_incompatible"}:
        return "本次没有取得符合处理要求的完整结果", "请联系维护人员检查模型返回格式和本轮记录后再决定是否重试"
    return "具体原因尚未确认", "请提供同一任务编号、阶段和时间给维护人员排查，先检查页面结果，避免反复点击生成"


@_logging_only
def log_model_attempt(event, *, reference_id="", state=None):
    """Log failures and switches, but summarize repetitive successful batches."""
    details = model_attempt_details(event)
    if not details:
        return
    progress = _CURRENT.get()
    if progress is not None:
        state = progress.model_log_state
        reference_id = progress.session_id
    elif state is None:
        return  # Callers without an operation-owned state must not create global deduplication.
    status, call_id = event.get("status"), event.get("call_id")
    if status not in {"started", "completed", "failed"} or not isinstance(call_id, str):
        return
    seen = state.setdefault("seen", set())
    identity = (call_id, status)
    if identity in seen:
        return
    seen.add(identity)
    signature = tuple(details.get(k) for k in (
        "model_config_version", "model_task_key", "model", "reasoning_effort", "max_output_tokens", "protocol"))
    first = signature not in state.setdefault(status, set())
    state[status].add(signature)
    attempt_kind = event.get("attempt_kind")
    retry = attempt_kind in _ATTEMPT_KINDS - {"initial"}
    capacity = capacity_estimate_metadata(event.get("capacity_estimate"))
    capacity_warning = (status == "started" and details["fallback"] and capacity
                        and capacity["model"] == details["model"]
                        and capacity["status"] in {"unknown", "near_limit", "over_limit"})
    capacity_signature = (*signature, capacity.get("status"), capacity.get("input_estimate"),
                          capacity.get("context_tokens"), capacity.get("output_reserved"))
    new_capacity_warning = capacity_warning and capacity_signature not in state.setdefault("capacity", set())
    if (status != "failed" and not first and not (status == "started" and retry)
            and not event.get("rate_limit_wait_seconds") and not new_capacity_warning):
        return
    stage = _MODEL_STAGES.get(details["model_task_key"], "模型请求")
    version = details["model_config_version"]
    fields = {"session_id": reference_id, "stage": stage,
              "model": details.get("response_model") or details["model"],
              "配置版本": "环境默认 v0" if version == 0 else f"v{version}" if version is not None else "未知",
              "推理程度": details["reasoning_effort"] or "未显式指定",
              "接口协议": {"responses": "Responses", "chat": "Chat", "messages": "Messages"}.get(details["protocol"], "未知")}
    if details["max_output_tokens"] is not None:
        fields["output_limit"] = details["max_output_tokens"]
    http_status = event.get("http_status")
    if type(http_status) is int and 100 <= http_status <= 599:
        fields["http_status"] = http_status
    elapsed = event.get("elapsed_seconds")
    if type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0:
        fields["elapsed_seconds"] = elapsed
    rate_limit_wait = event.get("rate_limit_wait_seconds")
    rate_limit_waited = type(rate_limit_wait) in (int, float) and 0 < rate_limit_wait < float("inf")
    if rate_limit_waited:
        fields["限流等待秒数"] = rate_limit_wait
    for key, label in (
        ("retry_after_seconds", "服务建议等待秒数"),
        ("rate_limit_cooldown_seconds", "同模型暂停秒数"),
    ):
        value = event.get(key)
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            fields[label] = value
    if progress is not None:
        fields["run_id"] = progress.run_id
    if status == "started":
        message = ("本次请求使用备用模型" if details["fallback"] else
                   "正在尝试该模型的另一种接口协议" if attempt_kind == "protocol_fallback" else
                   "正在兼容接口的用量参数" if attempt_kind == "usage_compatibility" else
                   "正在重试模型请求" if attempt_kind == "retry" else "本环节开始请求模型")
        if rate_limit_waited:
            message = "限流等待已结束，" + message
        level = "warning" if details["fallback"] or retry else "progress"
    elif status == "failed":
        reason, advice = _failure_explanation(event.get("error_category"), http_status)
        message = f"本次模型请求未完成：{reason}。后续重试或备用切换以任务记录为准；若任务最终未完成，{advice}"
        if http_status == 429:
            message += "。同一模型会短暂停止发送新请求"
        level = "warning"
    else:
        message, level = "本次模型请求已返回；报告是否完成以保存结果为准", "success"
    if status in {"completed", "failed"} and not event.get("usage_complete"):
        message += "；本次用量未知或不完整，不能按零消耗理解"
    runtime_log("模型调用", level, message, **fields)
    if new_capacity_warning:
        state["capacity"].add(capacity_signature)
        label = {"unknown": "暂时无法估算", "near_limit": "预估接近上限", "over_limit": "预估达到或超出上限"}[capacity["status"]]
        capacity_fields = {"容量状态": label, "输出预留": capacity["output_reserved"]}
        if capacity["status"] != "unknown":
            capacity_fields.update({"输入预估": capacity["input_estimate"], "上下文容量": capacity["context_tokens"],
                                    "预估占用百分比": capacity["occupancy_percent"]})
        runtime_log("模型调用", "warning", f"备用模型容量{label}。这是本地预估，不代表模型服务已拒绝；"
                    "容量未知或不足可能导致截断或失败。材料保持完整，按原规则继续请求，本提示不阻断写作。",
                    **fields, **capacity_fields)


class SurveyProgressLog:
    """One request's last known stage. No report text or raw vendor errors are logged."""

    def __init__(self, session_id, kind="report", *, resume_audit=False, generation_kind=None):
        self.session_id = session_id
        self.run_id = None
        self.kind = kind
        self.stage = _STAGES.get(kind, _STAGES["prepare"])
        self.started = self.changed = self.last_wait = time.monotonic()
        self.ended = False
        self.last_progress = None
        self.resume_audit = resume_audit
        self.generation_kind = generation_kind
        self.model_log_state = {}

    @_logging_only
    def emit(self, level, message, **fields):
        runtime_log(
            "问卷报告", level, message, session_id=self.session_id, run_id=self.run_id,
            stage=self.stage, elapsed_seconds=max(0, time.monotonic() - self.started), **fields,
        )

    @_logging_only
    def start(self):
        action = "开始继续核验原报告" if self.resume_audit else (
            "开始重新生成报告" if self.generation_kind == "regenerate" else "开始处理报告生成请求"
        )
        if self.kind != "report":
            action = "开始" + self.stage
        self.emit("progress", action)

    @_logging_only
    def enter(self, stage):
        name = _STAGES.get(stage)
        if not name or self.ended or name == self.stage:
            return
        self.stage = name
        self.changed = self.last_wait = time.monotonic()
        self.emit("progress", "正在" + name)

    @_logging_only
    def wait(self):
        now = time.monotonic()
        if self.ended or now - self.last_wait < config.LLM_STREAM_HEARTBEAT_SECONDS:
            return
        self.last_wait = now
        self.emit("info", f"仍在等待当前阶段的后续结果，本阶段已等待 {int(now - self.changed)} 秒；尚未收到完成结果，请勿重复提交")

    @_logging_only
    def fail(self, *, failure=None, error=None, prefix="当前处理未完成", **fields):
        if self.ended:
            return
        self.ended = True
        failure = failure if isinstance(failure, dict) else {}
        if self.stage == _STAGES["saving"]:
            message = "报告结果未能确认保存成功；请先检查历史版本，再联系维护人员排查保存步骤，避免直接重复生成"
        else:
            category = failure.get("error_category")
            if not category and error is not None:
                # Read structured exception facts, never parse a vendor's error body.
                cause = error
                for _ in range(8):
                    candidate = "timeout" if isinstance(cause, TimeoutError) else _attempt_error_category(cause)
                    if candidate != "unexpected_error":
                        category = candidate
                        failure = {"http_status": getattr(cause, "status_code", None)}
                        break
                    cause = cause.__cause__
                    if cause is None:
                        break
            reason, advice = _failure_explanation(category, failure.get("http_status"))
            message = f"{prefix}：{reason}。本次处理已结束，未安排后续自动重试。{advice}"
        error_type = type(error).__name__ if error is not None else failure.get("error_type")
        if isinstance(error_type, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,80}", error_type):
            fields.setdefault("error_type", error_type)
        if type(failure.get("http_status")) is int:
            fields.setdefault("http_status", failure["http_status"])
        if type(failure.get("output_cap")) is int and failure["output_cap"] > 0:
            fields.setdefault("output_limit", failure["output_cap"])
        self.emit("error", message, **fields)

    @_logging_only
    def cancelled(self):
        if not self.ended:
            self.ended = True
            self.emit("warning", "本次处理已停止；是否保留了可用结果请检查页面和历史版本，尚在途的模型请求可能仍产生费用")

    @_logging_only
    def observe(self, raw):
        if not isinstance(raw, str) or not raw.startswith("data: "):
            return
        # Content chunks can contain private answers/report text. Never inspect or print them.
        if raw.startswith('data: {"type": "chunk",'):
            return
        payload = json.loads(raw[6:].strip())
        if not isinstance(payload, dict):
            return
        kind = payload.get("type")
        if kind == "heartbeat":
            self.wait()
        elif kind == "analysis_progress":
            if self.stage == _STAGES["saving"]:
                return  # Earlier queued progress cannot undo a real persistence boundary.
            stage = payload.get("stage") if payload.get("phase") == "postwrite" else payload.get("phase")
            key = (stage, payload.get("status"))
            if key != self.last_progress:
                self.last_progress = key
                self.enter(stage)
                if stage == "writer_capacity" and payload.get("status") == "completed":
                    capacity = payload.get("writer_capacity") or {}
                    status = capacity.get("status")
                    descriptions = {
                        "sufficient": "预估容量充足，预计可一次完成写作；预估值仅供参考",
                        "near_limit": "预估接近上限，可能发生截断或生成失败",
                        "over_limit": "预估达到或超出上限，可能发生截断或生成失败",
                        "unknown": "暂未取得可用的容量预估，容量风险尚不明确",
                    }
                    if status in descriptions:
                        percent = capacity.get("occupancy_percent")
                        prefix = (f"预估占用 {percent:g}%（含输出预留）；"
                                  if type(percent) in (int, float) and math.isfinite(percent) and percent >= 0 else "")
                        self.emit("info" if status == "sufficient" else "warning",
                                  prefix + descriptions[status] + "。报告继续生成。")
        elif kind in {"columns_ready", "plan_ready", "report_done"}:
            self.ended = True
            if kind == "columns_ready":
                self.emit("success", "问卷题型结果已准备好，请在页面核对并确认数据列")
            elif kind == "plan_ready":
                self.emit("success", "分析方案已生成并保存，请在页面核对并确认")
            else:
                audit = payload.get("report_audit") or {}
                status = payload.get("report_status") or audit.get("status")
                audit_state = audit.get("audit_state")
                if payload.get("audit_unchanged"):
                    self.emit("info", "所选结论已核验，直接返回已保存结果", version=payload.get("version"))
                elif audit_state == "not_started":
                    self.emit("success", "快速总结正文已保存，Python 自动校验已结束，AI 结论与统计核验未启动",
                              version=payload.get("version"))
                elif audit_state == "scoped_partial":
                    self.emit("success", "原版本局部结论与统计核验已更新，仍可核验其余结论",
                              version=payload.get("version"))
                elif audit_state == "partial" and payload.get("audit_updated"):
                    self.emit("warning" if audit.get("stop_reason") == "cancelled" else "error",
                              "原版本结论与统计核验中断，已完成的结果已保存", version=payload.get("version"))
                elif payload.get("audit_updated"):
                    text = ("原版本核验结果已更新，尚有部分核验未完成；正文已保留，未新增报告版本"
                            if status == "partial" else "原版本核验结果已更新；未新增报告版本，提示仍需人工审阅")
                    self.emit("warning" if status == "partial" else "success", text, version=payload.get("version"))
                elif status == "partial":
                    text = "报告已保存，但部分核验尚未完成；请在页面查看未完成项并继续核验"
                    self.emit("warning", text, version=payload.get("version"))
                else:
                    self.emit("success", "报告结果已生成并保存；请在页面查看报告和核验提示，此记录不代表所有内容已经人工确认", version=payload.get("version"))
        elif kind == "error":
            failure = payload.get("failure")
            if not failure:
                category = {
                    "当前任务正在生成报告": "already_running",
                    "当前任务正在生成报告，请等待本次生成完成后再试。": "already_running",
                    "原报告不存在或无权访问": "source_unavailable",
                }.get(payload.get("message"))
                failure = {"error_category": category}
            self.fail(failure=failure)
        elif kind == "cancelled":
            self.cancelled()
        else:
            self.wait()

    @_logging_only
    def finish(self):
        if not self.ended:
            self.ended = True
            self.emit("warning", "结果连接已结束，但尚未收到任务完成记录；请检查页面和历史版本，不能据此认定生成成功")


@_logging_only
def report_log_phase(stage):
    current = _CURRENT.get()
    if current is not None:
        current.enter(stage)


@_logging_only
def report_log_run(run_id):
    current = _CURRENT.get()
    if current is not None and isinstance(run_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
        current.run_id = run_id


@_logging_only
def report_log_failure(session_id, **kwargs):
    current = _CURRENT.get() or SurveyProgressLog(session_id)
    current.fail(**kwargs)


def log_survey_stream(kind):
    """Keep every original SSE byte, exception and cancellation visible to its caller."""
    def decorate(func):
        @wraps(func)
        async def observed(session_id, *args, **kwargs):
            progress = SurveyProgressLog(session_id, kind, resume_audit=kwargs.get("resume_audit", False),
                                         generation_kind=kwargs.get("generation_kind"))
            source = func(session_id, *args, **kwargs)
            parent_observer = current_llm_attempt_observer()

            async def observe_attempt(event):
                log_model_attempt(event, reference_id=session_id, state=progress.model_log_state)
                if parent_observer is not None:
                    result = parent_observer(event)
                    if hasattr(result, "__await__"):
                        await result

            progress.start()
            try:
                while True:
                    # Restore context before yielding to the caller. Streams may be
                    # interleaved in one task or closed by another task/finalizer.
                    token = _CURRENT.set(progress)
                    try:
                        with bind_llm_attempt_observer(observe_attempt):
                            event = await anext(source)
                    except StopAsyncIteration:
                        break
                    finally:
                        _CURRENT.reset(token)
                    progress.observe(event)
                    yield event
            except asyncio.CancelledError:
                progress.cancelled()
                raise
            except Exception as exc:
                progress.fail(error=exc)
                raise
            finally:
                token = _CURRENT.set(progress)
                try:
                    with bind_llm_attempt_observer(observe_attempt):
                        await source.aclose()
                finally:
                    progress.finish()
                    _CURRENT.reset(token)
        return observed
    return decorate
