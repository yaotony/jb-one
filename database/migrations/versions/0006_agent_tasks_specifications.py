"""Agent 任務、執行紀錄、任務事件、規格文件（Phase 2，#27）。

- `agent_tasks`：任務樹（父任務 A01＋各階段子任務；未實作階段 status `not_implemented`）。
  status 一次建好完整狀態機（queued／running／waiting_user／succeeded／failed／cancelled／
  handed_over／not_implemented），後續票啟用 waiting_user、cancelled、handed_over 不必改約束。
- `agent_executions`：每次階段執行的模型、Token、成本、engine 版本（commit）、log。
- `task_events`：SSE 事件（bigint identity 當 event id，`Last-Event-ID` 補發用）。
- `specifications`：五份 Markdown（content）與結構化 JSON（structured），同對話 version 遞增。
- 補 FK：`messages.task_id`、`llm_calls.task_id` → `agent_tasks.id`（ON DELETE SET NULL）。
  0006 之前寫入的 task_id 沒有對應任務（0005 以前沒有 agent_tasks），升級時先清成 NULL。
- 降級直接刪表（任務、事件與文件會遺失），並移除上述兩個 FK。

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-25 06:05:03.475446+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_tasks",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("parent_task_id", sa.Uuid(), nullable=True),
        sa.Column("agent_id", sa.Uuid(), nullable=True),
        sa.Column("agent_code", sa.String(length=50), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("task_type", sa.String(length=50), nullable=False),
        sa.Column("stage", sa.String(length=50), nullable=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("order_index", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("implemented", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="queued", nullable=False),
        sa.Column(
            "input",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("budget_tokens", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("retry_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "cancel_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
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
            "implemented OR status = 'not_implemented'",
            name=op.f("ck_agent_tasks_unimplemented_status"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting_user', 'succeeded', 'failed', "
            "'cancelled', 'handed_over', 'not_implemented')",
            name=op.f("ck_agent_tasks_status_valid"),
        ),
        sa.CheckConstraint("budget_tokens > 0", name=op.f("ck_agent_tasks_budget_positive")),
        sa.CheckConstraint(
            "max_retries >= 0 AND retry_count >= 0 AND retry_count <= max_retries + 1",
            name=op.f("ck_agent_tasks_retry_range"),
        ),
        sa.CheckConstraint("timeout_seconds > 0", name=op.f("ck_agent_tasks_timeout_positive")),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agents.id"],
            name=op.f("fk_agent_tasks_agent_id_agents"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_agent_tasks_conversation_id_conversations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_agent_tasks_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["parent_task_id"],
            ["agent_tasks.id"],
            name=op.f("fk_agent_tasks_parent_task_id_agent_tasks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_agent_tasks_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_tasks")),
    )
    op.create_index(op.f("ix_agent_tasks_agent_id"), "agent_tasks", ["agent_id"], unique=False)
    op.create_index(
        op.f("ix_agent_tasks_conversation_id"), "agent_tasks", ["conversation_id"], unique=False
    )
    op.create_index(op.f("ix_agent_tasks_created_by"), "agent_tasks", ["created_by"], unique=False)
    op.create_index(
        op.f("ix_agent_tasks_parent_task_id"), "agent_tasks", ["parent_task_id"], unique=False
    )
    op.create_index(
        "ix_agent_tasks_project_id_created_at",
        "agent_tasks",
        ["project_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "agent_executions",
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("agent_code", sa.String(length=50), nullable=False),
        sa.Column("model_name", sa.String(length=100), nullable=True),
        sa.Column("token_input", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("token_output", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "cost_twd",
            sa.Numeric(precision=14, scale=4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("engine_version", sa.String(length=64), nullable=False),
        sa.Column(
            "log",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=20), server_default="running", nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'cancelled')",
            name=op.f("ck_agent_executions_status_valid"),
        ),
        sa.CheckConstraint(
            "token_input >= 0 AND token_output >= 0",
            name=op.f("ck_agent_executions_tokens_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["agent_tasks.id"],
            name=op.f("fk_agent_executions_task_id_agent_tasks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_executions")),
        sa.UniqueConstraint("task_id", "attempt", name=op.f("uq_agent_executions_task_id_attempt")),
    )
    op.create_index(
        op.f("ix_agent_executions_task_id"), "agent_executions", ["task_id"], unique=False
    )
    op.create_table(
        "specifications",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("source_task_id", sa.Uuid(), nullable=True),
        sa.Column("document_type", sa.String(length=30), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("structured", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="draft", nullable=False),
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
            "(document_type = 'structured') = (structured IS NOT NULL AND content IS NULL)",
            name=op.f("ck_specifications_content_matches_type"),
        ),
        sa.CheckConstraint(
            "document_type IN ('prd', 'srs', 'user_stories', 'acceptance_criteria', "
            "'business_rules', 'structured')",
            name=op.f("ck_specifications_document_type_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'confirmed')", name=op.f("ck_specifications_status_valid")
        ),
        sa.CheckConstraint("version > 0", name=op.f("ck_specifications_version_positive")),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_specifications_conversation_id_conversations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_specifications_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_task_id"],
            ["agent_tasks.id"],
            name=op.f("fk_specifications_source_task_id_agent_tasks"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_specifications")),
        sa.UniqueConstraint(
            "conversation_id",
            "document_type",
            "version",
            name=op.f("uq_specifications_conversation_id_document_type_version"),
        ),
    )
    op.create_index(
        "ix_specifications_project_id_created_at",
        "specifications",
        ["project_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_specifications_source_task_id"), "specifications", ["source_task_id"], unique=False
    )
    op.create_table(
        "task_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column(
            "payload",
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
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_task_events_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["agent_tasks.id"],
            name=op.f("fk_task_events_task_id_agent_tasks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_task_events")),
    )
    op.create_index(
        "ix_task_events_project_id_id", "task_events", ["project_id", "id"], unique=False
    )
    op.create_index("ix_task_events_task_id_id", "task_events", ["task_id", "id"], unique=False)
    # 0006 之前不存在任務，舊的 task_id 都是孤兒值
    op.execute("UPDATE llm_calls SET task_id = NULL WHERE task_id IS NOT NULL")
    op.execute("UPDATE messages SET task_id = NULL WHERE task_id IS NOT NULL")
    op.create_foreign_key(
        op.f("fk_llm_calls_task_id_agent_tasks"),
        "llm_calls",
        "agent_tasks",
        ["task_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_messages_task_id_agent_tasks"),
        "messages",
        "agent_tasks",
        ["task_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("fk_messages_task_id_agent_tasks"), "messages", type_="foreignkey")
    op.drop_constraint(op.f("fk_llm_calls_task_id_agent_tasks"), "llm_calls", type_="foreignkey")
    op.drop_index("ix_task_events_task_id_id", table_name="task_events")
    op.drop_index("ix_task_events_project_id_id", table_name="task_events")
    op.drop_table("task_events")
    op.drop_index(op.f("ix_specifications_source_task_id"), table_name="specifications")
    op.drop_index("ix_specifications_project_id_created_at", table_name="specifications")
    op.drop_table("specifications")
    op.drop_index(op.f("ix_agent_executions_task_id"), table_name="agent_executions")
    op.drop_table("agent_executions")
    op.drop_index("ix_agent_tasks_project_id_created_at", table_name="agent_tasks")
    op.drop_index(op.f("ix_agent_tasks_parent_task_id"), table_name="agent_tasks")
    op.drop_index(op.f("ix_agent_tasks_created_by"), table_name="agent_tasks")
    op.drop_index(op.f("ix_agent_tasks_conversation_id"), table_name="agent_tasks")
    op.drop_index(op.f("ix_agent_tasks_agent_id"), table_name="agent_tasks")
    op.drop_table("agent_tasks")
