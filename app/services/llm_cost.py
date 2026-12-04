"""Model catalog estimates and frozen usage costs."""
from decimal import Decimal, DecimalException
from pathlib import Path
from threading import Lock

from app.core import config
from app.storage import llm_model_catalog_sync

TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")
USAGE_FIELDS = (*TOKEN_FIELDS, "call_count", "usage_reported_call_count", "usage_missing_call_count")

_price_lock = Lock()
_price_cache_key = None
_price_cache = {}


def catalog_prices() -> dict:
    """Read each on-disk revision once, including invalid revisions."""
    global _price_cache_key, _price_cache
    if config.LLM_PRICE_CURRENCY != "USD":
        return {}
    path = Path(config.LLM_MODEL_CATALOG_SYNC_FILE)
    with _price_lock:
        try:
            stat = path.stat()
        except OSError:
            _price_cache_key, _price_cache = None, {}
            return _price_cache
        key = (path, stat.st_mtime_ns, stat.st_size)
        if key == _price_cache_key:
            return _price_cache
        try:
            models = llm_model_catalog_sync.read_document()["models"]
        except (llm_model_catalog_sync.CatalogStorageError, OSError, ValueError):
            models = {}
        prices = {}
        for model, entry in models.items():
            if entry["manual_price"] is not None:
                prices[model] = (entry["manual_price"], "manual")
            elif entry["interface"]["average_price"] is not None:
                prices[model] = (entry["interface"]["average_price"], "interface_average")
        _price_cache_key, _price_cache = key, prices
        return prices


