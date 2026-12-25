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
import random
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Literal
from weakref import WeakKeyDictionary, WeakValueDictionary

import httpx

from app.core.llm_context import current_llm_model_budget
from app.core.llm_model_registry import estimate_candidate_capacity
from app.core.config import (
    FEISHU_LOGIN_REQUIRED,
    LLM_API_BASE,
    LLM_API_KEY,
    LLM_CONNECT_TIMEOUT,
    LLM_READ_TIMEOUT,
    LLM_MODEL_MAX_CONCURRENCY,
    LLM_RATE_LIMIT_BASE_DELAY_SECONDS,
    LLM_RATE_LIMIT_MAX_DELAY_SECONDS,
    LLM_RATE_LIMIT_SOLO_EXTRA_ATTEMPTS,
    LLM_REPORT_FALLBACK_MODELS,
    LLM_REPORT_MAX_ATTEMPTS,
    LLM_REPORT_MAX_TOKENS,
    LLM_REPORT_MODEL,
)
from app.core.llm_context import current_llm_api_key, current_llm_attempt_observer
from app.core.llm_limits import llm_attempt_slot


_Protocol = Literal["messages", "responses", "chat"]
_AttemptEventCallback = Callable[[dict[str, Any]], Awaitable[None] | None]
_model_cooldowns: dict[str, float] = {}
# The server runs one event loop per worker. Keep independent loops' asyncio
# primitives separate and retain a semaphore only while a caller is using it.
_model_slots = WeakKeyDictionary()


class ImageInputUnsupportedError(RuntimeError):
    """All attempted model candidates explicitly rejected image input."""


def _model_semaphore(model: str) -> asyncio.Semaphore:
    slots = _model_slots.setdefault(asyncio.get_running_loop(), WeakValueDictionary())
    slot = slots.get(model)
    if slot is None:
        slot = slots[model] = asyncio.Semaphore(LLM_MODEL_MAX_CONCURRENCY)
    return slot



@dataclass
class _LLMRequestError(RuntimeError):
    message: str
    retryable: bool = False
    status_code: int | None = None
    endpoint_incompatible: bool = False
    chat_usage_option_incompatible: bool = False
    error_category: str = "llm_error"
    retry_after: float | None = None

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
    model_name = model.lower()
    if "claude" in model_name:
        return ("messages", "responses", "chat")
    if "gemini" in model_name:
        return ("chat", "responses", "messages")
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
    }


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


def _has_image_input(messages: list[dict]) -> bool:
    return any(
        isinstance(block, dict) and block.get("type") == "image_url"
        for message in messages if isinstance(message.get("content"), list)
        for block in message["content"]
    )


def _user_blocks(content: list, protocol: _Protocol) -> list[dict]:
    """Convert OpenAI Chat input blocks without converting image bytes to prompt text."""
    blocks = []
    for part in content:
        if isinstance(part, str):
            part = {"type": "text", "text": part}
        if not isinstance(part, dict):
            raise ValueError("多模态消息内容格式不正确。")
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            blocks.append({"type": "text" if protocol == "messages" else "input_text", "text": part["text"]})
            continue
        image = part.get("image_url")
        if part.get("type") != "image_url" or not isinstance(image, dict):
            raise ValueError("多模态消息仅支持文字和图片。")
        url = image.get("url")
        if not isinstance(url, str) or not url.startswith("data:image/"):
            raise ValueError("图片需要使用内嵌的 base64 数据。")
        header, sep, data = url.partition(";base64,")
        if not sep or not data:
            raise ValueError("图片数据不完整。")
        if protocol == "messages":
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": header[5:], "data": data,
            }})
        else:
            blocks.append({"type": "input_image", "image_url": url})
    return blocks


def _split_messages(messages: list[dict], protocol: _Protocol) -> tuple[str, list[dict]]:
    system_parts: list[str] = []
    conversation: list[dict] = []
    for message in messages:
        role = str(message.get("role") or "user")
        content = message.get("content")
        if role in {"system", "developer"}:
            content = _content_text(content)
            if content:
                system_parts.append(content)
            continue
        if role not in {"user", "assistant"}:
            role = "user"
        if role == "user" and isinstance(content, list):
            content = _user_blocks(content, protocol)
        else:
            content = _content_text(content)
        conversation.append({"role": role, "content": content})
    return "\n\n".join(system_parts), conversation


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


