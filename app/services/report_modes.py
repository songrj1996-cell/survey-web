"""Pure report-mode, frozen-input and evidence presentation rules."""
from copy import deepcopy
import hashlib
import html
import json
import re

import survey_plan
import survey_stats
from app.core.column_roles import NON_ANALYSIS_ROLES, column_indexes, is_profile_dim, normalize_attachment_bindings, profile_scope, question_type
from app.services.branch_logic import branch_rule_for_column, branch_rule_label
from app.services.question_detect import extract_attachment_urls


REPORT_MODES = {"quick", "insight", "statistics"}
MODE_SNAPSHOT_FIELDS = ("report_mode", "report_status", "input_snapshot", "report_audit")
MODE_OBJECT_FIELDS = ("input_snapshot", "report_audit")
_SUPPORT_ROLES = NON_ANALYSIS_ROLES


def is_retired_quick_report(source: dict) -> bool:
    """Identify retired artifacts so they cannot enter the new report engine."""
    frozen = source.get("input_snapshot") or {}
    if frozen.get("report_engine") == "postwrite-v1":
        return False
    return (
        "quick_summary" in source
        or "quick_checkpoint" in source
        or "quick_run_checkpoint" in source
        or source.get("report_style", source.get("pending_report_style")) == "quick"
        or (source.get("report_mode") == "quick" and bool(source.get("report_md")))
    )


def resolve_report_mode(source: dict) -> str:
    if source.get("report_mode") in REPORT_MODES:
        return source["report_mode"]
    if source.get("report_focus") == "statistics" or source.get("mode") in {"quantitative", "crosstab"}:
        return "statistics"
    return "insight"


def mode_fields(mode: str) -> dict:
    if mode not in REPORT_MODES:
        raise ValueError("不支持的报告方式")
    return {"report_mode": mode, "report_focus": "statistics" if mode == "statistics" else "insight",
            "pending_report_style": "full"}


def question_key(column: dict) -> str:
    indexes = column.get("column_indexes") or [column.get("column_index", column.get("index"))]
    if not indexes or any(type(i) is not int or i < 0 for i in indexes):
        raise ValueError("题目缺少有效的原始列编号")
    return ":".join(str(i) for i in sorted(set(indexes)))


def selected_question_keys(columns: list[dict], selected=None) -> list[str]:
    available = [question_key(c) for c in columns if question_type(c) not in _SUPPORT_ROLES]
    if selected is None:
        return available
    if not isinstance(selected, list) or any(not isinstance(k, str) for k in selected):
        raise ValueError("题目选择必须是编号列表")
    if set(selected) - set(available):
        raise ValueError("题目选择包含不存在或不可分析的题目")
    return [k for k in available if k in set(selected)]


def analysis_columns(source: dict) -> list[dict]:
    """Keep complete definitions in storage; only mask deselected analysis roles."""
    columns = normalize_attachment_bindings(deepcopy(source.get("confirmed_columns") or []))
    selected = set(selected_question_keys(columns, source.get("selected_question_keys")))
    for column in columns:
        if not column.get("column_indexes"):
            column["column_indexes"] = [column.get("column_index", column.get("index"))]
        if question_type(column) not in _SUPPORT_ROLES and question_key(column) not in selected:
            column["role"] = "ignore"
            column["use_as_profile"] = False
    return columns


