"""執行一次白名單修復動作（#57）：Agent 自動執行與人工按「執行建議的修復」走同一條路徑。

```
run_action(code, target)
  ├─ 不在白名單 → UnknownActionError（API 400，不留 remediation_actions）
  ├─ 異常已關閉／狀態不能進 auto_fixing → IncidentClosedError／IllegalTransitionError（API 409）
  ├─ 拒絕（refused）：Agent 執行但總開關關閉、動作停用、同目標一小時內已達上限
  │     → 記一筆 refused、時間軸 action_refused、稽核、異常轉 waiting_human 並通知
  ├─ 動作前驗證（precheck）→ 時間軸 precheck_passed／precheck_failed
  │     沒過 → 記一筆 precheck_failed、稽核、異常轉 waiting_human（沒有執行任何事）
  ├─ 異常轉 auto_fixing、記一筆 running、時間軸 action_started → commit
  ├─ 執行（execute）→ 時間軸 action_executed（出錯：failed、action_failed、waiting_human 並通知）
  └─ 動作後驗證（verify）→ 時間軸 verification_passed／verification_failed
        通過 → succeeded、異常轉 resolved；沒過 → verification_failed、waiting_human 並通知
```

每一筆動作結束時寫一筆稽核（`ops.remediation.<status>`：誰觸發、對哪個目標、前置檢查、執行
結果、驗證），`remediation_actions.audit_log_id` 指向它；異常有診斷報告時把結果附加到
`diagnosis.executed_actions`。每小時上限以「同一個 target、最近一小時、實際執行過的動作
（refused／precheck_failed 不算）」計算，人工與 Agent 一起算。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.ops_config import OpsConfig
from app.models import AuditLog, Incident, RemediationAction
from app.services import incidents as svc
from app.services.audit import sanitize_details
from app.services.ops_settings import RemediationSettings, load_settings
from app.services.remediation.base import (
    ActionContext,
    CheckResult,
    RemediationDeps,
)
from app.services.remediation.base import RemediationAction as Action
from app.services.remediation.registry import ACTIONS

logger = get_logger(__name__)

Trigger = Literal["agent", "user"]
Publish = Callable[[list[svc.PendingEvent]], Awaitable[None]]
EXECUTED_STATUSES = ("running", "succeeded", "verification_failed", "failed")
LIMIT_WINDOW = timedelta(hours=1)
AUDIT_RESOURCE = "incident"


class UnknownActionError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(f"{code} 不是白名單動作")
        self.code = code


@dataclass(frozen=True)
class AuditContext:
    ip: str | None = None
    request_id: str | None = None


@dataclass
class RunResult:
    action: RemediationAction
    incident: Incident
    status: str
    summary: str
    events: list[svc.PendingEvent] = field(default_factory=list)


async def _noop(_events: list[svc.PendingEvent]) -> None:
    return None


def action_info(action: Action, settings: RemediationSettings) -> dict[str, Any]:
    return {
        "code": action.code,
        "name": action.name,
        "description": action.description,
        "target_type": action.target_type,
        "target_hint": action.target_hint,
        "enabled": settings.enabled(action.code),
        "hourly_limit": settings.action(action.code).hourly_limit,
        "effective_hourly_limit": settings.limit_for(action.code),
    }


async def recent_attempts(session: AsyncSession, target: str, since: Any) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(RemediationAction)
            .where(
                RemediationAction.target == target,
                RemediationAction.started_at >= since,
                RemediationAction.status.in_(EXECUTED_STATUSES),
            )
        )
        or 0
    )


class _Run:
    """一次動作執行的狀態（事件、稽核、異常轉換都經這裡）。"""

    def __init__(
        self,
        session: AsyncSession,
        deps: RemediationDeps,
        incident: Incident,
        action: Action,
        target: str,
        *,
        triggered_by: Trigger,
        user_id: uuid.UUID | None,
        task_id: uuid.UUID | None,
        reason: str | None,
        audit_context: AuditContext,
        publish: Publish,
    ) -> None:
        self.session = session
        self.deps = deps
        self.incident = incident
        self.action = action
        self.target = target
        self.triggered_by = triggered_by
        self.user_id = user_id
        self.task_id = task_id
        self.reason = reason
        self.audit_context = audit_context
        self.publish = publish
        self.events: list[svc.PendingEvent] = []
        self.row = RemediationAction(
            incident_id=incident.id,
            action_code=action.code,
            target=target,
            status="running",
            triggered_by=triggered_by,
            triggered_by_user_id=user_id,
            task_id=task_id,
            reason=reason,
        )

    @property
    def actor(self) -> svc.Actor:
        return "agent" if self.triggered_by == "agent" else "user"

    def _base(self) -> dict[str, Any]:
        return {
            "remediation_id": None if self.row.id is None else str(self.row.id),
            "action_code": self.action.code,
            "action_name": self.action.name,
            "target": self.target,
            "triggered_by": self.triggered_by,
        }

    async def event(self, type_: str, kind: str, **data: Any) -> None:
        self.events.append(
            await svc.record_event(
                self.session,
                self.incident,
                type_=type_,
                kind=kind,
                actor=self.actor,
                actor_user_id=self.user_id,
                task_id=self.task_id,
                data={**self._base(), **data},
            )
        )

    async def commit(self) -> None:
        await self.session.commit()
        pending, self.events = self.events, []
        await self.publish(pending)

    async def transition(self, target: str, note: str) -> None:
        if target not in svc.allowed_transitions(self.incident.status):
            return
        self.events.append(
            await svc.transition(
                self.session,
                self.incident,
                target,
                actor=self.actor,
                actor_user_id=self.user_id,
                note=note,
                task_id=self.task_id,
            )
        )

    async def escalate(self, note: str, *, notify: bool) -> None:
        """轉 waiting_human；需要時通知有 ops.incidents.manage 的人。"""
        self.events += await svc.escalate_to_human(
            self.session,
            self.incident,
            note,
            actor=self.actor,
            actor_user_id=self.user_id,
            task_id=self.task_id,
            notify=notify,
        )

    async def finish(self, status: str, summary: str) -> None:
        moment = self.deps.now()
        self.row.status = status
        self.row.finished_at = moment
        audit = AuditLog(
            user_id=self.user_id,
            action=f"ops.remediation.{status}",
            resource_type=AUDIT_RESOURCE,
            resource_id=str(self.incident.id),
            ip=self.audit_context.ip,
            request_id=self.audit_context.request_id,
            details=sanitize_details(
                {
                    **self._base(),
                    "status": status,
                    "summary": summary,
                    "task_id": self.task_id,
                    "reason": self.reason,
                    "precheck": self.row.precheck,
                    "result": self.row.result,
                    "verification": self.row.verification,
                    "error": self.row.error,
                }
            ),
        )
        self.session.add(audit)
        await self.session.flush()
        self.row.audit_log_id = audit.id
        self._append_to_diagnosis(status, summary, moment.isoformat())

    def _append_to_diagnosis(self, status: str, summary: str, finished_at: str) -> None:
        report = self.incident.diagnosis
        if not isinstance(report, dict):
            return
        executed = [*report.get("executed_actions", [])]
        executed.append(
            {
                "remediation_id": str(self.row.id),
                "action_code": self.action.code,
                "target": self.target,
                "status": status,
                "triggered_by": self.triggered_by,
                "summary": summary,
                "finished_at": finished_at,
            }
        )
        self.incident.diagnosis = {**report, "executed_actions": executed}


async def _check_result(run: _Run, result: CheckResult) -> None:
    run.row.precheck = {"ok": result.ok, "summary": result.summary, "details": result.details}
    await run.event(
        "verification",
        "precheck_passed" if result.ok else "precheck_failed",
        phase="before",
        summary=result.summary,
        details=result.details,
    )


async def _refuse(run: _Run, summary: str, **details: Any) -> RunResult:
    run.row.precheck = {"ok": False, "summary": summary, "details": details}
    run.session.add(run.row)
    await run.session.flush()
    await run.event("action", "action_refused", summary=summary, reason=summary, details=details)
    await run.finish("refused", summary)
    await run.escalate(f"白名單動作 {run.action.name} 被拒絕：{summary}", notify=True)
    await run.commit()
    return RunResult(run.row, run.incident, "refused", summary)


async def run_action(
    session: AsyncSession,
    deps: RemediationDeps,
    config: OpsConfig,
    *,
    incident_id: uuid.UUID,
    code: str,
    target: str | None,
    triggered_by: Trigger,
    user_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    reason: str | None = None,
    audit_context: AuditContext | None = None,
    publish: Publish = _noop,
) -> RunResult:
    action = ACTIONS.get(code)
    if action is None:
        raise UnknownActionError(code)
    incident = await session.scalar(
        select(Incident).where(Incident.id == incident_id).with_for_update()
    )
    if incident is None:
        raise LookupError("找不到這筆異常紀錄")
    if svc.is_closed(incident):
        raise svc.IncidentClosedError
    svc.check_transition(incident.status, "auto_fixing")
    settings = await load_settings(session, config)
    resolved_target = (target or "").strip() or action.suggest_target(incident) or ""
    run = _Run(
        session,
        deps,
        incident,
        action,
        resolved_target[:255],
        triggered_by=triggered_by,
        user_id=user_id,
        task_id=task_id,
        reason=reason,
        audit_context=audit_context or AuditContext(),
        publish=publish,
    )

    # ---- 拒絕：總開關（只管 Agent）、動作停用、每小時上限 ----
    if triggered_by == "agent" and not settings.auto_remediation_enabled:
        return await _refuse(run, "自動修復已暫停（總開關關閉），Agent 只診斷不動手")
    if not settings.enabled(action.code):
        return await _refuse(run, "這個白名單動作已被停用")
    limit = settings.limit_for(action.code)
    if run.target:
        attempts = await recent_attempts(session, run.target, deps.now() - LIMIT_WINDOW)
        if attempts >= limit:
            return await _refuse(
                run,
                f"同一個目標一小時內已修復 {attempts} 次，達到上限 {limit} 次",
                attempts=attempts,
                limit=limit,
            )

    # ---- 動作前驗證 ----
    ctx = ActionContext(session=session, deps=deps, incident=incident, target=run.target)
    if not run.target:
        check = CheckResult(False, f"沒有指定目標（{action.target_hint}），也無法從異常紀錄推導")
    else:
        try:
            check = await action.precheck(ctx)
        except Exception as exc:
            logger.exception("remediation_precheck_crashed", action_code=action.code)
            check = CheckResult(False, f"前置檢查發生錯誤（{type(exc).__name__}）")
    session.add(run.row)
    await session.flush()
    await _check_result(run, check)
    if not check.ok:
        await run.finish("precheck_failed", check.summary)
        await run.escalate(
            f"白名單動作 {action.name} 的前置檢查沒通過：{check.summary}", notify=False
        )
        await run.commit()
        return RunResult(run.row, incident, "precheck_failed", check.summary)

    # ---- 執行 ----
    await run.transition("auto_fixing", f"執行白名單動作：{action.name}（{run.target}）")
    await run.event("action", "action_started", reason=reason)
    row_id = run.row.id
    await run.commit()
    try:
        execution = await action.execute(ctx)
        run.row.result = {"summary": execution.summary, "details": execution.details}
        await run.event(
            "action", "action_executed", summary=execution.summary, details=execution.details
        )
        await run.commit()
        for hook in execution.after_commit:
            await hook()
    except Exception as exc:
        logger.exception("remediation_execute_failed", action_code=action.code)
        await session.rollback()
        incident = await session.scalar(
            select(Incident).where(Incident.id == incident_id).with_for_update()
        )
        row = await session.get(RemediationAction, row_id, with_for_update=True)
        assert incident is not None and row is not None  # noqa: S101
        run.incident, run.row = incident, row
        summary = f"執行時發生錯誤（{type(exc).__name__}）"
        run.row.error = summary
        await run.event("action", "action_failed", summary=summary)
        await run.finish("failed", summary)
        await run.escalate(f"白名單動作 {action.name} 執行失敗，請人工處理", notify=True)
        await run.commit()
        return RunResult(run.row, run.incident, "failed", summary)

    # ---- 動作後驗證 ----
    try:
        verification = await action.verify(ctx)
        passed, summary, details = verification.passed, verification.summary, verification.details
    except Exception as exc:
        logger.exception("remediation_verify_crashed", action_code=action.code)
        passed, summary, details = False, f"驗證時發生錯誤（{type(exc).__name__}）", {}
    incident = await session.scalar(
        select(Incident).where(Incident.id == incident_id).with_for_update()
    )
    row = await session.get(RemediationAction, row_id, with_for_update=True)
    assert incident is not None and row is not None  # noqa: S101
    run.incident, run.row = incident, row
    run.row.verification = {"passed": passed, "summary": summary, "details": details}
    await run.event(
        "verification",
        "verification_passed" if passed else "verification_failed",
        phase="after",
        summary=summary,
        details=details,
    )
    if passed:
        await run.finish("succeeded", summary)
        await run.transition("resolved", f"白名單動作 {action.name} 執行並驗證通過：{summary}")
        status = "succeeded"
    else:
        await run.finish("verification_failed", summary)
        await run.escalate(
            f"白名單動作 {action.name} 已執行但驗證沒通過：{summary}，請人工處理", notify=True
        )
        status = "verification_failed"
    await run.commit()
    return RunResult(run.row, run.incident, status, summary)
