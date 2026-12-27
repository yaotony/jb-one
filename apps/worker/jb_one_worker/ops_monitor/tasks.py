"""異常紀錄的 Celery 任務（佇列 `ops`，compose 服務 `ops-worker` 消費）。

- `scan_incidents`：beat 定期呼叫，偵測任務卡住、熔斷。
- `sync_alert_rules`：beat 定期呼叫；`PATCH /ops/alert-rules/*` 之後 API 也會用
  `enqueue_sync_alert_rules()` 立刻排一次。
- `purge_api_calls_task`：beat 每小時呼叫，清除過期的應用 API 金鑰呼叫紀錄（P6-d2 #67）。

測試用 `override_ops_monitor(writer=FakeRulesWriter(), prometheus=FakePrometheus(), ...)` 換掉
規則檔寫入與 Prometheus reload（Celery eager 也會用到）。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from app.core.ops_config import OpsConfig, load_ops_config
from app.services.ops_clients import HttpPrometheusClient, PrometheusClient
from jb_one_worker._async import run_sync
from jb_one_worker.backups.schedule import OPS_QUEUE
from jb_one_worker.celery_app import celery_app
from jb_one_worker.ops_monitor.api_calls import purge_api_calls
from jb_one_worker.ops_monitor.monitor import scan_once
from jb_one_worker.ops_monitor.rules_sync import FileRulesWriter, RulesWriter, sync_alert_rules
from jb_one_worker.ops_monitor.schedule import (
    PURGE_API_CALLS,
    SCAN_INCIDENTS,
    SYNC_ALERT_RULES,
)
from jb_one_worker.runtime import open_resources


@dataclass
class _Overrides:
    writer: RulesWriter | None = None
    prometheus: PrometheusClient | None = None
    config: OpsConfig | None = None


_overrides = _Overrides()


@contextmanager
def override_ops_monitor(
    *,
    writer: RulesWriter | None = None,
    prometheus: PrometheusClient | None = None,
    config: OpsConfig | None = None,
) -> Iterator[None]:
    previous = _Overrides(_overrides.writer, _overrides.prometheus, _overrides.config)
    _overrides.writer, _overrides.prometheus, _overrides.config = writer, prometheus, config
    try:
        yield
    finally:
        _overrides.writer = previous.writer
        _overrides.prometheus = previous.prometheus
        _overrides.config = previous.config


async def _scan() -> int:
    async with open_resources() as resources:
        result = await scan_once(resources)
    return result.stuck + result.circuits


async def _sync() -> str:
    config = _overrides.config or load_ops_config()
    prometheus = _overrides.prometheus or HttpPrometheusClient(
        config.ops_prometheus_url, timeout=config.ops_query_timeout_seconds
    )
    async with open_resources() as resources:
        result = await sync_alert_rules(
            resources.session_factory,
            writer=_overrides.writer or FileRulesWriter(),
            prometheus=prometheus,
            path=config.ops_rules_file,
        )
    return result.status


@celery_app.task(name=SCAN_INCIDENTS)
def scan_incidents() -> int:
    """回傳這次寫入的異常事件數（建立或合併）。"""
    return run_sync(_scan())


@celery_app.task(name=SYNC_ALERT_RULES)
def sync_alert_rules_task() -> str:
    """回傳 reloaded／unchanged／reload_failed／write_failed。"""
    return run_sync(_sync())


async def _purge_api_calls() -> int:
    config = _overrides.config or load_ops_config()
    async with open_resources() as resources:
        return await purge_api_calls(resources, config)


@celery_app.task(name=PURGE_API_CALLS)
def purge_api_calls_task() -> int:
    """回傳刪除的呼叫紀錄筆數（P6-d2 #67）。"""
    return run_sync(_purge_api_calls())


def enqueue_sync_alert_rules() -> None:
    sync_alert_rules_task.apply_async(queue=OPS_QUEUE)
