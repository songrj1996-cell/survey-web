"""C registration and pre-delivery source disclosure; never judge support."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import json
import re

from app.schemas.report_audit import TARGET_PROTOCOL
from app.services.report_postwrite_inputs import fingerprint

STATISTICS_METADATA_REF = "metadata/statistics/sample"
REGISTRATION_CONTRACT = "registration-only-v1"
QUESTION_DEFINITION_PREFIX = "metadata/question/"
SOURCE_ROW_FORMAT = "rows-and-full-records-v1"
SOURCE_ROW_COLUMNS = ["ref", "player", "question_key", "original", "kind", "source_row", "column_index", "question_ref"]


def decode_registration_sources(payload):
    """Restore exactly the delivered records, including old dictionary requests."""
    if "source_unit_format" not in payload:
        return deepcopy(payload["source_units"])
    if (payload["source_unit_format"] != SOURCE_ROW_FORMAT
            or payload.get("source_unit_columns") != SOURCE_ROW_COLUMNS
            or not isinstance(payload.get("source_unit_question_contexts"), dict)):
        raise ValueError("C材料表格格式或完整题目字典无效")
    contexts = payload["source_unit_question_contexts"]
    units = []
    for value in payload["source_units"]:
        if isinstance(value, dict):
            units.append(deepcopy(value))
            continue
        if not isinstance(value, list) or len(value) != len(SOURCE_ROW_COLUMNS):
            raise ValueError("C材料表格行字段不完整")
        unit = dict(zip(SOURCE_ROW_COLUMNS, deepcopy(value)))
        question_ref = unit.pop("question_ref")
        if not isinstance(question_ref, str) or question_ref not in contexts:
            raise ValueError("C材料表格引用了未知原题")
        unit["question"] = deepcopy(contexts[question_ref])
        units.append(unit)
    return units


def encode_registration_sources(payload):
    """Lossless wire encoding only; never alter the frozen source catalog."""
    if "source_unit_format" in payload:
        decode_registration_sources(payload)
        return deepcopy(payload)
    columns = set(SOURCE_ROW_COLUMNS) - {"question_ref"} | {"question"}
    packed, contexts, references = [], {}, {}
    for unit in payload["source_units"]:
        if unit.get("kind") not in {"open_text", "objective_selection"} or set(unit) != columns:
            packed.append(deepcopy(unit))
            continue
        identity = fingerprint(unit["question"])
        if identity not in references:
            references[identity] = "Q" + str(len(contexts))
            contexts[references[identity]] = deepcopy(unit["question"])
        ref = references[identity]
        if contexts[ref] != unit["question"]:
            raise ValueError("完整题目字典身份冲突")
        packed.append([deepcopy(unit[key]) if key != "question_ref" else ref for key in SOURCE_ROW_COLUMNS])
    if not contexts:
        return deepcopy(payload)
    encoded = deepcopy(payload)
    encoded.update(source_unit_format=SOURCE_ROW_FORMAT, source_unit_columns=SOURCE_ROW_COLUMNS.copy(),
                   source_unit_question_contexts=contexts, source_units=packed)
    dump = lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if len(dump(encoded).encode("utf-8")) >= len(dump(payload).encode("utf-8")):
        return deepcopy(payload)
    if decode_registration_sources(encoded) != payload["source_units"]:
        raise ValueError("C完整材料无损还原校验失败")
    return encoded


REGISTRATION_CONTEXT_FORMAT = "full-fragments-and-prior-items-v1"
_INDEX_FIELDS = {"id", "item_id", "original", "fragment_ids", "target", "registration_batch_id"}
_INDEX_ROLE_FIELDS = {"importance", "business_role"}
_CONTEXT_PROTECTED_FIELDS = {"original", "target", "kind", "original_citations", "report_internal_links",
    "required_source_refs", "verification_notes", "comparison_targets", "quantity"}


def _context_previous_fields(payload, item, fields):
    """Read literal C fields; only whole-question aliases expand by the frozen index."""
    if (not isinstance(fields, list)
            or any(not isinstance(key, str) or key not in _CONTEXT_PROTECTED_FIELDS or key not in item for key in fields)
            or len(fields) != len(set(fields))):
        raise ValueError("冻结字段引用缺失、重复或不是只读C字段")
    values = {key: deepcopy(item[key]) for key in fields}
    if "required_source_refs" in values:
        columns = payload.get("source_index_fields")
        index = payload.get("source_index")
        if columns != ["ref", "player", "question_key", "source_row"] or not isinstance(index, list):
            raise ValueError("冻结来源引用缺完整目录")
        groups, known = {}, set()
        for row in index:
            if not isinstance(row, list) or len(row) != len(columns) or not isinstance(row[0], str):
                raise ValueError("冻结来源目录无效")
            known.add(row[0])
            if row[1] is not None:
                groups.setdefault("@question/" + row[2], []).append(row[0])
        refs = values["required_source_refs"]
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise ValueError("冻结来源字段不是完整编号数组")
        expanded = []
        for ref in refs:
            if ref.startswith("@question/"):
                if ref not in groups:
                    raise ValueError("冻结字段引用未知整题来源")
                expanded.extend(groups[ref])
            elif ref in known:
                expanded.append(ref)
            else:
                raise ValueError("冻结字段引用未知来源")
        values["required_source_refs"] = sorted(set(expanded))
    return values
REGISTRATION_REUSE_NOTICE = "本次补登记可用传输短引用：返回registration_template_hash为输入模板hash，未改条目写{item_id,reuse_previous_registration:true}；仅改少数字段时可加changes对象，逐字段完整替换（如context_complete:true或完整quantity对象），不作嵌套合并。也可返回完整条目。程序还原全部字段后严格校验。通常基线为previous_registration.items；baseline_status=unaccepted_candidate时，基线是previous_registration.platform_feedback内candidate_hash与模板相同的candidate.items，来自未接受草稿，引用不表示合格，未修问题仍会拒收。须重新阅读本次完整材料，逐条确认必要背景及关联，不能机械沿用错误、删真实依赖或假称齐备。冻结条目仍只能用原冻结引用，不可用本短引用或changes。B判断不在模板内。"
_REUSE_PATCH_FIELDS = {"original", "original_span", "fragment_ids", "target", "kind", "importance", "business_role",
    "supports_core_ids", "original_citations", "report_internal_links", "required_source_refs", "required_checks",
    "context_complete", "required_context_fragment_ids", "gaps", "quantity", "verification_notes", "comparison_targets", "scope_clarification_checks"}


def reuse_patch_fields(protocol_contract):
    fields = set(_REUSE_PATCH_FIELDS)
    if uses_item_acceptance(protocol_contract) and classification_rule(protocol_contract):
        fields.update(field for field, _ in mention_fields(protocol_contract))
    return fields


def registration_reuse_notice(payload):
    """Legacy instructions stay byte-identical; item acceptance names its rules."""
    contract = payload.get("protocol_contract")
    if not uses_item_acceptance(contract):
        return REGISTRATION_REUSE_NOTICE
    return ("本次补登记可用传输短引用：已接收条目不重报，不可用短引用或changes改写。"
            "仅为correction_targets中尚未接收的条目返回{item_id,reuse_previous_registration:true}；"
            "同时返回registration_template_hash为本次registration_reuse_template.hash。"
            "changes仅可逐字段完整替换下列字段，不作嵌套合并：" + ",".join(sorted(reuse_patch_fields(contract))) + "。"
            "基线是previous_registration.items；baseline_status=unaccepted_candidate时，使用模板candidate_hash绑定的完整未接受草稿。"
            "程序先还原字段和原文位置，再逐条严格校验；引用不代表条目已合格，必要材料与背景仍须重新确认。"
            "缺完整可用基线、不能确定字段或不在允许列表时返回完整条目。B判断、平台状态和已接收条目不可改写。")


def registration_reuse_base(previous, body_hash, owner_ids):
    """A rejected full draft is a wire baseline only, never accepted state."""
    if not isinstance(previous, dict):
        return None, None
    if isinstance(previous.get("items"), list) and previous["items"]:
        return previous, None  # Keep every previously issued accepted-template hash.
    for feedback in reversed(previous.get("platform_feedback") or []):
        if (not isinstance(feedback, dict) or feedback.get("stage") != "registration_validation"
                or feedback.get("accepted") is not False or feedback.get("body_hash") != body_hash
                or feedback.get("owner_fragment_ids") != owner_ids
                or feedback.get("registration_batch_id") != fingerprint(owner_ids)[:24]):
            continue
        candidate = feedback.get("candidate")
        if (not isinstance(candidate, dict) or candidate.get("registration_contract") != REGISTRATION_CONTRACT
                or not isinstance(candidate.get("items"), list) or not candidate["items"]
                or feedback.get("candidate_hash") != fingerprint(candidate)):
            continue
        rows = candidate["items"]
        if (any(not isinstance(row, dict) or not isinstance(row.get("item_id"), str)
                or "original" not in row or "reuse_previous_registration" in row for row in rows)
                or len({row["item_id"] for row in rows}) != len(rows)):
            continue
        return candidate, {"baseline_status": "unaccepted_candidate", "candidate_hash": feedback["candidate_hash"]}
    return None, None


def registration_template_hash(report, owner_ids, packet, previous, frozen_ids, *, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    baseline, status = registration_reuse_base(previous, fingerprint(report), owner_ids)
    if baseline is None:
        raise ValueError("C沿用登记缺少完整且绑定当前正文父项的草稿")
    from app.services.report_postwrite_inputs import target_protocol_options
    options = target_protocol_options(target_protocol, protocol_contract)
    return fingerprint({"body_hash": fingerprint(report), "owner_ids": owner_ids,
        "packet_hash": fingerprint(packet), "items": baseline["items"], "frozen_item_ids": frozen_ids,
        **(status or {}), **options})


def _registration_reuse_context(report, owner_ids, packet, previous, template, *,
                                target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    """Verify the shared local baseline once, before reading individual refs."""
    baseline, status = registration_reuse_base(previous, fingerprint(report), owner_ids)
    if (baseline is None or not isinstance(template, dict) or template.get("format") != "reuse-previous-v1"
            or not isinstance(template.get("frozen_item_ids"), list)):
        raise ValueError("C沿用登记缺少本次传输模板")
    expected = registration_template_hash(report, owner_ids, packet, previous, template["frozen_item_ids"],
        target_protocol=target_protocol, protocol_contract=protocol_contract)
    if template.get("hash") != expected:
        raise ValueError("C沿用登记模板哈希不一致，不能沿用过期草稿")
    if (template.get("baseline_status") != (status or {}).get("baseline_status")
            or status and template.get("candidate_hash") != status["candidate_hash"]):
        raise ValueError("C沿用草稿接受状态与原模板不一致")
    base = {}
    for item in baseline["items"]:
        if not isinstance(item, dict) or not isinstance(item.get("item_id"), str) or item["item_id"] in base:
            raise ValueError("C沿用模板条目缺失或重复")
        base[item["item_id"]] = item
    return {"base": base, "hash": expected, "frozen_ids": set(template["frozen_item_ids"]),
            "patch_fields": reuse_patch_fields(protocol_contract)}


def _check_reuse_receipt(value, context):
    if value.get("registration_template_hash") != context["hash"]:
        raise ValueError("C沿用登记模板哈希不一致，不能沿用过期草稿")
    if value.get("registration_contract") != REGISTRATION_CONTRACT:
        raise ValueError("C沿用传输必须保留原登记职责协议")


def _expand_reuse_row(row, context):
    local = row.get("item_id")
    base = context["base"]
    if (set(row) - {"item_id", "reuse_previous_registration", "changes"} or row["reuse_previous_registration"] is not True
            or not isinstance(local, str) or local not in base or local in context["frozen_ids"]
            or "original" not in base[local] or "reuse_frozen_registration" in base[local]):
        raise ValueError("C沿用条目不是可沿用的完整非冻结草稿，修改须完整返回")
    changes = row.get("changes", {})
    if not isinstance(changes, dict) or set(changes) - context["patch_fields"]:
        raise ValueError("C增量只能明确替换允许的登记字段，不能改编号、状态或核验结果")
    return {**deepcopy(base[local]), **deepcopy(changes)}


def decode_registration_reuse(value, report, owner_ids, packet, *, previous=None, template=None,
                              target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    """Transport references expand into exactly C's old fields, never defaults."""
    result = deepcopy(value)
    rows = result.get("items")
    if not isinstance(rows, list):
        return result
    reused = any(isinstance(row, dict) and "reuse_previous_registration" in row for row in rows)
    if not reused and "registration_template_hash" not in result:
        return result
    context = _registration_reuse_context(report, owner_ids, packet, previous, template,
        target_protocol=target_protocol, protocol_contract=protocol_contract)
    _check_reuse_receipt(result, context)
    for index, row in enumerate(rows):
        if isinstance(row, dict) and "reuse_previous_registration" in row:
            rows[index] = _expand_reuse_row(row, context)
    result.pop("registration_template_hash")
    return result


def decode_registration_context(payload):
    """Restore literal body/index values from a lossless C followup request."""
    decoded = deepcopy(payload)
    if "registration_context_format" not in decoded:
        return decoded
    if decoded["registration_context_format"] != REGISTRATION_CONTEXT_FORMAT:
        raise ValueError("未知C完整正文引用格式")
    layout = decoded.get("readonly_report")
    parts = decoded.get("readonly_report_fragments")
    if (not isinstance(layout, dict) or set(layout) != {"format", "gaps"}
            or layout["format"] != "fragment-layout-v1" or not isinstance(parts, list)
            or not isinstance(layout["gaps"], list) or len(layout["gaps"]) != len(parts) + 1
            or any(not isinstance(gap, str) for gap in layout["gaps"])):
        raise ValueError("C完整正文段落或原间隔缺失")
    text, cursor, seen = [], 0, set()
    for gap, part in zip(layout["gaps"], parts):
        if (not isinstance(part, dict) or not isinstance(part.get("text"), str)
                or not isinstance(part.get("id"), str) or part["id"] in seen
                or type(part.get("start")) is not int or type(part.get("end")) is not int
                or part["start"] != cursor + len(gap) or part["end"] != part["start"] + len(part["text"])):
            raise ValueError("C完整正文段落位置或编号不一致")
        seen.add(part["id"])
        text.extend((gap, part["text"]))
        cursor = part["end"]
    body = "".join(text) + layout["gaps"][-1]
    if fingerprint(body) != decoded.get("body_hash"):
        raise ValueError("C完整正文还原哈希不一致")
    decoded["readonly_report"] = body
    baseline, _ = registration_reuse_base(decoded.get("previous_registration"), decoded["body_hash"], decoded["owner_fragment_ids"])
    prior = (baseline or {}).get("items", [])
    restored = []
    for raw in decoded["readonly_registered_index"]:
        row = deepcopy(raw)
        if "previous_registration_item_index" in row:
            base_fields = {"id", "item_id", "registration_batch_id", "previous_registration_item_index"}
            if set(row) not in (base_fields, base_fields | _INDEX_ROLE_FIELDS):
                raise ValueError("C登记索引引用混入未知字段")
            index = row.pop("previous_registration_item_index")
            if type(index) is not int or not 0 <= index < len(prior):
                raise ValueError("C登记索引引用不存在")
            item = prior[index]
            if (not isinstance(item, dict) or item.get("item_id") != row["item_id"]
                    or any(key not in item for key in ("original", "target", "fragment_ids"))
                    or row["registration_batch_id"] != fingerprint(decoded["owner_fragment_ids"])[:24]):
                raise ValueError("C登记索引引用与本父项原登记不一致")
            row.update({key: deepcopy(item[key]) for key in ("original", "target", "fragment_ids")})
        restored.append(row)
    decoded["readonly_registered_index"] = restored
    frozen = decoded.get("readonly_frozen_registration", {}).get("items", [])
    for row in frozen:
        reference = row.pop("protected_fields_from_previous", None)
        if reference is None:
            continue
        if (not isinstance(reference, dict) or set(reference) != {"item_index", "fields"}
                or type(reference["item_index"]) is not int or not 0 <= reference["item_index"] < len(prior)
                or not isinstance(row.get("protected_fields"), dict)):
            raise ValueError("冻结只读字段引用格式无效")
        item = prior[reference["item_index"]]
        if (not isinstance(item, dict) or item.get("item_id") != row.get("item_id")
                or row.get("registration_batch_id") != fingerprint(decoded["owner_fragment_ids"])[:24]
                or row.get("id") != fingerprint({"body": decoded["body_hash"], "owner_ids": decoded["owner_fragment_ids"],
                                               "local_id": row.get("item_id")})[:24]):
            raise ValueError("冻结只读字段引用跨条目或父项")
        values = _context_previous_fields(decoded, item, reference["fields"])
        if values.keys() & row["protected_fields"].keys():
            raise ValueError("冻结字段引用与显式字段重复")
        row["protected_fields"].update(values)
    decoded.pop("registration_context_format")
    decoded.pop("registration_context_notice", None)
    return decoded


