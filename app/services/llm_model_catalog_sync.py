"""Catalog-only publication, metadata display and persistent automatic scheduling."""
import asyncio
from contextlib import asynccontextmanager, suppress
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import threading

from fastapi import HTTPException

from app.core import config
from app.core.llm_model_registry import active_model_configuration, check_configuration, fingerprint, task_catalog
from app.core.runtime_logging import runtime_log, bind_runtime_operator, reset_runtime_operator
from app.integrations.llm_model_catalog_client import CatalogClientError, capacity_values, fetch_catalog
from app.schemas.llm_model_catalog_sync import SyncDocument, SyncReport, SyncScheduleRequest, SyncedModel
from app.schemas.llm_model_settings import ModelConfiguration
from app.storage import llm_model_catalog_sync as storage
from app.storage import llm_model_settings as model_storage
from app.services import llm_model_settings as settings

_sync_lock = threading.Lock()
_write_failure = None
_worker_wakeup: asyncio.Event | None = None
_NOT_INITIALIZED = "尚未保存模型配置，自动同步已跳过；请管理员先手动同步一次"
_SYNC_UNREADABLE = "同步信息暂时无法读取，模型配置仍可使用"


def now():
    return datetime.now(timezone.utc)


async def _io(function, *args):
    # Do not release the sync mutex while a cancelled request still writes in a thread.
    pending = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        with suppress(Exception):
            await pending
        raise


def _date(value):
    try:
        result = datetime.fromisoformat(value)
        return result if result.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def effective_schedule(document) -> dict:
    schedule = document.get("schedule", {})
    enabled = schedule.get("enabled")
    interval = schedule.get("interval_hours")
    return {
        "enabled": config.LLM_MODEL_CATALOG_SYNC_ENABLED if enabled is None else enabled,
        "interval_hours": config.LLM_MODEL_CATALOG_SYNC_INTERVAL_HOURS if interval is None else interval,
        "source": "env" if enabled is None and interval is None else "ui",
    }


def next_attempt(document):
    attempted = _date(document.get("last_attempt_at"))
    if attempted is None:
        return None
    hours = 6 if document.get("last_status") == "failed" else effective_schedule(document)["interval_hours"]
    with suppress(OverflowError):
        return attempted + timedelta(hours=hours)
    return None


def _status_document():
    blocked_reason = ""
    try:
        document = storage.read_document()
    except storage.CatalogStorageError:
        document = SyncDocument().model_dump()
        document["last_error"] = _SYNC_UNREADABLE
        blocked_reason = "自动同步暂时停用，请联系管理员检查同步记录"
    failure = _write_failure
    if failure and failure[0] == config.LLM_MODEL_CATALOG_SYNC_FILE:
        document.update(failure[1])
    return document, blocked_reason


def _status_summary(document, blocked_reason):
    schedule = effective_schedule(document)
    due = next_attempt(document) if schedule["enabled"] and not blocked_reason else None
    return {
        **schedule,
        **{key: document[key] for key in ("last_attempt_at", "last_success_at", "last_status", "last_error")},
        "next_attempt_at": due.isoformat() if due else None,
        "auto_blocked_reason": blocked_reason,
    }


def catalog_sync_status_summary() -> dict:
    document, blocked_reason = _status_document()
    if not blocked_reason:
        try:
            saved = settings._validated_document(model_storage.read_document())
            if saved is None:
                blocked_reason = _NOT_INITIALIZED
        except model_storage.ModelSettingsStorageError:
            blocked_reason = "模型配置无法读取，自动同步已跳过"
    return _status_summary(document, blocked_reason)


def _wakeup_worker():
    wakeup = _worker_wakeup
    if wakeup is not None:
        wakeup.set()


async def update_sync_schedule(request: SyncScheduleRequest, actor_name: str) -> dict:
    def update(document):
        document["schedule"] = {
            **request.model_dump(),
            "updated_at": now().isoformat(timespec="seconds"),
            "updated_by": actor_name[:100],
        }
        return document
    try:
        await _io(storage.update_document, update)
    except asyncio.CancelledError:
        # A cancelled request may have finished the atomic write.
        _wakeup_worker()
        raise
    except storage.CatalogStorageError as exc:
        raise HTTPException(status_code=503, detail="自动同步设置保存失败，请重新加载核对；原设置未覆盖") from exc
    _wakeup_worker()
    return await _io(catalog_sync_status_summary)


