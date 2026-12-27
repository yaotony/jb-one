"""資料庫備份（#46）：排程成功／失敗、保留天數清除、進行中略過、中斷紀錄、手動觸發 API、
權限矩陣、Dashboard「最近一次備份」、migration 0013（原 0008，Phase 7 整合時重編）。

備份命令一律用 `FakeBackupCommands`（不跑 pg_dump、不碰檔案系統）；Celery 任務用 `apply()`
或 eager 模式在測試程序裡執行。每個測試前後清空 `backup_runs`（別的測試留下的進行中紀錄會讓
手動觸發回 409）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.database import create_engine, create_session_factory
from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    PROJECT_OWNER,
    ROLES,
    SYSTEM_ADMIN,
)
from app.models import AuditLog, BackupRun
from jb_one_worker.backups.commands import BackupError, DumpResult
from jb_one_worker.backups.service import BackupService, override_backups
from jb_one_worker.backups.settings import BackupSettings
from jb_one_worker.backups.tasks import run_backup, run_scheduled_backup
from jb_one_worker.backups.testing import FakeBackupCommands
from jb_one_worker.celery_app import celery_app
from tests.conftest import ClientFactory, alembic_args, create_user
from tests.project_helpers import SUMMARY, Actor, sign_in
from tests.test_agents_migration_seed import _execute, _fetch, _ok, _tables, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

BACKUPS = "/api/v1/ops/backups"
RUN = f"{BACKUPS}/run"
BACKUP_DIR = "/backups-test"
NOW = datetime(2026, 12, 25, 2, 30, tzinfo=UTC)


async def _sql(database_url: str, *statements: Any) -> list[list[Any]]:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            results: list[list[Any]] = []
            for stmt in statements:
                result = await conn.execute(stmt)
                results.append(list(result.all()) if result.returns_rows else [])
            return results
    finally:
        await engine.dispose()


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await _sql(migrated_database, delete(BackupRun))
    yield migrated_database
    await _sql(migrated_database, delete(BackupRun))


def _settings(database_url: str, **overrides: Any) -> BackupSettings:
    # Gitea 的每日備份（P7-h #60）只在 Gitea 的測試打開
    values: dict[str, Any] = {
        "database_url": database_url,
        "backup_dir": BACKUP_DIR,
        "gitea_backup_enabled": False,
        "registry_backup_enabled": False,
    }
    values.update(overrides)
    return BackupSettings(**values)


@asynccontextmanager
async def _service(
    database_url: str,
    commands: Any,
    *,
    clock: Callable[[], datetime] | None = None,
    **settings: Any,
) -> AsyncIterator[BackupService]:
    engine = create_engine(database_url)
    try:
        yield BackupService(
            create_session_factory(engine),
            commands,
            _settings(database_url, **settings),
            clock=clock,
        )
    finally:
        await engine.dispose()


@contextmanager
def _eager_backups(fake: FakeBackupCommands, database_url: str, **settings: Any) -> Iterator[None]:
    """API 手動觸發時，Celery 任務在同一個請求裡用假命令跑完。"""
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        with override_backups(commands=fake, settings=_settings(database_url, **settings)):
            yield
    finally:
        celery_app.conf.task_always_eager = previous


@contextmanager
def _eager() -> Iterator[None]:
    """每日備份派出的 Gitea 打包（P7-h #60）在同一個程序裡跑完。"""
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        yield
    finally:
        celery_app.conf.task_always_eager = previous


async def _orm(database_url: str, stmt: Any) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            return list(await session.scalars(stmt))
    finally:
        await engine.dispose()


async def _runs(database_url: str) -> list[BackupRun]:
    return await _orm(database_url, select(BackupRun).order_by(BackupRun.created_at))


async def _audits(database_url: str, run_id: uuid.UUID) -> list[AuditLog]:
    return await _orm(
        database_url,
        select(AuditLog)
        .where(AuditLog.resource_type == "backup_run", AuditLog.resource_id == str(run_id))
        .order_by(AuditLog.created_at),
    )


