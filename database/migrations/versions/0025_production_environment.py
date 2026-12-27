"""應用正式環境（P5-e1，#139；ADR-0020）。

- `deployments.environment`：`test`／`production`。
- `deployments` 新增：
  - `triggered_by`（NOT NULL）：`user`／`agent`／`release`／`auto_rollback`／`maintenance`。
    既有資料回填規則（依 `jb_one_worker.deploy_flow` 的實際寫法）：
    1. `rollback_from` 非 NULL，且日誌（`log`，JSON 陣列）有任何一筆帶 `failed_deployment_id`
       （自動退回建立部署時寫的 `queued` 日誌）→ `auto_rollback`；
    2. 其他有 `deployed_by` 的 → `user`；
    3. 其餘 → `agent`。
  - `rollback_reason`（text）：回復的原因（失敗碼與摘要，或發布者填的理由）。
  - `backup_path`（varchar 500）：正式部署前的應用 schema 備份檔；只有正式部署有值。
  - `release_request_id`（uuid）：發布申請（P5-e2 建表後再補 FK）。
  - 部分唯一索引：同一個應用同時只能有一筆 queued／running 的正式部署。
- `applications.status` 加 `published`；新增 `published_at`（第一次正式部署成功的時間）。
- `app_secrets.environment`（`test`／`production`，NOT NULL，既有資料回填 `test`）；
  unique 改成 `(application_id, environment, name)`。
- `app_versions.qa_status`：`not_run`（預設）／`running`／`passed`／`failed`。本票只建欄位
  （P5-b1 寫入、P5-e2 讀取）。
- 頁面代碼 `test` 從這一版起是 DSL 的保留字（web 的 `/apps/<代碼>/test` 是測試環境入口）。
  既有 `app_versions` 若有這樣的頁面，只在 migration 日誌列出（應用代碼、版本號），不改資料：
  舊版本照樣能部署到測試環境，但 web 開不到那一頁；下一版 DSL 必須改代碼才能通過驗證。
- 資料庫角色：正式環境的 `app_<code>_owner`（擁有者）與 `app_<code>`（請求角色）由 runtime 在
  **第一次正式部署時**用 `runtime_admin` 建立（與測試環境的 `app_<code>_test` 相同做法）。
  `runtime_admin` 既有的 `CREATEROLE`、`CREATE ON DATABASE` 已足夠：自己建立的角色在 PG16+
  自動有 ADMIN OPTION（可以再 GRANT 給自己與 `runtime`），預設權限由擁有者角色自己設定，
  所以這個 migration 不需要再授予 `runtime_admin` 任何權限（ADR-0020）。

降級：正式部署、正式環境憑證刪除；應用的正式版本指標清空、`published` 改回 `testing`；
欄位與索引移除（已建立的正式 schema 與角色不動，需要時由 DBA 手動刪除）。

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-27 18:00:00.000000+00:00
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | Sequence[str] | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TRIGGERS = "triggered_by IN ('user', 'agent', 'release', 'auto_rollback', 'maintenance')"
_QA = "qa_status IN ('not_run', 'running', 'passed', 'failed')"
_ENVIRONMENTS = "environment IN ('test', 'production')"
_IN_PROGRESS_INDEX = "uq_deployments_production_in_progress"

_log = logging.getLogger("alembic.runtime.migration")


def _deployments_upgrade() -> None:
    op.drop_constraint(op.f("ck_deployments_environment_valid"), "deployments", type_="check")
    op.create_check_constraint(
        op.f("ck_deployments_environment_valid"), "deployments", _ENVIRONMENTS
    )
    op.add_column("deployments", sa.Column("triggered_by", sa.String(length=20), nullable=True))
    op.execute(
        sa.text(
            """
            UPDATE deployments SET triggered_by = CASE
                WHEN rollback_from IS NOT NULL
                     AND jsonb_typeof(log) = 'array'
                     AND EXISTS (
                         SELECT 1 FROM jsonb_array_elements(log) AS entry
                         WHERE jsonb_typeof(entry) = 'object' AND entry ? 'failed_deployment_id'
                     )
                    THEN 'auto_rollback'
                WHEN deployed_by IS NOT NULL THEN 'user'
                ELSE 'agent'
            END
            """
        )
    )
    op.alter_column("deployments", "triggered_by", nullable=False)
    op.create_check_constraint(op.f("ck_deployments_triggered_by_valid"), "deployments", _TRIGGERS)
    op.add_column("deployments", sa.Column("rollback_reason", sa.Text(), nullable=True))
    op.add_column("deployments", sa.Column("backup_path", sa.String(length=500), nullable=True))
    op.add_column("deployments", sa.Column("release_request_id", sa.Uuid(), nullable=True))
    op.create_index(
        _IN_PROGRESS_INDEX,
        "deployments",
        ["application_id"],
        unique=True,
        postgresql_where=sa.text("environment = 'production' AND status IN ('queued', 'running')"),
    )


def _applications_upgrade() -> None:
    op.drop_constraint(op.f("ck_applications_status_valid"), "applications", type_="check")
    op.create_check_constraint(
        op.f("ck_applications_status_valid"),
        "applications",
        "status IN ('draft', 'testing', 'published')",
    )
    op.add_column(
        "applications", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True)
    )


def _app_secrets_upgrade() -> None:
    op.add_column(
        "app_secrets",
        sa.Column("environment", sa.String(length=20), server_default="test", nullable=False),
    )
    op.alter_column("app_secrets", "environment", server_default=None)
    op.create_check_constraint(
        op.f("ck_app_secrets_environment_valid"), "app_secrets", _ENVIRONMENTS
    )
    op.drop_constraint(op.f("uq_app_secrets_application_id_name"), "app_secrets", type_="unique")
    op.create_unique_constraint(
        op.f("uq_app_secrets_application_id_environment_name"),
        "app_secrets",
        ["application_id", "environment", "name"],
    )


def _report_reserved_page_codes() -> None:
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                """
                SELECT a.code, v.version
                FROM app_versions v JOIN applications a ON a.id = v.application_id
                WHERE jsonb_typeof(v.dsl -> 'pages') = 'array'
                  AND v.dsl -> 'pages' @> '[{"code": "test"}]'::jsonb
                ORDER BY a.code, v.version
                """
            )
        )
        .all()
    )
    for code, version in rows:
        _log.warning(
            "應用 %s 的 v%s 有頁面代碼 test（已成為保留字），下一版 DSL 必須改代碼", code, version
        )


def upgrade() -> None:
    _report_reserved_page_codes()
    _deployments_upgrade()
    _applications_upgrade()
    _app_secrets_upgrade()
    op.add_column(
        "app_versions",
        sa.Column("qa_status", sa.String(length=20), server_default="not_run", nullable=False),
    )
    op.create_check_constraint(op.f("ck_app_versions_qa_status_valid"), "app_versions", _QA)


def downgrade() -> None:
    op.drop_constraint(op.f("ck_app_versions_qa_status_valid"), "app_versions", type_="check")
    op.drop_column("app_versions", "qa_status")

    op.execute(sa.text("DELETE FROM app_secrets WHERE environment = 'production'"))
    op.drop_constraint(
        op.f("uq_app_secrets_application_id_environment_name"), "app_secrets", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_app_secrets_application_id_name"), "app_secrets", ["application_id", "name"]
    )
    op.drop_constraint(op.f("ck_app_secrets_environment_valid"), "app_secrets", type_="check")
    op.drop_column("app_secrets", "environment")

    op.execute(sa.text("UPDATE applications SET status = 'testing' WHERE status = 'published'"))
    op.execute(sa.text("UPDATE applications SET current_version_id = NULL"))
    op.drop_column("applications", "published_at")
    op.drop_constraint(op.f("ck_applications_status_valid"), "applications", type_="check")
    op.create_check_constraint(
        op.f("ck_applications_status_valid"), "applications", "status IN ('draft', 'testing')"
    )

    op.drop_index(_IN_PROGRESS_INDEX, table_name="deployments")
    op.execute(sa.text("DELETE FROM deployments WHERE environment = 'production'"))
    op.drop_column("deployments", "release_request_id")
    op.drop_column("deployments", "backup_path")
    op.drop_column("deployments", "rollback_reason")
    op.drop_constraint(op.f("ck_deployments_triggered_by_valid"), "deployments", type_="check")
    op.drop_column("deployments", "triggered_by")
    op.drop_constraint(op.f("ck_deployments_environment_valid"), "deployments", type_="check")
    op.create_check_constraint(
        op.f("ck_deployments_environment_valid"), "deployments", "environment IN ('test')"
    )
