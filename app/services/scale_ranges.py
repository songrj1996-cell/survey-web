"""问卷导入与方案确认共用的量表量程推断。"""

from collections.abc import Iterable, Sequence
from itertools import islice
from math import isfinite

from survey_stats import _parse_scale_number

ScaleRange = tuple[int | float, int | float]


def _score_bounds(values: Iterable[object]) -> ScaleRange | None:
    low = high = None
    for value in values:
        score = _parse_scale_number(str(value))
        if score is None:
            continue
        if score.is_integer():
            score = int(score)
        low = score if low is None else min(low, score)
        high = score if high is None else max(high, score)
    return (low, high) if low is not None and high is not None else None


def infer_scale_range(
    values: Iterable[object], *, options: Sequence[str] = (),
) -> ScaleRange:
    """优先使用数值选项，否则按统计时相同的评分解析规则扫描回答。"""
    declared = _score_bounds(options)
    if declared and declared[0] < declared[1]:
        return declared
    observed = _score_bounds(values)
    if observed and observed[0] < observed[1]:
        return observed

    # 无回答或只有一种分数时，默认五级，并容纳实际出现的零分或高分。
    score = observed[0] if observed else 1
    return min(1, score), max(5, len(options), score)


def _valid_bound(value) -> bool:
    return type(value) is int or (type(value) is float and isfinite(value))


def fill_missing_scale_ranges(rows: list, columns: list[dict]) -> dict[int, ScaleRange]:
    """原地补齐逻辑题量程，返回需同步到旧方案的原始列及其量程。"""
    repaired = {}
    for column in columns:
        if column.get("role") not in ("scale", "matrix_scale"):
            continue
        low, high = column.get("scale_min"), column.get("scale_max")
        has_low, has_high = _valid_bound(low), _valid_bound(high)
        if has_low and has_high and low < high:
            continue

        indexes = column.get("column_indexes") or [column.get("column_index", column.get("index"))]
        indexes = [i for i in indexes if type(i) is int and i >= 0]
        scores = (
            row[i] for row in islice(rows, 1, None) if isinstance(row, (list, tuple))
            for i in indexes if i < len(row)
        )
        inferred_low, inferred_high = infer_scale_range(scores)
        # 只有一端有效时可向外扩展范围，不能截掉实际出现的分数。
        if has_low and not has_high:
            inferred_low = min(low, inferred_low)
        if has_high and not has_low:
            inferred_high = max(high, inferred_high)
        column["scale_min"], column["scale_max"] = inferred_low, inferred_high
        for index in indexes:
            repaired[index] = (inferred_low, inferred_high)
    return repaired
