"""Maintenance Agent 的 Celery 任務（佇列 `agents`，與 AI 生成任務共用 worker 與同時執行上限）。

- `jb_one.maintenance.run_diagnosis`：執行一個診斷任務（`enqueue_diagnosis(task_id)`）。
- 自動排診斷不另設 beat：ops-worker 的 `scan_incidents`（每 `OPS_MONITOR_INTERVAL_SECONDS` 秒）
  會補排符合條件的新異常、重新排入卡在 queued 的診斷任務；Alertmanager webhook 建立異常後
  api 也會立刻排一次。
"""

from __future__ import annotations

import uuid

import structlog

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import TASK_QUEUE, celery_app
from jb_one_worker.maintenance.runner import run_diagnosis

RUN_DIAGNOSIS = "jb_one.maintenance.run_diagnosis"


@celery_app.task(name=RUN_DIAGNOSIS)
def run_diagnosis_task(task_id: str) -> str:
    """回傳 succeeded／failed／cancelled，或 skipped／queued（沒有執行名額）。"""
    with structlog.contextvars.bound_contextvars(task_id=task_id):
        return run_sync(run_diagnosis(uuid.UUID(task_id)))


def enqueue_diagnosis(task_id: uuid.UUID) -> None:
    run_diagnosis_task.apply_async(args=(str(task_id),), queue=TASK_QUEUE)
