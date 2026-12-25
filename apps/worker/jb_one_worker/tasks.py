"""Celery 任務入口。api 建完任務樹後呼叫 `enqueue_agent_task(task_id)`（內部是 `delay()`）。"""

from __future__ import annotations

import uuid

import structlog

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import celery_app
from jb_one_worker.runner import run_task

RUN_AGENT_TASK = "jb_one.run_agent_task"


@celery_app.task(name=RUN_AGENT_TASK)
def run_agent_task(task_id: str) -> str:
    """執行父任務；回傳最終狀態（succeeded／failed…，或 skipped：任務不是 queued）。"""
    # 這個任務期間的每行日誌都帶 task_id（Agent 任務），見 observability
    with structlog.contextvars.bound_contextvars(task_id=task_id):
        return run_sync(run_task(uuid.UUID(task_id)))


def enqueue_agent_task(task_id: uuid.UUID) -> None:
    run_agent_task.delay(str(task_id))
