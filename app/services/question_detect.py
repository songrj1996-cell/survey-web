"""services/question_detect:题型识别(本地启发式 + Google Form 矩阵分组 + 题型识别问询构建)。

纯逻辑:给定 rows/headers,推断每列题型、构建发给 LLM 的题型识别 query。被 survey 与 annotate 共用。
"""
import re
from urllib.parse import urlsplit
from collections import Counter
from collections.abc import Iterable

from app.core.column_roles import column_indexes, is_profile_grouping, normalize_attachment_bindings, normalize_profile_fields, question_type
from app.core.ranking import diagnose_matrix_ranking


ROLE_LABEL_MAP = {
    "id":            "用户ID",
    "mlbbid":        "MLBB ID",
    "single_choice": "单选题",
    "multi_choice":  "多选题",
    "scale":         "量表题",
    "matrix_scale":  "矩阵打分",
    "matrix_single": "矩阵单选",
    "matrix_multi":  "矩阵多选",
    "open_text":     "开放题",
    "attachment":    "附件链接",
    "ignore":        "忽略此列",
}

LABEL_ROLE_MAP = {v: k for k, v in ROLE_LABEL_MAP.items()}

_LIST_DELIMITERS = (",", "，", ";", "；", "、", "|")


_IDENTIFIER_HEADER = re.compile(
    r"^(?:id|uid|uuid|userid|playerid|编号|email|e-mail|discord|url|链接)$"
    r"|(?:玩家|用户|账号|帐号|服务器|区服|赛事|比赛|房间|订单|游戏|mlbb)"
    r"(?:\s|的|[_-]){0,4}(?:id(?![a-z0-9])|编号|号码|号(?!码))"
    r"|联系方式|邮箱|电子邮件|(?:个人|邀请|纯)链接"
    r"|\b(?:player|user|account|server|tournament|match|room|order|mlbb)[\s_-]*id\b"
    r"|\b(?:discord|e-?mail|contact (?:details|information)|phone number|url|uid|uuid)\b",
    re.IGNORECASE,
)
_OPINION_HEADER = re.compile(
    r"反馈|建议|原因|体验|问题|意见|评价|评分|看法|感受|故障|为什么|怎么|如何|用来|用于"
    r"|\b(?:feedback|suggestions?|reasons?|experience|issues?|problems?|opinions?|"
    r"ratings?|comments?|why|how|thoughts?|complaints?|what do you think)\b",
    re.IGNORECASE,
)
_HEADER_ASIDE = re.compile(r"\([^()]*\)|（[^（）]*）")
_FEEDBACK_REFERENCE = re.compile(
    r"(?:与|和|跟)(?:您|你)?的?反馈(?:相)?关"
    r"|\b(?:related to|relevant to|associated with) (?:your|the) feedback\b",
    re.IGNORECASE,
)
_IDENTIFIER_LABEL = r"(?:account\s*id|player\s*id|server(?:\s*id)?|id|uid|账号(?:\s*id)?|服务器(?:\s*id)?|区服(?:号)?)"
_IDENTIFIER_SEGMENT = r"(?=[A-Za-z0-9_.:#-]*[0-9])[A-Za-z0-9]+(?:[_.:#-]+[A-Za-z0-9]+)*"
_LABELED_IDENTIFIER = rf"(?:{_IDENTIFIER_LABEL}[ \t]*[:：][ \t]*)?(?:{_IDENTIFIER_SEGMENT}|\({_IDENTIFIER_SEGMENT}\))"
_IDENTIFIER_VALUE = re.compile(
    rf"{_LABELED_IDENTIFIER}(?:(?:[ \t]*[/,，、;；|][ \t]*|[ \t]+|(?=\()){_LABELED_IDENTIFIER})*",
    re.IGNORECASE,
)
_IDENTIFIER_PLACEHOLDER = re.compile(
    r"(?:无|暂无|不适用|n\s*/?\s*a|none|null|not applicable|[-–—]+)",
    re.IGNORECASE,
)
_CONTACT_VALUE = re.compile(
    r"(?:[\w.+-]+@[\w-]+(?:\.[\w-]+)+|https?://[^\s<>]+|"
    r"@[A-Za-z0-9_.-]+|\+?[0-9][0-9 ().-]{5,}[0-9])",
    re.IGNORECASE,
)

