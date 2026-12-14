"""services/audit:审计事件写入——需要 storage + 登录态解析。

纯工具（AUDIT_FEATURES / AUDIT_FEATURE_LABELS / _client_ip / _audit_user）仍在 core/audit。
"""
import asyncio
import uuid

from fastapi import Request

from app.core.audit import AUDIT_FEATURE_LABELS, _audit_user, _client_ip
from app.core.runtime_logging import runtime_log
from app.core.time_utils import beijing_now_iso
from app.services.auth import _current_login
from app.storage.audit_store import _append_audit_log


def _audit_log_from_login(
    request: Request | None,
    login: dict | None,
    feature: str,
    action: str,
    detail: str = "",
    *,
    status: str = "success",
    metadata: dict | None = None,
) -> None:
    entry = {
        "id": str(uuid.uuid4()),
        "ts": beijing_now_iso(timespec="seconds"),
        "feature": feature,
        "feature_label": AUDIT_FEATURE_LABELS.get(feature, feature),
        "action": action,
        "detail": str(detail or "")[:1000],
        "status": status,
        "ip": _client_ip(request),
        "metadata": metadata or {},
        **_audit_user(login),
    }
    _append_audit_log(entry)


async def audit_log(
    request: Request | None,
    feature: str,
    action: str,
    detail: str = "",
    *,
    status: str = "success",
    metadata: dict | None = None,
) -> None:
    try:
        login = await _current_login(request) if request else None
        await asyncio.to_thread(
            _audit_log_from_login, request, login, feature, action, detail, status=status, metadata=metadata
        )
    except Exception as exc:
        runtime_log("审计记录", "warning", "收集操作记录失败，业务操作将继续", error=exc)
