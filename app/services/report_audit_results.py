"""Task-scoped result admission and conservative rough-range aggregation."""
from copy import deepcopy
import ast
import json
import math
import re
import statistics
import time

from app.schemas.report_audit import TARGET_PROTOCOL, TARGET_PROTOCOL_V13
from app.services.report_postwrite_inputs import fingerprint, target_protocol_options, target_rule_contract, validate_rule_descriptor

IDENTITY_CHECK_CONTRACT = "explicit-single-player-citation-v1"


def range_rule(protocol_contract):
    if protocol_contract is None:
        return None
    validate_rule_descriptor(protocol_contract)
    rule = target_rule_contract(protocol_contract["version"])
    return rule if rule.get("range_evaluation") == "five-words-v1" else None


def range_acceptance_gate(*, enabled, sample_confirmed=False, enable_approved=False, acceptance_approved=False, executed=False):
    """Approval facts do not change a switch or certify model quality."""
    ready = all(value is True for value in (enabled, sample_confirmed, enable_approved, acceptance_approved))
    return {"may_run": ready, "may_count": ready and executed is True, "G04": "not_verified",
            "reason": "尚未形成正式质量复核结论" if ready else "启用及验收条件尚未全部满足"}


def merge_range_comparison(range_check, comparison):
    """Six-row merge, leaving source/meaning/objective findings independent."""
    checks = [row for row in (range_check, comparison) if row is not None]
    for row in checks:
        if row.get("state") not in {"evaluated", "not_evaluated"}:
            raise ValueError("范围或比较子结果缺明确评估状态")
        if row["state"] == "not_evaluated" and row.get("verdict") is not None:
            raise ValueError("未评估结果不能借用相符或歧义结论")
        if row["state"] == "evaluated" and row.get("verdict") not in {"issue", "uncertain", "supported"}:
            raise ValueError("已评估子结果缺合法结论")
    evaluated = [row["verdict"] for row in checks if row["state"] == "evaluated"]
    verdict = ("issue" if "issue" in evaluated else "uncertain" if "uncertain" in evaluated else
               "supported" if evaluated else None)
    reasons = []
    for name, row in (("范围", range_check), ("比较", comparison)):
        if row is None:
            continue
        text = row.get("reason") or ""
        if row["state"] == "not_evaluated":
            text = {"rule_not_covered": "规则未覆盖，尚未评估", "feature_disabled": "核验未启用，尚未评估"}.get(text, "尚未评估")
        reasons.append(name + "：" + text)
    return {"verdict": verdict, "reason": "；".join(reasons) or "未形成范围或比较结论"}


def _new_range_check(scope, interval, size, *, enabled, rough, protocol_contract):
    if not scope:
        return None
    if type(enabled) is not bool:
        raise ValueError("范围开关缺创建时的固定布尔值")
    if not enabled:
        return {"state": "not_evaluated", "reason": "feature_disabled", "verdict": None}
    if type(size) is not int or size <= 0 or not _valid_interval(interval, size):
        raise ValueError("范围群体或区间无效，不能进入阈值计算")
    options = {"target_protocol": TARGET_PROTOCOL_V13, "protocol_contract": protocol_contract}
    values = [_range_match(scope, count, size, **options) for count in range(interval[0], interval[1] + 1)]
    if any(value is None for value in values):
        return {"state": "not_evaluated", "reason": "rule_not_covered", "verdict": None}
    canonical = range_rule(protocol_contract)["range_aliases"].get(scope, scope)
    if rough and canonical == "全部":
        lower, upper = interval
        verdict = "supported" if lower == upper == size else "issue" if upper < size - 1 else "uncertain"
    else:
        verdict = "supported" if all(values) else "issue" if not any(values) else "uncertain"
    return {"state": "evaluated", "verdict": verdict,
            "reason": {"supported": "提及范围相符", "issue": "提及范围与报告概括不相符", "uncertain": "范围边界尚不能区分"}[verdict]}


def explicit_citation_identities(snapshot):
    """Only bind a single explicit R identity to actual inline original refs."""
    if snapshot.get("stage") != "meaning":
        return []
    original = snapshot.get("original", "")
    names = {int(value) for value in re.findall(r"(?<![A-Za-z0-9])R(\d+)(?!\d)", original)}
    if len(names) != 1:
        return []
    number = next(iter(names))
    inline = set(re.findall(r"(?<![A-Za-z0-9_/])q\d+/r\d+(?![A-Za-z0-9_/])", original))
    sources = {source["ref"]: source for source in snapshot.get("sources", [])}
    identities = {}
    for record in snapshot.get("source_records", []):
        citation = record.get("raw_citation")
        if record.get("provenance") != "original_citation" or not citation or citation not in original:
            continue
        for ref in set(record.get("source_refs", [])) & inline & sources.keys():
            source = sources[ref]
            if type(source.get("source_row")) is int and source.get("player") is not None:
                identities[ref] = {"report_player": f"R{number}", "source_ref": ref,
                                   "source_row": source["source_row"], "source_player": source["player"],
                                   "identity_matches": source["source_row"] == number}
    return [identities[ref] for ref in sorted(identities)]


