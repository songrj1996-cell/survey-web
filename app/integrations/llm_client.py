"""定性报告写作使用的直连 LLM 网关客户端。

每次调用会先在服务端完整缓冲一轮输出。只有整轮成功后，上层才会把内容
推给前端，因此连接中途断开时可以安全重试，不会把重复或残缺章节混入报告。

网关同时暴露多种协议：Claude 优先使用 Anthropic Messages，其他模型优先
使用 OpenAI Responses；若网关明确报告协议不兼容，会自动尝试下一种协议。
"""
import asyncio
import inspect
import json
import math
from email.utils import parsedate_to_datetime
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

import httpx

from app.core.llm_context import current_llm_model_budget
from app.core.llm_model_registry import estimate_candidate_capacity
from app.core.config import (
    FEISHU_LOGIN_REQUIRED,
    LLM_API_BASE,
    LLM_API_KEY,
    LLM_CONNECT_TIMEOUT,
    LLM_READ_TIMEOUT,
    LLM_REPORT_FALLBACK_MODELS,
    LLM_REPORT_MAX_ATTEMPTS,
    LLM_REPORT_MAX_TOKENS,
    LLM_REPORT_MODEL,
)
from app.core.llm_context import current_llm_api_key, current_llm_attempt_observer


_Protocol = Literal["messages", "responses", "chat"]
_AttemptEventCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


@dataclass
class _LLMRequestError(RuntimeError):
    message: str
    retryable: bool = False
    status_code: int | None = None
    endpoint_incompatible: bool = False
    chat_usage_option_incompatible: bool = False
    error_category: str = "llm_error"
    retry_after_seconds: float | None = None
    upstream_error_code: str | None = None

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class _LLMResult:
    answer: str
    response_model: str | None = None
    usage: dict[str, int] | None = None
    usage_complete: bool = False


@dataclass
class _AttemptObservation:
    """Upstream facts observed before one HTTP attempt reaches a terminal state."""

    response_model: str | None = None
    usage: dict[str, int] | None = None
    usage_complete: bool = False
    http_status: int | None = None
    finish_reason: str | None = None


def _attempt_error_category(error: BaseException | None) -> str | None:
    """Diagnostic codes only; never copy exception messages or upstream bodies."""
    if error is None:
        return None
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    for error_class, category in (
        (httpx.ConnectTimeout, "connect_timeout"),
        (httpx.ReadTimeout, "read_timeout"),
        (httpx.WriteTimeout, "write_timeout"),
        (httpx.PoolTimeout, "pool_timeout"),
        (httpx.TimeoutException, "timeout"),
        (httpx.TransportError, "transport_error"),
    ):
        if isinstance(error, error_class):
            return category
    if isinstance(error, _LLMRequestError):
        if error.endpoint_incompatible:
            return "protocol_incompatible"
        if error.chat_usage_option_incompatible:
            return "usage_option_incompatible"
        if error.status_code == 429:
            return "rate_limited"
        if error.status_code in {401, 403}:
            return "authentication_error"
        return error.error_category
    return "unexpected_error"


def _diagnostic_finish_reason(reason: str | None) -> str | None:
    # A gateway may put arbitrary text into this field. Preserve known codes only.
    if reason is None:
        return None
    return reason if reason in {
        "stop", "length", "content_filter", "tool_calls", "function_call",
        "end_turn", "max_tokens", "stop_sequence", "tool_use", "pause_turn",
        "refusal", "completed", "incomplete", "max_output_tokens", "failed",
    } else "unknown"


def _configured_models(model_overrides=None) -> list[str]:
    models = []
    candidates = model_overrides if model_overrides is not None else (
        LLM_REPORT_MODEL,
        *LLM_REPORT_FALLBACK_MODELS,
    )
    for model in candidates:
        model = str(model or "").strip()
        if model and model not in models:
            models.append(model)
    return models


def _protocol_order(model: str) -> tuple[_Protocol, ...]:
    if "claude" in model.lower():
        return ("messages", "responses", "chat")
    return ("responses", "chat", "messages")


def _safe_error_text(raw: bytes | str, api_key: str = "") -> str:
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw or "")
    for secret in {str(api_key or "").strip(), LLM_API_KEY}:
        if secret:
            text = text.replace(secret, "***")
    return " ".join(text.split())[:800]


