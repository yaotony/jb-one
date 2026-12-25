"""Project 的組裝與共用查詢（序列化、成員查詢）。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Department, Project, ProjectMember, User
from app.schemas.project import DepartmentRef, MemberData, ProjectData, UserRef
from app.services.project_scope import ProjectScope, membership_roles


async def serialize_projects(
    session: AsyncSession, scope: ProjectScope, projects: Sequence[Project]
) -> list[ProjectData]:
    if not projects:
        return []
    project_ids = [project.id for project in projects]
    departments = {
        row.id: row
        for row in await session.scalars(
            select(Department).where(Department.id.in_({p.department_id for p in projects}))
        )
    }
    owners = {
        row.id: row
        for row in await session.scalars(
            select(User).where(User.id.in_({p.owner_id for p in projects}))
        )
    }
    count_rows = await session.execute(
        select(ProjectMember.project_id, func.count())
        .where(ProjectMember.project_id.in_(project_ids))
        .group_by(ProjectMember.project_id)
    )
    counts = {project_id: total for project_id, total in count_rows.all()}
    roles = await membership_roles(session, scope.user_id, project_ids)

    result: list[ProjectData] = []
    for project in projects:
        department = departments[project.department_id]
        owner = owners[project.owner_id]
        my_role = roles.get(project.id)
        result.append(
            ProjectData.model_validate(
                {
                    "id": project.id,
                    "name": project.name,
                    "description": project.description,
                    "status": project.status,
                    "department": DepartmentRef(
                        id=department.id, code=department.code, name=department.name
                    ),
                    "owner": UserRef(
                        id=owner.id, employee_no=owner.employee_no, username=owner.username
                    ),
                    "member_count": counts.get(project.id, 0),
                    "my_role": my_role,
                    "can_write": scope.can_write(project, my_role),
                    "created_at": project.created_at,
                    "updated_at": project.updated_at,
                }
            )
        )
    return result


async def list_members(session: AsyncSession, project_id: uuid.UUID) -> list[MemberData]:
    rows = await session.execute(
        select(ProjectMember, User)
        .join(User, User.id == ProjectMember.user_id)
        .where(ProjectMember.project_id == project_id)
        .order_by(ProjectMember.role.desc(), ProjectMember.created_at, User.employee_no)
    )
    return [
        MemberData.model_validate(
            {
                "user_id": user.id,
                "employee_no": user.employee_no,
                "username": user.username,
                "email": user.email,
                "role": member.role,
                "created_at": member.created_at,
            }
        )
        for member, user in rows.all()
    ]