def _validate_identity_checks(snapshot, row):
    """Reject inconsistent new receipts; never alter verdict/risk or old tasks."""
    contract = snapshot.get("identity_check_contract")
    if contract is None:
        return []
    if contract != IDENTITY_CHECK_CONTRACT:
        raise ValueError("未知身份核对回执协议")
    expected = {item["source_ref"]: item for item in explicit_citation_identities(snapshot)}
    if not expected:
        # This guard is only for explicit single-player original citations.
        # Optional identity notes on other tasks must not block valid B output.
        return []
    checks = row.get("identity_checks", [] if not expected else None)
    if (not isinstance(checks, list) or any(not isinstance(check, dict) for check in checks)
            or len(checks) != len(expected)):
        raise ValueError("新固定任务须逐个填写明确单人原引用的identity_checks；无适用项时返回[]")
    seen = set()
    contexts = [snapshot.get("original", ""), *[block.get("text", "") for block in snapshot.get("report_context", [])]]
    for check in checks:
        ref = check.get("source_ref")
        if not isinstance(ref, str) or ref not in expected or ref in seen:
            raise ValueError("身份回执来源缺失、重复或超出固定原引用")
        seen.add(ref)
        wanted = expected[ref]
        if (any(check.get(key) != wanted[key] for key in ("report_player", "source_row", "source_player"))
                or type(check.get("source_row")) is not int or type(check.get("identity_matches")) is not bool
                or check["identity_matches"] != wanted["identity_matches"]):
            raise ValueError("身份回执与冻结source_row/player或正文R编号不一致；不得重命名来源玩家")
        relation = check.get("relationship")
        if relation not in {"attribution", "comparison", "background"}:
            raise ValueError("身份回执须区分本人归属、比较或背景引用")
        if relation != "attribution":
            anchor = check.get("relationship_anchor")
            if (not isinstance(anchor, str) or not anchor or ref not in anchor
                    or not any(anchor in text for text in contexts)
                    or not re.search(r"对照|比较|相比|相较|相反|不同|差异|背景|总体|其他玩家|根据|参考", anchor)):
                raise ValueError("比较或背景身份例外须给含实际来源编号的连续正文锚点，不能凭空免除明确单人归属")
        elif not wanted["identity_matches"]:
            citations = row.get("citation_issues")
            disclosed = (isinstance(citations, list) and any(isinstance(citation, dict)
                         and ref in (citation.get("source_refs") or []) and citation.get("reason") for citation in citations))
            if row.get("execution_status") != "completed" or not disclosed or row.get("risk") == "none":
                raise ValueError("明确单人原引用的来源编号不符，身份差异已可核对；须独立报告该真实原引用问题，"
                                 "不能仅按内容相似返回支持且无引用问题，也不能用缺本人材料掩盖已知错引。"
                                 "已确认真实原错引不能同时填写risk=none；按实际影响独立选择既有风险等级。"
                                 "保留固定材料；原意及风险仍按原规则独立判断，不自动标高风险")
    return deepcopy(checks)


def _option_map(question):
    definition = question.get("definition") or {}
    options = definition.get("options")
    mapping = {}
    def add(raw, display):
        raw, display = str(raw), str(display)
        if raw in mapping and mapping[raw] != display:
            raise ValueError("已确认选项映射存在冲突，不能猜测统计")
        mapping[raw] = display
        mapping.setdefault(display, display)
    if isinstance(options, dict):
        for raw, display in options.items():
            if not isinstance(display, (str, int, float)) or isinstance(display, bool):
                raise ValueError("不支持的选项字典格式")
            add(raw, display)
    elif isinstance(options, list):
        for option in options:
            if isinstance(option, dict):
                if "value" not in option or "label" not in option:
                    raise ValueError("选项对象必须有明确value和label")
                add(option["value"], option["label"])
            elif isinstance(option, (str, int, float)) and not isinstance(option, bool):
                add(option, option)
            else:
                raise ValueError("不支持的选项数组格式")
    elif options is not None:
        raise ValueError("选项定义格式无效")
    aliases = definition.get("value_aliases") or {}
    if not isinstance(aliases, dict):
        raise ValueError("选项别名格式无效")
    for display, variants in aliases.items():
        if display not in mapping or not isinstance(variants, list):
            raise ValueError("别名不属于已确认选项")
        for raw in variants:
            add(raw, mapping[display])
    return mapping


