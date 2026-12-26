"""Gateway 需要的外部儲存介面。

- `StateStore`：熔斷狀態與月用量快取（正式環境用 Redis；測試用 `testing.InMemoryStateStore`）。
- `CallLogStore`：`llm_calls` 的寫入與月用量彙總。SQL 實作在 apps/api
  （`app.services.llm_calls.SqlCallLogStore`），因為資料表定義與 migration 在那裡。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol

from redis.asyncio import Redis

CallStatus = Literal["succeeded", "failed"]
CallType = Literal["completion", "embedding"]


@dataclass(frozen=True)
class LlmCallRecord:
    """一次 Provider 呼叫（含重試）的紀錄；不含 prompt 或回應原文。"""

    id: uuid.UUID
    provider: str
    model: str
    status: CallStatus
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_twd: Decimal | None
    attempts: int
    masked_hits: dict[str, int]
    masked_prompt_hash: str
    stream: bool
    stop_reason: str | None = None
    error_code: str | None = None
    task_id: uuid.UUID | None = None
    agent_code: str | None = None
    project_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    # `llm_calls.metadata`：stage、service（#53）
    metadata: dict[str, str] = field(default_factory=dict)
    call_type: CallType = "completion"


@dataclass(frozen=True)
class MonthlyUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_twd: Decimal = Decimal(0)
    unpriced_calls: int = 0
    extra: dict[str, int] = field(default_factory=dict)


class CallLogStore(Protocol):
    async def record(self, record: LlmCallRecord) -> None: ...

    async def monthly_usage(self, month_start: datetime) -> MonthlyUsage:
        """`month_start`（UTC，含）起到現在的彙總。"""
        ...


class StateStore(Protocol):
    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str, *, ttl_seconds: int | None = None) -> None: ...

    async def incr(self, key: str) -> int: ...

    async def delete(self, *keys: str) -> None: ...

    async def ttl(self, key: str) -> int:
        """剩餘秒數；-2 表示 key 不存在，-1 表示沒有過期時間。"""
        ...


class RedisStateStore:
    """以 redis.asyncio client 實作 `StateStore`（client 需 `decode_responses=True`）。"""

    def __init__(self, client: Redis) -> None:
        self._client = client

    async def get(self, key: str) -> str | None:
        value = await self._client.get(key)
        return None if value is None else str(value)

    async def set(self, key: str, value: str, *, ttl_seconds: int | None = None) -> None:
        await self._client.set(key, value, ex=ttl_seconds)

    async def incr(self, key: str) -> int:
        return int(await self._client.incr(key))

    async def delete(self, *keys: str) -> None:
        if keys:
            await self._client.delete(*keys)

    async def ttl(self, key: str) -> int:
        return int(await self._client.ttl(key))
