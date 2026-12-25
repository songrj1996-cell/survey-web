"""services/survey_service:问卷分析全部业务编排。

包含:上传处理、列题型识别 SSE、方案生成 SSE、方案修订 SSE、统计计算、
报告生成 SSE（大样本/标准两路）、当前会话 QA SSE、历史报告 QA SSE。
HTTP 参数解析与响应包装在 routers/survey。
"""
import asyncio
from contextlib import aclosing, suppress
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import re
import time
import uuid

import crosstab_parser
import survey_plan
import survey_stats


def is_survey_plan_approval(user_text: str) -> bool:
    """用户意见是否表示直接确认方案（不修订）。"""
    return survey_plan.is_user_approval(user_text)
from fastapi import HTTPException, Request

from app.core.config import (
    LARGE_SAMPLE_THRESHOLD,
    LLM_API_KEY,
    LLM_COLUMN_FALLBACK_MODELS,
    LLM_COLUMN_MAX_TOKENS,
    LLM_COLUMN_MODEL,
    LLM_COLUMN_REASONING,
    LLM_PLANNER_FALLBACK_MODELS,
    LLM_PLANNER_MAX_TOKENS,
    LLM_PLANNER_MODEL,
    LLM_PLANNER_REASONING,
    LLM_QA_FALLBACK_MODELS,
    LLM_QA_MAX_TOKENS,
    LLM_QA_MODEL,
    LLM_QA_REASONING,
    LLM_REPORT_MODEL,
    LLM_STREAM_HEARTBEAT_SECONDS,
    MAX_REPORT_VERSIONS,
)
from app.core.parsing import _parse_file
from app.core.llm_context import current_llm_api_key, current_llm_model_snapshot
from app.core.responses import sse_event
from app.core.runtime_logging import runtime_log
from app.services import llm_cost, qa_workbench
from app.services.report_charts import (
    build_report_charts, has_model_stats_table, prepare_scale_distributions, scale_table_selections,
    strip_model_stats_tables,
)
from app.services.report_runtime_logging import log_survey_stream, report_log_phase, report_log_failure, report_log_run
from app.core.security import (
    _assign_session_owner,
    _find_history_for_login,
    _history_owner_key,
)
from app.core.text import _short_text
from app.core.time_utils import beijing_now, beijing_now_iso, parse_to_beijing
from app.services.llm_model_settings import task_model_settings, call_model, model_operation, task_model_chain, record_model_snapshot, has_task_model, business_model_key, resume_model_snapshot, model_operation_scope, model_call_options
from app.integrations.llm_client import collect_chat_completion
from app.core import config as postwrite_config
from app.services.report_postwrite_inputs import is_postwrite, freeze_inputs as freeze_postwrite_inputs, validate_frozen
from app.services.report_checkpoints import ReportCheckpoints, STATS_FIELDS, checkpoint_info
from app.services.report_postwrite_inputs import validate_audit_selection, version_audit_body_index
from app.services.report_postwrite_pipeline import run_pipeline as run_postwrite_pipeline
from app.storage.report_postwrite_runs import RunStore as PostwriteRunStore
from app.schemas.requests import QualitativeContextRequest
from app.services.audit import audit_log
from app.services.analysis_preferences import (
    apply_analysis_preset,
    build_analysis_preset_fingerprint,
    get_analysis_preset_offer,
    save_analysis_preset,
)
from app.services.auth import _current_login
from app.services.branch_logic import filter_cached_branch_rules, infer_branch_rules
from app.services.export_html import schedule_referenced_source_pretranslation
from app.services.glossary_service import (
    normalize_glossary_terms,
    prepare_glossary_messages,
)
from app.services.question_detect import (
    _build_column_detect_query,
    _enrich_questions,
    _group_googleform_matrix,
    _heuristic_questions,
    _reconcile_matrix_ranking_questions,
    _reconcile_question_roles,
    _sanitize_choice_options,
)
from app.services.questionnaire_import import (
    apply_questionnaire_translations,
    build_questionnaire_translation_query,
    parse_bested_qualitative_upload,
    parse_questionnaire_translations,
)
from app.services.google_forms_family_binding import QuestionnaireFamilySurveyBinding
from app.services.scale_ranges import fill_missing_scale_ranges
from app.services.qualitative_viewpoints import (
    build_viewpoint_diagnostics,
    build_report_viewpoint_stats,
    count_missing_viewpoint_mentions,
    finalize_viewpoint_diagnostics,
    render_viewpoint_stats,
)
from app.services.report_engine import (
    _SAMPLE_FILTER_RUNTIME_RULE,
    _batch_qualitative_analysis,
    _build_analysis_approach_block,
    _build_analysis_focus_block,
    _build_analysis_focus_mode_block,
    _build_business_context_block,
    _build_crosstab_plan_revision_query,
    _build_crosstab_planner_query,
    _build_large_sample_writer_query,
    _build_plan_revision_query,
    _build_planner_query_with_confirmed,
    _build_planner_sample,
    _build_report_generation_instruction_block,
    _build_reused_analysis_preset_block,
    _describe_qa_context_scope,
    _build_writer_action_query,
    _build_writer_action_context_query,
    _build_writer_action_repair_query,
    _build_comparison_repair_query,
    _build_writer_bug_query,
    _build_writer_bug_context_query,
    _build_writer_core_context_query,
    _build_writer_core_query,
    _build_writer_core_review_query,
    _build_writer_first_query,
    _build_writer_part_query,
    _build_writer_part_context_query,
    _build_writer_part_mention_repair_query,
    _READER_FACING_OUTPUT_RULE,
    _SAMPLE_EXCLUSION_RULE,
    clean_writer_output,
    _normalize_action_section,
    _parse_comparison_repairs,
    _render_crosstab_plan_card,
    _resolve_core_coverage_review,
    _writer_parts_meta,
    _writer_stats_metadata,
    MAX_COMPARISON_AUTO_REPAIRS,
)
from app.services.report_history import (
    DEFAULT_RERUN_VERSION_INSTRUCTION,
    _copy_report_version_state,
    append_exact_rerun_to_history,
    complete_postwrite_audit_in_history,
    postwrite_session_version_source,
    append_partial_rerun_to_history,
    delete_history_report_version as _delete_history_report_version,
    find_exact_survey_duplicate_entry,
    find_exact_survey_duplicate_report,
    require_manual_report_access,
    save_manual_report,
    save_to_history,
    sync_exact_rerun_qa_to_history,
)
from app.services.report_partial_rerun import (
    build_analysis_artifacts,
    build_partial_rerun_source,
    freeze_qa_open_text,
    extract_h2_section,
    partial_rerun_capability,
    partial_theme_status,
    replace_action_section,
    replace_core_block,
    replace_h2_section,
    resolve_partial_rerun_target,
    scope_tuples_for_keys,
    validate_single_part,
    verify_partial_rerun_source,
)
from app.services.report_versions import (
    _next_version_number,
    append_report_version,
    complete_postwrite_audit_version,
    delete_report_version,
    machine_version_count,
    normalize_report_versions,
    report_version_summaries,
    resolve_report_version,
    sync_active_report_version,
    update_report_version,
)
from app.services.report_modes import (
    MODE_SNAPSHOT_FIELDS, analysis_columns, freeze_report_inputs, is_retired_quick_report,
    inherit_report_inputs, mode_fields, resolve_report_mode, selected_question_keys,
    frozen_source_questions, report_player_dossier, report_source_page, source_fingerprint,
    source_display_item, source_metadata_needs_backfill, enrich_source_metadata, freeze_source_player_fields,
    dossier_translation_bindings, frozen_dossier_translation_sources,
)
from app.core.column_roles import question_type
from app.services.session_access import require_session_access
from app.services.settings_service import get_app_settings
from app.services.report_render import _inject_disclaimer, _inject_research_background
from app.services.stats_presentation import (
    SCALE_COMPARISON_TITLE,
    SCALE_SCOPE_LIMIT,
    describe_scale_options,
    fold_categorical_tables,
    inject_qualitative_stats,
    parse_partial_stats_spec,
    parse_scale_selection,
    render_qualitative_stats_by_part,
    render_scale_comparison,
    render_stats_appendix,
    scale_options,
    scale_selection_from_labels,
)
from app.storage.history import _load_history, mutate_history
from app.storage.analysis_presets import AnalysisPresetStorageError
from app.storage.prompts import (
    _get_column_detect_system_prompt,
    _get_crosstab_planner_system_prompt,
    _get_planner_extra,
    _get_questionnaire_translation_system_prompt,
    _get_report_qa_system_prompt,
    _get_report_writer_system_prompt,
    _get_prompt_text,
    _get_survey_planner_system_prompt,
)
from app.storage.sessions import get_session, new_session, save_session


_REPORT_GENERATION_LOCKS: dict[str, asyncio.Lock] = {}
_REPORT_CANCEL_EVENTS: dict[str, asyncio.Event] = {}
_REPORT_RERUN_TARGET_LOCKS: dict[str, asyncio.Lock] = {}
_NON_VERSIONED_REPORT_MODES = {"comment", "interview", "annotate"}
_CHINESE_CHARACTER_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_REPORT_LLM_PHASES = ("themes", "synthesis", "writing", "finalize")


def _report_writer_attempt_callback(
    record_usage, *, session_id: str, run_id: str, phase: str,
    step: str, part_index: int | None = None,
):
    """关联写作步骤与 HTTP 尝试；只输出白名单元数据，不改变 usage 或重试。"""
    def _record(event: dict) -> None:
        record_usage(event)
        try:
            if event.get("status") not in {"started", "completed", "failed"}:
                return
            secrets = (current_llm_api_key(), LLM_API_KEY)

            def identifier(value):
                if value is None:
                    return None
                if not isinstance(value, str) or not re.fullmatch(
                    r"[A-Za-z0-9_.:+/-]{1,128}", value,
                ) or "://" in value or any(secret and secret in value for secret in secrets):
                    return "redacted"
                return value

            def count(value):
                return value if type(value) is int and value >= 0 else None

            entry = {
                "schema_version": 1,
                "session_id": identifier(session_id),
                "run_id": identifier(run_id),
                "phase": identifier(phase),
                "step": identifier(step),
                "part_index": count(part_index),
            }
            for key in (
                "status", "request_id", "call_id", "previous_call_id", "attempt_kind",
                "model", "requested_model", "response_model", "protocol",
                "started_at", "completed_at", "error_type", "error_category", "finish_reason",
            ):
                entry[key] = identifier(event.get(key))
            for key in ("attempt", "max_output_tokens", "http_status"):
                entry[key] = count(event.get(key))
            elapsed = event.get("elapsed_seconds")
            entry["elapsed_seconds"] = (
                elapsed if type(elapsed) in (int, float) and 0 <= elapsed < float("inf") else None
            )
            for key in ("fallback", "usage_complete"):
                value = event.get(key)
                entry[key] = value if type(value) is bool else None
            usage = event.get("usage")
            entry["usage"] = {
                key: count(usage.get(key))
                for key in ("input_tokens", "output_tokens", "total_tokens")
            } if isinstance(usage, dict) else None
            event_status = entry.get("status")
            level, message = {
                "started": ("progress", "模型请求已经发出"),
                "completed": ("success", "模型请求已经完成"),
                "failed": ("warning", "本次模型请求失败；是否重试或使用备用模型请看后续处理记录"),
            }[event_status]
            usage_fields = entry.get("usage") or {}
            runtime_log(
                "报告模型", level, message,
                session_id=entry.get("session_id"),
                run_id=entry.get("run_id"),
                call_id=entry.get("call_id"),
                phase=entry.get("phase"),
                step=entry.get("step"),
                part_index=entry.get("part_index"),
                model=entry.get("response_model") or entry.get("model") or entry.get("requested_model"),
                attempt=entry.get("attempt"),
                fallback=entry.get("fallback"),
                http_status=entry.get("http_status"),
                elapsed_seconds=entry.get("elapsed_seconds"),
                input_tokens=usage_fields.get("input_tokens"),
                output_tokens=usage_fields.get("output_tokens"),
                total_tokens=usage_fields.get("total_tokens"),
                status=event_status,
                error=entry.get("error_type") or entry.get("error_category"),
            )
        except Exception:
            # 日志输出失败也不能导致重写、漏记 usage 或中断报告。
            return

    return _record


def _empty_report_llm_phase() -> dict:
    return {
        "models_used": [],
        "fallback_models_used": [],
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "call_count": 0,
        "usage_reported_call_count": 0,
        "usage_missing_call_count": 0,
        "active_calls": 0,
        "active_models": {},
    }


class _ReportLLMUsageTracker:
    """汇总一次报告生成中的真实上游模型调用和 usage 快照。"""

    def __init__(self, *, quick=False) -> None:
        phases = (*_REPORT_LLM_PHASES, "audit") if quick else _REPORT_LLM_PHASES
        self._phases = {
            phase: _empty_report_llm_phase() for phase in phases
        }
        self._active_attempts: dict[str, dict[str, dict]] = {
            phase: {} for phase in phases
        }
        self._closed_call_ids: dict[str, set[str]] = {
            phase: set() for phase in phases
        }
        self._model_usage = {phase: {} for phase in phases}
        self._legacy_call_sequence = 0
        self._changed = asyncio.Event()

    def callback(self, phase: str):
        if phase not in self._phases:
            raise ValueError(f"unknown report LLM phase: {phase}")

        def _record(event: dict) -> None:
            if not isinstance(event, dict):
                return
            status = str(event.get("status") or "").strip().lower()
            attempted_model = str(
                event.get("model") or event.get("requested_model") or ""
            ).strip()
            phase_usage = self._phases[phase]
            active_attempts = self._active_attempts[phase]
            closed_call_ids = self._closed_call_ids[phase]
            call_id = str(event.get("call_id") or "").strip()

            if status == "started":
                if not call_id:
                    self._legacy_call_sequence += 1
                    call_id = f"legacy:{phase}:{self._legacy_call_sequence}"
                if call_id in active_attempts or call_id in closed_call_ids:
                    return
                active_attempts[call_id] = {
                    "model": attempted_model,
                    "fallback": bool(event.get("fallback")),
                }
                phase_usage["call_count"] += 1
                phase_usage["active_calls"] += 1
                if attempted_model:
                    active_models = phase_usage["active_models"]
                    active_models[attempted_model] = (
                        int(active_models.get(attempted_model) or 0) + 1
                    )
                self._changed.set()
                return

            if status not in {"completed", "failed"}:
                return

            if not call_id:
                for active_call_id, active_attempt in active_attempts.items():
                    if not attempted_model or active_attempt["model"] == attempted_model:
                        call_id = active_call_id
                        break
            if not call_id or call_id in closed_call_ids:
                return
            active_attempt = active_attempts.pop(call_id, None)
            if active_attempt is None:
                return
            closed_call_ids.add(call_id)
            started_model = str(active_attempt.get("model") or "").strip()
            response_model = str(event.get("response_model") or "").strip()
            resolved_model = response_model or attempted_model or started_model

            phase_usage["active_calls"] = max(
                0, int(phase_usage["active_calls"] or 0) - 1
            )
            if started_model:
                active_models = phase_usage["active_models"]
                remaining = max(0, int(active_models.get(started_model) or 0) - 1)
                if remaining:
                    active_models[started_model] = remaining
                else:
                    active_models.pop(started_model, None)
            if resolved_model and resolved_model not in phase_usage["models_used"]:
                phase_usage["models_used"].append(resolved_model)
            if (
                active_attempt.get("fallback")
                and resolved_model
                and resolved_model not in phase_usage["fallback_models_used"]
            ):
                phase_usage["fallback_models_used"].append(resolved_model)

            usage = event.get("usage")
            usage_values = None
            if isinstance(usage, dict):
                values = []
                for key in ("input_tokens", "output_tokens", "total_tokens"):
                    value = usage.get(key)
                    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                        values.append(value)
                    else:
                        break
                if len(values) == 3:
                    usage_values = values

            if usage_values is not None:
                phase_usage["input_tokens"] += usage_values[0]
                phase_usage["output_tokens"] += usage_values[1]
                phase_usage["total_tokens"] += usage_values[2]
                phase_usage["usage_reported_call_count"] += 1
            usage_complete = event.get("usage_complete") is True
            if "usage_complete" not in event and status == "completed":
                # 兼容现有测试桩/调用方；正式客户端始终显式提供完整性标记。
                usage_complete = usage_values is not None
            incomplete = usage_values is None or not usage_complete
            if incomplete:
                phase_usage["usage_missing_call_count"] += 1
            model = attempted_model or started_model or response_model
            llm_cost.add_attempt_usage(self._model_usage[phase], (model, response_model),
                                       model=model, response_model=response_model,
                                       usage=usage if usage_values is not None else None, incomplete=incomplete)
            self._changed.set()

        return _record

    def finalize_open_attempts(self) -> bool:
        """报告结束时把异常遗留的调用闭合为 usage 未知，避免保留活动态。"""
        changed = False
        for phase in self._phases:
            phase_usage = self._phases[phase]
            active_attempts = self._active_attempts[phase]
            closed_call_ids = self._closed_call_ids[phase]
            for call_id, active_attempt in list(active_attempts.items()):
                attempted_model = str(active_attempt.get("model") or "").strip()
                phase_usage["active_calls"] = max(
                    0, int(phase_usage["active_calls"] or 0) - 1
                )
                if attempted_model:
                    active_models = phase_usage["active_models"]
                    remaining = max(
                        0, int(active_models.get(attempted_model) or 0) - 1
                    )
                    if remaining:
                        active_models[attempted_model] = remaining
                    else:
                        active_models.pop(attempted_model, None)
                    if attempted_model not in phase_usage["models_used"]:
                        phase_usage["models_used"].append(attempted_model)
                    if (
                        active_attempt.get("fallback")
                        and attempted_model not in phase_usage["fallback_models_used"]
                    ):
                        phase_usage["fallback_models_used"].append(attempted_model)
                phase_usage["usage_missing_call_count"] += 1
                llm_cost.add_attempt_usage(self._model_usage[phase], (attempted_model, ""),
                                           model=attempted_model, incomplete=True)
                closed_call_ids.add(call_id)
                active_attempts.pop(call_id, None)
                changed = True
        if changed:
            self._changed.set()
        return changed

    async def wait_for_change(self) -> None:
        await self._changed.wait()

    def consume_change(self) -> bool:
        if not self._changed.is_set():
            return False
        self._changed.clear()
        return True

    def snapshot(self) -> dict:
        phases = deepcopy(self._phases)
        totals = _empty_report_llm_phase()
        prices = llm_cost.catalog_prices() if any(self._model_usage.values()) else {}
        for phase, phase_usage in phases.items():
            model_usage = llm_cost.price_attempt_groups(self._model_usage[phase].values(), prices)
            llm_cost.apply_phase_cost(phase_usage, model_usage)
            for key in (
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "call_count",
                "usage_reported_call_count",
                "usage_missing_call_count",
                "active_calls",
            ):
                totals[key] += int(phase_usage.get(key) or 0)
            for key in ("models_used", "fallback_models_used"):
                for model in phase_usage.get(key) or []:
                    if model not in totals[key]:
                        totals[key].append(model)
            for model, count in (phase_usage.get("active_models") or {}).items():
                totals["active_models"][model] = (
                    int(totals["active_models"].get(model) or 0) + int(count or 0)
                )
        model_usage = llm_cost.merge_model_usage(*(usage["model_usage"] for usage in phases.values()))
        llm_cost.apply_phase_cost(totals, model_usage)
        return {
            "schema_version": 1,
            "phases": phases,
            "totals": totals,
        }
_LATIN_WORD_RE = re.compile(r"[A-Za-z]+")


def _comparison_section(report_md: str, offset: int) -> str:
    headings = list(re.finditer(r"^#{1,6}\s+(.+?)\s*$", report_md[:offset], re.MULTILINE))
    return headings[-1].group(1).strip() if headings else "报告正文"


def _comparison_fact_basis(issue: dict) -> str:
    order = issue.get("expected_order") or []
    return " > ".join(
        f"{item.get('entity')} {float(item.get('value')):.2f}"
        for item in order
        if item.get("entity") is not None and item.get("value") is not None
    )


def _apply_verified_comparison_repairs(
    report_md: str,
    catalog: list[dict],
    initial_result: dict,
    candidates: dict[str, str],
    numeric_sources: str,
) -> tuple[str, dict]:
    """Independently validate and apply safe sentence replacements."""
    initial_issues = list(initial_result.get("issues") or [])
    accepted: list[tuple[dict, str]] = []
    rejected: dict[str, str] = {}
    rejected_by_claim: dict[tuple[str, str], str] = {}

    def reject(issue: dict, reason: str) -> None:
        claim_id = str(issue.get("claim_id") or "")
        rejected[claim_id] = reason
        rejected_by_claim[(
            str(issue.get("group_id") or ""),
            str(issue.get("original_sentence") or "").strip(),
        )] = reason

    for issue in initial_issues:
        claim_id = str(issue.get("claim_id") or "")
        replacement = str(candidates.get(claim_id) or "").strip()
        if not replacement:
            reject(
                issue,
                "未明确绑定量表均值口径，不满足自动修补条件"
                if not issue.get("repairable")
                else "未获得可通过复核的修补句，已保留原文",
            )
            continue
        if replacement == str(issue.get("original_sentence") or "").strip():
            reject(issue, "修补句与原句相同")
            continue
        drifted = survey_stats.find_numbers_not_in_stats(replacement, numeric_sources)
        if drifted:
            reject(issue, f"修补句出现无法由统计源支持的数字：{', '.join(drifted[:5])}")
            continue
        checked = survey_stats.analyze_comparison_claims(replacement, catalog)
        if checked.get("issues"):
            reject(issue, "修补句仍与确定性统计比较关系不一致")
            continue
        if int(checked.get("checked_claim_count") or 0) < 1:
            reject(issue, "修补句删除了原有比较结论，未通过等义复核")
            continue
        accepted.append((issue, replacement))

    repaired_report = report_md
    changes: list[dict] = []
    for issue, replacement in sorted(
        accepted,
        key=lambda item: int(item[0].get("start") or 0),
        reverse=True,
    ):
        start = int(issue["start"])
        end = int(issue["end"])
        original = repaired_report[start:end]
        if original.strip() != str(issue.get("original_sentence") or "").strip():
            reject(issue, "原文定位发生变化，未写入修补")
            continue
        repaired_report = repaired_report[:start] + replacement + repaired_report[end:]
        changes.append({
            "claim_id": issue.get("claim_id"),
            "section": _comparison_section(report_md, start),
            "original": issue.get("original_sentence", ""),
            "replacement": replacement,
            "reasons": deepcopy(issue.get("reasons") or []),
            "factual_basis": _comparison_fact_basis(issue),
            "risk": "已通过确定性比较复核与数字来源复核；建议查看前后文是否仍然自然。",
        })
    changes.reverse()

    final_result = survey_stats.analyze_comparison_claims(repaired_report, catalog)
    unresolved = []
    for issue in final_result.get("issues") or []:
        unresolved.append({
            "claim_id": issue.get("claim_id"),
            "section": _comparison_section(repaired_report, int(issue.get("start") or 0)),
            "original": issue.get("original_sentence", ""),
            "reasons": deepcopy(issue.get("reasons") or []),
            "factual_basis": _comparison_fact_basis(issue),
            "risk": rejected_by_claim.get((
                str(issue.get("group_id") or ""),
                str(issue.get("original_sentence") or "").strip(),
            ))
            or rejected.get(str(issue.get("claim_id") or ""))
            or "该句未能通过自动修补复核，报告保留原文，请人工确认。",
        })
    status = "needs_review" if unresolved else ("repaired" if changes else "passed")
    return repaired_report, {
        "status": status,
        "checked_claim_count": int(final_result.get("checked_claim_count") or 0),
        "detected_count": len(initial_issues),
        "applied_count": len(changes),
        "unresolved_count": len(unresolved),
        "changes": changes,
        "unresolved": unresolved,
        "repair_limit": MAX_COMPARISON_AUTO_REPAIRS,
    }


def _report_generation_lock(session_id: str) -> asyncio.Lock:
    lock = _REPORT_GENERATION_LOCKS.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _REPORT_GENERATION_LOCKS[session_id] = lock
    return lock


def _report_rerun_target_lock(history_id: str) -> asyncio.Lock:
    lock = _REPORT_RERUN_TARGET_LOCKS.get(history_id)
    if lock is None:
        lock = asyncio.Lock()
        _REPORT_RERUN_TARGET_LOCKS[history_id] = lock
    return lock


def _uses_report_versions(source: dict) -> bool:
    return (source.get("mode") or "") not in _NON_VERSIONED_REPORT_MODES


# ── 上传 ────────────────────────────────────────────────────────


def _normalize_questionnaire_translation_texts(
    translations: dict[str, dict],
) -> dict[str, dict]:
    """只规范化确定性翻译的展示字段，保留题号和原值映射。"""
    normalized: dict[str, dict] = {}
    for question_id, item in translations.items():
        copied = dict(item)
        copied["name_zh"] = normalize_glossary_terms(copied.get("name_zh", ""))
        normalized[question_id] = copied
    return normalized


def _questionnaire_titles_are_chinese(questions: list[dict]) -> bool:
    """按中文字符与拉丁词数量判断题干主体语言，保留英文产品名。"""
    source_titles = [
        str(question.get("name_zh") or "").strip()
        for question in questions
        if str(question.get("source_question_id") or "").strip()
    ]
    text = "\n".join(source_titles)
    chinese_units = len(_CHINESE_CHARACTER_RE.findall(text))
    latin_units = len(_LATIN_WORD_RE.findall(text))
    return chinese_units > 0 and chinese_units >= latin_units


def _normalize_question_display_texts(questions: list[dict]) -> list[dict]:
    """只改题目展示短名；选项、矩阵行和列映射仍使用上传原值。"""
    normalized: list[dict] = []
    for question in questions:
        copied = dict(question)
        if isinstance(copied.get("name_zh"), str):
            copied["name_zh"] = normalize_glossary_terms(copied["name_zh"])
        normalized.append(copied)
    return normalized


def _normalize_plan_display_texts(plan: dict) -> dict:
    """规范化方案卡片文案，不改 columns、筛选选项或索引等机器字段。"""
    normalized = dict(plan)
    parts: list = []
    for part in plan.get("parts") or []:
        if not isinstance(part, dict):
            parts.append(part)
            continue
        copied = dict(part)
        for field in ("name", "scope"):
            if isinstance(copied.get(field), str):
                copied[field] = normalize_glossary_terms(copied[field])
        parts.append(copied)
    if isinstance(plan.get("parts"), list):
        normalized["parts"] = parts
    open_questions = plan.get("open_questions")
    if isinstance(open_questions, list):
        normalized["open_questions"] = [
            normalize_glossary_terms(item) if isinstance(item, str) else item
            for item in open_questions
        ]
    if isinstance(plan.get("summary"), str):
        normalized["summary"] = normalize_glossary_terms(plan["summary"])
    focus = plan.get("analysis_focus")
    if isinstance(focus, dict):
        normalized_focus = dict(focus)
        for field in ("core_question", "report_organization", "evidence_role"):
            if isinstance(normalized_focus.get(field), str):
                normalized_focus[field] = normalize_glossary_terms(normalized_focus[field])
        for field in ("supporting_analyses", "expected_deliverables", "avoid_structures"):
            if isinstance(normalized_focus.get(field), list):
                normalized_focus[field] = [
                    normalize_glossary_terms(item) if isinstance(item, str) else item
                    for item in normalized_focus[field]
                ]
        normalized["analysis_focus"] = normalized_focus
    return normalized


