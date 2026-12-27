"""告警規則與靜音時段（#48）：列表、PATCH 閾值驗證、啟用停用、規則檔產生與 reload（假
Prometheus＋假寫入器，Celery eager）、靜音時段 CRUD 與驗證、稽核。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.database import create_engine, create_session_factory
from app.core.ops_config import OpsConfig
from app.core.permissions import IT_ADMIN
from app.models import AlertRule, AuditLog
from app.services.alert_rule_catalog import RULES, RULES_BY_CODE
from app.services.alert_rules import RULES_FILE_HEADER, render_prometheus_rules
from app.services.ops_testing import FakePrometheus
from jb_one_worker.celery_app import celery_app
from jb_one_worker.ops_monitor.rules_sync import MARKER_SUFFIX, sync_alert_rules
from jb_one_worker.ops_monitor.tasks import enqueue_sync_alert_rules, override_ops_monitor
from jb_one_worker.ops_monitor.testing import FakeRulesWriter
from jb_one_worker.runtime import override_runtime
from jb_one_worker.settings import WorkerSettings
from tests.conftest import ClientFactory, create_user
from tests.incident_helpers import RULES_PATH, SILENCES, ops_configure, reset_ops
from tests.project_helpers import Actor, sign_in

pytestmark = pytest.mark.integration

RULES_FILE = "/rules-test/jb-one-alert-rules.yml"
PROMETHEUS_RULES = sorted(rule.code for rule in RULES if rule.source == "prometheus")


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await reset_ops(migrated_database)
    yield migrated_database
    await reset_ops(migrated_database)


async def _rules(database_url: str) -> list[AlertRule]:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            return list(await session.scalars(select(AlertRule).order_by(AlertRule.code)))
    finally:
        await engine.dispose()


@contextmanager
def ops_worker(
    database_url: str, redis_url: str, writer: FakeRulesWriter, prometheus: FakePrometheus
) -> Iterator[None]:
    """Celery eager＋假的規則檔寫入器與 Prometheus：API 排的同步在同一個請求裡跑完。"""
    settings = WorkerSettings(
        database_url=database_url,
        redis_url=redis_url,
        task_redis_key_prefix=f"jb-one-test:tasks:{uuid.uuid4().hex}",
    )
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        with (
            override_runtime(settings=settings),
            override_ops_monitor(
                writer=writer, prometheus=prometheus, config=OpsConfig(ops_rules_file=RULES_FILE)
            ),
        ):
            yield
    finally:
        celery_app.conf.task_always_eager = previous


def _parsed(content: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(content)
    return data


def _by_alert(content: str) -> dict[str, dict[str, Any]]:
    groups = _parsed(content)["groups"]
    return {rule["alert"]: rule for group in groups for rule in group["rules"]}


# ---- 規則檔產生（不經 API） ----


async def test_render_default_rules_is_valid_prometheus_yaml(db: str) -> None:
    content = render_prometheus_rules(await _rules(db))
    assert content.startswith(RULES_FILE_HEADER)
    rules = _by_alert(content)
    assert sorted(rules) == PROMETHEUS_RULES  # 內部事件規則不輸出
    for code, rule in rules.items():
        assert rule["labels"]["rule_code"] == code
        assert rule["labels"]["severity"] == RULES_BY_CODE[code].severity
        assert rule["labels"]["target"]
        assert "${" not in rule["expr"] and "${" not in rule["annotations"]["summary"]
        assert rule["annotations"]["description"] == RULES_BY_CODE[code].description
    assert rules["api_5xx_ratio"]["expr"].endswith("* 100 > 2")
    assert "[5m]" in rules["api_5xx_ratio"]["expr"]
    assert rules["api_5xx_ratio"]["for"] == "5m"
    assert (
        rules["service_unhealthy"]["labels"]["target"] == "{{ $labels.job }}/{{ $labels.instance }}"
    )
    assert rules["disk_usage"]["expr"].endswith("> 85")
    assert "for" not in rules["cost_anomaly"]  # for_minutes=0 不輸出
    assert "3 * (sum(increase(jb_one_ai_cost_twd_total[1d])) / 24)" in rules["cost_anomaly"]["expr"]


def test_render_without_enabled_rules_is_empty_group_list() -> None:
    content = render_prometheus_rules([])
    assert _parsed(content) == {"groups": []}


async def test_sync_writes_file_reloads_and_skips_when_unchanged(db: str) -> None:
    writer, prometheus = FakeRulesWriter(), FakePrometheus()
    engine = create_engine(db)
    factory = create_session_factory(engine)
    try:
        first = await sync_alert_rules(
            factory, writer=writer, prometheus=prometheus, path=RULES_FILE
        )
        assert (first.changed, first.reloaded, first.rules, first.status) == (
            True,
            True,
            len(PROMETHEUS_RULES),
            "reloaded",
        )
        assert prometheus.reloads == 1
        assert writer.files[RULES_FILE + MARKER_SUFFIX]

        same = await sync_alert_rules(
            factory, writer=writer, prometheus=prometheus, path=RULES_FILE
        )
        assert same.status == "unchanged" and prometheus.reloads == 1

        # 規則變了但 reload 失敗：檔案已寫，下一次同步（內容沒變）會重試 reload
        async with factory() as session:
            rule = await session.scalar(select(AlertRule).where(AlertRule.code == "queue_backlog"))
            assert rule is not None
            rule.enabled = False
            await session.commit()
        prometheus.reload_fail = True
        failed = await sync_alert_rules(
            factory, writer=writer, prometheus=prometheus, path=RULES_FILE
        )
        assert (failed.status, failed.changed, failed.rules) == (
            "reload_failed",
            True,
            len(PROMETHEUS_RULES) - 1,
        )
        assert "queue_backlog" not in _by_alert(writer.files[RULES_FILE])
        prometheus.reload_fail = False
        retried = await sync_alert_rules(
            factory, writer=writer, prometheus=prometheus, path=RULES_FILE
        )
        assert (retried.changed, retried.reloaded) == (False, True)
        assert prometheus.reloads == 2
    finally:
        await engine.dispose()


# ---- API ----


async def _admin(db: str, client: Any) -> Actor:
    return await sign_in(client, await create_user(db, roles=(IT_ADMIN,)))


async def test_list_rules(db: str, make_auth_client: ClientFactory) -> None:
    async with make_auth_client(configure=ops_configure()) as client:
        actor = await _admin(db, client)
        response = await actor.get(RULES_PATH)
    assert response.status_code == 200
    rules = {rule["code"]: rule for rule in response.json()["data"]}
    assert set(rules) == {rule.code for rule in RULES}
    assert len(rules) == 16  # P5-c #74 加 security_db_refresh_failed；P7-h #60 加應用層三條
    assert rules["security_db_refresh_failed"]["severity"] == "medium"
    backlog = rules["queue_backlog"]
    assert backlog["name"] == "佇列積壓"
    assert backlog["source"] == "prometheus"
    assert backlog["enabled"] is True
    assert backlog["thresholds"] == {"max_length": 20, "for_minutes": 10}
    assert [s["key"] for s in backlog["threshold_specs"]] == ["max_length", "for_minutes"]
    assert rules["backup_failed"]["source"] == "internal"
    assert rules["backup_failed"]["threshold_specs"] == []
    assert rules["task_stuck"]["thresholds"] == {"timeout_multiplier": 2}


async def test_patch_thresholds_triggers_rules_sync(
    db: str, redis_url: str, make_auth_client: ClientFactory
) -> None:
    writer, prometheus = FakeRulesWriter(), FakePrometheus()
    with ops_worker(db, redis_url, writer, prometheus):
        async with make_auth_client(
            configure=ops_configure(enqueue=enqueue_sync_alert_rules)
        ) as client:
            actor = await _admin(db, client)
            response = await actor.patch(
                f"{RULES_PATH}/api_5xx_ratio",
                {"thresholds": {"ratio_percent": 5, "for_minutes": 10}, "severity": "critical"},
            )
            assert response.status_code == 200, response.text
            data = response.json()["data"]
            assert data["rules_sync"] == "queued"
            assert data["rule"]["thresholds"] == {
                "ratio_percent": 5,
                "window_minutes": 5,
                "for_minutes": 10,
            }
            assert data["rule"]["severity"] == "critical"
            assert data["rule"]["updated_by"] == str(actor.id)

            rendered = _by_alert(writer.files[RULES_FILE])["api_5xx_ratio"]
            assert rendered["expr"].endswith("* 100 > 5")
            assert rendered["for"] == "10m"
            assert rendered["labels"]["severity"] == "critical"
            assert prometheus.reloads == 1

            disabled = await actor.post(f"{RULES_PATH}/api_5xx_ratio/disable", {})
            assert disabled.json()["data"]["rule"]["enabled"] is False
            assert "api_5xx_ratio" not in _by_alert(writer.files[RULES_FILE])
            assert prometheus.reloads == 2
            # 已經是停用：沒有變更、不寫稽核、不排同步
            again = await actor.post(f"{RULES_PATH}/api_5xx_ratio/disable", {})
            assert again.json()["data"]["rules_sync"] == "not_needed"
            enabled = await actor.post(f"{RULES_PATH}/api_5xx_ratio/enable", {})
            assert enabled.json()["data"]["rule"]["enabled"] is True
            assert "api_5xx_ratio" in _by_alert(writer.files[RULES_FILE])

            # 內部事件規則不經 Prometheus
            internal = await actor.patch(
                f"{RULES_PATH}/agent_consecutive_failures", {"thresholds": {"count": 5}}
            )
            assert internal.json()["data"]["rules_sync"] == "not_needed"
            assert prometheus.reloads == 3

    engine = create_async_engine(db)
    try:
        async with AsyncSession(engine) as session:
            actions = list(
                await session.scalars(
                    select(AuditLog.action)
                    .where(AuditLog.user_id == actor.id, AuditLog.action.like("ops.%"))
                    .order_by(AuditLog.created_at)
                )
            )
            detail = await session.scalar(
                select(AuditLog.details)
                .where(AuditLog.user_id == actor.id, AuditLog.action == "ops.alert_rule.updated")
                .order_by(AuditLog.created_at)
                .limit(1)
            )
    finally:
        await engine.dispose()
    assert actions == [
        "ops.alert_rule.updated",
        "ops.alert_rule.disabled",
        "ops.alert_rule.enabled",
        "ops.alert_rule.updated",
    ]
    assert detail is not None
    assert {"field": "thresholds.ratio_percent", "from": 2.0, "to": 5.0} in detail["changes"]
    assert {"field": "severity", "from": "high", "to": "critical"} in detail["changes"]


@pytest.mark.parametrize(
    ("code", "body", "message"),
    [
        ("api_5xx_ratio", {"thresholds": {"unknown": 1}}, "沒有閾值 unknown"),
        ("api_5xx_ratio", {"thresholds": {"ratio_percent": 0}}, "必須介於"),
        ("api_5xx_ratio", {"thresholds": {"ratio_percent": "5"}}, "必須是數字"),
        ("api_5xx_ratio", {"thresholds": {"ratio_percent": True}}, "必須是數字"),
        ("api_p95_latency", {"thresholds": {"p95_ms": 500.5}}, "必須是整數"),
        ("backup_failed", {"thresholds": {"count": 1}}, "沒有可調整的閾值"),
    ],
)
async def test_patch_rejects_invalid_thresholds(
    db: str, make_auth_client: ClientFactory, code: str, body: dict[str, Any], message: str
) -> None:
    async with make_auth_client(configure=ops_configure()) as client:
        actor = await _admin(db, client)
        response = await actor.patch(f"{RULES_PATH}/{code}", body)
    assert response.status_code == 422
    assert message in response.json()["error"]["message"]


async def test_patch_validation_and_unknown_rule(db: str, make_auth_client: ClientFactory) -> None:
    async with make_auth_client(configure=ops_configure()) as client:
        actor = await _admin(db, client)
        assert (await actor.patch(f"{RULES_PATH}/queue_backlog", {})).status_code == 422
        assert (
            await actor.patch(f"{RULES_PATH}/queue_backlog", {"severity": "urgent"})
        ).status_code == 422
        assert (
            await actor.patch(f"{RULES_PATH}/queue_backlog", {"description": "改說明"})
        ).status_code == 422
        assert (
            await actor.patch(f"{RULES_PATH}/no_such_rule", {"severity": "low"})
        ).status_code == 404
        assert (await actor.post(f"{RULES_PATH}/no_such_rule/enable", {})).status_code == 404


async def test_queue_unavailable_reports_failed_sync(
    db: str, make_auth_client: ClientFactory
) -> None:
    def broken() -> None:
        raise ConnectionError("redis down")

    async with make_auth_client(configure=ops_configure(enqueue=broken)) as client:
        actor = await _admin(db, client)
        response = await actor.patch(
            f"{RULES_PATH}/queue_backlog", {"thresholds": {"max_length": 50}}
        )
    assert response.status_code == 200
    assert response.json()["data"]["rules_sync"] == "failed"
    assert response.json()["data"]["rule"]["thresholds"]["max_length"] == 50


# ---- 靜音時段 ----


async def test_silence_crud(db: str, make_auth_client: ClientFactory) -> None:
    now = datetime.now(UTC)
    async with make_auth_client(configure=ops_configure()) as client:
        actor = await _admin(db, client)
        created = await actor.post(
            SILENCES,
            {
                "rule_code": "disk_usage",
                "starts_at": (now + timedelta(hours=1)).isoformat(),
                "ends_at": (now + timedelta(hours=3)).isoformat(),
                "reason": "擴充磁碟",
            },
        )
        assert created.status_code == 201, created.text
        silence = created.json()["data"]
        assert silence["active"] is False  # 還沒開始
        assert silence["created_by"] == str(actor.id)
        silence_id = silence["id"]

        listed = await actor.get(SILENCES)
        assert [s["id"] for s in listed.json()["data"]] == [silence_id]
        assert (await actor.get(SILENCES, rule_code="queue_backlog")).json()["data"] == []
        rule = next(
            r for r in (await actor.get(RULES_PATH)).json()["data"] if r["code"] == "disk_usage"
        )
        assert [s["id"] for s in rule["silences"]] == [silence_id]

        updated = await actor.patch(
            f"{SILENCES}/{silence_id}",
            {"starts_at": (now - timedelta(minutes=1)).isoformat(), "reason": "提早開始"},
        )
        assert updated.status_code == 200
        assert updated.json()["data"]["active"] is True
        assert updated.json()["data"]["reason"] == "提早開始"

        deleted = await actor.delete(f"{SILENCES}/{silence_id}")
        assert deleted.status_code == 200
        assert deleted.json()["data"]["id"] == silence_id
        assert (await actor.get(SILENCES)).json()["data"] == []
        assert (await actor.delete(f"{SILENCES}/{silence_id}")).status_code == 404
        assert (await actor.patch(f"{SILENCES}/{uuid.uuid4()}", {"reason": "x"})).status_code == 404


@pytest.mark.parametrize(
    ("starts", "ends", "message"),
    [
        (timedelta(hours=2), timedelta(hours=1), "結束時間必須晚於開始時間"),
        (timedelta(hours=-3), timedelta(hours=-1), "結束時間必須在未來"),
        (timedelta(0), timedelta(days=40), "靜音時段最長 31 天"),
    ],
)
async def test_silence_validation(
    db: str, make_auth_client: ClientFactory, starts: timedelta, ends: timedelta, message: str
) -> None:
    now = datetime.now(UTC)
    async with make_auth_client(configure=ops_configure()) as client:
        actor = await _admin(db, client)
        response = await actor.post(
            SILENCES,
            {
                "rule_code": "disk_usage",
                "starts_at": (now + starts).isoformat(),
                "ends_at": (now + ends).isoformat(),
                "reason": "測試",
            },
        )
    assert response.status_code == 422
    assert response.json()["error"]["message"] == message


async def test_silence_for_unknown_rule_is_404(db: str, make_auth_client: ClientFactory) -> None:
    now = datetime.now(UTC)
    async with make_auth_client(configure=ops_configure()) as client:
        actor = await _admin(db, client)
        response = await actor.post(
            SILENCES,
            {
                "rule_code": "no_such_rule",
                "starts_at": now.isoformat(),
                "ends_at": (now + timedelta(hours=1)).isoformat(),
                "reason": "測試",
            },
        )
    assert response.status_code == 404
