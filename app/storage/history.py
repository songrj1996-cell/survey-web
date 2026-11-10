"""storage/history:历史记录文件(history.json)读写 + 报告编号(R-NNN)维护。

只负责读写与编号;归属人过滤、可见性判断等逻辑在 core/security。
"""
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

from app.core.config import DATA_DIR, HISTORY_FILE
from app.core.file_lock import acquire_exclusive_file_lock, release_file_lock
from app.core.runtime_logging import runtime_log


_HISTORY_LOCK = threading.RLock()
_HISTORY_LOCK_STATE = threading.local()
_MutationResult = TypeVar("_MutationResult")


@contextmanager
def _locked_history():
    """Serialize this file across processes, preserving nested thread reads."""
    with _HISTORY_LOCK:
        target = Path(HISTORY_FILE).resolve()
        previous = getattr(_HISTORY_LOCK_STATE, "path", None)
        if previous == target:
            yield
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        # Keep synchronization files separate from history/version artifacts.
        # All workers use configured DATA_DIR; the resolved target distinguishes
        # different history files while a stable lock survives atomic replace.
        lock_root = Path(DATA_DIR) / "report_history_locks"
        lock_root.mkdir(parents=True, exist_ok=True)
        lock_name = hashlib.sha256(os.path.normcase(str(target)).encode("utf-8")).hexdigest() + ".lock"
        with (lock_root / lock_name).open("a+b") as handle:
            acquire_exclusive_file_lock(handle.fileno())
            _HISTORY_LOCK_STATE.path = target
            try:
                yield
            finally:
                _HISTORY_LOCK_STATE.path = previous
                release_file_lock(handle.fileno())


def _load_history_unlocked() -> list:
    if not os.path.exists(HISTORY_FILE):
        return []
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_history() -> list:
    with _locked_history():
        return _load_history_unlocked()


def _history_replace_log(level: str, message: str, **fields: object) -> None:
    try:
        runtime_log("报告保存", level, message, filename="history.json", **fields)
    except Exception:
        # Observability must never change whether the pending write succeeds.
        pass


def _replace_history_pending(source: Path, target: Path) -> None:
    """Retry only identical pending bytes, under the caller's history lock."""
    initial = source.stat()
    stamp = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    pending_hash = target_hash = None
    delays = (0.0, 0.02, 0.05)
    started = time.monotonic()
    for attempt in range(4):
        try:
            os.replace(source, target)
        except PermissionError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in {5, 32}:
                raise
            if attempt == 3:
                _history_replace_log("error", "历史结果仍无法保存，已停止重试；请检查存储状态，避免重复生成报告",
                                     code=exc.winerror, attempt=attempt + 1)
                raise
            if pending_hash is None:
                try:
                    if stamp(source.stat()) != stamp(initial):
                        raise ValueError("待保存文件已发生变化")
                    pending_hash = hashlib.sha256(source.read_bytes()).digest()
                    target_hash = hashlib.sha256(target.read_bytes()).digest() if target.exists() else None
                except (OSError, ValueError) as check_error:
                    _history_replace_log("error", "无法确认待保存文件保持原样，已停止保存恢复", code=exc.winerror)
                    raise exc from check_error
                _history_replace_log("warning", "历史结果保存遇到系统拒绝，正在原样重试保存；不会重新生成报告",
                                     code=exc.winerror)
            time.sleep(delays[attempt])
            try:
                current_target = hashlib.sha256(target.read_bytes()).digest() if target.exists() else None
                if (stamp(source.stat()) != stamp(initial)
                        or hashlib.sha256(source.read_bytes()).digest() != pending_hash
                        or current_target != target_hash):
                    raise ValueError("待保存文件或历史结果已发生变化")
            except (OSError, ValueError) as check_error:
                _history_replace_log("error", "保存期间文件状态发生变化，已停止原样恢复；不会覆盖变化后的历史结果", code=exc.winerror)
                raise exc from check_error
        else:
            if attempt:
                _history_replace_log("success", "历史结果已原样保存，无需重新生成报告", attempt=attempt + 1,
                                     elapsed_seconds=time.monotonic() - started)
            return


def _save_history_unlocked(history: list) -> None:
    target = Path(HISTORY_FILE)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        _replace_history_pending(Path(temp_path), target)
    finally:
        try:
            os.unlink(temp_path)
        except FileNotFoundError:
            pass


def _save_history(history: list) -> None:
    with _locked_history():
        _save_history_unlocked(history)


def mutate_history(callback: Callable[[list], _MutationResult]) -> _MutationResult:
    """Run one history read-modify-write transaction under thread/process locks.

    ``callback`` receives the loaded list and may mutate it in place. Its return
    value is passed back to the caller. If it raises, history is not written.
    """
    with _locked_history():
        history = _load_history_unlocked()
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
    missing.sort(key=lambda h: h.get("created_at", ""))
    for h in missing:
        while next_no in used:
            next_no += 1
        h["report_no"] = f"R-{next_no:03d}"
        used.add(next_no)
        dirty = True
    return dirty


def _load_history_with_report_numbers(*, seed_if_missing: list | None = None) -> list:
    """Load current history and persist missing report numbers under one lock."""
    with _locked_history():
        exists = os.path.exists(HISTORY_FILE)
        history = _load_history_unlocked() if exists else list(seed_if_missing or [])
        dirty = _assign_history_report_numbers(history)
        if dirty or (not exists and history):
            _save_history_unlocked(history)
        return history


def _ensure_history_report_numbers(history: list, *, save: bool = True) -> list:
    if not history or not any(not item.get("report_no") for item in history):
        return history
    if save:
        current = _load_history_with_report_numbers(seed_if_missing=history)
        history[:] = current
    else:
        _assign_history_report_numbers(history)
    return history


def _next_history_report_no(history: list) -> str:
    _ensure_history_report_numbers(history, save=False)
    max_no = max((_history_no_value(h.get("report_no", "")) for h in history), default=0)
    return f"R-{max_no + 1:03d}"
