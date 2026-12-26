"""sandbox 佇列的「啟動程式碼服務 container」任務（P4-f #54）。只有 sandbox-worker 會執行。

部署步驟（`service_deploy_step.ServicesDeployStep`）呼叫 `enqueue_service_deploy(job)`；部署成功、
測試環境切換之後，部署流程（`deploy_flow`）呼叫 `enqueue_service_cleanup(job)` 移除舊版 container。
路由在 `celery_app.TASK_ROUTES`。工作內容只有密文（見 `service_deploys`）。
"""

from __future__ import annotations

from typing import Any

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import SANDBOX_QUEUE, celery_app
from jb_one_worker.service_deploys import run_service_cleanup, run_service_deploy

RUN_SERVICE_DEPLOY = "jb_one.run_service_deploy"
RUN_SERVICE_CLEANUP = "jb_one.run_service_cleanup"


@celery_app.task(name=RUN_SERVICE_DEPLOY)
def run_service_deploy_task(job: dict[str, Any]) -> str:
    return run_sync(run_service_deploy(job))


def enqueue_service_deploy(job: dict[str, Any]) -> None:
    run_service_deploy_task.apply_async(args=(job,), queue=SANDBOX_QUEUE)


@celery_app.task(name=RUN_SERVICE_CLEANUP)
def run_service_cleanup_task(job: dict[str, Any]) -> list[str]:
    """部署成功、測試環境已切換後，移除同應用舊版的服務 container。"""
    return run_sync(run_service_cleanup(job))


def enqueue_service_cleanup(job: dict[str, Any]) -> None:
    run_service_cleanup_task.apply_async(args=(job,), queue=SANDBOX_QUEUE)