def token_count(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _usd_decimal(value) -> Decimal | None:
    if type(value) not in (int, float):
        return None
    amount = Decimal(str(value))
    return amount if amount.is_finite() and amount >= 0 else None


def calculate_cost(total_tokens: int, unit_price, unit_tokens: int) -> float | None:
    price = _usd_decimal(unit_price)
    if price is None:
        return None
    try:
        return float(round(Decimal(total_tokens) * price / Decimal(unit_tokens), 6))
    except (DecimalException, OverflowError):
        return None


def sum_costs(values) -> float | None:
    amounts = [amount for value in values if (amount := _usd_decimal(value)) is not None]
    return float(round(sum(amounts), 6)) if amounts else None


def add_attempt_usage(entries, key, *, model, response_model="", usage=None, incomplete, **metadata):
    row = entries.setdefault(key, {"model": model, "response_models": [], **metadata,
                                   **dict.fromkeys(USAGE_FIELDS, 0)})
    if response_model and response_model not in row["response_models"]:
        row["response_models"].append(response_model)
    row["call_count"] += 1
    row["usage_missing_call_count"] += int(incomplete)
    if usage is not None:
        row["usage_reported_call_count"] += 1
        for field in TOKEN_FIELDS:
            row[field] += token_count(usage.get(field))


def price_usage(row: dict, prices: dict) -> dict:
    price, source = prices.get(row["model"], (None, None))
    if price is None:
        aliases = {prices[alias] for alias in row["response_models"] if alias in prices}
        if len(aliases) == 1:
            price, source = next(iter(aliases))
    unit = config.LLM_PRICE_UNIT_TOKENS
    # A partial response with no recorded tokens is unknown rather than free.
    cost = (calculate_cost(row["total_tokens"], price, unit)
            if row["usage_reported_call_count"] and (row["total_tokens"] or not row["usage_missing_call_count"])
            else None)
    return {
        **row,
        "response_models": list(row["response_models"]),
        "unit_price_usd": price,
        "price_source": source,
        "price_unit_tokens": unit,
        "estimated_cost_usd": cost,
        "cost_incomplete": cost is None or bool(row["usage_missing_call_count"]),
    }


def price_attempt_groups(rows, prices: dict, *, task=False) -> dict:
    # Combine aliases carrying the same quote before rounding, preserving distinct quotes.
    lots = {}
    for row in rows:
        model = row["model"]
        group = (model, row["model_task_key"], row["fallback"]) if task else model
        priced = price_usage(row, prices)
        key = (group, priced["unit_price_usd"], priced["price_source"])
        previous = lots.get(key)
        if previous is None:
            lots[key] = priced
        else:
            combined = merge_model_usage({key: previous}, {key: priced})[key]
            if combined["estimated_cost_usd"] is not None:
                combined["estimated_cost_usd"] = calculate_cost(
                    combined["total_tokens"], combined["unit_price_usd"], combined["price_unit_tokens"],
                )
            lots[key] = combined
    groups = {}
    for (group, _, _), row in lots.items():
        if group in groups:
            row = merge_model_usage({group: groups[group]}, {group: row})[group]
        groups[group] = row
    return groups


def cost_summary(rows, *, extra_incomplete=False) -> dict:
    rows = list(rows)
    models = {row.get("model") for row in rows}
    priced = {row.get("model") for row in rows
              if row.get("unit_price_usd") is not None or row.get("estimated_cost_usd") is not None}
    cost = sum_costs(row.get("estimated_cost_usd") for row in rows)
    incomplete = extra_incomplete or any(row.get("cost_incomplete", True) for row in rows)
    status = "estimated"
    if not priced:
        status = "price_missing"
    elif incomplete:
        status = "partial"
    return {
        "currency": "USD",
        "price_unit_tokens": config.LLM_PRICE_UNIT_TOKENS,
        "estimated_cost_usd": cost,
        "cost_status": status,
        "cost_incomplete": incomplete,
        "priced_model_count": len(priced),
        "unpriced_model_count": len(models - priced),
        "pricing_method": "average_price_frozen",
    }


def record_cost(record: dict, prices: dict) -> tuple[list, dict]:
    frozen = record.get("model_usage_breakdown")
    summary = record.get("cost_summary")
    if isinstance(frozen, list) and isinstance(summary, dict):
        return frozen, summary
    if isinstance(frozen, list):
        return frozen, cost_summary(frozen)
    models = list(dict.fromkeys(model for model in record.get("models_used") or [] if isinstance(model, str) and model))
    summary = cost_summary([], extra_incomplete=bool(models or record.get("call_count")))
    if len(models) > 1:
        summary.update(cost_status="legacy_multi", pricing_method="legacy")
    elif len(models) == 1 and models[0] in prices:
        price, _ = prices[models[0]]
        missing = token_count(record.get("usage_missing_call_count"))
        total = token_count(record.get("total_tokens"))
        cost = calculate_cost(total, price, config.LLM_PRICE_UNIT_TOKENS) if total or not missing else None
        summary.update(estimated_cost_usd=cost, cost_status="legacy_single",
                       cost_incomplete=bool(missing) or cost is None,
                       priced_model_count=1, pricing_method="current_average_reference")
    elif models:
        summary["unpriced_model_count"] = len(models)
    return [], summary


def apply_phase_cost(phase: dict, model_usage: dict, *, extra_incomplete=False) -> None:
    summary = cost_summary(model_usage.values(), extra_incomplete=extra_incomplete or bool(phase.get("active_calls")))
    phase.update(model_usage=model_usage, **{field: summary[field] for field in (
        "estimated_cost_usd", "cost_status", "cost_incomplete",
    )})


def merge_model_usage(*groups: dict) -> dict:
    """Add frozen amounts. A model used at different prices has no single unit price."""
    merged = {}
    for group in groups:
        for model, row in group.items():
            previous = merged.get(model)
            if previous is None:
                merged[model] = dict(row)
                continue
            values = {field: token_count(previous.get(field)) + token_count(row.get(field)) for field in USAGE_FIELDS}
            values["response_models"] = list(dict.fromkeys([*previous.get("response_models", []), *row.get("response_models", [])]))
            for field in ("unit_price_usd", "price_unit_tokens", "price_source"):
                if previous.get(field) != row.get(field):
                    values[field] = None
            values["estimated_cost_usd"] = sum_costs((previous.get("estimated_cost_usd"), row.get("estimated_cost_usd")))
            values["cost_incomplete"] = previous.get("cost_incomplete", True) or row.get("cost_incomplete", True)
            previous.update(values)
    return merged


def cost_distribution(values: list) -> dict:
    """Linear interpolation over sorted complete task costs."""
    amounts = sorted(amount for value in values if (amount := _usd_decimal(value)) is not None)
    if not amounts:
        return dict.fromkeys(("avg_usd", "p50_usd", "p90_usd", "max_usd"))

    def percentile(fraction: str) -> float:
        position = (len(amounts) - 1) * Decimal(fraction)
        lower = int(position)
        upper = min(lower + 1, len(amounts) - 1)
        return float(round(amounts[lower] + (amounts[upper] - amounts[lower]) * (position - lower), 6))

    return {
        "avg_usd": float(round(sum(amounts) / len(amounts), 6)),
        "p50_usd": percentile("0.5"),
        "p90_usd": percentile("0.9"),
        "max_usd": float(amounts[-1]),
    }
