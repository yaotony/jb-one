"""資料 API 的 API 金鑰認證：`Authorization: Bearer jbk_...`。

處理順序（`authenticate_api_key`）：
1. 格式不對或查不到雜湊 → 401（不記呼叫紀錄，無從歸屬）。
2. 從這裡開始記呼叫紀錄（`request.state.api_key_call`）。撤銷 → 401；過期 → 401；
   金鑰的環境和路由前綴不同 → 401；金鑰不屬於路徑上的應用 → 401。
   QA 環境（只有內部介面發出的子請求，`request.state.environment == "qa"`）永遠不會走到這裡，
   保險起見環境比對也會擋下。
3. 速率限制（`rate_limit.hit`）→ 429，帶 `Retry-After`、`X-RateLimit-Limit`、
   `X-RateLimit-Remaining`。
4. 通過：回傳 `ApiKeyPrincipal`。建立者（`created_by`）是否仍是啟用中的使用者，由
   `records.context` 用身分來源確認（停用 → 401），確認後才 `mark_authenticated`。

金鑰查詢用 `runtime` 角色（migration 0029 只給 `app_api_keys` 需要的欄位 SELECT），不快取：撤銷後
下一個請求就 401。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_runtime.api_keys import rate_limit
from jb_one_runtime.api_keys.call_log import STATE_KEY, ApiCallMark
from jb_one_runtime.api_keys.codes import hash_key, is_well_formed_key
from jb_one_runtime.errors import ErrorCode, RuntimeAppError

_KEY_SQL = text(
    """
    SELECT k.id, k.application_id, k.environment, k.name, k.key_prefix, k.permissions,
           k.rate_limit_per_minute, k.expires_at, k.revoked_at, k.created_by, a.code AS app_code
    FROM app_api_keys k JOIN applications a ON a.id = k.application_id
    WHERE k.key_hash = :hash
    """
)


@dataclass(frozen=True)
class ApiKeyPrincipal:
    """通過認證的金鑰。`permissions` 是金鑰上列的權限碼（還沒和 DSL 取交集）。"""

    key_id: uuid.UUID
    application_id: uuid.UUID
    environment: str
    name: str
    key_prefix: str
    permissions: frozenset[str]
    created_by: uuid.UUID | None

    @property
    def label(self) -> str:
        return f"API 金鑰「{self.name}」（{self.key_prefix}…）"


def _unauthorized(message: str) -> RuntimeAppError:
    return RuntimeAppError(
        401, ErrorCode.UNAUTHORIZED, message, headers={"WWW-Authenticate": "Bearer"}
    )


def _mark(request: Request, mark: ApiCallMark) -> None:
    setattr(request.state, STATE_KEY, mark)


def mark_authenticated(request: Request, principal: ApiKeyPrincipal) -> None:
    """建立者也確認過之後呼叫：這次呼叫算「使用過」（更新 `last_used_at`）。"""
    _mark(
        request,
        ApiCallMark(
            principal.key_id, principal.application_id, principal.environment, authenticated=True
        ),
    )


async def authenticate_api_key(request: Request, token: str, code: str) -> ApiKeyPrincipal:
    if not is_well_formed_key(token):
        raise _unauthorized("API 金鑰無效")
    engine: AsyncEngine = request.app.state.runtime_engine
    async with engine.connect() as conn:
        row = (await conn.execute(_KEY_SQL, {"hash": hash_key(token)})).first()
    if row is None:
        raise _unauthorized("API 金鑰無效")

    environment = getattr(request.state, "environment", None)
    mark = ApiCallMark(row.id, row.application_id, row.environment, authenticated=False)
    _mark(request, mark)
    if row.revoked_at is not None:
        raise _unauthorized("API 金鑰已撤銷")
    if row.expires_at is not None and row.expires_at <= datetime.now(UTC):
        raise _unauthorized("API 金鑰已過期")
    if environment != row.environment:
        raise _unauthorized("這把 API 金鑰不能用在這個環境")
    if row.app_code != code:
        raise _unauthorized("這把 API 金鑰不屬於這個應用")

    redis: Redis = request.app.state.redis
    decision = await rate_limit.hit(redis, row.id, int(row.rate_limit_per_minute))
    if not decision.allowed:
        raise RuntimeAppError(
            429,
            ErrorCode.RATE_LIMITED,
            "API 金鑰的呼叫次數超過限制，請稍後再試",
            headers={
                "Retry-After": str(decision.retry_after_seconds),
                "X-RateLimit-Limit": str(decision.limit),
                "X-RateLimit-Remaining": "0",
            },
        )
    permissions = row.permissions if isinstance(row.permissions, list) else []
    return ApiKeyPrincipal(
        key_id=row.id,
        application_id=row.application_id,
        environment=row.environment,
        name=row.name,
        key_prefix=row.key_prefix,
        permissions=frozenset(str(p) for p in permissions),
        created_by=row.created_by,
    )
