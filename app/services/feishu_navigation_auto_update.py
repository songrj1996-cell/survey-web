"""Repair registered report links after Wiki moves, by event or bounded polling."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import time

from app.core import config
from app.core.runtime_logging import runtime_log
from app.integrations import feishu_client
from app.services.feishu_evidence_navigation import (
    navigation_document_identity,
    prepare_wiki_navigation_updates,
)
from app.storage import feishu_navigation as storage

_EVENTS = {"drive.file.read_v1", "drive.file.edit_v1", "drive.file.title_updated_v1"}
_WATCH_DELAYS = (30, 60, 120, 300, 600, 1800, 3600, 7200, 21600)


class NavigationEventUnavailable(RuntimeError):
    pass


def app_credentials_ready() -> bool:
    return bool(feishu_client.FEISHU_APP_ID and feishu_client.FEISHU_APP_SECRET)


def verification_ready() -> bool:
    return bool(
        config.FEISHU_EVENT_VERIFICATION_TOKEN and config.FEISHU_EVENT_ENCRYPT_KEY
        and app_credentials_ready()
    )


async def register_exported_navigation(doc_token: str, doc_url: str, *, recipient_open_id: str = "", title: str = "") -> bool:
    """Registration adds local metadata only; subscription runs off the export path."""
    if not config.FEISHU_WIKI_AUTO_UPDATE_ENABLED:
        return False
    try:
        if not app_credentials_ready():
            raise NavigationEventUnavailable("app_credentials_not_configured")
        parsed_token, canonical = navigation_document_identity(doc_url)
        if parsed_token != doc_token:
            raise ValueError("exported document identity mismatch")
        return await asyncio.to_thread(
            storage.register_document, doc_token, canonical,
            recipient_open_id=recipient_open_id if config.FEISHU_NAVIGATION_NOTIFICATIONS_ENABLED else "",
            title=title,
        )
    except Exception as exc:
        runtime_log(
            "飞书链接维护", "warning",
            "登记自动更新任务失败，本次导出的正文不受影响",
            error=type(exc).__name__,
        )
        return False


async def register_existing_document(doc_url: str) -> bool:
    """Explicit admin bootstrap; never discovers/scans the user's other documents."""
    token, canonical = navigation_document_identity(doc_url)
    if not config.FEISHU_WIKI_AUTO_UPDATE_ENABLED or not app_credentials_ready():
        raise NavigationEventUnavailable("automatic_navigation_not_configured")
    return await asyncio.to_thread(storage.register_document, token, canonical)


async def accept_navigation_event(body: bytes, headers: dict) -> dict:
    if not verification_ready():
        raise NavigationEventUnavailable("event_verification_not_configured")
    payload = feishu_client.decode_navigation_event(
        body, headers, verification_token=config.FEISHU_EVENT_VERIFICATION_TOKEN,
        encrypt_key=config.FEISHU_EVENT_ENCRYPT_KEY, app_id=feishu_client.FEISHU_APP_ID,
        max_age_seconds=config.FEISHU_EVENT_MAX_AGE_SECONDS,
    )
    if payload.get("type") == "url_verification":
        return {"challenge": payload["challenge"]}
    if not config.FEISHU_WIKI_AUTO_UPDATE_ENABLED:
        return {"code": 0}
    header, event = payload["header"], payload.get("event", {})
    if not isinstance(event, dict):
        raise ValueError("invalid event data")
    if header.get("event_type") not in _EVENTS or event.get("file_type") != "docx":
        return {"code": 0}
    # Persist the event before acknowledging it; unknown documents do no API work.
    await asyncio.to_thread(
        storage.enqueue_event, event.get("file_token"), header.get("event_id"),
        cooldown=config.FEISHU_NAVIGATION_COOLDOWN_SECONDS,
    )
    return {"code": 0}


def _watching_result(job: dict, deadline: float | None, *, expired: bool) -> dict:
    """Schedule only successful, in-window checks. A late retry keeps its error."""
    result = {"status": "watching", "last_error": ""}
    if deadline is None:
        return result
    if expired and (error := job.get("last_error")):
        runtime_log("飞书链接维护", "error", "知识库查询失败且已到轮询时限，停止重试", error=error)
        return {"status": "failed", "last_error": error, "watch_next_at": 0}

    now = time.time()
    checks = job.get("watch_checks", 0)
    if not expired:
        result["watch_checks"] = checks + 1
    if expired or now >= deadline:
        result["watch_next_at"] = 0
        runtime_log("飞书链接维护", "info", "等待移入知识库已到时限，已停止轮询这份文档")
    else:
        delay = _WATCH_DELAYS[min(checks, len(_WATCH_DELAYS) - 1)]
        result["watch_next_at"] = min(now + delay, deadline)
    return result


