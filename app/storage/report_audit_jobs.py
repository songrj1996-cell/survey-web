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

_thread_lock = threading.RLock()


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
            _sync_directory(target.parent)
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

    def records(self):
        with self.locked():
            return [json.loads(path.read_text(encoding="utf-8"))
                    for path in sorted(self.root.glob("*.json"))
                    if re.fullmatch(r"[a-f0-9]{32}", path.stem)]