def sync_view(configuration, version):
    document, blocked_reason = _status_document()
    if version == 0 and not blocked_reason:
        blocked_reason = _NOT_INITIALIZED
    definitions = {m["id"]: m for m in configuration["models"]}
    metadata = {}
    for identifier, entry in document["models"].items():
        interface = entry["interface"]
        values, _ = capacity_values(interface)
        definition = definitions.get(identifier, {})
        metadata[identifier] = {
            **values, "price": entry["manual_price"] if entry["manual_price"] is not None else interface["average_price"],
            "price_is_manual": entry["manual_price"] is not None,
            "manual_price": entry["manual_price"], "manual_price_note": entry["manual_price_note"],
            "health_status": interface["health"]["status"], "deprecated_at": interface["deprecated_at"],
            "missing_since": entry["missing_since"], "capabilities": interface["capabilities"],
            "interface_confirmed": bool(entry["last_seen_at"] and not entry["missing_since"]),
            "input_capabilities": interface["input_capabilities"],
            "differs": [key for key, value in values.items() if value is not None and definition.get(key) != value],
        }
    return {**_status_summary(document, blocked_reason), "last_report": document["last_report"], "models": metadata}


def _calculate(configuration, previous, interfaces, invalid, stamp):
    result = deepcopy(configuration)
    report = SyncReport().model_dump()
    report["invalid_records"] = deepcopy(invalid)
    entries = deepcopy(previous["models"])
    used = {c["model"] for task in result["tasks"].values() for c in [task["primary"], *task["fallbacks"]]}
    baseline_errors = set(check_configuration(configuration, configuration)["errors"])
    labels = {task["key"]: f"{task['business']} / {task['label']}" for task in task_catalog()}
    def record(key, item):
        limit = 200 if key in {"added", "missing_in_interface", "deprecated_in_use"} else 400
        if len(report[key]) < limit:
            report[key].append(item)
    for identifier, interface in interfaces.items():
        entry = entries.setdefault(identifier, SyncedModel(first_seen_at=stamp).model_dump())
        entry.update(interface=deepcopy(interface), last_seen_at=stamp, missing_since=None)
        if not entry["first_seen_at"]:
            entry["first_seen_at"] = stamp
        context = interface["context"]
        if context["max_tokens"] is not None and context["max_output_tokens"] is not None and context["max_tokens"] != context["max_output_tokens"]:
            record("max_tokens_mismatch", {"id": identifier, "max_tokens": context["max_tokens"], "max_output_tokens": context["max_output_tokens"]})
        if interface["deprecated_at"] and identifier in used:
            record("deprecated_in_use", {"id": identifier})
        values, anomaly = capacity_values(interface)
        if anomaly:
            record("invalid_records", {"id": identifier, "reason": anomaly})
        index = next((i for i, m in enumerate(result["models"]) if m["id"] == identifier), None)
        if index is None and len(result["models"]) >= 200:
            record("skipped_by_check", {"id": identifier, "reason": "目录已达 200 条上限，未新增"})
            continue
        old = result["models"][index] if index is not None else None
        candidate = deepcopy(old) if old else {"id": identifier, "name": identifier, "efforts": ["default"],
                                               "context_tokens": None, "max_output_tokens": None,
                                               "verified": False, "verification_note": "接口未提供容量信息"}
        applied = deepcopy(entry["applied"])
        changes, kept = [], []
        for key, value in values.items():
            if value is None:
                continue
            current = candidate[key]
            if current == value:
                applied[key] = value
            elif applied[key] is None or current is None or current == applied[key]:
                candidate[key] = value
                applied[key] = value
                changes.append({"id": identifier, "field": key, "old": current, "new": value})
            else:
                kept.append({"id": identifier, "field": key, "interface_value": value, "current_value": current})
        if not candidate["verified"] or not candidate["verification_note"].strip():
            missing = [label for field, label in (("max_input_tokens", "上下文"), ("max_output_tokens", "最大输出"))
                       if context[field] is None]
            note = f"来源：内部模型接口；同步于 {stamp[:10]}"
            if missing:
                note += "；接口未提供" + "/".join(missing)
            candidate.update(verified=True, verification_note=note)
        adjusted, original_tasks = [], {}
        # Clamp only an output limit actually applied from the interface, never a kept manual limit.
        if any(change["field"] == "max_output_tokens" for change in changes):
            limit = candidate["max_output_tokens"]
            for key, task in result["tasks"].items():
                for position, choice in enumerate([task["primary"], *task["fallbacks"]]):
                    if choice["model"] == identifier and choice["max_tokens"] > limit:
                        original_tasks.setdefault(key, deepcopy(task))
                        adjusted.append({"task_key": key, "task_label": labels.get(key, key), "model": identifier,
                                         "candidate": "主模型" if position == 0 else f"备用模型 {position}",
                                         "old_max_tokens": choice["max_tokens"], "new_max_tokens": limit})
                        choice["max_tokens"] = limit
        if index is None:
            result["models"].append(candidate)
        else:
            result["models"][index] = candidate
        errors = set(check_configuration(result, configuration)["errors"]) - baseline_errors
        if errors:
            for key, original in original_tasks.items():
                result["tasks"][key] = original
            if index is None:
                result["models"].pop()
            else:
                result["models"][index] = old
            record("skipped_by_check", {"id": identifier, "reason": ("；".join(sorted(errors)) + "；请先调整环节再手动同步")[:1000]})
        else:
            entry["applied"] = applied
            report["adjusted_tasks"].extend(adjusted)
            if index is None:
                record("added", {"id": identifier})
            else:
                for change in changes:
                    record("updated", change)
        for item in kept:
            record("kept_manual", item)
    # Retain catalog-only and previously seen models without deleting either.
    for identifier in {m["id"] for m in result["models"]} | set(entries):
        if identifier not in interfaces:
            entry = entries.setdefault(identifier, SyncedModel().model_dump())
            entry["missing_since"] = entry["missing_since"] or stamp
            record("missing_in_interface", {"id": identifier})
    report["finished_at"] = stamp
    # Validate without changing the persisted configuration shape.
    ModelConfiguration.model_validate(result)
    return result, entries, report


