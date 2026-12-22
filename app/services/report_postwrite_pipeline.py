"""Free draft -> registration -> one audit pass, with resumable checkpoints and opt-in trial budgets."""
import asyncio
from copy import deepcopy
import hashlib
import json
import re
import time
from app.services.llm_model_settings import call_model, model_operation, task_model_settings, model_configuration_fingerprint, record_model_snapshot
from app.core import config
from app.core.llm_model_registry import capacity_estimate_metadata
from app.integrations.llm_client import collect_chat_completion
from app.services.report_postwrite_inputs import (
    audit_body_index, check_comparisons, fingerprint, frozen_audit_body_index, validate_audit_selection, validate_frozen,
)
from app.services.report_writer_capacity import estimate_writer_capacity, unknown_capacity
from app.services.report_postwrite_audit import (
    messages, parse_json, registry_payload, validate_registry, REGISTRY_FORMAT,
    meaning_payload, bind_meanings, count_scope, COUNT_FORMAT, LEGACY_COUNT_FORMAT, bind_members, aggregate_count,
    SOURCE_UNIT_FORMAT, LEGACY_SOURCE_UNIT_FORMAT, option_values, count_method, deterministic_count,
    QUICK_REGISTRY_FORMAT, quick_registry_payload, validate_quick_registry, reuse_legacy_quick_checks,
)


class BudgetStop(ValueError):
    pass


def estimate_tokens(request):
    # Deliberately conservative preflight; billing still comes from gateway usage.
    text = "\n".join(m["content"] for m in request)
    return int(sum(1.5 if ord(c) > 127 else 0.4 for c in text)) + 2048


_ERROR_CATEGORIES = {
    "output_truncated", "authentication_error", "rate_limited", "server_error",
    "connect_timeout", "read_timeout", "write_timeout", "pool_timeout", "timeout",
    "transport_error", "empty_output", "upstream_stream_error", "unexpected_error",
    "protocol_incompatible", "usage_option_incompatible", "content_filtered",
    "incomplete_output", "refusal", "http_error", "cancelled",
}
_TRUNCATED_REASONS = {"length", "max_tokens", "max_output_tokens"}
_ERROR_TYPES = {
    "RuntimeError", "ValueError", "TimeoutError", "CancelledError", "_LLMRequestError",
    "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout", "TimeoutException",
    "TransportError", "ConnectError", "ReadError", "WriteError", "CloseError", "ProxyError",
    "ProtocolError", "LocalProtocolError", "RemoteProtocolError", "DecodingError", "TooManyRedirects",
}


def _call_failure(entry, error, model):
    """Use structured upstream facts only; never persist exception bodies or text."""
    # Some collectors only report the finish reason, without an attempt status.
    terminals = [e for e in entry["events"] if e.get("status") in {"failed", "completed"}
                 or (not e.get("status") and e.get("finish_reason") in _TRUNCATED_REASONS)]
    terminal = terminals[-1] if terminals else {}
    truncated = (terminal.get("finish_reason") in _TRUNCATED_REASONS
                 or terminal.get("error_category") == "output_truncated")
    output_cap = terminal.get("max_output_tokens", entry["output_cap"])
    category = "output_truncated" if truncated else terminal.get("error_category", "unknown_error")
    error_type = terminal.get("error_type") or type(error).__name__
    stage = "初稿" if entry["stage"] == "writer" else "本批"
    explanations = {
        "transport_error": "与模型服务通信时发生传输错误，未取得完整结果，具体断开原因尚未确认。",
        "read_timeout": "等待模型后续响应超时，未取得完整结果。",
        "connect_timeout": "连接模型服务超时，未取得完整结果。",
        "write_timeout": "向模型服务发送请求超时，未取得完整结果。",
        "pool_timeout": "等待可用连接超时，未取得完整结果。",
        "upstream_stream_error": "模型服务在返回响应的过程中报错，未取得完整结果。",
    }
    message = (f"{stage}输出达到本次上限（{output_cap:,} tokens），内容被截断，尚未完成。"
               if truncated else explanations.get(category, f"模型调用失败（{error_type}），具体原因尚未确认。"))
    if len(terminals) > 1:
        message += f"共尝试 {len(terminals)} 次，已停止。"
    elif truncated or category in explanations:
        message += "本次已停止，没有自动重试。"
    return {"stage": entry["stage"], "model": terminal.get("model") or model, "error_type": error_type,
            "wrapper_error_type": type(error).__name__, "call_id": terminal.get("call_id"),
            "request_id": terminal.get("request_id"),
            "error_category": category, "http_status": terminal.get("http_status"),
            "finish_reason": terminal.get("finish_reason") if truncated else None,
            "output_cap": output_cap, "message": message}


