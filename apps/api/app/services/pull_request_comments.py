"""Owner 對 AI 開的 PR 留意見 → 該服務 Agent 的修改指令（#53）。

`POST /services/{service_id}/pull-requests/{pr_number}/comments`：

1. 找出開這個 PR 的 AI 任務：這個服務、這個 PR 編號、帶 task_id 的最近一次建置 → 程式碼階段子任務
   （backend／frontend）→ 父任務。找不到（手動開的 PR）回 404。
2. 父任務必須是「建置通過、待合併」（queued＋`code_status=awaiting_merge`）或 failed（例如自動修正
   輪數用完、需要人處理）；正在執行或已結束（取消、接管、成功）回 409。
3. 意見先留言到 Gitea 的 PR（平台的管理 token；失敗回 503，任務不動）。
4. 意見寫進該階段子任務的 `input.revisions`（pending），該階段與建置與檢查階段（以及其他 failed 的
   程式碼階段）改回 queued，父任務回 queued（拿掉待合併標記）並寫系統訊息。
   呼叫端 commit 後交給 worker：
   Agent 依意見修改（新 commit）→ 重跑建置與檢查（含自動修正）→ 再次停在待合併。

鎖定順序：父任務 → 子任務（與取消、回覆一致）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import AgentExecution, AgentTask, CodeServiceBuild, TaskEvent
from app.schemas.common import ErrorCode
from app.services import agent_tasks as tasks
from app.services import task_controls as controls
from app.services.code_services import ServiceAccess
from jb_one_agents.orchestrator import CODE_STAGE_KEYS, STAGES_BY_KEY
from jb_one_git import GitClient, GitError

REVISIONS_KEY = "revisions"
BUILD_STAGE = "build"
_RUNNING = "AI 正在處理這個任務，請等它停下來（待合併或失敗）後再留意見"
_FINISHED = "這個 AI 任務已經結束，無法再由 AI 修改；請直接在 Gitea 修改這個分支"


@dataclass(frozen=True)
class RevisionRequest:
    parent: AgentTask
    stage: AgentTask
    revision_id: str
    comment_id: int
    events: list[TaskEvent]


async def _source_build(
    session: AsyncSession, service_id: uuid.UUID, pr_number: int
) -> CodeServiceBuild | None:
    build: CodeServiceBuild | None = await session.scalar(
        select(CodeServiceBuild)
        .where(
            CodeServiceBuild.service_id == service_id,
            CodeServiceBuild.pr_number == pr_number,
            CodeServiceBuild.task_id.is_not(None),
            CodeServiceBuild.trigger == "agent",
        )
        .order_by(CodeServiceBuild.created_at.desc())
        .limit(1)
    )
    return build


def _check_parent(parent: AgentTask) -> None:
    if tasks.held_for_code_generation(parent) or parent.status == "failed":
        return
    if parent.status in ("queued", "running", "waiting_user"):
        raise AppError(409, ErrorCode.CONFLICT, _RUNNING)
    raise AppError(409, ErrorCode.CONFLICT, _FINISHED)


async def _requeue(session: AsyncSession, child: AgentTask) -> TaskEvent | None:
    """succeeded／failed 的程式碼階段改回 queued（重新執行時有完整的 Token 預算）。"""
    if child.status not in ("succeeded", "failed"):
        return None
    last_attempt = await session.scalar(
        select(func.max(AgentExecution.attempt)).where(AgentExecution.task_id == child.id)
    )
    tasks.transition(child, "queued")
    child.error = None
    child.result = None
    child.completed_at = None
    child.cancel_requested = False
    child.input = {
        **(child.input or {}),
        controls.BUDGET_FROM_ATTEMPT_KEY: int(last_attempt or 0) + 1,
    }
    return await controls.status_event(session, child)


async def request_revision(
    session: AsyncSession,
    found: ServiceAccess,
    pr_number: int,
    body: str,
    *,
    author: str,
    git: GitClient,
) -> RevisionRequest:
    service = found.service
    build = await _source_build(session, service.id, pr_number)
    if build is None or build.task_id is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到 AI 任務開的這個 PR")
    peek = await session.get(AgentTask, build.task_id)
    if peek is None or peek.parent_task_id is None or peek.stage not in CODE_STAGE_KEYS:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到 AI 任務開的這個 PR")
    parent = await session.get(
        AgentTask, peek.parent_task_id, with_for_update=True, populate_existing=True
    )
    if parent is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到 AI 任務開的這個 PR")
    _check_parent(parent)
    children = list(
        await session.scalars(
            select(AgentTask)
            .where(AgentTask.parent_task_id == parent.id)
            .order_by(AgentTask.order_index)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    stage = next(c for c in children if c.id == peek.id)

    repo = found.access.application.gitea_repo
    if repo is None:
        raise AppError(409, ErrorCode.CONFLICT, "應用 repo 還沒建立完成")
    try:
        comment_id = await git.comment_pr(
            repo, pr_number, f"**{author}**（平台意見，AI 會依此修改）：\n\n{body}"
        )
    except GitError as exc:
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, exc.message) from None

    revision_id = uuid.uuid4().hex
    revision: dict[str, Any] = {
        "id": revision_id,
        "service": service.name,
        "pr_number": pr_number,
        "body": body,
        "author": author,
        "status": "pending",
        "gitea_comment_id": comment_id,
        "at": datetime.now(UTC).isoformat(),
    }
    stage.input = {
        **(stage.input or {}),
        REVISIONS_KEY: [*((stage.input or {}).get(REVISIONS_KEY) or []), revision],
    }
    events: list[TaskEvent] = []
    for child in children:
        targeted = child.id == stage.id or child.stage == BUILD_STAGE
        if child.stage in CODE_STAGE_KEYS and (targeted or child.status == "failed"):
            event = await _requeue(session, child)
            if event is not None:
                events.append(event)
    result = {
        k: v
        for k, v in (parent.result or {}).items()
        if k not in ("code_status", "error", "held_stage")
    }
    if parent.status == "failed":
        tasks.transition(parent, "queued")
        parent.error = None
        parent.completed_at = None
    parent.cancel_requested = False
    parent.result = {**result, "code_status": "revising", "revision_id": revision_id}
    events.append(await controls.status_event(session, parent))
    agent = STAGES_BY_KEY[stage.stage or ""].name
    events.append(
        await controls.post_system_message(
            session,
            parent,
            f"{author} 對 `{service.name}` 的 PR #{pr_number} 留了意見，"
            f"{agent}會依意見修改並重跑建置與品質檢查。",
        )
    )
    return RevisionRequest(parent, stage, revision_id, comment_id, events)
