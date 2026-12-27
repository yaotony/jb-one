"""通知（P6-c，#63）：通知偏好（使用者）與平台節點用的內部端點。

| 端點 | 認證 |
|---|---|
| `GET/PUT /me/notification-preferences` | 任何登入者（Bearer），只能讀改自己的 |
| `POST /automation/recipients/resolve` | 內部簽章（`X-JB-Internal-*`）；不吃 Bearer |
| `POST /notifications/render` | 內部簽章 |
| `POST /notifications/send` | 內部簽章 |

內部端點給 n8n 的平台節點（`integrations/n8n/nodes`）呼叫，正式環境要在反向代理層擋掉外部來源
（同 resolve 端點，見 docs/SECURITY.md）。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.models import Project, User
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.notifications import (
    EventEnvelope,
    PreferencesData,
    PreferencesUpdate,
    RecipientResolveRequest,
    RecipientResolveResult,
    RenderRequest,
    RenderResult,
    SendRequest,
    SendResult,
)
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.integration_crypto import CredentialCipher
from app.services.integration_probe import ConnectionProber
from app.services.internal_auth import verify_internal_api_request
from app.services.notification_delivery import NotificationSender, SendInput
from app.services.notification_preferences import NotificationPreferenceService
from app.services.notification_render import event_content, render
from app.services.recipients import (
    RecipientResolver,
    display_name,
    limited_payload,
    recipient_visibility,
)
from app.services.runtime_approvers import runtime_approver_lookup

router = APIRouter(tags=["notifications"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def _internal_body[ModelT: BaseModel](request: Request, model: type[ModelT]) -> ModelT:
    """驗內部簽章後解析 body；格式錯回 422（details 只有 loc／msg，不回 input）。"""
    body = await verify_internal_api_request(
        request, _settings(request), request.app.state.redis.client
    )
    try:
        return model.model_validate_json(body)
    except ValidationError as exc:
        details = [
            {"loc": ["body", *error.get("loc", ())], "msg": error.get("msg", "")}
            for error in exc.errors()
        ]
        raise AppError(
            422, ErrorCode.VALIDATION_ERROR, "請求資料驗證失敗", details=details
        ) from None


def _link_base(request: Request) -> str:
    settings = _settings(request)
    return settings.link_base(settings.frontend_url)


# ---- 通知偏好（使用者）----


@router.get(
    "/me/notification-preferences",
    response_model=SuccessResponse[PreferencesData],
    responses=_errors(401),
)
async def get_my_preferences(
    current: CurrentUserDep, session: SessionDep, audit: AuditDep
) -> SuccessResponse[PreferencesData]:
    """自己的通知偏好；沒有任何列＝全部開啟。"""
    service = NotificationPreferenceService(session, audit)
    return SuccessResponse(data=await service.get(current.user.id))


@router.put(
    "/me/notification-preferences",
    response_model=SuccessResponse[PreferencesData],
    responses=_errors(401, 422),
)
async def replace_my_preferences(
    payload: PreferencesUpdate, current: CurrentUserDep, session: SessionDep, audit: AuditDep
) -> SuccessResponse[PreferencesData]:
    """整份取代自己的通知偏好；有變更時寫稽核 `notification.preferences_updated`。"""
    service = NotificationPreferenceService(session, audit)
    return SuccessResponse(data=await service.replace(current.user.id, payload))


# ---- 內部端點（n8n 平台節點）----


@router.post(
    "/automation/recipients/resolve",
    response_model=SuccessResponse[RecipientResolveResult],
    responses=_errors(401, 404, 422, 503),
)
async def resolve_recipients(
    request: Request, session: SessionDep
) -> SuccessResponse[RecipientResolveResult]:
    """把收件人規則解析成使用者清單，管道依通知偏好、payload 依收件人對 Project 的可見性過濾。

    `current_approver`（應用事件，#68）經 runtime 內部介面查目前這一關還在等的核准人。
    """
    payload = await _internal_body(request, RecipientResolveRequest)
    request_id = getattr(request.state, "request_id", None)
    lookup = runtime_approver_lookup(
        _settings(request),
        request.app.state.runtime_transport,
        request_id=str(request_id) if request_id else None,
    )
    return SuccessResponse(data=await RecipientResolver(session, lookup).resolve(payload))


async def _filtered_for(
    session: AsyncSession, event: EventEnvelope, user: User | None
) -> tuple[dict[str, Any], bool | None]:
    """依收件人再過濾一次 payload；沒有指定使用者時照原樣（由內容判斷是否受限）。"""
    if user is None or event.project_id is None:
        return event.as_payload(), None
    project = await session.get(Project, event.project_id)
    if project is None:
        return limited_payload(event, None), True
    sees = (await recipient_visibility(session, project, event, [user])).get(user.id, False)
    return (event.as_payload(), False) if sees else (limited_payload(event, project.name), True)


@router.post(
    "/notifications/render",
    response_model=SuccessResponse[RenderResult],
    responses=_errors(401, 422, 503),
)
async def render_notification(
    request: Request, session: SessionDep
) -> SuccessResponse[RenderResult]:
    """產生 Email（主旨＋HTML＋純文字）或 Teams（Adaptive Card）內容；不寄出。"""
    payload = await _internal_body(request, RenderRequest)
    recipient = payload.recipient
    user = (
        await session.get(User, recipient.user_id)
        if recipient is not None and recipient.user_id is not None
        else None
    )
    filtered, limited = await _filtered_for(session, payload.event, user)
    greeting = (
        display_name(user)
        if user is not None
        else (recipient.display_name if recipient is not None else None)
    )
    content = event_content(
        filtered, link_base=_link_base(request), greeting=greeting, limited=limited
    )
    return SuccessResponse(data=render(payload.channel, content))


def _cipher(request: Request) -> CredentialCipher:
    cipher: CredentialCipher | None = request.app.state.credential_cipher
    if cipher is None:
        raise AppError(
            503,
            ErrorCode.INTEGRATIONS_NOT_CONFIGURED,
            "尚未設定憑證加密金鑰（INTEGRATIONS_ENCRYPTION_KEY）",
        )
    return cipher


@router.post(
    "/notifications/send",
    response_model=SuccessResponse[SendResult],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def send_notification(request: Request, session: SessionDep) -> SuccessResponse[SendResult]:
    """平台解出 SMTP／Teams 憑證後代為寄送；部分失敗也回 200（看 `failed`），每封寫寄送紀錄。"""
    payload = await _internal_body(request, SendRequest)
    prober: ConnectionProber = request.app.state.integration_prober
    sender = NotificationSender(session, _cipher(request), prober, _settings(request))
    result = await sender.send(
        SendInput(
            channel=payload.channel,
            connection_id=payload.connection_id,
            recipients=payload.recipients,
            rendered=payload.rendered,
            project_id=payload.project_id,
            event_id=payload.event_id,
            event_type=payload.event_type,
            flow_id=payload.flow_id,
        )
    )
    return SuccessResponse(data=result)
