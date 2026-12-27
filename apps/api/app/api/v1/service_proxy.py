"""`/api/v1/apps/{app_code}/{prod|test}/svc/{service}/{path}`：程式碼服務代理（P4-b #49）。

登入的使用者透過平台呼叫應用的程式碼服務；平台驗證身分與權限後，用應用專屬金鑰簽章
（`X-JB-One-*`），再把請求原樣轉給該環境部署的服務。細節見 `services/service_proxy.py` 與
docs/CODE_SERVICES.md。

環境（P5-e2 #77）：`/apps/{code}/prod/svc/...` 轉到正式環境的容器（`jb-one-svc-prod-…`，
使用者要有這個應用的應用角色，同 runtime 的正式環境）；`/apps/{code}/test/svc/...` 轉到測試環境
（Project 成員）。舊的 `/apps/{code}/svc/...` 是測試環境的別名（與 runtime 的 `/runtime/apps/...`
相同做法）。兩個環境的簽章金鑰不同（`derive_app_signing_key(..., environment)`）。

**Phase 3 runtime（#82）出現後，這條代理要搬到 runtime 的 `/apps/{app_code}/svc/...`**；
目前暫放在平台 api，只為了讓程式碼服務在 runtime 完成前就能被測試。

不放進 OpenAPI：同一條路由有五個 method，會產生重複的 operationId；路由文件在 docs/API_SPEC.md。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask
from starlette.responses import Response, StreamingResponse

from app.api.deps import CurrentUser, CurrentUserDep
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.middleware.request_context import REQUEST_ID_HEADER
from app.schemas.common import ErrorCode
from app.services.service_proxy import (
    ProxyEnvironment,
    application_user_ids,
    build_forward_headers,
    filter_response_headers,
    resolve_production_proxy_access,
    resolve_proxy_access,
    resolve_service_target,
    upstream_path,
)
from jb_one_codegen import derive_app_signing_key

logger = get_logger(__name__)

router = APIRouter(tags=["service-proxy"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _too_large(limit: int) -> AppError:
    return AppError(413, ErrorCode.PAYLOAD_TOO_LARGE, f"請求內容超過上限（{limit} bytes）")


async def _read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise _too_large(limit)
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise _too_large(limit)
        chunks.append(chunk)
    return b"".join(chunks)


_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]


@router.api_route(
    "/apps/{app_code}/svc/{service}/{path:path}", methods=_METHODS, include_in_schema=False
)
@router.api_route(
    "/apps/{app_code}/test/svc/{service}/{path:path}", methods=_METHODS, include_in_schema=False
)
async def proxy_to_test_service(
    app_code: str,
    service: str,
    path: str,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
) -> Response:
    """測試環境（舊路徑 `/apps/{code}/svc/...` 是別名）：Project 成員。"""
    return await _proxy(app_code, service, path, request, current, session, "test")


@router.api_route(
    "/apps/{app_code}/prod/svc/{service}/{path:path}", methods=_METHODS, include_in_schema=False
)
async def proxy_to_production_service(
    app_code: str,
    service: str,
    path: str,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
) -> Response:
    """正式環境：有這個應用的應用角色（明確指派或 DSL 預設角色）。"""
    return await _proxy(app_code, service, path, request, current, session, "production")


async def _proxy(
    app_code: str,
    service: str,
    path: str,
    request: Request,
    current: CurrentUser,
    session: AsyncSession,
    environment: ProxyEnvironment,
) -> Response:
    settings: Settings = request.app.state.settings
    if environment == "production":
        application = await resolve_production_proxy_access(session, current, app_code)
    else:
        application = (await resolve_proxy_access(session, current, app_code)).application
    target = await resolve_service_target(session, application, service, environment)
    # 先把路徑與 body 檢查完，再決定要不要連線；資料庫連線在這之後就用不到了
    forward_path = upstream_path(path)
    body = await _read_body(request, settings.service_proxy_max_body_bytes)

    user_id, department_id = application_user_ids(current)
    # 後面是串流轉送，可能持續很久；先把資料庫連線還回連線池
    await session.close()
    request_id = getattr(request.state, "request_id", None) or request.headers.get(
        REQUEST_ID_HEADER, ""
    )
    headers = build_forward_headers(
        request.headers,
        signing_key=derive_app_signing_key(
            settings.service_signing_secret_value, app_code, environment
        ),
        user_id=user_id,
        department_id=department_id,
        app_code=app_code,
        service=service,
        request_id=str(request_id),
    )
    url = httpx.URL(target.base_url.rstrip("/") + forward_path)
    raw_query: bytes = request.scope.get("query_string", b"")
    if raw_query:
        url = url.copy_with(query=raw_query)

    transport: httpx.AsyncBaseTransport | None = request.app.state.service_proxy_transport
    client = httpx.AsyncClient(transport=transport, timeout=settings.service_proxy_timeout_seconds)
    started = time.monotonic()
    try:
        upstream = await client.send(
            client.build_request(
                request.method, url, headers=headers, content=body if body else None
            ),
            stream=True,
        )
    except httpx.TimeoutException:
        await client.aclose()
        _log(app_code, service, request.method, 504, started)
        raise AppError(504, ErrorCode.SERVICE_TIMEOUT, "程式碼服務逾時沒有回應") from None
    except httpx.HTTPError:
        await client.aclose()
        _log(app_code, service, request.method, 502, started)
        raise AppError(502, ErrorCode.SERVICE_UNREACHABLE, "連不到程式碼服務") from None

    if upstream.status_code == 401:
        # 服務拒絕了平台的簽章（金鑰不一致或時鐘偏差）。不能把 401 原樣回給前端：
        # 前端會當成登入過期去 refresh token，造成循環
        await upstream.aclose()
        await client.aclose()
        logger.warning("service_proxy_signature_rejected", app_code=app_code, service=service)
        _log(app_code, service, request.method, 502, started)
        raise AppError(
            502, ErrorCode.SERVICE_SIGNATURE_REJECTED, "程式碼服務拒絕了平台的簽章，請聯絡管理員"
        )

    _log(app_code, service, request.method, upstream.status_code, started)

    async def close() -> None:
        await upstream.aclose()
        await client.aclose()

    async def stream() -> AsyncIterator[bytes]:
        # 串流中途出錯（服務斷線、逾時）時 BackgroundTask 不會執行，所以在這裡也要關
        try:
            if upstream.is_stream_consumed:  # 測試的 MockTransport 回應在建立時就已經讀完
                yield upstream.content
                return
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await close()

    response = StreamingResponse(
        stream(), status_code=upstream.status_code, background=BackgroundTask(close)
    )
    # 逐筆設定 header：同名 header 可以重複，順序也照服務回應
    response.raw_headers = [
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in filter_response_headers(list(upstream.headers.multi_items()))
    ]
    return response


def _log(app_code: str, service: str, method: str, status: int, started: float) -> None:
    """只記 app_code、service、method、status、耗時；不記任何 header 或簽章。"""
    logger.info(
        "service_proxy",
        app_code=app_code,
        service=service,
        method=method,
        status=status,
        duration_ms=round((time.monotonic() - started) * 1000),
    )
