"""AI 任務管理 API（P2-g，#31）：AI Agent 中心 › 任務管理。

| 端點 | 權限 |
|---|---|
| `GET /ai/tasks` | `ai.tasks.manage` 或 `agents.read`（後者唯讀，例如 Auditor） |
| `GET /ai/tasks/{id}/overview` | 同上；任務明細頁的表頭（專案、發起人、目前階段、Token、成本） |

列表只列父任務（一次 AI 生成，或一次 A12 異常診斷），範圍是全平台（管理者視角，不受專案可見性
限制）；A12 的診斷任務沒有專案（`project_id`／`project_name` 為 null），`incident_id` 連回異常紀錄；
Token、成本由該任務所有階段的 `agent_executions` 彙總。取消／接管沿用 #29 的
`POST /ai/tasks/{id}/cancel`、`/handover`，日誌用 `GET /ai/tasks/{id}/logs`。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import ColumnElement, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, CurrentUserDep
from app.core.database import get_session
from app.core.errors import AppError
from app.models import AgentExecution, AgentTask, Project
from app.models import User as UserModel
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.tasks import TaskError, TaskListItem, TaskStatus
from app.services import agent_tasks as tasks
from app.services.conversation_access import not_found
from app.services.maintenance import incident_id_of
from jb_one_agents.agents import DIAGNOSE_TASK_TYPE
from jb_one_agents.orchestrator import INACTIVE_STATUSES

router = APIRouter(tags=["ai-tasks"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

MANAGE = "ai.tasks.manage"
READ = "agents.read"
_FORBIDDEN = "沒有執行此操作的權限"
_TASK_NOT_FOUND = "找不到這個任務"

SORT_KEYS = (
    "created_at",
    "started_at",
    "completed_at",
    "status",
    "project",
    "input_tokens",
    "output_tokens",
    "cost_twd",
)


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


async def task_admin_user(current: CurrentUserDep) -> CurrentUser:
    """`ai.tasks.manage`（管理）或 `agents.read`（唯讀）任一即可。"""
    if not (current.has(MANAGE) or current.has(READ)):
        raise AppError(403, ErrorCode.FORBIDDEN, _FORBIDDEN)
    return current


AdminUser = Annotated[CurrentUser, Depends(task_admin_user)]


def _usage_subquery() -> Any:
    """每個父任務所有階段（含自己）的 Token 與成本。"""
    root_id = func.coalesce(AgentTask.parent_task_id, AgentTask.id)
    return (
        select(
            root_id.label("root_id"),
            func.coalesce(func.sum(AgentExecution.token_input), 0).label("input_tokens"),
            func.coalesce(func.sum(AgentExecution.token_output), 0).label("output_tokens"),
            func.coalesce(func.sum(AgentExecution.cost_twd), 0).label("cost_twd"),
        )
        .select_from(AgentExecution)
        .join(AgentTask, AgentTask.id == AgentExecution.task_id)
        .group_by(root_id)
        .subquery()
    )


def _current_stage(children: list[AgentTask]) -> AgentTask | None:
    """目前階段：第一個還沒成功的可執行階段；全部成功就取最後一個（略過的階段不算，#52）。"""
    runnable = [c for c in children if c.implemented and c.status not in INACTIVE_STATUSES]
    if not runnable:
        return None
    for child in runnable:
        if child.status != "succeeded":
            return child
    return runnable[-1]


def _to_item(
    row: Any, children: list[AgentTask]
) -> TaskListItem:  # row: (AgentTask, project_name, username, employee_no, tin, tout, cost)
    task, project_name, username, employee_no, tokens_in, tokens_out, cost = row
    stage = _current_stage(children)
    return TaskListItem(
        id=task.id,
        project_id=task.project_id,
        project_name=project_name,
        incident_id=incident_id_of(task) if task.task_type == DIAGNOSE_TASK_TYPE else None,
        task_type=task.task_type,
        created_by=task.created_by,
        creator_username=username,
        creator_employee_no=employee_no,
        agent_code=task.agent_code,
        current_agent_code=stage.agent_code if stage else None,
        current_stage=stage.stage if stage else None,
        current_stage_name=stage.name if stage else None,
        name=task.name,
        status=task.status,
        error=TaskError.model_validate(task.error) if task.error else None,
        cancel_requested=task.cancel_requested,
        retry_count=task.retry_count,
        max_retries=task.max_retries,
        queue_position=tasks.queue_position(task),
        created_at=task.created_at,
        started_at=task.started_at,
        completed_at=task.completed_at,
        input_tokens=int(tokens_in),
        output_tokens=int(tokens_out),
        cost_twd=tasks.money(Decimal(cost)),
    )


def _base_select() -> tuple[Any, Any]:
    usage = _usage_subquery()
    return (
        select(
            AgentTask,
            Project.name,
            UserModel.username,
            UserModel.employee_no,
            func.coalesce(usage.c.input_tokens, 0),
            func.coalesce(usage.c.output_tokens, 0),
            func.coalesce(usage.c.cost_twd, 0),
        )
        .outerjoin(Project, Project.id == AgentTask.project_id)
        .outerjoin(UserModel, UserModel.id == AgentTask.created_by)
        .outerjoin(usage, usage.c.root_id == AgentTask.id)
        .where(AgentTask.parent_task_id.is_(None))
    ), usage