class BoundedCaller:
    def __init__(self, *, collect=None, model=None, reasoning=None, max_calls=None, max_tokens=None,
                 max_seconds=None, call_seconds=None, output_tokens=None, registry_output_tokens=None,
                 writer_output_tokens=None,
                 on_event=None, ledger=None):
        self.collect = collect or collect_chat_completion
        self.model = model or config.LLM_POSTWRITE_MODEL
        self.reasoning = reasoning or config.LLM_POSTWRITE_REASONING
        self.max_calls = config.POSTWRITE_MAX_CALLS if max_calls is None else max_calls
        self.max_tokens = config.POSTWRITE_MAX_TOKENS if max_tokens is None else max_tokens
        self.max_seconds = config.POSTWRITE_MAX_SECONDS if max_seconds is None else max_seconds
        self.call_seconds = config.POSTWRITE_CALL_SECONDS if call_seconds is None else call_seconds
        self.output_tokens = output_tokens or config.POSTWRITE_OUTPUT_TOKENS
        # Explicit acceptance overrides remain compatible; production gets a writer-only cap.
        self.writer_output_tokens = min(64000, max(1024, int(
            writer_output_tokens if writer_output_tokens is not None else
            output_tokens if output_tokens is not None else config.POSTWRITE_WRITER_OUTPUT_TOKENS)))
        self.registry_output_tokens = min(64000, max(1024, int(
            registry_output_tokens if registry_output_tokens is not None else config.POSTWRITE_REGISTRY_OUTPUT_TOKENS)))
        writer = task_model_settings("insight.writer")
        if writer:
            self.model = writer["primary"]["model"]
            self.writer_output_tokens = writer["primary"]["max_tokens"]
        self.ledger = ledger if ledger is not None else []
        self.started = time.monotonic()
        self.manual_deadline = None
        self.on_event = on_event
        self.reserved = sum(c.get("charged_or_reserved_tokens", 0) for c in self.ledger)
        self.previous_seconds = sum(c.get("elapsed_seconds", 0) for c in self.ledger)

    async def call(self, stage, request):
        output_tokens = (self.writer_output_tokens if stage == "writer" else
                         self.registry_output_tokens if stage == "registry" else self.output_tokens)
        task_key = "insight." + (stage if stage in {"writer", "registry"} else "meaning" if stage.startswith("meaning:") else "quantity")
        managed = task_model_settings(task_key)
        attempts = 1
        if managed:
            candidates = [managed["primary"], *managed["fallbacks"]]
            output_tokens = max(c["max_tokens"] for c in candidates)
            attempts = managed["max_http_attempts"] or len(candidates)
        input_estimate = estimate_tokens(request)
        reserve = (input_estimate + output_tokens) * attempts
        remaining = (self.max_seconds - self.previous_seconds - (time.monotonic() - self.started)
                     if self.max_seconds > 0 else None)
        if self.manual_deadline is not None:
            manual_remaining = self.manual_deadline - time.monotonic()
            remaining = manual_remaining if remaining is None else min(remaining, manual_remaining)
        if (self.max_calls > 0 and len(self.ledger) >= self.max_calls
                or self.max_tokens > 0 and self.reserved + reserve > self.max_tokens
                or remaining is not None and remaining <= 0):
            raise BudgetStop("已达调用、tokens或时间预算，保留初稿及已完成核验")
        # Only budgeted trials fail closed on unknown spend; production keeps the
        # incomplete usage record but may resume the unfinished stage.
        budgeted = any(limit > 0 for limit in (self.max_calls, self.max_tokens, self.max_seconds, self.call_seconds))
        if budgeted and any(c.get("state") in {"started", "cancelled", "failed"}
                            and not c.get("usage_complete") for c in self.ledger):
            raise BudgetStop("上次请求用量不完整，停止继续付费调用")
        entry = {"stage": stage, "state": "started", "input_estimate": input_estimate,
                 "output_cap": output_tokens,
                 "charged_or_reserved_tokens": reserve, "events": [], "usage_complete": False}
        self.ledger.append(entry)
        self.reserved += reserve
        async def event(item):
            safe = {k: deepcopy(item[k]) for k in ("event", "status", "attempt", "model", "protocol", "usage", "usage_complete", "finish_reason", "fallback", "model_config_version", "model_task_key", "reasoning_effort") if k in item}
            capacity = capacity_estimate_metadata(item.get("capacity_estimate"))
            if capacity and capacity["model"] == item.get("model"):
                safe["capacity_estimate"] = capacity
            if type(item.get("http_status")) is int and 100 <= item["http_status"] <= 599:
                safe["http_status"] = item["http_status"]
            if type(item.get("max_output_tokens")) is int and item["max_output_tokens"] > 0:
                safe["max_output_tokens"] = item["max_output_tokens"]
            if item.get("error_category") in _ERROR_CATEGORIES:
                safe["error_category"] = item["error_category"]
            if item.get("error_type") in _ERROR_TYPES:
                safe["error_type"] = item["error_type"]
            for key in ("call_id", "request_id"):
                if isinstance(item.get(key), str) and re.fullmatch(r"[0-9a-f]{32}", item[key]):
                    safe[key] = item[key]
            entry["events"].append(safe)
            if item.get("status") in {"completed", "failed"}:
                terminals = [e for e in entry["events"] if e.get("status") in {"completed", "failed"}]
                usages = [e.get("usage") or {} for e in terminals]
                entry["usage"] = {key: sum(u.get(key, 0) for u in usages) for key in ("input_tokens", "output_tokens")}
                entry["usage"]["total_tokens"] = sum(u.get("total_tokens", u.get("input_tokens", 0) + u.get("output_tokens", 0)) for u in usages)
                entry["usage_complete"] = bool(terminals) and all(e.get("usage_complete") for e in terminals)
            if self.on_event:
                result = self.on_event(item)
                if hasattr(result, "__await__"):
                    await result
        started = time.monotonic()
        try:
            deadlines = [limit for limit in (self.call_seconds, remaining) if limit is not None and limit > 0]
            pending = call_model(self.collect, task_key, request, models=[self.model], max_tokens=output_tokens,
                reasoning_effort=self.reasoning or None, max_http_attempts=attempts,
                reserve_fallback_attempts=bool(managed and managed["fallbacks"]), on_attempt_event=event)
            text, model = await asyncio.wait_for(pending, timeout=min(deadlines)) if deadlines else await pending
            if any(e.get("status") != "failed" and e.get("finish_reason") in {"length", "max_tokens", "max_output_tokens"} for e in entry["events"]):
                raise ValueError("模型输出被截断，本批未完成")
            entry.update(state="complete", actual_model=model, output_chars=len(text))
            return text
        except asyncio.CancelledError:
            entry["state"] = "cancelled"
            raise
        except Exception as exc:
            entry.update(state="failed", error_type=type(exc).__name__)
            entry["failure"] = _call_failure(entry, exc, managed["primary"]["model"] if managed else self.model)
            if isinstance(exc, TimeoutError) and self.manual_deadline is not None and time.monotonic() >= self.manual_deadline:
                entry["failure"]["message"] = "本轮手动核验已达时间预算，已完成结果已保留"
            raise
        finally:
            entry["elapsed_seconds"] = round(time.monotonic() - started, 3)
            if entry.get("usage_complete"):
                usage = entry.get("usage") or {}
                actual = usage.get("total_tokens", usage.get("input_tokens", 0) + usage.get("output_tokens", 0))
                self.reserved += actual - reserve
                entry["charged_or_reserved_tokens"] = actual

    def summary(self):
        return {"requests": len(self.ledger), "tokens": sum((c.get("usage") or {}).get("total_tokens",
                (c.get("usage") or {}).get("input_tokens", 0) + (c.get("usage") or {}).get("output_tokens", 0)) for c in self.ledger),
                "usage_complete": all(c.get("usage_complete") for c in self.ledger),
                "charged_or_reserved_tokens": self.reserved,
                "model_seconds": round(sum(c.get("elapsed_seconds", 0) for c in self.ledger), 3)}


