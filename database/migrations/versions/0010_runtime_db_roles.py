"""Metadata Runtime 用的資料庫角色 `runtime`、`runtime_admin`（P3-b #81）。

- `runtime`：LOGIN、NOINHERIT。只能讀 `applications`、`app_versions`、`app_role_assignments`、
  `departments`、`user_roles`、`roles`，與 `users` 的非敏感欄位（不含 password_hash、
  external_subject、auth_provider、password_login_enabled、last_login_at）。
  碰不到 `app_repositories`（加密的 Agent token）、`audit_logs`、`llm_calls` 與其他平台表。
  之後（#82）各應用的 NOLOGIN 角色 GRANT 給 `runtime` 時，因為 NOINHERIT，
  只能靠 `SET ROLE` 取得，不會自動繼承全部應用的權限。
- `runtime_admin`：LOGIN、CREATEROLE、NOINHERIT；只有 `CREATE ON DATABASE`（之後建
  `app_<code>_test` schema 與應用角色），沒有任何資料表權限。
- 兩個角色都**不 GRANT 給任何人**（包含 api、worker 使用的平台擁有者帳號）。
- 密碼：由環境變數 `RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD` 經
  `app.core.config.load_runtime_role_settings()` 取得（英數與 `-_`，8～128 字元；
  staging／production 必填且至少 16 字元）。有給才 `ALTER ROLE ... PASSWORD`，沒給就保留既有密碼；
  migration 不會印出或記錄密碼。改密碼後重跑 `make migrate` 即可（每個步驟都冪等）。
- 角色屬於整個 PostgreSQL cluster，同一個 cluster 的多個資料庫共用；所以建立、
  設定屬性、GRANT 都冪等。
- 降級：收回上述權限；若其他資料庫仍有該角色的權限，DROP ROLE 會失敗，
  這時只發出 NOTICE 並保留角色。
- 這個 migration 不動 ORM 模型，`alembic check` 仍應是「No new upgrade operations detected」。
  若其他 PR 的 migration 先合併，改 down_revision 並重跑 alembic check。

Revision ID: 0010
Revises: 0016
Create Date: 2026-12-25 18:00:00.000000+00:00
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.config import load_runtime_role_settings

revision: str = "0010"
# 0011～0016 先合併進 main，所以接在 0016 之後（編號 0010 沿用先前的保留號）
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_log = logging.getLogger("alembic.runtime.migration")

_USERS_COLUMNS = "id, employee_no, username, email, department_id, status, created_at, updated_at"
_READ_TABLES = "applications, app_versions, app_role_assignments, departments, user_roles, roles"


def _create_roles() -> None:
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'runtime') THEN
                    CREATE ROLE runtime LOGIN;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'runtime_admin') THEN
                    CREATE ROLE runtime_admin LOGIN;
                END IF;
            END
            $$
            """
        )
    )


def _set_attributes() -> None:
    op.execute(
        sa.text(
            "ALTER ROLE runtime WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "NOREPLICATION NOBYPASSRLS NOINHERIT"
        )
    )
    op.execute(
        sa.text(
            "ALTER ROLE runtime_admin WITH LOGIN NOSUPERUSER NOCREATEDB CREATEROLE "
            "NOREPLICATION NOBYPASSRLS NOINHERIT"
        )
    )


def _set_passwords() -> None:
    settings = load_runtime_role_settings()
    for role, secret in (
        ("runtime", settings.runtime_db_password),
        ("runtime_admin", settings.runtime_admin_db_password),
    ):
        if secret is None:
            _log.warning("沒有設定 %s 角色的密碼：沒有密碼的角色無法用密碼登入", role)
            continue
        # 密碼已由設定驗證限制為 [A-Za-z0-9_-]{8,128}，放進字串字面值是安全的；ALTER ROLE 的密碼
        # 不能用綁定參數，role 是上面的字面值。nosemgrep：規則 py-sql-string-formatting
        op.execute(
            sa.text(f"ALTER ROLE {role} PASSWORD '{secret.get_secret_value()}'")  # nosemgrep
        )


def _grant() -> None:
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                EXECUTE format('GRANT CONNECT ON DATABASE %I TO runtime, runtime_admin',
                               current_database());
                EXECUTE format('GRANT CREATE ON DATABASE %I TO runtime_admin', current_database());
            END
            $$
            """
        )
    )
    op.execute(sa.text("GRANT USAGE ON SCHEMA public TO runtime"))
    # nosemgrep（以下兩行）：只插入模組常數的表名與欄位清單，沒有外部輸入
    op.execute(sa.text(f"GRANT SELECT ON TABLE {_READ_TABLES} TO runtime"))  # nosemgrep
    # users 只開放非敏感欄位（欄位層級權限）
    op.execute(sa.text(f"GRANT SELECT ({_USERS_COLUMNS}) ON TABLE users TO runtime"))  # nosemgrep


def upgrade() -> None:
    _create_roles()
    _set_attributes()
    _set_passwords()
    _grant()


def downgrade() -> None:
    # 角色存在才收回權限（可能已被別的資料庫的降級刪除）
    op.execute(
        # nosemgrep：只插入模組常數或字面值 role 名稱，沒有外部輸入
        sa.text(  # nosemgrep
            f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'runtime') THEN
                    REVOKE ALL ON TABLE {_READ_TABLES}, users FROM runtime;
                    REVOKE SELECT ({_USERS_COLUMNS}) ON TABLE users FROM runtime;
                    REVOKE USAGE ON SCHEMA public FROM runtime;
                END IF;
            END
            $$
            """  # noqa: S608
        )
    )
    for role in ("runtime", "runtime_admin"):
        op.execute(
            # nosemgrep：role 是迴圈裡的字面值，沒有外部輸入
            sa.text(  # nosemgrep
                f"""
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
                        EXECUTE format('REVOKE ALL ON DATABASE %I FROM {role}', current_database());
                        REASSIGN OWNED BY {role} TO CURRENT_USER;
                        DROP OWNED BY {role};
                    END IF;
                END
                $$
                """  # noqa: S608
            )
        )
    for role in ("runtime", "runtime_admin"):
        op.execute(
            # nosemgrep：role 是迴圈裡的字面值，沒有外部輸入
            sa.text(  # nosemgrep
                f"""
                DO $$
                BEGIN
                    DROP ROLE IF EXISTS {role};
                EXCEPTION WHEN dependent_objects_still_exist THEN
                    RAISE NOTICE '其他資料庫仍有角色 {role} 的權限，保留角色';
                END
                $$
                """
            )
        )
