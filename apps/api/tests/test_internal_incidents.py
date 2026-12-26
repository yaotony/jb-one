"""平台內部事件建立異常（#48）：任務卡住（逾時兩倍）、同一個 Agent 連續失敗 3 次（含經 runner
的端到端）、AI Gateway 熔斷、備份失敗（worker 與 API 的 503 路徑）、規則停用時略過。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import create_engine, create_session_factory
from app.core.permissions import GENERAL_USER, IT_ADMIN
from app.models import AgentExecution, AlertRule, BackupRun
from app.services.llm_calls import SqlCallLogStore
from jb_one_llm import AIGateway, RedisStateStore
from jb_one_llm.testing import FakeProvider, FakeStep, gateway_test_settings
from jb_one_worker.backups.service import BackupService
from jb_one_worker.backups.settings import BackupSettings
from jb_one_worker.backups.testing import FakeBackupCommands
from jb_one_worker.celery_app import celery_app
from jb_one_worker.ops_monitor.monitor import after_stage_failure, scan_once
from jb_one_worker.ops_monitor.tasks import scan_incidents
from jb_one_worker.runtime import open_resources, override_runtime
from jb_one_worker.settings import WorkerSettings
from tests.conftest import ClientFactory, create_user
from tests.incident_helpers import (
    events_of,
    incidents_by_target,
    notifications_of,
    ops_configure,
    reset_ops,
)
from tests.project_helpers import make_project, sign_in
from tests.task_seed import ExecutionSpec, seed_task
from tests.test_ai_task_controls import World, world

pytestmark = pytest.mark.integration

__all__ = ["world"]


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await reset_ops(migrated_database)
    yield migrated_database
    await reset_ops(migrated_database)


async def _sql(database_url: str, *statements: object) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            for stmt in statements:
                await conn.execute(stmt)  # type: ignore[call-overload]
    finally:
        await engine.dispose()


@contextmanager
def worker_runtime(
    database_url: str, redis_url: str, *, ai_prefix: str | None = None
) -> Iterator[str]:
    """worker 資源指向測試資料庫／Redis；Gateway 的熔斷狀態放在已知的 Redis 前綴。"""
    prefix = ai_prefix or f"jb-one-test:ai:{uuid.uuid4().hex}"

    def gateway_factory(factory: async_sessionmaker[AsyncSession], redis: Redis) -> AIGateway:
        return AIGateway(
            gateway_test_settings(
                anthropic_api_key="sk-ant-test-not-real", ai_redis_key_prefix=prefix
            ),
            state=RedisStateStore(redis),
            call_log=SqlCallLogStore(factory),
            providers=[FakeProvider()],
        )

    settings = WorkerSettings(
        database_url=database_url,
        redis_url=redis_url,
        task_redis_key_prefix=f"jb-one-test:tasks:{uuid.uuid4().hex}",
    )
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        with override_runtime(settings=settings, gateway_factory=gateway_factory):
            yield prefix
    finally:
        celery_app.conf.task_always_eager = previous


async def _project(db: str, client: object) -> tuple[uuid.UUID, uuid.UUID]:
    owner = await create_user(db, roles=(GENERAL_USER,))
    actor = await sign_in(client, owner)  # type: ignore[arg-type]
    project = await make_project(actor, "維運測試專案")
    return uuid.UUID(project["id"]), owner.id


# ---- 任務卡住 ----


async def test_stuck_task_creates_incident_once_per_execution(
    db: str, redis_url: str, make_auth_client: ClientFactory
) -> None:
    async with make_auth_client(configure=ops_configure()) as client:
        project_id, owner_id = await _project(db, client)
    seeded = await seed_task(
        db,
        project_id=project_id,
        created_by=owner_id,
        status="running",
        executions=[ExecutionSpec(status="running")],
    )
    fresh = await seed_task(
        db,
        project_id=project_id,
        created_by=owner_id,
        status="running",
        executions=[ExecutionSpec(status="running")],
    )
    # 子任務逾時 300 秒：卡住的那筆已跑 11 分鐘（> 2 倍），另一筆 9 分鐘（< 2 倍）
    now = datetime.now(UTC)
    await _sql(
        db,
        update(AgentExecution)
        .where(AgentExecution.task_id == seeded.requirement_id)
        .values(started_at=now - timedelta(minutes=11)),
        update(AgentExecution)
        .where(AgentExecution.task_id == fresh.requirement_id)
        .values(started_at=now - timedelta(minutes=9)),
    )
    with worker_runtime(db, redis_url):
        assert scan_incidents.apply().get() >= 1  # Celery 任務（eager）
        [incident] = await incidents_by_target(db, str(seeded.parent_id))
        assert incident.rule_code == "task_stuck"
        assert incident.source == "internal"
        assert incident.severity == "high"
        assert incident.service == "worker"
        assert "超過逾時設定 300 秒的 2 倍" in (incident.summary or "")
        assert await incidents_by_target(db, str(fresh.parent_id)) == []

        # 下一次掃描還是同一次執行：只更新 last_seen，不遞增、不寫事件
        async with open_resources() as resources:
            await scan_once(resources)
        [again] = await incidents_by_target(db, str(seeded.parent_id))
        assert again.occurrence_count == 1 and again.last_seen >= incident.last_seen

    [created, notified] = await events_of(db, incident.id)
    assert created.payload["kind"] == "created"
    assert created.task_id == seeded.parent_id
    assert created.payload["details"]["stage"] == "requirement"
    assert notified.payload["kind"] == "notified"


async def test_stuck_threshold_follows_rule(
    db: str, redis_url: str, make_auth_client: ClientFactory
) -> None:
    async with make_auth_client(configure=ops_configure()) as client:
        project_id, owner_id = await _project(db, client)
    seeded = await seed_task(
        db,
        project_id=project_id,
        created_by=owner_id,
        status="running",
        executions=[ExecutionSpec(status="running")],
    )
    await _sql(
        db,
        update(AgentExecution)
        .where(AgentExecution.task_id == seeded.requirement_id)
        .values(started_at=datetime.now(UTC) - timedelta(minutes=11)),
        update(AlertRule)
        .where(AlertRule.code == "task_stuck")
        .values(thresholds={"timeout_multiplier": 3}),
    )
    with worker_runtime(db, redis_url):
        async with open_resources() as resources:
            await scan_once(resources)
        assert await incidents_by_target(db, str(seeded.parent_id)) == []  # 11 分 < 15 分
        await _sql(
            db, update(AlertRule).where(AlertRule.code == "task_stuck").values(enabled=False)
        )
        async with open_resources() as resources:
            await scan_once(resources, moment=datetime.now(UTC) + timedelta(hours=1))
        assert await incidents_by_target(db, str(seeded.parent_id)) == []  # 停用


# ---- 同一個 Agent 連續失敗 ----


async def _failed_executions(
    db: str, project_id: uuid.UUID, owner_id: uuid.UUID, agent_code: str, statuses: list[str]
) -> None:
    """依序（舊到新）建立執行紀錄，agent_code 用測試專屬的代碼。"""
    seeded = await seed_task(
        db,
        project_id=project_id,
        created_by=owner_id,
        status="failed",
        executions=[
            ExecutionSpec(status=status, attempt=index + 1) for index, status in enumerate(statuses)
        ],
    )
    base = datetime.now(UTC) - timedelta(minutes=len(statuses))  # 最後一筆最新
    for index in range(len(statuses)):
        await _sql(
            db,
            update(AgentExecution)
            .where(
                AgentExecution.task_id == seeded.requirement_id, AgentExecution.attempt == index + 1
            )
            .values(agent_code=agent_code, started_at=base + timedelta(minutes=index)),
        )


async def test_consecutive_agent_failures(
    db: str, redis_url: str, make_auth_client: ClientFactory
) -> None:
    async with make_auth_client(configure=ops_configure()) as client:
        project_id, owner_id = await _project(db, client)
    streak = f"T{uuid.uuid4().hex[:8]}"
    broken = f"T{uuid.uuid4().hex[:8]}"
    await _failed_executions(db, project_id, owner_id, streak, ["succeeded", "failed", "failed"])
    await _failed_executions(db, project_id, owner_id, broken, ["failed", "failed", "succeeded"])
    with worker_runtime(db, redis_url):
        async with open_resources() as resources:
            await after_stage_failure(resources, streak, None)
            assert await incidents_by_target(db, streak) == []  # 只有 2 次
            await _failed_executions(db, project_id, owner_id, streak, ["failed"])
            await after_stage_failure(resources, streak, None)
            [incident] = await incidents_by_target(db, streak)
            assert incident.rule_code == "agent_consecutive_failures"
            assert incident.summary == f"{streak} 最近 3 次執行都失敗"
            # 再失敗一次 → 合併、次數 +1
            await _failed_executions(db, project_id, owner_id, streak, ["failed"])
            await after_stage_failure(resources, streak, None)
            [merged] = await incidents_by_target(db, streak)
            assert merged.occurrence_count == 2

            await after_stage_failure(resources, broken, None)
            assert await incidents_by_target(db, broken) == []  # 最新一次成功


async def test_runner_reports_agent_after_three_failures(world: World) -> None:
    """端到端：真的跑 worker，Provider 一直 503，需求分析（A02）失敗 3 次後建立異常。"""
    await reset_ops(world.database_url)
    try:
        fake = FakeProvider(default=FakeStep.error(503))
        with world.worker(fake, ai_max_retries=0):
            task_id = (await world.generate()).json()["data"]["task_id"]
            for _ in range(2):
                response = await world.control(world.member, task_id, "retry")
                assert response.status_code == 202, response.text
        [incident] = await incidents_by_target(world.database_url, "A02")
        assert incident.rule_code == "agent_consecutive_failures"
        assert incident.status == "open"
        notes = await notifications_of(world.database_url, world.admin.id)
        assert any(n.resource_id == str(incident.id) for n in notes)
    finally:
        await reset_ops(world.database_url)


# ---- AI Gateway 熔斷 ----


async def test_open_circuit_reported_once_per_opening(db: str, redis_url: str) -> None:
    redis: Redis = Redis.from_url(redis_url, decode_responses=True)
    try:
        with worker_runtime(db, redis_url) as prefix:
            async with open_resources() as resources:
                assert (await scan_once(resources)).circuits == 0
                await redis.set(f"{prefix}:circuit:anthropic:open", "1", ex=60)
                assert (await scan_once(resources)).circuits >= 1
                [incident] = await incidents_by_target(db, "anthropic")
                assert incident.rule_code == "gateway_circuit_open"
                assert incident.service == "ai-gateway"
                # 同一次熔斷不重複回報（Redis 鎖）
                assert (await scan_once(resources)).circuits == 0
                await after_stage_failure(resources, "A02", "AI_CIRCUIT_OPEN")
                [same] = await incidents_by_target(db, "anthropic")
                assert same.occurrence_count == 1
                # 鎖過期後再熔斷：新的一次觸發，合併到同一筆
                guard = (
                    f"{resources.settings.task_redis_key_prefix}:incident-guard:circuit:anthropic"
                )
                await redis.delete(guard)
                await after_stage_failure(resources, "A02", "AI_CIRCUIT_OPEN")
                [merged] = await incidents_by_target(db, "anthropic")
                assert merged.occurrence_count == 2
            await redis.delete(f"{prefix}:circuit:anthropic:open")
    finally:
        await redis.aclose()


# ---- 備份失敗 ----


async def test_backup_failure_creates_and_merges_incident(db: str) -> None:
    await _sql(db, delete(BackupRun))  # 別的測試留下的進行中紀錄會讓排程略過
    admin = await create_user(db, roles=(IT_ADMIN,))
    published: list[int] = []

    async def publish(events: object) -> None:
        published.append(len(events))  # type: ignore[arg-type]

    engine = create_engine(db)
    try:
        commands = FakeBackupCommands(fail_with="pg_dump 失敗（結束碼 1）：連線被拒")
        service = BackupService(
            create_session_factory(engine),
            commands,
            BackupSettings(database_url=db, backup_dir="/backups-incident-test"),
            publish=publish,
        )
        assert await service.run_scheduled() == "failed"
        [incident] = await incidents_by_target(db, "postgres")
        assert incident.rule_code == "backup_failed"
        assert incident.title == "平台資料庫備份失敗"
        assert incident.summary == "pg_dump 失敗（結束碼 1）：連線被拒"
        assert published == [2]  # created＋notified
        assert any(n.resource_id == str(incident.id) for n in await notifications_of(db, admin.id))

        assert await service.run_scheduled() == "failed"  # 另一次備份紀錄 → 新的一次觸發
        [merged] = await incidents_by_target(db, "postgres")
        assert merged.occurrence_count == 2

        commands.fail_with = None
        assert await service.run_scheduled() == "succeeded"
        [unchanged] = await incidents_by_target(db, "postgres")
        assert unchanged.occurrence_count == 2  # 成功不動異常（要人工關閉）
    finally:
        await engine.dispose()


async def test_backup_incident_failure_does_not_break_backup_record(db: str) -> None:
    """建立異常失敗（例如規則表被鎖或資料異常）時，備份紀錄照常寫成 failed。"""
    await _sql(
        db,
        delete(BackupRun),
        update(AlertRule).where(AlertRule.code == "backup_failed").values(enabled=False),
    )
    engine = create_engine(db)
    try:
        service = BackupService(
            create_session_factory(engine),
            FakeBackupCommands(fail_with="磁碟已滿"),
            BackupSettings(database_url=db, backup_dir="/backups-incident-test"),
        )
        assert await service.run_scheduled() == "failed"
    finally:
        await engine.dispose()
    assert await incidents_by_target(db, "postgres") == []  # 規則停用：不建立