def run_identity(frozen, prompts, instruction="", *, source_protocol=SOURCE_UNIT_FORMAT, count_protocol=COUNT_FORMAT):
    validate_frozen(frozen)
    identity = {"frozen": frozen, "prompts": prompts, "instruction": instruction,
                            "model": config.LLM_POSTWRITE_MODEL, "reasoning": config.LLM_POSTWRITE_REASONING,
                            "protocols": [REGISTRY_FORMAT, source_protocol, count_protocol],
                            "batch_sizes": [config.POSTWRITE_CLAIMS_PER_BATCH, config.POSTWRITE_PLAYERS_PER_BATCH]}
    if model_configuration_fingerprint():
        identity["model_configuration"] = model_configuration_fingerprint()
    return fingerprint(identity)


def initial_draft_state(frozen, *, prompts, draft, instruction=""):
    """Seed only a verified draft, never prior registry/audit answers."""
    if not isinstance(draft, str) or not draft.strip():
        raise ValueError("复用初稿不能为空")
    return {"identity": run_identity(frozen, prompts, instruction), "draft": draft,
            "draft_fingerprint": fingerprint(draft), "registry": None, "steps": {}, "calls": [],
            "prompts": deepcopy(prompts), "instruction": instruction, "elapsed_seconds": 0}


