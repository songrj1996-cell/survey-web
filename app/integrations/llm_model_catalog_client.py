"""Bounded, unauthenticated catalog GET and normalization of upstream metadata."""
import asyncio
import json
import math
from urllib.parse import urlsplit

import httpx
from pydantic import TypeAdapter, ValidationError

from app.core import config
from app.schemas.llm_model_settings import ModelId
from app.schemas.llm_model_catalog_sync import InterfaceModel

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_model_id = TypeAdapter(ModelId)


class CatalogClientError(Exception):
    pass


def _number(value, maximum=10**15, *, integer=False):
    if type(value) not in (int, float) or not 0 <= value <= maximum or not math.isfinite(value):
        return None
    if integer and type(value) is not int:
        return None
    return value


def capacity_values(interface):
    """Single policy point: max_tokens is informative, never an output fallback."""
    context = interface["context"]
    values = {"context_tokens": context["max_input_tokens"], "max_output_tokens": context["max_output_tokens"]}
    if all(v is not None for v in values.values()) and values["max_output_tokens"] >= values["context_tokens"]:
        return {key: None for key in values}, "接口最大输出不小于上下文，两个容量均未应用"
    return values, ""


def parse_catalog(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list) or not payload["data"]:
        raise CatalogClientError("模型接口未返回有效的模型列表")
    models, invalid = {}, []
    def problem(model_id, reason):
        if len(invalid) < 400:
            invalid.append({"id": model_id, "reason": reason})
    for index, item in enumerate(payload["data"]):
        try:
            identifier = _model_id.validate_python(item.get("id") if isinstance(item, dict) else None)
        except ValidationError:
            problem("", f"第 {index + 1} 条模型标识不合法，已跳过")
            continue
        if identifier in models:
            problem(identifier, "模型标识重复，已跳过重复条目")
            continue
        if len(models) >= 2000:
            raise CatalogClientError("模型接口条目超过允许数量")
        raw_context = item.get("context") if isinstance(item.get("context"), dict) else {}
        context = {}
        for key in ("max_tokens", "max_input_tokens", "max_output_tokens"):
            value = _number(raw_context.get(key), 100_000_000, integer=True)
            context[key] = value if value is not None and value >= 1024 else None
            if context[key] is None:
                problem(identifier, f"接口没有有效的 {key}")
        health = item.get("health") if isinstance(item.get("health"), dict) else {}
        normalized = {
            "context": context,
            "created": _number(item.get("created"), integer=True) or 0,
            "request_count_30d": _number(item.get("request_count_30d"), integer=True) or 0,
            "recommended": item.get("recommended") is True,
            "deprecated_at": item.get("deprecated_at", "")[:80] if isinstance(item.get("deprecated_at", ""), str) else "",
            "average_price": _number(item.get("average_price"), 1_000_000),
            "health": {
                "status": health.get("status", "")[:100] if isinstance(health.get("status", ""), str) else "",
                "calls": _number(health.get("calls"), integer=True) or 0,
                "success_rate_pct": _number(health.get("success_rate_pct"), 100),
                "p95_latency_ms": _number(health.get("p95_latency_ms")),
                "p95_ttft_ms": _number(health.get("p95_ttft_ms")),
            },
        }
        for key in ("capabilities", "input_capabilities", "output_capabilities"):
            source = item.get(key)
            normalized[key] = [v[:100] for v in source if isinstance(v, str)][:100] if isinstance(source, list) else []
        models[identifier] = InterfaceModel.model_validate(normalized).model_dump()
    if not models:
        raise CatalogClientError("模型接口没有可用的模型记录，未改动目录")
    return models, invalid


async def fetch_catalog():
    url = config.LLM_MODEL_CATALOG_SYNC_URL
    try:
        parts = urlsplit(url)
        valid = parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password and len(url) <= 2000
        parts.port  # Validate malformed ports before opening a connection.
    except ValueError:
        valid = False
    if not valid:
        raise CatalogClientError("模型同步地址配置不合法")
    try:
        async with asyncio.timeout(config.LLM_MODEL_CATALOG_SYNC_TIMEOUT_SECONDS), httpx.AsyncClient(
                timeout=config.LLM_MODEL_CATALOG_SYNC_TIMEOUT_SECONDS,
                follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise CatalogClientError(f"模型接口返回 HTTP {response.status_code}")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise CatalogClientError("模型接口响应超过 2MB")
                    body.extend(chunk)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError) as exc:
            raise CatalogClientError("模型接口未返回有效 JSON") from exc
        return parse_catalog(payload)
    except (httpx.TimeoutException, TimeoutError) as exc:
        raise CatalogClientError("模型接口请求超时") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise CatalogClientError("模型接口暂时无法连接") from exc
