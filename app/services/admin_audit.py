"""services/admin_audit:审计日志过滤查询。"""
from app.core.audit import AUDIT_FEATURES
from app.core.time_utils import BEIJING_TZ, parse_to_beijing
from app.services.auth import _admin_user_rows
from app.storage.audit_store import _load_audit_logs


def query_audit_logs(
    start: str = "",
    end: str = "",
    user: str = "",
    feature: str = "",
    limit: int = 300,
) -> dict:
    """过滤审计日志，返回前端所需的完整响应 dict。"""
    limit = max(20, min(int(limit or 300), 1000))
    user = (user or "").strip().lower()
    feature = (feature or "").strip()
    start = (start or "").strip()
    end = (end or "").strip()
    start_at = parse_to_beijing(start, naive_tz=BEIJING_TZ)
    end_at = parse_to_beijing(end, naive_tz=BEIJING_TZ)
    # datetime-local sends minute precision. Include the entire selected end minute.
    if end_at and len(end) == 16:
        end_at = end_at.replace(second=59, microsecond=999999)

    logs = _load_audit_logs()
    filtered = []
    for item in logs:
        if user and str(item.get("user_email", "")).strip().lower() != user:
            continue
        if feature and item.get("feature") != feature:
            continue
        if start or end:
            ts = parse_to_beijing(item.get("ts"))
            if ts is None or (start and (start_at is None or ts < start_at)):
                continue
            if end and (end_at is None or ts > end_at):
                continue
        filtered.append(item)

    return {
        "logs": filtered[:limit],
        "users": [{"email": user["email"], "name": user["name"]} for user in _admin_user_rows()],
        "features": AUDIT_FEATURES,
        "total": len(filtered),
        "limit": limit,
    }