_ATTACHMENT_HEADER = re.compile(
    r"附件|上传|截图|录屏|视频|图片|文件|\b(?:attachments?|uploads?|screenshots?|videos?|images?|files?|media)\b", re.I,
)
_ATTACHMENT_URL = re.compile(r"https?://[^\s<>\"'，,；;、]+", re.I)
_ATTACHMENT_PLACEHOLDER = re.compile(
    r"(?:未提供|没有|无附件|not provided|no attachments?|" + _IDENTIFIER_PLACEHOLDER.pattern + r")", re.I,
)
_URL_TRAILING = ".,;:!?)]}，。；：！？）】》”’"
_URL_SEPARATORS = re.compile(r"[\s,，;；、|()\[\]{}<>.。!?！？:：\-–—]*")


def extract_attachment_urls(value: str) -> list[str]:
    """Extract HTTP(S) links in stable order, ignoring surrounding separators."""
    urls = []
    for match in _ATTACHMENT_URL.finditer(str(value or "")):
        url = match[0].rstrip(_URL_TRAILING)
        try:
            valid = bool(urlsplit(url).hostname)
        except ValueError:
            valid = False
        if valid and url not in urls:
            urls.append(url)
    return urls


def _media_url(url: str) -> bool:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    domains = ("drive.google.com", "dropbox.com", "onedrive.live.com", "1drv.ms", "sharepoint.com",
               "pan.baidu.com", "aliyundrive.com", "alipan.com", "imgur.com", "ibb.co", "imgbb.com", "postimg.cc")
    return (any(host == domain or host.endswith("." + domain) for domain in domains)
            or (host == "docs.google.com" and parsed.path.startswith("/file/"))
            or (any(host == domain or host.endswith("." + domain) for domain in ("feishu.cn", "larksuite.com"))
                and parsed.path.startswith("/file/"))
            or bool(re.search(r"\.(?:png|jpe?g|gif|webp|mp4|mov|webm)$", parsed.path, re.I)))


def has_attachment_column_evidence(header: str, values: Iterable[str], *, minimum_ratio: float = 0.8) -> bool:
    substantive = [str(value).strip() for value in values
                   if value is not None and str(value).strip()
                   and not _ATTACHMENT_PLACEHOLDER.fullmatch(str(value).strip())]
    if not substantive:
        return False
    pure = [text for text in substantive if extract_attachment_urls(text)
            and _URL_SEPARATORS.fullmatch(_ATTACHMENT_URL.sub("", text))]
    if len(pure) / len(substantive) < minimum_ratio:
        return False
    if _ATTACHMENT_HEADER.search(str(header or "").replace("_", " ")):
        return True
    return (not re.search(r"账号|帐号|账户|个人主页|邮箱|邮件|联系方式|\b(?:id|uid|account|profile|homepage|email|e-mail|discord|contact)\b", str(header or ""), re.I)
            and len(pure) == len(substantive)
            and all(_media_url(url) for text in pure for url in extract_attachment_urls(text)))


def reconcile_attachment_bindings(questions: list[dict]) -> list[dict]:
    """Infer initial bindings from physical column order, then validate them."""
    opens = [q for q in questions if question_type(q) == "open_text" and column_indexes(q)]
    ordered = sorted((q for q in questions if column_indexes(q)), key=lambda q: min(column_indexes(q)))
    for pos, q in enumerate(ordered):
        if question_type(q) != "attachment" or q.get("attached_to_column_index") is not None:
            continue
        index = min(column_indexes(q))
        if len(opens) == 1 and max(column_indexes(opens[0])) < index:
            q["attached_to_column_index"] = column_indexes(opens[0])[0]
        elif len(opens) > 1:
            for previous in reversed(ordered[:pos]):
                role = question_type(previous)
                if role == "open_text":
                    q["attached_to_column_index"] = column_indexes(previous)[0]
                    break
                if role not in {"attachment", "ignore"}:
                    break
    return normalize_attachment_bindings(questions)