def _token_count(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
    return None


def _normalized_usage(value) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    input_tokens = _token_count(value.get("input_tokens"))
    if input_tokens is None:
        input_tokens = _token_count(value.get("prompt_tokens"))
    output_tokens = _token_count(value.get("output_tokens"))
    if output_tokens is None:
        output_tokens = _token_count(value.get("completion_tokens"))
    if input_tokens is None or output_tokens is None:
        return None
    total_tokens = _token_count(value.get("total_tokens"))
    if total_tokens is None:
        total_tokens = input_tokens + output_tokens
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        **_additional_usage(value),
    }


def _additional_usage(value) -> dict[str, int]:
    """Optional service-provided details, never estimates or additive totals."""
    result = {}
    for key in ("cache_read_input_tokens", "cache_creation_input_tokens", "cached_input_tokens", "reasoning_tokens"):
        count = _token_count(value.get(key))
        if count is not None:
            result[key] = count
    for field in ("input_tokens_details", "prompt_tokens_details"):
        details = value.get(field)
        if isinstance(details, dict) and _token_count(details.get("cached_tokens")) is not None:
            result["cached_input_tokens"] = _token_count(details["cached_tokens"])
    for field in ("output_tokens_details", "completion_tokens_details"):
        details = value.get(field)
        if isinstance(details, dict) and _token_count(details.get("reasoning_tokens")) is not None:
            result["reasoning_tokens"] = _token_count(details["reasoning_tokens"])
    return result


async def _emit_attempt_event(
    callback: _AttemptEventCallback | None,
    event: dict[str, Any],
) -> None:
    if callback is None:
        return
    try:
        result = callback(dict(event))
        if inspect.isawaitable(result):
            await result
    except Exception:
        # Usage/progress instrumentation must never make a successful LLM call fail.
        return


async def _emit_attempt_events(
    callback: _AttemptEventCallback | None,
    event: dict[str, Any],
) -> None:
    context_observer = current_llm_attempt_observer()
    await _emit_attempt_event(context_observer, event)
    if callback is not context_observer:
        await _emit_attempt_event(callback, event)


def _chat_usage_option_incompatible(status: int, body: str) -> bool:
    if status not in {400, 422}:
        return False
    lowered = body.lower()
    field_named = "stream_options" in lowered or "include_usage" in lowered
    rejection_markers = (
        "unsupported",
        "not supported",
        "does not support",
        "unknown parameter",
        "unknown field",
        "unrecognized",
        "unexpected",
        "extra inputs",
        "extra fields",
        "not permitted",
        "not allowed",
        "invalid parameter",
    )
    return field_named and any(marker in lowered for marker in rejection_markers)


def _content_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return ""


def _split_messages(messages: list[dict]) -> tuple[str, list[dict]]:
    system_parts: list[str] = []
    conversation: list[dict] = []
    for message in messages:
        role = str(message.get("role") or "user")
        content = _content_text(message.get("content"))
        if role in {"system", "developer"}:
            if content:
                system_parts.append(content)
            continue
        if role not in {"user", "assistant"}:
            role = "user"
        conversation.append({"role": role, "content": content})
    return "\n\n".join(system_parts), conversation


def _split_messages_with_text_cache(messages: list[dict]) -> tuple[str, list[dict]]:
    """Keep explicit 5-minute text cache blocks for Messages only.

    Legacy strings and unmarked lists use the exact old normalization. No
    caller is opted in here; a marked content block is the explicit request.
    """
    system, conversation = _split_messages(messages)
    index = 0
    for message in messages:
        if str(message.get("role") or "user") in {"system", "developer"}:
            continue
        blocks = message.get("content")
        if isinstance(blocks, list) and any(isinstance(b, dict) and "cache_control" in b for b in blocks):
            preserved = []
            for block in blocks:
                if (not isinstance(block, dict) or block.get("type") != "text"
                        or not isinstance(block.get("text"), str)
                        or set(block) - {"type", "text", "cache_control"}):
                    raise ValueError("显式缓存只接受完整文本块，不转换或丢弃其他内容")
                copied = dict(block)
                if "cache_control" in copied:
                    marker = copied["cache_control"]
                    if (not isinstance(marker, dict) or marker.get("type") != "ephemeral"
                            or set(marker) - {"type", "ttl"} or marker.get("ttl", "5m") != "5m"):
                        raise ValueError("当前显式文本缓存仅允许5分钟，不隐式扩大缓存时长或费用")
                    copied["cache_control"] = dict(marker)
                preserved.append(copied)
            conversation[index]["content"] = preserved
        index += 1
    return system, conversation


