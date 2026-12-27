"""執行一次備份：維護 `backup_runs` 狀態、失敗寫稽核、成功後清除過期備份檔。

流程：
1. 排程（`run_scheduled`）：先把逾時的 queued／running 紀錄改 failed（worker 中斷留下的），
   已有進行中的備份就略過；否則建一筆 running（trigger=scheduled）。
2. 手動（`run_queued`）：API 已建好 queued 紀錄並排入佇列；不是 queued 就略過（Celery 重送），
   排隊超過 `BACKUP_TIMEOUT_SECONDS` 就直接 failed，否則轉 running。
3. `BackupCommands.dump()` → 成功：寫大小、位置、表數與筆數，再清除超過
   `BACKUP_RETENTION_DAYS` 的舊檔（只在成功後清，連續失敗時不會把僅存的好備份刪光；
   剛產生的檔案永遠保留）。失敗：`app.services.backups.mark_failed`（error＋稽核），並建立
   異常紀錄（規則 `backup_failed`，#48；同一個交易，建立失敗不影響備份紀錄），commit 後推 SSE。

Gitea（P7-h #60）：`run_gitea` 另建一筆 `kind=gitea` 的紀錄，打包 Gitea 的資料與設定
（`backups.gitea`）到 `<BACKUP_DIR>/gitea/`。Gitea rootless 的檔案多半只有擁有者（uid 1000）讀得到，
ops-worker（uid 10001）讀不了，所以由 compose 服務 `gitea-backup-worker`（uid 1000、唯讀掛載
gitea-data／gitea-config）執行：每日排程的備份任務在平台資料庫之後準備目錄（`prepare_gitea_dir`）、
把 `jb_one.backup.gitea` 派到 `gitea-backup` 佇列（見 `tasks.py`）。失敗同樣寫稽核並建立異常
（`backup_failed`，目標 `gitea`）。`python -m jb_one_worker.backups gitea`
可以手動執行一次。

registry（#159）：`run_registry` 同樣的流程，`kind=registry`；打包前先查 `app_versions` 引用的
image 寫進 manifest（`backups.registry`），由 `registry-backup-worker` 執行。

測試用 `override_backups(commands=FakeBackupCommands(), settings=..., clock=...)` 注入假命令。
"""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import create_engine, create_session_factory
from app.core.logging import get_logger
from app.models import AppVersion, BackupRun
from app.services.backups import find_active_run, lock_backup_runs, mark_failed, stale_runs
from app.services.incidents import PendingEvent, publish_events_to
from app.services.internal_incidents import report_backup_failure
from jb_one_worker.backups import gitea, registry
from jb_one_worker.backups.commands import (
    BackupCommands,
    BackupError,
    PgDumpCommands,
    backup_filename,
)
from jb_one_worker.backups.settings import BackupSettings, load_backup_settings

logger = get_logger(__name__)

Clock = Callable[[], datetime]
Publisher = Callable[[Sequence[PendingEvent]], Awaitable[None]]

SKIPPED = "skipped"
SUCCEEDED = "succeeded"
FAILED = "failed"
_STALE_ERROR = "超過 {seconds} 秒仍未完成，視為中斷（ops-worker 可能重啟或沒有啟動）"


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _publish_via_env(events: Sequence[PendingEvent]) -> None:
    """異常紀錄的 SSE 推播：ops-worker 的環境有 REDIS_URL；推播失敗只記日誌（串流會補抓）。"""
    try:
        await publish_events_to(os.environ.get("REDIS_URL"), events)
    except Exception:
        logger.warning("backup_incident_publish_failed", exc_info=True)


@dataclass(frozen=True)
class _Archive:
    location: str
    size_bytes: int
    details: dict[str, Any]


