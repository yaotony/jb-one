"""worker 每次執行任務時建立的資源：資料庫 engine、Redis client、AI Gateway。

每個任務在自己的 event loop 裡建立並關閉這些資源（Celery 任務是同步函式，見 `_async.run_sync`）。
測試用 `override_runtime(settings=…, gateway_factory=…)` 換掉設定與 Gateway（注入 FakeProvider）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import ConfigurationError
from app.core.database import create_engine, create_session_factory
from app.services.llm_calls import SqlCallLogStore
from jb_one_agents.testing import DemoProvider
from jb_one_llm import (
    AIGateway,
    GatewayConfigurationError,
    RedisStateStore,
    build_gateway,
    load_gateway_settings,
)
from jb_one_llm.providers.placeholders import LocalProvider, OpenAIProvider
from jb_one_worker.settings import WorkerSettings, load_worker_settings

GatewayFactory = Callable[[async_sessionmaker[AsyncSession], Redis], AIGateway]


def default_gateway(factory: async_sessionmaker[AsyncSession], redis: Redis) -> AIGateway:
    """正式組裝：API key 只由 `GatewaySettings` 讀取（ADR-0004），Agent 程式碼拿不到。

    `AI_PROVIDER=demo`（只允許在非正式環境）時改用 `DemoProvider`：不連模型、每次任務都成功，
    給 CI 的 E2E 與本機展示用（P5-g #71）。
    """
    try:
        settings = load_gateway_settings()
    except GatewayConfigurationError as exc:
        raise ConfigurationError(str(exc)) from None
    state = RedisStateStore(redis)
    call_log = SqlCallLogStore(factory)
    worker_settings = _overrides.settings or load_worker_settings()
    if worker_settings.ai_provider == "demo":
        return AIGateway(
            settings,
            state=state,
            call_log=call_log,
            providers=[DemoProvider(), OpenAIProvider(), LocalProvider()],
        )
    fake_tool_inputs = None
    if settings.ai_fake_provider:
        # 壓力測試用假 Provider（#50，只在非 production）：Requirement Agent 的工具輸入用測試範例
        from jb_one_agents.agents.requirement import SUBMIT_TOOL_NAME
        from jb_one_agents.testing import sample_requirements

        fake_tool_inputs = {SUBMIT_TOOL_NAME: sample_requirements()}
    return build_gateway(
        settings, state=state, call_log=call_log, fake_tool_inputs=fake_tool_inputs
    )


@dataclass
class _Overrides:
    settings: WorkerSettings | None = None
    gateway_factory: GatewayFactory | None = None


_overrides = _Overrides()


@contextmanager
def override_runtime(
    *, settings: WorkerSettings | None = None, gateway_factory: GatewayFactory | None = None
) -> Iterator[None]:
    """測試用：在 with 區塊內換掉 worker 設定與 Gateway 的組裝方式。"""
    previous = _Overrides(_overrides.settings, _overrides.gateway_factory)
    _overrides.settings = settings
    _overrides.gateway_factory = gateway_factory
    try:
        yield
    finally:
        _overrides.settings = previous.settings
        _overrides.gateway_factory = previous.gateway_factory


@dataclass
class WorkerResources:
    settings: WorkerSettings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis
    gateway: AIGateway


@asynccontextmanager
async def open_resources() -> AsyncIterator[WorkerResources]:
    settings = _overrides.settings or load_worker_settings()
    engine = create_engine(settings.database_url)
    factory = create_session_factory(engine)
    redis: Redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        gateway = (_overrides.gateway_factory or default_gateway)(factory, redis)
        try:
            yield WorkerResources(settings, engine, factory, redis, gateway)
        finally:
            for name in ("anthropic", "openai", "local"):
                aclose = getattr(gateway.provider(name), "aclose", None)
                if aclose is not None:
                    await aclose()
    finally:
        await redis.aclose()
        await engine.dispose()
