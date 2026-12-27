"""平台表（users、departments、app_role_assignments）的查詢：名錄、批次名稱、部門樹、使用者資料、
核准人解析需要的角色成員與部門主管。

應用角色讀不到平台表（runtime 是 NOINHERIT），所以這裡的函式一律用 `runtime_engine.connect()`
開的連線（不在 `app_role_connection` 之內）呼叫。`users` 只有欄位層級權限，只可以 SELECT
`id, employee_no, username, email, department_id, status, created_at, updated_at`，不可 `SELECT *`。

請求處理一律經 `jb_one_runtime.identities` 的介面呼叫這些函式（平台資料實作）；QA 模式改用身分
夾具實作（P5-b1 #75），不讀這些表。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy import ARRAY, String, bindparam, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_runtime.identity import DepartmentRef

_UUID = postgresql.UUID(as_uuid=True)

USERS = sa.table(
    "users",
    sa.column("id", _UUID),
    sa.column("employee_no", sa.String),
    sa.column("username", sa.String),
    sa.column("department_id", _UUID),
    sa.column("status", sa.String),
)
DEPARTMENTS = sa.table(
    "departments",
    sa.column("id", _UUID),
    sa.column("parent_id", _UUID),
    sa.column("name", sa.String),
    sa.column("code", sa.String),
)

DEFAULT_USER_LIMIT = 20
MAX_USER_LIMIT = 50


def escape_like(value: str) -> str:
    """跳脫 LIKE 的萬用字元（搭配 `ESCAPE '\\'`）。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class UserProfile:
    username: str
    department_id: uuid.UUID
    department: DepartmentRef | None


async def user_profile(conn: AsyncConnection, user_id: uuid.UUID) -> UserProfile | None:
    """使用者的 username、部門 id 與部門名稱；使用者不存在回 None。"""
    stmt = (
        sa.select(USERS.c.username, USERS.c.department_id, DEPARTMENTS.c.name)
        .select_from(USERS.outerjoin(DEPARTMENTS, DEPARTMENTS.c.id == USERS.c.department_id))
        .where(USERS.c.id == user_id)
    )
    row = (await conn.execute(stmt)).first()
    if row is None:
        return None
    department = (
        DepartmentRef(id=row.department_id, name=row.name) if row.name is not None else None
    )
    return UserProfile(row.username, row.department_id, department)


