"""worker 的可觀測性（#45）：Celery 指標、日誌上下文（request_id）、指標 server 的權限。

不需要外部服務：用 eager（`apply()`／`task_always_eager`）在本程序執行測試任務。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
import structlog
from prometheus_client import REGISTRY

from app.core.config import DEFAULT_METRICS_ALLOWED_CIDRS, MetricsSettings
from app.core.logging import configure_logging, get_logger
from app.core.metrics import MetricsAccess
from jb_one_worker import observability
from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import celery_app
from jb_one_worker.observability import (
    PUBLISHED_AT_HEADER,
    REQUEST_ID_HEADER,
    WorkerMetricsSettings,
    metrics_wsgi_app,
)

TOKEN = "worker-metrics-token-0123456789"  # noqa: S105 - 測試用假值


@celery_app.task(name="jb_one.test.observability_ok")
def ok_task(value: int) -> int:
    return value * 2


@celery_app.task(name="jb_one.test.observability_boom")
def boom_task() -> None:
    raise ValueError("壞掉")


@celery_app.task(name="jb_one.test.observability_context")
def context_task() -> dict[str, Any]:
    return dict(structlog.contextvars.get_contextvars())


def value(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


@pytest.fixture
def eager() -> Iterator[None]:
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        yield
    finally:
        celery_app.conf.task_always_eager = previous


def test_celery_metrics_increment_after_eager_task(eager: None) -> None:
    name = ok_task.name
    succeeded = value("jb_one_celery_tasks_total", task=name, state="succeeded")
    durations = value("jb_one_celery_task_duration_seconds_count", task=name)

    assert ok_task.delay(21).get() == 42
    assert ok_task.apply(args=(1,)).get() == 2

    assert value("jb_one_celery_tasks_total", task=name, state="succeeded") == succeeded + 2
    assert value("jb_one_celery_task_duration_seconds_count", task=name) == durations + 2
    # 執行完畢後不再算「執行中」
    assert value("jb_one_celery_tasks_active", task=name) == 0


def test_failed_eager_task_is_counted_as_failed(eager: None) -> None:
    name = boom_task.name
    failed = value("jb_one_celery_tasks_total", task=name, state="failed")
    with pytest.raises(ValueError, match="壞掉"):
        boom_task.delay()
    assert value("jb_one_celery_tasks_total", task=name, state="failed") == failed + 1
    assert value("jb_one_celery_tasks_active", task=name) == 0


def test_wait_time_is_observed_from_published_header() -> None:
    name = ok_task.name
    before = value("jb_one_celery_task_wait_seconds_count", task=name)
    ok_task.apply(args=(1,), headers={PUBLISHED_AT_HEADER: "0"})
    assert value("jb_one_celery_task_wait_seconds_count", task=name) == before + 1


def test_request_id_from_header_is_bound_during_task_only() -> None:
    result = context_task.apply(headers={REQUEST_ID_HEADER: "req-from-api"}).get()
    assert result["request_id"] == "req-from-api"
    assert result["task_name"] == context_task.name
    assert result["celery_task_id"]
    # 任務結束後還原呼叫端的上下文
    assert "request_id" not in structlog.contextvars.get_contextvars()


def test_eager_task_keeps_callers_request_id(eager: None) -> None:
    with structlog.contextvars.bound_contextvars(request_id="req-eager"):
        result = context_task.delay().get()
        assert structlog.contextvars.get_contextvars()["request_id"] == "req-eager"
    assert result["request_id"] == "req-eager"
    assert "celery_task_id" not in structlog.contextvars.get_contextvars()


def test_publish_stamps_request_id_and_time() -> None:
    headers: dict[str, Any] = {}
    with structlog.contextvars.bound_contextvars(request_id="req-publish"):
        observability._stamp_headers(headers=headers)
    assert headers[REQUEST_ID_HEADER] == "req-publish"
    assert isinstance(headers[PUBLISHED_AT_HEADER], float)

    untouched: dict[str, Any] = {}
    observability._stamp_headers(headers=untouched)
    assert REQUEST_ID_HEADER not in untouched


async def _log_inside_worker_thread() -> None:
    await asyncio.sleep(0)
    get_logger("jb_one_worker.test").info("inside_task")


async def test_run_sync_thread_keeps_log_context_as_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eager 模式在新執行緒跑 coroutine：日誌仍帶 request_id、task_id、agent_code（JSON）。"""
    stream = io.StringIO()
    monkeypatch.setattr("sys.stdout", stream)
    configure_logging("INFO")
    try:
        with structlog.contextvars.bound_contextvars(
            request_id="req-1", task_id="task-1", agent_code="A01"
        ):
            run_sync(_log_inside_worker_thread())
    finally:
        logging.getLogger().handlers = []
    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    entry = next(line for line in lines if line["event"] == "inside_task")
    assert entry["request_id"] == "req-1"
    assert entry["task_id"] == "task-1"
    assert entry["agent_code"] == "A01"
    assert entry["level"] == "info"