def has_identifier_column_evidence(
    header: str, values: Iterable[str], *, minimum_ratio: float = 0.8,
) -> bool:
    """要求表头和实际值同时支持标识用途，反馈题始终放行。"""
    title = str(header or "").replace("_", " ").strip()
    values = list(values)
    if has_attachment_column_evidence(header, values, minimum_ratio=minimum_ratio):
        return False
    # 只移除括号中限定目标 ID 的定语，保留括号内另行征求反馈的文字。
    opinion_title = _HEADER_ASIDE.sub(lambda match: _FEEDBACK_REFERENCE.sub("", match[0]), title)
    if _OPINION_HEADER.search(opinion_title) or not _IDENTIFIER_HEADER.search(title):
        return False
    substantive = []
    for value in values:
        text = "" if value is None else str(value).strip()
        if text and not _IDENTIFIER_PLACEHOLDER.fullmatch(text):
            substantive.append(text.replace("（", "(").replace("）", ")"))
    matches = sum(
        len(text) <= 60 and bool(
            _CONTACT_VALUE.fullmatch(text) or _IDENTIFIER_VALUE.fullmatch(text)
        )
        for text in substantive
    )
    return bool(substantive) and matches / len(substantive) >= minimum_ratio


def _choice_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _split_short_choice_list(value: str) -> tuple[str | None, list[str]]:
    """拆分疑似多选单元格，只接受由短选项组成的列表。"""
    text = str(value or "").strip()
    for delimiter in _LIST_DELIMITERS:
        if delimiter not in text:
            continue
        parts = [part.strip() for part in text.split(delimiter) if part.strip()]
        if len(parts) >= 2 and all(len(part) < 50 for part in parts):
            return delimiter, parts
    return None, []


def _choice_structure(values: list[str]) -> dict | None:
    """从答卷结构中识别有足够证据的单选或多选题。

    只有多个回答共享至少两个短选项时，才把带分隔符的文本当作多选，
    避免将开放题里的逗号列举误判为选择题。
    """
    non_empty = [str(value).strip() for value in values if str(value).strip()]
    total = len(non_empty)
    if total < 5:
        return None

    delimiter_counts: Counter = Counter()
    part_counts: Counter = Counter()
    part_originals: dict[str, str] = {}
    row_part_keys: list[list[str]] = []
    for value in non_empty:
        delimiter, parts = _split_short_choice_list(value)
        if not parts:
            continue
        delimiter_counts[delimiter] += 1
        keys: list[str] = []
        for part in parts:
            key = _choice_key(part)
            if not key:
                continue
            part_counts[key] += 1
            part_originals.setdefault(key, part)
            keys.append(key)
        if keys:
            row_part_keys.append(keys)

    if row_part_keys:
        repeated_keys = {key for key, count in part_counts.items() if count >= 2}
        repeated_rows = sum(
            1 for keys in row_part_keys if any(key in repeated_keys for key in keys)
        )
        list_ratio = len(row_part_keys) / total
        repeated_ratio = repeated_rows / len(row_part_keys)
        if list_ratio >= 0.45 and len(repeated_keys) >= 2 and repeated_ratio >= 0.65:
            options: list[str] = []
            seen: set[str] = set()
            for keys in row_part_keys:
                for key in keys:
                    if key in repeated_keys and key not in seen:
                        seen.add(key)
                        options.append(part_originals[key])
            return {
                "role": "multi_choice",
                "options": options,
                "delimiter": delimiter_counts.most_common(1)[0][0],
            }

    value_counts: Counter = Counter(_choice_key(value) for value in non_empty)
    repeated_values = {key for key, count in value_counts.items() if count >= 2}
    repeated_coverage = sum(value_counts[key] for key in repeated_values) / total
    if len(repeated_values) >= 2 and repeated_coverage >= 0.65:
        options: list[str] = []
        seen: set[str] = set()
        for value in non_empty:
            key = _choice_key(value)
            if key in repeated_values and key not in seen:
                seen.add(key)
                options.append(value)
        return {"role": "single_choice", "options": options}

    return None


def _reconcile_question_roles(rows: list[list], questions: list[dict]) -> list[dict]:
    """Correct attachment/identifier/choice roles using cell evidence, then bind attachments."""
    body = rows[1:]
    for question in questions:
        indexes = question.get("column_indexes") or []
        if len(indexes) != 1 or not isinstance(indexes[0], int):
            continue
        index = indexes[0]
        if not rows or not 0 <= index < len(rows[0]):
            continue
        values = [
            str(row[index]) if index < len(row) and row[index] is not None else ""
            for row in body
        ]
        if has_attachment_column_evidence(rows[0][index], values):
            question.update(role="attachment", use_as_profile=False)
            question.pop("profile_scope", None)
            continue
        if _ATTACHMENT_HEADER.search(str(rows[0][index]).replace("_", " ")) and not any(
            value.strip() and not _ATTACHMENT_PLACEHOLDER.fullmatch(value.strip()) for value in values
        ):
            question.update(role="ignore", use_as_profile=False)
            question.pop("profile_scope", None)
        if question.get("role") != "open_text":
            continue
        if has_identifier_column_evidence(rows[0][index], values):
            question.update(role="id", low_confidence=True, use_as_profile=False)
            question.pop("profile_scope", None)
            continue
        structure = _choice_structure(values)
        if not structure:
            continue
        question["role"] = structure["role"]
        question["options"] = structure["options"]
        question["low_confidence"] = True
        if structure["role"] == "multi_choice":
            question["delimiter"] = structure["delimiter"]
    return reconcile_attachment_bindings(questions)


