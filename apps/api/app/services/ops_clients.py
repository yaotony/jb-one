"""外部監控系統的查詢介面（#48）：Prometheus、Alertmanager、備份狀態。

母單 #43 Testing Decisions：外部系統一律抽成介面並有假實作（`app/services/ops_testing.py`），
測試注入假實作，不啟動真的監控元件。正式組裝在 `build_ops_clients`（`app.state.ops_clients`；
worker 的規則檔 reload 也用同一個 Prometheus 介面）。

- 查詢失敗（連不上、逾時、回應格式不對）一律丟 `MonitoringUnavailableError`；呼叫端降級顯示
  「監控資料暫時無法取得」，監控元件停掉不影響平台本身（#45 的解耦原則）。
- 錯誤訊息只帶例外類別，不帶 URL 或回應內容。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ops_config import OpsConfig
from app.services.backups import latest_finished_run


class MonitoringUnavailableError(Exception):
    """外部監控系統查不到資料；訊息可以直接顯示（不含位址）。"""


@dataclass(frozen=True)
class MetricSample:
    labels: dict[str, str]
    value: float


@dataclass(frozen=True)
class BackupStatus:
    id: str
    kind: str
    status: str
    started_at: datetime | None
    finished_at: datetime
    size_bytes: int | None
    error: str | None


class PrometheusClient(Protocol):
    async def query(self, promql: str) -> list[MetricSample]:
        """即時查詢（instant vector／scalar）；失敗丟 `MonitoringUnavailableError`。"""
        ...

    async def reload(self) -> None:
        """要求 Prometheus 重新載入設定與規則檔（`POST /-/reload`）。"""
        ...


class AlertmanagerClient(Protocol):
    async def active_alerts(self) -> list[dict[str, Any]]:
        """目前觸發中的告警（`GET /api/v2/alerts?active=true`）。"""
        ...


class BackupStatusSource(Protocol):
    async def latest(self, session: AsyncSession) -> BackupStatus | None:
        """最近一次結束（成功或失敗）的備份。"""
        ...


def _unavailable(system: str, exc: Exception) -> MonitoringUnavailableError:
    return MonitoringUnavailableError(f"{system} 暫時無法連線（{type(exc).__name__}）")


class HttpPrometheusClient:
    def __init__(self, base_url: str, *, timeout: float) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout

    async def query(self, promql: str) -> list[MetricSample]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(f"{self._base}/api/v1/query", params={"query": promql})
                response.raise_for_status()
                body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise _unavailable("Prometheus", exc) from None
        return parse_query_result(body)

    async def reload(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(f"{self._base}/-/reload")
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise _unavailable("Prometheus", exc) from None


def parse_query_result(body: Any) -> list[MetricSample]:
    """Prometheus `/api/v1/query` 的回應 → 樣本清單（vector 與 scalar；NaN 照樣回傳）。"""
    try:
        if body.get("status") != "success":
            raise MonitoringUnavailableError("Prometheus 查詢失敗")
        data = body["data"]
        if data["resultType"] == "scalar":
            return [MetricSample({}, float(data["result"][1]))]
        return [
            MetricSample(
                {str(k): str(v) for k, v in item.get("metric", {}).items()},
                float(item["value"][1]),
            )
            for item in data["result"]
        ]
    except MonitoringUnavailableError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        raise MonitoringUnavailableError("Prometheus 回應格式無法解析") from None


class HttpAlertmanagerClient:
    def __init__(self, base_url: str, *, timeout: float) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout

    async def active_alerts(self) -> list[dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(
                    f"{self._base}/api/v2/alerts",
                    params={"active": "true", "silenced": "false", "inhibited": "false"},
                )
                response.raise_for_status()
                body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise _unavailable("Alertmanager", exc) from None
        if not isinstance(body, list):
            raise MonitoringUnavailableError("Alertmanager 回應格式無法解析")
        return [item for item in body if isinstance(item, dict)]


class DbBackupStatusSource:
    async def latest(self, session: AsyncSession) -> BackupStatus | None:
        run = await latest_finished_run(session)
        if run is None or run.finished_at is None:
            return None
        return BackupStatus(
            id=str(run.id),
            kind=run.kind,
            status=run.status,
            started_at=run.started_at,
            finished_at=run.finished_at,
            size_bytes=run.size_bytes,
            error=run.error,
        )


@dataclass
class OpsClients:
    prometheus: PrometheusClient
    alertmanager: AlertmanagerClient
    backups: BackupStatusSource


def build_ops_clients(config: OpsConfig) -> OpsClients:
    timeout = config.ops_query_timeout_seconds
    return OpsClients(
        prometheus=HttpPrometheusClient(config.ops_prometheus_url, timeout=timeout),
        alertmanager=HttpAlertmanagerClient(config.ops_alertmanager_url, timeout=timeout),
        backups=DbBackupStatusSource(),
    )