def source_fingerprint(rows: list) -> str:
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def collect_player_attachments(source: dict, numbered_rows=None) -> dict:
    """Freeze attachments by physical player row, separately from evidence units."""
    columns = normalize_attachment_bindings(deepcopy(source.get("confirmed_columns") or []))
    attachments = [c for c in columns if question_type(c) == "attachment"]
    if not attachments:
        return {}
    if numbered_rows is None:
        plan = survey_plan.merge_confirmed_into_plan(deepcopy(source.get("plan") or {"parts": []}), analysis_columns(source))
        rows, summary = survey_stats.apply_sample_filter(source.get("rows") or [], plan)
        numbered_rows = zip(summary["kept_row_numbers"], rows[1:])
    targets = {i: c for c in columns if question_type(c) == "open_text" for i in column_indexes(c)}
    players = {}
    for row_number, row in numbered_rows:
        entries = []
        for column in attachments:
            target = targets.get(column.get("attached_to_column_index"))
            for index in column_indexes(column):
                urls = extract_attachment_urls(row[index]) if index < len(row) else []
                if urls:
                    entries.append({"column": str(column.get("name_zh") or column.get("name") or "附件"),
                                    "column_index": index,
                                    "attached_question_key": question_key(target) if target else None,
                                    "attached_question": str(target.get("name_zh") or target.get("name") or "") if target else None,
                                    "urls": urls})
        if entries:
            players[f"P{row_number:05d}"] = entries
    return players


def collect_source_questions(source: dict) -> list[dict]:
    columns = analysis_columns(source)
    collection_columns = deepcopy(columns)
    # Profile fields remain respondent background even when excluded as an
    # analysis question. This does not change the selected statistics columns.
    for confirmed, column in zip(source.get("confirmed_columns") or [], collection_columns):
        if is_profile_dim(confirmed):
            column["role"] = question_type(confirmed)
            column["use_as_profile"] = True
            column["profile_scope"] = profile_scope(confirmed)
    plan = {"columns": survey_plan.expand_confirmed_to_columns(collection_columns), "parts": [],
            "branch_rules": deepcopy(source.get("branch_rules") or [])}
    rows = source.get("rows") or []
    source_plan = source.get("plan") or {}
    if source_plan.get("sample_filter"):
        rows, _ = survey_stats.apply_sample_filter(rows, source_plan)
    pools = survey_stats.collect_open_text(rows, plan, include_choice_other=True)
    # Display original cells, not normalized profile aliases or reformatted IDs.
    # Keep the original collection above for source_id stability in old versions.
    display_plan = deepcopy(plan)
    names = {}
    for column in display_plan["columns"]:
        role = question_type(column)
        if not is_profile_dim(column) and role not in {"id", "mlbbid"}:
            continue
        group = "profile" if is_profile_dim(column) else "ids"
        index = column["index"]
        header = rows[0][index] if rows and index < len(rows[0]) else f"列{index + 1}"
        column["name"] = str(column.get("name") or header)
        names.setdefault((group, column["name"]), []).append(column)
        if group == "profile":
            column.pop("value_aliases", None)
        else:
            column["role"] = "id"
    for (_, name), duplicates in names.items():
        if len(duplicates) > 1:
            for column in duplicates:
                column["name"] = f"{name}（列{column['index'] + 1}）"
    display_pools = survey_stats.collect_open_text(rows, display_plan, include_choice_other=True) if names else pools
    questions = []
    for ordinal, column in enumerate(columns, 1):
        indexes = column.get("column_indexes") or []
        role = question_type(column)
        if role == "ignore":
            continue
        entries = []
        display_entries = []
        for idx in indexes:
            entries.extend(pools.get(idx, pools.get(str(idx), [])))
            display_entries.extend(display_pools.get(idx, display_pools.get(str(idx), [])))
        is_open = role == "open_text"
        is_other = role in {"single_choice", "multi_choice"} and (column.get("other_text") or {}).get("enabled")
        if not (is_open or is_other):
            continue
        key = question_key(column)
        title = str(column.get("name_zh") or column.get("name") or f"第 {ordinal} 项")
        if is_other:
            title += "（其他补充）"
        rule = branch_rule_for_column(source.get("branch_rules"), indexes[0])
        if rule:
            title += "【" + branch_rule_label(rule, indexes[0]) + "】"
        # IDs are unique in this question even if respondent IDs were duplicated.
        aligned = len(entries) == len(display_entries) and all(
            entry.get("text") == display.get("text") for entry, display in zip(entries, display_entries))
        sources = []
        for n, entry in enumerate(entries, 1):
            if not str(entry.get("text") or "").strip():
                continue
            display = display_entries[n - 1] if aligned else {}
            sources.append({**deepcopy(entry), "response_id": f"{key}/r{n}", "text": str(entry.get("text") or ""),
                            "source_id": str(entry.get("respondent_key") or entry.get("response_id") or entry.get("source_id") or ""),
                            "profile": deepcopy(display.get("profile") or {}), "ids": deepcopy(display.get("ids") or {})})
        questions.append({"question_key": key, "question": title, "source_order": ordinal,
                          "sources": sources})
    return questions


