"""核准人解析：送出當下把 DSL 的 `approvers[]` 解析成具體的使用者，之後組織異動不影響進行中的單。

一定用 `runtime` 角色的平台連線（不在 `app_role_connection` 之內）查；`users` 只能 SELECT
非敏感欄位。

- `role`：擁有這個應用角色的所有**啟用中**使用者（指派：本人、部門、上層部門含下層、平台角色；
  `default` 角色是所有啟用中的使用者）。
- `department_manager`：記錄上的部門欄位（預設 `created_department_id`）的
  `departments.manager_user_id`；沒有主管、主管停用、或主管就是送出的人時，沿 `parent_id`
  往上找到為止。
- `record_user_field`：記錄上這個 user 欄位的使用者（必須啟用中）。
- `user`：`employee_no` 對到的使用者（必須啟用中）。

解析不到任何人 → `ApproverProblem`（由呼叫端組成 422 `APPROVER_UNRESOLVED`）。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ARRAY, String, bindparam, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_dsl import ApplicationDsl
from jb_one_dsl.v1_0 import models as m

# 單一核准群的人數上限（`role` 指到 default 角色時可能是全公司）
MAX_GROUP_SIZE = 200
# 部門主管往上找的層數上限（防資料有環）
MAX_DEPARTMENT_DEPTH = 50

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
_DEPARTMENT_SQL = text("SELECT parent_id, manager_user_id FROM departments WHERE id = :id")
_ACTIVE_USERS_SQL = text(
    "SELECT id FROM users WHERE status = 'active' AND id = ANY(:ids)"
).bindparams(bindparam("ids", type_=ARRAY(UUID(as_uuid=True))))
_EMPLOYEE_SQL = text(
    "SELECT id FROM users WHERE status = 'active' AND employee_no = :no"
).bindparams(bindparam("no", type_=String()))


@dataclass(frozen=True)
class ApproverProblem:
    """某一步的某一群解析不到人（給 422 的 details）。"""

    step: str
    group: int
    type: str
    message: str

    def as_detail(self) -> dict[str, Any]:
        return {"step": self.step, "group": self.group, "type": self.type, "message": self.message}


async def _active(conn: AsyncConnection, user_id: uuid.UUID) -> bool:
    rows = await conn.scalars(_ACTIVE_USERS_SQL, {"ids": [user_id]})
    return user_id in set(rows.all())


async def _role_members(
    conn: AsyncConnection, dsl: ApplicationDsl, application_id: uuid.UUID, role: str
) -> list[uuid.UUID]:
    declared = next((r for r in dsl.roles if r.code == role), None)
    if declared is not None and declared.default:
        rows = await conn.scalars(_ALL_ACTIVE_SQL, {"limit": MAX_GROUP_SIZE + 1})
    else:
        rows = await conn.scalars(
            _ROLE_MEMBERS_SQL, {"app": application_id, "role": role, "limit": MAX_GROUP_SIZE + 1}
        )
    return list(rows.all())


async def _department_manager(
    conn: AsyncConnection, department_id: uuid.UUID, requester: uuid.UUID
) -> uuid.UUID | None:
    """沿部門往上找第一位「啟用中、而且不是送出的人」的主管。"""
    current: uuid.UUID | None = department_id
    seen: set[uuid.UUID] = set()
    while current is not None and current not in seen and len(seen) < MAX_DEPARTMENT_DEPTH:
        seen.add(current)
        row = (await conn.execute(_DEPARTMENT_SQL, {"id": current})).first()
        if row is None:
            return None
        manager = row.manager_user_id
        if manager is not None and manager != requester and await _active(conn, manager):
            return manager  # type: ignore[no-any-return]
        current = row.parent_id
    return None


async def resolve_group(
    conn: AsyncConnection,
    *,
    dsl: ApplicationDsl,
    application_id: uuid.UUID,
    approver: m.Approver,
    record: Mapping[str, Any],
    requester: uuid.UUID,
    field_names: Mapping[str, str],
) -> tuple[list[uuid.UUID], str | None]:
    """回傳（核准人 id 清單，解析不到時的說明）。"""
    if isinstance(approver, m.RoleApprover):
        members = await _role_members(conn, dsl, application_id, approver.role)
        role_name = next((r.name for r in dsl.roles if r.code == approver.role), approver.role)
        if not members:
            return [], f"沒有任何啟用中的使用者擁有「{role_name}」角色"
        if len(members) > MAX_GROUP_SIZE:
            return [], f"「{role_name}」角色的成員超過 {MAX_GROUP_SIZE} 人，請改用較小的核准群"
        return members, None
    if isinstance(approver, m.DepartmentManagerApprover):
        field = approver.field or "created_department_id"
        department = record.get(field)
        label = field_names.get(field, field)
        if department is None:
            return [], f"「{label}」沒有值，找不到部門主管"
        manager = await _department_manager(conn, department, requester)
        if manager is None:
            return [], f"「{label}」的部門與所有上層部門都沒有可簽核的主管，請管理者設定部門主管"
        return [manager], None
    if isinstance(approver, m.RecordUserFieldApprover):
        label = field_names.get(approver.field, approver.field)
        user_id = record.get(approver.field)
        if user_id is None:
            return [], f"「{label}」沒有值，無法決定核准人"
        if not await _active(conn, user_id):
            return [], f"「{label}」的使用者已停用，無法簽核"
        return [user_id], None
    found = (await conn.scalars(_EMPLOYEE_SQL, {"no": approver.employee_no})).first()
    if found is None:
        return [], f"找不到員工編號 {approver.employee_no} 的啟用中使用者"
    return [found], None
