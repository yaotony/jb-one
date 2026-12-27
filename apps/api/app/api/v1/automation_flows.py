"""自動化流程（P6-b，#62）：定義、版本、啟用同步 n8n、執行紀錄、重跑。

| 端點 | 權限 |
|---|---|
| `GET /automation/catalog` | `automation.read` |
| `GET /automation-flows`、`GET /projects/{pid}/automation-flows` | `automation.read`＋可見性 |
| `POST /projects/{pid}/automation-flows` | 管理；未封存 |
| `GET /automation-flows/{id}`、`…/versions`、`…/versions/{v}`、`…/runs` | read＋可見性 |
| `PATCH /automation-flows/{id}`、`POST …/versions`、`POST …/activate` | 管理；未封存 |
| `POST /automation-flows/{id}/confirm`（AI 流程：綁定連線並啟用，P6-g2 #72） | 管理；未封存 |
| `POST /automation-flows/{id}/deactivate`、`DELETE /automation-flows/{id}` | 管理 |
| `POST /projects/{pid}/automation-flows/disable-all` | 只有 `automation.manage` |
| `POST /automation/runs/report` | n8n 的 HMAC 簽章（不需要登入） |
| `POST /automation/runs/{run_id}/rerun` | 管理（依執行紀錄的流程）；未封存 |

「管理」＝`automation.manage`，或 Project 的 owner 成員／部門範圍內的 projects.manage
（`services.automation_flows`）。看不到 Project 一律 404。

啟用：平台把目前版本推送到 n8n（建立或更新 workflow → activate），任何一步失敗回 502、狀態不變。
定義裡還有外部連線佔位（Workflow Agent 的草稿，P6-g2 #72）時回 409
`AUTOMATION_CONNECTION_REQUIRED`，要用「確認啟用」選連線（`services.automation_drafts`）。
停用：平台先停（狀態 disabled、未送出的副本事件改 failed），再盡力停用 n8n 的 workflow；
n8n 失敗仍回 200，`meta.n8n_synced=false`。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import ValidationError
from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import (
    AutomationFlow,
    AutomationFlowRun,
    AutomationFlowVersion,
    EventOutbox,
    Project,
    User,
)
from app.schemas.auth import MessageData
from app.schemas.automation import (
    AgentFlowInfo,
    AutomationCatalog,
    CatalogEventType,
    CreatorRef,
    DisableAllFailure,
    DisableAllResult,
    FlowConfirm,
    FlowCreate,
    FlowData,
    FlowStatus,
    FlowUpdate,
    LastRun,
    ProjectRef,
    RunData,
    RunReport,
    RunReportResult,
    RunStatus,
    VersionCreate,
    VersionData,
    VersionDetail,
)
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.services import automation_drafts as drafts
from app.services import automation_flows as flows
from app.services.audit import AuditRecorder, get_audit_recorder, system_entry
from app.services.automation_schedule import next_fire, normalize_cron
from app.services.event_delivery import SIGNATURE_HEADER, TIMESTAMP_HEADER, verify_signature
from app.services.events import EVENT_LABELS, EVENT_TYPES, SCHEDULE_TICK, emit_event
from app.services.n8n_api import N8nApi, N8nApiError, N8nWorkflowMissing
from app.services.n8n_proxy import n8n_client
from app.services.project_scope import build_scope, membership_roles, visible_projects

router = APIRouter(tags=["automation"])
logger = get_logger(__name__)

ReadUser = Annotated[CurrentUser, Depends(require_permissions("automation.read"))]
ManageUser = Annotated[CurrentUser, Depends(require_permissions(flows.MANAGE_PERMISSION))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

RESOURCE = "automation_flow"
PAGE_SIZE_MAX = 100
_TERMINAL = frozenset({"succeeded", "failed"})
_ERROR_STORE_LENGTH = 2000
_AUDIT_ERROR_LENGTH = 500


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _now() -> datetime:
    return datetime.now(UTC)


# ---- 序列化 ----


async def _serialize(
    session: AsyncSession,
    current: CurrentUser,
    rows: list[tuple[AutomationFlow, Project]],
) -> list[FlowData]:
    if not rows:
        return []
    scope = await build_scope(session, current)
    project_ids = list({project.id for _, project in rows})
    roles = await membership_roles(session, scope.user_id, project_ids)
    manage_all = current.has(flows.MANAGE_PERMISSION)
    flow_ids = [flow.id for flow, _ in rows]
    creator_ids = {flow.created_by for flow, _ in rows if flow.created_by is not None}
    creators: dict[uuid.UUID, str] = {}
    if creator_ids:
        creators = {
            user_id: username
            for user_id, username in (
                await session.execute(
                    select(User.id, User.username).where(User.id.in_(creator_ids))
                )
            ).all()
        }
    # 每條流程最新一筆執行紀錄（DISTINCT ON，一次查完，不會 N+1）
    last_runs = {
        run.flow_id: run
        for run in await session.scalars(
            select(AutomationFlowRun)
            .where(AutomationFlowRun.flow_id.in_(flow_ids))
            .ext(distinct_on(AutomationFlowRun.flow_id))
            .order_by(AutomationFlowRun.flow_id, AutomationFlowRun.created_at.desc())
        )
    }
    items: list[FlowData] = []
    for flow, project in rows:
        run = last_runs.get(flow.id)
        items.append(
            FlowData(
                id=flow.id,
                project=ProjectRef(id=project.id, name=project.name),
                name=flow.name,
                description=flow.description,
                trigger_event_type=flow.trigger_event_type,
                cron=flow.cron,
                status=flow.status,
                source=flow.source,
                current_version=flow.current_version,
                active_version=flow.active_version,
                n8n_workflow_id=flow.n8n_workflow_id,
                next_run_at=flow.next_run_at,
                last_run=None
                if run is None
                else LastRun(
                    id=run.id,
                    status=run.status,
                    started_at=run.started_at,
                    finished_at=run.finished_at,
                    created_at=run.created_at,
                ),
                can_manage=manage_all or scope.can_write(project, roles.get(project.id)),
                created_by=None
                if flow.created_by is None or flow.created_by not in creators
                else CreatorRef(id=flow.created_by, username=creators[flow.created_by]),
                activated_at=flow.activated_at,
                created_at=flow.created_at,
                updated_at=flow.updated_at,
                source_task_id=flow.source_task_id,
                agent=_agent_info(flow),
            )
        )
    return items


def _agent_info(flow: AutomationFlow) -> AgentFlowInfo | None:
    """Workflow Agent 產生的流程（P6-g2 #72）：從 `agent_spec` 取摘要、連線與需人工提供的項目。"""
    spec = flow.agent_spec
    if flow.source != "agent" or not isinstance(spec, dict) or flow.agent_key is None:
        return None
    try:
        return AgentFlowInfo.model_validate(
            {
                "key": flow.agent_key,
                "summary": str(spec.get("description") or flow.description or ""),
                "manual_inputs": spec.get("manual_inputs") or [],
                "connections": spec.get("connections") or [],
            }
        )
    except ValidationError:
        return None


