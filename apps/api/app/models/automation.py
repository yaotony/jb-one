"""事件 outbox 與投遞狀態（P6-a，#69；ADR-0011）。

- `event_outbox`：平台層的業務事件。與觸發它的業務寫入在**同一個交易**新增
  （`app.services.events`）；背景的投遞程序（`jb_one_worker.dispatcher`）以 at-least-once
  把事件 POST 到 n8n 的 webhook。
  `id` 就是事件 ID（冪等鍵）；`payload` 只放摘要（ID、名稱、狀態），不含正式資料、不含遮罩前原文。
  status：pending（待投遞，含退避中）→ delivered（n8n 回 2xx）或 failed（n8n 回不可重試的 4xx）。
- `automation_delivery_state`：每個投遞通道一筆（第一版只有 `n8n`），記連續失敗次數與是否已告警；
  連續失敗達門檻寫稽核 `automation.delivery_failed`，恢復後寫 `automation.delivery_recovered`。
  放資料庫（不放 Redis）是為了和 outbox 的狀態更新在同一個交易、多個投遞程序共用時以列鎖序列化。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

OUTBOX_STATUSES = ("pending", "delivered", "failed")
N8N_CHANNEL = "n8n"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class EventOutbox(Base):
    __tablename__ = "event_outbox"
    __table_args__ = (
        CheckConstraint(_in("status", OUTBOX_STATUSES), name="status_valid"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        # 投遞程序：WHERE status = 'pending' AND next_attempt_at <= now()
        Index("ix_event_outbox_status_next_attempt_at", "status", "next_attempt_at"),
        Index("ix_event_outbox_project_id_occurred_at", "project_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # 投遞程序認領後的租約到期時間（認領中的事件不會被別的副本再拿、恢復時也不會被重置）
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AutomationDeliveryState(Base):
    __tablename__ = "automation_delivery_state"
    __table_args__ = (CheckConstraint("consecutive_failures >= 0", name="failures_non_negative"),)

    channel: Mapped[str] = mapped_column(String(50), primary_key=True)
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    failing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    alerting: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
