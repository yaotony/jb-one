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
對話狀態 waiting_user；回覆後 api 把子任務改回 queued 再排入佇列，從 checkpoint 接續
（接續也要重新取執行名額；沒有名額時父任務改回 queued 排隊）。

服務合約（#52）：架構設計（A03）回傳 `data.code_stages="skipped"`（合約沒有服務）時，程式碼階段
（`CODE_STAGE_KEYS`）由 queued 改成 skipped、推 `task.status`，父任務照常彙總成 succeeded；
合約有服務時 A03 回傳 `waiting_user`（`waiting_reason=confirm_contract`），之後由 api 的
`POST /specifications/{id}/confirm`（Project Owner）讓任務離開 waiting_user 並重新排入
（見 `app.services.contract_confirmation`）。

純問答（#64）：需求分析（A02）依知識庫回答、不產需求文件時回傳 `data.remaining_stages="skipped"`，
之後還在 queued 的階段（架構設計與程式碼階段）全部改成 skipped、推 `task.status`，不再呼叫任何
Agent，父任務彙總成 succeeded。新應用／修改既有的需求不帶這個旗標，流程不變。

程式碼階段（#53）：資料庫設計（A05）→ 後端（A06）→ 前端（A07）→ 建置與檢查，用
`DbCodeRuntime`（應用 repo、建置）。合約裡有該 Agent 要處理的服務時才要求它已啟用
（由 Agent 的圖檢查；建立任務時不檢查，多數需求不需要程式碼服務）；
階段逾時＝Agent 的 `timeout_seconds`＋建置總時限（開始時寫回子任務）。
跑到還沒有 Agent 的階段（測試環境部署，P4-f #54）就停下：父任務 `running → queued`、
`result.code_status="awaiting_merge"`（「建置通過、待合併」），對話寫一則系統訊息；之後就算父任務
被排入（例如 Celery 重送），下一個階段沒有 Agent 時 worker 也不接手（回傳 held，不改任何狀態）。

任務控制（#29）：
- 同時執行上限：開始前向 Redis 取名額（`concurrency.acquire_slot`）；滿了任務留在 queued、
  寫 `result.queue_position` 並推 `task.status`；任務結束（不論結果）釋放名額，
  並派送下一個排隊的任務。
- 取消／接管：API 設 `cancel_requested=True`；每個階段開始前、每次模型呼叫前
  （`DbAgentRuntime._check_cancelled`）檢查，停止後整棵任務樹轉 cancelled（接管時 API 已轉
  handed_over），之後不再呼叫 Provider。
- 失敗原因一律用 `app.services.task_failures.failure()`（人話對照表）。

異常紀錄（#48）：階段失敗後檢查同一個 Agent 是否連續失敗達門檻、Gateway 是否熔斷
（`ops_monitor.monitor.after_stage_failure`），達到就建立異常紀錄；檢查失敗不影響任務。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import Agent, AgentExecution, AgentTask, Conversation, TaskEvent
from app.services import agent_tasks as tasks
from app.services import task_controls as controls
from app.services.events import emit_task_outcome
from app.services.task_events import EventType, publish_events, record_event
from app.services.task_failures import (
    AGENT_ERROR,
    ATTACHMENT_PARSE_FAILED,
    MONTHLY_BUDGET_EXCEEDED,
    TIMEOUT,
    failure,
    reason_for_gateway_error,
)
from jb_one_agents import engine_version
from jb_one_agents.agents import AgentError, AgentResult, agent_for_stage
from jb_one_agents.agents.code import AWAITING_MERGE
from jb_one_agents.orchestrator import (
    CODE_STAGE_KEYS,
    TERMINAL_STATUSES,
    aggregate_status,
    next_runnable,
    skips_remaining_stages,
    stages_after,
)
from jb_one_llm import GatewayError
from jb_one_worker.agent_runtime import (
    ATTACHMENT_UNREADABLE,
    MONTHLY_BUDGET_CODE,
    DbAgentRuntime,
    TaskCancelledError,
    TaskSnapshot,
    log_entry,
)
from jb_one_worker.code_runtime import RUN_STARTED_KEY, DbCodeRuntime
from jb_one_worker.concurrency import acquire_slot, release_and_dispatch
from jb_one_worker.ops_monitor.monitor import after_stage_failure
from jb_one_worker.runtime import WorkerResources, open_resources

