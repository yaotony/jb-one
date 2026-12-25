"""事件 outbox 與投遞狀態（P6-a，#69；ADR-0011）。

- `event_outbox`：平台業務事件（事件 ID＝冪等鍵），與業務寫入同一個交易新增；
  索引 `(status, next_attempt_at)` 給投遞程序撈到期的 pending 事件；
  `locked_until`＝投遞程序認領後的租約到期時間。
- `automation_delivery_state`：每個投遞通道一筆（`n8n`），記連續失敗與是否已告警。
- n8n 自己的 schema 與受限 DB Role 不在這裡建，由 compose 的一次性服務 `n8n-db-init` 建立
  （`integrations/n8n/db-init.sh`）；Alembic 只比對 public。
- 降級：刪除兩張表（未投遞的事件會遺失）。

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-25 08:04:28.023613+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "automation_delivery_state",
        sa.Column("channel", sa.String(length=50), nullable=False),
        sa.Column(
            "consecutive_failures", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("failing_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("alerting", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "consecutive_failures >= 0",
            name=op.f("ck_automation_delivery_state_failures_non_negative"),
        ),
        sa.PrimaryKeyConstraint("channel", name=op.f("pk_automation_delivery_state")),
    )
    op.create_table(
        "event_outbox",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'delivered', 'failed')",
            name=op.f("ck_event_outbox_status_valid"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_event_outbox_attempts_non_negative")),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_event_outbox_actor_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_event_outbox_project_id_projects"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_event_outbox")),
    )
    op.create_index(
        "ix_event_outbox_project_id_occurred_at",
        "event_outbox",
        ["project_id", "occurred_at"],
        unique=False,
    )
    op.create_index(
        "ix_event_outbox_status_next_attempt_at",
        "event_outbox",
        ["status", "next_attempt_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_event_outbox_status_next_attempt_at", table_name="event_outbox")
    op.drop_index("ix_event_outbox_project_id_occurred_at", table_name="event_outbox")
    op.drop_table("event_outbox")
    op.drop_table("automation_delivery_state")
