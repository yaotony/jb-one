"""部門管理（階層列表、建立、修改）。

- 只有一個 organization（ADR-0009），API 不帶 organization 參數。
- 範圍：System Admin／IT Admin／Auditor 看全部；其他人只看自己部門含下層。
  Department Admin 只能在自己的部門樹內新增、修改，不能建立頂層部門，也不能把部門移出樹外。
- 部門主管（`manager_user_id`）：必須是啟用中的使用者；範圍受限者只能指定自己範圍內的使用者。
- 修改上層部門時檢查不能形成迴圈（不能移到自己或自己的下層底下）。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import Department, Organization, User
from app.schemas.common import ErrorCode
from app.schemas.departments import DepartmentCreate, DepartmentItem, DepartmentUpdate
from app.schemas.project import UserRef
from app.services.audit import AuditRecorder
from app.services.department_tree import department_subtree_ids, order_departments
from app.services.scope import DepartmentScope

DEPARTMENT_RESOURCE = "department"
DEPARTMENT_CREATED = "department.created"
DEPARTMENT_UPDATED = "department.updated"


def _conflict(message: str, details: list[Any] | None = None) -> AppError:
    return AppError(409, ErrorCode.CONFLICT, message, details=details)


class DepartmentAdminService:
    def __init__(self, session: AsyncSession, audit: AuditRecorder, scope: DepartmentScope) -> None:
        self._session = session
        self._audit = audit
        self._scope = scope

    async def list_departments(self) -> list[DepartmentItem]:
        stmt = select(Department)
        if self._scope.department_ids is not None:
            stmt = stmt.where(Department.id.in_(self._scope.department_ids))
        departments = list((await self._session.scalars(stmt)).all())
        count_rows = await self._session.execute(
            select(User.department_id, func.count()).group_by(User.department_id)
        )
        user_counts = {department_id: int(count) for department_id, count in count_rows}
        manager_ids = {d.manager_user_id for d in departments if d.manager_user_id is not None}
        managers: dict[uuid.UUID, UserRef] = {}
        if manager_ids:
            rows = await self._session.scalars(select(User).where(User.id.in_(manager_ids)))
            managers = {
                u.id: UserRef(id=u.id, employee_no=u.employee_no, username=u.username) for u in rows
            }
        return [
            DepartmentItem(
                id=department.id,
                code=department.code,
                name=department.name,
                parent_id=department.parent_id,
                depth=depth,
                user_count=int(user_counts.get(department.id, 0)),
                child_count=child_count,
                manager=managers.get(department.manager_user_id)
                if department.manager_user_id
                else None,
            )
            for department, depth, child_count in order_departments(departments)
        ]

    async def create_department(self, payload: DepartmentCreate) -> DepartmentItem:
        if payload.parent_id is None:
            if not self._scope.unrestricted:
                raise AppError(403, ErrorCode.FORBIDDEN, "你只能在自己的部門底下新增部門")
        else:
            parent = await self._session.get(Department, payload.parent_id)
            if parent is None:
                raise AppError(
                    422,
                    ErrorCode.VALIDATION_ERROR,
                    "找不到上層部門",
                    details=[{"field": "parent_id"}],
                )
            self._scope.require(parent.id, "只能在自己的部門樹內新增部門")
        organization_id = await self._organization_id()
        await self._ensure_code_free(payload.code)
        department = Department(
            organization_id=organization_id,
            parent_id=payload.parent_id,
            name=payload.name.strip(),
            code=payload.code,
        )
        self._session.add(department)
        try:
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            raise _conflict("部門代碼已被使用") from None
        await self._audit.record(
            DEPARTMENT_CREATED,
            DEPARTMENT_RESOURCE,
            department.id,
            {
                "code": department.code,
                "name": department.name,
                "parent_id": None if department.parent_id is None else str(department.parent_id),
            },
        )
        # 新部門在自己的範圍內：把它加進範圍再組回應（原本的範圍是請求開始時算的）
        if self._scope.department_ids is not None:
            self._scope = DepartmentScope(self._scope.department_ids | {department.id})
        return await self._item(department.id)

    async def update_department(
        self, department_id: uuid.UUID, payload: DepartmentUpdate
    ) -> DepartmentItem:
        department = await self._session.get(Department, department_id)
        if department is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到請求的資源")
        self._scope.require(department.id, "這個部門不在你的範圍內")
        changes: dict[str, dict[str, Any]] = {}

        if payload.name is not None and payload.name.strip() != department.name:
            changes["name"] = {"from": department.name, "to": payload.name.strip()}
            department.name = payload.name.strip()

        if payload.code is not None and payload.code != department.code:
            await self._ensure_code_free(payload.code, exclude_id=department.id)
            changes["code"] = {"from": department.code, "to": payload.code}
            department.code = payload.code

        if "parent_id" in payload.model_fields_set and payload.parent_id != department.parent_id:
            await self._check_new_parent(department, payload.parent_id)
            changes["parent_id"] = {
                "from": None if department.parent_id is None else str(department.parent_id),
                "to": None if payload.parent_id is None else str(payload.parent_id),
            }
            department.parent_id = payload.parent_id

        if "manager_user_id" in payload.model_fields_set and (
            payload.manager_user_id != department.manager_user_id
        ):
            await self._check_manager(payload.manager_user_id)
            changes["manager_user_id"] = {
                "from": None
                if department.manager_user_id is None
                else str(department.manager_user_id),
                "to": None if payload.manager_user_id is None else str(payload.manager_user_id),
            }
            department.manager_user_id = payload.manager_user_id

        try:
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            raise _conflict("部門代碼已被使用") from None
        if changes:
            await self._audit.record(
                DEPARTMENT_UPDATED, DEPARTMENT_RESOURCE, department.id, {"changes": changes}
            )
        return await self._item(department.id)

    # ---- 內部輔助 ----

    async def _check_new_parent(self, department: Department, parent_id: uuid.UUID | None) -> None:
        if parent_id is None:
            if not self._scope.unrestricted:
                raise AppError(403, ErrorCode.FORBIDDEN, "你不能把部門移到頂層")
            return
        parent = await self._session.get(Department, parent_id)
        if parent is None:
            raise AppError(
                422, ErrorCode.VALIDATION_ERROR, "找不到上層部門", details=[{"field": "parent_id"}]
            )
        self._scope.require(parent.id, "不能把部門移到你的範圍之外")
        if parent.id in await department_subtree_ids(self._session, department.id):
            raise _conflict("上層部門不能是自己或自己的下層部門")

    async def _check_manager(self, user_id: uuid.UUID | None) -> None:
        if user_id is None:
            return
        user = await self._session.get(User, user_id)
        if user is None:
            raise AppError(
                422,
                ErrorCode.VALIDATION_ERROR,
                "找不到這位使用者",
                details=[{"field": "manager_user_id"}],
            )
        self._scope.require(user.department_id, "這位使用者不在你的部門範圍內")
        if user.status != "active":
            raise _conflict("停用的使用者不能設為部門主管")

    async def _ensure_code_free(self, code: str, exclude_id: uuid.UUID | None = None) -> None:
        stmt = select(Department.id).where(func.lower(Department.code) == code.lower())
        if exclude_id is not None:
            stmt = stmt.where(Department.id != exclude_id)
        if await self._session.scalar(stmt.limit(1)) is not None:
            raise _conflict("部門代碼已被使用", [{"field": "code", "message": "已被使用"}])

    async def _organization_id(self) -> uuid.UUID:
        organization_id = await self._session.scalar(
            select(Organization.id).order_by(Organization.created_at).limit(1)
        )
        if organization_id is None:
            raise AppError(500, ErrorCode.INTERNAL_ERROR, "尚未執行 seed：找不到 organization")
        return organization_id

    async def _item(self, department_id: uuid.UUID) -> DepartmentItem:
        for item in await self.list_departments():
            if item.id == department_id:
                return item
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到請求的資源")
