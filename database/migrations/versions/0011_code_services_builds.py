"""程式碼服務與建置紀錄（P4-c #51）。

- `code_services`：application_id、name（同應用 repo 的子目錄，2～32 字）、kind（api／page）、
  purpose、status（active／archived）、current_build_id（最近一次觸發的建置；循環 FK 最後才加）。
- `code_service_builds`：service_id、trigger（agent／manual／merge）、git_branch、git_commit、
  pr_number、status（queued／building／checking／passed／failed）、checks JSONB、image_digest、
  duration_ms、log_path、attempt、task_id（觸發的 AI 任務）、error_code／error_message、
  triggered_by、retry_of、started_at、finished_at。
- `task_events.task_id` 改為可空：建置事件（build.*）走 Project 事件流，手動建置不屬於任何 AI 任務。
- 降級：刪除兩張表；`task_events` 裡沒有 task_id 的事件（建置事件）先刪除，再把欄位改回 NOT NULL。

Revision ID: 0011
Revises: 0009
Create Date: 2026-12-25 20:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
# 之後的 migration：0012～0016 依序接在本 migration 之後，#81（PR #106）的 0010 接在 0016 之後
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _base_columns() -> list[sa.Column[object]]:
    return [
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
    ]


def upgrade() -> None:
    op.create_table(
        "code_services",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("current_build_id", sa.Uuid(), nullable=True),
        *_base_columns(),
        sa.CheckConstraint("kind IN ('api', 'page')", name=op.f("ck_code_services_kind_valid")),
        sa.CheckConstraint(
            "status IN ('active', 'archived')", name=op.f("ck_code_services_status_valid")
        ),
        sa.CheckConstraint(
            "name ~ '^[a-z][a-z0-9_]{1,31}$'", name=op.f("ck_code_services_name_format")
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_code_services_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_code_services")),
        sa.UniqueConstraint(
            "application_id", "name", name=op.f("uq_code_services_application_id_name")
        ),
    )

    op.create_table(
        "code_service_builds",
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("trigger", sa.String(length=20), nullable=False),
        sa.Column("git_branch", sa.String(length=255), nullable=False),
        sa.Column("git_commit", sa.String(length=64), nullable=False),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column(
            "checks",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("image_digest", sa.String(length=128), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("log_path", sa.String(length=500), nullable=True),
        sa.Column("attempt", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("error_code", sa.String(length=50), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("triggered_by", sa.Uuid(), nullable=True),
        sa.Column("retry_of", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        *_base_columns(),
        sa.CheckConstraint(
            "trigger IN ('agent', 'manual', 'merge')",
            name=op.f("ck_code_service_builds_trigger_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'building', 'checking', 'passed', 'failed')",
            name=op.f("ck_code_service_builds_status_valid"),
        ),
        sa.CheckConstraint("attempt > 0", name=op.f("ck_code_service_builds_attempt_positive")),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name=op.f("ck_code_service_builds_duration_non_negative"),
        ),
        sa.CheckConstraint(
            "pr_number IS NULL OR pr_number > 0",
            name=op.f("ck_code_service_builds_pr_number_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["code_services.id"],
            name=op.f("fk_code_service_builds_service_id_code_services"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["agent_tasks.id"],
            name=op.f("fk_code_service_builds_task_id_agent_tasks"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["triggered_by"],
            ["users.id"],
            name=op.f("fk_code_service_builds_triggered_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["retry_of"],
            ["code_service_builds.id"],
            name=op.f("fk_code_service_builds_retry_of_code_service_builds"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_code_service_builds")),
    )
    op.create_index(
        "ix_code_service_builds_service_id_created_at",
        "code_service_builds",
        ["service_id", "created_at"],
    )
    op.create_index(
        "ix_code_service_builds_status_created_at",
        "code_service_builds",
        ["status", "created_at"],
    )
    op.create_index(
        op.f("ix_code_service_builds_task_id"), "code_service_builds", ["task_id"], unique=False
    )
    op.create_index(
        op.f("ix_code_service_builds_triggered_by"),
        "code_service_builds",
        ["triggered_by"],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_code_services_current_build_id_code_service_builds"),
        "code_services",
        "code_service_builds",
        ["current_build_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.alter_column("task_events", "task_id", existing_type=sa.Uuid(), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM task_events WHERE task_id IS NULL")
    op.alter_column("task_events", "task_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_constraint(
        op.f("fk_code_services_current_build_id_code_service_builds"),
        "code_services",
        type_="foreignkey",
    )
    op.drop_index(op.f("ix_code_service_builds_triggered_by"), table_name="code_service_builds")
    op.drop_index(op.f("ix_code_service_builds_task_id"), table_name="code_service_builds")
    op.drop_index("ix_code_service_builds_status_created_at", table_name="code_service_builds")
    op.drop_index("ix_code_service_builds_service_id_created_at", table_name="code_service_builds")
    op.drop_table("code_service_builds")
    op.drop_table("code_services")
