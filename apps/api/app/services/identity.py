"""查詢使用者的角色與權限碼。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Permission, Role, RolePermission, UserRole


async def load_role_codes(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    rows = await session.scalars(
        select(Role.code)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user_id)
        .order_by(Role.code)
    )
    return list(rows.all())


async def load_roles(session: AsyncSession, user_id: uuid.UUID) -> list[tuple[str, str]]:
    rows = await session.execute(
        select(Role.code, Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user_id)
        .order_by(Role.code)
    )
    return [(code, name) for code, name in rows.all()]


async def load_permission_codes(session: AsyncSession, user_id: uuid.UUID) -> frozenset[str]:
    rows = await session.scalars(
        select(Permission.code)
        .join(RolePermission, RolePermission.permission_id == Permission.id)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == user_id)
        .distinct()
    )
    return frozenset(rows.all())


async def role_permission_map(
    session: AsyncSession, role_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, frozenset[str]]:
    """角色 id → 權限碼集合（沒有權限的角色也會有空集合）。"""
    result: dict[uuid.UUID, set[str]] = {role_id: set() for role_id in role_ids}
    if not role_ids:
        return {}
    rows = (
        await session.execute(
            select(RolePermission.role_id, Permission.code)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .where(RolePermission.role_id.in_(role_ids))
        )
    ).all()
    for role_id, code in rows:
        result[role_id].add(code)
    return {role_id: frozenset(codes) for role_id, codes in result.items()}
