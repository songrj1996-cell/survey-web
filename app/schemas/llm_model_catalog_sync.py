"""Independent catalog metadata. Never included in frozen model configurations."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.schemas.llm_model_settings import ModelId, TokenLimit

Text = Annotated[str, Field(max_length=1000)]
Stamp = Annotated[str, Field(max_length=80)]
Price = Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False, strict=True)]
Count = Annotated[StrictInt, Field(ge=0, le=10**15)]
Metric = Annotated[float, Field(ge=0, le=10**15, allow_inf_nan=False, strict=True)]


class Metadata(BaseModel):
    model_config = ConfigDict(extra="ignore")


class InterfaceContext(Metadata):
    max_tokens: TokenLimit | None = None
    max_input_tokens: TokenLimit | None = None
    max_output_tokens: TokenLimit | None = None


class Health(Metadata):
    status: Annotated[str, Field(max_length=100)] = ""
    calls: Count = 0
    success_rate_pct: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False, strict=True)] | None = None
    p95_latency_ms: Metric | None = None
    p95_ttft_ms: Metric | None = None


class InterfaceModel(Metadata):
    created: Count = 0
    request_count_30d: Count = 0
    capabilities: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=100)
    input_capabilities: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=100)
    output_capabilities: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=100)
    recommended: StrictBool = False
    deprecated_at: Stamp = ""
    health: Health = Field(default_factory=Health)
    average_price: Price | None = None
    context: InterfaceContext = Field(default_factory=InterfaceContext)


class Applied(Metadata):
    context_tokens: TokenLimit | None = None
    max_output_tokens: TokenLimit | None = None


class SyncedModel(Metadata):
    interface: InterfaceModel = Field(default_factory=InterfaceModel)
    first_seen_at: Stamp = ""
    last_seen_at: Stamp = ""
    missing_since: Stamp | None = None
    applied: Applied = Field(default_factory=Applied)
    manual_price: Price | None = None
    manual_price_note: Text = ""


class ReportItem(Metadata):
    id: Annotated[str, Field(max_length=100)] = ""
    field: Annotated[str, Field(max_length=100)] = ""
    old: TokenLimit | None = None
    new: TokenLimit | None = None
    interface_value: TokenLimit | None = None
    current_value: TokenLimit | None = None
    max_tokens: TokenLimit | None = None
    max_output_tokens: TokenLimit | None = None
    reason: Text = ""


class AdjustedTask(Metadata):
    task_key: Annotated[str, Field(max_length=100)]
    task_label: Annotated[str, Field(max_length=200)]
    model: ModelId
    candidate: Annotated[str, Field(max_length=40)]
    old_max_tokens: TokenLimit
    new_max_tokens: TokenLimit


class SyncReport(Metadata):
    updated: list[ReportItem] = Field(default_factory=list, max_length=400)
    added: list[ReportItem] = Field(default_factory=list, max_length=200)
    kept_manual: list[ReportItem] = Field(default_factory=list, max_length=400)
    skipped_by_check: list[ReportItem] = Field(default_factory=list, max_length=400)
    missing_in_interface: list[ReportItem] = Field(default_factory=list, max_length=200)
    deprecated_in_use: list[ReportItem] = Field(default_factory=list, max_length=200)
    max_tokens_mismatch: list[ReportItem] = Field(default_factory=list, max_length=400)
    invalid_records: list[ReportItem] = Field(default_factory=list, max_length=400)
    adjusted_tasks: list[AdjustedTask] = Field(default_factory=list, max_length=1700)
    finished_at: Stamp = ""


class SyncSchedule(Metadata):
    enabled: StrictBool | None = None
    interval_hours: Annotated[StrictInt, Field(ge=6, le=8760)] | None = None
    updated_at: Stamp = ""
    updated_by: Annotated[str, Field(max_length=100)] = ""


class SyncScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    interval_hours: Annotated[StrictInt, Field(ge=6, le=8760)]


class SyncDocument(Metadata):
    schema_version: Literal[1] = 1
    schedule: SyncSchedule = Field(default_factory=SyncSchedule)
    source_url: Annotated[str, Field(max_length=2000)] = ""
    last_attempt_at: Stamp | None = None
    last_success_at: Stamp | None = None
    last_status: Literal["success", "no_change", "failed"] | None = None
    last_trigger: Literal["weekly", "manual"] | None = None
    last_error: Text = ""
    models: dict[ModelId, SyncedModel] = Field(default_factory=dict, max_length=2000)
    last_report: SyncReport = Field(default_factory=SyncReport)


class ManualPriceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    manual_price: Price | None
    note: Text = ""
