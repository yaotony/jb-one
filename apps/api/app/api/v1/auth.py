"""`/api/v1/auth`：帳密登入、refresh、登出、目前使用者、修改密碼（規格書 6.2）。

refresh token 只放在 httpOnly cookie（路徑限 `/api/v1/auth`），不出現在 response body；
access token 放在 body，前端只存在記憶體。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.config import Settings
from app.core.database import get_session
from app.models import Department
from app.schemas.auth import (
    ChangePasswordRequest,
    DepartmentSummary,
    LoginRequest,
    MeData,
    MessageData,
    RoleSummary,
    TokenData,
)
from app.schemas.common import ErrorResponse, SuccessResponse
from app.services.audit import AuditRecorder, client_ip, get_audit_recorder
from app.services.auth import AuthService, ClientInfo, IssuedTokens
from app.services.identity import load_roles
from app.services.rate_limit import RateLimiter

router = APIRouter(prefix="/auth", tags=["auth"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_auth_service(
    request: Request,
    session: SessionDep,
    audit: Annotated[AuditRecorder, Depends(get_audit_recorder)],
) -> AuthService:
    settings = _settings(request)
    limiter = RateLimiter(request.app.state.redis, settings)
    return AuthService(session, settings, limiter, audit)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def _client(request: Request) -> ClientInfo:
    return ClientInfo(ip=client_ip(request), user_agent=request.headers.get("user-agent"))


def _refresh_cookie(request: Request) -> str | None:
    return request.cookies.get(_settings(request).auth_cookie_name)


def _set_refresh_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        settings.auth_cookie_name,
        token,
        max_age=settings.refresh_token_ttl_seconds,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        path=settings.auth_cookie_path,
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        settings.auth_cookie_name,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        path=settings.auth_cookie_path,
    )


def _token_response(
    response: Response, settings: Settings, tokens: IssuedTokens
) -> SuccessResponse[TokenData]:
    _set_refresh_cookie(response, settings, tokens.refresh_token)
    response.headers["Cache-Control"] = "no-store"
    return SuccessResponse(
        data=TokenData(access_token=tokens.access_token, expires_in=tokens.expires_in)
    )


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


@router.post("/login", response_model=SuccessResponse[TokenData], responses=_errors(401, 422, 429))
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    service: AuthServiceDep,
) -> SuccessResponse[TokenData]:
    """員工編號或 email＋密碼登入。成功時 refresh token 以 httpOnly cookie 設定。"""
    tokens = await service.login(payload.identifier, payload.password, _client(request))
    return _token_response(response, _settings(request), tokens)


@router.post("/refresh", response_model=SuccessResponse[TokenData], responses=_errors(401, 429))
async def refresh(
    request: Request,
    response: Response,
    service: AuthServiceDep,
) -> SuccessResponse[TokenData]:
    """用 cookie 裡的 refresh token 換新的 access token，同時輪替 refresh token。"""
    tokens = await service.refresh(_refresh_cookie(request), _client(request))
    return _token_response(response, _settings(request), tokens)


@router.post("/logout", response_model=SuccessResponse[MessageData])
async def logout(
    request: Request,
    response: Response,
    service: AuthServiceDep,
) -> SuccessResponse[MessageData]:
    """撤銷目前的 refresh token 並清除 cookie。沒有 cookie 時也回 200。"""
    await service.logout(_refresh_cookie(request))
    _clear_refresh_cookie(response, _settings(request))
    return SuccessResponse(data=MessageData(message="已登出"))


@router.get("/me", response_model=SuccessResponse[MeData], responses=_errors(401))
async def me(
    current: CurrentUserDep,
    session: SessionDep,
) -> SuccessResponse[MeData]:
    """目前使用者的基本資料、部門、角色與權限碼。"""
    user = current.user
    department = await session.get(Department, user.department_id)
    assert department is not None  # noqa: S101 - users.department_id 有 FK
    roles = await load_roles(session, user.id)
    return SuccessResponse(
        data=MeData(
            id=user.id,
            employee_no=user.employee_no,
            username=user.username,
            email=user.email,
            status=user.status,
            password_login_enabled=user.password_login_enabled,
            sso_bound=user.external_subject is not None,
            department=DepartmentSummary(
                id=department.id, code=department.code, name=department.name
            ),
            roles=[RoleSummary(code=code, name=name) for code, name in roles],
            permissions=sorted(current.permissions),
        )
    )


@router.post(
    "/change-password",
    response_model=SuccessResponse[MessageData],
    responses=_errors(400, 401, 422),
)
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    current: CurrentUserDep,
    service: AuthServiceDep,
) -> SuccessResponse[MessageData]:
    """需要目前密碼。成功後撤銷其他裝置的登入（目前這個 cookie 的工作階段保留）。"""
    await service.change_password(
        current.user, payload.current_password, payload.new_password, _refresh_cookie(request)
    )
    return SuccessResponse(data=MessageData(message="密碼已更新"))
