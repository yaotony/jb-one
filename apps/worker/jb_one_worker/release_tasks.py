"""發布與正式環境手動回復的 worker 任務（P5-e2 #77；ADR-0008）。

走預設的 `agents` 佇列（同測試環境部署，`deploy_tasks`）。兩個任務都**只接受 id**，內容由資料庫
決定，不接受任意的應用或版本：

- `jb_one.run_release(release_request_id)`：申請必須是 `approved`，worker 自己再確認核准紀錄與正式
  版本沒變，才呼叫 `production.deploy_production`（見 `production_release.execute_release`）。
- `jb_one.run_production_rollback(deployment_id)`：只執行 api 以使用者 token 建立的
  `triggered_by=user`、queued 的正式回復部署。
"""

from __future__ import annotations

import uuid

import structlog

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import celery_app
from jb_one_worker.production_release import run_production_rollback, run_release

RUN_RELEASE = "jb_one.run_release"
RUN_PRODUCTION_ROLLBACK = "jb_one.run_production_rollback"


@celery_app.task(name=RUN_RELEASE)
def run_release_task(release_request_id: str) -> str:
    """部署一筆已核准的發布申請；回傳申請最後的狀態（deployed／failed／deploying／skipped）。"""
    with structlog.contextvars.bound_contextvars(release_request_id=release_request_id):
        return run_sync(run_release(uuid.UUID(release_request_id)))


def enqueue_release(release_request_id: uuid.UUID) -> None:
    run_release_task.apply_async(args=(str(release_request_id),))


@celery_app.task(name=RUN_PRODUCTION_ROLLBACK)
def run_production_rollback_task(deployment_id: str) -> str:
    """執行一筆手動的正式環境回復；回傳部署結果（succeeded／failed／skipped…）。"""
    with structlog.contextvars.bound_contextvars(deployment_id=deployment_id):
        return run_sync(run_production_rollback(uuid.UUID(deployment_id)))


def enqueue_production_rollback(deployment_id: uuid.UUID) -> None:
    run_production_rollback_task.apply_async(args=(str(deployment_id),))
