"""通知（P6-c，#63）的請求／回應 schema。前端型別：packages/shared-types/src/notifications.ts。

- 使用者端：`GET/PUT /me/notification-preferences`。
- 內部端點（n8n 平台節點，內部簽章）：收件人解析、通知渲染、寄送。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Channel = Literal["email", "teams"]
CHANNELS: tuple[Channel, ...] = ("email", "teams")
CHANNEL_LABELS: dict[str, str] = {"email": "Email", "teams": "Teams"}
RuleType = Literal[
    "applicant", "department_manager", "role", "users", "current_approver", "app_role"
]
Visibility = Literal["full", "limited"]
DeliveryStatus = Literal["sent", "failed", "skipped"]

AppEnvironment = Literal["test", "production"]
APP_CODE_PATTERN = r"^[a-z][a-z0-9_]{1,39}$"
DSL_CODE_PATTERN = r"^[a-z][a-z0-9_]{0,47}$"
# 報表附件 ID（`secrets.token_urlsafe(24)`）
ATTACHMENT_ID_PATTERN = r"^[A-Za-z0-9_-]{32}$"
MAX_ATTACHMENTS = 5

MAX_RULES = 20
MAX_RULE_USERS = 200
MAX_RECIPIENTS = 200
MAX_PREFERENCES = 500


# ---- 事件 envelope（平台送到 n8n 的格式，見 services/event_delivery.envelope）----


class EventEnvelope(BaseModel):
    """n8n 把收到的事件原樣帶回來；多的欄位忽略。"""

    model_config = ConfigDict(extra="ignore")

    schema_version: int = 1
    event_id: uuid.UUID
    event_type: str = Field(min_length=1, max_length=100)
    occurred_at: str | None = Field(default=None, max_length=64)
    project_id: uuid.UUID | None = None
    actor_user_id: uuid.UUID | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    def as_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


# ---- 收件人解析 ----


class RecipientRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: RuleType
    role_code: str | None = Field(default=None, min_length=1, max_length=60)
    user_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_RULE_USERS)
    # `app_role`（P6-e #66）：應用（必須屬於這個 Project）在某個環境的 DSL 角色
    application_code: str | None = Field(default=None, pattern=APP_CODE_PATTERN)
    environment: AppEnvironment = "production"


class RecipientResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: uuid.UUID
    event: EventEnvelope
    rules: list[RecipientRule] = Field(min_length=1, max_length=MAX_RULES)
    channels: list[Channel] | None = None


class ResolvedRecipient(BaseModel):
    user_id: uuid.UUID
    display_name: str
    email: str
    channels: list[Channel]
    visibility: Visibility
    payload: dict[str, Any]


class SkippedRecipient(BaseModel):
    user_id: uuid.UUID
    reason: str


class ResolveFallback(BaseModel):
    """某條規則走了退路（`department_manager` 找不到主管，改用 Department Admin）。"""

    rule_index: int
    reason: Literal["no_department_manager"]


class RecipientResolveResult(BaseModel):
    recipients: list[ResolvedRecipient]
    skipped: list[SkippedRecipient]
    fallbacks: list[ResolveFallback]


# ---- 渲染與寄送 ----


class RecipientRef(BaseModel):
    model_config = ConfigDict(extra="ignore")

    user_id: uuid.UUID | None = None
    display_name: str | None = Field(default=None, max_length=500)
    email: str | None = Field(default=None, max_length=320)


class RenderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Channel
    event: EventEnvelope
    recipient: RecipientRef | None = None


class RenderResult(BaseModel):
    channel: Channel
    subject: str | None = None
    html: str | None = None
    text: str
    card: dict[str, Any] | None = None


class RenderedContent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    subject: str | None = Field(default=None, max_length=500)
    html: str | None = Field(default=None, max_length=500_000)
    text: str = Field(max_length=100_000)
    card: dict[str, Any] | None = None


class SendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Channel
    connection_id: uuid.UUID
    project_id: uuid.UUID
    event_id: uuid.UUID | None = None
    event_type: str | None = Field(default=None, max_length=100)
    flow_id: uuid.UUID | None = None
    recipients: list[RecipientRef] = Field(min_length=1, max_length=MAX_RECIPIENTS)
    rendered: RenderedContent
    # 報表附件（P6-e #66，`POST /automation/reports/export` 回的 ID）；只能用在 email、
    # 單一位收件人，而且必須是匯出時的檢視者本人
    attachments: list[Annotated[str, Field(pattern=ATTACHMENT_ID_PATTERN)]] = Field(
        default_factory=list, max_length=MAX_ATTACHMENTS
    )


class DeliveryItem(BaseModel):
    id: uuid.UUID
    recipient_user_id: uuid.UUID | None
    to_address: str
    original_address: str | None
    status: DeliveryStatus
    error: str | None


class SendResult(BaseModel):
    deliveries: list[DeliveryItem]
    sent: int
    failed: int
    skipped: int


# ---- 通知偏好 ----


class Option(BaseModel):
    code: str
    label: str


class PreferenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: uuid.UUID | None = None
    event_type: str | None = Field(default=None, max_length=100)
    channel: Channel
    enabled: bool


class PreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preferences: list[PreferenceItem] = Field(max_length=MAX_PREFERENCES)

    @field_validator("preferences")
    @classmethod
    def _unique(cls, value: list[PreferenceItem]) -> list[PreferenceItem]:
        seen: set[tuple[uuid.UUID | None, str | None, str]] = set()
        for item in value:
            key = (item.project_id, item.event_type, item.channel)
            if key in seen:
                raise ValueError("同一個 (project_id, event_type, channel) 只能出現一次")
            seen.add(key)
        return value


class PreferencesData(BaseModel):
    channels: list[Option]
    event_types: list[Option]
    preferences: list[PreferenceItem]


# ---- 排程寄送報表（P6-e #66）----


class ReportExportRequest(BaseModel):
    """`POST /automation/reports/export`：以 `user_id` 的身分與權限匯出應用報表，暫存成附件。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    project_id: uuid.UUID
    application_code: str = Field(pattern=APP_CODE_PATTERN)
    environment: AppEnvironment = "production"
    report: str = Field(pattern=DSL_CODE_PATTERN)
    format: Literal["xlsx", "pdf"] = "xlsx"
    user_id: uuid.UUID
    range: str | None = Field(default=None, max_length=20)
    from_: str | None = Field(default=None, alias="from", max_length=20)
    to: str | None = Field(default=None, max_length=20)
    department_id: uuid.UUID | None = None
    flow_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None


class ReportAttachmentInfo(BaseModel):
    id: str
    filename: str
    content_type: str
    size: int
    expires_at: datetime


class ReportExportResult(BaseModel):
    """`skipped=true`：這位使用者看不到這份報表（沒有應用角色、報表的 roles 或實體的 read），
    沒有產生附件（n8n 節點會略過這位收件人）。"""

    skipped: bool
    reason: str | None = None
    attachment: ReportAttachmentInfo | None = None
    rows: int | None = None
    truncated: bool | None = None
