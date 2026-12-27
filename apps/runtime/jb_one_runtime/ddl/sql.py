"""DDL 字串產生。

所有識別字（schema、表、欄位、索引、角色）先用 regex 驗證，再加雙引號（實體或欄位代碼可能是
`order`、`user` 等保留字）。這裡產生的字串都不含使用者輸入的值，只含通過驗證的識別字與固定型別。

索引命名：一般 `ix_{實體前 24 字}_{sha1 前 10 碼}`、欄位 `unique: true` 用 `ux_`、系統索引用 `sx_`；
sha1 的輸入是 `實體|欄位(逗號)|unique`，同一個定義永遠產生同一個名稱。唯一索引一律加
`WHERE deleted_at IS NULL`（軟刪除的資料不佔用唯一值）。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence

from jb_one_runtime.ddl.types import PhysicalColumn

_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def quote(identifier: str) -> str:
    """驗證後加雙引號；不合法的識別字丟 ValueError。"""
    if not _IDENT_RE.fullmatch(identifier):
        raise ValueError("識別字格式不合法")
    return f'"{identifier}"'


def qualified(schema: str, name: str) -> str:
    return f"{quote(schema)}.{quote(name)}"


def index_name(entity: str, fields: Sequence[str], unique: bool, *, prefix: str = "ix") -> str:
    digest = hashlib.sha1(
        f"{entity}|{','.join(fields)}|{unique}".encode(), usedforsecurity=False
    ).hexdigest()[:10]
    return f"{prefix}_{entity[:24]}_{digest}"


def create_index_sql(
    schema: str, name: str, entity: str, fields: Sequence[str], *, unique: bool
) -> str:
    columns = ", ".join(quote(field) for field in fields)
    head = "CREATE UNIQUE INDEX" if unique else "CREATE INDEX"
    where = ' WHERE "deleted_at" IS NULL' if unique else ""
    return f"{head} {quote(name)} ON {qualified(schema, entity)} ({columns}){where}"


def drop_index_sql(schema: str, name: str) -> str:
    return f"DROP INDEX IF EXISTS {qualified(schema, name)}"


def add_column_sql(schema: str, entity: str, field: str, column: PhysicalColumn) -> str:
    return f"ALTER TABLE {qualified(schema, entity)} ADD COLUMN {quote(field)} {column.sql} NULL"


def widen_column_sql(schema: str, entity: str, field: str, column: PhysicalColumn) -> str:
    return f"ALTER TABLE {qualified(schema, entity)} ALTER COLUMN {quote(field)} TYPE {column.sql}"


def recreate_column_sql(schema: str, entity: str, field: str, column: PhysicalColumn) -> str:
    return (
        f"ALTER TABLE {qualified(schema, entity)} ALTER COLUMN {quote(field)} "
        f"TYPE {column.sql} USING NULL::{column.sql}"
    )


def _create_role_if_missing(role: str) -> str:
    quoted = quote(role)
    return (
        "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = "  # noqa: S608 - 角色名已驗證
        f"'{role}') THEN CREATE ROLE {quoted} NOLOGIN NOINHERIT; END IF; END $$"
    )


def create_role_script(role: str) -> str:
    """測試環境：建立應用角色（NOLOGIN、NOINHERIT），讓 runtime_admin 與 runtime 能 `SET ROLE`。

    測試環境的角色同時是 schema 與表的擁有者和請求角色（ADR-0016）。`runtime_admin` 自己建的角色
    在 PG16+ 會自動有 ADMIN OPTION；先授權給自己 SET 才能 `CREATE SCHEMA ... AUTHORIZATION`。
    """
    quoted = quote(role)
    return (
        f"{_create_role_if_missing(role)};\n"
        f"GRANT {quoted} TO runtime_admin WITH SET TRUE, INHERIT FALSE;\n"
        f"GRANT {quoted} TO runtime WITH SET TRUE, INHERIT FALSE"
    )


def create_owner_role_script(role: str) -> str:
    """正式環境的擁有者角色 `app_<code>_owner`（ADR-0020）：只給 runtime_admin `SET ROLE`（部署時
    做 DDL），**不** GRANT 給 runtime，所以處理請求的連線永遠拿不到 DDL 權限。"""
    return (
        f"{_create_role_if_missing(role)};\n"
        f"GRANT {quote(role)} TO runtime_admin WITH SET TRUE, INHERIT FALSE"
    )


def create_request_role_script(role: str) -> str:
    """正式環境的請求角色 `app_<code>`：只 GRANT 給 runtime（`SET LOCAL ROLE` 處理請求）。

    權限只有 schema USAGE 與表、sequence 的 DML（`grant_request_privileges_sql`）；runtime_admin
    建立它時自動有 ADMIN OPTION（才能 GRANT 給 runtime），但沒有 SET。
    """
    return (
        f"{_create_role_if_missing(role)};\n"
        f"GRANT {quote(role)} TO runtime WITH SET TRUE, INHERIT FALSE"
    )


def grant_request_privileges_sql(schema: str, owner: str, request: str) -> str:
    """以擁有者身分執行：請求角色的 schema USAGE，以及擁有者之後建的表與 sequence 自動授權 DML。"""
    target = f"IN SCHEMA {quote(schema)}"
    return (
        f"GRANT USAGE ON SCHEMA {quote(schema)} TO {quote(request)};\n"
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {quote(owner)} {target} "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {quote(request)};\n"
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {quote(owner)} {target} "
        f"GRANT USAGE, SELECT ON SEQUENCES TO {quote(request)}"
    )


def revoke_schema_meta_writes_sql(schema: str, request: str) -> str:
    """`schema_meta`（部署紀錄）只給請求角色讀：收回預設權限給的寫入。"""
    return (
        f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON {qualified(schema, 'schema_meta')} "
        f"FROM {quote(request)}"
    )


def truncate_sql(schema: str, tables: Sequence[str]) -> str:
    """清空多張表（識別字經 `qualified` 驗證並加引號）。"""
    targets = ", ".join(qualified(schema, table) for table in tables)
    return f"TRUNCATE {targets} RESTART IDENTITY CASCADE"


def create_schema_sql(schema: str, role: str) -> str:
    return f"CREATE SCHEMA IF NOT EXISTS {quote(schema)} AUTHORIZATION {quote(role)}"


_SYSTEM_COLUMNS = (
    '"id" uuid PRIMARY KEY DEFAULT gen_random_uuid()',
    '"created_by" uuid NOT NULL',
    '"created_department_id" uuid NULL',
    '"created_at" timestamptz NOT NULL DEFAULT now()',
    '"updated_at" timestamptz NOT NULL DEFAULT now()',
    '"deleted_at" timestamptz NULL',
    '"state" varchar(48) NULL',
)


def system_index_names(entity: str) -> list[tuple[str, str]]:
    """系統索引（名稱, 欄位）：`(created_by)`、`(state)`。"""
    return [
        (index_name(entity, [field], False, prefix="sx"), field)
        for field in ("created_by", "state")
    ]


def create_table_script(
    schema: str,
    entity: str,
    columns: Mapping[str, PhysicalColumn],
    indexes: Sequence[tuple[str, Sequence[str], bool]],
) -> str:
    """建立實體表（系統欄位＋自訂欄位，自訂欄位全部可空）與全部索引；多個陳述句以 `;` 分隔。

    `indexes` 是 `(名稱, 欄位, 是否唯一)`，系統索引由這裡自動加入。
    """
    column_lines = [*_SYSTEM_COLUMNS] + [
        f"{quote(code)} {column.sql} NULL" for code, column in columns.items()
    ]
    statements = [
        f"CREATE TABLE {qualified(schema, entity)} (\n  " + ",\n  ".join(column_lines) + "\n)"
    ]
    for name, field in system_index_names(entity):
        statements.append(create_index_sql(schema, name, entity, [field], unique=False))
    for name, fields, unique in indexes:
        statements.append(create_index_sql(schema, name, entity, fields, unique=unique))
    return ";\n".join(statements)
