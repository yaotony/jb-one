"""AI 任務測試的共用輔助：假 Provider 的 worker（Celery eager）、SSE 讀取。

- `agent_worker(fake, ...)`：worker 的設定指向測試資料庫／Redis，Gateway 注入 FakeProvider，
  Celery 改 eager（`POST /ai/generate` 回應前就在同一個請求裡跑完任務）；上下文上限用環境變數
  （例如 `AI_CONTEXT_MAX_TOKENS`）調整。
- 假 Provider 腳本：`submit_step()`（產出文件）、`summary_step()`（成功後更新專案摘要）、
  `ask_step([...])`（提出釐清問題）、`contract_step(...)`（架構設計交服務合約，#52；不給服務＝
  全部由 DSL 涵蓋，程式碼階段 skipped、任務 succeeded）。
- `read_sse()`：直接驅動 ASGI app 讀 SSE（httpx 的 ASGITransport 會等整個回應結束，
  不適合不會結束的串流）；讀到指定事件或逾時就送 disconnect。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable, Iterator, MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.llm_calls import SqlCallLogStore
from jb_one_agents.agents.architect.contract import SUBMIT_CONTRACT_TOOL_NAME
from jb_one_agents.agents.requirement import ASK_TOOL_NAME, SUBMIT_TOOL_NAME
from jb_one_agents.testing import sample_contract, sample_requirements
from jb_one_llm import AIGateway, RedisStateStore
from jb_one_llm.testing import (
    FakeEmbeddingProvider,
    FakeProvider,
    FakeStep,
    gateway_test_settings,
)
from jb_one_worker.celery_app import celery_app
from jb_one_worker.runtime import override_runtime
from jb_one_worker.settings import WorkerSettings

GENERATE = "/api/v1/ai/generate"
TICKET = "/api/v1/ai/events/ticket"
TASKS = "/api/v1/ai/tasks"

SUBMIT_INPUT_TOKENS = 1200
SUBMIT_OUTPUT_TOKENS = 3400
SUMMARY_INPUT_TOKENS = 300
SUMMARY_OUTPUT_TOKENS = 120
CONTRACT_INPUT_TOKENS = 2000
CONTRACT_OUTPUT_TOKENS = 800


def submit_step(call_id: str = "toolu_submit", **overrides: Any) -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_TOOL_NAME, sample_requirements(**overrides))],
        input_tokens=SUBMIT_INPUT_TOKENS,
        output_tokens=SUBMIT_OUTPUT_TOKENS,
    )


def summary_step(text: str = "專案摘要：設備借用與歸還") -> FakeStep:
    """任務成功後更新專案摘要的第二次模型呼叫（#28）。"""
    return FakeStep.reply(
        text, input_tokens=SUMMARY_INPUT_TOKENS, output_tokens=SUMMARY_OUTPUT_TOKENS
    )


def contract_step(
    *services: dict[str, Any], call_id: str = "toolu_contract", **overrides: Any
) -> FakeStep:
    """架構設計（A03）提交服務合約（#52）；沒有服務時程式碼階段 skipped。"""
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_CONTRACT_TOOL_NAME, sample_contract(*services, **overrides))],
        input_tokens=CONTRACT_INPUT_TOKENS,
        output_tokens=CONTRACT_OUTPUT_TOKENS,
    )


def ask_step(
    questions: list[str], call_id: str = "toolu_ask", reason: str = "範圍不明"
) -> FakeStep:
    """Requirement Agent 選擇提出釐清問題（#28）。"""
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, ASK_TOOL_NAME, {"questions": questions, "reason": reason})],
        input_tokens=500,
        output_tokens=80,
    )


