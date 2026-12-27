"""資安掃描閘門（P5-c，#74）：findings、例外、門檻設定、版本的掃描狀態、A10 改為已實作。

- `security_exceptions`：應用＋工具＋規則 ID（＋套件，可省略）的例外；理由與到期日必填，
  到期日最晚為建立後 90 天（CHECK）；撤銷只寫 `revoked_at`／`revoked_by`。
- `security_findings`：每次建置的三項掃描（semgrep、trivy_image、gitleaks）的發現；
  建置刪除時一併刪除（CASCADE），例外刪除時 `exception_id` 設 NULL。
- `security_settings`：單列（`id`=1）的門檻，寫入預設 `high`。
- `app_versions.scan_status`：`not_run`（預設）／`passed`／`failed`／`not_applicable`。
  既有資料：`services` 為空（沒有程式碼服務）的版本補 `not_applicable`，其餘維持 `not_run`。
- `agents`：A10 Security Agent 改為已實作（平台邏輯，不呼叫模型；ADR-0005 的 `platform_logic`），
  狀態改成預設的 enabled（原本未實作時被強制停用）。seed 依程式碼清單也會做同樣的事。
- 新權限碼 `security.manage` 由 seed 寫入（System Admin、IT Admin）。
- 降級：刪三張表與欄位，A10 改回未實作、停用。

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-27 12:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | Sequence[str] | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TOOLS = "tool IN ('semgrep', 'trivy_image', 'gitleaks')"


def _created_at() -> sa.Column[object]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "security_exceptions",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("tool", sa.String(length=20), nullable=False),
        sa.Column("rule_id", sa.String(length=200), nullable=False),
        sa.Column("package", sa.String(length=255), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        _created_at(),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(_TOOLS, name=op.f("ck_security_exceptions_tool_valid")),
        sa.CheckConstraint(
            "length(btrim(reason)) > 0", name=op.f("ck_security_exceptions_reason_required")
        ),
        sa.CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '90 days'",
            name=op.f("ck_security_exceptions_expires_within_90_days"),
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_security_exceptions_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_security_exceptions_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["revoked_by"],
            ["users.id"],
            name=op.f("fk_security_exceptions_revoked_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_exceptions")),
    )
    op.create_index(
        "ix_security_exceptions_application_id_tool_rule_id",
        "security_exceptions",
        ["application_id", "tool", "rule_id"],
        unique=False,
    )

    op.create_table(
        "security_findings",
        sa.Column("build_id", sa.Uuid(), nullable=False),
        sa.Column("tool", sa.String(length=20), nullable=False),
        sa.Column("rule_id", sa.String(length=200), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("file", sa.String(length=500), nullable=True),
        sa.Column("line", sa.Integer(), nullable=True),
        sa.Column("package", sa.String(length=255), nullable=True),
        sa.Column("installed_version", sa.String(length=100), nullable=True),
        sa.Column("fixed_version", sa.String(length=255), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("exception_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        _created_at(),
        sa.CheckConstraint(_TOOLS, name=op.f("ck_security_findings_tool_valid")),
        sa.CheckConstraint(
            "severity IN ('critical', 'high', 'medium', 'low', 'unknown')",
            name=op.f("ck_security_findings_severity_valid"),
        ),
        sa.CheckConstraint(
            "line IS NULL OR line > 0", name=op.f("ck_security_findings_line_positive")
        ),
        sa.ForeignKeyConstraint(
            ["build_id"],
            ["code_service_builds.id"],
            name=op.f("fk_security_findings_build_id_code_service_builds"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["exception_id"],
            ["security_exceptions.id"],
            name=op.f("fk_security_findings_exception_id_security_exceptions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_findings")),
    )
    op.create_index(
        "ix_security_findings_build_id", "security_findings", ["build_id"], unique=False
    )
    op.create_index(
        "ix_security_findings_tool_rule_id", "security_findings", ["tool", "rule_id"], unique=False
    )

    op.create_table(
        "security_settings",
        sa.Column(
            "id",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column(
            "severity_threshold", sa.String(length=10), server_default="high", nullable=False
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_security_settings_single_row")),
        sa.CheckConstraint(
            "severity_threshold IN ('critical', 'high', 'medium', 'low')",
            name=op.f("ck_security_settings_threshold_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_security_settings_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_settings")),
    )
    op.execute("INSERT INTO security_settings (id, severity_threshold) VALUES (1, 'high')")

    op.add_column(
        "app_versions",
        sa.Column("scan_status", sa.String(length=20), server_default="not_run", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_app_versions_scan_status_valid"),
        "app_versions",
        "scan_status IN ('not_run', 'passed', 'failed', 'not_applicable')",
    )
    # 既有版本：沒有程式碼服務的補 not_applicable，其餘維持 not_run（沒有掃描紀錄）
    op.execute(
        "UPDATE app_versions SET scan_status = 'not_applicable' WHERE services = '{}'::jsonb"
    )

    # A10 Security Agent：平台邏輯、已實作（新安裝由 seed 依程式碼清單寫入，這裡處理既有環境）
    op.execute(
        "UPDATE agents SET implemented = true, status = 'enabled', updated_at = now() "
        "WHERE code = 'A10' AND implemented = false"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE agents SET implemented = false, status = 'disabled', updated_at = now() "
        "WHERE code = 'A10'"
    )
    op.drop_constraint(op.f("ck_app_versions_scan_status_valid"), "app_versions", type_="check")
    op.drop_column("app_versions", "scan_status")
    op.drop_table("security_settings")
    op.drop_index("ix_security_findings_tool_rule_id", table_name="security_findings")
    op.drop_index("ix_security_findings_build_id", table_name="security_findings")
    op.drop_table("security_findings")
    op.drop_index(
        "ix_security_exceptions_application_id_tool_rule_id", table_name="security_exceptions"
    )
    op.drop_table("security_exceptions")
