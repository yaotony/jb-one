"""Maintenance Agent 與白名單修復的 API（#57）。

| 端點 | 權限 |
|---|---|
| `POST /ops/incidents/{id}/diagnose` | `ops.incidents.manage`（重新診斷，帶備註） |
| `POST /ops/incidents/{id}/actions` | `ops.incidents.manage`（執行白名單動作；不在白名單 400） |
| `GET /ops/incidents/{id}/actions` | `ops.incidents.read`（這筆異常的修復紀錄） |
| `GET /ops/settings` | `ops.incidents.read` 或 `ops.settings.manage` |
| `PUT /ops/settings` | `ops.settings.manage`（總開關、上限、各動作；P7-h #60 加觀察期、通知路由） |

- 重新診斷：A12 沒啟用、已有進行中的診斷、或異常已關閉 → 409。建立 Phase 2 的任務（單層、
  沒有專案）後交給 Celery（`app.state.enqueue_diagnosis` 可在測試換掉）；排入失敗回 503，
  任務標 failed、異常寫「診斷未完成」並轉 waiting_human。
- 執行白名單動作：與 Agent 同一條路徑（`app.services.remediation.service.run_action`，
  `triggered_by=user`）；總開關只管 Agent，人工按不受影響，但啟用與每小時上限照樣適用。
  回 200，`action.status` 是結果（succeeded／verification_failed／failed／refused／
  precheck_failed）。異常已關閉或目前狀態不能執行 → 409。
- 每次診斷要求、動作、設定變更都寫稽核（`ops.incident.diagnose`、`ops.remediation.*`、
  `ops.settings.updated`）。
"""

from __future__ import annotations

import os
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import CurrentUser, CurrentUserDep, require_permissions
from app.api.v1.ops_incidents import detail_of, maintenance_info
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.ops_config import OpsConfig
from app.models import AgentTask, Incident, RemediationAction
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.incidents import (
    ActionRequest,
    ActionResult,
    DiagnoseRequest,
    DiagnoseResult,
    MaintenanceAgentInfo,
    NotificationRoutingData,
    ObservationSettingData,
    OpsSettingsData,
    OpsSettingsUpdate,
    RemediationActionItem,
    RemediationActionSetting,
)
from app.services import agent_tasks as tasks
from app.services import incidents as svc
from app.services import maintenance
from app.services.audit import AuditRecorder, client_ip, get_audit_recorder
from app.services.ops_settings import (
    InvalidSettingError,
    RemediationSettings,
    SettingsPatch,
    UnknownActionError,
    load_settings,
    update_settings,
)
from app.services.remediation import service as remediation
from app.services.remediation.base import DEFAULT_SERVICE_DEPLOY_PREFIX, RemediationDeps
from app.services.remediation.registry import ACTIONS
from app.services.task_failures import QUEUE_UNAVAILABLE, failure

logger = get_logger(__name__)