async def _insert_run(database_url: str, **values: Any) -> uuid.UUID:
    defaults: dict[str, Any] = {"kind": "postgres", "status": "succeeded", "trigger": "scheduled"}
    defaults.update(values)
    ((run_id,),) = (
        await _sql(database_url, insert(BackupRun).values(**defaults).returning(BackupRun.id))
    )[0]
    assert isinstance(run_id, uuid.UUID)
    return run_id


# ---- 排程備份（worker） ----


async def test_scheduled_backup_success_records_run_without_audit(db: str) -> None:
    fake = FakeBackupCommands(size_bytes=2048)
    with override_backups(commands=fake, settings=_settings(db)):
        assert run_scheduled_backup.apply().get() == "succeeded"

    [run] = await _runs(db)
    assert (run.status, run.trigger, run.kind) == ("succeeded", "scheduled", "postgres")
    assert run.size_bytes == 2048
    assert run.location is not None
    assert run.location.startswith(f"{BACKUP_DIR}/jb-one-platform-")
    assert run.location.endswith(".dump")
    assert run.started_at is not None and run.finished_at is not None
    assert run.error is None
    assert run.details == {"tables": 3, "rows": 11, "pruned": []}
    assert run.requested_by is None
    # 假命令收到平台庫連線與逾時設定
    assert fake.dumps == [(db, run.location, 3600)]
    # 成功只寫 backup_runs，不寫稽核
    assert await _audits(db, run.id) == []


async def test_scheduled_backup_failure_records_error_and_audit(db: str) -> None:
    fake = FakeBackupCommands(fail_with="pg_dump 失敗（結束碼 1）：connection refused")
    fake.add_file(
        BACKUP_DIR, "jb-one-platform-20261101T000000Z.dump", modified_at=NOW - timedelta(days=60)
    )
    with override_backups(commands=fake, settings=_settings(db), clock=lambda: NOW):
        assert run_scheduled_backup.apply().get() == "failed"

    [run] = await _runs(db)
    assert run.status == "failed"
    assert run.error == "pg_dump 失敗（結束碼 1）：connection refused"
    assert run.finished_at == NOW
    assert run.size_bytes is None and run.location is None
    [audit] = await _audits(db, run.id)
    assert audit.action == "ops.backup.failed"
    assert audit.user_id is None
    assert audit.details["error"] == run.error
    assert audit.details["trigger"] == "scheduled"
    # 失敗時不清除舊備份（避免連續失敗把僅存的好備份刪光）
    assert fake.deleted == []


async def test_scheduled_backup_also_packs_gitea(db: str, tmp_path: Path) -> None:
    """P7-h #60：平台資料庫之後派 jb_one.backup.gitea（eager 時同步跑完），另建一筆 kind=gitea。"""
    import sqlite3

    data, config = tmp_path / "gitea-data", tmp_path / "gitea-config"
    (data / "git/repositories/jbone/crm.git/refs").mkdir(parents=True)
    (data / "data").mkdir()
    conn = sqlite3.connect(data / "data/gitea.db")
    conn.execute("CREATE TABLE repository (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO repository DEFAULT VALUES")
    conn.commit()
    conn.close()
    config.mkdir()
    (config / "app.ini").write_text("[server]\n")
    settings = _settings(
        db,
        backup_dir=str(tmp_path / "backups"),
        gitea_backup_enabled=True,
        gitea_data_dir=str(data),
        gitea_config_dir=str(config),
    )
    with _eager(), override_backups(commands=FakeBackupCommands(), settings=settings):
        assert run_scheduled_backup.apply().get() == "succeeded"
    postgres, gitea_run = await _runs(db)
    assert (postgres.kind, postgres.status) == ("postgres", "succeeded")
    assert (gitea_run.kind, gitea_run.status, gitea_run.trigger) == (
        "gitea",
        "succeeded",
        "scheduled",
    )
    assert gitea_run.location is not None and gitea_run.location.endswith(".tar.gz")
    assert gitea_run.location.startswith(str(tmp_path / "backups" / "gitea") + "/")
    assert gitea_run.details["repositories"] == 1 and gitea_run.details["db_repositories"] == 1
    assert (tmp_path / "backups" / "gitea" / Path(gitea_run.location).name).exists()