def encode_registration_context(payload):
    """Share exact duplicated context only; initial C messages stay unchanged."""
    if "registration_context_format" in payload:
        decode_registration_context(payload)
        return deepcopy(payload)
    previous = payload.get("previous_registration")
    if not isinstance(previous, dict) or not (previous.get("items") or previous.get("platform_feedback")):
        return deepcopy(payload)
    baseline, _ = registration_reuse_base(payload.get("previous_registration"), payload["body_hash"], payload["owner_fragment_ids"])
    prior = (baseline or {}).get("items")
    if not isinstance(prior, list) or not prior:
        return deepcopy(payload)
    body = payload["readonly_report"]
    parts = payload["readonly_report_fragments"]
    cursor, gaps = 0, []
    for part in parts:
        if body[part["start"]:part["end"]] != part["text"]:
            raise ValueError("C正文段落与完整原文不一致")
        gaps.append(body[cursor:part["start"]])
        cursor = part["end"]
    gaps.append(body[cursor:])
    rows = []
    for row in payload["readonly_registered_index"]:
        matches = [i for i, item in enumerate(prior) if isinstance(item, dict)
            and item.get("item_id") == row["item_id"]
            and all(key in item and item[key] == row.get(key) for key in ("original", "target", "fragment_ids"))]
        if (set(row) in (_INDEX_FIELDS, _INDEX_FIELDS | _INDEX_ROLE_FIELDS) and len(matches) == 1
                and row["registration_batch_id"] == fingerprint(payload["owner_fragment_ids"])[:24]):
            rows.append({key: deepcopy(row[key]) for key in ("id", "item_id", "registration_batch_id", "importance", "business_role") if key in row} |
                        {"previous_registration_item_index": matches[0]})
        else:
            rows.append(deepcopy(row))
    encoded = {"registration_context_format": REGISTRATION_CONTEXT_FORMAT,
        "registration_context_notice": "完整正文逐段原文在readonly_report_fragments，readonly_report仅以原间隔gaps引用这些完整段落，未删正文。登记索引若有previous_registration_item_index，按从0开始的位置读取本次模板基线items对应条目的original、target、fragment_ids，其余字段在索引本条；基线位置见传输说明，未接受草稿引用不代表登记合格，不含B结论。",
        **deepcopy(payload)}
    encoded["readonly_report"] = {"format": "fragment-layout-v1", "gaps": gaps}
    encoded["readonly_registered_index"] = rows
    shared = False
    for row in encoded.get("readonly_frozen_registration", {}).get("items", []):
        matches = [(i, item) for i, item in enumerate(prior) if isinstance(item, dict)
                   and item.get("item_id") == row.get("item_id")]
        if len(matches) != 1 or not isinstance(row.get("protected_fields"), dict):
            continue
        index, item = matches[0]
        fields = []
        for key, value in row["protected_fields"].items():
            if key in item and key in _CONTEXT_PROTECTED_FIELDS and _context_previous_fields(encoded, item, [key])[key] == value:
                fields.append(key)
        if fields:
            row["protected_fields_from_previous"] = {"item_index": index, "fields": fields}
            for key in fields:
                row["protected_fields"].pop(key)
            shared = True
    if shared:
        encoded["registration_context_notice"] += "冻结只读条目若有protected_fields_from_previous，按item_index读取同一模板基线条目中fields列出的字段，和本条显式protected_fields合起来才是全部冻结原值；required_source_refs中的整题别名按source_index完整展开并按编号去重排序，不选择子集，不改变必要来源。原冻结引用hash及可补范围保持不变。"
    if decode_registration_context(encoded) != payload:
        raise ValueError("C完整正文或登记索引无损还原失败")
    dump = lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return encoded if len(dump(encoded)) < len(dump(payload)) else deepcopy(payload)