def _image_input_unsupported(status: int, body: str) -> bool:
    if status not in {400, 422}:
        return False
    try:
        payload = json.loads(body)
    except ValueError:
        pass
    else:
        if isinstance(payload, dict):
            payload = payload.get("error") or payload.get("detail") or payload.get("message") or payload
        body = json.dumps(payload, ensure_ascii=False)
    lowered = body.lower().replace("_", " ").replace("-", " ")
    # A rejected file format, size or encoding is not a missing model capability.
    if re.search(r"image (?:file |media )?(?:format|size|type|encoding|resolution)|"
                 r"mime type|图片(?:格式|类型|大小)|图像(?:格式|类型|大小)", lowered):
        return False
    if any(marker in lowered for marker in (
        "text only", "only supports text", "only text", "只支持文本", "仅支持文本",
        "仅支持文字", "不支持多模态", "不支持图片", "不支持图像", "不支持识图",
        "content must be a string", "content should be a string",
    )):
        return True
    return bool(re.search(r"image|vision|multimodal|multi modal|图片|图像", lowered)) and any(
        marker in lowered for marker in (
            "not support", "doesn't support", "unsupported", "not allowed", "not permitted",
            "only supported", "not enabled", "not a vision", "not multimodal", "cannot process",
            "does not accept", "doesn't accept", "vision is disabled",
            "不支持", "无法识别图片",
        )
    )


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            seconds = max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, LLM_RATE_LIMIT_MAX_DELAY_SECONDS)


def _rate_limit_delay(attempt: int, retry_after: float | None) -> float:
    cap = LLM_RATE_LIMIT_MAX_DELAY_SECONDS
    base = min(cap, LLM_RATE_LIMIT_BASE_DELAY_SECONDS * 2 ** min(attempt - 1, 30))
    return min(cap, max(retry_after or 0.0, base) + random.uniform(0.0, base * 0.25))


