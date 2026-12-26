"""Agent 任務、執行紀錄、任務事件、規格文件（Phase 2，#27）。

- `agent_tasks`：Orchestrator 建立的任務樹（規格書 5.2 C 調整）。父任務（A01，task_type=generate）
  代表整次生成；子任務對應各階段（`stage`、`order_index`），尚未實作的階段固定 `not_implemented`；
  服務合約沒有服務時程式碼階段改成 `skipped`（#52）。
  `result` 取代規格的 output；失敗時 `error`＝{code, message, stage}，`result.error` 同步一份。
- `agent_executions`：一次階段執行（含模型、Token、成本、engine 版本、`log` 步驟清單）。
- `task_events`：SSE 的來源。事件先寫這張表（`id` 是 SSE 的 event id）再經 Redis pub/sub 推播，
  斷線重連時以 `Last-Event-ID` 從這裡補發。
- `specifications`：Requirement Agent 產出的文件（規格書 5.2 B 調整）：五份 Markdown 存 `content`，
  結構化 JSON 存 `structured`；同一對話每次產出 version +1，
  `supersedes_id` 指向同對話同類型的上一版。服務合約（`service_contract`，#52）由 Architect Agent
  產出，`content`（Markdown 說明）與 `structured`（合約 JSON）都有，版本號在同對話的合約之間遞增。
  status：draft → confirmed（Owner 確認，同專案同類型只能有一個）→ superseded（確認了別的版本）。
- `project_context`（#28）：每個專案一筆 AI 專案摘要（任務成功後由 Agent 更新，或手動重新整理）。
- Maintenance Agent 的診斷任務（#57，task_type=diagnose、agent_code=A12）：單層任務（沒有父任務、
  子任務），不屬於任何專案或對話（`project_id`、`conversation_id` 都是 NULL），`input.incident_id`
  指向異常紀錄；不寫 `task_events`（進度寫在 `incident_events`）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

TASK_STATUSES = (
    "queued",
    "running",
    "waiting_user",
    "succeeded",
    "failed",
    "cancelled",
    "handed_over",
    "not_implemented",
    "skipped",
)
EXECUTION_STATUSES = ("running", "succeeded", "failed", "cancelled")
DOCUMENT_TYPES = (
    "prd",
    "srs",
    "user_stories",
    "acceptance_criteria",
    "business_rules",
    "structured",
    "service_contract",
)
SPECIFICATION_STATUSES = ("draft", "confirmed", "superseded")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class AgentTask(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "agent_tasks"
    __table_args__ = (
        CheckConstraint(_in("status", TASK_STATUSES), name="status_valid"),
        CheckConstraint("budget_tokens > 0", name="budget_positive"),
        CheckConstraint("timeout_seconds > 0", name="timeout_positive"),
        CheckConstraint(
            "max_retries >= 0 AND retry_count >= 0 AND retry_count <= max_retries + 1",
            name="retry_range",
        ),
        CheckConstraint("implemented OR status = 'not_implemented'", name="unimplemented_status"),
        # 只有 Maintenance Agent 的診斷任務（#57）不屬於任何專案
        CheckConstraint(
            "project_id IS NOT NULL OR task_type = 'diagnose'", name="project_required"
        ),
        Index("ix_agent_tasks_project_id_created_at", "project_id", "created_at"),
    )

    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    parent_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    agent_code: Mapped[str] = mapped_column(String(50), nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    task_type: Mapped[str] = mapped_column(String(50), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(50), nullable=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    implemented: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    status: Mapped[str] = mapped_column(String(30), nullable=False, server_default="queued")
    input: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    budget_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentExecution(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "agent_executions"
    __table_args__ = (
        CheckConstraint(_in("status", EXECUTION_STATUSES), name="status_valid"),
        CheckConstraint("token_input >= 0 AND token_output >= 0", name="tokens_non_negative"),
        UniqueConstraint("task_id", "attempt"),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    agent_code: Mapped[str] = mapped_column(String(50), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    token_input: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    token_output: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    cost_twd: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, server_default=text("0")
    )
    engine_version: Mapped[str] = mapped_column(String(64), nullable=False)
    log: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="running")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TaskEvent(Base):
    __tablename__ = "task_events"
    __table_args__ = (
        Index("ix_task_events_project_id_id", "project_id", "id"),
        Index("ix_task_events_task_id_id", "task_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    # 建置事件（build.*，P4-c #51）不一定屬於某個 AI 任務（手動建置），所以可以是 NULL
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="CASCADE"), nullable=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Specification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "specifications"
    __table_args__ = (
        CheckConstraint(_in("document_type", DOCUMENT_TYPES), name="document_type_valid"),
        CheckConstraint(_in("status", SPECIFICATION_STATUSES), name="status_valid"),
        CheckConstraint("version > 0", name="version_positive"),
        CheckConstraint(
            "(document_type = 'structured') = (structured IS NOT NULL AND content IS NULL)",
            name="content_matches_type",
        ),
        UniqueConstraint("conversation_id", "document_type", "version"),
        Index("ix_specifications_project_id_created_at", "project_id", "created_at"),
        # 同專案同類型只能有一份已確認（Phase 3 只讀它）
        Index(
            "uq_specifications_confirmed_project_type",
            "project_id",
            "document_type",
            unique=True,
            postgresql_where=text("status = 'confirmed'"),
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    source_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    document_type: Mapped[str] = mapped_column(String(30), nullable=False)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    structured: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="draft")
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("specifications.id", ondelete="SET NULL"), nullable=True
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class ProjectContext(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """AI 記得的專案摘要（每個專案最多一筆）。"""

    __tablename__ = "project_context"
    __table_args__ = (CheckConstraint("token_estimate >= 0", name="token_estimate_non_negative"),)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    source_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
