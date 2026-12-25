"""services/history_service:历史记录列表、详情查询。"""
from copy import deepcopy
import hashlib
import re
import threading

from app.core.config import MAX_REPORT_VERSIONS
from app.core.security import _find_history_for_login, _visible_to_owner  # Keep the existing test patch point.
from app.services.questionnaire_family_history import (
    family_history_fields,
    family_history_summary,
)
from app.services.report_history import (
    _history_effective_row_count,
    _qa_user_count,
    _supports_report_versions,
)
from app.services.report_versions import (
    _active_version_number,
    _next_version_number,
    inspect_report_version_summaries,
    machine_version_count,
    resolve_report_version,
)
from app.services.report_partial_rerun import partial_rerun_capability
from app.services.qa_workbench import public_snapshot
from app.services.report_modes import MODE_SNAPSHOT_FIELDS
from app.services.report_modes import is_retired_quick_report
from app.storage.history import _load_history_with_report_numbers, get_history_cache_token
from app.storage.sessions import get_session  # kept as a stable patch seam for integrations
from app.services.feature_access import can_read, history_feature, require_permission
from app.services.auth import _get_user_permission_levels


_SELECTED_VERSION_FIELDS = (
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
)


_DETAIL_REPLACED_FIELDS = {
    "report_versions",
    "partial_rerun_source",
    "questionnaire_family_input_kind",
    "questionnaire_family_ref",
    "questionnaire_family_summary",
    "google_forms_response_provenance",
    "google_forms_response_diagnostics",
}
_LIST_INDEX_LOCK = threading.RLock()
_LIST_INDEX_REVISION: int | None = None
_LIST_INDEX_SOURCE_ID: int | None = None
_LIST_INDEX_ROWS: dict[int, dict | None] = {}


def _can_generate_report_version(entry: dict, login: dict | None) -> bool:
    # 报告页只负责查看/切换/追问/导出；重跑必须从新上传的数据确认页发起。
    return False


def _next_report_version_number(entry: dict, versions: list[dict]) -> int | None:
    return _next_version_number(entry, versions) if versions else None


def _history_version_metadata(
    entry: dict, login: dict | None
) -> tuple[dict, list[tuple[dict, dict]], dict]:
    supports_versions = _supports_report_versions(entry)
    versions = inspect_report_version_summaries(entry) if supports_versions else []
    summaries = [summary for summary, _ in versions]
    active_version = _active_version_number(entry, summaries) if summaries else None
    active_raw = next(
        (raw for summary, raw in versions if summary["version"] == active_version), entry
    )
    return {
        "report_versions": summaries,
        "versions": deepcopy(summaries),
        "active_report_version": active_version,
        "active_version": active_version,
        "next_version": _next_report_version_number(entry, summaries),
        "version_count": machine_version_count(summaries),
        "max_versions": MAX_REPORT_VERSIONS,
        "can_generate_version": supports_versions and _can_generate_report_version(entry, login),
    }, versions, active_raw


def _history_source_group_key(entry: dict) -> str:
    ref = entry.get("questionnaire_family_ref")
    family_id = ref.get("family_id") if isinstance(ref, dict) else None
    file_sha = entry.get("file_sha256")
    filename = str(entry.get("filename") or "").strip().casefold()
    if isinstance(family_id, str) and 1 <= len(family_id) <= 128 and family_id.strip():
        raw_key = f"family:{family_id}"
    elif isinstance(file_sha, str) and re.fullmatch(r"[0-9a-fA-F]{64}", file_sha):
        raw_key = f"file:{file_sha}"
    elif filename and filename != "unknown":
        raw_key = f"name:{filename}"
    else:
        raw_key = f"entry:{entry['id']}"
    return f"grp_{hashlib.sha256(raw_key.encode('utf-8')).hexdigest()[:16]}"


def _history_version_display(
    entry: dict, metadata: dict, versions: list[tuple[dict, dict]]
) -> dict:
    display = {
        "display_report_mode": "",
        "version_cards": [],
        "qa_versions": [],
        "source_group_key": "",
        "source_group_label": "",
    }
    if not versions:
        return display

    fallback_mode = (
        "statistics"
        if entry.get("mode") in ("crosstab", "quantitative") or entry.get("report_focus") == "statistics"
        else "legacy"
    )
    display.update(
        source_group_key=_history_source_group_key(entry),
        source_group_label=str(entry.get("filename") or "文件未记录"),
    )
    # Use the original display mode rather than a synthesized default.
    for summary, raw in versions:
        version = summary["version"]
        mode = raw.get("report_mode")
        if mode not in ("quick", "insight", "statistics"):
            mode = fallback_mode
        qa_count = _qa_user_count(raw) if raw.get("qa_messages") else 0
        has_qa = bool(qa_count > 0 or raw.get("analyst_conv_id"))
        is_active = version == metadata["active_version"]
        display["version_cards"].append({
            "version": version,
            "kind": summary["kind"],
            "base_version": summary["base_version"],
            "display_report_mode": mode,
            "created_at": summary.get("created_at", ""),
            "report_duration_seconds": raw.get("report_duration_seconds"),
            "instruction": summary.get("instruction", ""),
            "rerun_details": deepcopy(summary.get("rerun_details") or {}),
            "qa_count": qa_count,
            "has_qa": has_qa,
            "is_active": is_active,
        })
        if has_qa:
            display["qa_versions"].append(version)
        if is_active:
            display["display_report_mode"] = mode
    return display