def _reconcile_matrix_ranking_questions(
    rows: list[list], questions: list[dict]
) -> list[dict]:
    """Correct matrix rankings only when row-level permutation evidence is complete."""
    body = rows[1:] if rows else []
    for question in questions:
        if question.get("role") not in {"matrix_scale", "matrix_single"}:
            continue
        indexes = question.get("column_indexes") or []
        if len(indexes) < 2 or not all(isinstance(index, int) for index in indexes):
            continue
        diagnostic = diagnose_matrix_ranking(body, indexes)
        if not diagnostic["eligible"]:
            continue
        question["role"] = "matrix_single"
        question["options"] = diagnostic["options"]
        question["value_aliases"] = diagnostic["value_aliases"]
        question["analysis_semantic"] = "ranking"
        question["ranking_size"] = diagnostic["column_count"]
        question["rank_direction"] = "lower_is_better"
        question.pop("scale_min", None)
        question.pop("scale_max", None)
        question.pop("delimiter", None)
        question.pop("low_confidence", None)
    return questions


def _heuristic_type(header: str, values: list[str]) -> str:
    h = header.lower().strip()
    if has_attachment_column_evidence(header, values):
        return "attachment"
    if _ATTACHMENT_HEADER.search(header.replace("_", " ")) and not any(
        v.strip() and not _ATTACHMENT_PLACEHOLDER.fullmatch(v.strip()) for v in values
    ):
        return "ignore"

    # ── ID / 忽略 ──
    if has_identifier_column_evidence(header, values):
        return "id"
    if any(kw in h for kw in ["时间", "timestamp", "submit", "提交", "date", "日期"]):
        return "ignore"

    non_empty = [v.strip() for v in values if v.strip()]
    if not non_empty:
        return "open_text"
    total = len(non_empty)

    # ── 数值型 → 量表 ──
    nums = []
    for v in non_empty:
        try:
            nums.append(float(v))
        except ValueError:
            pass
    if len(nums) / total > 0.85:
        mn, mx = min(nums), max(nums)
        if mx - mn <= 15 and mn >= 0:
            return "scale"

    # ── 有重复选项结构时，优先于文本长度判定 ──
    structure = _choice_structure(non_empty)
    if structure:
        return structure["role"]

    # ── 长文本主观回答 ──
    avg_len = sum(len(v) for v in non_empty) / total
    if avg_len > 25:
        return "open_text"

    # ── 唯一值数量 ──
    unique_vals = set(non_empty)
    n_unique = len(unique_vals)
    ratio = n_unique / total

    if n_unique <= 2:
        return "single_choice"
    if n_unique <= 8:
        return "single_choice"
    if ratio < 0.25:
        return "single_choice"

    return "single_choice"


# ============================================================
# Google Form 矩阵题分组 + LLM 题型识别
# ============================================================

# `主问题 [子项]` 或 `主问题（子项）`：Google Form 矩阵题导出格式
_MATRIX_HEADER_RE = re.compile(r"^(.*?)\s*[\[\(（](.+?)[\]\)）]\s*$")


