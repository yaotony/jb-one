"""對話、訊息、附件的請求與回應 schema。前端型別在 packages/shared-types/src/conversations.ts。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.project import UserRef

ConversationStatus = Literal["open", "waiting_user", "completed", "archived"]
MessageRole = Literal["user", "agent", "system"]

# 訊息下方顯示的附件摘要長度（字元）
EXCERPT_LENGTH = 300
MAX_ATTACHMENTS_PER_MESSAGE = 10
MAX_MESSAGE_LENGTH = 20000


class ConversationData(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    title: str
    status: ConversationStatus
    created_by: UserRef
    last_message_at: datetime | None = Field(description="最後一則訊息時間；還沒有訊息時為 null")
    message_count: int
    created_at: datetime
    updated_at: datetime


class ConversationCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)

    @field_validator("title")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("標題不可只有空白")
        return value


class ConversationUpdate(BaseModel):
    """改名或封存／取消封存；waiting_user、completed 由 Agent 流程設定，不開放手動改。"""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["open", "archived"] | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> Self:
        if self.title is None and self.status is None:
            raise ValueError("至少要修改一個欄位")
        if self.title is not None:
            self.title = self.title.strip()
            if not self.title:
                raise ValueError("標題不可只有空白")
        return self


class AttachmentData(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    conversation_id: uuid.UUID | None
    message_id: uuid.UUID | None
    filename: str
    mime: str
    size_bytes: int
    has_text: bool = Field(description="是否抽出了文字（PDF／Word／Excel／純文字）")
    excerpt: str | None = Field(description=f"抽出文字的前 {EXCERPT_LENGTH} 字；沒有文字時為 null")
    has_thumbnail: bool = Field(description="圖片才有縮圖：GET /attachments/{id}/thumbnail")
    created_by: uuid.UUID
    created_at: datetime


class MessageData(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    role: MessageRole
    agent_code: str | None = Field(description="Agent 訊息的 Agent 代碼（例如 A02）；其他為 null")
    author: UserRef | None = Field(description="使用者訊息的發言人；Agent／系統訊息為 null")
    is_mine: bool = Field(description="是否為目前使用者發的訊息")
    content: str
    attachments: list[AttachmentData]
    task_id: uuid.UUID | None
    created_at: datetime


class MessageCreate(BaseModel):
    content: str = Field(default="", max_length=MAX_MESSAGE_LENGTH)
    attachment_ids: list[uuid.UUID] = Field(
        default_factory=list, max_length=MAX_ATTACHMENTS_PER_MESSAGE
    )
    reply_to_task_id: uuid.UUID | None = Field(
        default=None,
        description="回覆哪個等待釐清的任務；不給時，對話有等待回覆的任務就視為回覆它",
    )

    @model_validator(mode="after")
    def _content_or_attachment(self) -> Self:
        self.content = self.content.strip()
        if not self.content and not self.attachment_ids:
            raise ValueError("訊息內容與附件至少要有一個")
        if len(set(self.attachment_ids)) != len(self.attachment_ids):
            raise ValueError("附件不可重複")
        return self
