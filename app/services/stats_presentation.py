"""把确定性统计组织为报告内表格与完整统计附录。"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from html import unescape
import json
import math
import re


_PART_HEADING_RE = re.compile(r"^##\s+(Part\s+\d+\b.*)$")
_QUESTION_HEADING_RE = re.compile(r"^###\s+(.+)$")
_PERCENT_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*%")
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")
_OTHER = "其他"
_LOW_SHARE_OTHER = "其他（占比 < 0.5% 项）"
_LOW_SHARE = Decimal("0.5")  # Fixed report display rule, in percentage points.
_ROLLUP_NOTICE = "所有占比低于 0.5% 的选项已汇入“其他”"
_ROLLUP_SUFFIX = "；完整明细可以通过追问功能获取。"
CATEGORY_ROLLUP_NOTE = _ROLLUP_NOTICE + _ROLLUP_SUFFIX
_CATEGORY_HEADER = re.compile(r"(?:选项(?:名称)?|类别(?:名称)?|分类|答案|取值|(?:玩家|用户)?画像(?:取值|类别)?)")
_SHARE_HEADER = re.compile(r"(?:(?:选择|回答|样本|人数|总体)?(?:占比|比例|百分比)(?:\s*[(（][%％][)）])?|[%％])")
_COUNT_HEADER = re.compile(r"(?:频数|选择人数|人数|计数|次数|回答人数|回答数|数量|样本量)")
_OVERALL_HEADER = re.compile(r"总体|全部|整体|总计|total|overall", re.I)
_TOTAL_ROW = re.compile(r"总计|合计|总体|总样本|total|overall", re.I)
_COMPARE_CONTEXT = re.compile(
    r"^(?:\d+(?:\.\d+)*[.、 \t]+)?(?:[^\n]*[：:｜][ \t]*)?"
    r"(?:矩阵题|交叉(?:表|分析|对比)|(?:量表|评分)(?:横向)?(?:比较|对比))", re.M,
)
_SCORE_VALUE = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)\s*分?")
_DISTRIBUTION_PCT = r"(\+?(?:\d+(?:\.\d+)?|\.\d+))\s*[%％]"
_DISTRIBUTION_COUNT = r"(\+?\d+(?:,\d{3})*)\s*(?:人次|人|份|条)?"
_PROFILE_LOW_SAMPLE_NOTE = "> `*` 该画像取值的样本量 < 5，均值不稳定，谨慎解读"
SCALE_COMPARISON_TITLE = "评分横向对比"
_QUALITATIVE_NOTICE = "> 以下统计仅用于理解本次定性样本，不作总体推断。"
_QUALITATIVE_NOTICE_RE = re.compile(
    r"^\s*>\s*.*(?:不[宜能可得]?(?:用于|进行|作[出]?)?(?:任何)?总体(?:推断|推论|外推)"
    r"|仅(?:反映|代表|适用(?:于)?|用于理解)本次(?:的)?定性样本|(?:不[能可宜]|不可直接)外推(?:至|到)总体)"
)
SCALE_SCOPE_LIMIT = (
    "当前版本只能按已确认的样本范围比较同一 Part、同一量程的量表题。"
    "所请求的题目、分组或统计指标缺少可核验的数据。"
)


def scale_options(distributions: list[dict], plan: dict, comparison_catalog=(), *, part_title="") -> dict:
    """Bind selectable IDs to a confirmed Part and column, including older snapshots."""
    options = {}
    collisions = set()
    for dist in distributions:
        index = dist["col_index"]
        candidates = [
            (ordinal, f"Part {ordinal} {part.get('name', '')}".strip())
            for ordinal, part in enumerate(plan.get("parts") or [], 1)
            if index in (part.get("column_indexes") or [])
            and part.get("name") == dist["part_name"]
            and dist.get("part_index", ordinal) == ordinal
        ]
        if len(candidates) != 1:
            continue
        ordinal, title = candidates[0]
        if part_title and title != part_title:
            continue
        key = f"p{ordinal}-q{index}"
        if key in options:
            collisions.add(key)
        aliases = {
            alias
            for group in comparison_catalog for member in group.get("members", [])
            if member.get("column_index") == index and member.get("name") == dist["question_name"]
            for alias in member.get("aliases", [])
        }
        options[key] = {"part": title, "dist": dist, "aliases": sorted(aliases)}
    return {key: item for key, item in options.items() if key not in collisions}


def describe_scale_options(options: dict, *, include_capabilities=False) -> str:
    catalog = []
    for key, item in options.items():
        dist = item["dist"]
        entry = {
            "id": key, "part": item["part"], "question": dist["question_name"],
            "short_label": dist["short_label"], "aliases": item["aliases"],
        }
        if include_capabilities:
            entry.update(
                scale=f"{dist['scale_min']:g}–{dist['scale_max']:g}",
                boxplot=bool(dist["boxplot_eligible"]), rating_stacked=bool(dist["counts"]),
            )
        catalog.append(entry)
    return json.dumps(catalog, ensure_ascii=False, separators=(",", ":"))


def parse_scale_selection(spec, options: dict, *, minimum=2) -> list[dict]:
    if (not isinstance(spec, list) or len(spec) < minimum
            or any(not isinstance(key, str) or key not in options for key in spec)
            or len(set(spec)) != len(spec)):
        raise ValueError(SCALE_SCOPE_LIMIT)
    selected = [options[key] for key in spec]
    ranges = {(item["part"], item["dist"]["scale_min"], item["dist"]["scale_max"]) for item in selected}
    if len(ranges) != 1:
        raise ValueError(SCALE_SCOPE_LIMIT)
    return selected


def scale_selection_from_labels(labels, path, options):
    """Resolve a writer's comparison labels without accepting any of its values."""
    def normalize(text):
        return re.sub(r"[\W_]+", "", text.casefold())

    def candidates(label, entries):
        key = normalize(label)
        exact, abbreviated = [], []
        for question_id, item in entries:
            dist = item["dist"]
            names = [normalize(name) for name in [dist["question_name"], dist["short_label"], *item["aliases"]]]
            if key and key in names:
                exact.append(question_id)
            elif len(key) >= 2 and any(key in name for name in names):
                abbreviated.append(question_id)
        return exact or abbreviated

    parts = {item["part"] for item in options.values()}
    scoped_parts = {part for part in parts if any(normalize(part) == normalize(heading) for heading in path)}
    selections = []
    for part in scoped_parts or parts:
        entries = [(key, item) for key, item in options.items() if item["part"] == part]
        matches = [candidates(label, entries) for label in labels]
        if all(len(match) == 1 for match in matches):
            try:
                selections.append(parse_scale_selection([match[0] for match in matches], options))
            except ValueError:
                continue
    return selections[0] if len(selections) == 1 else []


