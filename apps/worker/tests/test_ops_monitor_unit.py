"""異常紀錄 worker 端的純單元測試（#48，不需要資料庫）：beat 排程與路由、規則檔原子寫入、
設定驗證、告警規則目錄與閾值驗證。"""

from __future__ import annotations

import stat
from datetime import timedelta
from pathlib import Path

import pytest

from app.core.config import ConfigurationError
from app.core.ops_config import OpsConfig, load_ops_config
from app.services.alert_rule_catalog import RULES, RULES_BY_CODE
from app.services.alert_rules import ThresholdError, format_number, validate_thresholds
from jb_one_worker.celery_app import celery_app, create_celery_app
from jb_one_worker.ops_monitor.rules_sync import FileRulesWriter
from jb_one_worker.ops_monitor.schedule import (
    PURGE_API_CALLS,
    PURGE_API_CALLS_ENTRY,
    SCAN_ENTRY,
    SCAN_INCIDENTS,
    SYNC_ALERT_RULES,
    SYNC_ENTRY,
    ops_monitor_celery_settings,
)


def test_beat_schedule_from_config() -> None:
    settings = ops_monitor_celery_settings(
        OpsConfig(ops_monitor_interval_seconds=30, ops_rules_sync_interval_seconds=600)
    )
    scan = settings["beat_schedule"][SCAN_ENTRY]
    sync = settings["beat_schedule"][SYNC_ENTRY]
    assert (scan["task"], scan["schedule"]) == (SCAN_INCIDENTS, timedelta(seconds=30))
    assert (sync["task"], sync["schedule"]) == (SYNC_ALERT_RULES, timedelta(seconds=600))
    assert scan["options"]["queue"] == "ops" and sync["options"]["queue"] == "ops"
    assert settings["task_routes"] == {"jb_one.ops.*": {"queue": "ops"}}
    purge = settings["beat_schedule"][PURGE_API_CALLS_ENTRY]  # P6-d2 #67
    assert (purge["task"], purge["schedule"]) == (PURGE_API_CALLS, timedelta(hours=1))
    assert purge["options"]["queue"] == "ops"


def test_celery_app_merges_backup_and_ops_schedules(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "jb_one_worker.ops_monitor.tasks" in celery_app.conf.include
    monkeypatch.setenv("OPS_MONITOR_INTERVAL_SECONDS", "120")
    app = create_celery_app()
    assert {SCAN_ENTRY, SYNC_ENTRY, "platform-database-backup"} <= set(app.conf.beat_schedule)
    assert app.conf.beat_schedule[SCAN_ENTRY]["schedule"] == timedelta(seconds=120)


def test_api_call_retention_days(monkeypatch: pytest.MonkeyPatch) -> None:
    assert OpsConfig().api_call_retention_days == 90
    monkeypatch.setenv("API_CALL_RETENTION_DAYS", "30")
    assert load_ops_config().api_call_retention_days == 30
    monkeypatch.setenv("API_CALL_RETENTION_DAYS", "0")
    with pytest.raises(ConfigurationError):
        load_ops_config()


def test_ops_config_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    assert OpsConfig(ops_alert_webhook_token="").webhook_token_value is None
    assert (
        OpsConfig(ops_prometheus_url="http://prom:9090/").ops_prometheus_url == "http://prom:9090"
    )
    assert OpsConfig(ops_grafana_url=" ").ops_grafana_url is None
    monkeypatch.setenv("OPS_ALERT_WEBHOOK_TOKEN", "short")
    with pytest.raises(ConfigurationError) as excinfo:
        load_ops_config()
    assert "OPS_ALERT_WEBHOOK_TOKEN" in str(excinfo.value)
    assert "short" not in str(excinfo.value)  # 不洩漏值
    monkeypatch.setenv("OPS_ALERT_WEBHOOK_TOKEN", "x" * 16)
    monkeypatch.setenv("OPS_PROMETHEUS_URL", "prometheus:9090")
    with pytest.raises(ConfigurationError, match="OPS_PROMETHEUS_URL"):
        load_ops_config()


async def test_file_rules_writer_is_atomic_and_readable(tmp_path: Path) -> None:
    writer = FileRulesWriter()
    path = str(tmp_path / "nested" / "rules.yml")
    assert await writer.read(path) is None
    await writer.write(path, "groups: []\n")
    await writer.write(path, "groups: [] # v2\n")
    assert await writer.read(path) == "groups: [] # v2\n"
    _assert_written(Path(path))


def _assert_written(path: Path) -> None:
    assert stat.S_IMODE(path.stat().st_mode) & stat.S_IROTH  # Prometheus 以別的 uid 讀取
    assert [p.name for p in path.parent.iterdir()] == ["rules.yml"]  # 沒有殘留暫存檔


def test_catalog_has_sixteen_default_rules() -> None:
    assert [rule.code for rule in RULES] == [
        "service_unhealthy",
        "api_5xx_ratio",
        "api_p95_latency",
        "task_stuck",
        "agent_consecutive_failures",
        "queue_backlog",
        "slow_query",
        "db_connections",
        "disk_usage",
        "backup_failed",
        "gateway_circuit_open",
        "cost_anomaly",
        "security_db_refresh_failed",  # P5-c #74
        "app_unhealthy",  # P7-h #60
        "code_service_unhealthy",
        "app_observation_failed",
    ]
    internal = {rule.code for rule in RULES if rule.source == "internal"}
    assert internal == {
        "task_stuck",
        "agent_consecutive_failures",
        "backup_failed",
        "gateway_circuit_open",
        "security_db_refresh_failed",
        "app_unhealthy",
        "code_service_unhealthy",
        "app_observation_failed",
    }
    assert RULES_BY_CODE["code_service_unhealthy"].default_thresholds() == {"count": 3}
    assert RULES_BY_CODE["app_observation_failed"].severity == "critical"
    assert RULES_BY_CODE["agent_consecutive_failures"].default_thresholds() == {"count": 3}
    assert RULES_BY_CODE["task_stuck"].default_thresholds() == {"timeout_multiplier": 2}
    assert RULES_BY_CODE["disk_usage"].default_thresholds()["usage_percent"] == 85


def test_validate_thresholds_merges_and_rejects() -> None:
    definition = RULES_BY_CODE["queue_backlog"]
    merged = validate_thresholds(definition, {"max_length": 30}, {"for_minutes": 15})
    assert merged == {"max_length": 30.0, "for_minutes": 15.0}
    for patch in (
        {"max_length": 0},
        {"max_length": 1.5},
        {"nope": 1},
        {"max_length": float("inf")},
    ):
        with pytest.raises(ThresholdError):
            validate_thresholds(definition, {}, patch)
    assert format_number(2.0) == "2" and format_number(0.25) == "0.25"
