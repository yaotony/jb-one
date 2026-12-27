"""API 金鑰的速率限制：Redis 滑動視窗（sorted set 記每次請求的時間），依金鑰計數。

每次請求在一個 MULTI／EXEC 交易裡：刪掉視窗外的紀錄 → 加入這次 → 計數 → 取最舊一筆 → 設過期。
計數超過上限就拒絕，並把這次的紀錄移掉（被拒絕的請求不佔額度，`Retry-After` 秒後一定有空位）。
同時抵達的請求各自看到「含自己在內」的計數，所以不會超賣；邊界上可能多拒絕一兩個，可以接受。

不用 Lua 腳本：開發與測試用的 fakeredis 伺服器不支援 `EVALSHA`（見 docs/DEVELOPMENT.md）。

Redis 連不上時**放行**並記 warning（fail-open）：外層還有 Nginx 依來源 IP 的限流
（`infrastructure/nginx/README.md`），不因 Redis 故障讓所有整合中斷。
"""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError

from jb_one_runtime.logging import get_logger

logger = get_logger(__name__)

WINDOW_SECONDS = 60
_KEY_FORMAT = "jb-one:runtime:api-key-rate:{key_id}"


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int = 0


def rate_key(key_id: uuid.UUID) -> str:
    return _KEY_FORMAT.format(key_id=key_id)


async def hit(
    redis: Redis,
    key_id: uuid.UUID,
    limit: int,
    *,
    now: float | None = None,
    window_seconds: int = WINDOW_SECONDS,
) -> RateDecision:
    """記一次請求並判斷是否超過「每 `window_seconds` 秒 `limit` 次」。"""
    now_ms = int((time.time() if now is None else now) * 1000)
    window_ms = window_seconds * 1000
    name = rate_key(key_id)
    member = f"{now_ms}-{uuid.uuid4().hex}"
    try:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.zremrangebyscore(name, 0, now_ms - window_ms)
            pipe.zadd(name, {member: now_ms})
            pipe.zcard(name)
            pipe.zrange(name, 0, 0, withscores=True)
            pipe.pexpire(name, window_ms)
            _, _, count, oldest, _ = await pipe.execute()
        if int(count) <= limit:
            return RateDecision(True, limit, max(limit - int(count), 0))
        await redis.zrem(name, member)
    except RedisError as exc:
        logger.warning("api_key_rate_limit_unavailable", error_type=type(exc).__name__)
        return RateDecision(True, limit, limit)
    oldest_ms = int(oldest[0][1]) if oldest else now_ms
    retry_ms = max(oldest_ms + window_ms - now_ms, 1)
    return RateDecision(False, limit, 0, max(math.ceil(retry_ms / 1000), 1))
