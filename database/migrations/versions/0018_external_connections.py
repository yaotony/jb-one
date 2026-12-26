"""外部連線管理（P6-d，#61）。

- `external_connections`：外部系統連線（http、smtp、teams_webhook、database）。
  非機密設定放 `config`（JSONB）；憑證以 AES-256-GCM 加密存 `encrypted_credentials`，
  `credential_hint` 只存末 4 碼。名稱不分大小寫唯一（`lower(name)` 唯一索引）。
- `external_connection_projects`：允許使用該連線的 Project（空＝沒有任何 Project 可用）；
  刪除連線或 Project 時 CASCADE。
- 降級：刪除兩張表，**已加密儲存的憑證會遺失**（降級後要重新建立連線）。

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-25 12:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "external_connections",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("type", sa.String(length=30), nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("encrypted_credentials", sa.Text(), nullable=True),
        sa.Column("credential_hint", sa.String(length=16), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_ok", sa.Boolean(), nullable=True),
        sa.Column("last_test_message", sa.String(length=500), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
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
            "type IN ('http', 'smtp', 'teams_webhook', 'database')",
            name=op.f("ck_external_connections_type_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')",
            name=op.f("ck_external_connections_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_external_connections_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_external_connections_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_external_connections")),
    )
    op.create_index(
        op.f("ix_external_connections_type"), "external_connections", ["type"], unique=False
    )
    op.create_index(
        op.f("ix_external_connections_status"), "external_connections", ["status"], unique=False
    )
    op.create_index(
        "uq_external_connections_name_lower",
        "external_connections",
        [sa.literal_column("lower(name)")],
        unique=True,
    )

    op.create_table(
        "external_connection_projects",
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["external_connections.id"],
            name=op.f("fk_ext_conn_projects_connection_id_external_connections"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_external_connection_projects_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "connection_id", "project_id", name=op.f("pk_external_connection_projects")
        ),
    )
    op.create_index(
        op.f("ix_external_connection_projects_project_id"),
        "external_connection_projects",
        ["project_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_external_connection_projects_project_id"),
        table_name="external_connection_projects",
    )
    op.drop_table("external_connection_projects")
    op.drop_index("uq_external_connections_name_lower", table_name="external_connections")
    op.drop_index(op.f("ix_external_connections_status"), table_name="external_connections")
    op.drop_index(op.f("ix_external_connections_type"), table_name="external_connections")
    op.drop_table("external_connections")
