"""Project 可見性與寫入範圍（ADR-0010）：列表、明細、Dashboard 數字共用同一個過濾器。

| 身分 | 看得到 | 可寫入 |
|---|---|---|
| System Admin、IT Admin | 全部 | 全部 |
| Auditor | 全部 | 不可（除非本人是該專案 owner 成員，這是另一條規則） |
| Department Admin | 本部門樹內的專案，加上自己是成員的 | 本部門樹內（需 `projects.manage`） |
| 其他人 | 只有自己是成員的 | 自己是 owner 成員的 |

「寫入」指修改專案資訊、封存、異動成員。成員（非 owner）可讀寫專案內容（對話、需求等，
之後的 Phase 才有），但不能改專案設定與成員。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Select, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.permissions import AUDITOR, DEPARTMENT_ADMIN, IT_ADMIN, SYSTEM_ADMIN
from app.models import Project, ProjectMember
from app.services.department_tree import department_subtree_ids

OWNER = "owner"
MEMBER = "member"
ARCHIVED = "archived"

_SEES_ALL_ROLES = frozenset({SYSTEM_ADMIN, IT_ADMIN, AUDITOR})
_WRITES_ALL_ROLES = frozenset({SYSTEM_ADMIN, IT_ADMIN})


@dataclass(frozen=True)
class ProjectScope:
    user_id: uuid.UUID
    sees_all: bool
    writes_all: bool
    # Department Admin 管得到的部門（本部門樹）；其他身分是空集合
    department_ids: frozenset[uuid.UUID]
    can_manage: bool  # 具 projects.manage

    def can_write_in_department(self, department_id: uuid.UUID) -> bool:
        if not self.can_manage:
            return False
        return self.writes_all or department_id in self.department_ids

    def can_write(self, project: Project, membership_role: str | None) -> bool:
        if membership_role == OWNER:
            return True
        return self.can_write_in_department(project.department_id)


async def build_scope(session: AsyncSession, current: CurrentUser) -> ProjectScope:
    roles = set(current.roles)
    departments: frozenset[uuid.UUID] = frozenset()
    if DEPARTMENT_ADMIN in roles:
        departments = await department_subtree_ids(session, current.user.department_id)
    return ProjectScope(
        user_id=current.user.id,
        sees_all=bool(roles & _SEES_ALL_ROLES),
        writes_all=bool(roles & _WRITES_ALL_ROLES),
        department_ids=departments,
        can_manage=current.has("projects.manage"),
    )


def visible_projects(scope: ProjectScope) -> Select[Project]:
    """使用者看得到的 Project 查詢；列表、明細、計數都從這裡開始再加條件。"""
    stmt = select(Project)
    if scope.sees_all:
        return stmt
    conditions: list[ColumnElement[bool]] = [
        exists().where(
            ProjectMember.project_id == Project.id, ProjectMember.user_id == scope.user_id
        )
    ]
    if scope.department_ids:
        conditions.append(Project.department_id.in_(scope.department_ids))
    return stmt.where(or_(*conditions))


async def membership_roles(
    session: AsyncSession, user_id: uuid.UUID, project_ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not project_ids:
        return {}
    rows = await session.execute(
        select(ProjectMember.project_id, ProjectMember.role).where(
            ProjectMember.user_id == user_id, ProjectMember.project_id.in_(project_ids)
        )
    )
    return {project_id: role for project_id, role in rows.all()}
