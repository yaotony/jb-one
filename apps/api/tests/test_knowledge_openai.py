"""知識庫用 OpenAI embedding（#115）：`AI_EMBEDDING_PROVIDER=openai`＋假 OpenAI（MockTransport），
走上傳 → worker 切段與 embedding → 檢索；證明送出的是遮罩後文字、帶 dimensions、寫 `llm_calls`。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import IT_ADMIN
from app.models import LlmCall
from jb_one_llm import AIGateway, load_gateway_settings
from jb_one_llm.providers.openai_embedding import OpenAIEmbeddingProvider
from jb_one_llm.testing import deterministic_embedding
from tests.admin_helpers import create_department
from tests.conftest import ClientFactory
from tests.knowledge_helpers import DOCUMENTS, SEARCH, knowledge_worker
from tests.project_helpers import Actor, create_user_in, sign_in
from tests.task_helpers import capture_app

pytestmark = pytest.mark.integration

OPENAI_KEY = "sk-THIS-IS-A-TEST-OPENAI-KEY-0123456789"
DIMENSIONS = 1024
OVERRIDES: dict[str, Any] = {
    "ai_embedding_provider": "openai",
    "ai_embedding_dimensions": DIMENSIONS,
    "openai_api_key": OPENAI_KEY,
}
TRAVEL = "差旅規定：出差住宿每晚上限 2500 元，交通費實報實銷，出差前要填寫申請單並經主管核准。"
EQUIPMENT = "資訊設備借用流程：筆電與投影機借用需填寫借用單，歸還時由資訊中心點收。"


class FakeOpenAI:
    """假 OpenAI Embeddings 端點：記下每個請求，回傳決定性向量，故意把 data 倒序排列。"""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.loads(request.content)
        texts: list[str] = body["input"]
        data = [
            {
                "object": "embedding",
                "index": index,
                "embedding": deterministic_embedding(text, body["dimensions"]),
            }
            for index, text in enumerate(texts)
        ]
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": list(reversed(data)),
                "model": body["model"],
                "usage": {"prompt_tokens": 5 * len(texts), "total_tokens": 5 * len(texts)},
            },
        )

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]

    @property
    def texts(self) -> list[str]:
        return [text for body in self.bodies for text in body["input"]]


@pytest.fixture
async def admin(
    migrated_database: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[tuple[Actor, FakeOpenAI, str]]:
    db = migrated_database
    dept = await create_department(db, label="koa")
    fake = FakeOpenAI()
    apps: list[FastAPI] = []

    def configure(app: FastAPI) -> None:
        settings = load_gateway_settings(
            anthropic_api_key="",
            ai_redis_key_prefix=f"jb-one-test:ai:{uuid.uuid4().hex}",
            **OVERRIDES,
        )
        provider = OpenAIEmbeddingProvider(OPENAI_KEY, transport=fake.transport())
        app.state.ai_gateway = AIGateway(
            settings,
            state=app.state.ai_gateway._state,
            call_log=app.state.ai_gateway._call_log,
            providers=[],
            embedding_providers=[provider],
        )

    async with make_auth_client(
        configure=capture_app(apps, configure), knowledge_root=str(tmp_path)
    ) as client:
        actor = await sign_in(client, await create_user_in(db, dept.id, IT_ADMIN))
        # worker 端的 Gateway 也用同一個假 OpenAI；注入點是 FakeEmbeddingProvider 的位置
        worker_provider = OpenAIEmbeddingProvider(OPENAI_KEY, transport=fake.transport())
        with knowledge_worker(
            worker_provider,
            database_url=db,
            redis_url=redis_url,
            knowledge_root=tmp_path,
            gateway_overrides=OVERRIDES,
        ):
            yield actor, fake, db
        await worker_provider.aclose()
        await apps[0].state.ai_gateway.aclose()


async def test_upload_and_search_with_openai_embedding(
    admin: tuple[Actor, FakeOpenAI, str],
) -> None:
    actor, fake, db = admin
    tag = uuid.uuid4().hex[:8]
    title = f"差旅規定-{tag}"
    upload = await actor.client.post(
        DOCUMENTS,
        headers=actor.headers,
        files={
            "file": (
                "rule.md",
                f"{tag} {TRAVEL}\n\n承辦人身分證 A123456789。\n\n{EQUIPMENT}".encode(),
                "text/markdown",
            )
        },
        data={"title": title, "classification": "internal", "department_id": ""},
    )
    assert upload.status_code == 201, upload.text
    document = upload.json()["data"]
    assert document["processing_status"] == "ready", document
    assert document["chunk_count"] >= 1

    response = await actor.post(SEARCH, {"query": f"{tag} 出差住宿每晚上限多少", "limit": 20})
    assert response.status_code == 200, response.text
    hits = response.json()["data"]
    assert title in [hit["document_title"] for hit in hits]

    # 請求格式：Bearer key、dimensions、encoding_format、預設模型 text-embedding-3-small
    assert fake.requests
    for request in fake.requests:
        assert request.url == "https://api.openai.com/v1/embeddings"
        assert request.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    for body in fake.bodies:
        assert body["model"] == "text-embedding-3-small"
        assert body["dimensions"] == DIMENSIONS and body["encoding_format"] == "float"
    # 送到 OpenAI 的是遮罩後文字
    assert all("A123456789" not in text for text in fake.texts)
    assert any("[身分證]" in text for text in fake.texts)

    # llm_calls：provider=openai、call_type=embedding、有 Token 與成本
    engine = create_async_engine(db)
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(LlmCall.provider, LlmCall.model, LlmCall.input_tokens, LlmCall.cost_twd)
                    .where(LlmCall.call_type == "embedding", LlmCall.provider == "openai")
                    .where(LlmCall.user_id == actor.id)
                )
            ).all()
    finally:
        await engine.dispose()
    assert len(rows) >= 2  # 文件處理＋檢索
    assert all(r.model == "text-embedding-3-small" and r.input_tokens > 0 for r in rows)
    assert all(r.cost_twd is not None for r in rows)
