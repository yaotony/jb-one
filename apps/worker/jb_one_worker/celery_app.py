"""Celery 應用。broker 與 result backend 都用 Redis（`REDIS_URL`）。

- `acks_late`＋`prefetch 1`：長任務一次只拿一個，worker 中途死掉時訊息會重新派送
  （runner 只接手 queued 的任務，不會重複執行已在跑的任務）。
- `CELERY_TASK_ALWAYS_EAGER=1`：在呼叫端同步執行（測試用）。
- 佇列：`agents`（Agent 任務，一般 worker）、`sandbox`（程式碼服務建置，
  只有 sandbox-worker 聽；P4-c #51）。
"""

from __future__ import annotations

import os

from celery import Celery

TASK_QUEUE = "agents"
SANDBOX_QUEUE = "sandbox"
TASK_ROUTES = {"jb_one.run_code_service_build": {"queue": SANDBOX_QUEUE}}


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def create_celery_app() -> Celery:
    redis_url = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
    app = Celery(
        "jb_one_worker",
        broker=redis_url,
        backend=redis_url,
        include=["jb_one_worker.tasks", "jb_one_worker.build_tasks"],
    )
    app.conf.update(
        task_default_queue=TASK_QUEUE,
        task_routes=TASK_ROUTES,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        result_expires=24 * 3600,
        broker_connection_retry_on_startup=True,
        task_always_eager=_env_flag("CELERY_TASK_ALWAYS_EAGER"),
        task_eager_propagates=True,
        worker_hijack_root_logger=False,
    )
    return app


celery_app = create_celery_app()
