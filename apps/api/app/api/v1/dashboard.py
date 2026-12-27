"""`/api/v1/dashboard/summary`：Dashboard 只顯示有資料來源的數字。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.core.logging import get_logger
from app.core.permissions import AUDITOR, DEPARTMENT_ADMIN, IT_ADMIN, SYSTEM_ADMIN
from app.models import AgentTask, Conversation, Project, ProjectMember, User
from app.schemas.common import SuccessResponse
from app.schemas.ops import LastBackup
from app.schemas.project import AiTasks7d, DashboardSummary
from app.services import agent_tasks as tasks
from app.services.backups import latest_finished_run
from app.services.dashboard_apps import app_figures
from app.services.ops_overview import incident_counts
from app.services.project_scope import ARCHIVED, build_scope, visible_projects
from app.services.runtime_inbox import (
    DASHBOARD_TIMEOUT_SECONDS,
    RuntimeInboxError,
    default_environment,
    fetch_inbox,
    my_apps_count,
)
from jb_one_llm import AIGateway

logger = get_logger(__name__)

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

# `users.read` 也發給 Developer、Project Owner（加專案成員要查人），他們不是管理者，
# 所以「使用者數」同時要求下列管理角色。
_USER_COUNT_ROLES = frozenset({SYSTEM_ADMIN, IT_ADMIN, DEPARTMENT_ADMIN, AUDITOR})


@router.get(
    "/summary", response_model=SuccessResponse[DashboardSummary], response_model_exclude_unset=True
)
async def summary(
    request: Request, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[DashboardSummary]:
    """Dashboard 數字；沒有資料來源或沒有權限的欄位整個不出現（不是 0、不是 null）。

    - `projects_count`：我看得到、未封存的專案數（所有人）。
    - `users_count`：只有管理者。
    - `ai_tasks_running`、`conversations_waiting_me`：有 `conversations.read` 的人。前者是我看得到
      的專案裡排隊或執行中的任務（父任務），後者是我是成員且狀態為 waiting_user 的對話。
    - `ai_cost_month_twd`、`ai_budget_pct`、`ai_tasks_7d`：只有 `ai.usage.read`（管理者）。
    - `last_backup`：有 `ops.backups.read` 且至少有一筆結束的備份（#46）。
    - `open_incidents`：有 `ops.incidents.read` 的人，未關閉異常數（依嚴重度，0 筆也回，#56）。
    - `qa_pass_rate_month`、`deployments_month`、`rollbacks_month`：我看得到的應用的本月數字
      （台灣時間，見 `services.dashboard_apps`）；一個應用都看不到時三個欄位都不出現（P5-f #78）。
    - `approvals_waiting_me`、`my_apps_count`：所有人，經 runtime 內部介面取得（#84）；runtime
      沒設定或暫時不可用時兩個欄位都不出現。待簽只算正式環境（沒有任何已發布的應用時算測試環境）；
      我的應用的規則見 `services.runtime_inbox`（P5-e1 #139）。
    """
    scope = await build_scope(session, current)
    visible = visible_projects(scope).where(Project.status != ARCHIVED)
    projects_count = await session.scalar(select(func.count()).select_from(visible.subquery())) or 0
    data = DashboardSummary(projects_count=projects_count)

    if current.has("users.read") and set(current.roles) & _USER_COUNT_ROLES:
        users = select(func.count()).select_from(User).where(User.status == "active")
        if not scope.sees_all:
            users = users.where(User.department_id.in_(scope.department_ids))
        data.users_count = await session.scalar(users) or 0

    if current.has("conversations.read"):
        running = (
            select(func.count())
            .select_from(AgentTask)
            .where(
                AgentTask.parent_task_id.is_(None),
                AgentTask.status.in_(_RUNNING_STATUSES),
                # 合約已確認、等待程式碼生成的任務沒有在跑（#52）
                tasks.not_held_for_code_generation(),
                AgentTask.project_id.in_(visible_projects(scope).with_only_columns(Project.id)),
            )
        )
        data.ai_tasks_running = await session.scalar(running) or 0
        waiting = (
            select(func.count())
            .select_from(Conversation)
            .join(ProjectMember, ProjectMember.project_id == Conversation.project_id)
            .where(
                ProjectMember.user_id == current.user.id,
                Conversation.status == "waiting_user",
            )
        )
        data.conversations_waiting_me = await session.scalar(waiting) or 0

    if current.has("ai.usage.read"):
        await _fill_ai_admin_figures(request, session, data)

    if current.has("ops.backups.read"):
        backup = await latest_finished_run(session)
        if backup is not None:
            data.last_backup = LastBackup.model_validate(backup)

    if current.has("ops.incidents.read"):
        data.open_incidents = await incident_counts(session)

    figures = await app_figures(session, current)
    if figures is not None:
        data.qa_pass_rate_month = figures.qa_pass_rate_month
        data.deployments_month = figures.deployments_month
        data.rollbacks_month = figures.rollbacks_month

    try:
        inbox = await fetch_inbox(
            request,
            current.user.id,
            limit=0,
            environment=await default_environment(session),
            request_timeout=DASHBOARD_TIMEOUT_SECONDS,
        )
        apps_count = await my_apps_count(
            request, session, current.user.id, inbox, request_timeout=DASHBOARD_TIMEOUT_SECONDS
        )
    except RuntimeInboxError as exc:
        logger.info("dashboard_inbox_unavailable", error_code=exc.code)
    else:
        data.approvals_waiting_me = inbox.pending_total
        data.my_apps_count = apps_count
    # response_model_exclude_unset 會連 `success`、`meta` 的預設值一起剔掉，前端 api-client 以
    # `success === true` 判斷格式，所以這兩個欄位要明確設定
    return SuccessResponse(success=True, data=data, meta={})


_RUNNING_STATUSES = ("queued", "running")
_TASKS_WINDOW = timedelta(days=7)


async def _fill_ai_admin_figures(
    request: Request, session: AsyncSession, data: DashboardSummary
) -> None:
    """管理者的 AI 數字：本月成本與上限百分比（Gateway 用量）、近 7 日成功／失敗任務。"""
    try:
        gateway: AIGateway = request.app.state.ai_gateway
        usage = await gateway.monthly_usage()
    except Exception:
        # 用量來源（Redis）暫時不可用時整組成本欄位不顯示，不讓 Dashboard 其他數字跟著失敗
        logger.exception("dashboard_ai_usage_unavailable")
    else:
        data.ai_cost_month_twd = float(
            usage.usage.cost_twd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        )
        data.ai_budget_pct = usage.percent

    since = datetime.now(UTC) - _TASKS_WINDOW
    rows = await session.execute(
        select(AgentTask.status, func.count())
        .where(
            AgentTask.parent_task_id.is_(None),
            AgentTask.status.in_(("succeeded", "failed")),
            AgentTask.completed_at >= since,
        )
        .group_by(AgentTask.status)
    )
    counts = {status: count for status, count in rows.all()}
    data.ai_tasks_7d = AiTasks7d(
        succeeded=counts.get("succeeded", 0), failed=counts.get("failed", 0)
    )
