"""storage/audit_store:审计日志文件(audit_logs.json)的读取 / 追加 / 裁剪。

只负责读写;审计事件的构造(获取 IP、组装 user、组装 entry)在 core/audit。
"""
import json
import os
import tempfile
import threading
import time
from copy import deepcopy
from pathlib import Path

from app.core.config import AUDIT_LOG_FILE, MAX_AUDIT_LOGS
from app.core.runtime_logging import runtime_log


_AUDIT_LOCK = threading.RLock()
_CACHE_KEY: tuple[str, int, int, int] | None = None
_CACHE_LOGS: list[dict] = []


def _file_key(path: str) -> tuple[str, int, int, int]:
    stat = os.stat(path)
    return path, stat.st_mtime_ns, stat.st_size, stat.st_ino


def _load_audit_logs_unlocked() -> list[dict]:
    global _CACHE_KEY, _CACHE_LOGS
    path = os.path.abspath(AUDIT_LOG_FILE)
    try:
        key = _file_key(path)
        if _CACHE_KEY == key:
            return _CACHE_LOGS
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data = data.get("logs", [])
        _CACHE_LOGS = data if isinstance(data, list) else []
        _CACHE_KEY = key
    except Exception:
        _CACHE_KEY, _CACHE_LOGS = None, []
    return _CACHE_LOGS


def _load_audit_logs() -> list[dict]:
    with _AUDIT_LOCK:
        # Admin responses include nested metadata from stored events.
        return deepcopy(_load_audit_logs_unlocked())


def _replace_audit_file(temp_path: str, path: str) -> None:
    # Windows can hold the target briefly while another process scans it.
    for delay in (0.005, 0.01, 0.02, 0.04):
        try:
            os.replace(temp_path, path)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in {5, 32, 33}:
                raise
            time.sleep(delay)
    os.replace(temp_path, path)


def _save_audit_logs_unlocked(logs: list[dict]) -> None:
    global _CACHE_KEY, _CACHE_LOGS
    path = os.path.abspath(AUDIT_LOG_FILE)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    trimmed = logs[:MAX_AUDIT_LOGS]
    payload = json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"))
    fd, temp_path = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        written_key = _file_key(temp_path)[1:]
        _replace_audit_file(temp_path, path)
        try:
            key = _file_key(path)
        except OSError:
            key = None
        if key is not None and key[1:] == written_key:
            _CACHE_KEY, _CACHE_LOGS = key, trimmed
        else:
            _CACHE_KEY, _CACHE_LOGS = None, []
    finally:
        try:
            os.unlink(temp_path)
        except FileNotFoundError:
            pass


def _save_audit_logs(logs: list[dict]) -> None:
    with _AUDIT_LOCK:
        isolated_logs = json.loads(json.dumps(logs, ensure_ascii=False))
        _save_audit_logs_unlocked(isolated_logs)


def _append_audit_log(entry: dict) -> None:
    try:
        with _AUDIT_LOCK:
            logs = list(_load_audit_logs_unlocked())
            logs.insert(0, json.loads(json.dumps(entry, ensure_ascii=False)))
            _save_audit_logs_unlocked(logs)
    except Exception as exc:
        runtime_log("审计记录", "error", "写入审计记录失败", error=exc)
