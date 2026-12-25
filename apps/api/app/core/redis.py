"""Redis 連線管理器：整個應用共用一個 async client。"""

from __future__ import annotations

from redis.asyncio import Redis


class RedisManager:
    """包裝 redis.asyncio.Redis，提供平台需要的基本操作。

    client 建立時不會立即連線；第一次操作時才連線。
    """

    def __init__(self, url: str, *, socket_timeout: float = 5.0) -> None:
        self._client: Redis = Redis.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=socket_timeout,
            socket_timeout=socket_timeout,
        )

    @property
    def client(self) -> Redis:
        return self._client

    async def ping(self) -> bool:
        return bool(await self._client.ping())

    async def set(self, key: str, value: str, *, ttl_seconds: int | None = None) -> bool:
        """寫入字串值；給 ttl_seconds 時同時設定過期秒數。"""
        return bool(await self._client.set(key, value, ex=ttl_seconds))

    async def get(self, key: str) -> str | None:
        value = await self._client.get(key)
        return None if value is None else str(value)

    async def delete(self, *keys: str) -> int:
        """刪除一或多個 key，回傳實際刪除的數量。"""
        if not keys:
            return 0
        return int(await self._client.delete(*keys))

    async def expire(self, key: str, seconds: int) -> bool:
        """設定過期秒數；key 不存在時回傳 False。"""
        return bool(await self._client.expire(key, seconds))

    async def ttl(self, key: str) -> int:
        """剩餘秒數；-1 表示沒有過期時間，-2 表示 key 不存在。"""
        return int(await self._client.ttl(key))

    async def increment(self, key: str, *, window_seconds: int) -> tuple[int, int]:
        """固定視窗計數：+1 並在第一次計數時設定過期。回傳（目前次數, 剩餘秒數）。"""
        async with self._client.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds, nx=True)
            pipe.ttl(key)
            count, _, ttl = await pipe.execute()
        return int(count), max(int(ttl), 1)

    async def close(self) -> None:
        await self._client.aclose()