def _selection_values(value, question):
    if isinstance(value, str) and value.lstrip().startswith(("[", "{")):
        try:
            value = json.loads(value)
        except ValueError:
            try:
                value = ast.literal_eval(value)
            except (ValueError, SyntaxError) as exc:
                raise ValueError("回答的选项容器格式无法确认") from exc
    if isinstance(value, dict):
        if set(value) in ({"selected"}, {"values"}):
            value = next(iter(value.values()))
        elif all(type(flag) is bool for flag in value.values()):
            value = [key for key, selected in value.items() if selected]
        else:
            raise ValueError("回答的选项字典口径无法确认")
    if not isinstance(value, list):
        if question["type"] in {"multi_choice", "matrix_multi"}:
            delimiter = (question.get("definition") or {}).get("delimiter")
            mapping = _option_map(question)
            if str(value) in mapping:
                value = [value]
            elif delimiter:
                value = str(value).split(delimiter)
            else:
                raise ValueError("多选分隔方式未确认，不能猜测人数")
        else:
            value = [value]
    mapping = _option_map(question)
    if not mapping:
        raise ValueError("客观选项映射尚未确认，不能默认0人")
    result = set()
    for raw in value:
        key = str(raw).strip()
        if key not in mapping:
            raise ValueError("回答或统计选项不属于已确认映射")
        result.add(mapping[key])
    return result


def quantity_scope(task, packet):
    keys = task.get("question_keys")
    questions = {question["key"]: question for question in packet["questions"] if question.get("selected")}
    if (not isinstance(keys, list) or not keys or any(not isinstance(key, str) for key in keys)
            or set(keys) - questions.keys() or task.get("scope_unresolved")):
        raise ValueError("数量任务缺明确题目范围")
    if task.get("population") not in {"all", "answered"} or task.get("mode") not in {"subjective", "objective"}:
        raise ValueError("数量任务缺明确群体或分母")
    players = set(packet["players"])
    group = task.get("group")
    if group:
        if not isinstance(group, dict) or group.get("question_key") not in questions or not group.get("values"):
            raise ValueError("群体定义无法展开")
        question = questions[group["question_key"]]
        if question["type"] not in {"single_choice", "scale", "multi_choice", "matrix_single", "matrix_scale", "matrix_multi"}:
            raise ValueError("群体筛选必须来自明确客观题")
        values = _selection_values(group["values"], question)
        players &= {unit["player"] for unit in packet["source_units"] if unit["question_key"] == question["key"]
                    and _selection_values(unit["original"], question) & values}
    units = [deepcopy(unit) for unit in packet["source_units"] if unit["player"] in players and unit["question_key"] in keys]
    if task["population"] == "answered":
        players &= {unit["player"] for unit in units if str(unit.get("original", "")).strip()}
    if not players:
        raise ValueError("限定群体为空或分母缺失，不能猜测统计")
    return sorted(players), units


