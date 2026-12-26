"""Agent 任務：建立任務樹、狀態轉換、序列化。api（建立）與 worker（執行）共用。

狀態轉換一律經 `transition()`（依 `jb_one_agents.orchestrator.TRANSITIONS` 檢查），呼叫端在同一個
交易裡用 `task_events.record_event` 寫事件，commit 後 `publish_events` 推播。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Agent, AgentExecution, AgentTask, Conversation, Specification, TaskEvent
from app.schemas.tasks import (
    ExecutionData,
    KnowledgeLogHit,
    SpecificationData,
    SpecificationItem,
    TaskData,
    TaskError,
    TaskUsage,
)
from app.services.task_events import record_event
from jb_one_agents.agents import DOCUMENT_FILENAMES, agent_for_stage
from jb_one_agents.orchestrator import (
    DOCUMENTS_WAITING_REASON,
    TERMINAL_STATUSES,
    TaskPlan,
    check_transition,
)

DEFAULT_BUDGET_TOKENS = 100_000
DEFAULT_TIMEOUT_SECONDS = 600


def money(value: Decimal | None) -> float:
    return float((value or Decimal(0)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def now() -> datetime:
    return datetime.now(UTC)


# ---- 建立 ----


def estimated_steps(plan: TaskPlan) -> int:
    total = 0
    for stage in plan.runnable_stages:
        definition = agent_for_stage(stage.stage)
        total += len(definition.steps) if definition else 1
    return total


async def agents_by_code(session: AsyncSession, codes: Sequence[str]) -> dict[str, Agent]:
    rows = await session.scalars(select(Agent).where(Agent.code.in_(list(codes))))
    return {agent.code: agent for agent in rows}


def build_task_tree(
    plan: TaskPlan,
    agents: dict[str, Agent],
    *,
    project_id: uuid.UUID,
    conversation_id: uuid.UUID,
    created_by: uuid.UUID,
    task_input: dict[str, Any],
) -> tuple[AgentTask, list[AgentTask]]:
    """依計畫建父任務與全部階段子任務（尚未 add 到 session）。

    預算、逾時、重試取自 `agents` 設定。
    """
    children: list[AgentTask] = []
    parent_id = uuid.uuid4()
    for stage in plan.stages:
        agent = agents.get(stage.agent_code)
        children.append(
            AgentTask(
                id=uuid.uuid4(),
                project_id=project_id,
                conversation_id=conversation_id,
                parent_task_id=parent_id,
                agent_id=agent.id if agent else None,
                agent_code=stage.agent_code,
                created_by=created_by,
                task_type=stage.stage,
                stage=stage.stage,
                name=stage.name,
                order_index=stage.order_index,
                implemented=stage.implemented,
                status=stage.initial_status,
                input={"stage": stage.stage},
                budget_tokens=agent.token_budget if agent else DEFAULT_BUDGET_TOKENS,
                timeout_seconds=agent.timeout_seconds if agent else DEFAULT_TIMEOUT_SECONDS,
                max_retries=agent.max_retries if agent else 0,
                retry_count=0,
                cancel_requested=False,
            )
        )
    orchestrator = agents.get(plan.agent_code)
    # 預算與逾時只加總 worker 會執行的階段（程式碼階段 implemented=True 但這一版不執行，#52）
    runnable_keys = {s.stage for s in plan.runnable_stages}
    runnable = [c for c in children if c.stage in runnable_keys]
    parent = AgentTask(
        id=parent_id,
        project_id=project_id,
        conversation_id=conversation_id,
        parent_task_id=None,
        agent_id=orchestrator.id if orchestrator else None,
        agent_code=plan.agent_code,
        created_by=created_by,
        task_type=plan.task_type,
        stage=None,
        name="AI 生成",
        order_index=0,
        implemented=True,
        status="queued",
        input=task_input,
        budget_tokens=sum(c.budget_tokens for c in runnable) or DEFAULT_BUDGET_TOKENS,
        timeout_seconds=sum(c.timeout_seconds for c in runnable) or DEFAULT_TIMEOUT_SECONDS,
        max_retries=orchestrator.max_retries if orchestrator else 0,
        retry_count=0,
        cancel_requested=False,
    )
    return parent, children


# ---- 狀態 ----


def transition(
    task: AgentTask,
    target: str,
    *,
    at: datetime | None = None,
    error: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
) -> str:
    """檢查並套用狀態轉換；回傳原狀態。失敗原因同時寫 `error` 與 `result.error`。"""
    previous = task.status
    check_transition(previous, target)
    moment = at or now()
    task.status = target
    if target == "running" and task.started_at is None:
        task.started_at = moment
    if target in TERMINAL_STATUSES:
        task.completed_at = moment
    if result is not None:
        task.result = result
    if error is not None:
        task.error = error
        task.result = {**(task.result or {}), "error": error}
    return previous


def queue_position(task: AgentTask) -> int | None:
    """併發上限排隊中的位置（#29，worker 寫在 `result.queue_position`）；沒有在排隊時為 None。"""
    if task.status != "queued" or not task.result:
        return None
    value = task.result.get("queue_position")
    return value if isinstance(value, int) else None


