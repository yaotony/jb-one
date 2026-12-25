"""`/api/v1/integrations`：外部連線管理（自動化中心 › API 整合，P6-d，#61）。

- 管理端點（`GET/POST /connections`、`GET/PATCH/DELETE /connections/{id}`、
  `POST /connections/{id}/test`）：需要 `integrations.manage`。
- `POST /connections/{id}/resolve`：不用登入，只認內部服務的 HMAC 簽章
  （見 `app/services/internal_auth.py`）。
- `POST /connections/{id}/invoke`（#63）：不用登入，只認通用內部 API 簽章；平台解出憑證後代 n8n 呼叫
  HTTP 連線（憑證不進 n8n，見 `app/services/integration_invoke.py`）。

憑證只能寫入、不能讀出：所有回應都沒有憑證，只有 `credentials_set` 與末 4 碼 `credential_hint`。
沒有設定 `INTEGRATIONS_ENCRYPTION_KEY`（development／test）時，管理端點回 503
`INTEGRATIONS_NOT_CONFIGURED`；權限檢查在前，所以未登入仍是 401、沒權限仍是 403。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.integrations import (
    ConnectionCreate,
    ConnectionItem,
    ConnectionStatus,
    ConnectionTestResult,
    ConnectionType,
    ConnectionUpdate,
    InvokeRequest,
    InvokeResult,
    ResolvedConnection,
)
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.integration_crypto import CredentialCipher
from app.services.integration_invoke import ConnectionInvoker
from app.services.integration_probe import ConnectionProber
from app.services.integrations import IntegrationService
from app.services.internal_auth import verify_internal_api_request, verify_internal_request

router = APIRouter(prefix="/integrations", tags=["integrations"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
Manager = Annotated[CurrentUser, Depends(require_permissions("integrations.manage"))]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _cipher_or_none(request: Request) -> CredentialCipher | None:
    cipher: CredentialCipher | None = request.app.state.credential_cipher
    return cipher


async def _require_cipher(request: Request, current: Manager) -> CredentialCipher:
    """先確認權限（`Manager`），再確認加密金鑰已設定。"""
    cipher = _cipher_or_none(request)
    if cipher is None:
        raise AppError(
            503,
            ErrorCode.INTEGRATIONS_NOT_CONFIGURED,
            "尚未設定憑證加密金鑰，請 IT Admin 設定 INTEGRATIONS_ENCRYPTION_KEY 後重新啟動",
        )
    return cipher


CipherDep = Annotated[CredentialCipher, Depends(_require_cipher)]


def _service(session: SessionDep, audit: AuditDep, cipher: CipherDep) -> IntegrationService:
    return IntegrationService(session, audit, cipher)


ServiceDep = Annotated[IntegrationService, Depends(_service)]


@router.get(
    "/connections",
    response_model=SuccessResponse[list[ConnectionItem]],
    responses=_errors(401, 403, 503),
)
async def list_connections(
    service: ServiceDep,
    current: Manager,
    type: Annotated[ConnectionType | None, Query()] = None,
    status: Annotated[ConnectionStatus | None, Query()] = None,
    project_id: Annotated[uuid.UUID | None, Query()] = None,
) -> SuccessResponse[list[ConnectionItem]]:
    items = await service.list_connections(type_=type, status=status, project_id=project_id)
    return SuccessResponse(data=items, meta={"total": len(items)})


@router.get(
    "/connections/{connection_id}",
    response_model=SuccessResponse[ConnectionItem],
    responses=_errors(401, 403, 404, 503),
)
async def get_connection(
    connection_id: uuid.UUID, service: ServiceDep, current: Manager
) -> SuccessResponse[ConnectionItem]:
    return SuccessResponse(data=await service.get(connection_id))


@router.post(
    "/connections",
    status_code=201,
    response_model=SuccessResponse[ConnectionItem],
    responses=_errors(401, 403, 409, 422, 503),
)
async def create_connection(
    payload: ConnectionCreate, service: ServiceDep, current: Manager
) -> SuccessResponse[ConnectionItem]:
    return SuccessResponse(data=await service.create(payload, current.user.id))


@router.patch(
    "/connections/{connection_id}",
    response_model=SuccessResponse[ConnectionItem],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def update_connection(
    connection_id: uuid.UUID,
    payload: ConnectionUpdate,
    service: ServiceDep,
    current: Manager,
) -> SuccessResponse[ConnectionItem]:
    """不能改 `type`（送了回 422）；config 整份取代；沒帶 `secret` ＝ 保留原憑證。"""
    return SuccessResponse(data=await service.update(connection_id, payload, current.user.id))


@router.delete(
    "/connections/{connection_id}",
    response_model=SuccessResponse[dict[str, str]],
    responses=_errors(401, 403, 404, 503),
)
async def delete_connection(
    connection_id: uuid.UUID, service: ServiceDep, current: Manager
) -> SuccessResponse[dict[str, str]]:
    """硬刪除：憑證一併銷毀、無法復原。"""
    await service.delete(connection_id)
    return SuccessResponse(data={"message": "連線已刪除"})


@router.post(
    "/connections/{connection_id}/test",
    response_model=SuccessResponse[ConnectionTestResult],
    responses=_errors(401, 403, 404, 503),
)
async def test_connection(
    connection_id: uuid.UUID, request: Request, service: ServiceDep, current: Manager
) -> SuccessResponse[ConnectionTestResult]:
    """測試失敗也是 200（`ok=false` 加原因）；停用中的連線也可以測試。"""
    prober: ConnectionProber = request.app.state.integration_prober
    return SuccessResponse(data=await service.test(connection_id, prober))


@router.post(
    "/connections/{connection_id}/resolve",
    response_model=SuccessResponse[ResolvedConnection],
    responses=_errors(401, 403, 404, 409, 503),
)
async def resolve_connection(
    connection_id: uuid.UUID,
    request: Request,
    response: Response,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ResolvedConnection]:
    """內部服務（n8n）取得連線的明文憑證。不用登入，只認 HMAC 簽章；每次成功都寫稽核。

    這個端點不該對外：正式環境要在反向代理層擋掉外部來源（見 docs/SECURITY.md）。
    """
    settings: Settings = request.app.state.settings
    project_id = await verify_internal_request(
        request, settings, request.app.state.redis.client, connection_id
    )
    cipher = _cipher_or_none(request)
    if cipher is None:
        raise AppError(
            503,
            ErrorCode.INTEGRATIONS_NOT_CONFIGURED,
            "尚未設定憑證加密金鑰（INTEGRATIONS_ENCRYPTION_KEY）",
        )
    resolved = await IntegrationService(session, audit, cipher).resolve(connection_id, project_id)
    response.headers["Cache-Control"] = "no-store"
    return SuccessResponse(data=resolved)


@router.post(
    "/connections/{connection_id}/invoke",
    response_model=SuccessResponse[InvokeResult],
    responses=_errors(401, 403, 404, 409, 422, 502, 503),
)
async def invoke_connection(
    connection_id: uuid.UUID,
    request: Request,
    response: Response,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[InvokeResult]:
    """n8n 平台節點經平台呼叫 HTTP 外部連線：憑證只在平台解密，回應只有對方的狀態碼與 body。

    外部系統回 4xx／5xx 仍是 200（看 `status_code`／`ok`）；連不上、逾時、目標不允許回 502。
    """
    settings: Settings = request.app.state.settings
    body = await verify_internal_api_request(request, settings, request.app.state.redis.client)
    try:
        payload = InvokeRequest.model_validate_json(body)
    except ValidationError as exc:
        details = [
            {"loc": ["body", *error.get("loc", ())], "msg": error.get("msg", "")}
            for error in exc.errors()
        ]
        raise AppError(
            422, ErrorCode.VALIDATION_ERROR, "請求資料驗證失敗", details=details
        ) from None
    cipher = _cipher_or_none(request)
    if cipher is None:
        raise AppError(
            503,
            ErrorCode.INTEGRATIONS_NOT_CONFIGURED,
            "尚未設定憑證加密金鑰（INTEGRATIONS_ENCRYPTION_KEY）",
        )
    prober: ConnectionProber = request.app.state.integration_prober
    invoker = ConnectionInvoker(session, audit, cipher, prober, settings)
    result = await invoker.invoke(connection_id, payload)
    response.headers["Cache-Control"] = "no-store"
    return SuccessResponse(data=result)
