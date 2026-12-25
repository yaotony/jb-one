"""SSE 一次性 ticket（EventSource 不能帶 Authorization header）。

`POST /ai/events/ticket` 簽發：綁定使用者與 Project、60 秒過期、只能用一次（Redis GETDEL）。
前端把 ticket 放在 query（`?ticket=`）；長效的 access token 不會出現在 URL。
"""

from __future__ import annotations

import json
import secrets
import uuid
from dataclasses import dataclass

from redis.asyncio import Redis

from app.core.config import Settings


@dataclass(frozen=True)
class SseTicket:
    user_id: uuid.UUID
    project_id: uuid.UUID


def _key(settings: Settings, ticket: str) -> str:
    return f"{settings.sse_redis_key_prefix}:ticket:{ticket}"


async def issue_ticket(
    redis: Redis, settings: Settings, *, user_id: uuid.UUID, project_id: uuid.UUID
) -> str:
    ticket = secrets.token_urlsafe(32)
    value = json.dumps({"user_id": str(user_id), "project_id": str(project_id)})
    await redis.set(_key(settings, ticket), value, ex=settings.sse_ticket_ttl_seconds)
    return ticket


async def consume_ticket(redis: Redis, settings: Settings, ticket: str) -> SseTicket | None:
    """取出並刪除 ticket；不存在、已用過、已過期或格式不對都回 None。"""
    if not ticket or len(ticket) > 128:
        return None
    raw = await redis.getdel(_key(settings, ticket))
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        return SseTicket(uuid.UUID(data["user_id"]), uuid.UUID(data["project_id"]))
    except (ValueError, KeyError, TypeError):
        return None