def waiting_reason(task: AgentTask) -> str | None:
    """`waiting_user` 時 worker 寫在 `result.waiting_reason` 的等待原因（#86）；其他狀態為 None。"""
    if task.status != "waiting_user" or not task.result:
        return None
    value = task.result.get("waiting_reason")
    return value if isinstance(value, str) else None


def task_status_payload(task: AgentTask) -> dict[str, Any]:
    return {
        "task_id": task.id,
        "parent_task_id": task.parent_task_id,
        "conversation_id": task.conversation_id,
        "stage": task.stage,
        "status": task.status,
        "error": task.error,
        "queue_position": queue_position(task),
        "waiting_reason": waiting_reason(task),
    }


def stage_payload(task: AgentTask) -> dict[str, Any]:
    return {
        "task_id": task.id,
        "parent_task_id": task.parent_task_id,
        "conversation_id": task.conversation_id,
        "stage": task.stage,
        "agent_code": task.agent_code,
        "name": task.name,
        "order_index": task.order_index,
        "status": task.status,
        "error": task.error,
    }


# ---- 查詢與序列化 ----


async def load_children(session: AsyncSession, parent_id: uuid.UUID) -> list[AgentTask]:
    rows = await session.scalars(
        select(AgentTask)
        .where(AgentTask.parent_task_id == parent_id)
        .order_by(AgentTask.order_index, AgentTask.created_at)
    )
    return list(rows)


async def usage_by_task(
    session: AsyncSession, task_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int, Decimal]]:
    if not task_ids:
        return {}
    rows = await session.execute(
        select(
            AgentExecution.task_id,
            func.coalesce(func.sum(AgentExecution.token_input), 0),
            func.coalesce(func.sum(AgentExecution.token_output), 0),
            func.coalesce(func.sum(AgentExecution.cost_twd), 0),
        )
        .where(AgentExecution.task_id.in_(list(task_ids)))
        .group_by(AgentExecution.task_id)
    )
    return {
        task_id: (int(tokens_in), int(tokens_out), Decimal(cost))
        for task_id, tokens_in, tokens_out, cost in rows.all()
    }


async def last_event_id(session: AsyncSession, task_ids: Sequence[uuid.UUID]) -> int | None:
    value = await session.scalar(
        select(func.max(TaskEvent.id)).where(TaskEvent.task_id.in_(list(task_ids)))
    )
    return None if value is None else int(value)


def _task_data(
    task: AgentTask, usage: tuple[int, int, Decimal], children: list[TaskData]
) -> TaskData:
    return TaskData(
        id=task.id,
        project_id=task.project_id,
        conversation_id=task.conversation_id,
        parent_task_id=task.parent_task_id,
        agent_code=task.agent_code,
        task_type=task.task_type,
        stage=task.stage,
        name=task.name,
        order_index=task.order_index,
        implemented=task.implemented,
        status=task.status,
        error=TaskError.model_validate(task.error) if task.error else None,
        result=task.result,
        budget_tokens=task.budget_tokens,
        timeout_seconds=task.timeout_seconds,
        max_retries=task.max_retries,
        retry_count=task.retry_count,
        cancel_requested=task.cancel_requested,
        created_by=task.created_by,
        created_at=task.created_at,
        started_at=task.started_at,
        completed_at=task.completed_at,
        usage=TaskUsage(input_tokens=usage[0], output_tokens=usage[1], cost_twd=money(usage[2])),
        children=children,
    )


