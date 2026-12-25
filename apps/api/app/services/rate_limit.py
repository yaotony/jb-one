"""登入與 refresh 的 rate limiting（Redis 固定視窗計數，依 IP 與帳號）。

key 只放 IP 或帳號識別的 SHA-256，不把 email 等個資原樣放進 Redis。
"""

from __future__ import annotations

import hashlib

from app.core.config import Settings
from app.core.errors import AppError
from app.core.redis import RedisManager
from app.schemas.common import ErrorCode

RATE_LIMIT_MESSAGE = "請求過於頻繁，請稍後再試"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def rate_limited(retry_after: int) -> AppError:
    return AppError(
        429,
        ErrorCode.RATE_LIMITED,
        RATE_LIMIT_MESSAGE,
        headers={"Retry-After": str(retry_after)},
    )


class RateLimiter:
    def __init__(self, redis: RedisManager, settings: Settings) -> None:
        self._redis = redis
        self._settings = settings

    def _key(self, scope: str, subject: str) -> str:
        return f"{self._settings.rate_limit_key_prefix}:{scope}:{_digest(subject)}"

    async def hit(self, scope: str, subject: str, *, limit: int, window_seconds: int) -> None:
        """計數一次；超過上限丟出 429。"""
        count, ttl = await self._redis.increment(
            self._key(scope, subject), window_seconds=window_seconds
        )
        if count > limit:
            raise rate_limited(ttl)

    async def check(self, scope: str, subject: str, *, limit: int) -> None:
        """只檢查不計數（例如帳號的連續失敗次數）；已達上限丟出 429。"""
        key = self._key(scope, subject)
        raw = await self._redis.get(key)
        if raw is not None and int(raw) >= limit:
            raise rate_limited(max(await self._redis.ttl(key), 1))

    async def record(self, scope: str, subject: str, *, window_seconds: int) -> None:
        await self._redis.increment(self._key(scope, subject), window_seconds=window_seconds)

    async def reset(self, scope: str, subject: str) -> None:
        await self._redis.delete(self._key(scope, subject))