def parse_partial_stats_spec(raw: str, options: dict) -> dict:
    """Accept only IDs and display options. The intent parser has no numeric output fields."""
    text = re.sub(r"\A\s*\x60{3}(?:json)?\s*|\s*\x60{3}\s*\Z", "", raw.strip(), flags=re.I)
    spec = json.loads(text)
    if spec in ({"action": "unchanged"}, {"action": "unsupported"}):
        return spec
    if (not isinstance(spec, dict) or spec.keys() != {"action", "question_ids", "keep_single", "keep_cross"}
            or spec["action"] != "combine"
            or type(spec["keep_single"]) is not bool or type(spec["keep_cross"]) is not bool):
        raise ValueError("统计重做意图未通过校验")
    selection = parse_scale_selection(spec["question_ids"], options)
    if not all(item["dist"]["counts"] for item in selection):
        raise ValueError(SCALE_SCOPE_LIMIT)
    return spec


def _markdown_cell(text: str) -> str:
    # Entities preserve literal punctuation without introducing table delimiters or HTML.
    return re.sub(r"[&|<>*_\x60~\[\]\\]", lambda match: f"&#{ord(match[0])};", " ".join(text.split()))


def _comparison_labels(distributions, *, full_names=False):
    short_labels = [dist["short_label"] or dist["question_name"] for dist in distributions]
    if not full_names and len(set(short_labels)) == len(short_labels):
        return short_labels
    return [dist["question_name"] for dist in distributions]


