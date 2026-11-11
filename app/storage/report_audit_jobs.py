"""Locked JSON records and lease primitives. No business flow or model calls."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

from app.core.config import DATA_DIR
from app.core.file_lock import acquire_exclusive_file_lock, release_file_lock
from app.core.runtime_logging import runtime_log

_thread_lock = threading.RLock()
_directory_sync_warned = set()


class RevisionConflict(ValueError):
    pass


def _sync_directory(path):
    """Sync POSIX rename metadata; Windows directory fsync is unavailable.

    File fsync still precedes replacement on Windows; power-loss durability of
    the directory entry is not guaranteed by this implementation.
    """
    if os.name == "nt":
        return
    descriptor = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_replaced_directory(path, identifier):
    """A failed directory sync cannot undo a completed file replacement."""
    key = str(path.resolve())
    try:
        _sync_directory(path)
    except OSError as exc:
        if key not in _directory_sync_warned:
            runtime_log("核验进度", "warning",
                        "核验文件已替换，但目录同步未完成，断电持久性尚未确认；已保存结果保留，请检查文件系统",
                        run_id=identifier, stage="目录同步", directory=path.name, error_type=type(exc).__name__,
                        **{"系统错误码": exc.errno, "Windows 错误码": getattr(exc, "winerror", None)})
            _directory_sync_warned.add(key)
    else:
        _directory_sync_warned.discard(key)


class JobStore:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else Path(DATA_DIR) / "report_audit_jobs"

    def path(self, identifier):
        if not re.fullmatch(r"[a-f0-9]{32}", str(identifier)):
            raise ValueError("无效的核验任务编号")
        return self.root / (identifier + ".json")

    @contextmanager
    def locked(self):
        with _thread_lock:
            self.root.mkdir(parents=True, exist_ok=True)
            with (self.root / ".lock").open("a+b") as handle:
                acquire_exclusive_file_lock(handle.fileno())
                try:
                    yield
                finally:
                    release_file_lock(handle.fileno())

    def _read(self, identifier):
        path = self.path(identifier)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def read(self, identifier):
        with self.locked():
            return self._read(identifier)

    def _write(self, identifier, value):
        target = self.path(identifier)
        temporary = target.with_suffix("." + uuid.uuid4().hex + ".tmp")
        try:
            with temporary.open("x", encoding="utf-8") as handle:
                json.dump(value, handle, ensure_ascii=False, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(4):
                try:
                    os.replace(temporary, target)
                    break
                except PermissionError:
                    # Windows may briefly deny replacement while another local
                    # handle is releasing. Retry this same durable temp file;
                    # never issue another model request to recover a save.
                    if attempt == 3:
                        raise
                    time.sleep((0.02, 0.05, 0.10)[attempt])
            _sync_replaced_directory(target.parent, identifier)
        finally:
            temporary.unlink(missing_ok=True)

    def create(self, identifier, value):
        with self.locked():
            previous = self._read(identifier)
            if previous is not None:
                return previous, False
            record = deepcopy(value)
            record.update(id=identifier, revision=0)
            self._write(identifier, record)
            return record, True

    def mutate(self, identifier, callback, *, expected_revision=None):
        with self.locked():
            record = self._read(identifier)
            if record is None:
                raise ValueError("核验任务不存在")
            if expected_revision is not None and record["revision"] != expected_revision:
                raise RevisionConflict("核验进度已更新，请刷新后重试")
            result = callback(record)
            record["revision"] += 1
            self._write(identifier, record)
            return deepcopy(record), deepcopy(result)

    def records(self, *, on_error=None):
        """Scan with optional per-file isolation; never alter a damaged record.

        The error handler receives only the indexed ID and exception type,
        outside the storage lock. Without a handler retain strict reads so a
        caller cannot unknowingly treat a partial scan as a complete listing.
        """
        records, failures = [], []
        with self.locked():
            for path in sorted(self.root.glob("*.json")):
                if not re.fullmatch(r"[a-f0-9]{32}", path.stem):
                    continue
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(record, dict) or record.get("id") != path.stem:
                        raise ValueError("记录结构或索引编号不一致")
                except (OSError, ValueError) as exc:
                    if on_error is None:
                        raise
                    failures.append((path.stem, type(exc).__name__))
                else:
                    records.append(record)
        for identifier, error_type in failures:
            on_error(identifier, error_type)
        return records
