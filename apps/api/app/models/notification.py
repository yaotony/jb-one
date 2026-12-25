"""通知（P6-c，#63）：使用者的通知偏好與每一次寄送的結果。

- `notification_preferences`：使用者 × Project × 事件型別 × 管道的開關。
  `project_id` NULL＝全部專案、
  `event_type` NULL＝全部事件。**沒有任何一列＝全部開啟**（預設全開）。判斷時越具體的列越優先：
  (Project, 事件) > (Project, 全部事件) > (全部專案, 事件) > (全部專案, 全部事件) > 預設開
  （`app.services.notification_preferences.effective_channels`）。
  同一個 (user, project, event_type, channel) 只能有一列（UNIQUE NULLS NOT DISTINCT）。
- `notification_deliveries`：平台每寄一封信（或送一則 Teams）寫一列：送給誰、真正寄到哪
  （測試環境改寄時 `to_address` 是測試信箱、`original_address` 是原收件人）、結果與錯誤。
  只記摘要，不存內文。`event_id` 不設 FK（outbox 之後可能清理，紀錄要留著）。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

NOTIFICATION_CHANNELS = ("email", "teams")
DELIVERY_STATUSES = ("sent", "failed", "skipped")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class NotificationPreference(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "notification_preferences"
    __table_args__ = (
        CheckConstraint(_in("channel", NOTIFICATION_CHANNELS), name="channel_valid"),
        UniqueConstraint(
            "user_id",
            "project_id",
            "event_type",
            "channel",
            # 預設命名超過 PostgreSQL 63 字元上限，明確指定
            name="uq_notification_preferences_scope",
            postgresql_nulls_not_distinct=True,
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    event_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())


class NotificationDelivery(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        CheckConstraint(_in("channel", NOTIFICATION_CHANNELS), name="channel_valid"),
        CheckConstraint(_in("status", DELIVERY_STATUSES), name="status_valid"),
        Index("ix_notification_deliveries_created_at", "created_at"),
        Index("ix_notification_deliveries_event_id", "event_id"),
    )

    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("external_connections.id", ondelete="SET NULL"), nullable=True
    )
    recipient_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    to_address: Mapped[str] = mapped_column(String(320), nullable=False)
    # 測試環境改寄時的原收件人（沒有改寄時為 NULL）
    original_address: Mapped[str | None] = mapped_column(String(320), nullable=True)
    event_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    flow_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("automation_flows.id", ondelete="SET NULL"), nullable=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
