"""调研分析的"分析方案"数据结构 + 解析 + 卡片渲染 + 用户意图判断。

planner Dify 应用输出一段 JSON（用 ```json 围栏包），描述这份问卷怎么分析：
- columns: 每列的题型，以及是否用作画像维度
- parts:   报告章节划分（每个 part 内同时含客观题和主观题，**不**按题型割裂）
- cross_tabs: 画像 × 题目的交叉分析建议
- analysis_focus: 可选的报告分析主线与交付要求
- open_questions: planner 自己拿不准、想问用户的事

bot 拿到 plan 后渲染成飞书卡片让用户确认。用户回 "OK" 进入计算；回别的 → 喂回 planner 出新 plan 再确认。
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from math import isfinite
from typing import Any

from survey_stats import (
    SAMPLE_NUMERIC_OPERATORS, SAMPLE_OPTION_OPERATORS, _make_normalizer, parse_sample_number, sample_condition_text,
)

from app.core.column_roles import (
    is_profile_dim,
    is_profile_grouping,
    normalize_profile_fields,
    normalize_attachment_bindings,
    profile_scope,
    question_type,
)

VALID_ROLES = {
    "id",
    "mlbbid",
    "profile_dim",  # 仅兼容旧 plan；新数据统一使用 single_choice + use_as_profile
    "single_choice",
    "multi_choice",
    "scale",
    "matrix_scale",
    "matrix_single",
    "matrix_multi",
    "open_text",
    "attachment",
    "ignore",
}

# 不参与统计的"标识列"角色（不强制归入某个 part）
NON_STAT_ROLES = ("id", "mlbbid", "ignore", "attachment")
# 矩阵题角色（一道题跨多列）
MATRIX_ROLES = ("matrix_scale", "matrix_single", "matrix_multi")
ANALYSIS_FOCUS_STRING_FIELDS = (
    "core_question",
    "report_organization",
    "evidence_role",
)
ANALYSIS_FOCUS_LIST_FIELDS = (
    "supporting_analyses",
    "expected_deliverables",
    "avoid_structures",
)


# ============================================================================
# Plan 解析
# ============================================================================


def parse_plan_from_llm(
    answer: str,
    header_count: int,
    *,
    require_analysis_focus: bool = False,
    ignore_analysis_focus: bool = False,
    ignore_sample_filter: bool = False,
    allow_confirmed_multi_subject: bool = True,
    require_confirmation_for_global: bool = False,
    confirmed_columns: list[dict] | None = None,
) -> tuple[dict | None, str | None]:
    """从 LLM 回复抽 JSON plan。返回 (plan, error_msg)。

    LLM 输出会有各种"脏"格式：```json 围栏、单引号、尾随逗号、夹杂解释文字等。
    顺序：抽块 → sanitize → json.loads → schema 校验。任一失败返回 (None, 简短原因)。
    """
    raw = _extract_json_block(answer)
    if raw is None:
        return None, "no JSON block found in LLM output"

    cleaned = _sanitize_json(raw)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as e:
        return None, f"json decode failed: {e}"

    if not isinstance(data, dict):
        return None, "top-level JSON is not an object"

    if ignore_analysis_focus:
        data.pop("analysis_focus", None)
    if ignore_sample_filter:
        warning = data.pop("sample_filter_warning", None)
        if isinstance(warning, dict):
            _remove_filter_warning_question(data, warning)
        data.pop("sample_filter", None)
    rule = data.get("sample_filter")
    if not allow_confirmed_multi_subject and isinstance(rule, dict) and rule.get("confirmed_multi_subject") is True:
        return None, "confirmed_multi_subject requires explicit confirmation in a revision"
    if require_confirmation_for_global and isinstance(rule, dict) and rule.get("confirmed_multi_subject") is not True:
        return None, "multi-subject global sample_filter requires confirmed_multi_subject: true"

    columns = data.get("columns")
    cross_tabs = data.get("cross_tabs")
    if isinstance(columns, list) and isinstance(cross_tabs, list):
        profile_indexes = {
            column.get("index")
            for column in columns
            if isinstance(column, dict) and is_profile_dim(column)
        }
        data["cross_tabs"] = [
            cross_tab
            for cross_tab in cross_tabs
            if not (
                isinstance(cross_tab, dict)
                and cross_tab.get("question_index") in profile_indexes
            )
        ]

    err = _validate_plan(
        data,
        header_count,
        require_analysis_focus=require_analysis_focus,
        sample_filter_columns=(
            {c["index"]: c for c in _expand_plan_columns(data, confirmed_columns)}
            if confirmed_columns and (
                "sample_filter" in data or "sample_filter_warning" in data
                or (isinstance(data.get("parts"), list) and any(
                    isinstance(part, dict) and "filter" in part for part in data["parts"]
                ))
            ) else None
        ),
    )
    if err:
        return None, err
    for column in data["columns"]:
        normalize_profile_fields(column)
    normalize_attachment_bindings(data["columns"])
    return data, None


def parse_crosstab_plan(answer: str) -> tuple[dict | None, str | None]:
    """跑数表模式专用的轻量 plan 解析（只要 parts + open_questions）。

    crosstab 模式的章节是语义化的（name + scope），不绑定清数列号，
    所以不走严格的 _validate_plan。返回 ({"parts":[...], "open_questions":[...]}, None)
    或 (None, error)。
    """
    raw = _extract_json_block(answer)
    if raw is None:
        return None, "no JSON block found in LLM output"
    try:
        data = json.loads(_sanitize_json(raw))
    except json.JSONDecodeError as e:
        return None, f"json decode failed: {e}"
    if not isinstance(data, dict):
        return None, "top-level JSON is not an object"

    parts_in = data.get("parts")
    if not isinstance(parts_in, list) or not parts_in:
        return None, "parts missing or empty"
    parts: list[dict] = []
    for p in parts_in:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        if not name:
            continue
        parts.append({"name": name, "scope": str(p.get("scope") or "").strip()})
    if not parts:
        return None, "no valid chapter in parts"

    oqs_in = data.get("open_questions") or []
    open_questions = [str(q).strip() for q in oqs_in if str(q).strip()] \
        if isinstance(oqs_in, list) else []

    return {"parts": parts, "open_questions": open_questions}, None


def _extract_json_block(text: str) -> str | None:
    """优先抓 ```json...``` 围栏；没有就抓首个平衡的 {...}。"""
    fence = re.search(r"```(?:json)?\s*\n?(.*?)```", text, flags=re.DOTALL)
    if fence:
        return fence.group(1).strip()
    # 退化：扫第一个 { ，按花括号深度找匹配
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _sanitize_json(s: str) -> str:
    """处理 LLM 常见的"脏"输出：
    1. 去除 // 行注释（"" 内除外）
    2. 去除 /* ... */ 块注释
    3. 移除 array / object 末尾多余的逗号 `,]` `,}`
    4. 不替换单引号——容易误伤字符串内容；让 json.loads 抛错由上层重试更安全。
    """
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.DOTALL)
    # 行注释：避免把字符串里的 // 也吃掉，简单做法是逐行扫
    out_lines = []
    for line in s.splitlines():
        in_str = False
        escape = False
        cut = len(line)
        i = 0
        while i < len(line):
            ch = line[i]
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = not in_str
            elif not in_str and ch == "/" and i + 1 < len(line) and line[i + 1] == "/":
                cut = i
                break
            i += 1
        out_lines.append(line[:cut])
    s = "\n".join(out_lines)
    # 末尾逗号
    s = re.sub(r",(\s*[\]\}])", r"\1", s)
    return s


def _validate_analysis_focus(data: dict, *, required: bool) -> str | None:
    """校验可选分析主线；旧 plan 缺少该字段时保持兼容。"""
    if "analysis_focus" not in data:
        return "analysis_focus missing" if required else None

    focus = data.get("analysis_focus")
    if not isinstance(focus, dict):
        return "analysis_focus must be an object"

    required_fields = (*ANALYSIS_FOCUS_STRING_FIELDS, *ANALYSIS_FOCUS_LIST_FIELDS)
    unexpected = sorted(set(focus) - set(required_fields))
    if unexpected:
        return f"analysis_focus has unexpected fields: {unexpected}"
    missing = [field for field in required_fields if field not in focus]
    if missing:
        return f"analysis_focus missing fields: {missing}"

    for field in ANALYSIS_FOCUS_STRING_FIELDS:
        value = focus.get(field)
        if not isinstance(value, str):
            return f"analysis_focus.{field} must be a string"
        focus[field] = value.strip()
        if not focus[field]:
            return f"analysis_focus.{field} must be non-empty"

    for field in ANALYSIS_FOCUS_LIST_FIELDS:
        value = focus.get(field)
        if not isinstance(value, list):
            return f"analysis_focus.{field} must be a list"
        if any(not isinstance(item, str) or not item.strip() for item in value):
            return f"analysis_focus.{field} must contain non-empty strings"
        focus[field] = [item.strip() for item in value]
    if not focus["expected_deliverables"]:
        return "analysis_focus.expected_deliverables must be non-empty"
    return None


def _validate_sample_filter(data: dict, cols_by_index: dict[int, dict]) -> str | None:
    if "sample_filter" not in data:
        return None
    rule = data["sample_filter"]
    if isinstance(rule, dict) and not isinstance(rule.get("confirmed_multi_subject", False), bool):
        return "sample_filter.confirmed_multi_subject must be boolean"
    return _validate_condition_filter(rule, cols_by_index, "sample_filter")


def _validate_condition_filter(rule, cols_by_index: dict[int, dict], field: str) -> str | None:
    if not isinstance(rule, dict):
        return f"{field} must be an object"
    if "allowed_options" in rule:
        return f"{field}.allowed_options cannot be combined with a condition"
    index = rule.get("column_index")
    if type(index) is not int or index not in cols_by_index:
        return f"{field} must reference an existing column"
    column = cols_by_index[index]
    role = question_type(column)
    op = rule.get("op")
    if not isinstance(op, str) or op not in SAMPLE_NUMERIC_OPERATORS and op not in SAMPLE_OPTION_OPERATORS:
        return f"{field}.op is invalid"
    if not isinstance(rule.get("exclude_blank", True), bool):
        return f"{field}.exclude_blank must be boolean"
    description = rule.get("description")
    if not isinstance(description, str) or not re.search(r"[\u3400-\u9fff]", description):
        return f"{field}.description must be a non-empty Chinese explanation"

    normalize = _make_normalizer(column.get("value_aliases"))
    if op in SAMPLE_NUMERIC_OPERATORS:
        value = rule.get("value")
        if "values" in rule or not (type(value) is int or type(value) is float and isfinite(value)):
            return f"{field} numeric operation requires a finite numeric value and no values"
        if role not in {"scale", "single_choice"}:
            return f"{field} numeric operation requires a scale or numeric single_choice column"
        options = column.get("options")
        if role == "single_choice" and options and not any(
            parse_sample_number(normalize(str(option)).strip()) is not None for option in options
        ):
            return f"{field} numeric operation requires numeric single_choice options"
    else:
        values = rule.get("values")
        if "value" in rule or not isinstance(values, list) or not values or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            return f"{field} option operation requires non-empty string values and no value"
        if role not in {"single_choice", "multi_choice"}:
            return f"{field} option operation requires a single_choice or multi_choice column"
        declared = {}
        for option in column.get("options") or []:
            if isinstance(option, str) and option.strip():
                canonical = normalize(option).strip()
                declared[canonical.casefold()] = canonical
        keys = [normalize(value).strip().casefold() for value in values]
        if any(key not in declared for key in keys):
            return f"{field} references unknown options"
        rule["values"] = list(dict.fromkeys(declared[key] for key in keys))
    rule.setdefault("exclude_blank", True)
    rule["description"] = description.strip()
    return None


_SAMPLE_FILTER_WARNING_CODES = {"multi_subject_single_metric"}


def _validate_sample_filter_warning(data: dict, cols_by_index: dict[int, dict]) -> str | None:
    if "sample_filter_warning" not in data:
        return None
    if "sample_filter" in data:
        return "sample_filter and sample_filter_warning are mutually exclusive"
    warning = data["sample_filter_warning"]
    if not isinstance(warning, dict):
        return "sample_filter_warning must be an object"
    code = warning.get("code")
    if not isinstance(code, str) or code not in _SAMPLE_FILTER_WARNING_CODES:
        return "sample_filter_warning.code is invalid"
    index = warning.get("filter_column_index")
    if type(index) is not int or question_type(cols_by_index.get(index) or {}) not in {
        "scale", "single_choice", "multi_choice",
    }:
        return "sample_filter_warning must reference an existing eligible column"
    for field in ("filter_column_name", "requested_condition", "reason"):
        value = warning.get(field)
        if not isinstance(value, str) or not value.strip():
            return f"sample_filter_warning.{field} must be a non-empty string"
        warning[field] = value.strip()
    for field in ("detected_subjects", "suggested_actions"):
        values = warning.get(field)
        if not isinstance(values, list) or not values or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            return f"sample_filter_warning.{field} must contain non-empty strings"
        warning[field] = [value.strip() for value in values]
    subjects = {subject.casefold() for subject in warning["detected_subjects"]}
    if len(subjects) < 2:
        return "sample_filter_warning.detected_subjects must identify multiple objects"
    if len(warning["suggested_actions"]) > max(4, len(subjects)):
        return "sample_filter_warning.suggested_actions exceeds the allowed length"
    return None


def _remove_filter_warning_question(plan: dict, warning: dict) -> None:
    questions = plan.get("open_questions")
    if isinstance(questions, list):
        plan["open_questions"] = [question for question in questions if question != warning.get("reason")]


def _validate_part_filter(rule, cols_by_index: dict[int, dict]) -> str | None:
    if not isinstance(rule, dict):
        return "part.filter must be an object"
    if "allowed_options" not in rule:
        return _validate_condition_filter(rule, cols_by_index, "part.filter")
    if any(field in rule for field in ("op", "value", "values")):
        return "part.filter.allowed_options cannot be combined with a condition"
    index = rule.get("column_index")
    column = cols_by_index.get(index) if type(index) is int else None
    if not column or question_type(column) != "single_choice":
        return "part.filter must reference a single_choice column"
    options = column.get("options")
    if not isinstance(options, list) or not any(isinstance(option, str) and option.strip() for option in options):
        return "part.filter column must declare options"
    allowed = rule["allowed_options"]
    if not isinstance(allowed, list) or not allowed or any(
        not isinstance(option, str) or not option.strip() for option in allowed
    ):
        return "part.filter.allowed_options must be non-empty strings"
    normalize = _make_normalizer(column.get("value_aliases"))
    declared = {normalize(str(option)).strip().casefold() for option in options if str(option).strip()}
    resolved = [normalize(option).strip() for option in allowed]
    if any(option.casefold() not in declared for option in resolved):
        return "part.filter references unknown options"
    rule["allowed_options"] = resolved
    return None


def _validate_plan(
    data: dict,
    header_count: int,
    *,
    require_analysis_focus: bool = False,
    sample_filter_columns: dict[int, dict] | None = None,
) -> str | None:
    """schema 校验。返回 None=通过，否则返回错误描述。"""
    focus_error = _validate_analysis_focus(
        data,
        required=require_analysis_focus,
    )
    if focus_error:
        return focus_error

    cols = data.get("columns")
    if not isinstance(cols, list) or not cols:
        return "columns missing or empty"

    seen_indexes: set[int] = set()
    for c in cols:
        if not isinstance(c, dict):
            return "columns contains non-object element"
        idx = c.get("index")
        if not isinstance(idx, int) or idx < 0 or idx >= header_count:
            return f"column index out of range: {idx}"
        if idx in seen_indexes:
            return f"duplicate column index: {idx}"
        seen_indexes.add(idx)
        raw_role = c.get("role")
        if raw_role not in VALID_ROLES:
            return f"invalid role: {raw_role}"
        if "use_as_profile" in c and not isinstance(c.get("use_as_profile"), bool):
            return f"column {idx} use_as_profile must be boolean"
        normalize_profile_fields(c)
        role = question_type(c)
        if role == "multi_choice" and not c.get("delimiter"):
            # 允许 LLM 不给 delimiter，下游会启发式识别；不报错
            pass
        if role in ("scale", "matrix_scale"):
            if not isinstance(c.get("min"), (int, float)):
                return f"scale column {idx} missing min"
            if not isinstance(c.get("max"), (int, float)):
                return f"scale column {idx} missing max"
        if role in MATRIX_ROLES:
            # 矩阵题展开成每列一行：每列须标明所属矩阵题(matrix_group)与该行标签(matrix_row)
            if not isinstance(c.get("matrix_group"), str) or not c["matrix_group"].strip():
                return f"matrix column {idx} missing matrix_group"
            if not isinstance(c.get("matrix_row"), str) or not c["matrix_row"].strip():
                return f"matrix column {idx} missing matrix_row"
        # value_aliases 是可选字段；如果给了，结构必须是 {canonical: [aliases...]}
        aliases = c.get("value_aliases")
        if aliases is not None:
            if not isinstance(aliases, dict):
                return f"column {idx} value_aliases must be dict"
            for canon, lst in aliases.items():
                if not isinstance(canon, str):
                    return f"column {idx} value_aliases canonical must be string"
                if not isinstance(lst, list) or any(
                    not isinstance(a, str) for a in lst
                ):
                    return f"column {idx} value_aliases[{canon}] must be list of strings"

    parts = data.get("parts")
    if not isinstance(parts, list) or not parts:
        return "parts missing or empty"
    cols_by_index = {c["index"]: c for c in cols}
    filter_columns = cols_by_index if sample_filter_columns is None else sample_filter_columns
    filter_error = _validate_sample_filter_warning(data, filter_columns) or _validate_sample_filter(data, filter_columns)
    if filter_error:
        return filter_error
    part_index_filters: dict[int, list[tuple[int, frozenset[str] | None] | None]] = {}
    filter_parent_indexes: set[int] = set()
    # id / ignore 不参与章节统计，允许不在任何 part 里；其他角色必须至少归到一个 part。
    # 带单选题筛选条件的 Part 可以复用同一组业务题，用于按互斥选项分别成章。
    must_be_in_part = {
        c["index"] for c in cols if question_type(c) not in NON_STAT_ROLES
    }
    for p in parts:
        if not isinstance(p, dict):
            return "parts contains non-object element"
        if not isinstance(p.get("name"), str) or not p["name"].strip():
            return "part name missing"
        ci = p.get("column_indexes")
        if not isinstance(ci, list) or not ci:
            return f"part {p.get('name')!r} missing column_indexes"
        part_filter = p.get("filter")
        filter_key: tuple[int, frozenset[str] | None] | None = None
        if "filter" in p:
            filter_error = _validate_part_filter(part_filter, filter_columns)
            if filter_error:
                return f"part {p['name']!r}: {filter_error}"
            filter_idx = part_filter["column_index"]
            allowed = part_filter.get("allowed_options")
            filter_key = (filter_idx, frozenset(option.casefold() for option in allowed) if allowed else None)
            filter_parent_indexes.add(filter_idx)
            if filter_idx in ci:
                return f"part {p.get('name')!r} must not analyze its own filter column"
        for idx in ci:
            if idx not in seen_indexes:
                return f"part references unknown column index: {idx}"
            existing_filters = part_index_filters.setdefault(idx, [])
            if existing_filters:
                if filter_key is None or any(existing is None for existing in existing_filters):
                    return f"column index {idx} appears in multiple unfiltered parts"
                for existing in existing_filters:
                    assert existing is not None
                    if existing[0] != filter_key[0]:
                        return f"column index {idx} uses different filter columns across parts"
                    if existing[1] is None or filter_key[1] is None:
                        return f"column index {idx} can only be reused with disjoint allowed_options part filters"
                    if existing[1] & filter_key[1]:
                        return f"column index {idx} has overlapping part filters"
            existing_filters.append(filter_key)
    for filter_idx in filter_parent_indexes:
        parent_placements = part_index_filters.get(filter_idx) or []
        if not any(placement is None for placement in parent_placements):
            return f"filter column {filter_idx} must appear in an unfiltered overview part"
    # 必须分章节的列（即所有参与统计的题型）
    # 必须恰好出现在某个 part 里
    part_indexes_seen = set(part_index_filters)
    missing = must_be_in_part - part_indexes_seen
    if missing:
        return f"stats columns not in any part: {sorted(missing)}"
    extra = part_indexes_seen - seen_indexes
    if extra:
        return f"part references columns not in columns list: {sorted(extra)}"

    cross_tabs = data.get("cross_tabs", [])
    if cross_tabs and not isinstance(cross_tabs, list):
        return "cross_tabs must be list"
    profile_dims = {c["index"] for c in cols if is_profile_grouping(c)}
    for ct in cross_tabs:
        if not isinstance(ct, dict):
            return "cross_tabs contains non-object"
        pi = ct.get("profile_index")
        qi = ct.get("question_index")
        if pi not in profile_dims:
            return f"cross_tab.profile_index {pi} is not a profile_dim"
        if qi not in seen_indexes or qi == pi:
            return f"cross_tab.question_index {qi} invalid"

    open_qs = data.get("open_questions", [])
    if not isinstance(open_qs, list):
        return "open_questions must be list"
    if warning := data.get("sample_filter_warning"):
        if warning["reason"] not in open_qs:
            data["open_questions"] = [*open_qs, warning["reason"]]

    return None


# ============================================================================
# Plan 渲染（飞书卡片）
# ============================================================================


_CHINESE_ORDINALS = {
    1: "一", 2: "二", 3: "三", 4: "四", 5: "五",
    6: "六", 7: "七", 8: "八", 9: "九", 10: "十",
    11: "十一", 12: "十二", 13: "十三", 14: "十四", 15: "十五",
}


_ROLE_LABELS: dict[str, tuple[str, str]] = {
    "id": ("🆔", "用户ID（不参与统计）"),
    "mlbbid": ("🎮", "MLBB ID（不参与统计）"),
    "profile_dim": ("📊", "画像维度"),
    "profile_analysis": ("📊", "画像 · 进入分析与引用标注"),
    "profile_label": ("🏷️", "画像 · 仅引用标注"),
    "single_choice": ("✅", "单选题"),
    "multi_choice": ("☑️", "多选题"),
    "scale": ("🔢", "量表题"),
    "matrix_scale": ("📐", "矩阵打分"),
    "matrix_single": ("🔘", "矩阵单选"),
    "matrix_multi": ("🧮", "矩阵多选"),
    "open_text": ("💬", "开放题"),
    "attachment": ("📎", "附件链接"),
    "ignore": ("⏸️", "忽略"),
}

# 渲染顺序
_ROLE_ORDER = (
    "id", "mlbbid", "profile_dim", "profile_analysis", "profile_label", "single_choice", "multi_choice",
    "scale", "matrix_scale", "matrix_single", "matrix_multi", "open_text", "attachment", "ignore",
)


def render_plan_for_user(plan: dict, headers: list[str]) -> str:
    """渲染 plan 成飞书卡片 markdown。"""
    cols_by_role: dict[str, list[dict]] = {}
    for c in plan["columns"]:
        if is_profile_dim(c):
            display_role = "profile_label" if profile_scope(c) == "label" else "profile_analysis"
        else:
            display_role = question_type(c)
        cols_by_role.setdefault(display_role, []).append(c)

    lines: list[str] = ["📋 **我的分析方案，请你确认**", ""]

    # 报告结构
    lines.append("📑 **报告结构**")
    for i, p in enumerate(plan["parts"], 1):
        if i > 1:
            lines.append("")  # 部分之间留空行做视觉分隔
        ordinal = _CHINESE_ORDINALS.get(i, str(i))
        lines.append(f"**第{ordinal}部分：{p['name']}**")
        part_filter = p.get("filter")
        if isinstance(part_filter, dict):
            filter_col = find_column(plan, part_filter.get("column_index")) or {}
            filter_name = filter_col.get("name") or _short_name(headers, part_filter.get("column_index"))
            separator = "" if "allowed_options" in part_filter else " "
            lines.append(f"适用人群：{filter_name}{separator}{sample_condition_text(part_filter)}")
        for j, idx in enumerate(p["column_indexes"], 1):
            col = find_column(plan, idx) or {}
            name = col.get("name") or _short_name(headers, idx)
            # 用 `1、` 而非 `1.`：飞书 MD 会把 `1.` 解析成有序列表并吞掉数字
            lines.append(f"{j}、{name}")
    lines.append("")

    # 列分类
    lines.append("🔖 **列分类**")
    for role in _ROLE_ORDER:
        cols = cols_by_role.get(role)
        if not cols:
            continue
        emoji, label = _ROLE_LABELS[role]
        lines.append(f"  {emoji} **{label}**")
        for c in cols:
            name = c.get("name") or _short_name(headers, c["index"])
            extra = ""
            actual_role = question_type(c)
            if actual_role == "multi_choice" and c.get("delimiter"):
                extra = f"（分隔符: `{c['delimiter']}`）"
            elif actual_role == "scale":
                extra = f"（{c.get('min')}–{c.get('max')}）"
            elif role == "profile_label" and actual_role == "open_text":
                extra = "（开放题不支持进入画像分析，已按仅标注处理）"
            lines.append(f"    · {name}{extra}")
            # 每列下方展示同义合并（如果有）
            aliases = c.get("value_aliases") or {}
            for canonical, alias_list in aliases.items():
                others = [a for a in alias_list if a.strip() != canonical.strip()]
                if not others:
                    continue
                # 限制长度，避免卡片过长
                preview = others[:5]
                more = f" +{len(others) - 5}" if len(others) > 5 else ""
                lines.append(
                    f"      ↪ 「{canonical}」 ← {', '.join(preview)}{more}"
                )
    lines.append("")

    # 交叉分析
    cross = plan.get("cross_tabs") or []
    if cross:
        lines.append("🔀 **交叉分析**")
        for ct in cross:
            p_col = find_column(plan, ct["profile_index"]) or {}
            q_col = find_column(plan, ct["question_index"]) or {}
            p_name = p_col.get("name") or _short_name(headers, ct["profile_index"])
            q_name = q_col.get("name") or _short_name(headers, ct["question_index"])
            lines.append(f"  · {p_name} × {q_name}")
        lines.append("")
    else:
        lines.append("🔀 **交叉分析**：（无）")
        lines.append("")

    # planner 提的疑问
    open_qs = plan.get("open_questions") or []
    if open_qs:
        lines.append("❓ **我还有几个不确定的地方想问你**")
        for i, q in enumerate(open_qs, 1):
            lines.append(f"  {i}. {q}")
        lines.append("")

    # 信心较低的列
    low_conf = [
        c for c in plan["columns"]
        if c.get("confidence") and c["confidence"].lower() in ("low", "medium")
    ]
    if low_conf:
        lines.append("⚠️ **信心较低的列**（请你确认我猜对没）")
        for c in low_conf:
            name = c.get("name") or _short_name(headers, c["index"])
            if is_profile_dim(c):
                display_role = "profile_label" if profile_scope(c) == "label" else "profile_analysis"
            else:
                display_role = question_type(c)
            emoji, label = _ROLE_LABELS.get(display_role, ("", display_role))
            lines.append(f"  · {name} → {emoji} {label}（信心: {c['confidence']}）")
        lines.append("")

    # 操作提示
    lines.append("---")
    lines.append("👉 确认无误请回复 **OK**。")
    lines.append("👉 否则请直接告诉我要改什么（例：'年龄段是画像不是单选；多选题分隔符是 ；'）。")
    return "\n".join(lines)


def _short_name(headers: list[str], idx: int) -> str:
    if idx < 0 or idx >= len(headers):
        return f"列{idx}"
    name = (headers[idx] or "").strip().replace("\n", " ")
    if not name:
        return f"列{idx}"
    return name if len(name) <= 20 else name[:18] + "…"


# ============================================================================
# 用户意图：是确认还是修订
# ============================================================================


_APPROVAL_TOKENS = {
    "ok",
    "OK",
    "Ok",
    "oK",
    "确认",
    "确定",
    "好的",
    "好",
    "可以",
    "开始",
    "go",
    "Go",
    "yes",
    "Yes",
    "是",
    "对",
    "嗯",
    "行",
    "确认无误",
    "无误",
}


def is_user_approval(text: str) -> bool:
    """判断短消息是否表示确认。

    规则：8 字以内（去除标点和空白后）且整体在 APPROVAL_TOKENS 集合里。
    长文本一律视为修订意见——避免"OK 但是年龄段错了"被当成 OK。
    """
    if not text:
        return False
    stripped = re.sub(r"[\s.,!?。！？，、]+", "", text)
    if len(stripped) > 8:
        return False
    return stripped in _APPROVAL_TOKENS


# ============================================================================
# 工具函数：从 plan 推一些信息
# ============================================================================


def header_count_from_plan(plan: dict) -> int:
    """从 plan 推断原表头列数（用于 parse 重试时校验）。"""
    cols = plan.get("columns") or []
    if not cols:
        return 0
    return max(int(c["index"]) for c in cols) + 1


def find_column(plan: dict, idx: int) -> dict | None:
    for c in plan.get("columns") or []:
        if c.get("index") == idx:
            return c
    return None


# ============================================================================
# 同义合并增强（C 路线）：扫全表 unique 值 → LLM 反查同义 → 写回 plan
# ============================================================================


def parse_aliases_json(
    answer: str,
) -> tuple[dict[str, dict[str, list[str]]] | None, str | None]:
    """从 LLM 回复抽 alias 映射。返回 ({col_idx_str: {canonical: [aliases]}}, error_msg)。

    LLM 输出格式约定：
    ```json
    {
      "<col_index>": {
        "<canonical>": ["alias1", "alias2", ...]
      },
      ...
    }
    ```
    没有同义可合并的列对应值是 `{}`（也允许整个 col 不出现）。
    """
    raw = _extract_json_block(answer)
    if raw is None:
        return None, "no JSON block in alias enrichment output"
    cleaned = _sanitize_json(raw)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as e:
        return None, f"json decode failed: {e}"
    if not isinstance(data, dict):
        return None, "top-level not object"

    out: dict[str, dict[str, list[str]]] = {}
    for col_key, mapping in data.items():
        if not isinstance(mapping, dict):
            continue
        clean_mapping: dict[str, list[str]] = {}
        for canon, lst in mapping.items():
            if not isinstance(canon, str):
                continue
            if not isinstance(lst, list):
                continue
            aliases = [a for a in lst if isinstance(a, str)]
            if aliases:
                clean_mapping[canon.strip()] = [a.strip() for a in aliases]
        out[str(col_key)] = clean_mapping  # 允许空 dict，表示该列无同义
    return out, None


def apply_aliases_to_plan(
    plan: dict, aliases_data: dict[str, dict[str, list[str]]]
) -> dict:
    """把 alias 映射写回 plan["columns"][i]["value_aliases"]。原地修改并返回 plan。"""
    for c in plan.get("columns") or []:
        idx_key = str(c.get("index"))
        if idx_key in aliases_data:
            mapping = aliases_data[idx_key]
            if mapping:
                c["value_aliases"] = mapping
            else:
                # 显式空 dict → 清掉旧 aliases（如果有）
                c.pop("value_aliases", None)
    return plan


# ============================================================================
# 列识别（LLM 题型识别）：解析 + 合并进 plan
# ============================================================================


def parse_columns_from_llm(
    answer: str, header_count: int
) -> tuple[list[dict] | None, str | None]:
    """从 LLM 回复抽「题型识别」结果。返回 (questions, error_msg)。

    期望 schema： {"questions": [{name_zh, role, column_indexes, ...}, ...]}
    一道题一个对象；矩阵题 column_indexes 含多列、rows 与之一一对应。
    """
    raw = _extract_json_block(answer)
    if raw is None:
        return None, "no JSON block found in column-detect output"
    cleaned = _sanitize_json(raw)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as e:
        return None, f"json decode failed: {e}"

    if isinstance(data, list):
        questions = data
    elif isinstance(data, dict):
        questions = data.get("questions")
    else:
        return None, "top-level JSON is not object/list"
    if not isinstance(questions, list) or not questions:
        return None, "questions missing or empty"

    seen: set[int] = set()
    for q in questions:
        if not isinstance(q, dict):
            return None, "questions contains non-object"
        raw_role = q.get("role")
        if raw_role not in VALID_ROLES:
            return None, f"invalid role: {raw_role}"
        if "use_as_profile" in q and not isinstance(q.get("use_as_profile"), bool):
            return None, f"question {q.get('name_zh')!r} use_as_profile must be boolean"
        normalize_profile_fields(q)
        role = question_type(q)
        cis = q.get("column_indexes")
        if not isinstance(cis, list) or not cis:
            return None, f"question {q.get('name_zh')!r} missing column_indexes"
        for idx in cis:
            if not isinstance(idx, int) or idx < 0 or idx >= header_count:
                return None, f"column index out of range: {idx}"
            if idx in seen:
                return None, f"duplicate column index across questions: {idx}"
            seen.add(idx)
        if role in MATRIX_ROLES:
            rows = q.get("rows")
            if not isinstance(rows, list) or len(rows) != len(cis):
                return None, (
                    f"matrix question {q.get('name_zh')!r} rows must align with "
                    f"column_indexes ({len(cis)} cols)"
                )
        if role in ("scale", "matrix_scale"):
            if not isinstance(q.get("scale_min"), (int, float)) or not isinstance(
                q.get("scale_max"), (int, float)
            ):
                return None, f"scale question {q.get('name_zh')!r} missing scale_min/max"
        # value_aliases 可选，结构必须是 {str: [str,...]}，非法则丢弃（不报错）
        va = q.get("value_aliases")
        if va is not None:
            clean: dict[str, list[str]] = {}
            if isinstance(va, dict):
                for canon, lst in va.items():
                    if isinstance(canon, str) and isinstance(lst, list):
                        aliases = [a for a in lst if isinstance(a, str)]
                        if aliases:
                            clean[canon] = aliases
            if clean:
                q["value_aliases"] = clean
            else:
                q.pop("value_aliases", None)
    return normalize_attachment_bindings(questions), None


def expand_confirmed_to_columns(
    confirmed: list[dict], *, sample_filter_indexes: set[int] | None = None,
) -> list[dict]:
    """把「逻辑题」列表展开成 plan["columns"] 那样的「每原始列一条」列表。

    矩阵题按 column_indexes/rows 一一展开成多条 matrix_* 列，并打上
    matrix_group / matrix_row / 共享的 options|min|max。
    """
    out: list[dict] = []
    for q in normalize_attachment_bindings(deepcopy(confirmed)):
        normalized = normalize_profile_fields(deepcopy(q))
        role = question_type(normalized) or "single_choice"
        profile = is_profile_dim(normalized)
        scope = profile_scope(normalized) if profile else None
        name = (normalized.get("name_zh") or normalized.get("name") or "").strip()
        cis = normalized.get("column_indexes") or []
        # 同义归并映射（多语种/异写）——选项题才有意义
        aliases = normalized.get("value_aliases") if isinstance(normalized.get("value_aliases"), dict) else None
        if role in MATRIX_ROLES:
            rows = normalized.get("rows") or []
            for k, idx in enumerate(cis):
                row_label = rows[k] if k < len(rows) else f"行{k + 1}"
                col: dict = {
                    "index": idx,
                    "role": role,
                    "use_as_profile": profile,
                    "name": f"{name} - {row_label}" if name else row_label,
                    "matrix_group": name or "矩阵题",
                    "matrix_row": row_label,
                }
                if profile:
                    col["profile_scope"] = scope
                if role == "matrix_scale":
                    col["min"] = normalized.get("scale_min")
                    col["max"] = normalized.get("scale_max")
                if role in ("matrix_single", "matrix_multi"):
                    if normalized.get("options"):
                        col["options"] = list(normalized["options"])
                    if normalized.get("options_original"):
                        col["options_original"] = list(normalized["options_original"])
                    if role == "matrix_multi" and normalized.get("delimiter"):
                        col["delimiter"] = normalized["delimiter"]
                    if aliases:
                        col["value_aliases"] = aliases
                    if role == "matrix_single" and normalized.get("analysis_semantic") == "ranking":
                        col["analysis_semantic"] = "ranking"
                        col["ranking_size"] = normalized.get("ranking_size") or len(cis)
                        col["rank_direction"] = "lower_is_better"
                out.append(col)
        else:
            idx = cis[0]
            col = {
                "index": idx,
                "role": role,
                "use_as_profile": profile,
                "name": name or None,
            }
            if profile:
                col["profile_scope"] = scope
            if role == "attachment":
                col["attached_to_column_index"] = normalized.get("attached_to_column_index")
            if role in ("single_choice", "multi_choice"):
                if normalized.get("options"):
                    col["options"] = list(normalized["options"])
                if normalized.get("options_original"):
                    col["options_original"] = list(normalized["options_original"])
            if role == "multi_choice":
                if normalized.get("delimiter"):
                    col["delimiter"] = normalized["delimiter"]
            if role == "scale":
                col["min"] = normalized.get("scale_min")
                col["max"] = normalized.get("scale_max")
            if aliases and (role in ("single_choice", "multi_choice") or (role == "scale" and idx in (sample_filter_indexes or ()))):
                col["value_aliases"] = aliases
            if role in ("single_choice", "multi_choice") and isinstance(normalized.get("other_text"), dict):
                col["other_text"] = dict(normalized["other_text"])
            out.append(col)
    return out


def _expand_plan_columns(plan: dict, confirmed: list[dict]) -> list[dict]:
    parts = plan.get("parts")
    rules = [plan.get("sample_filter")]
    if isinstance(parts, list):
        rules.extend(part.get("filter") for part in parts if isinstance(part, dict))
    indexes = {
        rule["column_index"] for rule in rules
        if isinstance(rule, dict) and type(rule.get("column_index")) is int
    }
    return expand_confirmed_to_columns(confirmed, sample_filter_indexes=indexes)


def merge_confirmed_into_plan(plan: dict, confirmed: list[dict]) -> dict:
    """用用户确认的「逻辑题」覆盖 planner 输出的 plan["columns"]（权威），
    并修补 parts，使矩阵题的所有成员列都归到同一个 part。原地修改并返回 plan。
    """
    new_cols = _expand_plan_columns(plan, confirmed)
    columns = {column["index"]: column for column in new_cols}
    if "sample_filter_warning" in plan:
        plan.pop("sample_filter", None)
    if _validate_sample_filter_warning(plan, columns):
        warning = plan.pop("sample_filter_warning")
        if isinstance(warning, dict):
            _remove_filter_warning_question(plan, warning)
    elif warning := plan.get("sample_filter_warning"):
        warning["filter_column_name"] = columns[warning["filter_column_index"]].get("name") or warning["filter_column_name"]
    if _validate_sample_filter(plan, columns):
        plan.pop("sample_filter", None)
    plan["columns"] = new_cols
    valid_idx = {c["index"] for c in new_cols if question_type(c) not in NON_STAT_ROLES}

    parts = plan.get("parts") or []
    cleared = set()
    for position, part in enumerate(parts):
        if "filter" in part and _validate_part_filter(part["filter"], columns):
            part.pop("filter")
            cleared.add(position)
    if cleared:
        placed_elsewhere = {
            index for position, part in enumerate(parts) if position not in cleared
            for index in part.get("column_indexes") or []
        }
        for position in sorted(cleared):
            part = parts[position]
            part["column_indexes"] = [
                index for index in part.get("column_indexes") or [] if index not in placed_elsewhere
            ]
            placed_elsewhere.update(part["column_indexes"])

    # part 修补：保留 planner 的章节划分，但只留合法索引；矩阵成员对齐到兄弟列所在 part
    # 当前每个 index 落在哪些 part；带互斥筛选的章节允许复用同一列。
    placed: dict[int, set[int]] = {}
    for pi, p in enumerate(parts):
        cis = [i for i in (p.get("column_indexes") or []) if i in valid_idx]
        p["column_indexes"] = cis
        for i in cis:
            placed.setdefault(i, set()).add(pi)

    # 矩阵题：把同 group 的成员列都塞进「已有任一成员所在」的 part
    groups: dict[str, list[int]] = {}
    for c in new_cols:
        if question_type(c) in MATRIX_ROLES:
            groups.setdefault(c["matrix_group"], []).append(c["index"])
    for members in groups.values():
        target_pis = sorted({pi for i in members for pi in placed.get(i, set())})
        if not target_pis and parts:
            target_pis = [0]
        if not target_pis:
            continue
        preserve_repeated = len(target_pis) > 1 and all(parts[pi].get("filter") for pi in target_pis)
        if not preserve_repeated:
            target_pi = target_pis[0]
            for other_pi in target_pis[1:]:
                parts[other_pi]["column_indexes"] = [
                    idx for idx in parts[other_pi]["column_indexes"] if idx not in members
                ]
                for idx in members:
                    placed.get(idx, set()).discard(other_pi)
            target_pis = [target_pi]
        for target_pi in target_pis:
            for i in members:
                if i not in parts[target_pi]["column_indexes"]:
                    parts[target_pi]["column_indexes"].append(i)
                placed.setdefault(i, set()).add(target_pi)

    # 任何「应入 part 但没落位」的统计列，兜底塞进第一个 part
    must = {c["index"] for c in new_cols if question_type(c) not in NON_STAT_ROLES}
    missing = must - set(placed)
    if missing and parts:
        parts[0]["column_indexes"].extend(sorted(missing))

    if cleared:
        plan["parts"] = [part for part in parts if part.get("column_indexes")]

    # cross_tabs：丢弃引用了非法/矩阵/画像题目列的项
    matrix_idx = {c["index"] for c in new_cols if question_type(c) in MATRIX_ROLES}
    profile_idx = {c["index"] for c in new_cols if is_profile_dim(c)}
    grouping_profile_idx = {
        c["index"] for c in new_cols if is_profile_grouping(c)
    }
    cleaned_ct = []
    for ct in plan.get("cross_tabs") or []:
        pi = ct.get("profile_index")
        qi = ct.get("question_index")
        if (
            pi in grouping_profile_idx
            and qi in valid_idx
            and qi not in matrix_idx
            and qi not in profile_idx
            and qi != pi
        ):
            cleaned_ct.append(ct)
    plan["cross_tabs"] = cleaned_ct
    return plan


def validate_manual_plan(plan: dict, confirmed: list[dict], header_count: int) -> dict:
    """Validate editable structure while keeping confirmed column definitions authoritative."""
    if not isinstance(plan, dict):
        raise ValueError("分析方案必须是对象")
    result = deepcopy(plan)
    result["columns"] = _expand_plan_columns(result, confirmed)
    error = _validate_plan(result, header_count)
    if error:
        raise ValueError("分析方案无效：" + error)
    return result