async def handle_survey_upload(
    filename: str,
    content: bytes,
    login: dict | None,
    *,
    source_type: str = "google",
    questionnaire_filename: str | None = None,
    questionnaire_content: bytes | None = None,
    bound_questionnaire: QuestionnaireFamilySurveyBinding | None = None,
    sheet_name: str | None = None,
) -> dict:
    """解析上传文件，创建 session，返回前端所需的 result dict。"""
    if bound_questionnaire is not None:
        if not isinstance(bound_questionnaire, QuestionnaireFamilySurveyBinding):
            raise TypeError("bound_questionnaire 类型无效")
        if questionnaire_content is not None or questionnaire_filename is not None:
            raise HTTPException(
                status_code=400,
                detail="已保存问卷项目不能与原问卷文件同时提交",
            )
        source_type = bound_questionnaire.source_type
    if source_type not in {"google", "bested"}:
        raise HTTPException(status_code=400, detail="不支持的数据来源")
    if questionnaire_content and source_type != "bested":
        raise HTTPException(status_code=400, detail="当前仅倍市得来源支持上传调研问卷")

    deterministic_questions: list[dict] | None = None
    questionnaire_text = ""
    matched_questions = 0
    if bound_questionnaire is not None:
        rows = bound_questionnaire.session_rows()
        deterministic_questions = bound_questionnaire.session_columns()
        questionnaire_text = bound_questionnaire.questionnaire_text
        questionnaire_filename = bound_questionnaire.questionnaire_filename
        matched_questions = bound_questionnaire.matched_questions
    elif questionnaire_content:
        q_name = (questionnaire_filename or "").lower()
        if not q_name.endswith((".xls", ".xlsx")):
            raise HTTPException(
                status_code=400,
                detail="调研问卷仅支持倍市得导出的 .xls / .xlsx 文件",
            )
        try:
            imported = parse_bested_qualitative_upload(content, questionnaire_content)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"调研问卷匹配失败：{e}")
        rows = imported["rows"]
        deterministic_questions = imported["questions"]
        questionnaire_text = imported["questionnaire_text"]
        matched_questions = imported["matched_questions"]
    else:
        try:
            rows = _parse_file(filename, content, sheet_name=sheet_name)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    if not rows:
        raise HTTPException(status_code=400, detail="文件为空")
    if len(rows) <= 1:
        raise HTTPException(status_code=400, detail="文件只有表头没有数据行")

    sid = new_session()
    sess = get_session(sid)
    sess["rows"] = rows
    sess["filename"] = filename
    sess["source_type"] = source_type
    sess["file_sha256"] = (
        bound_questionnaire.response_fingerprint
        if bound_questionnaire is not None
        else hashlib.sha256(content).hexdigest()
    )
    if (
        sheet_name is not None
        and filename.lower().endswith(".xlsx")
        and bound_questionnaire is None
        and not questionnaire_content
    ):
        # Duplicate detection must distinguish two sheets in the same workbook.
        source_hash = f"{sess['file_sha256']}:{sheet_name}"
        sess["file_sha256"] = hashlib.sha256(source_hash.encode("utf-8")).hexdigest()
    sess["questionnaire_sha256"] = (
        bound_questionnaire.family.mapping_fingerprint
        if bound_questionnaire is not None
        else (
            hashlib.sha256(questionnaire_content).hexdigest()
            if deterministic_questions is not None and questionnaire_content is not None
            else ""
        )
    )
    sess["questionnaire_used"] = deterministic_questions is not None
    if deterministic_questions is not None:
        sess["columns_detected"] = deterministic_questions
        sess["column_provider"] = "questionnaire"
        sess["questionnaire_text"] = questionnaire_text
        sess["questionnaire_filename"] = questionnaire_filename
    if bound_questionnaire is not None:
        sess["questionnaire_family_input_kind"] = "google_forms_family"
        sess["questionnaire_family_ref"] = bound_questionnaire.session_family_ref()
        sess["google_forms_response_provenance"] = (
            bound_questionnaire.session_response_provenance()
        )
        sess["google_forms_response_diagnostics"] = {
            "duplicate_response_count": bound_questionnaire.duplicate_response_count,
            "unmatched_answer_count": bound_questionnaire.unmatched_answer_count,
            "file_upload_answer_count": bound_questionnaire.file_upload_answer_count,
            "blocking_issue_count": bound_questionnaire.blocking_issue_count,
        }
    _assign_session_owner(sess, login)
    save_session(sid, sess)

    result = {
        "session_id": sid,
        "filename": filename,
        "total_rows": len(rows) - 1,
        "headers": rows[0],
        "preview": rows[1: min(6, len(rows))],
        "source_type": source_type,
        "questionnaire_used": deterministic_questions is not None,
        "matched_questions": matched_questions,
    }
    if bound_questionnaire is not None:
        result.update({
            "questionnaire_family_id": bound_questionnaire.family.family_id,
            "languages": [
                item.language for item in bound_questionnaire.family.variants
                if item.language is not None
            ],
            "duplicate_response_count": (
                bound_questionnaire.duplicate_response_count
            ),
            "unmatched_answer_count": bound_questionnaire.unmatched_answer_count,
            "file_upload_answer_count": bound_questionnaire.file_upload_answer_count,
        })
    return result


# ── 列题型识别 SSE ───────────────────────────────────────────────


async def _direct_llm_with_heartbeats(messages: list[dict], *, task_key="survey.columns", **kwargs):
    """等待完整直连结果期间发送心跳；只在成功后暴露完整回答。"""
    task = asyncio.create_task(
        call_model(collect_chat_completion, task_key, prepare_glossary_messages(messages), **kwargs)
    )
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=LLM_STREAM_HEARTBEAT_SECONDS)
            if task in done:
                yield ("result", task.result())
                return
            yield ("heartbeat", None)
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def _run_direct_llm(messages: list[dict], **kwargs):
    """把直连调用包装成供 SSE 流程消费的统一事件。"""
    async with aclosing(_direct_llm_with_heartbeats(messages, **kwargs)) as _direct_stream:
        async for kind, payload in _direct_stream:
            if kind == "heartbeat":
                yield sse_event({"type": "heartbeat"}), None
            else:
                yield None, payload


def _json_repair_messages(
    system_prompt: str,
    original_query: str,
    previous_output: str,
    parse_error: str | None,
    repair_instruction: str,
) -> list[dict]:
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": original_query},
        {"role": "assistant", "content": previous_output},
        {
            "role": "user",
            "content": (
                f"上一次输出无法通过校验：{parse_error or '未知解析错误'}。\n"
                f"{repair_instruction}"
            ),
        },
    ]


@log_survey_stream("columns")
@model_operation(budget_key=lambda args: "survey.translation" if get_session(args["session_id"]).get("column_provider") == "questionnaire" else "survey.columns")
async def columns_stream(session_id: str, request: Request):
    """LLM 列题型识别 SSE 流程（async generator）。"""
    sess = get_session(session_id)
    rows = sess.get("rows")
    try:
        if sess.get("column_provider") == "questionnaire":
            questions = sess.get("columns_detected") or []
            before_ranking_reconcile = deepcopy(questions)
            questions = _reconcile_matrix_ranking_questions(rows, questions)
            ranking_reconciled = questions != before_ranking_reconcile
            sess["columns_detected"] = questions
            session_saved = False
            if (
                sess.get("questionnaire_translation_status") != "translated"
                and _questionnaire_titles_are_chinese(questions)
            ):
                sess["questionnaire_translation_status"] = "translated"
                sess["questionnaire_translation_model"] = ""
                save_session(session_id, sess)
                session_saved = True
            if sess.get("questionnaire_translation_status") != "translated":
                yield sse_event({
                    "type": "chunk",
                    "content": "原问卷题型与结构已锁定，正在翻译题干、选项和矩阵行。\n",
                })
                query = build_questionnaire_translation_query(questions)
                system_prompt = _get_questionnaire_translation_system_prompt()
                models = (LLM_COLUMN_MODEL, *LLM_COLUMN_FALLBACK_MODELS)
                messages = [
                    {
                        "role": "system",
                        "content": system_prompt,
                    },
                    {"role": "user", "content": query},
                ]
                answer = ""
                used_model = ""
                async with aclosing(_run_direct_llm(
                    messages,
                    models=models,
                    max_tokens=LLM_COLUMN_MAX_TOKENS,
                    reasoning_effort=LLM_COLUMN_REASONING or None,
                    task_key="survey.translation" if sess.get("column_provider") == "questionnaire" else "survey.columns",
                )) as _direct_stream:
                    async for event, result in _direct_stream:
                        if event:
                            yield event
                        if result:
                            answer, used_model = result
                try:
                    translations = parse_questionnaire_translations(answer, questions)
                except ValueError as exc:
                    retry_messages = _json_repair_messages(
                        system_prompt,
                        query,
                        answer,
                        str(exc),
                        (
                            "请只修复翻译 JSON。不得改变 question_id、数组长度或顺序，"
                            "并确保英文题干已翻译为简体中文。"
                        ),
                    )
                    retry_answer = ""
                    async with aclosing(_run_direct_llm(
                        retry_messages,
                        models=models,
                        max_tokens=LLM_COLUMN_MAX_TOKENS,
                        reasoning_effort=LLM_COLUMN_REASONING or None,
                        task_key="survey.translation" if sess.get("column_provider") == "questionnaire" else "survey.columns",
                    )) as _direct_stream:
                        async for event, result in _direct_stream:
                            if event:
                                yield event
                            if result:
                                retry_answer, used_model = result
                    translations = parse_questionnaire_translations(
                        retry_answer, questions,
                    )
                translations = _normalize_questionnaire_translation_texts(
                    translations
                )
                questions = apply_questionnaire_translations(
                    questions, translations,
                )
                sess["columns_detected"] = questions
                sess["questionnaire_translation_status"] = "translated"
                sess["questionnaire_translation_model"] = used_model
                save_session(session_id, sess)
                session_saved = True
            if ranking_reconciled and not session_saved:
                save_session(session_id, sess)
            source_text_preserved = not bool(
                sess.get("questionnaire_translation_model")
            )
            yield sse_event({
                "type": "chunk",
                "content": (
                    "已从中文调研问卷读取题型、题干和选项；"
                    "AI 未参与题型判断或文本改写。\n"
                    if source_text_preserved
                    else "已从调研问卷读取题型和结构，并完成中文翻译；"
                    "AI 未参与题型判断。\n"
                ),
            })
            await audit_log(
                request, "survey", "读取问卷题型",
                f"会话：{session_id}；识别题目数：{len(questions)}",
                metadata={
                    "session_id": session_id,
                    "columns": len(questions),
                    "provider": "questionnaire",
                    "translation_model": sess.get(
                        "questionnaire_translation_model", "",
                    ),
                },
            )
            yield sse_event({"type": "columns_ready", "columns": _column_display_metadata(sess, questions)})
            return

        groups = _group_googleform_matrix(rows[0])
        query = _build_column_detect_query(rows, groups)
        header_count = len(rows[0])
        system_prompt = _get_column_detect_system_prompt()
        models = (LLM_COLUMN_MODEL, *LLM_COLUMN_FALLBACK_MODELS)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": query},
        ]
        answer = ""
        used_model = ""
        async with aclosing(_run_direct_llm(
            messages,
            models=models,
            max_tokens=LLM_COLUMN_MAX_TOKENS,
            reasoning_effort=LLM_COLUMN_REASONING or None,
            task_key="survey.translation" if sess.get("column_provider") == "questionnaire" else "survey.columns",
        )) as _direct_stream:
            async for event, result in _direct_stream:
                if event:
                    yield event
                if result:
                    answer, used_model = result
        for event in _content_events(answer):
            yield event

        questions, err = survey_plan.parse_columns_from_llm(answer, header_count)

        if not questions:
            retry_messages = _json_repair_messages(
                system_prompt,
                query,
                answer,
                err,
                "请严格按 schema 用 ```json``` 围栏重新输出，不要附加任何解释文字。",
            )
            retry_answer = ""
            async with aclosing(_run_direct_llm(
                retry_messages,
                models=models,
                max_tokens=LLM_COLUMN_MAX_TOKENS,
                reasoning_effort=LLM_COLUMN_REASONING or None,
                task_key="survey.translation" if sess.get("column_provider") == "questionnaire" else "survey.columns",
            )) as _direct_stream:
                async for event, result in _direct_stream:
                    if event:
                        yield event
                    if result:
                        retry_answer, used_model = result
            questions, err = survey_plan.parse_columns_from_llm(retry_answer, header_count)

        if not questions:
            runtime_log(
                "问卷识别", "warning",
                "模型返回的题型结果无法解析，已改用本地规则推断",
                error=err,
            )
            questions = _heuristic_questions(rows, groups)
            yield sse_event({"type": "chunk", "content": "\n（题型识别解析失败，已回退本地推断，请仔细核对）\n"})

        questions = _normalize_question_display_texts(questions)
        questions = _enrich_questions(questions, rows[0], groups)
        questions = _reconcile_question_roles(rows, questions)
        questions = _reconcile_matrix_ranking_questions(rows, questions)
        questions = _sanitize_choice_options(rows, questions)
        if sess.get("mode") == "crosstab":
            hdrs = rows[0]
            for q in questions:
                idx = q.get("index")
                if isinstance(idx, int) and 0 <= idx < len(hdrs) \
                        and str(hdrs[idx]).strip().endswith("__open"):
                    q["role"] = "open_text"
        sess["columns_detected"] = questions
        sess["column_provider"] = "direct_llm"
        sess["column_model"] = used_model
        save_session(session_id, sess)
        await audit_log(
            request, "survey", "识别题型",
            f"会话：{session_id}；识别列数：{len(questions)}",
            metadata={"session_id": session_id, "columns": len(questions)},
        )
        yield sse_event({"type": "columns_ready", "columns": _column_display_metadata(sess, questions)})
    except (asyncio.CancelledError, GeneratorExit):
        runtime_log('问卷分析', "info", "本次请求已停止，本地子任务已清理；已保存结果保留",
                    session_id=session_id, stage='列题型识别')
        raise
    except Exception as e:
        report_log_failure(session_id, error=e, prefix="识别问卷题型失败")
        yield sse_event({"type": "error", "message": str(e)})


# ── 列确认 ──────────────────────────────────────────────────────


def _column_display_metadata(sess: dict, questions: list) -> list:
    result = deepcopy(questions)
    body = (sess.get("rows") or [])[1:]
    for question in result:
        indexes = question.get("column_indexes") or [question.get("index")]
        indexes = [i for i in indexes if type(i) is int and i >= 0]
        count = sum(any(i < len(row) and row[i] is not None and str(row[i]).strip() for i in indexes) for row in body)
        question["response_count"] = count
        question["empty_column"] = count == 0
    return result


def set_survey_analysis_settings(session_id: str, report_focus: str | None = None, *, report_mode: str | None = None) -> dict:
    """Persist the report focus without changing the authority of statistics."""
    chosen_mode = report_mode or report_focus
    if chosen_mode not in {"quick", "insight", "statistics"}:
        raise HTTPException(status_code=422, detail="不支持的报告重心")
    report_focus = "statistics" if chosen_mode == "statistics" else "insight"
    sess = get_session(session_id)
    if sess.get("mode") not in {None, "", "qualitative", "standard", "survey", "quantitative", "crosstab"}:
        raise HTTPException(status_code=400, detail="只有问卷分析任务可以选择报告重心")
    if not sess.get("rows"):
        raise HTTPException(status_code=400, detail="请先上传回答数据")
    external = sess.get("stats_source") == "external_crosstab" or sess.get("mode") == "crosstab"
    if external and chosen_mode != "statistics":
        raise HTTPException(status_code=409, detail="已上传专业统计表，报告重心固定为统计解读优先；请返回上传页移除统计表")
    previous = resolve_report_mode(sess)
    if previous != chosen_mode and (
        sess.get("plan_approved_at") or sess.get("report_md") or sess.get("stats_md")
        or sess.get("report_versions") or _report_generation_lock(session_id).locked()
    ):
        raise HTTPException(status_code=409, detail="方案已确认或报告已经开始，请重新开始分析后选择报告重心")
    if previous != chosen_mode:
        # An unapproved draft belongs to its original focus and must be regenerated.
        for key in ("plan", "plan_revision_texts", "current_plan_revision_texts",
                    "preset_plan_revision_texts", "preset_analysis_focus",
                    "applied_analysis_preset_id", "applied_analysis_preset_fingerprint"):
            sess.pop(key, None)
    sess["report_focus"] = report_focus
    sess.update(mode_fields(chosen_mode))
    sess["analysis_mode"] = "quantitative" if report_focus == "statistics" else "qualitative"
    sess["mode"] = "crosstab" if external else ("quantitative" if report_focus == "statistics" else "standard")
    sess["stats_source"] = "external_crosstab" if external else "python"
    save_session(session_id, sess)
    return {key: sess[key] for key in ("report_mode", "report_focus", "pending_report_style", "analysis_mode", "mode", "stats_source")}


def set_survey_columns(session_id: str, columns: list, selected: list[str] | None = None) -> None:
    """存储用户确认后的列题型配置。"""
    sess = get_session(session_id)
    if _report_generation_lock(session_id).locked():
        raise HTTPException(status_code=409, detail="报告正在生成，暂时不能修改题目")
    from app.core.column_roles import normalize_attachment_bindings
    columns = normalize_attachment_bindings(columns)
    columns = _reconcile_matrix_ranking_questions(sess.get("rows") or [], columns)
    previous_fingerprint = str(
        sess.get("analysis_preference_fingerprint")
        or build_analysis_preset_fingerprint(sess)
        or sess.get("applied_analysis_preset_fingerprint")
        or ""
    ).strip()
    try:
        selection = selected_question_keys(columns, selected)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    fill_missing_scale_ranges(sess.get("rows") or [], columns)
    sess["confirmed_columns"] = columns
    sess["selected_question_keys"] = selection
    sess["columns_confirmed_at"] = beijing_now_iso(timespec="milliseconds")
    sess["branch_rules"] = infer_branch_rules(sess.get("rows") or [], analysis_columns(sess))
    _discard_stale_applied_analysis_preset(
        sess,
        previous_fingerprint=previous_fingerprint,
    )
    save_session(session_id, sess)


def _discard_stale_applied_analysis_preset(
    sess: dict,
    *,
    previous_fingerprint: str | None = None,
) -> bool:
    """问卷指纹变化时清除属于旧问卷的预设和修订来源。"""
    current_fingerprint = build_analysis_preset_fingerprint(sess) or ""
    tracked_fingerprint = str(
        previous_fingerprint
        if previous_fingerprint is not None
        else sess.get("analysis_preference_fingerprint")
        or sess.get("applied_analysis_preset_fingerprint")
        or ""
    ).strip()
    changed = False
    if tracked_fingerprint and tracked_fingerprint != current_fingerprint:
        sess["plan_revision_texts"] = []
        for field in (
            "applied_analysis_preset_id",
            "applied_analysis_preset_fingerprint",
            "preset_analysis_focus",
            "preset_plan_revision_texts",
            "current_plan_revision_texts",
        ):
            sess.pop(field, None)
        changed = True

    if current_fingerprint:
        if sess.get("analysis_preference_fingerprint") != current_fingerprint:
            sess["analysis_preference_fingerprint"] = current_fingerprint
            changed = True
    elif sess.pop("analysis_preference_fingerprint", None) is not None:
        changed = True
    return changed


def _ensure_branch_rules(sess: dict, *, use_sample_filter: bool = True) -> list[dict]:
    """兼容功能上线前已创建的 session，并确保 plan 始终携带确定性跳转关系。"""
    if sess.get("mode") == "crosstab":
        return []
    columns = analysis_columns(sess)
    rows = sess.get("rows") or []
    plan = sess.get("plan")
    cached = sess.get("branch_rules")
    if isinstance(plan, dict) and plan.get("sample_filter"):
        if not use_sample_filter:
            return infer_branch_rules(rows, columns)
        kept_rows, _ = survey_stats.apply_sample_filter(rows, plan)
        branch_rules = infer_branch_rules(kept_rows, columns)
    elif isinstance(cached, list):
        branch_rules = filter_cached_branch_rules(cached, columns)
        if branch_rules != cached and rows:
            # 移除无效候选后重新判断可信度，也让共有父题有机会匹配共有后续题。
            branch_rules = infer_branch_rules(rows, columns)
    else:
        branch_rules = infer_branch_rules(rows, columns)
    sess["branch_rules"] = branch_rules
    if isinstance(plan, dict):
        plan["branch_rules"] = branch_rules
    return branch_rules


def _sample_scope_previews(rows: list[list], plan: dict) -> dict:
    previews = {"part_filter_previews": survey_stats.summarize_part_filters(rows, plan)}
    if plan.get("sample_filter") or plan.get("sample_filter_warning"):
        _, summary = survey_stats.apply_sample_filter(rows, plan)
        if plan.get("sample_filter"):
            previews["sample_filter_preview"] = {key: value for key, value in summary.items() if key != "kept_row_numbers"}
        else:
            previews["sample_scope_total_rows"] = summary["kept_rows"]
    return previews


def _part_filter_log_detail(plan: dict, previews: dict) -> str:
    if not previews:
        return ""
    return "；章节筛选：" + "、".join(
        f"{plan['parts'][int(ordinal) - 1]['name']}纳入 {preview['kept_rows']} / {preview['total_rows']} 份"
        for ordinal, preview in previews.items()
    )


def _plan_scope_log_detail(plan: dict, previews: dict) -> str:
    paused = "；核对列覆盖范围待确认，已暂停自动全局筛选" if plan.get("sample_filter_warning") else ""
    return paused + _part_filter_log_detail(plan, previews["part_filter_previews"])


def _require_resolved_sample_filter_scope(plan: dict) -> None:
    if plan.get("sample_filter_warning"):
        raise HTTPException(
            status_code=400,
            detail="存在待确认的样本筛选范围冲突，请先通过修改意见明确仅筛特定模块、全局排除或暂不筛选。",
        )


def _check_sample_filter_not_empty(rows: list[list], plan: dict) -> dict | None:
    if not plan.get("sample_filter"):
        return None
    _, summary = survey_stats.apply_sample_filter(rows, plan)
    if summary["kept_rows"] == 0:
        raise HTTPException(status_code=400, detail="全局样本筛选后没有可用答卷，请调整筛选条件或取消筛选。")
    return summary


def _check_part_filters_not_empty(rows: list[list], plan: dict) -> dict:
    previews = survey_stats.summarize_part_filters(rows, plan)
    for ordinal, preview in previews.items():
        if preview["kept_rows"] == 0:
            name = plan["parts"][int(ordinal) - 1]["name"]
            raise HTTPException(
                status_code=400,
                detail=f"章节「{name}」筛选后没有可用答卷，请调整该章筛选条件或取消筛选。",
            )
    return previews


def _has_part_conditions(plan: dict) -> bool:
    return any("op" in (part.get("filter") or {}) for part in plan.get("parts") or [])


def _part_filter_scopes(plan: dict) -> dict:
    return {
        ordinal: (part.get("name"), part.get("column_indexes"), part["filter"])
        for ordinal, part in enumerate(plan.get("parts") or [], 1)
        if part.get("filter")
    }


def _set_sample_scoped_plan(sess: dict, plan: dict, branch_rules: list[dict]) -> None:
    previous_plan = sess.get("plan") or {}
    previous = previous_plan.get("sample_filter")
    current = plan.get("sample_filter")
    sess["plan"] = plan
    if (
        previous != current
        or previous_plan.get("sample_filter_warning") != plan.get("sample_filter_warning")
        or _part_filter_scopes(previous_plan) != _part_filter_scopes(plan)
    ):
        for key in ("stats_md", "stats_blocks", "open_text", "scale_distributions", "rows_fed", "plan_approved_at"):
            sess.pop(key, None)
        if previous and not current:
            sess.pop("branch_rules", None)
    plan["branch_rules"] = _ensure_branch_rules(sess) if previous or current else branch_rules


def _is_focus_capable_planning_session(sess: dict) -> bool:
    """仅标准、非定量且未预计进入大样本路径的会话启用 analysis_focus。"""
    if sess.get("mode") == "crosstab" or sess.get("analysis_mode") == "quantitative":
        return False

    confirmed = sess.get("confirmed_columns")
    columns = confirmed if isinstance(confirmed, list) and confirmed else sess.get("columns_detected")
    open_text_indexes: set[int] = set()
    for column in columns or []:
        if not isinstance(column, dict):
            continue
        if (column.get("role") or column.get("confirmed_type")) != "open_text":
            continue
        indexes = column.get("column_indexes")
        if not isinstance(indexes, list) or not indexes:
            indexes = [column.get("index")]
        open_text_indexes.update(
            index for index in indexes if type(index) is int and index >= 0
        )

    rows = sess.get("rows") or []
    for index in open_text_indexes:
        response_count = 0
        for row in rows[1:]:
            if not isinstance(row, (list, tuple)) or index >= len(row):
                continue
            value = row[index]
            if value is not None and str(value).strip():
                response_count += 1
                if response_count > LARGE_SAMPLE_THRESHOLD:
                    return False
    return True


def get_analysis_preset_offer_for_session(
    session_id: str,
    login: dict | None,
) -> dict | None:
    """查询同 owner、同问卷的可复用分析预设；异常时不阻断主流程。"""
    sess = require_session_access(session_id, login, loader=get_session)
    try:
        return get_analysis_preset_offer(
            sess,
            login,
            eligible=_is_focus_capable_planning_session(sess),
        )
    except AnalysisPresetStorageError as exc:
        runtime_log(
            "分析思路预设", "warning",
            "暂时无法读取可复用的分析思路，本次方案仍可继续",
            error=exc,
        )
        return None


def apply_analysis_preset_to_session(
    session_id: str,
    login: dict | None,
    preset_id: str,
) -> dict:
    """二次校验预设归属和问卷指纹后，将其合并进当前 session。"""
    sess = require_session_access(session_id, login, loader=get_session)
    try:
        preset = apply_analysis_preset(
            sess,
            login,
            preset_id,
            eligible=_is_focus_capable_planning_session(sess),
        )
    except AnalysisPresetStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not preset:
        raise HTTPException(
            status_code=404,
            detail="该分析预设不存在、无权访问，或已不再匹配当前问卷。",
        )
    save_session(session_id, sess)
    return preset


def report_style_options(session_id: str) -> dict:
    sess = get_session(session_id)
    if is_retired_quick_report(sess):
        raise HTTPException(status_code=409, detail="旧版逐题快速报告已停用，请使用原始数据重新生成")
    external = sess.get("stats_source") == "external_crosstab" or sess.get("mode") == "crosstab"
    allowed = not external and sess.get("mode") in {None, "", "qualitative", "standard", "survey", "quantitative"}
    return {"quick_enabled": allowed, "report_style": "full",
            "report_mode": resolve_report_mode(sess), "fixed_mode": "statistics" if external else None,
            "postwrite_opening_sections": list(postwrite_config.POSTWRITE_OPENING_SECTIONS)
                if (not normalize_report_versions(sess) and _use_postwrite_engine(sess)) else []}


def _validate_report_style(value) -> str:
    if value != "full":
        raise HTTPException(status_code=400, detail="不支持的报告正文样式")
    return "full"


def confirm_survey_plan(
    session_id: str,
    login: dict | None,
    *, report_style: str = "full", plan: dict | None = None,
) -> dict:
    """确认当前方案，并在适用时保存同问卷可复用分析预设。"""
    sess = require_session_access(session_id, login, loader=get_session)
    if _report_generation_lock(session_id).locked():
        raise HTTPException(status_code=409, detail="报告正在生成，不能修改报告模式")
    chosen = resolve_report_mode(sess)
    _validate_report_style(report_style)
    rows = sess.get("rows") or []
    current_plan = sess.get("plan") or {}
    _require_resolved_sample_filter_scope(current_plan)
    repaired = fill_missing_scale_ranges(rows, sess.get("confirmed_columns") or [])
    if plan is not None:
        _require_resolved_sample_filter_scope(plan)
        try:
            confirmed_plan = survey_plan.validate_manual_plan(plan, analysis_columns(sess), len(rows[0]) if rows else 0)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if any(
            confirmed_plan.get(key) != current_plan.get(key)
            for key in ("sample_filter", "sample_filter_warning")
        ):
            raise HTTPException(status_code=409, detail="全局样本筛选已变化，请重新查看方案后确认。")
    else:
        confirmed_plan = current_plan
        # 未随请求提交方案时，沿用已展开的旧方案，只同步本次补齐的量程。
        if repaired:
            for column in confirmed_plan.get("columns") or []:
                if column.get("role") in ("scale", "matrix_scale") and column.get("index") in repaired:
                    column["min"], column["max"] = repaired[column["index"]]
    if (confirmed_plan.get("sample_filter") or _has_part_conditions(confirmed_plan)) and (
        sess.get("mode") == "crosstab" or sess.get("stats_source") == "external_crosstab"
    ):
        raise HTTPException(status_code=400, detail="外部跑数表无法按答卷重新统计，请在上传前统一样本范围。")
    _check_sample_filter_not_empty(rows, confirmed_plan)
    _check_part_filters_not_empty(rows, confirmed_plan)
    sess.update(mode_fields(chosen))
    if plan is not None:
        _set_sample_scoped_plan(sess, confirmed_plan, _ensure_branch_rules(sess))
    elif confirmed_plan.get("sample_filter"):
        _ensure_branch_rules(sess)
    sess["plan_approved_at"] = beijing_now_iso(timespec="milliseconds")
    save_session(session_id, sess)
    try:
        preset = save_analysis_preset(
            sess,
            login,
            eligible=_is_focus_capable_planning_session(sess),
        )
    except AnalysisPresetStorageError as exc:
        runtime_log(
            "分析思路预设", "warning",
            "方案已经确认，但分析思路没有保存成可复用预设",
            error=exc,
        )
        return {
            "approved": True,
            "preset_saved": False,
            "warning": "方案已确认，但本次分析思路没有成功保存为可复用预设。",
        }
    return {
        "approved": True,
        "preset_saved": bool(preset),
        "preset_id": (preset or {}).get("id", ""),
    }


def _report_completion_timing(
    sess: dict,
    *,
    completed_at: datetime | None = None,
) -> dict:
    """Build persisted wall-clock timing from plan approval to report completion."""
    finished = parse_to_beijing(completed_at) or beijing_now()
    result = {
        "report_completed_at": finished.isoformat(timespec="milliseconds"),
    }
    approved_text = str(sess.get("plan_approved_at") or "").strip()
    approved = parse_to_beijing(approved_text)
    if approved is None:
        return result
    result["plan_approved_at"] = approved_text
    result["report_duration_seconds"] = max(
        0,
        int(round((finished - approved).total_seconds())),
    )
    return result