async def test_gitea_backup_failure_records_error_and_incident(db: str, tmp_path: Path) -> None:
    from app.models import Incident

    settings = _settings(
        db,
        backup_dir=str(tmp_path / "backups"),
        gitea_backup_enabled=True,
        gitea_data_dir=str(tmp_path / "missing"),
    )
    with _eager(), override_backups(commands=FakeBackupCommands(), settings=settings):
        run_scheduled_backup.apply().get()
    gitea_run = (await _runs(db))[-1]
    assert (gitea_run.kind, gitea_run.status) == ("gitea", "failed")
    assert gitea_run.error is not None and "找不到 Gitea 資料目錄" in gitea_run.error
    [audit] = await _audits(db, gitea_run.id)
    assert audit.action == "ops.backup.failed" and audit.details["kind"] == "gitea"
    incidents = await _orm(
        db,
        select(Incident).where(
            Incident.rule_code == "backup_failed",
            Incident.target == "gitea",
            Incident.status != "resolved",
        ),
    )
    assert incidents and incidents[-1].title == "Gitea備份失敗"


async def test_scheduled_backup_also_packs_registry(db: str, tmp_path: Path) -> None:
    """#159：平台資料庫之後派 jb_one.backup.registry，另建一筆 kind=registry。"""
    (tmp_path / "registry-data/docker/registry/v2/blobs").mkdir(parents=True)
    settings = _settings(
        db,
        backup_dir=str(tmp_path / "backups"),
        registry_backup_enabled=True,
        registry_data_dir=str(tmp_path / "registry-data"),
    )
    with _eager(), override_backups(commands=FakeBackupCommands(), settings=settings):
        assert run_scheduled_backup.apply().get() == "succeeded"
    _, run = await _runs(db)
    assert (run.kind, run.status, run.trigger) == ("registry", "succeeded", "scheduled")
    assert run.location is not None
    assert run.location.startswith(str(tmp_path / "backups" / "registry") + "/")
    assert (tmp_path / "backups" / "registry" / Path(run.location).name).exists()
    assert run.details["pruned"] == []


async def test_registry_backup_failure_records_error_and_audit(db: str, tmp_path: Path) -> None:
    settings = _settings(
        db,
        backup_dir=str(tmp_path / "backups"),
        registry_backup_enabled=True,
        registry_data_dir=str(tmp_path / "missing"),
    )
    with _eager(), override_backups(commands=FakeBackupCommands(), settings=settings):
        run_scheduled_backup.apply().get()
    run = (await _runs(db))[-1]
    assert (run.kind, run.status) == ("registry", "failed")
    assert run.error is not None and "找不到 registry 資料目錄" in run.error
    [audit] = await _audits(db, run.id)
    assert audit.action == "ops.backup.failed" and audit.details["kind"] == "registry"


async def test_unexpected_error_is_recorded_as_failure(db: str) -> None:
    class Exploding(FakeBackupCommands):
        async def dump(
            self,
            database_url: str,
            target: str,
            *,
            timeout_seconds: float,
            schema: str | None = None,
        ) -> DumpResult:
            raise RuntimeError("boom")

    async with _service(db, Exploding()) as service:
        assert await service.run_scheduled() == "failed"
    [run] = await _runs(db)
    assert run.error is not None and "RuntimeError" in run.error
    assert [a.action for a in await _audits(db, run.id)] == ["ops.backup.failed"]


async def test_retention_removes_only_expired_files_after_success(db: str) -> None:
    fake = FakeBackupCommands(clock=lambda: NOW)
    expired = fake.add_file(
        BACKUP_DIR, "jb-one-platform-20261210T023000Z.dump", modified_at=NOW - timedelta(days=15)
    )
    kept = fake.add_file(
        BACKUP_DIR, "jb-one-platform-20261212T023000Z.dump", modified_at=NOW - timedelta(days=13)
    )
    elsewhere = fake.add_file(
        "/other-dir", "jb-one-platform-20260101T000000Z.dump", modified_at=NOW - timedelta(days=300)
    )
    async with _service(db, fake, clock=lambda: NOW, backup_retention_days=14) as service:
        assert await service.run_scheduled() == "succeeded"

    assert fake.deleted == [expired.location]
    assert kept.location in fake.files
    assert elsewhere.location in fake.files
    [run] = await _runs(db)
    assert run.location in fake.files  # 剛產生的備份保留
    assert run.details["pruned"] == [expired.name]


