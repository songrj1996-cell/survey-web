"""services/history_service:历史记录列表、详情查询。"""
from copy import deepcopy
import hashlib
import re

from app.core.config import MAX_REPORT_VERSIONS
from app.core.security import _find_history_for_login, _visible_to_owner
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
    _version_number,
    normalize_report_versions,
    report_version_summaries,
    resolve_report_version,
)
from app.services.report_partial_rerun import partial_rerun_capability
from app.services.report_modes import MODE_SNAPSHOT_FIELDS
from app.services.report_modes import is_retired_quick_report
from app.storage.history import _load_history_with_report_numbers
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


def _can_generate_report_version(entry: dict, login: dict | None) -> bool:
    # 报告页只负责查看/切换/追问/导出；重跑必须从新上传的数据确认页发起。
    return False


def _next_report_version_number(entry: dict, versions: list[dict]) -> int | None:
    if not versions:
        return None
    minimum = max(item["version"] for item in versions) + 1
    try:
        configured = int(entry.get("next_report_version") or minimum)
    except (TypeError, ValueError):
        configured = minimum
    return max(minimum, configured)


def _history_version_metadata(entry: dict, login: dict | None) -> dict:
    if not _supports_report_versions(entry):
        return {
            "report_versions": [],
            "versions": [],
            "active_report_version": None,
            "active_version": None,
            "next_version": None,
            "version_count": 0,
            "max_versions": MAX_REPORT_VERSIONS,
            "can_generate_version": False,
        }
    versions = normalize_report_versions(entry)
    if not versions:
        summaries = []
        active_version = None
    else:
        summaries = report_version_summaries(entry)
        active_version = resolve_report_version(entry)["version"]
    return {
        "report_versions": summaries,
        "versions": deepcopy(summaries),
        "active_report_version": active_version,
        "active_version": active_version,
        "next_version": _next_report_version_number(entry, versions),
        "version_count": len(versions),
        "max_versions": MAX_REPORT_VERSIONS,
        "can_generate_version": _can_generate_report_version(entry, login),
    }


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


def _history_version_display(entry: dict, metadata: dict) -> dict:
    display = {
        "display_report_mode": "",
        "version_cards": [],
        "qa_versions": [],
        "source_group_key": "",
        "source_group_label": "",
    }
    if not metadata["version_count"]:
        return display

    raw_versions = {
        _version_number(snapshot.get("version")): snapshot
        for snapshot in entry.get("report_versions") or []
    }
    fallback_mode = (
        "statistics"
        if entry.get("mode") in ("crosstab", "quantitative") or entry.get("report_focus") == "statistics"
        else "legacy"
    )
    display.update(
        source_group_key=_history_source_group_key(entry),
        source_group_label=str(entry.get("filename") or "文件未记录"),
    )
    for summary in metadata["report_versions"]:
        version = summary["version"]
        # The normalized metadata synthesizes a report mode for old snapshots.
        # Display uses the original snapshot, or the entry for a legacy V1.
        raw = raw_versions[version] if raw_versions else entry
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


def get_history_list(login: dict | None, mode: str = "") -> list[dict]:
    """返回对当前用户可见的历史列表（列表视图格式，不含完整 report_md）。"""
    history = _load_history_with_report_numbers()
    levels = _get_user_permission_levels(login)
    visible = [h for h in history if (_visible_to_owner(h, login) or can_read(h, login)) and history_feature(h) in levels]
    if mode:
        visible = [h for h in visible if (h.get("mode") or "") == mode]
    result = []
    for h in visible:
        if is_retired_quick_report(h) or any(is_retired_quick_report(v) for v in h.get("report_versions") or []):
            continue
        active_snapshot = (
            resolve_report_version(h)
            if _supports_report_versions(h)
            else h
        )
        version_metadata = _history_version_metadata(h, login)
        result.append({
            "id": h["id"],
            "can_edit": _visible_to_owner(h, login) and levels.get(history_feature(h)) == "use",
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
            **_history_version_display(h, version_metadata),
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

    result = deepcopy(entry)
    result["can_edit"] = _visible_to_owner(entry, login) and _get_user_permission_levels(login).get(history_feature(entry)) == "use"
    result.pop("partial_rerun_source", None)
    for field in (
        "questionnaire_family_input_kind",
        "questionnaire_family_ref",
        "questionnaire_family_summary",
        "google_forms_response_provenance",
        "google_forms_response_diagnostics",
    ):
        result.pop(field, None)
    metadata = _history_version_metadata(entry, login)
    result.update(metadata)
    result.update(family_history_fields(entry))
    if metadata["version_count"]:
        selected = resolve_report_version(
            entry,
            None if version in (None, "") else version,
        )
        for field in _SELECTED_VERSION_FIELDS:
            if field in selected:
                result[field] = deepcopy(selected[field])
            else:
                result.pop(field, None)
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
            "rerun_details": deepcopy(selected.get("rerun_details") or {}),
            "partial_rerun": partial_rerun_capability(entry, selected),
        })
    return result