def render_scale_comparison(selected: list[dict], *, full_names=False) -> str:
    """Build the same data table for partial reports and follow-up answers."""
    distributions = [item["dist"] for item in selected]
    scores = sorted(distributions[0]["counts"], key=float)
    if not all(set(dist["counts"]) == set(scores) for dist in distributions):
        scores = []
    names = _comparison_labels(distributions, full_names=full_names)
    if len(set(names)) != len(names):
        raise ValueError(SCALE_SCOPE_LIMIT)
    headers = ["量表题目", "均值", "中位数", "标准差", "有效回答", *(f"{score} 分" for score in scores)]
    rows = [headers, ["---"] * len(headers)]
    for name, dist in zip(names, distributions):
        counts, n = dist["counts"], dist["n"]
        sd = dist.get("stddev")
        if sd is None and counts and sum(counts.values()) == n:
            mean = math.fsum(float(score) * count for score, count in counts.items()) / n
            sd = math.sqrt(math.fsum(count * (float(score) - mean) ** 2 for score, count in counts.items()) / n)
        rows.append([
            _markdown_cell(name), f"{dist['mean']:.2f}", f"{dist['median']:g}",
            "—" if sd is None else f"{sd:.2f}", str(n),
            *(f"{counts[score]} ({100 * counts[score] / n:.1f}%)" for score in scores),
        ])
    return "\n".join("| " + " | ".join(row) + " |" for row in rows)


def _split_markdown_row(line: str) -> list[str]:
    row = re.sub(r"^\||(?<!\\)\|$", "", line.strip())
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", row)]


def _distribution_text(cell: str) -> str:
    return unescape(cell).strip().strip("*_`").strip()


def _distribution_value(text: str) -> tuple[Decimal | None, int | None]:
    count = None
    if match := re.fullmatch(rf"{_DISTRIBUTION_COUNT}\s*[(（]\s*{_DISTRIBUTION_PCT}\s*[)）]", text):
        count, pct = match.groups()
    elif match := re.fullmatch(rf"{_DISTRIBUTION_PCT}(?:\s*[(（]\s*{_DISTRIBUTION_COUNT}[)）])?", text):
        pct, count = match.groups()
    else:
        return None, None
    return Decimal(pct), int(count.replace(",", "")) if count is not None else None


def is_category_rollup_note(text: str) -> bool:
    text = text.strip().removeprefix(">").strip()
    if text == CATEGORY_ROLLUP_NOTE:
        return True
    return bool(re.fullmatch(
        rf"{re.escape(_ROLLUP_NOTICE)}（共 \d+ 项，合计 \d+(?:\.\d+)?%）{re.escape(_ROLLUP_SUFFIX)}", text,
    ))


