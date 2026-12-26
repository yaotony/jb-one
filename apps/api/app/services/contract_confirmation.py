"""服務合約的確認（#52）：`POST /specifications/{id}/confirm` 遇到 `service_contract` 時用。

權限：專案的 owner 成員，或具 `contracts.confirm` 且可寫入該專案的管理者（System Admin、IT Admin）；
其他人（含一般成員）403。

確認時若產出這份合約的架構設計子任務正在 `waiting_user` 等它：

1. 子任務 `waiting_user → succeeded`（result 記下合約與確認者，拿掉 checkpoint），
   推 `stage.completed`；
2. 程式碼階段（資料庫設計、後端、前端、建置與檢查、測試環境部署）維持 `queued`；
3. 父任務 `waiting_user → queued`（`result.contract_status="confirmed"`、
   `code_stages="queued"`），
   推 `task.status`，對話狀態改回 open 並寫一則系統訊息。呼叫端 commit 後把父任務交給 worker
   （`POST /specifications/{id}/confirm`），依序執行程式碼階段（#53）。

子任務等的是另一版合約時回 409（請確認最新版）；合約正在依修改意見重產（子任務 queued／running）、
或 worker 剛把子任務轉 waiting_user 還沒彙總父任務時也回 409。任務已經結束（例如取消）時只確認
文件本身。鎖定順序：spec → 父任務 → 子任務（與回覆、取消一樣先父後子）。

程式碼階段全部通過後父任務停在「建置通過、待合併」（queued＋`code_status=awaiting_merge`）時
不算進行中（`agent_tasks.held_for_code_generation`）：同一段對話送出新需求會把它取消
（`POST /ai/generate`；PR 保留），Dashboard 也不把它算成執行中。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AgentTask, Project, Specification, TaskEvent
from app.schemas.common import ErrorCode
from app.services import agent_tasks as tasks
from app.services import task_controls as controls
from app.services.events import emit_task_outcome
from app.services.project_scope import OWNER, ProjectScope
from app.services.task_events import publish_events, record_event
from app.services.task_failures import QUEUE_UNAVAILABLE, failure
from jb_one_agents.agents import SERVICE_CONTRACT
from jb_one_agents.agents.architect import CONTRACT_WAITING_REASON
from jb_one_agents.orchestrator import CODE_STAGE_KEYS, STAGES_BY_KEY

logger = get_logger(__name__)

CONTRACT_PERMISSION = "contracts.confirm"
CONTRACT_FORBIDDEN = "只有專案 Owner 可以確認服務合約"
ARCHITECTURE_STAGE = "architecture"
CONFIRMED_MESSAGE = (
    "服務合約 v{version} 已確認，開始進入程式碼階段（{stages}）。"
    "每個服務會在應用 repo 開一個 PR，建置與品質檢查通過後停在「待合併」。"
)
_DROP_FROM_RESULT = ("waiting_stage", "waiting_reason", "questions", "checkpoint")


def is_contract(spec: Specification) -> bool:
    return spec.document_type == SERVICE_CONTRACT


def can_confirm_contract(
    current: CurrentUser, scope: ProjectScope, project: Project, membership_role: str | None
) -> bool:
    """專案 owner 成員一律可以；其他人要有 `contracts.confirm` 而且可寫入這個專案。"""
    if membership_role == OWNER:
        return True
    return current.has(CONTRACT_PERMISSION) and scope.can_write(project, membership_role)


async def _lock_task_pair(
    session: AsyncSession, spec: Specification
) -> tuple[AgentTask, AgentTask] | None:
    """產出這份合約的架構設計子任務與它的父任務；先鎖父任務再鎖子任務（與回覆、取消同順序）。"""
    if spec.source_task_id is None:
        return None
    peek = await session.get(AgentTask, spec.source_task_id)
    if peek is None or peek.stage != ARCHITECTURE_STAGE or peek.parent_task_id is None:
        return None
    parent = await session.get(
        AgentTask, peek.parent_task_id, with_for_update=True, populate_existing=True
    )
    child = await session.get(AgentTask, peek.id, with_for_update=True, populate_existing=True)
    if parent is None or child is None:
        return None
    return parent, child


def _check_waiting(spec: Specification, parent: AgentTask, child: AgentTask) -> bool:
    """子任務是否正在等這份合約；等別版、正在重產、或狀態更新到一半時 409。"""
    if child.status in ("queued", "running"):
        raise AppError(
            409, ErrorCode.CONFLICT, "AI 正在依修改意見產生新版合約，請等新版產出後再確認"
        )
    if child.status != "waiting_user":
        return False
    result = child.result or {}
    if result.get("waiting_reason") != CONTRACT_WAITING_REASON:
        return False
    if result.get("contract_id") != str(spec.id):
        waiting_version = result.get("contract_version")
        raise AppError(
            409,
            ErrorCode.CONFLICT,
            f"任務正在等待確認服務合約 v{waiting_version}，請確認最新版",
        )
    if parent.status != "waiting_user":
        # worker 剛把子任務轉 waiting_user、還沒彙總父任務的空窗
        raise AppError(409, ErrorCode.CONFLICT, "任務狀態正在更新，請稍候再確認")
    return True


def _code_stage_names() -> str:
    return "、".join(STAGES_BY_KEY[key].name for key in STAGES_BY_KEY if key in CODE_STAGE_KEYS)


async def advance_task(
    session: AsyncSession, spec: Specification, current: CurrentUser
) -> tuple[AgentTask | None, list[TaskEvent]]:
    """確認合約後讓等待中的任務離開 waiting_user（呼叫端已鎖定並確認了 spec；之後 commit）。"""
    pair = await _lock_task_pair(session, spec)
    if pair is None:
        return None, []
    parent, child = pair
    if not _check_waiting(spec, parent, child):
        return None, []
    moment = tasks.now()
    child_result: dict[str, Any] = {
        k: v for k, v in (child.result or {}).items() if k not in _DROP_FROM_RESULT
    }
    child_result.update(
        {
            "summary": f"服務合約 v{spec.version} 已確認",
            "contract_id": str(spec.id),
            "contract_version": spec.version,
            "contract_status": "confirmed",
            "confirmed_by": str(current.user.id),
        }
    )
    tasks.transition(child, "succeeded", at=moment, result=child_result)
    stage_payload = tasks.stage_payload(child)
    stage_payload["result"] = child.result
    events: list[TaskEvent] = [
        await record_event(
            session,
            task_id=child.id,
            project_id=child.project_id,
            event_type="stage.completed",
            payload=stage_payload,
        )
    ]
    children = await tasks.load_children(session, parent.id)
    parent_result: dict[str, Any] = {
        k: v for k, v in (parent.result or {}).items() if k not in _DROP_FROM_RESULT
    }
    parent_result.update(
        {
            "stages": {c.stage: c.status for c in children if c.implemented},
            "contract_id": str(spec.id),
            "contract_version": spec.version,
            "contract_status": tasks.CONTRACT_CONFIRMED,
            "services": child_result.get("services"),
            "code_stages": "queued",
        }
    )
    tasks.transition(parent, "queued", at=moment, result=parent_result)
    events.append(await controls.status_event(session, parent))
    events.append(
        await controls.post_system_message(
            session,
            parent,
            CONFIRMED_MESSAGE.format(version=spec.version, stages=_code_stage_names()),
        )
    )
    return parent, events


async def dispatch_code_stages(
    request: Request, session: AsyncSession, parent_id: uuid.UUID
) -> None:
    """合約確認（已 commit）後把父任務交給 worker 執行程式碼階段（#53）。

    佇列不可用時父任務 `queued → failed`（`queue_unavailable`），使用者可以按「重新執行」。
    """
    from app.services.clarification import enqueue_agent_task

    try:
        enqueue_agent_task(request, parent_id)
    except Exception:
        logger.exception("code_stage_enqueue_failed", task_id=str(parent_id))
        parent = await session.get(
            AgentTask, parent_id, with_for_update=True, populate_existing=True
        )
        if parent is None or parent.status != "queued":
            return
        error = failure(
            QUEUE_UNAVAILABLE,
            "背景工作佇列暫時無法使用，程式碼階段沒有開始；請稍後按「重新執行」",
            detail_code="AI_QUEUE_UNAVAILABLE",
        )
        tasks.transition(parent, "failed", error=error)
        await emit_task_outcome(session, parent)
        event = await controls.status_event(session, parent)
        await session.commit()
        await publish_events(request.app.state.redis.client, [event])
