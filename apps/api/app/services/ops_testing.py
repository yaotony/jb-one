"""外部監控系統的假實作（測試用，#48）：不連 Prometheus／Alertmanager，全部在記憶體。

```python
prometheus = FakePrometheus({"jb_one_http_requests_total": [MetricSample({}, 1.5)]})
prometheus.fail = True            # 之後的查詢丟 MonitoringUnavailableError
alertmanager = FakeAlertmanager([{"labels": {"alertname": "x"}}])
app.state.ops_clients = fake_ops_clients(prometheus=prometheus)
```

`FakeLoki(lines)`：依 service（與 contains、level）過濾；`FakeDeployments(entries)`：照給的回傳。

`FakePrometheus.query` 依 `responses` 的鍵比對：完全相同的鍵優先，否則取「是 promql 子字串」的
鍵裡最長的一個，沒有符合的回空清單。`reloads` 記錄 reload 次數，`reload_fail` 讓 reload 失敗。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.ops_clients import (
    BackupStatus,
    DeploymentEntry,
    LogEntry,
    MetricSample,
    MonitoringUnavailableError,
    OpsClients,
)


class FakePrometheus:
    def __init__(self, responses: Mapping[str, list[MetricSample]] | None = None) -> None:
        self.responses: dict[str, list[MetricSample]] = dict(responses or {})
        self.queries: list[str] = []
        self.fail = False
        self.reloads = 0
        self.reload_fail = False

    async def query(self, promql: str) -> list[MetricSample]:
        self.queries.append(promql)
        if self.fail:
            raise MonitoringUnavailableError("Prometheus 暫時無法連線（FakeError）")
        if promql in self.responses:
            return list(self.responses[promql])
        matches = [key for key in self.responses if key in promql]
        if not matches:
            return []
        return list(self.responses[max(matches, key=len)])

    async def reload(self) -> None:
        if self.reload_fail:
            raise MonitoringUnavailableError("Prometheus 暫時無法連線（FakeError）")
        self.reloads += 1


class FakeAlertmanager:
    def __init__(self, alerts: list[dict[str, Any]] | None = None) -> None:
        self.alerts = list(alerts or [])
        self.fail = False

    async def active_alerts(self) -> list[dict[str, Any]]:
        if self.fail:
            raise MonitoringUnavailableError("Alertmanager 暫時無法連線（FakeError）")
        return list(self.alerts)


class FakeBackupStatus:
    def __init__(self, value: BackupStatus | None = None) -> None:
        self.value = value

    async def latest(self, session: AsyncSession) -> BackupStatus | None:
        return self.value


class FakeLoki:
    def __init__(self, lines: list[LogEntry] | None = None) -> None:
        self.lines = list(lines or [])
        self.queries: list[dict[str, Any]] = []
        self.fail = False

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
        self.queries.append({"service": service, "contains": contains, "level": level})
        if self.fail:
            raise MonitoringUnavailableError("Loki 暫時無法連線（FakeError）")
        rows = [
            e
            for e in self.lines
            if e.labels.get("service") == service
            and (contains is None or contains in e.line)
            and (level is None or e.labels.get("level") == level)
        ]
        return sorted(rows, key=lambda e: e.at, reverse=True)[:limit]


class FakeDeployments:
    def __init__(self, entries: list[DeploymentEntry] | None = None) -> None:
        self.entries = list(entries or [])

    async def recent(
        self, *, service: str | None, application_id: str | None, limit: int
    ) -> list[DeploymentEntry]:
        return self.entries[:limit]


def fake_ops_clients(
    *,
    prometheus: FakePrometheus | None = None,
    alertmanager: FakeAlertmanager | None = None,
    backups: FakeBackupStatus | None = None,
    loki: FakeLoki | None = None,
    deployments: FakeDeployments | None = None,
) -> OpsClients:
    return OpsClients(
        prometheus=prometheus or FakePrometheus(),
        alertmanager=alertmanager or FakeAlertmanager(),
        backups=backups or FakeBackupStatus(),
        loki=loki or FakeLoki(),
        deployments=deployments or FakeDeployments(),
    )
