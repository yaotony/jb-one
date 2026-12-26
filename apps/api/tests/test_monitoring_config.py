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


# 只在需要時查詢、有逾時的位址（#48：系統監控彙總、規則 reload；#57：Maintenance Agent 的唯讀
# 日誌查詢）；查不到時降級，不是啟動依賴
ON_DEMAND_MONITORING_ENV = {"OPS_PROMETHEUS_URL", "OPS_ALERTMANAGER_URL", "OPS_LOKI_URL"}


def test_platform_does_not_depend_on_monitoring(compose: dict[str, Any]) -> None:
    """監控元件停掉時 api／worker 照常運作：不 depends_on，也沒有指向監控服務的啟動設定。"""
    for name in ("api", "worker"):
        service = compose["services"][name]
        assert not (set(service.get("depends_on", {})) & MONITORING_SERVICES), name
        environment = json.dumps(
            {
                key: value
                for key, value in service.get("environment", {}).items()
                if key not in ON_DEMAND_MONITORING_ENV
            }
        )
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
    assert prod["services"]["grafana"]["ports"] == ["127.0.0.1:${GRAFANA_HOST_PORT:-3002}:3000"]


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


# ---- 異常紀錄與告警（#48） ----


def test_alertmanager_sends_to_platform_webhook_with_token_file(compose: dict[str, Any]) -> None:
    config = _yaml(MONITORING / "alertmanager" / "alertmanager.yml")
    receivers = {receiver["name"]: receiver for receiver in config["receivers"]}
    assert config["route"]["receiver"] == "jb-one-platform"
    [webhook] = receivers["jb-one-platform"]["webhook_configs"]
    assert webhook["url"] == "http://api:8000/api/v1/ops/alerts/webhook"
    assert webhook["send_resolved"] is True
    auth = webhook["http_config"]["authorization"]
    assert auth == {"type": "Bearer", "credentials_file": "/etc/alertmanager-auth/webhook_token"}
    alertmanager = compose["services"]["alertmanager"]
    assert alertmanager["configs"] == [
        {"source": "alert_webhook_token", "target": "/etc/alertmanager-auth/webhook_token"}
    ]
    assert compose["configs"]["alert_webhook_token"]["content"] == "${OPS_ALERT_WEBHOOK_TOKEN:-}"
    text = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "${OPS_ALERT_WEBHOOK_TOKEN:?" in text


def test_prometheus_reads_rules_generated_by_ops_worker(compose: dict[str, Any]) -> None:
    config = _yaml(MONITORING / "prometheus" / "prometheus.yml")
    assert "/etc/prometheus-generated/*.yml" in config["rule_files"]
    prometheus = compose["services"]["prometheus"]
    assert "prometheus-rules:/etc/prometheus-generated:ro" in prometheus["volumes"]
    ops_worker = compose["services"]["ops-worker"]
    assert "prometheus-rules:/data/prometheus-rules" in ops_worker["volumes"]
    assert (
        ops_worker["environment"]["OPS_RULES_FILE"]
        == "/data/prometheus-rules/jb-one-alert-rules.yml"
    )


def test_generated_default_rules_match_generator() -> None:
    """`generated-default/` 是所有規則用預設值時的輸出。

    check-monitoring.sh 用 promtool 驗證它，等於驗證了產生器的輸出格式。
    """
    from app.models import AlertRule
    from app.services.alert_rule_catalog import RULES
    from app.services.alert_rules import render_prometheus_rules, stored_thresholds

    rules = [
        AlertRule(
            code=rule.code,
            enabled=True,
            thresholds=stored_thresholds(rule.default_thresholds()),
            severity=rule.severity,
            silence_windows=[],
            description=rule.description,
        )
        for rule in RULES
    ]
    path = MONITORING / "prometheus" / "generated-default" / "jb-one-alert-rules.yml"
    assert path.read_text(encoding="utf-8") == render_prometheus_rules(rules), (
        "規則目錄或產生器改了：重新產生 generated-default/jb-one-alert-rules.yml"
    )
