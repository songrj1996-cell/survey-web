"""Contracts for detached survey report generation."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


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
    resume: bool = False


class RetryReportJobRequest(BaseModel):
    resume: bool = False


class StartPartialRerunJobRequest(BaseModel):
    history_id: str = Field(min_length=1)
    base_version: int = Field(ge=1)
    target_type: Literal["question", "part"]
    target_key: str = ""
    target_keys: list[str] = Field(default_factory=list)
    only_incomplete_scopes: bool = False
    instruction: str = ""

    @model_validator(mode="after")
    def validate_targets(self):
        self.target_key = self.target_key.strip()
        self.target_keys = list(dict.fromkeys(key.strip() for key in self.target_keys if key.strip()))
        if not self.target_key and not self.target_keys:
            raise ValueError("请至少选择一个 Part 或一道主观题")
        return self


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
    checkpoint_phase: str = ""
    checkpoint_label: str = ""
    checkpoint_phases: list[str] = Field(default_factory=list)
    can_resume: bool = False
    can_continue: bool = False
    can_restart: bool = False
    result_history_id: str = ""
    result_report_no: str = ""
    result_version: int | None = None
    error: str = ""


class ReportJobDetail(ReportJobSummary):
    preview_md: str = ""
    llm_usage: dict | None = None
    phase_details: dict = Field(default_factory=dict)
