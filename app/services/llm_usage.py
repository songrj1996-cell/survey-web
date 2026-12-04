"""个人 LLM 任务用量记录、聚合与查询。"""
from __future__ import annotations

import csv
import hashlib
import io
import math
import re
from collections import defaultdict
from copy import deepcopy
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core import config
from app.core.llm_model_registry import task_catalog
from app.core.security import _visible_to_owner
from app.services import llm_cost
from app.services.llm_model_catalog_sync import catalog_sync_status_summary
from app.services.report_runtime_logging import log_model_attempt, model_attempt_details
from app.storage.llm_usage import UsageStorageError, load_llm_usage, mutate_llm_usage
from app.storage.sessions import get_session


_ALLOWED_PERIODS = {"7d", "30d", "all"}
_ALLOWED_CATEGORIES = {"survey", "comment", "interview", "annotate", "other"}
_ALLOWED_STATUSES = {"running", "completed", "failed", "cancelled"}
_MODEL_TASK_LABELS = {task["key"]: task["label"] for task in task_catalog()}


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
        self._open_cost_attempts = {}
        self._cost_usage = {}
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
            "model_usage_breakdown": [],
            "cost_summary": llm_cost.cost_summary([]),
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
                if call_id not in self._closed_calls:
                    self._open_cost_attempts[call_id] = (event, details)
                self._record["cost_summary"] = {**self._record["cost_summary"], "cost_incomplete": True}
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
            incomplete = not isinstance(usage, dict) or not event.get("usage_complete")
            if incomplete:
                self._record["usage_missing_call_count"] += 1
            started, started_details = self._open_cost_attempts.pop(call_id, ({}, {}))
            self._remember_cost_attempt({**started, **event}, {**started_details, **details},
                                        usage if isinstance(usage, dict) else None, incomplete)
            self._refresh_cost()
            self._record["updated_at"] = _iso_now()
            self._persist()

    def _remember_cost_attempt(self, event, details, usage, incomplete):
        model = _clean_text(event.get("model") or event.get("requested_model"), 100)
        alias = _clean_text(event.get("response_model"), 100)
        task_key = _clean_text(event.get("model_task_key") or details.get("model_task_key"), 100)
        fallback = bool(event.get("fallback") or details.get("fallback"))
        llm_cost.add_attempt_usage(self._cost_usage, (model or alias, task_key, fallback, alias),
                                   model=model or alias, response_model=alias, usage=usage, incomplete=incomplete,
                                   model_task_key=task_key, fallback=fallback)

    def _refresh_cost(self):
        prices = llm_cost.catalog_prices() if self._cost_usage else {}
        rows = llm_cost.price_attempt_groups(self._cost_usage.values(), prices, task=True)
        self._record["model_usage_breakdown"] = list(rows.values())
        self._record["cost_summary"] = llm_cost.cost_summary(
            rows.values(), extra_incomplete=bool(self._open_cost_attempts),
        )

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

            if event.get("error_category") == "rate_limited" or event.get("rate_limit_wait_seconds"):
                diagnostic = {
                    "http_status": event.get("http_status"),
                    "error_category": "rate_limited" if event.get("error_category") == "rate_limited" else None,
                    "attempt_kind": event.get("attempt_kind") if event.get("attempt_kind") in (
                        "initial", "retry", "model_fallback", "protocol_fallback", "usage_compatibility",
                    ) else None,
                }
                status_code = diagnostic["http_status"]
                if type(status_code) is not int or not 100 <= status_code <= 599:
                    diagnostic["http_status"] = None
                for key in ("elapsed_seconds", "retry_after_seconds", "rate_limit_cooldown_seconds", "rate_limit_wait_seconds"):
                    value = event.get(key)
                    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                        diagnostic[key] = value
                diagnostic["rate_limit_waited"] = bool(diagnostic.get("rate_limit_wait_seconds", 0))
                entry.setdefault("rate_limit_attempts", []).append(diagnostic)

    def finish(self, status: str) -> None:
        resolved = status if status in _ALLOWED_STATUSES else "failed"
        with self._lock:
            if self._finished:
                return
            self._finished = True
            for event, details in self._open_cost_attempts.values():
                self._remember_cost_attempt(event, details, None, True)
                self._record["usage_missing_call_count"] += 1
            self._open_cost_attempts.clear()
            self._refresh_cost()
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


