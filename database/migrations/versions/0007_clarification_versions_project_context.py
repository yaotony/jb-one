"""釐清問答、文件版本與確認、專案上下文（Phase 2，#28）。

- `specifications.status` 增加 `superseded`：
  確認新版時，同專案同類型原本已確認的那份改成 superseded。
- `specifications` 新增 `supersedes_id`（同對話同類型的上一版）、`confirmed_at`、`confirmed_by`；
  partial unique index 保證同專案同 document_type 只有一份 `confirmed`。
- `project_context`：每個專案一筆 AI 專案摘要（summary、token_estimate、source_task_id）。
- 降級：superseded 改回 draft 再還原 status 約束；刪除新增欄位與 `project_context`（摘要會遺失）。

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-25 06:51:33.632069+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUS_CHECK = "ck_specifications_status_valid"
_CONFIRMED_INDEX = "uq_specifications_confirmed_project_type"


def upgrade() -> None:
    op.create_table(
        "project_context",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("token_estimate", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("source_task_id", sa.Uuid(), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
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
            "token_estimate >= 0", name=op.f("ck_project_context_token_estimate_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_project_context_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_task_id"],
            ["agent_tasks.id"],
            name=op.f("fk_project_context_source_task_id_agent_tasks"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_project_context_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_context")),
        sa.UniqueConstraint("project_id", name=op.f("uq_project_context_project_id")),
    )

    op.drop_constraint(op.f(_STATUS_CHECK), "specifications", type_="check")
    op.create_check_constraint(
        op.f(_STATUS_CHECK),
        "specifications",
        "status IN ('draft', 'confirmed', 'superseded')",
    )
    op.add_column("specifications", sa.Column("supersedes_id", sa.Uuid(), nullable=True))
    op.add_column(
        "specifications", sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("specifications", sa.Column("confirmed_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_specifications_supersedes_id_specifications"),
        "specifications",
        "specifications",
        ["supersedes_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_specifications_confirmed_by_users"),
        "specifications",
        "users",
        ["confirmed_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        _CONFIRMED_INDEX,
        "specifications",
        ["project_id", "document_type"],
        unique=True,
        postgresql_where=sa.text("status = 'confirmed'"),
    )


def downgrade() -> None:
    op.drop_index(
        _CONFIRMED_INDEX,
        table_name="specifications",
        postgresql_where=sa.text("status = 'confirmed'"),
    )
    op.drop_constraint(
        op.f("fk_specifications_confirmed_by_users"), "specifications", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_specifications_supersedes_id_specifications"),
        "specifications",
        type_="foreignkey",
    )
    op.drop_column("specifications", "confirmed_by")
    op.drop_column("specifications", "confirmed_at")
    op.drop_column("specifications", "supersedes_id")
    op.drop_constraint(op.f(_STATUS_CHECK), "specifications", type_="check")
    op.execute("UPDATE specifications SET status = 'draft' WHERE status = 'superseded'")
    op.create_check_constraint(
        op.f(_STATUS_CHECK), "specifications", "status IN ('draft', 'confirmed')"
    )
    op.drop_table("project_context")
