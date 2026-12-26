"""sandbox 佇列的 Celery 任務（P4-c #51）。只有 sandbox-worker（`--queues=sandbox`）會執行。

api 建好 `queued` 的建置後呼叫 `enqueue_build(build_id)`；路由設定在 `celery_app.TASK_ROUTES`，
一般 worker（`--queues=agents`）不會拿到這個任務。
"""

from __future__ import annotations

import uuid

from jb_one_worker._async import run_sync
from jb_one_worker.builds import run_build
from jb_one_worker.celery_app import SANDBOX_QUEUE, celery_app

RUN_CODE_SERVICE_BUILD = "jb_one.run_code_service_build"


@celery_app.task(name=RUN_CODE_SERVICE_BUILD)
def run_code_service_build(build_id: str) -> str:
    """執行一次建置；回傳最終狀態（passed／failed，或 queued：沒有名額、skipped：不是 queued）。"""
    return run_sync(run_build(uuid.UUID(build_id)))


def enqueue_build(build_id: uuid.UUID) -> None:
    run_code_service_build.apply_async(args=(str(build_id),), queue=SANDBOX_QUEUE)
