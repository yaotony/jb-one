"""系統監控彙總 `GET /ops/overview`（#48）：假的 Prometheus／Alertmanager／備份狀態；監控元件
查不到時降級（欄位為空、仍回 200）；未關閉異常數；權限。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from app.services.ops_clients import BackupStatus, MetricSample, parse_query_result
from app.services.ops_overview import (
    DISK_QUERY,
    ERROR_RATIO_QUERY,
    P95_QUERY,
    REQUESTS_QUERY,
    SERVICES_QUERY,
)
from app.services.ops_testing import (
    FakeAlertmanager,
    FakeBackupStatus,
    FakePrometheus,
    fake_ops_clients,
)
from tests.conftest import ClientFactory, create_user
from tests.incident_helpers import (
    GRAFANA_URL,
    OVERVIEW,
    alert,
    ops_configure,
    post_alerts,
    reset_ops,
    unique_target,
)
from tests.project_helpers import sign_in

pytestmark = pytest.mark.integration

FINISHED = datetime(2026, 12, 25, 2, 40, tzinfo=UTC)


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await reset_ops(migrated_database)
    yield migrated_database
    await reset_ops(migrated_database)


def _prometheus() -> FakePrometheus:
    return FakePrometheus(
        {
            SERVICES_QUERY: [
                MetricSample({"job": "api", "instance": "api:8000"}, 1),
                MetricSample({"job": "worker", "instance": "10.0.0.5:9808"}, 1),
                MetricSample({"job": "worker", "instance": "10.0.0.6:9808"}, 0),
                MetricSample({"job": "redis", "instance": "redis-exporter:9121"}, 0),
            ],
            REQUESTS_QUERY: [MetricSample({}, 12345.0)],
            ERROR_RATIO_QUERY: [MetricSample({}, 0.81234)],
            P95_QUERY: [MetricSample({}, 238.4567)],
            DISK_QUERY: [
                MetricSample({"instance": "node-exporter:9100", "mountpoint": "/"}, 71.26),
                MetricSample({"instance": "node-exporter:9100", "mountpoint": "/data"}, 88.0),
            ],
        }
    )


async def test_overview_aggregates_sources(db: str, make_auth_client: ClientFactory) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    clients = fake_ops_clients(
        prometheus=_prometheus(),
        alertmanager=FakeAlertmanager([{"labels": {"alertname": "a"}}, {"labels": {}}]),
        backups=FakeBackupStatus(
            BackupStatus(
                id="b1",
                kind="postgres",
                status="failed",
                started_at=FINISHED,
                finished_at=FINISHED,
                size_bytes=None,
                error="pg_dump 失敗",
            )
        ),
    )
    async with make_auth_client(configure=ops_configure(clients=clients)) as client:
        await post_alerts(
            client,
            alert("service_unhealthy", target=unique_target()),
            alert("queue_backlog", target=unique_target()),
            alert("queue_backlog", target=unique_target()),
        )
        actor = await sign_in(client, admin)
        response = await actor.get(OVERVIEW)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["prometheus"] == {"available": True, "error": None}
    assert data["alertmanager"] == {"available": True, "error": None}
    assert data["active_alerts"] == 2
    assert data["services"] == [
        {"name": "api", "status": "up", "instances_up": 1, "instances_total": 1},
        {"name": "redis", "status": "down", "instances_up": 0, "instances_total": 1},
        {"name": "worker", "status": "degraded", "instances_up": 1, "instances_total": 2},
    ]
    assert {d["name"]: d["status"] for d in data["dependencies"]} == {
        "database": "ok",
        "redis": "ok",
    }
    assert data["http"] == {
        "requests_24h": 12345.0,
        "error_ratio_24h": 0.812,
        "p95_ms_24h": 238.457,
    }
    assert [q["name"] for q in data["queues"]] == ["agents", "ops"]
    assert all(isinstance(q["length"], int) for q in data["queues"])
    assert data["disks"] == [
        {"instance": "node-exporter:9100", "mountpoint": "/", "usage_percent": 71.3},
        {"instance": "node-exporter:9100", "mountpoint": "/data", "usage_percent": 88.0},
    ]
    assert data["last_backup"]["status"] == "failed"
    assert data["last_backup"]["error"] == "pg_dump 失敗"
    assert data["incidents"] == {
        "open_total": 3,
        "by_severity": {"critical": 1, "high": 0, "medium": 2, "low": 0},
    }
    assert data["links"] == {"grafana": GRAFANA_URL}
    assert isinstance(data["ai_gateway"], list)


async def test_overview_degrades_when_monitoring_is_down(
    db: str, make_auth_client: ClientFactory
) -> None:
    prometheus, alertmanager = _prometheus(), FakeAlertmanager()
    prometheus.fail = True
    alertmanager.fail = True
    clients = fake_ops_clients(prometheus=prometheus, alertmanager=alertmanager)
    admin = await create_user(db, roles=(IT_ADMIN,))
    async with make_auth_client(configure=ops_configure(clients=clients)) as client:
        actor = await sign_in(client, admin)
        response = await actor.get(OVERVIEW)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["prometheus"]["available"] is False
    assert "Prometheus 暫時無法連線" in data["prometheus"]["error"]
    assert data["alertmanager"]["available"] is False
    assert data["active_alerts"] is None
    assert data["services"] == [] and data["disks"] == []
    assert data["http"] == {"requests_24h": None, "error_ratio_24h": None, "p95_ms_24h": None}
    # 不經 Prometheus 的部分照常
    assert {d["name"] for d in data["dependencies"]} == {"database", "redis"}
    assert data["last_backup"] is None
    assert data["incidents"]["open_total"] == 0


@pytest.mark.parametrize(("role", "status"), [(AUDITOR, 200), (GENERAL_USER, 403)])
async def test_overview_permission(
    db: str, make_auth_client: ClientFactory, role: str, status: int
) -> None:
    account = await create_user(db, roles=(role,))
    async with make_auth_client(configure=ops_configure()) as client:
        actor = await sign_in(client, account)
        assert (await actor.get(OVERVIEW)).status_code == status


def test_parse_prometheus_query_result() -> None:
    vector = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": {"job": "api"}, "value": [1735000000, "1"]}],
        },
    }
    assert parse_query_result(vector) == [MetricSample({"job": "api"}, 1.0)]
    scalar = {"status": "success", "data": {"resultType": "scalar", "result": [1, "0.5"]}}
    assert parse_query_result(scalar) == [MetricSample({}, 0.5)]
    from app.services.ops_clients import MonitoringUnavailableError

    for broken in ({"status": "error"}, {"status": "success"}, "html"):
        with pytest.raises(MonitoringUnavailableError):
            parse_query_result(broken)