def category_rollup(headers: list[str], rows: list[list[str]], *, context: str = "") -> dict | None:
    """Describe a display-only rollup for a single distribution, with source row positions."""
    labels = [_distribution_text(header) for header in headers]
    if not 2 <= len(labels) <= 3 or not _CATEGORY_HEADER.fullmatch(labels[0]):
        return None
    if _COMPARE_CONTEXT.search(_distribution_text(context)):
        return None
    pct_columns = [i for i, label in enumerate(labels[1:], 1) if _SHARE_HEADER.fullmatch(label)]
    count_columns = [i for i, label in enumerate(labels[1:], 1) if _COUNT_HEADER.fullmatch(label)]
    if len(labels) == 2 and _OVERALL_HEADER.fullmatch(labels[1]):
        pct_columns = [1]
    if len(pct_columns) != 1 or len(count_columns) != len(labels) - 2:
        return None
    if any(len(row) != len(labels) for row in rows):
        return None
    names = [_distribution_text(row[0]) for row in rows]
    options = [i for i, name in enumerate(names) if not _TOTAL_ROW.fullmatch(name)]
    if not options or any(not names[i] for i in options):
        return None
    if all(_SCORE_VALUE.fullmatch(names[i]) for i in options) and (
        labels[0] == "取值" or all(names[i].endswith("分") for i in options)
        or re.search(r"评分|打分|量表|均分", context)
    ):
        return None
    pct_at = pct_columns[0]
    count_at = count_columns[0] if count_columns else None
    values = {i: _distribution_value(_distribution_text(rows[i][pct_at])) for i in options}
    if any(pct is None or pct > 100 for pct, _ in values.values()):
        return None
    absorbed = [i for i, (pct, _) in values.items() if pct < _LOW_SHARE]
    if len(absorbed) < 2:
        return None
    label = _LOW_SHARE_OTHER if any(names[i] == _OTHER and values[i][0] >= _LOW_SHARE for i in options) else _OTHER
    pct = sum(values[i][0] for i in absorbed).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    counts = [values[i][1] for i in absorbed]
    if count_at is not None:
        count_matches = [re.fullmatch(_DISTRIBUTION_COUNT, _distribution_text(rows[i][count_at])) for i in absorbed]
        counts = [int(match[1].replace(",", "")) if match else None for match in count_matches]
    count = sum(counts) if None not in counts else None
    row = [""] * len(labels)
    row[0], row[pct_at] = label, f"{pct}%"
    if count_at is not None:
        row[count_at] = str(count) if count is not None else "—"
    elif count is not None:
        row[pct_at] += f" ({count})"
    return {
        "absorbed": absorbed, "row": row, "label": label, "pct": float(pct), "count": count,
        "note": f"{_ROLLUP_NOTICE}（共 {len(absorbed)} 项，合计 {pct}%）{_ROLLUP_SUFFIX}",
    }


def _table_at(lines: list[str], index: int) -> tuple[dict | None, int]:
    if (
        index + 1 >= len(lines)
        or "|" not in lines[index]
        or lines[index].lstrip().startswith(("#", ">"))
    ):
        return None, index + 1
    headers = _split_markdown_row(lines[index])
    separators = _split_markdown_row(lines[index + 1])
    if len(headers) != len(separators) or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in separators):
        return None, index + 1
    table_lines = [lines[index], lines[index + 1]]
    cursor = index + 2
    while cursor < len(lines) and "|" in lines[cursor] and not lines[cursor].lstrip().startswith(("#", ">")):
        table_lines.append(lines[cursor])
        cursor += 1
    return {
        "headers": headers,
        "rows": [_split_markdown_row(line) for line in table_lines[2:]],
        "markdown": "\n".join(table_lines),
    }, cursor


def fold_categorical_tables(markdown: str, *, title: str = "") -> str:
    """Project report Markdown without changing the raw statistics or fenced examples."""
    lines = markdown.split("\n")
    result = []
    fence = ""
    heading, caption = title, ""
    index = 0
    changed = False
    while index < len(lines):
        line = lines[index]
        marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$", line)
        if marker:
            token, tail = marker.groups()
            if not fence:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not tail.strip():
                fence = ""
        if fence or marker or line.startswith(("    ", "\t")):
            result.append(line)
            index += 1
            continue
        if match := re.match(r"^ {0,3}#{1,6}\s+(.+)$", line):
            heading, caption = match[1], ""
        elif re.fullmatch(r"\s*\*\*.+\*\*\s*", line):
            caption = line.strip()
        table, end = _table_at(lines, index)
        if table is None:
            result.append(line)
            index += 1
            continue
        below = end
        while below < len(lines) and not lines[below].strip():
            below += 1
        following = lines[below] if below < len(lines) else ""
        context = f"{heading}\n{_distribution_text(caption)}"
        rollup = None if is_category_rollup_note(following) else category_rollup(
            table["headers"], table["rows"], context=context,
        )
        if rollup:
            excluded = set(rollup["absorbed"])
            rows = [table["headers"], _split_markdown_row(lines[index + 1])]
            rows.extend(row for pos, row in enumerate(table["rows"]) if pos not in excluded)
            rows.append(rollup["row"])
            # Word's table reader expects outer pipes even when the source Markdown omits them.
            result.extend("| " + " | ".join(row) + " |" for row in rows)
            result.extend(["", "> " + rollup["note"]])
            if end < len(lines) and lines[end].strip():
                result.append("")
            changed = True
        else:
            result.extend(lines[index:end])
        index, caption = end, ""
    return "\n".join(result) if changed else markdown


