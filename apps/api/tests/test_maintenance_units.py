"""Maintenance Agent（#57）不需要服務的單元測試：白名單註冊表、LogQL 組裝、Loki 回應解析、設定。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.core.ops_config import OpsConfig
from app.services.ops_clients import MonitoringUnavailableError, build_logql, parse_loki_streams
from app.services.ops_settings import ActionSetting, RemediationSettings
from app.services.remediation.actions.purge_expired_queue import _expires
from app.services.remediation.base import RemediationAction
from app.services.remediation.registry import ACTIONS


def test_whitelist_is_fixed_in_code() -> None:
    assert list(ACTIONS) == [
        "rerun_task",
        "purge_expired_queue",
        "release_temp_attachments",
        "restart_code_service",  # P7-h #60
        "restore_test_environment",
    ]
    with pytest.raises(TypeError):
        ACTIONS["restart_container"] = ACTIONS["rerun_task"]  # type: ignore[index]
    for code, action in ACTIONS.items():
        assert isinstance(action, RemediationAction)
        assert action.code == code
        assert action.name and action.description and action.target_hint
        assert action.target_type in (
            "agent_task",
            "queue",
            "attachment_temp",
            "code_service",
            "test_environment",
        )
        # 每個動作都有前置檢查、執行、驗證
        for method in ("precheck", "execute", "verify", "suggest_target"):
            assert callable(getattr(action, method))


def test_logql_escapes_user_input() -> None:
    assert build_logql("worker", contains=None, level=None) == '{service="worker"}'
    assert (
        build_logql("api", contains='a"} |= "b', level="error")
        == '{service="api", level="error"} |= "a\\"} |= \\"b"'
    )
    for bad in ('worker"}', "Worker", "../x", ""):
        with pytest.raises(ValueError, match="service"):
            build_logql(bad, contains=None, level=None)
    with pytest.raises(ValueError, match="level"):
        build_logql("api", contains=None, level='error"}')


def test_parse_loki_streams_newest_first() -> None:
    body = {
        "status": "success",
        "data": {
            "resultType": "streams",
            "result": [
                {
                    "stream": {"service": "worker", "level": "error"},
                    "values": [
                        ["1766624400000000000", "older"],
                        ["1766624460000000000", "newer"],
                    ],
                }
            ],
        },
    }
    entries = parse_loki_streams(body)
    assert [e.line for e in entries] == ["newer", "older"]
    assert entries[0].labels["level"] == "error"
    assert entries[0].at.tzinfo is not None
    with pytest.raises(MonitoringUnavailableError):
        parse_loki_streams({"status": "error"})
    with pytest.raises(MonitoringUnavailableError):
        parse_loki_streams({"status": "success", "data": {"result": [{"values": [["x"]]}]}})


def test_expired_message_detection() -> None:
    past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    assert _expires(json.dumps({"headers": {"expires": past}})) is not None
    assert _expires(json.dumps({"headers": {}})) is None
    assert _expires("not json") is None
    assert _expires(json.dumps({"headers": {"expires": "yesterday"}})) is None


def test_effective_hourly_limit() -> None:
    settings = RemediationSettings(
        auto_remediation_enabled=True,
        hourly_limit_default=2,
        actions={"rerun_task": ActionSetting(enabled=True, hourly_limit=5)},
    )
    assert settings.limit_for("rerun_task") == 5
    assert settings.limit_for("purge_expired_queue") == 2
    assert settings.enabled("release_temp_attachments") is True


def test_ops_config_remediation_defaults() -> None:
    config = OpsConfig()
    assert config.ops_auto_remediation_enabled is True
    assert config.ops_remediation_hourly_limit == 2
    assert config.remediation_queues == ("agents", "ops")
    assert config.ops_loki_url == "http://loki:3100"
    with pytest.raises(ValueError):
        OpsConfig(ops_remediation_hourly_limit=0)