async def test_newest_backup_is_kept_even_with_old_clock(db: str) -> None:
    """時鐘與檔案時間差很多時，剛產生的檔案仍然不會被刪。"""
    fake = FakeBackupCommands(clock=lambda: NOW - timedelta(days=400))
    async with _service(db, fake, clock=lambda: NOW, backup_retention_days=1) as service:
        assert await service.run_scheduled() == "succeeded"
    assert fake.deleted == []


async def test_prune_failure_does_not_fail_backup(db: str) -> None:
    class StuckDelete(FakeBackupCommands):
        async def delete_file(self, location: str) -> None:
            raise BackupError("拒絕刪除")

    fake = StuckDelete(clock=lambda: NOW)
    fake.add_file(
        BACKUP_DIR, "jb-one-platform-20260101T000000Z.dump", modified_at=NOW - timedelta(days=90)
    )
    async with _service(db, fake, clock=lambda: NOW) as service:
        assert await service.run_scheduled() == "succeeded"
    [run] = await _runs(db)
    assert run.details["pruned"] == []
    assert run.details["prune_error"] == "拒絕刪除"


async def test_scheduled_backup_skips_when_one_is_running(db: str) -> None:
    await _insert_run(db, status="running", started_at=datetime.now(UTC))
    fake = FakeBackupCommands()
    async with _service(db, fake) as service:
        assert await service.run_scheduled() == "skipped"
    assert fake.dumps == []
    assert [run.status for run in await _runs(db)] == ["running"]


async def test_stale_runs_are_marked_failed(db: str) -> None:
    stale = await _insert_run(
        db, status="running", created_at=datetime.now(UTC) - timedelta(hours=2)
    )
    fake = FakeBackupCommands()
    async with _service(db, fake, backup_timeout_seconds=3600) as service:
        assert await service.run_scheduled() == "succeeded"
    runs = {run.id: run for run in await _runs(db)}
    stale_run = runs[stale]
    assert stale_run.status == "failed"
    assert stale_run.error is not None and "視為中斷" in stale_run.error
    assert [a.action for a in await _audits(db, stale)] == ["ops.backup.failed"]
    assert sorted(run.status for run in runs.values()) == ["failed", "succeeded"]


async def test_queued_task_runs_once(db: str) -> None:
    """Celery 重送：紀錄已不是 queued 就略過，不會重複備份。"""
    run_id = await _insert_run(db, status="queued", trigger="manual")
    fake = FakeBackupCommands()
    with override_backups(commands=fake, settings=_settings(db)):
        assert run_backup.apply(args=(str(run_id),)).get() == "succeeded"
        assert run_backup.apply(args=(str(run_id),)).get() == "skipped"
        assert run_backup.apply(args=(str(uuid.uuid4()),)).get() == "skipped"
    assert len(fake.dumps) == 1
    [run] = await _runs(db)
    assert run.status == "succeeded"


async def test_queued_run_waiting_too_long_fails(db: str) -> None:
    run_id = await _insert_run(
        db, status="queued", trigger="manual", created_at=datetime.now(UTC) - timedelta(hours=3)
    )
    fake = FakeBackupCommands()
    async with _service(db, fake) as service:
        assert await service.run_queued(run_id) == "failed"
    assert fake.dumps == []
    assert [a.action for a in await _audits(db, run_id)] == ["ops.backup.failed"]


# ---- API ----


async def _actor(client: httpx.AsyncClient, database_url: str, *roles: str) -> Actor:
    return await sign_in(client, await create_user(database_url, roles=roles))


async def _post_run(actor: Actor) -> httpx.Response:
    return await actor.client.post(RUN, headers=actor.headers)


def _stub_enqueue(calls: list[uuid.UUID]) -> Callable[[FastAPI], None]:
    def configure(app: FastAPI) -> None:
        app.state.enqueue_backup = calls.append

    return configure