REGISTRATION_FORMAT = '''
重要等级按业务作用判断，不只看摘要是否改变：直接影响业务核心判断、主次、关键归因、群体比较或行动方向的判断标core。为一项行动方向提供直接事实前提的实质判断，也属于该范围；建议动作本身仍不另核验，不能因动作免查就把其关键事实前提降为普通。普通正文中的事实或案例若不成立会动摇上述判断，登记为核心必要支撑并保留真实依赖。修正或移除细节不改变主要业务判断及行动方向，才可标supplementary；作用暂不能确认则undetermined并必查。
同主题、同玩家、同一小节、位于核心段落附近，均不单独构成升为core的理由；一般背景用报告内部关联，不能把全部案例都称必要支撑。填写business_role时自查：若已说明该判断直接决定保留、改变或选择某个业务方向，不能又仅以“不改变摘要结论”为由标supplementary。先判断实际作用，不按来源赞同与否定级，不为通过检查删掉依赖或重要事实；本说明不新增C真假判断或程序关键词升级。
作者对研究价值、讨论结构或建议意义的框定（如“这些分歧本身就是设计取舍的关键”），没有新增可核对事实、玩家归属或数量断言时，不单独建立核验条目，即使位于核心结论章节。底层“玩家在哪些方向有分歧”等事实、引用及必要限定仍照常登记并说明作用；不能借研究框定名义免掉新增事实前提。段内其余实质判断照常关联coverage，说明仅剩研究框定不另核验；不让B裁决“研究是否关键”。
先看该句实际断言的内容，再决定是否建条目。inference用于对玩家反馈、既有体验或现状作出的研究解释；不能因作者用了“因此”“需要”或“推论”，就把未来设计动作及效果预估也建成核验目标。按以下对照处理：
1. “有人已在另一标签找到装备，另有人没找到，说明默认层级和提示不足”含现状事实和研究解释，照常登记；“因此不少问题可以通过信息层级和引导解决，未必需要新增功能”是对方案动作及预期效果的判断，不另登记。前面的功能存在、谁未找到等事实仍保留。
2. “有玩家认为像混沌乱斗，并期待新机制”是玩家事实，照常登记；“后续差异化需要依靠混沌乱斗中没有的卡牌效果和局内事件”是行动方向，不单独让B裁定该方案是否必要或有效。
3. “R24嫌简略描述仍太详细，R3嫌具体数值不足”是不同玩家的事实和必要条件，照常登记；“这提示简略与详细需要真正分层，而不是简单删减”是设计建议，不另建inference条目。
4. “图标分类与重抽机制”这类组织标题不因后文有事实就新增一条“已获认可、应保留”的判断。“问题一／问题二”是导航编号，不能改写成“首要问题”再登记；后文实际的图标、重抽、读卡困难仍照常登记。原句若实质声称“最集中”“被描述最多”等研究主次，仍按原意登记，不能借标题免掉比较。
5. “R3希望给更多选卡时间”是玩家真实诉求及归属，照常登记；作者“建议给更多时间以减少干扰”才是动作及预期效果。建议中若另有已发生事实、数量、机制声明或核心必要限定，仍逐项登记，不能整段免查。
混合段落用实际事实或研究判断的连续原句建条目，保留对象、条件、位置及完整只读上下文；coverage关联这些实质条目，并说明纯建议或组织措辞不另核验。纯标题或动作段用no_claim并说明原因。范围判断不替B证明观点，不删除真实必要依赖，也不降低应查事实的重要等级。
required_source_refs、context_requests.source_refs及report_internal_links.source_refs允许使用source_reference_groups列明的整题引用，如"@question/9"，精确表示该题冻结目录中的全部完整原答；可以与单条来源编号混用。确实需要整题全部原答时应使用此短引用，避免反复列出同一整题数十或上百个编号；只需某些玩家或子集时仍逐条列编号，不能为缩短输出扩大必要材料范围。程序只按冻结目录无损展开，不补选材料、不推断筛选条件、不判断支持结论；整题引用也不表示C已读到原答。报告内部关联展开后仍只是C指定的关联，不冒充A实际用据。正文原引用original_citations不得使用整题短引用；玩家归属及其他字段仍按原规则登记。
每条材料范围由该条实际核验对象决定，普通补充同样须配齐必要材料，不能用重要等级代替材料范围：
- “某玩家提出某个观点”核对的是该玩家的归属和原意；只需按该条真实需要指定该玩家相关完整原答，不因出现玩家编号就扩成全群体比较。
- “这个观点是个别/罕见的”“较普遍/最受认可”等若登记为群体代表性、分布或主次判断，核验对象已不只是被举例的某玩家。comparison_targets写明原句指定的比较母体与相关维度，required_source_refs配齐该母体内的相关完整原答及必要背景；不能只挂被举例玩家，却声明代表性判断所需背景齐备。母体确为整题作答者时可用已有@question短引用；有明确分组或筛选条件时保留该范围，不能擅自扩大为全题所有人。
- “部分/一些玩家提到”若只是存在性概括，没有稀少、普遍或排名主张，不改成过半、唯一或精确人数，不一概要求全群体统计材料。纯研究价值框定及建议仍按原免查边界处理。
上述只登记检查对象、必要范围与完整材料，不让C判断观点是否真的个别、普遍或成立；真假、合理解释及措辞歧义交B独立判断。发现来源已在本次完整材料中，直接准确关联，不重复申请，不因判断不确定卡住C，也不请A证明代表性。交B后的固定任务不得回流扩源。
材料若标记source_unit_format=rows-and-full-records-v1：source_units中的数组按source_unit_columns逐列读取，question_ref对应source_unit_question_contexts中的完整原题；对象记录直接读取。原答original、玩家、来源编号、题型、物理行列完整保留，不能将数组列混淆或将题目引用当原答。此表示不改变登记范围、重要等级及材料完整标准。
JSON={"registration_contract":"registration-only-v1","coverage":[{"fragment_id":"F0001","disposition":"registered|no_claim","item_ids":["C1"],"reason":""}],
"items":[{"item_id":"C1","original":"连续原句","fragment_ids":["F0001"],"target":"明确判断目标",
"kind":"fact|inference|comparison|quantity","importance":"core|supplementary|undetermined","business_role":"业务作用",
"supports_core_ids":[],"original_citations":[{"raw_citation":"正文引用原貌","source_refs":[]}],
"report_internal_links":[{"fragment_ids":[],"source_refs":[],"relationship":"报告内部关联"}],
"required_source_refs":[],"required_checks":["source","meaning"],"context_complete":true,
"required_context_fragment_ids":[],"comparison_targets":[],"gaps":[],"quantity":null,
"verification_notes":[{"field":"interpretation|comparison_basis|wording|attribution","detail":"原句尚未明说、交B核验的具体事项"}],
"scope_clarification_checks":[{"field":"未知口径字段","accepted":true,"reason":"按固定原句核实的理由"}]}],
"context_requests":{"source_refs":[],"question_keys":[],"fragment_ids":[]}}。
原句位置必须唯一：同一original在所选fragment_ids内出现多次时，须额外填写original_span={"start":正文中的起点,"end":终点,"offset_unit":"unicode_codepoints"}，起点从完整readonly_report的0开始，终点不含，按Unicode码点计数而非UTF-16单元。只能指定其中一处，程序逐字核对原句及段落范围；不得靠同时绑定多处消除歧义。唯一原句可省略此字段；也可保留必要连续上下文使original本身唯一。不能确定位置时如实保留登记缺口，不猜第一处，不改正文。既有冻结沿用引用仍原样保留。
新增登记编号必须区分批次：首次新增的item_id使用本次registration_batch_id加冒号和局部编号，例如把本次输入中registration_batch_id的实际值与“:C1”拼接，不得把字段名本身当作前缀；不能在每批重新使用裸C1、C2而与readonly_registered_index中的历史编号重名。JSON结构中的C1只是示意，实际新增编号须带本批前缀。coverage.item_ids及本批条目之间的supports_core_ids使用完全相同的完整编号；跨批必要关联只使用本次已交付readonly_registered_index中能唯一对应的原item_id，不为历史条目重新编号，不猜测同名对象。补登记时已有固定item_id及其关联继续保留原值，不能给旧编号补前缀或改名；冻结沿用引用仍只原样携带规定的三个字段。发现已有编号冲突时保留冲突和真实必要依赖供平台处理，不通过删除关联、漏条目或改写旧登记绕过。
supports_core_ids只登记正文中核心判断不可缺少的业务/论证依赖，填写对应核心条目的item_id；
attribution备注只记录待核对的玩家归属或多玩家集合概括事项，原句和指定原答仍完整保留；它不是C作出的支持、不支持或风险结论，B按指定材料独立判断。
readonly_registered_index中的importance和business_role来自已接受的C登记，用于核对跨批重复观点的原等级和业务作用，不包含B判断，也不证明观点正确。先核对是否同语义、同对象、同条件，再按实际作用登记或关联；不得仅凭文字相似自动沿用等级。值为null表示原登记信息未知，不能默认普通补充；作用暂不能确认仍按undetermined必查。旧登记与已冻结B任务不因这份只读简表被修改。
它不是材料能否证实原句的判断，不能按材料是否赞同结论删依赖或降等级。一般背景/主题相关用report_internal_links登记，不填为必要依赖。
supports_core_ids非空时importance必须是core；暂无法准确判断时为undetermined并必查，不能填supplementary。
核心结论范围的实质判断也不能填supplementary。提交前自查这些约束；真实必要依赖必须保留，不能为通过检查删关联、漏条目、删来源或降低重要等级。
C只登记业务作用、正文依赖与重要等级，不裁定报告正确性、材料支持/不支持或风险，不输出verdict/risk。
先按登记范围区分新增事实/研究判断与纯建议，再对需要登记的内容确定重要等级；“影响行动方向”不是把建议动作、排期及预期效果反过来变成事实核验目标的理由。重要等级按业务作用，不按章节、建议的排期先后、案例/归纳形式或材料能否证明来分：会改变主要业务判断、群体比较、优先级、因果解释或行动方向的实质判断为core；其事实、案例或限定若出错会削弱该判断，也为core。删去或纠正后不改变上述判断的补充才为supplementary；作用暂不能确定用undetermined并必查。正文“排序理由”中的事实与研究判断同样适用；第五优先级不等于普通补充。承接已登记核心判断不构成降级理由；若只是同义重复，按原条件和等级复用并保留当前原句位置，而非另造低等级版本。
同一条目合并多个事实、案例或限定时，先逐部分核对上述业务作用，不能用整段“背景”“个案”的标签统一降为supplementary，也不能按多数部分的等级掩盖其中的核心必要部分。不同部分承担不同作用且可用各自连续原句准确定位时，分别登记等级，并保留完整只读上下文、原位置、必要限定和各自材料；不能为拆分删掉条件、反例或真实依赖。无法分开而不割裂原意时，保留完整条目，按其中核心必要部分登记core，作用尚不确定则undetermined，并在business_role说明具体是哪一部分承担该作用。仅主题相近、属于一般背景且不承担必要支撑的部分不自动升级；不得为统一等级把全部背景都当核心。该步骤只说明报告中的作用，不判断材料是否支持、结论真假或风险。必要支撑的目标尚未登记时，可用report_internal_links的准确正文片段关联，不编造supports_core_ids，也不因暂时没有编号降级。
同主题不等于同业务作用：一般期待的分类汇总，修正后不改变主要业务判断，且具体核心判断及必要案例另行完整登记时，该汇总允许supplementary；不能仅因汇总中的“短、快”等主题也出现在核心结论就强制核心。反之，汇总本身承担核心群体比较、主次、关键归因或必要限定时，仍按其实际作用登记core/undetermined，不因已有案例或“汇总”形式降级；普通汇总仍照常交B核验，不是no_claim。
缺口={"gap_id":"G1","kind":"registration_missing|core_source_unclear|scope_unclear","detail":"具体缺哪项登记或材料","fields":[],"blocks":"all|quantity"}。
gaps只记录实际登记/材料缺失，不记录观点是否正确、依据是否支持、意译是否忠实或最高级是否成立。
verification_notes只描述尚未明说的解释、措辞或比较依据，不给支持/不支持和风险结论；这些事项交B判断，不阻断交付，不触发C反复补登记或请A。
例如“部分玩家明确表达共存”已有完整相关原答时，将“部分”的表述和意译交B核对，不因它不在量词表补造总体比例。
“最受认可”等未明确按人数或比例排序的主次表述，允许作为研究者的质性主次归纳登记；保留完整相关反馈、正文比较对象和必要反例，按原意交B判断其主次是否合理，不能因未统计严格第一而留材料缺口或补造quantity任务。原句明确声称“提及人数最多”“占比最高”“超过一半”等数量关系，或“唯一”等排他关系时，仍按其实际对象、范围和声明登记，不能借质性归纳弱化。C不先裁定主次是否成立。
blocks=quantity仅用于确有quantity任务且缺明确数量参数的scope_unclear；它只挡数量检查，材料齐备的独立原意检查仍可交B。
必要原答/正文背景尚未交付、来源未定位等用blocks=all，并具体指出缺什么；不能把真实缺口改成备注以求通过。
scope_unclear的fields仅列尚未知的question_keys、population、group、comparison_targets或predicate。
quantity如有={"question_keys":[],"mode":"subjective|objective","count_method":"semantic|selection|nonempty",
"population":"all|answered","group":null,"predicate":"明确提及条件","exact_values":[],
"reported_count":null,"reported_denominator":null,"reported_percent":null,"scope_text":"多数","comparison_targets":[],
"operation":"count|mean|comparison|rank","metric":"mean","reported_value":null,"precision_digits":2,
"reported_order":[],"relation":"ascending|descending|equal"}。
同一句或表格行包含多个类别各自的人数、比例时，逐个独立数量声明分别登记，不能只算第一类便把整行标为已核验。每项original取该类别声明的连续原文，保留类别、人数、比例、单位与条件；类别定义或分母在周围时，通过required_context_fragment_ids和完整原答带齐背景，不为拆分丢失条件、剩余类别或引用。各项quantity的exact_values/group、reported_count、reported_percent及reported_denominator必须对应同一个类别和同一群体；比例的precision_digits按该项原句显示的小数位登记，不省略，也不套用示例精度。不得将多个类别的exact_values合并求并集，却拿并集人数与某个单类别人数或比例比较；只有原句确实声称这些类别的合计时才按合计登记。数值碰巧相同也不能让一个类别的计算代替另一个类别的检查；同一类别同时给人数和比例可在同一项登记。拆分只明确核验对象，不判断数字真假，不修改正文或沿用项。
客观人数和比例由平台Python按每条quantity执行，一条quantity只计算其中登记的一个口径。verification_notes不是额外计数任务；写“多类别交B逐类核对”不能代替逐类quantity登记，B不会替未登记的其余类别生成计数。每个正文明确声称数量的类别都须单独给出相应reported_count和/或reported_percent，不能只列多类别exact_values而把这两字段均留空，也不能以一个类别的参数覆盖整张表。仅确有未知参数时保留具体缺口，不把已披露的各类数字放进备注而省略登记。
group只能为null或{"question_key":"筛选条件的客观题key","values":["已确认选项"]}；被计数回答题放question_keys，筛选题放group，不把两者混放。
nonempty统计任一所列被计数题非空的玩家并集；predicate是登记说明，不执行自然语言AND、排除或额外筛选。
精确人数/比例的scope_text留空；“3年以上”“神话不朽”等条件放predicate/exact_values或group，不当量词。
quantity.scope_text仅可为个别、少数、过半、多数、大多数、绝大多数、几乎所有、所有、全部；明确数量任务缺参数时保留scope_unclear，不猜阈值。此列表不限制普通原意条目的正文措辞，不把“部分”“不少”未入表等同于材料缺失。
先区分本句要核对的数量断言与用于限定群体的上下文数字：纯quantity计数须有正文实际声称的人数、比例或上述已确认量词，不能仅填写reported_denominator便当作核验了态度表述。已有群体的“有几位给了正面评价”等表述，没有明确人数、比例或既定量词时，保留其原句、群体、完整原答及必要背景，按原意交B；“几位”的程度和“正面”的解释写verification_notes，不因这些解释未明说留scope_unclear。上下文若另有明确人数，独立登记或关联其已登记数量，不把它填成本句声称的人数。确有明确数量但缺题目、群体或必要材料时仍具体申请，不借此免查、不猜参数、不删真实缺口。
总/有效样本单独用quantity={"basis":"statistics_metadata","metadata_source_ref":"metadata/statistics/sample",
"metadata_counts":[{"field":"total_samples|valid_samples","reported_count":109}]}，required_source_refs须登记同一metadata来源；不借某题人数或玩家数代替。
statistics_metadata字段给出冻结头中明确的总/有效值及定位；available=false时保留具体缺口，不能编造字段或默认值。
“仅由/全部来自某群体作答”等排他限制除数量外另登记独立fact/inference原意条目；quantity.scope_restriction_item_ids关联其item_id。
独立限制的original取正文中排他限定的连续原文，人数归数量项；target不能把整个含人数句缩成限制以漏掉人数检查。
独立限制须指定被计数题及筛选题的完整原答，未读到时正常申请context_requests并留具体gaps；组内人数核对不代表排他限制通过。
precision_digits必须按原句实际显示的小数位登记，不放宽容差。均值与排名明确题目及客观群体；
个人归因中的“主要原因”不自动变成群体频次。纯quantity只走相应数量检查；解释性判断另登记原意。
承接上文单个案例的代表性限定（如“这是个别观点”），没有明说样本/群体频次、人数或比例时，不仅凭“个别”二字新增人数统计，也不在target中擅自补入“在样本中只有少数人”等总体口径。按原句实际对象登记该限定及完整案例背景，解释未明说处用verification_notes交B；C不先裁定限定是否成立。正文明确声称“样本中只有个别玩家”“78人中只有1人”或其他群体频次、人数、比例时，仍按真实数量目标登记，不借案例限定免查，也不删除必要材料或硬校验。
原引用即使ID不存在也按原貌保留，不换成别的来源。未读到必要材料先context_requests或具体gaps。
original_citations登记正文实际出现的玩家/题目引用、归属或引语，不是“C认为这句话可由哪些原答支持”。作者的归纳句或普通观点句没有明示玩家/题目归属时，不把整句当raw_citation、再把C找到的原答冒充正文原引用；这些来源放report_internal_links和required_source_refs。例如“归纳来看，偏好理由主要有三类”及其分类列表本身不是九位玩家的显式原引用；底层原答仍须完整关联，归纳是否成立交B。实际案例中“该玩家”“一位/另一位”等由给定上下文明示归属时，仍保留原引用及对应归属背景，不要求每句重写玩家编号；真实原引用错误也不能改成内部关联来隐藏。
同一主负责范围的纠正沿用既有item_id；不同条件、不同引用的独立检查使用不同item_id。
readonly_registered_index只用于理解已登记关联、避免跨范围重复；它不含B判断，也不能替代原回答。
readonly_report和readonly_report_fragments提供同一份完整固定正文及全部段落编号，可用于理解跨段背景；owner_fragment_ids只限定本次新增登记的主负责范围，不限定可阅读的正文。requested_context_fragment_ids列明本次请求已定位的正文段落，不代表新增主负责范围，也不是玩家原答。
前言中的标准语种和中文意译阅读说明（如“原始回答以英文和印尼文为主”“文中的玩家案例与引语均为中文意译，不是逐字翻译”）用no_claim说明，不另开指向全文全部引语或经历的核验任务。正文中的实际观点、案例和引语仍照常登记来源、原意及必要限定；阅读说明不能免掉误译、错人或数字转述错误。“问卷含英文、印尼文两个版本”“开放题均有作答”“总样本109份”等新增数据事实仍须登记，不能随前言一并免查。
另有可核对的已执行事实声明（如“全部译文均经专业译员复核”）时，仍登记其实际声明和作用；若目标确实指向报告内容全体，required_context_fragment_ids须覆盖所指全部正文及必要背景。只列声明所在段、或仅因C已读全文，不能使B取得这些材料。C不判断声明真假，缺实际必要材料时如实申请，不将一般观点无差别扩大到全篇。
报告内部比较与target忠实性：target只表述原句实际声明的对象、归属、范围和条件；不得把C自行挑选的例子或局部章节写成原句没有限定的穷尽比较范围。原句涉及“主要问题”“这些理由”“同一原因”等跨段对应关系时，required_context_fragment_ids须交齐理解两侧实际比较范围所必需的完整正文，包含已知会限定或改变对应关系的段落；不能因局部段落看似足够、其他段落已登记或已有source_refs，就省略必要正文。也不为省事无差别交付全文。仅登记对象及必要背景，关系是否合理交B，不替B先判对应成立或不成立。
逐条交B的材料边界：每个B任务只使用本条指定的required_source_refs、原引用绑定来源及指定正文背景，不继承C看到的全部素材，也不继承其他登记条目的材料。supports_core_ids只表达必要依赖，不传递原答；即使两条任务在同一批送B，也不能借用另一条未指定给本条的来源。
跨段观点的登记边界：总起句（如“理由主要有三类：”）与紧接的列举、解释若共同说明同一个判断，可保留完整连续原文、将相关段号一起列入fragment_ids；若分别登记，总起句必须在required_context_fragment_ids指定它所指的列举、解释，分项也须指定理解其对象、条件及范围所必需的总起句。只有一般主题相关才只记report_internal_links，该关联不会自动把正文交给B。不能因为另一条已登记、C已读过或把缺少的内容写在target/verification_notes里，就省略本条必要的完整正文；也不无差别追加相邻段或全文。仅补齐原文和背景，不判断分类是否充分、对应关系是否成立，不把这些解释问题留为阻断缺口。
纯章节导航（如“这一点在第九节会再次出现”“详见下一节”）只保留正文位置及report_internal_links关联，不新增证明两节“呼应”的核验目标，不为这句导航单独要求第九节原答。原句可与前面的实质判断连续保留，但target只登记该实质判断，不把导航改写成新增跨题结论。被指向章节中的玩家偏好、时长比较及结论仍分别完整登记；“两组因此相反”“前后变化说明原因”等实质比较、因果或研究解释不能借导航免查，所需原答、正反例及完整正文仍须明确指定。
逐条登记所需材料：若判断涉及某评分/条件群体及其原因，本条须明确指定确认相关玩家群体归属的客观题原答，以及核对本条原因所需的同一玩家完整回答和相关背景、反例。总括与分项分别按各自判断范围指定必要来源，不能假定另一条已指定便足够，也不把所有材料无差别加入每条。
若本条把其他题的体验反馈概括为某评分的“扣分原因/评分原因”，先按题目原文定位直接询问“为什么给这个评分”的题目；对本条所用相关玩家，同时指定已取得的该题完整原答。该原答即使只谈正面评价、另一原因或没有重复本条主题，也属于B核对评分归因的必要背景，不能只挑选与本条主题同向的反馈。C只登记这些来源，不判断其他反馈是否真是扣分原因；尚无直接表述或存在多个可能原因，交B判断，不以因果未证实留材料缺口。这个要求只针对上述评分归因目标，不要求每个普通主题条目携带评分原因题或全部题目。
verification_notes中写“冻结材料中已有”“见另一条”不等于向本条B交付了原答；确属本条必要的材料须列入required_source_refs，正文背景列入required_context_fragment_ids。未读到时请求具体材料，不删除必要来源求通过；这不要求C先判断观点成立，也不把语义不确定改为材料缺口。
无新增实质判断的主范围可no_claim并写简短原因；不以no_claim规避难核验判断。
忠实转述已确认研究背景、目标或问卷所问主题，没有新增实质判断时用no_claim；不能因一句话含有“问卷收集了什么”就额外制造玩家观点任务。新增样本事实、研究解释、玩家行为及题目定义的实质比较仍须登记。
产品建议的动作及预期效果不新增核验目标；建议中的新增事实前提仍须登记，已有事实前提关联复用并保留该处位置、对象和条件，不重复制造同一核验目标。不能仅因位于建议或背景章节就免查：混合段落中的玩家事实、数量、研究判断及核心必要限定仍按原范围和业务作用登记，不以免查掩盖材料缺失或难核验判断。
建议语境中未声称经过研发确认的实施成本、难度和推进顺序（如“改动成本相对可控”“完全分榜实现难度较大，需要评估”“相对不依赖底层算法改动，可以较早推进”），按作者方案估计处理，不另建工程成本或可行性核验目标，不为此要求C/A寻找工程依据，也不让B裁定方案工程可行性。同段玩家诉求、现状、机制及其他新增事实前提仍照常登记；不能将作者估计冒称已获研发确认。若明确声称“研发已确认只需两周”“已评估成本为某金额”等已确认事实，仍须按原句登记其实际业务作用和必要依据，未取得必要材料时保留真实缺口，不能借方案估计免查。
“属于中长期内容规划，宜在交互和平衡稳定后推进”等方案排期归类及推进顺序，未声称已知工程工期或已实施结果时属于建议，不另查排期正确性。拟验证某风险或未来效果的建议也不反向声明“该问题已被多人证实”；若含玩家事实前提，仅按正文实际写出的归属、条件和可能性登记或关联复用。
确需核验题目内容、选项或定义时，只指定已交付的question_definition来源ref（metadata/question/题目key），放入required_source_refs；只在备注写题号不构成交付。该来源完整保留冻结题目定义，不是玩家原回答，不能证明玩家观点、实际作答、群体态度或人数；这些判断仍须指定必要完整原答。不要为题目事实随意搭配某位玩家的回答，也不因材料反驳原句而改登记。
statistics_metadata来源是冻结统计说明，可用其ref关联已有统计事实；不是玩家回答，不能代替玩家经历或计入玩家人数。

补充登记操作边界（与原说明共同适用）：
一、先按完整报告和研究目标判断限定的实际业务作用，确定importance，再填写supports_core_ids。样本、时间、观察环境、意愿与行为之别、否定和反例等限定，若已明确是全篇核心判断不可缺少的前提，就登记core，即使位于背景、支撑其他主负责范围，或对应核心条目ID尚未生成。只有必要业务作用本身暂无法准确判断时，才登记undetermined并具体说明。缺少可关联ID、必要材料尚未读到、材料是否证实原句尚未核验或待补范围口径，分别保留相应关联或材料/范围缺口，不因此把必要作用已明确的core改成undetermined或supplementary。supports_core_ids只填能准确对应的真实条目ID，没有对应ID时不虚构；也不把所有背景升为核心。只登记业务作用和必要依赖，C不判断材料是否证实报告，不作正确性或风险裁定。
二、target优先沿用固定原句，不要求逐字相等。补足指代或作语境一致的转述时，保留对象、否定、条件、范围、可能性、适用性和行为性质，不以词面差异制造退回门槛；原意忠实性由B结合正文核对。不能凭材料支持方向改写原句或调整目标以求通过；解释或措辞未明确处写verification_notes，真实缺失的登记/材料才写gaps。
历史实际用据未知不等于必要材料缺失。已明确相关范围并送齐完整原答、背景和反例时，按指定材料交B，保留来源性质，不冒称已确认A历史用据；真实范围或材料仍缺时具体列出，不能仅凭全量送达或context_complete=true宣称完整。
冻结登记沿用边界：readonly_frozen_registration只列当前登记父项实际已固定的条目，protected_fields内各值须原样沿用；未列入的其他父项或未固定项不据此锁定。scope_completion_allowed为真时，quantity及背景/缺口仍只按既有规则补齐，不因本清单扩大或缩小可改范围。不得为润色改变已固定target，也不因新送达一般相关背景就把它追加为必要来源。若确实发现新的必要依赖或原意与已固定字段冲突，须如实保留该提议及具体gap供平台拒收，不能删除真实依赖、漏条目、缩小原句或隐瞒冲突迎合锁定；这些只读字段不包含B判断，不能改写旧B任务。
已完全冻结条目提供reuse_reference时，在items中原样返回该三字段引用，coverage仍关联其item_id；平台读取原登记，不必重写原句、来源或备注。该引用不能携带其他字段，也不能用于仍有范围待补的条目。若发现真实必要依赖或原意冲突，仍按上一条完整提出冲突，不得用引用隐瞒；未冻结条目及待补范围照常完整登记。

逐条必要背景关联：本条包含需要不同原答关联的多个行为、现象、时序或条件时，按原句可分别定位的内容部分，在现有report_internal_links中登记短材料关联：relationship写“对应原句『该部分原文』；材料涉及的对象/条件或待B解释之处”，fragment_ids填本条有关段号，source_refs填这一部分所需完整原答编号。相同材料覆盖的部分可合并；只写关联位置，不抄原答全文、不写支持论证。整题/群体范围仍用完整范围材料，不逐玩家重复映射；单一判断不为凑格式新增关联。
填写每部分关联时，核对已经交付的同一玩家其他相关原答；不能用一条谈相近主题的回答代替本句另一个具体行为、现象或限定所需的回答。把这些现成且必要的完整原答同样列入本条required_source_refs，不能只保留一个引用单元，再以verification_notes或“另一条已登记”代替背景交付。上述关联字段不是新的支持/不支持字段，也不是正文原引用或A历史用据。未明说处仍交B解释，C不判断该转述正确与否；原答已齐但解释不确定时，保留关联与不同措辞交B，不以缺少明确支持制造材料缺口。不同原答中的相同、不同及相反表述都保留，不能挑支持原句的内容、抹去差异或改写原句求通过；也不无差别加入全卷无关回答。只有必要原答尚未送达时才申请context_requests；已送达时直接登记，不新增C语义裁定门槛。不得为缩短映射删去真实必要材料。
'''


_REUSABLE_REGISTRATION_FIELDS = (
    "item_id", "original", "original_span", "fragment_ids", "target", "kind", "importance", "business_role",
    "supports_core_ids", "original_citations", "report_internal_links", "required_source_refs",
    "required_checks", "context_complete", "required_context_fragment_ids", "comparison_targets",
    "gaps", "quantity", "verification_notes", "scope_clarification_checks", "registration_contract",
    "locations", "source_records", "body_hash", "id", "a_supplements",
)


def _reusable_registration(item, report, owner_ids):
    """Only immutable C data is reused; B results and mutable execution state never enter C."""
    body_hash = fingerprint(report)
    if (not item.get("frozen_at") or item.get("pending_scope")
            or item.get("registration_batch_id") != fingerprint(owner_ids)[:24]
            or item.get("body_hash") != body_hash
            or not item.get("item_id")
            or item.get("id") != fingerprint({"body": body_hash, "owner_ids": owner_ids,
                                              "local_id": item["item_id"]})[:24]):
        raise ValueError("沿用引用必须对应本正文、本父项的完整冻结登记")
    record = {key: deepcopy(item[key]) for key in _REUSABLE_REGISTRATION_FIELDS if key in item}
    record["registration_revision"] = 1
    return record