def _build_history_list_row(h: dict) -> dict | None:
    if is_retired_quick_report(h) or any(is_retired_quick_report(v) for v in h.get("report_versions") or []):
        return None
    version_metadata, versions, active_snapshot = _history_version_metadata(h, None)
    return {
        "report_no": h.get("report_no", ""),
        "filename": h["filename"],
        "title": h["title"],
        "created_at": h["created_at"],
        "has_qa": bool(h.get("qa_messages") or h.get("analyst_conv_id")),
        "qa_count": _qa_user_count(h),
        "mode": h.get("mode", ""),
        "row_count": _history_effective_row_count(h),
        "comment_valid_count": h.get("comment_valid_count", 0),
        "comment_sample_count": h.get("comment_sample_count", 0),
        "interview_sheet_count": h.get("interview_sheet_count", 0),
        "interview_player_count": h.get("interview_player_count", 0),
        "interview_module_count": h.get("interview_module_count", 0),
        "annotate_ai_count": h.get("annotate_ai_count", 0),
        "annotate_confirmed_ai_count": h.get("annotate_confirmed_ai_count", 0),
        "annotate_quality_count": h.get("annotate_quality_count", 0),
        "annotate_has_download": bool(h.get("annotate_result_path")),
        "annotate_completion": ({
            "partial": bool(h["annotate_completion"].get("partial")),
            "total": h["annotate_completion"].get("total", 0),
            "complete": h["annotate_completion"].get("complete", 0),
            "missing_count": len(h["annotate_completion"].get("missing_ids", [])),
        } if h.get("annotate_completion") else None),
        "annotate_updated_at": h.get("annotate_updated_at", ""),
        **family_history_summary(h),
        "annotate_quality_duration_seconds": h.get(
            "annotate_quality_duration_seconds"
        ),
        "report_duration_seconds": active_snapshot.get(
            "report_duration_seconds"
        ),
        **version_metadata,
        **_history_version_display(h, version_metadata, versions),
    }


def _history_list_index(history: list) -> dict[int, dict | None] | None:
    global _LIST_INDEX_REVISION, _LIST_INDEX_SOURCE_ID, _LIST_INDEX_ROWS
    revision, snapshot = get_history_cache_token()
    if history is not snapshot:
        return None
    with _LIST_INDEX_LOCK:
        if _LIST_INDEX_REVISION is not None and revision < _LIST_INDEX_REVISION:
            return None
        if (_LIST_INDEX_REVISION, _LIST_INDEX_SOURCE_ID) != (revision, id(snapshot)):
            _LIST_INDEX_REVISION, _LIST_INDEX_SOURCE_ID = revision, id(snapshot)
            _LIST_INDEX_ROWS = {}
        return _LIST_INDEX_ROWS


def get_history_list(login: dict | None, mode: str = "") -> list[dict]:
    """返回对当前用户可见的历史列表（列表视图格式，不含完整 report_md）。"""
    history = _load_history_with_report_numbers()
    levels = _get_user_permission_levels(login)
    index = _history_list_index(history)
    result = []
    for position, entry in enumerate(history):
        is_owner = _visible_to_owner(entry, login)
        if not (is_owner or can_read(entry, login)):
            continue
        feature = history_feature(entry)
        if feature not in levels or (mode and (entry.get("mode") or "") != mode):
            continue
        if index is None:
            row = _build_history_list_row(entry)
        else:
            # Build a row on its first authorized read, so a malformed record
            # outside the caller's scope cannot change their response.
            with _LIST_INDEX_LOCK:
                if position not in index:
                    index[position] = _build_history_list_row(entry)
                row = index[position]
        if row is not None:
            result.append({
                "id": entry["id"],
                "can_edit": is_owner and levels[feature] == "use",
                **deepcopy(row),
            })
    return result


def get_history_entry(
    hist_id: str,
    login: dict | None,
    version=None,
) -> dict | None:
    """返回指定历史记录（含完整内容），找不到或无权限返回 None。"""
    history = _load_history_with_report_numbers()
    entry = next((h for h in history if h.get("id") == hist_id and (_visible_to_owner(h, login) or can_read(h, login))), None)
    if not entry:
        return None

    require_permission(login, history_feature(entry))

    metadata, _, _ = _history_version_metadata(entry, login)
    replaced_fields = _DETAIL_REPLACED_FIELDS
    if metadata["versions"]:
        replaced_fields = replaced_fields.union(_SELECTED_VERSION_FIELDS)
    result = {
        key: deepcopy(value)
        for key, value in entry.items()
        if key not in replaced_fields
    }
    result["can_edit"] = _visible_to_owner(entry, login) and _get_user_permission_levels(login).get(history_feature(entry)) == "use"
    result.update(metadata)
    result.update(family_history_fields(entry))
    if metadata["versions"]:
        selected = resolve_report_version(
            entry,
            None if version in (None, "") else version,
        )
        for field in _SELECTED_VERSION_FIELDS:
            if field in selected:
                result[field] = selected[field]
            else:
                result.pop(field, None)
        if selected["kind"] == "manual":
            for field in ("mode", "plan"):
                if field in selected:
                    result[field] = selected[field]
        result.update({
            "version": selected["version"],
            "selected_version": selected["version"],
            "kind": selected["kind"],
            "base_version": selected["base_version"],
            "instruction": selected["instruction"],
            "version_created_at": selected["created_at"],
            "plan_approved_at": selected.get("plan_approved_at", ""),
            "report_completed_at": selected.get("report_completed_at", ""),
            "report_duration_seconds": selected.get("report_duration_seconds"),
            "rerun_details": selected.get("rerun_details") or {},
            "partial_rerun": partial_rerun_capability(entry, selected),
        })
    return public_snapshot(result)