async def _flow_data(session: AsyncSession, current: CurrentUser, flow_id: uuid.UUID) -> FlowData:
    row = (
        await session.execute(
            select(AutomationFlow, Project)
            .join(Project, Project.id == AutomationFlow.project_id)
            .where(AutomationFlow.id == flow_id)
            .execution_options(populate_existing=True)
        )
    ).one()
    return (await _serialize(session, current, [(row[0], row[1])]))[0]


async def _version_rows(
    session: AsyncSession, stmt: Select[AutomationFlowVersion]
) -> list[AutomationFlowVersion]:
    return list((await session.scalars(stmt)).all())


async def _creator_map(
    session: AsyncSession, ids: set[uuid.UUID | None]
) -> dict[uuid.UUID, CreatorRef]:
    wanted = {user_id for user_id in ids if user_id is not None}
    if not wanted:
        return {}
    rows = await session.execute(select(User.id, User.username).where(User.id.in_(wanted)))
    return {user_id: CreatorRef(id=user_id, username=name) for user_id, name in rows.all()}


def _version_data(
    version: AutomationFlowVersion, creators: dict[uuid.UUID, CreatorRef]
) -> dict[str, Any]:
    return {
        "id": version.id,
        "flow_id": version.flow_id,
        "version": version.version,
        "node_types": list(version.node_types),
        "node_count": len(version.definition.get("nodes", [])),
        "note": version.note,
        "created_by": creators.get(version.created_by) if version.created_by else None,
        "created_at": version.created_at,
    }


def _run_data(run: AutomationFlowRun, event_type: str | None) -> RunData:
    return RunData(
        id=run.id,
        flow_id=run.flow_id,
        flow_version=run.flow_version,
        event_id=run.event_id,
        event_type=event_type,
        n8n_execution_id=run.n8n_execution_id,
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
        error=run.error,
        rerun_of=run.rerun_of,
        created_at=run.created_at,
    )


# ---- 目錄與列表 ----


@router.get(
    "/automation/catalog",
    response_model=SuccessResponse[AutomationCatalog],
    responses=_errors(401, 403),
)
async def get_catalog(request: Request, current: ReadUser) -> SuccessResponse[AutomationCatalog]:
    """建立流程時可選的觸發事件、允許的節點型別、排程時區。"""
    return SuccessResponse(
        data=AutomationCatalog(
            event_types=[
                CatalogEventType(code=code, label=EVENT_LABELS.get(code, code))
                for code in EVENT_TYPES
            ],
            allowed_node_types=sorted(flows.ALLOWED_NODE_TYPES),
            trigger_node_types=sorted(flows.TRIGGER_NODE_TYPES),
            schedule_timezone=_settings(request).automation_schedule_timezone,
        )
    )


