"""應用與 DSL 的快取，以及跨 runtime 實例的失效通知。

- `AppCache`：應用代碼 → 應用資訊（含測試版本 id），TTL 到期自動重讀；部署完成時 worker 會 publish
  `INVALIDATION_CHANNEL`，`InvalidationSubscriber` 收到就立刻失效，不用等 TTL。
- `DslCache`：版本 id → 解析好的 `ApplicationDsl`。版本內容不可變，不需要失效，只用 LRU 限制大小。
- Redis 訂閱斷線期間可能漏掉通知，所以每次（重新）訂閱成功後一律清空 `AppCache`。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass

from redis.asyncio import Redis

from jb_one_dsl import ApplicationDsl
from jb_one_runtime.contracts import INVALIDATION_CHANNEL
from jb_one_runtime.logging import get_logger

logger = get_logger(__name__)

DSL_CACHE_SIZE = 64
_MAX_BACKOFF_SECONDS = 30.0


@dataclass(frozen=True)
class AppEntry:
    application_id: uuid.UUID
    code: str
    name: str
    description: str | None
    test_version_id: uuid.UUID
    version: int
    dsl_version: str


class AppCache:
    def __init__(self, ttl_seconds: float) -> None:
        self._ttl = ttl_seconds
        self._items: dict[str, tuple[float, AppEntry]] = {}

    def get(self, code: str) -> AppEntry | None:
        item = self._items.get(code)
        if item is None:
            return None
        expires_at, entry = item
        if time.monotonic() >= expires_at:
            del self._items[code]
            return None
        return entry

    def set(self, entry: AppEntry) -> None:
        self._items[entry.code] = (time.monotonic() + self._ttl, entry)

    def invalidate(self, code: str) -> None:
        self._items.pop(code, None)

    def clear(self) -> None:
        self._items.clear()


class DslCache:
    def __init__(self, size: int = DSL_CACHE_SIZE) -> None:
        self._size = size
        self._items: OrderedDict[uuid.UUID, ApplicationDsl] = OrderedDict()

    def get(self, version_id: uuid.UUID) -> ApplicationDsl | None:
        dsl = self._items.get(version_id)
        if dsl is not None:
            self._items.move_to_end(version_id)
        return dsl

    def set(self, version_id: uuid.UUID, dsl: ApplicationDsl) -> None:
        self._items[version_id] = dsl
        self._items.move_to_end(version_id)
        while len(self._items) > self._size:
            self._items.popitem(last=False)


class InvalidationSubscriber:
    """訂閱 `INVALIDATION_CHANNEL`，收到訊息就讓 `AppCache` 失效。

    訂閱用專屬的 Redis client（沒有 socket timeout，閒置時不會逾時）；連線錯誤記 warning，
    退避 1、2、4…最多 30 秒後重連。
    """

    def __init__(self, redis_url: str, cache: AppCache, *, channel: str = INVALIDATION_CHANNEL):
        self._url = redis_url
        self._cache = cache
        self._channel = channel
        self._task: asyncio.Task[None] | None = None

    def handle_message(self, data: str) -> None:
        """格式錯誤或代碼為 `*` 時清空全部，否則只讓該應用失效。"""
        try:
            payload = json.loads(data)
            code = payload["code"]
            if not isinstance(code, str):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            self._cache.clear()
            return
        if code == "*":
            self._cache.clear()
        else:
            self._cache.invalidate(code)

    async def run(self) -> None:
        backoff = 1.0
        while True:
            client: Redis = Redis.from_url(
                self._url,
                decode_responses=True,
                socket_connect_timeout=5,
                health_check_interval=30,
            )
            try:
                async with client.pubsub() as pubsub:
                    await pubsub.subscribe(self._channel)
                    # 斷線期間可能漏掉通知
                    self._cache.clear()
                    backoff = 1.0
                    async for message in pubsub.listen():
                        if message.get("type") == "message":
                            self.handle_message(str(message["data"]))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "runtime_invalidation_subscribe_failed",
                    error_type=type(exc).__name__,
                    retry_in_seconds=backoff,
                )
            finally:
                with contextlib.suppress(Exception):
                    await client.aclose()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF_SECONDS)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(), name="runtime-invalidation-subscriber")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