def save_qualitative_context(
    session_id: str,
    ctx: QualitativeContextRequest,
    login: dict | None = None,
) -> dict | None:
    """存储数据确认上下文，并在问卷提醒开启时查找匹配的成功历史报告。"""
    sess = require_session_access(session_id, login, loader=get_session)
    _assign_session_owner(sess, login)
    if hasattr(ctx, "model_dump"):
        submitted = ctx.model_dump(exclude_unset=True)
    else:
        submitted = ctx.dict(exclude_unset=True)
    current = sess.get("qualitative_context")
    merged = dict(current) if isinstance(current, dict) else {}
    merged.update(submitted)
    for field in ("problem", "key_concerns", "target_users", "analysis_approach"):
        merged.setdefault(field, "")
    sess["qualitative_context"] = merged
    save_session(session_id, sess)
    if not get_app_settings().get("survey_duplicate_reminder_enabled", True):
        return None
    return find_exact_survey_duplicate_report(sess, login)


def prepare_duplicate_report_rerun(
    session_id: str,
    login: dict | None,
    *,
    history_id: str,
    instruction: str = "",
    base_version: int | None = None,
) -> dict:
    """Bind a fresh exact-match upload to one existing history card for rerun."""
    sess = require_session_access(session_id, login, loader=get_session)
    _assign_session_owner(sess, login)
    if not sess.get("rows") or not isinstance(sess.get("confirmed_columns"), list):
        raise HTTPException(status_code=400, detail="请先完成数据与题型确认")
    if sess.get("report_md") or normalize_report_versions(sess):
        raise HTTPException(status_code=409, detail="当前任务已经生成过报告，不能改为历史重跑")

    target_id = str(history_id or "").strip()
    if not target_id:
        raise HTTPException(status_code=400, detail="缺少原报告编号")
    if _report_rerun_target_lock(target_id).locked():
        raise HTTPException(status_code=409, detail="原报告正在重新生成，请稍后再试")

    entry = find_exact_survey_duplicate_entry(sess, login, target_id)
    if not entry:
        raise HTTPException(
            status_code=409,
            detail="原报告与当前上传数据或确认信息不再完全一致，请重新确认。",
        )
    plan = entry.get("plan")
    if not isinstance(plan, dict) and resolve_report_mode(entry) != "quick":
        raise HTTPException(status_code=409, detail="原报告缺少可复用的分析方案")

    try:
        versions = normalize_report_versions(entry)
        if machine_version_count(versions) >= MAX_REPORT_VERSIONS:
            raise HTTPException(
                status_code=409,
                detail=f"报告版本已达上限（{MAX_REPORT_VERSIONS} 个），请先删除一个旧版本。",
            )
        base_snapshot = resolve_report_version(entry, base_version)
        resolved_base = base_snapshot["version"]
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if resolve_report_mode(sess) != resolve_report_mode(base_snapshot):
        raise HTTPException(status_code=409, detail="所选版本与当前报告模式不一致")
    if resolve_report_mode(base_snapshot) == "quick":
        frozen = base_snapshot.get("input_snapshot") or {}
        if not is_postwrite(base_snapshot) or frozen.get("source_fingerprint") != source_fingerprint(sess["rows"]):
            raise HTTPException(status_code=409, detail="当前数据与所选快速报告版本不一致")
    if base_snapshot.get("input_snapshot"):
        sess = inherit_report_inputs(sess, base_snapshot)
        plan = sess.get("plan")
    else:
        sess.update(mode_fields(resolve_report_mode(base_snapshot)))
        if sess.get("mode") != "crosstab":
            sess["analysis_mode"] = "quantitative" if resolve_report_mode(base_snapshot) == "statistics" else "qualitative"
    report_style = _validate_report_style(base_snapshot.get("report_style", "full"))
    supplement = str(instruction or "").strip()
    version_instruction = supplement or DEFAULT_RERUN_VERSION_INSTRUCTION
    target_version = _next_version_number(entry, versions)
    sess["plan"] = deepcopy(plan)
    if isinstance(plan, dict) and isinstance(plan.get("branch_rules"), list):
        sess["branch_rules"] = deepcopy(plan["branch_rules"])
    sess.update({
        "pending_report_style": report_style,
        "rerun_target_history_id": target_id,
        "rerun_base_version": resolved_base,
        "rerun_supplement": supplement,
        "rerun_instruction": version_instruction,
        "rerun_target_version": target_version,
        "rerun_prepared_at": beijing_now_iso(),
    })
    save_session(session_id, sess)
    return {
        "ok": True,
        "session_id": session_id,
        "history_id": target_id,
        "base_version": resolved_base,
        "instruction": version_instruction,
        "target_version": target_version,
        "skip_plan": True,
        "report_mode": resolve_report_mode(sess),
        "report_style": report_style,
        "plan": deepcopy(plan),
        "headers": sess["rows"][0],
        **_sample_scope_previews(sess["rows"], plan or {}),
    }


# ── 方案生成 SSE ────────────────────────────────────────────────


def _save_plan_with_model_snapshot(session_id: str, sess: dict) -> None:
    """Keep planning provenance separate from existing report recovery data."""
    metadata = {}
    record_model_snapshot(metadata)
    if metadata:
        sess.setdefault("llm_model_stage_snapshots", {})["plan"] = metadata
    save_session(session_id, sess)
    if metadata:
        version = metadata["llm_model_snapshot"]["version"]
        runtime_log(
            "问卷报告", "info", "本次规划配置已随方案保存",
            session_id=session_id, stage="方案规划", model=sess.get("planner_model"),
            **{"配置版本": f"v{version}" if version else "环境默认 v0"},
        )


@log_survey_stream("plan")
@model_operation(budget_key=lambda args: business_model_key("plan", get_session(args["session_id"])))
async def plan_stream(session_id: str, request: Request):
    """分析方案生成 SSE 流程（async generator）。"""
    sess = get_session(session_id)
    if _discard_stale_applied_analysis_preset(sess):
        save_session(session_id, sess)
    rows = sess.get("rows")
    confirmed_columns = analysis_columns(sess)
    branch_rules = _ensure_branch_rules(sess, use_sample_filter=False)
    is_crosstab = sess.get("mode") == "crosstab"
    qualitative_context = sess.get("qualitative_context")
    analysis_focus_enabled = _is_focus_capable_planning_session(sess)
    reused_analysis_focus = sess.get("preset_analysis_focus")
    reused_revision_texts = (
        sess.get("plan_revision_texts")
        if sess.get("applied_analysis_preset_id")
        else []
    )
    planning_context = (
        qualitative_context
        if sess.get("analysis_mode") != "quantitative"
        else None
    )
    has_sample_filter_context = any(
        str((qualitative_context or {}).get(key) or "").strip()
        for key in ("analysis_approach", "problem", "key_concerns", "target_users")
    )
    try:
        if is_crosstab:
            cols = confirmed_columns or []
            open_names = [c["name"] for c in cols if c.get("role") == "open_text"]
            avail = sess.get("crosstab_questions", [])
            query = _build_crosstab_planner_query(
                sess.get("questionnaire_text", ""),
                avail,
                open_names,
                qualitative_context,
            )
            system_prompt = _get_crosstab_planner_system_prompt()
            models = (LLM_PLANNER_MODEL, *LLM_PLANNER_FALLBACK_MODELS)
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": query},
            ]
            answer = ""
            used_model = ""
            async with aclosing(_run_direct_llm(
                messages,
                models=models,
                max_tokens=LLM_PLANNER_MAX_TOKENS,
                reasoning_effort=LLM_PLANNER_REASONING or None,
                task_key=business_model_key("plan", sess),
            )) as _direct_stream:
                async for event, result in _direct_stream:
                    if event:
                        yield event
                    if result:
                        answer, used_model = result
            for event in _content_events(answer):
                yield event
            ctp, err = survey_plan.parse_crosstab_plan(answer)
            if not ctp:
                yield sse_event({"type": "progress", "message": "方案格式校验中，正在修订输出…"})
                retry_messages = _json_repair_messages(
                    system_prompt,
                    query,
                    answer,
                    err,
                    "请只输出一个含 parts 和 open_questions 的 JSON 对象，"
                    "用 ```json``` 围栏，不要解释文字。",
                )
                retry_answer = ""
                async with aclosing(_run_direct_llm(
                    retry_messages,
                    models=models,
                    max_tokens=LLM_PLANNER_MAX_TOKENS,
                    reasoning_effort=LLM_PLANNER_REASONING or None,
                    task_key=business_model_key("plan", sess),
                )) as _direct_stream:
                    async for event, result in _direct_stream:
                        if event:
                            yield event
                        if result:
                            retry_answer, used_model = result
                ctp, err = survey_plan.parse_crosstab_plan(retry_answer)
            if not ctp:
                yield sse_event({"type": "error", "message": f"章节大纲解析失败：{err}"}); return
            ctp = _normalize_plan_display_texts(ctp)
            plan = {
                "mode": "crosstab",
                "columns": cols,
                "parts": ctp["parts"],
                "open_questions": ctp["open_questions"],
                "cross_tabs": [],
            }
            sess["plan"] = plan
            sess["planner_conv_id"] = ""
            sess["planner_provider"] = "direct_llm"
            sess["planner_model"] = used_model
            _save_plan_with_model_snapshot(session_id, sess)
            card_text = _render_crosstab_plan_card(plan)
            await audit_log(
                request, "survey", "生成章节大纲",
                f"会话：{session_id}；章节数：{len(plan['parts'])}",
                metadata={"session_id": session_id, "parts": len(plan["parts"]), "mode": "crosstab"},
            )
            yield sse_event({
                "type": "plan_ready", "plan": plan, "card_text": card_text, "headers": rows[0],
                "part_filter_previews": {},
            })
            return

        if confirmed_columns:
            planner_query = _build_planner_query_with_confirmed(
                rows,
                confirmed_columns,
                qualitative_context=planning_context,
                branch_rules=branch_rules,
                analysis_focus_enabled=analysis_focus_enabled,
                reused_analysis_focus=reused_analysis_focus,
                reused_revision_texts=reused_revision_texts,
                sample_filter_context=qualitative_context,
            )
        else:
            planner_query = (
                _build_planner_sample(rows)
                + "\n\n"
                + _get_planner_extra()
                + _build_business_context_block(
                    planning_context,
                    "用于辅助规划章节结构和分析重点",
                )
                + (
                    _build_analysis_approach_block(
                        planning_context,
                        "必须转译为 plan.analysis_focus",
                    )
                    if analysis_focus_enabled else ""
                )
                + (
                    _build_reused_analysis_preset_block(
                        reused_analysis_focus,
                        reused_revision_texts,
                    )
                    if analysis_focus_enabled else ""
                )
                + _build_analysis_focus_mode_block(analysis_focus_enabled)
                + _SAMPLE_FILTER_RUNTIME_RULE
            )

        system_prompt = (
            _get_survey_planner_system_prompt()
            + _build_analysis_focus_mode_block(analysis_focus_enabled)
            + _SAMPLE_FILTER_RUNTIME_RULE
        )
        models = (LLM_PLANNER_MODEL, *LLM_PLANNER_FALLBACK_MODELS)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": planner_query},
        ]
        full_answer = ""
        used_model = ""
        async with aclosing(_run_direct_llm(
            messages,
            models=models,
            max_tokens=LLM_PLANNER_MAX_TOKENS,
            reasoning_effort=LLM_PLANNER_REASONING or None,
            task_key=business_model_key("plan", sess),
        )) as _direct_stream:
            async for event, result in _direct_stream:
                if event:
                    yield event
                if result:
                    full_answer, used_model = result
        for event in _content_events(full_answer):
            yield event
        headers = rows[0]
        plan, err = survey_plan.parse_plan_from_llm(
            full_answer,
            len(headers),
            require_analysis_focus=analysis_focus_enabled,
            ignore_analysis_focus=not analysis_focus_enabled,
            ignore_sample_filter=not has_sample_filter_context,
            allow_confirmed_multi_subject=False,
            confirmed_columns=confirmed_columns,
        )

        if not plan:
            yield sse_event({"type": "progress", "message": "方案格式校验中，正在修订输出…"})
            retry_messages = _json_repair_messages(
                system_prompt,
                planner_query,
                full_answer,
                err,
                "请严格按 JSON schema 重新输出完整 plan，不要附加解释文字。",
            )
            retry_answer = ""
            async with aclosing(_run_direct_llm(
                retry_messages,
                models=models,
                max_tokens=LLM_PLANNER_MAX_TOKENS,
                reasoning_effort=LLM_PLANNER_REASONING or None,
                task_key=business_model_key("plan", sess),
            )) as _direct_stream:
                async for event, result in _direct_stream:
                    if event:
                        yield event
                    if result:
                        retry_answer, used_model = result
            plan, err = survey_plan.parse_plan_from_llm(
                retry_answer,
                len(headers),
                require_analysis_focus=analysis_focus_enabled,
                ignore_analysis_focus=not analysis_focus_enabled,
                ignore_sample_filter=not has_sample_filter_context,
                allow_confirmed_multi_subject=False,
                confirmed_columns=confirmed_columns,
            )

        if not plan:
            yield sse_event({"type": "error", "message": f"方案解析失败：{err}"}); return
        plan = _normalize_plan_display_texts(plan)

        if confirmed_columns:
            plan = survey_plan.merge_confirmed_into_plan(plan, confirmed_columns)
        if not analysis_focus_enabled:
            plan.pop("analysis_focus", None)
        _set_sample_scoped_plan(sess, plan, branch_rules)
        sess["planner_conv_id"] = ""
        sess["planner_provider"] = "direct_llm"
        sess["planner_model"] = used_model
        _save_plan_with_model_snapshot(session_id, sess)
        card_text = survey_plan.render_plan_for_user(plan, headers)
        previews = _sample_scope_previews(rows, plan)
        await audit_log(
            request, "survey", "生成分析方案",
            f"会话：{session_id}；Part 数：{len(plan.get('parts', []))}" + _plan_scope_log_detail(plan, previews),
            metadata={"session_id": session_id, "parts": len(plan.get("parts", []))},
        )
        yield sse_event({
            "type": "plan_ready", "plan": plan, "card_text": card_text, "headers": headers,
            **previews,
        })
    except (asyncio.CancelledError, GeneratorExit):
        runtime_log('问卷分析', "info", "本次请求已停止，本地子任务已清理；已保存结果保留",
                    session_id=session_id, stage='方案规划')
        raise
    except Exception as e:
        report_log_failure(session_id, error=e, prefix="生成分析方案失败")
        yield sse_event({"type": "error", "message": str(e)})


# ── 方案修订 SSE ────────────────────────────────────────────────


def _record_successful_plan_revision(sess: dict, user_text: str) -> None:
    """保留成功修订的完整原文，供同问卷后续任务复用。"""
    text = str(user_text or "").strip()
    if not text:
        return
    revisions = [
        str(item).strip()
        for item in (sess.get("plan_revision_texts") or [])
        if str(item).strip()
    ]
    if not revisions or revisions[-1] != text:
        revisions.append(text)
    sess["plan_revision_texts"] = revisions
    current_revisions = [
        str(item).strip()
        for item in (sess.get("current_plan_revision_texts") or [])
        if str(item).strip()
    ]
    if not current_revisions or current_revisions[-1] != text:
        current_revisions.append(text)
    sess["current_plan_revision_texts"] = current_revisions
    fingerprint = build_analysis_preset_fingerprint(sess)
    if fingerprint:
        sess["analysis_preference_fingerprint"] = fingerprint


@log_survey_stream("plan_revision")
@model_operation(budget_key=lambda args: business_model_key("plan", get_session(args["session_id"])))
async def plan_revision_stream(session_id: str, user_text: str, request: Request):
    """方案修订 SSE 流程（async generator）。"""
    sess = get_session(session_id)
    branch_rules = _ensure_branch_rules(sess)
    plan = sess.get("plan")
    rows = sess.get("rows")
    try:
        if sess.get("mode") == "crosstab":
            cols = sess.get("confirmed_columns") or []
            open_names = [c["name"] for c in cols if c.get("role") == "open_text"]
            rev_q = _build_crosstab_plan_revision_query(
                sess.get("questionnaire_text", ""),
                sess.get("crosstab_questions", []),
                open_names,
                plan.get("parts", []),
                user_text,
                sess.get("qualitative_context"),
            )
            system_prompt = _get_crosstab_planner_system_prompt()
            models = (LLM_PLANNER_MODEL, *LLM_PLANNER_FALLBACK_MODELS)
            answer = ""
            used_model = ""
            async with aclosing(_run_direct_llm(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": rev_q},
                ],
                models=models,
                max_tokens=LLM_PLANNER_MAX_TOKENS,
                reasoning_effort=LLM_PLANNER_REASONING or None,
                task_key=business_model_key("plan", sess),
            )) as _direct_stream:
                async for event, result in _direct_stream:
                    if event:
                        yield event
                    if result:
                        answer, used_model = result
            for event in _content_events(answer):
                yield event
            ctp, err = survey_plan.parse_crosstab_plan(answer)
            if not ctp:
                yield sse_event({"type": "progress", "message": "方案格式校验中，正在修订输出…"})
                retry_messages = _json_repair_messages(
                    system_prompt,
                    rev_q,
                    answer,
                    err,
                    "请只输出一个含 parts 和 open_questions 的 JSON 对象，"
                    "用 ```json``` 围栏，不要解释文字。",
                )
                retry_answer = ""
                async with aclosing(_run_direct_llm(
                    retry_messages,
                    models=models,
                    max_tokens=LLM_PLANNER_MAX_TOKENS,
                    reasoning_effort=LLM_PLANNER_REASONING or None,
                    task_key=business_model_key("plan", sess),
                )) as _direct_stream:
                    async for event, result in _direct_stream:
                        if event:
                            yield event
                        if result:
                            retry_answer, used_model = result
                ctp, err = survey_plan.parse_crosstab_plan(retry_answer)
            if not ctp:
                yield sse_event({"type": "error", "message": f"修订章节大纲解析失败：{err}"}); return
            ctp = _normalize_plan_display_texts(ctp)
            new_plan = dict(plan)
            new_plan["parts"] = ctp["parts"]
            new_plan["open_questions"] = ctp["open_questions"]
            sess["plan"] = new_plan
            sess["planner_conv_id"] = ""
            sess["planner_provider"] = "direct_llm"
            sess["planner_model"] = used_model
            _record_successful_plan_revision(sess, user_text)
            _save_plan_with_model_snapshot(session_id, sess)
            card_text = _render_crosstab_plan_card(new_plan)
            await audit_log(
                request, "survey", "修订章节大纲",
                f"会话：{session_id}；修改意见：{_short_text(user_text)}",
                metadata={"session_id": session_id, "mode": "crosstab"},
            )
            yield sse_event({
                "type": "plan_ready", "plan": new_plan, "card_text": card_text, "headers": rows[0],
                "part_filter_previews": {},
            })
            return

        headers = rows[0]
        qualitative_context = sess.get("qualitative_context")
        analysis_focus_enabled = _is_focus_capable_planning_session(sess)
        planning_context = (
            qualitative_context
            if sess.get("analysis_mode") != "quantitative"
            else None
        )
        require_analysis_focus = analysis_focus_enabled
        confirmed_columns = analysis_columns(sess)
        revision_query = _build_plan_revision_query(
            plan,
            headers,
            sess.get("confirmed_columns", []),
            user_text,
            qualitative_context=planning_context,
            branch_rules=branch_rules,
            require_analysis_focus=require_analysis_focus,
            sample_filter_context=qualitative_context,
        )
        system_prompt = (
            _get_survey_planner_system_prompt()
            + _build_analysis_focus_mode_block(analysis_focus_enabled)
            + _SAMPLE_FILTER_RUNTIME_RULE
        )
        models = (LLM_PLANNER_MODEL, *LLM_PLANNER_FALLBACK_MODELS)
        full_answer = ""
        used_model = ""
        async with aclosing(_run_direct_llm(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": revision_query},
            ],
            models=models,
            max_tokens=LLM_PLANNER_MAX_TOKENS,
            reasoning_effort=LLM_PLANNER_REASONING or None,
            task_key=business_model_key("plan", sess),
        )) as _direct_stream:
            async for event, result in _direct_stream:
                if event:
                    yield event
                if result:
                    full_answer, used_model = result
        for event in _content_events(full_answer):
            yield event
        prior_plan = sess.get("plan") or {}
        require_confirmation = bool(
            prior_plan.get("sample_filter_warning")
            or (prior_plan.get("sample_filter") or {}).get("confirmed_multi_subject")
        )
        new_plan, err = survey_plan.parse_plan_from_llm(
            full_answer,
            len(headers),
            require_analysis_focus=require_analysis_focus,
            ignore_analysis_focus=not analysis_focus_enabled,
            require_confirmation_for_global=require_confirmation,
            confirmed_columns=confirmed_columns,
        )
        if not new_plan:
            retry_messages = _json_repair_messages(
                system_prompt,
                revision_query,
                full_answer,
                err,
                "请修正并只返回符合 schema 的完整 plan JSON 对象。",
            )
            yield sse_event({"type": "progress", "message": "方案格式校验中，正在修订输出…"})
            yield sse_event({"type": "chunk", "content": "\n\n正在按严格 JSON 格式重新修订方案...\n"})
            retry_answer = ""
            async with aclosing(_run_direct_llm(
                retry_messages,
                models=models,
                max_tokens=LLM_PLANNER_MAX_TOKENS,
                reasoning_effort=LLM_PLANNER_REASONING or None,
                task_key=business_model_key("plan", sess),
            )) as _direct_stream:
                async for event, result in _direct_stream:
                    if event:
                        yield event
                    if result:
                        retry_answer, used_model = result
            new_plan, err = survey_plan.parse_plan_from_llm(
                retry_answer,
                len(headers),
                require_analysis_focus=require_analysis_focus,
                ignore_analysis_focus=not analysis_focus_enabled,
                require_confirmation_for_global=require_confirmation,
                confirmed_columns=confirmed_columns,
            )
        if not new_plan:
            yield sse_event({"type": "error", "message": f"修订方案解析失败：{err}"}); return
        new_plan = _normalize_plan_display_texts(new_plan)

        if confirmed_columns:
            new_plan = survey_plan.merge_confirmed_into_plan(new_plan, confirmed_columns)
        if not analysis_focus_enabled:
            new_plan.pop("analysis_focus", None)
        _set_sample_scoped_plan(sess, new_plan, branch_rules)
        sess["planner_conv_id"] = ""
        sess["planner_provider"] = "direct_llm"
        sess["planner_model"] = used_model
        _record_successful_plan_revision(sess, user_text)
        _save_plan_with_model_snapshot(session_id, sess)
        card_text = survey_plan.render_plan_for_user(new_plan, headers)
        previews = _sample_scope_previews(rows, new_plan)
        await audit_log(
            request, "survey", "修订分析方案",
            f"会话：{session_id}；修改意见：{_short_text(user_text)}" + _plan_scope_log_detail(new_plan, previews),
            metadata={"session_id": session_id},
        )
        yield sse_event({
            "type": "plan_ready", "plan": new_plan, "card_text": card_text, "headers": headers,
            **previews,
        })
    except (asyncio.CancelledError, GeneratorExit):
        runtime_log('问卷分析', "info", "本次请求已停止，本地子任务已清理；已保存结果保留",
                    session_id=session_id, stage='方案修订')
        raise
    except Exception as e:
        report_log_failure(session_id, error=e, prefix="修订分析方案失败")
        yield sse_event({"type": "error", "message": str(e)})


# ── 统计计算 ────────────────────────────────────────────────────


@model_operation
async def compute_survey_stats(session_id: str, request: Request, *, checkpoints=None) -> str:
    """计算统计数据，写入 session，返回 stats_md。"""
    sess = get_session(session_id)
    plan = sess.get("plan")
    rows = sess.get("rows")
    if not plan or not rows:
        raise HTTPException(status_code=400, detail="会话状态丢失")
    _require_resolved_sample_filter_scope(plan)
    loop = asyncio.get_event_loop()
    stats_source = sess.get("stats_source") or (
        "external_crosstab" if sess.get("mode") == "crosstab" else "python"
    )
    if (plan.get("sample_filter") or _has_part_conditions(plan)) and stats_source == "external_crosstab":
        raise HTTPException(status_code=400, detail="外部跑数表无法按答卷重新统计，请在上传前统一样本范围。")
    filter_summary = _check_sample_filter_not_empty(rows, plan)
    part_previews = _check_part_filters_not_empty(rows, plan)
    _ensure_branch_rules(sess)
    if stats_source == "external_crosstab":
        stats_md = sess.get("crosstab_md", "")
        scale_distributions = []
        open_text = await loop.run_in_executor(None, survey_stats.collect_open_text, rows, plan)
        stats_blocks = crosstab_parser.structured_tables(
            sess.get("crosstab_parsed") or {},
        )
    else:
        stats_md, open_text = await loop.run_in_executor(None, survey_stats.compute, rows, plan)
        stats_blocks = survey_stats.structured_tables(stats_md)
        scale_distributions = await asyncio.to_thread(prepare_scale_distributions, rows, plan)
    sess["stats_md"] = stats_md
    sess["stats_blocks"] = stats_blocks
    sess["scale_distributions"] = scale_distributions
    sess["stats_source"] = stats_source
    sess["open_text"] = open_text
    sess["rows_fed"] = False
    if checkpoints is not None:
        checkpoints.put("stats", {key: sess[key] for key in STATS_FIELDS})
        checkpoints.apply(sess)
    save_session(session_id, sess)
    count = filter_summary["kept_rows"] if filter_summary else max(0, len(rows) - 1)
    scope = f"；全局筛选排除：{filter_summary['excluded_rows']} 份" if filter_summary else ""
    scope += _part_filter_log_detail(plan, part_previews)
    await audit_log(
        request, "survey", "计算统计",
        f"会话：{session_id}；样本行数：{count}{scope}",
        metadata={"session_id": session_id, "rows": count},
    )
    return stats_md


# ── 报告生成 SSE ────────────────────────────────────────────────


def _content_events(text: str, chunk_size: int = 1200):
    """把已完整生成的原子结果分块推给前端，避免单个 SSE 事件过大。"""
    for start in range(0, len(text), chunk_size):
        yield sse_event({"type": "chunk", "content": text[start:start + chunk_size]})


_PART_MENTION_REPAIR_TIMEOUT_SECONDS = 60
_PART_STATS_TABLE_REPAIR_TIMEOUT_SECONDS = 60


async def _repair_part_mentions(
    original: str,
    *,
    part_title: str,
    part_index: int,
    part_stats: str,
    part_viewpoint_stats_md: str,
    quantitative_first: bool,
    messages: list[dict],
    writer_round,
    run_id: str,
):
    """只尝试一次补行；用原稿校验候选是否仅插入了缺失字段。"""
    if quantitative_first or not (
        "[QVIEW:" in part_viewpoint_stats_md or "[RVIEW:" in part_viewpoint_stats_md
    ):
        yield "result", original
        return
    viewpoint_count, missing_count = count_missing_viewpoint_mentions(original)
    if not missing_count:
        yield "result", original
        return

    started = time.monotonic()
    query = _build_writer_part_mention_repair_query(part_title, missing_count)
    input_chars = len(query) + sum(len(message["content"]) for message in messages)
    candidate = ""
    remaining_count = None
    adopted = False
    try:
        async with aclosing(writer_round(
            query,
            messages=messages,
            step="part_mention_repair",
            part_index=part_index,
        )) as events:
            async for event in events:
                yield "event", event
        candidate = str(writer_round.out or "")
        candidate = validate_single_part(candidate, part_title)
        _, remaining_count = count_missing_viewpoint_mentions(candidate)
        if part_stats and part_stats in candidate:
            reason = "补修稿夹带系统统计块"
        elif remaining_count >= missing_count:
            reason = "提及情况漏项未减少"
        else:
            reason = "补修稿改动超出了缺失的提及情况行"
            original_lines = iter(original.strip().splitlines())
            expected_line = next(original_lines, None)
            inserted_count = 0
            for line in candidate.splitlines():
                if line == expected_line:
                    expected_line = next(original_lines, None)
                elif line.strip().startswith("- **提及情况：** "):
                    inserted_count += 1
                else:
                    break
            else:
                if expected_line is None and inserted_count == missing_count - remaining_count:
                    adopted = True
                    reason = "已补充独立提及情况行"
    except TimeoutError:
        reason = "补修等待超时"
    except ValueError:
        reason = "补修稿未通过章节结构校验，或模型调用未成功返回有效文本"
    except Exception as exc:
        reason = f"补修调用失败（{type(exc).__name__}）"

    runtime_log(
        "报告观点校验", "info" if adopted else "warning",
        "已采用章节提及情况补修稿" if adopted else "章节提及情况补修未采用，已保留原稿继续生成",
        run_id=run_id, part_index=part_index, step="part_mention_repair",
        elapsed_seconds=round(time.monotonic() - started, 3),
        timeout_seconds=_PART_MENTION_REPAIR_TIMEOUT_SECONDS, logical_calls=1,
        input_chars=input_chars, output_chars=len(candidate),
        viewpoint_blocks=viewpoint_count, missing_before=missing_count,
        missing_after=remaining_count if adopted else missing_count,
        candidate_missing=remaining_count, reason=reason,
    )
    yield "result", candidate if adopted else original


