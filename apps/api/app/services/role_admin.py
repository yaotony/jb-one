"""角色與權限管理。

- 內建角色（`app/core/permissions.py` 的七個）唯讀：不能改名、改權限、刪除。
  內建與否由角色代碼是否在 `ROLES_BY_CODE` 判斷，不另外加欄位。
- 自訂角色可新增、改名、設定權限、刪除（沒有使用者指派才能刪）。
- 設定權限時，操作者只能授予自己也擁有的權限碼，避免用自訂角色提權。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.errors import AppError
from app.core.permissions import ROLES_BY_CODE
from app.models import Permission, Role, RolePermission, UserRole
from app.schemas.common import ErrorCode
from app.schemas.roles import PermissionItem, RoleCreate, RoleItem, RoleUpdate
from app.services.audit import AuditRecorder
from app.services.identity import role_permission_map

ROLE_RESOURCE = "role"
ROLE_CREATED = "role.created"
ROLE_UPDATED = "role.updated"
ROLE_DELETED = "role.deleted"
ROLE_PERMISSIONS_CHANGED = "role.permissions_changed"


def _conflict(message: str, details: list[Any] | None = None) -> AppError:
    return AppError(409, ErrorCode.CONFLICT, message, details=details)


def is_builtin(code: str) -> bool:
    return code in ROLES_BY_CODE


class RoleAdminService:
    def __init__(self, session: AsyncSession, audit: AuditRecorder, current: CurrentUser) -> None:
        self._session = session
        self._audit = audit
        self._current = current

    async def list_permissions(self) -> list[PermissionItem]:
        rows = (await self._session.scalars(select(Permission).order_by(Permission.code))).all()
        return [PermissionItem(code=row.code, description=row.description) for row in rows]

    async def list_roles(self) -> list[RoleItem]:
        roles = list((await self._session.scalars(select(Role).order_by(Role.code))).all())
        return await self._to_items(roles)

    async def create_role(self, payload: RoleCreate) -> RoleItem:
        await self._ensure_free(code=payload.code, name=payload.name.strip())
        permissions = await self._resolve_permissions(payload.permission_codes)
        role = Role(code=payload.code, name=payload.name.strip())
        self._session.add(role)
        try:
            await self._session.flush()
            for permission in permissions:
                self._session.add(RolePermission(role_id=role.id, permission_id=permission.id))
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            raise _conflict("角色代碼或名稱已被使用") from None
        await self._audit.record(
            ROLE_CREATED,
            ROLE_RESOURCE,
            role.id,
            {
                "code": role.code,
                "name": role.name,
                "permissions": sorted(p.code for p in permissions),
            },
        )
        return (await self._to_items([role]))[0]

    async def update_role(self, role_id: uuid.UUID, payload: RoleUpdate) -> RoleItem:
        role = await self._get_custom(role_id)
        name = payload.name.strip()
        if name != role.name:
            await self._ensure_free(name=name, exclude_id=role.id)
            previous = role.name
            role.name = name
            try:
                await self._session.commit()
            except IntegrityError:
                await self._session.rollback()
                raise _conflict("角色名稱已被使用") from None
            await self._audit.record(
                ROLE_UPDATED,
                ROLE_RESOURCE,
                role.id,
                {"changes": {"name": {"from": previous, "to": name}}},
            )
        return (await self._to_items([role]))[0]

    async def delete_role(self, role_id: uuid.UUID) -> None:
        role = await self._get_custom(role_id)
        assigned = await self._session.scalar(
            select(func.count()).select_from(UserRole).where(UserRole.role_id == role.id)
        )
        if assigned:
            raise _conflict(f"還有 {assigned} 位使用者被指派這個角色，請先移除指派")
        snapshot = {"code": role.code, "name": role.name}
        await self._session.execute(delete(Role).where(Role.id == role.id))
        await self._session.commit()
        await self._audit.record(ROLE_DELETED, ROLE_RESOURCE, role.id, snapshot)

    async def set_permissions(self, role_id: uuid.UUID, codes: Sequence[str]) -> RoleItem:
        role = await self._get_custom(role_id)
        wanted = await self._resolve_permissions(codes)
        before = (await role_permission_map(self._session, [role.id]))[role.id]
        after = frozenset(p.code for p in wanted)
        await self._session.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
        for permission in wanted:
            self._session.add(RolePermission(role_id=role.id, permission_id=permission.id))
        await self._session.commit()
        if before != after:
            await self._audit.record(
                ROLE_PERMISSIONS_CHANGED,
                ROLE_RESOURCE,
                role.id,
                {
                    "code": role.code,
                    "added": sorted(after - before),
                    "removed": sorted(before - after),
                },
            )
        return (await self._to_items([role]))[0]

    # ---- 內部輔助 ----

    async def _get_custom(self, role_id: uuid.UUID) -> Role:
        role = await self._session.get(Role, role_id)
        if role is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到請求的資源")
        if is_builtin(role.code):
            raise _conflict("內建角色唯讀，不能修改或刪除")
        return role

    async def _ensure_free(
        self,
        *,
        code: str | None = None,
        name: str | None = None,
        exclude_id: uuid.UUID | None = None,
    ) -> None:
        details: list[dict[str, str]] = []
        for field, column, value in (("code", Role.code, code), ("name", Role.name, name)):
            if value is None:
                continue
            stmt = select(Role.id).where(func.lower(column) == value.lower())
            if exclude_id is not None:
                stmt = stmt.where(Role.id != exclude_id)
            if await self._session.scalar(stmt.limit(1)) is not None:
                details.append({"field": field, "message": "已被使用"})
        if details:
            raise _conflict("角色代碼或名稱已被使用", details)

    async def _resolve_permissions(self, codes: Sequence[str]) -> list[Permission]:
        unique = sorted(set(codes))
        if not unique:
            return []
        rows = list(
            (
                await self._session.scalars(select(Permission).where(Permission.code.in_(unique)))
            ).all()
        )
        found = {p.code for p in rows}
        unknown = [c for c in unique if c not in found]
        if unknown:
            raise AppError(
                422,
                ErrorCode.VALIDATION_ERROR,
                f"找不到權限碼：{', '.join(unknown)}",
                details=[{"field": "permission_codes", "message": f"找不到 {c}"} for c in unknown],
            )
        beyond = [c for c in unique if c not in self._current.permissions]
        if beyond:
            raise AppError(403, ErrorCode.FORBIDDEN, f"不能授予自己沒有的權限：{', '.join(beyond)}")
        return rows

    async def _to_items(self, roles: Sequence[Role]) -> list[RoleItem]:
        ids = [r.id for r in roles]
        permissions = await role_permission_map(self._session, ids)
        counts: dict[uuid.UUID, int] = {}
        if ids:
            rows = (
                await self._session.execute(
                    select(UserRole.role_id, func.count())
                    .where(UserRole.role_id.in_(ids))
                    .group_by(UserRole.role_id)
                )
            ).all()
            counts = {role_id: int(count) for role_id, count in rows}
        return [
            RoleItem(
                id=role.id,
                code=role.code,
                name=role.name,
                builtin=is_builtin(role.code),
                permissions=sorted(permissions.get(role.id, frozenset())),
                user_count=counts.get(role.id, 0),
            )
            for role in roles
        ]
