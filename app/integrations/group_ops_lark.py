"""Native Lark CLI adapter. Only the user-only, read-only directory shortcut is exposed."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


class LarkCLIError(Exception):
    """Only a known reason may leave the integration, never stdout, stderr or argv."""


def _executable():
    if os.name != "nt":
        return shutil.which("lark-cli")
    # Never pass a search term through cmd.exe or an npm wrapper that auto-installs.
    native = shutil.which("lark-cli.exe")
    if native:
        return native
    shim = shutil.which("lark-cli.cmd")
    if shim:
        binary = Path(shim).parent / "node_modules" / "@larksuite" / "cli" / "bin" / "lark-cli.exe"
        if binary.is_file():
            return str(binary)
    return None


def _failure(stderr):
    # The CLI may prefix its error envelope with token-refresh warnings.
    start = stderr.find(b'{"ok"')
    if start < 0:
        start = stderr.find(b'{')
    try:
        obj = json.loads(stderr[start:])
    except (ValueError, RecursionError):
        return "failed"
    error = obj.get("error") if isinstance(obj, dict) else None
    if not isinstance(error, dict):
        return "failed"
    if (error.get("type") == "authorization" or error.get("subtype") == "missing_scope"
            or error.get("missing_scopes") or error.get("code") in (41050, 99991679)):
        return "permission"
    if error.get("type") in ("auth", "authentication") or error.get("code") in (99991663, 99991668):
        return "login"
    return "failed"


def search_users(query):
    """Return only contact-picker fields. Never change identity or auto-paginate."""
    executable = _executable()
    if not executable:
        raise LarkCLIError("missing")
    args = [executable, "contact", "+search-user", "--as", "user", "--exclude-external-users",
            "--lang", "zh_cn", "--page-size", "10", "--format", "json", "--query=" + query]
    env = {**os.environ, "LARKSUITE_CLI_NO_UPDATE_NOTIFIER": "1", "LARKSUITE_CLI_NO_SKILLS_NOTIFIER": "1"}
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, shell=False,
                                env=env, timeout=12, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise LarkCLIError("timeout") from None
    except OSError:
        raise LarkCLIError("missing") from None
    if result.returncode:
        raise LarkCLIError(_failure(result.stderr))
    try:
        envelope = json.loads(result.stdout)
    except (ValueError, RecursionError):
        raise LarkCLIError("failed") from None
    if not isinstance(envelope, dict) or envelope.get("ok") is not True:
        raise LarkCLIError("failed")
    if envelope.get("identity") != "user":
        raise LarkCLIError("login")
    data = envelope.get("data")
    rows = data.get("users") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise LarkCLIError("failed")
    contacts = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("is_cross_tenant"):
            continue
        uid = row.get("open_id")
        name = row.get("localized_name")
        if not isinstance(uid, str) or not re.fullmatch(r"ou_[a-zA-Z0-9_-]{1,96}", uid):
            continue
        if not isinstance(name, str) or not name.strip() or name == uid or uid in contacts:
            continue
        item = {"id": uid, "name": name.strip()[:100]}
        department = row.get("department")
        if isinstance(department, str) and department.strip():
            item["department"] = department.strip()[:160]
        contacts[uid] = item
        if len(contacts) == 10:
            break
    return list(contacts.values())
