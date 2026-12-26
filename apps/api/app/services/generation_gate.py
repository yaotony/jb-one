"""確認文件閘門的 continue（#86）：`POST /ai/tasks/{id}/continue` 的檢查與狀態轉換。

需求分析完成後父任務停在 `waiting_user`（`result.waiting_reason=confirm_documents`），
專案 Owner 或任務發起人確認這一版六份文件後呼叫 continue，才開始 Metadata 階段
（應用架構 → 資料模型 → UI 生成 → 流程 → 產生版本與測試部署）。

檢查順序（呼叫端負責 404 與 429，其餘在 `validate_continue`）：

1. 任務樹不存在或看不到 → 404（`ai_task_controls._locked_root`）
2. 不是專案 Owner 成員也不是任務發起人 → 403（不給 IT Admin 例外）
3. 專案已封存 → 409
4. 任務不在 `waiting_user`＋`confirm_documents` → 409
5. 這一版六份文件沒有全部 confirmed → 409（訊息含已確認 k/6）
6. 生成階段用到的 Agent 有停用 → 409
7. 本月成本已達上限 → 429（`ai_tasks.ensure_monthly_budget`）

通過後 `apply_continue` 把父任務 `waiting_user → queued`，在 `parent.input` 記下
`generation_continue`，commit 後由呼叫端交給 worker。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.errors import AppError
from app.models import Agent, AgentTask, Project, ProjectMember, Specification, TaskEvent
from app.schemas.common import ErrorCode
from app.services import agent_tasks as tasks
from app.services import task_controls as controls
from app.services.project_scope import ARCHIVED, OWNER
from jb_one_agents.orchestrator import (
    CONTINUE_INPUT_KEY,
    DOCUMENTS_WAITING_REASON,
    GENERATION_STAGE_KEYS,
    STAGES_BY_KEY,
)

FORBIDDEN_MESSAGE = "只有專案 Owner 或任務發起人可以開始生成應用"
NOT_WAITING_MESSAGE = "任務目前不在等待確認文件"
REGENERATING_MESSAGE = "AI 正在依你的修改產生新版需求文件，請等新版產出並確認後再開始生成"
DOCUMENT_COUNT = 6
CONTINUED_MESSAGE = (
    "開始生成應用（依需求文件 v{version}）：應用架構 → 資料模型 → UI 生成 → 流程，"
    "完成後自動部署到測試環境。"
)
_DROP_FROM_RESULT = ("waiting_reason", "waiting_stage", "questions")


async def _is_project_owner(
    session: AsyncSession, current: CurrentUser, project_id: uuid.UUID
) -> bool:
    role = await session.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project_id, ProjectMember.user_id == current.user.id
        )
    )
    return role == OWNER


async def _confirmed_count(session: AsyncSession, document_ids: list[uuid.UUID]) -> int:
    if not document_ids:
        return 0
    statuses = await session.scalars(
        select(Specification.status).where(Specification.id.in_(document_ids))
    )
    return sum(1 for status in statuses if status == "confirmed")


def _document_ids(result: dict[str, Any]) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    for item in result.get("documents") or []:
        try:
            ids.append(uuid.UUID(str(item.get("id"))))
        except (ValueError, AttributeError):
            continue
    return ids


async def _ensure_agents_enabled(session: AsyncSession) -> None:
    for stage in GENERATION_STAGE_KEYS:
        definition = STAGES_BY_KEY[stage]
        agent = await session.scalar(select(Agent).where(Agent.code == definition.agent_code))
        if agent is None or agent.status != "enabled":
            name = definition.name
            raise AppError(409, ErrorCode.CONFLICT, f"{name} Agent 目前停用，請聯絡資訊中心")


async def validate_continue(
    session: AsyncSession, current: CurrentUser, parent: AgentTask
) -> int | None:
    """檢查 403／409（呼叫端已處理 404、之後處理 429）；回傳這一版文件的版本號。"""
    assert parent.project_id is not None  # noqa: S101 - generate 任務一定有專案
    if parent.created_by != current.user.id and not await _is_project_owner(
        session, current, parent.project_id
    ):
        raise AppError(403, ErrorCode.FORBIDDEN, FORBIDDEN_MESSAGE)
    project = await session.get(Project, parent.project_id)
    if project is not None and project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能開始生成應用")
    result = parent.result or {}
    if parent.status != "waiting_user" or result.get("waiting_reason") != DOCUMENTS_WAITING_REASON:
        raise AppError(409, ErrorCode.CONFLICT, NOT_WAITING_MESSAGE)
    children = await tasks.load_children(session, parent.id)
    if any(c.stage == "requirement" and c.status in ("queued", "running") for c in children):
        # 閘門期間回覆了修改意見，需求分析正在重產新版文件
        raise AppError(409, ErrorCode.CONFLICT, REGENERATING_MESSAGE)
    version = result.get("documents_version")
    confirmed = await _confirmed_count(session, _document_ids(result))
    if confirmed < DOCUMENT_COUNT:
        raise AppError(
            409,
            ErrorCode.CONFLICT,
            f"請先確認需求文件 v{version} 的 {DOCUMENT_COUNT} 份文件"
            f"（已確認 {confirmed}/{DOCUMENT_COUNT}）",
        )
    await _ensure_agents_enabled(session)
    return version if isinstance(version, int) else None


async def apply_continue(
    session: AsyncSession, current: CurrentUser, parent: AgentTask, documents_version: int | None
) -> list[TaskEvent]:
    """父任務 `waiting_user → queued`、記下 continue、對話出現系統訊息（呼叫端之後 commit）。"""
    moment = tasks.now()
    parent.input = {
        **(parent.input or {}),
        CONTINUE_INPUT_KEY: {
            "at": moment.isoformat(),
            "by": str(current.user.id),
            "documents_version": documents_version,
        },
    }
    result = {k: v for k, v in (parent.result or {}).items() if k not in _DROP_FROM_RESULT}
    result["generation_status"] = "continued"
    tasks.transition(parent, "queued", at=moment, result=result)
    return [
        await controls.status_event(session, parent),
        await controls.post_system_message(
            session, parent, CONTINUED_MESSAGE.format(version=documents_version)
        ),
    ]