def _public_record(record: dict, prices: dict | None = None) -> dict:
    breakdown, cost = llm_cost.record_cost(record, llm_cost.catalog_prices() if prices is None else prices)
    return {
        "model_usage_breakdown": [
            {**row, "model_task_label": _MODEL_TASK_LABELS.get(_clean_text(row.get("model_task_key"), 100), "")}
            for row in breakdown if isinstance(row, dict)
        ],
        "cost_summary": cost,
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
    group_by: str = "task",
) -> dict:
    owner_id = _owner_id(login)
    if not owner_id:
        raise ValueError("请先登录飞书")
    selected_period = period if period in _ALLOWED_PERIODS else "30d"
    selected_category = category if category in _ALLOWED_CATEGORIES else ""
    selected_status = status if status in _ALLOWED_STATUSES else ""
    safe_offset = max(0, int(offset or 0))
    safe_limit = min(100, max(1, int(limit or 20)))

    prices = llm_cost.catalog_prices()
    records = _owners().get(owner_id, [])
    cutoff = _usage_cutoff(selected_period)
    period_records = [_public_record(item, prices) for item in records if _within_period(item, cutoff)]
    period_records.sort(
        key=lambda item: _parse_timestamp(item.get("started_at"))
        or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )

    summary = {
        **_aggregate_cost(period_records),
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
    by_report = group_by == "report"
    items = _report_groups(records, filtered) if by_report else filtered
    page = items[safe_offset:safe_offset + safe_limit]
    next_offset = safe_offset + len(page)
    return {
        "period": selected_period,
        "category": selected_category,
        "status": selected_status,
        "summary": summary,
        "records": [] if by_report else page,
        "total_records": len(filtered),
        "next_offset": next_offset if next_offset < len(items) else None,
        **({"report_groups": page} if by_report else {}),
        "generated_at": _iso_now(),
    }


_REPORT_ACTIONS = {
    "题型识别": "prep", "方案规划": "prep", "方案调整": "prep",
    "报告生成": "generation", "重新生成报告": "generation", "继续核验": "audit",
    "后台生成报告": "generation", "后台局部重做报告": "generation",
    "报告追问": "qa", "历史报告追问": "qa", "证据翻译": "translate",
}
_PUBLIC_ACTIONS = {
    "survey": set(_REPORT_ACTIONS),
    "comment": {"评论分析"},
    "annotate": {"上传翻译与识别", "AI 作答识别", "回答质量识别", "上传列名翻译",
                 "质量标注后台任务", "识别任务公告"},
    "interview": {"访谈报告生成", "访谈报告修订", "访谈报告批量修订", "V2 玩家档案生成",
                  "V2 跨玩家分析", "V2 访谈报告生成", "V2 报告单章节重生成",
                  "V2 单玩家档案重跑", "V2 单模块分析重跑", "V2 报告章节重审"},
    "other": {"API Key 连接验证", "AI 任务"},
}
_PUBLIC_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")


def _owners() -> dict:
    try:
        return load_llm_usage()
    except UsageStorageError as exc:
        raise UsageUnavailableError("暂时无法读取用量记录，请稍后重试；这不代表没有用量") from exc


def _usage_cutoff(period: str) -> datetime | None:
    return None if period == "all" else _utc_now() - timedelta(days=7 if period == "7d" else 30)


def _within_period(record: dict, cutoff: datetime | None) -> bool:
    if cutoff is None:
        return True
    started = _parse_timestamp(record.get("started_at"))
    return started is not None and started >= cutoff


def _aggregate_cost(records: list) -> dict:
    costs = [record["cost_summary"] for record in records]
    priced = sum(cost.get("estimated_cost_usd") is not None for cost in costs)
    total = llm_cost.sum_costs(cost.get("estimated_cost_usd") for cost in costs)
    return {
        "currency": "USD",
        "estimated_cost_usd": total if records else 0.0,
        "cost_incomplete": any(cost.get("cost_incomplete") for cost in costs)
        or any(record.get("status") == "running" for record in records),
        "has_legacy_estimates": any(cost.get("cost_status") == "legacy_single" for cost in costs),
        "task_count": len(records),
        "priced_task_count": priced,
        "unpriced_task_count": len(records) - priced,
    }


def _report_aliases(records: list) -> dict:
    aliases = defaultdict(set)
    for record in records:
        reference, history = record.get("reference_id"), record.get("history_id")
        if reference and history and reference != history:
            aliases[(record.get("category"), reference)].add(history)
    return aliases


def _canonical_history(record: dict, aliases: dict) -> str:
    reference, history = record.get("reference_id") or "", record.get("history_id") or ""
    if history and history != reference:
        return history
    known = aliases.get((record.get("category"), reference), set())
    return next(iter(known)) if len(known) == 1 else history


def _report_groups(all_records: list, filtered: list) -> list:
    aliases = _report_aliases(all_records)
    groups = {}
    for record in filtered:
        category, reference = record["category"], record["reference_id"]
        history = _canonical_history(record, aliases)
        key = (category, history or reference or record["id"])
        group = groups.setdefault(key, {"title": "", "category": category, "history_id": history, "records": []})
        group["records"].append(record)
        group["title"] = group["title"] or record["title"]
    return [{**group, **_aggregate_cost(group["records"])} for group in groups.values()]


def get_report_related_usage_summary(login: dict | None, *, session_id="", history_id="") -> dict:
    owner = _owner_id(login)
    owner_records = _owners().get(owner, [])
    aliases = _report_aliases(owner_records)
    related = []
    target_id = history_id or session_id
    if not history_id:
        known = aliases.get(("survey", session_id), set())
        if len(known) == 1:
            target_id = next(iter(known))
    prices = llm_cost.catalog_prices()
    for item in owner_records:
        if item.get("category") != "survey" or item.get("action") not in _REPORT_ACTIONS:
            continue
        item_id = _canonical_history(item, aliases) or item.get("reference_id")
        if target_id and item_id == target_id:
            related.append(_public_record(item, prices))
    buckets = {key: [] for key in ("prep", "generation", "audit", "qa", "translate")}
    for record in related:
        buckets[_REPORT_ACTIONS[record["action"]]].append(record)
    return {**_aggregate_cost(related), "buckets": {key: _aggregate_cost(items) for key, items in buckets.items()}}


def _budget_samples(records: list) -> list:
    return [cost["estimated_cost_usd"] for item in records
            if item["status"] == "completed" and (cost := item["cost_summary"]).get("cost_status") == "estimated"
            and not cost.get("cost_incomplete") and cost.get("estimated_cost_usd") is not None]


def get_admin_llm_cost_overview(*, period="30d", category="") -> dict:
    cutoff = _usage_cutoff(period)
    prices = llm_cost.catalog_prices()
    active_users = 0
    actions = defaultdict(list)
    models = defaultdict(list)
    records = []
    for owner_records in _owners().values():
        active = False
        for item in owner_records:
            if not _within_period(item, cutoff) or (category and item.get("category") != category):
                continue
            active = True
            record = _public_record(item, prices)
            records.append(record)
            business = record["category"] if record["category"] in _ALLOWED_CATEGORIES else "other"
            action = record["action"] if record["action"] in _PUBLIC_ACTIONS[business] else "其他 AI 任务"
            actions[business, action].append(record)
            for row in record["model_usage_breakdown"]:
                model = row.get("model") or ""
                name = model if isinstance(model, str) and _PUBLIC_MODEL_ID.fullmatch(model) else "未知模型"
                models[name].append(row)
        active_users += int(active)
    by_action = []
    for (business, action), items in sorted(actions.items()):
        samples = _budget_samples(items)
        totals = _aggregate_cost(items)
        by_action.append({
            "category": business, "action": action, "count": len(items), "complete_count": len(samples),
            "total_cost_usd": totals["estimated_cost_usd"],
            "cost_incomplete": totals["cost_incomplete"],
            "has_legacy_estimates": totals["has_legacy_estimates"],
            **llm_cost.cost_distribution(samples),
        })
    by_model = []
    for model, rows in models.items():
        price, _ = prices.get(model, (None, None))
        by_model.append({
            "model": model, "current_unit_price_usd": price,
            "price_unit_tokens": config.LLM_PRICE_UNIT_TOKENS,
            "total_tokens": sum(_token_value(row.get("total_tokens")) for row in rows),
            "total_cost_usd": llm_cost.sum_costs(row.get("estimated_cost_usd") for row in rows),
        })
    model_total = llm_cost.sum_costs(row["total_cost_usd"] for row in by_model)
    for row in by_model:
        amount = row["total_cost_usd"]
        row["share_pct"] = round(100 * amount / model_total, 2) if amount is not None and model_total else None
    by_model.sort(key=lambda row: (-(row["total_cost_usd"] or 0), row["model"]))
    totals = _aggregate_cost(records)
    samples = _budget_samples(records)
    return {
        "period": period, "category": category,
        "catalog_sync": catalog_sync_status_summary(),
        "summary": {
            "currency": "USD", "total_cost_usd": totals["estimated_cost_usd"],
            "cost_incomplete": totals["cost_incomplete"],
            "has_legacy_estimates": totals["has_legacy_estimates"],
            "total_tasks": len(records), "complete_priced_tasks": len(samples),
            "avg_cost_per_task_usd": llm_cost.cost_distribution(samples)["avg_usd"],
            "active_user_count": active_users,
        },
        "by_action": by_action, "by_model": by_model,
    }


def _csv_cell(value):
    if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export_admin_llm_cost_csv(*, period="30d", category="") -> str:
    fields = ("category", "action", "count", "complete_count", "total_cost_usd",
              "avg_usd", "p50_usd", "p90_usd", "max_usd", "cost_incomplete", "has_legacy_estimates")
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow(fields)
    for row in get_admin_llm_cost_overview(period=period, category=category)["by_action"]:
        writer.writerow(_csv_cell(row[key]) for key in fields)
    return output.getvalue()