@contextmanager
def agent_worker(
    fake: FakeProvider,
    *,
    database_url: str,
    redis_url: str,
    attachment_root: Path,
    max_concurrent_tasks: int = 10,
    task_key_prefix: str | None = None,
    embedding_provider: FakeEmbeddingProvider | None = None,
    worker_settings: dict[str, Any] | None = None,
    **gateway_settings: object,
) -> Iterator[None]:
    """`embedding_provider`：知識庫檢索用的假 embedding Provider（#64；沒給＝Gateway 沒設定
    embedding，Agent 的檢索會失敗並略過）。`worker_settings`：額外的 worker 設定
    （例如 `knowledge_root`、`knowledge_agent_min_score`）。"""

    def gateway_factory(factory: async_sessionmaker[AsyncSession], redis: Redis) -> AIGateway:
        extra: dict[str, object] = {}
        if embedding_provider is not None:
            extra["voyage_api_key"] = "pa-test-not-real"
        settings = gateway_test_settings(
            anthropic_api_key="sk-ant-test-not-real",
            ai_redis_key_prefix=f"jb-one-test:ai:{uuid.uuid4().hex}",
            **extra,
            **gateway_settings,
        )
        return AIGateway(
            settings,
            state=RedisStateStore(redis),
            call_log=SqlCallLogStore(factory),
            providers=[fake],
            embedding_providers=[] if embedding_provider is None else [embedding_provider],
        )

    settings_for_worker = WorkerSettings(
        database_url=database_url,
        redis_url=redis_url,
        attachment_root=str(attachment_root),
        ai_max_concurrent_tasks=max_concurrent_tasks,
        # 每個測試用自己的併發名額集合，互不影響
        task_redis_key_prefix=task_key_prefix or f"jb-one-test:tasks:{uuid.uuid4().hex}",
        **(worker_settings or {}),
    )
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        with override_runtime(settings=settings_for_worker, gateway_factory=gateway_factory):
            yield
    finally:
        celery_app.conf.task_always_eager = previous


def capture_app(
    holder: list[FastAPI], then: Callable[[FastAPI], None] | None = None
) -> Callable[[FastAPI], None]:
    def configure(app: FastAPI) -> None:
        holder.append(app)
        if then is not None:
            then(app)

    return configure


# ---- SSE ----


@dataclass
class SseEvent:
    id: int | None
    event: str
    data: dict[str, Any]


def parse_sse(text: str) -> list[SseEvent]:
    events: list[SseEvent] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue
            name, _, value = line.partition(":")
            fields[name] = value.removeprefix(" ")
        if "event" not in fields:
            continue
        events.append(
            SseEvent(
                id=int(fields["id"]) if fields.get("id", "").isdigit() else None,
                event=fields["event"],
                data=json.loads(fields.get("data") or "{}"),
            )
        )
    return events


@dataclass
class SseStream:
    """一條進行中的 SSE 連線（`open_sse` 建立）。"""

    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    buffer: str = ""
    started: asyncio.Event = field(default_factory=asyncio.Event)
    first_chunk: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    finished: bool = False
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None

    @property
    def events(self) -> list[SseEvent]:
        return parse_sse(self.buffer)

    async def wait_for(
        self, predicate: Callable[[list[SseEvent]], bool], seconds: float = 15.0
    ) -> list[SseEvent]:
        async def loop() -> list[SseEvent]:
            while True:
                events = self.events
                if predicate(events) or self.finished:
                    return events
                self.changed.clear()
                await self.changed.wait()

        return await asyncio.wait_for(loop(), seconds)

    async def close(self) -> None:
        self.stop.set()
        if self.task is not None:
            try:
                await asyncio.wait_for(self.task, 5)
            except TimeoutError:
                self.task.cancel()


async def open_sse(app: FastAPI, url: str, headers: dict[str, str] | None = None) -> SseStream:
    parts = urlsplit(url)
    stream = SseStream()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": parts.path,
        "raw_path": parts.path.encode(),
        "query_string": parts.query.encode(),
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "state": {},
    }
    sent_request = False

    async def receive() -> dict[str, Any]:
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await stream.stop.wait()
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            stream.status = message["status"]
            stream.headers = {k.decode(): v.decode() for k, v in message.get("headers", [])}
            stream.started.set()
        elif message["type"] == "http.response.body":
            body = message.get("body", b"")
            if body:
                stream.buffer += body.decode()
                stream.first_chunk.set()
            if not message.get("more_body", False):
                stream.finished = True
                stream.first_chunk.set()
            stream.changed.set()

    async def run() -> None:
        try:
            await app(scope, receive, send)
        finally:
            stream.finished = True
            stream.first_chunk.set()
            stream.changed.set()

    stream.task = asyncio.create_task(run())
    await asyncio.wait_for(stream.first_chunk.wait(), 10)
    return stream
