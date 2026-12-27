"""API 金鑰的呼叫紀錄（`app_api_calls`）：佇列＋背景批次寫入，不拖慢請求、失敗不影響主流程。

- 金鑰認證一辨識出是哪一把金鑰（即使接著因撤銷、過期、錯環境或超過速率被拒絕），就把
  `ApiCallMark` 放進 `request.state.api_key_call`；`ApiCallLogMiddleware` 在回應送出後量好狀態碼與
  耗時，丟進 `ApiCallLog` 的記憶體佇列（`put_nowait`，不等資料庫）。找不到的金鑰不記（無從歸屬）。
- 背景任務（lifespan 啟動）每 `FLUSH_INTERVAL_SECONDS` 秒或累積 `BATCH_SIZE` 筆就批次 INSERT，
  並更新金鑰的 `last_used_at`（只算認證成功的呼叫）。寫入失敗記 warning、丟掉這一批，不重試。
- 佇列滿了（資料庫長時間寫不進去）就丟掉新的紀錄並計數，每 `DROP_LOG_EVERY` 筆記一次 warning。
- 寫入用 `runtime` 登入角色（migration 0029 只給 INSERT 與 `last_used_at` 的 UPDATE）；保留期限
  由 worker 每小時清除（`API_CALL_RETENTION_DAYS`），runtime 刪不了紀錄。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from jb_one_runtime.logging import get_logger

logger = get_logger(__name__)

STATE_KEY = "api_key_call"
QUEUE_SIZE = 10_000
BATCH_SIZE = 500
FLUSH_INTERVAL_SECONDS = 1.0
DROP_LOG_EVERY = 1000
PATH_MAX_LENGTH = 500

_calls = sa.table(
    "app_api_calls",
    sa.column("key_id"),
    sa.column("application_id"),
    sa.column("environment"),
    sa.column("occurred_at"),
    sa.column("method"),
    sa.column("path"),
    sa.column("status"),
    sa.column("duration_ms"),
    sa.column("source_ip"),
    sa.column("request_id"),
)
_TOUCH_SQL = sa.text(
    "UPDATE app_api_keys SET last_used_at = :used_at "
    "WHERE id = :key_id AND (last_used_at IS NULL OR last_used_at < :used_at)"
)


@dataclass(frozen=True)
class ApiCallMark:
    """認證時辨識出的金鑰（放在 request.state）；`authenticated` 是認證有沒有通過。"""

    key_id: uuid.UUID
    application_id: uuid.UUID
    environment: str
    authenticated: bool


@dataclass(frozen=True)
class ApiCallEntry:
    mark: ApiCallMark
    occurred_at: datetime
    method: str
    path: str
    status: int
    duration_ms: int
    source_ip: str | None
    request_id: str | None


class ApiCallLog:
    def __init__(self, engine: AsyncEngine, *, queue_size: int = QUEUE_SIZE) -> None:
        self._engine = engine
        self._queue: asyncio.Queue[ApiCallEntry] = asyncio.Queue(maxsize=queue_size)
        self.dropped = 0

    def record(self, entry: ApiCallEntry) -> None:
        try:
            self._queue.put_nowait(entry)
        except asyncio.QueueFull:
            self.dropped += 1
            if self.dropped % DROP_LOG_EVERY == 1:
                logger.warning("api_call_log_queue_full", dropped_total=self.dropped)

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    async def flush(self) -> int:
        """把佇列裡的紀錄全部寫進資料庫（每批最多 `BATCH_SIZE` 筆）；回傳寫入筆數。"""
        written = 0
        while not self._queue.empty():
            batch: list[ApiCallEntry] = []
            while len(batch) < BATCH_SIZE and not self._queue.empty():
                batch.append(self._queue.get_nowait())
            if await self._write(batch):
                written += len(batch)
        return written

    async def _write(self, batch: list[ApiCallEntry]) -> bool:
        rows = [
            {
                "key_id": e.mark.key_id,
                "application_id": e.mark.application_id,
                "environment": e.mark.environment,
                "occurred_at": e.occurred_at,
                "method": e.method,
                "path": e.path,
                "status": e.status,
                "duration_ms": e.duration_ms,
                "source_ip": e.source_ip,
                "request_id": e.request_id,
            }
            for e in batch
        ]
        last_used: dict[uuid.UUID, datetime] = {}
        for e in batch:
            if e.mark.authenticated:
                current = last_used.get(e.mark.key_id)
                if current is None or e.occurred_at > current:
                    last_used[e.mark.key_id] = e.occurred_at
        try:
            async with self._engine.begin() as conn:
                await conn.execute(sa.insert(_calls), rows)
                for key_id, used_at in sorted(last_used.items()):
                    await conn.execute(_TOUCH_SQL, {"key_id": key_id, "used_at": used_at})
        except Exception as exc:
            logger.warning(
                "api_call_log_write_failed", error_type=type(exc).__name__, rows=len(rows)
            )
            return False
        return True

    async def run(self, stop: asyncio.Event, *, interval: float = FLUSH_INTERVAL_SECONDS) -> None:
        """背景寫入迴圈；`stop` 設定後做最後一次 flush 再結束。"""
        while not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval)
            await self.flush()


def _client_ip(scope: Scope) -> str | None:
    client = scope.get("client")
    if not client:
        return None
    host = str(client[0])
    return host[:45] or None


class ApiCallLogMiddleware:
    """純 ASGI middleware：請求結束後，若這個請求用了 API 金鑰就記一筆呼叫紀錄。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        occurred_at = datetime.now(UTC)
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            state: dict[str, Any] = scope.get("state") or {}
            mark = state.get(STATE_KEY)
            sink = getattr(getattr(scope.get("app"), "state", None), "api_call_log", None)
            if isinstance(mark, ApiCallMark) and isinstance(sink, ApiCallLog):
                sink.record(
                    ApiCallEntry(
                        mark=mark,
                        occurred_at=occurred_at,
                        method=str(scope.get("method", ""))[:10],
                        path=str(scope.get("path", ""))[:PATH_MAX_LENGTH],
                        status=status,
                        duration_ms=round((time.perf_counter() - started) * 1000),
                        source_ip=_client_ip(scope),
                        request_id=state.get("request_id"),
                    )
                )