async def _list(
    request: Request,
    session: AsyncSession,
    current: CurrentUser,
    *,
    project_id: uuid.UUID | None,
    status: FlowStatus | None,
    trigger_event_type: str | None,
    has_schedule: bool | None,
    page: int,
    page_size: int,
) -> SuccessResponse[list[FlowData]]:
    scope = await build_scope(session, current)
    visible_ids = visible_projects(scope).with_only_columns(Project.id).scalar_subquery()
    conditions: list[ColumnElement[bool]] = [AutomationFlow.project_id.in_(visible_ids)]
    if project_id is not None:
        conditions.append(AutomationFlow.project_id == project_id)
    if status is not None:
        conditions.append(AutomationFlow.status == status)
    if trigger_event_type:
        conditions.append(AutomationFlow.trigger_event_type == trigger_event_type)
    if has_schedule is not None:
        conditions.append(
            AutomationFlow.cron.is_not(None) if has_schedule else AutomationFlow.cron.is_(None)
        )
    total = (
        await session.scalar(select(func.count()).select_from(AutomationFlow).where(*conditions))
        or 0
    )
    order = (
        (AutomationFlow.next_run_at.asc().nulls_last(), AutomationFlow.name)
        if has_schedule
        else (AutomationFlow.updated_at.desc(), AutomationFlow.id)
    )
    rows = (
        await session.execute(
            select(AutomationFlow, Project)
            .join(Project, Project.id == AutomationFlow.project_id)
            .where(*conditions)
            .order_by(*order)
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
    ).all()
    items = await _serialize(session, current, [(flow, project) for flow, project in rows])
    return SuccessResponse(
        data=items,
        meta={
            "page": page,
            "page_size": page_size,
            "total": total,
            "schedule_timezone": _settings(request).automation_schedule_timezone,
        },
    )


@router.get(
    "/automation-flows",
    response_model=SuccessResponse[list[FlowData]],
    responses=_errors(401, 403),
)
async def list_flows(
    request: Request,
    current: ReadUser,
    session: SessionDep,
    project_id: uuid.UUID | None = None,
    status: FlowStatus | None = None,
    trigger_event_type: Annotated[str | None, Query(max_length=100)] = None,
    has_schedule: Annotated[bool | None, Query(description="true 只看排程型")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
) -> SuccessResponse[list[FlowData]]:
    """跨 Project 的流程列表（只含看得到的 Project）。`has_schedule=true` 時依下次執行時間排序。"""
    return await _list(
        request,
        session,
        current,
        project_id=project_id,
        status=status,
        trigger_event_type=trigger_event_type,
        has_schedule=has_schedule,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/projects/{project_id}/automation-flows",
    response_model=SuccessResponse[list[FlowData]],
    responses=_errors(401, 403, 404),
)
async def list_project_flows(
    request: Request,
    project_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    status: FlowStatus | None = None,
    trigger_event_type: Annotated[str | None, Query(max_length=100)] = None,
    has_schedule: bool | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
) -> SuccessResponse[list[FlowData]]:
    await flows.project_access(session, current, project_id)
    return await _list(
        request,
        session,
        current,
        project_id=project_id,
        status=status,
        trigger_event_type=trigger_event_type,
        has_schedule=has_schedule,
        page=page,
        page_size=page_size,
    )


# ---- 建立與修改 ----


def _check_trigger(trigger: str) -> None:
    if trigger not in EVENT_TYPES:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            f"不支援的觸發事件型別：{trigger}",
            details=[{"allowed": list(EVENT_TYPES)}],
        )


def _resolve_cron(trigger: str, cron: str | None) -> str | None:
    if trigger == SCHEDULE_TICK:
        if cron is None:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "排程觸發需要填 cron")
        return normalize_cron(cron)
    if cron is not None:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, "只有排程觸發可以設定 cron")
    return None


def _duplicate_name() -> AppError:
    return AppError(409, ErrorCode.CONFLICT, "這個專案已經有同名的自動化流程")


