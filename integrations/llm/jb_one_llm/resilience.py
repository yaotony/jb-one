"""熔斷器與退避計算。

熔斷：同一個 Provider 連續 N 次「供應商本身的失敗」（5xx、連線、逾時）就開路，開路期間
Gateway 直接拒絕、不呼叫 Provider；開路時間到了自動恢復（半開：下一次呼叫成功就歸零，
失敗就再累計）。狀態放在 StateStore（Redis），多個 api／worker 程序共用。
"""

from __future__ import annotations

from jb_one_llm.store import StateStore


class CircuitBreaker:
    def __init__(
        self,
        store: StateStore,
        *,
        key_prefix: str,
        failure_threshold: int,
        open_seconds: int,
    ) -> None:
        self._store = store
        self._prefix = key_prefix
        self._threshold = failure_threshold
        self._open_seconds = open_seconds

    def _failures_key(self, provider: str) -> str:
        return f"{self._prefix}:circuit:{provider}:failures"

    def _open_key(self, provider: str) -> str:
        return f"{self._prefix}:circuit:{provider}:open"

    async def open_remaining(self, provider: str) -> int:
        """開路中回傳剩餘秒數（至少 1）；關閉回傳 0。"""
        if await self._store.get(self._open_key(provider)) is None:
            return 0
        return max(await self._store.ttl(self._open_key(provider)), 1)

    async def record_success(self, provider: str) -> None:
        await self._store.delete(self._failures_key(provider))

    async def record_failure(self, provider: str) -> bool:
        """記一次失敗；達門檻時開路並回傳 True。"""
        failures = await self._store.incr(self._failures_key(provider))
        if failures < self._threshold:
            return False
        await self._store.set(self._open_key(provider), "1", ttl_seconds=self._open_seconds)
        await self._store.delete(self._failures_key(provider))
        return True


def backoff_delay(
    attempt: int, *, base: float, maximum: float, retry_after: float | None = None
) -> float:
    """第 `attempt` 次重試（從 1 起算）前要等的秒數。

    base × 2^(attempt-1)，有 Retry-After 時取較大者，上限 `maximum`。
    """
    delay = base * (2 ** (attempt - 1))
    if retry_after is not None:
        delay = max(delay, retry_after)
    return min(delay, maximum)