def _parse_qualitative_stats(stats_md: str) -> tuple[list[str], list[dict]]:
    """提取画像概览及各 Part 的客观题统计，保留同题的全部统计表。"""
    lines = str(stats_md or "").splitlines()
    part_order: list[str] = []
    sections: list[dict] = []
    current_part = ""
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        part_match = _PART_HEADING_RE.match(stripped)
        if part_match:
            current_part = part_match.group(1).strip()
            if current_part not in part_order:
                part_order.append(current_part)
            index += 1
            continue
        if stripped == "## 画像维度概览":
            current_part = "__profile__"
            index += 1
            continue
        question_match = _QUESTION_HEADING_RE.match(stripped)
        if not question_match:
            index += 1
            continue

        title = question_match.group(1).strip()
        cursor = index + 1
        body: list[str] = []
        while cursor < len(lines):
            candidate = lines[cursor].strip()
            if candidate.startswith("## ") or candidate.startswith("### "):
                break
            body.append(lines[cursor])
            cursor += 1

        tables: list[dict] = []
        notes: list[str] = []
        table_index = 0
        while table_index < len(body):
            table, next_index = _table_at(body, table_index)
            if table:
                label_lines: list[str] = []
                back = table_index - 1
                while back >= 0 and not body[back].strip():
                    back -= 1
                if back >= 0 and body[back].strip().startswith("**"):
                    label_lines.append(body[back].strip())
                table["label"] = "\n".join(label_lines)
                tables.append(table)
                table_index = next_index
                continue
            text = body[table_index].strip()
            if (
                text.startswith("- 均值:")
                or text.startswith("- 有效数字回答:")
                or text.startswith("- 非数字回答")
                or text.startswith("（共 ")
                or text.startswith("> `*`")
                or text.startswith("> （矩阵题")
            ):
                notes.append(text)
            table_index += 1

        if tables:
            sections.append({
                "part": current_part,
                "title": title,
                "tables": tables,
                "notes": notes,
            })
        index = cursor
    return part_order, sections


def _cell_percent(cell: str) -> float | None:
    match = _PERCENT_RE.search(str(cell or ""))
    return float(match.group(1)) if match else None


def _cell_number(cell: str) -> float | None:
    match = _NUMBER_RE.search(str(cell or "").replace("*", ""))
    return float(match.group(0)) if match else None


def _sample_size(table: dict, row: list[str]) -> float | None:
    headers = table.get("headers") or []
    for token in ("样本量", "该画像总计", "回答人数"):
        for position, header in enumerate(headers):
            if token in header and position < len(row):
                return _cell_number(row[position])
    return None


def _cross_table_is_meaningful(table: dict) -> bool:
    """只展示样本量尚可且描述性差异达到 15 个百分点的交叉表。"""
    headers = table.get("headers") or []
    rows = table.get("rows") or []
    if "均值" in headers:
        mean_index = headers.index("均值")
        means = [
            _cell_number(row[mean_index])
            for row in rows
            if mean_index < len(row) and (_sample_size(table, row) or 0) >= 5
        ]
        means = [value for value in means if value is not None]
        return len(means) >= 2 and max(means) - min(means) >= 0.5

    eligible = [row for row in rows if (_sample_size(table, row) or 0) >= 5]
    if len(eligible) < 2:
        return False
    for position in range(1, len(headers)):
        values = [
            _cell_percent(row[position])
            for row in eligible
            if position < len(row)
        ]
        values = [value for value in values if value is not None]
        if len(values) >= 2 and max(values) - min(values) >= 15:
            return True
    return False


