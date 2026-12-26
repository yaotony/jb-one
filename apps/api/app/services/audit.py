"""稽核寫入的共用服務。

`AuditRecorder.record(action, resource_type, resource_id, details)` 自動帶入：
- user_id：`get_current_user` 放在 `request.state.user_id` 的值（也可明確指定）
- ip：連線來源 IP
- request_id：`RequestContextMiddleware` 產生的請求編號

稽核用獨立的 session 立即 commit，業務交易失敗（例如登入失敗回 401）也一定留下紀錄。
`details` 會遞迴移除名稱含 password、token、secret 等的欄位，避免敏感值寫入。
"""

from __future__ import annotations

import ipaddress
import uuid
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import AuditLog

_SENSITIVE_KEY_PARTS = (
    "password",
    "token",
    "secret",
    "authorization",
    "cookie",
    "credentials",
    "webhook_url",
)
_REDACTED = "[已移除]"


class _Unset:
    pass


_UNSET = _Unset()


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def sanitize_details(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): (_REDACTED if _is_sensitive(str(key)) else sanitize_details(item))
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [sanitize_details(item) for item in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def client_ip(request: Request) -> str | None:
    """連線來源 IP；不是合法 IP（例如測試用 client）時回傳 None。"""
    host = request.client.host if request.client else None
    if not host:
        return None
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None


def system_entry(
    action: str,
    resource_type: str,
    resource_id: str | uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """背景程序（沒有 HTTP 請求）寫的稽核：user_id、ip、request_id 都是 NULL。

    呼叫端自己 `session.add()`，可以和觸發它的狀態更新放在同一個交易（例如事件投遞告警）。
    """
    return AuditLog(
        user_id=None,
        action=action,
        resource_type=resource_type,
        resource_id=None if resource_id is None else str(resource_id),
        ip=None,
        request_id=None,
        details=sanitize_details(details or {}),
    )


class AuditRecorder:
    def __init__(self, request: Request) -> None:
        self._request = request

    async def record(
        self,
        action: str,
        resource_type: str,
        resource_id: str | uuid.UUID | None = None,
        details: dict[str, Any] | None = None,
        *,
        user_id: uuid.UUID | _Unset | None = _UNSET,
    ) -> None:
        state = self._request.state
        actor = getattr(state, "user_id", None) if isinstance(user_id, _Unset) else user_id
        entry = AuditLog(
            user_id=actor,
            action=action,
            resource_type=resource_type,
            resource_id=None if resource_id is None else str(resource_id),
            ip=client_ip(self._request),
            request_id=getattr(state, "request_id", None),
            details=sanitize_details(details or {}),
        )
        factory: async_sessionmaker[AsyncSession] = self._request.app.state.session_factory
        async with factory() as session:
            session.add(entry)
            await session.commit()


def get_audit_recorder(request: Request) -> AuditRecorder:
    """FastAPI dependency。"""
    return AuditRecorder(request)