async def process_navigation_job(job: dict) -> None:
    token = job["doc_token"]
    subscribed, changed = job["subscribed"], 0
    result = {}
    try:
        async with asyncio.timeout(config.FEISHU_NAVIGATION_JOB_TIMEOUT_SECONDS):
            event_mode = verification_ready()
            if event_mode and not subscribed:
                await feishu_client.subscribe_navigation_events(token)
                subscribed = True
            deadline = None
            if not event_mode and config.FEISHU_NAVIGATION_WATCH_POLL_ENABLED:
                deadline = job["created_at"] + config.FEISHU_NAVIGATION_WATCH_TTL_SECONDS
            # A late worker must not start another lookup after the deadline.
            # A confirmed move may still need a bounded retry to finish the repair.
            expired = deadline is not None and time.time() >= deadline and not job.get("wiki_url")
            wiki_url = None if expired else await feishu_client.resolve_navigation_wiki_url(token, job["doc_url"])
            if wiki_url is None:
                result = _watching_result(job, deadline, expired=expired)
            else:
                await asyncio.to_thread(
                    storage.mark_navigation_started, token, job["claim_id"], wiki_url,
                    notify=config.FEISHU_NAVIGATION_NOTIFICATIONS_ENABLED,
                )
                snapshot = await feishu_client.get_navigation_snapshot(token)
                prepared = prepare_wiki_navigation_updates(
                    snapshot["blocks"], token, job["doc_url"], wiki_url,
                )
                if prepared["updates"]:
                    changed = await feishu_client.update_navigation_blocks(
                        token, snapshot["revision_id"], prepared["updates"],
                    )
                    # Read back real block IDs and link targets before reporting completion.
                    verified = await feishu_client.get_navigation_snapshot(token)
                    remaining = prepare_wiki_navigation_updates(
                        verified["blocks"], token, job["doc_url"], wiki_url,
                    )
                    if remaining["updates"]:
                        raise feishu_client.FeishuNavigationAPIError("verification", "links_remaining")
                    prepared = remaining
                skipped = prepared["skipped_links"]
                result = {
                    "status": "completed_with_skips" if skipped else "completed",
                    "wiki_url": wiki_url, "last_error": "",
                    "skipped_links": skipped,
                }
    except Exception as exc:
        retryable = not isinstance(exc, ValueError)
        retry_after = 0
        if isinstance(exc, feishu_client.FeishuNavigationAPIError):
            changed += exc.updated_blocks
            retryable = exc.retryable
            reason = f"{exc.operation}:{exc.code}"
            retry_after = exc.retry_after
        else:
            reason = type(exc).__name__
        retry = retryable and job["attempts"] < config.FEISHU_NAVIGATION_MAX_ATTEMPTS
        result = {
            "status": "pending" if retry else "failed",
            "next_at": time.time() + max(
                retry_after, config.FEISHU_NAVIGATION_COOLDOWN_SECONDS * job["attempts"],
            ),
            "last_error": reason,
        }
        runtime_log(
            "飞书链接维护",
            "warning" if retry else "error",
            "知识库链接自动更新未完成，将自动重试" if retry else "知识库链接自动更新最终失败",
            status=result["status"], error=reason,
        )
    result.update(subscribed=subscribed, updated_blocks=job["updated_blocks"] + changed)
    await asyncio.to_thread(
        storage.finish_job, token, job["claim_id"], result,
        followup_delay=config.FEISHU_NAVIGATION_COOLDOWN_SECONDS,
        notify=config.FEISHU_NAVIGATION_NOTIFICATIONS_ENABLED,
    )


def _notification_text(job: dict) -> str:
    title = job.get("title") or "调研报告"
    stage = job["stage"]
    if stage == "started":
        text = f"正在检查并更新《{title}》的知识库证据链接。"
    elif stage == "completed":
        text = f"《{title}》的证据和返回链接已更新，可在知识库文档内跳转。"
    elif stage == "completed_with_skips":
        text = f"《{title}》的链接更新部分完成：已处理能确认的链接，还有 {job.get('skipped_links', 0)} 处未处理，请检查文档中的相关链接。"
    elif stage == "failed":
        text = f"《{title}》的证据链接自动更新暂时失败，本轮自动重试已结束。部分链接可能仍是原地址；请检查机器人文档权限，或联系平台维护者查看处理状态。"
    else:
        raise ValueError("invalid notification stage")
    return f"{text}\n文档：{job['url']}"


