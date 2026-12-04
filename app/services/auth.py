"""services/auth:登录态解析与访问控制判断。

读写 storage 或调用 integrations 的鉴权函数放在这里;
纯判断逻辑（_whitelist_match / _is_admin / _login_denied_reason 等）仍在 core/security。
"""
import time
from dataclasses import dataclass
from types import SimpleNamespace

from fastapi import HTTPException, Request

from app.core.config import (
    COOKIE_NAME,
    FEISHU_ADMIN_EMAILS,
    FEISHU_ALLOWED_EMAILS,
    FEISHU_LOGIN_REQUIRED,
)
from app.core.security import ALL_PERMS, _is_admin, _whitelist_match
from app.core.feature_permissions import permission_levels
from app.integrations import feishu_client
from app.storage.logins import _save_web_logins, _sync_web_logins_from_disk, web_logins
from app.storage.whitelist import _load_whitelist


_REQUEST_LOGIN_CACHE_ATTR = "_survey_web_login_candidate"
_REQUEST_LOGIN_MISSING = object()


@dataclass(frozen=True)
class _BackgroundJobRequest:
    """Internal request snapshot created after the normal HTTP checks."""

    login: dict | None
    client_ip: str

    @property
    def client(self):
        return SimpleNamespace(host=self.client_ip)

    @property
    def headers(self):
        return {}

    async def is_disconnected(self):
        return False


def _request_login_candidate(request: Request) -> tuple[str, dict | None]:
    cached = getattr(request.state, _REQUEST_LOGIN_CACHE_ATTR, _REQUEST_LOGIN_MISSING)
    sid = request.cookies.get(COOKIE_NAME, "")
    if cached is not _REQUEST_LOGIN_MISSING:
        return sid, cached
    if not sid:
        setattr(request.state, _REQUEST_LOGIN_CACHE_ATTR, None)
        return "", None
    _sync_web_logins_from_disk()
    login = web_logins.get(sid)
    setattr(request.state, _REQUEST_LOGIN_CACHE_ATTR, login)
    return sid, login


def _login_for_request_logging(request: Request) -> dict | None:
    """只读取请求发起人，不刷新或改写登录态。"""
    _sid, login = _request_login_candidate(request)
    if not login:
        return None
    if login.get("expires_at", 0) and login["expires_at"] < time.time():
        return None
    return login


async def _current_login(request: Request | _BackgroundJobRequest) -> dict | None:
    """从 cookie 取登录态；token 临过期则尝试刷新。返回 None 表示未登录。"""
    if isinstance(request, _BackgroundJobRequest):
        return request.login
    sid, login = _request_login_candidate(request)
    if not login:
        return None
    now = time.time()
    if login.get("expires_at", 0) and login["expires_at"] < now:
        web_logins.pop(sid, None)
        setattr(request.state, _REQUEST_LOGIN_CACHE_ATTR, None)
        _save_web_logins()
        return None
    if login.get("exp", 0) < time.time() + 120 and login.get("refresh"):
        try:
            fresh = await feishu_client.refresh_token(login["refresh"])
            login.update(fresh)
            _save_web_logins()
        except Exception:
            web_logins.pop(sid, None)
            setattr(request.state, _REQUEST_LOGIN_CACHE_ATTR, None)
            _save_web_logins()
            return None
    return login


def _login_allowed(login: dict | None) -> bool:
    if not FEISHU_LOGIN_REQUIRED:
        return True
    if not login:
        return False
    if _is_admin(login):
        return True
    for u in _load_whitelist():
        if _whitelist_match(u, login):
            return True
    if not FEISHU_ADMIN_EMAILS and not FEISHU_ALLOWED_EMAILS and not _load_whitelist():
        return True
    return False


def _get_user_perms(login: dict | None) -> list[str]:
    if not FEISHU_LOGIN_REQUIRED:
        return list(ALL_PERMS)
    if not login:
        return []
    if _is_admin(login):
        return list(ALL_PERMS)
    for u in _load_whitelist():
        if _whitelist_match(u, login):
            return list(permission_levels(u))
    return []


def _get_user_permission_levels(login: dict | None) -> dict[str, str]:
    if not FEISHU_LOGIN_REQUIRED or _is_admin(login):
        return {key: ("read" if key == "audit" else "use") for key in ALL_PERMS}
    if not login:
        return {}
    for user in _load_whitelist():
        if _whitelist_match(user, login):
            return permission_levels(user)
    return {}


async def _require_feature(request: Request, feature: str, *, action: str | None = None) -> dict | None:
    """Require one backend feature permission; UI visibility is not an auth boundary."""
    login = await _current_login(request)
    if action is None:
        path = request.url.path
        runs_model = any(part in path for part in ("/run", "/preprocess"))
        action = "read" if request.method == "GET" and not runs_model else "use"
    if feature not in _get_user_perms(login):
        raise HTTPException(status_code=403, detail="当前账号没有此功能权限")
    if action != "read" and _get_user_permission_levels(login).get(feature) != "use":
        raise HTTPException(status_code=403, detail="当前功能保留了历史只读限制，不能执行此操作")
    if feature == "members" and not _is_admin(login):
        raise HTTPException(status_code=403, detail="成员权限管理需要管理员身份")
    return login


async def _require_admin(request: Request):
    login = await _current_login(request)
    if not _is_admin(login):
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return login


def _admin_user_rows() -> list[dict]:
    users = _load_whitelist()
    result = []
    for u in users:
        e = u.get("email", "").lower()
        result.append({
            "email": e,
            "name": u.get("name", "待补充姓名"),
            "perms": list(permission_levels(u)),
            "permission_levels": permission_levels(u),
            "revision": u.get("revision", 1),
            "permission_history": u.get("permission_history", []),
            "enabled": u.get("enabled", True),
            "is_admin": False,
        })
    admin_emails = set(FEISHU_ADMIN_EMAILS) | set(FEISHU_ALLOWED_EMAILS)
    existing = {u["email"] for u in result}
    for e in sorted(admin_emails):
        if e not in existing:
            result.insert(0, {"email": e, "name": "平台管理员", "perms": list(ALL_PERMS), "enabled": True, "is_admin": True})
        else:
            for u in result:
                if u["email"] == e:
                    u["is_admin"] = True
    return result
