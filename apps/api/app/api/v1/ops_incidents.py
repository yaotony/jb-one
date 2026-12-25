"""`/api/v1/ops/incidents`：異常紀錄（維運中心，#48）。

| 端點 | 權限 |
|---|---|
| `GET /ops/incidents`、`/ops/incidents/{id}`、`/ops/incidents/{id}/events` | `ops.incidents.read` |
| `POST /ops/incidents/{id}/acknowledge`、`/escalate`、`/resolve`、`/false-positive` | manage |
| `POST /ops/incidents/{id}/assign`、`/notes` | manage |

manage＝`ops.incidents.manage`。
| `POST /ops/events/ticket` | `ops.incidents.read`（綁使用者、60 秒、一次性） |
| `GET /ops/incidents/events` | `?ticket=`（不收 Bearer；連線當下重新檢查 `ops.incidents.read`） |

狀態轉換不合法回 409（`details` 帶 `{status, allowed}`）；每次轉換寫 `incident_events`、推 SSE、
寫稽核 `ops.incident.<動作>`。`acknowledge` 時若還沒有負責人，自動指派給確認的人。
`diagnosing`、`auto_fixing` 由 Maintenance Agent 與 `POST /ops/incidents/{id}/diagnose`、
`/actions`（#57，見 `ops_maintenance.py`）進入。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import ACTIVE_STATUS, CurrentUser, require_permissions
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.models import Incident, IncidentEvent
from app.models import User as UserModel
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.incidents import (
    AssignRequest,
    IncidentDetail,
    IncidentEventItem,
    IncidentItem,
    IncidentSource,
    IncidentStatus,
    MaintenanceInfo,
    NoteRequest,
    Severity,
    TransitionRequest,
)
from app.schemas.tasks import TicketData
from app.services import incidents as svc
from app.services import maintenance
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.event_stream import parse_last_event_id
from app.services.identity import load_permission_codes
from app.services.incident_stream import incident_stream
from app.services.sse_tickets import consume_scoped_ticket, issue_scoped_ticket

router = APIRouter(tags=["ops-incidents"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
ReadUser = Annotated[CurrentUser, Depends(require_permissions("ops.incidents.read"))]
ManageUser = Annotated[CurrentUser, Depends(require_permissions("ops.incidents.manage"))]

TICKET_SCOPE = "ops"
READ_PERMISSION = "ops.incidents.read"
MANAGE_PERMISSION = "ops.incidents.manage"
SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
TIMELINE_LIMIT = 1000
_NOT_FOUND = "找不到這筆異常紀錄"
RESOURCE_TYPE = "incident"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def detail_of(incident: Incident, maintenance: MaintenanceInfo | None = None) -> IncidentDetail:
    item = IncidentItem.model_validate(incident)
    return IncidentDetail(
        **item.model_dump(),
        diagnosis=incident.diagnosis,
        diagnosis_task_id=incident.diagnosis_task_id,
        maintenance=maintenance,
        allowed_transitions=sorted(svc.allowed_transitions(incident.status)),
        created_at=incident.created_at,
        updated_at=incident.updated_at,
    )


async def maintenance_info(request: Request, session: AsyncSession) -> MaintenanceInfo:
    status = await maintenance.maintenance_status(session, request.app.state.ops_config)
    return MaintenanceInfo(
        agent_enabled=status.agent_enabled,
        auto_remediation_enabled=status.auto_remediation_enabled,
    )


async def _load(session: AsyncSession, incident_id: uuid.UUID, *, lock: bool = False) -> Incident:
    stmt = select(Incident).where(Incident.id == incident_id)
    if lock:
        stmt = stmt.with_for_update()
    incident = await session.scalar(stmt)
    if incident is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)
    return incident


def _conflict(exc: svc.IllegalTransitionError) -> AppError:
    return AppError(
        409,
        ErrorCode.CONFLICT,
        str(exc),
        details=[{"status": exc.current, "allowed": sorted(svc.allowed_transitions(exc.current))}],
    )


async def _commit(
    request: Request,
    session: AsyncSession,
    events: list[svc.PendingEvent],
    incident: Incident | None = None,
) -> None:
    await session.commit()
    if incident is not None:
        await session.refresh(incident)  # updated_at 由資料庫產生
    await svc.publish_events(request.app.state.redis.client, events)


# ---- SSE（路由要在 /ops/incidents/{incident_id} 之前註冊） ----


@router.post(
    "/ops/events/ticket", response_model=SuccessResponse[TicketData], responses=_errors(401, 403)
)
async def create_ops_ticket(request: Request, current: ReadUser) -> SuccessResponse[TicketData]:
    """維運中心 SSE 用的一次性 ticket（綁目前使用者，不綁 Project）。"""
    settings = _settings(request)
    ticket = await issue_scoped_ticket(
        request.app.state.redis.client, settings, user_id=current.user.id, scope=TICKET_SCOPE
    )
    return SuccessResponse(
        data=TicketData(ticket=ticket, expires_in=settings.sse_ticket_ttl_seconds)
    )


@router.get(
    "/ops/incidents/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}, **_errors(401, 403, 422)},
)
async def incident_events_stream(
    request: Request,
    session: SessionDep,
    ticket: Annotated[str, Query(description="POST /ops/events/ticket 取得的一次性 ticket")],
    incident_id: Annotated[uuid.UUID | None, Query(description="只看這筆異常")] = None,
    last_event_id_query: Annotated[str | None, Query(alias="last_event_id")] = None,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """全域的異常事件（`incident.created`／`incident.updated`／`incident.action`）。"""
    user_id = await consume_scoped_ticket(
        request.app.state.redis.client, _settings(request), ticket, TICKET_SCOPE
    )
    if user_id is None:
        raise AppError(401, ErrorCode.UNAUTHORIZED, "事件連線憑證無效或已過期，請重新連線")
    user = await session.get(UserModel, user_id)
    if user is None or user.status != ACTIVE_STATUS:
        raise AppError(401, ErrorCode.UNAUTHORIZED, "登入已失效，請重新登入")
    request.state.user_id = user.id
    if READ_PERMISSION not in await load_permission_codes(session, user.id):
        raise AppError(403, ErrorCode.FORBIDDEN, "沒有執行此操作的權限")
    await session.close()
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    settings = _settings(request)
    stream = incident_stream(
        factory=factory,
        redis=request.app.state.redis.client,
        last_event_id=parse_last_event_id(last_event_id_header, last_event_id_query),
        heartbeat_seconds=settings.sse_heartbeat_seconds,
        poll_seconds=getattr(request.app.state, "incident_stream_poll_seconds", 5.0),
        incident_id=incident_id,
    )
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)


# ---- 查詢 ----


@router.get(
    "/ops/incidents",
    response_model=SuccessResponse[list[IncidentItem]],
    responses=_errors(401, 403, 422),
)
async def list_incidents(
    _: ReadUser,
    session: SessionDep,
    severity: Annotated[list[Severity] | None, Query(description="可重複")] = None,
    status: Annotated[list[IncidentStatus] | None, Query(description="可重複")] = None,
    open_only: Annotated[bool, Query(description="只看未關閉的")] = False,
    service: Annotated[str | None, Query(max_length=100)] = None,
    application_id: Annotated[uuid.UUID | None, Query()] = None,
    rule_code: Annotated[str | None, Query(max_length=100)] = None,
    source: Annotated[IncidentSource | None, Query()] = None,
    assigned_to: Annotated[uuid.UUID | None, Query()] = None,
    since: Annotated[
        datetime | None, Query(alias="from", description="最近一次觸發在這之後（含）")
    ] = None,
    until: Annotated[
        datetime | None, Query(alias="to", description="第一次觸發在這之前（含）")
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
) -> SuccessResponse[list[IncidentItem]]:
    """異常紀錄，依最近一次觸發時間新到舊。時間篩選取「與區間重疊」的異常。"""
    conditions: list[ColumnElement[bool]] = []
    if severity:
        conditions.append(Incident.severity.in_(severity))
    if status:
        conditions.append(Incident.status.in_(status))
    if open_only:
        conditions.append(Incident.status.in_(svc.OPEN_STATUSES))
    if service:
        conditions.append(Incident.service == service)
    if application_id is not None:
        conditions.append(Incident.application_id == application_id)
    if rule_code:
        conditions.append(Incident.rule_code == rule_code)
    if source is not None:
        conditions.append(Incident.source == source)
    if assigned_to is not None:
        conditions.append(Incident.assigned_to == assigned_to)
    if since is not None:
        conditions.append(Incident.last_seen >= since)
    if until is not None:
        conditions.append(Incident.first_seen <= until)
    where = and_(*conditions) if conditions else None
    count_stmt = select(func.count()).select_from(Incident)
    stmt = select(Incident)
    if where is not None:
        count_stmt = count_stmt.where(where)
        stmt = stmt.where(where)
    total = await session.scalar(count_stmt) or 0
    rows = await session.scalars(
        stmt.order_by(Incident.last_seen.desc(), Incident.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    return SuccessResponse(
        data=[IncidentItem.model_validate(row) for row in rows],
        meta={"page": page, "page_size": page_size, "total": total},
    )


@router.get(
    "/ops/incidents/{incident_id}",
    response_model=SuccessResponse[IncidentDetail],
    responses=_errors(401, 403, 404),
)
async def get_incident(
    request: Request, incident_id: uuid.UUID, _: ReadUser, session: SessionDep
) -> SuccessResponse[IncidentDetail]:
    """詳情；`maintenance` 帶 A12 是否啟用與自動修復總開關（決定前端顯示哪些按鈕）。"""
    incident = await _load(session, incident_id)
    return SuccessResponse(data=detail_of(incident, await maintenance_info(request, session)))


@router.get(
    "/ops/incidents/{incident_id}/events",
    response_model=SuccessResponse[list[IncidentEventItem]],
    responses=_errors(401, 403, 404),
)
async def get_incident_timeline(
    incident_id: uuid.UUID, _: ReadUser, session: SessionDep
) -> SuccessResponse[list[IncidentEventItem]]:
    """時間軸：告警→建立→（診斷→動作→驗證）→人工備註→關閉，依發生順序。"""
    await _load(session, incident_id)
    rows = await session.scalars(
        select(IncidentEvent)
        .where(IncidentEvent.incident_id == incident_id)
        .order_by(IncidentEvent.id)
        .limit(TIMELINE_LIMIT)
    )
    return SuccessResponse(
        data=[IncidentEventItem.model_validate(svc.serialize_event(row)) for row in rows]
    )


# ---- 處置 ----


async def _transition(
    request: Request,
    session: SessionDep,
    audit: AuditRecorder,
    current: CurrentUser,
    incident_id: uuid.UUID,
    target: str,
    payload: TransitionRequest | None,
    action: str,
) -> SuccessResponse[IncidentDetail]:
    note = payload.note if payload else None
    incident = await _load(session, incident_id, lock=True)
    previous = incident.status
    try:
        events = [
            await svc.transition(
                session, incident, target, actor="user", actor_user_id=current.user.id, note=note
            )
        ]
    except svc.IllegalTransitionError as exc:
        raise _conflict(exc) from None
    if target == "acknowledged" and incident.assigned_to is None:
        assigned = await svc.assign(
            session, incident, current.user.id, actor_user_id=current.user.id
        )
        if assigned is not None:
            events.append(assigned)
    await _commit(request, session, events, incident)
    await audit.record(
        f"ops.incident.{action}",
        RESOURCE_TYPE,
        incident.id,
        {"from": previous, "to": target, "note": note, "rule_code": incident.rule_code},
    )
    return SuccessResponse(data=detail_of(incident))


@router.post(
    "/ops/incidents/{incident_id}/acknowledge",
    response_model=SuccessResponse[IncidentDetail],
    responses=_errors(401, 403, 404, 409, 422),
)
async def acknowledge_incident(
    request: Request,
    incident_id: uuid.UUID,
    current: ManageUser,
    session: SessionDep,
    audit: AuditDep,
    payload: TransitionRequest | None = None,
) -> SuccessResponse[IncidentDetail]:
    """確認（open → acknowledged）；還沒有負責人時指派給自己。"""
    return await _transition(
        request, session, audit, current, incident_id, "acknowledged", payload, "acknowledged"
    )


@router.post(
    "/ops/incidents/{incident_id}/escalate",
    response_model=SuccessResponse[IncidentDetail],
    responses=_errors(401, 403, 404, 409, 422),
)
async def escalate_incident(
    request: Request,
    incident_id: uuid.UUID,
    current: ManageUser,
    session: SessionDep,
    audit: AuditDep,
    payload: TransitionRequest | None = None,
) -> SuccessResponse[IncidentDetail]:
    """轉人工處理（acknowledged／diagnosing／auto_fixing → waiting_human）。"""
    return await _transition(
        request, session, audit, current, incident_id, "waiting_human", payload, "escalated"
    )


@router.post(
    "/ops/incidents/{incident_id}/resolve",
    response_model=SuccessResponse[IncidentDetail],
    responses=_errors(401, 403, 404, 409, 422),
)
async def resolve_incident(
    request: Request,
    incident_id: uuid.UUID,
    current: ManageUser,
    session: SessionDep,
    audit: AuditDep,
    payload: TransitionRequest | None = None,
) -> SuccessResponse[IncidentDetail]:
    """標記已解決（auto_fixing／waiting_human → resolved）。之後同指紋再觸發會開新的一筆。"""
    return await _transition(
        request, session, audit, current, incident_id, "resolved", payload, "resolved"
    )


@router.post(
    "/ops/incidents/{incident_id}/false-positive",
    response_model=SuccessResponse[IncidentDetail],
    responses=_errors(401, 403, 404, 409, 422),
)
async def mark_false_positive(
    request: Request,
    incident_id: uuid.UUID,
    current: ManageUser,
    session: SessionDep,
    audit: AuditDep,
    payload: TransitionRequest | None = None,
) -> SuccessResponse[IncidentDetail]:
    """標記誤報（任一狀態，已是誤報除外）。"""
    return await _transition(
        request, session, audit, current, incident_id, "false_positive", payload, "false_positive"
    )


@router.post(
    "/ops/incidents/{incident_id}/assign",
    response_model=SuccessResponse[IncidentDetail],
    responses=_errors(401, 403, 404, 409, 422),
)
async def assign_incident(
    request: Request,
    incident_id: uuid.UUID,
    payload: AssignRequest,
    current: ManageUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[IncidentDetail]:
    """指派負責人（需有 `ops.incidents.manage` 的啟用中使用者）；`assignee_id=null` 取消指派。"""
    incident = await _load(session, incident_id, lock=True)
    if payload.assignee_id is not None:
        assignee = await session.get(UserModel, payload.assignee_id)
        if assignee is None or assignee.status != ACTIVE_STATUS:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "指派對象不存在或已停用")
        if MANAGE_PERMISSION not in await load_permission_codes(session, assignee.id):
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "指派對象沒有處理異常紀錄的權限")
    previous = incident.assigned_to
    try:
        event = await svc.assign(
            session, incident, payload.assignee_id, actor_user_id=current.user.id, note=payload.note
        )
    except svc.IncidentClosedError:
        raise AppError(
            409,
            ErrorCode.CONFLICT,
            "異常紀錄已關閉，不能再指派",
            details=[{"status": incident.status}],
        ) from None
    if event is None:
        return SuccessResponse(data=detail_of(incident))
    await _commit(request, session, [event], incident)
    await audit.record(
        "ops.incident.assigned",
        RESOURCE_TYPE,
        incident.id,
        {"from": previous, "to": payload.assignee_id, "note": payload.note},
    )
    return SuccessResponse(data=detail_of(incident))


@router.post(
    "/ops/incidents/{incident_id}/notes",
    status_code=201,
    response_model=SuccessResponse[IncidentEventItem],
    responses=_errors(401, 403, 404, 422),
)
async def add_incident_note(
    request: Request,
    incident_id: uuid.UUID,
    payload: NoteRequest,
    current: ManageUser,
    session: SessionDep,
) -> SuccessResponse[IncidentEventItem]:
    """人工備註（任何狀態都可以）；寫進時間軸並推 `incident.action`。"""
    incident = await _load(session, incident_id)
    event = await svc.add_note(session, incident, payload.note, actor_user_id=current.user.id)
    await _commit(request, session, [event])
    return SuccessResponse(data=IncidentEventItem.model_validate(svc.serialize_event(event.event)))