async def process_navigation_notification(job: dict) -> None:
    sent, retryable, error, retry_after = False, True, "", 0
    try:
        await feishu_client.send_navigation_notification(
            job["recipient_open_id"], _notification_text(job), job["id"],
            timeout=config.FEISHU_NAVIGATION_NOTIFICATION_TIMEOUT_SECONDS,
        )
        sent = True
    except Exception as exc:
        error = type(exc).__name__
        if isinstance(exc, feishu_client.FeishuNavigationAPIError):
            retryable, retry_after = exc.retryable, exc.retry_after
            error = f"{exc.operation}:{exc.code}"
        elif isinstance(exc, ValueError):
            retryable = False
        runtime_log(
            "飞书链接维护", "warning",
            "链接更新结果通知发送失败",
            error=error,
        )
    await asyncio.to_thread(
        storage.finish_notification, job, sent=sent, retryable=retryable,
        max_attempts=config.FEISHU_NAVIGATION_NOTIFICATION_MAX_ATTEMPTS,
        delay=max(retry_after, config.FEISHU_NAVIGATION_NOTIFICATION_RETRY_SECONDS * job["attempts"]),
        error=error,
    )


async def _notification_worker(stop: asyncio.Event) -> None:
    # Independent from document processing: a slow/failing message never blocks a repair.
    while not stop.is_set():
        try:
            job = await asyncio.to_thread(
                storage.claim_notification,
                lease_seconds=config.FEISHU_NAVIGATION_NOTIFICATION_TIMEOUT_SECONDS + 10,
                max_attempts=config.FEISHU_NAVIGATION_NOTIFICATION_MAX_ATTEMPTS,
                ttl_seconds=config.FEISHU_NAVIGATION_NOTIFICATION_TTL_SECONDS,
            )
            if job:
                await process_navigation_notification(job)
                continue
        except Exception as exc:
            runtime_log(
                "飞书链接维护", "warning",
                "通知后台任务本轮处理失败，将在下一轮继续",
                error=type(exc).__name__,
            )
        try:
            await asyncio.wait_for(stop.wait(), timeout=config.FEISHU_NAVIGATION_WORKER_INTERVAL_SECONDS)
        except TimeoutError:
            pass


async def _worker(stop: asyncio.Event) -> None:
    for url in config.FEISHU_NAVIGATION_SEED_DOC_URLS:
        try:
            await register_existing_document(url)
        except Exception as exc:
            runtime_log(
                "飞书链接维护", "warning",
                "预设文档登记失败，其他文档仍会继续处理",
                error=type(exc).__name__,
            )
    while not stop.is_set():
        try:
            job = await asyncio.to_thread(
                storage.claim_job,
                lease_seconds=config.FEISHU_NAVIGATION_JOB_TIMEOUT_SECONDS + 15,
                max_attempts=config.FEISHU_NAVIGATION_MAX_ATTEMPTS,
                notify=config.FEISHU_NAVIGATION_NOTIFICATIONS_ENABLED,
                poll_watching=not verification_ready() and config.FEISHU_NAVIGATION_WATCH_POLL_ENABLED,
            )
            if job:
                await process_navigation_job(job)
                continue
        except Exception as exc:
            runtime_log(
                "飞书链接维护", "warning",
                "链接更新后台任务本轮失败，将在下一轮继续",
                error=type(exc).__name__,
            )
        try:
            await asyncio.wait_for(stop.wait(), timeout=config.FEISHU_NAVIGATION_WORKER_INTERVAL_SECONDS)
        except TimeoutError:
            pass


@asynccontextmanager
async def navigation_lifespan(app):
    """A disabled installation performs no registry or network operations."""
    if not config.FEISHU_WIKI_AUTO_UPDATE_ENABLED:
        yield
        return
    if not app_credentials_ready():
        runtime_log(
            "飞书链接维护", "warning",
            "自动更新未启动，缺少飞书应用 ID 或密钥",
        )
        yield
        return
    if verification_ready():
        mode = "事件驱动模式"
    elif config.FEISHU_NAVIGATION_WATCH_POLL_ENABLED:
        mode = f"内网有界轮询模式，首次复查间隔 {_WATCH_DELAYS[0]} 秒"
    else:
        mode = "未配置完整事件验证且轮询已关闭，仅在登记后检查一次"
    runtime_log("飞书链接维护", "info", f"知识库链接自动更新已启动，{mode}")
    stop = asyncio.Event()
    task = asyncio.create_task(_worker(stop), name="feishu-navigation")
    notifications = (asyncio.create_task(_notification_worker(stop), name="feishu-navigation-notifications")
                     if config.FEISHU_NAVIGATION_NOTIFICATIONS_ENABLED else None)
    try:
        yield
    finally:
        stop.set()
        tasks = [task] + ([notifications] if notifications is not None else [])
        for running in tasks:
            running.cancel()
        for running in tasks:
            with suppress(asyncio.CancelledError):
                await running
