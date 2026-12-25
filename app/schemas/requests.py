"""所有 FastAPI 请求体模型(Pydantic)。由各 router 共用,只定义数据结构,不含业务逻辑。"""
import base64
from pydantic import BaseModel, Field, StrictBool, field_validator, model_validator
from typing import Annotated, Literal

from app.core.config import QA_ATTACHMENT_MAX_BYTES, QA_MAX_IMAGES, QA_MAX_TABLES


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


class QAAttachment(BaseModel):
    model_config = {"strict": True, "extra": "forbid"}
    kind: Literal["image", "table"]
    name: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\\x00-\x1f]+$")
    mime_type: str = Field(min_length=1, max_length=128)
    data_base64: str = Field(min_length=1, max_length=4 * ((QA_ATTACHMENT_MAX_BYTES + 2) // 3), repr=False)

    @model_validator(mode="after")
    def validate_file(self):
        raw = base64.b64decode(self.data_base64, validate=True)
        if not raw or len(raw) > QA_ATTACHMENT_MAX_BYTES:
            raise ValueError("单个附件不能为空或超过 5 MB")
        ext = self.name.lower().rpartition(".")[2]
        if self.kind == "image":
            valid = (
                (ext == "png" and self.mime_type == "image/png" and raw.startswith(b"\x89PNG\r\n\x1a\n")
                 and raw[12:16] == b"IHDR" and raw[-8:-4] == b"IEND" and b"IDAT" in raw)
                or (ext in {"jpg", "jpeg"} and self.mime_type == "image/jpeg" and raw.startswith(b"\xff\xd8\xff")
                    and b"\xff\xda" in raw and raw.endswith(b"\xff\xd9"))
                or (ext == "webp" and self.mime_type == "image/webp" and raw[:4] == b"RIFF"
                    and raw[8:16] in {b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X"}
                    and int.from_bytes(raw[4:8], "little") + 8 == len(raw))
            )
        else:
            valid = (
                (ext == "xlsx" and raw.startswith(b"PK\x03\x04")
                 and self.mime_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                or (ext == "csv" and self.mime_type in {"text/csv", "application/csv", "application/vnd.ms-excel"}
                    and b"\x00" not in raw)
            )
        if not valid:
            raise ValueError("附件类型、文件名或内容不匹配，请使用 PNG、JPEG、WebP、XLSX 或 CSV")
        return self


_QAClarifyID = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_:-]*$")]


class QAClarifyAnswer(BaseModel):
    model_config = {"strict": True, "extra": "forbid"}
    question_id: _QAClarifyID
    option_ids: list[_QAClarifyID] = Field(max_length=8)
    custom_text: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def validate_selection(self):
        if len(set(self.option_ids)) != len(self.option_ids):
            raise ValueError("同一选项请只选择一次")
        if not self.option_ids and not self.custom_text.strip():
            raise ValueError("请为每个问题选择选项或填写补充说明")
        return self


class QAClarifyReply(BaseModel):
    model_config = {"strict": True, "extra": "forbid"}
    clarify_id: _QAClarifyID
    answers: list[QAClarifyAnswer] = Field(min_length=1, max_length=3)

    @field_validator("answers")
    @classmethod
    def unique_questions(cls, answers):
        if len({answer.question_id for answer in answers}) != len(answers):
            raise ValueError("同一个确认问题不能重复作答")
        return answers


class _QAInput(BaseModel):
    question: str = ""
    version: int | None = Field(default=None, ge=1)
    attachments: list[QAAttachment] = Field(default_factory=list, max_length=QA_MAX_IMAGES + QA_MAX_TABLES)
    clarify_reply: QAClarifyReply | None = None

    @model_validator(mode="after")
    def validate_turn(self):
        if self.clarify_reply is None and not self.question.strip():
            raise ValueError("请输入追问内容")
        if self.clarify_reply is not None and self.attachments:
            raise ValueError("确认时将复用原模板，请勿重复上传附件")
        return self

    @field_validator("attachments")
    @classmethod
    def check_limits(cls, items):
        if (sum(a.kind == "image" for a in items) > QA_MAX_IMAGES
                or sum(a.kind == "table" for a in items) > QA_MAX_TABLES):
            raise ValueError("每轮最多上传 3 张图片和 1 个表格模板")
        return items


class QARequest(_QAInput):
    session_id: str


class HistoryQARequest(_QAInput):
    history_id: str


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