async def _record_failure(failure):
    global _write_failure
    def failed(document):
        document.update(failure)
        return document
    try:
        await _io(storage.update_document, failed)
    except storage.CatalogStorageError:
        _write_failure = (config.LLM_MODEL_CATALOG_SYNC_FILE, failure)


async def synchronize_catalog(actor_name="管理员", trigger="manual"):
    global _write_failure
    if not _sync_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="模型目录正在同步，请稍后重试")
    operator = bind_runtime_operator(actor_name)
    stamp = now().isoformat(timespec="seconds")
    report = None
    try:
        previous = await _io(storage.read_document)
        _, baseline, _, expected_revision = settings._state(await _io(model_storage.read_document))
        baseline = active_model_configuration(baseline)
        def started(document):
            document.update(last_attempt_at=stamp, last_trigger=trigger)
            return document
        await _io(storage.update_document, started)
        interfaces, invalid = await fetch_catalog()
        def publish(raw):
            nonlocal report, entries
            document, configuration, version, revision = settings._state(raw)
            settings._require_revision(revision, expected_revision)
            configuration = active_model_configuration(configuration)
            changed, entries, report = _calculate(configuration, previous, interfaces, invalid, stamp)
            if fingerprint(changed) == fingerprint(configuration):
                return document
            if not check_configuration(changed, configuration)["valid"]:
                raise HTTPException(status_code=422, detail="现有配置仍有检查错误，未发布同步版本")
            entry = {"version": version + 1, "configuration": changed, "created_at": stamp,
                     "actor_name": str(actor_name)[:100], "restored_from": None,
                     "note": f"同步：更新 {len(report['updated'])} 项，新增 {len(report['added'])} 项，保留手动值 {len(report['kept_manual'])} 项，调整环节输出长度 {len(report['adjusted_tasks'])} 项"}
            history = [document["current"], *document["history"]] if document else []
            return {"schema_version": 1, "current": entry, "history": history[:config.LLM_MODEL_SETTINGS_HISTORY_LIMIT - 1]}
        entries = {}
        saved = await _io(model_storage.update_document, publish)
        _, published, _, _ = settings._state(saved)
        status = "no_change" if fingerprint(active_model_configuration(published)) == fingerprint(baseline) else "success"
        finished = now().isoformat(timespec="seconds")
        report["finished_at"] = finished
        def completed(document):
            # Price edits during the network request must survive the metadata commit.
            for identifier, entry in entries.items():
                latest = document["models"].get(identifier)
                if latest:
                    entry["manual_price"] = latest["manual_price"]
                    entry["manual_price_note"] = latest["manual_price_note"]
            document.update(source_url=config.LLM_MODEL_CATALOG_SYNC_URL, models=entries, last_report=report,
                            last_status=status, last_success_at=finished, last_error="")
            return document
        await _io(storage.update_document, completed)
        _write_failure = None
        runtime_log("模型目录同步", "success", f"{actor_name}：同步完成；更新 {len(report['updated'])} 项，新增 {len(report['added'])} 项，保留手动值 {len(report['kept_manual'])} 项，调整环节输出长度 {len(report['adjusted_tasks'])} 项")
        return {"report": report, **await settings.get_model_settings()}
    except asyncio.CancelledError:
        await _record_failure({"last_status": "failed", "last_error": "同步被中断，请重新加载核对后重试",
                               "last_attempt_at": stamp, "last_trigger": trigger})
        runtime_log("模型目录同步", "warning", "同步被中断；已保留目录版本，下次同步会重新核对")
        raise
    except (CatalogClientError, storage.CatalogStorageError, model_storage.ModelSettingsStorageError, HTTPException) as exc:
        error = str(exc) if isinstance(exc, CatalogClientError) else "模型目录同步未完成，请重新加载核对后重试"
        failure = {"last_status": "failed", "last_error": error[:1000], "last_attempt_at": stamp, "last_trigger": trigger}
        await _record_failure(failure)
        runtime_log("模型目录同步", "error", f"{actor_name}：{error}")
        if isinstance(exc, HTTPException) and exc.status_code == 409:
            raise
        raise HTTPException(status_code=502, detail=error) from exc
    finally:
        _sync_lock.release()
        reset_runtime_operator(operator)