def freeze_source_player_fields(frozen: dict, source: dict) -> None:
    """Keep player metadata on the evidence copy outside the writer packet."""
    rows = source["rows"]
    attachments = frozen.get("player_attachments") or collect_player_attachments(source)
    if attachments:
        frozen["player_attachments"] = attachments
    fields = {"profile": [], "ids": []}
    for column in survey_plan.expand_confirmed_to_columns(source.get("confirmed_columns") or []):
        role = question_type(column)
        group = "ids" if role in {"id", "mlbbid"} else "profile" if is_profile_dim(column) else ""
        if group:
            index = column["index"]
            name = str(column.get("name") or rows[0][index])
            fields[group].append((index, name))
    if not any(fields.values()):
        return
    for group, definitions in fields.items():
        names = [name for _, name in definitions]
        fields[group] = [(index, f"{name}（列{index + 1}）" if names.count(name) > 1 else name)
                         for index, name in definitions]
    source_rows = {unit["ref"]: unit["source_row"] for unit in frozen["postwrite_packet"]["source_units"]}
    for question in frozen["source_questions"]:
        for item in question["sources"]:
            row = rows[source_rows[item["response_id"]] - 1]
            for group, definitions in fields.items():
                item[group] = {name: str(row[index]) for index, name in definitions
                               if index < len(row) and row[index] is not None and str(row[index]).strip()}


def _player_number(value: str | None) -> int | None:
    match = re.fullmatch(r"[RrPp]?([0-9]{1,64})", value.strip()) if isinstance(value, str) else None
    return (int(match[1]) or None) if match else None


def _require_player_number(player: str) -> int:
    number = _player_number(player)
    if number is None:
        raise ValueError("玩家编号格式无效，请输入 R14、P00014 或 14")
    return number


def _source_player_number(source: dict) -> int | None:
    number = _player_number(source.get("source_id"))
    if number is not None:
        return number
    match = re.search(r"/[rR]([0-9]{1,64})$", str(source.get("response_id") or ""))
    return (int(match[1]) or None) if match else None


def frozen_source_questions(snapshot: dict) -> list[dict]:
    """Join only this version's question metadata, leaving its evidence untouched."""
    frozen = snapshot.get("input_snapshot") or {}
    definitions = {}
    for column in frozen.get("confirmed_columns") or []:
        if not isinstance(column, dict):
            continue
        try:
            key = str(column["question_key"]) if "question_key" in column else question_key(column)
        except ValueError:
            continue
        definitions[key] = column
    for meta in (frozen.get("postwrite_packet") or {}).get("questions") or []:
        if not isinstance(meta, dict):
            continue
        key = str(meta.get("key", meta.get("question_key", "")))
        column = {**definitions.get(key, {}), **(meta.get("definition") or {})}
        column["role"] = meta.get("type") or meta.get("question_type") or question_type(column)
        definitions[key] = column
    questions = []
    for question in frozen.get("source_questions") or []:
        column = definitions.get(str(question["question_key"]), {})
        role = question_type(column) or column.get("question_type") or question.get("question_type") or ""
        if role == "attachment":
            continue
        questions.append({**question, "definition": column, "question_type": role})
    return questions


def _source_answer(question: dict, source: dict) -> dict:
    return {"response_id": source["response_id"], "text": source["text"],
            "question_key": question["question_key"], "question": question["question"],
            "question_type": question.get("question_type", "")}


