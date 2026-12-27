"""正式發布後的觀察期與應用健康檢查（P7-h #60）：`jb_one_worker.observation`。

真 PostgreSQL／Redis＋runtime ASGI；程式碼服務 container 用 `FakeContainerRuntime`（可依 image
digest 讓健康檢查失敗、可模擬 container 停掉）；sandbox 的服務探測與重啟在程序內直接執行。

涵蓋：正式發布成功開始觀察期、期滿通過；服務連續不健康 → 自動回復上一版（triggered_by
maintenance、rollback_reason 以 observation 開頭、通知 Project owner 與 IT Admin、稽核）；
rollback_safe=false 與第一次發布只開 critical 異常不回復；連不上 runtime 算「不明」；
正式版本被改變時 superseded；觀察期以外服務連續失敗建立 code_service_unhealthy、恢復時標記；
白名單動作 restart_code_service 經 sandbox 重啟並驗證；restore_test_environment 回復測試環境。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models import (
    AppVersion,
    Deployment,
    DeploymentObservation,
    Incident,
    Notification,
    OpsSetting,
)
from app.services.alert_rule_catalog import (
    APP_OBSERVATION_FAILED,
    CODE_SERVICE_UNHEALTHY,
)
from jb_one_worker import observation
from jb_one_worker.deploy_runtime import DeployResources, open_deploy_resources
from jb_one_worker.observation import TickReport, observe_once
from jb_one_worker.production import ProductionHealthStep
from tests.incident_helpers import reset_ops
from tests.production_helpers import (
    API,
    PROD_KEY,
    SERVICE,
    World,
    digest,
    inline_service_restart,
    world,
)
from tests.runtime_helpers import runtime_db

pytestmark = pytest.mark.integration

__all__ = ["runtime_db", "world"]


@pytest.fixture(autouse=True)
async def _setup(
    monkeypatch: pytest.MonkeyPatch, runtime_db: Any, world: World
) -> AsyncIterator[None]:
    monkeypatch.setattr(ProductionHealthStep, "retry_interval_seconds", 0.0)
    monkeypatch.setattr(observation, "PROBE_POLL_SECONDS", 0.01)
    # 觀察期的預設值（ops_settings 沒設定時讀環境變數）：連續 2 次失敗就處理
    monkeypatch.setenv("PROD_OBSERVATION_FAILURE_THRESHOLD", "2")
    monkeypatch.setenv("PROD_OBSERVATION_MINUTES", "10")
    await reset_ops(runtime_db.database_url)
    # 每一輪會檢查所有已發布的應用：其他測試留下的應用不要算進來
    from app.models import Application

    await _execute(
        world,
        update(Application)
        .where(Application.id != world.application_id)
        .values(current_version_id=None),
    )
    await _execute(
        world,
        update(DeploymentObservation)
        .where(DeploymentObservation.status == "observing")
        .values(status="superseded"),
    )
    await world.set_secret(PROD_KEY, environment="production")
    yield
    engine = create_async_engine(runtime_db.database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(delete(OpsSetting))
    finally:
        await engine.dispose()


@asynccontextmanager
async def _resources(world: World) -> AsyncIterator[DeployResources]:
    with world.worker():
        async with open_deploy_resources() as resources:
            await resources.redis.delete(observation.LOCK_KEY)
            yield resources


async def _tick(
    world: World, *, minutes: float = 1.0, resources: DeployResources | None = None
) -> TickReport:
    moment = datetime.now(UTC) + timedelta(minutes=minutes)
    if resources is not None:
        return await observe_once(resources, now=moment, probe_wait_seconds=2.0)
    async with _resources(world) as opened:
        return await observe_once(opened, now=moment, probe_wait_seconds=2.0)


async def _scalars(world: World, statement: Any) -> list[Any]:
    engine = create_async_engine(world.url)
    try:
        async with AsyncSession(engine) as session:
            return list((await session.scalars(statement)).all())
    finally:
        await engine.dispose()


async def _observations(world: World) -> list[DeploymentObservation]:
    rows: list[DeploymentObservation] = await _scalars(
        world,
        select(DeploymentObservation)
        .where(DeploymentObservation.application_id == world.application_id)
        .order_by(DeploymentObservation.created_at),
    )
    return rows


async def _execute(world: World, statement: Any) -> None:
    engine = create_async_engine(world.url)
    try:
        async with engine.begin() as conn:
            await conn.execute(statement)
    finally:
        await engine.dispose()


async def _incidents(world: World, rule_code: str) -> list[Incident]:
    rows: list[Incident] = await _scalars(
        world,
        select(Incident)
        .where(Incident.rule_code == rule_code, Incident.application_id == world.application_id)
        .order_by(Incident.created_at),
    )
    return rows


async def _notifications(world: World, user_id: uuid.UUID) -> list[str]:
    rows: list[Notification] = await _scalars(
        world,
        select(Notification)
        .where(Notification.user_id == user_id)
        .order_by(Notification.created_at),
    )
    return [row.title for row in rows]


async def _acknowledge(world: World, incident_id: uuid.UUID) -> None:
    response = await world.it_admin.post(f"{API}/ops/incidents/{incident_id}/acknowledge", {})
    assert response.status_code == 200, response.text


def _container(world: World, seed: str) -> str:
    return next(
        name
        for name, container in world.containers.containers.items()
        if container.labels.get("jb-one.image-digest") == digest(seed)
    )


@contextmanager
def _unhealthy(world: World, seed: str) -> Iterator[None]:
    world.containers.bad_digests.add(digest(seed))
    try:
        yield
    finally:
        world.containers.bad_digests.discard(digest(seed))


# ---- 觀察期 ----


async def test_release_starts_observation_and_passes_after_window(world: World) -> None:
    v1 = await world.version(service_seed="v1")
    deployment = await world.deploy(v1)
    assert deployment.status == "succeeded", deployment.log
    [row] = await _observations(world)
    assert row.status == "observing" and row.deployment_id == deployment.id
    assert row.previous_version_id is None and row.failure_threshold == 2
    assert row.ends_at - row.started_at == timedelta(minutes=10)
    [started] = await world.audits("application.observation_started")
    assert started["minutes"] == 10 and started["deployment_id"] == str(deployment.id)

    report = await _tick(world, minutes=1)
    assert report.observed == 1 and report.results == {"continue": 1}
    [row] = await _observations(world)
    assert row.status == "observing" and row.checks == 1 and row.consecutive_failures == 0
    assert row.last_check["healthy"] is True
    assert row.last_check["services"][SERVICE]["ok"] is True

    report = await _tick(world, minutes=11)
    assert report.results == {"passed": 1}
    [row] = await _observations(world)
    assert row.status == "passed" and row.finished_at is not None
    [finished] = await world.audits("application.observation_finished")
    assert finished["result"] == "passed" and finished["checks"] == 2


async def test_unhealthy_service_rolls_back_to_previous_version(world: World) -> None:
    v1 = await world.version(service_seed="v1")
    await world.deploy(v1)
    v2 = await world.version(service_seed="v2")
    second = await world.deploy(v2)
    assert second.status == "succeeded", second.log
    first_obs, second_obs = await _observations(world)
    assert first_obs.status == "superseded" and second_obs.status == "observing"
    assert second_obs.previous_version_id == v1

    with _unhealthy(world, "v2"):
        report = await _tick(world, minutes=1)
        assert report.results == {"continue": 1}
        [*_, row] = await _observations(world)
        assert row.consecutive_failures == 1 and row.last_check["healthy"] is False
        report = await _tick(world, minutes=2)
    assert report.results == {"rolled_back": 1}

    application, deployments = await world.load()
    assert application.current_version_id == v1
    rollback = deployments[-1]
    assert rollback.status == "succeeded" and rollback.triggered_by == "maintenance"
    assert rollback.rollback_from == v2 and rollback.deployed_by is None
    assert rollback.rollback_reason is not None
    assert rollback.rollback_reason.startswith("observation：")
    assert "連續 2 次失敗" in rollback.rollback_reason
    [*_, row] = await _observations(world)
    assert row.status == "rolled_back" and row.rollback_deployment_id == rollback.id
    # 回復本身不再開始觀察期
    assert len(await _observations(world)) == 2

    for actor in (world.owner, world.it_admin):
        titles = await _notifications(world, actor.id)
        assert any("觀察期自動回復完成" in title for title in titles), titles
    finished = await world.audits("application.observation_finished")
    assert [entry["result"] for entry in finished] == ["rolled_back"]
    assert finished[0]["rollback_deployment_id"] == str(rollback.id)
    [rolled] = await world.audits("application.production_rolled_back")
    assert rolled["triggered_by"] == "maintenance"


async def test_destructive_version_only_alerts(world: World) -> None:
    v1 = await world.version(service_seed="v1")
    await world.deploy(v1)
    v2 = await world.version(service_seed="v2")
    await world.deploy(v2)
    await _execute(world, update(AppVersion).where(AppVersion.id == v2).values(rollback_safe=False))

    with _unhealthy(world, "v2"):
        await _tick(world, minutes=1)
        report = await _tick(world, minutes=2)
    assert report.results == {"alerted": 1}
    application, deployments = await world.load()
    assert application.current_version_id == v2  # 沒有回復
    assert all(d.triggered_by != "maintenance" for d in deployments)
    [*_, row] = await _observations(world)
    assert row.status == "alerted" and row.incident_id is not None
    assert "rollback_safe=false" in (row.reason or "")
    [incident] = await _incidents(world, APP_OBSERVATION_FAILED)
    assert incident.severity == "critical" and incident.id == row.incident_id
    assert incident.target == f"production/{world.code}"
    for actor in (world.owner, world.it_admin):
        assert any("［觀察期失敗］" in t for t in await _notifications(world, actor.id))


async def test_first_publish_cannot_roll_back(world: World) -> None:
    v1 = await world.version(service_seed="v1")
    await world.deploy(v1)
    with _unhealthy(world, "v1"):
        await _tick(world, minutes=1)
        report = await _tick(world, minutes=2)
    assert report.results == {"alerted": 1}
    [row] = await _observations(world)
    assert row.status == "alerted" and "第一次發布" in (row.reason or "")
    application, _ = await world.load()
    assert application.current_version_id == v1


async def test_runtime_unreachable_is_unknown(world: World) -> None:
    v1 = await world.version(service_seed="v1")
    await world.deploy(v1)

    @asynccontextmanager
    async def broken() -> AsyncIterator[httpx.AsyncClient]:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(refuse), base_url="http://runtime"
        ) as client:
            yield client

    async with _resources(world) as resources:
        resources.client_factory = broken
        for minutes in (1, 2, 3):
            report = await _tick(world, minutes=minutes, resources=resources)
            assert report.results == {"continue": 1}
    [row] = await _observations(world)
    assert row.status == "observing" and row.checks == 0 and row.consecutive_failures == 0
    assert row.last_check["runtime"]["ok"] is None and row.last_checked_at is None


async def test_observation_superseded_when_version_changes(world: World) -> None:
    v1 = await world.version(service_seed="v1")
    await world.deploy(v1)
    v2 = await world.version(service_seed="v2")
    await world.deploy(v2)
    rollback = await world.rollback(v1, reason="手動切回")
    assert rollback.status == "succeeded", rollback.log
    report = await _tick(world, minutes=1)
    assert report.results == {"superseded": 1}
    [*_, row] = await _observations(world)
    assert row.status == "superseded" and "正式版本已被" in (row.reason or "")


async def test_observation_minutes_zero_disables(world: World) -> None:
    await _execute(
        world,
        insert(OpsSetting).values(key="observation", value={"minutes": 0, "failure_threshold": 2}),
    )
    v1 = await world.version(service_seed="v1")
    await world.deploy(v1)
    assert await _observations(world) == []


# ---- 觀察期以外：應用健康檢查與白名單動作 ----


async def _published_without_observation(world: World) -> uuid.UUID:
    v1 = await world.version(service_seed="v1")
    await world.deploy(v1)
    await _tick(world, minutes=11)  # 觀察期結束
    [row] = await _observations(world)
    assert row.status == "passed"
    return v1


async def test_stopped_service_reports_incident_and_recovers(world: World) -> None:
    await _published_without_observation(world)
    name = _container(world, "v1")
    world.containers.stop(name)
    for minutes in (12, 13):
        report = await _tick(world, minutes=minutes)
        assert report.incidents == 0
    report = await _tick(world, minutes=14)  # 規則預設連續 3 次
    assert report.incidents == 1
    [incident] = await _incidents(world, CODE_SERVICE_UNHEALTHY)
    assert incident.target == f"production/{world.code}/{SERVICE}"
    assert incident.severity == "high" and incident.status == "open"
    await _tick(world, minutes=15)  # 同一段失敗只合併 last_seen
    [incident] = await _incidents(world, CODE_SERVICE_UNHEALTHY)
    assert incident.occurrence_count == 1

    await world.containers.restart(name)
    await _tick(world, minutes=16)
    [incident] = await _incidents(world, CODE_SERVICE_UNHEALTHY)
    assert incident.source_recovered_at is not None and incident.status == "open"


async def test_restart_code_service_action_restarts_and_verifies(world: World) -> None:
    await _published_without_observation(world)
    name = _container(world, "v1")
    world.containers.stop(name)
    for minutes in (12, 13, 14):
        await _tick(world, minutes=minutes)
    [incident] = await _incidents(world, CODE_SERVICE_UNHEALTHY)

    world.app.state.dispatch_service_restart = inline_service_restart
    world.app.state.remediation_wait_seconds = 3
    await _acknowledge(world, incident.id)
    with world.worker():
        response = await world.it_admin.post(
            f"{API}/ops/incidents/{incident.id}/actions",
            {"action_code": "restart_code_service", "note": "故障演練"},
        )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["action"]["status"] == "succeeded", data["action"]
    assert data["action"]["target"] == f"production/{world.code}/{SERVICE}"
    assert data["action"]["precheck"]["details"]["container"] == name
    assert data["incident"]["status"] == "resolved"
    assert world.containers.restarted == [name]
    assert world.containers.containers[name].running


async def test_restart_code_service_precheck_rejects_unknown_service(world: World) -> None:
    await _published_without_observation(world)
    name = _container(world, "v1")
    world.containers.stop(name)
    for minutes in (12, 13, 14):
        await _tick(world, minutes=minutes)
    [incident] = await _incidents(world, CODE_SERVICE_UNHEALTHY)
    world.app.state.dispatch_service_restart = inline_service_restart
    await _acknowledge(world, incident.id)
    with world.worker():
        response = await world.it_admin.post(
            f"{API}/ops/incidents/{incident.id}/actions",
            {"action_code": "restart_code_service", "target": f"production/{world.code}/nope"},
        )
    assert response.status_code == 200, response.text
    action = response.json()["data"]["action"]
    assert action["status"] == "precheck_failed"
    assert "沒有這個程式碼服務" in action["precheck"]["summary"]
    assert world.containers.restarted == []


async def test_restore_test_environment_action(world: World) -> None:
    from app.services.incidents import IncidentSignal, report_incident
    from jb_one_worker._async import run_sync
    from jb_one_worker.deploy_flow import run_deployment_flow

    v1 = await world.version()
    v2 = await world.version()
    # v1 曾在測試環境部署成功（目前的測試版本），v2 部署失敗
    await _execute(
        world,
        update(AppVersion).where(AppVersion.id == v1).values(status="deployed"),
    )
    engine = create_async_engine(world.url)
    try:
        async with AsyncSession(engine) as session:
            session.add_all(
                [
                    Deployment(
                        application_id=world.application_id,
                        app_version_id=v1,
                        environment="test",
                        status="succeeded",
                        triggered_by="user",
                    ),
                ]
            )
            await session.commit()
            session.add(
                Deployment(
                    application_id=world.application_id,
                    app_version_id=v2,
                    environment="test",
                    status="failed",
                    triggered_by="agent",
                )
            )
            await session.commit()
            outcome = await report_incident(
                session,
                IncidentSignal(
                    rule_code="app_unhealthy",
                    target=f"test/{world.code}",
                    title="測試環境部署失敗",
                    application_id=world.application_id,
                ),
            )
            assert outcome.incident is not None
            incident_id = outcome.incident.id
            await session.commit()
    finally:
        await engine.dispose()
    from app.models import Application

    await _execute(
        world,
        update(Application)
        .where(Application.id == world.application_id)
        .values(test_version_id=v1),
    )

    deployed: list[str] = []

    def enqueue(deployment_id: uuid.UUID) -> None:
        deployed.append(run_sync(run_deployment_flow(deployment_id)))

    world.app.state.enqueue_deployment = enqueue
    world.app.state.remediation_wait_seconds = 3
    await _acknowledge(world, incident_id)
    with world.worker():
        response = await world.it_admin.post(
            f"{API}/ops/incidents/{incident_id}/actions",
            {"action_code": "restore_test_environment", "target": world.code},
        )
    assert response.status_code == 200, response.text
    action = response.json()["data"]["action"]
    assert action["status"] == "succeeded", action
    assert action["precheck"]["details"]["target_version"] == 1
    assert deployed == ["succeeded"]
    _, deployments = await world.load()
    redeploy = deployments[-1]
    assert redeploy.environment == "test" and redeploy.triggered_by == "maintenance"
    assert redeploy.app_version_id == v1 and redeploy.status == "succeeded"


async def test_fault_drill_stopped_service_is_fixed_by_maintenance_agent(
    world: World, redis_url: str, tmp_path: Any
) -> None:
    """故障演練一（PHASE_7_REPORT）：停掉程式碼服務 → 偵測 → A12 診斷 → restart_code_service。"""
    import time as clock

    from jb_one_llm.testing import FakeProvider
    from jb_one_worker.ops_monitor.monitor import schedule_diagnoses
    from jb_one_worker.runtime import open_resources
    from tests.maintenance_helpers import (
        diagnosis_step,
        maintenance_env,
        reset_maintenance,
        set_a12,
    )

    await _published_without_observation(world)
    name = _container(world, "v1")
    started = clock.monotonic()
    world.containers.stop(name)
    ticks = 0
    while not await _incidents(world, CODE_SERVICE_UNHEALTHY):
        ticks += 1
        await _tick(world, minutes=11 + ticks)
        assert ticks < 10
    [incident] = await _incidents(world, CODE_SERVICE_UNHEALTHY)
    target = f"production/{world.code}/{SERVICE}"
    fake = FakeProvider(
        [
            diagnosis_step(
                diagnosis={
                    "category": "application",
                    "root_cause": "程式碼服務的 container 停止，health_path 連不上",
                    "evidence": [
                        {"source": "incident", "detail": "code_service_unhealthy 連續 3 次"}
                    ],
                    "impact": "應用的報表功能無法使用",
                    "confidence": 0.8,
                    "summary": "服務 container 停止，重啟即可",
                },
                recommended_actions=[
                    {
                        "action_code": "restart_code_service",
                        "target": target,
                        "reason": "container 停止，重啟同一版本",
                    }
                ],
            )
        ]
    )
    await set_a12(world.url, status="enabled")
    try:
        with (
            world.worker(),
            maintenance_env(
                fake,
                database_url=world.url,
                redis_url=redis_url,
                attachment_root=tmp_path,
                dispatch_service_restart=inline_service_restart,
                action_wait_seconds=3,
            ),
        ):
            async with open_resources() as resources:
                assert await schedule_diagnoses(resources) >= 1
    finally:
        await reset_maintenance(world.url)
    elapsed = clock.monotonic() - started
    [incident] = await _incidents(world, CODE_SERVICE_UNHEALTHY)
    assert incident.status == "resolved", incident.diagnosis
    assert incident.diagnosis is not None
    [executed] = incident.diagnosis["executed_actions"]
    assert executed["action_code"] == "restart_code_service" and executed["status"] == "succeeded"
    assert executed["triggered_by"] == "agent" and executed["target"] == target
    assert world.containers.restarted == [name] and world.containers.containers[name].running
    # 偵測需要的輪數（真環境每輪 PROD_OBSERVATION_INTERVAL_SECONDS＝60 秒）
    assert ticks == 3
    print(f"fault-drill-1: ticks={ticks} elapsed_seconds={elapsed:.2f}")
