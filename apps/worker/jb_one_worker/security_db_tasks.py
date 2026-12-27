"""弱點資料庫更新的 Celery 任務（佇列 `ops`，compose 服務 `ops-worker` 消費；P5-c #74）。

邏輯在 `security_db.py`；這裡只註冊任務，讓 `create_celery_app` 匯入時不會循環 import。
"""

from __future__ import annotations

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import celery_app
from jb_one_worker.security_db import SECURITY_DB_REFRESH, refresh


@celery_app.task(name=SECURITY_DB_REFRESH)
def security_db_refresh() -> str:
    """beat 定期呼叫：需要時下載 Trivy DB。回傳 refreshed／fresh／failed／disabled。"""
    return run_sync(refresh()).status