logger = get_logger(__name__)

_AGENT_REASONS = {
    MONTHLY_BUDGET_CODE: MONTHLY_BUDGET_EXCEEDED,
    ATTACHMENT_UNREADABLE: ATTACHMENT_PARSE_FAILED,
    "CODE_BUILD_TIMEOUT": TIMEOUT,
}
AWAITING_MERGE_MESSAGE = (
    "程式碼服務全部通過建置與品質檢查（{count} 個 PR），目前是「建置通過、待合併」；"
    "合併、產生版本與部署到測試環境會在後續版本接手。需要調整的話，可以在程式碼服務頁對 PR 留意見。"
)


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
            upcoming = next_runnable(await tasks.load_children(session, parent.id))
            if upcoming is not None and agent_for_stage(upcoming.stage or "") is None:
                # 下一個階段還沒有 Agent（合約確認後等 P4-e 的程式碼階段，#52）：不接手、不改狀態
                logger.info("agent_task_held", task_id=str(task_id), stage=upcoming.stage)
                return "held"
            children = await tasks.load_children(session, parent.id)
            if not await acquire_slot(self._res, parent.id, self._slot_ttl(parent, children)):
                if parent.status == "waiting_user":
                    # 回覆了釐清但沒有執行名額：父任務改回排隊，名額空出時照 FIFO 接續（#28）
                    tasks.transition(parent, "queued")
                    await tasks.set_conversation_status(session, parent.conversation_id, "open")
                await self._commit(session, await controls.mark_deferred(session, parent))
                logger.info("agent_task_deferred", task_id=str(task_id))
                return "queued"
            controls.clear_deferred(parent)
            # 程式碼階段的「一次生成」從這裡起算（Token 總預算、建置總時限，#53）
            parent.input = {**(parent.input or {}), RUN_STARTED_KEY: tasks.now().isoformat()}
            if tasks.transition(parent, "running") == "waiting_user":
                # 使用者回覆了釐清問題：接續執行（#28）
                await tasks.set_conversation_status(session, parent.conversation_id, "open")
            event = await self._emit(
                session, parent, "task.status", tasks.task_status_payload(parent)
            )
            shifted = await controls.refresh_queue_positions(session)
            await self._commit(session, [event, *shifted])

        try:
            while True:
                async with factory() as session:
                    if await self._cancel_requested(session, task_id):
                        await self._stop_cancelled(task_id)
                        break
                    child = next_runnable(await tasks.load_children(session, task_id))
                    child_id = None if child is None else child.id
                    if child is not None and agent_for_stage(child.stage or "") is None:
                        # 下一個階段還沒有 Agent（測試環境部署，#54）：停在這裡，由 _finish 處理
                        child_id = None
                if child_id is None:
                    break
                await self._run_stage(child_id)
            return await self._finish(task_id)
        finally:
            await release_and_dispatch(self._res, task_id)

    def _slot_ttl(self, parent: AgentTask, children: list[AgentTask]) -> int:
        """名額過期時間：父任務逾時（只含建立時就執行的階段）＋還沒跑完的程式碼階段的逾時與建置總時限。"""
        pending = [
            c.timeout_seconds
            for c in children
            if c.stage in CODE_STAGE_KEYS and c.status in ("queued", "running")
        ]
        extra = sum(pending) + self._res.settings.code_build_total_timeout_seconds if pending else 0
        return parent.timeout_seconds + extra

    async def _cancel_requested(self, session: AsyncSession, task_id: uuid.UUID) -> bool:
        parent = await session.get(AgentTask, task_id)
        return parent is not None and (
            parent.cancel_requested or parent.status in TERMINAL_STATUSES
        )

    async def _stop_cancelled(self, task_id: uuid.UUID) -> None:
        """收到取消：整棵任務樹轉 cancelled（已被接管或已結束就不動）。"""
        async with self._res.session_factory() as session:
            parent = await session.get(AgentTask, task_id, with_for_update=True)
            if parent is None or parent.status not in controls.ACTIVE_STATUSES:
                return
            children = await tasks.load_children(session, task_id)
            events = await controls.stop_tree(
                session, parent, children, "cancelled", reason={"by": "cancel_requested"}
            )
            await self._commit(session, events)

    async def _finish(self, task_id: uuid.UUID) -> str:
        async with self._res.session_factory() as session:
            parent = await session.get(AgentTask, task_id, with_for_update=True)
            assert parent is not None  # noqa: S101
            if parent.status in TERMINAL_STATUSES:  # 已取消或已接管
                return parent.status
            children = await tasks.load_children(session, task_id)
            final = aggregate_status([c.status for c in children])
            held = next_runnable(children)
            if (
                final == "running"
                and held is not None
                and agent_for_stage(held.stage or "") is None
            ):
                return await self._hold(session, parent, children, held)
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
            # agent_task.completed／failed 寫進 outbox（同一個交易，#69）
            await emit_task_outcome(session, parent)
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

    async def _hold(
        self,
        session: AsyncSession,
        parent: AgentTask,
        children: list[AgentTask],
        held: AgentTask,
    ) -> str:
        """程式碼階段做完、下一個階段還沒有 Agent（#53）：父任務 running → queued，停在待合併。"""
        result: dict[str, Any] = {
            "stages": {c.stage: c.status for c in children if c.implemented},
        }
        for c in children:
            if c.status == "succeeded" and c.result:
                result.update({k: v for k, v in c.result.items() if k != "error"})
        result["held_stage"] = held.stage
        tasks.transition(parent, "queued", result=result)
        events = [
            await self._emit(session, parent, "task.status", tasks.task_status_payload(parent))
        ]
        if result.get("code_status") == AWAITING_MERGE:
            count = len(result.get("pull_requests") or [])
            events.append(
                await controls.post_system_message(
                    session, parent, AWAITING_MERGE_MESSAGE.format(count=count)
                )
            )
        await self._commit(session, events)
        logger.info("agent_task_held", task_id=str(parent.id), stage=held.stage)
        return "queued"

    async def _start_stage(
        self, child_id: uuid.UUID
    ) -> tuple[TaskSnapshot, uuid.UUID, str | None, int, bool] | None:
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
                ).where(
                    AgentExecution.task_id == child.id,
                    # 重新執行後每次執行各有完整預算（#29）
                    AgentExecution.attempt
                    >= int((child.input or {}).get(controls.BUDGET_FROM_ATTEMPT_KEY, 1)),
                )
            )
            tasks.transition(child, "running")
            definition = agent_for_stage(child.stage or "")
            if definition is not None and definition.code_stage:
                # 程式碼階段要等建置：階段逾時＝Agent 的逾時＋建置總時限（#53）。寫回子任務，
                # 卡住偵測（#48）與畫面看到的都是實際上限；以 Agent 設定為準，重跑不會累加
                base = agent.timeout_seconds if agent is not None else child.timeout_seconds
                child.timeout_seconds = base + self._res.settings.code_build_total_timeout_seconds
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
            agent_enabled = agent is not None and agent.status == "enabled"
            await self._commit(session, [event])
            return snapshot, execution_id, model_name, int(used or 0), agent_enabled

    async def _run_stage(self, child_id: uuid.UUID) -> None:
        started = await self._start_stage(child_id)
        if started is None:
            return
        snapshot = started[0]
        # 這個階段的每行日誌（含 Gateway）都帶 agent_code 與子任務 ID（#45）
        with structlog.contextvars.bound_contextvars(
            agent_code=snapshot.agent_code, stage_task_id=str(child_id)
        ):
            logger.info("agent_stage_started", stage=snapshot.stage)
            status = await self._execute_stage(child_id, *started)
            logger.info("agent_stage_finished", stage=snapshot.stage, status=status)

    async def _execute_stage(
        self,
        child_id: uuid.UUID,
        snapshot: TaskSnapshot,
        execution_id: uuid.UUID,
        model_name: str | None,
        used: int,
        agent_enabled: bool,
    ) -> str:
        definition = agent_for_stage(snapshot.stage)
        async with self._res.session_factory() as session:
            timeout = await session.scalar(
                select(AgentTask.timeout_seconds).where(AgentTask.id == child_id)
            )
        runtime: DbAgentRuntime
        if definition is not None and definition.code_stage:
            # 階段逾時已在 _start_stage 加上建置總時限
            runtime = await DbCodeRuntime.create(
                self._res,
                snapshot,
                execution_id=execution_id,
                model_name=model_name,
                used_tokens=used,
                agent_enabled=agent_enabled,
            )
        else:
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
        except TaskCancelledError:
            await runtime.log("status", status="cancel_requested", stage=snapshot.stage)
            await self._stop_cancelled(snapshot.parent_task_id)
            return "cancelled"
        except AgentError as exc:
            reason = _AGENT_REASONS.get(exc.code, AGENT_ERROR)
            error = failure(reason, exc.message, detail_code=exc.code)
        except GatewayError as exc:
            error = failure(
                reason_for_gateway_error(exc),
                f"{snapshot.name}失敗：{exc.message}",
                detail_code=exc.code,
            )
        except TimeoutError:
            error = failure(
                TIMEOUT,
                f"{snapshot.name}超過 {timeout} 秒沒有完成，已停止",
                detail_code="AI_TASK_TIMEOUT",
            )
        except Exception:
            logger.exception("agent_stage_crashed", task_id=str(child_id), stage=snapshot.stage)
            error = failure(
                AGENT_ERROR,
                f"{snapshot.name}發生未預期的錯誤",
                detail_code="AI_AGENT_ERROR",
            )
        finally:
            if isinstance(runtime, DbCodeRuntime):
                await runtime.aclose()
        await self._finish_stage(child_id, execution_id, result, error)
        if error is not None:
            # 同一個 Agent 連續失敗、Gateway 熔斷 → 建立異常紀錄（#48）；失敗只記日誌
            await after_stage_failure(self._res, snapshot.agent_code, error.get("detail_code"))
            return "failed"
        return "waiting_user" if result is not None and result.waiting_user else "succeeded"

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
            events = [await self._emit(session, child, event_type, payload)]
            if child.status == "succeeded" and skips_remaining_stages(child.result):
                events += await self._skip_remaining_stages(session, child)
            elif (
                child.status == "succeeded" and (child.result or {}).get("code_stages") == "skipped"
            ):
                events += await self._skip_code_stages(session, child)
            await self._commit(session, events)

    async def _skip_remaining_stages(
        self, session: AsyncSession, child: AgentTask
    ) -> list[TaskEvent]:
        """純問答（#64）：這個階段之後還在 queued 的階段全部改成 skipped。"""
        assert child.parent_task_id is not None  # noqa: S101 - 階段一定是子任務
        siblings = await tasks.load_children(session, child.parent_task_id)
        return await self._skip(
            session, stages_after(siblings, child.order_index), "純問答不需要這個階段"
        )

    async def _skip_code_stages(self, session: AsyncSession, child: AgentTask) -> list[TaskEvent]:
        """服務合約沒有服務（#52）：還在 queued 的程式碼階段改成 skipped。"""
        assert child.parent_task_id is not None  # noqa: S101 - 階段一定是子任務
        siblings = await tasks.load_children(session, child.parent_task_id)
        return await self._skip(
            session,
            [s for s in siblings if s.stage in CODE_STAGE_KEYS and s.status == "queued"],
            "服務合約沒有程式碼服務，不需要這個階段",
        )

    async def _skip(
        self, session: AsyncSession, stages: list[AgentTask], summary: str
    ) -> list[TaskEvent]:
        events: list[TaskEvent] = []
        moment = tasks.now()
        for sibling in stages:
            tasks.transition(sibling, "skipped", at=moment)
            sibling.result = {"summary": summary}
            events.append(
                await self._emit(
                    session, sibling, "task.status", tasks.task_status_payload(sibling)
                )
            )
        return events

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
        for key in ("waiting_reason", "contract_id", "contract_version"):
            if result.data.get(key) is not None:
                payload[key] = result.data[key]
        return await self._emit(session, child, "task.status", payload)


def _waiting_result(children: list[AgentTask]) -> dict[str, Any]:
    """父任務彙總成 waiting_user 時，帶上等待中子任務的問題或合約（不含 checkpoint）。"""
    for child in children:
        if child.status == "waiting_user" and child.result:
            waiting: dict[str, Any] = {
                "waiting_stage": child.stage,
                "questions": list(child.result.get("questions") or []),
            }
            # 等待 Project Owner 確認服務合約（#52）
            for key in ("waiting_reason", "contract_id", "contract_version", "services"):
                if child.result.get(key) is not None:
                    waiting[key] = child.result[key]
            return waiting
    return {}
