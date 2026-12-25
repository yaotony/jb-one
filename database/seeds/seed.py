"""平台基礎資料 seed（冪等，可重複執行）。

建立內容：
- 1 個 organization（ADR-0009：平台只服務一家公司）
- 1 個預設部門
- 7 個角色（規格書 2.1）
- 基本權限碼，並把全部權限指派給 System Admin
不建立任何使用者（登入功能在 Phase 1）。

執行：DATABASE_URL=postgresql+asyncpg://... python database/seeds/seed.py
（需要 apps/api 的 Python 環境；見 Makefile 的 seed／seed-local）
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.core.config import ConfigurationError, load_database_settings
from app.models import Department, Organization, Permission, Role, RolePermission

ORGANIZATION_CODE = "jb"
ORGANIZATION_NAME = "傑報"
DEFAULT_DEPARTMENT_CODE = "default"
DEFAULT_DEPARTMENT_NAME = "預設部門"


@dataclass(frozen=True)
class RoleSeed:
    code: str
    name: str


ROLES: tuple[RoleSeed, ...] = (
    RoleSeed("system_admin", "System Admin"),
    RoleSeed("it_admin", "IT Admin"),
    RoleSeed("department_admin", "Department Admin"),
    RoleSeed("project_owner", "Project Owner"),
    RoleSeed("developer", "Developer"),
    RoleSeed("general_user", "General User"),
    RoleSeed("auditor", "Auditor"),
)

# 權限碼格式：<資源>.<動作>。各角色的完整對應在 Phase 1 做 RBAC 時再定，
# Phase 0 只把全部權限給 System Admin（平台最高管理者）。
PERMISSIONS: dict[str, str] = {
    "users.read": "檢視使用者",
    "users.manage": "建立、修改、停用使用者",
    "departments.read": "檢視部門",
    "departments.manage": "建立、修改部門",
    "roles.read": "檢視角色與權限",
    "roles.manage": "管理角色與權限指派",
    "projects.read": "檢視專案",
    "projects.create": "建立專案",
    "projects.manage": "修改、封存專案",
    "audit_logs.read": "檢視稽核紀錄",
    "settings.manage": "管理平台設定",
    "system.health.read": "檢視系統健康狀態",
}

SUPERUSER_ROLE_CODE = "system_admin"


async def _seed_organization(conn: AsyncConnection) -> uuid.UUID:
    # ADR-0009：只允許一筆 organization。已經有任何一筆就沿用，不另外建立。
    existing = await conn.scalar(select(Organization.id).order_by(Organization.created_at).limit(1))
    if existing is not None:
        return existing
    stmt = (
        insert(Organization)
        .values(code=ORGANIZATION_CODE, name=ORGANIZATION_NAME)
        .on_conflict_do_nothing(index_elements=[Organization.code])
    )
    await conn.execute(stmt)
    created = await conn.scalar(
        select(Organization.id).where(Organization.code == ORGANIZATION_CODE)
    )
    if created is None:
        raise RuntimeError("seed 失敗：無法建立 organization")
    return created


async def _seed_department(conn: AsyncConnection, organization_id: uuid.UUID) -> None:
    stmt = (
        insert(Department)
        .values(
            organization_id=organization_id,
            code=DEFAULT_DEPARTMENT_CODE,
            name=DEFAULT_DEPARTMENT_NAME,
        )
        .on_conflict_do_nothing(index_elements=[Department.organization_id, Department.code])
    )
    await conn.execute(stmt)


async def _seed_roles(conn: AsyncConnection) -> None:
    stmt = insert(Role).values([{"code": r.code, "name": r.name} for r in ROLES])
    stmt = stmt.on_conflict_do_update(
        index_elements=[Role.code],
        set_={"name": stmt.excluded.name, "updated_at": func.now()},
        where=Role.name.is_distinct_from(stmt.excluded.name),
    )
    await conn.execute(stmt)


async def _seed_permissions(conn: AsyncConnection) -> None:
    stmt = insert(Permission).values(
        [{"code": code, "description": desc} for code, desc in PERMISSIONS.items()]
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Permission.code],
        set_={"description": stmt.excluded.description, "updated_at": func.now()},
        where=Permission.description.is_distinct_from(stmt.excluded.description),
    )
    await conn.execute(stmt)


async def _seed_superuser_permissions(conn: AsyncConnection) -> None:
    role_id = await conn.scalar(select(Role.id).where(Role.code == SUPERUSER_ROLE_CODE))
    permission_ids = (
        await conn.scalars(select(Permission.id).where(Permission.code.in_(PERMISSIONS)))
    ).all()
    if role_id is None or not permission_ids:
        raise RuntimeError("seed 失敗：找不到 System Admin 角色或權限碼")
    stmt = (
        insert(RolePermission)
        .values([{"role_id": role_id, "permission_id": pid} for pid in permission_ids])
        .on_conflict_do_nothing(
            index_elements=[RolePermission.role_id, RolePermission.permission_id]
        )
    )
    await conn.execute(stmt)


async def seed(database_url: str) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            organization_id = await _seed_organization(conn)
            await _seed_department(conn, organization_id)
            await _seed_roles(conn)
            await _seed_permissions(conn)
            await _seed_superuser_permissions(conn)
    finally:
        await engine.dispose()


def main() -> int:
    try:
        settings = load_database_settings()
    except ConfigurationError as exc:
        print(f"seed 無法執行：{exc}", file=sys.stderr)
        return 2
    asyncio.run(seed(settings.database_url))
    print(
        f"seed 完成：organization 1、部門 1、角色 {len(ROLES)}、權限碼 {len(PERMISSIONS)}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
