"""QA 執行與測試案例（P5-b1，#75）。

- `qa_runs`：一次 QA 執行（`status`：`queued`／`running`／`passed`／`failed`／`cancelled`／`error`；
  `triggered_by`：`agent`／`user`）。部分唯一索引：同一個應用同時只能有一筆 `queued`／`running`。
- `test_cases`：一個版本的測試案例（`type`：`api`／`permission`／`workflow`／`unit`／`e2e`；
  `source`：`platform`／`agent`），unique `(app_version_id, fingerprint)`。
- `test_results`：每次執行裡每個案例的結果（`passed`／`failed`／`error`／`skipped`），
  unique `(qa_run_id, test_case_id)`。
- `agents`：A09 QA Agent 改為已實作（平台邏輯，不呼叫模型；ADR-0005 的 `platform_logic`），
  狀態改成 enabled。seed 依程式碼清單也會做同樣的事。
- `app_versions.qa_status` 已由 0025 建立，這裡不動。不建 DB 角色（QA schema 的角色由 runtime 在
  執行時建立與刪除，見 docs/SECURITY.md）。

降級：刪三張表與索引；A09 改回未實作、停用。

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-28 12:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | Sequence[str] | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RUN_STATUSES = "status IN ('queued', 'running', 'passed', 'failed', 'cancelled', 'error')"
_ACTIVE = "status IN ('queued', 'running')"
_ACTIVE_INDEX = "uq_qa_runs_application_active"


def _timestamp(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _qa_runs() -> None:
    op.create_table(
        "qa_runs",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("app_version_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column("triggered_by", sa.String(length=10), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column(
            "summary",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(length=50), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("log_path", sa.String(length=500), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(_RUN_STATUSES, name=op.f("ck_qa_runs_status_valid")),
        sa.CheckConstraint(
            "triggered_by IN ('agent', 'user')", name=op.f("ck_qa_runs_triggered_by_valid")
        ),
        sa.ForeignKeyConstraint(
            ["app_version_id"],
            ["app_versions.id"],
            name=op.f("fk_qa_runs_app_version_id_app_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_qa_runs_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_qa_runs_requested_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["agent_tasks.id"],
            name=op.f("fk_qa_runs_task_id_agent_tasks"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_qa_runs")),
    )
    op.create_index(op.f("ix_qa_runs_app_version_id"), "qa_runs", ["app_version_id"])
    op.create_index(op.f("ix_qa_runs_requested_by"), "qa_runs", ["requested_by"])
    op.create_index(op.f("ix_qa_runs_task_id"), "qa_runs", ["task_id"])
    op.create_index(
        "ix_qa_runs_application_id_created_at", "qa_runs", ["application_id", "created_at"]
    )
    op.create_index("ix_qa_runs_status_created_at", "qa_runs", ["status", "created_at"])
    op.create_index(
        _ACTIVE_INDEX,
        "qa_runs",
        ["application_id"],
        unique=True,
        postgresql_where=sa.text(_ACTIVE),
    )


def _test_cases() -> None:
    op.create_table(
        "test_cases",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("app_version_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.String(length=20), nullable=False),
        sa.Column("source", sa.String(length=20), server_default="platform", nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column(
            "steps",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "expected",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            "source IN ('platform', 'agent')", name=op.f("ck_test_cases_source_valid")
        ),
        sa.CheckConstraint(
            "type IN ('api', 'permission', 'workflow', 'unit', 'e2e')",
            name=op.f("ck_test_cases_type_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["app_version_id"],
            ["app_versions.id"],
            name=op.f("fk_test_cases_app_version_id_app_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_test_cases_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_test_cases")),
        sa.UniqueConstraint(
            "app_version_id", "fingerprint", name=op.f("uq_test_cases_app_version_id_fingerprint")
        ),
    )
    op.create_index(op.f("ix_test_cases_application_id"), "test_cases", ["application_id"])


def _test_results() -> None:
    op.create_table(
        "test_results",
        sa.Column("qa_run_id", sa.Uuid(), nullable=False),
        sa.Column("test_case_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("log_excerpt", sa.Text(), nullable=True),
        _timestamp("created_at"),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('passed', 'failed', 'error', 'skipped')",
            name=op.f("ck_test_results_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["qa_run_id"],
            ["qa_runs.id"],
            name=op.f("fk_test_results_qa_run_id_qa_runs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["test_case_id"],
            ["test_cases.id"],
            name=op.f("fk_test_results_test_case_id_test_cases"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_test_results")),
        sa.UniqueConstraint(
            "qa_run_id", "test_case_id", name=op.f("uq_test_results_qa_run_id_test_case_id")
        ),
    )
    op.create_index(op.f("ix_test_results_test_case_id"), "test_results", ["test_case_id"])


def upgrade() -> None:
    _qa_runs()
    _test_cases()
    _test_results()
    # A09 QA Agent：平台邏輯、已實作（新安裝由 seed 依程式碼清單寫入，這裡處理既有環境）
    op.execute(
        "UPDATE agents SET implemented = true, status = 'enabled', updated_at = now() "
        "WHERE code = 'A09' AND implemented = false"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE agents SET implemented = false, status = 'disabled', updated_at = now() "
        "WHERE code = 'A09'"
    )
    op.drop_index(op.f("ix_test_results_test_case_id"), table_name="test_results")
    op.drop_table("test_results")
    op.drop_index(op.f("ix_test_cases_application_id"), table_name="test_cases")
    op.drop_table("test_cases")
    op.drop_index(_ACTIVE_INDEX, table_name="qa_runs")
    op.drop_index("ix_qa_runs_status_created_at", table_name="qa_runs")
    op.drop_index("ix_qa_runs_application_id_created_at", table_name="qa_runs")
    op.drop_index(op.f("ix_qa_runs_task_id"), table_name="qa_runs")
    op.drop_index(op.f("ix_qa_runs_requested_by"), table_name="qa_runs")
    op.drop_index(op.f("ix_qa_runs_app_version_id"), table_name="qa_runs")
    op.drop_table("qa_runs")
