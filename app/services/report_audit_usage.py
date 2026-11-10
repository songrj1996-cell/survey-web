"""One immutable identifier per actual attempt; summaries preserve unknown usage."""
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone, timedelta


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def display_time(value):
    return datetime.fromisoformat(value).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S UTC+08:00")


def elapsed_between(start, end):
    try:
        first, last = datetime.fromisoformat(start), datetime.fromisoformat(end)
        if first.tzinfo is None or last.tzinfo is None or last < first:
            return None
        return round((last - first).total_seconds(), 3)
    except (ValueError, TypeError):
        return None


def record_event(ledger, phase, parent_ids, event, *, logical_id):
    identifier = event.get("call_id")
    if not isinstance(identifier, str) or not identifier:
        raise ValueError("模型尝试缺少真实请求编号")
    row = next((item for item in ledger if item["attempt_id"] == identifier), None)
    if row is None:
        row = {"attempt_id": identifier, "logical_id": logical_id, "phase": phase,
               "parent_ids": list(parent_ids), "started_at": event.get("started_at") or now(),
               "status": "started", "usage": None, "usage_complete": False}
        ledger.append(row)
    elif row["logical_id"] != logical_id or row["phase"] != phase:
        raise ValueError("真实请求编号被不同逻辑调用重复使用")
    if row["status"] in {"completed", "failed", "unknown"}:
        return
    for field in ("status", "model", "protocol", "http_status", "finish_reason", "error_category",
                  "retry_after_seconds", "upstream_error_code", "completed_at", "elapsed_seconds",
                  "usage", "usage_complete", "attempt_kind", "response_model"):
        if field in event:
            row[field] = deepcopy(event[field])


def summary(ledger, calls=None):
    phases = defaultdict(lambda: {"attempts": 0, "failed": 0, "unknown_usage_requests": 0, "running_requests": 0,
                                 "known_input_tokens": 0, "known_output_tokens": 0,
                                 "known_total_tokens": 0, "active_seconds": 0.0, "unknown_timing_requests": 0,
                                 "unobserved_dispatches": 0, "known_optional_tokens": {},
                                 "queue_wait_seconds": 0.0, "unknown_queue_requests": 0})
    windows = defaultdict(list)
    seen = set()
    for row in ledger:
        if row["attempt_id"] in seen:
            raise ValueError("尝试账本重复，不能汇总")
        seen.add(row["attempt_id"])
        phase = phases[row["phase"]]
        start, end = row.get("started_at"), row.get("completed_at")
        windows[row["phase"]].append((datetime.fromisoformat(start), datetime.fromisoformat(end))
                                     if elapsed_between(start, end) is not None else None)
        phase["attempts"] += 1
        phase["failed"] += row["status"] in {"failed", "unknown"}
        phase["running_requests"] += row["status"] == "started"
        usage = row.get("usage") or {}
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            value = usage.get(key)
            if type(value) is int and value >= 0:
                phase["known_" + key] += value
        if not row.get("usage_complete"):
            phase["unknown_usage_requests"] += 1
        elapsed = row.get("elapsed_seconds")
        if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) and elapsed >= 0:
            phase["active_seconds"] += elapsed
        else:
            phase["unknown_timing_requests"] += 1
        for key in ("cache_read_input_tokens", "cache_creation_input_tokens", "cached_input_tokens", "reasoning_tokens"):
            count = usage.get(key)
            if type(count) is int and count >= 0:
                phase["known_optional_tokens"][key] = phase["known_optional_tokens"].get(key, 0) + count
    observed = {row["logical_id"] for row in ledger}
    unobserved = [call for call in calls or [] if call["logical_id"] not in observed]
    for call in unobserved:
        phase = phases[call["phase"]]
        phase["unobserved_dispatches"] += 1
        phase["unknown_usage_requests"] += 1
        phase["unknown_timing_requests"] += 1
        windows[call["phase"]].append(None)
    for call in calls or []:
        phase = phases[call["phase"]]
        wait = call.get("queue_wait_seconds")
        if isinstance(wait, (int, float)) and not isinstance(wait, bool) and wait >= 0:
            phase["queue_wait_seconds"] += wait
        else:
            phase["unknown_queue_requests"] += 1
    for name, phase in phases.items():
        phase["usage_complete"] = phase["unknown_usage_requests"] == 0
        phase["active_seconds"] = round(phase["active_seconds"], 3)
        phase["queue_wait_seconds"] = round(phase["queue_wait_seconds"], 3)
        bounds = windows[name]
        phase["wall_seconds"] = (elapsed_between(min(row[0] for row in bounds).isoformat(), max(row[1] for row in bounds).isoformat())
                                 if bounds and all(bounds) else None)
    return {"phases": dict(phases), "actual_attempts": len(seen), "unobserved_dispatches": len(unobserved),
            "unknown_usage_requests": sum(p["unknown_usage_requests"] for p in phases.values()),
            "known_total_tokens": sum(p["known_total_tokens"] for p in phases.values())}