async def update_manual_price(model_id, request):
    state = await settings.get_model_settings()
    if model_id not in {m["id"] for m in state["configuration"]["models"]}:
        raise HTTPException(status_code=404, detail="模型目录中没有该模型")
    def update(document):
        entry = document["models"].setdefault(model_id, SyncedModel().model_dump())
        entry.update(manual_price=request.manual_price, manual_price_note=request.note)
        return document
    try:
        await _io(storage.update_document, update)
    except storage.CatalogStorageError as exc:
        raise HTTPException(status_code=503, detail="价格保存失败，原信息未覆盖") from exc
    return await settings.get_model_settings()


async def _worker(stop, wakeup):
    while not stop.is_set():
        # Clear before reading so a save during this iteration interrupts the next wait.
        wakeup.clear()
        delay = 3600
        try:
            document = await _io(storage.read_document)
            if effective_schedule(document)["enabled"]:
                saved = settings._validated_document(await _io(model_storage.read_document))
                if saved is None:
                    runtime_log("模型目录同步", "info", _NOT_INITIALIZED)
                elif not wakeup.is_set():
                    due = next_attempt(document)
                    current = now()
                    if due is None or current >= due:
                        # Keep the stored trigger value readable by older versions.
                        await synchronize_catalog("系统自动同步", "weekly")
                    else:
                        delay = min(delay, (due - current).total_seconds())
        except Exception:
            runtime_log("模型目录同步", "warning", "自动同步本轮未完成，将根据持久化时间重试")
        if not stop.is_set():
            with suppress(TimeoutError):
                await asyncio.wait_for(wakeup.wait(), timeout=delay)


@asynccontextmanager
async def catalog_sync_lifespan(app):
    global _worker_wakeup
    stop = asyncio.Event()
    wakeup = asyncio.Event()
    _worker_wakeup = wakeup
    task = asyncio.create_task(_worker(stop, wakeup), name="model-catalog-sync")
    try:
        yield
    finally:
        if _worker_wakeup is wakeup:
            _worker_wakeup = None
        stop.set()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