def source_display_item(question: dict, source: dict) -> dict:
    """Expose confirmed respondent metadata without inventing missing values."""
    number = _source_player_number(source)
    return {**_source_answer(question, source), "source_id": source.get("source_id", ""),
            "player_label": f"R{number}" if number else "",
            "profile": deepcopy(source.get("profile") if isinstance(source.get("profile"), dict) else {}),
            "ids": deepcopy(source.get("ids") if isinstance(source.get("ids"), dict) else {})}


def source_metadata_needs_backfill(snapshot: dict) -> bool:
    frozen = snapshot.get("input_snapshot") or {}
    if not frozen.get("source_fingerprint") or not isinstance(frozen.get("confirmed_columns"), list):
        return False
    questions = frozen.get("source_questions") or []
    return any("profile" not in item or "ids" not in item
               for question in questions for item in question.get("sources") or [])


def enrich_source_metadata(snapshot: dict, owner_source: dict | None) -> dict:
    """Read-only legacy enrichment using frozen definitions and exact identities.

    The caller authenticates owner_source. Neither repeated respondent IDs nor
    the current editor's column definitions are sufficient evidence of a match.
    """
    result = deepcopy(snapshot)
    if not source_metadata_needs_backfill(result) or not isinstance(owner_source, dict):
        return result
    frozen = result["input_snapshot"]
    rows = owner_source.get("rows")
    if not rows or frozen["source_fingerprint"] != source_fingerprint(rows):
        return result
    candidate_input = {"rows": rows, "confirmed_columns": deepcopy(frozen["confirmed_columns"]),
                       "selected_question_keys": deepcopy(frozen.get("selected_question_keys")),
                       "plan": deepcopy(frozen.get("plan")),
                       "branch_rules": deepcopy(frozen.get("branch_rules") or [])}
    try:
        candidates = collect_source_questions(candidate_input)
    except (ValueError, TypeError, KeyError, IndexError):
        return result
    def identity(question, item):
        required = (question.get("question_key"), item.get("response_id"), item.get("text"), item.get("source_id"))
        return required if all(isinstance(value, str) for value in required) else None
    by_identity, duplicates = {}, set()
    for question in candidates:
        for item in question["sources"]:
            key = identity(question, item)
            if key in by_identity:
                duplicates.add(key)
            by_identity[key] = item
    questions = frozen.get("source_questions") or []
    for question in questions:
        for item in question.get("sources") or []:
            key = identity(question, item)
            matched = by_identity.get(key) if key is not None and key not in duplicates else None
            if matched is None:
                continue
            for field in ("profile", "ids"):
                if field not in item:
                    item[field] = deepcopy(matched.get(field) or {})
    return result


def freeze_report_inputs(source: dict, *, questions: list | None = None, numbered_rows=None) -> dict:
    result = {field: deepcopy(source.get(field)) for field in
              ("confirmed_columns", "selected_question_keys", "qualitative_context", "plan", "branch_rules", "stats_md", "stats_blocks")}
    result["report_mode"] = resolve_report_mode(source)
    result["source_fingerprint"] = source_fingerprint(source.get("rows") or [])
    result["source_questions"] = deepcopy(questions if questions is not None else collect_source_questions(source))
    normalize_attachment_bindings(result.get("confirmed_columns") or [])
    attachments = collect_player_attachments(source, numbered_rows)
    if attachments:
        result["player_attachments"] = attachments
    return result


def inherit_report_inputs(source: dict, snapshot: dict) -> dict:
    result = deepcopy(source)
    frozen = snapshot.get("input_snapshot") or {}
    expected = frozen.get("source_fingerprint")
    if expected and result.get("rows") and expected != source_fingerprint(result["rows"]):
        raise ValueError("当前数据与所选版本不一致，请使用该版本的原始数据重新上传")
    for field in ("confirmed_columns", "selected_question_keys", "qualitative_context", "plan", "branch_rules", "stats_md", "stats_blocks"):
        if field in frozen:
            result[field] = deepcopy(frozen[field])
    result.update(mode_fields(resolve_report_mode(snapshot)))
    if result.get("mode") != "crosstab" and result.get("stats_source") != "external_crosstab":
        result["analysis_mode"] = "quantitative" if result["report_mode"] == "statistics" else "qualitative"
        result["mode"] = "quantitative" if result["report_mode"] == "statistics" else "standard"
    if frozen.get("source_questions") is not None:
        result["open_text"] = {}  # precise analysis recomputes from frozen definitions when needed
    return result


