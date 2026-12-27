"""異常紀錄、告警規則與平台內通知（Phase 7 P7-c，#48）。

- `incidents`：一筆可以追蹤到關閉的異常。來源 `alertmanager`（Prometheus 告警經 webhook）或
  `internal`（worker 偵測到的平台內部事件）。`fingerprint`＝規則代碼＋目標，同指紋在未關閉
  （open／acknowledged／diagnosing／auto_fixing／waiting_human）時合併並遞增 `occurrence_count`；
  關閉（resolved／false_positive）後再觸發就開新的一筆（部分唯一索引保證同指紋只有一筆未關閉）。
  狀態機與轉換規則在 `app/services/incidents.py`。`resolved_at` 是關閉時間（resolved 與
  false_positive 都會寫）。`source_recovered_at`：Alertmanager 回報告警已恢復的時間（只是事件，
  不會自動關閉），之後同一告警再次觸發會清掉。`application_id` 先不加 FK（`applications` 表在
  Phase 3 建立，屆時補上）。`diagnosis` 由 Maintenance Agent（A12，#57）寫入（格式見
  `jb_one_agents.agents.maintenance.schema.MaintenanceReport`），`diagnosis_task_id` 是
  最近一次診斷任務。
- `incident_events`：異常的時間軸，也是 SSE（`GET /ops/incidents/events`）的來源，`id` 是 SSE 的
  event id。type：alert／diagnosis／action／verification／note／status_change；actor：
  system／agent／user（user 時 `actor_user_id` 有值）。`payload.kind` 細分（created、merged、
  recovered、status_change、assigned、note、notified、silenced…），SSE 事件型別由它決定。
- `alert_rules`：平台可調的告警規則參數（閾值、嚴重度、開關、靜音時段）。規則集合固定在程式碼
  （`app/services/alert_rule_catalog.py`），seed 寫入預設值；Prometheus rules 檔由 worker 依這張表
  產生並 reload。`silence_windows` 是靜音時段清單 `[{id, starts_at, ends_at, reason, created_by,
  created_at, updated_at}]`，期間內異常照常記錄但不通知。
- `notifications`：平台內通知（異常依嚴重度的通知路由寄給有 `ops.incidents.manage` 的人）。
- `incident_notifications`（P7-h #60）：異常要送 Teams／Email 的待寄清單（outbox）。異常建立或轉
  「待人工處置」時，依維運設定的通知路由（`ops_settings.notification_routing`）在同一個交易寫入
  `pending`；ops-worker 每次掃描時用 P6-c 的 `NotificationSender` 寄出（失敗重試到
  `INCIDENT_NOTIFY_MAX_ATTEMPTS` 次），寄送明細照常寫 `notification_deliveries`。
"""

from __future__ import annotations

import uuid
from datetime import datetime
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
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

INCIDENT_SEVERITIES = ("critical", "high", "medium", "low")
INCIDENT_STATUSES = (
    "open",
    "acknowledged",
    "diagnosing",
    "auto_fixing",
    "waiting_human",
    "resolved",
    "false_positive",
)
CLOSED_INCIDENT_STATUSES = ("resolved", "false_positive")
INCIDENT_SOURCES = ("alertmanager", "internal")
INCIDENT_EVENT_TYPES = ("alert", "diagnosis", "action", "verification", "note", "status_change")
INCIDENT_ACTORS = ("system", "agent", "user")
INCIDENT_NOTIFY_KINDS = ("created", "waiting_human")
INCIDENT_NOTIFY_CHANNELS = ("teams", "email")
INCIDENT_NOTIFY_STATUSES = ("pending", "sent", "failed", "skipped")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class Incident(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint(_in("severity", INCIDENT_SEVERITIES), name="severity_valid"),
        CheckConstraint(_in("status", INCIDENT_STATUSES), name="status_valid"),
        CheckConstraint(_in("source", INCIDENT_SOURCES), name="source_valid"),
        CheckConstraint("occurrence_count >= 1", name="occurrence_positive"),
        CheckConstraint("last_seen >= first_seen", name="seen_order"),
        # 同指紋只能有一筆未關閉的異常（合併的依據）
        Index(
            "uq_incidents_open_fingerprint",
            "fingerprint",
            unique=True,
            # nosemgrep：只組模組常數 CLOSED_INCIDENT_STATUSES，沒有外部輸入
            # （規則 py-sql-string-formatting）
            postgresql_where=text(  # nosemgrep
                f"NOT ({_in('status', CLOSED_INCIDENT_STATUSES)})"
            ),
        ),
        Index("ix_incidents_last_seen", "last_seen"),
        Index("ix_incidents_status_last_seen", "status", "last_seen"),
    )

    rule_code: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    target: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    fingerprint: Mapped[str] = mapped_column(String(255), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, server_default="open")
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    service: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    # Phase 3 的 applications 表建立後補 FK
    application_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_recovered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    diagnosis: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    assigned_to: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # 最近一次 Maintenance Agent 診斷任務（#57）；歷次任務在 incident_events.task_id
    diagnosis_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )


class IncidentEvent(Base):
    __tablename__ = "incident_events"
    __table_args__ = (
        CheckConstraint(_in("type", INCIDENT_EVENT_TYPES), name="type_valid"),
        CheckConstraint(_in("actor", INCIDENT_ACTORS), name="actor_valid"),
        Index("ix_incident_events_incident_id_id", "incident_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    actor: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AlertRule(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "alert_rules"
    __table_args__ = (CheckConstraint(_in("severity", INCIDENT_SEVERITIES), name="severity_valid"),)

    code: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    thresholds: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    silence_windows: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class Notification(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            f"severity IS NULL OR {_in('severity', INCIDENT_SEVERITIES)}", name="severity_valid"
        ),
        Index("ix_notifications_user_id_created_at", "user_id", "created_at"),
        Index(
            "ix_notifications_user_id_unread",
            "user_id",
            postgresql_where=text("read_at IS NULL"),
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    severity: Mapped[str | None] = mapped_column(String(20), nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    resource_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class IncidentNotification(UUIDPrimaryKeyMixin, Base):
    """異常的 Teams／Email 待寄清單（P7-h #60；見模組說明）。"""

    __tablename__ = "incident_notifications"
    __table_args__ = (
        CheckConstraint(_in("kind", INCIDENT_NOTIFY_KINDS), name="kind_valid"),
        CheckConstraint(_in("channel", INCIDENT_NOTIFY_CHANNELS), name="channel_valid"),
        CheckConstraint(_in("status", INCIDENT_NOTIFY_STATUSES), name="status_valid"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        Index(
            "ix_incident_notifications_pending",
            "created_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    incident_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("external_connections.id", ondelete="SET NULL"), nullable=True
    )
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
