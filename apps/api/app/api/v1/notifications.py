"""`/api/v1/notifications`：平台內通知（#48 的最小版本；Teams／Email 在 Phase 6）。

登入即可使用，只看得到、改得到自己的通知（別人的通知一律 404）。

| 端點 | 說明 |
|---|---|
| `GET /notifications` | 自己的通知，新到舊；`unread_only`、分頁；`meta.unread` 是未讀總數 |
| `POST /notifications/{id}/read` | 標記一則已讀（已讀過不變） |
| `POST /notifications/read-all` | 全部標記已讀 |
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.core.errors import AppError
from app.models import Notification
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.incidents import NotificationItem, ReadAllResult

router = APIRouter(prefix="/notifications", tags=["notifications"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


async def _unread(session: AsyncSession, user_id: uuid.UUID) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
    )
    return int(count or 0)


@router.get("", response_model=SuccessResponse[list[NotificationItem]], responses=_errors(401, 422))
async def list_notifications(
    current: CurrentUserDep,
    session: SessionDep,
    unread_only: Annotated[bool, Query()] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessResponse[list[NotificationItem]]:
    conditions = [Notification.user_id == current.user.id]
    if unread_only:
        conditions.append(Notification.read_at.is_(None))
    total = await session.scalar(select(func.count()).select_from(Notification).where(*conditions))
    rows = await session.scalars(
        select(Notification)
        .where(*conditions)
        .order_by(Notification.created_at.desc(), Notification.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    return SuccessResponse(
        data=[NotificationItem.model_validate(row) for row in rows],
        meta={
            "page": page,
            "page_size": page_size,
            "total": int(total or 0),
            "unread": await _unread(session, current.user.id),
        },
    )


@router.post("/read-all", response_model=SuccessResponse[ReadAllResult], responses=_errors(401))
async def mark_all_read(
    current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[ReadAllResult]:
    result = await session.execute(
        update(Notification)
        .where(Notification.user_id == current.user.id, Notification.read_at.is_(None))
        .values(read_at=datetime.now(UTC))
    )
    await session.commit()
    return SuccessResponse(data=ReadAllResult(updated=int(getattr(result, "rowcount", 0) or 0)))


@router.post(
    "/{notification_id}/read",
    response_model=SuccessResponse[NotificationItem],
    responses=_errors(401, 404),
)
async def mark_read(
    notification_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[NotificationItem]:
    notification = await session.scalar(
        select(Notification)
        .where(Notification.id == notification_id, Notification.user_id == current.user.id)
        .with_for_update()
    )
    if notification is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這則通知")
    if notification.read_at is None:
        notification.read_at = datetime.now(UTC)
        await session.commit()
    return SuccessResponse(data=NotificationItem.model_validate(notification))
