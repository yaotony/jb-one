"""執行一個父任務：依 Orchestrator 逐階段跑 Agent，維護狀態機與事件。

流程（狀態機 `queued → running → waiting_user → running → succeeded | failed`）：

1. 父任務 queued → running（`task.status`）；不是 queued 就略過（Celery 重送時不重複執行）。
   例外（#28）：waiting_user 且有回覆後重新排入（queued）的子任務時接手，
   轉 running 並把對話改回 open。
2. `next_runnable()` 取下一個階段：子任務 queued → running（`stage.started`），
   建 `agent_executions`，跑 Agent（逾時＝子任務的 `timeout_seconds`）。
3. 成功 → succeeded（`stage.completed`）；失敗 → failed（`stage.failed`，`error`＝人話原因）。
4. 沒有可執行的階段時，父任務狀態由子任務彙總（`aggregate_status`），成功時對話狀態改 completed。

等待釐清（#28）：Agent 回傳 `AgentResult(waiting_user=True)` 時子任務 running → waiting_user
（`result.checkpoint` 存接續用的 LangGraph state，推 `task.status`），父任務彙總成 waiting_user、
對話狀態 waiting_user；回覆後 api 把子任務改回 queued 再排入佇列，從 checkpoint 接續。

後續票的掛勾：
- 取消：API 設 `cancel_requested=True`；後續票在 `_start_stage` 前與
  `DbAgentRuntime._prepare`（每次模型呼叫前）檢查，轉成 cancelled 並推 `task.status`。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import Agent, AgentExecution, AgentTask, Conversation, TaskEvent
from app.services import agent_tasks as tasks
from app.services.task_events import EventType, publish_events, record_event
from jb_one_agents import engine_version
from jb_one_agents.agents import AgentError, AgentResult, agent_for_stage
from jb_one_agents.orchestrator import TERMINAL_STATUSES, aggregate_status, next_runnable
from jb_one_llm import GatewayError
from jb_one_worker.agent_runtime import DbAgentRuntime, TaskSnapshot, log_entry
from jb_one_worker.runtime import WorkerResources, open_resources

logger = get_logger(__name__)


async def run_task(task_id: uuid.UUID) -> str:
    async with open_resources() as resources:
        return await TaskRunner(resources).run(task_id)


class TaskRunner:
    def __init__(self, resources: WorkerResources) -> None:
        self._res = resources

    async def _emit(
        self, session: AsyncSession, task: AgentTask, event_type: EventType, payload: dict[str, Any]
    ) -> TaskEvent:
        return await record_event(
            session,
            task_id=task.id,
            project_id=task.project_id,
            event_type=event_type,
            payload=payload,
        )

    async def _commit(self, session: AsyncSession, events: list[TaskEvent]) -> None:
        await session.commit()
        await publish_events(self._res.redis, events)

    async def run(self, task_id: uuid.UUID) -> str:
        factory = self._res.session_factory
        async with factory() as session:
            parent = await session.get(AgentTask, task_id, with_for_update=True)
            if parent is None:
                logger.warning("agent_task_missing", task_id=str(task_id))
                return "missing"
            if parent.parent_task_id is not None or not await tasks.can_start(session, parent):
                logger.info("agent_task_skipped", task_id=str(task_id), status=parent.status)
                return "skipped"
            if tasks.transition(parent, "running") == "waiting_user":
                # 使用者回覆了釐清問題：接續執行（#28）
                await tasks.set_conversation_status(session, parent.conversation_id, "open")
            event = await self._emit(
                session, parent, "task.status", tasks.task_status_payload(parent)
            )
            await self._commit(session, [event])

        while True:
            async with factory() as session:
                child = next_runnable(await tasks.load_children(session, task_id))
                child_id = None if child is None else child.id
            if child_id is None:
                break
            await self._run_stage(child_id)
        return await self._finish(task_id)

    async def _finish(self, task_id: uuid.UUID) -> str:
        async with self._res.session_factory() as session:
            parent = await session.get(AgentTask, task_id, with_for_update=True)
            assert parent is not None  # noqa: S101
            children = await tasks.load_children(session, task_id)
            final = aggregate_status([c.status for c in children])
            if final == parent.status:
                return parent.status
            failed = next((c for c in children if c.status == "failed" and c.error), None)
            result: dict[str, Any] = {
                "stages": {c.stage: c.status for c in children if c.implemented},
            }
            for c in children:
                if c.status == "succeeded" and c.result:
                    result.update({k: v for k, v in c.result.items() if k != "error"})
            if final == "waiting_user":
                result.update(_waiting_result(children))
            tasks.transition(
                parent, final, result=result, error=None if failed is None else failed.error
            )
            if final in ("succeeded", "waiting_user") and parent.conversation_id is not None:
                conversation = await session.get(
                    Conversation, parent.conversation_id, with_for_update=True
                )
                if conversation is not None and conversation.status != "archived":
                    conversation.status = "completed" if final == "succeeded" else "waiting_user"
            event = await self._emit(
                session, parent, "task.status", tasks.task_status_payload(parent)
            )
            await self._commit(session, [event])
            return final

    async def _start_stage(
        self, child_id: uuid.UUID
    ) -> tuple[TaskSnapshot, uuid.UUID, str | None, int] | None:
        async with self._res.session_factory() as session:
            child = await session.get(AgentTask, child_id, with_for_update=True)
            if child is None or child.status != "queued":
                return None
            agent = None if child.agent_id is None else await session.get(Agent, child.agent_id)
            model_name = agent.model_name if agent else None
            previous_attempt = await session.scalar(
                select(func.max(AgentExecution.attempt)).where(AgentExecution.task_id == child.id)
            )
            used = await session.scalar(
                select(
                    func.coalesce(
                        func.sum(AgentExecution.token_input + AgentExecution.token_output), 0
                    )
                ).where(AgentExecution.task_id == child.id)
            )
            tasks.transition(child, "running")
            definition = agent_for_stage(child.stage or "")
            execution = AgentExecution(
                task_id=child.id,
                attempt=int(previous_attempt or 0) + 1,
                agent_code=child.agent_code,
                model_name=model_name,
                engine_version=engine_version(),
                status="running",
                log=[log_entry("status", status="running", stage=child.stage)],
            )
            session.add(execution)
            await session.flush()
            payload = tasks.stage_payload(child)
            payload["steps"] = [
                {"key": key, "label": label}
                for key, label in (definition.steps if definition else ())
            ]
            payload["execution_id"] = execution.id
            payload["engine_version"] = execution.engine_version
            event = await self._emit(session, child, "stage.started", payload)
            snapshot = TaskSnapshot.of(child)
            execution_id = execution.id
            await self._commit(session, [event])
            return snapshot, execution_id, model_name, int(used or 0)

    async def _run_stage(self, child_id: uuid.UUID) -> None:
        started = await self._start_stage(child_id)
        if started is None:
            return
        snapshot, execution_id, model_name, used = started
        definition = agent_for_stage(snapshot.stage)
        async with self._res.session_factory() as session:
            timeout = await session.scalar(
                select(AgentTask.timeout_seconds).where(AgentTask.id == child_id)
            )
        runtime = DbAgentRuntime(
            self._res,
            snapshot,
            execution_id=execution_id,
            model_name=model_name,
            used_tokens=used,
        )
        result: AgentResult | None = None
        error: dict[str, Any] | None = None
        try:
            if definition is None:
                raise AgentError("AI_AGENT_NOT_IMPLEMENTED", f"{snapshot.name}尚未提供")
            result = await asyncio.wait_for(definition.run(runtime), timeout=timeout)
        except AgentError as exc:
            error = {"code": exc.code, "message": exc.message}
        except GatewayError as exc:
            error = {"code": exc.code, "message": f"{snapshot.name}失敗：{exc.message}"}
        except TimeoutError:
            error = {
                "code": "AI_TASK_TIMEOUT",
                "message": f"{snapshot.name}超過 {timeout} 秒沒有完成，已停止；請稍後重新送出",
            }
        except Exception:
            logger.exception("agent_stage_crashed", task_id=str(child_id), stage=snapshot.stage)
            error = {
                "code": "AI_AGENT_ERROR",
                "message": f"{snapshot.name}發生未預期的錯誤，請稍後重新送出；"
                "持續發生請聯絡資訊中心",
            }
        await self._finish_stage(child_id, execution_id, result, error)

    async def _finish_stage(
        self,
        child_id: uuid.UUID,
        execution_id: uuid.UUID,
        result: AgentResult | None,
        error: dict[str, Any] | None,
    ) -> None:
        async with self._res.session_factory() as session:
            child = await session.get(AgentTask, child_id, with_for_update=True)
            execution = await session.get(AgentExecution, execution_id, with_for_update=True)
            assert child is not None and execution is not None  # noqa: S101
            if child.status in TERMINAL_STATUSES:
                return
            if error is None and result is not None and result.waiting_user:
                await self._commit(
                    session, [await self._pause_stage(session, child, execution, result)]
                )
                return
            moment = tasks.now()
            if error is None and result is not None:
                tasks.transition(
                    child, "succeeded", at=moment, result={"summary": result.summary, **result.data}
                )
                execution.status = "succeeded"
                event_type: EventType = "stage.completed"
            else:
                failure = {**(error or {}), "stage": child.stage}
                tasks.transition(child, "failed", at=moment, error=failure)
                execution.status = "failed"
                event_type = "stage.failed"
            execution.completed_at = moment
            execution.log = [
                *execution.log,
                log_entry("status", status=child.status, stage=child.stage, error=child.error),
            ]
            payload = tasks.stage_payload(child)
            payload["result"] = None if child.status != "succeeded" else child.result
            event = await self._emit(session, child, event_type, payload)
            await self._commit(session, [event])

    async def _pause_stage(
        self,
        session: AsyncSession,
        child: AgentTask,
        execution: AgentExecution,
        result: AgentResult,
    ) -> TaskEvent:
        """Agent 提出釐清問題（#28）：子任務 running → waiting_user，checkpoint 存在 `result`。

        這次執行本身已完成（execution succeeded）；使用者回覆後子任務改回 queued，
        下一次執行（attempt+1）從 checkpoint 接續。
        """
        moment = tasks.now()
        tasks.transition(
            child, "waiting_user", at=moment, result={"summary": result.summary, **result.data}
        )
        questions = list(result.data.get("questions") or [])
        execution.status = "succeeded"
        execution.completed_at = moment
        execution.log = [
            *execution.log,
            log_entry("status", status="waiting_user", stage=child.stage, questions=len(questions)),
        ]
        payload = tasks.task_status_payload(child)
        payload["questions"] = questions
        return await self._emit(session, child, "task.status", payload)


def _waiting_result(children: list[AgentTask]) -> dict[str, Any]:
    """父任務彙總成 waiting_user 時，帶上等待中子任務的問題（不含 checkpoint）。"""
    for child in children:
        if child.status == "waiting_user" and child.result:
            return {
                "waiting_stage": child.stage,
                "questions": list(child.result.get("questions") or []),
            }
    return {}
