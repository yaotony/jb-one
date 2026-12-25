"""登入與權限的共用 dependency。

- `get_current_user`：驗證 `Authorization: Bearer <access token>`，載入使用者與權限碼。
  未帶、無效、過期，或帳號已停用都回 401。
- `require_permissions("users.read", ...)`：需要全部列出的權限碼，缺任何一個回 403。

權限每次請求都從資料庫讀取（不信任 token 裡的角色），角色異動立即生效。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.core.permissions import PERMISSIONS
from app.core.security import InvalidAccessTokenError, decode_access_token
from app.models import User
from app.schemas.common import ErrorCode
from app.services.identity import load_permission_codes, load_role_codes

ACTIVE_STATUS = "active"

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class CurrentUser:
    user: User
    roles: tuple[str, ...]
    permissions: frozenset[str]

    def has(self, *codes: str) -> bool:
        return set(codes) <= self.permissions


def _unauthorized(message: str = "請先登入") -> AppError:
    return AppError(401, ErrorCode.UNAUTHORIZED, message, headers={"WWW-Authenticate": "Bearer"})


async def get_current_user(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()
    settings: Settings = request.app.state.settings
    try:
        claims = decode_access_token(settings, credentials.credentials)
    except InvalidAccessTokenError:
        raise _unauthorized("登入已失效，請重新登入") from None

    user = await session.get(User, claims.user_id)
    if user is None or user.status != ACTIVE_STATUS:
        raise _unauthorized("登入已失效，請重新登入")

    request.state.user_id = user.id
    roles = await load_role_codes(session, user.id)
    permissions = await load_permission_codes(session, user.id)
    return CurrentUser(user=user, roles=tuple(roles), permissions=permissions)


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]


def require_permissions(*codes: str) -> Callable[..., Awaitable[CurrentUser]]:
    """宣告端點需要的權限碼；全部具備才放行。"""
    if not codes:
        raise ValueError("require_permissions 至少要指定一個權限碼")
    unknown = sorted(set(codes) - PERMISSIONS.keys())
    if unknown:
        raise ValueError(f"未定義的權限碼：{unknown}（請先加到 app/core/permissions.py）")
    required = frozenset(codes)

    async def dependency(current: CurrentUserDep) -> CurrentUser:
        if not required <= current.permissions:
            raise AppError(403, ErrorCode.FORBIDDEN, "沒有執行此操作的權限")
        return current

    return dependency
