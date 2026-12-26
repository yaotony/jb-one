"""應用角色指派（P3-b #81）：讀取與整組取代。

- 角色來源：應用的測試版本（`test_version_id`，kind `test`）；沒有就用狀態不是 `rejected`
  的最大版本（kind `latest`）；都沒有則沒有角色（`role_source` 為 null）。
  角色清單讀該版本 DSL 的 `roles`（code、name、description、default）。
- 指派對象三選一：使用者、部門（可含下層）、平台角色。只算明確指派，DSL 的 default 角色
  不產生紀錄。
- 整組取代：以 `(role_code, 對象類型, 對象 id, include_descendants)` 為鍵和現有紀錄比對，
  刪掉移除的、新增新的，不變的保留（保留 created_at）。
- 逐筆驗證並**收集全部錯誤**後一次回 422（`details` 的 `path` 是 `assignments[i].欄位`）。
  已存在的指派即使使用者之後被停用也允許原樣保留；只有新加入的才檢查使用者是否啟用。
- 只有有管理權限的人（`ApplicationAccess.can_manage`）才能取代，也才看得到部門與平台角色選項。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import Application, AppRoleAssignment, AppVersion, Department, Role, User
from app.schemas.application import (
    AppRoleAssignmentData,
    AppRoleAssignmentInput,
    AppRoleAssignmentsData,
    AppRoleAssignmentsReplace,
    AppRoleDefinition,
    AppRoleSource,
    DepartmentOption,
    PlatformRoleRef,
)
from app.schemas.common import ErrorCode
from app.schemas.project import DepartmentRef, UserRef
from app.services.applications import ApplicationAccess
from app.services.audit import AuditRecorder
from app.services.department_tree import order_departments
from app.services.project_scope import ARCHIVED

USER = "user"
DEPARTMENT = "department"
PLATFORM_ROLE = "platform_role"

# (role_code, 對象類型, 對象 id 或平台角色代碼, include_descendants)
_Key = tuple[str, str, str, bool]


@dataclass(frozen=True)
class RoleSource:
    version: AppVersion
    kind: str  # test／latest

    @property
    def roles(self) -> list[AppRoleDefinition]:
        raw = self.version.dsl.get("roles") or []
        return [
            AppRoleDefinition(
                code=str(item["code"]),
                name=str(item.get("name") or item["code"]),
                description=item.get("description"),
                default=bool(item.get("default", False)),
            )
            for item in raw
            if isinstance(item, Mapping) and "code" in item
        ]


async def load_role_source(session: AsyncSession, application: Application) -> RoleSource | None:
    if application.test_version_id is not None:
        version = await session.get(AppVersion, application.test_version_id)
        if version is not None:
            return RoleSource(version, "test")
    version = await session.scalar(
        select(AppVersion)
        .where(AppVersion.application_id == application.id, AppVersion.status != "rejected")
        .order_by(AppVersion.version.desc())
        .limit(1)
    )
    return RoleSource(version, "latest") if version is not None else None


def _key(assignment: AppRoleAssignment) -> _Key:
    if assignment.user_id is not None:
        return (assignment.role_code, USER, str(assignment.user_id), False)
    if assignment.department_id is not None:
        return (
            assignment.role_code,
            DEPARTMENT,
            str(assignment.department_id),
            assignment.include_descendants,
        )
    return (assignment.role_code, PLATFORM_ROLE, str(assignment.platform_role_code), False)


def _target_type(assignment: AppRoleAssignment) -> str:
    if assignment.user_id is not None:
        return USER
    return DEPARTMENT if assignment.department_id is not None else PLATFORM_ROLE


async def get_role_assignments(
    session: AsyncSession, access: ApplicationAccess
) -> AppRoleAssignmentsData:
    source = await load_role_source(session, access.application)
    roles = source.roles if source is not None else []
    known = {role.code for role in roles}
    rows = list(
        await session.scalars(
            select(AppRoleAssignment)
            .where(AppRoleAssignment.application_id == access.application.id)
            .execution_options(populate_existing=True)
        )
    )
    user_ids = {row.user_id for row in rows if row.user_id is not None}
    users = (
        {u.id: u for u in await session.scalars(select(User).where(User.id.in_(user_ids)))}
        if user_ids
        else {}
    )
    department_ids = {row.department_id for row in rows if row.department_id is not None}
    departments = (
        {
            d.id: d
            for d in await session.scalars(
                select(Department).where(Department.id.in_(department_ids))
            )
        }
        if department_ids
        else {}
    )
    platform_roles = {role.code: role for role in await session.scalars(select(Role))}

    items: list[tuple[str, AppRoleAssignmentData]] = []
    for row in rows:
        target = _target_type(row)
        user = users.get(row.user_id) if row.user_id else None
        department = departments.get(row.department_id) if row.department_id else None
        platform_role = (
            platform_roles.get(row.platform_role_code) if row.platform_role_code else None
        )
        label = (
            user.username
            if user
            else department.name
            if department
            else platform_role.name
            if platform_role
            else ""
        )
        data = AppRoleAssignmentData(
            id=row.id,
            role_code=row.role_code,
            role_known=row.role_code in known,
            target_type=target,
            user=UserRef(id=user.id, employee_no=user.employee_no, username=user.username)
            if user
            else None,
            department=DepartmentRef(id=department.id, code=department.code, name=department.name)
            if department
            else None,
            platform_role=PlatformRoleRef(code=platform_role.code, name=platform_role.name)
            if platform_role
            else None,
            include_descendants=row.include_descendants,
            created_at=row.created_at,
        )
        items.append((label, data))
    items.sort(key=lambda pair: (pair[1].role_code, pair[1].target_type, pair[0], str(pair[1].id)))

    department_options: list[DepartmentOption] = []
    platform_role_options: list[PlatformRoleRef] = []
    if access.can_manage:
        all_departments = list(await session.scalars(select(Department)))
        department_options = [
            DepartmentOption(id=d.id, code=d.code, name=d.name, depth=depth)
            for d, depth, _ in order_departments(all_departments)
        ]
        platform_role_options = [
            PlatformRoleRef(code=r.code, name=r.name)
            for r in sorted(platform_roles.values(), key=lambda r: (r.name, r.code))
        ]
    return AppRoleAssignmentsData(
        role_source=AppRoleSource(
            version_id=source.version.id,
            version=source.version.version,
            kind=source.kind,
        )
        if source is not None
        else None,
        roles=roles,
        assignments=[data for _, data in items],
        department_options=department_options,
        platform_role_options=platform_role_options,
        can_manage=access.can_manage,
    )


def _error(path: str, message: str) -> dict[str, str]:
    return {"path": path, "message": message}


@dataclass
class _Resolved:
    """通過驗證的一筆指派：寫入用的欄位與稽核用的標籤。"""

    key: _Key
    role_code: str
    user_id: uuid.UUID | None
    department_id: uuid.UUID | None
    platform_role_code: str | None
    include_descendants: bool
    target_type: str
    target_label: str


async def _resolve(
    session: AsyncSession,
    inputs: Sequence[AppRoleAssignmentInput],
    known_roles: set[str],
    existing_keys: set[_Key],
) -> tuple[list[_Resolved], list[dict[str, str]]]:
    user_ids = {i.user_id for i in inputs if i.user_id is not None}
    employee_nos = {i.employee_no for i in inputs if i.employee_no is not None}
    department_ids = {i.department_id for i in inputs if i.department_id is not None}
    role_codes = {i.platform_role_code for i in inputs if i.platform_role_code is not None}
    users_by_id: dict[uuid.UUID, User] = {}
    users_by_no: dict[str, User] = {}
    if user_ids or employee_nos:
        for user in await session.scalars(
            select(User).where(User.id.in_(user_ids) | User.employee_no.in_(employee_nos))
        ):
            users_by_id[user.id] = user
            users_by_no[user.employee_no] = user
    departments = (
        {
            d.id: d
            for d in await session.scalars(
                select(Department).where(Department.id.in_(department_ids))
            )
        }
        if department_ids
        else {}
    )
    platform_roles = (
        {r.code: r for r in await session.scalars(select(Role).where(Role.code.in_(role_codes)))}
        if role_codes
        else {}
    )

    errors: list[dict[str, str]] = []
    resolved: list[_Resolved] = []
    seen: set[_Key] = set()
    for index, item in enumerate(inputs):
        prefix = f"assignments[{index}]"
        count_before = len(errors)
        has_user = item.user_id is not None or item.employee_no is not None
        targets = sum(
            1
            for given in (has_user, item.department_id is not None, item.platform_role_code)
            if given
        )
        if item.user_id is not None and item.employee_no is not None:
            errors.append(_error(prefix, "user_id 與 employee_no 只能擇一"))
        elif targets != 1:
            errors.append(_error(prefix, "對象必須恰好指定一個：使用者、部門或平台角色"))
        if item.include_descendants and item.department_id is None:
            errors.append(_error(f"{prefix}.include_descendants", "只有部門指派可以包含下層部門"))
        shape_ok = len(errors) == count_before
        if item.role_code not in known_roles:
            errors.append(_error(f"{prefix}.role_code", f"DSL 沒有宣告應用角色 {item.role_code}"))
        if not shape_ok:
            # 對象的組合已經有誤，不再查詢對象是否存在
            continue

        user_id: uuid.UUID | None = None
        department_id: uuid.UUID | None = None
        platform_role_code: str | None = None
        if has_user:
            field = "user_id" if item.user_id is not None else "employee_no"
            found = (
                users_by_id.get(item.user_id)
                if item.user_id is not None
                else users_by_no.get(item.employee_no or "")
            )
            if found is None:
                errors.append(_error(f"{prefix}.{field}", "找不到這位使用者"))
                continue
            target_key = (item.role_code, USER, str(found.id), False)
            if found.status != "active" and target_key not in existing_keys:
                errors.append(_error(f"{prefix}.{field}", "停用的使用者不能新增指派"))
                continue
            user_id, label, target_type, key = found.id, found.employee_no, USER, target_key
        elif item.department_id is not None:
            department = departments.get(item.department_id)
            if department is None:
                errors.append(_error(f"{prefix}.department_id", "找不到這個部門"))
                continue
            department_id, label, target_type = department.id, department.code, DEPARTMENT
            key = (item.role_code, DEPARTMENT, str(department.id), item.include_descendants)
        else:
            platform_role = platform_roles.get(item.platform_role_code or "")
            if platform_role is None:
                errors.append(_error(f"{prefix}.platform_role_code", "找不到這個平台角色"))
                continue
            platform_role_code, label, target_type = (
                platform_role.code,
                platform_role.code,
                PLATFORM_ROLE,
            )
            key = (item.role_code, PLATFORM_ROLE, platform_role.code, False)
        if key in seen:
            errors.append(_error(prefix, "重複的指派"))
            continue
        seen.add(key)
        if len(errors) > count_before:  # 只有角色代碼有誤
            continue
        resolved.append(
            _Resolved(
                key=key,
                role_code=item.role_code,
                user_id=user_id,
                department_id=department_id,
                platform_role_code=platform_role_code,
                include_descendants=item.include_descendants,
                target_type=target_type,
                target_label=label,
            )
        )
    return resolved, errors


def _audit_entry(
    role_code: str, target_type: str, target_id: str, label: str, include_descendants: bool
) -> dict[str, Any]:
    return {
        "role_code": role_code,
        "target_type": target_type,
        "target_id": target_id,
        "target_label": label,
        "include_descendants": include_descendants,
    }


async def _existing_labels(
    session: AsyncSession, rows: Sequence[AppRoleAssignment]
) -> dict[_Key, str]:
    user_ids = {r.user_id for r in rows if r.user_id is not None}
    department_ids = {r.department_id for r in rows if r.department_id is not None}
    employee_nos = (
        {
            u.id: u.employee_no
            for u in await session.scalars(select(User).where(User.id.in_(user_ids)))
        }
        if user_ids
        else {}
    )
    department_codes = (
        {
            d.id: d.code
            for d in await session.scalars(
                select(Department).where(Department.id.in_(department_ids))
            )
        }
        if department_ids
        else {}
    )
    labels: dict[_Key, str] = {}
    for row in rows:
        if row.user_id is not None:
            labels[_key(row)] = employee_nos.get(row.user_id, str(row.user_id))
        elif row.department_id is not None:
            labels[_key(row)] = department_codes.get(row.department_id, str(row.department_id))
        else:
            labels[_key(row)] = str(row.platform_role_code)
    return labels


async def replace_role_assignments(
    session: AsyncSession,
    audit: AuditRecorder,
    access: ApplicationAccess,
    payload: AppRoleAssignmentsReplace,
) -> AppRoleAssignmentsData:
    """整組取代應用角色指派（權限與封存檢查由呼叫端先做）。"""
    application = access.application
    # 鎖住應用列：同時取代同一個應用的指派會排隊
    await session.scalar(
        select(Application.id)
        .where(Application.id == application.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    source = await load_role_source(session, application)
    if source is None:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, "這個應用還沒有任何版本，無法指派應用角色")
    known_roles = {role.code for role in source.roles}
    existing = list(
        await session.scalars(
            select(AppRoleAssignment)
            .where(AppRoleAssignment.application_id == application.id)
            .execution_options(populate_existing=True)
        )
    )
    existing_by_key = {_key(row): row for row in existing}
    resolved, errors = await _resolve(
        session, payload.assignments, known_roles, set(existing_by_key)
    )
    if errors:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, "應用角色指派有誤", details=list(errors))

    wanted = {item.key: item for item in resolved}
    removed_rows = [row for key, row in existing_by_key.items() if key not in wanted]
    added = [item for key, item in wanted.items() if key not in existing_by_key]
    labels = await _existing_labels(session, removed_rows) if removed_rows else {}
    removed_entries = [
        _audit_entry(
            row.role_code,
            _target_type(row),
            _key(row)[2],
            labels[_key(row)],
            row.include_descendants,
        )
        for row in removed_rows
    ]
    for row in removed_rows:
        await session.delete(row)
    await session.flush()  # 先刪再加，避免唯一索引在同一批次互相衝突
    for item in added:
        session.add(
            AppRoleAssignment(
                application_id=application.id,
                role_code=item.role_code,
                user_id=item.user_id,
                department_id=item.department_id,
                platform_role_code=item.platform_role_code,
                include_descendants=item.include_descendants,
            )
        )
    await session.commit()
    if added or removed_entries:
        await audit.record(
            "application.role_assignments_changed",
            "application",
            application.id,
            {
                "role_source_version": source.version.version,
                "added": [
                    _audit_entry(
                        item.role_code,
                        item.target_type,
                        item.key[2],
                        item.target_label,
                        item.include_descendants,
                    )
                    for item in added
                ],
                "removed": removed_entries,
            },
        )
    return await get_role_assignments(session, access)


def ensure_not_archived(access: ApplicationAccess) -> None:
    if access.project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能修改應用角色指派")
