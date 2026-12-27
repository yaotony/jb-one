"""`/api/v1`：QA 執行、測試案例與 QA 中心（P5-b1 #75）。

權限與檢查順序見 `app/services/qa_runs.py`。觸發後回 202，用 `GET /qa/runs/{id}` 輪詢或看 SSE
（`qa.started`、`qa.case.completed`、`qa.completed`；手動執行的事件 `task_id` 是 null，和手動部署、
手動建置相同的專案頻道）。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import Application, AppVersion, QaRun, TestCase
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.qa import (
    QaRunCreate,
    QaRunData,
    QaRunDetailData,
    QaRunLogData,
    QaRunStatus,
    TestCaseData,
)
from app.services import qa_runs
from app.services.applications import application_visibility, visible_application

logger = get_logger(__name__)

router = APIRouter(tags=["qa"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
PAGE_SIZE_MAX = 100
QUEUE_UNAVAILABLE_MESSAGE = "背景工作佇列暫時無法使用，QA 沒有開始；請稍後重試"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _enqueue(request: Request, qa_run_id: uuid.UUID) -> None:
    """交給 worker（預設 `agents` 佇列）；測試可用 `app.state.enqueue_qa_run` 換掉。"""
    enqueue = getattr(request.app.state, "enqueue_qa_run", None)
    if enqueue is None:
        from jb_one_worker.qa_tasks import enqueue_qa_run

        enqueue = enqueue_qa_run
    enqueue(qa_run_id)


@router.post(
    "/applications/{application_id}/qa/runs",
    status_code=202,
    response_model=SuccessResponse[QaRunData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def create_qa_run(
    application_id: uuid.UUID,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    payload: QaRunCreate | None = None,
) -> SuccessResponse[QaRunData]:
    """對測試版本（或指定版本）執行一次 QA（Project 成員或 `applications.manage`）。"""
    access = await visible_application(session, current, application_id=application_id)
    run = await qa_runs.create_run(
        session, current, access, payload.version_id if payload else None
    )
    try:
        _enqueue(request, run.id)
    except Exception:
        logger.exception("qa_run_enqueue_failed", qa_run_id=str(run.id))
        locked = await session.get(QaRun, run.id, with_for_update=True, populate_existing=True)
        if locked is not None and locked.status == "queued":
            await qa_runs.finish_without_running(
                session, locked, "error", ErrorCode.SERVICE_UNAVAILABLE, QUEUE_UNAVAILABLE_MESSAGE
            )
            await session.commit()
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, QUEUE_UNAVAILABLE_MESSAGE) from None
    # eager 模式（測試）下已在別的 session 跑完：重新讀這一列
    await session.refresh(run)
    [data] = await qa_runs.serialize_runs(session, current, [run])
    return SuccessResponse(data=data)


@router.post(
    "/qa/runs/{run_id}/cancel",
    response_model=SuccessResponse[QaRunData],
    responses=_errors(401, 403, 404, 409),
)
async def cancel_qa_run(
    run_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[QaRunData]:
    """取消進行中的 QA；執行中的會在下一個案例之前停下，之後不再呼叫 runtime。"""
    run, access = await qa_runs.visible_run(session, current, run_id)
    cancelled = await qa_runs.cancel_run(session, current, run, access.project)
    [data] = await qa_runs.serialize_runs(session, current, [cancelled])
    return SuccessResponse(data=data)


@router.get(
    "/applications/{application_id}/qa/runs",
    response_model=SuccessResponse[list[QaRunData]],
    responses=_errors(401, 403, 404),
)
async def list_application_qa_runs(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
) -> SuccessResponse[list[QaRunData]]:
    """這個應用的 QA 執行（新到舊）；`meta.can_run`：目前的使用者可以觸發這個應用的 QA。"""
    access = await visible_application(session, current, application_id=application_id)
    base = select(QaRun).where(QaRun.application_id == access.application.id)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.scalars(
        base.order_by(QaRun.created_at.desc(), QaRun.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    items = await qa_runs.serialize_runs(session, current, rows.all())
    can_run = await qa_runs.can_run_qa(session, current, access.project.id)
    return SuccessResponse(
        data=items,
        meta={"page": page, "page_size": page_size, "total": total, "can_run": can_run},
    )


@router.get(
    "/qa/runs",
    response_model=SuccessResponse[list[QaRunData]],
    responses=_errors(401, 403, 422),
)
async def list_qa_runs(
    current: CurrentUserDep,
    session: SessionDep,
    application_id: uuid.UUID | None = None,
    status: QaRunStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
) -> SuccessResponse[list[QaRunData]]:
    """QA 中心：全平台最近的執行（依可見性過濾）。

    `meta.pass_rates` 是看得到的應用最近 30 天的通過率。
    """
    visibility = await application_visibility(session, current)
    visible_apps = select(Application.id)
    if visibility is not None:
        visible_apps = visible_apps.where(visibility)
    conditions: list[ColumnElement[bool]] = [QaRun.application_id.in_(visible_apps)]
    if application_id is not None:
        conditions.append(QaRun.application_id == application_id)
    if status is not None:
        conditions.append(QaRun.status == status)
    base = select(QaRun).where(*conditions)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.scalars(
        base.order_by(QaRun.created_at.desc(), QaRun.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    items = await qa_runs.serialize_runs(session, current, rows.all())
    rate_apps = select(QaRun.application_id).where(QaRun.application_id.in_(visible_apps))
    if application_id is not None:
        rate_apps = rate_apps.where(QaRun.application_id == application_id)
    app_ids = list((await session.scalars(rate_apps.distinct())).all())
    rates = await qa_runs.pass_rates(session, app_ids)
    return SuccessResponse(
        data=items,
        meta={
            "page": page,
            "page_size": page_size,
            "total": total,
            "pass_rates": [rate.model_dump(mode="json") for rate in rates],
        },
    )


@router.get(
    "/qa/runs/{run_id}",
    response_model=SuccessResponse[QaRunDetailData],
    responses=_errors(401, 403, 404),
)
async def get_qa_run(
    run_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[QaRunDetailData]:
    """單次執行：各類型摘要與每個案例的結果。"""
    run, _ = await qa_runs.visible_run(session, current, run_id)
    return SuccessResponse(data=await qa_runs.run_detail(session, current, run))


@router.get(
    "/qa/runs/{run_id}/logs",
    response_model=SuccessResponse[QaRunLogData],
    responses=_errors(401, 403, 404),
)
async def get_qa_run_logs(
    run_id: uuid.UUID, request: Request, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[QaRunLogData]:
    """完整日誌（逐行加時間、遮罩秘密）；太長時只回結尾。"""
    run, _ = await qa_runs.visible_run(session, current, run_id)
    return SuccessResponse(data=qa_runs.read_run_log(run, request.app.state.settings))


@router.get(
    "/applications/{application_id}/test-cases",
    response_model=SuccessResponse[list[TestCaseData]],
    responses=_errors(401, 403, 404, 422),
)
async def list_test_cases(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    version_id: uuid.UUID | None = None,
) -> SuccessResponse[list[TestCaseData]]:
    """某一版的測試案例（省略 `version_id`＝目前的測試版本；還沒執行過 QA 的版本是空清單）。"""
    access = await visible_application(session, current, application_id=application_id)
    target = version_id or access.application.test_version_id
    if target is None:
        return SuccessResponse(data=[])
    version = await session.get(AppVersion, target)
    if version is None or version.application_id != access.application.id:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "找不到這個版本，或它不屬於這個應用",
            details=[{"field": "version_id", "message": "找不到這個版本，或它不屬於這個應用"}],
        )
    rows = await session.scalars(
        select(TestCase)
        .where(TestCase.app_version_id == version.id)
        .order_by(TestCase.created_at, TestCase.id)
    )
    return SuccessResponse(data=qa_runs.serialize_test_cases(rows.all()))
