"""AI Agent 與模型呼叫紀錄：agents、llm_calls（Phase 2，#25）。

- `agents`：規格書 5.2 C 去掉 system_prompt／tool_permissions（ADR-0005），加 `implemented`；
  未實作的 Agent 只能是 disabled（CHECK）。資料由 seed 依 `jb_one_llm.agents_catalog` 同步。
- `llm_calls`：AI Gateway 呼叫紀錄；不存原文，只存遮罩後內容的雜湊與命中統計。
  `task_id` 先不加 FK（`agent_tasks` 由 #27 建立後再補）。
- 降級直接刪表（Agent 設定與呼叫紀錄會遺失）。

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-25 05:30:10.722924+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agents",
        sa.Column("code", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("agent_type", sa.String(length=50), nullable=False),
        sa.Column(
            "model_provider", sa.String(length=50), server_default="anthropic", nullable=False
        ),
        sa.Column("model_name", sa.String(length=100), nullable=False),
        sa.Column("token_budget", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="disabled", nullable=False),
        sa.Column("implemented", sa.Boolean(), server_default=sa.text("false"), nullable=False),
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
            "implemented OR status = 'disabled'", name=op.f("ck_agents_unimplemented_disabled")
        ),
        sa.CheckConstraint(
            "model_provider IN ('anthropic')", name=op.f("ck_agents_model_provider_valid")
        ),
        sa.CheckConstraint(
            "status IN ('enabled', 'disabled')", name=op.f("ck_agents_status_valid")
        ),
        sa.CheckConstraint(
            "max_retries >= 0 AND max_retries <= 10", name=op.f("ck_agents_max_retries_range")
        ),
        sa.CheckConstraint("timeout_seconds > 0", name=op.f("ck_agents_timeout_positive")),
        sa.CheckConstraint("token_budget > 0", name=op.f("ck_agents_token_budget_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agents")),
        sa.UniqueConstraint("code", name=op.f("uq_agents_code")),
    )
    op.create_table(
        "llm_calls",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("error_code", sa.String(length=50), nullable=True),
        sa.Column("stop_reason", sa.String(length=30), nullable=True),
        sa.Column("stream", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("latency_ms", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cost_twd", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column(
            "masked_hits",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("masked_prompt_hash", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("agent_code", sa.String(length=50), nullable=True),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed')", name=op.f("ck_llm_calls_status_valid")
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND latency_ms >= 0",
            name=op.f("ck_llm_calls_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_llm_calls_project_id_projects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_llm_calls_user_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_calls")),
    )
    op.create_index(op.f("ix_llm_calls_agent_code"), "llm_calls", ["agent_code"], unique=False)
    op.create_index(op.f("ix_llm_calls_created_at"), "llm_calls", ["created_at"], unique=False)
    op.create_index(op.f("ix_llm_calls_project_id"), "llm_calls", ["project_id"], unique=False)
    op.create_index(op.f("ix_llm_calls_task_id"), "llm_calls", ["task_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_llm_calls_task_id"), table_name="llm_calls")
    op.drop_index(op.f("ix_llm_calls_project_id"), table_name="llm_calls")
    op.drop_index(op.f("ix_llm_calls_created_at"), table_name="llm_calls")
    op.drop_index(op.f("ix_llm_calls_agent_code"), table_name="llm_calls")
    op.drop_table("llm_calls")
    op.drop_table("agents")