async def test_manual_run_executes_and_is_listed(db: str, make_auth_client: ClientFactory) -> None:
    fake = FakeBackupCommands(size_bytes=777)
    async with make_auth_client() as client:
        admin = await _actor(client, db, IT_ADMIN)
        with _eager_backups(fake, db):
            response = await _post_run(admin)
        assert response.status_code == 202, response.text
        body = response.json()["data"]
        assert body["status"] == "succeeded"
        assert body["trigger"] == "manual"
        assert body["requested_by"] == str(admin.id)
        assert body["size_bytes"] == 777

        [requested] = await _audits(db, uuid.UUID(body["id"]))
        assert requested.action == "ops.backup.requested"
        assert requested.user_id == admin.id

        listed = await admin.get(BACKUPS)
        assert listed.status_code == 200, listed.text
        payload = listed.json()
        assert payload["meta"] == {"page": 1, "page_size": 20, "total": 1}
        assert payload["data"][0]["id"] == body["id"]
        assert payload["data"][0]["location"] == body["location"]


async def test_list_paginates_newest_first_and_filters(
    db: str, make_auth_client: ClientFactory
) -> None:
    base = datetime.now(UTC) - timedelta(days=5)
    ids = [
        await _insert_run(
            db,
            status=status,
            created_at=base + timedelta(hours=i),
            finished_at=base + timedelta(hours=i, minutes=5),
            error="壞掉" if status == "failed" else None,
        )
        for i, status in enumerate(("succeeded", "failed", "succeeded", "failed"))
    ]
    async with make_auth_client() as client:
        auditor = await _actor(client, db, AUDITOR)
        first = (await auditor.get(BACKUPS, page_size=3)).json()
        assert [item["id"] for item in first["data"]] == [str(i) for i in reversed(ids)][:3]
        assert first["meta"] == {"page": 1, "page_size": 3, "total": 4}
        second = (await auditor.get(BACKUPS, page_size=3, page=2)).json()
        assert [item["id"] for item in second["data"]] == [str(ids[0])]

        failed = (await auditor.get(BACKUPS, status="failed")).json()
        assert failed["meta"]["total"] == 2
        assert {item["error"] for item in failed["data"]} == {"壞掉"}
        assert (await auditor.get(BACKUPS, status="nope")).status_code == 422


async def test_manual_run_conflicts_with_active_backup(
    db: str, make_auth_client: ClientFactory
) -> None:
    calls: list[uuid.UUID] = []
    async with make_auth_client(configure=_stub_enqueue(calls)) as client:
        admin = await _actor(client, db, IT_ADMIN)
        first = await _post_run(admin)
        assert first.status_code == 202, first.text
        assert first.json()["data"]["status"] == "queued"
        assert calls == [uuid.UUID(first.json()["data"]["id"])]

        second = await _post_run(admin)
        assert second.status_code == 409
        error = second.json()["error"]
        assert error["code"] == "CONFLICT"
        assert error["details"][0]["backup_run_id"] == first.json()["data"]["id"]
        assert len(calls) == 1


async def test_manual_run_queue_unavailable_marks_failed(
    db: str, make_auth_client: ClientFactory
) -> None:
    def broken(_: uuid.UUID) -> None:
        raise ConnectionError("redis down")

    def configure(app: FastAPI) -> None:
        app.state.enqueue_backup = broken

    async with make_auth_client(configure=configure) as client:
        admin = await _actor(client, db, SYSTEM_ADMIN)
        response = await _post_run(admin)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    [run] = await _runs(db)
    assert run.status == "failed"
    assert run.error is not None and "佇列" in run.error
    assert [a.action for a in await _audits(db, run.id)] == [
        "ops.backup.requested",
        "ops.backup.failed",
    ]


# 角色 → (GET 預期, POST 預期)
_MATRIX: dict[str, tuple[int, int]] = {
    SYSTEM_ADMIN: (200, 202),
    IT_ADMIN: (200, 202),
    AUDITOR: (200, 403),
    DEPARTMENT_ADMIN: (403, 403),
    PROJECT_OWNER: (403, 403),
    DEVELOPER: (403, 403),
    GENERAL_USER: (403, 403),
}