def report_source_page(snapshot: dict, *, question_key: str = "", offset: int = 0, limit: int = 50,
                       q: str = "", player: str = "") -> dict:
    target = _require_player_number(player) if player else None
    questions = frozen_source_questions(snapshot)
    query = q.strip().casefold()
    # Plain numbers remain searchable as ratings or other answer text.
    query_player = _player_number(query) if query.startswith(("r", "p")) else None
    offset = max(0, int(offset))
    limit = max(1, min(200, int(limit)))
    players = set()
    total = 0
    items = []
    for question in questions:
        selected = not question_key or question["question_key"] == question_key
        matches_title = query in str(question["question"]).casefold()
        for source in question.get("sources") or []:
            number = _source_player_number(source)
            if number is not None:
                players.add(number)
            if not selected or (target is not None and number != target):
                continue
            matches_player = query_player is not None and number == query_player
            if not matches_title and not matches_player and query not in str(source["text"]).casefold():
                continue
            if offset <= total < offset + limit:
                items.append(source_display_item(question, source))
            total += 1
    return {"items": items, "total": total, "offset": offset, "limit": limit, "player_count": len(players),
            "questions": [{"question_key": x["question_key"], "question": x["question"], "count": len(x.get("sources") or [])} for x in questions]}


def _is_open_answer(question: dict, source: dict) -> bool:
    role = question["question_type"]
    if role in {"open_text", "choice_other_text", "other_text"} or source.get("source") == "choice_other_text":
        return True
    if "（其他补充）" in str(question["question"]):
        return True
    if role not in {"single_choice", "multi_choice"} or not question["definition"].get("other_text"):
        return False
    # Quick reports freeze the whole cell, including ordinary selections. Use the
    # survey's own option/alias/Other rules to classify it, preserving its exact text.
    column = {**question["definition"], "index": 0, "role": role}
    return bool(survey_stats.collect_open_text([[question["question"]], [source["text"]]],
                                               {"columns": [column]}, include_choice_other=True))


def report_player_dossier(snapshot: dict, player: str) -> dict:
    number = _require_player_number(player)
    result = {"found": False, "player_label": f"R{number}", "source_id": "", "source_row": None,
              "ids": {}, "profile": {}, "open_answers": [], "objective_answers": [], "unattached_attachments": []}
    for question in frozen_source_questions(snapshot):
        for source in question.get("sources") or []:
            if _source_player_number(source) != number:
                continue
            result.update(found=True, source_id=f"P{number:05d}", source_row=number)
            for group in ("ids", "profile"):
                fields = source.get(group)
                if isinstance(fields, dict):
                    for name, value in fields.items():
                        if value is not None and value not in ([], {}) and str(value).strip():
                            result[group].setdefault(name, deepcopy(value))
            answers = "open_answers" if _is_open_answer(question, source) else "objective_answers"
            result[answers].append(_source_answer(question, source))
    frozen = snapshot.get("input_snapshot") or {}
    attachments = (frozen.get("player_attachments") or
                   (frozen.get("postwrite_packet") or {}).get("player_attachments") or {}).get(f"P{number:05d}", [])
    by_question = {}
    for answer in result["open_answers"]:
        answer["attachments"] = []
        by_question.setdefault(str(answer["question_key"]), answer)
    for entry in attachments:
        # Revalidate old/imported metadata; never turn an unsafe scheme into a link.
        urls = [url for url in entry.get("urls") or [] if isinstance(url, str)
                and re.match(r"^https?://", url, re.I) and extract_attachment_urls(url) == [url]]
        if not urls:
            continue
        item = {"column": str(entry.get("column") or "附件"), "urls": urls}
        answer = by_question.get(str(entry.get("attached_question_key")))
        if answer is not None:
            answer["attachments"].append(item)
        else:
            result["unattached_attachments"].append(item)
    if attachments and (result["unattached_attachments"] or any(a["attachments"] for a in result["open_answers"])):
        result.update(found=True, source_id=f"P{number:05d}", source_row=number)
    dossier_translation_bindings(result)
    return result


