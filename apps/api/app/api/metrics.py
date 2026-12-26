"""`GET /metrics`：Prometheus 指標（#45）。

- 不出現在 OpenAPI（`include_in_schema=False`），也不在 `/api/v1` 底下。
- 來源 IP 不在 `METRICS_ALLOWED_CIDRS`、沒帶或帶錯 `Authorization: Bearer <METRICS_TOKEN>`、
  或根本沒設定 `METRICS_TOKEN` 時一律 403（統一錯誤格式）。
- 輸出前讀 Redis 更新兩個跨程序的狀態：Celery 佇列長度、AI Gateway 熔斷是否開路。
  Redis 讀不到時照樣回 200（值停在上一次），並遞增 `jb_one_metrics_refresh_errors_total`。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response

from app.core.logging import get_logger
from app.core.metrics import (
    AI_CIRCUIT_OPEN,
    CELERY_QUEUE_LENGTH,
    CONTENT_TYPE_LATEST,
    SCRAPE_ERRORS,
    MetricsAccess,
    render_latest,
)
from app.core.responses import error_response
from app.schemas.common import ErrorCode
from jb_one_llm import AIGateway
from jb_one_worker.celery_app import TASK_QUEUE

router = APIRouter(include_in_schema=False)
logger = get_logger(__name__)

# kombu 的 Redis transport：沒有 priority 的訊息放在佇列同名 list，其餘依 priority step 分 key。
_KOMBU_PRIORITY_SEPARATOR = "\x06\x16"
_KOMBU_PRIORITY_STEPS = (3, 6, 9)
_REFRESH_TIMEOUT_SECONDS = 1.0


def queue_keys(queue: str) -> list[str]:
    return [queue, *(f"{queue}{_KOMBU_PRIORITY_SEPARATOR}{step}" for step in _KOMBU_PRIORITY_STEPS)]


async def _refresh_queue_length(app: FastAPI) -> None:
    client = app.state.redis.client
    total = 0
    for key in queue_keys(TASK_QUEUE):
        total += int(await client.llen(key))
    CELERY_QUEUE_LENGTH.labels(TASK_QUEUE).set(total)


async def _refresh_circuit_state(app: FastAPI) -> None:
    gateway: AIGateway = app.state.ai_gateway
    for status in await gateway.provider_statuses():
        if status.implemented:
            AI_CIRCUIT_OPEN.labels(status.name).set(1 if status.circuit_open_seconds else 0)


async def refresh_scrape_gauges(app: FastAPI) -> None:
    for source, refresh in (("queue", _refresh_queue_length), ("circuit", _refresh_circuit_state)):
        try:
            await asyncio.wait_for(refresh(app), _REFRESH_TIMEOUT_SECONDS)
        except Exception as exc:
            SCRAPE_ERRORS.labels(source).inc()
            logger.warning("metrics_refresh_failed", source=source, error=type(exc).__name__)


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> Response:
    access: MetricsAccess = request.app.state.metrics_access
    client_host = request.client.host if request.client else None
    if not access.allows(client_host, request.headers.get("authorization")):
        denied: JSONResponse = error_response(403, ErrorCode.FORBIDDEN, "沒有權限讀取監控指標")
        return denied
    await refresh_scrape_gauges(request.app)
    return Response(content=render_latest(), media_type=CONTENT_TYPE_LATEST)