def _group_googleform_matrix(headers: list[str]) -> list[dict]:
    """识别 `主问题 [子项]` 多列 → 合并为逻辑题。

    返回逻辑题分组（保持原列顺序，矩阵组落在其首列位置）：
      {"type": "matrix"|"single", "title", "member_indexes": [...], "row_labels": [...]}
    """
    parsed = []  # (idx, prefix|None, sub|None)
    for i, h in enumerate(headers):
        hs = (h or "").strip()
        m = _MATRIX_HEADER_RE.match(hs)
        if m and m.group(1).strip():
            parsed.append((i, m.group(1).strip(), m.group(2).strip()))
        else:
            parsed.append((i, None, None))

    prefix_cols: dict[str, list[tuple[int, str]]] = {}
    for idx, pref, sub in parsed:
        if pref is not None:
            prefix_cols.setdefault(pref, []).append((idx, sub))
    matrix_prefixes = {p for p, cols in prefix_cols.items() if len(cols) >= 2}

    groups: list[dict] = []
    emitted: set[int] = set()
    for idx, pref, _sub in parsed:
        if idx in emitted:
            continue
        if pref in matrix_prefixes:
            cols = prefix_cols[pref]
            groups.append({
                "type": "matrix",
                "title": pref,
                "member_indexes": [c[0] for c in cols],
                "row_labels": [c[1] for c in cols],
            })
            emitted.update(c[0] for c in cols)
        else:
            groups.append({
                "type": "single",
                "title": (headers[idx] or "").strip() or f"列{idx}",
                "member_indexes": [idx],
                "row_labels": [],
            })
            emitted.add(idx)
    return groups


def _detect_open_text_cols(rows: list, headers: list) -> list[int]:
    """检测主观题列，复用 _heuristic_type + 矩阵题过滤，与分析流程保持一致。"""
    if len(rows) <= 1:
        return []
    body = rows[1:]

    # 矩阵题的所有子列均为单选，先排除
    matrix_idxs: set[int] = set()
    for g in _group_googleform_matrix(headers):
        if g["type"] == "matrix":
            matrix_idxs.update(g["member_indexes"])

    result = []
    for i, header in enumerate(headers):
        if i in matrix_idxs:
            continue
        vals = [str(r[i]) if i < len(r) else "" for r in body]
        if _heuristic_type(header, vals) == "open_text":
            result.append(i)
    return result


def _col_samples(body: list[list], idx: int, n: int = 20) -> list[str]:
    out: list[str] = []
    for r in body:
        v = str(r[idx]) if idx < len(r) else ""
        if v.strip():
            out.append(v.strip())
        if len(out) >= n:
            break
    return out


def _col_distinct(body: list[list], idx: int, n: int = 60) -> tuple[list[tuple[str, int]], int]:
    """返回某列去重取值 [(值, 频次)]（按频次降序，上限 n）+ 去重总数。"""
    from collections import Counter
    cnt: Counter = Counter()
    for r in body:
        v = (str(r[idx]) if idx < len(r) else "").strip()
        if v:
            cnt[v] += 1
    total_distinct = len(cnt)
    return cnt.most_common(n), total_distinct


def _fmt_distinct(body: list[list], idx: int, n: int = 60) -> str:
    items, total_distinct = _col_distinct(body, idx, n)
    parts = [f"{v}（{c}）" for v, c in items]
    s = " | ".join(parts)
    if total_distinct > len(items):
        s += f" …（共 {total_distinct} 种不同取值，已截断前 {len(items)}）"
    return s or "（空）"


CHOICE_ROLES = {
    "single_choice",
    "multi_choice",
    "matrix_single",
    "matrix_multi",
}
_NUMERIC_TOKEN_RE = re.compile(r"\d+")


def _norm_option_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _is_other_option_label(value: str) -> bool:
    key = _norm_option_key(value)
    return key in {"other", "others", "其他", "其它", "other / 其他", "其他 / other"}


def _looks_like_numbered_choice(value: str, declared_options: list[str]) -> bool:
    """判断是否属于已有数值选项组，覆盖 ``More than 25`` 一类尾项。

    只要已有至少两个选项含数字，新的含数字值就应优先作为标准选项候选，
    而不是因为低频被猜成 Google Form Other 填空。
    """
    if not _NUMERIC_TOKEN_RE.search(str(value or "")):
        return False
    numbered_count = sum(
        bool(_NUMERIC_TOKEN_RE.search(str(option or "")))
        for option in declared_options
    )
    return numbered_count >= 2


def _known_option_values(q: dict) -> list[str]:
    values: list[str] = []
    for opt in q.get("options") or []:
        if str(opt or "").strip():
            values.append(str(opt).strip())
    aliases = q.get("value_aliases") if isinstance(q.get("value_aliases"), dict) else {}
    for canon, vals in aliases.items():
        if str(canon or "").strip():
            values.append(str(canon).strip())
        if isinstance(vals, (list, tuple)):
            values.extend(str(v).strip() for v in vals if str(v or "").strip())
    return values


