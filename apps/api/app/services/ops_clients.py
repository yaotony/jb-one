"""外部監控系統的查詢介面（#48）：Prometheus、Alertmanager、備份狀態；#57 加 Loki 與部署紀錄。

母單 #43 Testing Decisions：外部系統一律抽成介面並有假實作（`app/services/ops_testing.py`），
測試注入假實作，不啟動真的監控元件。正式組裝在 `build_ops_clients`（`app.state.ops_clients`；
worker 的規則檔 reload 也用同一個 Prometheus 介面）。

- 查詢失敗（連不上、逾時、回應格式不對）一律丟 `MonitoringUnavailableError`；呼叫端降級顯示
  「監控資料暫時無法取得」，監控元件停掉不影響平台本身（#45 的解耦原則）。
- 錯誤訊息只帶例外類別，不帶 URL 或回應內容。
- Maintenance Agent（#57）的唯讀查詢也走這裡：`LokiClient.query_range`（日誌）、
  `PrometheusClient.query`（指標）、`DeploymentSource.recent`（部署紀錄；Phase 5 前是
  `EmptyDeploymentSource`，一律回空清單）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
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


@dataclass(frozen=True)
class LogEntry:
    at: datetime
    labels: dict[str, str]
    line: str


@dataclass(frozen=True)
class DeploymentEntry:
    id: str
    service: str | None
    application_id: str | None
    version: str
    environment: str
    status: str
    deployed_at: datetime


class LokiClient(Protocol):
    async def query_range(
        self,
        *,
        service: str,
        contains: str | None,
        level: str | None,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[LogEntry]:
        """某個 compose 服務在時間區間內的日誌（新到舊）；失敗丟 `MonitoringUnavailableError`。"""
        ...


class DeploymentSource(Protocol):
    async def recent(
        self, *, service: str | None, application_id: str | None, limit: int
    ) -> list[DeploymentEntry]:
        """最近的部署與版本紀錄（Phase 5 的 deployments 表建立前一律為空）。"""
        ...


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


_LABEL_VALUE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def build_logql(service: str, *, contains: str | None, level: str | None) -> str:
    """組 LogQL：標籤值只接受 compose 服務名稱的字元，關鍵字用 JSON 字串跳脫（不能注入）。"""
    if not _LABEL_VALUE.match(service):
        raise ValueError("service 只能是小寫英數字、底線與連字號")
    selector = f'service="{service}"'
    if level is not None:
        if not _LABEL_VALUE.match(level):
            raise ValueError("level 格式不對")
        selector += f', level="{level}"'
    query = "{" + selector + "}"
    if contains:
        query += f" |= {json.dumps(contains, ensure_ascii=False)}"
    return query


def parse_loki_streams(body: Any) -> list[LogEntry]:
    """Loki `/loki/api/v1/query_range`（streams）→ 日誌行，新到舊。"""
    try:
        if body.get("status") != "success":
            raise MonitoringUnavailableError("Loki 查詢失敗")
        entries: list[LogEntry] = []
        for stream in body["data"]["result"]:
            labels = {str(k): str(v) for k, v in stream.get("stream", {}).items()}
            for timestamp, line in stream.get("values", []):
                at = datetime.fromtimestamp(int(timestamp) / 1_000_000_000, tz=UTC)
                entries.append(LogEntry(at, labels, str(line)))
    except MonitoringUnavailableError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError):
        raise MonitoringUnavailableError("Loki 回應格式無法解析") from None
    return sorted(entries, key=lambda e: e.at, reverse=True)


class HttpLokiClient:
    def __init__(self, base_url: str, *, timeout: float) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout

    async def query_range(
        self,
        *,
        service: str,
        contains: str | None,
        level: str | None,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[LogEntry]:
        try:
            query = build_logql(service, contains=contains, level=level)
        except ValueError as exc:
            raise MonitoringUnavailableError(str(exc)) from None
        params = {
            "query": query,
            "start": str(int(start.timestamp() * 1_000_000_000)),
            "end": str(int(end.timestamp() * 1_000_000_000)),
            "limit": str(limit),
            "direction": "backward",
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(f"{self._base}/loki/api/v1/query_range", params=params)
                response.raise_for_status()
                body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise _unavailable("Loki", exc) from None
        return parse_loki_streams(body)[:limit]


class EmptyDeploymentSource:
    """Phase 5（部署與回復）之前沒有部署紀錄：一律回空清單。"""

    async def recent(
        self, *, service: str | None, application_id: str | None, limit: int
    ) -> list[DeploymentEntry]:
        return []


class UnconfiguredLoki:
    """沒有設定 Loki 時的預設值：查詢一律回報暫時無法取得。"""

    async def query_range(
        self,
        *,
        service: str,
        contains: str | None,
        level: str | None,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[LogEntry]:
        raise MonitoringUnavailableError("Loki 未設定")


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
    loki: LokiClient = field(default_factory=UnconfiguredLoki)
    deployments: DeploymentSource = field(default_factory=EmptyDeploymentSource)


def build_ops_clients(config: OpsConfig) -> OpsClients:
    timeout = config.ops_query_timeout_seconds
    return OpsClients(
        prometheus=HttpPrometheusClient(config.ops_prometheus_url, timeout=timeout),
        alertmanager=HttpAlertmanagerClient(config.ops_alertmanager_url, timeout=timeout),
        backups=DbBackupStatusSource(),
        loki=HttpLokiClient(config.ops_loki_url, timeout=timeout),
        deployments=EmptyDeploymentSource(),
    )
