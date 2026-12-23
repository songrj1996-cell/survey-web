"""Pure business rules for report snapshots stored on sessions or history entries."""

from copy import deepcopy
import re

from app.services import llm_cost
from app.services.llm_model_settings import record_model_snapshot
from app.core.config import MAX_REPORT_VERSIONS
from app.core.report_rich_text import inline_text
from app.core.time_utils import beijing_now_iso
from app.services.report_modes import is_retired_quick_report, MODE_SNAPSHOT_FIELDS, MODE_OBJECT_FIELDS
from app.services.report_postwrite_inputs import version_audit_body_index


_VERSION_KINDS = {"initial", "regenerate", "manual"}
# Existing source, export and QA endpoints use positive integer version IDs.
# Reserve a separate ID so inserting the editable slot never renumbers V1…V5.
_MANUAL_VERSION = 1_000_000_000
_MIRROR_FIELDS = (
    *MODE_SNAPSHOT_FIELDS,
    "report_md",
    "title",
    "qa_context_md",
    "qa_messages",
    "qa_provider",
    "qa_model",
    "report_writer_provider",
    "report_writer_model",
    "analyst_conv_id",
    "analyst_app",
    "comparison_validation",
    "report_llm_usage",
    "report_charts",
    "report_style",
    "llm_model_snapshot",
)
_TEXT_SNAPSHOT_FIELDS = tuple(
    field for field in _MIRROR_FIELDS
    if field not in {"llm_model_snapshot", "qa_messages", "comparison_validation", "report_llm_usage", "report_charts", "report_style", *MODE_SNAPSHOT_FIELDS}
)
_OPTIONAL_OBJECT_SNAPSHOT_FIELDS = ("llm_model_snapshot", "report_llm_usage", "report_charts", *MODE_OBJECT_FIELDS)
_SUMMARY_FIELDS = (
    "report_mode", "report_status",
    "version",
    "kind",
    "base_version",
    "instruction",
    "created_at",
    "title",
    "rerun_details",
)
_IMMUTABLE_UPDATE_FIELDS = {
    "version",
    "kind",
    "base_version",
    "created_at",
    "report_versions",
    "active_report_version",
    "next_report_version",
}


def _require_source(source: dict) -> None:
    if not isinstance(source, dict):
        raise ValueError("报告版本来源必须是字典")


def _version_number(value, *, field_name: str = "version") -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} 必须是正整数")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{field_name} 必须是正整数")
    if isinstance(value, str):
        value = value.strip()
        if value[:1].lower() == "v":
            value = value[1:]
    try:
        version = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 必须是正整数") from exc
    if version < 1:
        raise ValueError(f"{field_name} 必须是正整数")
    return version


def _optional_version_number(value) -> int | None:
    if value is None or value == "":
        return None
    return _version_number(value)


def machine_version_count(versions: list[dict]) -> int:
    return sum(item.get("kind") != "manual" for item in versions)


def _target_number(versions: list[dict], version) -> int:
    if isinstance(version, str) and version.strip().lower() == "manual":
        for item in versions:
            if item["kind"] == "manual":
                return item["version"]
        raise ValueError("手工版不存在")
    return _version_number(version)


def _report_title(report_md: str) -> str:
    match = re.search(r"^#\s+(.+?)$", report_md or "", re.MULTILINE)
    return match.group(1).strip() if match else ""