async def _direct_writer_round(
    messages: list[dict],
    query: str,
    *,
    on_attempt_event=None,
    task_key: str | None = None,
) -> tuple[str, str]:
    """直连 LLM 完成一轮写作；成功后才把本轮加入本地对话历史。"""
    user_message = {"role": "user", "content": query}
    answer, model = await call_model(collect_chat_completion, task_key or business_model_key("report"),
        prepare_glossary_messages([*messages, user_message]),
        on_attempt_event=on_attempt_event,
    )
    answer = normalize_glossary_terms(answer)
    messages.extend([
        user_message,
        {"role": "assistant", "content": answer},
    ])
    return answer, model


def _build_qa_context(source: dict, report_md: str) -> str:
    return qa_workbench.current_context({**source, "report_md": report_md, "qa_context_md": ""})


def _build_direct_qa_messages(
    source: dict,
    question: str,
    qa_context: str,
) -> list[dict]:
    """把持久化的业务上下文和历史问答转换为标准 LLM messages。"""
    messages = [
        {"role": "system", "content": _get_report_qa_system_prompt()},
        {"role": "user", "content": qa_context},
    ]
    messages.extend(qa_workbench.recent_messages(source))
    options = _qa_scale_options(source)
    if options or _requested_qa_chart(question):
        messages.append({"role": "system", "content": (
            "当用户要求生成量表对比表、箱型图、分值堆叠图或均值柱状图时，只返回 JSON，"
            '格式为 {"qa_chart":{"question_ids":["目录中的ID"],"view":"boxplot"}}，'
            'view 可选 boxplot、rating_stacked、vertical_bar。只使用同一个 Part、同一量程的已列题目。'
            "Python 已保存可用量表的四分位数、须线和离群值，会生成表格与图表。"
            "只要题目和样本范围明确就返回 ID，数值和可用视图由 Python 决定。"
            '需要新分组、样本筛选、其他统计口径或题目无法唯一识别时，返回 {"qa_chart":null}。'
            "不要自行计算或生成量表对比数字。普通文字追问继续按原要求回答。\n"
            f"当前版本的可用量表与图表能力：{describe_scale_options(options, include_capabilities=True)}"
        )})
    messages.append({"role": "user", "content": question.strip()})
    return messages


async def _answer_qa_direct(
    source: dict,
    question: str,
) -> tuple[str, str, str]:
    """通过统一直连模型链回答报告追问，并返回实际使用的模型。"""
    qa_context = source.get("_thin_context") or qa_workbench.current_context(source)
    models = (LLM_QA_MODEL, *LLM_QA_FALLBACK_MODELS)
    answer, model = await call_model(collect_chat_completion, business_model_key("qa", source),
        prepare_glossary_messages(
            _build_direct_qa_messages(source, question, qa_context)
        ),
        models=models,
        max_tokens=LLM_QA_MAX_TOKENS,
        reasoning_effort=LLM_QA_REASONING or None,
        **({"on_attempt_event": source["_qa_attempt"]} if source.get("_qa_attempt") else {}),
    )
    return normalize_glossary_terms(answer), model, qa_context


def _qa_scale_options(source: dict) -> dict:
    frozen = source.get("input_snapshot") or {}
    partial_source = frozen.get("partial_rerun_source") or {}
    if not frozen:
        legacy_source = source.get("partial_rerun_source")
        if (isinstance(legacy_source, dict)
                and (source.get("analysis_artifacts") or {}).get("source_fingerprint") == legacy_source.get("source_fingerprint")
                and verify_partial_rerun_source(legacy_source)):
            partial_source = legacy_source
            frozen = {"plan": source.get("plan")}
        elif not source.get("report_versions") and source.get("version") in (None, 1):
            return scale_options(source.get("scale_distributions") or [], source.get("plan") or {})
    return scale_options(
        frozen.get("scale_distributions") or partial_source.get("scale_distributions") or [],
        frozen.get("plan") or {},
        partial_source.get("comparison_catalog") or [],
    )


def _requested_qa_chart(question: str) -> str:
    if re.search(r"(?:如何|怎么)(?:读|看)|(?:解释|解读|说明)(?:一下)?(?:这个|这张|上面)?(?:箱|柱|堆叠|对比)", question):
        return ""
    for pattern, chart_type in (
        (r"箱[型形线]图|box\s*plot", "boxplot"),
        (r"堆叠图|stacked\s*(?:bar|chart)", "rating_stacked"),
        (r"柱状图|条形图|对比图|bar\s*chart", "vertical_bar"),
    ):
        if re.search(pattern, question, flags=re.I):
            return chart_type
    return ""


async def _finalize_qa_charts(source: dict, question: str, answer: str) -> tuple[str, dict | None]:
    options = _qa_scale_options(source)
    view = _requested_qa_chart(question)
    raw = re.sub(r"\A\s*\x60{3}(?:json)?\s*|\s*\x60{3}\s*\Z", "", answer.strip(), flags=re.I)
    if re.match(r'^\{\s*"qa_chart"\s*:', raw):
        try:
            result = json.loads(raw)
            spec = result["qa_chart"]
            if (set(result) != {"qa_chart"} or not isinstance(spec, dict)
                    or spec.keys() != {"question_ids", "view"}
                    or spec["view"] not in ("boxplot", "rating_stacked", "vertical_bar")):
                raise ValueError(SCALE_SCOPE_LIMIT)
            view = view or spec["view"]
            selected = parse_scale_selection(spec["question_ids"], options, minimum=1)
        except (ValueError, TypeError):
            return SCALE_SCOPE_LIMIT, None
    else:
        if not options:
            return (SCALE_SCOPE_LIMIT if view else answer), None
        matches = [scale_selection_from_labels(labels, path, options)
                   for path, labels in scale_table_selections(answer)]
        if len(matches) != 1 or not matches[0]:
            return (SCALE_SCOPE_LIMIT if view else answer), None
        selected = matches[0]
    try:
        table = render_scale_comparison(selected)
    except ValueError:
        return SCALE_SCOPE_LIMIT, None
    part = " ".join(selected[0]["part"].split()).replace("<", "&lt;").replace(">", "&gt;")
    chart_answer = (
        "以下使用该版本冻结的量表统计。每道题按自身的有效回答计数和计算占比。\n\n"
        f"## {part}\n\n### 量表评分对比\n\n{table}"
    )
    charts = await build_report_charts(
        chart_answer, scale_distributions=[item["dist"] for item in selected], use_llm=False,
    )
    if not charts["items"]:
        return "图表暂未生成，以下是可核对的统计表。\n\n" + chart_answer, None
    item = charts["items"][0]
    if view:
        if any(choice["type"] == view for choice in item["recommended"]):
            item["recommended"].sort(key=lambda choice: choice["type"] != view)
        else:
            notice = (
                "当前题组部分题目的有效样本量或取值范围未达到箱型图条件。"
                if view == "boxplot" else "当前题组缺少可用于所请求图形的分值分布。"
            )
            chart_answer = notice + "下方展示可用的图表和统计表。\n\n" + chart_answer
    return chart_answer, charts


def _qa_turn(snapshot: dict, question: str, result: dict) -> list[dict]:
    """Build a new message list from the latest snapshot, resolving a card only on success."""
    now = beijing_now_iso(timespec="microseconds")
    messages = list(snapshot.get("qa_messages") or [])
    if result.get("resolved_clarify"):
        messages = qa_workbench.resolve_clarify_messages(messages, result["resolved_clarify"])
    else:
        messages.append({"role": "user", "content": question, "ts": now,
                         **({"attachments": result["attachments"]} if result.get("attachments") else {})})
    metadata = {k: result[k] for k in ("qa_meta", "qa_tool_cache", "qa_diagnostics", "charts",
                                       "qa_clarify", "qa_pending_clarify") if result.get(k)}
    messages.append({"role": "ai", "content": result["answer"], "ts": now, **metadata})
    return messages


def _qa_completion_events(result: dict, version: int | None):
    """Only offer an interactive card after its private continuation has been saved."""
    if result.get("qa_clarify"):
        yield sse_event({"type": "qa_clarify", "qa_clarify": result["qa_clarify"]})
    yield sse_event({
        "type": "qa_done",
        "answer": result["answer"],
        "qa_meta": result["qa_meta"],
        "attachments": result["attachments"],
        **{k: result[k] for k in ("charts", "qa_clarify", "resolved_clarify") if result.get(k)},
        **({"version": version} if version else {}),
    })


async def _qa_events(source, question, attachments, result, clarify_reply=None):
    """Translate service progress to SSE and cancel outstanding work on disconnect."""
    queue = asyncio.Queue()

    def progress(percent, message):
        queue.put_nowait({"type": "qa_progress", "percent": percent, "message": message})

    work = await asyncio.to_thread(
        qa_workbench.QAWorkbench, source, question, progress=progress, direct=_answer_qa_direct,
        chart=bool(_requested_qa_chart(question)),
    )
    result["qa_diagnostics"] = work.diagnostics
    if "<question_catalog>" in work.context:
        scope = (f"所选版本的报告和统计，按需检索 {len(work.corpus)} 道主观题的全量原文。"
                 if work.corpus else "所选版本的报告和统计，未保留可检索的主观题原文。")
    else:
        scope = _describe_qa_context_scope(work.context)
    yield sse_event({"type": "qa_scope", "message": scope})
    job = asyncio.create_task(work.run(attachments or [], clarify_reply=clarify_reply))
    job.add_done_callback(lambda _: queue.put_nowait(None))
    try:
        while (event := await queue.get()) is not None:
            yield sse_event(event)
        result.update(await job)
    finally:
        if not job.done():
            job.cancel()
        await asyncio.gather(job, return_exceptions=True)
    if result["action"] == "clarify":
        return
    if result["action"] == "direct_answer":
        result["answer"], result["charts"] = await _finalize_qa_charts(source, work.question, result["answer"])
    if result["qa_meta"]:
        yield sse_event({"type": "qa_meta", **result["qa_meta"]})
    for event in _content_events(result["answer"]):
        yield event


def cancel_report_run(session_id: str) -> dict:
    event = _REPORT_CANCEL_EVENTS.get(session_id)
    if event is None:
        return {"ok": True, "cancelled": False}
    event.set()
    return {"ok": True, "cancelled": True}


def can_restart_report_session(sess):
    return bool(
        sess.get("rows") and (sess.get("confirmed_columns") or sess.get("mode") == "crosstab")
        and not (sess.get("report_versions") or sess.get("report_md") or sess.get("postwrite_history_rerun"))
    )


def reset_report_generation(session_id, sess, *, restart=False, job_id=""):
    """Clear this attempt and, on restart, return the editable upload context."""
    if restart and not can_restart_report_session(sess):
        raise HTTPException(409, "当前任务没有可编辑的原问卷，请重新上传")
    saved = sess.get("report_checkpoints") or {}
    if not saved and not restart:
        return None
    if saved and saved.get("job_id", "") != job_id:
        if restart:
            raise HTTPException(409, "此问卷已保存另一轮生成进度，请在该任务中操作")
        return None
    if session_id in _REPORT_CANCEL_EVENTS or _report_generation_lock(session_id).locked():
        raise HTTPException(409, "报告仍在运行，请先停止")
    sess.pop("report_checkpoints", None)
    if not restart:
        if saved:
            save_session(session_id, sess)
        return None
    for field in ("stats_md", "stats_blocks", "scale_distributions", "open_text", "plan",
                  "plan_approved_at", "rows_fed", "plan_revision_texts", "current_plan_revision_texts",
                  "open_text_cluster_diagnostics", "open_text_cluster_metrics", "report_viewpoint_diagnostics",
                  "postwrite_run_id", "rerun_target_history_id", "rerun_base_version",
                  "rerun_target_version", "rerun_instruction", "rerun_supplement"):
        sess.pop(field, None)
    columns = sess.get("confirmed_columns") or []
    save_session(session_id, sess)
    return {
        "session_id": session_id, "mode": sess.get("mode"), "report_mode": resolve_report_mode(sess),
        "stats_source": sess.get("stats_source"), "filename": sess.get("filename") or "问卷数据",
        "source_type": sess.get("source_type"), "questionnaire_used": sess.get("questionnaire_used"),
        "headers": sess["rows"][0], "total_rows": len(sess["rows"]) - 1,
        "columns": _column_display_metadata(sess, columns),
        "selected_question_keys": selected_question_keys(columns, sess.get("selected_question_keys")),
        "qualitative_context": sess.get("qualitative_context"),
    }


def _report_source_snapshot(session_id: str, *, version=None, history_id: str = "", login=None) -> dict:
    owner_source = None
    if history_id:
        from app.services.history_service import get_history_entry
        try:
            snapshot = get_history_entry(history_id, login, version)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if snapshot is None:
            raise HTTPException(status_code=404, detail="历史记录不存在")
        owner_source = snapshot
        if source_metadata_needs_backfill(snapshot) and not snapshot.get("rows"):
            try:
                candidate = require_session_access(history_id, login, loader=get_session)
            except HTTPException:
                candidate = None
            if candidate is not None and _history_owner_key(candidate) == _history_owner_key(snapshot):
                owner_source = candidate
    else:
        sess = require_session_access(session_id, login, loader=get_session)
        sess = _report_session_version_source(session_id, sess)
        owner_source = sess
        try:
            snapshot = {**resolve_report_version(sess, version), "owner_key": _history_owner_key(sess)}
            if snapshot.get("report_mode") == "quick" and sess.get("rerun_target_history_id"):
                snapshot["rerun_target_history_id"] = sess["rerun_target_history_id"]
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    return enrich_source_metadata(snapshot, owner_source)


def get_report_sources(session_id: str, *, version=None, history_id: str = "", login=None,
                       player: str = "", **page) -> dict:
    snapshot = _report_source_snapshot(session_id, version=version, history_id=history_id, login=login)
    try:
        return report_source_page(snapshot, player=player, **page)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def get_report_player_dossier(session_id: str, *, player: str, version=None, history_id: str = "", login=None) -> dict:
    from app.services.report_source_translation import lookup_cached_source_translations, translation_namespace

    snapshot = _report_source_snapshot(session_id, version=version, history_id=history_id, login=login)
    # Older analysis modes number responses within each question, not per player.
    if snapshot.get("report_mode") not in (None, "", "quick") or is_retired_quick_report(snapshot):
        raise HTTPException(status_code=404, detail="当前版本未找到该玩家的冻结原文")
    try:
        dossier = report_player_dossier(snapshot, player)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not dossier["found"]:
        raise HTTPException(status_code=404, detail="当前版本未找到该玩家的冻结原文")
    resolved_version = snapshot.get("version") or snapshot.get("selected_version") or version or 1
    bindings = dossier_translation_bindings(dossier)
    cached = lookup_cached_source_translations(
        list({item["response_id"]: item for item, _, _ in bindings}.values()),
        namespace=translation_namespace(snapshot, history_id or session_id, resolved_version),
        task_key=business_model_key("evidence_translation", snapshot),
    )
    for item, target, field in bindings:
        if item["response_id"] in cached:
            target[field] = cached[item["response_id"]]
    return dossier


@model_operation
async def translate_report_sources(session_id: str, *, version: int, response_ids: list[str],
                                   history_id: str = "", login=None) -> dict:
    from app.services.report_source_translation import translate_report_source_items, translation_namespace
    snapshot = _report_source_snapshot(session_id, version=version, history_id=history_id, login=login)
    questions = frozen_source_questions(snapshot)
    ids = list(dict.fromkeys(response_ids))
    if not ids or len(ids) > 50:
        raise HTTPException(status_code=400, detail="所选原文不属于当前报告版本")
    requested = set(ids)
    sources = {str(item["response_id"]): source_display_item(question, item)
               for question in questions for item in question.get("sources") or []
               if str(item["response_id"]) in requested}
    if (snapshot.get("report_mode") in (None, "", "quick") and not is_retired_quick_report(snapshot)
            and requested - sources.keys()):
        derived = frozen_dossier_translation_sources(snapshot)
        sources.update({ref: derived[ref] for ref in requested - sources.keys() if ref in derived})
    if any(ref not in sources for ref in ids):
        raise HTTPException(status_code=400, detail="所选原文不属于当前报告版本")
    namespace = translation_namespace(snapshot, history_id or session_id, version)
    items = await translate_report_source_items(
        [sources[ref] for ref in ids], namespace=namespace,
        task_key=business_model_key("evidence_translation", snapshot),
    )
    return {"items": items, "version": version}