def _endpoint_incompatible(status: int, body: str) -> bool:
    lowered = body.lower()
    markers = (
        "no model_info.compatible",
        "upstream configured for endpoint",
        "not supported for this endpoint",
        "unsupported endpoint",
        "method not allowed",
    )
    return status in {404, 405} or any(marker in lowered for marker in markers)


def _http_error(model: str, protocol: _Protocol, status: int, body: str, headers=None) -> _LLMRequestError:
    incompatible = _endpoint_incompatible(status, body)
    retryable = not incompatible and (status in {408, 409, 425, 429} or status >= 500)
    retry_after = None
    raw_wait = (headers or {}).get("Retry-After") or (headers or {}).get("retry-after")
    if raw_wait:
        try:
            wait = float(raw_wait)
        except (ValueError, TypeError):
            try:
                wait = (parsedate_to_datetime(str(raw_wait)) - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                wait = -1
        if math.isfinite(wait) and wait >= 0:
            retry_after = wait
    code = None
    try:
        payload = json.loads(body)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            candidate = error.get("code") or error.get("type")
            if candidate in {"insufficient_quota", "quota_exceeded", "billing_hard_limit_reached",
                             "rate_limit_exceeded", "rate_limit_error", "overloaded_error"}:
                code = candidate
    except (ValueError, TypeError):
        pass
    return _LLMRequestError(
        f"LLM HTTP {status} model={model} protocol={protocol}: {body or 'empty response'}",
        retryable=retryable,
        status_code=status,
        endpoint_incompatible=incompatible,
        error_category="http_error",
        retry_after_seconds=retry_after,
        upstream_error_code=code,
    )


def _chat_chunk_text(data: dict) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    choice = choices[0] if isinstance(choices[0], dict) else {}
    delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
    text = _content_text(delta.get("content"))
    if text:
        return text
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    return _content_text(message.get("content"))


def _responses_text(response: dict) -> str:
    direct = response.get("output_text")
    if isinstance(direct, str):
        return direct
    parts: list[str] = []
    output = response.get("output")
    if not isinstance(output, list):
        return ""
    for item in output:
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


async def _request_chat(
    client: httpx.AsyncClient,
    messages: list[dict],
    model: str,
    max_tokens: int,
    observation: _AttemptObservation,
    *,
    api_key: str,
    include_usage: bool = True,
    reasoning_effort: str | None = None,
) -> _LLMResult:
    protocol: _Protocol = "chat"
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "max_tokens": max_tokens,
    }
    if include_usage:
        payload["stream_options"] = {"include_usage": True}
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    url = f"{LLM_API_BASE}/chat/completions"

    async with client.stream(
        "POST",
        url,
        headers=headers,
        json=payload,
    ) as response:
        observation.http_status = response.status_code
        if response.status_code >= 400:
            body = _safe_error_text(await response.aread(), api_key)
            if include_usage and _chat_usage_option_incompatible(
                response.status_code,
                body,
            ):
                raise _LLMRequestError(
                    f"LLM HTTP {response.status_code} model={model} "
                    f"protocol={protocol}: {body or 'empty response'}",
                    status_code=response.status_code,
                    chat_usage_option_incompatible=True,
                )
            raise _http_error(model, protocol, response.status_code, body, getattr(response, "headers", None))

        chunks: list[str] = []
        finish_reason = ""
        async for raw_line in response.aiter_lines():
            line = raw_line.strip()
            if not line or line.startswith(":") or line.startswith("event:"):
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            if data.get("error"):
                error_text = _safe_error_text(
                    json.dumps(data["error"], ensure_ascii=False),
                    api_key,
                )
                raise _LLMRequestError(
                    f"LLM stream error model={model} protocol={protocol}: {error_text}",
                    retryable=True,
                    error_category="upstream_stream_error",
                )
            if isinstance(data.get("model"), str) and data["model"].strip():
                observation.response_model = data["model"].strip()
            choices = data.get("choices")
            chunk_usage = _normalized_usage(data.get("usage"))
            if chunk_usage is not None:
                observation.usage = chunk_usage
                # With stream_options.include_usage, only the trailing chunk with
                # an empty choices list is the final usage snapshot.
                observation.usage_complete = (
                    isinstance(choices, list) and not choices
                )
            if (
                isinstance(choices, list)
                and choices
                and isinstance(choices[0], dict)
            ):
                reason = choices[0].get("finish_reason")
                if reason:
                    finish_reason = str(reason)
                    observation.finish_reason = finish_reason
            text = _chat_chunk_text(data)
            if text:
                chunks.append(text)

    answer = "".join(chunks).strip()
    if finish_reason in {"length", "content_filter"}:
        raise _LLMRequestError(
            f"LLM stopped before completing output model={model} protocol={protocol}; "
            f"finish_reason={finish_reason}",
            status_code=400,
            error_category=("output_truncated" if finish_reason == "length" else "content_filtered"),
        )
    if not answer:
        raise _LLMRequestError(
            f"LLM returned empty output model={model} protocol={protocol}",
            retryable=True,
            error_category="empty_output",
        )
    return _LLMResult(
        answer=answer,
        response_model=observation.response_model,
        usage=observation.usage if include_usage else None,
        usage_complete=bool(include_usage and observation.usage_complete),
    )


