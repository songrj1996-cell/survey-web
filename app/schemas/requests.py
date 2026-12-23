"""所有 FastAPI 请求体模型(Pydantic)。由各 router 共用,只定义数据结构,不含业务逻辑。"""
from pydantic import BaseModel, Field, StrictBool
from typing import Literal


# ── 问卷主流程 ──────────────────────────────────────────────
class ColumnConfirmRequest(BaseModel):
    columns: list[dict]
    selected_question_keys: list[str] | None = None


class SurveyAnalysisSettingsRequest(BaseModel):
    report_focus: Literal["insight", "statistics"] | None = None
    report_mode: Literal["quick", "insight", "statistics"] | None = None


class PlanConfirmRequest(BaseModel):
    session_id: str
    user_text: str
    report_style: Literal["full"] = "full"
    plan: dict | None = None


class AnalysisPresetApplyRequest(BaseModel):
    preset_id: str


class ReportAuditFullScope(BaseModel):
    mode: Literal["full"] = "full"


class ReportAuditSelectionScope(BaseModel):
    mode: Literal["selection"]
    block_ids: list[str] = Field(min_length=1, max_length=300)
    selected_text: str = Field(min_length=1, max_length=30000)
    candidate_ids: list[str] | None = Field(default=None, min_length=1, max_length=1000)


class ReportVersionRequest(BaseModel):
    resume: bool = False
    instruction: str = Field(default="", max_length=4000)
    base_version: int | None = Field(default=None, ge=1)
    history_id: str | None = Field(default=None, max_length=128)
    audit_scope: ReportAuditSelectionScope | ReportAuditFullScope | None = Field(default=None, discriminator="mode")


class ManualReportEditRequest(BaseModel):
    model_config = {"strict": True}
    report_md: str
    base_version: int | str | None = None


class ReportSourceTranslationRequest(BaseModel):
    version: int = Field(ge=1)
    history_id: str | None = Field(default=None, max_length=128)
    response_ids: list[str] = Field(min_length=1, max_length=50)


class PrepareReportRerunRequest(BaseModel):
    history_id: str = Field(min_length=1, max_length=128)
    instruction: str = Field(default="", max_length=4000)
    base_version: int | None = Field(default=None, ge=1)


class PartialReportRerunRequest(BaseModel):
    base_version: int = Field(ge=1)
    target_type: str = Field(pattern="^(question|part)$")
    target_key: str = Field(min_length=1, max_length=128)
    instruction: str = Field(default="", max_length=4000)


class QARequest(BaseModel):
    session_id: str
    question: str
    version: int | None = Field(default=None, ge=1)


class HistoryQARequest(BaseModel):
    history_id: str
    question: str
    version: int | None = Field(default=None, ge=1)


class QualitativeContextRequest(BaseModel):
    problem: str = ""
    background: str = ""
    target_users: str = ""
    key_concerns: str = ""
    report_usage: str = ""
    analysis_approach: str = ""


class InterviewReviewItem(BaseModel):
    issue_index: int
    module_title: str
    problem: str
    suggestion: str = ""


class InterviewBatchReviewRequest(BaseModel):
    items: list[InterviewReviewItem]


# ── 管理后台 ────────────────────────────────────────────────
class AdminUserRequest(BaseModel):
    email: str
    name: str = Field(min_length=1, max_length=100)
    perms: list[str] = Field(default_factory=list)
    enabled: bool = True


class AdminUserPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    expected_revision: int = Field(ge=1)
    perms: list[str] | None = None
    enabled: bool | None = None


# ── 提示词 / UI 文案 / 系统设置 ─────────────────────────────
class PromptUpdateRequest(BaseModel):
    content: str
    note: str = ""


class UiTextUpdateRequest(BaseModel):
    content: str


class GroupManagementPreferencesPatch(BaseModel):
    only_self: StrictBool
    expected_revision: int = Field(ge=0)


class AppSettingsPatch(BaseModel):
    comment_duplicate_reminder_enabled: bool | None = None
    survey_duplicate_reminder_enabled: bool | None = None
    google_forms_entry_enabled: bool | None = None


class UserLlmKeyUpdateRequest(BaseModel):
    api_key: str = Field(min_length=8, max_length=4096)


class GlossaryCreateRequest(BaseModel):
    category: str = ""
    ch: str
    terms_by_lang: dict[str, list[str] | str] = Field(default_factory=dict)
    note: str = ""
    enabled: bool = True
    priority: int = 0
    expected_revision: int | None = None


class GlossaryUpdateRequest(BaseModel):
    category: str | None = None
    ch: str | None = None
    terms_by_lang: dict[str, list[str] | str] | None = None
    note: str | None = None
    enabled: bool | None = None
    priority: int | None = None
    expected_revision: int | None = None


# ── 历史记录 ────────────────────────────────────────────────
class HistoryTitleUpdateRequest(BaseModel):
    title: str


class HistoryTitleUpdateByIdRequest(BaseModel):
    id: str
    title: str


# ── 数据标注 ────────────────────────────────────────────────
class AnnotateConfirmRequest(BaseModel):
    id_col: int
    open_text_cols: list[int]
    tasks: dict          # {ai_detect: bool, quality: bool}
    background: str = ""  # 可选调研背景，用于 AI 检测


class AnnotateConfirmAIRequest(BaseModel):
    confirmed_ai_ids: list[str]  # 用户确认为 AI 作答的 player ID 列表


class AnnotateQualityReviewRequest(BaseModel):
    player_id: str
    column_index: int
    label: str
