"""worker 每次執行任務時建立的資源：資料庫 engine、Redis client、AI Gateway。

每個任務在自己的 event loop 裡建立並關閉這些資源（Celery 任務是同步函式，見 `_async.run_sync`）。
測試用 `override_runtime(settings=…, gateway_factory=…, git_factory=…)` 換掉設定、Gateway
（注入 FakeProvider）與程式碼階段的 Gitea client（注入 FakeGitClient，#53）。

程式碼階段（#53）另外需要：
- `git_factory(agent_token)`：只限單一應用 repo 的 Gitea client（Agent token，不用管理 token）；
- `enqueue_build(build_id)`：把建置交給 sandbox 佇列（sandbox-worker 執行；
  Celery eager 時同步跑完）。

測試環境部署階段（P4-f #54）另外需要 `admin_git_factory()`：用平台的 Gitea 管理 token
（`GITEA_ADMIN_TOKEN`）建 client，只用來合併 PR；讀程式碼仍用 Agent token。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass

from jb_one_git import GitClient, GiteaClient, GiteaSettings
from pydantic import SecretStr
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
GitFactory = Callable[[str], GitClient]
EnqueueBuild = Callable[[uuid.UUID], None]


class CodeStageConfigurationError(RuntimeError):
    """程式碼階段缺設定（GITEA_URL、SECRETS_ENCRYPTION_KEY）。"""


def default_git_factory(settings: WorkerSettings) -> GitFactory:
    """用應用 repo 的 Agent token 建 Gitea client。

    欄位名稱沿用 gitea_admin_token，值是 Agent token。
    """

    def make(agent_token: str) -> GitClient:
        if settings.gitea_url is None:
            raise CodeStageConfigurationError("worker 尚未設定 GITEA_URL，無法讀寫應用 repo")
        return GiteaClient(
            GiteaSettings(
                gitea_url=settings.gitea_url,
                gitea_admin_token=SecretStr(agent_token),
                gitea_timeout_seconds=settings.gitea_timeout_seconds,
            )
        )

    return make


AdminGitFactory = Callable[[], GitClient]


def default_admin_git_factory(settings: WorkerSettings) -> AdminGitFactory:
    """用平台的管理 token 建 Gitea client（只給合併閘門合併 PR）。"""

    def make() -> GitClient:
        if settings.gitea_url is None or settings.gitea_admin_token is None:
            raise CodeStageConfigurationError(
                "worker 尚未設定 GITEA_URL 或 GITEA_ADMIN_TOKEN，無法合併 PR"
            )
        return GiteaClient(
            GiteaSettings(
                gitea_url=settings.gitea_url,
                gitea_admin_token=settings.gitea_admin_token,
                gitea_timeout_seconds=settings.gitea_timeout_seconds,
            )
        )

    return make


def default_enqueue_build(build_id: uuid.UUID) -> None:
    from jb_one_worker.build_tasks import enqueue_build

    enqueue_build(build_id)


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
    git_factory: GitFactory | None = None
    enqueue_build: EnqueueBuild | None = None
    admin_git_factory: AdminGitFactory | None = None


_overrides = _Overrides()


@contextmanager
def override_runtime(
    *,
    settings: WorkerSettings | None = None,
    gateway_factory: GatewayFactory | None = None,
    git_factory: GitFactory | None = None,
    enqueue_build: EnqueueBuild | None = None,
    admin_git_factory: AdminGitFactory | None = None,
) -> Iterator[None]:
    """測試用：在 with 區塊內換掉 worker 設定、Gateway、Gitea client（含管理 client）與建置派送。"""
    previous = _Overrides(
        _overrides.settings,
        _overrides.gateway_factory,
        _overrides.git_factory,
        _overrides.enqueue_build,
        _overrides.admin_git_factory,
    )
    _overrides.settings = settings
    _overrides.gateway_factory = gateway_factory
    _overrides.git_factory = git_factory
    _overrides.enqueue_build = enqueue_build
    _overrides.admin_git_factory = admin_git_factory
    try:
        yield
    finally:
        _overrides.settings = previous.settings
        _overrides.gateway_factory = previous.gateway_factory
        _overrides.git_factory = previous.git_factory
        _overrides.enqueue_build = previous.enqueue_build
        _overrides.admin_git_factory = previous.admin_git_factory


@dataclass
class WorkerResources:
    settings: WorkerSettings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis
    gateway: AIGateway
    git_factory: GitFactory | None = None
    enqueue_build: EnqueueBuild = default_enqueue_build
    admin_git_factory: AdminGitFactory | None = None


@asynccontextmanager
async def open_resources() -> AsyncIterator[WorkerResources]:
    settings = _overrides.settings or load_worker_settings()
    engine = create_engine(settings.database_url)
    factory = create_session_factory(engine)
    redis: Redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        gateway = (_overrides.gateway_factory or default_gateway)(factory, redis)
        try:
            yield WorkerResources(
                settings,
                engine,
                factory,
                redis,
                gateway,
                git_factory=_overrides.git_factory or default_git_factory(settings),
                enqueue_build=_overrides.enqueue_build or default_enqueue_build,
                admin_git_factory=(
                    _overrides.admin_git_factory or default_admin_git_factory(settings)
                ),
            )
        finally:
            for name in ("anthropic", "openai", "local"):
                aclose = getattr(gateway.provider(name), "aclose", None)
                if aclose is not None:
                    await aclose()
    finally:
        await redis.aclose()
        await engine.dispose()
