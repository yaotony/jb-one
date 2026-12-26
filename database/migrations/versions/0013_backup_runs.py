"""資料庫備份紀錄 `backup_runs`（Phase 7，#46）。

- 每次備份（排程或手動）一筆：`kind`（postgres；gitea 為母單 #43 預留）、`status`
  （queued／running／succeeded／failed）、`trigger`（scheduled／manual）、`requested_by`、
  `size_bytes`、`location`（備份檔路徑）、`started_at`、`finished_at`、`error`、`details`（摘要）。
- 新權限碼 `ops.backups.read`／`ops.backups.manage` 由 seed 寫入（`app/core/permissions.py`），
  不在 migration 裡。
- 降級直接刪表（備份紀錄會遺失；備份 volume 裡的檔案不受影響）。

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-25 12:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "backup_runs",
        sa.Column("kind", sa.String(length=20), server_default="postgres", nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("trigger", sa.String(length=20), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("location", sa.String(length=1024), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("kind IN ('postgres', 'gitea')", name=op.f("ck_backup_runs_kind_valid")),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name=op.f("ck_backup_runs_status_valid"),
        ),
        sa.CheckConstraint(
            "trigger IN ('scheduled', 'manual')", name=op.f("ck_backup_runs_trigger_valid")
        ),
        sa.CheckConstraint(
            "size_bytes IS NULL OR size_bytes >= 0", name=op.f("ck_backup_runs_size_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_backup_runs_requested_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_backup_runs")),
    )
    op.create_index(op.f("ix_backup_runs_created_at"), "backup_runs", ["created_at"], unique=False)
    op.create_index(
        op.f("ix_backup_runs_finished_at"), "backup_runs", ["finished_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_backup_runs_finished_at"), table_name="backup_runs")
    op.drop_index(op.f("ix_backup_runs_created_at"), table_name="backup_runs")
    op.drop_table("backup_runs")