def _snapshot_from(
    snapshot: dict,
    *,
    fallback: dict | None = None,
    version=None,
    kind=None,
    base_version=None,
    instruction=None,
    created_at=None,
    materialize: bool = True,
) -> dict:
    if not isinstance(snapshot, dict):
        raise ValueError("报告版本快照必须是字典")

    fallback = fallback or {}
    result = dict(snapshot)
    result["version"] = _version_number(
        snapshot.get("version") if version is None else version
    )

    resolved_kind = str(snapshot.get("kind") if kind is None else kind).strip().lower()
    if not resolved_kind:
        resolved_kind = "initial" if result["version"] == 1 else "regenerate"
    if resolved_kind not in _VERSION_KINDS:
        raise ValueError("报告版本类型必须是 initial、regenerate 或 manual")
    result["kind"] = resolved_kind

    raw_base_version = snapshot.get("base_version") if base_version is None else base_version
    result["base_version"] = (
        None if resolved_kind == "initial" else _optional_version_number(raw_base_version)
    )
    result["instruction"] = str(
        (snapshot.get("instruction", "") if instruction is None else instruction)
        or ""
    ).strip()
    result["created_at"] = str(
        snapshot.get("created_at")
        if created_at is None and snapshot.get("created_at") is not None
        else created_at or fallback.get("created_at") or ""
    ).strip()

    for field in _TEXT_SNAPSHOT_FIELDS:
        value = snapshot[field] if field in snapshot else fallback.get(field, "")
        result[field] = str(value or "")

    qa_messages = (
        snapshot["qa_messages"]
        if "qa_messages" in snapshot
        else fallback.get("qa_messages", [])
    )
    if qa_messages is None:
        qa_messages = []
    if not isinstance(qa_messages, list):
        raise ValueError("qa_messages 必须是列表")
    result["qa_messages"] = qa_messages

    comparison_validation = (
        snapshot["comparison_validation"]
        if "comparison_validation" in snapshot
        else fallback.get("comparison_validation", {})
    )
    if comparison_validation is None:
        comparison_validation = {}
    if not isinstance(comparison_validation, dict):
        raise ValueError("comparison_validation 必须是对象")
    result["comparison_validation"] = comparison_validation

    for field in _OPTIONAL_OBJECT_SNAPSHOT_FIELDS:
        # Version-bound results belong to the snapshot that supplied the report body.
        if field in {"report_audit", "report_charts", "llm_model_snapshot"} and field not in snapshot and snapshot.get("report_md"):
            result.pop(field, None)
            continue
        if field in snapshot:
            value = snapshot[field]
        elif field in fallback:
            value = fallback[field]
        else:
            result.pop(field, None)
            continue
        if value is None:
            result.pop(field, None)
            continue
        if not isinstance(value, dict):
            raise ValueError(f"{field} 必须是对象")
        result[field] = value

    if is_retired_quick_report({**fallback, **snapshot}):
        raise ValueError("旧版逐题快速报告已停用，请使用原始数据重新生成")
    result["report_style"] = "full"
    result["report_mode"] = snapshot.get("report_mode") or (
        "statistics" if fallback.get("report_mode") == "statistics" or fallback.get("mode") in {"crosstab", "quantitative"} else "insight"
    )
    result["report_status"] = "partial" if snapshot.get("report_status", fallback.get("report_status")) == "partial" else "complete"

    if not result["title"]:
        result["title"] = _report_title(result["report_md"])
    return _materialize_snapshot(result) if materialize else result


def _materialize_snapshot(snapshot: dict) -> dict:
    result = deepcopy(snapshot)
    audit = result.get("report_audit") or {}
    checkpoint = audit.get("checkpoint") or {}
    if (result["report_mode"] == "quick" and audit.get("status") == "partial"
            and checkpoint.get("draft") == result["report_md"]):
        selection_blocks = version_audit_body_index(checkpoint, audit)
        if selection_blocks != audit.get("selection_blocks"):
            audit["selection_blocks"] = deepcopy(selection_blocks)

    return result


def normalize_report_versions(source: dict) -> list[dict]:
    """Return normalized snapshot copies without changing ``source``.

    A legacy source with only ``report_md`` is projected as V1 in memory. The
    projection is intentionally not written back by this read helper.
    """
    return [snapshot for snapshot, _ in _report_version_entries(source, materialize=True)]


def _report_version_entries(source: dict, *, materialize: bool = False) -> list[tuple[dict, dict]]:
    """Validate and order versions alongside their original display fields."""
    _require_source(source)
    raw_versions = source.get("report_versions")
    if raw_versions in (None, []):
        if not source.get("report_md"):
            return []
        snapshot = _snapshot_from(
            {
                "version": 1,
                "kind": "initial",
                "base_version": None,
                "instruction": "",
                "created_at": source.get("created_at", ""),
                **{key: source[key] for key in ("report_mode", "mode", "plan") if key in source},
            },
            fallback=source,
            materialize=materialize,
        )
        return [(snapshot, source)]
    if not isinstance(raw_versions, list):
        raise ValueError("report_versions 必须是列表")

    fallback = {"created_at": source.get("created_at", ""), "mode": source.get("mode")}
    entries = [
        (_snapshot_from(item, fallback=fallback, materialize=materialize), item)
        for item in raw_versions
    ]
    entries.sort(key=lambda entry: entry[0]["version"])

    previous_version = None
    have_manual = False
    for item, _ in entries:
        if item["version"] == previous_version:
            raise ValueError("报告版本号不能重复")
        if item["kind"] == "manual":
            if have_manual:
                raise ValueError("每份报告只能有一个手工版")
            have_manual = True
        if item["kind"] == "regenerate" and item["base_version"] is None:
            item["base_version"] = previous_version
        previous_version = item["version"]
    return entries