def reuse_registry_state(frozen, *, prompts, previous, legacy_note_dispositions=None, provenance=None):
    """Explicitly import only a saved registration; never manufacture audit verdicts."""
    packet = validate_frozen(frozen)
    raw = previous.get("registry_raw")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("没有可复用的登记原始响应")
    if previous.get("draft_fingerprint") != fingerprint(previous.get("draft")):
        raise ValueError("初稿指纹不一致")
    if previous.get("prompts") != prompts or previous.get("steps"):
        raise ValueError("本入口仅迁移相同业务规则下、尚未核验的登记结果")
    calls = previous.get("calls") or []
    if not calls or any(c.get("stage") != "registry" or c.get("state") != "complete"
                        or not c.get("usage_complete") or c.get("actual_model") != config.LLM_POSTWRITE_MODEL for c in calls):
        raise ValueError("旧登记请求未完整成功或模型不一致，不能复用")
    state = initial_draft_state(frozen, prompts=prompts, draft=previous["draft"], instruction=previous.get("instruction", ""))
    state["registry_raw"] = raw
    state["registry"] = validate_registry(parse_json(raw), state["draft"], packet,
        raw_registry=raw, legacy_note_dispositions=legacy_note_dispositions)
    state["calls"] = deepcopy(calls)
    state["usage"] = deepcopy(previous.get("usage", {}))
    state["elapsed_seconds"] = previous.get("elapsed_seconds", 0)
    state["responses"] = {"registry": raw}
    state["registry_reuse"] = {"source_identity": previous.get("identity"),
        "source_response_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "source_usage": deepcopy(previous.get("usage", {})), "provenance": deepcopy(provenance or {})}
    state["stop_reason"] = "登记结果已离线复用，原意和人数尚未核验"
    state["audit"] = audit_summary(state)
    return state


def reuse_meaning_state(frozen, *, prompts, previous, requests_by_stage, provenance=None, allow_partial=False):
    """Verify saved responses offline, preserving judgments and genuine missing items."""
    packet = validate_frozen(frozen)
    instruction = previous.get("instruction", "")
    previous_identity = previous.get("identity")
    current = any(previous_identity == run_identity(frozen, prompts, instruction, count_protocol=count_protocol)
                  for count_protocol in (COUNT_FORMAT, LEGACY_COUNT_FORMAT))
    if (not current and not any(
            previous_identity == run_identity(frozen, prompts, instruction, source_protocol=LEGACY_SOURCE_UNIT_FORMAT,
                                              count_protocol=count_protocol)
            for count_protocol in (COUNT_FORMAT, LEGACY_COUNT_FORMAT))
            or previous.get("prompts") != prompts
            or previous.get("draft_fingerprint") != fingerprint(previous.get("draft"))):
        raise ValueError("旧原意检查点的材料、协议、初稿或业务规则不一致")
    calls = previous.get("calls") or []
    if not calls or any(c.get("state") != "complete" or not c.get("usage_complete")
                        or c.get("actual_model") != config.LLM_POSTWRITE_MODEL for c in calls):
        raise ValueError("旧调用未完整完成或用量、模型不一致")
    raw_registry = previous.get("registry_raw", "")
    if hashlib.sha256(raw_registry.encode("utf-8")).hexdigest() != (previous.get("registry_reuse") or {}).get("source_response_sha256"):
        raise ValueError("旧登记响应指纹不一致")
    registry = validate_registry(parse_json(raw_registry), previous["draft"], packet, raw_registry=raw_registry,
        legacy_note_dispositions=(previous.get("registry") or {}).get("note_dispositions"))
    if registry != previous.get("registry") or not registry["complete"]:
        raise ValueError("登记结果不一致或未完成，禁止重新登记")
    steps = previous.get("steps") or {}
    if not steps or set(steps) != set(requests_by_stage) or any(not k.startswith("meaning:") for k in steps):
        raise ValueError("本入口只复用具有完整原请求的原意批次")
    state, reviewed, seen = deepcopy(previous), [], set()
    claims = {c["id"]: c for c in registry["claims"]}
    for stage, old_step in steps.items():
        request = requests_by_stage[stage]
        payload = json.loads(request[-1]["content"])
        ids = [c["id"] for c in payload["targets"]]
        if (len(set(ids)) != len(ids) or set(ids) & seen or any(i not in claims for i in ids)
                or stage != "meaning:" + fingerprint(ids)[:16]):
            raise ValueError("旧原意请求的目标编号不一致")
        expected = meaning_payload(previous["draft"], packet, [claims[i] for i in ids])
        legacy_request = request == messages(prompts["audit"], expected, LEGACY_SOURCE_UNIT_FORMAT)
        if not legacy_request and request != messages(prompts["audit"], expected):
            raise ValueError("旧原意请求与冻结材料不一致")
        if not current and not legacy_request:
            raise ValueError("旧检查点与原请求协议不一致")
        raw = old_step.get("raw")
        if not raw or raw != (previous.get("responses") or {}).get(stage) or sum(c.get("stage") == stage for c in calls) != 1:
            raise ValueError("旧原意响应与检查点或调用记录不一致")
        rebound = bind_meanings(parse_json(raw), expected)
        if not rebound["complete"]:
            missing_errors = [f"{cid}:观点未核验" for cid in rebound.get("missing", [])]
            if (not allow_partial or not current or not missing_errors
                    or sorted(rebound.get("errors", [])) != sorted(missing_errors)
                    or any(not c.get("complete") for c in rebound["checks"])):
                raise ValueError("旧原意响应存在实际缺项或无效判断，不能离线放行")
        if current and {**rebound, "raw": raw} != old_step:
            raise ValueError("已保存原意判断与原始响应不一致，禁止改判复用")
        state["steps"][stage] = {**rebound, "raw": raw}
        reviewed.append({"stage": stage, "target_ids": ids, "request_fingerprint": fingerprint(request),
                         "response_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                         "scope_notes": rebound["scope_notes"], "legacy_not_checked": rebound["legacy_not_checked"],
                         "missing": rebound["missing"]})
        seen.update(ids)
    state["identity"] = run_identity(frozen, prompts, instruction)
    state["meaning_reuse"] = {"source_identity": previous["identity"], "batches": reviewed,
                              "provenance": deepcopy(provenance or {})}
    state["stop_reason"] = "已有原意响应已离线复用，后续核验尚未完成"
    state["audit"] = audit_summary(state)
    return state


def pending_meaning_batches(state, claim_ids=None):
    """Repair omissions in saved batches first; never retry within the same run."""
    done = {c["id"] for step in state["steps"].values() for c in step.get("checks", []) if c.get("complete")}
    gaps = {cid for step in state["steps"].values() for cid in step.get("missing", [])} - done
    remaining = [c for c in state["registry"]["claims"]
                 if c["id"] not in done and (claim_ids is None or c["id"] in claim_ids)]
    repairs = [[c] for c in remaining if c["id"] in gaps]
    untouched = [c for c in remaining if c["id"] not in gaps]
    return repairs + [untouched[i:i + config.POSTWRITE_CLAIMS_PER_BATCH]
                      for i in range(0, len(untouched), config.POSTWRITE_CLAIMS_PER_BATCH)]


def _merge_quick_registry(state, registered, total_ids):
    registry = state["registry"]
    for field in ("claims", "tasks"):
        existing = {item["id"]: item for item in registry[field]}
        for item in registered[field]:
            existing.setdefault(item["id"], item)
        registry[field] = list(existing.values())
    for field in ("candidate_ids", "verification_notes", "registration_notes"):
        registry[field] = list(dict.fromkeys([*registry.get(field, []), *registered.get(field, [])]))
    registry["complete"] = set(registry["candidate_ids"]) == total_ids
    reuse_legacy_quick_checks(state)


_QUANTITY_BATCH_FORMAT = COUNT_FORMAT + (
    '\n多任务批次：每项只使用该task的allowed_refs。返回 {"tasks":[{"id":"T001","members":[...]}]}，每个任务一次。'
)
_QUANTITY_RESPONSE_ERROR = "任务返回缺失或JSON格式无效"
_QUANTITY_DUPLICATE_ERROR = "人数任务返回重复"
_QUANTITY_STOP_REASON = "人数批次返回不完整，停止后续调用并保留已完成项"
_QUANTITY_ERROR_LABELS = {
    _QUANTITY_RESPONSE_ERROR, _QUANTITY_DUPLICATE_ERROR, "未知或重复计数玩家", "计数判断缺失或无效",
    "计数来源错位", "主观计数缺少原意", "明确提及缺少直接来源", "未核验人数",
}


def _structural_member_errors(step):
    return [error for error in (step or {}).get("errors", []) if not error.endswith(":计数有歧义")]


def _quantity_batches(population, pending_counts):
    scopes = [(task, set(players), units) for task, players, units in pending_counts]
    size = config.POSTWRITE_PLAYERS_PER_BATCH
    batches = []
    for start in range(0, len(population), size):
        group = population[start:start + size]
        batch = []
        for task, player_set, units in scopes:
            players = [player for player in group if player in player_set]
            if players:
                key = "members:" + task["id"] + ":" + fingerprint(players)[:12]
                batch.append((key, task, players, units))
        if batch:
            batches.append(batch)
    return batches


def _record_quantity_answers(raw, todo, steps):
    try:
        answers = parse_json(raw).get("tasks")
    except ValueError:
        answers = None
    by_id, duplicates = {}, set()
    if isinstance(answers, list):
        for answer in answers:
            if not isinstance(answer, dict) or not isinstance(answer.get("id"), str):
                continue
            task_id = answer["id"]
            if task_id in by_id:
                duplicates.add(task_id)
            by_id[task_id] = answer
    for key, task, players, units in todo:
        task_id = task["id"]
        error = _QUANTITY_DUPLICATE_ERROR if task_id in duplicates else _QUANTITY_RESPONSE_ERROR
        if task_id in by_id and task_id not in duplicates:
            answer = by_id[task_id]
            if isinstance(answer.get("members"), list):
                try:
                    steps[key] = bind_members(answer, task, players, units)
                    continue
                except (AttributeError, TypeError):
                    # A malformed member or source affects only this task.
                    pass
        steps[key] = {"reviewed": False, "complete": False, "errors": [error]}


@model_operation(resume_from="previous", persist_result=True)
async def run_pipeline(frozen, *, prompts, instruction="", previous=None, collect=None,
                       on_progress=None, on_checkpoint=None, on_event=None, caller_options=None, stop_after=None,
                       audit_scope=None):
    if stop_after not in (None, "writer", "registry"):
        raise ValueError("不支持的阶段停止位置")
    if stop_after == "registry" and (not previous or not previous.get("draft")):
        raise ValueError("仅登记复测必须复用已有初稿")
    packet = validate_frozen(frozen)
    identity = run_identity(frozen, prompts, instruction)
    if previous and previous.get("identity") != identity and not any(
            previous.get("identity") == run_identity(frozen, prompts, instruction, source_protocol=source_protocol,
                                                     count_protocol=count_protocol)
            for source_protocol, count_protocol in (
                (SOURCE_UNIT_FORMAT, LEGACY_COUNT_FORMAT),
                (LEGACY_SOURCE_UNIT_FORMAT, COUNT_FORMAT),
                (LEGACY_SOURCE_UNIT_FORMAT, LEGACY_COUNT_FORMAT),
            )):
        raise ValueError("来源、规则或模型配置与原核验不同，不能混用检查点")
    state = deepcopy(previous or {"identity": identity, "draft": "", "registry": None, "steps": {}, "calls": []})
    state["identity"] = identity
    record_model_snapshot(state)
    state.pop("registration_only", None)
    state.pop("failure", None)
    state.pop("quantity_plan", None)
    state["stop_reason"] = ""
    state["prompts"] = deepcopy(prompts)
    state["instruction"] = instruction
    caller = BoundedCaller(collect=collect, ledger=state["calls"], on_event=on_event, **(caller_options or {}))
    previous_elapsed = (previous or {}).get("elapsed_seconds", caller.previous_seconds)
    caller.previous_seconds = previous_elapsed
    run_start_call_count = len(state["calls"])
    failed_tasks = set()
    if audit_scope is not None:
        caller.manual_deadline = caller.started + config.POSTWRITE_MANUAL_AUDIT_MAX_SECONDS
        state["last_scope"] = deepcopy(audit_scope)
        state["manual_audit"] = {"budget_seconds": config.POSTWRITE_MANUAL_AUDIT_MAX_SECONDS,
                                 "mode": audit_scope["mode"], "planned_calls": {}}
    async def checkpoint():
        state["elapsed_seconds"] = round(previous_elapsed + time.monotonic() - caller.started, 3)
        state["usage"] = caller.summary()
        run_calls = state["calls"][run_start_call_count:]
        repair_calls = sum(call["stage"].startswith("quantity:repair:") for call in run_calls)
        if state.get("quantity_plan"):
            state["quantity_plan"]["repair_calls"] = repair_calls
        if audit_scope is not None:
            state["manual_audit"].update(
                elapsed_seconds=round(time.monotonic() - caller.started, 3),
                logical_calls=len(run_calls),
                upstream_attempts=sum(event.get("status") == "started"
                                      for call in run_calls for event in call.get("events", [])),
                quantity_repair_calls=repair_calls,
                failed_count_tasks=len(failed_tasks),
                stop_reason=state["stop_reason"])
        if on_checkpoint:
            await on_checkpoint(deepcopy(state))
    async def progress(stage, message, **extra):
        if on_progress:
            await on_progress({"phase": "postwrite", "stage": stage.split(":")[0], "status": "running", "message": message, **extra})
    async def candidate_event(item):
        try:
            capacity = capacity_estimate_metadata(item.get("capacity_estimate"))
            if (item.get("status") == "started" and item.get("model_task_key") == "insight.writer"
                    and capacity and capacity["model"] == item.get("model")
                    and capacity != state.get("writer_capacity")):
                state["writer_capacity"] = capacity
                await checkpoint()
                await progress("writer_capacity", "已更新当前写作模型的容量预估，报告继续生成", status="completed",
                               writer_capacity=deepcopy(capacity))
        finally:
            if on_event:
                result = on_event(item)
                if hasattr(result, "__await__"):
                    await result
    caller.on_event = candidate_event
    async def invoke(stage, request, progress_message=None):
        await progress(stage, progress_message if progress_message is not None else {
            "writer": "正在依据研究目标撰写初稿",
            "registry": "正在整理报告中需要核对的内容",
        }.get(stage, "正在核对原意、引用和人数范围"))
        # Persist pending reservation before the network request as well as after it.
        task = asyncio.create_task(caller.call(stage, request))
        try:
            await asyncio.sleep(0)
            await checkpoint()
            answer = await task
            state.setdefault("responses", {})[stage] = answer
            return answer
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            await checkpoint()
    async def check_quantity(todo, progress_message, validation_errors=None):
        payload = {"tasks": [{"id": task["id"], "task": task, "players": players,
                              "allowed_refs": [unit["ref"] for unit in units]} for _, task, players, units in todo],
                   "source_units": list({unit["ref"]: unit for _, _, _, units in todo for unit in units}.values())}
        protocol = _QUANTITY_BATCH_FORMAT
        prefix = "quantity:"
        if validation_errors is not None:
            payload["validation_errors"] = validation_errors
            protocol += "\n这是一次定向修复。只输出本次tasks，按validation_errors重新核对，并完整返回每项任务的players。"
            prefix += "repair:"
        stage = prefix + fingerprint([key for key, _, _, _ in todo])[:12]
        raw = await invoke(stage, messages(prompts["audit"], payload, protocol), progress_message)
        _record_quantity_answers(raw, todo, state["steps"])
        await checkpoint()
    try:
        if not state["draft"]:
            writer_request = messages(prompts["writer"], {**packet, "instruction": instruction}, "")
            await progress("writer_capacity", "正在检查写作容量", writer_capacity={
                "status": "checking", "message": "容量检查：正在估算本次输入及输出预留…", "impact": ""})
            await asyncio.sleep(0)
            try:
                state["writer_capacity"] = estimate_writer_capacity(writer_request, model=caller.model,
                    output_tokens=caller.writer_output_tokens, estimate_input=estimate_tokens)
            except Exception:
                state["writer_capacity"] = unknown_capacity()
            await progress("writer_capacity", "容量预估已结束，报告继续生成", status="completed",
                           writer_capacity=deepcopy(state["writer_capacity"]))
            # Advisory only: every result uses the same complete, original A request.
            state["draft"] = await invoke("writer", writer_request)
            if not state["draft"].strip():
                raise ValueError("写作未返回初稿")
            state["draft_fingerprint"] = fingerprint(state["draft"])
            await checkpoint()
        elif state.get("draft_fingerprint") != fingerprint(state["draft"]):
            raise ValueError("初稿指纹不一致")
        comparison = state.get("comparison_validation") or {}
        if (comparison.get("status") not in {"passed", "needs_review", "not_applicable"}
                or comparison.get("draft_fingerprint") != state["draft_fingerprint"]
                or comparison.get("input_fingerprint") != fingerprint(frozen)):
            if stop_after == "writer":
                await progress("comparison", "正在由 Python 核对量表均值与排序")
            state["comparison_validation"] = check_comparisons(frozen, state["draft"])
            await checkpoint()
        if stop_after == "writer":
            state["selection_blocks"] = audit_body_index(state["draft"])
            state["audit_state"] = "not_started"
            state["usage_split"] = True
            await progress("comparison", "Python 自动量表比较校验已结束", status="completed")
            return state
        target_ids = None
        if audit_scope is not None:
            index = frozen_audit_body_index(state) if previous else audit_body_index(state["draft"])
            state["selection_blocks"] = index
            target_ids = validate_audit_selection(index, audit_scope)
            state["audit_state"] = "partial"
            if not state.get("registry") or "candidate_ids" not in state["registry"]:
                if state.get("registry"):
                    state["legacy_registry"] = deepcopy(state["registry"])
                state["registry"] = {"candidate_ids": [], "claims": [], "tasks": [], "complete": False}
            existing = set(state["registry"]["candidate_ids"])
            all_candidates = [
                {**sentence, "block_ids": [block["id"]]}
                for block in index for sentence in block["sentences"]
            ]
            selected_blocks = {candidate["block_ids"][0] for candidate in all_candidates if candidate["id"] in target_ids}
            pending = [candidate for candidate in all_candidates if candidate["id"] not in existing
                       and candidate["block_ids"][0] in selected_blocks]
            state["manual_audit"].update(candidate_count=len(all_candidates), selected_count=len(target_ids),
                                         registry_input_count=len(pending))
            state["manual_audit"]["planned_calls"]["registry"] = int(bool(pending))
            if pending:
                raw = await invoke("registry", messages(prompts["registry"], quick_registry_payload(pending, packet),
                                                        QUICK_REGISTRY_FORMAT))
                registered = validate_quick_registry(parse_json(raw), pending, state["draft"], packet)
                _merge_quick_registry(state, registered, {c["id"] for c in all_candidates})
            state["registry"]["complete"] = len(state["registry"]["candidate_ids"]) == len(all_candidates)
            state["manual_audit"]["registered_count"] = len(state["registry"]["claims"])
            await checkpoint()
        elif state.get("registry_reuse"):
            raw = state.get("registry_raw", "")
            if hashlib.sha256(raw.encode("utf-8")).hexdigest() != state["registry_reuse"]["source_response_sha256"]:
                raise ValueError("复用登记响应发生变化")
            state["registry"] = validate_registry(parse_json(raw), state["draft"], packet, raw_registry=raw,
                legacy_note_dispositions=(state.get("registry") or {}).get("note_dispositions"))
            if not state["registry"]["complete"]:
                raise ValueError("复用登记仍有缺项，保留结果，不自动重新登记")
        if audit_scope is None and (not state["registry"] or not state["registry"].get("complete")):
            raw = await invoke("registry", messages(prompts["registry"], registry_payload(state["draft"], packet), REGISTRY_FORMAT))
            state["registry_raw"] = raw
            state["registry"] = validate_registry(parse_json(raw), state["draft"], packet)
            await checkpoint()
        registry = state["registry"]
        if audit_scope is None and not registry["complete"]:
            raise ValueError("核对清单尚未整理完成，报告正文已保留")
        if stop_after == "registry":
            state["stop_reason"] = "登记阶段已完成，按复测范围停止；原意和人数尚未核验"
            return state
        # A resumed call checks only missing claims, never repeats successful ones.
        meaning_batches = pending_meaning_batches(state, target_ids)
        if audit_scope is not None:
            state["manual_audit"]["planned_calls"]["meaning"] = len(meaning_batches)
        for batch_idx, batch in enumerate(meaning_batches, 1):
            context = state["draft"] if target_ids is None else "\n\n".join(c["original"] for c in batch)
            payload = meaning_payload(context, packet, batch)
            key = "meaning:" + fingerprint([c["id"] for c in batch])[:16]
            message = (f"正在核对原意与引用（第 {batch_idx}/{len(meaning_batches)} 批）"
                       if len(meaning_batches) > 1 else None)
            raw = await invoke(key, messages(prompts["audit"], payload), message)
            state["steps"][key] = {**bind_meanings(parse_json(raw), payload), "raw": raw}
            await checkpoint()
            if not state["steps"][key]["complete"]:
                raise ValueError("原意批次返回不完整，停止后续调用并保留已完成项")
        pending_counts = []
        task_ids = None if target_ids is None else {tid for c in registry["claims"] if c["id"] in target_ids
                                                   for tid in c.get("count_task_ids", [])}
        for task in registry["tasks"]:
            key = "count:" + task["id"]
            if task_ids is not None:
                prior = state["steps"].get(key, {})
                if task["id"] not in task_ids or prior.get("reviewed", prior.get("complete")):
                    continue
            try:
                players, units = count_scope(task, packet)
            except ValueError as exc:
                state["steps"][key] = {"complete": False, "errors": [str(exc)]}
                continue
            if count_method(task) != "semantic":
                state["steps"][key] = deterministic_count(task, players, units, packet)
            else:
                pending_counts.append((task, players, units))
            await checkpoint()
        # Send each player block once for all applicable tasks. Each task still has
        # its own question scope and membership validation; no cross-task totals.
        population = sorted(packet["players"] if target_ids is not None and pending_counts else
                            {p for _, players, _ in pending_counts for p in players})
        batches = _quantity_batches(population, pending_counts)
        total_batches = len(batches)
        step_keys = {task["id"]: [] for task, _, _ in pending_counts}
        if batches:
            state["quantity_plan"] = {
                "batches": [{key: len(players) for key, _, players, _ in batch} for batch in batches],
                "repair_calls": 0,
            }
        if audit_scope is not None:
            state["manual_audit"]["planned_calls"].update(
                quantity_upper_bound=total_batches, quantity_repair_upper_bound=total_batches)
        for batch_idx, batch in enumerate(batches, 1):
            todo = []
            for key, task, players, units in batch:
                task_id = task["id"]
                step_keys[task_id].append(key)
                if task_id in failed_tasks:
                    continue
                player_set = set(players)
                scoped_units = [unit for unit in units if unit["player"] in player_set]
                existing = state["steps"].get(key)
                if existing is not None:
                    rebound = bind_members({"members": existing.get("members", [])}, task, players, scoped_units)
                    rebound["errors"] = list(dict.fromkeys(rebound["errors"] + _structural_member_errors(existing)))
                    rebound["reviewed"] = rebound["complete"] = not rebound["errors"]
                    state["steps"][key] = rebound
                if not state["steps"].get(key, {}).get("reviewed"):
                    todo.append((key, task, players, scoped_units))
            if not todo:
                continue
            await check_quantity(todo, f"正在核对人数统计（第 {batch_idx}/{total_batches} 批，本批 {len(todo)} 项任务）")
            failed_todo = [item for item in todo if not state["steps"][item[0]]["reviewed"]]
            if failed_todo:
                validation_errors = {
                    task["id"]: (_structural_member_errors(state["steps"][key]) or [_QUANTITY_RESPONSE_ERROR])[:20]
                    for key, task, _, _ in failed_todo
                }
                await check_quantity(
                    failed_todo, f"正在修复人数统计格式（第 {batch_idx}/{total_batches} 批，{len(failed_todo)} 项任务）",
                    validation_errors,
                )
                failed_tasks.update(task["id"] for key, task, _, _ in failed_todo if not state["steps"][key]["reviewed"])
        for task, players, _ in pending_counts:
            members, errors = [], []
            for key in step_keys[task["id"]]:
                step = state["steps"].get(key, {})
                members.extend(step.get("members", []))
                errors.extend(step.get("errors", []))
            result = aggregate_count(task, players, members)
            result["errors"] = errors
            result["reviewed"] = result["reviewed"] and not errors
            result["complete"] = result["complete"] and not errors
            if not result["reviewed"]:
                result["review_status"] = "unreviewed"
            state["steps"]["count:" + task["id"]] = result
            await checkpoint()
        if failed_tasks:
            state["stop_reason"] = _QUANTITY_STOP_REASON
        elif audit_scope is not None:
            pending = audit_summary(state)
            counts = {c["id"]: c for c in pending["counts"]}
            reviewed = {tid for tid, c in counts.items() if c.get("reviewed", c.get("complete"))}
            if target_ids.intersection(pending["missing_claims"]) or task_ids - reviewed:
                state["stop_reason"] = "本轮仍有未完成的结论或人数核验"
            else:
                state["audit_state"] = "complete" if pending["status"] == "complete" else "scoped_partial"
    except asyncio.CancelledError:
        state["stop_reason"] = "cancelled"
    except Exception as exc:
        # Never expose vendor error bodies or credentials in persistent UI data.
        failure = (state["calls"][-1].get("failure") if not isinstance(exc, BudgetStop) and state["calls"]
                   and state["calls"][-1].get("state") == "failed" else None)
        if failure:
            state["failure"] = deepcopy(failure)
            state["stop_reason"] = failure["message"]
        else:
            state["stop_reason"] = str(exc) if isinstance(exc, (ValueError, BudgetStop)) else type(exc).__name__
    finally:
        state["usage"] = caller.summary()
        state["audit"] = audit_summary(state)
        if stop_after == "registry":
            state["audit"]["status"] = "partial"
            state["registration_only"] = True
        await checkpoint()
    return state


def _quantity_progress(state, counts, reviewed_counts):
    task_ids = {count["id"] for count in counts}
    unreviewed_ids = {count["id"] for count in counts if not count.get("reviewed", count.get("complete"))}
    reviewed, reasons = {}, set()
    for key, step in state.get("steps", {}).items():
        if not key.startswith("members:"):
            continue
        task_id = key.split(":", 2)[1]
        if task_id not in task_ids:
            continue
        if step.get("reviewed", step.get("complete")):
            reviewed[key] = len(step.get("members") or [])
        elif task_id in unreviewed_ids:
            for error in _structural_member_errors(step):
                label = re.sub(r"^P[0-9]+:", "", error)
                if label in _QUANTITY_ERROR_LABELS:
                    reasons.add(label)
    progress = {
        "total_tasks": len(counts), "reviewed_tasks": reviewed_counts,
        "reviewed_step_units": len(reviewed), "reviewed_member_slots": sum(reviewed.values()),
        "failed_reasons": sorted(reasons),
    }
    plan = state.get("quantity_plan") or {}
    batches = plan.get("batches", [])
    if batches:
        # Scoped resumes can include only a subset of previously reviewed steps.
        progress.update(
            total_batches=len(batches),
            completed_batches=sum(reviewed.keys() >= batch.keys() for batch in batches),
            total_step_units=sum(len(batch) for batch in batches),
            total_member_slots=sum(sum(batch.values()) for batch in batches),
            planned_reviewed_member_slots=sum(reviewed.get(key, 0) for batch in batches for key in batch),
            repair_calls=plan["repair_calls"],
        )
    return progress


def audit_summary(state):
    registry = state.get("registry") or {}
    checks = {}
    for step in state.get("steps", {}).values():
        for c in step.get("checks", []):
            if c.get("complete") or c["id"] not in checks:
                checks[c["id"]] = deepcopy(c)
    quick = "audit_state" in state
    claims = registry.get("claims", [])
    if quick:
        checks = {c["id"]: checks[c["id"]] for c in claims if c["id"] in checks}
    missing = [c["id"] for c in claims if not checks.get(c["id"], {}).get("complete")]
    counts = [deepcopy(state.get("steps", {}).get("count:" + t["id"], {"id": t["id"], "complete": False})) for t in registry.get("tasks", [])]
    reviewed_counts = sum(bool(c.get("reviewed", c.get("complete", False))) for c in counts)
    ambiguous_counts = sum(c.get("review_status") == "ambiguous" for c in counts)
    complete = bool(registry.get("complete")) and not missing and reviewed_counts == len(counts)
    result = {"status": "complete" if complete else "partial", "checks": list(checks.values()), "counts": counts,
            "quantity_progress": _quantity_progress(state, counts, reviewed_counts),
            "counts_reviewed": reviewed_counts, "counts_exact": sum(bool(c.get("exact", c.get("complete", False))) for c in counts),
            "counts_ambiguous": ambiguous_counts, "counts_unreviewed": len(counts) - reviewed_counts,
            "uncertain_members": sum(len(c.get("uncertain_players", [])) for c in counts), "has_ambiguity": bool(ambiguous_counts),
            "registration_status": "complete" if registry.get("complete") else "incomplete",
            "verification_notes": deepcopy(registry.get("verification_notes", [])),
            "registration_notes": deepcopy(registry.get("registration_notes", [])),
            "legacy_not_checked": deepcopy(registry.get("legacy_not_checked", [])),
            "registered_claims": len(registry.get("claims", [])), "checked_claims": sum(c.get("complete", False) for c in checks.values()),
            "missing_claims": missing, "registration_errors": registry.get("errors", []),
            "stop_reason": state.get("stop_reason", ""), "usage": deepcopy(state.get("usage") or {}),
            **({"writer_capacity": deepcopy(state["writer_capacity"])} if state.get("writer_capacity") else {}),
            "notice": "仅核对来源、原意和人数范围；提示供人工审阅，不自动改写正文。"}
    if quick:
        audit_state = state["audit_state"]
        if state.get("stop_reason"):
            audit_state = "partial"
            result["status"] = "partial"
        if audit_state == "not_started":
            result["registration_status"] = "not_started"
        reviewed_ids = {c["id"] for c in counts if c.get("reviewed", c.get("complete"))}
        completed = [c["id"] for c in claims if checks.get(c["id"], {}).get("complete")
                     and set(c.get("count_task_ids", [])) <= reviewed_ids]
        result.update(audit_state=audit_state, selection_blocks=deepcopy(state["selection_blocks"]),
                      registered_candidate_ids=deepcopy(registry.get("candidate_ids", [])),
                      completed_claim_ids=completed, checked_claims=len(completed),
                      last_scope=deepcopy(state.get("last_scope")), usage_split=bool(state.get("usage_split")))
    return result
