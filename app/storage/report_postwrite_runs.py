"""Atomic, immutable-input run files under DATA_DIR; no application decisions."""
from copy import deepcopy
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import threading
import uuid
from app.core.config import DATA_DIR
from app.core.file_lock import acquire_exclusive_file_lock, release_file_lock

_thread_lock = threading.RLock()


class RunStore:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else Path(DATA_DIR) / "report_postwrite_runs"

    def _path(self, run_id):
        if not re.fullmatch(r"[a-f0-9]{32}", str(run_id)):
            raise ValueError("无效的核验运行编号")
        return self.root / f"{run_id}.json"

    def create(self, inputs, state=None):
        run_id = uuid.uuid4().hex
        self.save(run_id, {"inputs": deepcopy(inputs), "state": deepcopy(state or {})}, create=True)
        return run_id

    @contextmanager
    def _locked(self):
        # Readers also participate: Windows cannot replace a JSON file while
        # an ordinary Python reader still has its handle open.
        with _thread_lock:
            self.root.mkdir(parents=True, exist_ok=True)
            with (self.root / ".lock").open("a+b") as handle:
                acquire_exclusive_file_lock(handle.fileno())
                try:
                    yield
                finally:
                    release_file_lock(handle.fileno())

    def _read(self, target):
        return json.loads(target.read_text(encoding="utf-8"))

    def load(self, run_id):
        target = self._path(run_id)
        with self._locked():
            return self._read(target)

    def save(self, run_id, value, *, create=False):
        target = self._path(run_id)
        with self._locked():
            if create and target.exists():
                raise ValueError("核验运行已存在")
            if not create:
                previous = self._read(target)
                if value.get("inputs") != previous.get("inputs"):
                    raise ValueError("冻结输入不能修改")
            temporary = target.with_suffix(f".{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
