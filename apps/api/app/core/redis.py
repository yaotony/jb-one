"""Redis 連線管理器：快取與短期狀態的唯一進入點。"""

from typing import cast

from redis.asyncio import Redis


class RedisManager:
    """建立時不連線；第一次下指令時才連線。"""

    def __init__(self, url: str) -> None:
        self._client: Redis = Redis.from_url(url, decode_responses=True)

    async def ping(self) -> None:
        await self._client.ping()

    async def set(self, key: str, value: str, *, ttl_seconds: int | None = None) -> None:
        await self._client.set(key, value, ex=ttl_seconds)

    async def get(self, key: str) -> str | None:
        # decode_responses=True，回傳值一定是 str，不會是 bytes
        return cast(str | None, await self._client.get(key))

    async def delete(self, key: str) -> bool:
        """回傳 key 原本是否存在。"""
        return bool(await self._client.delete(key))

    async def expire(self, key: str, ttl_seconds: int) -> bool:
        """設定存活秒數；key 不存在時回傳 False。"""
        return bool(await self._client.expire(key, ttl_seconds))

    async def close(self) -> None:
        await self._client.aclose()
