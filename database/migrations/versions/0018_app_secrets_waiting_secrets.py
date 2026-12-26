"""應用憑證與部署的「等待憑證」狀態（P4-f #54）。

- `app_secrets`：程式碼服務 manifest 宣告的憑證（`required_secrets`，例如 `ERP_API_KEY`），
  由 IT Admin 在平台填寫。值以 `SecretCipher`（`SECRETS_ENCRYPTION_KEY`，與 Agent token
  同一把）加密後存 `value_ciphertext`；API 只回名稱與是否已設定。同一應用同一名稱一筆。
  沒有 GRANT 給 runtime 角色。
- `deployments.status` 增加 `waiting_secrets`：要部署的版本缺少憑證時停在這裡、不啟動任何
  container；IT Admin 補齊後平台自動重新排入。

降級：刪除 `app_secrets`（已填的憑證全部遺失），`waiting_secrets` 的部署改成 `failed`
後還原檢查條件。

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-26 18:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_STATUSES = "status IN ('queued', 'running', 'succeeded', 'failed')"
_NEW_STATUSES = "status IN ('queued', 'running', 'succeeded', 'failed', 'waiting_secrets')"


def upgrade() -> None:
    op.create_table(
        "app_secrets",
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
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("value_ciphertext", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "name ~ '^[A-Z][A-Z0-9_]{1,63}$'", name=op.f("ck_app_secrets_name_format")
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_app_secrets_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_app_secrets_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_secrets")),
        sa.UniqueConstraint(
            "application_id", "name", name=op.f("uq_app_secrets_application_id_name")
        ),
    )
    op.create_index(op.f("ix_app_secrets_updated_by"), "app_secrets", ["updated_by"])
    op.drop_constraint(op.f("ck_deployments_status_valid"), "deployments", type_="check")
    op.create_check_constraint(op.f("ck_deployments_status_valid"), "deployments", _NEW_STATUSES)


def downgrade() -> None:
    op.execute(sa.text("UPDATE deployments SET status = 'failed' WHERE status = 'waiting_secrets'"))
    op.drop_constraint(op.f("ck_deployments_status_valid"), "deployments", type_="check")
    op.create_check_constraint(op.f("ck_deployments_status_valid"), "deployments", _OLD_STATUSES)
    op.drop_index(op.f("ix_app_secrets_updated_by"), table_name="app_secrets")
    op.drop_table("app_secrets")