router = APIRouter(tags=["ops-maintenance"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
ReadUser = Annotated[CurrentUser, Depends(require_permissions("ops.incidents.read"))]
ManageUser = Annotated[CurrentUser, Depends(require_permissions("ops.incidents.manage"))]
SettingsUser = Annotated[CurrentUser, Depends(require_permissions("ops.settings.manage"))]

SETTINGS_PERMISSION = "ops.settings.manage"
READ_PERMISSION = "ops.incidents.read"
DEFAULT_TASK_KEY_PREFIX = "jb-one:tasks"
_NOT_FOUND = "找不到這筆異常紀錄"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _config(request: Request) -> OpsConfig:
    config: OpsConfig = request.app.state.ops_config
    return config


async def _publish(request: Request, events: list[svc.PendingEvent]) -> None:
    await svc.publish_events(request.app.state.redis.client, events)


def enqueue_diagnosis(app: Any, task_id: uuid.UUID) -> None:
    """交給 Celery worker；測試可用 `app.state.enqueue_diagnosis` 換掉。"""
    enqueue = getattr(app.state, "enqueue_diagnosis", None)
    if enqueue is None:
        from jb_one_worker.maintenance.tasks import enqueue_diagnosis as celery_enqueue

        enqueue = celery_enqueue
    enqueue(task_id)


def _enqueue_agent_task(app: Any) -> Any:
    enqueue = getattr(app.state, "enqueue_agent_task", None)
    if enqueue is None:
        from jb_one_worker.tasks import enqueue_agent_task

        enqueue = enqueue_agent_task
    return enqueue


def _enqueue_deployment(app: Any) -> Any:
    enqueue = getattr(app.state, "enqueue_deployment", None)
    if enqueue is None:
        from jb_one_worker.deploy_tasks import enqueue_deployment

        enqueue = enqueue_deployment
    return enqueue


def _dispatch_service_restart(app: Any) -> Any:
    dispatch = getattr(app.state, "dispatch_service_restart", None)
    if dispatch is None:
        from jb_one_worker.service_deploy_tasks import enqueue_service_restart

        dispatch = enqueue_service_restart
    return dispatch


def remediation_deps(request: Request) -> RemediationDeps:
    app = request.app
    config = _config(request)
    deps = RemediationDeps(
        redis=app.state.redis.client,
        attachment_root=Path(app.state.settings.attachment_root),
        allowed_queues=config.remediation_queues,
        temp_attachment_max_age=timedelta(hours=config.ops_temp_attachment_max_age_hours),
        task_key_prefix=getattr(app.state, "task_redis_key_prefix", None)
        or os.environ.get("TASK_REDIS_KEY_PREFIX", DEFAULT_TASK_KEY_PREFIX),
        enqueue_agent_task=_enqueue_agent_task(app),
        dispatch_service_restart=_dispatch_service_restart(app),
        enqueue_deployment=_enqueue_deployment(app),
        service_deploy_key_prefix=os.environ.get(
            "SERVICE_DEPLOY_REDIS_KEY_PREFIX", DEFAULT_SERVICE_DEPLOY_PREFIX
        ),
    )
    wait = getattr(app.state, "remediation_wait_seconds", None)
    if wait is not None:  # 測試縮短等待
        deps.action_wait_seconds = float(wait)
        deps.action_poll_seconds = min(deps.action_poll_seconds, 0.05)
    return deps


async def schedule_after_webhook(app: Any) -> int:
    """webhook 建立了新異常：立刻排自動診斷（A12 啟用時）；失敗只記日誌，worker 掃描會補上。"""
    try:
        factory: async_sessionmaker[AsyncSession] = app.state.session_factory
        async with factory() as session:
            requests = await maintenance.schedule_auto_diagnoses(session, app.state.ops_config)
            await session.commit()
        await svc.publish_events(app.state.redis.client, [e for r in requests for e in r.events])
    except Exception:
        logger.exception("auto_diagnosis_schedule_failed")
        return 0
    for item in requests:
        try:
            enqueue_diagnosis(app, item.task.id)
        except Exception:
            logger.exception("diagnosis_enqueue_failed", task_id=str(item.task.id))
    return len(requests)


async def _locked(session: AsyncSession, incident_id: uuid.UUID) -> Incident:
    incident = await maintenance.lock_incident(session, incident_id)
    if incident is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)
    return incident


def _conflict(message: str, **details: Any) -> AppError:
    return AppError(409, ErrorCode.CONFLICT, message, details=[details] if details else None)


# ---- 重新診斷 ----


@router.post(
    "/ops/incidents/{incident_id}/diagnose",
    status_code=202,
    response_model=SuccessResponse[DiagnoseResult],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def diagnose_incident(
    request: Request,
    incident_id: uuid.UUID,
    current: ManageUser,
    session: SessionDep,
    audit: AuditDep,
    payload: DiagnoseRequest | None = None,
) -> SuccessResponse[DiagnoseResult]:
    """要求 Maintenance Agent（重新）診斷；`note` 會交給 Agent 當補充資訊。"""
    note = payload.note.strip() if payload and payload.note and payload.note.strip() else None
    incident = await _locked(session, incident_id)
    try:
        created = await maintenance.request_diagnosis(
            session, incident, trigger="user", note=note, requested_by=current.user.id
        )
    except maintenance.MaintenanceUnavailableError:
        raise _conflict("Maintenance Agent（A12）沒有啟用，請先到 Agent 管理頁啟用") from None
    except maintenance.DiagnosisInProgressError as exc:
        raise _conflict("這筆異常已有進行中的診斷", task_id=str(exc.task_id)) from None
    except svc.IncidentClosedError:
        raise _conflict("異常紀錄已關閉，不能再診斷", status=incident.status) from None
    except svc.IllegalTransitionError as exc:
        raise _conflict(
            str(exc),
            status=exc.current,
            allowed=sorted(svc.allowed_transitions(exc.current)),
        ) from None
    task_id = created.task.id
    rule_code = incident.rule_code
    await session.commit()
    await _publish(request, created.events)
    try:
        enqueue_diagnosis(request.app, task_id)
    except Exception:
        logger.exception("diagnosis_enqueue_failed", task_id=str(task_id))
        reason = "工作佇列暫時無法使用，診斷沒有開始"
        task = await session.get(AgentTask, task_id, with_for_update=True)
        events: list[svc.PendingEvent] = []
        if task is not None and task.status == "queued":
            tasks.transition(
                task,
                "failed",
                error=failure(QUEUE_UNAVAILABLE, reason, detail_code="AI_QUEUE_UNAVAILABLE"),
            )
            locked = await _locked(session, incident_id)
            events = await maintenance.mark_incomplete(session, locked, task_id, reason)
        await session.commit()
        await _publish(request, events)
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, reason) from None
    await audit.record(
        "ops.incident.diagnose",
        "incident",
        incident_id,
        {"task_id": task_id, "note": note, "rule_code": rule_code},
    )
    session.expire_all()
    refreshed = await _locked(session, incident_id)
    detail = detail_of(refreshed, await maintenance_info(request, session))
    await session.commit()
    return SuccessResponse(data=DiagnoseResult(task_id=task_id, incident=detail))


# ---- 白名單動作 ----


def _action_item(row: RemediationAction) -> RemediationActionItem:
    action = ACTIONS.get(row.action_code)
    return RemediationActionItem(
        id=row.id,
        incident_id=row.incident_id,
        action_code=row.action_code,
        action_name=action.name if action else row.action_code,
        target=row.target,
        status=row.status,
        triggered_by=row.triggered_by,
        triggered_by_user_id=row.triggered_by_user_id,
        task_id=row.task_id,
        reason=row.reason,
        precheck=row.precheck,
        result=row.result,
        verification=row.verification,
        error=row.error,
        started_at=row.started_at,
        finished_at=row.finished_at,
        audit_log_id=row.audit_log_id,
    )


@router.post(
    "/ops/incidents/{incident_id}/actions",
    response_model=SuccessResponse[ActionResult],
    responses=_errors(400, 401, 403, 404, 409, 422),
)
async def execute_incident_action(
    request: Request,
    incident_id: uuid.UUID,
    payload: ActionRequest,
    current: ManageUser,
    session: SessionDep,
) -> SuccessResponse[ActionResult]:
    """執行白名單動作（前置檢查→執行→驗證）；結果看 `action.status`。"""
    if payload.action_code not in ACTIONS:
        raise AppError(
            400,
            ErrorCode.REMEDIATION_ACTION_UNKNOWN,
            f"{payload.action_code} 不是白名單動作",
            details=[{"allowed": sorted(ACTIONS)}],
        )
    exists = await session.scalar(select(Incident.id).where(Incident.id == incident_id))
    if exists is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)

    async def publish(events: list[svc.PendingEvent]) -> None:
        await _publish(request, events)

    try:
        result = await remediation.run_action(
            session,
            remediation_deps(request),
            _config(request),
            incident_id=incident_id,
            code=payload.action_code,
            target=payload.target,
            triggered_by="user",
            user_id=current.user.id,
            reason=payload.note,
            audit_context=remediation.AuditContext(
                ip=client_ip(request), request_id=getattr(request.state, "request_id", None)
            ),
            publish=publish,
        )
    except remediation.UnknownActionError:  # pragma: no cover - 上面已檢查
        raise AppError(400, ErrorCode.REMEDIATION_ACTION_UNKNOWN, "不是白名單動作") from None
    except svc.IncidentClosedError:
        raise _conflict("異常紀錄已關閉，不能執行修復動作") from None
    except svc.IllegalTransitionError as exc:
        raise _conflict(
            f"異常紀錄目前是「{exc.current}」，不能執行修復動作",
            status=exc.current,
            allowed=sorted(svc.allowed_transitions(exc.current)),
        ) from None
    action_id = result.action.id
    session.expire_all()
    row = await session.get(RemediationAction, action_id)
    incident = await session.get(Incident, incident_id)
    assert row is not None and incident is not None  # noqa: S101
    data = ActionResult(
        action=_action_item(row),
        incident=detail_of(incident, await maintenance_info(request, session)),
    )
    await session.commit()
    return SuccessResponse(data=data)