def _http_error(
    model: str, protocol: _Protocol, status: int, body: str,
    retry_after: str | None = None,
    *, has_images: bool = False, include_usage: bool = False,
) -> _LLMRequestError:
    if status == 429:
        return _LLMRequestError(
            f"LLM HTTP 429 model={model} protocol={protocol}",
            retryable=True,
            status_code=status,
            error_category="rate_limited",
            retry_after=_parse_retry_after(retry_after),
        )
    incompatible = _endpoint_incompatible(status, body)
    usage_incompatible = include_usage and _chat_usage_option_incompatible(status, body)
    if has_images and not (incompatible or usage_incompatible) and _image_input_unsupported(status, body):
        return _LLMRequestError(
            f"LLM HTTP {status} model={model} protocol={protocol}: image input unsupported",
            status_code=status, error_category="image_input_unsupported",
        )
    if has_images:
        # Gateways can echo the original request, including the full picture.
        body = "图片请求失败，已隐藏上游响应正文"
    retryable = not incompatible and (status in {408, 409, 425} or status >= 500)
    return _LLMRequestError(
        f"LLM HTTP {status} model={model} protocol={protocol}: {body or 'empty response'}",
        retryable=retryable,
        status_code=status,
        endpoint_incompatible=incompatible,
        chat_usage_option_incompatible=usage_incompatible,
        error_category="http_error",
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
            if response.status_code == 429:
                raise _http_error(model, protocol, 429, "", response.headers.get("Retry-After"))
            body = _safe_error_text(await response.aread(), api_key)
            raise _http_error(model, protocol, response.status_code, body,
                              has_images=_has_image_input(messages), include_usage=include_usage)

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
                error_text = "图片请求失败" if _has_image_input(messages) else _safe_error_text(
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
    system, conversation = _split_messages(messages, protocol)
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
            if response.status_code == 429:
                raise _http_error(model, protocol, 429, "", response.headers.get("Retry-After"))
            body = _safe_error_text(await response.aread(), api_key)
            raise _http_error(model, protocol, response.status_code, body, has_images=_has_image_input(messages))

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
                error_text = "图片请求失败" if _has_image_input(messages) else _safe_error_text(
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
    instructions, conversation = _split_messages(messages, protocol)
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
            if response.status_code == 429:
                raise _http_error(model, protocol, 429, "", response.headers.get("Retry-After"))
            body = _safe_error_text(await response.aread(), api_key)
            raise _http_error(model, protocol, response.status_code, body, has_images=_has_image_input(messages))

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
                error_text = "图片请求失败" if _has_image_input(messages) else _safe_error_text(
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
            f"reason={_diagnostic_finish_reason(incomplete_reason) if _has_image_input(messages) else incomplete_reason}",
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
    reserve_fallback_attempts: bool = False,
    candidate_settings: list[dict] | None = None,
    model_config_version: int | None = None,
    model_task_key: str | None = None,
    timeout_seconds: int | None = None,
    stop_on_truncation_or_timeout: bool = False,
) -> tuple[str, str]:
    """返回完整回答和实际请求模型；失败轮次不会暴露半截文本。

    若提供 ``on_attempt_event``，每次真实 HTTP 请求都会发送一条 ``started``
    和一条 ``completed``/``failed``；同一对事件共享 ``call_id``，``attempt``
    则在本次 collect 调用内按真实请求顺序递增。
    max_http_attempts 若给定，限制包括重试、协议兼容与模型回退在内的真实请求总数。
    reserve_fallback_attempts 开启时，仅用为后续模型各预留一次后剩余的额度重试或切换协议。
    单模型遭遇限流时可增加重试，所有尝试仍受调用方请求预算约束。
    需要拆分输入的调用方可选择在输出截断或请求超时后立即接管。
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
    if reserve_fallback_attempts and max_http_attempts is not None:
        # A lower manual cap must not queue for an unreachable model's cooldown.
        configured_models = configured_models[:max_http_attempts]
    request_max_tokens = max(1024, int(max_tokens or LLM_REPORT_MAX_TOKENS))
    candidate_options = {c["model"]: c for c in candidate_settings or []}

    timeout = httpx.Timeout(
        connect=LLM_CONNECT_TIMEOUT,
        read=timeout_seconds or LLM_READ_TIMEOUT,
        write=60.0,
        pool=LLM_CONNECT_TIMEOUT,
    )
    last_error: Exception | None = None
    image_rejections: set[str] = set()
    requested_model = configured_models[0]
    attempt_number = 0
    request_id = uuid.uuid4().hex
    previous_attempt: dict[str, Any] = {}
    candidate_capacity = None

    def _can_retry_model(model_index: int) -> bool:
        if not reserve_fallback_attempts or max_http_attempts is None:
            return True
        later_models = len(configured_models) - model_index - 1
        return max_http_attempts - attempt_number > later_models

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
            retry_index: int,
            rate_limit_wait_seconds: float,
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
            if rate_limit_wait_seconds:
                event_base["rate_limit_wait_seconds"] = round(rate_limit_wait_seconds, 3)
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
                terminal = _terminal_event(
                    "failed", event_base, observation, started_clock=started_clock, error=exc,
                )
                if isinstance(exc, _LLMRequestError) and exc.status_code == 429:
                    delay = _rate_limit_delay(retry_index, exc.retry_after)
                    now = time.monotonic()
                    ready_at = max(_model_cooldowns.get(model, 0.0), now + delay)
                    _model_cooldowns[model] = ready_at
                    terminal["http_status"] = 429
                    terminal["rate_limit_cooldown_seconds"] = round(ready_at - now, 3)
                    if exc.retry_after is not None:
                        terminal["retry_after_seconds"] = round(exc.retry_after, 3)
                await _emit_attempt_events(on_attempt_event, terminal)
                raise

            await _emit_attempt_events(
                on_attempt_event,
                _terminal_event(
                    "completed", event_base, observation, result,
                    started_clock=started_clock,
                ),
            )
            return result

        async def _run_http_attempt(model, model_index, protocol, *, chat_include_usage, retry_index):
            waited = 0.0
            while True:
                budget = current_llm_model_budget()
                if budget and budget["key"] == model_task_key and budget["remaining"] == 0:
                    raise RuntimeError("已达到本环节的真实请求上限，未继续重试或切换备用模型") from last_error
                async with AsyncExitStack() as slots:
                    if LLM_MODEL_MAX_CONCURRENCY:
                        await slots.enter_async_context(_model_semaphore(model))
                    delay = _model_cooldowns.get(model, 0.0) - time.monotonic()
                    if delay <= 0:
                        await slots.enter_async_context(llm_attempt_slot())
                        # The other gate can queue, so recheck after obtaining both slots.
                        delay = _model_cooldowns.get(model, 0.0) - time.monotonic()
                        if delay <= 0:
                            _model_cooldowns.pop(model, None)
                            return await _run_http_attempt_unlimited(
                                model, model_index, protocol,
                                chat_include_usage=chat_include_usage,
                                retry_index=retry_index,
                                rate_limit_wait_seconds=waited,
                            )
                # Release both slots before waiting. Other models can continue.
                await asyncio.sleep(delay)
                waited += delay

        async def _request_with_chat_compatibility(
            model: str,
            model_index: int,
            protocol: _Protocol,
            retry_index: int,
        ) -> _LLMResult:
            chat_include_usage = True
            while True:
                try:
                    return await _run_http_attempt(
                        model,
                        model_index,
                        protocol,
                        chat_include_usage=chat_include_usage,
                        retry_index=retry_index,
                    )
                except _LLMRequestError as exc:
                    if (
                        protocol == "chat"
                        and chat_include_usage
                        and exc.chat_usage_option_incompatible
                        and _can_retry_model(model_index)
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
                extra_attempts = LLM_RATE_LIMIT_SOLO_EXTRA_ATTEMPTS if len(configured_models) == 1 else 0
                for attempt in range(1, LLM_REPORT_MAX_ATTEMPTS + extra_attempts + 1):
                    rate_limited = False
                    try:
                        result = await _request_with_chat_compatibility(
                            model,
                            model_index,
                            protocol,
                            attempt,
                        )
                        return result.answer, model
                    except _LLMRequestError as exc:
                        if stop_on_truncation_or_timeout and exc.error_category == "output_truncated":
                            raise
                        last_error = exc
                        if exc.error_category == "image_input_unsupported":
                            image_rejections.add(model)
                            break
                        if exc.endpoint_incompatible:
                            switch_protocol = _can_retry_model(model_index)
                            break
                        if not exc.retryable:
                            break
                        rate_limited = exc.status_code == 429
                    except (httpx.TimeoutException, httpx.TransportError) as exc:
                        if stop_on_truncation_or_timeout and isinstance(exc, httpx.TimeoutException):
                            raise
                        last_error = exc

                    if max_http_attempts is not None and attempt_number >= max_http_attempts:
                        raise RuntimeError("LLM actual HTTP attempt budget exhausted") from last_error
                    attempt_limit = LLM_REPORT_MAX_ATTEMPTS + (extra_attempts if rate_limited else 0)
                    if attempt >= attempt_limit or not _can_retry_model(model_index):
                        break
                    if not rate_limited:
                        await asyncio.sleep(min(8, 2 ** (attempt - 1)))

                if not switch_protocol:
                    break

    if len(image_rejections) == len(configured_models):
        raise ImageInputUnsupportedError(
            "本轮可用模型均不支持图片输入。请联系管理员在「模型管理」中为追问环节"
            "配置支持图片识别的多模态模型，并检查备用模型。"
        ) from last_error
    detail = _safe_error_text(
        str(last_error or "unknown error"),
        request_api_key,
    )
    raise RuntimeError(
        "LLM generation failed after retries; "
        f"models={','.join(configured_models)}; last_error={detail}"
    ) from last_error