def frozen_registration_reference(item, report, owner_ids):
    record = _reusable_registration(item, report, owner_ids)
    return {"item_id": item["item_id"], "reuse_frozen_registration": True,
            "frozen_registration_hash": fingerprint(record)}
SUPPLEMENT_FORMAT = '''
JSON={"supplement_id":"请求ID","disclosure_status":"provided|unavailable",
"source_refs":[],"relationship":"各来源对应原句哪部分及性质","unavailable_reason":"",
"known_scope":原样返回请求中的known_scope,
"scope_clarifications":[{"field":"明确列出的未知字段","value":"澄清值","original_anchor":"原句原文片段","explanation":"为何属于原句范围"}]}。
只可澄清unknown_scope_fields列明的未知字段，不得覆盖已知值。C须按原句独立核实澄清后才能准入。
不得返回正文、改写原句、替换原引用、核验结论或风险。
'''
_FORBIDDEN_C = {"verdict", "risk", "report_correct", "supported", "historical_usage_verified"}
_RUNTIME_C_FIELDS = {"frozen_at", "frozen_task_ids", "state", "result", "results", "local_results", "scope_result", "pending_scope"}
_SCOPE_FIELDS = {"question_keys", "population", "group", "comparison_targets", "predicate"}


def blocking_gaps(item, check="all"):
    """Use explicit new-contract check ownership; never classify Chinese prose."""
    gaps = item.get("gaps", [])
    if check != "meaning":
        return list(gaps)
    if item.get("registration_contract") != REGISTRATION_CONTRACT:
        # Preserve historical accepted registration semantics, not a migration.
        return [gap for gap in gaps if gap.get("kind") != "scope_unclear"]
    return [gap for gap in gaps if gap.get("blocks", "all") != "quantity"]


def can_split_meaning(item):
    return bool(item.get("quantity")) and item["kind"] != "quantity" and not blocking_gaps(item, "meaning")


def _unknown(value):
    return value is None or value == "" or value == []


def fragments(report):
    """Lossless paragraph index; offsets always refer to the saved raw Markdown."""
    rows, offset = [], 0
    for number, part in enumerate(re.split(r"(\n\s*\n)", report)):
        if part.strip():
            rows.append({"id": "F" + str(len(rows) + 1).zfill(4), "start": offset,
                         "end": offset + len(part), "text": part})
        offset += len(part)
    return rows


def _reject_judgment(value):
    if isinstance(value, dict):
        if _FORBIDDEN_C.intersection(value):
            raise ValueError("C不得输出报告正确性、支持结论或风险")
        for child in value.values():
            _reject_judgment(child)
    elif isinstance(value, list):
        for child in value:
            _reject_judgment(child)


def _core_fragments(report):
    active_level, selected = None, set()
    for block in fragments(report):
        heading = re.match(r"^\s*(#{1,6})\s+(.+)", block["text"])
        if heading:
            level, title = len(heading.group(1)), heading.group(2)
            if active_level is not None and level <= active_level:
                active_level = None
            if re.search(r"核心结论|总体判断|主要结论", title):
                active_level = level
        if active_level is not None:
            selected.add(block["id"])
    return selected


def registration_sources(packet):
    """Expose frozen non-player evidence without changing the player packet."""
    sources = list(packet["source_units"])
    if any(unit["ref"] == STATISTICS_METADATA_REF for unit in sources):
        raise ValueError("冻结统计说明来源编号与原回答冲突")
    markdown = packet.get("statistics_markdown") or ""
    match = re.search(r"<metadata>(.*?)</metadata>", markdown, re.DOTALL)
    if match and match.group(1).strip():
        content = match.group(1)
        start = match.start(1) + len(content) - len(content.lstrip())
        end = match.start(1) + len(content.rstrip())
        sources.append({"ref": STATISTICS_METADATA_REF, "player": None, "question_key": None,
            "question": {"original": "冻结统计说明", "translation": "样本情况", "type": "statistics_metadata"},
            "original": markdown[start:end], "kind": "statistics_metadata", "source_row": None,
            "column_index": None, "frozen_locator": {"field": "statistics_markdown", "start": start,
                "end": end, "offset_unit": "unicode_codepoints", "document_hash": fingerprint(markdown)}})
    refs = {unit["ref"] for unit in sources}
    for question in packet["questions"]:
        ref = QUESTION_DEFINITION_PREFIX + question["key"]
        if ref in refs:
            raise ValueError("冻结题目定义来源编号重复或与原回答冲突")
        refs.add(ref)
        sources.append({"ref": ref, "player": None, "question_key": question["key"],
            "question": {"original": question.get("title", ""), "type": "question_definition"},
            "original": json.dumps(question, ensure_ascii=False, indent=2),
            "kind": "question_definition", "source_row": None, "column_index": None,
            "frozen_locator": {"field": "questions", "question_key": question["key"],
                               "document_hash": fingerprint(question)}})
    return sources


def statistics_metadata(packet):
    """Decode only the unambiguous controlled sample header, never infer counts."""
    markdown = packet.get("statistics_markdown") or ""
    matches = list(re.finditer(r"<metadata>(.*?)</metadata>", markdown, re.DOTALL))
    unavailable = {"available": False, "source_ref": STATISTICS_METADATA_REF}
    if len(matches) != 1:
        return {**unavailable, "reason": "冻结统计样本头缺失或不唯一，不能默认样本量"}
    match = matches[0]
    if markdown[:match.start()].strip("\ufeff \t\r\n"):
        return {**unavailable, "reason": "样本说明不在受控冻结头，不能猜测统计来源"}
    counts = re.fullmatch(r"\s*总样本\s*:\s*(0|[1-9]\d*)\s*,\s*有效样本\s*:\s*(0|[1-9]\d*)"
                         r"(?:\s*,\s*全空被排除\s*:\s*(0|[1-9]\d*)\s*条)?\s*", match.group(1))
    if not counts:
        return {**unavailable, "reason": "冻结统计样本头格式不支持或字段重复，不能猜字段"}
    total, valid = int(counts.group(1)), int(counts.group(2))
    if valid > total or (counts.group(3) is not None and total - valid != int(counts.group(3))):
        return {**unavailable, "reason": "冻结统计总样本、有效样本与排除数冲突"}
    unit = next(unit for unit in registration_sources(packet) if unit["ref"] == STATISTICS_METADATA_REF)
    fields = {}
    for index, name in enumerate(("total_samples", "valid_samples"), 1):
        start, end = counts.span(index)
        fields[name] = {"value": int(counts.group(index)), "frozen_locator": {
            "field": "statistics_markdown", "start": match.start(1) + start, "end": match.start(1) + end,
            "offset_unit": "unicode_codepoints", "document_hash": fingerprint(markdown)}}
    return {"available": True, "source_ref": STATISTICS_METADATA_REF, "fields": fields,
            "source_hash": fingerprint(unit["original"]), "frozen_locator": deepcopy(unit["frozen_locator"])}


def _validate_quantity(quantity, packet, *, unresolved_fields=(), protocol_contract=None):
    for field in ("question_keys", "comparison_targets", "reported_order", "scope_restriction_item_ids"):
        if field in quantity and (not isinstance(quantity[field], list) or any(not isinstance(key, str) for key in quantity[field])):
            raise ValueError("数量任务的范围与比较对象必须为字符串数组")
    basis = quantity.get("basis")
    if basis == "statistics_metadata":
        if any(key not in {"basis", "metadata_source_ref", "metadata_counts"} and not _unknown(value)
               for key, value in quantity.items()):
            raise ValueError("样本metadata数量不能混用题目、分组或其他计数口径")
        if quantity.get("metadata_source_ref") != STATISTICS_METADATA_REF:
            raise ValueError("样本metadata数量必须指定固定统计来源")
        rows = quantity.get("metadata_counts")
        if (not isinstance(rows, list) or not rows or any(not isinstance(row, dict) or set(row) != {"field", "reported_count"}
                or row.get("field") not in {"total_samples", "valid_samples"}
                or type(row.get("reported_count")) is not int or row["reported_count"] < 0 for row in rows)
                or len({row["field"] for row in rows}) != len(rows)):
            raise ValueError("样本metadata数量须逐个明确total_samples/valid_samples及非负整数，不能重复或猜字段")
        metadata = statistics_metadata(packet)
        if not metadata["available"]:
            raise ValueError(metadata["reason"])
        return
    if basis is not None:
        raise ValueError("数量basis未知，不能自动替换计数口径")
    questions = {question["key"]: question for question in packet["questions"] if question.get("selected")}
    keys = quantity.get("question_keys") or []
    if (not keys and "question_keys" not in unresolved_fields) or set(keys) - questions.keys():
        raise ValueError("数量缺明确被计数题目；未知范围须保留question_keys口径缺口")
    if quantity.get("population") not in {"all", "answered"} and "population" not in unresolved_fields:
        raise ValueError("数量缺明确群体或分母；未知时须保留population口径缺口")
    if quantity.get("mode") not in {"subjective", "objective"}:
        raise ValueError("数量须明确主观提及或客观计算类型")
    group = quantity.get("group")
    if group is not None and (not isinstance(group, dict) or set(group) != {"question_key", "values"}
            or not isinstance(group.get("question_key"), str) or not group["question_key"]
            or not isinstance(group.get("values"), list) or not group["values"]
            or any(isinstance(value, bool) or not isinstance(value, (str, int, float)) for value in group["values"])):
        raise ValueError("数量group须为null或含明确question_key/values的分组字典，不能填条件文字")
    if group is not None:
        question = questions.get(group["question_key"])
        if not question or question["type"] not in {"single_choice", "scale", "multi_choice", "matrix_single", "matrix_scale", "matrix_multi"}:
            raise ValueError("数量分组须指向明确的已选客观筛选题")
        from app.services.report_audit_results import _selection_values
        _selection_values(group["values"], question)
    scope = quantity.get("scope_text", "")
    if not isinstance(scope, str):
        raise ValueError("数量scope_text须为量词字符串，精确数量留空")
    if scope:
        from app.services.report_audit_results import _range_match, range_rule
        if _range_match(scope, 1, 1, **({"target_protocol": "postwrite-target-v1.3", "protocol_contract": protocol_contract} if range_rule(protocol_contract) else {})) is None:
            if not classification_rule(protocol_contract):
                raise ValueError("数量scope_text只能填已确认量词；条件标签应登记predicate/exact_values或group")
            quantity["range_rule_state"] = "rule_not_covered"


def _uncovered_selection_quantity_literals(original, quantity):
    """Check disclosed numeric anchors, not category semantics or correctness."""
    if (quantity.get("basis") == "statistics_metadata" or quantity.get("mode") != "objective"
            or quantity.get("operation", "count") != "count" or quantity.get("count_method") != "selection"):
        return []
    available = set()
    for field in ("reported_count", "reported_denominator", "reported_percent"):
        value = quantity.get(field)
        if value is not None:
            try:
                number = Decimal(str(value))
            except InvalidOperation as exc:
                raise ValueError("客观数量声明参数须为明确数值") from exc
            available.add(("percent" if field == "reported_percent" else "count", number))
    missing = []
    for match in re.finditer(r"(?<![A-Za-z0-9.第])(\d+(?:\.\d+)?)\s*(%|％|人|份|名玩家|位)", original):
        if re.search(r"第\s*$", original[:match.start()]):
            continue
        key = ("percent" if match[2] in ("%", "％") else "count", Decimal(match[1]))
        if key not in available:
            missing.append({"original_anchor": match[0], "start": match.start(), "end": match.end()})
    return missing


def _validate_scope_restrictions(items, packet):
    by_id = {item["item_id"]: item for item in items}
    for item in items:
        quantity = item.get("quantity") or {}
        linked = quantity.get("scope_restriction_item_ids", [])
        # This is a literal form guard, not a semantic detector for every restriction.
        exclusive = re.search(r"(?:仅由|只由|全部来自)[^。！？\n]*?(?:作答|回答|填写)", item["original"])
        if quantity and exclusive and not linked:
            raise ValueError("明确排他作答限定须另登记独立原意条目，组内人数不能替代")
        if len(linked) != len(set(linked)):
            raise ValueError("独立范围限制条目编号不能重复")
        if not linked:
            continue
        keys = set(quantity.get("question_keys") or [])
        if quantity.get("group"):
            keys.add(quantity["group"]["question_key"])
        required = {unit["ref"] for unit in packet["source_units"] if unit["question_key"] in keys}
        for key in linked:
            restriction = by_id.get(key)
            if (not restriction or key == item["item_id"] or restriction["kind"] == "quantity"
                    or "meaning" not in restriction.get("required_checks", [])):
                raise ValueError("排他限定须关联同批独立非数量原意条目，不能自指或借人数任务代替")
            if (not required or required - set(restriction["required_source_refs"])) and not restriction["gaps"]:
                raise ValueError("独立排他限制缺被计数题及筛选题完整原答；未读到时须申请材料并保留具体缺口")


def _literal_source_candidates(report, owned, source, registered, batch_id):
    """Find literal names for unread C work, never infer source support."""
    matches, refs = [], set()
    for item in registered:
        original = item.get("original")
        if (batch_id is None or item.get("registration_batch_id") != batch_id or item.get("frozen_at")
                or item.get("body_hash") != fingerprint(report) or not isinstance(original, str) or not original
                or not any(original in block["text"] for block in owned)
                or not any(gap.get("kind") == "core_source_unclear" for gap in item.get("gaps", []))):
            continue
        names = dict.fromkeys(re.findall(r"(?<![A-Za-z0-9_])[A-Z][a-z]+(?:[ -][A-Z][a-z]+)*(?![A-Za-z0-9_])", original))
        for name in names:
            if len(name) < 4:
                continue
            pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", re.IGNORECASE)
            found = [unit["ref"] for unit in source if unit.get("player") is not None
                     and isinstance(unit.get("original"), str) and pattern.search(unit["original"])]
            if found:
                refs.update(found)
                matches.append({"item_id": item["item_id"], "literal": name, "source_refs": found})
    return matches, refs


def registration_source_groups(packet):
    """Exact frozen raw-answer groups, never filtered or inferred subsets."""
    groups = {}
    for unit in registration_sources(packet):
        if unit.get("kind") in {"open_text", "objective_selection"}:
            groups.setdefault("@question/" + unit["question_key"], []).append(unit["ref"])
    return groups


def expand_registration_source_groups(value, packet):
    """Expand only C's explicit whole-question selections before validation."""
    expanded = deepcopy(value)
    groups = registration_source_groups(packet)
    def expand(refs):
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise ValueError("C登记来源必须是字符串数组")
        result = []
        for ref in refs:
            if ref.startswith("@question/"):
                if ref not in groups:
                    raise ValueError("C使用了冻结目录外的整题来源引用")
                result.extend(groups[ref])
            else:
                result.append(ref)
        return result
    for item in expanded["items"]:
        if "required_source_refs" in item:
            item["required_source_refs"] = expand(item["required_source_refs"])
        # A whole-question association is C's explicit selection too. Preserve
        # its provenance; never expand or manufacture an original citation.
        links = item.get("report_internal_links")
        if isinstance(links, list):
            for link in links:
                if isinstance(link, dict) and "source_refs" in link:
                    link["source_refs"] = expand(link["source_refs"])
    requested = expanded.get("context_requests")
    if isinstance(requested, dict) and "source_refs" in requested:
        requested["source_refs"] = expand(requested["source_refs"])
    return expanded


