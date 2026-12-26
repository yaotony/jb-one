"""知識庫測試的共用輔助（#70）。

- `knowledge_worker(fake, ...)`：worker 設定指向測試資料庫／Redis／知識庫目錄，Gateway 注入
  `FakeEmbeddingProvider`，Celery 改 eager（上傳 API 回應前就在同一個請求裡處理完）。
- `KnowledgeWorld`：兩個部門樹（A ─ A1、B）與各角色使用者，以及上傳、檢索的捷徑。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import KnowledgeChunk
from app.services.llm_calls import SqlCallLogStore
from jb_one_llm import AIGateway, RedisStateStore
from jb_one_llm.providers.base import EmbeddingProvider
from jb_one_llm.testing import FakeEmbeddingProvider, gateway_test_settings
from jb_one_worker.celery_app import celery_app
from jb_one_worker.runtime import override_runtime
from jb_one_worker.settings import WorkerSettings
from tests.admin_helpers import DepartmentFixture
from tests.project_helpers import Actor

KNOWLEDGE = "/api/v1/knowledge"
DOCUMENTS = f"{KNOWLEDGE}/documents"
SEARCH = f"{KNOWLEDGE}/search"
BLOCKED = "confidential"


@contextmanager
def knowledge_worker(
    fake: EmbeddingProvider,
    *,
    database_url: str,
    redis_url: str,
    knowledge_root: Path,
    blocked: str = BLOCKED,
    gateway_overrides: dict[str, Any] | None = None,
    **knowledge_settings: Any,
) -> Iterator[None]:
    def gateway_factory(factory: async_sessionmaker[AsyncSession], redis: Redis) -> AIGateway:
        settings = gateway_test_settings(
            voyage_api_key="pa-test-not-real",
            ai_redis_key_prefix=f"jb-one-test:ai:{uuid.uuid4().hex}",
            **(gateway_overrides or {}),
        )
        return AIGateway(
            settings,
            state=RedisStateStore(redis),
            call_log=SqlCallLogStore(factory),
            providers=[],
            embedding_providers=[fake],
        )

    worker_settings = WorkerSettings(
        database_url=database_url,
        redis_url=redis_url,
        knowledge_root=str(knowledge_root),
        knowledge_cloud_blocked_classifications=blocked,
        task_redis_key_prefix=f"jb-one-test:tasks:{uuid.uuid4().hex}",
        **knowledge_settings,
    )
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        with override_runtime(settings=worker_settings, gateway_factory=gateway_factory):
            yield
    finally:
        celery_app.conf.task_always_eager = previous


@dataclass
class KnowledgeWorld:
    database_url: str
    root: Path
    app: FastAPI
    fake: FakeEmbeddingProvider
    dept_a: DepartmentFixture
    dept_a1: DepartmentFixture
    dept_b: DepartmentFixture
    it_admin: Actor
    dept_admin_a: Actor
    user_a: Actor
    user_a1: Actor
    user_b: Actor
    auditor: Actor
    actors: dict[str, Actor] = field(default_factory=dict)

    async def upload(
        self,
        actor: Actor | None = None,
        *,
        title: str = "差旅規定",
        text: str = "出差前要先填寫申請單。",
        department: DepartmentFixture | None = None,
        classification: str = "internal",
        filename: str = "rule.md",
        content: bytes | None = None,
        mime: str = "text/markdown",
    ) -> httpx.Response:
        actor = actor or self.it_admin
        return await actor.client.post(
            DOCUMENTS,
            headers=actor.headers,
            files={"file": (filename, content if content is not None else text.encode(), mime)},
            data={
                "title": title,
                "classification": classification,
                "department_id": "" if department is None else str(department.id),
            },
        )

    async def upload_ok(self, actor: Actor | None = None, **kwargs: Any) -> dict[str, Any]:
        response = await self.upload(actor, **kwargs)
        assert response.status_code == 201, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def search(self, actor: Actor, query: str, **body: Any) -> list[dict[str, Any]]:
        response = await actor.post(SEARCH, {"query": query, **body})
        assert response.status_code == 200, response.text
        hits: list[dict[str, Any]] = response.json()["data"]
        return hits

    async def hit_titles(self, actor: Actor, query: str, **body: Any) -> list[str]:
        return [hit["document_title"] for hit in await self.search(actor, query, **body)]

    async def document(self, document_id: str, actor: Actor | None = None) -> dict[str, Any]:
        response = await (actor or self.it_admin).get(f"{DOCUMENTS}/{document_id}")
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def chunk_versions(self, document_id: str) -> list[int]:
        engine = create_async_engine(self.database_url)
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(
                    select(KnowledgeChunk.document_version).where(
                        KnowledgeChunk.document_id == uuid.UUID(document_id)
                    )
                )
                return sorted(row[0] for row in rows)
        finally:
            await engine.dispose()

    async def scalar(self, stmt: Any) -> Any:
        engine = create_async_engine(self.database_url)
        try:
            async with engine.connect() as conn:
                return await conn.scalar(stmt)
        finally:
            await engine.dispose()

    async def chunk_count(self, document_id: str) -> int:
        return int(
            await self.scalar(
                select(func.count())
                .select_from(KnowledgeChunk)
                .where(KnowledgeChunk.document_id == uuid.UUID(document_id))
            )
        )
