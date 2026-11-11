"""Atomic, immutable-input run files under DATA_DIR; no application decisions."""
from copy import deepcopy
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import threading
import uuid
from time import sleep
from app.core.config import DATA_DIR
from app.core.runtime_logging import runtime_log
from app.core.file_lock import acquire_exclusive_file_lock, release_file_lock


_REPLACE_RETRY_DELAYS = (0.02, 0.05)
_RETRYABLE_WINDOWS_ERRORS = {5, 32, 33}
_thread_lock = threading.RLock()
_directory_sync_warned = set()


def _sync_directory(path):
    """Sync rename metadata on POSIX; Python cannot fsync directories on Windows.

    Windows still flushes the file before replacement, but this does not claim
    that a sudden power loss cannot lose the directory entry.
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
            attempt = 1
            stage = "写入临时检查点"
            try:
                with temporary.open("x", encoding="utf-8") as handle:
                    json.dump(value, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                stage = "替换核验检查点"
                for attempt in range(1, len(_REPLACE_RETRY_DELAYS) + 2):
                    try:
                        os.replace(temporary, target)
                    except OSError as exc:
                        if (getattr(exc, "winerror", None) not in _RETRYABLE_WINDOWS_ERRORS
                                or attempt > len(_REPLACE_RETRY_DELAYS)):
                            raise
                        if attempt == 1:
                            runtime_log(
                                "核验进度", "warning", "核验检查点暂未能替换，正在有限重试；只重试本地保存，不重新调用模型",
                                run_id=run_id, stage=stage, attempt=attempt,
                                **{"Windows 错误码": exc.winerror},
                            )
                        sleep(_REPLACE_RETRY_DELAYS[attempt - 1])
                    else:
                        break
                stage = "同步检查点目录"
                _sync_replaced_directory(target.parent, run_id)
                if attempt > 1:
                    runtime_log("核验进度", "success", "核验检查点已在本地重试后保存",
                                run_id=run_id, stage=stage, attempt=attempt)
            except OSError as exc:
                runtime_log(
                    "核验进度", "error",
                    "核验检查点未能保存，未覆盖已有检查点；请稍后补全或联系管理员检查文件访问状态",
                    run_id=run_id, stage=stage, attempt=attempt, error_type=type(exc).__name__,
                    **{"系统错误码": exc.errno, "Windows 错误码": getattr(exc, "winerror", None)},
                )
                raise
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError as exc:
                    runtime_log(
                        "核验进度", "warning", "核验临时文件暂未能清理，请管理员检查文件访问状态；本次保存结果保持原样",
                        run_id=run_id, stage="清理核验临时文件", error_type=type(exc).__name__,
                        **{"系统错误码": exc.errno, "Windows 错误码": getattr(exc, "winerror", None)},
                    )
