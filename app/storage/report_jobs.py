"""Atomic per-job JSON storage for survey report runs."""

import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from time import time
from typing import Callable

from app.core.config import DATA_DIR

_LOCK = RLock()
_JOB_ID = re.compile(r"[0-9a-f]{32}")


def _directory() -> Path:
    return Path(DATA_DIR) / "report_jobs"


def _path(job_id: str) -> Path | None:
    return _directory() / f"{job_id}.json" if _JOB_ID.fullmatch(job_id) else None


def _read(path: Path) -> dict | None:
    try:
        with path.open(encoding="utf-8") as source:
            return json.load(source)
    except FileNotFoundError:
        return None


def save_report_job(job: dict) -> None:
    path = _path(job["job_id"])
    if path is None:
        raise ValueError("Invalid report job ID")
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False,
            ) as target:
                temp_path = Path(target.name)
                json.dump(job, target, ensure_ascii=False, separators=(",", ":"))
            os.replace(temp_path, path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


def load_report_job(job_id: str) -> dict | None:
    path = _path(job_id)
    with _LOCK:
        return _read(path) if path is not None else None


def list_report_jobs() -> list[dict]:
    with _LOCK:
        return [
            job for path in _directory().glob("*.json")
            if _JOB_ID.fullmatch(path.stem) and (job := _read(path)) is not None
        ]


def mutate_report_job(job_id: str, update: Callable[[dict], dict | None]) -> dict | None:
    with _LOCK:
        job = load_report_job(job_id)
        if job is None:
            return None
        changed = update(job)
        if changed is not None:
            save_report_job(changed)
        return changed if changed is not None else job


def delete_report_job(job_id: str) -> None:
    path = _path(job_id)
    if path is not None:
        with _LOCK:
            path.unlink(missing_ok=True)


def sweep_expired_report_jobs(*, now: float | None = None) -> int:
    cutoff = (time() if now is None else now) - 7 * 24 * 60 * 60
    with _LOCK:
        expired = [
            job["job_id"] for job in list_report_jobs()
            if job["status"] in {"completed", "failed", "cancelled", "interrupted"}
            and job.get("finished_at") is not None and job["finished_at"] <= cutoff
        ]
        for job_id in expired:
            delete_report_job(job_id)
        return len(expired)