def _sort_column(key: str, usage: Any) -> ColumnElement[Any]:
    columns: dict[str, Any] = {
        "created_at": AgentTask.created_at,
        "started_at": AgentTask.started_at,
        "completed_at": AgentTask.completed_at,
        "status": AgentTask.status,
        "project": Project.name,
        "input_tokens": func.coalesce(usage.c.input_tokens, 0),
        "output_tokens": func.coalesce(usage.c.output_tokens, 0),
        "cost_twd": func.coalesce(usage.c.cost_twd, 0),
    }
    column: ColumnElement[Any] = columns[key]
    return column


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


@router.get(
    "/ai/tasks",
    response_model=SuccessResponse[list[TaskListItem]],
    responses=_errors(401, 403, 422),
)
async def list_tasks(
    _: AdminUser,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
    sort: Annotated[str, Query(description="欄位名稱，前面加 - 為由大到小")] = "-created_at",
    status: Annotated[TaskStatus | None, Query()] = None,
    project_id: uuid.UUID | None = None,
    agent_code: Annotated[
        str | None, Query(max_length=50, description="父任務或任一階段的 Agent 代碼")
    ] = None,
    created_from: Annotated[
        datetime | None, Query(alias="from", description="建立時間起（含），ISO 8601")
    ] = None,
    created_to: Annotated[
        datetime | None, Query(alias="to", description="建立時間迄（含），ISO 8601")
    ] = None,
) -> SuccessResponse[list[TaskListItem]]:
    """全部父任務：專案、發起人、目前階段 Agent、狀態、開始／結束、Token、成本。"""
    descending = sort.startswith("-")
    key = sort.lstrip("-")
    if key not in SORT_KEYS:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "不支援的排序欄位",
            details=[{"field": "sort", "allowed": list(SORT_KEYS)}],
        )
    if created_from and created_to and _aware(created_from) > _aware(created_to):
        raise AppError(
            422, ErrorCode.VALIDATION_ERROR, "起始時間不能晚於結束時間", details=[{"field": "from"}]
        )

    stmt, usage = _base_select()
    conditions: list[ColumnElement[bool]] = []
    if status is not None:
        conditions.append(AgentTask.status == status)
    if project_id is not None:
        conditions.append(AgentTask.project_id == project_id)
    if agent_code:
        child = AgentTask.__table__.alias("stage_task")
        conditions.append(
            (AgentTask.agent_code == agent_code)
            | exists().where(
                child.c.parent_task_id == AgentTask.id, child.c.agent_code == agent_code
            )
        )
    if created_from is not None:
        conditions.append(AgentTask.created_at >= _aware(created_from))
    if created_to is not None:
        conditions.append(AgentTask.created_at <= _aware(created_to))
    stmt = stmt.where(*conditions)

    total = (
        await session.scalar(
            select(func.count()).select_from(
                select(AgentTask.id)
                .where(AgentTask.parent_task_id.is_(None), *conditions)
                .subquery()
            )
        )
        or 0
    )
    column = _sort_column(key, usage)
    ordering = column.desc().nulls_last() if descending else column.asc().nulls_last()
    rows = (
        await session.execute(
            stmt.order_by(ordering, AgentTask.created_at.desc(), AgentTask.id)
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
    ).all()

    parent_ids = [row[0].id for row in rows]
    children: dict[uuid.UUID, list[AgentTask]] = {pid: [] for pid in parent_ids}
    if parent_ids:
        found = await session.scalars(
            select(AgentTask)
            .where(AgentTask.parent_task_id.in_(parent_ids))
            .order_by(AgentTask.order_index, AgentTask.created_at)
        )
        for child_task in found:
            assert child_task.parent_task_id is not None  # noqa: S101
            children[child_task.parent_task_id].append(child_task)
    return SuccessResponse(
        data=[_to_item(row, children[row[0].id]) for row in rows],
        meta={"page": page, "page_size": page_size, "total": total},
    )


@router.get(
    "/ai/tasks/{task_id}/overview",
    response_model=SuccessResponse[TaskListItem],
    responses=_errors(401, 403, 404),
)
async def get_task_overview(
    task_id: uuid.UUID, _: AdminUser, session: SessionDep
) -> SuccessResponse[TaskListItem]:
    """任務明細頁表頭：同列表的一列；`{id}` 可以是父任務或子任務。"""
    task = await session.get(AgentTask, task_id)
    if task is not None and task.parent_task_id is not None:
        task = await session.get(AgentTask, task.parent_task_id)
    if task is None:
        raise not_found(_TASK_NOT_FOUND)
    stmt, _usage = _base_select()
    row = (await session.execute(stmt.where(AgentTask.id == task.id))).one()
    return SuccessResponse(data=_to_item(row, await tasks.load_children(session, task.id)))
