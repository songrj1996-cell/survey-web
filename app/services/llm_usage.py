"""个人 LLM 任务用量记录、聚合与查询。"""
from __future__ import annotations

import hashlib
from copy import deepcopy
import math
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.security import _visible_to_owner, _owner_from_login
from app.services.report_runtime_logging import log_model_attempt, model_attempt_details
from app.storage.llm_usage import UsageStorageError, load_llm_usage, mutate_llm_usage
from app.storage.sessions import get_session


_ALLOWED_PERIODS = {"7d", "30d", "all"}
_ALLOWED_CATEGORIES = {"survey", "comment", "interview", "annotate", "other"}
_ALLOWED_STATUSES = {"running", "completed", "failed", "cancelled"}


class UsageUnavailableError(RuntimeError):
    """Usage could not be read; an empty/zero summary would be misleading."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().isoformat()


def _owner_id(login: dict | None) -> str:
    login = login or {}
    open_id = str(login.get("open_id") or "").strip()
    email = str(login.get("email") or "").strip().lower()
    identity = f"open_id:{open_id}" if open_id else (f"email:{email}" if email else "")
    if not identity:
        return ""
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _clean_text(value: Any, limit: int = 180) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def _token_value(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _append_unique(values: list[str], value: Any) -> None:
    cleaned = _clean_text(value, 100)
    if cleaned and cleaned not in values:
        values.append(cleaned)


def _session_title(login: dict | None, reference_id: str) -> str:
    if not reference_id:
        return ""
    try:
        session = get_session(reference_id)
    except Exception:
        return ""
    if not _visible_to_owner(session, login):
        return ""
    return _clean_text(
        session.get("comment_post_title")
        or session.get("title")
        or session.get("filename")
        or session.get("interview_research_focus")
    )


class LLMUsageRecorder:
    """聚合同一用户任务中的多轮、并发与重试 HTTP 尝试。"""

    def __init__(
        self,
        owner_id: str,
        *,
        category: str,
        action: str,
        title: str = "",
        reference_id: str = "",
        history_id: str = "",
    ) -> None:
        now = _iso_now()
        self.owner_id = owner_id
        self.record_id = uuid.uuid4().hex
        self._lock = threading.RLock()
        self._known_calls: set[str] = set()
        self._closed_calls: set[str] = set()
        self._finished = False
        self._model_setting_calls = {}
        self._model_log_state = {}
        self._record = {
            "id": self.record_id,
            "category": category if category in _ALLOWED_CATEGORIES else "other",
            "action": _clean_text(action) or "AI 任务",
            "title": _clean_text(title),
            "reference_id": _clean_text(reference_id, 100),
            "history_id": _clean_text(history_id, 100),
            "started_at": now,
            "updated_at": now,
            "completed_at": "",
            "status": "running",
            "models_used": [],
            "fallback_models_used": [],
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "call_count": 0,
            "usage_reported_call_count": 0,
            "usage_missing_call_count": 0,
            "model_settings_used": [],
        }
        self._insert()

    def _insert(self) -> None:
        snapshot = dict(self._record)

        def _mutate(owners: dict[str, list[dict]]) -> None:
            owners.setdefault(self.owner_id, []).append(snapshot)

        mutate_llm_usage(_mutate)

    def _persist(self) -> None:
        snapshot = dict(self._record)
        snapshot["models_used"] = list(self._record["models_used"])
        snapshot["fallback_models_used"] = list(
            self._record["fallback_models_used"]
        )
        snapshot["model_settings_used"] = deepcopy(self._record["model_settings_used"])

        def _mutate(owners: dict[str, list[dict]]) -> None:
            records = owners.setdefault(self.owner_id, [])
            for index, item in enumerate(records):
                if item.get("id") == self.record_id:
                    records[index] = snapshot
                    return
            records.append(snapshot)

        mutate_llm_usage(_mutate)

    async def on_attempt_event(self, event: dict[str, Any]) -> None:
        call_id = _clean_text(event.get("call_id"), 100) or uuid.uuid4().hex
        status = str(event.get("status") or "").strip().lower()
        with self._lock:
            if self._finished:
                return
            details = model_attempt_details(event)
            log_model_attempt(event, reference_id=self._record["reference_id"], state=self._model_log_state)
            self._remember_model_settings(call_id, status, event, details)
            if call_id not in self._known_calls:
                self._known_calls.add(call_id)
                self._record["call_count"] += 1
            _append_unique(self._record["models_used"], event.get("model"))
            _append_unique(
                self._record["models_used"], event.get("response_model")
            )
            if event.get("fallback") or details.get("fallback"):
                _append_unique(
                    self._record["fallback_models_used"],
                    event.get("response_model") or event.get("model"),
                )
            if status not in {"completed", "failed"}:
                self._record["updated_at"] = _iso_now()
                self._persist()
                return
            if call_id in self._closed_calls:
                return
            self._closed_calls.add(call_id)
            usage = event.get("usage")
            if isinstance(usage, dict):
                self._record["input_tokens"] += _token_value(
                    usage.get("input_tokens")
                )
                self._record["output_tokens"] += _token_value(
                    usage.get("output_tokens")
                )
                self._record["total_tokens"] += _token_value(
                    usage.get("total_tokens")
                )
                self._record["usage_reported_call_count"] += 1
            if not isinstance(usage, dict) or not event.get("usage_complete"):
                self._record["usage_missing_call_count"] += 1
            self._record["updated_at"] = _iso_now()
            self._persist()

    def _remember_model_settings(self, call_id, status, event, details):
        if not details:
            return
        if call_id not in self._model_setting_calls:
            fields = {k: details.get(k) for k in ("model_config_version", "model_task_key", "model",
                      "reasoning_effort", "max_output_tokens", "protocol", "fallback")}
            entry = next((item for item in self._record["model_settings_used"]
                          if all(item.get(k) == value for k, value in fields.items())), None)
            if entry is None:
                entry = {**fields, "response_models": [], "http_attempts": 0,
                         "completed_attempts": 0, "failed_attempts": 0, "elapsed_seconds": 0.0}
                self._record["model_settings_used"].append(entry)
            entry["http_attempts"] += 1
            self._model_setting_calls[call_id] = entry
        entry = self._model_setting_calls[call_id]
        _append_unique(entry["response_models"], details.get("response_model"))
        if status in {"completed", "failed"} and call_id not in self._closed_calls:
            entry["completed_attempts" if status == "completed" else "failed_attempts"] += 1
            elapsed = event.get("elapsed_seconds")
            if type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0:
                entry["elapsed_seconds"] = round(entry["elapsed_seconds"] + elapsed, 6)

    def finish(self, status: str) -> None:
        resolved = status if status in _ALLOWED_STATUSES else "failed"
        with self._lock:
            if self._finished:
                return
            self._finished = True
            now = _iso_now()
            self._record["status"] = resolved
            self._record["updated_at"] = now
            self._record["completed_at"] = now
            self._persist()


def start_llm_usage_task(
    login: dict | None,
    *,
    category: str,
    action: str,
    reference_id: str = "",
    title: str = "",
    history_id: str = "",
) -> LLMUsageRecorder | None:
    owner_id = _owner_id(login)
    if not owner_id:
        return None
    resolved_title = _clean_text(title) or _session_title(login, reference_id)
    return LLMUsageRecorder(
        owner_id,
        category=category,
        action=action,
        title=resolved_title,
        reference_id=reference_id,
        history_id=history_id,
    )


def sync_report_audit_usage(job: dict) -> bool:
    """Project a durable background job, never increment totals from callbacks.

    Writer attempts already belong to the original report request. Only C,
    A supplements and B are projected here. A revision guard and stable record
    ID survive retries/restarts; no current request/model context is inferred.
    """
    from app.schemas.report_audit import TARGET_PROTOCOLS
    login = job.get("owner_login") or {}
    owner_id = _owner_id(login)
    if not owner_id:
        return False
    identifier, revision = job.get("id"), job.get("revision")
    if (job.get("protocol") not in TARGET_PROTOCOLS or not isinstance(identifier, str)
            or not re.fullmatch(r"[a-f0-9]{32}", identifier)
            or type(revision) is not int or revision < 0
            or job.get("owner_key") != _owner_from_login(login)["owner_key"]):
        raise ValueError("后台用量任务身份、归属或修订无效")
    phases = {"registration", "supplement", "meaning", "scope"}
    attempts, observed_logical = {}, set()
    for row in job.get("ledger", []):
        if row.get("phase") not in phases:
            continue
        attempt, logical = row.get("attempt_id"), row.get("logical_id")
        if (not isinstance(attempt, str) or not attempt or attempt in attempts
                or not isinstance(logical, str) or not logical):
            raise ValueError("后台用量尝试缺失或重复，原个人用量保留")
        attempts[attempt] = row
        observed_logical.add(logical)
    unobserved = {call["logical_id"] for call in job.get("calls", [])
                  if call.get("phase") in phases and call.get("logical_id") not in observed_logical}
    if any(not isinstance(key, str) or not key for key in unobserved):
        raise ValueError("后台用量派发缺少稳定编号")
    if not attempts and not unobserved:
        return False
    state = job.get("state")
    status = ("completed" if state == "ended" else "cancelled" if state == "cancelled"
              else "running" if state in {"queued", "running", "waiting_retry", "registration_pending"} else "failed")
    locator = job.get("locator") or {}
    record = {"id": "report-audit:" + identifier, "category": "survey", "action": "报告后台核验",
        "title": "报告后台核验 · V" + _clean_text(locator.get("version"), 16),
        "reference_id": _clean_text(locator.get("history_id"), 100), "history_id": _clean_text(locator.get("history_id"), 100),
        "started_at": job.get("created_at", ""), "updated_at": job.get("updated_at", ""),
        "completed_at": (job.get("execution_ended_at") or job.get("updated_at", "")) if status != "running" else "",
        "status": status, "models_used": [], "fallback_models_used": [], "input_tokens": 0, "output_tokens": 0,
        "total_tokens": 0, "call_count": len(attempts) + len(unobserved), "usage_reported_call_count": 0,
        "usage_missing_call_count": len(unobserved), "model_settings_used": [],
        "_audit_job_id": identifier, "_audit_owner_key": job["owner_key"], "_audit_revision": revision,
        "_audit_attempt_ids": sorted(attempts), "_audit_unobserved_logical_ids": sorted(unobserved)}
    for row in attempts.values():
        usage = row.get("usage")
        if isinstance(usage, dict):
            record["usage_reported_call_count"] += 1
            for field in ("input_tokens", "output_tokens", "total_tokens"):
                if type(usage.get(field)) is int and usage[field] >= 0:
                    record[field] += usage[field]
        complete = (isinstance(usage, dict) and row.get("usage_complete") is True
                    and row.get("status") in {"completed", "failed"}
                    and all(type(usage.get(field)) is int and usage[field] >= 0
                            for field in ("input_tokens", "output_tokens", "total_tokens")))
        record["usage_missing_call_count"] += not complete
        route = (job.get("routes") or {}).get(row["phase"], {})
        details = model_attempt_details({"model": row.get("model") or route.get("model"),
            "response_model": row.get("response_model"), "protocol": row.get("protocol") or route.get("protocol"),
            "reasoning_effort": route.get("reasoning"), "max_output_tokens": route.get("output_tokens"),
            "model_config_version": route.get("model_config_version"), "model_task_key": route.get("model_task_key"),
            "fallback": row.get("attempt_kind") == "model_fallback"}, infer_snapshot=False)
        if not details:
            continue
        _append_unique(record["models_used"], details["model"])
        _append_unique(record["models_used"], details.get("response_model"))
        if details["fallback"]:
            _append_unique(record["fallback_models_used"], details.get("response_model") or details["model"])
        fields = {key: details.get(key) for key in ("model_config_version", "model_task_key", "model", "reasoning_effort",
                                                  "max_output_tokens", "protocol", "fallback")}
        fields["audit_stage"] = row["phase"]
        entry = next((item for item in record["model_settings_used"] if all(item.get(key) == value for key, value in fields.items())), None)
        if entry is None:
            entry = {**fields, "response_models": [], "http_attempts": 0, "completed_attempts": 0,
                     "failed_attempts": 0, "elapsed_seconds": 0.0}
            record["model_settings_used"].append(entry)
        entry["http_attempts"] += 1
        entry["completed_attempts"] += row.get("status") == "completed"
        entry["failed_attempts"] += row.get("status") in {"failed", "unknown"}
        _append_unique(entry["response_models"], details.get("response_model"))
        elapsed = row.get("elapsed_seconds")
        if type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0:
            entry["elapsed_seconds"] = round(entry["elapsed_seconds"] + elapsed, 6)

    def current(owners):
        for owner, rows in owners.items():
            if owner != owner_id and any(row.get("id") == record["id"] for row in rows):
                raise ValueError("后台用量任务归属不能迁移到其他用户")
        matches = [row for row in owners.get(owner_id, []) if row.get("id") == record["id"]]
        if len(matches) > 1:
            raise ValueError("后台个人用量记录重复，未覆盖原记录")
        previous = matches[0] if matches else None
        if previous:
            if (previous.get("_audit_job_id") != identifier or previous.get("_audit_owner_key") != job["owner_key"]
                    or type(previous.get("_audit_revision")) is not int):
                raise ValueError("个人用量记录缺少匹配的后台身份")
            if previous["_audit_revision"] >= revision:
                return previous, False
            if not set(previous.get("_audit_attempt_ids", [])).issubset(attempts):
                raise ValueError("新后台账本缺少已有尝试，未清零个人用量")
        return previous, True

    if not current(load_llm_usage())[1]:
        return False
    def upsert(owners):
        previous, allowed = current(owners)
        if not allowed:
            return
        rows = owners.setdefault(owner_id, [])
        if previous is None:
            rows.append(deepcopy(record))
        else:
            rows[rows.index(previous)] = deepcopy(record)
    mutate_llm_usage(upsert)
    return True


def _parse_timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _public_record(record: dict) -> dict:
    return {
        "id": _clean_text(record.get("id"), 100),
        "category": _clean_text(record.get("category"), 40) or "other",
        "action": _clean_text(record.get("action")) or "AI 任务",
        "title": _clean_text(record.get("title")),
        "reference_id": _clean_text(record.get("reference_id"), 100),
        "history_id": _clean_text(record.get("history_id"), 100),
        "started_at": str(record.get("started_at") or ""),
        "updated_at": str(record.get("updated_at") or ""),
        "completed_at": str(record.get("completed_at") or ""),
        "status": (
            record.get("status")
            if record.get("status") in _ALLOWED_STATUSES
            else "failed"
        ),
        "models_used": [
            _clean_text(model, 100) for model in record.get("models_used") or []
            if _clean_text(model, 100)
        ],
        "fallback_models_used": [
            _clean_text(model, 100)
            for model in record.get("fallback_models_used") or []
            if _clean_text(model, 100)
        ],
        "input_tokens": _token_value(record.get("input_tokens")),
        "output_tokens": _token_value(record.get("output_tokens")),
        "total_tokens": _token_value(record.get("total_tokens")),
        "call_count": _token_value(record.get("call_count")),
        "usage_reported_call_count": _token_value(
            record.get("usage_reported_call_count")
        ),
        "usage_missing_call_count": _token_value(
            record.get("usage_missing_call_count")
        ),
        "model_settings_used": _public_model_settings(record.get("model_settings_used")),
    }


def _public_model_settings(values):
    """Read legacy records without migrations and never expose extra persisted fields."""
    if not isinstance(values, list):
        return []
    result = []
    for value in values:
        details = model_attempt_details(value, infer_snapshot=False)
        if not details:
            continue
        aliases = value.get("response_models")
        aliases = aliases if isinstance(aliases, list) else []
        result.append({**details,
                       "response_models": [_clean_text(m, 100) for m in aliases
                                           if model_attempt_details({"model": m}, infer_snapshot=False)],
                       **{key: _token_value(value.get(key)) for key in (
                           "http_attempts", "completed_attempts", "failed_attempts")},
                       "elapsed_seconds": value.get("elapsed_seconds")
                       if type(value.get("elapsed_seconds")) in (int, float)
                       and math.isfinite(value["elapsed_seconds"]) and value["elapsed_seconds"] >= 0 else None})
    return result


def get_user_llm_usage(
    login: dict | None,
    *,
    period: str = "30d",
    category: str = "",
    status: str = "",
    offset: int = 0,
    limit: int = 20,
) -> dict:
    owner_id = _owner_id(login)
    if not owner_id:
        raise ValueError("请先登录飞书")
    selected_period = period if period in _ALLOWED_PERIODS else "30d"
    selected_category = category if category in _ALLOWED_CATEGORIES else ""
    selected_status = status if status in _ALLOWED_STATUSES else ""
    safe_offset = max(0, int(offset or 0))
    safe_limit = min(100, max(1, int(limit or 20)))

    try:
        owners = load_llm_usage()
    except UsageStorageError as exc:
        raise UsageUnavailableError("暂时无法读取用量记录，请稍后重试；这不代表没有用量") from exc
    records = [_public_record(item) for item in owners.get(owner_id, [])]
    cutoff = None
    if selected_period != "all":
        days = 7 if selected_period == "7d" else 30
        cutoff = _utc_now() - timedelta(days=days)
    period_records = [
        item for item in records
        if cutoff is None
        or ((_parse_timestamp(item.get("started_at")) or datetime.min.replace(
            tzinfo=timezone.utc
        )) >= cutoff)
    ]
    period_records.sort(
        key=lambda item: _parse_timestamp(item.get("started_at"))
        or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )

    summary = {
        "task_count": len(period_records),
        "input_tokens": sum(item["input_tokens"] for item in period_records),
        "output_tokens": sum(item["output_tokens"] for item in period_records),
        "total_tokens": sum(item["total_tokens"] for item in period_records),
        "call_count": sum(item["call_count"] for item in period_records),
        "usage_missing_call_count": sum(
            item["usage_missing_call_count"] for item in period_records
        ),
    }
    filtered = [
        item for item in period_records
        if (not selected_category or item["category"] == selected_category)
        and (not selected_status or item["status"] == selected_status)
    ]
    page = filtered[safe_offset:safe_offset + safe_limit]
    next_offset = safe_offset + len(page)
    return {
        "period": selected_period,
        "category": selected_category,
        "status": selected_status,
        "summary": summary,
        "records": page,
        "total_records": len(filtered),
        "next_offset": next_offset if next_offset < len(filtered) else None,
        "generated_at": _iso_now(),
    }