def registration_payload(report, owner_ids, packet, *, previous=None, requested=None, registered_index=None, registration_batch_id=None,
                         delivery_source_refs=(), target_protocol=TARGET_PROTOCOL, protocol_contract=None,
                         body_manifest=None, correction_targets=None):
    from app.services.report_postwrite_inputs import target_protocol_options
    options = target_protocol_options(target_protocol, protocol_contract)
    if uses_item_acceptance(protocol_contract):
        if not isinstance(body_manifest, dict) or body_manifest.get("body_hash") != fingerprint(report):
            raise ValueError("逐条接收必须使用持久保存的固定正文块清单")
        blocks = deepcopy(body_manifest["blocks"])
    else:
        blocks = fragments(report)
    owned = [block for block in blocks if block["id"] in owner_ids]
    if len(owned) != len(set(owner_ids)):
        raise ValueError("未知登记主范围")
    body_hash = fingerprint(report)
    if registration_batch_id is not None and registration_batch_id != fingerprint(owner_ids)[:24]:
        raise ValueError("登记父项与当前主负责范围身份不一致")
    text = "\n".join(block["text"] for block in owned)
    rows = set()
    for match in re.finditer(r"(?<![A-Za-z0-9])R(\d+)(?!\d)|q\d+/r(\d+)(?!\d)", text):
        rows.add(int(match.group(1) or match.group(2)))
    requested = requested or {}
    refs = set(requested.get("source_refs") or [])
    keys = set(requested.get("question_keys") or [])
    requested_fragments = requested.get("fragment_ids", [])
    if (not isinstance(requested_fragments, list)
            or any(not isinstance(key, str) for key in requested_fragments)
            or set(requested_fragments) - {block["id"] for block in blocks}):
        raise ValueError("C请求了未知或格式不正确的正文段落")
    source = registration_sources(packet)
    if (not isinstance(delivery_source_refs, (list, tuple))
            or any(not isinstance(ref, str) for ref in delivery_source_refs)
            or set(delivery_source_refs) - {unit["ref"] for unit in source}):
        raise ValueError("平台预送来源必须来自完整冻结素材目录")
    if refs - {unit["ref"] for unit in source} or keys - {q["key"] for q in packet["questions"]}:
        raise ValueError("C请求了冻结素材外的材料")
    registered_index = list(registered_index or [])
    matches, literal_refs = _literal_source_candidates(report, owned, source, registered_index, registration_batch_id)
    base_refs = {unit["ref"] for unit in source if unit.get("kind") in {"statistics_metadata", "question_definition"}
                 or unit.get("source_row") in rows or unit["ref"] in refs or unit["question_key"] in keys}
    base_refs.update(delivery_source_refs)
    additional_refs = literal_refs - base_refs
    units = [deepcopy(unit) for unit in source if unit["ref"] in base_refs | additional_refs]
    frozen = []
    if registration_batch_id is not None:
        for item in registered_index:
            if item.get("registration_batch_id") != registration_batch_id or not item.get("frozen_at"):
                continue
            local_id = item.get("item_id")
            identity_owners = item.get("registration_identity_owner_ids", owner_ids) if uses_item_acceptance(protocol_contract) else owner_ids
            if (item.get("body_hash") != body_hash or not isinstance(local_id, str) or not local_id
                    or item.get("id") != fingerprint({"body": body_hash, "owner_ids": identity_owners, "local_id": local_id})[:24]):
                raise ValueError("冻结登记条目身份与当前正文或父项不一致")
            fields = ["original", "target", "kind", "original_citations", "report_internal_links", "required_source_refs"]
            if "verification_notes" in item:
                fields.append("verification_notes")
            if item.get("registration_contract") == REGISTRATION_CONTRACT:
                fields.append("comparison_targets")
            if not item.get("pending_scope"):
                fields.append("quantity")
            frozen.append({"id": deepcopy(item.get("id")), "item_id": deepcopy(item.get("item_id")),
                "registration_batch_id": deepcopy(item.get("registration_batch_id")),
                "protected_fields": {key: deepcopy(item.get(key)) for key in fields},
                "scope_completion_allowed": bool(item.get("pending_scope")),
                "reuse_reference": (None if item.get("pending_scope") or uses_item_acceptance(protocol_contract) else
                                    frozen_registration_reference(item, report, owner_ids))})
    payload = {"protocol": target_protocol, "body_hash": fingerprint(report), "owner_fragment_ids": owner_ids,
            "owner_fragments": owned, "readonly_report": report, "research_task": packet.get("research_task"),
            "readonly_report_fragments": blocks,
            "report_context_notice": "完整固定正文及全部段落可读；owner_fragment_ids仅限定新增登记主负责范围，不限定背景阅读范围。正文段落不替代玩家原答。",
            "requested_context_fragment_ids": [block["id"] for block in blocks if block["id"] in requested_fragments],
            "questions": packet["questions"], "statistics": packet.get("statistics"),
            "statistics_metadata": statistics_metadata(packet),
            "source_index_fields": ["ref", "player", "question_key", "source_row"],
            "source_index": [[u.get(k) for k in ("ref", "player", "question_key", "source_row")] for u in source],
            "source_reference_groups": [{"reference": alias, "question_key": alias[len("@question/"):],
                "raw_source_count": len(refs), "scope": "冻结目录中此题全部完整原答；非筛选子集，非正确性或送达判断"}
                for alias, refs in registration_source_groups(packet).items()],
            "source_units": units, "previous_registration": previous,
            "readonly_registered_index": [{key: deepcopy(item.get(key)) for key in
                ("id", "item_id", "original", "fragment_ids", "target", "registration_batch_id", "importance", "business_role")}
                for item in registered_index],
            "readonly_frozen_registration": {
                "notice": "仅列本登记父项已固定的C登记字段；补登记须沿用protected_fields原值，不含B判断。scope_completion_allowed为真时，仅按既有规则补齐尚未固定的范围。",
                "items": frozen}}
    if additional_refs:
        payload["literal_source_candidates"] = {
            "notice": "平台按本条正文明确英文名称查找冻结原答，完整交付全部同词命中；仅是定位线索，不代表支持或作者实际用据。C阅读完整原答后登记必要材料，真假与风险仍由B独立判断。",
            "matches": matches, "additional_source_refs": sorted(additional_refs)}
    if options:
        payload["protocol_contract"] = deepcopy(protocol_contract)
    if uses_item_acceptance(protocol_contract):
        if body_manifest is None or body_manifest["body_hash"] != fingerprint(report):
            raise ValueError("逐条接收必须交付已持久保存的固定正文块清单")
        payload["fixed_body_manifest"] = deepcopy(body_manifest)
        payload["correction_targets"] = deepcopy(correction_targets or [])
        payload["item_acceptance_notice"] = "已接收条目只读，不重报、不修改。纠正轮次仅处理correction_targets中的位置；改item_id、拆批或重启不恢复额度。仍返回本轮涉及正文块的coverage；原句歧义须明确original_span。"
    baseline, status = registration_reuse_base(previous, payload["body_hash"], owner_ids)
    prior_items = (baseline or {}).get("items")
    if isinstance(prior_items, list) and prior_items and all(isinstance(row, dict) and isinstance(row.get("item_id"), str) for row in prior_items):
        frozen_ids = sorted(row["item_id"] for row in frozen)
        if any("original" in row and row["item_id"] not in frozen_ids for row in prior_items):
            payload["registration_reuse_template"] = {"format": "reuse-previous-v1", "frozen_item_ids": frozen_ids,
                "hash": registration_template_hash(report, owner_ids, packet, previous, frozen_ids, **options), **(status or {})}
    return payload


def registration_context_requests(value, report, packet):
    """Validate the C's explicit frozen-material request independently of its rows."""
    if not isinstance(value, dict):
        raise ValueError("C上下文请求必须来自登记对象")
    requested = value.get("context_requests") or {}
    if not isinstance(requested, dict):
        raise ValueError("C上下文请求必须是对象")
    expanded = expand_registration_source_groups({"items": [], "context_requests": requested}, packet)
    requested = expanded["context_requests"]
    available = {"source_refs": {unit["ref"] for unit in registration_sources(packet)},
        "fragment_ids": {block["id"] for block in fragments(report)},
        "question_keys": {question["key"] for question in packet["questions"]}}
    if set(requested) - set(available):
        raise ValueError("C请求了未知上下文类型")
    for field, refs in requested.items():
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs) or set(refs) - available[field]:
            raise ValueError("C请求了冻结范围外的上下文")
    return deepcopy(requested)


def uses_item_acceptance(protocol_contract):
    """Dispatch by the frozen immutable contract, not just the v1.3 name."""
    from app.services.report_postwrite_inputs import target_rule_contract, validate_rule_descriptor
    if protocol_contract is None:
        return False
    validate_rule_descriptor(protocol_contract)
    return target_rule_contract(protocol_contract["version"]).get("registration_acceptance") == "per-item-v1"


def registration_position(report, block, start, end, registration_type):
    """Canonical gap identity, independent of C IDs, batches and processes."""
    if (type(start) is not int or type(end) is not int or not block["start"] <= start < end <= block["end"]
            or not isinstance(registration_type, str) or not registration_type):
        raise ValueError("纠正位置必须属于固定正文块")
    position = {"start": start, "end": end, "registration_type": registration_type, "block_id": block["id"]}
    return {"key": fingerprint({"body_hash": fingerprint(report), **position}), **position,
            "offset_unit": "unicode_codepoints", "text": report[start:end]}


def classification_rule(protocol_contract, feature="numeric_classification"):
    from app.services.report_postwrite_inputs import target_rule_contract, validate_rule_descriptor
    if protocol_contract is None:
        return None
    validate_rule_descriptor(protocol_contract)
    rule = target_rule_contract(protocol_contract["version"])
    return rule if rule.get(feature) else None


_NUMERIC_LITERAL = r"[0-9０-９]+(?:[.．][0-9０-９]+)?[%％]?|[零〇一二两三四五六七八九十百千万亿]+"
_R_IDENTITY = r"(?<![A-Za-z0-9])R\d+(?!\d)"
_RESPONDENT_CATEGORIES = {"respondent_count", "respondent_percent", "denominator"}
_NUMERIC_CATEGORIES = _RESPONDENT_CATEGORIES | {"game_value", "proposed_change", "personal_report", "identity_number", "other"}


