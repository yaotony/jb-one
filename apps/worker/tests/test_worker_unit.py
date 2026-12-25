"""worker 的純單元測試：Celery 設定、在有／沒有 event loop 時執行 coroutine。"""

from __future__ import annotations

import asyncio
import threading

import pytest

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import TASK_QUEUE, celery_app, create_celery_app
from jb_one_worker.tasks import RUN_AGENT_TASK, run_agent_task


async def _whoami() -> str:
    await asyncio.sleep(0)
    return threading.current_thread().name


async def _boom() -> None:
    raise ValueError("壞掉")


def test_run_sync_without_loop_uses_current_thread() -> None:
    assert run_sync(_whoami()) == threading.current_thread().name


async def test_run_sync_inside_running_loop_uses_worker_thread() -> None:
    assert run_sync(_whoami()) == "jb-one-agent-task"
    with pytest.raises(ValueError, match="壞掉"):
        run_sync(_boom())


def test_celery_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    conf = celery_app.conf
    assert conf.task_default_queue == TASK_QUEUE
    assert conf.task_acks_late is True
    assert conf.worker_prefetch_multiplier == 1
    assert conf.task_serializer == "json"
    assert run_agent_task.name == RUN_AGENT_TASK
    assert RUN_AGENT_TASK in celery_app.tasks

    monkeypatch.setenv("CELERY_TASK_ALWAYS_EAGER", "1")
    monkeypatch.setenv("REDIS_URL", "redis://example.invalid:6379/3")
    eager = create_celery_app()
    assert eager.conf.task_always_eager is True
    assert eager.conf.broker_url == "redis://example.invalid:6379/3"


def test_demo_provider_rejected_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    from jb_one_worker.settings import WorkerSettings

    db = "postgresql+asyncpg://u:p@127.0.0.1:1/db"
    redis = "redis://127.0.0.1:1/0"
    dev = WorkerSettings(
        database_url=db, redis_url=redis, ai_provider="demo", app_env="development"
    )
    assert dev.ai_provider == "demo"
    for env in ("staging", "production"):
        with pytest.raises(ValueError, match="demo"):
            WorkerSettings(database_url=db, redis_url=redis, ai_provider="demo", app_env=env)


def test_default_gateway_uses_demo_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from redis.asyncio import Redis

    from app.core.database import create_engine, create_session_factory
    from jb_one_agents.testing import DemoProvider
    from jb_one_worker.runtime import default_gateway, override_runtime
    from jb_one_worker.settings import WorkerSettings

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    factory = create_session_factory(create_engine("postgresql+asyncpg://u:p@127.0.0.1:1/db"))
    redis = Redis.from_url("redis://127.0.0.1:1/0")
    settings = WorkerSettings(
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db",
        redis_url="redis://127.0.0.1:1/0",
        ai_provider="demo",
    )
    with override_runtime(settings=settings):
        gateway = default_gateway(factory, redis)
    assert isinstance(gateway.provider("anthropic"), DemoProvider)
    with override_runtime(settings=settings.model_copy(update={"ai_provider": "anthropic"})):
        gateway = default_gateway(factory, redis)
    assert not isinstance(gateway.provider("anthropic"), DemoProvider)
