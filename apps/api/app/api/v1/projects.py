"""`/api/v1/projects`：Project 與成員（ADR-0010）。

可見性一律走 `services.project_scope.visible_projects`：看不到的專案回 404（不洩漏是否存在）。
寫入（修改、封存、異動成員）限 owner 成員與管理者；Auditor 寫入回 403。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import Department, Project, ProjectMember, User
from app.schemas.auth import MessageData
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.project import (
    MemberCreate,
    MemberData,
    ProjectCreate,
    ProjectData,
    ProjectStatus,
    ProjectUpdate,
)
from app.services.applications import create_application_for_project, provision_with_audit
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.project_scope import (
    ARCHIVED,
    OWNER,
    ProjectScope,
    build_scope,
    membership_roles,
    visible_projects,
)
from app.services.projects import list_members, serialize_projects

router = APIRouter(prefix="/projects", tags=["projects"])
logger = get_logger(__name__)

ReadUser = Annotated[CurrentUser, Depends(require_permissions("projects.read"))]
CreateUser = Annotated[CurrentUser, Depends(require_permissions("projects.create"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

PAGE_SIZE_MAX = 100
_NOT_FOUND = "找不到這個專案"
_FORBIDDEN = "只有專案 owner 或管理者可以執行此操作"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _not_found() -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)


async def _visible_project(
    session: AsyncSession, scope: ProjectScope, project_id: uuid.UUID
) -> Project:
    project = await session.scalar(visible_projects(scope).where(Project.id == project_id))
    if project is None:
        raise _not_found()
    return project


async def _writable_project(
    session: AsyncSession, scope: ProjectScope, project_id: uuid.UUID
) -> tuple[Project, str | None]:
    """可見且可寫入的專案；看不到回 404，看得到但不能寫回 403。"""
    project = await _visible_project(session, scope, project_id)
    role = (await membership_roles(session, scope.user_id, [project.id])).get(project.id)
    if not scope.can_write(project, role):
        raise AppError(403, ErrorCode.FORBIDDEN, _FORBIDDEN)
    return project, role


async def _one(session: AsyncSession, scope: ProjectScope, project: Project) -> ProjectData:
    return (await serialize_projects(session, scope, [project]))[0]


@router.get("", response_model=SuccessResponse[list[ProjectData]], responses=_errors(401, 403))
async def list_projects(
    current: ReadUser,
    session: SessionDep,
    status: Annotated[ProjectStatus | None, Query(description="只看某個狀態")] = None,
    include_archived: Annotated[bool, Query(description="沒指定 status 時是否含已封存")] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
) -> SuccessResponse[list[ProjectData]]:
    """我看得到的專案（可見性見 ADR-0010）。預設不含已封存。"""
    scope = await build_scope(session, current)
    base = visible_projects(scope)
    if status is not None:
        base = base.where(Project.status == status)
    elif not include_archived:
        base = base.where(Project.status != ARCHIVED)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.scalars(
        base.order_by(Project.created_at.desc(), Project.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    items = await serialize_projects(session, scope, rows.all())
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.post(
    "",
    status_code=201,
    response_model=SuccessResponse[ProjectData],
    responses=_errors(401, 403, 422),
)
async def create_project(
    payload: ProjectCreate,
    request: Request,
    current: CreateUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ProjectData]:
    """建立專案；建立者自動成為 owner 成員。部門預設是建立者所屬部門。

    同一個交易建立專案的 Application（ADR-0003）；commit 後才建立 Gitea 上的應用 repo，
    Gitea 失敗不影響專案建立（repo 狀態記為 failed，
    可用 `POST /applications/{id}/repo/provision` 重試）。
    """
    scope = await build_scope(session, current)
    department_id = payload.department_id or current.user.department_id
    if department_id != current.user.department_id:
        if await session.get(Department, department_id) is None:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "找不到指定的部門")
        if not scope.can_write_in_department(department_id):
            raise AppError(403, ErrorCode.FORBIDDEN, "不能在其他部門建立專案")

    project = Project(
        name=payload.name,
        description=payload.description,
        owner_id=current.user.id,
        department_id=department_id,
    )
    session.add(project)
    await session.flush()
    session.add(ProjectMember(project_id=project.id, user_id=current.user.id, role=OWNER))
    application = await create_application_for_project(session, project)
    application_id, application_code = application.id, application.code
    await session.commit()

    await audit.record(
        "project.create",
        "project",
        project.id,
        {"name": project.name, "department_id": project.department_id},
    )
    await audit.record(
        "application.create",
        "application",
        application_id,
        {"project_id": project.id, "code": application_code},
    )
    state = request.app.state
    try:
        await provision_with_audit(
            session,
            audit,
            application_id,
            git=state.git_client,
            cipher=state.secret_cipher,
            settings=state.gitea_settings,
        )
    except Exception:
        # 專案已經建立：應用 repo 的任何失敗（含資料庫錯誤）都只記日誌，之後可重試
        await session.rollback()
        logger.exception("project_application_repo_failed", application_id=str(application_id))
    await session.refresh(project)
    return SuccessResponse(data=await _one(session, scope, project))


@router.get(
    "/{project_id}", response_model=SuccessResponse[ProjectData], responses=_errors(401, 403, 404)
)
async def get_project(
    project_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> SuccessResponse[ProjectData]:
    scope = await build_scope(session, current)
    project = await _visible_project(session, scope, project_id)
    return SuccessResponse(data=await _one(session, scope, project))


@router.patch(
    "/{project_id}",
    response_model=SuccessResponse[ProjectData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ProjectData]:
    scope = await build_scope(session, current)
    project, _ = await _writable_project(session, scope, project_id)
    if project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能修改")

    changes: dict[str, Any] = {}
    if "name" in payload.model_fields_set and payload.name is not None:
        changes["name"] = payload.name
    if "description" in payload.model_fields_set:
        changes["description"] = payload.description
    for field, value in changes.items():
        setattr(project, field, value)
    await session.commit()
    await session.refresh(project)

    await audit.record("project.update", "project", project.id, {"fields": sorted(changes)})
    return SuccessResponse(data=await _one(session, scope, project))


@router.delete(
    "/{project_id}", response_model=SuccessResponse[ProjectData], responses=_errors(401, 403, 404)
)
async def archive_project(
    project_id: uuid.UUID, current: ReadUser, session: SessionDep, audit: AuditDep
) -> SuccessResponse[ProjectData]:
    """封存（status=archived），不是真的刪除；已封存時重複呼叫仍回 200。"""
    scope = await build_scope(session, current)
    project, _ = await _writable_project(session, scope, project_id)
    if project.status != ARCHIVED:
        previous = project.status
        project.status = ARCHIVED
        await session.commit()
        await session.refresh(project)
        await audit.record("project.archive", "project", project.id, {"previous_status": previous})
    return SuccessResponse(data=await _one(session, scope, project))


@router.get(
    "/{project_id}/members",
    response_model=SuccessResponse[list[MemberData]],
    responses=_errors(401, 403, 404),
)
async def get_members(
    project_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> SuccessResponse[list[MemberData]]:
    scope = await build_scope(session, current)
    project = await _visible_project(session, scope, project_id)
    return SuccessResponse(data=await list_members(session, project.id))


@router.post(
    "/{project_id}/members",
    status_code=201,
    response_model=SuccessResponse[MemberData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def add_member(
    project_id: uuid.UUID,
    payload: MemberCreate,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[MemberData]:
    """用 `user_id` 或員工編號加入成員；已是成員回 409。"""
    scope = await build_scope(session, current)
    project, _ = await _writable_project(session, scope, project_id)
    if project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能異動成員")

    stmt = select(User).where(User.status == "active")
    if payload.user_id is not None:
        stmt = stmt.where(User.id == payload.user_id)
    else:
        stmt = stmt.where(User.employee_no == payload.employee_no)
    user = await session.scalar(stmt)
    if user is None:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, "找不到這位使用者，或帳號已停用")

    session.add(ProjectMember(project_id=project.id, user_id=user.id, role=payload.role))
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise AppError(409, ErrorCode.CONFLICT, "這位使用者已經是專案成員") from None

    await audit.record(
        "project.member.add",
        "project",
        project.id,
        {"user_id": user.id, "role": payload.role},
    )
    members = await list_members(session, project.id)
    return SuccessResponse(data=next(m for m in members if m.user_id == user.id))


@router.delete(
    "/{project_id}/members/{user_id}",
    response_model=SuccessResponse[MessageData],
    responses=_errors(401, 403, 404, 409),
)
async def remove_member(
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[MessageData]:
    scope = await build_scope(session, current)
    project, _ = await _writable_project(session, scope, project_id)
    if project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能異動成員")
    if user_id == project.owner_id:
        raise AppError(409, ErrorCode.CONFLICT, "專案建立者不能移出專案")

    member = await session.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id, ProjectMember.user_id == user_id
        )
    )
    if member is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "這位使用者不是專案成員")
    role = member.role
    await session.delete(member)
    await session.commit()

    await audit.record(
        "project.member.remove", "project", project.id, {"user_id": user_id, "role": role}
    )
    return SuccessResponse(data=MessageData(message="已移出專案"))
