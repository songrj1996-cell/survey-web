"""Pure contracts for safe, version-bound partial survey-report reruns."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re

import survey_stats

from app.services.report_engine import _open_text_scopes, _theme_failure_summary, clean_writer_output


PARTIAL_RERUN_SCHEMA_VERSION = 1
_ALLOWED_OPEN_TEXT_FIELDS = (
    "respondent_key",
    "player_id",
    "ids",
    "profile",
    "segments",
    "text",
    "source",
    "parent_question",
    "parent_index",
    "other_option",
)
_H1_OR_H2_RE = re.compile(r"(?m)^(#{1,2})[ \t]+(.+?)[ \t]*$")


def _canonical_sha256(value) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_plan_fingerprint(plan: dict) -> str:
    if not isinstance(plan, dict):
        return ""
    return _canonical_sha256(plan)


def _sanitize_open_text(open_text: dict) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = {}
    for raw_key, raw_entries in (open_text or {}).items():
        if not isinstance(raw_entries, list):
            continue
        entries: list[dict] = []
        for raw_entry in raw_entries:
            if not isinstance(raw_entry, dict):
                continue
            entry = {
                field: deepcopy(raw_entry[field])
                for field in _ALLOWED_OPEN_TEXT_FIELDS
                if field in raw_entry
            }
            entry["text"] = str(entry.get("text") or "").strip()
            if entry["text"]:
                entries.append(entry)
        result[str(raw_key)] = entries
    return result


def _headers_from_session(sess: dict, plan: dict) -> list[str]:
    rows = sess.get("rows") or []
    if rows and isinstance(rows[0], list):
        return [str(value or "") for value in rows[0]]
    indexes = [
        int(col.get("index"))
        for col in plan.get("columns") or []
        if isinstance(col, dict) and isinstance(col.get("index"), int)
    ]
    headers = [""] * (max(indexes, default=-1) + 1)
    for col in plan.get("columns") or []:
        index = col.get("index") if isinstance(col, dict) else None
        if isinstance(index, int) and index < len(headers):
            headers[index] = str(col.get("name") or f"列{index}")
    return headers


def freeze_qa_open_text(sess: dict) -> dict:
    """Evidence only. A crosstab archive never grants partial regeneration."""
    return {
        "headers": _headers_from_session(sess, sess.get("plan") or {}),
        "open_text": _sanitize_open_text(sess.get("open_text") or {}),
    }


def build_partial_rerun_source(sess: dict) -> dict | None:
    """Persist only source material required after the temporary session expires."""
    plan = sess.get("plan")
    if (
        not isinstance(plan, dict)
        or (sess.get("mode") or "") in {"comment", "interview", "annotate", "crosstab"}
        or not isinstance(sess.get("open_text"), dict)
        or not str(sess.get("stats_md") or "").strip()
    ):
        return None

    source_payload = {
        **freeze_qa_open_text(sess),
        "stats_md": str(sess.get("stats_md") or ""),
        "stats_source": str(sess.get("stats_source") or "python"),
        "scale_distributions": deepcopy(sess.get("scale_distributions") or []),
        "analysis_mode": str(sess.get("analysis_mode") or ""),
        "mode": str(sess.get("mode") or ""),
        "qualitative_context": deepcopy(sess.get("qualitative_context") or {}),
        "file_sha256": str(sess.get("file_sha256") or ""),
        "questionnaire_sha256": str(sess.get("questionnaire_sha256") or ""),
    }
    if plan.get("sample_filter"):
        source_payload["sample_filter"] = deepcopy(plan["sample_filter"])
    comparison_catalog = []
    if sess.get("rows"):
        try:
            comparison_catalog = survey_stats.build_comparison_fact_catalog(
                sess.get("rows") or [],
                plan,
            )
        except Exception:
            comparison_catalog = []
    source_payload["comparison_catalog"] = comparison_catalog
    return {
        "schema_version": PARTIAL_RERUN_SCHEMA_VERSION,
        "plan_fingerprint": build_plan_fingerprint(plan),
        "source_fingerprint": _canonical_sha256(source_payload),
        **source_payload,
    }


def verify_partial_rerun_source(source: dict) -> bool:
    if not isinstance(source, dict):
        return False
    payload = {
        key: deepcopy(value)
        for key, value in source.items()
        if key not in {"schema_version", "plan_fingerprint", "source_fingerprint"}
    }
    expected = str(source.get("source_fingerprint") or "")
    return bool(expected) and _canonical_sha256(payload) == expected


def build_analysis_artifacts(
    source: dict | None,
    *,
    use_large_mode: bool,
    clustered_themes: dict,
    report_viewpoints: list[dict],
    viewpoint_stats_md: str,
    cluster_diagnostics: dict,
    cluster_metrics: dict,
) -> dict:
    return {
        "schema_version": PARTIAL_RERUN_SCHEMA_VERSION,
        "plan_fingerprint": str((source or {}).get("plan_fingerprint") or ""),
        "source_fingerprint": str((source or {}).get("source_fingerprint") or ""),
        "qualitative_mode": "clustered" if clustered_themes else "raw_text",
        "report_generation_mode": "large" if use_large_mode else "standard",
        "clustered_themes": deepcopy(clustered_themes or {}),
        "report_viewpoints": deepcopy(report_viewpoints or []),
        "viewpoint_stats_md": str(viewpoint_stats_md or ""),
        "open_text_cluster_diagnostics": deepcopy(cluster_diagnostics or {}),
        "open_text_cluster_metrics": deepcopy(cluster_metrics or {}),
    }


def _scope_rows(plan: dict, source: dict) -> list[dict]:
    headers = source.get("headers") or []
    rows: list[dict] = []
    for scope_key, col_idx, part_index, part, entries in _open_text_scopes(
        source.get("open_text") or {},
        plan,
    ):
        if part_index < 1:
            continue
        col = next(
            (
                item for item in plan.get("columns") or []
                if item.get("index") == col_idx
            ),
            None,
        )
        question_name = str(
            (col or {}).get("name")
            or (headers[col_idx] if col_idx < len(headers) else f"列{col_idx}")
        )
        rows.append({
            "scope_key": str(scope_key),
            "column_index": col_idx,
            "question_name": question_name,
            "part_index": part_index,
            "part_title": f"Part {part_index} {part.get('name', '')}".strip(),
            "response_count": len(entries),
        })
    return rows


def _scope_records(records: dict | None) -> dict[str, dict]:
    # Live results can use numeric column indexes. JSON versions always have string keys.
    if not isinstance(records, dict):
        return {}
    return {str(key): value for key, value in records.items() if isinstance(value, dict)}


def partial_theme_status(scope_key: str, clustered_themes: dict, diagnostics: dict) -> tuple[str, str]:
    """Derive display state from version artifacts, never from or into the frozen source."""
    diag = diagnostics.get(scope_key) or {}
    stop = str(diag.get("stop_reason") or "")
    reason = str(diag.get("reason") or diag.get("skipped_reason") or "").strip()
    # Merge failures may include the upstream error. Expose only a short, local explanation.
    if reason.startswith("主题合并失败："):
        reason = "主题合并失败，" + _theme_failure_summary(reason)
    elif reason == "主题提取未返回 themes":
        reason = "未提取到有效主题"
    elif not re.fullmatch(r"[\u4e00-\u9fff，。/、（） 0-9]{1,64}", reason):
        reason = ""
    if stop in {"no_responses", "identifier_column"} or (
        diag.get("status") == "skipped" and scope_key not in clustered_themes
    ):
        return "skipped", reason or {
            "no_responses": "没有符合条件的有效回答",
            "identifier_column": "标识或编号字段，已跳过统计",
        }.get(stop, "上次已跳过该题")

    result = clustered_themes.get(scope_key) or {}
    themes = result.get("all_themes") or result.get("themes")
    if isinstance(themes, list) and themes and diag.get("status") != "failed":
        if diag.get("quality_status") == "degraded":
            return "degraded", "部分批次使用兜底结果" + (f"，{reason}" if reason else "")
        return "ok", f"已有 {len(themes)} 个主题统计"
    return "missing", reason or {
        "scope_deadline": "逐题分析达到总时间预算",
        "rate_limited": "模型服务限流，未取得本题回答的归类结果",
        "merge_failed": "主题合并失败",
        "no_themes": "未提取到有效主题",
        "no_classifications": "分类阶段未产生任何主题归属",
        "split_failed": "拆批重试后仍未取得有效主题",
    }.get(stop, "上次未生成主观题观点统计，已回退原文")


def partial_rerun_capability(entry: dict, snapshot: dict) -> dict:
    unavailable = {
        "available": False,
        "reason": "该版本生成时尚未保存局部重做所需的受控分析产物。",
        "parts": [],
        "questions": [],
        "missing_scope_keys": [],
        "degraded_scope_keys": [],
        "missing_part_indexes": [],
    }
    if (snapshot.get("input_snapshot") or {}).get("report_engine") == "postwrite-v1":
        return {**unavailable, "reason": "此版本采用先写作后核验，可整份重写或继续未完成核验；暂不支持旧版按章节或题目重做。"}
    if (entry.get("mode") or "") in {"comment", "interview", "annotate", "crosstab"}:
        return {**unavailable, "reason": "当前报告类型暂不支持局部重做。"}
    frozen = snapshot.get("input_snapshot") or {}
    plan = frozen.get("plan", entry.get("plan"))
    source = frozen.get("partial_rerun_source", entry.get("partial_rerun_source"))
    artifacts = snapshot.get("analysis_artifacts")
    if not isinstance(plan, dict) or not isinstance(source, dict) or not isinstance(artifacts, dict):
        return unavailable
    plan_fingerprint = build_plan_fingerprint(plan)
    if (
        not plan_fingerprint
        or not verify_partial_rerun_source(source)
        or plan_fingerprint != source.get("plan_fingerprint")
        or plan_fingerprint != artifacts.get("plan_fingerprint")
        or source.get("source_fingerprint") != artifacts.get("source_fingerprint")
        or source.get("sample_filter") != plan.get("sample_filter")
    ):
        return {**unavailable, "reason": "报告的数据或分析方案指纹不一致，已拒绝套用旧产物。"}

    questions = _scope_rows(plan, source)
    themes = _scope_records(artifacts.get("clustered_themes"))
    diagnostics = _scope_records(artifacts.get("open_text_cluster_diagnostics"))
    for question in questions:
        question["theme_status"], question["theme_status_reason"] = partial_theme_status(
            question["scope_key"], themes, diagnostics,
        )
    parts = []
    for index, part in enumerate(plan.get("parts") or [], 1):
        items = [item for item in questions if item["part_index"] == index]
        keys = {
            status: [item["scope_key"] for item in items if item["theme_status"] == status]
            for status in ("missing", "degraded", "ok")
        }
        parts.append({
            "part_index": index,
            "part_title": f"Part {index} {part.get('name', '')}".strip(),
            "scope_keys": [item["scope_key"] for item in items],
            "missing_scope_keys": keys["missing"],
            "degraded_scope_keys": keys["degraded"],
            "ok_scope_keys": keys["ok"],
            "theme_status": (
                "missing" if keys["missing"] else "degraded" if keys["degraded"]
                else "ok" if items else "objective_only"
            ),
        })
    return {
        "available": bool(parts),
        "reason": "" if parts else "当前分析方案没有可重写的 Part。",
        "parts": parts,
        "questions": questions,
        "missing_scope_keys": [key for part in parts for key in part["missing_scope_keys"]],
        "degraded_scope_keys": [key for part in parts for key in part["degraded_scope_keys"]],
        "missing_part_indexes": [part["part_index"] for part in parts if part["missing_scope_keys"]],
        "plan_fingerprint": plan_fingerprint,
        "source_fingerprint": source.get("source_fingerprint"),
        "qualitative_mode": artifacts.get("qualitative_mode") or "raw_text",
    }


def resolve_partial_rerun_target(
    plan: dict,
    source: dict,
    *,
    target_type: str,
    target_key: str = "",
    target_keys: list[str] | None = None,
    only_incomplete_scopes: bool = False,
    artifacts: dict | None = None,
) -> dict:
    capability = partial_rerun_capability(
        {"plan": plan, "partial_rerun_source": source},
        {
            "analysis_artifacts": {
                "plan_fingerprint": source.get("plan_fingerprint"),
                "source_fingerprint": source.get("source_fingerprint"),
                **(artifacts or {}),
            }
        },
    )
    target_type = str(target_type or "").strip().lower()
    # The list is authoritative for new clients. The single key is a compatibility fallback.
    requested = {str(key).strip() for key in target_keys or [] if str(key).strip()}
    if not requested and str(target_key).strip():
        requested = {str(target_key).strip()}
    if not requested:
        raise ValueError("请至少选择一个 Part 或一道主观题")

    reused_ok_scope_keys = []
    if target_type == "question":
        selected = [q for q in capability["questions"] if q["scope_key"] in requested]
        keys = [q["scope_key"] for q in selected]
        if set(keys) != requested:
            raise ValueError("目标题目不属于当前基础版本")
        indexes = {q["part_index"] for q in selected}
        parts = [part for part in capability["parts"] if part["part_index"] in indexes]
        reused_ok_scope_keys = [
            key for part in parts for key in part["ok_scope_keys"] if key not in requested
        ]
        labels = [q["question_name"] for q in selected]
        scope_keys = list(keys)
        only_incomplete_scopes = False
    elif target_type == "part":
        try:
            indexes = {int(key) for key in requested}
        except (TypeError, ValueError) as exc:
            raise ValueError("目标 Part 无效") from exc
        parts = [part for part in capability["parts"] if part["part_index"] in indexes]
        if len(parts) != len(indexes):
            raise ValueError("目标 Part 不属于当前基础版本")
        keys = [str(part["part_index"]) for part in parts]
        labels = [part["part_title"] for part in parts]
        scope_keys = [key for part in parts for key in part["scope_keys"]]
        if only_incomplete_scopes:
            incomplete = set(capability["missing_scope_keys"] + capability["degraded_scope_keys"])
            to_retry = [key for key in scope_keys if key in incomplete]
            if to_retry:
                scope_keys = to_retry
                reused_ok_scope_keys = [key for part in parts for key in part["ok_scope_keys"]]
    else:
        raise ValueError("重做范围必须是 question 或 part")

    return {
        "target_type": target_type,
        "target_key": keys[0],
        "target_keys": keys,
        "target_label": "、".join(labels),
        "part_index": parts[0]["part_index"],
        "part_title": parts[0]["part_title"],
        "part_indexes": [part["part_index"] for part in parts],
        "part_titles": [part["part_title"] for part in parts],
        # Writing needs the whole Part, including questions whose statistics are reused.
        "target_parts": [
            {key: part[key] for key in ("part_index", "part_title", "scope_keys")}
            for part in parts
        ],
        "scope_keys": scope_keys,
        "reused_ok_scope_keys": reused_ok_scope_keys,
        "only_incomplete_scopes": only_incomplete_scopes,
    }


def scope_tuples_for_keys(plan: dict, source: dict, scope_keys: list[str]) -> list:
    wanted = {str(key) for key in scope_keys}
    return [
        scope
        for scope in _open_text_scopes(source.get("open_text") or {}, plan)
        if str(scope[0]) in wanted
    ]


def extract_h2_section(report_md: str, heading_text: str) -> str:
    heading = f"## {heading_text}"
    lines = str(report_md or "").splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == heading]
    if len(starts) != 1:
        raise ValueError(f"基础报告中的 `{heading}` 必须且只能出现一次")
    start = starts[0]
    end = next(
        (index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")),
        len(lines),
    )
    return "\n".join(lines[start:end]).strip()


def _validate_single_part_structure(part_md: str, expected_title: str) -> str:
    text = str(part_md or "").strip()
    headings = list(_H1_OR_H2_RE.finditer(text))
    expected = f"## {expected_title}"
    if not text or sum(match.group(0).strip() == expected for match in headings) != 1:
        raise ValueError(f"新 Part 必须且只能包含标题 `{expected}`")
    invalid = [
        match.group(0).strip()
        for match in headings
        if match.group(1) == "#" or match.group(0).strip() != expected
    ]
    if invalid:
        raise ValueError("新 Part 不得夹带其他 H1/H2 标题")
    if not text.startswith(expected):
        raise ValueError("新 Part 必须从目标 H2 标题开始")
    return text


def validate_single_part(part_md: str, expected_title: str) -> str:
    text = _validate_single_part_structure(part_md, expected_title)
    return clean_writer_output(text, step="part", expected_heading=f"## {expected_title}")


def replace_h2_section(report_md: str, heading_text: str, replacement: str) -> str:
    validated = _validate_single_part_structure(replacement, heading_text)
    old = extract_h2_section(report_md, heading_text)
    if str(report_md).count(old) != 1:
        raise ValueError("基础 Part 无法唯一定位")
    return str(report_md).replace(old, validated, 1)


def replace_core_block(report_md: str, replacement: str) -> str:
    text = str(replacement or "").strip()
    if (
        not text.startswith("<!--CORE_START-->")
        or not text.endswith("<!--CORE_END-->")
        or text.count("<!--CORE_START-->") != 1
        or text.count("<!--CORE_END-->") != 1
        or len(re.findall(r"(?m)^## (?:核心结论|总体判断)[ \t]*$", text)) != 1
    ):
        raise ValueError("新核心结论未通过严格结构校验")
    pattern = re.compile(
        r"<!--CORE_START-->.*?<!--CORE_END-->",
        re.DOTALL,
    )
    if len(pattern.findall(report_md or "")) != 1:
        raise ValueError("基础报告的核心结论无法唯一定位")
    return pattern.sub(lambda _match: text, report_md, count=1)


def replace_action_section(report_md: str, replacement: str) -> str:
    if any(line.strip() == "## 行动建议" for line in report_md.splitlines()):
        return replace_h2_section(report_md, "行动建议", replacement)
    action = validate_single_part(replacement, "行动建议")
    return f"{report_md.rstrip()}\n\n{action}"
