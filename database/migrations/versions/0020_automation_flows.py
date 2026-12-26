"""自動化流程、版本、執行紀錄；outbox 事件可指定目標流程（P6-b，#62）。

- `automation_flows`：一條流程屬於一個 Project；`cron` 只在觸發型別為 `schedule.tick` 時有值
  （CHECK `cron_matches_trigger`）；部分索引 `ix_automation_flows_due` 給平台排程撈到期流程、
  `ix_automation_flows_subscription` 給事件分送查訂閱的 active 流程。
- `automation_flow_versions`：定義的每個版本（JSONB，不含 secret）與節點型別清單。
- `automation_flow_runs`：n8n 回報或重跑建立的執行紀錄；同一流程的 n8n 執行 ID 唯一（部分 UNIQUE）。
- `event_outbox.target_flow_id`：有值的事件只送給該流程的 webhook（`jb-one-flows/{flow_id}`）。
- 降級：先刪除流程副本事件（否則拿掉欄位後會被當成廣播事件再送一次）、拿掉
  `event_outbox.target_flow_id`，再刪三張表。

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-25 09:00:29.421833+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "automation_flows",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("trigger_event_type", sa.String(length=100), nullable=False),
        sa.Column("cron", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="draft", nullable=False),
        sa.Column("source", sa.String(length=20), server_default="manual", nullable=False),
        sa.Column("current_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("active_version", sa.Integer(), nullable=True),
        sa.Column("n8n_workflow_id", sa.String(length=64), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(trigger_event_type = 'schedule.tick') = (cron IS NOT NULL)",
            name=op.f("ck_automation_flows_cron_matches_trigger"),
        ),
        sa.CheckConstraint(
            "source IN ('manual', 'agent')", name=op.f("ck_automation_flows_source_valid")
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'active', 'disabled')",
            name=op.f("ck_automation_flows_status_valid"),
        ),
        sa.CheckConstraint(
            "current_version >= 1", name=op.f("ck_automation_flows_current_version_positive")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_automation_flows_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_automation_flows_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_automation_flows")),
        sa.UniqueConstraint("project_id", "name", name=op.f("uq_automation_flows_project_id_name")),
    )
    op.create_index(
        "ix_automation_flows_due",
        "automation_flows",
        ["next_run_at"],
        unique=False,
        postgresql_where=sa.text("status = 'active' AND next_run_at IS NOT NULL"),
    )
    op.create_index(
        "ix_automation_flows_project_id_status",
        "automation_flows",
        ["project_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_automation_flows_subscription",
        "automation_flows",
        ["project_id", "trigger_event_type"],
        unique=False,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "automation_flow_versions",
        sa.Column("flow_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("definition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("node_types", sa.ARRAY(sa.String()), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_automation_flow_versions_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["flow_id"],
            ["automation_flows.id"],
            name=op.f("fk_automation_flow_versions_flow_id_automation_flows"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_automation_flow_versions")),
        sa.UniqueConstraint(
            "flow_id", "version", name=op.f("uq_automation_flow_versions_flow_id_version")
        ),
    )
    op.create_table(
        "automation_flow_runs",
        sa.Column("flow_id", sa.Uuid(), nullable=False),
        sa.Column("flow_version", sa.Integer(), nullable=True),
        sa.Column("event_id", sa.Uuid(), nullable=True),
        sa.Column("n8n_execution_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("rerun_of", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name=op.f("ck_automation_flow_runs_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_automation_flow_runs_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["event_outbox.id"],
            name=op.f("fk_automation_flow_runs_event_id_event_outbox"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["flow_id"],
            ["automation_flows.id"],
            name=op.f("fk_automation_flow_runs_flow_id_automation_flows"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rerun_of"],
            ["automation_flow_runs.id"],
            name=op.f("fk_automation_flow_runs_rerun_of_automation_flow_runs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_automation_flow_runs")),
    )
    op.create_index(
        "ix_automation_flow_runs_event_id", "automation_flow_runs", ["event_id"], unique=False
    )
    op.create_index(
        "ix_automation_flow_runs_flow_id_created_at",
        "automation_flow_runs",
        ["flow_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "uq_automation_flow_runs_flow_execution",
        "automation_flow_runs",
        ["flow_id", "n8n_execution_id"],
        unique=True,
        postgresql_where=sa.text("n8n_execution_id IS NOT NULL"),
    )
    op.add_column("event_outbox", sa.Column("target_flow_id", sa.Uuid(), nullable=True))
    op.create_index(
        "ix_event_outbox_target_flow_id",
        "event_outbox",
        ["target_flow_id"],
        unique=False,
        postgresql_where=sa.text("target_flow_id IS NOT NULL"),
    )
    op.create_foreign_key(
        op.f("fk_event_outbox_target_flow_id_automation_flows"),
        "event_outbox",
        "automation_flows",
        ["target_flow_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.execute("DELETE FROM event_outbox WHERE target_flow_id IS NOT NULL")
    op.drop_constraint(
        op.f("fk_event_outbox_target_flow_id_automation_flows"), "event_outbox", type_="foreignkey"
    )
    op.drop_index(
        "ix_event_outbox_target_flow_id",
        table_name="event_outbox",
        postgresql_where=sa.text("target_flow_id IS NOT NULL"),
    )
    op.drop_column("event_outbox", "target_flow_id")
    op.drop_index(
        "uq_automation_flow_runs_flow_execution",
        table_name="automation_flow_runs",
        postgresql_where=sa.text("n8n_execution_id IS NOT NULL"),
    )
    op.drop_index("ix_automation_flow_runs_flow_id_created_at", table_name="automation_flow_runs")
    op.drop_index("ix_automation_flow_runs_event_id", table_name="automation_flow_runs")
    op.drop_table("automation_flow_runs")
    op.drop_table("automation_flow_versions")
    op.drop_index(
        "ix_automation_flows_subscription",
        table_name="automation_flows",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_index("ix_automation_flows_project_id_status", table_name="automation_flows")
    op.drop_index(
        "ix_automation_flows_due",
        table_name="automation_flows",
        postgresql_where=sa.text("status = 'active' AND next_run_at IS NOT NULL"),
    )
    op.drop_table("automation_flows")