def _split_option_cell(
    value: str,
    delimiter: str | None = None,
    known_values: list[str] | None = None,
) -> list[str]:
    text = str(value or "").strip()
    if not text:
        return []
    delims = [delimiter] if delimiter else []
    delims += ["，", ",", ";", "；", "\n", "\r\n", "|"]
    for d in delims:
        if d and d in text:
            parts = [p for p in text.split(d)]
            known = {_norm_option_key(v) for v in (known_values or []) if str(v or "").strip()}
            if not known:
                return [p.strip() for p in parts if p.strip()]

            def match_at(start: int) -> tuple[str, int] | None:
                for end in range(len(parts), start, -1):
                    candidate = d.join(parts[start:end]).strip()
                    if _norm_option_key(candidate) in known:
                        return candidate, end
                return None

            out: list[str] = []
            i = 0
            while i < len(parts):
                if not parts[i].strip():
                    i += 1
                    continue
                matched = match_at(i)
                if matched:
                    candidate, i = matched
                    out.append(candidate)
                    continue

                end = i + 1
                while end < len(parts) and match_at(end) is None:
                    end += 1
                unknown = d.join(parts[i:end]).strip()
                if unknown:
                    out.append(unknown)
                i = end
            return out
    return [text]


def _real_options_for_question(rows: list[list], q: dict) -> list[str]:
    body = rows[1:]
    role = question_type(q)
    cis = q.get("column_indexes") or []
    delimiter = q.get("delimiter")
    known_values = _known_option_values(q)
    out: list[str] = []
    seen: set[str] = set()
    for idx in cis:
        for r in body:
            raw = str(r[idx]) if idx < len(r) else ""
            parts = (
                _split_option_cell(raw, delimiter, known_values)
                if role in ("multi_choice", "matrix_multi")
                else [raw.strip()]
            )
            for part in parts:
                key = _norm_option_key(part)
                if key and key not in seen:
                    seen.add(key)
                    out.append(part)
    return out


def _real_option_counts_for_question(rows: list[list], q: dict) -> Counter:
    body = rows[1:]
    role = question_type(q)
    cis = q.get("column_indexes") or []
    delimiter = q.get("delimiter")
    known_values = _known_option_values(q)
    counts: Counter = Counter()
    for idx in cis:
        for r in body:
            raw = str(r[idx]) if idx < len(r) else ""
            parts = (
                _split_option_cell(raw, delimiter, known_values)
                if role in ("multi_choice", "matrix_multi")
                else [raw.strip()]
            )
            for part in parts:
                key = _norm_option_key(part)
                if key:
                    counts[key] += 1
    return counts


def _profile_option_candidates(q: dict, values: list[str], counts: Counter) -> set[str]:
    """Only recover small, repeated categorical vocabularies; never infer aliases."""
    if q.get("choice_mode") == "multiple" or len(values) > 20:
        return set()
    candidates = {
        _norm_option_key(value)
        for value in values
        if len(value) <= 50 and "\n" not in value and "\r" not in value
        and not _split_short_choice_list(value)[1]
        and not _is_other_option_label(value)
        and counts[_norm_option_key(value)] >= 2
    }
    total = sum(counts.values())
    if len(candidates) < 2 or not total:
        return set()
    # Use the same repeated-value coverage as _choice_structure.
    if sum(counts[key] for key in candidates) / total < 0.65:
        return set()
    return candidates