async def _request_messages(
    client: httpx.AsyncClient,
    messages: list[dict],
    model: str,
    max_tokens: int,
    reasoning_effort: str | None,
    observation: _AttemptObservation,
    *,
    api_key: str,
) -> _LLMResult:
    protocol: _Protocol = "messages"
    system, conversation = _split_messages_with_text_cache(messages)
    payload = {
        "model": model,
        "messages": conversation,
        "stream": True,
        "max_tokens": max_tokens,
    }
    if system:
        payload["system"] = system
    if reasoning_effort and model.lower().startswith(
        ("claude-sonnet-5", "claude-opus-5", "claude-fable-5")
    ):
        payload["thinking"] = {"type": "adaptive"}
        payload["output_config"] = {"effort": reasoning_effort}
    headers = {
        "Authorization": f"Bearer {api_key}",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    url = f"{LLM_API_BASE}/messages"

    async with client.stream("POST", url, headers=headers, json=payload) as response:
        observation.http_status = response.status_code
        if response.status_code >= 400:
            body = _safe_error_text(await response.aread(), api_key)
            raise _http_error(model, protocol, response.status_code, body, getattr(response, "headers", None))

        chunks: list[str] = []
        stop_reason = ""
        input_tokens: int | None = None
        output_tokens: int | None = None
        async for raw_line in response.aiter_lines():
            line = raw_line.strip()
            if not line or line.startswith(":") or line.startswith("event:"):
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            event_type = str(data.get("type") or "")
            if event_type == "error" or data.get("error"):
                error = data.get("error") or data
                error_text = _safe_error_text(
                    json.dumps(error, ensure_ascii=False),
                    api_key,
                )
                raise _LLMRequestError(
                    f"LLM stream error model={model} protocol={protocol}: {error_text}",
                    retryable=True,
                    error_category="upstream_stream_error",
                )
            if event_type == "message_start":
                message = (
                    data.get("message")
                    if isinstance(data.get("message"), dict)
                    else {}
                )
                if isinstance(message.get("model"), str) and message["model"].strip():
                    observation.response_model = message["model"].strip()
                start_usage = message.get("usage")
                if isinstance(start_usage, dict):
                    parsed_input = _token_count(start_usage.get("input_tokens"))
                    parsed_output = _token_count(start_usage.get("output_tokens"))
                    if parsed_input is not None:
                        input_tokens = parsed_input
                    if parsed_output is not None:
                        output_tokens = parsed_output
                    observed_usage = _normalized_usage({
                        **_additional_usage(observation.usage or {}), **start_usage,
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                    })
                    if observed_usage is not None:
                        observation.usage = observed_usage
                        observation.usage_complete = False
            elif event_type == "content_block_delta":
                delta = data.get("delta") if isinstance(data.get("delta"), dict) else {}
                text = delta.get("text")
                if isinstance(text, str):
                    chunks.append(text)
            elif event_type == "message_delta":
                delta = data.get("delta") if isinstance(data.get("delta"), dict) else {}
                if delta.get("stop_reason"):
                    stop_reason = str(delta["stop_reason"])
                    observation.finish_reason = stop_reason
                delta_usage = data.get("usage")
                if isinstance(delta_usage, dict):
                    parsed_input = _token_count(delta_usage.get("input_tokens"))
                    parsed_output = _token_count(delta_usage.get("output_tokens"))
                    if parsed_input is not None:
                        input_tokens = parsed_input
                    if parsed_output is not None:
                        # Anthropic message_delta output usage is cumulative.
                        output_tokens = parsed_output
                    observed_usage = _normalized_usage({
                        **_additional_usage(observation.usage or {}), **delta_usage,
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                    })
                    if observed_usage is not None:
                        observation.usage = observed_usage
                        observation.usage_complete = bool(delta.get("stop_reason"))
            elif not event_type and isinstance(data.get("content"), list):
                text = _content_text(data["content"])
                if text:
                    chunks.append(text)
                if data.get("stop_reason"):
                    stop_reason = str(data["stop_reason"])
                    observation.finish_reason = stop_reason
                if isinstance(data.get("model"), str) and data["model"].strip():
                    observation.response_model = data["model"].strip()
                raw_usage = data.get("usage")
                if isinstance(raw_usage, dict):
                    parsed_input = _token_count(raw_usage.get("input_tokens"))
                    parsed_output = _token_count(raw_usage.get("output_tokens"))
                    if parsed_input is not None:
                        input_tokens = parsed_input
                    if parsed_output is not None:
                        output_tokens = parsed_output
                    observed_usage = _normalized_usage({
                        **_additional_usage(observation.usage or {}), **raw_usage,
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                    })
                    if observed_usage is not None:
                        observation.usage = observed_usage
                        observation.usage_complete = True

    answer = "".join(chunks).strip()
    if stop_reason in {"max_tokens", "refusal"}:
        raise _LLMRequestError(
            f"LLM stopped before completing output model={model} protocol={protocol}; "
            f"stop_reason={stop_reason}",
            status_code=400,
            error_category=("output_truncated" if stop_reason == "max_tokens" else "refusal"),
        )
    if not answer:
        raise _LLMRequestError(
            f"LLM returned empty output model={model} protocol={protocol}",
            retryable=True,
            error_category="empty_output",
        )
    usage = _normalized_usage(
        {
            **_additional_usage(observation.usage or {}),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
    )
    return _LLMResult(
        answer=answer,
        response_model=observation.response_model,
        usage=usage,
        usage_complete=observation.usage_complete,
    )


async def _request_responses(
    client: httpx.AsyncClient,
    messages: list[dict],
    model: str,
    max_tokens: int,
    reasoning_effort: str | None,
    observation: _AttemptObservation,
    *,
    api_key: str,
) -> _LLMResult:
    protocol: _Protocol = "responses"
    instructions, conversation = _split_messages(messages)
    payload = {
        "model": model,
        "input": conversation,
        "stream": True,
        "max_output_tokens": max_tokens,
    }
    if instructions:
        payload["instructions"] = instructions
    if reasoning_effort:
        payload["reasoning"] = {"effort": reasoning_effort}
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    url = f"{LLM_API_BASE}/responses"

    async with client.stream("POST", url, headers=headers, json=payload) as response:
        observation.http_status = response.status_code
        if response.status_code >= 400:
            body = _safe_error_text(await response.aread(), api_key)
            raise _http_error(model, protocol, response.status_code, body, getattr(response, "headers", None))

        chunks: list[str] = []
        final_text = ""
        incomplete_reason = ""
        async for raw_line in response.aiter_lines():
            line = raw_line.strip()
            if not line or line.startswith(":") or line.startswith("event:"):
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            event_type = str(data.get("type") or "")
            response_data = (
                data.get("response")
                if isinstance(data.get("response"), dict)
                else data
            )
            if (
                isinstance(response_data.get("model"), str)
                and response_data["model"].strip()
            ):
                observation.response_model = response_data["model"].strip()
            response_usage = _normalized_usage(response_data.get("usage"))
            if response_usage is not None:
                observation.usage = response_usage
                observation.usage_complete = (
                    event_type in {
                        "response.completed",
                        "response.incomplete",
                        "response.failed",
                    }
                    or str(response_data.get("status") or "").strip().lower()
                    in {"completed", "incomplete", "failed"}
                )
            if event_type == "response.output_text.delta":
                delta = data.get("delta")
                if isinstance(delta, str):
                    chunks.append(delta)
            elif event_type in {"response.failed", "error"} or data.get("error"):
                error = data.get("error") or data.get("response") or data
                error_text = _safe_error_text(
                    json.dumps(error, ensure_ascii=False),
                    api_key,
                )
                raise _LLMRequestError(
                    f"LLM stream error model={model} protocol={protocol}: {error_text}",
                    retryable=True,
                    error_category="upstream_stream_error",
                )
            elif event_type in {"response.completed", "response.incomplete"}:
                observation.finish_reason = "completed"
                completed = data.get("response") if isinstance(data.get("response"), dict) else {}
                if not chunks:
                    final_text = _responses_text(completed)
                if event_type == "response.incomplete" or completed.get("status") == "incomplete":
                    details = completed.get("incomplete_details")
                    if isinstance(details, dict):
                        incomplete_reason = str(details.get("reason") or "incomplete")
                    else:
                        incomplete_reason = "incomplete"
                    observation.finish_reason = incomplete_reason
            elif not event_type:
                if data.get("status") == "completed":
                    observation.finish_reason = "completed"
                if data.get("status") == "incomplete":
                    details = data.get("incomplete_details")
                    if isinstance(details, dict):
                        incomplete_reason = str(details.get("reason") or "incomplete")
                    else:
                        incomplete_reason = "incomplete"
                    observation.finish_reason = incomplete_reason
                if not chunks:
                    final_text = _responses_text(data)

    answer = ("".join(chunks) or final_text).strip()
    if incomplete_reason:
        raise _LLMRequestError(
            f"LLM stopped before completing output model={model} protocol={protocol}; "
            f"reason={incomplete_reason}",
            status_code=400,
            error_category=(
                "output_truncated" if incomplete_reason == "max_output_tokens"
                else "content_filtered" if incomplete_reason == "content_filter"
                else "incomplete_output"
            ),
        )
    if not answer:
        raise _LLMRequestError(
            f"LLM returned empty output model={model} protocol={protocol}",
            retryable=True,
            error_category="empty_output",
        )
    return _LLMResult(
        answer=answer,
        response_model=observation.response_model,
        usage=observation.usage,
        usage_complete=observation.usage_complete,
    )


async def _request_once(
    client: httpx.AsyncClient,
    messages: list[dict],
    model: str,
    protocol: _Protocol,
    max_tokens: int,
    reasoning_effort: str | None,
    observation: _AttemptObservation,
    *,
    api_key: str,
    chat_include_usage: bool = True,
) -> _LLMResult:
    if protocol == "messages":
        return await _request_messages(
            client,
            messages,
            model,
            max_tokens,
            reasoning_effort,
            observation,
            api_key=api_key,
        )
    if protocol == "responses":
        return await _request_responses(
            client,
            messages,
            model,
            max_tokens,
            reasoning_effort,
            observation,
            api_key=api_key,
        )
    return await _request_chat(
        client,
        messages,
        model,
        max_tokens,
        observation,
        api_key=api_key,
        include_usage=chat_include_usage,
        reasoning_effort=reasoning_effort,
    )


async def collect_chat_completion(
    messages: list[dict],
    *,
    models=None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    on_attempt_event: _AttemptEventCallback | None = None,
    api_key: str | None = None,
    max_http_attempts: int | None = None,
    candidate_settings: list[dict] | None = None,
    model_config_version: int | None = None,
    model_task_key: str | None = None,
    timeout_seconds: int | None = None,
) -> tuple[str, str]:
    """返回完整回答和实际请求模型；失败轮次不会暴露半截文本。

    若提供 ``on_attempt_event``，每次真实 HTTP 请求都会发送一条 ``started``
    和一条 ``completed``/``failed``；同一对事件共享 ``call_id``，``attempt``
    则在本次 collect 调用内按真实请求顺序递增。
    max_http_attempts 若给定，限制包括重试、协议兼容与模型回退在内的真实请求总数。
    省略时保持既有每模型/协议重试行为。
    """
    if max_http_attempts is not None and (type(max_http_attempts) is not int or max_http_attempts < 1):
        raise ValueError("max_http_attempts must be a positive integer")
    if not LLM_API_BASE:
        raise RuntimeError("未配置 LLM_API_BASE")
    request_api_key = str(api_key or current_llm_api_key()).strip()
    if not request_api_key and not FEISHU_LOGIN_REQUIRED:
        request_api_key = LLM_API_KEY
    if not request_api_key:
        raise RuntimeError("未提供当前用户的 LLM API Key")
    configured_models = _configured_models(models)
    if not configured_models:
        raise RuntimeError("未配置 LLM_REPORT_MODEL")
    request_max_tokens = max(1024, int(max_tokens or LLM_REPORT_MAX_TOKENS))
    candidate_options = {c["model"]: c for c in candidate_settings or []}

    timeout = httpx.Timeout(
        connect=LLM_CONNECT_TIMEOUT,
        read=timeout_seconds or LLM_READ_TIMEOUT,
        write=60.0,
        pool=LLM_CONNECT_TIMEOUT,
    )
    last_error: Exception | None = None
    requested_model = configured_models[0]
    attempt_number = 0
    request_id = uuid.uuid4().hex
    previous_attempt: dict[str, Any] = {}
    candidate_capacity = None

    def _terminal_event(
        status: str,
        event_base: dict[str, Any],
        observation: _AttemptObservation,
        result: _LLMResult | None = None,
        *,
        started_clock: float,
        error: BaseException | None = None,
    ) -> dict[str, Any]:
        event = {
            "status": status,
            **event_base,
            "usage": result.usage if result is not None else observation.usage,
            "usage_complete": (
                result.usage_complete
                if result is not None
                else observation.usage_complete
            ),
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_seconds": round(time.perf_counter() - started_clock, 3),
            "http_status": observation.http_status,
            "finish_reason": _diagnostic_finish_reason(observation.finish_reason),
            "error_type": type(error).__name__ if error is not None else None,
            "error_category": _attempt_error_category(error),
            "retry_after_seconds": getattr(error, "retry_after_seconds", None),
            "upstream_error_code": getattr(error, "upstream_error_code", None),
        }
        response_model = (
            result.response_model if result is not None else observation.response_model
        )
        if response_model:
            event["response_model"] = response_model
        return event

    async with httpx.AsyncClient(timeout=timeout) as client:
        async def _run_http_attempt_unlimited(
            model: str,
            model_index: int,
            protocol: _Protocol,
            *,
            chat_include_usage: bool = True,
        ) -> _LLMResult:
            nonlocal attempt_number, previous_attempt
            if max_http_attempts is not None and attempt_number >= max_http_attempts:
                raise RuntimeError("LLM actual HTTP attempt budget exhausted") from last_error
            budget = current_llm_model_budget()
            if budget and budget["key"] == model_task_key and budget["remaining"] is not None:
                if budget["remaining"] <= 0:
                    raise RuntimeError("已达到本环节的真实请求上限，未继续重试或切换备用模型")
                budget["remaining"] -= 1
            wire_reasoning = reasoning_effort if protocol != "chat" or model in candidate_options else None
            attempt_number += 1
            attempt_kind = "initial"
            if previous_attempt:
                if previous_attempt["model"] != model:
                    attempt_kind = "model_fallback"
                elif previous_attempt["protocol"] != protocol:
                    attempt_kind = "protocol_fallback"
                elif previous_attempt["chat_include_usage"] != chat_include_usage:
                    attempt_kind = "usage_compatibility"
                else:
                    attempt_kind = "retry"
            event_base = {
                "call_id": uuid.uuid4().hex,
                "request_id": request_id,
                "previous_call_id": previous_attempt.get("call_id"),
                "attempt_kind": attempt_kind,
                "model": model,
                "requested_model": requested_model,
                "protocol": protocol,
                "fallback": model_index > 0,
                "attempt": attempt_number,
                "max_output_tokens": request_max_tokens,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "reasoning_effort": wire_reasoning,
                "model_config_version": model_config_version,
                "model_task_key": model_task_key,
            }
            if candidate_capacity is not None:
                event_base["capacity_estimate"] = dict(candidate_capacity)
            previous_attempt = {**event_base, "chat_include_usage": chat_include_usage}
            observation = _AttemptObservation()
            started_clock = time.perf_counter()
            await _emit_attempt_events(
                on_attempt_event,
                {"status": "started", **event_base},
            )
            try:
                result = await _request_once(
                    client,
                    messages,
                    model,
                    protocol,
                    request_max_tokens,
                    wire_reasoning,
                    observation,
                    api_key=request_api_key,
                    chat_include_usage=chat_include_usage,
                )
            except asyncio.CancelledError as exc:
                await _emit_attempt_events(
                    on_attempt_event,
                    _terminal_event(
                        "failed", event_base, observation,
                        started_clock=started_clock, error=exc,
                    ),
                )
                raise
            except Exception as exc:
                await _emit_attempt_events(
                    on_attempt_event,
                    _terminal_event(
                        "failed", event_base, observation,
                        started_clock=started_clock, error=exc,
                    ),
                )
                raise

            await _emit_attempt_events(
                on_attempt_event,
                _terminal_event(
                    "completed", event_base, observation, result,
                    started_clock=started_clock,
                ),
            )
            return result

        async def _run_http_attempt(*args, **kwargs):
            from app.core.llm_limits import llm_attempt_slot
            async with llm_attempt_slot():
                return await _run_http_attempt_unlimited(*args, **kwargs)

        async def _request_with_chat_compatibility(
            model: str,
            model_index: int,
            protocol: _Protocol,
        ) -> _LLMResult:
            chat_include_usage = True
            while True:
                try:
                    return await _run_http_attempt(
                        model,
                        model_index,
                        protocol,
                        chat_include_usage=chat_include_usage,
                    )
                except _LLMRequestError as exc:
                    if (
                        protocol == "chat"
                        and chat_include_usage
                        and exc.chat_usage_option_incompatible
                    ):
                        chat_include_usage = False
                        continue
                    raise

        for model_index, model in enumerate(configured_models):
            candidate_capacity = None
            if model in candidate_options:
                selected = candidate_options[model]
                capabilities = selected.get("capabilities") or {}
                limit = capabilities.get("max_output_tokens")
                if limit is not None and selected["max_tokens"] > limit:
                    raise ValueError("输出长度超过当前模型目录上限，未发送请求")
                if selected["reasoning"] not in capabilities.get("efforts", ["default"]):
                    raise ValueError("推理程度不在当前模型的能力目录中，未发送请求")
                request_max_tokens = selected["max_tokens"]
                reasoning_effort = None if selected["reasoning"] == "default" else selected["reasoning"]
                candidate_capacity = estimate_candidate_capacity(messages, model=model,
                    context_tokens=capabilities.get("context_tokens"), output_tokens=request_max_tokens)
            for protocol in _protocol_order(model):
                # Messages thinking is supported only by the existing explicit adapter.
                # A requested effort must never disappear during protocol fallback.
                if (model in candidate_options and reasoning_effort and protocol == "messages"
                        and not model.lower().startswith(("claude-sonnet-5", "claude-opus-5", "claude-fable-5"))):
                    continue
                switch_protocol = False
                for attempt in range(1, LLM_REPORT_MAX_ATTEMPTS + 1):
                    try:
                        result = await _request_with_chat_compatibility(
                            model,
                            model_index,
                            protocol,
                        )
                        return result.answer, model
                    except _LLMRequestError as exc:
                        last_error = exc
                        if exc.endpoint_incompatible:
                            switch_protocol = True
                            break
                        if not exc.retryable:
                            break
                    except (httpx.TimeoutException, httpx.TransportError) as exc:
                        last_error = exc

                    if max_http_attempts is not None and attempt_number >= max_http_attempts:
                        raise RuntimeError("LLM actual HTTP attempt budget exhausted") from last_error
                    if attempt < LLM_REPORT_MAX_ATTEMPTS:
                        await asyncio.sleep(min(8, 2 ** (attempt - 1)))

                if not switch_protocol:
                    break

    detail = _safe_error_text(
        str(last_error or "unknown error"),
        request_api_key,
    )
    raise RuntimeError(
        "LLM generation failed after retries; "
        f"models={','.join(configured_models)}; last_error={detail}"
    ) from last_error
