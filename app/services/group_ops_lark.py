"""Local contact lookup shared by the isolated workspace and the in-memory test server."""
import re

from app.integrations import group_ops_lark as lark

_LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::([1-9][0-9]{0,4}))?")
_FAILURES = {
    "missing": (503, "本机未找到可用的飞书 CLI，请手动填写负责人"),
    "timeout": (504, "飞书联系人查询超时，请重试或手动填写"),
    "permission": (403, "飞书用户未获联系人搜索权限，请核对授权或手动填写"),
    "login": (403, "请先在本机重新登录飞书 CLI 用户账号，或手动填写"),
    "failed": (502, "暂时无法查询飞书联系人，请稍后重试或手动填写"),
}


class LocalLarkError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def search_contacts(query, *, workspace, expected_workspace, sandbox, client_host, scheme, host, origin):
    """All server-side arguments must come from the listener and request, never the JSON body."""
    authority = _LOCAL_HOST.fullmatch(host) if isinstance(host, str) else None
    if (sandbox is not True or client_host not in ("127.0.0.1", "::1")
            or scheme not in ("http", "https") or not authority
            or int(authority.group(1) or 0) > 65535 or origin != f"{scheme}://{host}"):
        raise LocalLarkError(403, "仅允许从本机隔离工作台查询飞书联系人")
    if not isinstance(expected_workspace, str) or not expected_workspace or workspace != expected_workspace:
        raise LocalLarkError(403, "工作台已变化，请刷新后重试")
    if (not isinstance(query, str) or len(query) > 50 or not query.strip()
            or not query.strip()[0].isalnum()
            or any(not (c.isalnum() or c in " .·'-_()（）@+") for c in query)):
        raise LocalLarkError(422, "请填写不超过 50 个字符的姓名或邮箱")
    try:
        return {"contacts": lark.search_users(query.strip())}
    except lark.LarkCLIError as exc:
        raise LocalLarkError(*_FAILURES.get(str(exc), _FAILURES["failed"])) from None