def _render_profile_mean_comparison(tables, names):
    """Align profile values across questions and preserve the original sample sizes."""
    series = []
    for table in tables:
        headers = table["headers"]
        if "样本量" not in headers:
            return []
        sample_at, mean_at = headers.index("样本量"), headers.index("均值")
        values = {}
        for row in table["rows"]:
            if len(row) != len(headers) or not row[0] or row[0] in values:
                return []
            sample, mean = row[sample_at], row[mean_at]
            if not re.fullmatch(r"\d+\*?", sample) or not _NUMBER_RE.fullmatch(mean):
                return []
            values[row[0]] = (sample, f"{float(mean):.2f}")
        if not values:
            return []
        series.append(values)

    profiles = list(dict.fromkeys(profile for values in series for profile in values))
    aligned = [[values.get(profile, ("—", "—")) for values in series] for profile in profiles]
    shared_sample = all(len({sample.rstrip("*") for sample, _ in row}) == 1 for row in aligned)
    headers = [tables[0]["headers"][0]]
    if shared_sample:
        headers.append("样本量")
    for name in map(_markdown_cell, names):
        if not shared_sample:
            headers.append(f"样本量（{name}）")
        headers.append(f"{name} 均值")

    rows = [headers, ["---"] * len(headers)]
    for profile, row in zip(profiles, aligned):
        if shared_sample:
            sample = max((sample for sample, _ in row), key=len)
            rows.append([profile, sample, *(mean for _, mean in row)])
        else:
            rows.append([profile, *(cell for pair in row for cell in pair)])
    lines = ["| " + " | ".join(row) + " |" for row in rows]
    if any(sample.endswith("*") for row in aligned for sample, _ in row):
        lines.extend(["", _PROFILE_LOW_SAMPLE_NOTE])
    return lines


def _comparison_cross_tables(selected, sections):
    by_label = {}
    for item in selected:
        dist = item["dist"]
        section = sections.get(dist["question_name"]) if not dist.get("matrix_group") else None
        if section:
            for table in section["tables"][1:]:
                if table["label"] and "均值" in table["headers"]:
                    by_label.setdefault(table["label"], []).append((section["title"], table))
    return by_label


def _default_scale_comparisons(options, comparison_catalog):
    """Group within one Part without joining overlapping semantic groups."""
    if not options:
        return []
    by_column = {item["dist"]["col_index"]: item for item in options}
    matrices = {}
    for index, item in by_column.items():
        if matrix := item["dist"].get("matrix_group"):
            matrices.setdefault(matrix, []).append(index)
    groups = list(matrices.items())
    groups.extend(
        (group.get("metric") or "量表均值", [member.get("column_index") for member in group.get("members", [])])
        for group in comparison_catalog
    )
    used = set()
    comparisons = []
    label_counts = Counter(item["dist"]["short_label"] or item["dist"]["question_name"] for item in options)
    for title, indexes in groups:
        by_range = {}
        for index in dict.fromkeys(indexes):
            if index in used or index not in by_column:
                continue
            item = by_column[index]
            dist = item["dist"]
            counts = dist["counts"]
            if counts and dist["n"] > 0 and sum(counts.values()) == dist["n"]:
                key = (dist["scale_min"], dist["scale_max"], frozenset(counts))
                by_range.setdefault(key, []).append(item)
        for (lo, hi, _), selection in by_range.items():
            if len(selection) < 2:
                continue
            distributions = [item["dist"] for item in selection]
            full_names = any(label_counts[label] > 1 for label in _comparison_labels(distributions))
            labels = _comparison_labels(distributions, full_names=full_names)
            if len(set(map(_markdown_cell, labels))) != len(labels):
                continue
            used.update(dist["col_index"] for dist in distributions)
            comparisons.append((f"{title}（{lo:g}–{hi:g} 分）", selection, full_names))
    return comparisons