class BackupService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        commands: BackupCommands,
        settings: BackupSettings,
        *,
        clock: Clock | None = None,
        publish: Publisher | None = None,
    ) -> None:
        self._factory = session_factory
        self._commands = commands
        self._settings = settings
        self._now = clock or _utcnow
        self._publisher = publish or _publish_via_env

    async def _publish_events(self, events: Sequence[PendingEvent]) -> None:
        if events:
            await self._publisher(events)

    async def run_scheduled(self) -> str:
        run = await self.run_new("scheduled")
        return SKIPPED if run is None else run.status

    async def run_gitea(self, trigger: str) -> BackupRun | None:
        """建一筆 `kind=gitea` 的 running 紀錄並打包 Gitea；已有進行中的 Gitea 備份回 None。"""
        directory = gitea.gitea_dir(Path(self._settings.backup_dir))

        async def prepare(
            _: AsyncSession, now: datetime, cancel: threading.Event
        ) -> Callable[[], _Archive]:
            target = directory / gitea.gitea_backup_filename(now)

            def build() -> _Archive:
                result = gitea.create_gitea_backup(
                    Path(self._settings.gitea_data_dir),
                    Path(self._settings.gitea_config_dir),
                    target,
                    now=now,
                    cancel=cancel,
                )
                return _Archive(
                    result.location,
                    result.size_bytes,
                    {
                        "repositories": result.repository_count,
                        "db_repositories": result.db_repositories,
                        "files": result.files,
                    },
                )

            return build

        def prune(keep: str) -> list[str]:
            return gitea.prune_gitea_backups(
                directory,
                retention_days=self._settings.backup_retention_days,
                keep=keep,
                now=self._now(),
            )

        return await self._run_archive("gitea", trigger, prepare, prune)

    async def run_registry(self, trigger: str) -> BackupRun | None:
        """建一筆 `kind=registry` 的 running 紀錄並打包內部 registry（#159）。"""
        directory = registry.registry_dir(Path(self._settings.backup_dir))

        async def prepare(
            session: AsyncSession, now: datetime, cancel: threading.Event
        ) -> Callable[[], _Archive]:
            # 打包前先查：這時引用得到的 image 一定已經推送完成
            rows = await session.scalars(select(AppVersion.services))
            references, unparsed = registry.references_from_services(rows.all())
            await session.commit()  # 打包可能很久，不讓交易開著
            target = directory / registry.registry_backup_filename(now)

            def build() -> _Archive:
                result = registry.create_registry_backup(
                    Path(self._settings.registry_data_dir),
                    target,
                    references,
                    unparsed=unparsed,
                    now=now,
                    cancel=cancel,
                )
                if result.missing or result.unparsed:
                    logger.warning(
                        "registry_backup_references_incomplete",
                        missing=result.missing,
                        unparsed=result.unparsed,
                    )
                return _Archive(
                    result.location,
                    result.size_bytes,
                    {
                        "references": result.references,
                        "missing": len(result.missing),
                        "unparsed": len(result.unparsed),
                        "files": result.files,
                    },
                )

            return build

        def prune(keep: str) -> list[str]:
            return registry.prune_registry_backups(
                directory, keep_count=self._settings.registry_backup_keep, keep=keep
            )

        return await self._run_archive("registry", trigger, prepare, prune)

    async def _run_archive(
        self,
        kind: str,
        trigger: str,
        prepare: Callable[
            [AsyncSession, datetime, threading.Event], Awaitable[Callable[[], _Archive]]
        ],
        prune: Callable[[str], list[str]],
    ) -> BackupRun | None:
        """volume 打包類備份的共同流程：建紀錄、在執行緒打包、成功後清除舊檔。"""
        async with self._factory() as session:
            now = self._now()
            await lock_backup_runs(session)
            active = await find_active_run(
                session,
                kind=kind,
                now=now,
                timeout_seconds=self._settings.backup_timeout_seconds,
            )
            if active is not None:
                await session.commit()
                logger.warning(f"{kind}_backup_skipped_active_run", run_id=str(active.id))
                return None
            run = BackupRun(kind=kind, status="running", trigger=trigger, started_at=now)
            session.add(run)
            await session.commit()
            cancel = threading.Event()
            try:
                build = await prepare(session, now, cancel)
                result = await asyncio.wait_for(
                    asyncio.to_thread(build), timeout=self._settings.backup_timeout_seconds
                )
            except (BackupError, TimeoutError) as exc:
                # 逾時只取消 await，執行緒還在跑：設旗標讓它停下並刪掉 .partial
                cancel.set()
                message = str(exc) or f"{kind} 備份逾時"
                mark_failed(session, run, message, now=self._now())
                events = await report_backup_failure(session, run)
                await session.commit()
                await self._publish_events(events)
                logger.error(f"{kind}_backup_failed", run_id=str(run.id), error=message)
                return run
            try:
                pruned = await asyncio.to_thread(prune, result.location)
            except OSError:
                logger.exception(f"{kind}_backup_prune_failed", run_id=str(run.id))
                pruned = []
            run.status = "succeeded"
            run.size_bytes = result.size_bytes
            run.location = result.location
            run.finished_at = self._now()
            run.details = {**result.details, "pruned": pruned}
            await session.commit()
            logger.info(
                f"{kind}_backup_succeeded",
                run_id=str(run.id),
                size_bytes=result.size_bytes,
                **result.details,
            )
            return run

    async def run_new(self, trigger: str) -> BackupRun | None:
        """建一筆 running 紀錄並立即執行；已有進行中的備份時回傳 None（略過）。

        beat 排程用 `scheduled`；`python -m jb_one_worker.backups run`（維運手動、CI）用 `manual`。
        """
        async with self._factory() as session:
            now = self._now()
            await lock_backup_runs(session)
            stale_events = await self._fail_stale(session, now)
            active = await find_active_run(
                session,
                kind="postgres",
                now=now,
                timeout_seconds=self._settings.backup_timeout_seconds,
            )
            if active is not None:
                await session.commit()
                await self._publish_events(stale_events)
                logger.warning("backup_skipped_active_run", run_id=str(active.id))
                return None
            run = BackupRun(kind="postgres", status="running", trigger=trigger, started_at=now)
            session.add(run)
            await session.commit()
            await self._publish_events(stale_events)
            await self._execute(session, run)
            return run

    async def run_queued(self, run_id: uuid.UUID) -> str:
        async with self._factory() as session:
            now = self._now()
            run = await session.get(BackupRun, run_id, with_for_update=True)
            if run is None or run.status != "queued":
                await session.rollback()
                return SKIPPED
            timeout = self._settings.backup_timeout_seconds
            if run.created_at < now - timedelta(seconds=timeout):
                mark_failed(session, run, _STALE_ERROR.format(seconds=timeout), now=now)
                events = await report_backup_failure(session, run)
                await session.commit()
                await self._publish_events(events)
                return FAILED
            run.status = "running"
            run.started_at = now
            await session.commit()
            events = await self._fail_stale(session, now)
            await session.commit()
            await self._publish_events(events)
            return await self._execute(session, run)

    async def prune(self, *, keep: str | None = None) -> list[str]:
        """刪除超過保留天數的備份檔（`keep` 永遠保留）；回傳刪掉的檔名。"""
        cutoff = self._now() - timedelta(days=self._settings.backup_retention_days)
        removed: list[str] = []
        for entry in await self._commands.list_files(self._settings.backup_dir):
            if entry.location == keep or entry.modified_at >= cutoff:
                continue
            await self._commands.delete_file(entry.location)
            removed.append(entry.name)
        if removed:
            logger.info("backup_pruned", files=removed)
        return removed

    async def _fail_stale(self, session: AsyncSession, now: datetime) -> list[PendingEvent]:
        """逾時的 queued／running 改 failed 並建立異常；回傳要在 commit 後推播的事件。"""
        timeout = self._settings.backup_timeout_seconds
        events: list[PendingEvent] = []
        for run in await stale_runs(session, now=now, timeout_seconds=timeout):
            mark_failed(session, run, _STALE_ERROR.format(seconds=timeout), now=now)
            events += await report_backup_failure(session, run)
            logger.error("backup_marked_stale", run_id=str(run.id))
        return events

    async def _execute(self, session: AsyncSession, run: BackupRun) -> str:
        started = run.started_at or self._now()
        target = str(PurePosixPath(self._settings.backup_dir) / backup_filename(started))
        error: str | None = None
        try:
            result = await self._commands.dump(
                self._settings.database_url,
                target,
                timeout_seconds=self._settings.backup_timeout_seconds,
            )
        except BackupError as exc:
            error = str(exc)
        except Exception as exc:
            logger.exception("backup_unexpected_error", run_id=str(run.id))
            error = f"備份時發生未預期的錯誤（{type(exc).__name__}），詳見 ops-worker 日誌"
        if error is not None:
            mark_failed(session, run, error, now=self._now())
            events = await report_backup_failure(session, run)
            await session.commit()
            await self._publish_events(events)
            logger.error("backup_failed", run_id=str(run.id), error=error)
            return FAILED

        details: dict[str, Any] = {"tables": result.table_count, "rows": result.row_count}
        try:
            details["pruned"] = await self.prune(keep=result.location)
        except (BackupError, OSError) as exc:
            # 清除失敗不影響這次備份成功與否，只記下來
            logger.exception("backup_prune_failed", run_id=str(run.id))
            details["pruned"] = []
            details["prune_error"] = str(exc)[:500]
        run.status = "succeeded"
        run.size_bytes = result.size_bytes
        run.location = result.location
        run.finished_at = self._now()
        run.details = details
        await session.commit()
        logger.info(
            "backup_succeeded",
            run_id=str(run.id),
            size_bytes=result.size_bytes,
            location=result.location,
        )
        return SUCCEEDED


