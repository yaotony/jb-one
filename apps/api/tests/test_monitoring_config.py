"""監控設定檔的靜態檢查（#45）：不啟動容器，只讀 repo 的 compose 與 infrastructure/monitoring。

`docker compose config` 的實際驗證在 `scripts/check-compose.sh`（CI infrastructure job），
promtool／amtool／loki 的驗證在 `scripts/check-monitoring.sh`。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.conftest import REPO_ROOT

MONITORING = REPO_ROOT / "infrastructure" / "monitoring"
DASHBOARDS = MONITORING / "grafana" / "dashboards"
MONITORING_SERVICES = {
    "prometheus",
    "alertmanager",
    "grafana",
    "loki",
    "promtail",
    "postgres-exporter",
    "redis-exporter",
    "node-exporter",
}


def _yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    data: dict[str, Any] = _yaml(REPO_ROOT / "docker-compose.yml")
    return data


def test_compose_defines_monitoring_services_in_profile(compose: dict[str, Any]) -> None:
    services = compose["services"]
    assert services.keys() >= MONITORING_SERVICES
    for name in MONITORING_SERVICES:
        assert services[name]["profiles"] == ["monitoring"], name
        assert ":" in services[name]["image"] and not services[name]["image"].endswith(":latest")


def test_platform_does_not_depend_on_monitoring(compose: dict[str, Any]) -> None:
    """監控元件停掉時 api／worker 照常運作：不 depends_on，也沒有指向監控服務的設定。"""
    for name in ("api", "worker"):
        service = compose["services"][name]
        assert not (set(service.get("depends_on", {})) & MONITORING_SERVICES), name
        environment = json.dumps(service.get("environment", {}))
        for host in ("prometheus", "loki", "alertmanager", "grafana", "promtail"):
            assert f"{host}:" not in environment, (name, host)
    worker_env = compose["services"]["worker"]["environment"]
    assert worker_env["PROMETHEUS_MULTIPROC_DIR"].startswith("/tmp/")  # noqa: S108 - worker 的 tmpfs


def test_prod_pins_monitoring_images_and_requires_secrets() -> None:
    prod = _yaml(REPO_ROOT / "docker-compose.prod.yml")
    base = _yaml(REPO_ROOT / "docker-compose.yml")
    for name in MONITORING_SERVICES:
        assert prod["services"][name]["image"] == base["services"][name]["image"], name
    text = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "${METRICS_TOKEN:?" in text
    assert "${GRAFANA_ADMIN_PASSWORD:?" in text
    assert prod["services"]["grafana"]["ports"] == ["127.0.0.1:${GRAFANA_HOST_PORT:-3001}:3000"]


def test_prometheus_scrapes_platform_with_token() -> None:
    config = _yaml(MONITORING / "prometheus" / "prometheus.yml")
    jobs = {job["job_name"]: job for job in config["scrape_configs"]}
    assert set(jobs) >= {"api", "worker", "postgres", "redis", "node"}
    for name in ("api", "worker"):
        assert (
            jobs[name]["authorization"]["credentials_file"] == "/etc/prometheus-auth/metrics_token"
        )
    assert jobs["api"]["dns_sd_configs"][0]["port"] == 8000
    assert jobs["worker"]["dns_sd_configs"][0]["port"] == 9808


def test_promtail_labels_logs_by_service() -> None:
    config = _yaml(MONITORING / "promtail" / "promtail.yml")
    stages = config["scrape_configs"][0]["pipeline_stages"]
    labels = next(stage["labels"] for stage in stages if "labels" in stage)
    assert "service" in labels
    assert config["clients"][0]["url"] == "http://loki:3100/loki/api/v1/push"


def test_grafana_provisions_datasources_and_four_dashboards() -> None:
    datasources = _yaml(MONITORING / "grafana" / "provisioning" / "datasources" / "datasources.yml")
    uids = {source["uid"] for source in datasources["datasources"]}
    assert {"prometheus", "loki"} <= uids

    files = sorted(DASHBOARDS.glob("*.json"))
    dashboards = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    titles = {dashboard["title"] for dashboard in dashboards}
    assert {"平台總覽", "AI 任務", "資料庫與 Redis", "容量"} <= titles
    assert len({dashboard["uid"] for dashboard in dashboards}) == len(dashboards)

    for dashboard in dashboards:
        panels = [panel for panel in dashboard["panels"] if panel["type"] != "row"]
        assert panels, dashboard["title"]
        ids = [panel["id"] for panel in dashboard["panels"]]
        assert len(ids) == len(set(ids)), dashboard["title"]
        for panel in panels:
            assert panel["datasource"]["uid"] in uids, (dashboard["title"], panel["title"])
            assert panel["targets"] and all(target["expr"] for target in panel["targets"])


def test_dashboards_cover_required_metrics() -> None:
    text = "\n".join(path.read_text(encoding="utf-8") for path in DASHBOARDS.glob("*.json"))
    for metric in (
        "jb_one_http_requests_total",
        "jb_one_http_request_duration_seconds_bucket",
        "jb_one_celery_queue_length",
        "jb_one_celery_task_wait_seconds_bucket",
        'up{job=\\"worker\\"}',
        "jb_one_ai_calls_total",
        "jb_one_ai_circuit_open",
        "jb_one_ai_cost_twd_total",
        "pg_stat_activity_count",
        "pg_stat_activity_max_tx_duration",
        "redis_memory_used_bytes",
        "node_filesystem_avail_bytes",
        "request_id",
    ):
        assert metric in text, metric
