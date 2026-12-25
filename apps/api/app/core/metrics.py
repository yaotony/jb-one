"""Prometheus 指標：HTTP 指標定義、指標端點的存取控制與輸出（#45）。

- api：`RequestContextMiddleware` 每個請求記一次 `jb_one_http_*`，
  由 `/metrics`（`app.api.metrics`）輸出。
- worker：`jb_one_worker.observability` 用同一個 `MetricsAccess` 與 `render_latest` 開自己的
  指標 server（prefork 多程序用 `PROMETHEUS_MULTIPROC_DIR` 彙總）。
- 指標程式碼不連任何外部服務：Prometheus 停掉時只是沒人來抓，api／worker 照常運作。
"""

from __future__ import annotations

import hmac
import ipaddress
import os
from collections.abc import Sequence

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
    generate_latest,
    multiprocess,
)
from starlette.types import Scope

from app.core.config import IpNetwork, MetricsSettings

__all__ = [
    "CONTENT_TYPE_LATEST",
    "MetricsAccess",
    "observe_http_request",
    "render_latest",
    "route_template",
]

MULTIPROC_ENV = "PROMETHEUS_MULTIPROC_DIR"
UNMATCHED_ROUTE = "unmatched"
_KNOWN_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})

# 不輸出每個 counter／histogram 的 `*_created` 時間戳序列（儀表板用不到，只會加倍序列數）
disable_created_metrics()  # type: ignore[no-untyped-call]

HTTP_REQUESTS = Counter(
    "jb_one_http_requests_total",
    "平台 API 請求數（路徑樣板、方法、狀態碼）",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "jb_one_http_request_duration_seconds",
    "平台 API 請求耗時（秒，路徑樣板、方法）",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
)
# 以下兩個由 api 在被抓取時讀 Redis 更新（`app.api.metrics`），反映跨程序的目前狀態。
CELERY_QUEUE_LENGTH = Gauge(
    "jb_one_celery_queue_length",
    "Celery 佇列中等待 worker 取走的訊息數",
    ["queue"],
    multiprocess_mode="max",
)
AI_CIRCUIT_OPEN = Gauge(
    "jb_one_ai_circuit_open",
    "AI Gateway 熔斷器目前是否開路（1＝開路，暫停呼叫該 Provider）",
    ["provider"],
    multiprocess_mode="max",
)
SCRAPE_ERRORS = Counter(
    "jb_one_metrics_refresh_errors_total",
    "抓取指標時讀取 Redis 狀態失敗的次數（佇列長度、熔斷狀態會停在上一次的值）",
    ["source"],
)


def route_template(scope: Scope) -> str:
    """路徑樣板（例如 `/api/v1/projects/{project_id}`）。

    沒有對到路由時回 `unmatched`，避免任意路徑造成高基數。FastAPI 巢狀 router 的
    `route.path` 不含上層 prefix（例如只有 `/projects/{project_id}`），這裡用 route 的
    regex 找出實際路徑中被 prefix 吃掉的部分補回去；本專案的 router prefix 都是固定字串，
    不會把參數值帶進 label。
    """
    route = scope.get("route")
    template = getattr(route, "path", None)
    if not isinstance(template, str) or not template:
        # 非 FastAPI 的固定路由（/docs、/openapi.json）有 endpoint 但沒有 route
        if scope.get("endpoint") is not None and not scope.get("path_params"):
            return str(scope.get("path", "")) or UNMATCHED_ROUTE
        return UNMATCHED_ROUTE
    actual = str(scope.get("path", ""))
    regex = getattr(route, "path_regex", None)
    if regex is None or actual == template or regex.match(actual):
        return template
    for index, char in enumerate(actual):
        if index and char == "/" and regex.match(actual[index:]):
            return actual[:index] + template
    return template


def observe_http_request(method: str, route: str, status_code: int, seconds: float) -> None:
    method = method.upper() if method.upper() in _KNOWN_METHODS else "OTHER"
    HTTP_REQUESTS.labels(method, route, str(status_code)).inc()
    HTTP_DURATION.labels(method, route).observe(max(seconds, 0.0))


class MetricsAccess:
    """指標端點的存取規則：來源 IP 在允許網段內，且帶正確的 bearer token；兩者缺一就拒絕。"""

    def __init__(self, token: str | None, networks: Sequence[IpNetwork]) -> None:
        self._token = token.encode("utf-8") if token else None
        self._networks = tuple(networks)

    @classmethod
    def from_settings(cls, settings: MetricsSettings) -> MetricsAccess:
        return cls(settings.metrics_token_value, settings.metrics_networks)

    @property
    def enabled(self) -> bool:
        return self._token is not None

    def _source_allowed(self, host: str | None) -> bool:
        if not host:
            return False
        try:
            address = ipaddress.ip_address(host.strip())
        except ValueError:
            return False
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        return any(address in network for network in self._networks)

    def allows(self, client_host: str | None, authorization: str | None) -> bool:
        if self._token is None or not self._source_allowed(client_host):
            return False
        scheme, _, credentials = (authorization or "").strip().partition(" ")
        if scheme.lower() != "bearer" or not credentials.strip():
            return False
        return hmac.compare_digest(credentials.strip().encode("utf-8"), self._token)


def metrics_registry() -> CollectorRegistry:
    """單一程序用預設 registry。

    設了 `PROMETHEUS_MULTIPROC_DIR`（worker prefork）時改成彙總所有子程序寫出的檔案。
    """
    if os.environ.get(MULTIPROC_ENV):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
        return registry
    return REGISTRY


def render_latest() -> bytes:
    return generate_latest(metrics_registry())