def _numeric_value(text):
    normalized = text.translate(str.maketrans("０１２３４５６７８９．％", "0123456789.%")).rstrip("%")
    if re.fullmatch(r"\d+(?:\.\d+)?", normalized):
        return Decimal(normalized)
    digits = dict(zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
    if normalized and all(c in digits for c in normalized):
        return Decimal("".join(str(digits[c]) for c in normalized))
    small = {"十": 10, "百": 100, "千": 1000}
    total, section, number = 0, 0, 0
    for char in normalized:
        if char in digits:
            number = digits[char]
        elif char in small:
            section += (number or 1) * small[char]; number = 0
        elif char in {"万", "亿"}:
            section += number; number = 0
            if char == "万":
                total += (section or 1) * 10000
            else:
                total = (total + section or 1) * 100000000
            section = 0
        else:
            raise ValueError("数字片段不属于已冻结字面语法")
    return Decimal(total + section + number)


def _longest_literals(text, words):
    pattern = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    return list(re.finditer(pattern, text)) if pattern else []


def classification_literals(report, protocol_contract):
    """Literal discovery only. Numeric position keys retain batch 3's spans."""
    rule = classification_rule(protocol_contract)
    if rule is None:
        return []
    result = []
    for block in fragments(report):
        text, base = block["text"], block["start"]
        excluded = _longest_literals(text, rule["numeric_exclusions"])
        identities = list(re.finditer(_R_IDENTITY, text))
        for match in re.finditer(_NUMERIC_LITERAL, text):
            if any(m.start() <= match.start() and m.end() >= match.end() for m in excluded):
                continue
            identity = next((m for m in identities if m.start() < match.start() and m.end() == match.end()), None)
            tail = text[match.end():]
            units = [(u, re.match(r"\s*" + re.escape(u), tail)) for u in rule["units"] if not u.startswith(("%", "％"))]
            if match.group().endswith(("%", "％")):
                units += [(u, re.match(r"\s*" + re.escape(u[1:]), tail)) for u in rule["units"] if u.startswith(("%", "％"))]
            units = [(u, m) for u, m in units if m]
            unit = max(units, key=lambda pair: len(pair[0])) if units else None
            if identity and unit and unit[0] == "玩家":
                unit = None
            position = registration_position(report, block, base + match.start(), base + match.end(), "numeric")
            position.update(identity_number=identity.group() if identity else None,
                automatic=bool(identity and unit is None), unit_hit=None if unit is None else {
                    "unit": unit[0], "start": base + match.start(), "end": base + match.end() + unit[1].end(),
                    "text": text[match.start():match.end() + unit[1].end()]})
            result.append(position)
        words = [w for w in rule["quantifiers"] if w != "X成"]
        pattern = "|".join([re.escape(w) for w in sorted(words, key=len, reverse=True)] + [r"(?:[0-9０-９]+|[零〇一二两三四五六七八九十百千万亿]+)成"])
        for match in re.finditer(pattern, text):
            result.append(registration_position(report, block, base + match.start(), base + match.end(), "quantifier"))
    return result


def _mention_position(row, report, item, expected, *, custom_quantifier=False, custom_type=None):
    if not isinstance(row, dict) or not isinstance(row.get("mention_id"), str) or not row["mention_id"]:
        raise ValueError("分类片段缺唯一mention_id")
    span = row.get("span")
    if (not isinstance(span, dict) or type(span.get("start")) is not int or type(span.get("end")) is not int
            or span.get("offset_unit") != "unicode_codepoints"):
        raise ValueError("分类位置须使用全局Unicode码点")
    start, end = span["start"], span["end"]
    if (not any(loc["start"] <= start < end <= loc["end"] for loc in item["locations"])
            or row.get("text") != report[start:end]):
        raise ValueError("分类片段与本条连续原文位置不一致")
    position = next((p for p in expected if (p["start"], p["end"]) == (start, end)), None)
    if position is None:
        if custom_quantifier or custom_type:
            block = next((b for b in fragments(report) if b["start"] <= start < end <= b["end"]), None)
            if block:
                return registration_position(report, block, start, end, custom_type or "quantifier")
        raise ValueError("分类位置不在本条字面清单中，不能用同值其他位置替代")
    return position


def quantity_registrations(items, *, batch_id=None):
    """Local C names are parent-scoped; cross-parent links use platform IDs."""
    aliases = {}
    for item in items:
        if not item.get("quantity"):
            continue
        names = [item["id"]]
        if item.get("registration_batch_id") in (None, batch_id):
            names.append(item["item_id"])
        for name in names:
            aliases.setdefault(name, {})[item["id"]] = item
    return {name: next(iter(matches.values())) for name, matches in aliases.items() if len(matches) == 1}


def mention_fields(protocol_contract):
    fields = [("numeric_mentions", "numeric"), ("quantifier_mentions", "quantifier")]
    if classification_rule(protocol_contract, "identity_registration"):
        fields.append(("identity_mentions", "identity"))
    if classification_rule(protocol_contract, "ranking_registration"):
        fields.append(("ranking_mentions", "ranking"))
    return fields


def identity_literals(report, protocol_contract):
    if not classification_rule(protocol_contract, "identity_registration"):
        return []
    pattern = r"(?<![A-Za-z0-9])(?:R\d+|#\d+|玩家\d+|编号\d+|P\d{5,})(?!\d)"
    return [registration_position(report, block, block["start"]+m.start(), block["start"]+m.end(), "identity")
            for block in fragments(report) for m in re.finditer(pattern, block["text"])]


def validate_identities(item, report, packet, protocol_contract):
    """Record every source-row mismatch independently of C's relationship."""
    rows = item.get("identity_mentions")
    if not isinstance(rows, list):
        raise ValueError("identity_mentions须显式返回数组")
    expected = [p for p in identity_literals(report, protocol_contract)
                if any(loc["start"] <= p["start"] and p["end"] <= loc["end"] for loc in item["locations"])]
    source_map = {u["ref"]: u for u in packet["source_units"]}
    seen, ids, output, facts, issues = set(), set(), [], [], []
    used_ids = {r["mention_id"] for field in ("numeric_mentions", "quantifier_mentions") for r in item.get(field, [])}
    for row in rows:
        position = _mention_position(row, report, item, expected, custom_type="identity")
        if position["key"] in seen or row["mention_id"] in ids | used_ids:
            raise ValueError("称谓位置或mention_id重复")
        seen.add(position["key"]); ids.add(row["mention_id"])
        text, system, declared = row["text"], row.get("identifier_system"), row.get("declared_identity")
        if re.fullmatch(_R_IDENTITY, text) and system in {"source_row", "R"}:
            if not isinstance(declared, str) or not re.fullmatch(r"R\d+", declared) or int(declared[1:]) != int(text[1:]):
                raise ValueError("声明身份与正文R编号不一致")
            report_row = int(text[1:])
            basis = "R数字等于冻结source_row；按整数比较"
        elif system == "platform_player" and text in packet["players"] and declared == text:
            mapped = {u["source_row"] for u in packet["source_units"] if u.get("player") == text}
            if len(mapped) != 1:
                raise ValueError("冻结平台身份缺少唯一来源行映射")
            report_row = next(iter(mapped)); basis = "冻结player逐字映射source_row"
        else:
            raise ValueError("自定义身份未声明既有冻结映射，保留归属缺口，不猜数字行号")
        relationship = row.get("relationship")
        if relationship not in {"attribution", "comparison", "background", "collective"}:
            raise ValueError("身份关系缺失或无效")
        refs = row.get("source_refs")
        if (not isinstance(refs, list) or not refs or any(not isinstance(ref, str) for ref in refs)
                or len(refs) != len(set(refs)) or set(refs) - source_map.keys()
                or set(refs) - set(item.get("required_source_refs", []))):
            raise ValueError("身份绑定须使用本条真实指定且可定位的原答ref")
        bindings = []
        for ref in refs:
            source = source_map[ref]
            source_row = source.get("source_row")
            if type(source_row) is not int:
                raise ValueError("来源缺冻结整数source_row，不能猜身份")
            equal = report_row == source_row
            binding = {"report_identity": text, "report_source_row": report_row, "source_ref": ref,
                "source_row": source_row, "source_player": source.get("player"), "identity_matches": equal,
                "relationship": relationship, "mapping_basis": basis, "span": deepcopy(row["span"]),
                "position_key": position["key"], "mention_id": row["mention_id"]}
            bindings.append(binding)
            if not equal:
                facts.append(deepcopy(binding))
                if relationship == "attribution":
                    issues.append({**deepcopy(binding), "kind": "source_identity",
                        "reason": f"本人归属编号不一致：正文{text}，指定来源{ref}属于来源行{source_row}；原意支持和风险另核"})
        output.append({**deepcopy(row), "position_key": position["key"], "registration_type": "identity",
                       "mapping_basis": basis, "report_source_row": report_row, "source_bindings": bindings})
    if any(p["key"] not in seen for p in expected):
        raise ValueError("正文称谓漏登记，不能只登记部分身份")
    return {"identity_mentions": output, "identity_mismatches": facts, "source_identity_issues": issues}


def ranking_literals(report, protocol_contract):
    rule = classification_rule(protocol_contract, "ranking_registration")
    if not rule:
        return []
    words = [word for group in rule["ranking"].values() for word in group]
    positions = []
    for block in fragments(report):
        text = block["text"]
        excluded = _longest_literals(text, rule["ranking_exclusions"])
        for match in _longest_literals(text, words):
            if any(m.start() <= match.start() and match.end() <= m.end() for m in excluded):
                continue
            positions.append(registration_position(report, block, block["start"]+match.start(), block["start"]+match.end(), "ranking"))
    return positions


def _ranking_population_definition(row):
    return {key: deepcopy(row.get(key)) for key in ("question_keys", "population", "mode", "group")}


def validate_rankings(item, report, packet, protocol_contract, *, prior_items=()):
    """Validate coverage and full frozen material, leaving semantic rank to B."""
    rows = item.get("ranking_mentions")
    if not isinstance(rows, list):
        raise ValueError("ranking_mentions须显式返回数组")
    expected = [p for p in ranking_literals(report, protocol_contract)
                if any(loc["start"] <= p["start"] and p["end"] <= loc["end"] for loc in item["locations"])]
    seen, ids, output = set(), set(), []
    used_ids = {r["mention_id"] for field in ("numeric_mentions", "quantifier_mentions", "identity_mentions") for r in item.get(field, [])}
    source_map = {u["ref"]: u for u in packet["source_units"]}
    definitions = {}
    for prior in prior_items:
        for mention in prior.get("ranking_mentions", []) if isinstance(prior.get("ranking_mentions"), list) else []:
            if not isinstance(mention, dict) or not mention.get("position_key") or mention.get("category") != "group_ranking":
                continue
            for population in mention.get("comparison_populations", []):
                definitions.setdefault(population["population_id"], _ranking_population_definition(population))
    def refs(value):
        if (not isinstance(value, list) or any(not isinstance(r, str) for r in value)
                or len(value) != len(set(value)) or set(value) - source_map.keys()
                or set(value) - set(item["required_source_refs"])):
            raise ValueError("主次材料须逐个指定本条冻结原答ref，不得借用其他任务材料")
        return set(value)
    for row in rows:
        position = _mention_position(row, report, item, expected)
        if position["key"] in seen or row["mention_id"] in ids | used_ids:
            raise ValueError("主次命中位置或mention_id重复")
        seen.add(position["key"]); ids.add(row["mention_id"])
        if row.get("category") not in {"group_ranking", "non_group_usage"}:
            raise ValueError("主次命中缺唯一合法分类")
        if not isinstance(row.get("reason"), str) or not row["reason"].strip():
            raise ValueError("主次分类须说明原因并交B复核")
        designated = refs(row.get("source_refs"))
        normalized = deepcopy(row)
        if row["category"] == "group_ranking":
            targets, compared = row.get("comparison_targets"), row.get("comparison_set")
            for values in (targets, compared):
                if (not isinstance(values, list) or len(values) < 2 or any(not isinstance(v, str) or not v.strip() for v in values)
                        or len(values) != len(set(values))):
                    raise ValueError("群体主次缺明确比较对象或比较集合，不能只交支持案例")
            if set(targets) - set(compared):
                raise ValueError("比较对象不在已登记比较集合内")
            populations = row.get("comparison_populations")
            if (not isinstance(populations, list) or any(not isinstance(p, dict) for p in populations)
                    or len(populations) != len(compared) or {p.get("target") for p in populations} != set(compared)):
                raise ValueError("比较集合的每个对象均须有完整群体及必要题目")
            checked_populations = []
            from app.services.report_audit_results import quantity_scope
            for population in populations:
                identifier = population.get("population_id")
                if not isinstance(identifier, str) or not identifier.strip():
                    raise ValueError("比较群体缺固定population_id")
                definition = _ranking_population_definition(population)
                keys = definition["question_keys"]
                if (not isinstance(keys, list) or any(not isinstance(k, str) for k in keys)
                        or len(keys) != len(set(keys)) or "group" not in population):
                    raise ValueError("比较群体须明确题目及筛选定义，不猜分母")
                if identifier in definitions and definitions[identifier] != definition:
                    raise ValueError("不同题目或群体不得共用同一population_id及分母")
                definitions[identifier] = definition
                players, _ = quantity_scope(definition, packet)
                material_keys = set(keys)
                if definition.get("group"):
                    material_keys.add(definition["group"]["question_key"])
                needed = {u["ref"] for u in packet["source_units"] if u["player"] in players and u["question_key"] in material_keys}
                provided = refs(population.get("source_refs"))
                if not needed or provided != needed or needed - designated:
                    raise ValueError("群体主次缺完整相关群体/必要题目材料，几条支持案例不能替代")
                checked_populations.append({**deepcopy(population), "players": players,
                    "source_refs": sorted(needed), "population_size": len(players)})
            normalized["comparison_populations"] = checked_populations
        quote = row.get("quote")
        quote_ranges = [m for m in re.finditer(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"\n]*"', report)
                        if m.start() <= position["start"] and position["end"] <= m.end()]
        quoted = bool(quote_ranges)
        if quote is None and quoted and any(r.get("relationship") == "attribution" for r in item.get("identity_mentions", [])):
            raise ValueError("带本人归属的引文主次须登记完整引文范围、来源及本人身份")
        if quote is not None:
            if not isinstance(quote, dict):
                raise ValueError("主次引文登记须为对象")
            span = quote.get("span", {})
            if not isinstance(span, dict):
                raise ValueError("主次引文span须为码点位置对象")
            start, end = span.get("start"), span.get("end")
            if (type(start) is not int or type(end) is not int or span.get("offset_unit") != "unicode_codepoints"
                    or not 0 <= start <= position["start"] < position["end"] <= end <= len(report)
                    or not quote.get("text") or quote["text"] != report[start:end]
                    or not any(loc["start"] <= start < end <= loc["end"] for loc in item["locations"])
                    or any(not start <= m.start() < m.end() <= end for m in quote_ranges)):
                raise ValueError("引文范围未准确包含主次命中或与固定原文不一致")
            speaker = next((r for r in item.get("identity_mentions", []) if r["mention_id"] == quote.get("speaker_identity_mention_id") and r["relationship"] == "attribution"), None)
            quote_refs = refs(quote.get("source_refs"))
            if not speaker or not quote_refs or quote_refs - set(speaker["source_refs"]) or quote_refs - designated:
                raise ValueError("单人引文缺真实来源或本人归属，不凭引号豁免")
        output.append({**normalized, "position_key": position["key"], "registration_type": "ranking"})
    if any(p["key"] not in seen for p in expected):
        raise ValueError("主次命中漏分类，不能凭引号或玩家认为豁免")
    return {"ranking_mentions": output}


def validate_classifications(item, report, protocol_contract, quantities, *, fields=("numeric_mentions", "quantifier_mentions")):
    """Prove literal coverage and explicit bindings, not semantic truth."""
    literals = [p for p in classification_literals(report, protocol_contract)
                if any(loc["start"] <= p["start"] and p["end"] <= loc["end"] for loc in item["locations"])]
    output = {}
    for field, kind in (("numeric_mentions", "numeric"), ("quantifier_mentions", "quantifier")):
        if field not in fields:
            output[field] = []
            continue
        rows = item.get(field)
        if not isinstance(rows, list):
            raise ValueError(field + "须为数组，空清单也须显式返回")
        expected = [p for p in literals if p["registration_type"] == kind]
        seen, identifiers, records = set(), set(), []
        for row in rows:
            position = _mention_position(row, report, item, expected, custom_quantifier=kind == "quantifier")
            if position["key"] in seen or row["mention_id"] in identifiers:
                raise ValueError("同一数字位置只能有一条分类，不能冒充两个类别")
            seen.add(position["key"]); identifiers.add(row["mention_id"])
            category = row.get("category") if kind == "numeric" else row.get("kind")
            if kind == "numeric" and category not in _NUMERIC_CATEGORIES:
                raise ValueError("未知数字分类")
            if kind == "quantifier" and (not isinstance(category, str) or not category.strip()):
                raise ValueError("量词缺类型")
            quantity_id = row.get("quantity_item_id")
            respondent = category in _RESPONDENT_CATEGORIES or kind == "quantifier"
            if respondent:
                quantity = quantities.get(quantity_id)
                if not quantity or not quantity.get("quantity"):
                    raise ValueError("受访者数字或量词须绑定实际存在的数量条目")
                if any(not isinstance(row.get(k), str) or not row[k].strip() for k in ("category_label", "population_id")):
                    raise ValueError("数量分类缺类别或群体身份")
                if any(row[k] != quantity.get(k) for k in ("category_label", "population_id")):
                    raise ValueError("数量绑定的类别或群体不一致，数值相同不能代替显式关联")
                if kind == "numeric":
                    roles = {"respondent_count": ("count", "reported_count"), "respondent_percent": ("percent", "reported_percent"), "denominator": ("denominator", "reported_denominator")}
                    role, value_field = roles[category]
                    reported = quantity["quantity"].get(value_field)
                    if reported is None and role == "count" and quantity["quantity"].get("basis") == "statistics_metadata":
                        counts = [r["reported_count"] for r in quantity["quantity"]["metadata_counts"] if r["field"] == row["category_label"]]
                        reported = counts[0] if len(counts) == 1 else None
                    if row.get("role") != role or reported is None:
                        raise ValueError("数字角色与绑定数量声明不一致")
                    try:
                        value = Decimal(str(reported))
                    except InvalidOperation as exc:
                        raise ValueError("数量声明声称值不是合法数字") from exc
                    if isinstance(reported, bool) or not value.is_finite() or _numeric_value(row["text"]) != value:
                        raise ValueError("数字片段与绑定声明声称值不一致")
            elif quantity_id is not None:
                raise ValueError("非受访者分类须明确quantity_item_id=null")
            if kind == "numeric":
                if not isinstance(row.get("role"), str) or not row["role"].strip():
                    raise ValueError("数字分类缺角色")
                if position.get("identity_number") and category != "identity_number":
                    raise ValueError("R编号由Python固定为identity_number，不由C改成人数")
                if category == "other" and (not isinstance(row.get("category_reason"), str) or not row["category_reason"].strip()):
                    raise ValueError("other分类必须说明原因并交B")
                if position.get("unit_hit") and category not in _RESPONDENT_CATEGORIES and (not isinstance(row.get("non_respondent_reason"), str) or not row["non_respondent_reason"].strip()):
                    raise ValueError("命中受访者单位的非受访者分类必须说明原因并交B")
            records.append({**deepcopy(row), "position_key": position["key"], "registration_type": kind,
                            "unit_hit": deepcopy(position.get("unit_hit")), "automatic": bool(position.get("automatic"))})
            if kind == "quantifier":
                rule = classification_rule(protocol_contract)
                records[-1]["range_rule_state"] = "registered" if row["text"] in set(rule["range_thresholds"]) | set(rule["range_aliases"]) else "rule_not_covered"
        missing = [p for p in expected if p["key"] not in seen and not p.get("automatic")]
        if missing:
            raise ValueError("字面片段漏分类：" + "、".join(f"{p['text']}@{p['start']}" for p in missing))
        for p in expected:
            if p.get("automatic") and p["key"] not in seen:
                records.append({"mention_id": "platform-" + p["key"][:16], "position_key": p["key"], "registration_type": kind,
                    "span": {"start": p["start"], "end": p["end"], "offset_unit": "unicode_codepoints"},
                    "text": p["text"], "category": "identity_number", "quantity_item_id": None,
                    "role": "identity", "automatic": True, "unit_hit": None})
        output[field] = records
    all_ids = [r["mention_id"] for records in output.values() for r in records]
    if len(all_ids) != len(set(all_ids)):
        raise ValueError("数字及量词mention_id必须跨字段唯一")
    return output


def registration_manifest(report, *, protocol_contract=None):
    """Persist before first dispatch. Numeric anchors locate wholly omitted work.

    These anchors only detect missing registrations; numeric categories and D1
    admission rules are not activated in batch 3.
    """
    blocks = fragments(report)
    positions = []
    for block in blocks:
        positions.append(registration_position(report, block, block["start"], block["end"], "coverage"))
        for match in re.finditer(r"[0-9０-９]+(?:[.．][0-9０-９]+)?[%％]?|[零〇一二两三四五六七八九十百千万亿]+", block["text"]):
            positions.append(registration_position(report, block, block["start"] + match.start(), block["start"] + match.end(), "numeric"))
    if classification_rule(protocol_contract):
        positions = [p for p in positions if p["registration_type"] != "numeric"] + classification_literals(report, protocol_contract)
        positions += identity_literals(report, protocol_contract)
        positions += ranking_literals(report, protocol_contract)
    return {"body_hash": fingerprint(report), "blocks": deepcopy(blocks), "positions": positions}


def candidate_positions(raw, report, blocks, owner_ids):
    """Invalid/ambiguous rows retain every possible original location (S2)."""
    selected = raw.get("fragment_ids") if isinstance(raw, dict) else None
    owned = [b for b in blocks if b["id"] in owner_ids and (not isinstance(selected, list) or b["id"] in selected)]
    original = raw.get("original") if isinstance(raw, dict) else None
    found = []
    if isinstance(original, str) and original:
        at = report.find(original)
        while at >= 0:
            end = at + len(original)
            span = raw.get("original_span")
            if not isinstance(span, dict) or (span.get("start"), span.get("end")) == (at, end):
                for block in owned:
                    lo, hi = max(at, block["start"]), min(end, block["end"])
                    if lo < hi:
                        found.append(registration_position(report, block, lo, hi, "item"))
            at = report.find(original, at + 1)
    # Malformed text/span cannot be assigned a made-up row ID. Its fixed block
    # remains the correction target until C supplies a real location.
    return found or [registration_position(report, b, b["start"], b["end"], "coverage") for b in owned]


def validate_registration_items(value, report, owner_ids, packet, *, delivered_refs, accepted_items=(),
                                correction_targets=(), accepted_coverage=(), exhausted_targets=(), body_manifest=None,
                                previous_registration=None, reuse_template=None, **options):
    """Use the existing full validator per candidate, retaining valid siblings.

    The synthetic single-row coverage is for validation only. Actual response
    coverage is independently checked below; it is never proof of completion.
    """
    blocks = deepcopy(body_manifest["blocks"]) if body_manifest is not None else fragments(report)
    d1 = classification_rule(options.get("protocol_contract"))
    errors, items, rejected, coverage, readonly_rejections = [], [], [], [], []
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        value = {"items": [], "coverage": []}
    accepted_by_local = {r["item_id"]: r for r in accepted_items if set(r["fragment_ids"]).intersection(owner_ids)}
    pending = list(correction_targets)
    wires = value["items"]
    context, receipt_error = None, None
    if any(isinstance(row, dict) and "reuse_previous_registration" in row for row in wires):
        try:
            context = _registration_reuse_context(report, owner_ids, packet, previous_registration, reuse_template, **options)
            _check_reuse_receipt(value, context)
        except (ValueError, TypeError, KeyError) as exc:
            receipt_error = str(exc)
    rows, transport_errors = [], {}
    for index, wire in enumerate(wires):
        raw = wire
        if isinstance(wire, dict) and "reuse_previous_registration" in wire:
            local = wire.get("item_id")
            # Authoritative accepted positions identify forbidden rewrites;
            # a malformed transport row must not expand to the whole block.
            trusted = accepted_by_local.get(local) if isinstance(local, str) else None
            if trusted is None and context is not None and isinstance(local, str):
                trusted = context["base"].get(local)
            try:
                if local in accepted_by_local:
                    raise ValueError("已接收条目不在本轮纠正对象内，不得重写或重验")
                if receipt_error:
                    raise ValueError(receipt_error)
                raw = _expand_reuse_row(wire, context)
            except (ValueError, TypeError, KeyError) as exc:
                raw = deepcopy(trusted) if trusted is not None else wire
                transport_errors[index] = str(exc)
        rows.append(raw)
    # The receipt hash was verified for refs, not a requirement on full siblings.
    # Accepted/rejected drafts use complete rows; the original wire stays in calls.
    value = {k: v for k, v in value.items() if k != "registration_template_hash"}
    value["items"] = rows
    local_ids = [r.get("item_id") for r in rows if isinstance(r, dict)]
    for index, raw in enumerate(rows):
        wire = wires[index]
        positions = candidate_positions(raw, report, blocks, owner_ids)
        unlocated_ref = (index in transport_errors and isinstance(raw, dict) and "reuse_previous_registration" in raw)
        if unlocated_ref:
            positions = pending or positions
        try:
            if index in transport_errors:
                raise ValueError(transport_errors[index])
            if not isinstance(raw, dict):
                raise ValueError("C登记条目必须是对象")
            if set(raw) & {"submitted_item_id", "registration_delivery_revision", "registration_identity_owner_ids"}:
                raise ValueError("C不得提供平台接收轮次或内部身份字段")
            if raw.get("item_id") in accepted_by_local:
                raise ValueError("已接收条目不在本轮纠正对象内，不得重写或重验")
            if local_ids.count(raw.get("item_id")) > 1:
                raise ValueError("C条目编号重复，仅拒收相关条目")
            if any(p["block_id"] == t["block_id"] and p["start"] < t["end"] and p["end"] > t["start"]
                   for p in positions for t in exhausted_targets):
                raise ValueError("该固定位置三次总额度已用尽，本轮不得继续纠正")
            # Corrections may repair a target, not introduce unrelated claims
            # or replace a previously accepted row using another C item ID.
            if pending and not any(p["block_id"] == t["block_id"] and p["start"] < t["end"] and p["end"] > t["start"]
                                   for p in positions for t in pending):
                raise ValueError("纠正条目不属于请求的失败位置")
            if any(p["start"] < loc["end"] and p["end"] > loc["start"]
                   for p in positions for old in accepted_items if not (d1 and old.get("classification_only")) for loc in old["locations"]):
                raise ValueError("纠正回执不得覆盖已接收条目，换编号也不允许")
            single = {**{k: deepcopy(v) for k, v in value.items() if k not in {"items", "coverage", "context_requests"}},
                      "context_requests": {}, "items": [deepcopy(raw)], "coverage": [
                {"fragment_id": block_id, "disposition": "registered", "item_ids": [raw.get("item_id")]} if block_id in raw.get("fragment_ids", [])
                else {"fragment_id": block_id, "disposition": "no_claim", "item_ids": [], "reason": "单条校验不处理此块"}
                for block_id in owner_ids]}
            checked = validate_registration(single, report, owner_ids, packet, delivered_refs=delivered_refs, **options)["items"][0]
            _validate_scope_restrictions([*accepted_items, *items, checked], packet)
            items.append(checked)
        except (ValueError, TypeError, KeyError) as exc:
            protected = not unlocated_ref and any(p["start"] < loc["end"] and p["end"] > loc["start"]
                            for p in positions for old in accepted_items if not (d1 and old.get("classification_only")) for loc in old["locations"])
            if protected:
                readonly_rejections.append({"candidate": deepcopy(wire), "reason": str(exc)})
                continue
            rejected.append(deepcopy(raw))
            if pending:
                positions = [t for t in pending if any(p["block_id"] == t["block_id"] and p["start"] < t["end"] and p["end"] > t["start"] for p in positions)] or pending
            errors.extend({**position, "reason": str(exc), "candidate_item_id": raw.get("item_id") if isinstance(raw, dict) else None}
                          for position in positions)
    if classification_rule(options.get("protocol_contract")):
        # Classify against independently valid quantity declarations, never a
        # fabricated same-number relation or an unvalidated rejected C row.
        quantities = quantity_registrations([*accepted_items, *items], batch_id=fingerprint(owner_ids)[:24])
        anchors = classification_literals(report, options["protocol_contract"])
        automatic = {(p["start"], p["end"]) for p in anchors if p.get("automatic")}
        counts = {}
        for candidate in items:
            collision_fields = ("numeric_mentions", "quantifier_mentions") + (("ranking_mentions",) if classification_rule(options["protocol_contract"], "ranking_registration") else ())
            for field in collision_fields:
                for record in candidate.get(field, []) if isinstance(candidate.get(field), list) else []:
                    span = record.get("span", {}) if isinstance(record, dict) else {}
                    if not isinstance(span, dict):
                        span = {}
                    start, end = span.get("start"), span.get("end")
                    if type(start) is int and type(end) is int and (start, end) not in automatic:
                        key = (field, start, end)
                        counts.setdefault(key, set()).add(candidate["item_id"])
        collisions = {local for owners in counts.values() if len(owners) > 1 for local in owners}
        changed = True
        while changed:
            changed = False
            processed_rankings = []
            for item in list(items):
                try:
                    if item["item_id"] in collisions:
                        raise ValueError("同一数字位置被多个条目重复分类，不能冒充多个类别")
                    item.update(validate_classifications(item, report, options["protocol_contract"], quantities))
                    if classification_rule(options["protocol_contract"], "identity_registration"):
                        item.update(validate_identities(item, report, packet, options["protocol_contract"]))
                    if classification_rule(options["protocol_contract"], "ranking_registration"):
                        item.update(validate_rankings(item, report, packet, options["protocol_contract"],
                            prior_items=[*accepted_items, *processed_rankings]))
                        processed_rankings.append(item)
                except (ValueError, TypeError) as exc:
                    items.remove(item)
                    quantities = {name: q for name, q in quantities.items() if q["id"] != item["id"]}
                    changed = True
                    raw = next(r for r in rows if r.get("item_id") == item["item_id"])
                    rejected.append(deepcopy(raw))
                    errors.extend({**p, "reason": str(exc), "candidate_item_id": item["item_id"]}
                                  for p in candidate_positions(raw, report, blocks, owner_ids))
                    for field, kind in mention_fields(options["protocol_contract"]):
                        for record in raw.get(field, []) if isinstance(raw.get(field), list) else []:
                            span = record.get("span", {}) if isinstance(record, dict) else {}
                            if not isinstance(span, dict):
                                span = {}
                            lo, hi = span.get("start"), span.get("end")
                            block = next((b for b in blocks if type(lo) is int and type(hi) is int and b["start"] <= lo < hi <= b["end"]), None)
                            if block and (lo, hi) not in automatic and record.get("text") == report[lo:hi]:
                                errors.append({**registration_position(report, block, lo, hi, kind), "reason": str(exc)})
        extra, extra_errors = coverage_classifications(value.get("coverage", []), report, blocks, owner_ids,
            packet, delivered_refs, [*accepted_items, *items], options["protocol_contract"], pending, exhausted_targets)
        items.extend(extra); errors.extend(extra_errors)
    # Coverage errors belong to their fixed block, not the whole response.
    response_coverage = value.get("coverage")
    response_coverage = response_coverage if isinstance(response_coverage, list) else []
    known = {r["item_id"]: r for r in [*accepted_items, *items] if set(r["fragment_ids"]).intersection(owner_ids)}
    for block in blocks:
        if block["id"] not in owner_ids:
            continue
        matches = [r for r in response_coverage if isinstance(r, dict) and r.get("fragment_id") == block["id"]]
        if block["id"] in accepted_coverage and pending and not any(t["block_id"] == block["id"] for t in pending):
            continue
        row = matches[0] if len(matches) == 1 else {}
        if not matches and block["id"] in accepted_coverage:
            continue  # Never require accepted sibling coverage to be resubmitted.
        ids = row.get("item_ids")
        valid = (row.get("disposition") == "no_claim" and not ids and isinstance(row.get("reason"), str) and bool(row["reason"].strip()))
        if row.get("disposition") == "registered" and isinstance(ids, list) and ids:
            # Failed sibling IDs do not invalidate accepted sibling coverage.
            valid = all(isinstance(i, str) and (i in local_ids or i in known) for i in ids)
            valid = valid and all(block["id"] in known[i]["fragment_ids"] for i in ids if i in known)
        if valid:
            coverage.append(deepcopy(row))
        else:
            errors.append({**registration_position(report, block, block["start"], block["end"], "coverage"),
                           "reason": "此固定正文块缺合法覆盖处置"})
    try:
        requested = registration_context_requests(value, report, packet)
    except ValueError as exc:
        requested = {"source_refs": [], "question_keys": [], "fragment_ids": []}
        errors.extend({**registration_position(report, b, b["start"], b["end"], "coverage"), "reason": str(exc)}
                      for b in blocks if b["id"] in owner_ids)
    return {"items": items, "coverage": coverage, "context_requests": requested,
            "item_errors": errors, "rejected_items": rejected, "readonly_rejections": readonly_rejections}


def coverage_classifications(rows, report, blocks, owner_ids, packet, delivered_refs, accepted, contract, pending, exhausted):
    """No-claim blocks may classify literals without inventing business claims.

    Each accepted classification has its own existing item/delivery container;
    the full containing sentence remains B context, never a fabricated claim.
    """
    items, errors = [], []
    known = {u["ref"] for u in registration_sources(packet)}
    quantities = quantity_registrations(accepted, batch_id=fingerprint(owner_ids)[:24])
    literals = classification_literals(report, contract) + identity_literals(report, contract) + ranking_literals(report, contract)
    existing = {r["position_key"] for i in accepted for field, _ in mention_fields(contract) for r in i.get(field, [])}
    for coverage in rows if isinstance(rows, list) else []:
        if not isinstance(coverage, dict) or coverage.get("fragment_id") not in owner_ids:
            continue
        block = next(b for b in blocks if b["id"] == coverage["fragment_id"])
        for field, kind in mention_fields(contract):
            entries = coverage.get(field, [])
            if not isinstance(entries, list):
                entries = [None]
            for row in entries:
                span = row.get("span", {}) if isinstance(row, dict) else {}
                if not isinstance(span, dict):
                    span = {}
                position = next((p for p in literals if p["block_id"] == block["id"] and p["registration_type"] == kind
                                 and (p["start"], p["end"]) == (span.get("start"), span.get("end"))), None)
                if position is None and kind in {"quantifier", "identity"} and type(span.get("start")) is int and type(span.get("end")) is int:
                    lo, hi = span["start"], span["end"]
                    if block["start"] <= lo < hi <= block["end"] and row.get("text") == report[lo:hi]:
                        position = registration_position(report, block, lo, hi, kind)
                try:
                    if position is None:
                        raise ValueError("覆盖记录中的数字分类位置不属于固定清单")
                    if position["key"] in existing:
                        raise ValueError("该位置已经接收，不得重复分类或覆盖")
                    if position["key"] in {p["key"] for p in exhausted}:
                        raise ValueError("分类位置的三次总额度已用尽")
                    if pending and not any(p["block_id"] == position["block_id"] and p["start"] < position["end"] and p["end"] > position["start"] for p in pending):
                        raise ValueError("分类位置不属于本轮纠正对象")
                    refs = coverage.get("required_source_refs", [])
                    if not isinstance(refs, list) or any(not isinstance(r, str) for r in refs) or set(refs) - known:
                        raise ValueError("分类必要材料必须属于冻结来源")
                    if set(refs) - set(delivered_refs):
                        raise ValueError("分类必要材料尚未送达C")
                    local = "classification-" + position["key"][:24]
                    item = {"item_id": local, "original": report[position["start"]:position["end"]],
                        "fragment_ids": [block["id"]], "locations": [{"start": position["start"], "end": position["end"],
                            "fragment_ids": [block["id"]], "offset_unit": "unicode_codepoints"}],
                        "target": "核对该片段在完整原句中的分类；不新增业务观点", "kind": "fact", "importance": "supplementary",
                        "business_role": "独立字面分类", "classification_only": True, "classification_sentence": block["text"],
                        "context_complete": True, "required_context_fragment_ids": [], "supports_core_ids": [],
                        "required_checks": ["meaning"], "required_source_refs": sorted(set(refs)), "source_records": [], "gaps": [],
                        "quantity": None, "body_hash": fingerprint(report), "registration_revision": 1, "a_supplements": [],
                        "registration_contract": REGISTRATION_CONTRACT, "numeric_mentions": [], "quantifier_mentions": []}
                    item[field] = [deepcopy(row)]
                    item.update(validate_classifications(item, report, contract, quantities, fields=(field,)))
                    if classification_rule(contract, "identity_registration"):
                        item.setdefault("identity_mentions", [])
                        item.update(validate_identities(item, report, packet, contract))
                    if classification_rule(contract, "ranking_registration"):
                        item.setdefault("ranking_mentions", [])
                        item.update(validate_rankings(item, report, packet, contract, prior_items=[*accepted, *items]))
                    item["id"] = fingerprint({"body": item["body_hash"], "owner_ids": owner_ids, "local_id": local})[:24]
                    items.append(item); existing.add(position["key"])
                except (ValueError, TypeError, KeyError) as exc:
                    if position and position["key"] in existing:
                        continue  # An accepted classification is immutable.
                    p = position or registration_position(report, block, block["start"], block["end"], "coverage")
                    errors.append({**p, "reason": str(exc)})
    return items, errors


def validate_registration(value, report, owner_ids, packet, *, delivered_refs, frozen_items=None,
                          previous_registration=None, reuse_template=None, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    from app.services.report_postwrite_inputs import target_protocol_options
    options = target_protocol_options(target_protocol, protocol_contract)
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        raise ValueError("C必须返回登记条目数组")
    if any(not isinstance(item, dict) for item in value["items"]):
        raise ValueError("C登记条目必须是对象")
    value = decode_registration_reuse(value, report, owner_ids, packet, previous=previous_registration, template=reuse_template, **options)
    _reject_judgment(value)
    contract = value.get("registration_contract")
    if contract is not None and contract != REGISTRATION_CONTRACT:
        raise ValueError("未知C登记职责协议，不自动升级旧登记")
    value = expand_registration_source_groups(value, packet)
    blocks = {block["id"]: block for block in fragments(report)}
    core_fragments = _core_fragments(report)
    sources = {unit["ref"]: unit for unit in registration_sources(packet)}
    items, ids = [], set()
    for raw in value.get("items", []):
        if set(raw) & _RUNTIME_C_FIELDS:
            raise ValueError("C不得提供平台执行状态、冻结状态或已核验结果")
        if classification_rule(protocol_contract) and set(raw) & {"classification_only", "classification_sentence"}:
            raise ValueError("C不能伪造平台独立分类条目")
        if classification_rule(protocol_contract, "identity_registration") and set(raw) & {"identity_mismatches", "source_identity_issues"}:
            raise ValueError("C不能伪造Python身份比对事实")
        item = deepcopy(raw)
        local_id = item.get("item_id")
        if not isinstance(local_id, str) or not local_id or local_id in ids:
            raise ValueError("C条目编号缺失或重复")
        ids.add(local_id)
        if "reuse_frozen_registration" in item or "frozen_registration_hash" in item:
            if (set(item) != {"item_id", "reuse_frozen_registration", "frozen_registration_hash"}
                    or item.get("reuse_frozen_registration") is not True):
                raise ValueError("冻结沿用引用只能原样携带三个字段，不能混入改写")
            matches = [old for old in (frozen_items or []) if old.get("item_id") == local_id
                       and old.get("registration_batch_id") == fingerprint(owner_ids)[:24]]
            if len(matches) != 1:
                raise ValueError("冻结沿用引用缺少唯一的本父项原登记")
            old = matches[0]
            item = _reusable_registration(old, report, owner_ids)
            if frozen_registration_reference(old, report, owner_ids) != raw:
                raise ValueError("冻结沿用引用校验值与原登记不一致")
            if (set(item.get("required_source_refs", [])) - sources.keys()
                    or not set(item.get("fragment_ids", [])).intersection(owner_ids)):
                raise ValueError("冻结沿用登记的原材料或正文范围不一致")
            items.append(item)
            continue
        original, target = item.get("original"), item.get("target")
        selected = item.get("fragment_ids") or []
        if (not isinstance(original, str) or not original or not isinstance(target, str) or not target
                or not isinstance(selected, list) or not selected or any(not isinstance(key, str) for key in selected)
                or set(selected) - blocks.keys()):
            raise ValueError("登记缺原句、目标或准确正文范围")
        if not set(selected).intersection(owner_ids):
            raise ValueError("C不得登记仅位于辅助范围的条目")
        locations, start = [], report.find(original)
        while start >= 0:
            end = start + len(original)
            overlaps = [block["id"] for block in blocks.values() if block["start"] < end and block["end"] > start]
            if overlaps and set(overlaps) <= set(selected):
                locations.append({"start": start, "end": end, "fragment_ids": overlaps, "offset_unit": "unicode_codepoints"})
            start = report.find(original, start + 1)
        if not locations:
            raise ValueError("登记原句不是指定范围中的连续原文")
        if "original_span" in item:
            span = item["original_span"]
            if (not isinstance(span, dict) or set(span) != {"start", "end", "offset_unit"}
                    or type(span["start"]) is not int or type(span["end"]) is not int
                    or span["offset_unit"] != "unicode_codepoints"):
                raise ValueError("登记原句位置须为完整Unicode码点范围")
            locations = [location for location in locations
                         if location["start"] == span["start"] and location["end"] == span["end"]]
            if not locations:
                raise ValueError("登记原句位置与连续原文或所选段落不一致")
        if len(locations) != 1:
            raise ValueError("登记原句在指定范围内重复，须声明所指的唯一位置original_span或保留唯一连续上下文")
        if (not isinstance(item.get("importance"), str) or item["importance"] not in {"core", "supplementary", "undetermined"}
                or not isinstance(item.get("business_role"), str) or not item["business_role"].strip()):
            raise ValueError("登记缺重要等级及业务作用")
        if not isinstance(item.get("kind"), str) or item["kind"] not in {"fact", "inference", "comparison", "quantity"}:
            raise ValueError("未知核验判断类型")
        if item.get("supports_core_ids") and item["importance"] == "supplementary":
            raise ValueError("核心必要支撑不能登记为普通补充")
        if set(selected).intersection(core_fragments) and item["importance"] == "supplementary":
            raise ValueError("核心结论范围的实质判断不能登记为普通补充")
        records = []
        if "registration_contract" in item and item["registration_contract"] != contract:
            raise ValueError("条目不得伪造登记职责协议")
        if contract:
            item["registration_contract"] = contract
            item.setdefault("verification_notes", [])
            item.setdefault("comparison_targets", [])
        notes = item.get("verification_notes", [])
        if (not isinstance(notes, list) or any(not isinstance(note, dict) or set(note) != {"field", "detail"}
                or note.get("field") not in {"interpretation", "comparison_basis", "wording", "attribution"}
                or not isinstance(note.get("detail"), str) or not note["detail"].strip() for note in notes)):
            raise ValueError("核验备注须包含合法的解释、比较依据、措辞或归属字段及非空说明，不能附加C判断字段")
        if notes and not contract:
            raise ValueError("核验备注须使用明确的新登记职责协议，不能改变旧缺口语义")
        for field in ("supports_core_ids", "required_source_refs", "required_context_fragment_ids", "required_checks", "comparison_targets"):
            if field in item and (not isinstance(item[field], list) or any(not isinstance(key, str) for key in item[field])):
                raise ValueError("C登记的编号与检查类型必须为字符串数组")
        for field in ("original_citations", "report_internal_links", "gaps"):
            if field in item and (not isinstance(item[field], list) or any(not isinstance(row, dict) for row in item[field])):
                raise ValueError("C来源、关联与缺口必须为对象数组")
        for gap in item.get("gaps", []):
            if (gap.get("kind") not in {"registration_missing", "core_source_unclear", "scope_unclear"}
                    or not isinstance(gap.get("gap_id"), str) or not gap["gap_id"]
                    or not isinstance(gap.get("detail"), str) or not gap["detail"].strip()):
                raise ValueError("登记缺口必须列明类型、编号和具体缺失")
            for field in ("fields", "source_refs"):
                if field in gap and (not isinstance(gap[field], list) or any(not isinstance(value, str) for value in gap[field])):
                    raise ValueError("缺口字段和来源必须为字符串数组")
            if set(gap.get("fields", [])) - _SCOPE_FIELDS:
                raise ValueError("未知口径字段无效")
            if "blocks" in gap and (not contract or gap["blocks"] not in {"all", "quantity"}):
                raise ValueError("缺口须明确合法的检查阻断范围")
            if gap.get("blocks") == "quantity" and (gap["kind"] != "scope_unclear"
                    or not item.get("quantity") or not gap.get("fields")):
                raise ValueError("仅数量阻断须对应真实数量任务及明确未知参数")
        quantity = item.get("quantity")
        if item["kind"] == "quantity" and (not isinstance(quantity, dict) or not quantity):
            raise ValueError("纯数量登记必须提供完整数量对象，不能删除后跳过数量核验")
        if quantity is not None and not isinstance(quantity, dict):
            raise ValueError("数量任务必须是对象或null")
        if quantity:
            unresolved = {field for gap in item.get("gaps", []) if gap["kind"] == "scope_unclear" for field in gap.get("fields", [])}
            _validate_quantity(quantity, packet, unresolved_fields=unresolved, protocol_contract=protocol_contract)
            if contract == REGISTRATION_CONTRACT and not classification_rule(protocol_contract):
                uncovered = _uncovered_selection_quantity_literals(original, quantity)
                if uncovered:
                    detail = "；".join(f"{row['original_anchor']}（原句位置{row['start']}:{row['end']}）" for row in uncovered)
                    raise ValueError(f"C条目{local_id}的客观数量声明未逐项登记：{detail}。"
                                     "一项quantity仅执行一个口径；请按各类别连续原句分别登记并带齐背景，"
                                     "真实合计仍可按合计登记。此门禁只查数值覆盖，不判断数字真假或代选类别。")
            if (contract == REGISTRATION_CONTRACT and item["kind"] == "quantity"
                    and quantity.get("basis") is None and quantity.get("operation", "count") == "count"
                    and _unknown(quantity.get("reported_count")) and _unknown(quantity.get("reported_percent"))
                    and not quantity.get("scope_text")):
                raise ValueError("纯数量计数未登记本句声称的人数、比例或已确认量词；仅有上下文分母不能核验定性表述。明确数量须如实登记；定性措辞及解释口径按原意交B，不猜阈值或删除真实材料缺口")
        for citation in item.get("original_citations", []):
            if citation.get("provenance", "original_citation") != "original_citation":
                raise ValueError("C不得混淆正文原引用与事后补充性质")
            if (not isinstance(citation.get("raw_citation"), str) or not citation["raw_citation"] or citation["raw_citation"] not in report
                    or not isinstance(citation.get("source_refs"), list) or any(not isinstance(ref, str) for ref in citation["source_refs"])):
                raise ValueError("原引用不属于固定正文")
            records.append({**citation, "provenance": "original_citation"})
        for link in item.get("report_internal_links", []):
            if link.get("provenance", "report_internal_link") != "report_internal_link":
                raise ValueError("C不得把报告内部关联冒充原引用或A事后补充")
            if (not isinstance(link.get("source_refs"), list) or any(not isinstance(ref, str) for ref in link["source_refs"])
                    or not isinstance(link.get("fragment_ids"), list) or any(not isinstance(ref, str) for ref in link["fragment_ids"])):
                raise ValueError("报告内部关联格式无效")
            if set(link.get("fragment_ids") or []) - blocks.keys():
                raise ValueError("报告内部关联未知正文块")
            records.append({**link, "provenance": "report_internal_link"})
        for record in records:
            if record.get("historical_usage_verified") or record.get("provenance") == "a_posthoc_supplement":
                raise ValueError("C不能把关联伪装成A实际用据")
        required = set(item.get("required_source_refs") or [])
        required.update(ref for record in records for ref in record.get("source_refs", []))
        if (quantity or {}).get("basis") == "statistics_metadata" and STATISTICS_METADATA_REF not in required:
            raise ValueError("样本metadata数量须登记其指定元数据来源，不能省略关联")
        # Unresolved original citations stay visible as source defects. Unknown
        # refs cannot silently become replacement sources or semantic evidence.
        unknown = required - sources.keys()
        explicit_report_refs = set(re.findall(r"q\d+/r\d+", report))
        if unknown - explicit_report_refs:
            misplaced_groups = []
            for field in ("original_citations", "report_internal_links"):
                for index, record in enumerate(item.get(field, [])):
                    for ref in record.get("source_refs", []):
                        if ref.startswith("@question/"):
                            misplaced_groups.append(f"{field}[{index}].source_refs={ref}")
            if misplaced_groups:
                raise ValueError(
                    f"C条目{local_id}的来源字段填法错误：{'；'.join(misplaced_groups)}。"
                    "整题短引用仅允许required_source_refs、context_requests.source_refs或report_internal_links.source_refs；"
                    "正文原引用须由C明确登记具体来源编号。保留正文原引用原貌和真实必要材料，"
                    "不要删关联求通过；程序不会代选来源。")
            raise ValueError("C填写了冻结素材和正文中均不存在的来源编号；未知来源应留缺口")
        unread = (required & sources.keys()) - set(delivered_refs)
        explicit_rows = {int(match.group(1)) for match in re.finditer(r"(?<![A-Za-z0-9])R(\d+)(?!\d)", original)}
        literal_refs = set(re.findall(r"q\d+/r\d+", original))
        if (len(explicit_rows) == 1 and not item.get("quantity") and item["kind"] != "comparison"
                and not classification_rule(protocol_contract, "identity_registration")):
            non_player_refs = {ref for ref in required & sources.keys()
                              if sources[ref].get("kind") in {"statistics_metadata", "question_definition"}}
            player_refs = (required & sources.keys()) - non_player_refs
            if non_player_refs and not player_refs:
                raise ValueError("玩家事实不能仅用冻结统计说明或题目定义代替原回答")
            wrong_player = {ref for ref in player_refs if sources[ref].get("source_row") not in explicit_rows}
            # Required material can include the surrounding group and opposing
            # context. Only an explicitly attributed original citation binds
            # that material to this named player's experience. B still checks
            # the actual semantic relationship of every designated original.
            attributed = set()
            for record in records:
                named = {int(match.group(1)) for match in re.finditer(
                    r"(?<![A-Za-z0-9])R(\d+)(?!\d)", record.get("raw_citation", ""))}
                if record.get("provenance") == "original_citation" and named == explicit_rows:
                    attributed.update(record.get("source_refs", []))
            wrong_attribution = (attributed & wrong_player) - literal_refs
            missing_named_answer = bool(wrong_player - literal_refs) and not (player_refs - wrong_player)
            if wrong_attribution or missing_named_answer:
                detail = "、".join(sorted(wrong_attribution or (wrong_player - literal_refs)))
                raise ValueError(f"C来源绑定与正文明确玩家不一致；不能拼入其他玩家的经历；条目{local_id}的明确归属或本人原答需核对：{detail}")
        gaps = item.setdefault("gaps", [])
        if unknown:
            item["source_defects"] = sorted(unknown)
        if unread:
            gaps.append({"gap_id": "unread", "kind": "registration_missing", "detail": "必要原回答尚未读到", "source_refs": sorted(unread)})
        if not (required & sources.keys()) and item["kind"] != "quantity" and item["importance"] in {"core", "undetermined"}:
            if not any(gap.get("kind") == "core_source_unclear" for gap in gaps):
                gaps.append({"gap_id": "core-source", "kind": "core_source_unclear", "detail": "核心判断的具体原回答来源尚未明确"})
        if not item.get("context_complete"):
            gaps.append({"gap_id": "context", "kind": "registration_missing", "detail": "必要背景尚未齐备"})
        if set(item.get("required_context_fragment_ids") or []) - blocks.keys():
            raise ValueError("必要正文上下文不存在")
        item.update(locations=locations, source_records=records, required_source_refs=sorted(required & sources.keys()),
                    body_hash=fingerprint(report), registration_revision=1, a_supplements=[])
        item["id"] = fingerprint({"body": item["body_hash"], "owner_ids": owner_ids, "local_id": local_id})[:24]
        items.append(item)
    _validate_scope_restrictions(items, packet)
    coverage = value.get("coverage")
    if (not isinstance(coverage, list) or any(not isinstance(row, dict) or not isinstance(row.get("fragment_id"), str) for row in coverage)
            or {row.get("fragment_id") for row in coverage} != set(owner_ids) or len(coverage) != len(owner_ids)):
        raise ValueError("C未完整处置主负责范围")
    for row in coverage:
        if row.get("disposition") == "no_claim":
            if row.get("item_ids") or not row.get("reason"):
                raise ValueError("无需登记范围必须说明原因且无条目")
        elif row.get("disposition") == "registered":
            if (not isinstance(row.get("item_ids"), list) or not row["item_ids"]
                    or any(not isinstance(key, str) for key in row["item_ids"]) or set(row["item_ids"]) - ids):
                raise ValueError("覆盖关联未知或空条目")
            for local in row["item_ids"]:
                item = next(i for i in items if i["item_id"] == local)
                if row["fragment_id"] not in item["fragment_ids"]:
                    raise ValueError("覆盖条目不属于该正文范围")
        else:
            raise ValueError("未知正文覆盖处置")
    covered = {local for row in coverage for local in row.get("item_ids", [])}
    if covered != ids:
        raise ValueError("登记存在未关联覆盖的条目")
    requested = registration_context_requests(value, report, packet)
    return {"items": items, "coverage": deepcopy(coverage), "context_requests": deepcopy(requested)}


def supplement_request(item, packet):
    if item["importance"] not in {"core", "undetermined"}:
        raise ValueError("仅核心来源缺口可请求A独立补充")
    gaps = [gap for gap in item["gaps"] if gap.get("kind") == "core_source_unclear"]
    if not gaps:
        raise ValueError("没有核心来源缺口")
    request = {"item_id": item["id"], "body_hash": item["body_hash"], "original": item["original"],
               "frozen_target": item["target"], "known_scope": deepcopy(item.get("quantity") or item.get("known_scope") or {}),
               "original_citations": deepcopy(item.get("original_citations") or []), "gaps": deepcopy(gaps),
               "source_index": [{k: u.get(k) for k in ("ref", "player", "question_key")} for u in packet["source_units"]],
               "source_units": deepcopy(packet["source_units"]),
               "questions": deepcopy(packet["questions"])}
    unknown = {field for gap in item["gaps"] if gap.get("kind") == "scope_unclear"
               for field in gap.get("fields", []) if field in _SCOPE_FIELDS and _unknown(request["known_scope"].get(field))}
    request["unknown_scope_fields"] = sorted(unknown)
    request["supplement_id"] = fingerprint(request)[:24]
    request["stage_parent_id"] = fingerprint({"body": item["body_hash"], "original": item["original"],
        "locations": item["locations"], "target": item["target"], "scope": request["known_scope"]})[:24]
    return request


def apply_supplement(item, request, answer, packet):
    if item.get("frozen_task_ids") or item.get("frozen_at"):
        raise ValueError("已冻结任务不得补来源")
    if answer.get("supplement_id") != request["supplement_id"] or answer.get("known_scope") != request["known_scope"]:
        raise ValueError("A补充改变了固定请求或既定口径")
    if any(key in answer for key in ("report", "report_md", "original", "target", "verdict", "risk", "replacement_refs")):
        raise ValueError("A补充不得改写正文、目标或替换原引用")
    if answer.get("disclosure_status") not in {"provided", "unavailable"}:
        raise ValueError("未知来源披露状态")
    clarifications = answer.get("scope_clarifications") or []
    if not isinstance(clarifications, list):
        raise ValueError("未知口径澄清必须逐字段登记")
    fields = set()
    for row in clarifications:
        if (not isinstance(row, dict) or not isinstance(row.get("field"), str)
                or row["field"] not in request.get("unknown_scope_fields", []) or row["field"] in fields
                or not _unknown(request["known_scope"].get(row["field"])) or _unknown(row.get("value"))
                or not isinstance(row.get("original_anchor"), str) or not row["original_anchor"]
                or row["original_anchor"] not in item["original"]
                or not isinstance(row.get("explanation"), str) or not row["explanation"].strip()):
            raise ValueError("A只能澄清已列明的未知口径，并对应固定原句；不得改变已知范围")
        fields.add(row["field"])
    result = deepcopy(item)
    refs = answer.get("source_refs") or []
    if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
        raise ValueError("A补充来源必须是字符串数组")
    refs = list(dict.fromkeys(refs))
    available = {unit["ref"] for unit in packet["source_units"]}
    if set(refs) - available:
        raise ValueError("A补充来源不存在于冻结素材")
    if answer["disclosure_status"] == "provided" and (not refs or not answer.get("relationship")):
        raise ValueError("A补充未提供有效来源及对应关系")
    disclosure = {"request": deepcopy(request), "response": deepcopy(answer), "provenance": "a_posthoc_supplement",
                  "historical_usage_verified": False}
    result["a_supplements"].append(disclosure)
    if refs:
        result["source_records"].append({"provenance": "a_posthoc_supplement", "source_refs": refs,
                                         "relationship": answer["relationship"]})
        result["required_source_refs"] = sorted(set(result["required_source_refs"]) | set(refs))
        result["gaps"] = [gap for gap in result["gaps"] if gap.get("kind") != "core_source_unclear"]
    result["registration_revision"] += 1
    return result


def preserve_disclosed_scope(old, revised):
    """C may verify an explicit unknown-field disclosure, never replace scope."""
    for field in ("original", "locations", "target", "kind", "original_citations"):
        if old.get(field) != revised.get(field):
            raise ValueError("C修订不得替换已披露目标、原句或原引用")
    before, after = old.get("quantity"), revised.get("quantity")
    if before == after:
        return
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError("C修订不得替换既定口径类型")
    disclosed = {row["field"]: row for evidence in old["a_supplements"]
                 for row in evidence["response"].get("scope_clarifications", [])}
    checks = revised.get("scope_clarification_checks") or []
    if not isinstance(checks, list) or any(not isinstance(row, dict) for row in checks):
        raise ValueError("C必须逐字段按原句复核口径澄清")
    for field in before.keys() | after.keys():
        if before.get(field) == after.get(field):
            continue
        matches = [check for check in checks if check.get("field") == field and check.get("accepted") is True
                   and isinstance(check.get("reason"), str) and check["reason"].strip()]
        if (not _unknown(before.get(field)) or field not in disclosed
                or after.get(field) != disclosed[field]["value"] or len(matches) != 1):
            raise ValueError("C不得改变既定口径；未知字段须有A独立披露与C原句复核")
