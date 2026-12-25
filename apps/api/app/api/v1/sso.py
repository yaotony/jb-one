"""`/api/v1/auth/sso`：Entra ID SSO（OIDC Authorization Code Flow + PKCE，ADR-0013）。

兩個端點都是瀏覽器整頁導向，一律回 302：
- `GET /login?next=/path`：導向 Entra 授權頁。
- `GET /callback`：Entra 導回這裡。成功時設定與帳密登入相同的 refresh token cookie，
  302 到前端 `/login/callback?next=...`，前端再呼叫 `POST /auth/refresh` 取得 access token
  （access token 不出現在任何網址）。失敗時 302 到前端 `/login?error=<代碼>`。

`SSO_ENABLED=false` 時兩個端點回 404（error.code = `SSO_DISABLED`）。
"""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse

from app.api.v1.auth import SessionDep, _client, _set_refresh_cookie, _settings, get_auth_service
from app.core.config import Settings
from app.core.errors import AppError
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.auth import AuthService
from app.services.oidc import OidcProvider
from app.services.rate_limit import RateLimiter
from app.services.sso import SSO_DISABLED, SsoLoginError, SsoService

router = APIRouter(prefix="/auth/sso", tags=["auth"])

SSO_COOKIE_PATH = "/api/v1/auth/sso"


def get_oidc_provider(request: Request) -> OidcProvider:
    """SSO 未啟用（或沒有 provider）時回 404。測試以 app.state.oidc_provider 注入假 provider。"""
    provider: OidcProvider | None = getattr(request.app.state, "oidc_provider", None)
    if not _settings(request).sso_enabled or provider is None:
        raise AppError(404, SSO_DISABLED, "未啟用 SSO 登入")
    return provider


def get_sso_service(
    request: Request,
    provider: Annotated[OidcProvider, Depends(get_oidc_provider)],
    session: SessionDep,
    audit: Annotated[AuditRecorder, Depends(get_audit_recorder)],
    auth: Annotated[AuthService, Depends(get_auth_service)],
) -> SsoService:
    settings = _settings(request)
    redis = request.app.state.redis
    return SsoService(session, settings, redis, provider, RateLimiter(redis, settings), audit, auth)


SsoServiceDep = Annotated[SsoService, Depends(get_sso_service)]


def _redirect(url: str) -> RedirectResponse:
    response = RedirectResponse(url, status_code=302)
    response.headers["Cache-Control"] = "no-store"
    return response


def _frontend_error(settings: Settings, code: str) -> RedirectResponse:
    response = _redirect(f"{settings.frontend_url}/login?{urlencode({'error': code})}")
    _clear_state_cookie(response, settings)
    return response


def _clear_state_cookie(response: RedirectResponse, settings: Settings) -> None:
    response.delete_cookie(
        settings.sso_state_cookie_name,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        path=SSO_COOKIE_PATH,
    )


@router.get("/login", status_code=302, response_class=RedirectResponse)
async def sso_login(
    request: Request,
    service: SsoServiceDep,
    next_path: Annotated[str | None, Query(alias="next", max_length=2048)] = None,
) -> RedirectResponse:
    """產生 state、nonce、PKCE 後 302 到 Entra 授權頁。`next` 只接受站內相對路徑。"""
    settings = _settings(request)
    try:
        start = await service.start(next_path, _client(request))
    except SsoLoginError as exc:
        return _frontend_error(settings, exc.code)
    response = _redirect(start.authorization_url)
    # Entra 導回 callback 是跨站的頂層 GET 導向，SameSite=Lax 的 cookie 才會被帶上。
    response.set_cookie(
        settings.sso_state_cookie_name,
        start.browser_binding,
        max_age=settings.sso_state_ttl_seconds,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        path=SSO_COOKIE_PATH,
    )
    return response


@router.get("/callback", status_code=302, response_class=RedirectResponse)
async def sso_callback(
    request: Request,
    service: SsoServiceDep,
    code: Annotated[str | None, Query(max_length=4096)] = None,
    state: Annotated[str | None, Query(max_length=512)] = None,
    error: Annotated[str | None, Query(max_length=512)] = None,
) -> RedirectResponse:
    """驗證 state 與 ID Token，依 ADR-0013 綁定或登入，302 回前端。"""
    settings = _settings(request)
    try:
        result = await service.complete(
            code=code,
            state=state,
            provider_error=error,
            browser_binding=request.cookies.get(settings.sso_state_cookie_name),
            client=_client(request),
        )
    except SsoLoginError as exc:
        return _frontend_error(settings, exc.code)
    response = _redirect(
        f"{settings.frontend_url}/login/callback?{urlencode({'next': result.next_path})}"
    )
    _set_refresh_cookie(response, settings, result.tokens.refresh_token)
    _clear_state_cookie(response, settings)
    return response