def test_matrix_covers_every_builtin_role() -> None:
    assert set(_MATRIX) == {role.code for role in ROLES}


@pytest.mark.parametrize("role", sorted(_MATRIX))
async def test_permission_matrix(role: str, db: str, make_auth_client: ClientFactory) -> None:
    expected_get, expected_post = _MATRIX[role]
    calls: list[uuid.UUID] = []
    async with make_auth_client(configure=_stub_enqueue(calls)) as client:
        actor = await _actor(client, db, role)
        listed = await actor.get(BACKUPS)
        assert listed.status_code == expected_get, listed.text
        posted = await _post_run(actor)
        assert posted.status_code == expected_post, posted.text
        for response, expected in ((listed, expected_get), (posted, expected_post)):
            if expected == 403:
                assert response.json()["error"]["code"] == "FORBIDDEN"
        assert len(calls) == (1 if expected_post == 202 else 0)


async def test_requires_login(db: str, make_auth_client: ClientFactory) -> None:
    async with make_auth_client() as client:
        assert (await client.get(BACKUPS)).status_code == 401
        assert (await client.post(RUN)).status_code == 401


# ---- Dashboard ----


async def _summary(actor: Actor) -> dict[str, Any]:
    response = await actor.get(SUMMARY)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def test_dashboard_last_backup(db: str, make_auth_client: ClientFactory) -> None:
    async with make_auth_client() as client:
        admin = await _actor(client, db, IT_ADMIN)
        auditor = await _actor(client, db, AUDITOR)
        general = await _actor(client, db, GENERAL_USER)
        dept_admin = await _actor(client, db, DEPARTMENT_ADMIN)

        # 沒有紀錄：欄位不存在
        assert "last_backup" not in await _summary(admin)
        # 只有進行中：還不算「最近一次備份」
        await _insert_run(db, status="running", started_at=datetime.now(UTC))
        assert "last_backup" not in await _summary(admin)

        base = datetime.now(UTC) - timedelta(days=1)
        await _insert_run(
            db,
            status="succeeded",
            started_at=base,
            finished_at=base + timedelta(minutes=3),
            size_bytes=1234,
            location=f"{BACKUP_DIR}/a.dump",
        )
        latest = await _insert_run(
            db,
            status="failed",
            started_at=base + timedelta(hours=1),
            finished_at=base + timedelta(hours=1, minutes=1),
            error="pg_dump 失敗",
        )
        for actor in (admin, auditor):
            backup = (await _summary(actor))["last_backup"]
            assert backup["id"] == str(latest)
            assert backup["status"] == "failed"
            assert backup["size_bytes"] is None
            assert backup["kind"] == "postgres"
            assert backup["finished_at"].startswith((base + timedelta(hours=1)).date().isoformat())
        for actor in (general, dept_admin):
            assert "last_backup" not in await _summary(actor)


# ---- migration 0013 ----


async def test_migration_0013_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0012"), url)
    assert "backup_runs" not in await _tables(url)
    _ok(alembic_args("upgrade", "head"), url)
    assert "backup_runs" in await _tables(url)

    await _execute(url, "INSERT INTO backup_runs (status, trigger) VALUES ('queued', 'manual')")
    [row] = await _fetch(url, "SELECT kind, details FROM backup_runs")
    assert row["kind"] == "postgres"
    for bad in (
        "INSERT INTO backup_runs (status, trigger) VALUES ('done', 'manual')",
        "INSERT INTO backup_runs (status, trigger) VALUES ('queued', 'cron')",
        "INSERT INTO backup_runs (kind, status, trigger) VALUES ('mysql', 'queued', 'manual')",
        "INSERT INTO backup_runs (status, trigger, size_bytes) VALUES ('queued', 'manual', -1)",
    ):
        with pytest.raises(asyncpg.CheckViolationError):
            await _execute(url, bad)

    _ok(alembic_args("downgrade", "0012"), url)
    assert "backup_runs" not in await _tables(url)
    _ok(alembic_args("upgrade", "head"), url)