def render_qualitative_stats_by_part(
    stats_md: str,
    plan: dict | None = None,
    *,
    comparison: tuple[dict, list[dict]] | None = None,
    scale_distributions: list[dict] | None = None,
    comparison_catalog=(),
) -> dict[str, str]:
    """为定性报告生成轻量的 Part 内辅助统计；不生成图表。"""
    part_order, sections = _parse_qualitative_stats(stats_md)
    if comparison and comparison[1][0]["part"] not in part_order:
        part_order.append(comparison[1][0]["part"])
    scale_by_part = {}
    for item in scale_options(scale_distributions or [], plan or {}).values():
        scale_by_part.setdefault(item["part"], []).append(item)
    default_comparisons = {
        part: groups for part, options in scale_by_part.items()
        if (groups := _default_scale_comparisons(options, comparison_catalog))
    }
    part_order.extend(part for part in default_comparisons if part not in part_order)
    if not part_order:
        return {}
    first_part = part_order[0]
    grouped: dict[str, list[dict]] = {part: [] for part in part_order}
    seen: set[tuple[str, str]] = set()
    for section in sections:
        part = first_part if section["part"] == "__profile__" else section["part"]
        if part not in grouped:
            continue
        key = (part, section["title"])
        if key in seen:
            continue
        seen.add(key)
        grouped[part].append(section)

    rendered: dict[str, str] = {}
    explicit_cross_tabs = json.dumps(
        (plan or {}).get("cross_tabs") or [], ensure_ascii=False,
    )
    for part, part_sections in grouped.items():
        if comparison and comparison[1][0]["part"] == part:
            spec, selection = comparison
            comparisons = [("", selection, False)]
        else:
            spec = {"keep_cross": True}
            comparisons = default_comparisons.get(part, [])
            selection = [item for _, selected, _ in comparisons for item in selected]
        selected_names = {item["dist"]["question_name"] for item in selection if not item["dist"].get("matrix_group")}
        matrix_rows = {}
        for item in selection:
            dist = item["dist"]
            if dist.get("matrix_group"):
                matrix_rows.setdefault(dist["matrix_group"], set()).add(dist["short_label"])
        if not part_sections and not selection:
            continue
        lines = [_QUALITATIVE_NOTICE]
        title_counts = Counter(label for label, _, _ in comparisons)
        member_sections = {section["title"]: section for section in part_sections if section["part"] == part}
        merged_cross_ids, visible_cross_ids = set(), set()
        for label, selected, full_names in comparisons:
            title = SCALE_COMPARISON_TITLE
            if len(comparisons) > 1:
                if title_counts[label] > 1:
                    first = selected[0]["dist"]
                    first_label = first["question_name"] if full_names else first["short_label"] or first["question_name"]
                    label += f" · {first_label}"
                title += f"｜{_markdown_cell(label)}"
            lines.extend(["", f"**{title}**", "", render_scale_comparison(selected, full_names=full_names)])
            if not spec.get("keep_cross"):
                continue
            names = _comparison_labels([item["dist"] for item in selected], full_names=full_names)
            for cross_label, entries in _comparison_cross_tables(selected, member_sections).items():
                if not any(title in explicit_cross_tabs or _cross_table_is_meaningful(table) for title, table in entries):
                    continue
                table_ids = {id(table) for _, table in entries}
                if len(entries) == len(selected) == len({title for title, _ in entries}):
                    merged = _render_profile_mean_comparison([table for _, table in entries], names)
                    if merged:
                        lines.extend(["", cross_label, "", *merged])
                        merged_cross_ids.update(table_ids)
                        continue
                visible_cross_ids.update(table_ids)
        for section in part_sections:
            title = section["title"]
            notes = section.get("notes") or []
            single_table = section["tables"][0]["markdown"]
            selected_section = section["part"] == part and (title in selected_names or title in matrix_rows)
            if selected_section and not spec.get("keep_single"):
                if title in selected_names:
                    single_table = ""
                else:
                    header, separator, *rows = single_table.splitlines()
                    selected_rows = {
                        label.replace("|", r"\|").replace("\n", " ").strip() for label in matrix_rows[title]
                    }
                    labels = [re.split(r"(?<!\\)\|", row.strip()[1:], maxsplit=1)[0].strip() for row in rows]
                    label_counts = Counter(labels)
                    rows = [row for row, label in zip(rows, labels)
                            if label not in selected_rows or label_counts[label] != 1]
                    single_table = "\n".join([header, separator, *rows]) if rows else ""
            cross_tables = [
                table for table in section["tables"][1:]
                if (
                    id(table) not in merged_cross_ids
                    and (not selected_section or spec.get("keep_cross"))
                    and (id(table) in visible_cross_ids or title in explicit_cross_tabs or _cross_table_is_meaningful(table))
                )
            ]
            if not single_table and not cross_tables:
                continue
            lines.extend(["", f"**{title}**", ""])
            if single_table:
                for note in notes:
                    if note.startswith("- 均值:") or note.startswith("- 有效数字回答:"):
                        lines.append(note)
                if any(note.startswith("- 均值:") for note in notes):
                    lines.append("")
                lines.append(single_table)
            for table in cross_tables:
                if table.get("label"):
                    lines.extend(["", table["label"]])
                lines.extend(["", table["markdown"]])
            low_sample_notes = [note for note in notes if note.startswith("> `*`")]
            if cross_tables and low_sample_notes:
                lines.extend(["", low_sample_notes[-1]])
        rendered[part] = "\n".join(lines).rstrip()
    return rendered


