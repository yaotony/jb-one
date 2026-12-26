"""worker 的可觀測性（#45）：JSON 日誌、日誌上下文、Celery 指標與指標 server。

**日誌**：worker 啟動時（Celery `setup_logging`）套用與 api 相同的 JSON 格式
（`app.core.logging.configure_logging`），每行都帶 structlog contextvars：

- `request_id`：api 發佈任務時寫進訊息 header（`before_task_publish`），worker 取出後綁定，
  所以從一個 Request ID 可以在 Loki 追到 worker 的日誌。eager 模式（測試）直接沿用呼叫端的上下文。
- `celery_task_id`、`task_name`：Celery 任務本身。
- `task_id`（Agent 任務）、`agent_code`：由 `tasks.run_agent_task` 與 `runner` 綁定。

**指標**：`jb_one_celery_*`（任務數、耗時、佇列等待時間、執行中數量）。worker 是 prefork，
子程序把值寫到 `PROMETHEUS_MULTIPROC_DIR`（compose 設成 tmpfs 底下的目錄），主程序在
`WORKER_METRICS_PORT`（預設 9808，0＝關閉）開 HTTP server 彙總輸出；存取規則與 api 的
`/metrics` 相同（`METRICS_ALLOWED_CIDRS`＋`METRICS_TOKEN`）。佇列長度由 api 讀 Redis 匯出
（worker 停掉時佇列仍看得到）。

指標 server 起不來（port 被占用、設定錯誤）只記警告，不影響 worker 執行任務；
也不會連 Prometheus 或 Loki。
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from contextvars import Token
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import structlog
from celery import Task
from celery.signals import (
    before_task_publish,
    setup_logging,
    task_postrun,
    task_prerun,
    worker_init,
    worker_process_shutdown,
    worker_ready,
    worker_shutdown,
)
from prometheus_client import Counter, Gauge, Histogram, multiprocess
from pydantic import Field, ValidationError

from app.core.config import ConfigurationError, MetricsSettings
from app.core.logging import configure_logging, get_logger
from app.core.metrics import CONTENT_TYPE_LATEST, MULTIPROC_ENV, MetricsAccess, render_latest

logger = get_logger(__name__)

REQUEST_ID_HEADER = "jb_one_request_id"
PUBLISHED_AT_HEADER = "jb_one_published_at"

TASKS = Counter(
    "jb_one_celery_tasks_total",
    "Celery 任務完成數（state：succeeded／failed／retried…）",
    ["task", "state"],
)
TASK_DURATION = Histogram(
    "jb_one_celery_task_duration_seconds",
    "Celery 任務執行耗時（秒）",
    ["task"],
    buckets=(0.1, 0.5, 1, 5, 10, 30, 60, 120, 300, 600, 1800, 3600),
)
TASK_WAIT = Histogram(
    "jb_one_celery_task_wait_seconds",
    "Celery 任務從發佈到 worker 開始執行的等待時間（秒）",
    ["task"],
    buckets=(0.05, 0.1, 0.5, 1, 5, 10, 30, 60, 300, 900, 3600),
)
TASKS_ACTIVE = Gauge(
    "jb_one_celery_tasks_active",
    "正在執行中的 Celery 任務數",
    ["task"],
    multiprocess_mode="livesum",
)

_STATES = {"SUCCESS": "succeeded", "FAILURE": "failed", "RETRY": "retried"}


class WorkerMetricsSettings(MetricsSettings):
    worker_metrics_port: int = Field(
        default=9808, ge=0, le=65535, description="worker 指標 server 的 port；0＝不開"
    )
    worker_metrics_host: str = Field(
        default="0.0.0.0",  # noqa: S104 - compose 內部網路由 Prometheus 抓取；另有來源與 token 檢查
        description="worker 指標 server 綁定的位址",
    )


def load_worker_metrics_settings() -> WorkerMetricsSettings:
    try:
        return WorkerMetricsSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise ConfigurationError("worker 指標設定格式錯誤：" + ", ".join(names)) from None


# ---- 日誌 ----


@setup_logging.connect
def _configure_worker_logging(**_: Any) -> None:
    """接手 Celery 的日誌設定：與 api 同一種 JSON 格式（Celery 自己的日誌也一起轉成 JSON）。"""
    configure_logging(os.environ.get("LOG_LEVEL", "INFO").upper())


# ---- 發佈端（api 程序）----


@before_task_publish.connect
def _stamp_headers(headers: dict[str, Any] | None = None, **_: Any) -> None:
    """把目前的 request_id 與發佈時間寫進訊息 header（只在真的送到 broker 時觸發）。"""
    if headers is None:
        return
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    if request_id and REQUEST_ID_HEADER not in headers:
        headers[REQUEST_ID_HEADER] = str(request_id)
    headers.setdefault(PUBLISHED_AT_HEADER, time.time())


# ---- 執行端（worker 子程序；eager 模式在呼叫端執行）----


class _Running:
    __slots__ = ("started", "tokens")

    def __init__(self, started: float, tokens: Mapping[str, Token[Any]]) -> None:
        self.started = started
        self.tokens = tokens


_running: dict[str, _Running] = {}
_running_lock = threading.Lock()


def _header(task: Task[Any, Any], name: str) -> Any:
    request = task.request
    value = getattr(request, name, None)
    if value is None:
        value = (getattr(request, "headers", None) or {}).get(name)
    return value


def _task_label(task: Task[Any, Any] | None) -> str:
    return getattr(task, "name", None) or "unknown"


@task_prerun.connect
def _on_task_start(
    task_id: str | None = None, task: Task[Any, Any] | None = None, **_: Any
) -> None:
    if task is None or task_id is None:
        return
    name = _task_label(task)
    published_at = _header(task, PUBLISHED_AT_HEADER)
    if published_at is not None:
        with contextlib.suppress(TypeError, ValueError):
            TASK_WAIT.labels(name).observe(max(time.time() - float(published_at), 0.0))
    TASKS_ACTIVE.labels(name).inc()
    context: dict[str, Any] = {"celery_task_id": task_id, "task_name": name}
    request_id = _header(task, REQUEST_ID_HEADER)
    if request_id:
        context["request_id"] = str(request_id)
    tokens = structlog.contextvars.bind_contextvars(**context)
    with _running_lock:
        _running[task_id] = _Running(time.perf_counter(), tokens)


@task_postrun.connect
def _on_task_end(
    task_id: str | None = None,
    task: Task[Any, Any] | None = None,
    state: str | None = None,
    **_: Any,
) -> None:
    if task is None or task_id is None:
        return
    name = _task_label(task)
    with _running_lock:
        running = _running.pop(task_id, None)
    # eager 模式下例外直接往上丟，postrun 收到的 state 是 None：視為失敗
    TASKS.labels(name, _STATES.get(state or "FAILURE", (state or "failed").lower())).inc()
    if running is None:
        return
    TASKS_ACTIVE.labels(name).dec()
    TASK_DURATION.labels(name).observe(time.perf_counter() - running.started)
    structlog.contextvars.reset_contextvars(**running.tokens)


# ---- 指標 server（worker 主程序）----

StartResponse = Callable[..., Any]
WsgiApp = Callable[[dict[str, Any], StartResponse], Iterable[bytes]]


def metrics_wsgi_app(access: MetricsAccess, render: Callable[[], bytes] = render_latest) -> WsgiApp:
    """`GET /metrics`：與 api 相同的存取規則；拒絕時回統一錯誤格式的 403。"""

    def app(environ: dict[str, Any], start_response: StartResponse) -> Iterable[bytes]:
        if environ.get("PATH_INFO", "") not in ("/metrics", "/metrics/"):
            return _json(start_response, "404 Not Found", "NOT_FOUND", "找不到這個路徑")
        if not access.allows(environ.get("REMOTE_ADDR"), environ.get("HTTP_AUTHORIZATION")):
            return _json(start_response, "403 Forbidden", "FORBIDDEN", "沒有權限讀取監控指標")
        body = render()
        start_response(
            "200 OK", [("Content-Type", CONTENT_TYPE_LATEST), ("Content-Length", str(len(body)))]
        )
        return [body]

    return app


def _json(start_response: StartResponse, status: str, code: str, message: str) -> list[bytes]:
    payload = {"success": False, "error": {"code": code, "message": message, "details": []}}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    start_response(
        status,
        [("Content-Type", "application/json"), ("Content-Length", str(len(body)))],
    )
    return [body]


class _ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        """不寫 stderr 存取紀錄（Prometheus 每 15 秒抓一次）。"""


_server: WSGIServer | None = None


def start_metrics_server(settings: WorkerMetricsSettings) -> WSGIServer | None:
    """在背景執行緒開指標 server；失敗只記警告。"""
    if settings.worker_metrics_port == 0:
        logger.info("worker_metrics_disabled", reason="WORKER_METRICS_PORT=0")
        return None
    access = MetricsAccess.from_settings(settings)
    if not access.enabled:
        logger.info("worker_metrics_token_missing", reason="METRICS_TOKEN 未設定，指標一律 403")
    try:
        server = make_server(
            settings.worker_metrics_host,
            settings.worker_metrics_port,
            metrics_wsgi_app(access),
            server_class=_ThreadingWSGIServer,
            handler_class=_QuietHandler,
        )
    except OSError as exc:
        logger.warning(
            "worker_metrics_server_failed", port=settings.worker_metrics_port, error=str(exc)
        )
        return None
    thread = threading.Thread(target=server.serve_forever, name="jb-one-metrics", daemon=True)
    thread.start()
    logger.info("worker_metrics_server_started", port=settings.worker_metrics_port)
    return server


def _multiproc_dir() -> Path | None:
    value = os.environ.get(MULTIPROC_ENV)
    return Path(value) if value else None


def ensure_multiproc_dir() -> None:
    """匯入時只建立目錄（不清空）：healthcheck 的 `celery inspect` 也會匯入這個模組。"""
    directory = _multiproc_dir()
    if directory is not None:
        directory.mkdir(parents=True, exist_ok=True)


@worker_init.connect
def _reset_multiproc_dir(**_: Any) -> None:
    """worker 主程序啟動、子程序 fork 之前清掉上次留下的檔案。"""
    directory = _multiproc_dir()
    if directory is None:
        return
    directory.mkdir(parents=True, exist_ok=True)
    for path in directory.glob("*.db"):
        path.unlink(missing_ok=True)


@worker_ready.connect
def _start_server(**_: Any) -> None:
    global _server
    try:
        settings = load_worker_metrics_settings()
    except ConfigurationError as exc:
        logger.warning("worker_metrics_settings_invalid", error=str(exc))
        return
    _server = start_metrics_server(settings)


@worker_process_shutdown.connect
def _mark_child_dead(pid: int | None = None, **_: Any) -> None:
    if _multiproc_dir() is not None:
        multiprocess.mark_process_dead(pid or os.getpid())  # type: ignore[no-untyped-call]


@worker_shutdown.connect
def _stop_server(**_: Any) -> None:
    global _server
    if _server is not None:
        _server.shutdown()
        _server.server_close()
        _server = None


ensure_multiproc_dir()
