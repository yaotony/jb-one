"""應用與 DSL 的快取，以及跨 runtime 實例的失效通知。

- `AppCache`：（應用代碼, 環境）→ 應用資訊（含該環境的版本 id：測試 `test_version_id`、正式
  `current_version_id`），TTL 到期自動重讀；部署完成時 worker 會 publish `INVALIDATION_CHANNEL`，
  `InvalidationSubscriber` 收到就立刻讓該應用**兩個環境**的項目失效，不用等 TTL。
- `DslCache`：（環境, 版本 id）→ 解析好的 `ApplicationDsl`。版本內容不可變，不需要失效，只用 LRU
  限制大小。QA 模式（P5-b1 #75）用環境 `qa` 的 key（`AppCache` 不放 QA 的項目）。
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
from jb_one_runtime.contracts import INVALIDATION_CHANNEL, TargetEnvironment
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
    environment: TargetEnvironment
    # 這個環境目前的版本（測試 test_version_id、正式 current_version_id、QA 是 prepare 的版本）
    version_id: uuid.UUID
    version: int
    dsl_version: str


class AppCache:
    """（應用代碼, 環境）→ `AppEntry`，有 TTL，並用世代計數避免「失效後寫回舊結果」。

    查資料庫前先取 `generation(code)`，查完用 `set(entry, generation=...)` 寫入；期間若有
    `invalidate(code)` 或 `clear()`，世代已經改變，這次寫入會被拒絕（下一個請求重新查詢）。
    """

    def __init__(self, ttl_seconds: float) -> None:
        self._ttl = ttl_seconds
        self._items: dict[tuple[str, TargetEnvironment], tuple[float, AppEntry]] = {}
        self._epoch = 0  # clear() 時遞增
        self._code_generations: dict[str, int] = {}  # invalidate(code) 時遞增

    def generation(self, code: str) -> tuple[int, int]:
        return self._epoch, self._code_generations.get(code, 0)

    def get(self, code: str, environment: TargetEnvironment = "test") -> AppEntry | None:
        item = self._items.get((code, environment))
        if item is None:
            return None
        expires_at, entry = item
        if time.monotonic() >= expires_at:
            del self._items[(code, environment)]
            return None
        return entry

    def set(self, entry: AppEntry, *, generation: tuple[int, int] | None = None) -> bool:
        """寫入快取；`generation` 和目前不同（查詢期間被失效）時不寫入並回傳 False。"""
        if generation is not None and generation != self.generation(entry.code):
            return False
        self._items[(entry.code, entry.environment)] = (time.monotonic() + self._ttl, entry)
        return True

    def invalidate(self, code: str) -> None:
        """兩個環境一起失效（部署任何一個環境都可能改變應用的名稱與狀態）。"""
        for key in [key for key in self._items if key[0] == code]:
            del self._items[key]
        self._code_generations[code] = self._code_generations.get(code, 0) + 1

    def clear(self) -> None:
        self._items.clear()
        self._epoch += 1


class DslCache:
    """key 含環境：同一個版本在兩個環境各自一份（版本內容不可變，只是讓兩邊的淘汰互不影響）。"""

    def __init__(self, size: int = DSL_CACHE_SIZE) -> None:
        self._size = size
        self._items: OrderedDict[tuple[TargetEnvironment, uuid.UUID], ApplicationDsl] = (
            OrderedDict()
        )

    def get(
        self, version_id: uuid.UUID, environment: TargetEnvironment = "test"
    ) -> ApplicationDsl | None:
        key = (environment, version_id)
        dsl = self._items.get(key)
        if dsl is not None:
            self._items.move_to_end(key)
        return dsl

    def set(
        self, version_id: uuid.UUID, dsl: ApplicationDsl, environment: TargetEnvironment = "test"
    ) -> None:
        key = (environment, version_id)
        self._items[key] = dsl
        self._items.move_to_end(key)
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