@router.get(
    "/ops/incidents/{incident_id}/actions",
    response_model=SuccessResponse[list[RemediationActionItem]],
    responses=_errors(401, 403, 404),
)
async def list_incident_actions(
    incident_id: uuid.UUID, _: ReadUser, session: SessionDep
) -> SuccessResponse[list[RemediationActionItem]]:
    """這筆異常的白名單動作紀錄（新到舊）。"""
    exists = await session.scalar(select(Incident.id).where(Incident.id == incident_id))
    if exists is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)
    rows = await session.scalars(
        select(RemediationAction)
        .where(RemediationAction.incident_id == incident_id)
        .order_by(RemediationAction.started_at.desc(), RemediationAction.id)
    )
    return SuccessResponse(data=[_action_item(row) for row in rows])


# ---- 維運設定 ----


async def settings_reader(current: CurrentUserDep) -> CurrentUser:
    if not (current.has(READ_PERMISSION) or current.has(SETTINGS_PERMISSION)):
        raise AppError(403, ErrorCode.FORBIDDEN, "沒有執行此操作的權限")
    return current


SettingsReader = Annotated[CurrentUser, Depends(settings_reader)]


async def _settings_data(session: AsyncSession, settings: RemediationSettings) -> OpsSettingsData:
    agent = await maintenance.maintenance_agent(session)
    return OpsSettingsData(
        auto_remediation_enabled=settings.auto_remediation_enabled,
        hourly_limit_default=settings.hourly_limit_default,
        actions=[
            RemediationActionSetting.model_validate(
                {
                    k: v
                    for k, v in remediation.action_info(action, settings).items()
                    if k != "target_hint"
                }
            )
            for action in ACTIONS.values()
        ],
        maintenance_agent=MaintenanceAgentInfo(
            status="enabled" if maintenance.is_enabled(agent) else "disabled",
            implemented=bool(agent and agent.implemented),
        ),
        observation=ObservationSettingData(
            minutes=settings.observation.minutes,
            failure_threshold=settings.observation.failure_threshold,
        ),
        notification_routing=NotificationRoutingData.model_validate(
            settings.notification_routing.as_value()
        ),
        updated_at=settings.updated_at,
        updated_by=settings.updated_by,
    )


