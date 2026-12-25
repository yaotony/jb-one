"""`/api/v1/dashboard/summary`：Dashboard 只顯示有資料來源的數字。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.core.permissions import AUDITOR, DEPARTMENT_ADMIN, IT_ADMIN, SYSTEM_ADMIN
from app.models import Project, User
from app.schemas.common import SuccessResponse
from app.schemas.project import DashboardSummary
from app.services.project_scope import ARCHIVED, build_scope, visible_projects

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

# `users.read` 也發給 Developer、Project Owner（加專案成員要查人），他們不是管理者，
# 所以「使用者數」同時要求下列管理角色。
_USER_COUNT_ROLES = frozenset({SYSTEM_ADMIN, IT_ADMIN, DEPARTMENT_ADMIN, AUDITOR})


@router.get(
    "/summary", response_model=SuccessResponse[DashboardSummary], response_model_exclude_unset=True
)
async def summary(
    current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[DashboardSummary]:
    """`projects_count`：我看得到、未封存的專案數。`users_count`：只有管理者才有此欄位。"""
    scope = await build_scope(session, current)
    visible = visible_projects(scope).where(Project.status != ARCHIVED)
    projects_count = await session.scalar(select(func.count()).select_from(visible.subquery())) or 0
    data = DashboardSummary(projects_count=projects_count)

    if current.has("users.read") and set(current.roles) & _USER_COUNT_ROLES:
        users = select(func.count()).select_from(User).where(User.status == "active")
        if not scope.sees_all:
            users = users.where(User.department_id.in_(scope.department_ids))
        data.users_count = await session.scalar(users) or 0
    return SuccessResponse(data=data)
