"""正式發布後的觀察期與應用層健康檢查（P7-h #60；ADR-0008、ADR-0020）。

**觀察期**：正式發布（`rollback_from` 為 NULL 的正式部署）成功後，`production_release` 的收尾掛勾
呼叫 `start_observation` 建一筆 `deployment_observations`（`observing`，期間＝維運設定的
`observation.minutes`，預設 10 分鐘；0＝不觀察）。之後每一輪（`observe_once`）：

```
observing ──（正式版本已被其他發布或回復改變）──────────────→ superseded
    │ 每一輪：runtime 應用健康＋各程式碼服務健康
    ├─ 健康 → 連續失敗歸零；期滿 → passed
    ├─ 不健康 → 連續失敗＋1；達 failure_threshold：
    │     ├─ 版本 rollback_safe 而且有上一版 → rollback_production(triggered_by="maintenance")
    │     │     ├─ 成功 → rolled_back（Project owner 與 IT Admin 收到回復通知）
    │     │     └─ 失敗 → rollback_failed＋critical 異常 app_observation_failed
    │     └─ rollback_safe=false（破壞性變更）或第一次發布 → alerted＋critical 異常（不回復）
    ├─ 不明（連不上 runtime、sandbox-worker 沒回探測結果）→ 這一輪不算
    └─ 期滿時一次有效檢查都沒有 → 延長一個觀察期長度；仍然沒有 → alerted＋critical 異常
```

- 「健康」：runtime 回 `status=ok`、`query_ok`、`schema_version_id` 是觀察中的版本；每個服務的
  health_path 回 2xx。連不上 runtime 本身（`RUNTIME_UNAVAILABLE`，平台層故障，由 `service_unhealthy`
  告警處理）與探測沒有結果都算「不明」，不會因為平台重啟而把正常的發布回復掉。
- 回復的原因（`deployments.rollback_reason`）以 `observation：` 開頭；稽核
  `application.observation_started`／`application.observation_finished`（結果、檢查次數、失敗次數、
  回復部署、異常）。回復本身的稽核、`deployment.rolled_back` 平台事件、通知與發布申請改
  `rolled_back` 沿用 P5-e2（`production_release._after_rollback`）。

**應用健康檢查**（觀察期以外）：同一輪也檢查其他已發布應用（`current_version_id` 有值）的
正式環境；同一個元件連續失敗達規則門檻（預設 3 次）建立異常——runtime 失敗 `app_unhealthy`
（目標 `production/<code>`）、服務失敗 `code_service_unhealthy`（目標
`production/<code>/<服務>`，白名單動作 `restart_code_service` 可處理）；恢復時標「來源已恢復」。
連續失敗次數記在 Redis（`jb-one:app-health:<code>:...`）。

**指標**：`jb_one_app_health{app, component}`（1 健康、0 不健康；component 是 `runtime`
或服務名稱）。

**誰執行**：ops-worker 的 beat 每 `PROD_OBSERVATION_INTERVAL_SECONDS`（預設 60）排一次
`jb_one.observe_production` 到 `agents` 佇列，由一般 worker 執行（它有呼叫 runtime 內部介面與
執行回復部署需要的設定；ops-worker 沒有）。服務的健康探測派到 sandbox 佇列（只有 sandbox-worker
連得到 code-services 網路），等最多 `PROBE_WAIT_SECONDS`。同一時間只會有一輪（Redis 鎖）；
有正式部署進行中的應用這一輪略過。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from urllib.parse import urlsplit

from prometheus_client import Gauge
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.ops_config import OpsConfig, load_ops_config
from app.models import Application, AppVersion, Deployment, DeploymentObservation
from app.schemas.common import ErrorCode
from app.services import incidents as incident_svc
from app.services.alert_rule_catalog import (
    APP_OBSERVATION_FAILED,
    APP_UNHEALTHY,
    CODE_SERVICE_UNHEALTHY,
)
from app.services.internal_incidents import (
    failure_threshold,
    recover_app_health,
    report_app_health,
)
from app.services.notifications import NotificationMessage
from app.services.ops_settings import load_observation
from app.services.release_events import (
    RELEASE_CATEGORY,
    application_releases_link,
    it_admin_ids,
    notify,
    project_owner_ids,
)
from jb_one_worker.deploy_flow import write_audit
from jb_one_worker.deploy_runtime import DeployResources
from jb_one_worker.deploys import RuntimeCallError
from jb_one_worker.service_deploys import result_key

logger = get_logger(__name__)

PRODUCTION: Final = "production"
LOCK_KEY = "jb-one:observation:lock"
LOCK_TTL_SECONDS = 1800
HEALTH_KEY_PREFIX = "jb-one:app-health"
HEALTH_KEY_TTL_SECONDS = 24 * 3600
PROBE_WAIT_SECONDS = 20.0
PROBE_TIMEOUT_SECONDS = 5.0
PROBE_POLL_SECONDS = 0.5
RUNTIME_TIMEOUT_SECONDS = 10.0
RUNTIME_CONCURRENCY = 8
REASON_PREFIX = "observation"
_IN_PROGRESS = ("queued", "running")

APP_HEALTH = Gauge(
    "jb_one_app_health",
    "已發布應用的正式環境健康（1 健康、0 不健康；component：runtime 或程式碼服務名稱）",
    ["app", "component"],
    multiprocess_mode="mostrecent",
)

# 狀態機的動作
CONTINUE = "continue"
PASSED = "passed"
ROLLBACK = "rollback"
ALERT = "alert"


def _now() -> datetime:
    return datetime.now(UTC)


# ---- 健康檢查的對象與結果 ----


@dataclass(frozen=True)
class ServiceTarget:
    service: str
    container_name: str
    port: int
    health_path: str


@dataclass(frozen=True)
class WatchedApp:
    application_id: uuid.UUID
    code: str
    name: str
    project_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    services: tuple[ServiceTarget, ...] = ()


@dataclass(frozen=True)
class HealthCheck:
    """一輪檢查的結果；`None` 是「不明」（不算成功也不算失敗）。"""

    runtime_ok: bool | None
    runtime_detail: str
    services: dict[str, tuple[bool | None, str]] = field(default_factory=dict)

    @property
    def healthy(self) -> bool | None:
        """任何元件失敗＝False；沒有失敗但有元件沒結果＝None（不明）；全部有結果且健康＝True。"""
        if self.runtime_ok is False or any(ok is False for ok, _ in self.services.values()):
            return False
        if self.runtime_ok is None or any(ok is None for ok, _ in self.services.values()):
            return None
        return True

    def problems(self) -> list[str]:
        found = [] if self.runtime_ok is not False else [f"runtime：{self.runtime_detail}"]
        found += [
            f"{name}：{detail}" for name, (ok, detail) in self.services.items() if ok is False
        ]
        return found

    def as_json(self) -> dict[str, Any]:
        return {
            "healthy": self.healthy,
            "runtime": {"ok": self.runtime_ok, "detail": self.runtime_detail},
            "services": {
                name: {"ok": ok, "detail": detail} for name, (ok, detail) in self.services.items()
            },
        }


# ---- 狀態機（純函式） ----


@dataclass(frozen=True)
class Counters:
    checks: int = 0
    failures: int = 0
    consecutive_failures: int = 0


@dataclass(frozen=True)
class Decision:
    action: str  # continue／passed／rollback／alert
    counters: Counters
    reason: str = ""


def decide(
    counters: Counters,
    healthy: bool | None,
    *,
    now: datetime,
    ends_at: datetime,
    threshold: int,
    rollback_safe: bool,
    has_previous: bool,
    started_at: datetime | None = None,
) -> Decision:
    """觀察期的一輪：先把這一輪的結果算進計數，再決定繼續、通過、回復或只開異常。

    期滿時一次有效的檢查都沒有（全部不明）不算通過：延長一個觀察期長度再等，還是沒有就只開異常。
    """
    if healthy is True:
        counters = Counters(counters.checks + 1, counters.failures, 0)
    elif healthy is False:
        counters = Counters(
            counters.checks + 1, counters.failures + 1, counters.consecutive_failures + 1
        )
    if counters.consecutive_failures >= threshold:
        if not has_previous:
            return Decision(ALERT, counters, "第一次發布，沒有上一版可以回復")
        if not rollback_safe:
            return Decision(ALERT, counters, "版本含破壞性變更（rollback_safe=false），不自動回復")
        return Decision(ROLLBACK, counters)
    if now >= ends_at:
        if counters.checks > 0:
            return Decision(PASSED, counters)
        grace_end = ends_at + (ends_at - started_at) if started_at is not None else ends_at
        if now < grace_end:
            return Decision(CONTINUE, counters)
        return Decision(
            ALERT,
            counters,
            "觀察期內沒有任何一次有效的健康檢查（runtime 與服務探測都沒有結果），"
            "無法確認新版本健康",
        )
    return Decision(CONTINUE, counters)


# ---- 觀察期開始 ----


async def _previous_version(session: AsyncSession, deployment: Deployment) -> uuid.UUID | None:
    """這次發布之前正式環境跑的版本：之前最後一筆成功、版本不同的正式部署。"""
    previous: uuid.UUID | None = await session.scalar(
        select(Deployment.app_version_id)
        .where(
            Deployment.application_id == deployment.application_id,
            Deployment.environment == PRODUCTION,
            Deployment.status == "succeeded",
            Deployment.app_version_id != deployment.app_version_id,
            Deployment.created_at < deployment.created_at,
        )
        .order_by(Deployment.created_at.desc(), Deployment.id.desc())
        .limit(1)
    )
    return previous


async def start_observation(
    resources: DeployResources,
    deployment_id: uuid.UUID,
    *,
    config: OpsConfig | None = None,
    now: datetime | None = None,
) -> uuid.UUID | None:
    """正式發布成功後開始觀察期；不需要觀察（回復部署、沒成功、觀察期設 0）回 None。"""
    moment = now or _now()
    async with resources.session_factory() as session:
        deployment = await session.get(Deployment, deployment_id, populate_existing=True)
        if (
            deployment is None
            or deployment.environment != PRODUCTION
            or deployment.status != "succeeded"
            or deployment.rollback_from is not None
        ):
            return None
        settings = await load_observation(session, config or load_ops_config())
        if settings.minutes <= 0:
            return None
        previous = await _previous_version(session, deployment)
        stale = await session.scalars(
            select(DeploymentObservation)
            .where(
                DeploymentObservation.application_id == deployment.application_id,
                DeploymentObservation.status == "observing",
            )
            .with_for_update()
        )
        replaced = []
        for old in stale:
            old.status = "superseded"
            old.finished_at = moment
            old.reason = "新的正式發布開始了觀察期"
            replaced.append(old.id)
        await session.flush()
        observation = DeploymentObservation(
            application_id=deployment.application_id,
            deployment_id=deployment.id,
            app_version_id=deployment.app_version_id,
            previous_version_id=previous,
            status="observing",
            started_at=moment,
            ends_at=moment + timedelta(minutes=settings.minutes),
            failure_threshold=settings.failure_threshold,
        )
        session.add(observation)
        await session.commit()
        observation_id, application_id = observation.id, deployment.application_id
        details = {
            "observation_id": observation_id,
            "deployment_id": deployment_id,
            "app_version_id": deployment.app_version_id,
            "previous_version_id": previous,
            "minutes": settings.minutes,
            "failure_threshold": settings.failure_threshold,
            "superseded": replaced,
        }
    await write_audit(resources, "application.observation_started", application_id, None, details)
    logger.info(
        "observation_started",
        application_id=str(application_id),
        deployment_id=str(deployment_id),
        minutes=settings.minutes,
    )
    return observation_id


# ---- 一輪檢查 ----


@dataclass
class TickReport:
    skipped: bool = False
    apps: int = 0
    observed: int = 0
    results: dict[str, int] = field(default_factory=dict)
    incidents: int = 0

    def count(self, result: str) -> None:
        self.results[result] = self.results.get(result, 0) + 1


async def _watched_apps(session: AsyncSession) -> tuple[list[WatchedApp], set[uuid.UUID]]:
    """已發布的應用（含目前版本的服務位址）與有正式部署進行中的應用。"""
    apps: list[WatchedApp] = []
    rows = (
        await session.execute(
            select(Application, AppVersion.version)
            .join(AppVersion, AppVersion.id == Application.current_version_id)
            .order_by(Application.code)
        )
    ).all()
    for application, version in rows:
        assert application.current_version_id is not None  # noqa: S101 - join 條件
        plan = await session.scalar(
            select(Deployment.plan)
            .where(
                Deployment.application_id == application.id,
                Deployment.environment == PRODUCTION,
                Deployment.app_version_id == application.current_version_id,
                Deployment.status == "succeeded",
            )
            .order_by(Deployment.created_at.desc(), Deployment.id.desc())
            .limit(1)
        )
        apps.append(
            WatchedApp(
                application_id=application.id,
                code=application.code,
                name=application.name,
                project_id=application.project_id,
                version_id=application.current_version_id,
                version=int(version),
                services=_service_targets(plan or {}),
            )
        )
    busy = set(
        await session.scalars(
            select(Deployment.application_id).where(
                Deployment.environment == PRODUCTION, Deployment.status.in_(_IN_PROGRESS)
            )
        )
    )
    return apps, busy


def _service_targets(plan: dict[str, Any]) -> tuple[ServiceTarget, ...]:
    services = plan.get("services")
    if not isinstance(services, dict):
        return ()
    targets: list[ServiceTarget] = []
    for name, entry in sorted(services.items()):
        if not isinstance(entry, dict):
            continue
        url = urlsplit(str(entry.get("base_url") or ""))
        if not url.hostname or not url.port:
            continue
        targets.append(
            ServiceTarget(name, url.hostname, url.port, str(entry.get("health_path") or "/healthz"))
        )
    return tuple(targets)


async def _runtime_health(resources: DeployResources, app: WatchedApp) -> tuple[bool | None, str]:
    from jb_one_worker.production import RUNTIME_UNAVAILABLE, fetch_app_health

    try:
        health = await fetch_app_health(
            resources, app.code, timeout_seconds=RUNTIME_TIMEOUT_SECONDS
        )
    except RuntimeCallError as exc:
        return (None if exc.error_code == RUNTIME_UNAVAILABLE else False), exc.message
    if health.status != "ok" or not health.query_ok:
        return False, health.error or f"狀態 {health.status}"
    if health.version_id != app.version_id or health.schema_version_id != app.version_id:
        return False, f"runtime 回報的版本不是 v{app.version}（schema v{health.schema_version}）"
    return True, "ok"


async def _probe_services(
    resources: DeployResources, apps: Sequence[WatchedApp], wait_seconds: float
) -> tuple[str | None, float]:
    """派一份探測工作；回傳 (job_id, 等結果的期限)。派不出去回 (None, 0)。"""
    targets = [
        {
            "app_code": app.code,
            "environment": PRODUCTION,
            "service": target.service,
            "container_name": target.container_name,
            "port": target.port,
            "health_path": target.health_path,
        }
        for app in apps
        for target in app.services
    ]
    if not targets:
        return None, 0.0
    job_id = uuid.uuid4().hex
    job = {
        "job_id": job_id,
        "deadline": time.time() + wait_seconds,
        "timeout_seconds": PROBE_TIMEOUT_SECONDS,
        "targets": targets,
    }
    try:
        resources.dispatch_service_probe(job)
    except Exception:
        logger.warning("observation_probe_dispatch_failed", exc_info=True)
        return None, 0.0
    return job_id, time.monotonic() + wait_seconds


async def _probe_results(
    resources: DeployResources, job_id: str | None, deadline: float
) -> dict[str, dict[str, Any]]:
    if job_id is None:
        return {}
    key = result_key(resources.settings.service_deploy_redis_key_prefix, job_id)
    while True:
        raw = await resources.redis.get(key)
        if raw is not None:
            data = json.loads(raw)
            results = data.get("results")
            return results if isinstance(results, dict) else {}
        if time.monotonic() >= deadline:
            logger.warning("observation_probe_timeout", job_id=job_id)
            return {}
        await asyncio.sleep(PROBE_POLL_SECONDS)


async def check_apps(
    resources: DeployResources, apps: Sequence[WatchedApp], *, probe_wait_seconds: float
) -> dict[uuid.UUID, HealthCheck]:
    job_id, deadline = await _probe_services(resources, apps, probe_wait_seconds)
    limit = asyncio.Semaphore(RUNTIME_CONCURRENCY)

    async def one(app: WatchedApp) -> tuple[bool | None, str]:
        async with limit:
            return await _runtime_health(resources, app)

    runtime = await asyncio.gather(*(one(app) for app in apps))
    probes = await _probe_results(resources, job_id, deadline)
    checks: dict[uuid.UUID, HealthCheck] = {}
    for app, (ok, detail) in zip(apps, runtime, strict=True):
        services: dict[str, tuple[bool | None, str]] = {}
        for target in app.services:
            found = probes.get(f"{app.code}/{target.service}")
            if isinstance(found, dict) and isinstance(found.get("ok"), bool):
                services[target.service] = (bool(found["ok"]), str(found.get("detail") or ""))
            else:
                services[target.service] = (None, "沒有探測結果")
        checks[app.application_id] = HealthCheck(ok, detail, services)
        _record_metrics(app, checks[app.application_id])
    return checks


def _record_metrics(app: WatchedApp, check: HealthCheck) -> None:
    if check.runtime_ok is not None:
        APP_HEALTH.labels(app=app.code, component="runtime").set(1 if check.runtime_ok else 0)
    for name, (ok, _) in check.services.items():
        if ok is not None:
            APP_HEALTH.labels(app=app.code, component=name).set(1 if ok else 0)


async def observe_once(
    resources: DeployResources,
    *,
    now: datetime | None = None,
    probe_wait_seconds: float = PROBE_WAIT_SECONDS,
) -> TickReport:
    """一輪觀察期與應用健康檢查（beat 每 `PROD_OBSERVATION_INTERVAL_SECONDS` 排一次）。"""
    token = uuid.uuid4().hex
    if not await resources.redis.set(LOCK_KEY, token, nx=True, ex=LOCK_TTL_SECONDS):
        logger.info("observation_tick_skipped", reason="上一輪還沒結束")
        return TickReport(skipped=True)
    try:
        return await _observe_all(resources, now or _now(), probe_wait_seconds)
    finally:
        if await resources.redis.get(LOCK_KEY) == token:
            await resources.redis.delete(LOCK_KEY)


async def _observe_all(
    resources: DeployResources, moment: datetime, probe_wait: float
) -> TickReport:
    report = TickReport()
    async with resources.session_factory() as session:
        apps, busy = await _watched_apps(session)
        observing = {
            row.application_id: row.id
            for row in await session.scalars(
                select(DeploymentObservation).where(DeploymentObservation.status == "observing")
            )
        }
    report.apps = len(apps)
    # 觀察中、但應用已經沒有正式版本（不應發生）：直接結束
    known = {app.application_id for app in apps}
    for application_id, observation_id in observing.items():
        if application_id not in known:
            await _finish(resources, observation_id, "superseded", "應用已經沒有正式版本", moment)
    active = [app for app in apps if app.application_id not in busy]
    checks = await check_apps(resources, active, probe_wait_seconds=probe_wait)
    for app in active:
        check = checks[app.application_id]
        try:
            if app.application_id in observing:
                report.observed += 1
                result = await _observe(
                    resources, observing[app.application_id], app, check, moment
                )
                report.count(result)
            else:
                report.incidents += await _sweep(resources, app, check, moment)
        except Exception:
            logger.exception("observation_app_failed", application_id=str(app.application_id))
    logger.info(
        "observation_tick",
        apps=report.apps,
        observed=report.observed,
        results=report.results,
        incidents=report.incidents,
        busy=len(busy),
    )
    return report


# ---- 觀察中的應用 ----


async def _finish(
    resources: DeployResources,
    observation_id: uuid.UUID,
    status: str,
    reason: str,
    moment: datetime,
    **extra: Any,
) -> None:
    async with resources.session_factory() as session:
        row = await session.get(
            DeploymentObservation, observation_id, with_for_update=True, populate_existing=True
        )
        if row is None or row.status != "observing":
            await session.rollback()
            return
        row.status = status
        row.reason = reason[:1000]
        row.finished_at = moment
        for key, value in extra.items():
            setattr(row, key, value)
        details = _audit_details(row)
        application_id = row.application_id
        await session.commit()
    await write_audit(resources, "application.observation_finished", application_id, None, details)
    logger.info(
        "observation_finished",
        application_id=str(application_id),
        observation_id=str(observation_id),
        result=status,
    )


def _audit_details(row: DeploymentObservation) -> dict[str, Any]:
    return {
        "observation_id": row.id,
        "deployment_id": row.deployment_id,
        "app_version_id": row.app_version_id,
        "previous_version_id": row.previous_version_id,
        "result": row.status,
        "reason": row.reason,
        "checks": row.checks,
        "failures": row.failures,
        "consecutive_failures": row.consecutive_failures,
        "rollback_deployment_id": row.rollback_deployment_id,
        "incident_id": row.incident_id,
    }


async def _observe(
    resources: DeployResources,
    observation_id: uuid.UUID,
    app: WatchedApp,
    check: HealthCheck,
    moment: datetime,
) -> str:
    async with resources.session_factory() as session:
        row = await session.get(
            DeploymentObservation, observation_id, with_for_update=True, populate_existing=True
        )
        if row is None or row.status != "observing":
            await session.rollback()
            return "skipped"
        if app.version_id != row.app_version_id:
            await session.rollback()
            await _finish(
                resources,
                observation_id,
                "superseded",
                "觀察期間正式版本已被其他發布或回復改變",
                moment,
            )
            return "superseded"
        version = await session.get(AppVersion, row.app_version_id)
        decision = decide(
            Counters(row.checks, row.failures, row.consecutive_failures),
            check.healthy,
            now=moment,
            ends_at=row.ends_at,
            threshold=row.failure_threshold,
            rollback_safe=bool(version is not None and version.rollback_safe),
            has_previous=row.previous_version_id is not None,
            started_at=row.started_at,
        )
        row.checks = decision.counters.checks
        row.failures = decision.counters.failures
        row.consecutive_failures = decision.counters.consecutive_failures
        if check.healthy is not None:
            row.last_checked_at = moment
        row.last_check = check.as_json()
        previous_id = row.previous_version_id
        await session.commit()
    problems = "；".join(check.problems()) or "健康檢查沒有通過"
    if decision.action == CONTINUE:
        return CONTINUE
    if decision.action == PASSED:
        await _finish(resources, observation_id, "passed", "觀察期內健康檢查都正常", moment)
        return "passed"
    failures = decision.counters.consecutive_failures
    if decision.action == ALERT:
        why = (
            f"觀察期內健康檢查連續 {failures} 次失敗（{problems}）；{decision.reason}"
            if failures
            else decision.reason
        )
        incident_id = await _alert(resources, observation_id, app, why, moment)
        await _finish(resources, observation_id, "alerted", why, moment, incident_id=incident_id)
        return "alerted"
    assert previous_id is not None  # noqa: S101 - has_previous
    return await _rollback(resources, observation_id, app, previous_id, failures, problems, moment)


async def _rollback(
    resources: DeployResources,
    observation_id: uuid.UUID,
    app: WatchedApp,
    previous_id: uuid.UUID,
    failures: int,
    problems: str,
    moment: datetime,
) -> str:
    from jb_one_worker.production import rollback_production

    reason = (
        f"{REASON_PREFIX}：觀察期內健康檢查連續 {failures} 次失敗（{problems}），"
        "自動回復到上一個正式版本"
    )[:1000]
    rollback_id: uuid.UUID | None = None
    status: str | None = None
    error = ""
    async with resources.session_factory() as session:
        try:
            deployment = await rollback_production(
                session,
                app.application_id,
                previous_id,
                triggered_by="maintenance",
                reason=reason,
                actor_id=None,
            )
        except AppError as exc:
            if exc.code == ErrorCode.DEPLOYMENT_IN_PROGRESS or (
                exc.code == ErrorCode.CONFLICT and "目前的版本" in exc.message
            ):
                # 這一輪開始後有人開始新的正式部署或回復：交給新的部署，不算回復失敗
                await _finish(
                    resources,
                    observation_id,
                    "superseded",
                    f"準備自動回復時正式環境已有其他部署或回復（{exc.message}）",
                    moment,
                )
                return "superseded"
            error = exc.message
        else:
            rollback_id, status = deployment.id, deployment.status
    if status == "succeeded":
        await _finish(
            resources,
            observation_id,
            "rolled_back",
            reason,
            moment,
            rollback_deployment_id=rollback_id,
        )
        return "rolled_back"
    why = f"觀察期內健康檢查連續 {failures} 次失敗（{problems}），自動回復" + (
        f"沒有成功：{error}" if error else f"沒有成功（回復部署 {status}）"
    )
    incident_id = await _alert(resources, observation_id, app, why, moment)
    await _finish(
        resources,
        observation_id,
        "rollback_failed",
        why,
        moment,
        rollback_deployment_id=rollback_id,
        incident_id=incident_id,
    )
    return "rollback_failed"


async def _alert(
    resources: DeployResources,
    observation_id: uuid.UUID,
    app: WatchedApp,
    why: str,
    moment: datetime,
) -> uuid.UUID | None:
    """critical 異常 `app_observation_failed`＋通知 Project owner 與 IT Admin（平台內）。"""
    async with resources.session_factory() as session:
        outcome = await report_app_health(
            session,
            rule_code=APP_OBSERVATION_FAILED,
            target=f"{PRODUCTION}/{app.code}",
            application_id=app.application_id,
            title=f"發布觀察期失敗：{app.name} v{app.version}",
            summary=why,
            occurrence_key=str(observation_id),
            details={"observation_id": str(observation_id), "version": app.version},
        )
        recipients: list[uuid.UUID] = []
        for user_id in [
            *await project_owner_ids(session, app.project_id),
            *await it_admin_ids(session),
        ]:
            if user_id not in recipients:
                recipients.append(user_id)
        await notify(
            session,
            NotificationMessage(
                category=RELEASE_CATEGORY,
                title=f"［觀察期失敗］{app.name} v{app.version}：需要人工處理"[:200],
                body=why,
                severity="critical",
                resource_type="application",
                resource_id=str(app.application_id),
                link=application_releases_link(app.application_id),
            ),
            recipients,
        )
        await session.commit()
    events = [] if outcome is None else outcome.events
    await incident_svc.publish_events(resources.redis, events)
    logger.warning(
        "observation_alerted",
        application_id=str(app.application_id),
        observation_id=str(observation_id),
        at=moment.isoformat(),
    )
    return None if outcome is None or outcome.incident is None else outcome.incident.id


# ---- 觀察期以外：應用健康檢查 ----


def _health_key(code: str, component: str) -> str:
    return f"{HEALTH_KEY_PREFIX}:{code}:{component}"


async def _sweep(
    resources: DeployResources, app: WatchedApp, check: HealthCheck, moment: datetime
) -> int:
    """依連續失敗次數建立或恢復 `app_unhealthy`／`code_service_unhealthy`；回傳建立或合併的數量。"""
    components: list[tuple[str, str, str, bool | None, str]] = [
        (
            APP_UNHEALTHY,
            f"{PRODUCTION}/{app.code}",
            "runtime",
            check.runtime_ok,
            check.runtime_detail,
        )
    ]
    components += [
        (CODE_SERVICE_UNHEALTHY, f"{PRODUCTION}/{app.code}/{name}", f"svc:{name}", ok, detail)
        for name, (ok, detail) in check.services.items()
    ]
    events: list[incident_svc.PendingEvent] = []
    reported = 0
    async with resources.session_factory() as session:
        for rule_code, target, component, ok, detail in components:
            key = _health_key(app.code, component)
            if ok is None:
                continue
            if ok:
                if await resources.redis.exists(key):
                    await resources.redis.delete(key)
                    events += await recover_app_health(session, rule_code, target)
                continue
            count = int(await resources.redis.hincrby(key, "count", 1))
            await resources.redis.hsetnx(key, "since", moment.isoformat())
            await resources.redis.expire(key, HEALTH_KEY_TTL_SECONDS)
            threshold = await failure_threshold(session, rule_code)
            if threshold is None or count < threshold:
                continue
            stored = await resources.redis.hget(key, "since")
            since = (
                stored.decode() if isinstance(stored, bytes) else str(stored or moment.isoformat())
            )
            name = "應用" if component == "runtime" else f"程式碼服務 {component[4:]}"
            outcome = await report_app_health(
                session,
                rule_code=rule_code,
                target=target,
                application_id=app.application_id,
                title=f"{app.name}（{app.code}）正式環境{name}健康檢查失敗",
                summary=f"連續 {count} 次失敗（從 {since} 起）：{detail}",
                occurrence_key=str(since),
                details={"count": count, "since": since, "detail": detail, "version": app.version},
            )
            if outcome is not None:
                events += outcome.events
                if outcome.outcome in ("created", "merged"):
                    reported += 1
        await session.commit()
    await incident_svc.publish_events(resources.redis, events)
    return reported
