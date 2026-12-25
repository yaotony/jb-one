"""使用者／部門／角色管理測試的共用輔助函式（直接用 SQL 準備資料，不透過被測 API）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import httpx
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models import Department, Organization, Permission, Role, RolePermission, User, UserRole
from tests.auth_helpers import access_token_of, bearer, login
from tests.conftest import AccountFixture, create_user


@dataclass(frozen=True)
class DepartmentFixture:
    id: uuid.UUID
    code: str
    name: str


@dataclass(frozen=True)
class Tree:
    """root ─ child ─ grandchild，另有一個與 root 無關的 other。"""

    root: DepartmentFixture
    child: DepartmentFixture
    grandchild: DepartmentFixture
    other: DepartmentFixture


async def create_department(
    database_url: str, *, parent_id: uuid.UUID | None = None, label: str = "d"
) -> DepartmentFixture:
    suffix = uuid.uuid4().hex[:10]
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            organization_id = await conn.scalar(
                select(Organization.id).order_by(Organization.created_at).limit(1)
            )
            department_id = await conn.scalar(
                insert(Department)
                .values(
                    organization_id=organization_id,
                    parent_id=parent_id,
                    code=f"{label}-{suffix}",
                    name=f"測試部門 {label} {suffix}",
                )
                .returning(Department.id)
            )
    finally:
        await engine.dispose()
    assert department_id is not None
    return DepartmentFixture(department_id, f"{label}-{suffix}", f"測試部門 {label} {suffix}")


async def create_tree(database_url: str) -> Tree:
    root = await create_department(database_url, label="root")
    child = await create_department(database_url, parent_id=root.id, label="child")
    grandchild = await create_department(database_url, parent_id=child.id, label="grand")
    other = await create_department(database_url, label="other")
    return Tree(root, child, grandchild, other)


async def create_account(
    database_url: str,
    department: DepartmentFixture | None,
    *roles: str,
    password_login_enabled: bool = True,
    status: str = "active",
) -> AccountFixture:
    """建立使用者並放進指定部門（None 代表預設部門）。"""
    account = await create_user(
        database_url,
        roles=roles,
        password_login_enabled=password_login_enabled,
        status=status,
    )
    if department is not None:
        engine = create_async_engine(database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    update(User).where(User.id == account.id).values(department_id=department.id)
                )
        finally:
            await engine.dispose()
    return account


async def bind_sso(database_url: str, user_id: uuid.UUID, subject: str | None = None) -> str:
    value = subject or f"tenant:{uuid.uuid4()}"
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(User).where(User.id == user_id).values(external_subject=value)
            )
    finally:
        await engine.dispose()
    return value


async def create_custom_role(
    database_url: str, *, permissions: tuple[str, ...] = (), assign_to: uuid.UUID | None = None
) -> tuple[uuid.UUID, str]:
    suffix = uuid.uuid4().hex[:10]
    code = f"custom_{suffix}"
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            role_id = await conn.scalar(
                insert(Role).values(code=code, name=f"自訂角色 {suffix}").returning(Role.id)
            )
            for permission in permissions:
                permission_id = await conn.scalar(
                    select(Permission.id).where(Permission.code == permission)
                )
                await conn.execute(
                    insert(RolePermission).values(role_id=role_id, permission_id=permission_id)
                )
            if assign_to is not None:
                await conn.execute(insert(UserRole).values(user_id=assign_to, role_id=role_id))
    finally:
        await engine.dispose()
    assert role_id is not None
    return role_id, code


async def fetch_user(database_url: str, user_id: uuid.UUID) -> User:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            user = await session.get(User, user_id)
            assert user is not None
            return user
    finally:
        await engine.dispose()


async def count_users_with_employee_nos(database_url: str, employee_nos: list[str]) -> int:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.scalars(select(User.id).where(User.employee_no.in_(employee_nos)))
            return len(rows.all())
    finally:
        await engine.dispose()


async def token_for(client: httpx.AsyncClient, account: AccountFixture) -> dict[str, str]:
    response = await login(client, account)
    assert response.status_code == 200, response.text
    return bearer(access_token_of(response))
