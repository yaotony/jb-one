"""sandbox 佇列的「啟動程式碼服務 container」任務（P4-f #54）。只有 sandbox-worker 會執行。

部署步驟（`service_deploy_step.ServicesDeployStep`）呼叫 `enqueue_service_deploy(job)`；
路由在 `celery_app.TASK_ROUTES`。工作內容只有密文（見 `service_deploys`）。
"""

from __future__ import annotations

from typing import Any

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import SANDBOX_QUEUE, celery_app
from jb_one_worker.service_deploys import run_service_deploy

RUN_SERVICE_DEPLOY = "jb_one.run_service_deploy"


@celery_app.task(name=RUN_SERVICE_DEPLOY)
def run_service_deploy_task(job: dict[str, Any]) -> str:
    return run_sync(run_service_deploy(job))


def enqueue_service_deploy(job: dict[str, Any]) -> None:
    run_service_deploy_task.apply_async(args=(job,), queue=SANDBOX_QUEUE)