def _active_version_number(source: dict, versions: list[dict]) -> int:
    available = {item["version"] for item in versions}
    raw_active = source.get("active_report_version")
    try:
        active = _optional_version_number(raw_active)
    except ValueError:
        active = None
    return active if active in available else max(available)


def _next_version_number(
    source: dict,
    versions: list[dict],
    *,
    minimum: int | None = None,
) -> int:
    floor = max((item["version"] for item in versions if item["kind"] != "manual"), default=0) + 1
    if minimum is not None:
        floor = max(floor, minimum)
    try:
        configured = _optional_version_number(source.get("next_report_version"))
    except ValueError:
        configured = None
    number = max(floor, configured or 1)
    return number + 1 if any(item["version"] == number for item in versions) else number


def resolve_report_version(source: dict, version=None) -> dict:
    """Resolve an explicit version, or the active version when omitted."""
    entries = _report_version_entries(source)
    if not entries:
        raise ValueError("报告暂无可用版本")
    target = (
        _active_version_number(source, [snapshot for snapshot, _ in entries])
        if version is None
        else _target_number([snapshot for snapshot, _ in entries], version)
    )
    for item, _ in entries:
        if item["version"] == target:
            return _materialize_snapshot(item)
    raise ValueError(f"报告版本 V{target} 不存在")


def inspect_report_version_summaries(source: dict) -> list[tuple[dict, dict]]:
    """Return isolated summaries paired with read-only original snapshots."""
    return [
        (
            {
                field: deepcopy(snapshot[field])
                for field in _SUMMARY_FIELDS
                if field in snapshot
                and (field not in {"report_mode", "report_status"} or "input_snapshot" in snapshot)
            },
            raw,
        )
        for snapshot, raw in _report_version_entries(source)
    ]

def report_version_summaries(source: dict) -> list[dict]:
    """Return metadata safe for list/SSE responses without report bodies."""
    return [summary for summary, _ in inspect_report_version_summaries(source)]


def _synced_state(
    source: dict,
    versions: list[dict],
    *,
    active_version: int,
    minimum_next: int | None = None,
    stored_versions: list[dict] | None = None,
) -> tuple[dict, dict]:
    active_snapshot = next(
        item for item in versions if item["version"] == active_version
    )
    state = {
        "report_versions": deepcopy(versions if stored_versions is None else stored_versions),
        "active_report_version": active_version,
        "next_report_version": _next_version_number(
            source,
            versions,
            minimum=minimum_next,
        ),
    }
    for field in _MIRROR_FIELDS:
        if field in active_snapshot:
            state[field] = deepcopy(active_snapshot[field])
    return state, deepcopy(active_snapshot)


def _commit_state(source: dict, state: dict) -> None:
    for key, value in state.items():
        source[key] = value
    for field in _OPTIONAL_OBJECT_SNAPSHOT_FIELDS:
        if field not in state:
            source.pop(field, None)


def sync_active_report_version(source: dict) -> dict:
    """Materialize normalized versions and mirror the active snapshot on top."""
    versions = normalize_report_versions(source)
    if not versions:
        raise ValueError("报告暂无可用版本")
    active_version = _active_version_number(source, versions)
    state, active_snapshot = _synced_state(
        source,
        versions,
        active_version=active_version,
    )
    _commit_state(source, state)
    return active_snapshot


def upsert_manual_report_version(
    source: dict, *, report_md: str, base_version=None, created_at: str | None = None,
) -> dict:
    """Replace only the editable snapshot. Its frozen inputs survive deletion of its base."""
    if not isinstance(report_md, str) or not report_md.strip():
        raise ValueError("手工版正文不能为空")
    manual = resolve_report_version(source, base_version)
    if not manual["report_md"].strip():
        raise ValueError("来源版本还没有生成正文")
    entries = _report_version_entries(source)
    versions = [item for item, _ in entries]
    existing = next((v for v in versions if v["kind"] == "manual"), None)
    number = existing["version"] if existing else _MANUAL_VERSION
    if not existing and any(v["version"] == number for v in versions):
        number = max(v["version"] for v in versions) + 1

    # resolve_report_version already returned a detached snapshot. Retain the
    # exact source materials, but never reuse results tied to the previous text.
    for field in ("report_audit", "report_llm_usage", "report_completed_at",
                  "report_duration_seconds", "rerun_details"):
        manual.pop(field, None)
    for field in ("mode", "plan"):
        if field not in manual:
            value = (manual.get("input_snapshot") or {}).get(field, source.get(field))
            if value is not None:
                manual[field] = deepcopy(value)
    if manual["kind"] != "manual":
        manual.update(base_version=manual["version"], qa_messages=[], analyst_conv_id="")
    manual.update(
        version=number, kind="manual", instruction="", report_md=report_md,
        title=inline_text(_report_title(report_md)) or manual["title"], report_status="complete",
        created_at=created_at or beijing_now_iso(), comparison_validation={},
        qa_context_md=report_md, report_writer_provider="", report_writer_model="",
    )
    # Preserve even sparsely populated old machine snapshots exactly. Only a
    # legacy document without a version list needs its projected V1 persisted.
    updated = [item for item in versions if item["kind"] != "manual"] + [manual]
    stored = [raw for item, raw in entries if item["kind"] != "manual"] + [manual]
    state, committed = _synced_state(
        source, updated, active_version=number,
        stored_versions=stored if source.get("report_versions") else None,
    )
    _commit_state(source, state)
    return committed


