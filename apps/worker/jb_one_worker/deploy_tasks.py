"""部署任務（#82）：把應用版本部署到測試環境。

走預設的 `agents` 佇列（一般 worker 只消費 `agents`，不需要另開 worker）；
api 建好 `queued` 的部署後呼叫 `enqueue_deployment(deployment_id)`。
"""

from __future__ import annotations

import uuid

import structlog

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import celery_app
from jb_one_worker.deploys import run_deployment

RUN_APP_DEPLOYMENT = "jb_one.run_app_deployment"


@celery_app.task(name=RUN_APP_DEPLOYMENT)
def run_app_deployment(deployment_id: str) -> str:
    """執行一次部署；回傳最終狀態（succeeded／failed，或 skipped：部署不是 queued）。"""
    with structlog.contextvars.bound_contextvars(deployment_id=deployment_id):
        return run_sync(run_deployment(uuid.UUID(deployment_id)))


def enqueue_deployment(deployment_id: uuid.UUID) -> None:
    run_app_deployment.apply_async(args=(str(deployment_id),))
