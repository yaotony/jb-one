"""正式發布的觀察期、版本的 rollback_safe、異常的 Teams／Email 待寄清單（P7-h，#60）。

- `app_versions.rollback_safe`（boolean NOT NULL DEFAULT true）：觀察期健康檢查失敗時能不能自動
  回復（ADR-0008）。既有版本依最近一次發布申請算出的 `change_class` 回填：`destructive` → false。
- `deployment_observations`：正式發布成功後的觀察期（一筆對一筆部署），同一個應用同時只能有一筆
  `observing`（部分唯一索引）。
- `incident_notifications`：異常要送 Teams／Email 的待寄清單，ops-worker 掃描時寄出。

降級：刪兩張表與欄位。

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-28 22:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | Sequence[str] | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OBSERVING_WHERE = sa.text("status = 'observing'")
_PENDING_WHERE = sa.text("status = 'pending'")


def _timestamps() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.add_column(
        "app_versions",
        sa.Column("rollback_safe", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.execute(
        sa.text("UPDATE app_versions SET rollback_safe = false WHERE change_class = 'destructive'")
    )

    op.create_table(
        "deployment_observations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("app_version_id", sa.Uuid(), nullable=False),
        sa.Column("previous_version_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="observing", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("failure_threshold", sa.Integer(), nullable=False),
        sa.Column("checks", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "consecutive_failures", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_check",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("rollback_deployment_id", sa.Uuid(), nullable=True),
        sa.Column("incident_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "status IN ('observing', 'passed', 'rolled_back', 'rollback_failed', 'alerted', "
            "'superseded')",
            name=op.f("ck_deployment_observations_status_valid"),
        ),
        sa.CheckConstraint(
            "failure_threshold >= 1", name=op.f("ck_deployment_observations_threshold_positive")
        ),
        sa.CheckConstraint(
            "ends_at > started_at", name=op.f("ck_deployment_observations_window_order")
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_deployment_observations_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["deployments.id"],
            name=op.f("fk_deployment_observations_deployment_id_deployments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["app_version_id"],
            ["app_versions.id"],
            name=op.f("fk_deployment_observations_app_version_id_app_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["previous_version_id"],
            ["app_versions.id"],
            name=op.f("fk_deployment_observations_previous_version_id_app_versions"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["rollback_deployment_id"],
            ["deployments.id"],
            name=op.f("fk_deployment_observations_rollback_deployment_id_deployments"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_deployment_observations_incident_id_incidents"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deployment_observations")),
        sa.UniqueConstraint("deployment_id", name=op.f("uq_deployment_observations_deployment_id")),
    )
    op.create_index(
        op.f("ix_deployment_observations_application_id"),
        "deployment_observations",
        ["application_id"],
    )
    op.create_index(
        "uq_deployment_observations_observing",
        "deployment_observations",
        ["application_id"],
        unique=True,
        postgresql_where=_OBSERVING_WHERE,
    )

    op.create_table(
        "incident_notifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=True),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "kind IN ('created', 'waiting_human')",
            name=op.f("ck_incident_notifications_kind_valid"),
        ),
        sa.CheckConstraint(
            "channel IN ('teams', 'email')", name=op.f("ck_incident_notifications_channel_valid")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'skipped')",
            name=op.f("ck_incident_notifications_status_valid"),
        ),
        sa.CheckConstraint(
            "attempts >= 0", name=op.f("ck_incident_notifications_attempts_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_incident_notifications_incident_id_incidents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["external_connections.id"],
            name=op.f("fk_incident_notifications_connection_id_external_connections"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incident_notifications")),
    )
    op.create_index(
        op.f("ix_incident_notifications_incident_id"), "incident_notifications", ["incident_id"]
    )
    op.create_index(
        "ix_incident_notifications_pending",
        "incident_notifications",
        ["created_at"],
        postgresql_where=_PENDING_WHERE,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_incident_notifications_pending",
        table_name="incident_notifications",
        postgresql_where=_PENDING_WHERE,
    )
    op.drop_index(
        op.f("ix_incident_notifications_incident_id"), table_name="incident_notifications"
    )
    op.drop_table("incident_notifications")
    op.drop_index(
        "uq_deployment_observations_observing",
        table_name="deployment_observations",
        postgresql_where=_OBSERVING_WHERE,
    )
    op.drop_index(
        op.f("ix_deployment_observations_application_id"), table_name="deployment_observations"
    )
    op.drop_table("deployment_observations")
    op.drop_column("app_versions", "rollback_safe")
