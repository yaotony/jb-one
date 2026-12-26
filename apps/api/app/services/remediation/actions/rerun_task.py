"""白名單動作 `rerun_task`：重跑卡住或逾時的 Agent 任務（同一個任務最多一次）。

- 目標：父任務 id（`task_stuck` 異常的 target 就是它）。
- 前置檢查：任務存在、是 AI 生成任務（不是診斷任務）；狀態是 running 且這次執行已超過逾時，
  或 failed 且原因是逾時；這個任務沒有被這個動作重跑過；還沒到重試次數上限。
- 執行：卡住的（running）先把執行中的階段與執行紀錄標成逾時失敗，再走 #29 的
  `task_controls.prepare_retry`（retry_count+1、失敗的階段回 queued，與人工「重新執行」同一個
  函式），釋放卡住的執行名額，commit 後交給 Celery。
- 驗證：任務已回到佇列或被 worker 接手（queued／running／waiting_user／succeeded），
  retry_count 比執行前多 1。
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import func, select

from app.models import AgentExecution, AgentTask, Incident, RemediationAction
from app.services import agent_tasks as tasks
from app.services import task_controls as controls
from app.services.alert_rule_catalog import TASK_STUCK
from app.services.events import emit_task_outcome
from app.services.remediation.base import (
    ActionContext,
    CheckResult,
    ExecutionResult,
    VerificationResult,
)
from app.services.remediation.base import RemediationAction as Action
from app.services.task_events import publish_events
from app.services.task_failures import TIMEOUT, failure
from jb_one_agents.agents import DIAGNOSE_TASK_TYPE

CODE = "rerun_task"
_ATTEMPTED = ("running", "succeeded", "verification_failed", "failed")
_HEALTHY = ("queued", "running", "waiting_user", "succeeded")


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


class RerunTask(Action):
    code = CODE
    name = "重跑卡住或逾時的任務"
    description = "把卡住或逾時失敗的 Agent 任務重新排入佇列（同一個任務最多一次）"
    target_type = "agent_task"
    target_hint = "父任務 id（AI 生成任務）"

    def suggest_target(self, incident: Incident) -> str | None:
        if incident.rule_code == TASK_STUCK and _uuid(incident.target):
            return incident.target
        return None

    async def _parent(self, ctx: ActionContext) -> AgentTask | None:
        task_id = _uuid(ctx.target)
        if task_id is None:
            return None
        task = await ctx.session.get(AgentTask, task_id)
        if task is not None and task.parent_task_id is not None:
            task = await ctx.session.get(AgentTask, task.parent_task_id)
        if task is None:
            return None
        locked = await ctx.session.get(
            AgentTask, task.id, with_for_update=True, populate_existing=True
        )
        return locked

    async def precheck(self, ctx: ActionContext) -> CheckResult:
        parent = await self._parent(ctx)
        if parent is None:
            return CheckResult(False, "找不到這個任務")
        details: dict[str, object] = {"task_id": str(parent.id), "status": parent.status}
        if parent.task_type == DIAGNOSE_TASK_TYPE or parent.project_id is None:
            return CheckResult(False, "診斷任務不能用這個動作重跑", details)
        tried = await ctx.session.scalar(
            select(func.count())
            .select_from(RemediationAction)
            .where(
                RemediationAction.action_code == CODE,
                RemediationAction.target == str(parent.id),
                RemediationAction.status.in_(_ATTEMPTED),
            )
        )
        if tried:
            return CheckResult(False, "這個任務已經自動重跑過一次，不再重跑", details)
        if parent.retry_count > parent.max_retries:
            return CheckResult(False, "任務已達重試次數上限", details)
        if parent.status == "running":
            started = await ctx.session.scalar(
                select(func.min(AgentExecution.started_at))
                .join(AgentTask, AgentTask.id == AgentExecution.task_id)
                .where(
                    AgentTask.parent_task_id == parent.id,
                    AgentExecution.status == "running",
                )
            )
            if started is None:
                return CheckResult(
                    False, "任務在執行中但沒有執行紀錄，可能剛開始，先不處理", details
                )
            limit = timedelta(seconds=parent.timeout_seconds)
            running_for = ctx.deps.now() - started
            details["running_seconds"] = int(running_for.total_seconds())
            if running_for < limit:
                return CheckResult(False, "任務還在逾時時間內執行，不算卡住", details)
            ctx.state["mode"] = "stuck"
        elif parent.status == "failed" and (parent.error or {}).get("code") == TIMEOUT:
            ctx.state["mode"] = "timeout"
        else:
            return CheckResult(False, f"任務狀態是 {parent.status}，不是卡住或逾時失敗", details)
        ctx.state["retry_count"] = parent.retry_count
        details["mode"] = ctx.state["mode"]
        return CheckResult(True, "任務卡住或逾時，可以重跑一次", details)

    async def execute(self, ctx: ActionContext) -> ExecutionResult:
        parent = await self._parent(ctx)
        assert parent is not None  # noqa: S101 - precheck 已確認
        children = await tasks.load_children(ctx.session, parent.id)
        moment = tasks.now()
        if ctx.state.get("mode") == "stuck":
            error = failure(
                TIMEOUT,
                f"{parent.name}卡住超過逾時，由 Maintenance Agent 白名單動作停止並重跑",
                detail_code="AI_TASK_STUCK",
            )
            for child in children:
                if child.status == "running":
                    tasks.transition(
                        child, "failed", at=moment, error={**error, "stage": child.stage}
                    )
            running = await ctx.session.scalars(
                select(AgentExecution)
                .where(
                    AgentExecution.task_id.in_([c.id for c in children]),
                    AgentExecution.status == "running",
                )
                .with_for_update()
            )
            for execution in running:
                execution.status = "failed"
                execution.completed_at = moment
                execution.log = [
                    *execution.log,
                    {"at": moment.isoformat(), "type": "status", "status": "failed", "by": CODE},
                ]
            tasks.transition(parent, "failed", at=moment, error=error)
            # 要在 prepare_retry 把父任務改回 queued 之前發
            await emit_task_outcome(ctx.session, parent)
        events = await controls.prepare_retry(ctx.session, parent, children)
        task_id = parent.id
        redis = ctx.deps.redis
        enqueue = ctx.deps.enqueue_agent_task
        running_key = f"{ctx.deps.task_key_prefix}:running"

        async def after_commit() -> None:
            await publish_events(redis, events)
            # 卡住的那次執行還佔著名額：釋放後再排入（worker 接手時重新取名額）
            await redis.zrem(running_key, str(task_id))
            enqueue(task_id)

        return ExecutionResult(
            "已把任務重新排入佇列",
            {
                "task_id": str(task_id),
                "mode": ctx.state.get("mode"),
                "retry_count": parent.retry_count,
            },
            after_commit=(after_commit,),
        )

    async def verify(self, ctx: ActionContext) -> VerificationResult:
        task_id = _uuid(ctx.target)
        parent = None if task_id is None else await ctx.session.get(AgentTask, task_id)
        if parent is not None and parent.parent_task_id is not None:
            parent = await ctx.session.get(AgentTask, parent.parent_task_id)
        if parent is None:
            return VerificationResult(False, "驗證時找不到任務")
        await ctx.session.refresh(parent)
        expected = int(ctx.state.get("retry_count", 0)) + 1
        details = {"status": parent.status, "retry_count": parent.retry_count}
        if parent.status in _HEALTHY and parent.retry_count >= expected:
            return VerificationResult(True, f"任務已重新排入（目前 {parent.status}）", details)
        return VerificationResult(False, f"任務沒有回到佇列（目前 {parent.status}）", details)
