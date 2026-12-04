"""Contracts for detached survey report generation."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class ReportJobStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class ReportJobType(StrEnum):
    REPORT = "report"
    PARTIAL_RERUN = "partial_rerun"


class StartReportJobRequest(BaseModel):
    session_id: str = Field(min_length=1)
    instruction: str = ""
    base_version: int | None = Field(default=None, ge=1)
    generation_kind: Literal["initial", "regenerate"] | None = None
    # A regeneration opened from history may outlive the original session.
    history_id: str | None = None


class StartPartialRerunJobRequest(BaseModel):
    history_id: str = Field(min_length=1)
    base_version: int = Field(ge=1)
    target_type: Literal["question", "part"]
    target_key: str = Field(min_length=1)
    instruction: str = ""


class ReportJobSummary(BaseModel):
    job_id: str
    type: ReportJobType
    status: ReportJobStatus
    session_id: str = ""
    target_history_id: str = ""
    title: str
    report_mode: str
    base_version: int | None = None
    started_at: float
    finished_at: float | None = None
    elapsed_seconds: int = 0
    revision: int = 0
    phase: str = ""
    phase_title: str = ""
    phase_meta: str = ""
    phase_index: int = 0
    phase_total: int = 0
    progress: int = 0
    cancel_requested: bool = False
    result_history_id: str = ""
    result_report_no: str = ""
    result_version: int | None = None
    error: str = ""


class ReportJobDetail(ReportJobSummary):
    preview_md: str = ""
    llm_usage: dict | None = None
    phase_details: dict = Field(default_factory=dict)
