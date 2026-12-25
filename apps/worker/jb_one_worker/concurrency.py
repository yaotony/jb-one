"""同時執行上限（#29，`AI_MAX_CONCURRENT_TASKS`，預設 10）。

Redis sorted set `{prefix}:running`：成員是執行中的父任務 id，分數是過期時間（epoch 秒，
＝開始時間＋父任務逾時＋緩衝）。worker 當掉沒釋放的名額過期後自動回收（過期保護）。

- `try_acquire`：清掉過期成員；已在集合內（重送）直接成功；未滿就加入，滿了回 False。
  用 WATCH／MULTI 樂觀鎖，多個 worker 同時搶也不會超過上限。
- `release_and_dispatch`：任務結束（成功、失敗、取消、接管、等待回覆）時釋放名額，並依建立時間
  （FIFO）把排隊中的任務重新交給 Celery，同時重排其餘任務的排隊位置。
"""

from __future__ import annotations

import time
import uuid

from redis.asyncio import Redis
from redis.exceptions import WatchError

from app.core.logging import get_logger
from app.services import task_controls as controls
from app.services.task_events import publish_events
from jb_one_worker.runtime import WorkerResources

logger = get_logger(__name__)

# 名額過期時間＝父任務逾時＋這個緩衝（秒）
SLOT_GRACE_SECONDS = 120


def running_key(resources: WorkerResources) -> str:
    return f"{resources.settings.task_redis_key_prefix}:running"


async def try_acquire(
    redis: Redis, key: str, task_id: uuid.UUID, *, limit: int, ttl_seconds: float
) -> bool:
    member = str(task_id)
    now = time.time()
    await redis.zremrangebyscore(key, "-inf", now)
    # 離開 `async with` 時 pipeline.reset() 會自動 UNWATCH
    async with redis.pipeline(transaction=True) as pipe:
        while True:
            try:
                await pipe.watch(key)
                if await pipe.zscore(key, member) is not None:
                    return True
                if int(await pipe.zcard(key)) >= limit:
                    return False
                pipe.multi()  # type: ignore[no-untyped-call]
                pipe.zadd(key, {member: now + ttl_seconds})
                await pipe.execute()
                return True
            except WatchError:
                continue


async def release(redis: Redis, key: str, task_id: uuid.UUID) -> None:
    await redis.zrem(key, str(task_id))


async def running_count(redis: Redis, key: str) -> int:
    await redis.zremrangebyscore(key, "-inf", time.time())
    return int(await redis.zcard(key))


async def acquire_slot(resources: WorkerResources, task_id: uuid.UUID, ttl_base: int) -> bool:
    """`ttl_base`：父任務的逾時秒數（名額過期時間＝它＋緩衝）。"""
    return await try_acquire(
        resources.redis,
        running_key(resources),
        task_id,
        limit=resources.settings.ai_max_concurrent_tasks,
        ttl_seconds=ttl_base + SLOT_GRACE_SECONDS,
    )


async def release_and_dispatch(resources: WorkerResources, task_id: uuid.UUID | None) -> None:
    """釋放名額（`task_id` 為 None 時只派送），把排在最前面的任務交給 Celery。"""
    key = running_key(resources)
    if task_id is not None:
        await release(resources.redis, key, task_id)
    free = resources.settings.ai_max_concurrent_tasks - await running_count(resources.redis, key)
    async with resources.session_factory() as session:
        queue = await controls.deferred_queue(session)
        events = await controls.refresh_queue_positions(session)
        await session.commit()
    await publish_events(resources.redis, events)
    if free <= 0:
        return
    from jb_one_worker.tasks import enqueue_agent_task

    for task in queue[:free]:
        try:
            enqueue_agent_task(task.id)
        except Exception:
            logger.exception("agent_task_dispatch_failed", task_id=str(task.id))