@router.get(
    "/ops/settings", response_model=SuccessResponse[OpsSettingsData], responses=_errors(401, 403)
)
async def get_ops_settings(
    request: Request, _: SettingsReader, session: SessionDep
) -> SuccessResponse[OpsSettingsData]:
    """自動修復總開關、每小時上限預設、白名單動作（含啟用與上限）、A12 狀態。"""
    settings = await load_settings(session, _config(request))
    return SuccessResponse(data=await _settings_data(session, settings))


@router.put(
    "/ops/settings",
    response_model=SuccessResponse[OpsSettingsData],
    responses=_errors(400, 401, 403, 422),
)
async def put_ops_settings(
    request: Request,
    payload: OpsSettingsUpdate,
    current: SettingsUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[OpsSettingsData]:
    """只改有給的欄位；白名單動作不能新增（不認得的代碼回 400）。"""
    actions = (
        None
        if payload.actions is None
        else {code: item.model_dump(exclude_unset=True) for code, item in payload.actions.items()}
    )
    observation = (
        None
        if payload.observation is None
        else payload.observation.model_dump(exclude_unset=True, exclude_none=True)
    )
    routing = (
        None
        if payload.notification_routing is None
        else payload.notification_routing.model_dump(exclude_unset=True, mode="json")
    )
    try:
        settings, changes = await update_settings(
            session,
            _config(request),
            SettingsPatch(
                auto_remediation_enabled=payload.auto_remediation_enabled,
                hourly_limit_default=payload.hourly_limit_default,
                actions=actions,
                observation=observation,
                notification_routing=routing,
            ),
            user_id=current.user.id,
        )
    except InvalidSettingError as exc:
        await session.rollback()
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "請求資料驗證失敗",
            details=[
                {"loc": ["body", *exc.field.split(".")], "msg": exc.message, "type": "value_error"}
            ],
        ) from None
    except UnknownActionError as exc:
        raise AppError(
            400,
            ErrorCode.REMEDIATION_ACTION_UNKNOWN,
            "白名單動作固定在程式碼，不能從這裡新增",
            details=[{"unknown": exc.codes, "allowed": sorted(ACTIONS)}],
        ) from None
    await session.commit()
    if changes:
        await audit.record("ops.settings.updated", "ops_settings", None, {"changes": changes})
    return SuccessResponse(data=await _settings_data(session, settings))
