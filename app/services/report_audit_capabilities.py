"""Read interface capacity evidence without syncing or publishing model settings."""
from copy import deepcopy
from datetime import datetime

from app.core import config
from app.integrations.llm_model_catalog_client import capacity_values
from app.services.report_postwrite_inputs import fingerprint
from app.storage import llm_model_catalog_sync as catalog_storage


class CatalogCapacityError(ValueError):
    pass


def _stamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError
    except (ValueError, TypeError):
        raise CatalogCapacityError("接口容量缺少有效的同步时间，请先同步模型目录") from None
    return value


def catalog_route(strategy, *, model, reasoning):
    """Only input/output *capabilities* come from the interface, never budgets."""
    if not isinstance(strategy, dict):
        raise CatalogCapacityError("核验阶段执行策略必须为对象")
    if any(key in strategy for key in ("context_tokens", "model_output_tokens", "calibration_id", "capacity_evidence", "capacity_source")):
        raise CatalogCapacityError("接口容量模式不能手填容量或校准记录，请移除旧容量字段")
    if strategy.get("model", model) != model or strategy.get("reasoning", reasoning) != reasoning:
        raise CatalogCapacityError("核验阶段模型或推理配置不一致")
    try:
        document = catalog_storage.read_document()
    except catalog_storage.CatalogStorageError as exc:
        raise CatalogCapacityError(str(exc)) from exc
    if document.get("source_url") != config.LLM_MODEL_CATALOG_SYNC_URL:
        raise CatalogCapacityError("接口容量来源与当前模型目录接口不一致，请重新同步")
    synced_at = _stamp(document.get("last_success_at"))
    entry = document.get("models", {}).get(model)
    if not entry or entry.get("missing_since"):
        raise CatalogCapacityError("当前模型尚无可用接口容量或已从接口移除，请先同步模型目录")
    seen_at = _stamp(entry.get("last_seen_at"))
    values, anomaly = capacity_values(entry["interface"])
    context, maximum = values["context_tokens"], values["max_output_tokens"]
    if anomaly or context is None or maximum is None:
        raise CatalogCapacityError("接口输入或最大输出容量缺失或异常；不会使用max_tokens推断")
    output = strategy.get("output_tokens")
    if type(output) is not int or not 0 < output <= maximum:
        raise CatalogCapacityError("本次输出预算必须为正整数且不超过接口最大输出")
    evidence = {"source": "catalog", "source_url_hash": fingerprint(document["source_url"]),
                "model": model, "max_input_tokens": context, "max_output_tokens": maximum,
                "last_success_at": synced_at, "model_last_seen_at": seen_at}
    evidence["capacity_hash"] = fingerprint({key: evidence[key] for key in
        ("source", "source_url_hash", "model", "max_input_tokens", "max_output_tokens")})
    route = deepcopy(strategy)
    route.update(model=model, reasoning=reasoning, context_tokens=context, model_output_tokens=maximum,
                 capacity_source="catalog", capacity_evidence=evidence,
                 counter="utf8_bytes", gateway_fingerprint=fingerprint(config.LLM_API_BASE))
    return route


def compatible_catalog_route(frozen, current):
    """Refresh evidence without silently changing the frozen execution policy."""
    if frozen.get("capacity_source") != "catalog" or current.get("capacity_source") != "catalog":
        return False
    if frozen.get("configuration_hash") != fingerprint({k: v for k, v in frozen.items() if k != "configuration_hash"}):
        return False
    evidence = frozen.get("capacity_evidence") or {}
    keys = ("source", "source_url_hash", "model", "max_input_tokens", "max_output_tokens")
    if (evidence.get("capacity_hash") != fingerprint({key: evidence.get(key) for key in keys})
            or evidence.get("source") != "catalog" or evidence.get("model") != frozen.get("model")
            or evidence.get("source_url_hash") != current["capacity_evidence"]["source_url_hash"]
            or evidence.get("max_input_tokens") != frozen.get("context_tokens")
            or evidence.get("max_output_tokens") != frozen.get("model_output_tokens")):
        return False
    ignored = {"context_tokens", "model_output_tokens", "capacity_evidence", "configuration_hash"}
    if {k: v for k, v in frozen.items() if k not in ignored} != {k: v for k, v in current.items() if k not in ignored}:
        return False
    return all(type(frozen.get(k)) is int and frozen[k] > 0 for k in ("context_tokens", "model_output_tokens"))
