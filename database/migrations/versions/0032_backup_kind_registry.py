"""`backup_runs.kind` 增加 `registry`（程式碼服務 image 的每日備份，#159）。

降級：刪掉 `kind=registry` 的紀錄（舊限制放不下），再把限制改回來。

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-28 23:00:00.000000+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0032"
down_revision: str | Sequence[str] | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ck_backup_runs_kind_valid"


def _replace(condition: str) -> None:
    op.drop_constraint(op.f(_NAME), "backup_runs", type_="check")
    op.create_check_constraint(op.f(_NAME), "backup_runs", condition)


def upgrade() -> None:
    _replace("kind IN ('postgres', 'gitea', 'registry')")


def downgrade() -> None:
    op.execute("DELETE FROM backup_runs WHERE kind = 'registry'")
    _replace("kind IN ('postgres', 'gitea')")
