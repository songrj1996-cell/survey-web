"""storage/history:历史记录文件(history.json)读写 + 报告编号(R-NNN)维护。

只负责读写与编号;归属人过滤、可见性判断等逻辑在 core/security。
"""
import json
import os
import re
import tempfile
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TypeVar

from app.core.config import HISTORY_FILE
from app.core.time_utils import BEIJING_TZ, parse_to_beijing


_HISTORY_LOCK = threading.RLock()
_MutationResult = TypeVar("_MutationResult")
_CACHE_PATH: str | None = None
_CACHE_STAT: tuple[int, int, int] | None = None
_CACHE_DATA: list | None = None
_CACHE_ALL_NUMBERED = False
_CACHE_REVISION = 0


def _stat_key(stat: os.stat_result) -> tuple[int, int, int]:
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def _file_stat_key(path: str) -> tuple[int, int, int] | None:
    try:
        return _stat_key(os.stat(path))
    except FileNotFoundError:
        return None


def _load_history_from_disk_unlocked() -> list:
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def _set_cache_unlocked(
    path: str | None, stat_key: tuple[int, int, int] | None, data: list | None
) -> None:
    global _CACHE_PATH, _CACHE_STAT, _CACHE_DATA, _CACHE_ALL_NUMBERED, _CACHE_REVISION
    _CACHE_PATH, _CACHE_STAT, _CACHE_DATA = path, stat_key, data
    _CACHE_ALL_NUMBERED = isinstance(data, list) and all(
        isinstance(entry, dict) and bool(entry.get("report_no")) for entry in data
    )
    _CACHE_REVISION += 1


def clear_history_cache() -> None:
    with _HISTORY_LOCK:
        _set_cache_unlocked(None, None, None)


def get_history_cache_token() -> tuple[int, list | None]:
    """Return the revision and identity of the current read-only snapshot."""
    with _HISTORY_LOCK:
        return _CACHE_REVISION, _CACHE_DATA


def _load_history_unlocked() -> list:
    path = os.path.abspath(HISTORY_FILE)
    stat_key = _file_stat_key(path)
    if stat_key is None:
        if _CACHE_DATA is not None:
            _set_cache_unlocked(None, None, None)
        return []
    if _CACHE_DATA is not None and _CACHE_PATH == path and _CACHE_STAT == stat_key:
        return _CACHE_DATA
    data = _load_history_from_disk_unlocked()
    _set_cache_unlocked(path, stat_key, data)
    return data


def _load_history() -> list:
    """Read a shared snapshot. Mutations must go through mutate_history."""
    with _HISTORY_LOCK:
        return _load_history_unlocked()


def _copy_json_value(value):
    """Detach a persisted value, matching JSON's list and object-key types."""
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            return json.loads(json.dumps(value, ensure_ascii=False))
        return {key: _copy_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_copy_json_value(item) for item in value]
    return value


def _save_history_unlocked(history: list) -> None:
    target = Path(os.path.abspath(HISTORY_FILE))
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, separators=(",", ":"))
            # Transaction results and session-owned inputs must not alias the cache.
            snapshot = _copy_json_value(history)
            f.flush()
            os.fsync(f.fileno())
        written_key = _file_stat_key(temp_path)
        os.replace(temp_path, target)
        try:
            stat_key = _file_stat_key(str(target))
        except OSError:
            stat_key = None
        # An external replacement between our write and stat must not be
        # associated with this snapshot.
        if stat_key is not None and stat_key == written_key:
            _set_cache_unlocked(str(target), stat_key, snapshot)
        else:
            _set_cache_unlocked(None, None, None)
    finally:
        try:
            os.unlink(temp_path)
        except FileNotFoundError:
            pass


def _save_history(history: list) -> None:
    with _HISTORY_LOCK:
        _save_history_unlocked(history)


def mutate_history(callback: Callable[[list], _MutationResult]) -> _MutationResult:
    """Run one history read-modify-write transaction under the process lock.

    ``callback`` receives the loaded list and may mutate it in place. Its return
    value is passed back to the caller. If it raises, history is not written.
    """
    with _HISTORY_LOCK:
        history = _load_history_from_disk_unlocked()
        result = callback(history)
        _save_history_unlocked(history)
        return result


def _history_no_value(report_no: str) -> int:
    m = re.match(r"^R-(\d+)$", str(report_no or "").strip())
    return int(m.group(1)) if m else 0


def _assign_history_report_numbers(history: list) -> bool:
    if not history:
        return False
    dirty = False
    used = {_history_no_value(h.get("report_no", "")) for h in history}
    used.discard(0)
    next_no = max(used or {0}) + 1
    missing = [h for h in history if not h.get("report_no")]
    earliest = datetime.min.replace(tzinfo=BEIJING_TZ)
    missing.sort(key=lambda h: parse_to_beijing(h.get("created_at")) or earliest)
    for h in missing:
        while next_no in used:
            next_no += 1
        h["report_no"] = f"R-{next_no:03d}"
        used.add(next_no)
        dirty = True
    return dirty


def _load_history_with_report_numbers(*, seed_if_missing: list | None = None) -> list:
    """Load a read-only snapshot, persisting missing report numbers if needed."""
    with _HISTORY_LOCK:
        history = _load_history_unlocked()
        if history is _CACHE_DATA:
            if _CACHE_ALL_NUMBERED:
                return history
            history = [dict(item) for item in history]
        elif seed_if_missing:
            history = [dict(item) for item in seed_if_missing]
        if _assign_history_report_numbers(history) or (history and _CACHE_DATA is None):
            _save_history_unlocked(history)
            return _CACHE_DATA if _CACHE_DATA is not None else history
        return history


def _ensure_history_report_numbers(history: list, *, save: bool = True) -> list:
    if not history or not any(not item.get("report_no") for item in history):
        return history
    if save:
        return _load_history_with_report_numbers(seed_if_missing=history)
    else:
        _assign_history_report_numbers(history)
    return history


def _next_history_report_no(history: list) -> str:
    _ensure_history_report_numbers(history, save=False)
    max_no = max((_history_no_value(h.get("report_no", "")) for h in history), default=0)
    return f"R-{max_no + 1:03d}"
