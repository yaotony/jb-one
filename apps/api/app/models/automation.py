"""事件 outbox 與投遞狀態（P6-a，#69；ADR-0011）。

- `event_outbox`：平台層的業務事件。與觸發它的業務寫入在**同一個交易**新增
  （`app.services.events`）；背景的投遞程序（`jb_one_worker.dispatcher`）以 at-least-once
  把事件 POST 到 n8n 的 webhook。
  `id` 就是事件 ID（冪等鍵）；`payload` 只放摘要（ID、名稱、狀態），不含正式資料、不含遮罩前原文。
  status：pending（待投遞，含退避中）→ delivered（n8n 回 2xx）或 failed（n8n 回不可重試的 4xx）。
- `automation_delivery_state`：每個投遞通道一筆（第一版只有 `n8n`），記連續失敗次數與是否已告警；
  連續失敗達門檻寫稽核 `automation.delivery_failed`，恢復後寫 `automation.delivery_recovered`。
  放資料庫（不放 Redis）是為了和 outbox 的狀態更新在同一個交易、多個投遞程序共用時以列鎖序列化。

自動化流程（P6-b，#62）：

- `automation_flows`：一條流程屬於一個 Project；status draft → active ⇄ disabled。
  `trigger_event_type` 是訂閱的事件型別（`schedule.tick` 時 `cron` 必填，
  其他型別 `cron` 必為 NULL）。
  `current_version` 是最新版本號，`active_version` 是推送到 n8n、目前在跑的版本。
  `next_run_at` 只給排程型流程用（平台排程迴圈以樂觀鎖推進）。
- `automation_flow_versions`：每次儲存定義產一個新版本（舊版本不改），`definition` 是正規化後的
  n8n workflow JSON（不含 secret；推送時才注入）。
- `automation_flow_runs`：執行紀錄，由 n8n 回報（`POST /automation/runs/report`）或平台重跑時建立。
- `event_outbox.target_flow_id`：NULL＝廣播事件（送 `jb-one-events`）；有值＝某條流程的副本
  （送 `jb-one-flows/{flow_id}`）。

Workflow Agent 的草稿（P6-g2，#72）：`source='agent'` 的流程多三個欄位——`source_task_id`
（產生它的生成任務）、`agent_key`（Agent 的流程代碼，同 Project 唯一；修改時同 key 產新版本）、
`agent_spec`（Agent 交的流程規格：觸發、節點圖、需要的外部連線、需人工提供的項目）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

OUTBOX_STATUSES = ("pending", "delivered", "failed")
FLOW_STATUSES = ("draft", "active", "disabled")
FLOW_SOURCES = ("manual", "agent")
RUN_STATUSES = ("queued", "running", "succeeded", "failed")
SCHEDULE_TICK_EVENT = "schedule.tick"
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
        Index(
            "ix_event_outbox_target_flow_id",
            "target_flow_id",
            postgresql_where=text("target_flow_id IS NOT NULL"),
        ),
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
    # NULL＝廣播事件；有值＝送給這條流程的副本（P6-b，#62）
    target_flow_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("automation_flows.id", ondelete="CASCADE"), nullable=True
    )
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


class AutomationFlow(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "automation_flows"
    __table_args__ = (
        CheckConstraint(_in("status", FLOW_STATUSES), name="status_valid"),
        CheckConstraint(_in("source", FLOW_SOURCES), name="source_valid"),
        CheckConstraint("current_version >= 1", name="current_version_positive"),
        CheckConstraint("agent_key IS NULL OR source = 'agent'", name="agent_key_source"),
        CheckConstraint(
            f"(trigger_event_type = '{SCHEDULE_TICK_EVENT}') = (cron IS NOT NULL)",
            name="cron_matches_trigger",
        ),
        UniqueConstraint("project_id", "name"),
        Index("ix_automation_flows_project_id_status", "project_id", "status"),
        # 平台排程：WHERE status = 'active' AND next_run_at <= now
        Index(
            "ix_automation_flows_due",
            "next_run_at",
            postgresql_where=text("status = 'active' AND next_run_at IS NOT NULL"),
        ),
        # 事件分送：同 Project、同觸發型別、active 的流程
        Index(
            "ix_automation_flows_subscription",
            "project_id",
            "trigger_event_type",
            postgresql_where=text("status = 'active'"),
        ),
        # Agent 的流程代碼在同一個 Project 內唯一（P6-g2 #72）
        Index(
            "uq_automation_flows_project_agent_key",
            "project_id",
            "agent_key",
            unique=True,
            postgresql_where=text("agent_key IS NOT NULL"),
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    trigger_event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    cron: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="draft")
    source: Mapped[str] = mapped_column(String(20), nullable=False, server_default="manual")
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    active_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n8n_workflow_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Workflow Agent 的草稿（P6-g2 #72）
    source_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    agent_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_spec: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)


class AutomationFlowVersion(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "automation_flow_versions"
    __table_args__ = (UniqueConstraint("flow_id", "version"),)

    flow_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("automation_flows.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    node_types: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AutomationFlowRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "automation_flow_runs"
    __table_args__ = (
        CheckConstraint(_in("status", RUN_STATUSES), name="status_valid"),
        Index("ix_automation_flow_runs_flow_id_created_at", "flow_id", "created_at"),
        Index("ix_automation_flow_runs_event_id", "event_id"),
        Index(
            "uq_automation_flow_runs_flow_execution",
            "flow_id",
            "n8n_execution_id",
            unique=True,
            postgresql_where=text("n8n_execution_id IS NOT NULL"),
        ),
    )

    flow_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("automation_flows.id", ondelete="CASCADE"), nullable=False
    )
    flow_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("event_outbox.id", ondelete="SET NULL"), nullable=True
    )
    n8n_execution_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    rerun_of: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("automation_flow_runs.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
