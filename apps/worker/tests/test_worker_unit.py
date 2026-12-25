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
