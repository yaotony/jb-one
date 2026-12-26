"""應用角色解析：使用者在某個應用有哪些 DSL 宣告的角色。

一定在 `SET ROLE` 之前，用 `runtime` 角色查（runtime 只有平台身分資料的唯讀權限；
`users` 只有欄位層級權限，所以不可 `SELECT *`）。

角色來源：
1. 指派（`app_role_assignments`）：本人、本人部門、上層部門且含下層、本人的平台角色；
   只算 DSL 有宣告的角色。
2. DSL 宣告 `default: true` 的角色：所有啟用中的使用者都有。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import ARRAY, String, bindparam, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_dsl import ApplicationDsl


@dataclass(frozen=True)
class RoleRef:
    code: str
    name: str


@dataclass(frozen=True)
class DepartmentRef:
    id: uuid.UUID
    name: str


_USER_SQL = text("SELECT id, department_id, status FROM users WHERE id = :uid")

_PLATFORM_ROLES_SQL = text(
    "SELECT r.code FROM user_roles ur JOIN roles r ON r.id = ur.role_id WHERE ur.user_id = :uid"
)

_ANCESTORS_SQL = text(
    """
    WITH RECURSIVE chain (id, parent_id) AS (
        SELECT id, parent_id FROM departments WHERE id = :dept
        UNION
        SELECT d.id, d.parent_id FROM departments d JOIN chain c ON d.id = c.parent_id
    )
    SELECT id FROM chain WHERE id <> :dept
    """
)

_ASSIGNED_SQL = text(
    """
    SELECT DISTINCT role_code FROM app_role_assignments
    WHERE application_id = :app
      AND (
        user_id = :uid
        OR department_id = :dept
        OR (department_id = ANY(:ancestors) AND include_descendants)
        OR platform_role_code = ANY(:platform_roles)
      )
    """
).bindparams(
    bindparam("ancestors", type_=ARRAY(UUID(as_uuid=True))),
    bindparam("platform_roles", type_=ARRAY(String())),
)


async def resolve_app_roles(
    conn: AsyncConnection,
    *,
    application_id: uuid.UUID,
    user_id: uuid.UUID,
    dsl: ApplicationDsl,
) -> list[RoleRef] | None:
    """回傳使用者在這個應用的角色（依 DSL `roles` 順序、去重）。

    使用者不存在或不是 active 回 None；沒有任何角色回空清單。
    """
    user = (await conn.execute(_USER_SQL, {"uid": user_id})).first()
    if user is None or user.status != "active":
        return None
    department_id: uuid.UUID = user.department_id

    platform_roles = [
        str(code) for code in (await conn.scalars(_PLATFORM_ROLES_SQL, {"uid": user_id})).all()
    ]
    ancestors = list((await conn.scalars(_ANCESTORS_SQL, {"dept": department_id})).all())
    assigned = set(
        (
            await conn.scalars(
                _ASSIGNED_SQL,
                {
                    "app": application_id,
                    "uid": user_id,
                    "dept": department_id,
                    "ancestors": ancestors,
                    "platform_roles": platform_roles,
                },
            )
        ).all()
    )
    return [
        RoleRef(code=role.code, name=role.name)
        for role in dsl.roles
        if role.default or role.code in assigned
    ]
