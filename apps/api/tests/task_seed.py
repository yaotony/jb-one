"""直接在資料庫建立任務樹與執行紀錄（不經 worker），給任務管理列表、日誌、Dashboard 測試用。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models import AgentExecution, AgentTask, Conversation

STAGE_NAMES = {"requirement": ("A02", "需求分析"), "architecture": ("A03", "架構設計")}


@dataclass
class SeededTask:
    parent_id: uuid.UUID
    requirement_id: uuid.UUID
    architecture_id: uuid.UUID
    conversation_id: uuid.UUID


@dataclass
class ExecutionSpec:
    stage: str = "requirement"
    token_input: int = 0
    token_output: int = 0
    cost_twd: str = "0"
    model_name: str | None = "claude-sonnet-4-5"
    status: str = "succeeded"
    attempt: int = 1
    log: list[dict[str, Any]] = field(default_factory=list)


async def seed_task(
    database_url: str,
    *,
    project_id: uuid.UUID,
    created_by: uuid.UUID,
    status: str = "succeeded",
    created_at: datetime | None = None,
    completed_at: datetime | None = None,
    executions: list[ExecutionSpec] | None = None,
    result: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    conversation_status: str = "open",
) -> SeededTask:
    """父任務（A01）＋兩個階段子任務（需求分析可執行、架構設計未實作）。"""
    created = created_at or datetime.now(UTC)
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            conversation = Conversation(
                project_id=project_id,
                title="測試對話",
                status=conversation_status,
                created_by=created_by,
            )
            session.add(conversation)
            await session.flush()
            parent = AgentTask(
                project_id=project_id,
                conversation_id=conversation.id,
                agent_code="A01",
                created_by=created_by,
                task_type="generate",
                name="AI 生成",
                status=status,
                input={},
                result=result,
                error=error,
                budget_tokens=100_000,
                timeout_seconds=600,
                max_retries=2,
                started_at=created if status != "queued" else None,
                completed_at=completed_at,
            )
            session.add(parent)
            await session.flush()
            children: dict[str, AgentTask] = {}
            for index, (stage, (code, name)) in enumerate(STAGE_NAMES.items()):
                implemented = stage == "requirement"
                child = AgentTask(
                    project_id=project_id,
                    conversation_id=conversation.id,
                    parent_task_id=parent.id,
                    agent_code=code,
                    created_by=created_by,
                    task_type=stage,
                    stage=stage,
                    name=name,
                    order_index=index + 1,
                    implemented=implemented,
                    status=status if implemented else "not_implemented",
                    input={},
                    budget_tokens=50_000,
                    timeout_seconds=300,
                    max_retries=0,
                )
                session.add(child)
                children[stage] = child
            await session.flush()
            for spec in executions or []:
                session.add(
                    AgentExecution(
                        task_id=children[spec.stage].id,
                        attempt=spec.attempt,
                        agent_code=children[spec.stage].agent_code,
                        model_name=spec.model_name,
                        token_input=spec.token_input,
                        token_output=spec.token_output,
                        cost_twd=Decimal(spec.cost_twd),
                        engine_version="test-engine-1",
                        log=spec.log,
                        status=spec.status,
                    )
                )
            await session.commit()
            # created_at 由 server_default 產生；要固定時間就回頭改
            if created_at is not None:
                for task in (parent, *children.values()):
                    task.created_at = created
                await session.commit()
            return SeededTask(
                parent.id, children["requirement"].id, children["architecture"].id, conversation.id
            )
    finally:
        await engine.dispose()
