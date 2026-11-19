"""Locked atomic storage for catalog metadata, independent of version history."""
import json
from copy import deepcopy
import os
from pathlib import Path
import threading
import uuid

from pydantic import ValidationError

from app.core import config
from app.schemas.llm_model_catalog_sync import SyncDocument
from app.storage.llm_model_settings import _write_lock

MAX_BYTES = 4 * 1024 * 1024
_thread_lock = threading.RLock()


class CatalogStorageError(Exception):
    pass


def read_document():
    try:
        with Path(config.LLM_MODEL_CATALOG_SYNC_FILE).open("rb") as source:
            body = source.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise CatalogStorageError("模型同步文件超过允许大小，原文件未改动")
        return SyncDocument.model_validate(json.loads(body)).model_dump()
    except FileNotFoundError:
        return SyncDocument().model_dump()
    except (OSError, ValueError, ValidationError) as exc:
        raise CatalogStorageError("模型同步文件无法读取或结构异常，原文件未改动") from exc


def update_document(update):
    path = Path(config.LLM_MODEL_CATALOG_SYNC_FILE)
    temporary = None
    try:
        with _thread_lock, _write_lock(path):
            previous = read_document()
            value = SyncDocument.model_validate(update(deepcopy(previous))).model_dump()
            if value == previous:
                return value
            body = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
            if len(body) > MAX_BYTES:
                raise CatalogStorageError("模型同步文件超过允许大小，原文件未改动")
            temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
            with temporary.open("xb") as output:
                output.write(body)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
            return value
    except CatalogStorageError:
        raise
    except Exception as exc:
        raise CatalogStorageError("模型同步信息保存失败，请重新加载核对；原文件未覆盖") from exc
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
