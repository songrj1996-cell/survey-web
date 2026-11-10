"""Versioned data contracts; no registration, model or persistence decisions."""
from typing import Literal, TypedDict
from pydantic import BaseModel, Field

TARGET_PROTOCOL = "postwrite-target-v1.2"
Importance = Literal["core", "supplementary", "undetermined"]
Provenance = Literal["original_citation", "report_internal_link", "a_posthoc_supplement"]
Verdict = Literal["supported", "inference", "issue", "uncertain"]


class BodyLocation(TypedDict):
    fragment_ids: list[str]
    start: int
    end: int
    offset_unit: Literal["unicode_codepoints"]


class SourceRecord(TypedDict):
    provenance: Provenance
    source_refs: list[str]
    raw_citation: str


class AuditActionRequest(BaseModel):
    history_id: str = ""
    version: int = Field(ge=1)
    expected_revision: int | None = Field(default=None, ge=0)
    idempotency_key: str = Field(default="", max_length=128)


class RouteCapability(TypedDict):
    model: str
    reasoning: str
    protocol: str
    context_tokens: int
    output_tokens: int
    margin_tokens: int
    counter: str
    calibration_id: str