async def serialize_tree(session: AsyncSession, task: AgentTask) -> TaskData:
    """任務與其子任務；父任務的 usage 是自己加全部子任務的合計。"""
    children = await load_children(session, task.id)
    ids = [task.id, *(c.id for c in children)]
    usage = await usage_by_task(session, ids)
    zero = (0, 0, Decimal(0))
    child_data = [_task_data(c, usage.get(c.id, zero), []) for c in children]
    total = (
        sum(usage.get(i, zero)[0] for i in ids),
        sum(usage.get(i, zero)[1] for i in ids),
        sum((usage.get(i, zero)[2] for i in ids), Decimal(0)),
    )
    data = _task_data(task, total, child_data)
    data.last_event_id = await last_event_id(session, ids)
    return data


def serialize_execution(execution: AgentExecution, stage: str | None) -> ExecutionData:
    return ExecutionData(
        id=execution.id,
        task_id=execution.task_id,
        stage=stage,
        agent_code=execution.agent_code,
        attempt=execution.attempt,
        model_name=execution.model_name,
        token_input=execution.token_input,
        token_output=execution.token_output,
        cost_twd=money(execution.cost_twd),
        engine_version=execution.engine_version,
        status=execution.status,
        log=list(execution.log or []),
        started_at=execution.started_at,
        completed_at=execution.completed_at,
    )


def knowledge_hits_from_log(log: list[dict[str, Any]]) -> list[KnowledgeLogHit]:
    """從（已清理的）執行日誌整理檢索到的知識文件：同一份文件取最高分，分數高的在前。"""
    best: dict[str, KnowledgeLogHit] = {}
    for entry in log:
        if entry.get("type") != "tool" or entry.get("tool") != "knowledge_search":
            continue
        hits = entry.get("hits")
        for raw in hits if isinstance(hits, list) else []:
            if not isinstance(raw, dict):
                continue
            try:
                hit = KnowledgeLogHit(
                    document_id=str(raw["document_id"]),
                    chunk_id=str(raw["chunk_id"]),
                    title=str(raw.get("title") or ""),
                    score=float(raw["score"]),
                )
            except (KeyError, TypeError, ValueError):
                continue
            current = best.get(hit.document_id)
            if current is None or hit.score > current.score:
                best[hit.document_id] = hit
    return sorted(best.values(), key=lambda h: h.score, reverse=True)


def specification_item(spec: Specification) -> SpecificationItem:
    return SpecificationItem(
        id=spec.id,
        project_id=spec.project_id,
        conversation_id=spec.conversation_id,
        source_task_id=spec.source_task_id,
        document_type=spec.document_type,
        filename=DOCUMENT_FILENAMES.get(spec.document_type, spec.document_type),
        version=spec.version,
        status=spec.status,
        supersedes_id=spec.supersedes_id,
        confirmed_at=spec.confirmed_at,
        confirmed_by=spec.confirmed_by,
        created_at=spec.created_at,
    )


def specification_data(spec: Specification) -> SpecificationData:
    return SpecificationData(
        **specification_item(spec).model_dump(),
        content=spec.content,
        structured=spec.structured,
    )


# ---- 建置通過、待合併（#53）----

# 父任務 result 的標記：Project Owner 已確認服務合約（#52）
CONTRACT_CONFIRMED = "confirmed"
# 父任務 result.code_status：程式碼階段全部通過建置與檢查，停在 queued 等合併與部署（#53；#54 接手）
AWAITING_MERGE = "awaiting_merge"


def held_for_code_generation(task: AgentTask) -> bool:
    """建置通過、待合併：父任務停在 queued 等下一個 Agent（P4-f），不算進行中。

    （#52 時是「合約已確認、等程式碼生成」；#53 起合約確認後就交給 worker 執行，只有待合併才停住。）
    """
    return (
        task.parent_task_id is None
        and task.status == "queued"
        and (task.result or {}).get("code_status") == AWAITING_MERGE
    )