def exact_quantity(task, packet, players, units, *, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    options = target_protocol_options(target_protocol, protocol_contract)
    new_range = range_rule(protocol_contract)
    range_check = None
    if new_range and (not players or len(players) != len(set(players))
            or {unit.get("player") for unit in units} != set(players)
            or any(not any(unit.get("player") == player and unit.get("question_key") == key for unit in units)
                   for player in players for key in task["question_keys"])):
        raise ValueError("精确计算的固定群体或完整材料缺失，不能猜分母")
    started = time.monotonic()
    questions = {question["key"]: question for question in packet["questions"]}
    method, operation = task.get("count_method"), task.get("operation", "count")
    if operation not in {"count", "mean", "comparison", "rank"}:
        raise ValueError("未知客观计算类型")
    digits = task.get("precision_digits", 2 if operation == "count" and task.get("reported_percent") is None else None)
    # Integer counts and denominators compare exact ints without display rounding.
    if digits is None and operation == "count" and task.get("reported_percent") is None:
        digits = 0
    if type(digits) is not int or not 0 <= digits <= 6:
        raise ValueError("数量显示精度尚未明确")
    def numeric(key):
        if questions[key]["type"] not in {"scale", "matrix_scale"}:
            raise ValueError("均值只能按已确认量表计算")
        values = []
        for unit in units:
            if unit["question_key"] != key:
                continue
            try:
                value = float(str(unit["original"]).strip())
            except (ValueError, TypeError) as exc:
                raise ValueError("量表值无法按冻结口径转换") from exc
            if not math.isfinite(value):
                raise ValueError("量表包含非有限数值")
            values.append(value)
        if not values:
            raise ValueError("量表缺有效回答，不能默认均值0")
        return statistics.mean(values)
    count, issues, computed = None, [], {}
    if operation == "mean":
        if len(task["question_keys"]) != 1:
            raise ValueError("单项均值必须明确唯一题目")
        value = numeric(task["question_keys"][0])
        computed = {"mean": value, "display_value": f"{value:.{digits}f}"}
        reported = task.get("reported_value")
        if isinstance(reported, bool) or not isinstance(reported, (int, float)) or not math.isfinite(reported):
            raise ValueError("报告均值未登记")
        if f"{reported:.{digits}f}" != computed["display_value"]:
            issues.append(f"报告均值{reported}与Python核算{computed['display_value']}不一致")
    elif operation in {"comparison", "rank"}:
        if len(task["question_keys"]) < 2 or task.get("metric") != "mean":
            raise ValueError("比较需明确至少两个量表及均值口径")
        means = {key: numeric(key) for key in task["question_keys"]}
        displayed = {key: f"{value:.{digits}f}" for key, value in means.items()}
        order = task.get("reported_order")
        if not isinstance(order, list) or set(order) != set(means) or len(order) != len(means):
            raise ValueError("排名或比较对象未完整登记")
        relation = task.get("relation", "descending")
        if relation not in {"descending", "ascending", "equal"}:
            raise ValueError("比较方向未明确")
        values = [float(displayed[key]) for key in order]
        correct = (all(a == b for a, b in zip(values, values[1:])) if relation == "equal" else
                   all(a >= b for a, b in zip(values, values[1:])) if relation == "descending" else
                   all(a <= b for a, b in zip(values, values[1:])))
        computed = {"means": means, "displayed_means": displayed, "comparison_relation": relation}
        if not correct:
            issues.append("报告排序或比较关系与同一精度的Python量表均值不一致")
    else:
        if method == "nonempty":
            matches = {unit["player"] for unit in units if str(unit.get("original", "")).strip()}
        elif method == "selection":
            if not task.get("exact_values"):
                raise ValueError("客观计数缺明确选项")
            wanted = {key: _selection_values(task["exact_values"], questions[key]) for key in task["question_keys"]}
            matches = {unit["player"] for unit in units if _selection_values(unit["original"], questions[unit["question_key"]]) & wanted[unit["question_key"]]}
        else:
            raise ValueError("主观提及不能用Python猜测")
        count = len(matches)
        denominator = len(players)
        percent = count * 100 / denominator
        computed = {"count": count, "denominator": denominator, "percent": percent}
        for field, actual in (("reported_count", count), ("reported_denominator", denominator)):
            if task.get(field) is not None:
                reported = task[field]
                if type(reported) is not int or reported != actual:
                    issues.append(f"{field}:报告为{reported}，Python核算为{actual}")
        if task.get("reported_percent") is not None:
            reported = task["reported_percent"]
            if isinstance(reported, bool) or not isinstance(reported, (int, float)) or not math.isfinite(reported):
                raise ValueError("报告比例格式无效")
            if f"{reported:.{digits}f}" != f"{percent:.{digits}f}":
                issues.append(f"报告比例{reported}%与Python核算{percent:.{digits}f}%不一致")
        if new_range:
            range_check = _new_range_check(task.get("scope_text"), [count, count], denominator,
                enabled=task.get("range_enabled", False), rough=False, protocol_contract=protocol_contract)
            if range_check and range_check.get("verdict") == "issue":
                issues.append(f"范围词“{task['scope_text']}”与Python核算{count}/{denominator}不符")
        elif task.get("scope_text") and _range_match(task["scope_text"], count, denominator) is not True:
            if _range_match(task["scope_text"], count, denominator) is None:
                raise ValueError("范围词尚无已确认规则，不能临时编造阈值")
            issues.append(f"范围词“{task['scope_text']}”与Python核算{count}/{denominator}不符")
    snapshot = {"task": deepcopy(task), "players": players, "sources": units, "rules": target_protocol,
                **({"protocol_contract": deepcopy(protocol_contract)} if options else {})}
    return {"id": task["id"], "complete": True, "reviewed": True, "exact": True, "precision": "exact", "count": count,
            **({"range_check": range_check} if new_range else {}),
            "denominator": len(players), "computed": computed, "issues": issues,
            "input_snapshot": snapshot, "input_hash": fingerprint(snapshot), "elapsed_seconds": round(time.monotonic() - started, 6)}


def exact_metadata_quantity(task, packet, *, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    options = target_protocol_options(target_protocol, protocol_contract)
    """Check explicitly named sample fields against the frozen controlled header."""
    from app.services.report_audit_registration import statistics_metadata, registration_sources, STATISTICS_METADATA_REF, _validate_quantity
    started = time.monotonic()
    _validate_quantity({key: deepcopy(value) for key, value in task.items() if key != "id"}, packet)
    if task.get("basis") != "statistics_metadata":
        raise ValueError("样本本地检查缺显式metadata口径")
    metadata = statistics_metadata(packet)
    source = next(unit for unit in registration_sources(packet) if unit["ref"] == STATISTICS_METADATA_REF)
    computed, issues = {}, []
    for row in task["metadata_counts"]:
        field = row["field"]
        actual = metadata["fields"][field]["value"]
        computed[field] = actual
        if row["reported_count"] != actual:
            issues.append(f"{field}:报告为{row['reported_count']}，冻结统计说明为{actual}")
    snapshot = {"task": deepcopy(task), "players": [], "sources": [deepcopy(source)],
                "metadata": metadata, "rules": target_protocol,
                **({"protocol_contract": deepcopy(protocol_contract)} if options else {})}
    return {"id": task["id"], "complete": True, "reviewed": True, "exact": True, "precision": "exact",
            "count": None, "denominator": None, "computed": computed, "issues": issues,
            "input_snapshot": snapshot, "input_hash": fingerprint(snapshot),
            "elapsed_seconds": round(time.monotonic() - started, 6)}


def _range_match(scope, count, size, *, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    target_protocol_options(target_protocol, protocol_contract)
    rule = range_rule(protocol_contract)
    if rule:
        if type(count) is not int or type(size) is not int or size <= 0 or not 0 <= count <= size:
            raise ValueError("范围计算必须使用有效固定群体与人数")
        canonical = rule["range_aliases"].get(scope, scope)
        threshold = rule["range_thresholds"].get(canonical)
        if threshold is None:
            return None
        operator = threshold["operator"]
        if operator == "equal_population":
            return count == size
        left, right = count * threshold["denominator"], size * threshold["numerator"]
        if operator == "gt":
            return left > right
        if operator == "gte":
            return left >= right
        if operator == "lt":
            return count >= threshold.get("minimum_count", 0) and left < right
        raise ValueError("新范围契约包含尚未支持的运算")
    percent = count * 100 / size
    return {"个别": 1 <= count <= 2 and percent < 50, "少数": count > 2 and percent < 50,
            "过半": 50 < percent < 80, "多数": percent > 50, "大多数": percent > 50,
            "绝大多数": 80 <= percent < 90, "几乎所有": 90 <= percent < 100,
            "所有": percent == 100, "全部": percent == 100}.get(scope)


def _citation_issues(snapshot, row, refs):
    original_refs = {ref for record in snapshot["source_records"] if record["provenance"] == "original_citation"
                     for ref in record.get("source_refs", [])}
    citations = row.get("citation_issues") or []
    if not isinstance(citations, list) or any(not isinstance(citation, dict) for citation in citations):
        raise ValueError("引用问题结构无效")
    for citation in citations:
        if not citation.get("reason") or not citation.get("source_refs") or set(citation["source_refs"]) - original_refs:
            raise ValueError("引用问题未对应正文原引用")
    if citations and not refs:
        raise ValueError("错引判断缺少本任务指定材料依据")
    return deepcopy(citations)


def _delivery_defect_proof(task, delivery_evidence):
    proof = delivery_evidence.get(task["id"]) if isinstance(delivery_evidence, dict) else None
    if not isinstance(proof, dict) or proof.get("task_snapshot_hash") != task["snapshot_hash"]:
        return None
    missing = proof.get("missing_source_refs")
    if (not isinstance(missing, list) or not missing or any(not isinstance(ref, str) for ref in missing)
            or set(missing) - set(task["snapshot"]["allowed_source_refs"])
            or not isinstance(proof.get("request_hash"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", proof["request_hash"])
            or not isinstance(proof.get("logical_id"), str) or not proof["logical_id"]):
        return None
    return {key: deepcopy(proof[key]) for key in
            ("task_snapshot_hash", "request_hash", "logical_id", "missing_source_refs")}


def _classification_checks(snapshot, row):
    from app.services.report_audit_registration import classification_rule
    if snapshot.get("stage") != "meaning" or not classification_rule(snapshot.get("protocol_contract")):
        return None
    expected = {r["mention_id"] for r in snapshot["classification_review"]}
    checks = row.get("classification_checks", [] if not expected else None)
    if (not isinstance(checks, list) or any(not isinstance(r, dict) for r in checks)
            or len(checks) != len(expected) or {r.get("mention_id") for r in checks} != expected
            or any(r.get("verdict") not in {"correct", "incorrect", "uncertain"}
                   or not isinstance(r.get("reason"), str) or not r["reason"].strip() for r in checks)):
        raise ValueError("B须逐个核对固定分类，不能遗漏、重复或改成C纠正")
    if any(r["verdict"] == "incorrect" for r in checks) and row.get("verdict") != "issue":
        raise ValueError("已确认分类错误须保存为有效问题，不能静默判为支持")
    return deepcopy(checks)


def bind_results(value, tasks, *, delivery_evidence=None):
    from app.services.report_audit_packing import validate_snapshot
    if not isinstance(value, dict):
        raise ValueError("核验响应必须是JSON对象")
    expected = {task["id"]: task for task in tasks}
    output, errors = {}, {}
    rows = value.get("results")
    if not isinstance(rows, list):
        raise ValueError("核验响应缺少结果数组")
    seen, duplicated = set(), set()
    for row in rows:
        identifier = row.get("task_id") if isinstance(row, dict) else None
        if not isinstance(identifier, str):
            continue
        if identifier in seen:
            duplicated.add(identifier)
        seen.add(identifier)
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("task_id"), str) or row.get("task_id") not in expected:
            continue
        identifier = row["task_id"]
        try:
            if identifier in duplicated:
                raise ValueError("本目标重复返回，不能选取其中一个")
            task = expected[identifier]
            snapshot = validate_snapshot(task)
            if row.get("task_snapshot_hash") != task["snapshot_hash"]:
                raise ValueError("返回快照与固定任务不一致")
            if row.get("precision") != snapshot["precision"]:
                raise ValueError("返回精度与固定任务不一致")
            refs = row.get("source_refs")
            if not isinstance(refs, list) or set(refs) - set(snapshot["allowed_source_refs"]):
                raise ValueError("本目标使用了允许范围外的来源")
            if not isinstance(row.get("reason"), str) or not row["reason"].strip():
                raise ValueError("结果缺少简短判断依据")
            if snapshot["stage"] == "meaning":
                # Enforce the existing explicit-reference list contract only.
                # Do not infer a question from R/player names or require an
                # unavailable ref merely mentioned as a citation defect.
                named = set(re.findall(r"(?<![A-Za-z0-9_/])q\d+/r\d+(?![A-Za-z0-9_/])", row["reason"]))
                missing = (named & set(snapshot["allowed_source_refs"])) - set(refs)
                if missing:
                    raise ValueError("判断依据已提到但来源清单漏列：" + "、".join(sorted(missing))
                                     + "；请补齐实际用过的来源，保留必要依据，不改固定任务或扩充材料。")
            identity_checks = _validate_identity_checks(snapshot, row)
            classification_checks = _classification_checks(snapshot, row)
            if row.get("execution_status") == "unverifiable":
                if row.get("verdict") is not None or row.get("risk") is not None or not row.get("missing_context"):
                    raise ValueError("无法核对必须说明缺失背景，不能冒充错误结论")
                result = {key: deepcopy(row.get(key)) for key in
                          ("execution_status", "verdict", "risk", "reason", "missing_context", "source_refs", "precision")}
                citations = _citation_issues(snapshot, row, refs)
                proof = _delivery_defect_proof(task, delivery_evidence)
                result.update(citation_issues=citations, delivery_defect=bool(proof),
                              material_gap=not bool(proof), complete=False)
                if proof:
                    result["delivery_evidence"] = proof
            else:
                if row.get("execution_status") != "completed" or row.get("verdict") not in {"supported", "inference", "issue", "uncertain"}:
                    raise ValueError("无效执行状态或核验结论")
                risks = {"high", "low", "none"} | ({"medium"} if snapshot["stage"] == "meaning" else set())
                if row.get("risk") not in risks:
                    raise ValueError("无效问题风险")
                classified_issue = classification_checks and any(c["verdict"] == "incorrect" for c in classification_checks)
                if row["verdict"] == "issue" and not refs and not classified_issue:
                    raise ValueError("问题判断缺指定材料依据")
                from app.services.report_audit_registration import classification_rule
                needs_identity_sources = classification_rule(snapshot.get("protocol_contract"), "identity_registration") and snapshot.get("identity_mentions")
                needs_ranking_sources = classification_rule(snapshot.get("protocol_contract"), "ranking_registration") and any(
                    r.get("category") == "group_ranking" or r.get("quote") for r in snapshot.get("ranking_mentions", []))
                if row["verdict"] in {"supported", "inference"} and not refs and not (classification_checks is not None and snapshot.get("classification_only") and not needs_identity_sources and not needs_ranking_sources):
                    raise ValueError("支持或推断判断缺指定材料依据")
                citations = _citation_issues(snapshot, row, refs)
                if row["verdict"] != "issue" and row["risk"] in {"high", "medium"} and not citations:
                    raise ValueError("无有效问题不得产生" + ("中" if row["risk"] == "medium" else "高") + "风险标记")
                result = {key: deepcopy(row.get(key)) for key in
                          ("execution_status", "verdict", "risk", "reason", "source_refs", "precision", "suggestion")}
                result.update(citation_issues=deepcopy(citations), complete=True)
                if snapshot["stage"] == "scope":
                    interval = row.get("interval")
                    if not _valid_interval(interval, len(snapshot["players"])):
                        raise ValueError("粗范围分片缺有效可合并区间")
                    result["interval"] = deepcopy(interval)
                    comparisons = row.get("comparison_intervals") or []
                    targets = snapshot["quantity"].get("comparison_targets") or []
                    if (not isinstance(comparisons, list) or any(not isinstance(c, dict) for c in comparisons)
                            or len(comparisons) != len(targets) or {c.get("target") for c in comparisons} != set(targets)
                            or any(not _valid_interval(c.get("interval"), len(snapshot["players"])) for c in comparisons)):
                        raise ValueError("比较对象区间缺失、重复或无效")
                    result["comparison_intervals"] = deepcopy(comparisons)
            if snapshot.get("identity_check_contract"):
                result["identity_checks"] = identity_checks
            if classification_checks is not None:
                result["classification_checks"] = classification_checks
            result.update(task_id=identifier, task_snapshot_hash=task["snapshot_hash"], historical_usage_verified=False)
            output[identifier] = result
        except (ValueError, TypeError, KeyError) as exc:
            errors[identifier] = str(exc)
    for identifier in expected.keys() - output.keys():
        errors.setdefault(identifier, "本次漏返回目标")
    return output, errors


def _valid_interval(interval, size):
    return (isinstance(interval, list) and len(interval) == 2 and all(type(n) is int for n in interval)
            and 0 <= interval[0] <= interval[1] <= size)


def _aggregate_new_scope(tasks):
    from app.services.report_audit_packing import validate_snapshot
    first = validate_snapshot(tasks[0])
    population = first.get("expected_population")
    if (not isinstance(population, list) or not population or any(not isinstance(player, str) or not player for player in population)
            or len(population) != len(set(population))):
        raise ValueError("固定有效群体缺失、为空或重复，不能猜分母")
    enabled = first.get("range_enabled")
    if type(enabled) is not bool:
        raise ValueError("范围任务缺创建时冻结的开关")
    players, lower, upper, comparisons = [], 0, 0, {}
    expected_targets = first["quantity"].get("comparison_targets") or []
    if (not isinstance(expected_targets, list) or any(not isinstance(target, str) for target in expected_targets)
            or len(expected_targets) != len(set(expected_targets))):
        raise ValueError("比较对象重复，不能汇总")
    for task in tasks:
        snapshot = validate_snapshot(task)
        if (snapshot.get("protocol") != first.get("protocol") or snapshot.get("protocol_contract") != first.get("protocol_contract")
                or snapshot.get("range_enabled") is not enabled or snapshot.get("expected_population") != population
                or snapshot["quantity"] != first["quantity"] or snapshot["item_id"] != first["item_id"]
                or snapshot.get("scope_material_basis") != first.get("scope_material_basis")):
            raise ValueError("不同协议、开关、范围或条目的分片不能合并")
        group = snapshot.get("players")
        if (not isinstance(group, list) or not group or any(not isinstance(player, str) for player in group)
                or len(group) != len(set(group)) or set(group) - set(population)
                or {unit.get("player") for unit in snapshot["sources"]} != set(group)
                or any(not any(unit.get("player") == player and unit.get("question_key") == key for unit in snapshot["sources"])
                       for player in group for key in snapshot["quantity"]["question_keys"])):
            raise ValueError("范围分片的固定玩家或完整原答材料缺失")
        result = task.get("result") or {}
        if result.get("complete") is not True:
            return {"complete": False, "status": "unverifiable" if result.get("execution_status") == "unverifiable" else "incomplete",
                    "precision": "rough", "range_check": None, "comparison_result": None,
                    "reason": "必要分片尚未完成，不能进入范围阈值计算或当作真实歧义"}
        if not _valid_interval(result.get("interval"), len(group)):
            raise ValueError("范围分片区间无效")
        rows = result.get("comparison_intervals")
        if (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
                or any(not isinstance(row.get("target"), str) for row in rows)
                or len({row.get("target") for row in rows}) != len(rows)
                or {row.get("target") for row in rows} != set(expected_targets)
                or any(not _valid_interval(row.get("interval"), len(group)) for row in rows)):
            raise ValueError("比较区间缺失、重复或无效")
        players.extend(group)
        lower += result["interval"][0]
        upper += result["interval"][1]
        for row in rows:
            total = comparisons.setdefault(row["target"], [0, 0])
            total[0] += row["interval"][0]; total[1] += row["interval"][1]
    if len(players) != len(set(players)) or set(players) != set(population):
        raise ValueError("范围分片覆盖缺失或重复，不能进入阈值计算")
    quantity = first["quantity"]
    check = _new_range_check(quantity.get("scope_text"), [lower, upper], len(population), enabled=enabled,
                             rough=True, protocol_contract=first["protocol_contract"])
    comparison = None
    if comparisons:
        verdict = ("supported" if all(lower > bound[1] for bound in comparisons.values()) else
                   "issue" if any(upper < bound[0] for bound in comparisons.values()) else "uncertain")
        comparison = {"state": "evaluated", "verdict": verdict, "reason": {
            "supported": "固定比较范围内主次大体相符", "issue": "固定比较范围内存在明显反向排序",
            "uncertain": "固定比较范围接近并列或区间交叠"}[verdict]}
    merged = merge_range_comparison(check, comparison)
    reported = quantity.get("reported_count")
    note = f"；具体{reported}人未作精确核验" if reported is not None else "；模型区间不代表精确人数已验证"
    basis = first.get("scope_material_basis")
    if basis:
        note += "；仅按C指定完整材料核验，原计题未披露，未确认作者历史用据"
    return {"complete": True, "status": "completed", "precision": "rough", **merged,
            "reason": merged["reason"] + note, "range_check": check, "range_result": deepcopy(check),
            "comparison_result": comparison, "interval": [lower, upper], "denominator": len(population),
            "comparison_intervals": comparisons, "interval_is_model_estimate": True,
            **({"scope_material_basis": deepcopy(basis)} if basis else {})}


def aggregate_scope(tasks):
    from app.services.report_audit_packing import validate_snapshot
    if not tasks:
        raise ValueError("缺少范围任务")
    first = validate_snapshot(tasks[0])
    if range_rule(first.get("protocol_contract")):
        return _aggregate_new_scope(tasks)
    population = first["expected_population"]
    players, lower, upper, comparisons = [], 0, 0, {}
    for task in tasks:
        snapshot = validate_snapshot(task)
        if (snapshot["expected_population"] != population or snapshot["quantity"] != first["quantity"]
                or snapshot.get("scope_material_basis") != first.get("scope_material_basis")
                or snapshot["item_id"] != first["item_id"]):
            raise ValueError("不同范围或条目的分片不能合并")
        result = task.get("result") or {}
        if not result.get("complete"):
            return {"complete": False, "status": "unverifiable" if result.get("execution_status") == "unverifiable" else "incomplete",
                    "precision": "rough", "reason": "必要分片尚未完成，不能当作真实歧义"}
        players.extend(snapshot["players"])
        lower += result["interval"][0]
        upper += result["interval"][1]
        for row in result["comparison_intervals"]:
            total = comparisons.setdefault(row["target"], [0, 0])
            total[0] += row["interval"][0]
            total[1] += row["interval"][1]
    if len(players) != len(set(players)) or set(players) != set(population):
        raise ValueError("范围分片覆盖缺失或重复，不能合并")
    size = len(population)
    quantity = first["quantity"]
    scope = quantity.get("scope_text") or ""
    def valid(count):
        return _range_match(scope, count, size)
    values = [valid(n) for n in range(lower, upper + 1)]
    verdict, reason = "uncertain", "粗范围边界尚不能区分"
    if values and all(value is True for value in values):
        verdict, reason = "supported", "提及范围大体相符"
    elif values and all(value is False for value in values):
        verdict, reason = "issue", "完整材料的提及范围与报告概括不相符"
    range_result = {"verdict": verdict, "reason": reason}
    comparison_result = None
    if comparisons:
        if all(lower > bound[1] for bound in comparisons.values()):
            comparison_result = {"verdict": "supported", "reason": "在固定比较范围内主次大体相符"}
        elif any(upper < bound[0] for bound in comparisons.values()):
            comparison_result = {"verdict": "issue", "reason": "固定比较范围内存在明显反向排序"}
        else:
            comparison_result = {"verdict": "uncertain", "reason": "固定比较范围接近并列或区间交叠"}
        conclusions = {range_result["verdict"], comparison_result["verdict"]}
        verdict = "issue" if "issue" in conclusions else "uncertain" if "uncertain" in conclusions else "supported"
        reason = f"范围：{range_result['reason']}；比较：{comparison_result['reason']}"
    reported = quantity.get("reported_count")
    note = f"；具体{reported}人未作精确核验" if reported is not None else "；不代表精确人数已验证"
    basis = first.get("scope_material_basis")
    if basis:
        note += "；仅按C指定完整材料核验，原计题未披露，未确认作者历史用据"
    return {"complete": True, "status": "completed", "verdict": verdict, "precision": "rough",
            "interval": [lower, upper], "denominator": size, "comparison_intervals": comparisons,
            "range_result": range_result, "comparison_result": comparison_result,
            "reason": reason + note, "interval_is_model_estimate": True,
            **({"scope_material_basis": deepcopy(basis)} if basis else {})}
