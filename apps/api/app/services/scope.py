"""部門範圍：誰可以看／改哪些部門與使用者（共用函式，之後 projects 等資源重用）。

規則（ADR-0010 與規格書 2.1）：
- System Admin、IT Admin、Auditor：不受部門限制（Auditor 只有 read 權限碼，寫入由
  `require_permissions` 擋下）。
- 其他人（Department Admin 或持有 `users.read` 等權限的角色）：自己所屬部門「含下層」。
- 範圍由角色決定，不由權限碼推測：自訂角色即使有 `users.manage` 也只有自己部門樹，
  是最小權限的預設。

部門樹遞迴計算在 `services/department_tree.py`（與 Project 可見性共用）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.errors import AppError
from app.core.permissions import AUDITOR, IT_ADMIN, SYSTEM_ADMIN
from app.schemas.common import ErrorCode
from app.services.department_tree import department_subtree_ids

UNRESTRICTED_ROLES: frozenset[str] = frozenset({SYSTEM_ADMIN, IT_ADMIN, AUDITOR})


@dataclass(frozen=True)
class DepartmentScope:
    """`department_ids` 為 None 代表不受限；否則只含這些部門（已展開下層）。"""

    department_ids: frozenset[uuid.UUID] | None

    @property
    def unrestricted(self) -> bool:
        return self.department_ids is None

    def allows(self, department_id: uuid.UUID) -> bool:
        return self.department_ids is None or department_id in self.department_ids

    def require(self, department_id: uuid.UUID, message: str = "不在你的部門範圍內") -> None:
        if not self.allows(department_id):
            raise AppError(403, ErrorCode.FORBIDDEN, message)


async def resolve_department_scope(session: AsyncSession, current: CurrentUser) -> DepartmentScope:
    if UNRESTRICTED_ROLES & set(current.roles):
        return DepartmentScope(None)
    return DepartmentScope(await department_subtree_ids(session, current.user.department_id))
