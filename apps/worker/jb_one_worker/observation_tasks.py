"""觀察期與應用健康檢查的 Celery 任務（P7-h #60）。

ops-worker 的 beat 每 `PROD_OBSERVATION_INTERVAL_SECONDS` 排一次 `jb_one.observe_production` 到
`agents` 佇列（見 `ops_monitor.schedule`），由一般 worker 執行：它有呼叫 runtime 內部介面與執行
正式回復需要的設定（`RUNTIME_INTERNAL_*`、`SECRETS_ENCRYPTION_KEY`、`SERVICE_SIGNING_SECRET`），
ops-worker 刻意沒有。內容見 `jb_one_worker.observation`。
"""

from __future__ import annotations

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import celery_app
from jb_one_worker.deploy_runtime import open_deploy_resources
from jb_one_worker.observation import observe_once

OBSERVE_PRODUCTION = "jb_one.observe_production"


async def _observe() -> str:
    async with open_deploy_resources() as resources:
        report = await observe_once(resources)
    if report.skipped:
        return "skipped"
    return f"apps={report.apps} observed={report.observed} incidents={report.incidents}"


@celery_app.task(name=OBSERVE_PRODUCTION)
def observe_production() -> str:
    """回傳這一輪的摘要（或 skipped：上一輪還沒結束）。"""
    return run_sync(_observe())
