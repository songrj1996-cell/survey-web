"""Versioned data contracts; no registration, model or persistence decisions."""
from typing import Literal, TypedDict
from pydantic import BaseModel, Field, StrictBool

TARGET_PROTOCOL = "postwrite-target-v1.2"
TARGET_PROTOCOL_V13 = "postwrite-target-v1.3"
TARGET_PROTOCOLS = frozenset((TARGET_PROTOCOL, TARGET_PROTOCOL_V13))
CURRENT_TARGET_RULES_CONTRACT = "target-rules-v1.3.6"

# Data definitions only. No recognition, admission, or threshold evaluation is
# activated by this contract. Keep a published version's contents immutable.
TARGET_RULE_CONTRACTS = {
    "target-rules-v1.3.1": {
        "protocol": TARGET_PROTOCOL_V13,
        "registration_schema": "registration-fields-v1.3.1",
        "rule_versions": {"units": "respondent-units-v1.3.1", "ranking": "ranking-mentions-v1.3.1",
                          "quantifiers": "quantifier-mentions-v1.3.1", "range": "range-thresholds-v1.3.1"},
        "units": ("人", "名", "位", "个玩家", "名玩家", "位玩家", "个受访者", "名受访者", "位受访者",
                  "玩家", "受访者", "%的玩家", "%的受访者", "％的玩家", "％的受访者"),
        "ranking": {"extreme": ("最", "最常见", "最普遍", "最多", "最少", "最主要", "首要"),
                    "primary": ("主要", "主要原因", "主要问题", "主要理由"),
                    "comparison": ("更普遍", "更常见", "更明显", "更受认可")},
        "ranking_exclusions": ("最近", "最后", "最终", "最初"),
        "quantifiers": ("一半", "半数", "过半", "超过一半", "X成", "多数", "大多数", "绝大多数", "几乎所有",
                        "所有", "全部", "少数", "个别", "不少", "部分", "一些", "较多", "罕见"),
        "quantifier_forms": {"X成": ("chinese_number", "arabic_number", "fullwidth_number")},
        "range_thresholds": {"全部": {"operator": "equal_population", "positive_population": True,
                                    "rough_single_missing": "uncertain"},
                             "过半": {"operator": "gt", "numerator": 1, "denominator": 2},
                             "多数": {"operator": "gt", "numerator": 1, "denominator": 2},
                             "绝大多数": {"operator": "gte", "numerator": 4, "denominator": 5},
                             "少数": {"operator": "lt", "numerator": 1, "denominator": 2, "minimum_count": 1}},
        "range_aliases": {"所有": "全部", "大多数": "多数"},
    },
}
# Append a published contract; never edit the v1.3.1 snapshot in place.
TARGET_RULE_CONTRACTS["target-rules-v1.3.2"] = {
    **TARGET_RULE_CONTRACTS["target-rules-v1.3.1"],
    "registration_schema": "registration-fields-v1.3.2",
    "registration_acceptance": "per-item-v1",
}
TARGET_RULE_CONTRACTS["target-rules-v1.3.3"] = {
    **TARGET_RULE_CONTRACTS["target-rules-v1.3.2"],
    "registration_schema": "registration-fields-v1.3.3",
    "numeric_classification": "literal-classification-v1",
    "numeric_exclusions": ("一般", "一直", "一定", "统一"),
    "numeric_grammar": "arabic-fullwidth-decimal-percent-chinese-r-v1",
}
TARGET_RULE_CONTRACTS["target-rules-v1.3.4"] = {
    **TARGET_RULE_CONTRACTS["target-rules-v1.3.3"],
    "registration_schema": "registration-fields-v1.3.4",
    "identity_registration": "frozen-source-row-identities-v1",
}
TARGET_RULE_CONTRACTS["target-rules-v1.3.5"] = {
    **TARGET_RULE_CONTRACTS["target-rules-v1.3.4"],
    "registration_schema": "registration-fields-v1.3.5",
    "ranking_registration": "ranking-classification-v1",
}
TARGET_RULE_CONTRACTS["target-rules-v1.3.6"] = {
    **TARGET_RULE_CONTRACTS["target-rules-v1.3.5"],
    "registration_schema": "registration-fields-v1.3.6",
    "range_evaluation": "five-words-v1",
    "range_result_merge": "independent-range-comparison-v1",
    "range_feature_freeze": "job-creation-v1",
}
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


class NumericMentionV13(TypedDict):
    mention_id: str
    span: BodyLocation
    text: str
    category: Literal["respondent_count", "respondent_percent", "denominator", "game_value",
                      "proposed_change", "personal_report", "identity_number", "other"]
    quantity_item_id: str | None
    category_label: str
    population_id: str
    role: str
    category_reason: str
    non_respondent_reason: str


class QuantifierMentionV13(TypedDict):
    mention_id: str
    span: BodyLocation
    text: str
    kind: str
    quantity_item_id: str | None
    population_id: str


class RankingMentionV13(TypedDict):
    mention_id: str
    span: BodyLocation
    text: str
    category: Literal["group_ranking", "non_group_usage"]
    reason: str
    comparison_targets: list[str]
    population_id: str
    source_refs: list[str]


class IdentityMentionV13(TypedDict):
    mention_id: str
    span: BodyLocation
    text: str
    identifier_system: str
    declared_identity: str
    source_refs: list[str]
    relationship: Literal["attribution", "comparison", "background", "collective"]


class RegistrationFieldsV13(TypedDict, total=False):
    numeric_mentions: list[NumericMentionV13]
    quantifier_mentions: list[QuantifierMentionV13]
    ranking_mentions: list[RankingMentionV13]
    identity_mentions: list[IdentityMentionV13]


class AuditActionRequest(BaseModel):
    history_id: str = ""
    version: int = Field(ge=1)
    expected_revision: int | None = Field(default=None, ge=0)
    idempotency_key: str = Field(default="", max_length=128)


class AuditRevisionRequest(BaseModel):
    history_id: str = Field(min_length=1, max_length=256)
    version: int = Field(ge=1)
    target_rule_version: str = Field(min_length=1, max_length=128)
    defect_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=2000)
    affected_item_ids: list[str] = Field(min_length=1, max_length=10000)
    registration_mode: Literal["reuse", "supplement_fields"] = "reuse"
    changes: list[dict] = Field(default_factory=list, max_length=40000)


class AuditPauseRequest(BaseModel):
    paused: StrictBool
    reason: str = Field(min_length=1, max_length=2000)
    expected_version: int = Field(ge=0, strict=True)


class RouteCapability(TypedDict):
    model: str
    reasoning: str
    protocol: str
    context_tokens: int
    output_tokens: int
    margin_tokens: int
    counter: str
    calibration_id: str