def not_held_for_code_generation() -> ColumnElement[bool]:
    """SQL 條件：排除 `held_for_code_generation` 的父任務（計數、忙碌判斷用）。"""
    return or_(
        AgentTask.status != "queued",
        func.coalesce(AgentTask.result["code_status"].astext, "") != AWAITING_MERGE,
    )


async def held_parents(session: AsyncSession, conversation_id: uuid.UUID) -> list[AgentTask]:
    """對話裡建置通過、待合併的父任務（鎖定）。"""
    rows = await session.scalars(
        select(AgentTask)
        .where(
            AgentTask.conversation_id == conversation_id,
            AgentTask.parent_task_id.is_(None),
            AgentTask.status == "queued",
            AgentTask.result["code_status"].astext == AWAITING_MERGE,
        )
        .with_for_update()
    )
    return list(rows)


# ---- 等待釐清與接續（#28）----


async def can_start(session: AsyncSession, parent: AgentTask) -> bool:
    """worker 可以接手的父任務：queued，或 waiting_user 且有回覆後重新排入（queued）的子任務。"""
    if parent.status == "queued":
        return True
    if parent.status != "waiting_user":
        return False
    queued = await session.scalar(
        select(func.count())
        .select_from(AgentTask)
        .where(AgentTask.parent_task_id == parent.id, AgentTask.status == "queued")
    )
    return bool(queued)


async def set_conversation_status(
    session: AsyncSession, conversation_id: uuid.UUID | None, status: str
) -> None:
    """改對話狀態（已封存的不動）。"""
    if conversation_id is None:
        return
    conversation = await session.get(Conversation, conversation_id, with_for_update=True)
    if conversation is not None and conversation.status != "archived":
        conversation.status = status


async def waiting_parent(
    session: AsyncSession, conversation_id: uuid.UUID, task_id: uuid.UUID | None = None
) -> AgentTask | None:
    """對話中等待使用者回覆的父任務（鎖定）；給 task_id 時只找那一個。"""
    stmt = select(AgentTask).where(
        AgentTask.conversation_id == conversation_id,
        AgentTask.parent_task_id.is_(None),
        AgentTask.status == "waiting_user",
    )
    if task_id is not None:
        stmt = stmt.where(AgentTask.id == task_id)
    return await session.scalar(
        stmt.order_by(AgentTask.created_at.desc()).limit(1).with_for_update()
    )


async def requeue_after_reply(session: AsyncSession, parent: AgentTask) -> list[TaskEvent]:
    """使用者回覆釐清：等待中的子任務改回 queued。

    父任務維持 waiting_user，worker 接手時才轉 running。

    父任務在確認文件閘門（`waiting_reason=confirm_documents`，#86）時，回覆＝修改需求：
    需求分析子任務 `succeeded → queued`（預算重算、結果清空），worker 重跑後產新版文件再停回閘門。
    """
    events: list[TaskEvent] = []
    if waiting_reason(parent) == DOCUMENTS_WAITING_REASON:
        from app.services.task_controls import BUDGET_FROM_ATTEMPT_KEY  # 避免循環匯入

        for child in await load_children(session, parent.id):
            if child.stage != "requirement" or child.status != "succeeded":
                continue
            last_attempt = await session.scalar(
                select(func.max(AgentExecution.attempt)).where(AgentExecution.task_id == child.id)
            )
            transition(child, "queued")
            child.result = None
            child.error = None
            child.completed_at = None
            child.input = {
                **(child.input or {}),
                BUDGET_FROM_ATTEMPT_KEY: int(last_attempt or 0) + 1,
            }
            events.append(
                await record_event(
                    session,
                    task_id=child.id,
                    project_id=child.project_id,
                    event_type="task.status",
                    payload=task_status_payload(child),
                )
            )
        return events
    for child in await load_children(session, parent.id):
        if child.status != "waiting_user":
            continue
        transition(child, "queued")
        events.append(
            await record_event(
                session,
                task_id=child.id,
                project_id=child.project_id,
                event_type="task.status",
                payload=task_status_payload(child),
            )
        )
    return events