def dossier_translation_bindings(dossier: dict) -> list[tuple[dict, dict, str]]:
    """Authoritative sources and detached display destinations; account IDs never enter here."""
    from app.services.report_source_translation import _already_chinese

    bindings = []

    def add(target, field, response_id, question_key, question, text):
        text = str(text)
        if not _already_chinese(text):
            bindings.append(({"response_id": response_id, "question_key": question_key,
                              "question": question, "text": text}, target, field))
            return response_id
        return ""

    if "profile_items" not in dossier:
        dossier["profile_items"] = [{"label": name, "value": deepcopy(value)}
                                    for name, value in dossier["profile"].items()]
    for item in dossier["profile_items"]:
        name = str(item["label"])
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()
        item["label_response_id"] = add(item, "label_zh", f"profile_key/{digest}",
                                        "profile_key", "", name)
        item["value_response_id"] = add(item, "value_zh",
                                         f"profile/{dossier['player_label']}/v/{digest}",
                                         f"profile/{name}", name, item["value"])
    for answer in dossier["open_answers"] + dossier["objective_answers"]:
        if answer.get("question_type") == "attachment":
            continue
        add(answer, "translation_zh", answer["response_id"], answer["question_key"],
            answer["question"], answer["text"])
        ref = add(answer, "question_translation_zh", f"question/{answer['question_key']}",
                  answer["question_key"], "", answer["question"])
        if ref:
            answer["question_response_id"] = ref
    return bindings


def frozen_dossier_translation_sources(snapshot: dict) -> dict[str, dict]:
    """Build all derived IDs in one pass using the same first-value dossier rules."""
    players = {}
    for question in frozen_source_questions(snapshot):
        for source in question.get("sources") or []:
            number = _source_player_number(source)
            if number is None:
                continue
            label = f"R{number}"
            player = players.setdefault(label, {"player_label": label, "profile": {},
                                                "open_answers": [], "objective_answers": []})
            fields = source.get("profile")
            if isinstance(fields, dict):
                for name, value in fields.items():
                    if value is not None and value not in ([], {}) and str(value).strip():
                        player["profile"].setdefault(name, value)
            player["open_answers"].append(_source_answer(question, source))
    return {item["response_id"]: item for player in players.values()
            for item, _, _ in dossier_translation_bindings(player)}


def evidence_markdown(snapshot: dict) -> str:
    questions = (snapshot.get("input_snapshot") or {}).get("source_questions") or []
    if not questions:
        return ""
    blocks = ["## 原文附录", "以下原文属于当前所选报告版本；原始反馈不等同于已核实事实。"]
    def plain(value):
        return re.sub(r"([\\`*_{}\[\]()#!|>+\-.])", r"\\\1", html.escape(str(value)))
    for question in questions:
        blocks.append("### " + plain(question["question"]))
        for source in question.get("sources") or []:
            blocks.append("**" + plain(source["response_id"]) + "**")
            blocks.append("\n".join("> " + plain(line) for line in str(source["text"]).splitlines()))
    return "\n\n".join(blocks)


def prepare_report_markdown(snapshot: dict, scope: str = "body") -> str:
    if scope not in {"body", "evidence"}:
        raise ValueError("导出范围必须为正文或正文与原文")
    if is_retired_quick_report(snapshot):
        raise ValueError("旧版逐题快速报告已停用，请使用原始数据重新生成")
    body = str(snapshot.get("report_md") or "")
    annex = evidence_markdown(snapshot) if scope == "evidence" else ""
    # Review metadata belongs to the independent panel, never report exports.
    return body + ("\n\n" + annex if annex else "")
