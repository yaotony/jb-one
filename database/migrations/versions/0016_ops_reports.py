"""維運報告：ops_reports（#59）。

- `ops_reports`：每週一與每月 1 日由 ops-worker 產生（IT Admin 也能手動指定期間產生）的報告。
  `content` 是 Markdown（固定模板渲染），`metrics` 是彙整出的所有數字（JSON），報告裡的數字
  全部來自查詢；AI 只寫「摘要與建議」一段（可關閉）。期間為 `period_start`（含）～
  `period_end`（不含）。
- 部分唯一索引 `uq_ops_reports_scheduled_period`：同一期間的排程報告只會有一份（beat 重送、
  ops-worker 重啟都不會產生重複）；手動產生可以重複。
- 新權限碼 `ops.reports.read`（IT Admin、System Admin、Auditor）、`ops.reports.manage`
  （IT Admin、System Admin）由 seed 寫入。
- 降級：刪掉資料表（報告內容一併刪除）。

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-25 20:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ops_reports",
        sa.Column("period_type", sa.String(length=20), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "metrics",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "generated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("generated_by", sa.String(length=20), nullable=False),
        sa.Column("generated_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "period_type IN ('weekly', 'monthly')", name=op.f("ck_ops_reports_period_type_valid")
        ),
        sa.CheckConstraint(
            "generated_by IN ('schedule', 'user')", name=op.f("ck_ops_reports_generated_by_valid")
        ),
        sa.CheckConstraint("period_end > period_start", name=op.f("ck_ops_reports_period_order")),
        sa.ForeignKeyConstraint(
            ["generated_by_user_id"],
            ["users.id"],
            name=op.f("fk_ops_reports_generated_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ops_reports")),
    )
    op.create_index("ix_ops_reports_period_start", "ops_reports", ["period_start"], unique=False)
    op.create_index(
        "uq_ops_reports_scheduled_period",
        "ops_reports",
        ["period_type", "period_start"],
        unique=True,
        postgresql_where=sa.text("generated_by = 'schedule'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_ops_reports_scheduled_period",
        table_name="ops_reports",
        postgresql_where=sa.text("generated_by = 'schedule'"),
    )
    op.drop_index("ix_ops_reports_period_start", table_name="ops_reports")
    op.drop_table("ops_reports")
