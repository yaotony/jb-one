"""正式部署前的應用 schema 備份（P5-e1 #139）：ops-worker 端的 `AppBackupService`。

不需要資料庫：備份命令用 `FakeBackupCommands`（`schemas` 決定 schema 是否存在）。
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from jb_one_worker.backups.app_schema import (
    BACKUP_EXPIRED,
    BACKUP_FAILED,
    AppBackupJob,
    AppBackupService,
    AppBackupSettings,
    app_backup_dir,
)
from jb_one_worker.backups.commands import BackupError, check_schema_name, is_app_backup_name
from jb_one_worker.backups.testing import FakeBackupCommands

CODE = "demo_app"
SCHEMA = f"app_{CODE}"
NOW = datetime(2026, 12, 27, 8, 0, tzinfo=UTC)


def _settings() -> AppBackupSettings:
    return AppBackupSettings(
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/x",
        redis_url="redis://127.0.0.1:1/0",
        backup_dir="/backups",
        backup_timeout_seconds=120,
    )


def _job(*, keep: int = 3, deadline: float | None = None) -> AppBackupJob:
    return AppBackupJob(
        job_id=uuid.uuid4().hex,
        deployment_id=str(uuid.uuid4()),
        app_code=CODE,
        schema_name=SCHEMA,
        keep=keep,
        deadline=deadline if deadline is not None else time.time() + 60,
    )


async def test_first_deploy_without_schema_is_skipped() -> None:
    fake = FakeBackupCommands()
    result = await AppBackupService(fake, _settings()).run(_job())
    assert result["status"] == "skipped" and fake.dumps == []


async def test_backup_dumps_only_the_schema_and_keeps_latest_n() -> None:
    clock = iter(NOW + timedelta(minutes=i) for i in range(100))
    fake = FakeBackupCommands(clock=lambda: next(clock))
    fake.schemas.add(SCHEMA)
    directory = app_backup_dir("/backups", CODE)
    old = [
        fake.add_file(directory, f"{uuid.uuid4()}.dump", modified_at=NOW - timedelta(days=d))
        for d in (3, 2, 1)
    ]
    # 平台備份與其他檔案不受影響
    fake.add_file(directory, "notes.txt", modified_at=NOW - timedelta(days=9))
    job = _job(keep=3)

    result = await AppBackupService(fake, _settings()).run(job)
    assert result["status"] == "succeeded"
    assert result["path"] == f"/backups/apps/{CODE}/{job.deployment_id}.dump"
    assert fake.schema_dumps == [(SCHEMA, result["path"])]
    # 保留 3 份：剛產生的＋最近 2 份；最舊的刪掉
    assert result["removed"] == [old[0].name]
    assert fake.deleted == [old[0].location]


async def test_dump_failure_and_expired_job() -> None:
    fake = FakeBackupCommands(fail_with="pg_dump 失敗（結束碼 1）：disk full")
    fake.schemas.add(SCHEMA)
    result = await AppBackupService(fake, _settings()).run(_job())
    assert result["status"] == "failed" and result["error_code"] == BACKUP_FAILED
    assert "disk full" in result["message"]

    expired = await AppBackupService(FakeBackupCommands(), _settings()).run(
        _job(deadline=time.time() - 1)
    )
    assert expired["status"] == "failed" and expired["error_code"] == BACKUP_EXPIRED


def test_job_and_names_are_validated() -> None:
    with pytest.raises(ValidationError):
        AppBackupJob.model_validate({**_job().model_dump(), "schema_name": "public; DROP"})
    with pytest.raises(BackupError):
        check_schema_name("public")
    assert check_schema_name(SCHEMA) == SCHEMA
    assert is_app_backup_name(f"{uuid.uuid4()}.dump")
    assert not is_app_backup_name("jb-one-platform-20261227T000000Z.dump")
