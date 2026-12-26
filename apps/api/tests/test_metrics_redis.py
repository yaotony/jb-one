"""`/metrics` 讀 Redis 的兩個跨程序狀態（#45）：Celery 佇列長度、AI Gateway 熔斷是否開路。"""

from __future__ import annotations

import uuid

import httpx
import pytest
from redis.asyncio import Redis

from app.api.metrics import queue_keys
from app.main import create_app
from jb_one_llm.testing import gateway_test_settings
from jb_one_worker.celery_app import TASK_QUEUE
from tests.conftest import build_settings

pytestmark = pytest.mark.integration

TOKEN = "metrics-test-token-0123456789"


def _value(body: str, line_prefix: str) -> float | None:
    for line in body.splitlines():
        if line.startswith(line_prefix + " "):
            return float(line.rsplit(" ", 1)[1])
    return None


async def _scrape(redis_url: str, key_prefix: str) -> str:
    app = create_app(
        build_settings(redis_url=redis_url, metrics_token=TOKEN),
        gateway_test_settings(
            anthropic_api_key="sk-ant-test-not-real", ai_redis_key_prefix=key_prefix
        ),
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    return response.text


async def test_queue_length_and_circuit_state_come_from_redis(redis_url: str) -> None:
    prefix = f"jb-one-test:ai:{uuid.uuid4().hex}"
    redis: Redis = Redis.from_url(redis_url, decode_responses=True)
    keys = queue_keys(TASK_QUEUE)
    try:
        await redis.delete(*keys)
        body = await _scrape(redis_url, prefix)
        assert _value(body, f'jb_one_celery_queue_length{{queue="{TASK_QUEUE}"}}') == 0
        assert _value(body, 'jb_one_ai_circuit_open{provider="anthropic"}') == 0

        # 兩則一般訊息＋一則 priority 訊息（kombu 放在另一個 key），熔斷開路中
        await redis.rpush(keys[0], "m1", "m2")
        await redis.rpush(keys[1], "m3")
        await redis.set(f"{prefix}:circuit:anthropic:open", "1", ex=60)
        body = await _scrape(redis_url, prefix)
        assert _value(body, f'jb_one_celery_queue_length{{queue="{TASK_QUEUE}"}}') == 3
        assert _value(body, 'jb_one_ai_circuit_open{provider="anthropic"}') == 1
        # 沒實作的 Provider 不輸出熔斷狀態
        assert 'jb_one_ai_circuit_open{provider="openai"}' not in body
    finally:
        await redis.delete(*keys, f"{prefix}:circuit:anthropic:open")
        await redis.aclose()