def inject_qualitative_stats(
    report_md: str,
    stats_md: str,
    plan: dict | None = None,
    *,
    blocks: dict[str, str] | None = None,
    scale_distributions: list[dict] | None = None,
    comparison_catalog=(),
) -> str:
    """将辅助统计插入对应 Part 的本节总结之后，缺少总结时紧接 Part 标题。"""
    if blocks is None:
        blocks = render_qualitative_stats_by_part(
            stats_md, plan, scale_distributions=scale_distributions, comparison_catalog=comparison_catalog,
        )
    if not blocks:
        return report_md
    lines = str(report_md or "").splitlines()
    for part, block in blocks.items():
        heading = f"## {part}"
        try:
            start = next(index for index, line in enumerate(lines) if line.strip() == heading)
        except StopIteration:
            continue
        end = next(
            (index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")),
            len(lines),
        )
        # A writer may put the same caveat on either side of the insertion point.
        # Keep quoted examples inside fenced code intact.
        part_lines = []
        fence = ""
        for line in lines[start + 1:end]:
            marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$", line)
            if marker:
                token, tail = marker.groups()
                if not fence:
                    fence = token
                elif token[0] == fence[0] and len(token) >= len(fence) and not tail.strip():
                    fence = ""
            if fence or not _QUALITATIVE_NOTICE_RE.match(line):
                part_lines.append(line)
        lines[start + 1:end] = part_lines
        end = start + 1 + len(part_lines)
        insert_at = start + 1
        summary_index = next(
            (
                index for index in range(start + 1, end)
                if lines[index].strip().startswith("**本节总结")
            ),
            None,
        )
        if summary_index is not None:
            insert_at = next(
                (
                    index for index in range(summary_index + 1, end)
                    if (
                        lines[index].strip().startswith("### ")
                        or (
                            lines[index].strip().startswith("**")
                            and not lines[index].strip().startswith("**本节总结")
                        )
                    )
                ),
                end,
            )
        insertion = ["", block, ""]
        lines[insert_at:insert_at] = insertion
    return "\n".join(lines).strip()


def render_stats_appendix(blocks: list[dict], stats_source: str, *, fold: bool = True) -> str:
    """每道客观题固定输出统计表，不交给 AI 决定是否展示。"""
    valid = [block for block in blocks if block.get("table_markdown")]
    if not valid:
        return ""
    source_text = (
        "专业跑数表（正式统计口径）"
        if stats_source == "external_crosstab"
        else "平台 Python 自动计算"
    )
    lines = [
        "## 完整统计附录",
        "",
        f"> 统计来源：{source_text}。每道客观题均提供统计表。",
    ]
    current_part = None
    for block in valid:
        part = str(block.get("part") or "").strip()
        if part and part != current_part:
            lines.extend(["", f"### {part}"])
            current_part = part
        heading = "####" if part else "###"
        lines.extend(["", f"{heading} {block.get('title') or '未命名题目'}", ""])
        table = str(block["table_markdown"]).strip()
        lines.append(fold_categorical_tables(table, title=str(block.get("title") or "")) if fold else table)
    return "\n".join(lines).rstrip()