def _sanitize_choice_options(rows: list[list], questions: list[dict]) -> list[dict]:
    """Ground choice options in real cell values while preserving canonical aliases.

    The detector may translate and merge multilingual values into a canonical label
    that does not literally appear in the raw data. Keep those labels only when
    value_aliases proves they are backed by real cell values.
    """
    for q in questions:
        confidence = str(q.get("confidence") or "").strip().lower()
        if confidence in {"low", "medium"}:
            q["low_confidence"] = True

        role = question_type(q)
        profile = is_profile_grouping(q)
        if role not in CHOICE_ROLES:
            continue
        real_options = _real_options_for_question(rows, q)
        real_counts = _real_option_counts_for_question(rows, q)
        profile_candidates = (
            _profile_option_candidates(q, real_options, real_counts)
            if profile else set()
        )
        real_by_key = {_norm_option_key(o): o for o in real_options}
        if not real_by_key:
            continue

        raw_aliases = q.get("value_aliases") if isinstance(q.get("value_aliases"), dict) else {}
        cleaned_options: list[str] = []
        cleaned_originals: list[str] = []
        cleaned_aliases: dict[str, list[str]] = {}
        seen_canonical: set[str] = set()
        covered_real: set[str] = set()
        unmatched_values: list[dict] = []
        declared_canonicals: list[str] = []
        declared_seen: set[str] = set()
        for value in list(q.get("options") or []) + list(raw_aliases.keys()):
            text = str(value or "").strip()
            key = _norm_option_key(text)
            if text and key not in declared_seen:
                declared_seen.add(key)
                declared_canonicals.append(text)
        had_declared_options = bool(q.get("options") or raw_aliases)

        def real_values_for(canonical: str, aliases: list | tuple | None = None) -> list[str]:
            values = [canonical]
            if aliases:
                values.extend(aliases)
            out: list[str] = []
            seen_real: set[str] = set()
            for value in values:
                key = _norm_option_key(str(value))
                real = real_by_key.get(key)
                if real is not None and key not in seen_real:
                    seen_real.add(key)
                    out.append(real)
            return out

        def add_canonical(canonical: str, aliases: list | tuple | None = None) -> None:
            canonical = str(canonical or "").strip()
            ckey = _norm_option_key(canonical)
            if not canonical or ckey in seen_canonical:
                return
            matched = [v for v in real_values_for(canonical, aliases) if _norm_option_key(v) not in covered_real]
            if not matched:
                return
            seen_canonical.add(ckey)
            cleaned_options.append(canonical)
            cleaned_originals.append(matched[0])
            for value in matched:
                covered_real.add(_norm_option_key(value))
            if len(matched) > 1 or _norm_option_key(canonical) != _norm_option_key(matched[0]):
                cleaned_aliases[canonical] = matched

        for opt in q.get("options") or []:
            opt_text = str(opt or "").strip()
            if _is_other_option_label(opt_text):
                continue
            add_canonical(opt_text, raw_aliases.get(opt_text))

        for canonical, aliases in raw_aliases.items():
            if _is_other_option_label(str(canonical)):
                continue
            add_canonical(str(canonical), aliases if isinstance(aliases, (list, tuple)) else [])

        if not had_declared_options and not profile:
            for opt in real_options:
                add_canonical(opt, [])
        else:
            missing_declared = []
            for canonical in declared_canonicals:
                ckey = _norm_option_key(canonical)
                if _is_other_option_label(canonical):
                    continue
                if ckey not in seen_canonical:
                    seen_canonical.add(ckey)
                    cleaned_options.append(canonical)
                    cleaned_originals.append(canonical)
                    missing_declared.append(canonical)
            if missing_declared:
                q["low_confidence"] = True

            uncovered = [
                opt for opt in real_options
                if _norm_option_key(opt) not in covered_real
                and _norm_option_key(opt) not in seen_canonical
            ]
            for opt in uncovered:
                count = real_counts.get(_norm_option_key(opt), 0)
                if profile and _norm_option_key(opt) in profile_candidates:
                    add_canonical(opt, [])
                    continue
                if _is_other_option_label(opt):
                    suggestion = "other_text"
                elif not profile and _looks_like_numbered_choice(opt, cleaned_options):
                    suggestion = "standard_option"
                else:
                    suggestion = "review"
                unmatched_values.append({
                    "value": opt,
                    "count": count,
                    "suggested_handling": suggestion,
                })
            if uncovered:
                q["low_confidence"] = True

        if cleaned_options or profile:
            q["options"] = cleaned_options
            q["options_original"] = cleaned_originals
            if unmatched_values:
                q["unmatched_values"] = unmatched_values
            else:
                q.pop("unmatched_values", None)
            # Other 必须由确认页明确选择，不能从导出回答中自动注入标准选项。
            q.pop("other_text", None)
            if cleaned_aliases:
                q["value_aliases"] = cleaned_aliases
            else:
                q.pop("value_aliases", None)
    return questions


