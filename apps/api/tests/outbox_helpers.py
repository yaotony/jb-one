"""事件 outbox 測試的共用輔助（#69）：假 n8n（測試內 ASGI app）、可控時鐘、投遞程序組裝。

- `FakeN8n`：FastAPI app，照 `integrations/n8n` 範例流程的規則收事件——驗 HMAC 簽章與時間差
  （不符回 401）、以事件 ID 去重（重複的回 200 但不再處理）；`responses` 佇列可指定接下來回什麼
  狀態碼（模擬 5xx／4xx），`down=True` 時傳輸層直接丟連線錯誤（模擬 n8n 停機）。
- `FakeClock`：投遞程序用的時鐘，`advance()` 讓退避到期，不必真的等。
- 每個投遞測試開始前清空 `event_outbox` 與 `automation_delivery_state`（投遞程序會撈全部 pending）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AutomationSettings
from app.core.database import create_engine, create_session_factory
from app.models import AutomationDeliveryState, EventOutbox
from app.services import events
from app.services.event_delivery import (
    EVENT_ID_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    Alerter,
    OutboxDispatcher,
    verify_signature,
)

WEBHOOK_URL = "http://n8n.test/webhook/jb-one-events"
SECRET = "test-webhook-secret-0123456789-abcdef"


@dataclass
class FakeClock:
    current: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


@dataclass
class Received:
    headers: dict[str, str]
    body: bytes
    signature_ok: bool
    duplicate: bool


@dataclass
class FakeN8n:
    clock: FakeClock
    secret: str = SECRET
    responses: list[int] = field(default_factory=list)
    received: list[Received] = field(default_factory=list)
    processed: list[str] = field(default_factory=list)
    down: bool = False
    timeout: bool = False
    retry_after: str | None = None

    def app(self) -> FastAPI:
        app = FastAPI()

        # 廣播事件與流程副本（`jb-one-flows/{flow_id}`，#62）用同一套驗章與回應
        @app.post("/webhook/jb-one-events")
        @app.post("/webhook/jb-one-flows/{flow_id}")
        async def receive(request: Request) -> JSONResponse:
            body = await request.body()
            headers = {k.lower(): v for k, v in request.headers.items()}
            ok = verify_signature(
                self.secret,
                timestamp=headers.get(TIMESTAMP_HEADER.lower(), ""),
                body=body,
                signature=headers.get(SIGNATURE_HEADER.lower(), ""),
                now=self.clock().timestamp(),
            )
            event_id = headers.get(EVENT_ID_HEADER.lower(), "")
            duplicate = event_id in self.processed
            self.received.append(Received(headers, body, ok, duplicate))
            if not ok:
                return JSONResponse({"error": "invalid signature"}, status_code=401)
            if self.responses:
                status = self.responses.pop(0)
                if status >= 300:
                    extra = {"Retry-After": self.retry_after} if self.retry_after else None
                    return JSONResponse(
                        {"error": f"fake {status}"}, status_code=status, headers=extra
                    )
            if not duplicate:
                self.processed.append(event_id)
            return JSONResponse({"received": True, "duplicate": duplicate})

        return app

    def transport(self) -> httpx.AsyncBaseTransport:
        asgi = httpx.ASGITransport(app=self.app())
        fake = self

        class _Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if fake.down:
                    raise httpx.ConnectError("connection refused", request=request)
                if fake.timeout:
                    raise httpx.ReadTimeout("timed out", request=request)
                return await asgi.handle_async_request(request)

        return _Transport()

    def bodies_for(self, event_id: uuid.UUID) -> list[Received]:
        return [r for r in self.received if r.headers.get("x-jb-event-id") == str(event_id)]


def automation_settings(**overrides: Any) -> AutomationSettings:
    values: dict[str, Any] = {
        "n8n_webhook_url": WEBHOOK_URL,
        "n8n_webhook_secret": SECRET,
        "automation_retry_base_seconds": 10,
        "automation_retry_max_seconds": 300,
        "automation_alert_failure_threshold": 3,
        "automation_alert_after_seconds": 3600,
    }
    values.update(overrides)
    return AutomationSettings.model_validate(values)


@dataclass
class OutboxWorld:
    factory: async_sessionmaker[AsyncSession]
    clock: FakeClock
    n8n: FakeN8n
    make: Callable[..., OutboxDispatcher]
    since: datetime  # 資料庫時間：這個測試開始之後寫的稽核才算（稽核表 append-only，清不掉）

    async def emit(self, event_type: str = events.SPECIFICATION_CONFIRMED) -> uuid.UUID:
        async with self.factory() as session:
            event = await events.emit_event(
                session,
                event_type,
                project_id=None,
                actor_user_id=None,
                data={"specification": {"id": str(uuid.uuid4()), "status": "confirmed"}},
                occurred_at=self.clock() - timedelta(seconds=1),
            )
            await session.commit()
            return event.id

    async def event(self, event_id: uuid.UUID) -> EventOutbox:
        async with self.factory() as session:
            row = await session.get(EventOutbox, event_id)
            assert row is not None
            return row

    async def state(self) -> AutomationDeliveryState | None:
        async with self.factory() as session:
            return await session.get(AutomationDeliveryState, "n8n")


@asynccontextmanager
async def outbox_world(database_url: str) -> AsyncIterator[OutboxWorld]:
    engine = create_engine(database_url)
    factory = create_session_factory(engine)
    async with factory() as session:
        await session.execute(delete(EventOutbox))
        await session.execute(delete(AutomationDeliveryState))
        await session.commit()
        since = await session.scalar(select(func.now()))
    assert since is not None
    clock = FakeClock()
    n8n = FakeN8n(clock)
    clients: list[httpx.AsyncClient] = []

    def make(*, alerter: Alerter | None = None, **overrides: Any) -> OutboxDispatcher:
        client = httpx.AsyncClient(transport=n8n.transport())
        clients.append(client)
        return OutboxDispatcher(
            factory, automation_settings(**overrides), client, clock=clock, alerter=alerter
        )

    try:
        yield OutboxWorld(factory, clock, n8n, make, since)
    finally:
        for client in clients:
            await client.aclose()
        await engine.dispose()