# ---- 指標 server ----


def _call(app: Any, path: str = "/metrics", **environ: str) -> tuple[str, bytes]:
    captured: dict[str, Any] = {}

    def start_response(status: str, headers: list[tuple[str, str]]) -> None:
        captured["status"] = status
        captured["headers"] = dict(headers)

    body = b"".join(app({"PATH_INFO": path, "REQUEST_METHOD": "GET", **environ}, start_response))
    return str(captured["status"]), body


def test_worker_metrics_server_requires_token_and_allowed_source() -> None:
    settings = WorkerMetricsSettings(metrics_token=TOKEN)
    app = metrics_wsgi_app(MetricsAccess.from_settings(settings))

    status, body = _call(app, REMOTE_ADDR="172.18.0.5", HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
    assert status == "200 OK"
    assert b"jb_one_celery_tasks_total" in body

    for environ in (
        {"REMOTE_ADDR": "172.18.0.5"},
        {"REMOTE_ADDR": "172.18.0.5", "HTTP_AUTHORIZATION": "Bearer nope-nope-nope-nope"},
        {"REMOTE_ADDR": "8.8.8.8", "HTTP_AUTHORIZATION": f"Bearer {TOKEN}"},
    ):
        status, body = _call(app, **environ)
        assert status == "403 Forbidden"
        assert json.loads(body)["error"]["code"] == "FORBIDDEN"

    status, _ = _call(app, path="/other", REMOTE_ADDR="127.0.0.1")
    assert status == "404 Not Found"


def test_worker_metrics_server_starts_and_stops_without_failing() -> None:
    server = observability.start_metrics_server(
        WorkerMetricsSettings(worker_metrics_port=0, metrics_token=TOKEN)
    )
    assert server is None  # port 0＝不開

    started = observability.start_metrics_server(
        WorkerMetricsSettings(
            worker_metrics_port=_free_port(), worker_metrics_host="127.0.0.1", metrics_token=TOKEN
        )
    )
    assert started is not None
    started.shutdown()
    started.server_close()


def test_metrics_access_defaults() -> None:
    settings = MetricsSettings()
    assert settings.metrics_allowed_cidrs == DEFAULT_METRICS_ALLOWED_CIDRS
    access = MetricsAccess.from_settings(settings)
    assert not access.enabled
    assert not access.allows("127.0.0.1", f"Bearer {TOKEN}")
    with_token = MetricsAccess.from_settings(MetricsSettings(metrics_token=TOKEN))
    assert with_token.allows("::ffff:10.1.2.3", f"bearer {TOKEN}")
    assert with_token.allows("::1", f"Bearer {TOKEN}")
    assert not with_token.allows("not-an-ip", f"Bearer {TOKEN}")
    assert not with_token.allows(None, f"Bearer {TOKEN}")


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