# ---- 組裝與測試注入 ----


@dataclass
class _Overrides:
    commands: BackupCommands | None = None
    settings: BackupSettings | None = None
    clock: Clock | None = None


_overrides = _Overrides()


@contextmanager
def override_backups(
    *,
    commands: BackupCommands | None = None,
    settings: BackupSettings | None = None,
    clock: Clock | None = None,
) -> Iterator[None]:
    """測試用：在 with 區塊內換掉備份命令、設定與時鐘（Celery eager 也會用到）。"""
    previous = _Overrides(_overrides.commands, _overrides.settings, _overrides.clock)
    _overrides.commands, _overrides.settings, _overrides.clock = commands, settings, clock
    try:
        yield
    finally:
        _overrides.commands = previous.commands
        _overrides.settings = previous.settings
        _overrides.clock = previous.clock


@asynccontextmanager
async def open_service() -> AsyncIterator[BackupService]:
    settings = _overrides.settings or load_backup_settings()
    commands = _overrides.commands or PgDumpCommands()
    engine = create_engine(settings.database_url)
    try:
        yield BackupService(
            create_session_factory(engine), commands, settings, clock=_overrides.clock
        )
    finally:
        await engine.dispose()


async def execute_scheduled() -> str:
    async with open_service() as service:
        return await service.run_scheduled()


def overridden_settings() -> BackupSettings | None:
    """測試注入的設定（沒有就 None）。"""
    return _overrides.settings


async def execute_gitea(trigger: str) -> str:
    async with open_service() as service:
        run = await service.run_gitea(trigger)
    return SKIPPED if run is None else run.status


async def execute_registry(trigger: str) -> str:
    async with open_service() as service:
        run = await service.run_registry(trigger)
    return SKIPPED if run is None else run.status


async def execute_queued(run_id: uuid.UUID) -> str:
    async with open_service() as service:
        return await service.run_queued(run_id)
