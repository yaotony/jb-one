"""核准人解析：送出當下把 DSL 的 `approvers[]` 解析成具體的使用者，之後組織異動不影響進行中的單。

經 `identities.IdentityReader` 查（平台資料用 `runtime` 角色的連線、不在 `app_role_connection`
之內；QA 模式用身分夾具，P5-b1 #75）。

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

from jb_one_dsl import ApplicationDsl
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.identities import IdentityReader

# 單一核准群的人數上限（`role` 指到 default 角色時可能是全公司）
MAX_GROUP_SIZE = 200
# 部門主管往上找的層數上限（防資料有環）
MAX_DEPARTMENT_DEPTH = 50


@dataclass(frozen=True)
class ApproverProblem:
    """某一步的某一群解析不到人（給 422 的 details）。"""

    step: str
    group: int
    type: str
    message: str

    def as_detail(self) -> dict[str, Any]:
        return {"step": self.step, "group": self.group, "type": self.type, "message": self.message}


async def _department_manager(
    ident: IdentityReader, department_id: uuid.UUID, requester: uuid.UUID
) -> uuid.UUID | None:
    """沿部門往上找第一位「啟用中、而且不是送出的人」的主管。"""
    current: uuid.UUID | None = department_id
    seen: set[uuid.UUID] = set()
    while current is not None and current not in seen and len(seen) < MAX_DEPARTMENT_DEPTH:
        seen.add(current)
        node = await ident.department_node(current)
        if node is None:
            return None
        manager = node.manager_user_id
        if manager is not None and manager != requester and await ident.is_active_user(manager):
            return manager
        current = node.parent_id
    return None


async def resolve_group(
    ident: IdentityReader,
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
        members = await ident.role_member_ids(
            dsl=dsl, application_id=application_id, role=approver.role, limit=MAX_GROUP_SIZE + 1
        )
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
        manager = await _department_manager(ident, department, requester)
        if manager is None:
            return [], f"「{label}」的部門與所有上層部門都沒有可簽核的主管，請管理者設定部門主管"
        return [manager], None
    if isinstance(approver, m.RecordUserFieldApprover):
        label = field_names.get(approver.field, approver.field)
        user_id = record.get(approver.field)
        if user_id is None:
            return [], f"「{label}」沒有值，無法決定核准人"
        if not await ident.is_active_user(user_id):
            return [], f"「{label}」的使用者已停用，無法簽核"
        return [user_id], None
    found = await ident.active_user_by_employee_no(approver.employee_no)
    if found is None:
        return [], f"找不到員工編號 {approver.employee_no} 的啟用中使用者"
    return [found], None
