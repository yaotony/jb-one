"""應用對外 API 金鑰與呼叫紀錄（P6-d2，#67）。

- `app_api_keys`：應用某個環境（`test`／`production`）的 API 金鑰。只存 SHA-256 雜湊（unique
  `key_hash`）與前綴；`permissions` 是權限碼 JSONB 陣列；`rate_limit_per_minute` 1～3000；
  撤銷是軟刪除（`revoked_at`、`revoked_by`）；`created_by`、`revoked_by` 是 SET NULL。
- `app_api_calls`：金鑰呼叫紀錄（`key_id` CASCADE），索引
  `(application_id, environment, occurred_at)`、`(key_id, occurred_at)`、`(occurred_at)`
  （保留期限清除用）。
- `runtime` 的最小權限：
  - `app_api_keys`：SELECT，只限欄位 `id`、`application_id`、`environment`、`name`、`key_prefix`、
    `key_hash`、`permissions`、`rate_limit_per_minute`、`expires_at`、`revoked_at`、`created_by`、
    `last_used_at`（認證查詢與 `last_used_at` 的 WHERE）；UPDATE 只限 `last_used_at`。
    不能新增、刪除金鑰，也改不了權限碼、速率、撤銷狀態。
  - `app_api_calls`：INSERT，只限 `key_id`、`application_id`、`environment`、`occurred_at`、
    `method`、`path`、`status`、`duration_ms`、`source_ip`、`request_id`（`id` 用預設值）。
    沒有 SELECT、UPDATE、DELETE：看不到也改不了紀錄；保留期限由 worker（平台帳號）清除。
- 不動應用 schema。降級：刪兩張表（權限隨表一起消失）。

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-28 09:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | Sequence[str] | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ENVIRONMENT = "environment IN ('test', 'production')"


def _timestamp(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _keys() -> None:
    op.create_table(
        "app_api_keys",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("environment", sa.String(length=20), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("key_prefix", sa.String(length=24), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "permissions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "rate_limit_per_minute", sa.Integer(), server_default=sa.text("60"), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.Uuid(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(_ENVIRONMENT, name=op.f("ck_app_api_keys_environment_valid")),
        sa.CheckConstraint(
            "rate_limit_per_minute BETWEEN 1 AND 3000",
            name=op.f("ck_app_api_keys_rate_limit_range"),
        ),
        sa.CheckConstraint(
            "char_length(key_hash) = 64", name=op.f("ck_app_api_keys_key_hash_length")
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_app_api_keys_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_app_api_keys_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["revoked_by"],
            ["users.id"],
            name=op.f("fk_app_api_keys_revoked_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_api_keys")),
        sa.UniqueConstraint("key_hash", name=op.f("uq_app_api_keys_key_hash")),
    )
    op.create_index(
        "ix_app_api_keys_application_env_created",
        "app_api_keys",
        ["application_id", "environment", "created_at"],
    )
    op.create_index(op.f("ix_app_api_keys_created_by"), "app_api_keys", ["created_by"])
    op.create_index(op.f("ix_app_api_keys_revoked_by"), "app_api_keys", ["revoked_by"])


def _calls() -> None:
    op.create_table(
        "app_api_calls",
        sa.Column("key_id", sa.Uuid(), nullable=False),
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("environment", sa.String(length=20), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("path", sa.String(length=500), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("source_ip", sa.String(length=45), nullable=True),
        sa.Column("request_id", sa.String(length=128), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(_ENVIRONMENT, name=op.f("ck_app_api_calls_environment_valid")),
        sa.ForeignKeyConstraint(
            ["key_id"],
            ["app_api_keys.id"],
            name=op.f("fk_app_api_calls_key_id_app_api_keys"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_app_api_calls_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_api_calls")),
    )
    op.create_index(
        "ix_app_api_calls_application_env_occurred",
        "app_api_calls",
        ["application_id", "environment", "occurred_at"],
    )
    op.create_index("ix_app_api_calls_key_occurred", "app_api_calls", ["key_id", "occurred_at"])
    op.create_index("ix_app_api_calls_occurred_at", "app_api_calls", ["occurred_at"])


def upgrade() -> None:
    _keys()
    _calls()
    # SQL 一律寫成字面字串（沒有任何組字串）；欄位清單改了要同時改模型的說明與 SECURITY.md
    op.execute(
        sa.text(
            "GRANT SELECT (id, application_id, environment, name, key_prefix, key_hash, "
            "permissions, rate_limit_per_minute, expires_at, revoked_at, created_by, "
            "last_used_at) ON TABLE app_api_keys TO runtime"
        )
    )
    op.execute(sa.text("GRANT UPDATE (last_used_at) ON TABLE app_api_keys TO runtime"))
    op.execute(
        sa.text(
            "GRANT INSERT (key_id, application_id, environment, occurred_at, method, path, "
            "status, duration_ms, source_ip, request_id) ON TABLE app_api_calls TO runtime"
        )
    )


def downgrade() -> None:
    op.drop_index("ix_app_api_calls_occurred_at", table_name="app_api_calls")
    op.drop_index("ix_app_api_calls_key_occurred", table_name="app_api_calls")
    op.drop_index("ix_app_api_calls_application_env_occurred", table_name="app_api_calls")
    op.drop_table("app_api_calls")
    op.drop_index(op.f("ix_app_api_keys_revoked_by"), table_name="app_api_keys")
    op.drop_index(op.f("ix_app_api_keys_created_by"), table_name="app_api_keys")
    op.drop_index("ix_app_api_keys_application_env_created", table_name="app_api_keys")
    op.drop_table("app_api_keys")