def prepare_report_history_session(history_id: str, login, base_version=None, *, resume_audit=False) -> str:
    entry = _find_history_for_login(_load_history(), history_id, login)
    if not entry:
        raise HTTPException(status_code=404, detail="历史报告不存在或无权访问")
    try:
        base = resolve_report_version(entry, base_version)
        if not is_postwrite(base):
            raise ValueError("此历史版本需要从重新上传数据发起")
        validate_frozen(base["input_snapshot"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    mode = resolve_report_mode(base)
    sess = deepcopy(entry)
    sess.update(mode_fields(mode))
    sess.update({"mode": "standard", "analysis_mode": "qualitative", "postwrite_history_rerun": True,
                 "rerun_target_history_id": history_id, "rerun_base_version": base["version"]})
    _assign_session_owner(sess, login)
    sid = new_session()
    save_session(sid, sess)
    return sid


def _use_postwrite_engine(selected):
    return is_postwrite(selected) or resolve_report_mode(selected) == "quick"


@log_survey_stream("report")
async def report_stream(session_id: str, request: Request, *, instruction: str = "",
                        base_version: int | None = None, generation_kind: str | None = None,
                        resume_audit: bool = False, audit_scope: dict | None = None,
                        resume: bool = False, checkpoint_job_id: str = ""):
    """Select the version's engine before any planner/statistics/writer work; own cancellation."""
    login = await _current_login(request)
    sess = require_session_access(session_id, login, loader=get_session)
    selected = sess
    target_id = sess.get("rerun_target_history_id")
    if target_id:
        owner_source = _find_history_for_login(_load_history(), target_id, login)
        # Fresh exact-upload sessions use the same ownership and input matcher as preparation.
        if owner_source is None:
            owner_source = find_exact_survey_duplicate_entry(sess, login, target_id)
        if owner_source is None:
            yield sse_event({"type": "error", "message": "原报告不存在或无权访问"})
            return
        if generation_kind != "regenerate" and not resume_audit and sess.get("rerun_completed_at"):
            yield sse_event({"type": "error", "message": "本次历史重跑已经完成，请选择版本后重新生成"})
            return
        selected_base = base_version if generation_kind == "regenerate" or resume_audit else sess.get("rerun_base_version")
        try:
            selected = resolve_report_version(owner_source, selected_base)
        except ValueError as exc:
            yield sse_event({"type": "error", "message": str(exc)})
            return
    elif generation_kind == "regenerate" or resume_audit:
        try:
            source = _report_session_version_source(session_id, sess) if resume_audit else sess
            selected = resolve_report_version(source, base_version)
        except ValueError as exc:
            yield sse_event({"type": "error", "message": str(exc)})
            return
    if session_id in _REPORT_CANCEL_EVENTS:
        yield sse_event({"type": "error", "message": "当前任务正在生成报告"})
        return
    cancel = asyncio.Event()
    _REPORT_CANCEL_EVENTS[session_id] = cancel
    task = cancelled = pending = None
    stopped = False
    try:
        yield sse_event({"type": "session_ready", "session_id": session_id})
        queue = asyncio.Queue()
        if is_retired_quick_report(selected):
            yield sse_event({"type": "error", "message": "旧版逐题快速报告已停用，请使用原始数据重新生成"})
            return
        engine = _postwrite_report_stream if _use_postwrite_engine(selected) else _full_report_stream
        if resume_audit and not is_postwrite(selected):
            yield sse_event({"type": "error", "message": "所选版本没有可继续的未完成核验"})
            return

        async def pump():
            try:
                options = {"instruction": instruction, "base_version": base_version, "generation_kind": generation_kind}
                if resume or checkpoint_job_id:
                    options.update(resume=resume, checkpoint_job_id=checkpoint_job_id)
                if engine is _postwrite_report_stream:
                    options["resume_audit"] = resume_audit
                    if audit_scope is not None:
                        options["audit_scope"] = audit_scope
                saved = resume_model_snapshot(selected) if resume_audit else None
                async with model_operation_scope(saved, resume=resume_audit) as model_snapshot:
                    report_mode = resolve_report_mode(selected)
                    model_snapshot["business"] = (
                        report_mode if report_mode == "statistics" or selected.get("report_mode") == report_mode
                        else sess.get("mode", "")
                    )
                    # Bind again because the context deliberately stores detached copies.
                    async with model_operation_scope(model_snapshot):
                        async for event in engine(session_id, request, **options):
                            await queue.put(event)
            except Exception as exc:
                await queue.put(sse_event({"type": "error", "message": getattr(exc, "detail", str(exc))}))
            finally:
                await queue.put(None)

        task = asyncio.create_task(pump())
        cancelled = asyncio.create_task(cancel.wait())
        while True:
            pending = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait({pending, cancelled}, timeout=1, return_when=asyncio.FIRST_COMPLETED)
            while not done:
                if hasattr(request, "is_disconnected") and await request.is_disconnected():
                    cancel.set()
                done, _ = await asyncio.wait({pending, cancelled}, timeout=1, return_when=asyncio.FIRST_COMPLETED)
            if cancelled in done:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                retained = []
                if pending.done() and not pending.cancelled():
                    retained.append(pending.result())
                while not queue.empty():
                    retained.append(queue.get_nowait())
                saved_partial = False
                for item in retained:
                    if item and '"type": "report_done"' in item:
                        saved_partial = True
                        yield item
                if not saved_partial:
                    latest = require_session_access(session_id, login, loader=get_session)
                    yield sse_event({"type": "cancelled", "message": "已停止生成",
                                     **checkpoint_info(latest, checkpoint_job_id)})
                break
            event = pending.result()
            pending = None
            if event is None:
                break
            yield event
    except (asyncio.CancelledError, GeneratorExit):
        stopped = True
        raise
    finally:
        for child in (task, cancelled, pending):
            if child is not None:
                child.cancel()
                with suppress(asyncio.CancelledError):
                    await child
        _REPORT_CANCEL_EVENTS.pop(session_id, None)
        if stopped:
            runtime_log("问卷分析", "info", "报告连接已关闭，本地子任务及运行占用已清理；已保存版本保留",
                        session_id=session_id, stage="报告生成")


def _report_checkpoints(session_id, sess, *, resume, checkpoint_job_id, engine, generation, base, instruction):
    snapshot = current_llm_model_snapshot() or {}
    checkpoints = ReportCheckpoints(
        sess, resume=resume, job_id=checkpoint_job_id, engine=engine,
        generation=generation, base=base, instruction=instruction,
        model_hash=snapshot.get("configuration_sha256"),
    )
    if checkpoints.needs_update:
        checkpoints.apply(sess)
        save_session(session_id, sess)
    if resume:
        label = checkpoints.info()["checkpoint_label"]
        runtime_log(
            "问卷报告", "info",
            f"继续生成时已找到「{label}」的已保存产物" if label else "继续生成时没有匹配的断点，本轮从头执行",
            session_id=session_id, run_id=checkpoint_job_id,
        )
    return checkpoints


def _save_report_checkpoint(session_id, checkpoints, phase, payload, **session_updates):
    latest = {**get_session(session_id)}
    checkpoints.put(phase, payload)
    checkpoints.apply(latest)
    latest.update(session_updates)
    save_session(session_id, latest)


async def _postwrite_report_stream(session_id, request, *, instruction="", base_version=None, generation_kind=None,
                                   resume_audit=False, audit_scope=None, resume=False, checkpoint_job_id=""):
    started = time.perf_counter()
    login = await _current_login(request)
    lock = _report_generation_lock(session_id)
    if lock.locked():
        raise ValueError("当前任务正在生成报告")
    await lock.acquire()
    target_lock = None
    job = None
    try:
        sess = deepcopy(require_session_access(session_id, login, loader=get_session))
        _assign_session_owner(sess, login)
        target_id = str(sess.get("rerun_target_history_id") or "")
        owner = sess
        if target_id:
            target_lock = _report_rerun_target_lock(target_id)
            if target_lock.locked():
                target_lock = None
                raise ValueError("原报告正在生成或核验")
            await target_lock.acquire()
            owner = _find_history_for_login(_load_history(), target_id, login)
            if not owner:
                raise ValueError("原报告不存在或无权访问")
            if not sess.get("postwrite_history_rerun") and not find_exact_survey_duplicate_entry(sess, login, target_id):
                raise ValueError("原报告与当前上传数据不一致")
        if resume_audit and not target_id:
            target_lock = _report_rerun_target_lock(session_id)
            if target_lock.locked():
                target_lock = None
                raise ValueError("当前版本正在核验，请等待本次处理完成")
            await target_lock.acquire()
            owner = postwrite_session_version_source(session_id, sess, history_loader=_load_history)
        versions = normalize_report_versions(owner)
        if not resume_audit and machine_version_count(versions) >= MAX_REPORT_VERSIONS:
            raise ValueError(f"报告版本已达上限（{MAX_REPORT_VERSIONS} 个）")
        base = resolve_report_version(owner, base_version or sess.get("rerun_base_version")) if versions else None
        if base and not (generation_kind == "regenerate" or resume_audit or target_id):
            raise ValueError("当前任务已有报告，请选择重新生成")
        if base and not is_postwrite(base):
            raise ValueError("已有版本必须沿用其原始引擎")
        product_mode = resolve_report_mode(base if base else sess)
        quick = product_mode == "quick"
        if resume_audit:
            frozen = deepcopy(base["input_snapshot"])
            validate_frozen(frozen)
        else:
            checkpoints = _report_checkpoints(
                session_id, sess, resume=resume, checkpoint_job_id=checkpoint_job_id,
                engine="postwrite", generation=generation_kind,
                base=base["version"] if base else None, instruction=instruction,
            )
            cached_stats = checkpoints.get("stats")
            if cached_stats:
                frozen = cached_stats["input_snapshot"]
                try:
                    validate_frozen(frozen)
                except (AttributeError, TypeError, ValueError):
                    cached_stats = None
            if cached_stats:
                yield sse_event(checkpoints.event("stats", reused=True))
            else:
                yield sse_event({"type": "analysis_progress", "phase": "stats", "status": "active",
                                 "message": "正在准备统计数据与问卷原文"})
                if base:
                    frozen = deepcopy(base["input_snapshot"])
                else:
                    frozen = await asyncio.to_thread(freeze_postwrite_inputs, sess)
                    await asyncio.to_thread(freeze_source_player_fields, frozen, sess)
                validate_frozen(frozen)
                _save_report_checkpoint(session_id, checkpoints, "stats", {"input_snapshot": frozen})
                yield sse_event(checkpoints.event("stats"))
        previous = None
        if resume_audit:
            audit = (base or {}).get("report_audit") or {}
            checkpoint = audit.get("checkpoint")
            if not checkpoint:
                raise ValueError("所选版本没有可继续的未完成核验")
            if checkpoint.get("draft") != base["report_md"]:
                raise ValueError("初稿与核验检查点不一致")
            if quick:
                audit_scope = audit_scope or {"mode": "full"}
                selection_blocks = version_audit_body_index(checkpoint, audit)
                selected_ids = validate_audit_selection(selection_blocks, audit_scope)
                if audit_scope["mode"] == "selection" and selected_ids.issubset(audit.get("completed_claim_ids", [])):
                    yield sse_event({"type": "report_done", **_session_report_version_payload(owner), **base,
                                     "qa_messages": qa_workbench.public_messages(base.get("qa_messages") or []),
                                     "audit_unchanged": True, **({"history_id": target_id} if target_id else {})})
                    return
            elif audit_scope and audit_scope["mode"] == "selection":
                raise ValueError("所选版本不支持局部核验")
            else:
                audit_scope = None
            if audit.get("status") != "partial":
                raise ValueError("所选版本没有可继续的未完成核验")
            previous = deepcopy(checkpoint)
            if quick and previous.get("selection_blocks") != selection_blocks:
                previous["selection_blocks"] = deepcopy(selection_blocks)
            prompts = deepcopy(previous["prompts"])
            instruction = previous.get("instruction", "")
        else:
            prompts = {name: _get_prompt_text("postwrite_" + key + "_system") for name, key in
                       (("writer", "writer"), ("registry", "registry"), ("audit", "auditor"))}
            if not prompts["writer"].endswith(postwrite_config.POSTWRITE_OPENING_REQUIREMENTS):
                prompts["writer"] += "\n\n" + postwrite_config.POSTWRITE_OPENING_REQUIREMENTS
        store = PostwriteRunStore()
        inputs = {"frozen": frozen, "prompts": prompts, "instruction": instruction,
                  "base_version": base["version"] if base else None, "owner_key": _history_owner_key(owner)}
        record_model_snapshot(inputs)
        run_id = store.create(inputs, previous)
        report_log_run(run_id)
        latest = deepcopy(require_session_access(session_id, login, loader=get_session))
        latest["postwrite_run_id"] = run_id
        save_session(session_id, latest)
        progress = asyncio.Queue()
        tracker = _ReportLLMUsageTracker(quick=True) if quick else _ReportLLMUsageTracker()
        async def on_progress(event):
            if quick:
                report_log_phase(event["stage"])
            await progress.put(event)
        async def on_checkpoint(state):
            store.save(run_id, {"inputs": inputs, "state": state})
        pipeline_options = {}
        if quick:
            if resume_audit:
                pipeline_options["audit_scope"] = audit_scope
            else:
                pipeline_options["stop_after"] = "writer"
        job = asyncio.create_task(run_postwrite_pipeline(frozen, prompts=prompts, instruction=instruction, previous=previous,
            collect=collect_chat_completion, on_progress=on_progress, on_checkpoint=on_checkpoint,
            on_event=tracker.callback("audit" if quick and resume_audit else "writing"), **pipeline_options))
        try:
            while not job.done():
                try:
                    event = await asyncio.wait_for(progress.get(), 1)
                    yield sse_event({"type": "analysis_progress", **event})
                except TimeoutError:
                    yield sse_event({"type": "heartbeat"})
            result = job.result()
        except asyncio.CancelledError:
            job.cancel()
            with suppress(asyncio.CancelledError):
                await job
            result = store.load(run_id)["state"]
        while not progress.empty():
            yield sse_event({"type": "analysis_progress", **progress.get_nowait()})
        comparison = result.get("comparison_validation") or {}
        if comparison:
            status = comparison.get("status")
            level, text = {
                "passed": ("success", "本版可识别的量表比较已完成Python核对；其他人数和比例以各自核验结果为准"),
                "needs_review": ("warning", "Python统计比较发现待人工确认项，报告正文保持原样"),
                "not_applicable": ("info", "本版没有可按同一口径比较的量表项目，不代表其他人数和比例已核验"),
                "not_run": ("warning", "本版缺少冻结的量表比较依据，未执行该项校验；报告正文保持原样"),
            }.get(status, ("error", "本版Python统计比较校验执行失败，报告正文保持原样；请查看本轮记录"))
            runtime_log("统计比较校验", level, text, session_id=session_id, run_id=run_id,
                        status=status, checked_claim_count=comparison.get("checked_claim_count"),
                        unresolved_count=comparison.get("unresolved_count"),
                        elapsed_seconds=comparison.get("elapsed_seconds"))
        if not result.get("draft"):
            tracker.finalize_open_attempts()
            usage = result.get("usage") or {}
            failure = result.get("failure") or {}
            reason = result.get("stop_reason") or "尚未取得完整初稿，具体原因尚未确认。"
            if not usage.get("requests"):
                usage_note = "本轮未发起模型调用。"
            elif usage.get("usage_complete"):
                usage_note = f"本轮已记录用量：{int(usage.get('tokens', 0)):,} tokens。"
            else:
                usage_note = "本轮用量尚未完整返回，不能视为零用量。"
            report_log_phase("writer")
            report_log_failure(
                session_id, prefix="初稿生成失败", failure=failure,
                model=failure.get("model") or postwrite_config.LLM_POSTWRITE_MODEL,
                http_status=failure.get("http_status"),
                total_tokens=usage.get("tokens") if usage.get("usage_complete") else "尚未完整返回",
            )
            yield sse_event({"type": "report_llm_status", "report_llm_usage": tracker.snapshot()})
            yield sse_event({"type": "error", "message": f"初稿未完成：{reason} {usage_note}运行记录已保留。",
                             "run_id": run_id, "failure": failure, "usage": usage})
            return
        audit = {**result["audit"], "usage": result["usage"], "run_id": run_id, "checkpoint": result}
        chart_fields = {}
        if resume_audit:
            if "report_charts" in base:
                chart_fields["report_charts"] = base["report_charts"]
        else:
            yield sse_event({"type": "progress", "message": "正在整理报告中的统计图表"})
            chart_fields["report_charts"] = await build_report_charts(
                result["draft"], scale_distributions=frozen.get("scale_distributions"),
                stats_blocks=frozen.get("stats_blocks"), report_mode=product_mode,
                on_attempt_event=tracker.callback("finalize"),
            )
        tracker.finalize_open_attempts()
        snapshot = {"report_mode": product_mode, "report_style": "full", "report_status": audit["status"],
                    "report_md": result["draft"], "input_snapshot": frozen, "report_audit": audit, **chart_fields,
                    "comparison_validation": deepcopy(result.get("comparison_validation") or {"status": "not_run"}),
                    "title": result["draft"].splitlines()[0].lstrip("# ")[:150],
                    "qa_context_md": _build_qa_context({"input_snapshot": frozen}, result["draft"]),
                    "qa_messages": [],
                    "report_writer_provider": "direct_llm", "report_writer_model": next((c["actual_model"] for c in result.get("calls", []) if c.get("stage") == "writer" and c.get("actual_model")), (task_model_settings("insight.writer") or {}).get("primary", {}).get("model", postwrite_config.LLM_POSTWRITE_MODEL)),
                    "report_duration_seconds": round(time.perf_counter() - started, 3),
                    "report_completed_at": beijing_now_iso(), "report_llm_usage": tracker.snapshot()}
        record_model_snapshot(snapshot)
        latest = deepcopy(require_session_access(session_id, login, loader=get_session))
        precommit = deepcopy(latest)
        if not resume_audit:
            latest.pop("report_checkpoints", None)
        latest.update(mode_fields(product_mode))
        report_log_phase("saving")
        if resume_audit:
            history_id = target_id or session_id
            archived = _find_history_for_login(_load_history(), history_id, login)
            if target_id or archived:
                committed, version = complete_postwrite_audit_in_history(
                    history_id, snapshot, expected_base=base, login=login)
                _copy_report_version_state(latest, committed)
            else:
                version = complete_postwrite_audit_version(latest, snapshot, expected_base=base)
            if target_id:
                latest["rerun_completed_at"] = beijing_now_iso()
            save_session(session_id, latest)
        elif target_id:
            from app.storage.history import mutate_history
            def persist(history):
                entry = _find_history_for_login(history, target_id, login)
                if not entry or resolve_report_version(entry, base["version"]).get("input_snapshot") != base["input_snapshot"]:
                    raise ValueError("原版本的来源已变化，本次结果保留在运行记录中")
                version = append_report_version(entry, snapshot, kind="regenerate", base_version=base["version"],
                                                instruction=instruction)
                return deepcopy(entry), deepcopy(version)
            committed, version = mutate_history(persist)
            _copy_report_version_state(latest, committed)
            latest["rerun_completed_at"] = beijing_now_iso()
            save_session(session_id, latest)
        else:
            version = append_report_version(latest, snapshot, kind="regenerate" if base else "initial",
                base_version=base["version"] if base else None, instruction=instruction)
            try:
                save_session(session_id, latest)
                save_to_history(session_id, latest)
            except Exception:
                save_session(session_id, precommit)
                raise
        if quick and not resume_audit and (current_llm_api_key() or LLM_API_KEY):
            # History reruns belong to the original report, not the temporary rerun session.
            schedule_referenced_source_pretranslation(
                {**version, "owner_key": _history_owner_key(committed if target_id else latest)},
                report_id=target_id or session_id, request=request,
            )
        yield sse_event({"type": "report_done", **_session_report_version_payload(latest), **version,
                         "qa_messages": qa_workbench.public_messages(version.get("qa_messages") or []),
                         **({"audit_updated": True} if resume_audit else {}),
                         **({"history_id": target_id} if target_id else {})})
    finally:
        if job and not job.done():
            job.cancel()
            with suppress(asyncio.CancelledError):
                await job
        if target_lock is not None:
            target_lock.release()
        lock.release()


def _report_writer_system_message() -> dict[str, str]:
    return {
        "role": "system",
        "content": _get_report_writer_system_prompt().rstrip()
        + _READER_FACING_OUTPUT_RULE
        + _SAMPLE_EXCLUSION_RULE,
    }


async def _full_report_stream(
    session_id: str,
    request: Request,
    *,
    instruction: str = "",
    base_version: int | None = None,
    generation_kind: str | None = None,
    resume: bool = False,
    checkpoint_job_id: str = "",
):
    """报告生成 SSE 流程（大样本/标准两路，async generator）。"""
    login = await _current_login(request)
    require_session_access(session_id, login, loader=get_session)
    writer_models_used: list[str] = []
    report_llm_usage = _ReportLLMUsageTracker()
    report_run_id = uuid.uuid4().hex
    report_log_run(report_run_id)

    def _new_writer_messages() -> list[dict]:
        return [_report_writer_system_message()]

    def _report_llm_status_event() -> str:
        return sse_event({
            "type": "report_llm_status",
            "report_llm_usage": report_llm_usage.snapshot(),
        })

    generation_lock = _report_generation_lock(session_id)
    rerun_target_lock: asyncio.Lock | None = None
    rerun_target_lock_acquired = False
    if generation_lock.locked():
        yield sse_event({
            "type": "error",
            "message": "当前任务正在生成报告，请等待本次生成完成后再试。",
        })
        return
    await generation_lock.acquire()

    try:
        # 请求可能在锁外等待登录态刷新；拿锁后必须重读，避免旧快照覆盖
        # 刚完成的新版本或追问。
        sess = require_session_access(session_id, login, loader=get_session)
        _assign_session_owner(sess, login)
        if not _uses_report_versions(sess):
            raise ValueError("该报告类型不支持生成报告版本")
        _ensure_branch_rules(sess)
        checkpoint_source = {**sess, "plan": deepcopy(sess.get("plan"))}
        checkpoint_source["stats_source"] = sess.get("stats_source") or (
            "external_crosstab" if sess.get("mode") == "crosstab" else "python"
        )
        plan = sess.get("plan")
        rows = sess.get("rows")
        is_crosstab = sess.get("mode") == "crosstab"
        quantitative_first = (
            sess.get("analysis_mode") == "quantitative" or is_crosstab
        )
        qualitative_context = sess.get("qualitative_context")
        requested_report_style = sess.get("pending_report_style", "full")
        rerun_history_id = str(sess.get("rerun_target_history_id") or "").strip()
        rerun_entry: dict | None = None
        prompt_instruction = str(instruction or "").strip()
        version_instruction = prompt_instruction
        if rerun_history_id:
            if generation_kind not in (None, "initial", "regenerate"):
                raise ValueError("不支持的报告生成类型")
            if generation_kind != "regenerate" and sess.get("rerun_completed_at"):
                raise ValueError("本次历史重跑已经完成，请到原报告查看新版本")
            rerun_target_lock = _report_rerun_target_lock(rerun_history_id)
            if rerun_target_lock.locked():
                raise ValueError("原报告正在重新生成，请等待本次生成完成后再试。")
            await rerun_target_lock.acquire()
            rerun_target_lock_acquired = True
            rerun_entry = find_exact_survey_duplicate_entry(
                sess,
                login,
                rerun_history_id,
            )
            if not rerun_entry:
                raise ValueError("原报告与当前上传数据或确认信息不再完全一致")
            existing_versions = normalize_report_versions(rerun_entry)
            resolved_kind = "regenerate"
            try:
                resolved_base_version = int(base_version or resolve_report_version(rerun_entry)["version"]) if generation_kind == "regenerate" else int(sess.get("rerun_base_version"))
            except (TypeError, ValueError) as exc:
                raise ValueError("历史重跑缺少基础版本") from exc
            base_snapshot = resolve_report_version(rerun_entry, resolved_base_version)
            expected_plan = (base_snapshot.get("input_snapshot") or {}).get("plan", rerun_entry.get("plan"))
            if not isinstance(expected_plan, dict):
                raise ValueError("所选版本缺少分析方案，请重新确认")
            plan = deepcopy(expected_plan)
            sess["plan"] = plan
            requested_report_style = base_snapshot.get("report_style", "full")
            prompt_instruction = str(instruction if generation_kind == "regenerate" else sess.get("rerun_supplement") or "").strip()
            version_instruction = (
                str(sess.get("rerun_instruction") or "").strip()
                or DEFAULT_RERUN_VERSION_INSTRUCTION
            )
        else:
            existing_versions = normalize_report_versions(sess)
            resolved_kind = generation_kind or (
                "initial" if not existing_versions else "regenerate"
            )
            if resolved_kind not in {"initial", "regenerate"}:
                raise ValueError("不支持的报告生成类型")
            resolved_base_version = base_version
            if resolved_kind == "initial" and existing_versions:
                raise ValueError("当前任务已经有报告，请从数据确认页重新上传后生成。")
            if resolved_kind == "regenerate":
                if not existing_versions:
                    raise ValueError("当前任务还没有可用于重跑的报告版本")
                active_version = resolve_report_version(sess)["version"]
                if resolved_base_version is None:
                    resolved_base_version = active_version
                base_snapshot = resolve_report_version(sess, resolved_base_version)
                requested_report_style = base_snapshot.get("report_style", "full")

        if machine_version_count(existing_versions) >= MAX_REPORT_VERSIONS:
            raise ValueError(
                f"报告版本已达上限（{MAX_REPORT_VERSIONS} 个），请先删除一个旧版本。"
            )
        checkpoints = _report_checkpoints(
            session_id, checkpoint_source, resume=resume, checkpoint_job_id=checkpoint_job_id,
            engine="full", generation=resolved_kind, base=resolved_base_version,
            instruction=prompt_instruction,
        )
        cached_stats = checkpoints.get("stats")
        if cached_stats is None:
            yield sse_event({"type": "analysis_progress", "phase": "stats", "status": "active",
                             "message": "正在计算统计数据"})
            if generation_kind == "initial":
                # The frozen version remains the authority for a historical rerun.
                await compute_survey_stats(
                    session_id, request, checkpoints=checkpoints if resolved_kind == "initial" else None,
                )
                sess = require_session_access(session_id, login, loader=get_session)
                if not rerun_history_id:
                    plan = sess.get("plan")

        # 重生成沿用基础版本的模式，不能被新会话默认值或旧选择覆盖。
        if resolved_kind == "regenerate" and base_snapshot.get("input_snapshot"):
            sess = inherit_report_inputs(sess, base_snapshot)
            plan, rows = sess.get("plan"), sess.get("rows")
            if cached_stats is None:
                sess["open_text"] = survey_stats.collect_open_text(rows, plan, include_choice_other=True)
            is_crosstab = sess.get("mode") == "crosstab"
            quantitative_first = sess.get("analysis_mode") == "quantitative" or is_crosstab
            qualitative_context = sess.get("qualitative_context")
        writer_task_key = business_model_key("report", sess)
        theme_task_prefix = business_model_key("extract", sess).partition(".")[0]
        if cached_stats is not None:
            sess.update(cached_stats)
        elif is_crosstab or sess.get("stats_source") == "external_crosstab":
            sess = {**sess, "scale_distributions": []}
        elif resolved_kind == "regenerate" or "scale_distributions" not in sess:
            # The selected version may use different part filters from the upload.
            sess = {**sess, "scale_distributions": await asyncio.to_thread(prepare_scale_distributions, rows, plan)}
        if cached_stats is None and (generation_kind != "initial" or resolved_kind == "regenerate"):
            _save_report_checkpoint(session_id, checkpoints, "stats", {key: sess[key] for key in STATS_FIELDS if key in sess})
        yield sse_event(checkpoints.event("stats", reused=cached_stats is not None))
        stats_md = sess.get("stats_md")
        open_text = sess.get("open_text", {})
        use_large_mode = is_crosstab or any(len(v) > LARGE_SAMPLE_THRESHOLD for v in open_text.values())
        analysis_focus = plan.get("analysis_focus") if not use_large_mode and not quantitative_first else None
        if not _build_analysis_focus_block(analysis_focus):
            analysis_focus = None
        frozen_inputs = freeze_report_inputs(sess)
        run_input_session = deepcopy({key: value for key, value in sess.items() if key != "report_checkpoints"})
        comparison_catalog = sess.get("comparison_catalog")
        if resolved_kind == "regenerate" and base_snapshot.get("input_snapshot"):
            comparison_catalog = base_snapshot["input_snapshot"].get("comparison_catalog")
        if comparison_catalog is not None:
            frozen_inputs["comparison_catalog"] = deepcopy(comparison_catalog)
        comparison_catalog_error = None
        if comparison_catalog is None and sess.get("rows"):
            try:
                comparison_catalog = await asyncio.to_thread(
                    survey_stats.build_comparison_fact_catalog, sess["rows"], plan,
                )
            except Exception as exc:
                comparison_catalog_error = exc
        comparison_catalog = comparison_catalog or []
        scale_stats = {}
        if not quantitative_first and sess.get("scale_distributions"):
            scale_stats = {
                "scale_distributions": sess["scale_distributions"],
                "comparison_catalog": comparison_catalog,
            }
        part_stats_by_title = None
        report_style = _validate_report_style(requested_report_style)

        async def _iterate_report_llm_stage(source):
            """让内部生成器事件与即时模型/usage 快照并行向外透传。"""
            iterator = source.__aiter__()
            next_item = asyncio.create_task(iterator.__anext__())
            changed = asyncio.create_task(report_llm_usage.wait_for_change())
            try:
                while True:
                    done, _ = await asyncio.wait(
                        {next_item, changed},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    has_change = changed in done
                    if report_llm_usage.consume_change():
                        has_change = True
                    if has_change:
                        yield "llm_status", _report_llm_status_event()
                        if not changed.done():
                            changed.cancel()
                            with suppress(asyncio.CancelledError):
                                await changed
                        changed = asyncio.create_task(
                            report_llm_usage.wait_for_change()
                        )
                    if next_item not in done:
                        continue
                    try:
                        item = next_item.result()
                    except StopAsyncIteration:
                        return
                    yield "item", item
                    next_item = asyncio.create_task(iterator.__anext__())
            finally:
                for task in (next_item, changed):
                    if not task.done():
                        task.cancel()
                for task in (next_item, changed):
                    with suppress(asyncio.CancelledError, StopAsyncIteration):
                        await task

        async def _writer_call(
            query: str,
            *,
            step: str,
            part_index: int | None = None,
            phase: str = "writing",
            messages: list[dict] | None = None,
        ):
            """等待完整写作轮次时发送轻量心跳，避免 SSE 代理空闲超时。"""
            active_messages = messages if messages is not None else _new_writer_messages()
            call = _direct_writer_round(
                active_messages,
                query,
                task_key=writer_task_key,
                on_attempt_event=_report_writer_attempt_callback(
                    report_llm_usage.callback(phase), session_id=session_id,
                    run_id=report_run_id, phase=phase, step=step, part_index=part_index,
                ),
            )
            if step == "part_mention_repair":
                call = asyncio.wait_for(call, timeout=_PART_MENTION_REPAIR_TIMEOUT_SECONDS)
            task = asyncio.create_task(call)
            changed = asyncio.create_task(report_llm_usage.wait_for_change())
            try:
                while True:
                    done, _ = await asyncio.wait(
                        {task, changed},
                        timeout=LLM_STREAM_HEARTBEAT_SECONDS,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    has_change = changed in done
                    if report_llm_usage.consume_change():
                        has_change = True
                    if has_change:
                        yield _report_llm_status_event()
                        if not changed.done():
                            changed.cancel()
                            with suppress(asyncio.CancelledError):
                                await changed
                        changed = asyncio.create_task(
                            report_llm_usage.wait_for_change()
                        )
                    if task in done:
                        _writer_call.out = task.result()
                        return
                    if not done:
                        yield sse_event({"type": "heartbeat"})
            finally:
                if not changed.done():
                    changed.cancel()
                    with suppress(asyncio.CancelledError):
                        await changed
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

        def _analysis_progress(phase: str, status: str, message: str, **extra):
            phase_indexes = {
                "themes": 2,
                "synthesis": 3,
                "writing": 4,
                "finalize": 5,
            }
            return sse_event({
                "type": "analysis_progress",
                "phase": phase,
                "phase_index": phase_indexes[phase],
                "phase_total": 5,
                "status": status,
                "message": message,
                "impact": "none",
                **extra,
            })

        def _elapsed_suffix(metrics: dict) -> str:
            seconds = max(0, int(round(float(metrics.get("elapsed_seconds") or 0))))
            if not seconds:
                return ""
            minutes, remaining = divmod(seconds, 60)
            return (
                f"，耗时 {minutes} 分 {remaining} 秒"
                if minutes else f"，耗时 {remaining} 秒"
            )

        viewpoint_stats_md = ""
        viewpoint_diagnostics = build_viewpoint_diagnostics({}, [], "")
        synthesis_diagnostics: dict = {}
        writer_context_included = False

        def _persist_synthesis_failure_diagnostics() -> None:
            """Keep abnormal synthesis evidence without mutating the live object."""
            synthesis = viewpoint_diagnostics.get("synthesis") or {}
            calls = synthesis.get("calls") or []
            needs_early_persist = (
                synthesis.get("status") in {"failed", "recovered"}
                or int(synthesis.get("partial_failure_count") or 0) > 0
                or any(
                    isinstance(call, dict)
                    and (call.get("status") == "failed" or call.get("error"))
                    for call in calls
                )
            )
            if not needs_early_persist:
                return
            diagnostic_session = {**require_session_access(session_id, login, loader=get_session)}
            diagnostic_session["report_viewpoint_diagnostics"] = viewpoint_diagnostics
            save_session(session_id, diagnostic_session)

        yield _report_llm_status_event()

        large_single_pass = use_large_mode and quantitative_first
        clustered_themes, cluster_diagnostics, cluster_metrics = {}, {}, {}
        report_viewpoints = []
        themes_required = use_large_mode or (not quantitative_first and bool(open_text))
        themes_returned = False
        cached_themes = checkpoints.get("themes")
        if cached_themes is not None:
            clustered_themes = cached_themes["clustered_themes"]
            cluster_diagnostics = cached_themes["open_text_cluster_diagnostics"]
            cluster_metrics = cached_themes["open_text_cluster_metrics"]
            themes_returned = True
        elif themes_required:
            start_msg = (
                f"跑数表模式：数字取自跑数表，开始对 {sum(len(v) for v in open_text.values())} 条主观题回复做聚类"
                if is_crosstab else "正在逐题提炼主题并按玩家去重统计提及人数"
            )
            yield _analysis_progress("themes", "active", start_msg)
            async for stream_kind, item in _iterate_report_llm_stage(
                _batch_qualitative_analysis(
                    open_text,
                    plan,
                    rows[0],
                    session_id,
                    task_prefix=theme_task_prefix,
                    deduplicate_respondents=(
                        not quantitative_first and not is_crosstab
                    ),
                    on_attempt_event=report_llm_usage.callback("themes"),
                )
            ):
                if stream_kind == "llm_status":
                    yield item
                    continue
                if item[0] == "progress":
                    yield sse_event({"type": "progress", "message": item[1]})
                elif item[0] == "analysis_progress":
                    yield sse_event({"type": "analysis_progress", **item[1]})
                elif item[0] == "heartbeat":
                    yield sse_event({"type": "heartbeat"})
                elif item[0] == "diagnostics":
                    cluster_diagnostics = item[1]
                elif item[0] == "analysis_metrics":
                    cluster_metrics = item[1]
                elif item[0] == "result":
                    clustered_themes = item[1]
                    themes_returned = True

        if themes_required:
            failed_count = sum(d.get("status") == "failed" for d in cluster_diagnostics.values())
            degraded_count = sum(d.get("quality_status") == "degraded" for d in cluster_diagnostics.values())
            message = (
                f"逐题主题分析完成，{failed_count} 道题将使用原文兜底"
                if failed_count else f"逐题主题分析完成，{degraded_count} 道题使用了部分原文兜底"
                if degraded_count else f"逐题主题分析完成，共处理 {len(cluster_diagnostics)} 道题"
            )
            if themes_returned and cached_themes is None:
                _save_report_checkpoint(session_id, checkpoints, "themes", {
                    "clustered_themes": clustered_themes,
                    "open_text_cluster_diagnostics": cluster_diagnostics,
                    "open_text_cluster_metrics": cluster_metrics,
                }, open_text_cluster_diagnostics=cluster_diagnostics, open_text_cluster_metrics=cluster_metrics)
            yield sse_event(checkpoints.event(
                "themes", reused=cached_themes is not None, phase_index=2, phase_total=5,
                status="degraded" if failed_count or degraded_count else "completed",
                message="" if cached_themes is not None else message + _elapsed_suffix(cluster_metrics),
                impact=(
                    "部分题目已改用原文直写或简化统计，写报告时仍会读取全部玩家原文，"
                    "仅缺少对应题目的精确主题人数与跨题统计。"
                    if failed_count or degraded_count else "none"
                ),
                elapsed_seconds=cluster_metrics.get("elapsed_seconds", 0),
                scope_concurrency=cluster_metrics.get("scope_concurrency", 1),
            ))
            sess["open_text_cluster_diagnostics"] = cluster_diagnostics
            sess["open_text_cluster_metrics"] = cluster_metrics
        else:
            yield _analysis_progress("themes", "skipped", "当前报告没有需要提炼的开放题")

        cached_synthesis = checkpoints.get("synthesis")
        if cached_synthesis is not None:
            report_viewpoints = cached_synthesis["viewpoints"]
            viewpoint_stats_md = cached_synthesis["viewpoint_stats_md"]
            viewpoint_diagnostics = cached_synthesis["viewpoint_diagnostics"]
            yield sse_event(checkpoints.event(
                "synthesis", reused=True, phase_index=3, phase_total=5,
                status=cached_synthesis.get("status", "completed"),
                impact=cached_synthesis.get("impact", "none"),
            ))
        else:
            synthesis_returned = False
            synthesis_outcome = None
            if themes_required and not quantitative_first and not is_crosstab:
                yield _analysis_progress("synthesis", "active", "正在归纳跨题观点")
                async for stream_kind, item in _iterate_report_llm_stage(
                    build_report_viewpoint_stats(
                        clustered_themes,
                        open_text,
                        plan,
                        rows[0],
                        on_attempt_event=report_llm_usage.callback("synthesis"),
                    )
                ):
                    if stream_kind == "llm_status":
                        yield item
                        continue
                    if item[0] == "progress":
                        yield sse_event({"type": "progress", "message": item[1]})
                    elif item[0] == "analysis_progress":
                        if item[1].get("status") in {"completed", "skipped", "degraded"}:
                            synthesis_outcome = item[1]
                        yield sse_event({"type": "analysis_progress", **item[1]})
                    elif item[0] == "heartbeat":
                        yield sse_event({"type": "heartbeat"})
                    elif item[0] == "diagnostics":
                        synthesis_diagnostics = item[1]
                    elif item[0] == "result":
                        report_viewpoints = item[1]
                        synthesis_returned = True
                viewpoint_stats_md = render_viewpoint_stats(
                    clustered_themes, report_viewpoints
                )
            else:
                yield _analysis_progress("synthesis", "skipped", "当前报告没有需要归纳的跨题观点")

            viewpoint_diagnostics = build_viewpoint_diagnostics(
                clustered_themes,
                report_viewpoints,
                viewpoint_stats_md,
                cluster_diagnostics=cluster_diagnostics,
                cluster_metrics=cluster_metrics,
                synthesis_diagnostics=synthesis_diagnostics,
            )
            if themes_returned and synthesis_returned and synthesis_diagnostics.get("status") != "failed":
                status = (synthesis_outcome or {}).get("status", "completed" if report_viewpoints else "skipped")
                impact = (synthesis_outcome or {}).get("impact", "none")
                _save_report_checkpoint(session_id, checkpoints, "synthesis", {
                    "viewpoints": report_viewpoints,
                    "viewpoint_stats_md": viewpoint_stats_md,
                    "viewpoint_diagnostics": viewpoint_diagnostics,
                    "status": status, "impact": impact,
                })
                yield sse_event(checkpoints.event(
                    "synthesis", phase_index=3, phase_total=5,
                    status=status,
                    message=(synthesis_outcome or {}).get("message") or (
                        "跨题观点归纳已完成" if report_viewpoints else "可用题目不足，已跳过跨题观点归纳"
                    ),
                    impact=impact,
                ))
            _persist_synthesis_failure_diagnostics()

        if large_single_pass:
            yield _analysis_progress(
                "writing",
                "active",
                "主题材料已准备完成，正在撰写报告正文",
                next_steps=["校验并保存"],
            )
            writer_query = _build_large_sample_writer_query(
                stats_md, clustered_themes, plan, rows[0], open_text,
                qualitative_context=qualitative_context,
                quantitative_first=quantitative_first,
                viewpoint_stats_md=viewpoint_stats_md,
            )
            writer_query = (
                _build_report_generation_instruction_block(prompt_instruction)
                + writer_query
            )
            if quantitative_first:
                writer_query = (
                    "<quantitative_report_rule>本报告以客观题统计为主、开放题分析为辅。"
                    "正文必须优先解释关键分布和显著差异；完整逐题统计表将由系统确定性追加，"
                    "不要自行重算或改写表内数字。</quantitative_report_rule>\n\n"
                    + writer_query
                )
            if is_crosstab:
                q_text = (sess.get("questionnaire_text") or "").strip()
                if q_text:
                    if len(q_text) > 8000:
                        q_text = q_text[:8000] + "\n…（问卷过长，已截断）"
                    writer_query = (
                        f"<questionnaire>\n以下是问卷原文（仅供理解题目意图与背景，"
                        f"不要直接搬运）：\n{q_text}\n</questionnaire>\n\n" + writer_query
                    )
            writer_context_included = bool(
                viewpoint_stats_md and viewpoint_stats_md in writer_query
            )
            async for heartbeat in _writer_call(writer_query, step="large_sample_report"):
                yield heartbeat
            full_report, model_used = _writer_call.out
            full_report = clean_writer_output(full_report, step="large_sample_report")
            writer_models_used.append(model_used)
            yield _analysis_progress(
                "writing",
                "completed",
                "报告正文已生成，准备校验并保存",
            )
            for event in _content_events(full_report):
                yield event
        if not large_single_pass:
            yield _analysis_progress(
                "writing",
                "active",
                "分析材料已准备完成，开始分章撰写报告",
                next_steps=["校验并保存"],
            )
            parts_meta = _writer_parts_meta(plan, rows[0])
            writer_instruction_block = _build_report_generation_instruction_block(
                prompt_instruction
            )
            part_stats_by_title = render_qualitative_stats_by_part(stats_md, plan, **scale_stats)
            summary_stats_blocks = [
                _writer_stats_metadata(stats_md),
                *part_stats_by_title.values(),
            ]
            summary_stats_md = "\n\n".join(
                block for block in summary_stats_blocks if str(block or "").strip()
            ) or str(stats_md or "")

            async def _round(
                query: str, messages: list[dict], *, step: str, part_index: int | None = None,
                expected_heading: str = "",
            ):
                async for heartbeat in _writer_call(
                    query, messages=messages, step=step, part_index=part_index,
                ):
                    yield heartbeat
                text, model = _writer_call.out
                writer_models_used.append(model)
                if step != "part_mention_repair":
                    text = clean_writer_output(text, step=step, expected_heading=expected_heading)
                if step not in {"part", "part_mention_repair"}:
                    for event in _content_events(text):
                        yield event
                _round.out = text

            total_rounds = len(parts_meta) + 4
            yield sse_event({"type": "progress",
                             "message": f"分章生成 1/{total_rounds}：准备数据并生成标题…"})
            first_q = _build_writer_first_query(
                stats_md,
                open_text,
                plan,
                rows[0],
                qualitative_context=qualitative_context,
                analysis_focus=analysis_focus,
                viewpoint_stats_md=viewpoint_stats_md,
            )
            first_q = writer_instruction_block + first_q
            async for ev in _round(first_q, _new_writer_messages(), step="title"):
                yield ev
            title_text = _round.out
            title_lines = []
            for ln in title_text.split("\n"):
                if ln.lstrip().startswith("## "):
                    break
                title_lines.append(ln)
            title_block = "\n".join(title_lines).strip() or title_text.strip()

            part_sections: list[str] = []
            for m in parts_meta:
                rnd = m["i"] + 1
                yield sse_event({"type": "progress",
                                 "message": f"分章生成 {rnd}/{total_rounds}：Part {m['i']} {m['name']}…"})
                yield sse_event({"type": "chunk", "content": "\n\n"})
                part_title = f"Part {m['i']} {m['name']}"
                part_viewpoint_stats_md = render_viewpoint_stats(
                    clustered_themes,
                    report_viewpoints,
                    part_index=m["i"],
                )
                part_query = writer_instruction_block + _build_writer_part_context_query(
                    m,
                    part_stats_md=part_stats_by_title.get(part_title, ""),
                    open_text=open_text,
                    plan=plan,
                    headers=rows[0],
                    qualitative_context=qualitative_context,
                    analysis_focus=analysis_focus,
                    viewpoint_stats_md=part_viewpoint_stats_md,
                    quantitative_first=quantitative_first,
                    clustered_themes=clustered_themes if use_large_mode else None,
                )
                if viewpoint_stats_md and "<subjective_viewpoint_stats>" in part_viewpoint_stats_md:
                    writer_context_included = True
                part_messages = _new_writer_messages()
                async for ev in _round(
                    part_query, part_messages, step="part", part_index=m["i"],
                    expected_heading=f"## {part_title}",
                ):
                    yield ev
                sec = _round.out
                async with aclosing(_repair_part_mentions(
                    sec,
                    part_title=part_title,
                    part_index=m["i"],
                    part_stats=part_stats_by_title.get(part_title, ""),
                    part_viewpoint_stats_md=part_viewpoint_stats_md,
                    quantitative_first=quantitative_first,
                    messages=part_messages,
                    writer_round=_round,
                    run_id=report_run_id,
                )) as events:
                    async for kind, value in events:
                        if kind == "event":
                            yield value
                        else:
                            sec = value
                for ev in _content_events(sec):
                    yield ev
                part_sections.append(sec.strip())

            yield sse_event({"type": "progress",
                             "message": f"分章生成 {total_rounds - 2}/{total_rounds}：核查待确认问题…"})
            bug_query = writer_instruction_block + _build_writer_bug_context_query(
                open_text,
                plan,
                rows[0],
                qualitative_context,
                clustered_themes=clustered_themes if use_large_mode else None,
            )
            async for ev in _round(bug_query, _new_writer_messages(), step="bug_check"):
                yield ev
            bug_text = _round.out
            bug_clean = bug_text.strip()
            has_bug = bool(bug_clean) and bug_clean.upper().strip(" .。`*") != "NONE" and "## Bug" in bug_clean
            bug_section = bug_clean if has_bug else ""

            yield sse_event({"type": "progress",
                             "message": f"分章生成 {total_rounds - 1}/{total_rounds}：汇总核心结论…"})
            yield sse_event({"type": "chunk", "content": "\n\n"})
            core_query = writer_instruction_block + _build_writer_core_context_query(
                parts_meta,
                part_sections,
                stats_md=summary_stats_md,
                viewpoint_stats_md=viewpoint_stats_md,
                bug_section=bug_section,
                qualitative_context=qualitative_context,
                analysis_focus=analysis_focus,
            )
            core_messages = _new_writer_messages()
            async for heartbeat in _writer_call(core_query, messages=core_messages, step="core"):
                yield heartbeat
            core_text, core_model = _writer_call.out
            writer_models_used.append(core_model)
            core_block = core_text.strip()

            yield sse_event({
                "type": "progress",
                "message": "正在局部复核核心结论的证据边界、原因场景与分析交付覆盖…",
            })
            selected_core = core_block
            try:
                async for heartbeat in _writer_call(
                    _build_writer_core_review_query(analysis_focus, has_bug),
                    messages=core_messages,
                    step="core_review",
                ):
                    yield heartbeat
                review_text, review_model = _writer_call.out
                writer_models_used.append(review_model)
                selected_core = _resolve_core_coverage_review(core_block, review_text)
            except Exception as review_error:
                runtime_log(
                    "问卷报告", "warning",
                    "核心结论的附加证据复核未完成，已沿用原核心结论继续生成",
                    error=type(review_error).__name__,
                )
                yield sse_event({
                    "type": "progress",
                    "message": "核心结论证据复核未完成，已沿用原核心结论继续生成报告。",
                })
            if selected_core != core_block:
                core_block = selected_core
            core_block = clean_writer_output(core_block, step="core")

            for event in _content_events(core_block):
                yield event

            yield sse_event({"type": "progress",
                             "message": f"分章生成 {total_rounds}/{total_rounds}：生成行动建议…"})
            yield sse_event({"type": "chunk", "content": "\n\n"})
            action_query = writer_instruction_block + _build_writer_action_context_query(
                parts_meta,
                part_sections,
                stats_md=summary_stats_md,
                viewpoint_stats_md=viewpoint_stats_md,
                bug_section=bug_section,
                qualitative_context=qualitative_context,
                analysis_focus=analysis_focus,
                selected_core=core_block,
            )
            action_messages = _new_writer_messages()
            async for heartbeat in _writer_call(
                action_query,
                messages=action_messages,
                step="action",
            ):
                yield heartbeat
            action_text, action_model = _writer_call.out
            writer_models_used.append(action_model)
            action_section = _normalize_action_section(action_text)
            if not action_section:
                yield sse_event({
                    "type": "progress",
                    "message": "行动建议格式校验中，正在修正 Markdown 结构…",
                })
                async for heartbeat in _writer_call(
                    _build_writer_action_repair_query(),
                    messages=action_messages,
                    step="action_repair",
                ):
                    yield heartbeat
                repaired_text, repaired_model = _writer_call.out
                writer_models_used.append(repaired_model)
                action_section = _normalize_action_section(repaired_text)
                if not action_section:
                    fallback_body = repaired_text.strip() or action_text.strip()
                    if not fallback_body:
                        raise RuntimeError("行动建议生成结果为空")
                    # 内容已经由行动建议专用轮生成；这里只补齐固定标题，不改任何分析内容。
                    action_section = f"## 行动建议\n\n{fallback_body}"
            action_section = clean_writer_output(action_section, step="action")
            for event in _content_events(action_section):
                yield event

            yield _analysis_progress(
                "writing",
                "completed",
                f"报告正文 {total_rounds}/{total_rounds} 个生成步骤已完成",
            )

            details_divider = "---------------- 以下为详细信息，各位可以按需查看 ----------------"
            assembled = [title_block, core_block, details_divider, *part_sections]
            if bug_section:
                assembled.append(bug_section)
            assembled.append(action_section)
            full_report = "\n\n".join(b for b in assembled if b)

        yield _analysis_progress(
            "finalize",
            "active",
            "正在核对统计引用、整理格式并保存报告",
        )

        if quantitative_first:
            appendix = render_stats_appendix(
                sess.get("stats_blocks") or [],
                sess.get("stats_source") or "python",
                fold=False,
            )
            if appendix:
                full_report = "\n\n".join((full_report.rstrip(), appendix))
        elif scale_stats:
            if part_stats_by_title is None:
                part_stats_by_title = render_qualitative_stats_by_part(stats_md, plan, **scale_stats)
            full_report = inject_qualitative_stats(
                full_report, stats_md, plan, blocks=part_stats_by_title, **scale_stats,
            )
        else:
            full_report = inject_qualitative_stats(full_report, stats_md, plan)

        presentation_sources = part_stats_by_title.values() if scale_stats else ()
        numeric_sources = "\n".join(
            source for source in (stats_md, viewpoint_stats_md, *presentation_sources) if source
        )
        comparison_validation = {
            "status": "incomplete",
            "checked_claim_count": 0,
            "detected_count": 0,
            "applied_count": 0,
            "unresolved_count": 0,
            "changes": [],
            "unresolved": [],
            "repair_limit": MAX_COMPARISON_AUTO_REPAIRS,
            "auto_repair_attempted": False,
            "parser_warnings": [],
            "coverage": "量表均值的最高/最低、两两关系、排序、名次和并列关系",
        }
        try:
            if comparison_catalog_error is not None:
                raise comparison_catalog_error
            initial_comparison_result = survey_stats.analyze_comparison_claims(
                full_report,
                comparison_catalog,
            )
            repairable_issues = [
                issue
                for issue in initial_comparison_result.get("issues") or []
                if issue.get("repairable")
            ]
            comparison_candidates: dict[str, str] = {}
            parser_warnings: list[str] = []
            repair_error = ""
            repair_attempted = False
            if repairable_issues and len(repairable_issues) <= MAX_COMPARISON_AUTO_REPAIRS:
                repair_attempted = True
                yield sse_event({
                    "type": "progress",
                    "message": (
                        f"检测到 {len(initial_comparison_result['issues'])} 处统计比较风险，"
                        "正在进行一次批量句子修补与独立复核…"
                    ),
                })
                try:
                    async for heartbeat in _writer_call(
                        _build_comparison_repair_query(repairable_issues),
                        phase="finalize",
                        step="comparison_repair",
                    ):
                        yield heartbeat
                    repair_text, repair_model = _writer_call.out
                    writer_models_used.append(repair_model)
                    comparison_candidates, parser_warnings = _parse_comparison_repairs(
                        repair_text,
                        repairable_issues,
                    )
                    comparison_candidates = {
                        claim_id: clean_writer_output(replacement, step="comparison_repair")
                        for claim_id, replacement in comparison_candidates.items()
                    }
                except Exception as repair_exc:
                    repair_error = f"自动修补调用失败：{type(repair_exc).__name__}"

            full_report, comparison_validation = _apply_verified_comparison_repairs(
                full_report,
                comparison_catalog,
                initial_comparison_result,
                comparison_candidates,
                numeric_sources,
            )
            comparison_validation.update({
                "auto_repair_attempted": repair_attempted,
                "parser_warnings": parser_warnings,
                "coverage": "量表均值的最高/最低、两两关系、排序、名次和并列关系",
                "catalog_group_count": len(comparison_catalog),
            })
            if repair_error:
                comparison_validation["repair_error"] = repair_error
            if len(repairable_issues) > MAX_COMPARISON_AUTO_REPAIRS:
                comparison_validation["repair_error"] = (
                    f"检测到 {len(repairable_issues)} 处可修补风险，超过单次 "
                    f"{MAX_COMPARISON_AUTO_REPAIRS} 处的安全上限，已保留原文。"
                )
        except Exception as comparison_exc:
            comparison_validation["error"] = (
                f"确定性比较校验未完整执行：{type(comparison_exc).__name__}"
            )
            comparison_validation["risk"] = (
                "报告已保存，但量表均值比较关系未完成自动复核，请人工检查相关结论。"
            )

        drifted = survey_stats.find_numbers_not_in_stats(full_report, numeric_sources)
        if drifted:
            runtime_log(
                "报告数字校验", "warning",
                "发现报告中有无法在统计结果中对应的数字，请人工复核相关结论",
                unmatched_count=len(drifted), examples=drifted[:20],
            )

        full_report = _inject_disclaimer(full_report, mode=sess.get("mode") or "")
        full_report = _inject_research_background(full_report, qualitative_context)
        full_report = normalize_glossary_terms(full_report)
        viewpoint_diagnostics = finalize_viewpoint_diagnostics(
            viewpoint_diagnostics,
            full_report,
            writer_context_included=writer_context_included,
        )
        viewpoint_catalog = viewpoint_diagnostics["catalog"]
        viewpoint_output = viewpoint_diagnostics["writer_output"]
        runtime_log(
            "报告观点校验", "info", "观点证据覆盖检查完成",
            session_id=session_id,
            catalog_entries=viewpoint_catalog["entry_count"],
            context_included=writer_context_included,
            viewpoint_blocks=viewpoint_output["viewpoint_block_count"],
            mention_blocks=viewpoint_output["mention_block_count"],
            status=viewpoint_output["status"],
        )
        # Apply display totals after the raw numbers have been checked and passed to follow-up.
        full_report = fold_categorical_tables(full_report)
        writer_model = ",".join(dict.fromkeys(writer_models_used))
        yield _analysis_progress("finalize", "active", "正在整理报告中的统计图表")
        report_charts = await build_report_charts(
            full_report, scale_distributions=run_input_session.get("scale_distributions"),
            stats_blocks=run_input_session.get("stats_blocks"), report_mode=resolve_report_mode(run_input_session),
            on_attempt_event=report_llm_usage.callback("finalize"),
        )
        # 生成期间仍可能发生改名等非模型写入；提交前重读最新 session，
        # 普通首版写回本 session；精确重复重跑则在历史事务里追加到原卡片。
        sess = require_session_access(session_id, login, loader=get_session)
        precommit_session = deepcopy(sess)
        completion_timing = _report_completion_timing(sess)
        sess.update(completion_timing)
        report_llm_usage.finalize_open_attempts()
        partial_rerun_source = build_partial_rerun_source(run_input_session)
        if partial_rerun_source:
            frozen_inputs["partial_rerun_source"] = deepcopy(partial_rerun_source)
        elif is_crosstab:
            frozen_inputs["qa_open_text"] = freeze_qa_open_text(run_input_session)
        qa_context_md = _build_qa_context({
            **run_input_session, "input_snapshot": frozen_inputs,
            "analysis_artifacts": {"viewpoint_stats_md": viewpoint_stats_md},
        }, full_report)
        snapshot = {
            "report_style": report_style,
            "report_mode": resolve_report_mode(sess), "report_status": "complete", "input_snapshot": frozen_inputs,
            "report_md": full_report,
            "report_charts": report_charts,
            "title": "",
            "qa_context_md": qa_context_md,
            "qa_messages": [],
            "qa_provider": "",
            "qa_model": "",
            "analyst_conv_id": "",
            "analyst_app": "large" if use_large_mode else "standard",
            "report_writer_provider": "direct_llm",
            "report_writer_model": writer_model,
            "report_llm_usage": report_llm_usage.snapshot(),
            "viewpoint_diagnostics": viewpoint_diagnostics,
            "analysis_artifacts": build_analysis_artifacts(
                partial_rerun_source,
                use_large_mode=use_large_mode,
                clustered_themes=clustered_themes,
                report_viewpoints=report_viewpoints,
                viewpoint_stats_md=viewpoint_stats_md,
                cluster_diagnostics=cluster_diagnostics,
                cluster_metrics=cluster_metrics,
            ),
            "comparison_validation": comparison_validation,
            **completion_timing,
        }
        record_model_snapshot(snapshot)
        report_log_phase("saving")
        sess.pop("report_checkpoints", None)
        if rerun_history_id:
            if str(sess.get("rerun_target_history_id") or "").strip() != rerun_history_id:
                raise ValueError("历史重跑目标已变化，本次结果未保存")
            committed_entry, committed_version = append_exact_rerun_to_history(
                rerun_history_id,
                sess,
                snapshot,
                base_version=resolved_base_version,
                instruction=version_instruction,
                login=login,
            )
            _copy_report_version_state(sess, committed_entry)
            sess["rows_fed"] = False
            sess["rerun_target_version"] = committed_version["version"]
            sess["rerun_completed_at"] = beijing_now_iso()
            try:
                save_session(session_id, sess)
            except Exception as save_error:
                # history 已原子提交，不能为恢复临时 session 而反向覆盖并发 QA。
                runtime_log(
                    "报告重跑", "warning",
                    "新版本已经写入历史，但当前页面的临时任务状态同步失败",
                    error=type(save_error).__name__,
                )
        else:
            committed_version = append_report_version(
                sess,
                snapshot,
                kind=resolved_kind,
                base_version=resolved_base_version,
                instruction=version_instruction,
            )
            sess["rows_fed"] = False
            try:
                save_session(session_id, sess)
                save_to_history(session_id, sess)
            except Exception:
                # history 使用原子写；若其提交失败，恢复 session，确保失败不占版本号。
                sess.clear()
                sess.update(precommit_session)
                save_session(session_id, sess)
                raise
        await audit_log(
            request, "survey", "生成报告",
            f"会话：{session_id}；文件：{sess.get('filename', 'unknown')}；模式：{'大样本' if use_large_mode else '标准'}",
            metadata={"session_id": session_id, "filename": sess.get("filename", "unknown"),
                      "large_mode": use_large_mode, "version": committed_version["version"],
                      **({"history_id": rerun_history_id} if rerun_history_id else {})},
        )
        yield _analysis_progress(
            "finalize",
            "completed",
            "报告已完成最终处理并保存",
        )
        yield sse_event({
            "type": "report_done",
            "report_md": full_report,
            "report_charts": committed_version.get("report_charts"),
            "comparison_validation": comparison_validation,
            "report_llm_usage": report_llm_usage.snapshot(),
            "version": committed_version["version"],
            **completion_timing,
            **(
                {
                    "history_id": rerun_history_id,
                    "report_no": committed_entry.get("report_no", ""),
                }
                if rerun_history_id
                else {}
            ),
            **_session_report_version_payload(sess),
        })
    except Exception as e:
        report_log_failure(session_id, error=e, prefix="生成报告失败")
        report_llm_usage.finalize_open_attempts()
        yield _report_llm_status_event()
        yield sse_event({"type": "error", "message": str(e)})
    finally:
        if rerun_target_lock is not None and rerun_target_lock_acquired:
            rerun_target_lock.release()
        generation_lock.release()


# ── 历史版本局部重做 SSE ────────────────────────────────────────


def _partial_scope_evidence(scopes: list) -> str:
    blocks: list[str] = []
    for scope_key, col_idx, part_index, part, entries in scopes:
        lines = [
            f"### scope={scope_key}｜Part {part_index} {part.get('name', '')}｜列 {col_idx}"
        ]
        for entry in entries:
            ids = " / ".join(
                str(value).strip()
                for value in (entry.get("ids") or {}).values()
                if str(value).strip()
            )
            profile = " / ".join(
                f"{key}={value}"
                for key, value in (entry.get("profile") or {}).items()
            )
            prefix = " | ".join(filter(None, [
                f"玩家ID={ids}" if ids else "",
                f"画像={profile}" if profile else "",
            ]))
            lines.append(
                f"- {f'[{prefix}] ' if prefix else ''}{str(entry.get('text') or '').strip()}"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) or "（该范围没有开放题原文）"


def _partial_part_theme_evidence(clustered_themes: dict, part_index: int) -> str:
    selected = {
        str(scope_key): deepcopy(data)
        for scope_key, data in (clustered_themes or {}).items()
        if int(data.get("part_index") or 0) == part_index
    }
    return json.dumps(selected, ensure_ascii=False, separators=(",", ":"))


def _partial_stats_rule(instruction: str, options: dict) -> tuple[str, bool]:
    """Resolve explicit boundaries locally. Only a pure retry may suppress writing."""
    text = re.sub(r"\s+", "", instruction or "").lower()
    if not text:
        return "unchanged", True
    text = re.sub(
        r"(?:不改(?:变|动)?|不调整|保留|保持|沿用)(?:原有?|当前|已有|现有)?(?:样本筛选|样本范围|客观统计|客观表)(?:条件)?(?:不变)?",
        "", text,
    )
    scale = re.search(r"量表|量程|评分|打分|均分|均值|分值|分制|得分|满意度", text)
    combine = re.search(r"合并|强合|合成|并排|放在一起|对比|比较|横向|汇总成|合表", text)
    # A grouping or sample change wins even in a mixed request for subjective counts.
    if (
        re.search(
            r"(?:新增|新建|增加|添加|重新|改用|改成|调整|做|补充|计算|生成|补跑).{0,10}交叉(?:表|分组|统计|分析|对比)?"
            r"|(?:按|根据|依照|以)(?!主观题|开放题|题目|观点|主题|提及人数).{1,18}(?:拆分|分组|分层|分群|细分|分别统计|交叉|分开统计)"
            r"|(?:按|根据|依照|分)(?:不同)?(?:地区|国家|区服|性别|年龄|付费|城市|平台|渠道|人群|等级|新老).{0,12}(?:统计|计算|比较|对比|汇总)"
            r"|(?:修改|改变|新增|调整|更换|更改|更新|重设|重新|取消|放宽|缩小).{0,6}(?:筛选|样本|过滤条件)"
            r"|样本筛选|筛选.{0,12}(?:样本|玩家|用户|受访者)|剔除|过滤掉"
            r"|(?:仅|只)(?:看|保留|统计|分析|纳入)(?!提及|各观点|每个观点|观点|主观题|开放题).{1,12}(?:玩家|用户|样本)"
            r"|显著性|置信区间|相关系数|回归分析|加权均值|未(?:提供|采集|统计)的.{0,10}(?:指标|数据|分组)"
            r"|(?:计算|新增|重算|补算|补充|统计|增加).{0,8}(?:客观(?:题)?(?:统计)?指标|nps|净推荐值|方差|中位数|标准差|分位数)",
            text,
        )
        or (scale and combine and (
            not options or re.search(r"跨(?:不同)?(?:part|章节|量程|量表范围)|不同量程|不同分制", text)
            or len(set(re.findall(r"part(\d+)", text))) > 1
        ))
    ):
        return "unsupported", False

    # Do not let a mention of viewpoints mask another request in the same sentence.
    if re.search(r"观点|主观题|开放题|提及|主题|缺失统计|量级", text):
        remainder = re.sub(
            r"part\d+|q\d+|第?\d+题|主观题|开放题|观点|主题|量级|提及|人数|人次|占比|比例|"
            r"统计|分类|归类|聚类|归纳|频次|排序|从高到低|玩家|回答|缺失|缺少|缺漏|没有|部分兜底|"
            r"请|帮我|针对|只需|仅|只|所有|全部|各个|每个|每道|各|逐题|本次|这些|上述|把|按|标明|列出|"
            r"重跑|补跑|重做|重试|重新|补上|补充|补齐|补全|恢复|计算|整理|展示|生成|标注|明确|具体|准确|精确|"
            r"的|与|和|以及|及|并|、|，|。|；|：|,|\.|！|/|\+|（|）|\(|\)",
            "", text,
        )
        if not remainder:
            return "unchanged", True
    if not scale and re.search(r"改写|重写|润色|精简|优化措辞|文字|分析侧重|强调|重点分析", text) and not re.search(
        r"客观|选项|指标|分组|交叉|样本|人群|分层|分群|拆分|分布|分数|率|平均|新增|合并|加权|推算|估算|[a-z]{2,}",
        text,
    ):
        return "unchanged", False
    return "", False


async def _parse_partial_stats_intent(instruction, options, report_source, on_attempt_event):
    """Use at most one bounded classification call, without rows or computed values."""
    action, retry_only = _partial_stats_rule(instruction, options)
    messages = [
        {"role": "system", "content": (
            '仅解析局部重做要求，输出一个 JSON 对象。目录只列客观量表题。'
            '整理或补跑主观题、开放题的观点统计、观点量级、提及人数与占比、主题归类，'
            '以及只改文字或分析侧重，均返回 {"action":"unchanged"}，不要求这些题在目录内。'
            '若同时提出越界客观统计则优先拒绝。目录为空或多 Part 时禁止合并客观量表。'
            '要求同 Part 的多道量表题合并对比时返回 '
            '{"action":"combine","question_ids":["目录中的ID"],"keep_single":false,"keep_cross":true}。'
            '按用户指定题目和顺序选 ID。默认替换选中题目的单题表并保留已有交叉表。'
            '要求目录之外的客观题、新样本筛选、新交叉分组、跨 Part 或跨量程合并、'
            '未提供的客观统计指标，或不能唯一选定全部量表题时，'
            '返回 {"action":"unsupported"}。箱型图可与合并表一同提供。不得输出统计数字、表格、解释或额外字段。'
        )},
        {"role": "user", "content": json.dumps({
            "instruction": instruction,
            "catalog": [] if action else json.loads(describe_scale_options(options)),
        }, ensure_ascii=False)},
    ]
    response = ""
    attempts = 0
    started = time.monotonic()
    reason = action or "model_unavailable"
    spec = None
    logical_calls = 0

    def record(event):
        nonlocal attempts
        attempts += event.get("status") == "started"
        if on_attempt_event:
            return on_attempt_event(event)

    async def classify():
        nonlocal response, reason
        settings = model_call_options(business_model_key("report", report_source), {
            "models": (LLM_REPORT_MODEL,), "max_tokens": 600,
        })
        budget = min(12, settings.get("timeout_seconds") or 12)
        settings.update(
            models=settings["models"][:1], max_tokens=min(600, settings["max_tokens"]),
            max_http_attempts=1, timeout_seconds=budget, on_attempt_event=record,
            stop_on_truncation_or_timeout=True,
        )
        if settings.get("candidate_settings"):
            candidate = settings["candidate_settings"][0]
            settings["candidate_settings"] = [{**candidate, "max_tokens": min(600, candidate["max_tokens"])}]
        async with asyncio.timeout(budget):
            response, _ = await collect_chat_completion(messages, **settings)
        reason = "invalid_spec"
        spec = parse_partial_stats_spec(response, options)
        reason = spec["action"]
        return spec

    try:
        if action:
            spec = {"action": action}
        else:
            logical_calls = 1
            spec = await classify()
    except TimeoutError:
        reason = "timeout"
        raise ValueError("统计重做意图识别超时，本次保留原报告。请重试或缩短补充要求。") from None
    except ValueError as exc:
        if str(exc) == SCALE_SCOPE_LIMIT:
            reason = "unsupported"
            spec = {"action": reason}
        else:
            raise ValueError("统计重做意图未通过校验，本次保留原报告。请重试。") from None
    except Exception:
        raise ValueError("统计重做意图暂时无法识别，本次保留原报告。请重试。") from None
    finally:
        diagnostics = {
            "reason": reason, "elapsed_seconds": round(time.monotonic() - started, 3),
            "logical_calls": logical_calls, "http_attempts": attempts,
            "input_chars": sum(len(m["content"]) for m in messages) if logical_calls else len(instruction or ""),
            "output_chars": len(response), "selected_count": len((spec or {}).get("question_ids") or []),
            "retry_only": retry_only,
        }
        result_text = {
            "combine": "已识别量表合并范围", "unchanged": "补充要求沿用原客观统计展示",
            "unsupported": "统计要求超出可核验的数据范围", "timeout": "识别统计重做意图超时",
            "invalid_spec": "统计重做意图未通过校验", "model_unavailable": "统计重做意图识别暂不可用",
        }[reason]
        runtime_log("局部重做", "info" if reason in {"combine", "unchanged"} else "warning",
                    result_text, stage="统计重做意图", **diagnostics)
    return spec, diagnostics


async def _partial_scale_distributions(history_id, login, frozen, source, plan):
    distributions = frozen.get("scale_distributions") or source.get("scale_distributions") or []
    expected = frozen.get("source_fingerprint")
    if distributions or not expected:
        return distributions
    try:
        session = require_session_access(history_id, login, loader=get_session)
    except HTTPException:
        return []
    rows = session.get("rows") or []
    if rows and await asyncio.to_thread(source_fingerprint, rows) == expected:
        return await asyncio.to_thread(prepare_scale_distributions, rows, plan)
    return []


@model_operation
async def partial_report_rerun_stream(
    history_id: str,
    request: Request,
    *,
    base_version: int,
    target_type: str,
    target_key: str = "",
    target_keys: list[str] | None = None,
    only_incomplete_scopes: bool = False,
    instruction: str = "",
    usage_tracker: _ReportLLMUsageTracker | None = None,
):
    """Only rerun selected qualitative scopes and atomically append one version."""
    login = await _current_login(request)
    target_id = str(history_id or "").strip()
    lock = _report_rerun_target_lock(target_id)
    if lock.locked():
        yield sse_event({
            "type": "error",
            "message": "该报告正在生成新版本，请等待本次生成完成后再试。",
        })
        return
    await lock.acquire()
    started = time.monotonic()
    report_run_id = uuid.uuid4().hex
    writer_models: list[str] = []
    writer_round_count = 0
    track_writer_usage = usage_tracker.callback("writing") if usage_tracker else None

    def progress(phase: str, phase_index: int, status: str, message: str, **extra):
        return sse_event({
            "type": "partial_rerun_progress",
            "phase": phase,
            "phase_index": phase_index,
            "phase_total": 5,
            "status": status,
            "message": message,
            **extra,
        })

    async def writer_round(
        query: str,
        *,
        messages: list[dict] | None = None,
        step: str = "",
        part_index: int | None = None,
    ):
        nonlocal writer_round_count
        request_messages = list(messages) if messages else [
            _report_writer_system_message(),
        ]
        if query:
            request_messages.append({"role": "user", "content": query})
        options = {"on_attempt_event": track_writer_usage} if track_writer_usage else {}
        repair_timeout = {
            "part_mention_repair": _PART_MENTION_REPAIR_TIMEOUT_SECONDS,
            "part_stats_table_repair": _PART_STATS_TABLE_REPAIR_TIMEOUT_SECONDS,
        }.get(step)
        if repair_timeout is not None:
            options["on_attempt_event"] = _report_writer_attempt_callback(
                track_writer_usage or (lambda event: None), session_id=target_id, run_id=report_run_id,
                phase="writing", step=step, part_index=part_index,
            )
        call = call_model(
            collect_chat_completion, business_model_key("report", report_source),
            prepare_glossary_messages(request_messages), **options,
        )
        if repair_timeout is not None:
            call = asyncio.wait_for(call, timeout=repair_timeout)
        task = asyncio.create_task(call)
        try:
            while True:
                done, _ = await asyncio.wait(
                    {task}, timeout=LLM_STREAM_HEARTBEAT_SECONDS
                )
                if task in done:
                    answer, model = task.result()
                    writer_round_count += 1
                    writer_models.append(model)
                    writer_round.out = normalize_glossary_terms(answer)
                    writer_round.model = model
                    return
                yield sse_event({"type": "heartbeat"})
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    try:
        history = _load_history()
        entry = _find_history_for_login(history, target_id, login)
        if not entry:
            raise HTTPException(status_code=404, detail="历史报告不存在或无权访问")
        if machine_version_count(normalize_report_versions(entry)) >= MAX_REPORT_VERSIONS:
            raise ValueError(
                f"报告版本已达上限（{MAX_REPORT_VERSIONS} 个），请先删除一个旧版本。"
            )
        base = resolve_report_version(entry, base_version)
        report_source = {**entry, **base}
        capability = partial_rerun_capability(entry, base)
        if not capability.get("available"):
            raise ValueError(capability.get("reason") or "该版本不能局部重做")
        frozen = base.get("input_snapshot") or {}
        plan = deepcopy(frozen.get("plan", entry.get("plan")) or {})
        source = deepcopy(frozen.get("partial_rerun_source", entry.get("partial_rerun_source")) or {})
        artifacts = deepcopy(base.get("analysis_artifacts") or {})
        target = resolve_partial_rerun_target(
            plan,
            source,
            target_type=target_type,
            target_key=target_key,
            target_keys=target_keys,
            only_incomplete_scopes=only_incomplete_scopes,
            artifacts=artifacts,
        )
        target_parts = target["target_parts"]
        multi_part = len(target_parts) > 1
        questions = {item["scope_key"]: item for item in capability["questions"]}
        missing_keys = set(capability["missing_scope_keys"])
        expected_plan_fingerprint = str(capability["plan_fingerprint"])
        expected_source_fingerprint = str(capability["source_fingerprint"])
        scope_keys = list(target["scope_keys"])
        target_scopes = scope_tuples_for_keys(plan, source, scope_keys)
        if {str(scope[0]) for scope in target_scopes} != set(scope_keys):
            raise ValueError("局部重做范围已与基础版本不一致")
        yield progress(
            "validate",
            1,
            "completed",
            f"已绑定基础版本 V{base_version}；只处理 {target['target_label']}",
            base_version=base_version,
            target=target,
        )
        supplement = str(instruction or "").strip()
        layouts = deepcopy((base.get("rerun_details") or {}).get("stats_layouts") or {})
        comparison_catalog = frozen.get("comparison_catalog", source.get("comparison_catalog")) or []
        comparisons = {}
        stats_intent = None
        distributions = frozen.get("scale_distributions") or source.get("scale_distributions") or []
        if (supplement and not multi_part) or any(title in layouts for title in target["part_titles"]):
            distributions = await _partial_scale_distributions(target_id, login, frozen, source, plan)
        if supplement:
            options = {} if multi_part else scale_options(
                distributions, plan, comparison_catalog, part_title=target["part_title"],
            )
            yield progress("validate", 1, "active", "正在核对补充要求中的统计范围")
            spec, stats_intent = await _parse_partial_stats_intent(
                supplement, options, report_source,
                usage_tracker.callback("writing") if usage_tracker else None,
            )
            if spec["action"] == "unsupported" or (spec["action"] == "combine" and not options):
                raise ValueError(SCALE_SCOPE_LIMIT + "本次保留原报告。")
            if spec["action"] == "combine":
                layouts[target["part_title"]] = spec
        retry_only = not supplement or bool(stats_intent and stats_intent.get("retry_only"))
        # Restore each inherited layout independently, never offer it as a multi-Part selection.
        for title in target["part_titles"]:
            if spec := layouts.get(title):
                catalog = scale_options(distributions, plan, comparison_catalog, part_title=title)
                comparison = spec, parse_scale_selection(spec["question_ids"], catalog)
                render_scale_comparison(comparison[1])
                comparisons[title] = comparison

        clustered_themes = {
            str(key): value for key, value in (artifacts.get("clustered_themes") or {}).items()
            if isinstance(value, dict)
        }
        cluster_diagnostics = {
            str(key): value for key, value in (artifacts.get("open_text_cluster_diagnostics") or {}).items()
            if isinstance(value, dict)
        }
        partial_cluster_metrics: dict = {
            "scope_count": 0,
            "elapsed_seconds": 0,
        }
        changed_keys = set()
        recovered_keys = []
        updated_keys = []
        failed_keys = []
        skipped_keys = []
        if target_scopes:
            yield progress(
                "themes",
                2,
                "active",
                f"正在重新统计 {len(target_scopes)} 道主观题，其他题沿用原结果",
                scope_keys=scope_keys,
            )
            new_themes: dict = {}
            new_diagnostics: dict = {}
            async for item in _batch_qualitative_analysis(
                source.get("open_text") or {},
                plan,
                source.get("headers") or [],
                target_id,
                deduplicate_respondents=True,
                _scopes_override=target_scopes,
                task_prefix=business_model_key("extract", report_source).partition(".")[0],
                **({"on_attempt_event": usage_tracker.callback("themes")} if usage_tracker else {}),
            ):
                if item[0] == "heartbeat":
                    yield sse_event({"type": "heartbeat"})
                elif item[0] in {"progress", "analysis_progress"}:
                    payload = item[1] if isinstance(item[1], dict) else {"message": item[1]}
                    yield progress(
                        "themes",
                        2,
                        payload.get("status") or "active",
                        payload.get("message") or "正在处理目标题目",
                        **{key: payload[key] for key in (
                            "scope_key", "step", "question_name", "part_name", "part_index",
                            "item_index", "item_total", "impact", "elapsed_seconds",
                        ) if key in payload},
                    )
                elif item[0] == "diagnostics":
                    new_diagnostics = item[1]
                elif item[0] == "analysis_metrics":
                    partial_cluster_metrics = item[1]
                elif item[0] == "result":
                    new_themes = item[1]
            new_themes = {str(k): v for k, v in new_themes.items()}
            new_diagnostics = {str(k): v for k, v in new_diagnostics.items()}
            failures = []
            for key in scope_keys:
                status, reason = partial_theme_status(key, new_themes, new_diagnostics)
                name = questions[key]["question_name"]
                diag = new_diagnostics.get(key) or {}
                if status in {"ok", "degraded"}:
                    clustered_themes[key] = new_themes[key]
                    changed_keys.add(key)
                    if key in missing_keys:
                        recovered_keys.append(key)
                        outcome = "已恢复统计"
                    else:
                        updated_keys.append(key)
                        outcome = "已更新统计"
                else:
                    # A failed rerun must not present stale counts as new evidence.
                    previous = clustered_themes.pop(key, None) or {}
                    if previous.get("themes") or previous.get("all_themes"):
                        changed_keys.add(key)
                    if status == "skipped":
                        skipped_keys.append(key)
                        outcome = "已跳过统计"
                    else:
                        failed_keys.append(key)
                        outcome = "未取得统计，沿用原文兜底"
                    failures.append(f"Part {questions[key]['part_index']} {name}（{reason}）")
                cluster_diagnostics[key] = diag or {
                    "status": "completed" if status in {"ok", "degraded"} else "failed",
                    "reason": reason,
                }
                yield progress(
                    "themes", 2, {"ok": "completed", "skipped": "skipped"}.get(status, "degraded"),
                    f"{name}：{outcome}，{reason}", scope_key=key, theme_status=status,
                    question_name=name, part_index=questions[key]["part_index"],
                    impact=reason if status in {"missing", "degraded"} else "none",
                )
            if (
                retry_only and set(scope_keys) <= missing_keys and not recovered_keys
                and all(part["scope_keys"] for part in target_parts)
            ):
                raise ValueError(
                    "本次未能补齐任何主观题观点统计，已保留原报告，未重写正文，不占用新版本。"
                    + "；".join(failures)
                )
            yield progress(
                "themes",
                2,
                "completed",
                f"恢复 {len(recovered_keys)} 题，更新 {len(updated_keys)} 题，"
                f"未取得统计 {len(failed_keys)} 题，跳过 {len(skipped_keys)} 题",
                elapsed_seconds=partial_cluster_metrics.get("elapsed_seconds", 0),
            )
        else:
            yield progress(
                "themes",
                2,
                "skipped",
                "所选 Part 没有主观题，仅重写客观统计解读",
            )

        report_viewpoints = deepcopy(artifacts.get("report_viewpoints") or [])
        viewpoint_stats_md = str(artifacts.get("viewpoint_stats_md") or "")
        synthesis_diagnostics = (base.get("viewpoint_diagnostics") or {}).get("synthesis") or {}
        if resolve_report_mode(report_source) == "statistics":
            if changed_keys:
                report_viewpoints = []
                synthesis_diagnostics = {"status": "skipped"}
                viewpoint_stats_md = render_viewpoint_stats(clustered_themes, report_viewpoints)
            yield progress(
                "synthesis",
                3,
                "skipped",
                "当前报告方式为统计解读，跳过跨题观点归纳",
            )
        elif changed_keys:
            yield progress(
                "synthesis",
                3,
                "active",
                "目标题目的主题已变化，正在重新执行跨题归纳",
            )
            report_viewpoints = []
            synthesis_diagnostics = {}
            synthesis_outcome = {}
            async for item in build_report_viewpoint_stats(
                clustered_themes,
                source.get("open_text") or {},
                plan,
                source.get("headers") or [],
                **({"on_attempt_event": usage_tracker.callback("synthesis")} if usage_tracker else {}),
            ):
                if item[0] == "heartbeat":
                    yield sse_event({"type": "heartbeat"})
                elif item[0] in {"progress", "analysis_progress"}:
                    payload = item[1] if isinstance(item[1], dict) else {"message": item[1]}
                    if payload.get("status") in {"completed", "skipped", "degraded"}:
                        synthesis_outcome = payload
                        continue
                    yield progress(
                        "synthesis",
                        3,
                        payload.get("status") or "active",
                        payload.get("message") or "正在重算跨题观点",
                        impact=payload.get("impact", "none"),
                    )
                elif item[0] == "diagnostics":
                    synthesis_diagnostics = item[1]
                elif item[0] == "result":
                    report_viewpoints = item[1]
            viewpoint_stats_md = render_viewpoint_stats(
                clustered_themes,
                report_viewpoints,
            )
            yield progress(
                "synthesis",
                3,
                synthesis_outcome.get("status") or ("completed" if report_viewpoints else "skipped"),
                synthesis_outcome.get("message") or (
                    "跨题观点已更新" if report_viewpoints else "未生成跨题观点，保留逐题分析结果"
                ),
                impact=synthesis_outcome.get("impact", "none"),
            )
        else:
            yield progress(
                "synthesis",
                3,
                "skipped",
                "主题未变化，沿用基础版本的跨题观点",
            )

        headers = source.get("headers") or []
        parts_meta = _writer_parts_meta(plan, headers)
        base_report = str(base.get("report_md") or "")
        patched_report = base_report
        stats_blocks_by_part = render_qualitative_stats_by_part(
            source.get("stats_md") or "", plan, scale_distributions=distributions,
            comparison_catalog=comparison_catalog,
        )
        for title, comparison in comparisons.items():
            stats_blocks_by_part[title] = render_qualitative_stats_by_part(
                source.get("stats_md") or "", plan, comparison=comparison,
                scale_distributions=distributions, comparison_catalog=comparison_catalog,
            )[title]

        def recovery_note(keys, *, core=False):
            if not keys:
                return ""
            names = "、".join(f"{questions[k]['question_name']}（QVIEW:{k}）" for k in keys)
            return (
                f"本轮已补齐以下题目的 <subjective_viewpoint_stats>：{names}。"
                "请用目录中可核验的精确提及人数与占比替换原稿中“无提及统计”“多位玩家”“不排序”等兜底表述。"
                "仅在统计可比时排序，部分兜底的题目需注明统计可能偏低，仍缺统计的题目不得估算。"
                + ("请同步更新核心结论中的统计覆盖范围说明。" if core else "")
                + "\n\n"
            )

        rewritten_titles = []
        for part in target_parts:
            part_index = part["part_index"]
            part_title = part["part_title"]
            part_scopes = [scope for scope in target_scopes if scope[2] == part_index]
            part_keys = {str(scope[0]) for scope in part_scopes}
            if (
                multi_part and retry_only and part["scope_keys"]
                and part_keys <= missing_keys and not part_keys.intersection(changed_keys)
            ):
                reason = "未恢复统计" if part_keys else "已有统计全部复用"
                yield progress("writing", 4, "active", f"{part_title} {reason}，保留原章节")
                continue
            yield progress("writing", 4, "active", f"正在重写 {part_title}", part_index=part_index)
            part_meta = parts_meta[part_index - 1]
            base_part = extract_h2_section(base_report, part_title)
            part_label = part_title if target["target_type"] == "part" else "、".join(
                questions[str(scope[0])]["question_name"] for scope in part_scopes
            )
            part_recovered = [key for key in recovered_keys if key in part_keys]
            comparison = comparisons.get(part_title)
            part_stats = stats_blocks_by_part.get(part_title, "")
            if comparison or f"\n**{SCALE_COMPARISON_TITLE}" in part_stats:
                base_part = strip_model_stats_tables(base_part)
            part_viewpoint_stats_md = render_viewpoint_stats(
                clustered_themes, report_viewpoints, part_index=part_index,
            )
            writer_instruction = (
                "原 Part 的旧客观统计表已由系统移除。本轮新统计表已由 Python 计算完毕，"
                "见 <stats>，系统将在校验通过后自动注入。只根据 <stats> 撰写客观统计的文字解读，引用时保持原口径。"
                "禁止计算或改写表格数值、推算未给出的分组或指标。正文任何位置都禁止输出客观统计表，"
                "包括在“相关具体信息引用”下也不要重画客观数值对比表。"
                if comparison else ""
            )
            part_query = (
                "这是一次报告局部重做。只允许重写指定完整 Part；标题、其他 Part、Bug 模块不在本轮范围。\n\n"
                f"<partial_rerun>\n基础版本：V{base_version}\n重做类型：{target['target_type']}\n"
                f"重做目标：{part_label}\n补充要求：{supplement or '无'}\n</partial_rerun>\n\n"
                f"<base_part>\n{base_part}\n</base_part>\n\n"
                f"<stats>\n{part_stats or '（本 Part 无可注入的客观统计表）'}\n</stats>\n\n"
                f"<open_text>\n{_partial_scope_evidence(part_scopes)}\n</open_text>\n\n"
                f"<part_theme_catalog>\n{_partial_part_theme_evidence(clustered_themes, part_index)}\n"
                "</part_theme_catalog>\n\n"
                f"{recovery_note(part_recovered)}"
                f"{part_viewpoint_stats_md}\n\n"
                "基础 Part 中不属于重做目标、且未被新证据影响的有效信息应保留；受新主题影响的总结、观点和引用必须更新。"
                f"不要自行复制客观统计表，系统会在新 Part 校验后确定性注入一次。\n{writer_instruction}\n\n"
                + _build_writer_part_query(part_meta, quantitative_first=False)
            )
            part_messages = [_report_writer_system_message()]
            async for event in writer_round(part_query, messages=part_messages):
                yield event
            new_part = validate_single_part(writer_round.out, part_title)
            part_messages.extend([
                {"role": "user", "content": part_query},
                {"role": "assistant", "content": writer_round.out},
            ])
            includes_stats_block = bool(part_stats and part_stats in new_part)
            if comparison and (includes_stats_block or has_model_stats_table(new_part)):
                yield progress(
                    "writing", 4, "active", "检测到章节草稿夹带客观统计表，正在尝试一次删表纠错",
                )
                repair_query = (
                    "上一轮输出夹带了应由 Python 注入的客观统计表。请仅删除所有客观统计表"
                    "以及复制的系统统计块，逐字保留完整的文字解读和正确的引用。"
                    "不要改写或重新计算数据。仍只输出标题不变的单个完整 Part。"
                )
                repair_started = time.monotonic()
                repair_candidate = ""
                repair_accepted = False
                repair_reason = "删表纠错调用未完成"
                try:
                    async with aclosing(writer_round(
                        repair_query,
                        messages=part_messages,
                        step="part_stats_table_repair",
                        part_index=part_index,
                    )) as events:
                        async for event in events:
                            yield event
                    repair_candidate = writer_round.out
                    repair_reason = "纠错稿未通过单个 Part 结构校验"
                    new_part = validate_single_part(repair_candidate, part_title)
                    repair_accepted = not (
                        (part_stats and part_stats in new_part) or has_model_stats_table(new_part)
                    )
                    repair_reason = "纠错稿已通过校验" if repair_accepted else "纠错稿仍夹带客观统计表"
                except TimeoutError:
                    repair_reason = "删表纠错超时"
                except ValueError:
                    pass
                finally:
                    runtime_log(
                        "局部重做", "info" if repair_accepted else "warning",
                        "已采用章节删表纠错稿" if repair_accepted else "章节删表纠错未通过，保留原报告",
                        run_id=report_run_id, part_index=part_index, step="part_stats_table_repair",
                        elapsed_seconds=round(time.monotonic() - repair_started, 3),
                        timeout_seconds=_PART_STATS_TABLE_REPAIR_TIMEOUT_SECONDS, logical_calls=1,
                        input_chars=len(repair_query) + sum(len(message["content"]) for message in part_messages),
                        output_chars=len(repair_candidate), reason=repair_reason,
                    )
                if not repair_accepted:
                    raise ValueError("模型改写了应由 Python 生成的客观统计表，本次保留原报告。")
                part_messages.extend([
                    {"role": "user", "content": repair_query},
                    {"role": "assistant", "content": repair_candidate},
                ])
            elif includes_stats_block:
                raise ValueError("模型输出夹带了系统统计块，已拒绝重复插表")
            async with aclosing(_repair_part_mentions(
                new_part,
                part_title=part_title,
                part_index=part_index,
                part_stats=part_stats,
                part_viewpoint_stats_md=part_viewpoint_stats_md,
                quantitative_first=False,
                messages=part_messages,
                writer_round=writer_round,
                run_id=report_run_id,
            )) as events:
                async for kind, value in events:
                    if kind == "event":
                        yield value
                    else:
                        new_part = value
            new_part = inject_qualitative_stats(
                new_part,
                source.get("stats_md") or "",
                plan,
                blocks=stats_blocks_by_part,
            )
            if part_stats and new_part.count(part_stats) != 1:
                raise ValueError("新 Part 的客观统计未能安全地只注入一次")
            patched_report = replace_h2_section(
                patched_report,
                part_title,
                new_part,
            )
            rewritten_titles.append(part_title)

        yield progress("writing", 4, "active", "正在同步核心结论、复核结论并更新行动建议")

        has_bug = "## Bug 或待确认问题" in patched_report
        analysis_focus = plan.get("analysis_focus") if isinstance(plan, dict) else None
        core_query = (
            "下面是只替换了目标 Part 后的完整报告。请把它视为已经生成的全部章节，"
            "只重新输出核心结论；未受目标变化影响的结论应保持稳定。\n\n"
            f"{recovery_note(recovered_keys, core=True)}"
            f"<current_report>\n{patched_report}\n</current_report>\n\n"
            f"{viewpoint_stats_md}\n\n"
            + _build_writer_core_query(
                parts_meta,
                has_bug,
                source.get("qualitative_context") or {},
                analysis_focus=analysis_focus,
            )
        )
        async for event in writer_round(core_query):
            yield event
        core_block = writer_round.out.strip()
        review_messages = [
            _report_writer_system_message(),
            {"role": "user", "content": core_query},
            {"role": "assistant", "content": core_block},
            {"role": "user", "content": _build_writer_core_review_query(analysis_focus, has_bug)},
        ]
        try:
            async for event in writer_round("", messages=review_messages):
                yield event
            core_block = _resolve_core_coverage_review(core_block, writer_round.out)
        except Exception as review_error:
            runtime_log(
                "局部重跑", "warning",
                "核心结论附加复核未完成，已保留本轮生成内容",
                error=type(review_error).__name__,
            )
        core_block = clean_writer_output(core_block, step="core")
        patched_report = replace_core_block(patched_report, core_block)

        action_query = (
            "下面是目标 Part 与核心结论已经更新后的完整报告。只重新输出行动建议；"
            "建议必须承接新结论，未受影响的有效动作保持稳定。\n\n"
            f"<current_report>\n{patched_report}\n</current_report>\n\n"
            f"{viewpoint_stats_md}\n\n"
            + _build_writer_action_query(
                parts_meta,
                has_bug,
                source.get("qualitative_context") or {},
                analysis_focus=analysis_focus,
                selected_core=core_block,
            )
        )
        async for event in writer_round(action_query):
            yield event
        action_raw = writer_round.out
        action_section = _normalize_action_section(action_raw)
        if not action_section:
            repair_messages = [
                _report_writer_system_message(),
                {"role": "user", "content": action_query},
                {"role": "assistant", "content": action_raw},
                {"role": "user", "content": _build_writer_action_repair_query()},
            ]
            async for event in writer_round("", messages=repair_messages):
                yield event
            action_section = _normalize_action_section(writer_round.out)
        if not action_section:
            raise ValueError("新行动建议未通过结构校验")
        action_section = clean_writer_output(action_section, step="action")
        patched_report = replace_action_section(patched_report, action_section)
        yield progress(
            "writing",
            4,
            "completed",
            "目标 Part、核心结论和行动建议已完成严格结构校验",
        )

        yield progress(
            "finalize",
            5,
            "active",
            "正在核对基础版本、统计来源与比较关系，全部通过后保存一个新版本",
        )
        comparison_result = survey_stats.analyze_comparison_claims(
            patched_report,
            comparison_catalog,
        )
        patched_report, comparison_validation = _apply_verified_comparison_repairs(
            patched_report,
            comparison_catalog,
            comparison_result,
            {},
            "\n".join(filter(None, [source.get("stats_md") or "", viewpoint_stats_md])),
        )
        comparison_validation.update({
            "auto_repair_attempted": False,
            "coverage": "量表均值的最高/最低、两两关系、排序、名次和并列关系",
            "catalog_group_count": len(comparison_catalog),
        })
        for title, comparison in comparisons.items():
            if render_scale_comparison(comparison[1]) not in extract_h2_section(patched_report, title):
                raise ValueError("量表对比表未通过最终校验，本次保留原报告。")
        report_charts = await build_report_charts(
            patched_report, scale_distributions=distributions,
            stats_blocks=(base.get("input_snapshot") or {}).get("stats_blocks"),
            report_mode=resolve_report_mode(base),
            use_llm=not bool(layouts),
            on_attempt_event=usage_tracker.callback("finalize") if usage_tracker else None,
        )
        for comparison in comparisons.values():
            expected_views = {"rating_stacked"}
            if all(item["dist"]["boxplot_eligible"] for item in comparison[1]):
                expected_views.add("boxplot")
            if not any(
                item["data"]["title"] == SCALE_COMPARISON_TITLE
                and expected_views <= {view["type"] for view in item["recommended"]}
                and len(item["data"].get("stacked_rows") or []) == len(comparison[1])
                for item in report_charts["items"]
            ):
                raise ValueError("量表对比图表未通过校验，本次保留原报告。")
        elapsed_seconds = round(time.monotonic() - started, 3)
        base_cluster_metrics = deepcopy(
            artifacts.get("open_text_cluster_metrics") or {}
        )
        base_cluster_metrics["last_partial_rerun"] = deepcopy(partial_cluster_metrics)
        viewpoint_diagnostics = finalize_viewpoint_diagnostics(
            build_viewpoint_diagnostics(
                clustered_themes, report_viewpoints, viewpoint_stats_md,
                cluster_diagnostics=cluster_diagnostics,
                cluster_metrics=partial_cluster_metrics,
                synthesis_diagnostics=synthesis_diagnostics,
            ),
            patched_report,
            writer_context_included=bool(viewpoint_stats_md),
        )
        updated_artifacts = build_analysis_artifacts(
            source,
            use_large_mode=artifacts.get("report_generation_mode") == "large",
            clustered_themes=clustered_themes,
            report_viewpoints=report_viewpoints,
            viewpoint_stats_md=viewpoint_stats_md,
            cluster_diagnostics=cluster_diagnostics,
            cluster_metrics=base_cluster_metrics,
        )
        rerun_details = {
            "base_version": base_version,
            "target_type": target["target_type"],
            "target_key": target["target_key"],
            "target_keys": target["target_keys"],
            "target_label": target["target_label"],
            "target_part": target["part_title"],
            "target_parts": target["part_titles"],
            "only_incomplete_scopes": target["only_incomplete_scopes"],
            "reused_ok_scope_keys": target["reused_ok_scope_keys"],
            "recovered_scope_keys": recovered_keys,
            "updated_scope_keys": updated_keys,
            "failed_scope_keys": failed_keys,
            "skipped_scope_keys": skipped_keys,
            "scope_keys": scope_keys,
            "changed_sections": [*rewritten_titles, "核心结论", "行动建议"],
            "full_report_rerun": False,
            "elapsed_seconds": elapsed_seconds,
            "theme_elapsed_seconds": partial_cluster_metrics.get("elapsed_seconds", 0),
            "writer_round_count": writer_round_count,
            "writer_models": list(dict.fromkeys(writer_models)),
            **({"stats_layouts": layouts} if layouts else {}),
            **({"stats_intent": stats_intent} if stats_intent else {}),
            "token_usage": {
                "available": False,
                "reason": "当前 LLM 客户端未返回可持久化的 Token usage。",
            },
        }
        version_instruction = supplement or "未填写补充要求，本次为局部重做"
        qa_context_md = _build_qa_context({
            "input_snapshot": {**frozen, "plan": plan, "partial_rerun_source": source},
            "analysis_artifacts": updated_artifacts,
        }, patched_report)
        snapshot = {
            "report_md": patched_report,
            "report_charts": report_charts,
            **{key: deepcopy(base[key]) for key in ("report_mode", "report_style", "report_status", "input_snapshot") if key in base},
            "title": str(base.get("title") or ""),
            "qa_context_md": qa_context_md,
            "qa_messages": [],
            "qa_provider": "",
            "qa_model": "",
            "report_writer_provider": "direct_llm",
            "report_writer_model": ",".join(dict.fromkeys(writer_models)),
            "analyst_conv_id": "",
            "analyst_app": str(base.get("analyst_app") or "standard"),
            "comparison_validation": comparison_validation,
            "analysis_artifacts": updated_artifacts,
            "viewpoint_diagnostics": viewpoint_diagnostics,
            "rerun_details": rerun_details,
            "report_completed_at": beijing_now_iso(timespec="milliseconds"),
            "report_duration_seconds": elapsed_seconds,
        }
        if not frozen.get("partial_rerun_source"):
            snapshot["input_snapshot"] = {**frozen, "plan": plan, "partial_rerun_source": source}
        if distributions:
            if not frozen.get("scale_distributions") and not source.get("scale_distributions"):
                snapshot["input_snapshot"]["scale_distributions"] = distributions
        if usage_tracker:
            usage_tracker.finalize_open_attempts()
            snapshot["report_llm_usage"] = usage_tracker.snapshot()
            totals = snapshot["report_llm_usage"]["totals"]
            if totals["usage_reported_call_count"]:
                rerun_details["token_usage"] = {
                    "available": True,
                    "total_tokens": totals["total_tokens"],
                    "incomplete": bool(totals["usage_missing_call_count"]),
                }
        record_model_snapshot(snapshot)
        committed_entry, committed = append_partial_rerun_to_history(
            target_id,
            snapshot,
            base_version=base_version,
            expected_plan_fingerprint=expected_plan_fingerprint,
            expected_source_fingerprint=expected_source_fingerprint,
            instruction=version_instruction,
            login=login,
        )
        await audit_log(
            request,
            "survey",
            "局部重做报告",
            f"报告：{target_id}；基础版本：V{base_version}；范围：{target['target_label']}",
            metadata={
                "history_id": target_id,
                "base_version": base_version,
                "version": committed["version"],
                "target_type": target["target_type"],
                "scope_keys": scope_keys,
                "elapsed_seconds": elapsed_seconds,
                "full_report_rerun": False,
            },
        )
        yield progress(
            "finalize",
            5,
            "completed",
            f"已保存 V{committed['version']}，更新 {len(rewritten_titles)} 个 Part、核心结论和行动建议",
        )
        yield sse_event({
            "type": "partial_rerun_done",
            "partial_rerun": partial_rerun_capability(committed_entry, committed),
            "history_id": target_id,
            "version": committed["version"],
            "active_version": committed["version"],
            "versions": report_version_summaries(committed_entry),
            "report_md": patched_report,
            "report_charts": committed.get("report_charts"),
            "comparison_validation": comparison_validation,
            "rerun_details": rerun_details,
        })
    except Exception as exc:
        runtime_log(
            "问卷报告", "error", "局部重做失败",
            history_id=target_id,
            stage="partial_rerun",
            error=exc,
        )
        message = exc.detail if isinstance(exc, HTTPException) else str(exc)
        yield sse_event({"type": "error", "message": message or "局部重做失败"})
    finally:
        lock.release()


# ── 当前会话 QA SSE ─────────────────────────────────────────────


def _session_report_version_payload(sess: dict, *, selected: dict | None = None) -> dict:
    versions = normalize_report_versions(sess)
    active = resolve_report_version(sess) if versions else {}
    capability = partial_rerun_capability(sess, selected or active)
    version_count = machine_version_count(versions)
    return {
        "report_style": active.get("report_style", "full"),
        **({"history_id": sess["rerun_target_history_id"]} if sess.get("rerun_target_history_id") else {}),
        "partial_rerun": {
            key: capability[key] for key in (
                "available", "reason", "missing_scope_keys", "degraded_scope_keys", "missing_part_indexes",
            )
        },
        "versions": report_version_summaries(sess),
        "active_version": active.get("version"),
        "next_version": _next_version_number(sess, versions),
        "version_count": version_count,
        "max_versions": MAX_REPORT_VERSIONS,
        # 新版本只能从重新上传后的数据确认页发起；报告页仅保留查看能力。
        "can_generate_version": version_count < MAX_REPORT_VERSIONS,
        "report_mode": resolve_report_mode(active or sess),
        "report_status": active.get("report_status", "complete"),
    }


def _report_session_version_source(session_id: str, sess: dict) -> dict:
    """Read the authoritative archive, including recovery after session save failure."""
    return postwrite_session_version_source(session_id, sess, history_loader=_load_history)


def _qa_version_source(session_id: str, sess: dict) -> dict:
    """Refresh cards confirmed in a separate rerun session without replacing the report."""
    def has_card(version):
        return any(isinstance(m, dict) and m.get("qa_clarify") for m in version.get("qa_messages") or [])

    source = _report_session_version_source(session_id, sess)
    versions = source.get("report_versions") or []
    if source is not sess or not any(has_card(item) for item in versions):
        return source
    target = str(source.get("rerun_target_history_id") or session_id).strip()
    entry = next((item for item in _load_history() if item.get("id") == target
                  and _history_owner_key(item) == _history_owner_key(source)), None)
    if not entry:
        return source
    # 普通会话保存时会合并所有版本，未选中的旧卡片也不能覆盖已确认状态。
    archived = {str(item["version"]): item for item in entry.get("report_versions") or []}
    refreshed = source
    for current in versions:
        latest = archived.get(str(current["version"]))
        if not latest or latest.get("report_md") != current.get("report_md"):
            continue
        messages = latest.get("qa_messages") or []
        if messages == current.get("qa_messages") or not has_card(latest):
            continue
        if refreshed is source:
            refreshed = dict(source)
        update_report_version(refreshed, current["version"], qa_messages=messages)
    return refreshed


def _can_edit_session_report(sess: dict, login: dict | None) -> bool:
    try:
        require_manual_report_access(sess, login)
    except HTTPException:
        return False
    return True


def get_session_report_versions(session_id: str) -> dict:
    """返回当前 session 的报告版本元数据，不包含多份正文。"""
    sess = _report_session_version_source(session_id, get_session(session_id))
    if not _uses_report_versions(sess):
        raise HTTPException(status_code=400, detail="该报告类型不支持版本管理")
    if not normalize_report_versions(sess):
        raise HTTPException(status_code=404, detail="当前任务还没有报告版本")
    return _session_report_version_payload(sess)


def get_session_report_version(session_id: str, version: int | str, login: dict | None = None) -> dict:
    """读取当前 session 的指定报告版本，不改变 active 版本。"""
    sess = _qa_version_source(session_id, get_session(session_id))
    if not _uses_report_versions(sess):
        raise HTTPException(status_code=400, detail="该报告类型不支持版本管理")
    try:
        snapshot = resolve_report_version(sess, version)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        **qa_workbench.public_snapshot(snapshot),
        "version": snapshot["version"],
        "selected_version": snapshot["version"],
        "can_edit": _can_edit_session_report(sess, login),
        **_session_report_version_payload(sess, selected=snapshot),
        "report_style": snapshot.get("report_style", "full"),
        "report_mode": resolve_report_mode(snapshot),
        "report_status": snapshot.get("report_status", "complete"),
    }


def save_manual_report_edit(
    report_id: str, login: dict | None, *, report_md: str, base_version=None, from_history: bool = False,
) -> dict:
    """Pure text save. Never start a writer, audit, or source translation task."""
    session_id = "" if from_history else report_id
    session = None
    history_id = report_id
    if not from_history:
        session = require_session_access(session_id, login, loader=get_session)
        require_manual_report_access(session, login)
        if not _uses_report_versions(session) or not session.get("report_md"):
            raise HTTPException(400, "当前报告尚未完成或不支持编辑正文")
        history_id = session.get("rerun_target_history_id") or session_id
    for target in {report_id, history_id}:
        if (target in _REPORT_CANCEL_EVENTS or _report_generation_lock(target).locked()
                or _report_rerun_target_lock(target).locked()):
            raise HTTPException(409, "报告正在生成、核验或处理追问，请稍后再保存手工版")
    try:
        source, manual, archive_id = save_manual_report(
            history_id, login, report_md=report_md, base_version=base_version,
            session_id=session_id, session=session,
        )
    except OSError as exc:
        runtime_log("手工修订", "error", "手工版写入失败，请保留当前编辑并重试", error=type(exc).__name__)
        raise HTTPException(500, "手工版写入失败，请保留当前编辑并重试") from exc
    result = _session_report_version_payload(source, selected=manual)
    if not archive_id:
        result.pop("history_id", None)
    return {
        **result,
        "ok": True,
        "can_edit": True,
        **({"id": archive_id, "history_id": archive_id} if archive_id else {}),
        "report_versions": result["versions"],
        "active_report_version": manual["version"],
        "selected_version": manual["version"],
        "version_created_at": manual["created_at"],
        "report_engine": (manual.get("input_snapshot") or {}).get("report_engine", ""),
        **{key: manual[key] for key in (
            "version", "kind", "base_version", "created_at", "report_md", "title", "report_charts",
        ) if key in manual},
        "qa_messages": qa_workbench.public_messages(manual.get("qa_messages") or []),
    }


def delete_session_report_version(
    session_id: str,
    version: int | str,
    login: dict | None = None,
) -> dict:
    """在用户明确选择后删除一个旧版本；最后一版受保护。"""
    sess = require_session_access(session_id, login, loader=get_session)
    generation_lock = _report_generation_lock(session_id)
    if generation_lock.locked():
        raise HTTPException(
            status_code=409,
            detail="当前任务正在生成报告，完成后才能删除旧版本。",
        )
    if _report_rerun_target_lock(session_id).locked():
        raise HTTPException(
            status_code=409,
            detail="该报告正在重新生成，完成后才能删除旧版本。",
        )
    if not _uses_report_versions(sess):
        raise HTTPException(status_code=400, detail="该报告类型不支持版本管理")
    rerun_history_id = str(sess.get("rerun_target_history_id") or "").strip()
    has_manual = any(v.get("kind") == "manual" for v in sess.get("report_versions") or [])
    if has_manual:
        # Do not replace a newer archive with the session's older machine list
        # or recreate an expired archive while removing the temporary edit.
        target = rerun_history_id or session_id
        archived = next((h for h in _load_history() if h.get("id") == target), None)
        if archived is None:
            rerun_history_id = ""
        elif _history_owner_key(archived) != _history_owner_key(sess):
            raise HTTPException(404, "历史报告不存在或无权访问")
        elif target == session_id:
            return delete_owned_history_report_version(target, version, login)
    if rerun_history_id:
        result = delete_owned_history_report_version(
            rerun_history_id,
            version,
            login,
        )
        entry = (_report_session_version_source(session_id, sess) if has_manual
                 else find_exact_survey_duplicate_entry(sess, login, rerun_history_id))
        if entry:
            _copy_report_version_state(sess, entry)
            save_session(session_id, sess)
        return result
    predelete_session = deepcopy(sess)
    try:
        deleted = delete_report_version(sess, version)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        save_session(session_id, sess)
        if not has_manual:
            save_to_history(
                session_id,
                sess,
                replace_report_versions=True,
            )
    except Exception:
        sess.clear()
        sess.update(predelete_session)
        save_session(session_id, sess)
        raise
    active = resolve_report_version(sess)
    return {
        **active,
        "ok": True,
        "deleted_version": deleted["version"],
        "version": active["version"],
        "selected_version": active["version"],
        **_session_report_version_payload(sess),
    }


def delete_owned_history_report_version(
    history_id: str,
    version: int | str,
    login: dict | None,
) -> dict:
    """Delete from a history card unless it is being regenerated or queried."""
    target_id = str(history_id or "").strip()
    if _report_rerun_target_lock(target_id).locked():
        raise HTTPException(
            status_code=409,
            detail="原报告正在重新生成，完成后才能删除旧版本。",
        )
    if _report_generation_lock(target_id).locked():
        raise HTTPException(
            status_code=409,
            detail="该历史报告正在处理追问，完成后才能删除旧版本。",
        )
    return _delete_history_report_version(target_id, version, login)


def _history_qa_source(history_id: str, source: dict) -> dict:
    """Use a still-live historical session only when owner, version and source agree."""
    frozen = source.get("input_snapshot") or {}
    if (frozen.get("postwrite_packet") or "partial_rerun_source" in frozen
            or "qa_open_text" in frozen or source.get("open_text")):
        return source
    try:
        live = get_session(history_id)
        if _history_owner_key(live) != _history_owner_key(source):
            return source
        selected = resolve_report_version(live, source.get("version")) if _uses_report_versions(live) else live
        if selected.get("report_md") != source.get("report_md"):
            return source
        if frozen.get("source_fingerprint"):
            if source_fingerprint(live.get("rows") or []) != frozen["source_fingerprint"]:
                return source
        elif source.get("version", 1) != live.get("active_report_version", 1):
            return source
        return {**source, "rows": live.get("rows"), "open_text": live.get("open_text")}
    except (HTTPException, ValueError):
        return source


def _qa_session_snapshot(sess: dict, version: int | None, login: dict | None) -> dict:
    snapshot = resolve_report_version(sess, version)
    target = str(sess.get("rerun_target_history_id") or "").strip()
    if not target:
        return snapshot
    # A separate rerun session can outlive a confirmation made from the archive.
    archived = _find_history_for_login(_load_history(), target, login)
    if not archived or _history_owner_key(archived) != _history_owner_key(sess):
        raise ValueError("原报告不存在或无权访问，请重新打开历史报告")
    latest = resolve_report_version(archived, snapshot["version"])
    if latest.get("report_md") != snapshot.get("report_md"):
        raise ValueError("报告内容已更新，请重新打开该版本后追问")
    return {**snapshot, "qa_messages": latest.get("qa_messages") or []}


@model_operation
async def qa_stream(
    session_id: str,
    question: str,
    request: Request,
    version: int | None = None,
    attachments=None,
    clarify_reply=None,
):
    """当前会话 QA SSE 流程（async generator）。"""
    result = {}
    login = await _current_login(request)
    require_session_access(session_id, login, loader=get_session)
    operation_lock = _report_generation_lock(session_id)
    if operation_lock.locked():
        yield sse_event({
            "type": "error",
            "message": "当前任务正在生成新版本或处理追问，请完成后再试。",
        })
        return
    await operation_lock.acquire()
    completion_lock = None
    archive_lock = None
    try:
        # 与报告重跑共用同一把锁；锁内重读，避免排队请求回写旧版本快照。
        sess = require_session_access(session_id, login, loader=get_session)
        rerun_history_id = str(sess.get("rerun_target_history_id") or "").strip()
        if rerun_history_id and rerun_history_id != session_id:
            candidate_lock = _report_generation_lock(rerun_history_id)
            if candidate_lock.locked():
                raise ValueError("原报告正在生成或处理追问，请完成后再试")
            await candidate_lock.acquire()
            archive_lock = candidate_lock
        sess = _qa_version_source(session_id, sess)
        if any(is_postwrite(v) for v in normalize_report_versions(sess)):
            candidate_lock = _report_rerun_target_lock(str(sess.get("rerun_target_history_id") or session_id))
            if candidate_lock.locked():
                raise ValueError("当前报告正在生成、核验或处理追问，请完成后再试")
            await candidate_lock.acquire()
            completion_lock = candidate_lock
        _assign_session_owner(sess, login)
        uses_versions = _uses_report_versions(sess)
        if uses_versions:
            snapshot = _qa_session_snapshot(sess, version, login)
            selected_version = snapshot["version"]
            qa_source = dict(sess)
            qa_source.update(snapshot)
            qa_source["input_snapshot"] = snapshot.get("input_snapshot")
            if sess.get("report_versions"):
                qa_source["analysis_artifacts"] = snapshot.get("analysis_artifacts")
                if selected_version != sess.get("active_report_version") and not snapshot.get("input_snapshot"):
                    qa_source.pop("open_text", None)
                    qa_source.pop("rows", None)
        else:
            if version not in (None, 1):
                raise ValueError("该报告不支持版本切换")
            snapshot = sess
            selected_version = None
            qa_source = {**sess, "version": 1}
        async with aclosing(_qa_events(qa_source, question, attachments, result, clarify_reply)) as events:
            async for event in events:
                yield event
        qa_model, qa_context = result["model"], result["context"]
        # 模型回答期间可能发生改名；提交 QA 前重读并在最新版本快照上更新。
        sess = require_session_access(session_id, login, loader=get_session)
        if str(sess.get("rerun_target_history_id") or "").strip() != rerun_history_id:
            raise ValueError("报告归档目标已变化，请重新打开报告后追问")
        sess = _qa_version_source(session_id, sess)
        precommit_session = deepcopy(sess)
        snapshot = (
            _qa_session_snapshot(sess, selected_version, login)
            if uses_versions
            else sess
        )
        qa_messages = _qa_turn(snapshot, question, result)
        if uses_versions:
            update_report_version(
                sess,
                selected_version,
                qa_context_md=qa_context,
                qa_provider="direct_llm",
                qa_model=qa_model,
                qa_messages=qa_messages,
            )
        else:
            sess["qa_context_md"] = qa_context
            sess["qa_provider"] = "direct_llm"
            sess["qa_model"] = qa_model
            sess["qa_messages"] = qa_messages
        sess["rows_fed"] = True
        try:
            save_session(session_id, sess)
            if rerun_history_id:
                sync_exact_rerun_qa_to_history(
                    rerun_history_id,
                    sess,
                    selected_version,
                    login=login,
                )
            else:
                save_to_history(session_id, sess)
        except Exception:
            sess.clear()
            sess.update(precommit_session)
            save_session(session_id, sess)
            raise
        await audit_log(
            request, "report", "追问当前报告",
            f"会话：{session_id}；问题：{_short_text(question) if clarify_reply is None else '已按确认选项继续'}",
            metadata={
                "session_id": session_id,
                **({"version": selected_version} if selected_version else {}),
            },
        )
        for event in _qa_completion_events(result, selected_version):
            yield event
    except Exception as e:
        if result.get("qa_diagnostics"):
            await audit_log(request, "report", "追问当前报告", "本轮追问未完成", status="failed",
                            metadata={"session_id": session_id, "qa_diagnostics": result["qa_diagnostics"]})
        runtime_log(
            "报告问答", "error", "回答报告追问失败",
            session_id=session_id,
            error=e,
        )
        yield sse_event({"type": "error", "message": str(e)})
    finally:
        if completion_lock is not None:
            completion_lock.release()
        if archive_lock is not None:
            archive_lock.release()
        operation_lock.release()


# ── 历史报告 QA SSE ─────────────────────────────────────────────


@model_operation
async def history_qa_stream(
    history_id: str,
    question: str,
    history: list,
    request: Request,
    version: int | None = None,
    attachments=None,
    clarify_reply=None,
):
    """历史报告续聊 QA SSE 流程（async generator）。"""
    result = {}
    operation_lock = _report_generation_lock(history_id)
    if operation_lock.locked():
        yield sse_event({
            "type": "error",
            "message": "当前任务正在生成新版本或处理追问，请完成后再试。",
        })
        return
    await operation_lock.acquire()
    completion_lock = None
    try:
        # 路由鉴权后到 SSE 真正开始之间可能有短暂间隔；拿到互斥锁后
        # 重新读取，避免基于生成新版本前的旧快照回答。
        history = _load_history()
        entry = next(h for h in history if h["id"] == history_id)
        if any(is_postwrite(v) for v in normalize_report_versions(entry)):
            candidate_lock = _report_rerun_target_lock(history_id)
            if candidate_lock.locked():
                raise ValueError("当前报告正在生成、核验或处理追问，请完成后再试")
            await candidate_lock.acquire()
            completion_lock = candidate_lock
        uses_versions = _uses_report_versions(entry)
        if uses_versions:
            snapshot = resolve_report_version(entry, version)
            selected_version = snapshot["version"]
            qa_source = dict(entry)
            qa_source.update(snapshot)
            qa_source["input_snapshot"] = snapshot.get("input_snapshot")
            if entry.get("report_versions"):
                qa_source["analysis_artifacts"] = snapshot.get("analysis_artifacts")
        else:
            if version not in (None, 1):
                raise ValueError("该报告不支持版本切换")
            snapshot = entry
            selected_version = None
            qa_source = {**entry, "version": 1}
        qa_source = _history_qa_source(history_id, qa_source)
        async with aclosing(_qa_events(qa_source, question, attachments, result, clarify_reply)) as events:
            async for event in events:
                yield event
        qa_model, qa_context = result["model"], result["context"]

        committed_qa_state: dict = {}

        def _commit_history_qa(current_history: list) -> None:
            current_entry = next(
                (item for item in current_history if item.get("id") == history_id),
                None,
            )
            if current_entry is None:
                raise ValueError("历史记录不存在")
            current_snapshot = (
                resolve_report_version(current_entry, selected_version)
                if uses_versions
                else current_entry
            )
            qa_messages = _qa_turn(current_snapshot, question, result)
            if uses_versions:
                update_report_version(
                    current_entry,
                    selected_version,
                    qa_context_md=qa_context,
                    qa_provider="direct_llm",
                    qa_model=qa_model,
                    qa_messages=qa_messages,
                )
            else:
                current_entry["qa_context_md"] = qa_context
                current_entry["qa_provider"] = "direct_llm"
                current_entry["qa_model"] = qa_model
                current_entry["qa_messages"] = qa_messages
            current_entry["rows_fed"] = True
            committed_qa_state.update({
                "owner_key": _history_owner_key(current_entry),
                "qa_context_md": qa_context,
                "qa_provider": "direct_llm",
                "qa_model": qa_model,
                "qa_messages": qa_messages,
            })

        mutate_history(_commit_history_qa)
        try:
            live_session = get_session(history_id)
            if _history_owner_key(live_session) != committed_qa_state["owner_key"]:
                raise ValueError("历史记录与临时会话归属不一致")
            if uses_versions:
                if not _uses_report_versions(live_session):
                    raise ValueError("历史记录与临时会话的版本模式不一致")
                update_report_version(
                    live_session,
                    selected_version,
                    qa_context_md=committed_qa_state["qa_context_md"],
                    qa_provider=committed_qa_state["qa_provider"],
                    qa_model=committed_qa_state["qa_model"],
                    qa_messages=committed_qa_state["qa_messages"],
                )
            else:
                live_session["qa_context_md"] = committed_qa_state["qa_context_md"]
                live_session["qa_provider"] = committed_qa_state["qa_provider"]
                live_session["qa_model"] = committed_qa_state["qa_model"]
                live_session["qa_messages"] = committed_qa_state["qa_messages"]
            live_session["rows_fed"] = True
            save_session(history_id, live_session)
        except (HTTPException, ValueError):
            # 历史记录仍可追问；临时会话已过期或版本不一致时不阻断结果。
            pass
        await audit_log(
            request, "report", "追问历史报告",
            f"历史报告：{history_id}；问题：{_short_text(question) if clarify_reply is None else '已按确认选项继续'}",
            metadata={
                "history_id": history_id,
                **({"version": selected_version} if selected_version else {}),
            },
        )
        for event in _qa_completion_events(result, selected_version):
            yield event
    except Exception as e:
        if result.get("qa_diagnostics"):
            await audit_log(request, "report", "追问历史报告", "本轮追问未完成", status="failed",
                            metadata={"history_id": history_id, "qa_diagnostics": result["qa_diagnostics"]})
        runtime_log(
            "报告问答", "error", "回答历史报告追问失败",
            history_id=history_id,
            error=e,
        )
        yield sse_event({"type": "error", "message": str(e)})
    finally:
        if completion_lock is not None:
            completion_lock.release()
        operation_lock.release()


# ── Router 前置校验函数 ──────────────────────────────────────────


def validate_columns_ready(session_id: str) -> None:
    """校验列识别前置条件（rows 存在），不满足则 raise HTTPException。"""
    sess = get_session(session_id)
    if not sess.get("rows"):
        raise HTTPException(status_code=400, detail="会话中没有数据")


def columns_require_llm(session_id: str) -> bool:
    """原问卷结构不需模型判断；中文原文直出，其他语言首次需翻译。"""
    sess = get_session(session_id)
    if sess.get("column_provider") != "questionnaire":
        return True
    if _questionnaire_titles_are_chinese(sess.get("columns_detected") or []):
        return False
    return sess.get("questionnaire_translation_status") != "translated"


def validate_plan_ready(session_id: str) -> str:
    """校验方案生成前置条件，并返回当前分析模式。"""
    sess = get_session(session_id)
    if not sess.get("rows"):
        raise HTTPException(status_code=400, detail="会话中没有数据，请先上传文件")
    return sess.get("mode", "")


def validate_plan_confirm_ready(session_id: str) -> None:
    """校验方案确认/修订前置条件，不满足则 raise HTTPException。"""
    sess = get_session(session_id)
    if not sess.get("plan") or not sess.get("rows"):
        raise HTTPException(status_code=400, detail="会话状态丢失，请重新上传文件")


def validate_report_ready(session_id: str, *, allow_bound_api_key: bool = False, allow_uncomputed: bool = False) -> bool:
    """校验报告生成前置条件，返回 use_large_mode 供 router 选择正确的 analyst key。"""
    sess = get_session(session_id)
    if is_retired_quick_report(sess):
        raise HTTPException(status_code=409, detail="旧版逐题快速报告已停用，请使用原始数据重新生成")
    _require_resolved_sample_filter_scope(sess.get("plan") or {})
    if resolve_report_mode(sess) == "quick":
        if not sess.get("rows") or not sess.get("confirmed_columns"):
            raise HTTPException(status_code=400, detail="请先确认数据和题目")
        if not selected_question_keys(sess["confirmed_columns"], sess.get("selected_question_keys")):
            raise HTTPException(status_code=400, detail="请选择至少一道可分析的题目")
        if not sess.get("rerun_target_history_id") and not sess.get("plan"):
            raise HTTPException(status_code=400, detail="请先确认分析方案，再生成快速总结")
        _check_sample_filter_not_empty(sess["rows"], sess.get("plan") or {})
        _check_part_filters_not_empty(sess["rows"], sess.get("plan") or {})
        if not has_task_model("insight.writer", (postwrite_config.LLM_POSTWRITE_MODEL,)):
            raise HTTPException(status_code=500, detail="未配置快速总结写作模型")
        return False
    if not (sess.get("plan") and sess.get("rows") and (allow_uncomputed or sess.get("stats_md"))):
        raise HTTPException(status_code=400, detail="请先完成统计计算")
    if not LLM_API_KEY and not (allow_bound_api_key and current_llm_api_key()):
        raise HTTPException(status_code=500, detail="未配置 LLM_API_KEY")
    if not has_task_model(business_model_key("report", sess), (LLM_REPORT_MODEL,)):
        raise HTTPException(status_code=500, detail="未配置 LLM_REPORT_MODEL")
    return sess.get("mode") == "crosstab" or any(
        len(v) > LARGE_SAMPLE_THRESHOLD for v in sess.get("open_text", {}).values()
    )


def validate_qa_ready(session_id: str, version: int | None = None) -> None:
    """校验统一直连 QA 的报告与模型配置前置条件。"""
    sess = get_session(session_id)
    qa_source = sess
    if _uses_report_versions(sess):
        try:
            selected = resolve_report_version(sess, version)
            qa_source = {**sess, **selected}
        except ValueError as exc:
            if not normalize_report_versions(sess):
                raise HTTPException(status_code=400, detail="请先生成报告") from exc
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    elif version not in (None, 1):
        raise HTTPException(status_code=400, detail="该报告不支持版本切换")
    if not sess.get("report_md"):
        raise HTTPException(status_code=400, detail="请先生成报告")
    if not LLM_API_KEY:
        raise HTTPException(status_code=500, detail="未配置 LLM_API_KEY")
    if not has_task_model(business_model_key("qa", qa_source), (LLM_QA_MODEL, *LLM_QA_FALLBACK_MODELS)):
        raise HTTPException(status_code=500, detail="未配置 LLM_QA_MODEL")


def prepare_history_qa_context(
    history_id: str,
    login: dict | None,
    version: int | None = None,
) -> list:
    """加载历史记录并校验统一直连 QA 的前置条件。"""
    history = _load_history()
    entry = _find_history_for_login(history, history_id, login)
    if not entry:
        raise HTTPException(status_code=404, detail="历史记录不存在")
    qa_source = entry
    if _uses_report_versions(entry):
        try:
            selected = resolve_report_version(entry, version)
            qa_source = {**entry, **selected}
        except ValueError as exc:
            if not normalize_report_versions(entry):
                raise HTTPException(
                    status_code=400,
                    detail="该历史记录没有可追问的报告",
                ) from exc
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    elif version not in (None, 1):
        raise HTTPException(status_code=400, detail="该报告不支持版本切换")
    if not entry.get("report_md"):
        raise HTTPException(status_code=400, detail="该历史记录没有可追问的报告")
    if not LLM_API_KEY:
        raise HTTPException(status_code=500, detail="未配置 LLM_API_KEY")
    if not has_task_model(business_model_key("qa", qa_source), (LLM_QA_MODEL, *LLM_QA_FALLBACK_MODELS)):
        raise HTTPException(status_code=500, detail="未配置 LLM_QA_MODEL")
    return history


def has_session_model(session_id, kind, legacy):
    sess = get_session(session_id)
    key = "survey.translation" if kind == "columns" and sess.get("column_provider") == "questionnaire" else "survey.columns" if kind == "columns" else business_model_key(kind, sess)
    return has_task_model(key, legacy)