async def user_names(conn: AsyncConnection, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
    """批次查使用者名稱（username）；包含停用的使用者（歷史資料仍要顯示名字）。"""
    if not ids:
        return {}
    stmt = sa.select(USERS.c.id, USERS.c.username).where(USERS.c.id.in_(set(ids)))
    return {row.id: row.username for row in await conn.execute(stmt)}


@dataclass(frozen=True)
class UserBrief:
    name: str
    active: bool


async def user_briefs(
    conn: AsyncConnection, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, UserBrief]:
    """批次查使用者名稱與是否啟用（簽核鏈要標示已停用的核准人）。"""
    if not ids:
        return {}
    stmt = sa.select(USERS.c.id, USERS.c.username, USERS.c.status).where(USERS.c.id.in_(set(ids)))
    return {
        row.id: UserBrief(row.username, row.status == "active") for row in await conn.execute(stmt)
    }


async def department_names(
    conn: AsyncConnection, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    stmt = sa.select(DEPARTMENTS.c.id, DEPARTMENTS.c.name).where(DEPARTMENTS.c.id.in_(set(ids)))
    return {row.id: row.name for row in await conn.execute(stmt)}


async def active_user_ids(conn: AsyncConnection, ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
    if not ids:
        return set()
    stmt = sa.select(USERS.c.id).where(USERS.c.id.in_(set(ids)), USERS.c.status == "active")
    return set((await conn.scalars(stmt)).all())


async def existing_department_ids(
    conn: AsyncConnection, ids: Collection[uuid.UUID]
) -> set[uuid.UUID]:
    if not ids:
        return set()
    stmt = sa.select(DEPARTMENTS.c.id).where(DEPARTMENTS.c.id.in_(set(ids)))
    return set((await conn.scalars(stmt)).all())


async def department_tree_ids(conn: AsyncConnection, dept_id: uuid.UUID) -> list[uuid.UUID]:
    """部門自己與所有下層部門的 id（遞迴 CTE；用 UNION 去重，資料有環也不會無窮迴圈）。"""
    tree = (
        sa.select(DEPARTMENTS.c.id).where(DEPARTMENTS.c.id == dept_id).cte("tree", recursive=True)
    )
    tree = tree.union(sa.select(DEPARTMENTS.c.id).where(DEPARTMENTS.c.parent_id == tree.c.id))
    ids = list((await conn.scalars(sa.select(tree.c.id))).all())
    return ids or [dept_id]


async def search_users(
    conn: AsyncConnection,
    *,
    q: str | None,
    department_id: uuid.UUID | None,
    limit: int,
) -> list[dict[str, Any]]:
    """名錄：只回啟用中的使用者，只含 id、name（username）、employee_no 與部門。"""
    stmt = (
        sa.select(
            USERS.c.id,
            USERS.c.username,
            USERS.c.employee_no,
            USERS.c.department_id,
            DEPARTMENTS.c.name.label("department_name"),
        )
        .select_from(USERS.join(DEPARTMENTS, DEPARTMENTS.c.id == USERS.c.department_id))
        .where(USERS.c.status == "active")
    )
    if q:
        pattern = "%" + escape_like(q) + "%"
        stmt = stmt.where(
            sa.or_(
                USERS.c.username.ilike(pattern, escape="\\"),
                USERS.c.employee_no.ilike(pattern, escape="\\"),
            )
        )
    if department_id is not None:
        stmt = stmt.where(USERS.c.department_id == department_id)
    stmt = stmt.order_by(USERS.c.username, USERS.c.id).limit(limit)
    return [
        {
            "id": str(row.id),
            "name": row.username,
            "employee_no": row.employee_no,
            "department": {"id": str(row.department_id), "name": row.department_name},
        }
        for row in await conn.execute(stmt)
    ]


async def list_departments(conn: AsyncConnection) -> list[dict[str, Any]]:
    """全部部門，深度優先排序（同層依名稱、代碼），附上階層深度。

    上層不在結果裡的部門視為頂層（深度 0）。
    """
    stmt = sa.select(
        DEPARTMENTS.c.id, DEPARTMENTS.c.parent_id, DEPARTMENTS.c.name, DEPARTMENTS.c.code
    )
    rows = (await conn.execute(stmt)).all()
    return order_departments(rows)


def order_departments(rows: Sequence[Any]) -> list[dict[str, Any]]:
    """部門列（要有 `id`、`parent_id`、`name`、`code` 屬性）→ 深度優先排序的名錄。

    平台資料與 QA 夾具共用。
    """
    known = {row.id for row in rows}
    children: dict[uuid.UUID | None, list[Any]] = {}
    for row in rows:
        key = row.parent_id if row.parent_id in known else None
        children.setdefault(key, []).append(row)
    for siblings in children.values():
        siblings.sort(key=lambda r: (r.name, r.code))

    ordered: list[dict[str, Any]] = []
    # 用明確的堆疊走訪（深度可能很大，不用遞迴）；已走過的節點不再展開（防資料有環）
    seen: set[uuid.UUID] = set()
    stack: list[tuple[Any, int]] = [(row, 0) for row in reversed(children.get(None, []))]
    while stack:
        row, depth = stack.pop()
        if row.id in seen:
            continue
        seen.add(row.id)
        ordered.append(
            {
                "id": str(row.id),
                "name": row.name,
                "parent_id": str(row.parent_id) if row.parent_id else None,
                "depth": depth,
            }
        )
        stack.extend((child, depth + 1) for child in reversed(children.get(row.id, [])))
    return ordered


# ---- 核准人解析（approvals.resolver 經 identities 介面使用）----

_ROLE_MEMBERS_SQL = text(
    """
    WITH RECURSIVE assign AS (
        SELECT user_id, department_id, include_descendants, platform_role_code
        FROM app_role_assignments
        WHERE application_id = :app AND role_code = :role
    ),
    tree (id) AS (
        SELECT department_id FROM assign WHERE department_id IS NOT NULL AND include_descendants
        UNION
        SELECT d.id FROM departments d JOIN tree t ON d.parent_id = t.id
    )
    SELECT u.id FROM users u
    WHERE u.status = 'active' AND (
        u.id IN (SELECT user_id FROM assign WHERE user_id IS NOT NULL)
        OR u.department_id IN (SELECT department_id FROM assign WHERE department_id IS NOT NULL)
        OR u.department_id IN (SELECT id FROM tree)
        OR EXISTS (
            SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id
            WHERE ur.user_id = u.id
              AND r.code IN (
                SELECT platform_role_code FROM assign WHERE platform_role_code IS NOT NULL
              )
        )
    )
    ORDER BY u.username, u.id
    LIMIT :limit
    """
)
_ALL_ACTIVE_SQL = text(
    "SELECT id FROM users WHERE status = 'active' ORDER BY username, id LIMIT :limit"
)
_DEPARTMENT_NODE_SQL = text("SELECT parent_id, manager_user_id FROM departments WHERE id = :id")
_EMPLOYEE_SQL = text(
    "SELECT id FROM users WHERE status = 'active' AND employee_no = :no"
).bindparams(bindparam("no", type_=String()))
_ACTIVE_ANY_SQL = text(
    "SELECT id FROM users WHERE status = 'active' AND id = ANY(:ids)"
).bindparams(bindparam("ids", type_=ARRAY(UUID(as_uuid=True))))


async def role_member_ids(
    conn: AsyncConnection, application_id: uuid.UUID, role: str, limit: int
) -> list[uuid.UUID]:
    """擁有這個應用角色（指派：本人、部門、上層部門含下層、平台角色）的啟用中使用者。"""
    rows = await conn.scalars(
        _ROLE_MEMBERS_SQL, {"app": application_id, "role": role, "limit": limit}
    )
    return list(rows.all())


async def all_active_user_ids(conn: AsyncConnection, limit: int) -> list[uuid.UUID]:
    """所有啟用中的使用者（`default` 角色的成員）。"""
    return list((await conn.scalars(_ALL_ACTIVE_SQL, {"limit": limit})).all())


@dataclass(frozen=True)
class DepartmentNode:
    parent_id: uuid.UUID | None
    manager_user_id: uuid.UUID | None


async def department_node(conn: AsyncConnection, department_id: uuid.UUID) -> DepartmentNode | None:
    row = (await conn.execute(_DEPARTMENT_NODE_SQL, {"id": department_id})).first()
    if row is None:
        return None
    return DepartmentNode(row.parent_id, row.manager_user_id)


async def is_active_user(conn: AsyncConnection, user_id: uuid.UUID) -> bool:
    rows = await conn.scalars(_ACTIVE_ANY_SQL, {"ids": [user_id]})
    return user_id in set(rows.all())


async def active_user_by_employee_no(conn: AsyncConnection, employee_no: str) -> uuid.UUID | None:
    found: uuid.UUID | None = (await conn.scalars(_EMPLOYEE_SQL, {"no": employee_no})).first()
    return found