def append_report_version(
    source: dict,
    snapshot: dict,
    *,
    kind: str | None = None,
    base_version=None,
    instruction: str | None = None,
    created_at: str | None = None,
) -> dict:
    """Append and activate one successful snapshot without pruning old ones."""
    _require_source(source)
    if not isinstance(snapshot, dict):
        raise ValueError("报告版本快照必须是字典")
    snapshot = deepcopy(snapshot)
    record_model_snapshot(snapshot)
    versions = normalize_report_versions(source)
    if machine_version_count(versions) >= MAX_REPORT_VERSIONS:
        raise ValueError(
            f"报告版本已达上限（{MAX_REPORT_VERSIONS} 个），无法继续追加"
        )

    new_version = _next_version_number(source, versions)
    resolved_kind = str(
        kind or snapshot.get("kind") or ("initial" if not versions else "regenerate")
    ).strip().lower()
    if resolved_kind not in {"initial", "regenerate"}:
        raise ValueError("报告版本类型必须是 initial 或 regenerate")
    if resolved_kind == "initial" and versions:
        raise ValueError("已有报告版本时不能追加 initial 版本")

    resolved_base = base_version
    if resolved_base is None:
        resolved_base = snapshot.get("base_version")
    if resolved_kind == "regenerate" and resolved_base is None:
        if not versions:
            raise ValueError("regenerate 版本必须指定基础版本")
        resolved_base = _active_version_number(source, versions)
    if resolved_kind == "regenerate":
        resolved_base = _version_number(resolved_base, field_name="base_version")
        if resolved_base not in {item["version"] for item in versions}:
            raise ValueError(f"基础报告版本 V{resolved_base} 不存在")
    else:
        resolved_base = None

    resolved_created_at = (
        created_at
        or snapshot.get("created_at")
        or beijing_now_iso()
    )
    snapshot_fallback = source
    if versions:
        snapshot_fallback = {
            key: value
            for key, value in source.items()
            if key not in {"llm_model_snapshot", "report_llm_usage", "report_style", *MODE_SNAPSHOT_FIELDS}
        }
    new_snapshot = _snapshot_from(
        snapshot,
        fallback=snapshot_fallback,
        version=new_version,
        kind=resolved_kind,
        base_version=resolved_base,
        instruction=(
            snapshot.get("instruction", "") if instruction is None else instruction
        ),
        created_at=resolved_created_at,
    )
    if not new_snapshot["report_md"].strip():
        raise ValueError("报告版本正文不能为空")

    new_versions = [*versions, new_snapshot]
    state, committed_snapshot = _synced_state(
        source,
        new_versions,
        active_version=new_version,
        minimum_next=new_version + 1,
    )
    _commit_state(source, state)
    return committed_snapshot


def _merge_completion_usage(previous: dict, current: dict) -> dict:
    result = deepcopy(current or previous or {})
    counts = ("input_tokens", "output_tokens", "total_tokens", "call_count",
              "usage_reported_call_count", "usage_missing_call_count")
    def merge(left, right):
        value = deepcopy(right)
        for key in counts:
            value[key] = int(left.get(key) or 0) + int(right.get(key) or 0)
        for key in ("models_used", "fallback_models_used"):
            value[key] = list(dict.fromkeys([*(left.get(key) or []), *(right.get(key) or [])]))
        value.update(active_calls=0, active_models={})
        model_usage = llm_cost.merge_model_usage(left.get("model_usage", {}), right.get("model_usage", {}))
        unknown_usage = any(side.get("cost_incomplete") or (side.get("call_count") and not side.get("model_usage"))
                            for side in (left, right))
        llm_cost.apply_phase_cost(value, model_usage, extra_incomplete=unknown_usage)
        return value
    if previous and current:
        result["totals"] = merge(previous.get("totals", {}), current.get("totals", {}))
        left, right = previous.get("phases", {}), current.get("phases", {})
        result["phases"] = {key: merge(left.get(key, {}), right.get(key, {})) for key in left.keys() | right.keys()}
    return result


