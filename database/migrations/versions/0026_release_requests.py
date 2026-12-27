"""發布申請與兩段核准（P5-e2，#77；ADR-0008）。

- `release_requests`：發布申請。`base_version_id` 是申請當時的正式版本（NULL＝第一次發布）；
  `change_class`（`dsl_only`／`code`／`destructive`）；`status`（`pending`、`owner_approved`、
  `approved`、`deploying`、`deployed`、`failed`、`rejected`、`cancelled`、`rolled_back`）；
  `gate_snapshot`（JSONB，申請時的閘門結果）；`deployment_id`（發布觸發的正式部署）；
  `error_code`／`error_message`（`failed` 的原因）。部分唯一索引：同一個應用同時只能有一筆
  `pending`／`owner_approved`／`approved`／`deploying` 的申請。
- `release_approvals`：每個階段（`owner`／`it_admin`）最多一筆決定（unique
  `(release_request_id, stage)`）；`auto=true` 只能出現在 owner 階段
  （申請者本人就是 Project owner）。
- `app_versions.change_class`（可 NULL）：最近一次發布申請算出的類型。
- `deployments.release_request_id` 補 FK（SET NULL）與索引。P5-e1 時這個欄位還沒有對應的表，
  既有的值（只可能是測試或手動呼叫 `deploy_production` 留下的）先清成 NULL。
- `agents`：A11 DevOps Agent 改為已實作（平台邏輯，不呼叫模型；`app_release`、`build`、
  `deployment` 三個階段的行為不變），狀態改成 enabled。seed 依程式碼清單也會做同樣的事。
- 新權限碼 `releases.approve.admin` 由 seed 寫入（System Admin、IT Admin），與 P5-c 的
  `security.manage` 相同做法。

降級：刪兩張表、欄位、FK 與索引；A11 改回未實作、停用。

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-28 09:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026"
down_revision: str | Sequence[str] | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHANGE_CLASSES = "('dsl_only', 'code', 'destructive')"
_STATUSES = (
    "status IN ('pending', 'owner_approved', 'approved', 'deploying', 'deployed', 'failed', "
    "'rejected', 'cancelled', 'rolled_back')"
)
_ACTIVE = "status IN ('pending', 'owner_approved', 'approved', 'deploying')"
_ACTIVE_INDEX = "uq_release_requests_application_active"


def _timestamp(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _release_requests() -> None:
    op.create_table(
        "release_requests",
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("app_version_id", sa.Uuid(), nullable=False),
        sa.Column("base_version_id", sa.Uuid(), nullable=True),
        sa.Column("change_class", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "gate_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("deployment_id", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=50), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            f"change_class IN {_CHANGE_CLASSES}",
            name=op.f("ck_release_requests_change_class_valid"),
        ),
        sa.CheckConstraint(_STATUSES, name=op.f("ck_release_requests_status_valid")),
        sa.ForeignKeyConstraint(
            ["app_version_id"],
            ["app_versions.id"],
            name=op.f("fk_release_requests_app_version_id_app_versions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_release_requests_application_id_applications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["base_version_id"],
            ["app_versions.id"],
            name=op.f("fk_release_requests_base_version_id_app_versions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["deployments.id"],
            name=op.f("fk_release_requests_deployment_id_deployments"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_release_requests_requested_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_release_requests")),
    )
    op.create_index(
        op.f("ix_release_requests_app_version_id"), "release_requests", ["app_version_id"]
    )
    op.create_index(
        "ix_release_requests_application_id_created_at",
        "release_requests",
        ["application_id", "created_at"],
    )
    op.create_index(op.f("ix_release_requests_requested_by"), "release_requests", ["requested_by"])
    op.create_index(
        "ix_release_requests_status_created_at", "release_requests", ["status", "created_at"]
    )
    op.create_index(
        _ACTIVE_INDEX,
        "release_requests",
        ["application_id"],
        unique=True,
        postgresql_where=sa.text(_ACTIVE),
    )


def _release_approvals() -> None:
    op.create_table(
        "release_approvals",
        sa.Column("release_request_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(length=20), nullable=False),
        sa.Column("approver_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(length=20), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("auto", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _timestamp("created_at"),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "NOT auto OR stage = 'owner'", name=op.f("ck_release_approvals_auto_only_owner_stage")
        ),
        sa.CheckConstraint(
            "decision IN ('approved', 'rejected')", name=op.f("ck_release_approvals_decision_valid")
        ),
        sa.CheckConstraint(
            "stage IN ('owner', 'it_admin')", name=op.f("ck_release_approvals_stage_valid")
        ),
        sa.ForeignKeyConstraint(
            ["approver_id"],
            ["users.id"],
            name=op.f("fk_release_approvals_approver_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["release_request_id"],
            ["release_requests.id"],
            name=op.f("fk_release_approvals_release_request_id_release_requests"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_release_approvals")),
        sa.UniqueConstraint(
            "release_request_id",
            "stage",
            name=op.f("uq_release_approvals_release_request_id_stage"),
        ),
    )
    op.create_index(op.f("ix_release_approvals_approver_id"), "release_approvals", ["approver_id"])


def upgrade() -> None:
    _release_requests()
    _release_approvals()
    op.add_column("app_versions", sa.Column("change_class", sa.String(length=20), nullable=True))
    op.create_check_constraint(
        op.f("ck_app_versions_change_class_valid"),
        "app_versions",
        f"change_class IS NULL OR change_class IN {_CHANGE_CLASSES}",
    )
    # P5-e1 時沒有發布申請表；既有的值不可能對應到申請
    op.execute(
        "UPDATE deployments SET release_request_id = NULL WHERE release_request_id IS NOT NULL"
    )
    op.create_index(
        op.f("ix_deployments_release_request_id"), "deployments", ["release_request_id"]
    )
    op.create_foreign_key(
        op.f("fk_deployments_release_request_id_release_requests"),
        "deployments",
        "release_requests",
        ["release_request_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # A11 DevOps Agent：平台邏輯、已實作（新安裝由 seed 依程式碼清單寫入，這裡處理既有環境）
    op.execute(
        "UPDATE agents SET implemented = true, status = 'enabled', updated_at = now() "
        "WHERE code = 'A11' AND implemented = false"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE agents SET implemented = false, status = 'disabled', updated_at = now() "
        "WHERE code = 'A11'"
    )
    op.drop_constraint(
        op.f("fk_deployments_release_request_id_release_requests"),
        "deployments",
        type_="foreignkey",
    )
    op.drop_index(op.f("ix_deployments_release_request_id"), table_name="deployments")
    op.drop_constraint(op.f("ck_app_versions_change_class_valid"), "app_versions", type_="check")
    op.drop_column("app_versions", "change_class")
    op.drop_index(op.f("ix_release_approvals_approver_id"), table_name="release_approvals")
    op.drop_table("release_approvals")
    op.drop_index(_ACTIVE_INDEX, table_name="release_requests")
    op.drop_index("ix_release_requests_status_created_at", table_name="release_requests")
    op.drop_index(op.f("ix_release_requests_requested_by"), table_name="release_requests")
    op.drop_index("ix_release_requests_application_id_created_at", table_name="release_requests")
    op.drop_index(op.f("ix_release_requests_app_version_id"), table_name="release_requests")
    op.drop_table("release_requests")
