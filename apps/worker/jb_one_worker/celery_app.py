"""Celery 應用。broker 與 result backend 都用 Redis（`REDIS_URL`）。

- `acks_late`＋`prefetch 1`：長任務一次只拿一個，worker 中途死掉時訊息會重新派送
  （runner 只接手 queued 的任務，不會重複執行已在跑的任務）。
- `CELERY_TASK_ALWAYS_EAGER=1`：在呼叫端同步執行（測試用）。
- 佇列：`agents`（Agent 任務、應用部署 #82、QA 執行 P5-b1 #75、觀察期與應用健康檢查 P7-h #60，
  一般 worker；沒指定佇列的任務走預設的 `agents`）、
  `sandbox`（程式碼服務建置，只有 sandbox-worker 聽；P4-c #51；P4-f #54 的「啟動服務 container」
  也在這裡）、
  `ops`（備份、異常偵測、維運報告、弱點資料庫更新 P5-c #74，ops-worker 聽）。
- 匯入時連上 `observability` 的 signal：JSON 日誌、request_id 傳遞、Celery 指標、
  指標 server（#45）。
"""

from __future__ import annotations

import os

from celery import Celery

from jb_one_worker import observability  # noqa: F401 - 匯入即註冊 Celery signal

TASK_QUEUE = "agents"
SANDBOX_QUEUE = "sandbox"
TASK_ROUTES = {
    "jb_one.run_code_service_build": {"queue": SANDBOX_QUEUE},
    # 啟動程式碼服務的測試環境 container（P4-f #54）：要 Docker socket，只能在 sandbox-worker
    "jb_one.run_service_deploy": {"queue": SANDBOX_QUEUE},
    "jb_one.run_service_cleanup": {"queue": SANDBOX_QUEUE},
    # 重啟服務 container（白名單動作）與觀察期的服務健康探測（P7-h #60）
    "jb_one.run_service_restart": {"queue": SANDBOX_QUEUE},
    "jb_one.run_service_probe": {"queue": SANDBOX_QUEUE},
}


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def create_celery_app() -> Celery:
    # 備份（#46）、異常紀錄（#48）與維運報告（#59）：路由到 `ops` 佇列與 beat 排程，設定見
    # backups/schedule.py、ops_monitor/schedule.py、ops_reports/schedule.py
    # （各邊的 task_routes 與 beat_schedule 合併）
    from app.core.backup_config import load_backup_config
    from app.core.ops_config import load_ops_config
    from jb_one_worker.backups.schedule import backup_celery_settings
    from jb_one_worker.ops_monitor.schedule import ops_monitor_celery_settings
    from jb_one_worker.ops_reports.schedule import ops_reports_celery_settings
    from jb_one_worker.security_db import load_security_db_settings, security_db_celery_settings

    redis_url = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
    app = Celery(
        "jb_one_worker",
        broker=redis_url,
        backend=redis_url,
        include=[
            "jb_one_worker.tasks",
            "jb_one_worker.build_tasks",
            "jb_one_worker.deploy_tasks",
            "jb_one_worker.release_tasks",
            "jb_one_worker.observation_tasks",
            "jb_one_worker.qa_tasks",
            "jb_one_worker.service_deploy_tasks",
            "jb_one_worker.backups.tasks",
            "jb_one_worker.ops_monitor.tasks",
            "jb_one_worker.maintenance.tasks",
            "jb_one_worker.ops_reports.tasks",
            "jb_one_worker.security_db_tasks",
        ],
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
    backups = backup_celery_settings(load_backup_config())
    ops_config = load_ops_config()
    monitor = ops_monitor_celery_settings(ops_config)
    reports = ops_reports_celery_settings(ops_config)
    security_db = security_db_celery_settings(load_security_db_settings())
    app.conf.update(backups)
    app.conf.update(
        # 保留 TASK_ROUTES（建置任務固定送 sandbox 佇列，P4-c #51），再合併維運各邊的路由
        task_routes={
            **TASK_ROUTES,
            **backups["task_routes"],
            **monitor["task_routes"],
            **reports["task_routes"],
            **security_db["task_routes"],
        },
        beat_schedule={
            **backups["beat_schedule"],
            **monitor["beat_schedule"],
            **reports["beat_schedule"],
            **security_db["beat_schedule"],
        },
    )
    return app


celery_app = create_celery_app()