def complete_postwrite_audit_version(source: dict, snapshot: dict, *, expected_base: dict) -> dict:
    """Update the selected audit only; never append or rewrite a report."""
    current = resolve_report_version(source, expected_base["version"])
    for field in ("report_md", "input_snapshot", "report_audit"):
        if current.get(field) != expected_base.get(field):
            raise ValueError("该版本的正文、来源或核验进度已更新，本次结果未覆盖新进度，请刷新报告")
    old_audit = current.get("report_audit") or {}
    if old_audit.get("status") != "partial" or not old_audit.get("checkpoint"):
        raise ValueError("所选版本没有可继续的未完成核验")
    audit = deepcopy(snapshot.get("report_audit") or {})
    if (snapshot.get("report_md") != current["report_md"]
            or snapshot.get("input_snapshot") != current.get("input_snapshot")
            or (audit.get("checkpoint") or {}).get("draft") != current["report_md"]):
        raise ValueError("续核验结果与原版本正文或来源不一致，本次结果未保存")
    if audit.get("status") not in {"partial", "complete"}:
        raise ValueError("续核验结果缺少有效状态，本次结果未保存")
    attempts = deepcopy(old_audit.get("resume_attempts") or [])
    attempts.append({"run_id": audit.get("run_id"), "completed_at": snapshot.get("report_completed_at"),
                     "duration_seconds": snapshot.get("report_duration_seconds"),
                     "status": audit.get("audit_state", audit["status"]),
                     **({"scope": audit["last_scope"]["mode"]} if audit.get("last_scope") else {}),
                     "usage": deepcopy(snapshot.get("report_llm_usage") or {})})
    audit.update(updated_at=snapshot.get("report_completed_at"), resume_attempts=attempts)
    fields = {"report_audit": audit, "report_status": audit["status"],
              # This tracker contains only this request's calls. audit.usage already
              # contains the cumulative ledger and must not be added a second time.
              "report_llm_usage": _merge_completion_usage(current.get("report_llm_usage"), snapshot.get("report_llm_usage"))}
    for field in ("comparison_validation", "qa_context_md"):
        if field in snapshot:
            fields[field] = deepcopy(snapshot[field])
    return update_report_version(source, current["version"], **fields)


def update_report_version(source: dict, version, **fields) -> dict:
    """Update one snapshot, materializing a legacy V1 only on this write path."""
    _require_source(source)
    immutable_fields = _IMMUTABLE_UPDATE_FIELDS.intersection(fields)
    if immutable_fields:
        names = ", ".join(sorted(immutable_fields))
        raise ValueError(f"报告版本不可修改这些字段：{names}")

    versions = normalize_report_versions(source)
    target = _target_number(versions, version)
    current = next(
        (item for item in versions if item["version"] == target),
        None,
    )
    if current is None:
        raise ValueError(f"报告版本 V{target} 不存在")

    candidate = deepcopy(current)
    candidate.update(deepcopy(fields))
    updated = _snapshot_from(candidate)
    if not updated["report_md"].strip():
        raise ValueError("报告版本正文不能为空")

    updated_versions = [
        updated if item["version"] == target else item
        for item in versions
    ]
    active_version = _active_version_number(source, versions)
    state, _ = _synced_state(
        source,
        updated_versions,
        active_version=active_version,
    )
    _commit_state(source, state)
    return deepcopy(updated)


def delete_report_version(source: dict, version) -> dict:
    """Delete one snapshot; the last remaining snapshot is protected."""
    _require_source(source)
    versions = normalize_report_versions(source)
    target = _target_number(versions, version)
    deleted = next(
        (item for item in versions if item["version"] == target),
        None,
    )
    if deleted is None:
        raise ValueError(f"报告版本 V{target} 不存在")
    if len(versions) == 1:
        raise ValueError("不能删除最后一个报告版本")

    old_active = _active_version_number(source, versions)
    remaining = [item for item in versions if item["version"] != target]
    active_version = (
        max((item["version"] for item in remaining if item["kind"] != "manual"),
            default=remaining[0]["version"])
        if old_active == target
        else old_active
    )
    minimum_next = _next_version_number(source, versions)
    state, _ = _synced_state(
        source,
        remaining,
        active_version=active_version,
        minimum_next=minimum_next,
    )
    _commit_state(source, state)
    return deepcopy(deleted)