@router.post(
    "/projects/{project_id}/automation-flows",
    status_code=201,
    response_model=SuccessResponse[FlowData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def create_flow(
    project_id: uuid.UUID,
    payload: FlowCreate,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[FlowData]:
    """建立流程（草稿、版本 1）；要啟用才會推送到 n8n。"""
    project, can_manage = await flows.project_access(session, current, project_id)
    flows.require_manage(can_manage)
    flows.ensure_not_archived(project)
    _check_trigger(payload.trigger_event_type)
    cron = _resolve_cron(payload.trigger_event_type, payload.cron)
    normalized = flows.validate_definition(payload.definition)

    flow = AutomationFlow(
        id=uuid.uuid4(),
        project_id=project.id,
        name=payload.name,
        description=payload.description,
        trigger_event_type=payload.trigger_event_type,
        cron=cron,
        status="draft",
        source="manual",
        current_version=1,
        created_by=current.user.id,
    )
    session.add(flow)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise _duplicate_name() from None
    session.add(
        AutomationFlowVersion(
            flow_id=flow.id,
            version=1,
            definition=normalized.definition,
            node_types=normalized.node_types,
            note=payload.note,
            created_by=current.user.id,
        )
    )
    await session.commit()
    await audit.record(
        "automation.flow.create",
        RESOURCE,
        flow.id,
        {
            "project_id": project.id,
            "name": flow.name,
            "trigger_event_type": flow.trigger_event_type,
            "cron": flow.cron,
            "node_types": normalized.node_types,
        },
    )
    return SuccessResponse(data=await _flow_data(session, current, flow.id))


@router.get(
    "/automation-flows/{flow_id}",
    response_model=SuccessResponse[FlowData],
    responses=_errors(401, 403, 404),
)
async def get_flow(
    flow_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> SuccessResponse[FlowData]:
    await flows.load_flow_for_read(session, current, flow_id)
    return SuccessResponse(data=await _flow_data(session, current, flow_id))


@router.patch(
    "/automation-flows/{flow_id}",
    response_model=SuccessResponse[FlowData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def update_flow(
    request: Request,
    flow_id: uuid.UUID,
    payload: FlowUpdate,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[FlowData]:
    """改基本資料（名稱、說明、觸發、cron）；定義要用「新版本」。觸發改離排程時 cron 自動清空。"""
    flow, project, can_manage = await flows.load_flow_for_read(
        session, current, flow_id, for_update=True
    )
    flows.require_manage(can_manage)
    flows.ensure_not_archived(project)
    fields = payload.model_fields_set
    changes: dict[str, Any] = {}
    if "name" in fields:
        if payload.name is None:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "名稱不可為空")
        changes["name"] = payload.name
    if "description" in fields:
        changes["description"] = payload.description
    trigger = flow.trigger_event_type
    if "trigger_event_type" in fields:
        if payload.trigger_event_type is None:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "觸發事件型別不可為空")
        _check_trigger(payload.trigger_event_type)
        trigger = payload.trigger_event_type
    if "trigger_event_type" in fields or "cron" in fields:
        # 沒帶 cron：維持原值（仍是排程）或清空（改成非排程）
        kept = flow.cron if trigger == SCHEDULE_TICK else None
        cron = payload.cron if "cron" in fields else kept
        changes["trigger_event_type"] = trigger
        changes["cron"] = _resolve_cron(trigger, cron)
    changed = sorted(key for key, value in changes.items() if getattr(flow, key) != value)
    schedule_changed = bool({"cron", "trigger_event_type"} & set(changed))
    for key, value in changes.items():
        setattr(flow, key, value)
    if schedule_changed and flow.status == "active":
        flow.next_run_at = (
            next_fire(flow.cron, _settings(request).automation_schedule_timezone, _now())
            if flow.cron
            else None
        )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise _duplicate_name() from None
    await audit.record("automation.flow.update", RESOURCE, flow.id, {"fields": changed})
    return SuccessResponse(data=await _flow_data(session, current, flow.id))


# ---- 版本 ----


@router.get(
    "/automation-flows/{flow_id}/versions",
    response_model=SuccessResponse[list[VersionData]],
    responses=_errors(401, 403, 404),
)
async def list_versions(
    flow_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> SuccessResponse[list[VersionData]]:
    await flows.load_flow_for_read(session, current, flow_id)
    versions = await _version_rows(
        session,
        select(AutomationFlowVersion)
        .where(AutomationFlowVersion.flow_id == flow_id)
        .order_by(AutomationFlowVersion.version.desc()),
    )
    creators = await _creator_map(session, {version.created_by for version in versions})
    return SuccessResponse(
        data=[VersionData(**_version_data(version, creators)) for version in versions]
    )


@router.get(
    "/automation-flows/{flow_id}/versions/{version}",
    response_model=SuccessResponse[VersionDetail],
    responses=_errors(401, 403, 404),
)
async def get_version(
    flow_id: uuid.UUID, version: int, current: ReadUser, session: SessionDep
) -> SuccessResponse[VersionDetail]:
    await flows.load_flow_for_read(session, current, flow_id)
    row = await session.scalar(
        select(AutomationFlowVersion).where(
            AutomationFlowVersion.flow_id == flow_id, AutomationFlowVersion.version == version
        )
    )
    if row is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個版本")
    creators = await _creator_map(session, {row.created_by})
    return SuccessResponse(
        data=VersionDetail(**_version_data(row, creators), definition=row.definition)
    )


@router.post(
    "/automation-flows/{flow_id}/versions",
    status_code=201,
    response_model=SuccessResponse[VersionDetail],
    responses=_errors(401, 403, 404, 409, 422),
)
async def create_version(
    flow_id: uuid.UUID,
    payload: VersionCreate,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[VersionDetail]:
    """儲存新版本（舊版本不變）。已啟用的流程不會自動推送，要再按「重新啟用」。"""
    flow, project, can_manage = await flows.load_flow_for_read(
        session, current, flow_id, for_update=True
    )
    flows.require_manage(can_manage)
    flows.ensure_not_archived(project)
    normalized = flows.validate_definition(payload.definition)
    flow.current_version += 1
    row = AutomationFlowVersion(
        flow_id=flow.id,
        version=flow.current_version,
        definition=normalized.definition,
        node_types=normalized.node_types,
        note=payload.note,
        created_by=current.user.id,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    await audit.record(
        "automation.flow.version.create",
        RESOURCE,
        flow.id,
        {"version": row.version, "node_count": len(normalized.definition["nodes"])},
    )
    creators = await _creator_map(session, {row.created_by})
    return SuccessResponse(
        data=VersionDetail(**_version_data(row, creators), definition=row.definition)
    )


# ---- 啟用、停用、刪除 ----


def _n8n_api(request: Request, api_key: str) -> N8nApi:
    settings = _settings(request)
    return N8nApi(n8n_client(request.app), api_key, settings.n8n_api_timeout_seconds)


@router.post(
    "/automation-flows/{flow_id}/activate",
    response_model=SuccessResponse[FlowData],
    responses=_errors(401, 403, 404, 409, 502, 503),
)
async def activate_flow(
    request: Request,
    flow_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[FlowData]:
    """把目前版本推送到 n8n 並啟用；已啟用時用最新版本覆寫（重新啟用）。

    AI 產生、還沒綁外部連線的流程回 409 `AUTOMATION_CONNECTION_REQUIRED`（要用「確認啟用」）。
    """
    flow, project, can_manage = await flows.load_flow_for_read(
        session, current, flow_id, for_update=True
    )
    flows.require_manage(can_manage)
    flows.ensure_not_archived(project)
    version = await _current_version(session, flow)
    await drafts.ensure_connections_bound(session, flow, version.definition)
    return await _push_and_activate(request, session, audit, current, flow, project, version)


async def _current_version(session: AsyncSession, flow: AutomationFlow) -> AutomationFlowVersion:
    version = await session.scalar(
        select(AutomationFlowVersion).where(
            AutomationFlowVersion.flow_id == flow.id,
            AutomationFlowVersion.version == flow.current_version,
        )
    )
    assert version is not None  # noqa: S101 - 版本與流程同交易建立
    return version


async def _push_and_activate(
    request: Request,
    session: AsyncSession,
    audit: AuditRecorder,
    current: CurrentUser,
    flow: AutomationFlow,
    project: Project,
    version: AutomationFlowVersion,
) -> SuccessResponse[FlowData]:
    """推送 `version` 到 n8n 並啟用（建立或更新 workflow → activate）；失敗回 502、狀態不變。"""
    settings = _settings(request)
    api_key = settings.n8n_api_key_value
    if api_key is None:
        raise AppError(
            503,
            ErrorCode.N8N_NOT_CONFIGURED,
            "尚未設定 N8N_API_KEY，無法把流程推送到 n8n（請 IT Admin 在 n8n 建立 API key）",
        )
    secret = (
        settings.n8n_webhook_secret.get_secret_value()
        if settings.n8n_webhook_secret is not None
        else None
    )
    body = flows.build_n8n_workflow(
        flow,
        version,
        project,
        webhook_secret=secret,
        internal_secret=settings.internal_service_secret_value,
    )
    api = _n8n_api(request, api_key)
    try:
        if flow.n8n_workflow_id is not None:
            try:
                await api.update_workflow(flow.n8n_workflow_id, body)
            except N8nWorkflowMissing:
                flow.n8n_workflow_id = await api.create_workflow(body)
        else:
            flow.n8n_workflow_id = await api.create_workflow(body)
        await api.activate(flow.n8n_workflow_id)
    except N8nApiError as exc:
        # 狀態不變；剛建立的 workflow id 仍保留，下次啟用改走更新
        await session.commit()
        logger.warning(
            "automation_flow_activate_failed",
            flow_id=str(flow.id),
            step=exc.step,
            status=exc.status,
        )
        await audit.record(
            "automation.flow.activate_failed",
            RESOURCE,
            flow.id,
            {"version": flow.current_version, **exc.detail()},
        )
        raise AppError(
            502, ErrorCode.N8N_SYNC_FAILED, f"n8n 同步失敗：{exc.summary}", details=[exc.detail()]
        ) from None
    now = _now()
    flow.status = "active"
    flow.active_version = flow.current_version
    flow.activated_at = now
    flow.next_run_at = (
        next_fire(flow.cron, settings.automation_schedule_timezone, now) if flow.cron else None
    )
    await session.commit()
    await audit.record(
        "automation.flow.activate",
        RESOURCE,
        flow.id,
        {"version": flow.active_version, "n8n_workflow_id": flow.n8n_workflow_id},
    )
    return SuccessResponse(data=await _flow_data(session, current, flow.id))


@router.post(
    "/automation-flows/{flow_id}/confirm",
    response_model=SuccessResponse[FlowData],
    responses=_errors(401, 403, 404, 409, 422, 502, 503),
)
async def confirm_flow(
    request: Request,
    flow_id: uuid.UUID,
    payload: FlowConfirm,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[FlowData]:
    """確認啟用 Workflow Agent 產生的流程（P6-g2 #72）：綁定外部連線（必要時產新版本）後推送並啟用。

    `connections`：連線 key → 外部連線 ID；只有一條可用連線的 key 可以省略。缺連線回 409
    `AUTOMATION_CONNECTION_REQUIRED`（`details` 列出可選的連線），指定的連線不能用回 422。
    """
    flow, project, can_manage = await flows.load_flow_for_read(
        session, current, flow_id, for_update=True
    )
    flows.require_manage(can_manage)
    flows.ensure_not_archived(project)
    if flow.source != drafts.AGENT_SOURCE:
        raise AppError(
            409, ErrorCode.CONFLICT, "只有 AI 產生的流程需要確認；這條流程請直接按「啟用」"
        )
    version = await _current_version(session, flow)
    bound = await drafts.bind_connections(session, flow, version.definition, payload.connections)
    if bound is not None:
        definition, connections = bound
        normalized = flows.validate_definition(definition)
        flow.current_version += 1
        version = AutomationFlowVersion(
            flow_id=flow.id,
            version=flow.current_version,
            definition=normalized.definition,
            node_types=normalized.node_types,
            note="確認啟用：綁定外部連線",
            created_by=current.user.id,
        )
        session.add(version)
        # 記下綁定的連線：Agent 之後重新產生同一條流程時沿用，不用再選一次
        flow.agent_spec = drafts.with_bindings(flow.agent_spec or {}, connections)
        await session.flush()
        await audit.record(
            "automation.flow.version.create",
            RESOURCE,
            flow.id,
            {
                "version": flow.current_version,
                "node_count": len(normalized.definition["nodes"]),
                "connections": connections,
            },
        )
    return await _push_and_activate(request, session, audit, current, flow, project, version)


async def _deactivate_in_n8n(request: Request, workflow_id: str | None) -> tuple[bool, str | None]:
    """盡力停用 n8n 的 workflow；回 (是否同步成功, 錯誤訊息)。n8n 找不到 workflow 視為已停用。"""
    if workflow_id is None:
        return True, None
    api_key = _settings(request).n8n_api_key_value
    if api_key is None:
        return False, "N8N_API_KEY 未設定"
    try:
        await _n8n_api(request, api_key).deactivate(workflow_id)
    except N8nWorkflowMissing:
        return True, None
    except N8nApiError as exc:
        logger.warning("automation_flow_n8n_deactivate_failed", step=exc.step, status=exc.status)
        return False, exc.summary
    return True, None


@router.post(
    "/automation-flows/{flow_id}/deactivate",
    response_model=SuccessResponse[FlowData],
    responses=_errors(401, 403, 404, 409),
)
async def deactivate_flow(
    request: Request,
    flow_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[FlowData]:
    """平台先停，再盡力停用 n8n；n8n 失敗仍回 200（`meta.n8n_synced=false`）。已停用時冪等。"""
    flow, _, can_manage = await flows.load_flow_for_read(session, current, flow_id, for_update=True)
    flows.require_manage(can_manage)
    if flow.status == "draft":
        raise AppError(409, ErrorCode.CONFLICT, "草稿流程尚未啟用，不需要停用")
    transitioned = flow.status == "active"
    blocked = 0
    if transitioned:
        blocked = await flows.disable_flow_locally(session, flow, _now())
    workflow_id = flow.n8n_workflow_id
    await session.commit()
    synced, error = await _deactivate_in_n8n(request, workflow_id)
    if transitioned:
        await audit.record(
            "automation.flow.deactivate",
            RESOURCE,
            flow.id,
            {"blocked_events": blocked, "n8n_synced": synced, "n8n_error": error},
        )
    data = await _flow_data(session, current, flow.id)
    return SuccessResponse(data=data, meta={"n8n_synced": synced, "n8n_error": error})


@router.delete(
    "/automation-flows/{flow_id}",
    response_model=SuccessResponse[MessageData],
    responses=_errors(401, 403, 404, 409),
)
async def delete_flow(
    request: Request,
    flow_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[MessageData]:
    """硬刪除草稿或已停用的流程（版本、執行紀錄、副本事件一起刪）；啟用中回 409。"""
    flow, _, can_manage = await flows.load_flow_for_read(session, current, flow_id, for_update=True)
    flows.require_manage(can_manage)
    if flow.status == "active":
        raise AppError(409, ErrorCode.CONFLICT, "流程啟用中，請先停用再刪除")
    n8n_deleted = False
    api_key = _settings(request).n8n_api_key_value
    if flow.n8n_workflow_id is not None and api_key is not None:
        try:
            await _n8n_api(request, api_key).delete(flow.n8n_workflow_id)
            n8n_deleted = True
        except N8nWorkflowMissing:
            n8n_deleted = True
        except N8nApiError as exc:
            logger.warning(
                "automation_flow_n8n_delete_failed",
                flow_id=str(flow.id),
                step=exc.step,
                status=exc.status,
            )
    details = {"name": flow.name, "status": flow.status, "n8n_deleted": n8n_deleted}
    await session.delete(flow)
    await session.commit()
    await audit.record("automation.flow.delete", RESOURCE, flow_id, details)
    return SuccessResponse(data=MessageData(message="已刪除自動化流程"))


@router.post(
    "/projects/{project_id}/automation-flows/disable-all",
    response_model=SuccessResponse[DisableAllResult],
    responses=_errors(401, 403, 404),
)
async def disable_all_flows(
    request: Request,
    project_id: uuid.UUID,
    current: ManageUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[DisableAllResult]:
    """一鍵停用 Project 的全部啟用中流程（IT Admin 緊急止血用）；草稿與已停用的不動。"""
    project, _ = await flows.project_access(session, current, project_id)
    active = list(
        (
            await session.scalars(
                select(AutomationFlow)
                .where(AutomationFlow.project_id == project.id, AutomationFlow.status == "active")
                .order_by(AutomationFlow.created_at)
                .with_for_update()
            )
        ).all()
    )
    now = _now()
    targets: list[tuple[uuid.UUID, str | None]] = []
    for flow in active:
        await flows.disable_flow_locally(session, flow, now)
        targets.append((flow.id, flow.n8n_workflow_id))
    await session.commit()
    failures: list[DisableAllFailure] = []
    for flow_id, workflow_id in targets:
        synced, error = await _deactivate_in_n8n(request, workflow_id)
        if not synced:
            failures.append(DisableAllFailure(flow_id=flow_id, message=error or "n8n 同步失敗"))
    result = DisableAllResult(
        disabled_count=len(targets),
        flow_ids=[flow_id for flow_id, _ in targets],
        n8n_failed=failures,
    )
    await audit.record(
        "automation.flows.disable_all",
        "project",
        project.id,
        {
            "disabled_count": result.disabled_count,
            "flow_ids": result.flow_ids,
            "n8n_failed": [failure.flow_id for failure in failures],
        },
    )
    return SuccessResponse(data=result)


# ---- 執行紀錄 ----


@router.get(
    "/automation-flows/{flow_id}/runs",
    response_model=SuccessResponse[list[RunData]],
    responses=_errors(401, 403, 404),
)
async def list_runs(
    flow_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    status: RunStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
) -> SuccessResponse[list[RunData]]:
    await flows.load_flow_for_read(session, current, flow_id)
    conditions: list[ColumnElement[bool]] = [AutomationFlowRun.flow_id == flow_id]
    if status is not None:
        conditions.append(AutomationFlowRun.status == status)
    total = (
        await session.scalar(select(func.count()).select_from(AutomationFlowRun).where(*conditions))
        or 0
    )
    rows = (
        await session.execute(
            select(AutomationFlowRun, EventOutbox.event_type)
            .outerjoin(EventOutbox, EventOutbox.id == AutomationFlowRun.event_id)
            .where(*conditions)
            .order_by(AutomationFlowRun.created_at.desc(), AutomationFlowRun.id)
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
    ).all()
    return SuccessResponse(
        data=[_run_data(run, event_type) for run, event_type in rows],
        meta={"page": page, "page_size": page_size, "total": total},
    )


def _apply_report(run: AutomationFlowRun, report: RunReport, now: datetime) -> bool:
    """把回報套到執行紀錄；回傳這次是否轉成 failed。終態不會被 running 蓋回去。"""
    was_failed = run.status == "failed"
    if report.n8n_execution_id and run.n8n_execution_id is None:
        run.n8n_execution_id = report.n8n_execution_id
    if not (report.status == "running" and run.status in _TERMINAL):
        run.status = report.status
    if run.started_at is None:
        run.started_at = report.started_at or now
    if run.status in _TERMINAL:
        run.finished_at = report.finished_at or run.finished_at or now
    if report.error:
        run.error = report.error[:_ERROR_STORE_LENGTH]
    return run.status == "failed" and not was_failed


async def _find_run(
    session: AsyncSession, flow_id: uuid.UUID, report: RunReport
) -> AutomationFlowRun | None:
    if report.n8n_execution_id:
        run = await session.scalar(
            select(AutomationFlowRun)
            .where(
                AutomationFlowRun.flow_id == flow_id,
                AutomationFlowRun.n8n_execution_id == report.n8n_execution_id,
            )
            .with_for_update()
        )
        if run is not None:
            return run
    if report.event_id:
        return await session.scalar(
            select(AutomationFlowRun)
            .where(
                AutomationFlowRun.flow_id == flow_id,
                AutomationFlowRun.event_id == report.event_id,
                AutomationFlowRun.n8n_execution_id.is_(None),
                AutomationFlowRun.status == "queued",
            )
            .order_by(AutomationFlowRun.created_at)
            .limit(1)
            .with_for_update()
        )
    return None


@router.post(
    "/automation/runs/report",
    response_model=SuccessResponse[RunReportResult],
    responses=_errors(401, 404, 422, 503),
)
async def report_run(request: Request, session: SessionDep) -> SuccessResponse[RunReportResult]:
    """n8n 回報執行狀態（簽章同事件投遞：`X-JB-Timestamp`、`X-JB-Signature`，用原始 body 驗）。"""
    settings = _settings(request)
    if settings.n8n_webhook_secret is None:
        raise AppError(
            503, ErrorCode.SERVICE_UNAVAILABLE, "N8N_WEBHOOK_SECRET 未設定，無法驗證執行回報"
        )
    body = await request.body()
    timestamp = request.headers.get(TIMESTAMP_HEADER, "")
    signature = request.headers.get(SIGNATURE_HEADER, "")
    if not (
        timestamp
        and signature
        and verify_signature(
            settings.n8n_webhook_secret.get_secret_value(),
            timestamp=timestamp,
            body=body,
            signature=signature,
        )
    ):
        logger.warning("automation_run_report_bad_signature", has_signature=bool(signature))
        raise AppError(401, ErrorCode.UNAUTHORIZED, "簽章驗證失敗")
    try:
        report = RunReport.model_validate_json(body)
    except ValidationError as exc:
        details = [
            {"loc": list(error.get("loc", ())), "msg": error.get("msg", "")}
            for error in exc.errors()
        ]
        raise AppError(
            422, ErrorCode.VALIDATION_ERROR, "回報資料驗證失敗", details=details
        ) from None

    flow = await session.get(AutomationFlow, report.flow_id)
    if flow is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個自動化流程")
    if report.event_id is not None:
        event = await session.get(EventOutbox, report.event_id)
        if event is None or event.target_flow_id != flow.id:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到這條流程的這個事件")

    now = _now()
    run = await _find_run(session, flow.id, report)
    if run is None:
        candidate = AutomationFlowRun(
            id=uuid.uuid4(),
            flow_id=flow.id,
            flow_version=flow.active_version,
            event_id=report.event_id,
            n8n_execution_id=report.n8n_execution_id,
            status="queued",
        )
        try:
            async with session.begin_nested():
                session.add(candidate)
                await session.flush()
            run = candidate
        except IntegrityError:
            # 同一個 execution id 的回報同時抵達：別人先建好了，改更新那一筆
            run = await _find_run(session, flow.id, report)
            if run is None:
                raise
    became_failed = _apply_report(run, report, now)
    if became_failed:
        session.add(
            system_entry(
                "automation.run.failed",
                RESOURCE,
                flow.id,
                {
                    "run_id": run.id,
                    "event_id": run.event_id,
                    "n8n_execution_id": run.n8n_execution_id,
                    "error": (run.error or "")[:_AUDIT_ERROR_LENGTH],
                },
            )
        )
    await session.commit()
    return SuccessResponse(data=RunReportResult(run_id=run.id, status=run.status))


@router.post(
    "/automation/runs/{run_id}/rerun",
    status_code=201,
    response_model=SuccessResponse[RunData],
    responses=_errors(401, 403, 404, 409),
)
async def rerun(
    run_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[RunData]:
    """失敗的執行重跑：用原事件內容發一筆新的副本事件（新事件 ID）並建立 queued 執行紀錄。"""
    run = await session.get(AutomationFlowRun, run_id)
    if run is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這筆執行紀錄")
    try:
        flow, project, can_manage = await flows.load_flow_for_read(session, current, run.flow_id)
    except AppError:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這筆執行紀錄") from None
    flows.require_manage(can_manage)
    flows.ensure_not_archived(project)
    if run.status != "failed":
        raise AppError(409, ErrorCode.CONFLICT, "只有失敗的執行可以重跑")
    if flow.status != "active":
        raise AppError(409, ErrorCode.CONFLICT, "流程未啟用，請先啟用再重跑")
    original = await session.get(EventOutbox, run.event_id) if run.event_id else None
    if original is not None:
        event = await emit_event(
            session,
            original.event_type,
            project_id=original.project_id,
            actor_user_id=original.actor_user_id,
            occurred_at=original.occurred_at,
            target_flow_id=flow.id,
            data={**original.payload, "rerun_of_event_id": original.id, "flow_id": flow.id},
        )
    elif flow.trigger_event_type == SCHEDULE_TICK:
        now = _now()
        event = await emit_event(
            session,
            SCHEDULE_TICK,
            project_id=project.id,
            actor_user_id=None,
            occurred_at=now,
            target_flow_id=flow.id,
            data={
                "flow_id": flow.id,
                "flow_name": flow.name,
                "scheduled_for": now.isoformat(),
                "project": {"id": project.id, "name": project.name},
                "rerun_of_run_id": run.id,
            },
        )
    else:
        raise AppError(409, ErrorCode.CONFLICT, "原事件已不存在，無法重跑")
    new_run = AutomationFlowRun(
        id=uuid.uuid4(),
        flow_id=flow.id,
        flow_version=flow.active_version,
        event_id=event.id,
        status="queued",
        rerun_of=run.id,
        created_by=current.user.id,
    )
    session.add(new_run)
    await session.commit()
    await session.refresh(new_run)
    await audit.record(
        "automation.run.rerun",
        RESOURCE,
        flow.id,
        {"flow_id": flow.id, "run_id": run.id, "new_run_id": new_run.id, "event_id": event.id},
    )
    return SuccessResponse(data=_run_data(new_run, event.event_type))