def _build_column_detect_query(rows: list[list], groups: list[dict]) -> str:
    body = rows[1:]
    blocks: list[str] = []
    for g in groups:
        if g["type"] == "matrix":
            lines = [
                f"【疑似矩阵题】主问题: {g['title']}"
                f"（{len(g['member_indexes'])} 个子项，column_indexes={g['member_indexes']}）"
            ]
            for k, idx in enumerate(g["member_indexes"]):
                sub = g["row_labels"][k]
                lines.append(f"  · 子项[{sub}] 列{idx} 去重取值: {_fmt_distinct(body, idx, 40)}")
            blocks.append("\n".join(lines))
        else:
            idx = g["member_indexes"][0]
            blocks.append(f"列{idx} 表头: {g['title']}\n  去重取值（值后括号是出现次数）: {_fmt_distinct(body, idx, 60)}")

    total = max(0, len(rows) - 1)
    return (
        f"<columns>\n总数据行数（不含表头）: {total}\n\n"
        + "\n\n".join(blocks)
        + "\n</columns>\n\n"
        + "选项边界（严格执行）：options 必须由该列「去重取值」里的真实单元格取值或多选拆分值支撑；不得从题干/表头中抽取选项。若 New Medal 等词只出现在题干里、没有出现在该列取值里，不得写入 options。若多语言取值语义相同，options 请写合并后的中文标准值，并在 value_aliases 中列出支撑它的真实取值。\n\n"
        + "请按 system prompt 约定的 JSON schema 输出。"
        + "\n进入画像分析的选择题（use_as_profile=true 且 profile_scope=analysis）：固定分类须完整列出 options，并为译名提供真实取值对应的 value_aliases，不能只列需翻译的少数选项。"
        + "无法可靠翻译时保留原值，不猜同义关系。若取值大量分散或包含自由填写长句，不要逐条扩成标准选项；只列有把握的固定类别，其余原值由程序保留供确认。"
    )


def _heuristic_questions(rows: list[list], groups: list[dict]) -> list[dict]:
    """LLM 解析失败时的本地兜底：用启发式 + 矩阵分组拼出 questions。"""
    headers = rows[0]
    body = rows[1:]
    out: list[dict] = []
    for g in groups:
        if g["type"] == "matrix":
            # 子项样本多为数值 → matrix_scale；文本列表 → matrix_multi；
            # 每个单元格只有一个共享分类值 → matrix_single。
            numeric = 0
            checked = 0
            matrix_values: list[str] = []
            for idx in g["member_indexes"]:
                for v in _col_samples(body, idx, 10):
                    checked += 1
                    matrix_values.append(v)
                    try:
                        float(v)
                        numeric += 1
                    except ValueError:
                        pass
            structure = _choice_structure(matrix_values)
            if checked and numeric / checked > 0.7:
                role = "matrix_scale"
            elif structure and structure.get("role") == "multi_choice":
                role = "matrix_multi"
            else:
                role = "matrix_single"
            q = {
                "name_zh": g["title"],
                "role": role,
                "column_indexes": g["member_indexes"],
                "rows": g["row_labels"],
            }
            if role == "matrix_scale":
                q["scale_min"], q["scale_max"] = 1, 5
            elif role == "matrix_multi":
                q["delimiter"] = "，"
            else:
                options: list[str] = []
                seen: set[str] = set()
                for value in matrix_values:
                    key = _choice_key(value)
                    if key and key not in seen:
                        seen.add(key)
                        options.append(value)
                q["options"] = options
            out.append(q)
        else:
            idx = g["member_indexes"][0]
            vals = [str(r[idx]) if idx < len(r) else "" for r in body]
            role = _heuristic_type(headers[idx], vals)
            q = {"name_zh": g["title"], "role": role, "column_indexes": [idx]}
            if role == "multi_choice":
                q["delimiter"] = "，"
            if role == "scale":
                q["scale_min"], q["scale_max"] = 1, 5
            out.append(q)
    return out


def _enrich_questions(questions: list[dict], headers: list[str], groups: list[dict]) -> list[dict]:
    """补全前端展示需要的字段（name_zh 兜底、矩阵 rows 兜底）。"""
    matrix_rows_by_first: dict[int, list[str]] = {}
    for g in groups:
        if g["type"] == "matrix":
            matrix_rows_by_first[g["member_indexes"][0]] = g["row_labels"]
    for q in questions:
        normalize_profile_fields(q)
        cis = q.get("column_indexes") or []
        if not q.get("name_zh"):
            first = cis[0] if cis else None
            q["name_zh"] = (headers[first].strip() if first is not None and first < len(headers) else "") or "未命名题目"
        # 矩阵题缺 rows → 用本地分组补
        if q.get("role") in ("matrix_scale", "matrix_single", "matrix_multi") and not q.get("rows"):
            if cis and cis[0] in matrix_rows_by_first:
                q["rows"] = matrix_rows_by_first[cis[0]]
    return questions
