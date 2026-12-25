"""Maintenance Agent 與白名單修復：remediation_actions、ops_settings、診斷任務（#57）。

- `remediation_actions`：每次白名單修復動作一筆（Agent 自動或人工按，同一條路徑）；每小時上限依
  `target`＋`started_at` 計算，`audit_log_id` 指向這次動作的稽核紀錄（不加 FK：audit_logs 是
  append-only，不讓其他表參照，TRUNCATE 保護才不會被 FK 錯誤蓋掉）。
- `ops_settings`：維運設定（key-value）：自動修復總開關、每小時上限預設、各動作的啟用與上限。
  沒有列時用程式碼的預設值，所以 migration 不寫資料。
- `agent_tasks.project_id` 改為可 NULL：Maintenance Agent 的診斷任務（task_type＝diagnose）不屬於
  任何專案；`ck_agent_tasks_project_required` 保證其他任務仍一定有專案。
- `incidents.diagnosis_task_id`：最近一次診斷任務。
- 新權限碼 `ops.settings.manage` 由 seed 寫入（IT Admin、System Admin）。
- 降級：刪掉兩張表與欄位，**診斷任務一併刪除**（它們沒有專案，放不回 NOT NULL 欄位）。

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-25 18:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("agent_tasks", "project_id", existing_type=sa.Uuid(), nullable=True)
    op.create_check_constraint(
        op.f("ck_agent_tasks_project_required"),
        "agent_tasks",
        "project_id IS NOT NULL OR task_type = 'diagnose'",
    )
    op.add_column("incidents", sa.Column("diagnosis_task_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_incidents_diagnosis_task_id_agent_tasks"),
        "incidents",
        "agent_tasks",
        ["diagnosis_task_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        op.f("ix_incidents_diagnosis_task_id"), "incidents", ["diagnosis_task_id"], unique=False
    )
    op.create_table(
        "remediation_actions",
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("action_code", sa.String(length=100), nullable=False),
        sa.Column("target", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("triggered_by", sa.String(length=10), nullable=False),
        sa.Column("triggered_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("precheck", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("verification", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("audit_log_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'verification_failed', 'failed', 'refused', "
            "'precheck_failed')",
            name=op.f("ck_remediation_actions_status_valid"),
        ),
        sa.CheckConstraint(
            "triggered_by IN ('agent', 'user')",
            name=op.f("ck_remediation_actions_triggered_by_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_remediation_actions_incident_id_incidents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["agent_tasks.id"],
            name=op.f("fk_remediation_actions_task_id_agent_tasks"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["triggered_by_user_id"],
            ["users.id"],
            name=op.f("fk_remediation_actions_triggered_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_remediation_actions")),
    )
    op.create_index(
        "ix_remediation_actions_incident_id_started_at",
        "remediation_actions",
        ["incident_id", "started_at"],
        unique=False,
    )
    op.create_index(
        "ix_remediation_actions_target_started_at",
        "remediation_actions",
        ["target", "started_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_remediation_actions_task_id"), "remediation_actions", ["task_id"], unique=False
    )
    op.create_table(
        "ops_settings",
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("value", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_ops_settings_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_ops_settings")),
    )


def downgrade() -> None:
    op.drop_table("ops_settings")
    op.drop_index(op.f("ix_remediation_actions_task_id"), table_name="remediation_actions")
    op.drop_index("ix_remediation_actions_target_started_at", table_name="remediation_actions")
    op.drop_index("ix_remediation_actions_incident_id_started_at", table_name="remediation_actions")
    op.drop_table("remediation_actions")
    op.drop_index(op.f("ix_incidents_diagnosis_task_id"), table_name="incidents")
    op.drop_constraint(
        op.f("fk_incidents_diagnosis_task_id_agent_tasks"), "incidents", type_="foreignkey"
    )
    op.drop_column("incidents", "diagnosis_task_id")
    op.drop_constraint(op.f("ck_agent_tasks_project_required"), "agent_tasks", type_="check")
    op.execute("DELETE FROM agent_tasks WHERE project_id IS NULL")
    op.alter_column("agent_tasks", "project_id", existing_type=sa.Uuid(), nullable=False)
