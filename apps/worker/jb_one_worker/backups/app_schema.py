"""正式部署前的應用 schema 備份（P5-e1 #139，ADR-0020）：在 ops-worker（佇列 `ops`）執行。

正式部署（`jb_one_worker.production`）的第一步把一份 `AppBackupJob` 派到 ops 佇列，
`AppBackupStep` 輪詢 Redis 上的結果（`<prefix>:result:<job_id>`，保留 1 天）。ops-worker 已經有
平台資料庫帳號（`DATABASE_URL`）、`pg_dump` 與備份 volume（#46），部署任務（一般 worker）
兩者都沒有。

流程：

1. 過了期限（部署步驟已經不等了）→ failed（`APP_BACKUP_EXPIRED`）。
2. schema 不存在（第一次正式部署，還沒有任何正式資料）→ skipped，不產生檔案。
3. `pg_dump --format=custom --schema=app_<code>` 到
   `<BACKUP_DIR>/apps/<應用代碼>/<部署 id>.dump`（先寫 `.partial`，成功才改名；另有 manifest）。
4. 只保留最近 `keep` 份（`APP_BACKUP_KEEP`，預設 10，由部署任務帶進工作）：依修改時間刪最舊的，
   剛產生的檔案永遠保留；清除失敗只記在結果，不影響這次備份。

任何錯誤 → failed（`APP_BACKUP_FAILED`），訊息不含密碼。正式部署看到 failed 就不碰 schema。
人工還原步驟見 docs/OPERATIONS.md「應用正式環境的備份與還原」。
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from redis.asyncio import Redis

from app.core.backup_config import config_error
from app.core.logging import get_logger
from jb_one_worker.backups.commands import BackupCommands, BackupError, PgDumpCommands
from jb_one_worker.backups.settings import BackupSettings

logger = get_logger(__name__)

RESULT_TTL_SECONDS = 24 * 3600
DEFAULT_REDIS_PREFIX = "jb-one:app-backups"
BACKUP_FAILED = "APP_BACKUP_FAILED"
BACKUP_EXPIRED = "APP_BACKUP_EXPIRED"
APPS_SUBDIR = "apps"


def result_key(prefix: str, job_id: str) -> str:
    return f"{prefix}:result:{job_id}"


def app_backup_dir(backup_dir: str, app_code: str) -> str:
    return str(PurePosixPath(backup_dir) / APPS_SUBDIR / app_code)


class AppBackupJob(BaseModel):
    job_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    deployment_id: str = Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    )
    app_code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    schema_name: str = Field(pattern=r"^app_[a-z][a-z0-9_]{1,45}$")
    keep: int = Field(ge=1, le=1000)
    deadline: float = Field(description="epoch 秒；過了就放棄（部署步驟已經不等了）")


class AppBackupSettings(BackupSettings):
    """ops-worker 的備份設定（`DATABASE_URL`、`BACKUP_*`）＋放結果的 Redis。"""

    redis_url: str
    app_backup_redis_key_prefix: str = Field(default=DEFAULT_REDIS_PREFIX)


def load_app_backup_settings() -> AppBackupSettings:
    try:
        return AppBackupSettings()
    except ValidationError as exc:
        raise config_error("應用備份設定缺少或格式錯誤：", exc) from None


def _failed(code: str, message: str) -> dict[str, Any]:
    return {"status": "failed", "error_code": code, "message": message}


class AppBackupService:
    def __init__(self, commands: BackupCommands, settings: BackupSettings) -> None:
        self._commands = commands
        self._settings = settings

    async def run(self, job: AppBackupJob) -> dict[str, Any]:
        if time.time() > job.deadline:
            return _failed(BACKUP_EXPIRED, "排隊超過部署的等待上限，沒有備份")
        database_url = self._settings.database_url
        try:
            if not await self._commands.schema_exists(database_url, job.schema_name):
                return {
                    "status": "skipped",
                    "message": f"{job.schema_name} 還不存在（第一次正式部署），沒有資料需要備份",
                }
            directory = app_backup_dir(self._settings.backup_dir, job.app_code)
            target = str(PurePosixPath(directory) / f"{job.deployment_id}.dump")
            result = await self._commands.dump(
                database_url,
                target,
                timeout_seconds=self._settings.backup_timeout_seconds,
                schema=job.schema_name,
            )
        except BackupError as exc:
            return _failed(BACKUP_FAILED, f"備份 {job.schema_name} 失敗：{exc}")
        removed, prune_error = await self._prune(directory, keep=job.keep, current=result.location)
        outcome: dict[str, Any] = {
            "status": "succeeded",
            "path": result.location,
            "size_bytes": result.size_bytes,
            "tables": result.table_count,
            "rows": result.row_count,
            "removed": removed,
        }
        if prune_error is not None:
            outcome["prune_error"] = prune_error
        return outcome

    async def _prune(
        self, directory: str, *, keep: int, current: str
    ) -> tuple[list[str], str | None]:
        """只留最近 `keep` 份（剛產生的永遠保留）；回傳（刪掉的檔名, 清除錯誤）。"""
        removed: list[str] = []
        try:
            files = await self._commands.list_app_backups(directory)
            others = [f for f in files if f.location != current]
            excess = max(0, len(others) + 1 - keep)
            for entry in others[:excess]:  # 舊到新
                await self._commands.delete_app_backup(entry.location)
                removed.append(entry.name)
        except (BackupError, OSError) as exc:
            logger.warning("app_backup_prune_failed", directory=directory, exc_info=True)
            return removed, str(exc)[:500]
        return removed, None


# ---- 組裝與測試注入 ----


@dataclass
class _Overrides:
    commands: BackupCommands | None = None
    settings: AppBackupSettings | None = None


_overrides = _Overrides()


@contextmanager
def override_app_backups(
    *, commands: BackupCommands | None = None, settings: AppBackupSettings | None = None
) -> Iterator[None]:
    """測試用：換掉備份命令（`FakeBackupCommands`）與設定（Celery eager 也會用到）。"""
    previous = _Overrides(_overrides.commands, _overrides.settings)
    _overrides.commands, _overrides.settings = commands, settings
    try:
        yield
    finally:
        _overrides.commands, _overrides.settings = previous.commands, previous.settings


async def run_app_backup(payload: dict[str, Any]) -> str:
    """ops 佇列的入口：執行一份工作並把結果寫進 Redis；回傳 succeeded／skipped／failed。"""
    job = AppBackupJob.model_validate(payload)
    settings = _overrides.settings or load_app_backup_settings()
    commands = _overrides.commands or PgDumpCommands()
    try:
        result = await AppBackupService(commands, settings).run(job)
    except Exception as exc:
        logger.exception("app_backup_unexpected_error", deployment_id=job.deployment_id)
        result = _failed(BACKUP_FAILED, f"備份時發生未預期的錯誤（{type(exc).__name__}）")
    redis: Redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        await redis.set(
            result_key(settings.app_backup_redis_key_prefix, job.job_id),
            json.dumps(result, ensure_ascii=False),
            ex=RESULT_TTL_SECONDS,
        )
    finally:
        await redis.aclose()
    logger.info(
        "app_backup_finished",
        deployment_id=job.deployment_id,
        app_code=job.app_code,
        status=result["status"],
        error_code=result.get("error_code"),
    )
    return str(result["status"])
