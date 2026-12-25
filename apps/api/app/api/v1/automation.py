"""自動化（P6-a，#69）：n8n 編輯器的反向代理。

| 端點 | 權限 |
|---|---|
| `POST /automation/editor-session` | `automation.manage`（Bearer）→ 一次性網址 |
| `* /automation/n8n/{path}` | `automation.manage`（一次性 ticket → session cookie，或 Bearer） |

n8n 只在 compose 內部網路（`N8N_INTERNAL_URL`），不對外開 port；IT Admin 只能經這裡打開編輯器，
其他角色一律 403、未登入 401。認證與轉發細節見 `app/services/n8n_proxy.py`。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.api.deps import ACTIVE_STATUS, CurrentUser, require_permissions
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.security import InvalidAccessTokenError, decode_access_token
from app.models import User
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.services import n8n_proxy as proxy
from app.services.audit import AuditRecorder, client_ip, get_audit_recorder
from app.services.identity import load_permission_codes

router = APIRouter(tags=["automation"])
logger = get_logger(__name__)

MANAGE_PERMISSION = "automation.manage"
Manager = Annotated[CurrentUser, Depends(require_permissions(MANAGE_PERMISSION))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

_bearer = HTTPBearer(auto_error=False)
BearerDep = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
_PROXY_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_BODYLESS_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class EditorSession(BaseModel):
    url: str
    expires_in: int


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _unauthorized(message: str = "請先登入") -> AppError:
    return AppError(401, ErrorCode.UNAUTHORIZED, message)


@router.post(
    "/automation/editor-session",
    response_model=SuccessResponse[EditorSession],
    responses=_errors(401, 403),
)
async def create_editor_session(
    request: Request, current: Manager, audit: AuditDep
) -> SuccessResponse[EditorSession]:
    """簽發開啟 n8n 編輯器用的一次性網址（瀏覽器整頁打開；60 秒內有效、只能用一次）。"""
    settings = _settings(request)
    ticket = await proxy.issue_ticket(request.app.state.redis.client, settings, current.user.id)
    await audit.record("automation.editor.open", "automation_channel", "n8n", {})
    return SuccessResponse(
        data=EditorSession(
            url=f"{proxy.PROXY_PREFIX}/?{proxy.TICKET_PARAM}={ticket}",
            expires_in=settings.n8n_proxy_ticket_ttl_seconds,
        )
    )


async def _authorize(request: Request, session: AsyncSession, user_id: uuid.UUID) -> None:
    """帳號要啟用中（否則 401）且有 automation.manage（否則 403）；每次都從資料庫讀。"""
    user = await session.get(User, user_id)
    if user is None or user.status != ACTIVE_STATUS:
        raise _unauthorized("登入已失效，請重新登入")
    request.state.user_id = user.id
    if MANAGE_PERMISSION not in await load_permission_codes(session, user.id):
        raise AppError(403, ErrorCode.FORBIDDEN, "沒有開啟 n8n 編輯器的權限")


def _without_ticket(request: Request) -> str:
    query = urlencode(
        [(k, v) for k, v in request.query_params.multi_items() if k != proxy.TICKET_PARAM]
    )
    path = request.url.path
    return f"{path}?{query}" if query else path


async def _proxy_user(
    request: Request, credentials: HTTPAuthorizationCredentials | None
) -> uuid.UUID:
    settings = _settings(request)
    token = request.cookies.get(proxy.SESSION_COOKIE)
    if token:
        user_id = proxy.decode_session_token(settings, token)
        if user_id is not None:
            return user_id
    if credentials is not None and credentials.scheme.lower() == "bearer":
        try:
            return decode_access_token(settings, credentials.credentials).user_id
        except InvalidAccessTokenError:
            raise _unauthorized("登入已失效，請重新登入") from None
    raise _unauthorized("請從平台的自動化中心開啟 n8n 編輯器")


@router.api_route("/automation/n8n", methods=_PROXY_METHODS, include_in_schema=False)
async def proxy_root(request: Request) -> Response:
    target = f"{proxy.PROXY_PREFIX}/" + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(target, status_code=307)


@router.api_route("/automation/n8n/{path:path}", methods=_PROXY_METHODS, include_in_schema=False)
async def proxy_n8n(
    request: Request, path: str, session: SessionDep, credentials: BearerDep
) -> Response:
    settings = _settings(request)
    ticket = request.query_params.get(proxy.TICKET_PARAM)
    if ticket is not None:
        user_id = await proxy.consume_ticket(request.app.state.redis.client, settings, ticket)
        if user_id is None:
            raise _unauthorized("連結已失效，請從平台重新開啟 n8n 編輯器")
        await _authorize(request, session, user_id)
        redirect = RedirectResponse(_without_ticket(request), status_code=303)
        redirect.set_cookie(
            proxy.SESSION_COOKIE,
            proxy.create_session_token(settings, user_id),
            max_age=settings.n8n_proxy_session_ttl_seconds,
            path=proxy.PROXY_PREFIX,
            secure=settings.auth_cookie_secure,
            httponly=True,
            samesite="strict",
        )
        return redirect

    await _authorize(request, session, await _proxy_user(request, credentials))
    # 權限檢查完就放掉資料庫連線，不要在串流 n8n 回應的期間占著
    await session.close()

    client = proxy.n8n_client(request.app)
    headers = proxy.upstream_headers(
        list(request.headers.items()),
        drop_cookies=proxy.platform_cookie_names(settings),
        client_ip=client_ip(request),
        scheme=request.url.scheme,
        host=request.headers.get("host"),
    )
    content = None if request.method in _BODYLESS_METHODS else await request.body()
    # n8n 的推播（SSE）是長連線：不設讀取逾時，否則每隔逾時秒數就斷一次
    streaming = path.rstrip("/").endswith(
        "rest/push"
    ) or "text/event-stream" in request.headers.get("accept", "")
    upstream = client.build_request(
        request.method,
        "/" + path,
        params=list(request.query_params.multi_items()),
        headers=headers,
        content=content,
        timeout=httpx.Timeout(settings.n8n_proxy_timeout_seconds, read=None)
        if streaming
        else httpx.Timeout(settings.n8n_proxy_timeout_seconds),
    )
    try:
        response = await client.send(upstream, stream=True)
    except httpx.HTTPError as exc:
        logger.warning("n8n_proxy_unavailable", error=type(exc).__name__)
        raise AppError(
            503, ErrorCode.SERVICE_UNAVAILABLE, "n8n 目前無法連線，請稍後再試或聯絡資訊中心"
        ) from None
    downstream = StreamingResponse(
        response.aiter_raw(),
        status_code=response.status_code,
        background=BackgroundTask(response.aclose),
    )
    for name, value in proxy.downstream_headers(response, settings.n8n_internal_url):
        downstream.headers.append(name, value)
    return downstream
