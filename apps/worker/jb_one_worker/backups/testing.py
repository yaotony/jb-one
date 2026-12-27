"""測試用的假備份命令：不跑 pg_dump、不碰檔案系統，全部在記憶體。

```python
fake = FakeBackupCommands(size_bytes=2048)
fake.add_file("/backups", "jb-one-platform-20261201T000000Z.dump", modified_at=old)
fake.fail_with = "pg_dump 失敗（結束碼 1）：..."   # 下一次 dump 失敗
```
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import PurePosixPath

from jb_one_worker.backups.commands import (
    BackupError,
    BackupFile,
    DumpResult,
    is_app_backup_name,
)

DEFAULT_TABLE_COUNTS = {"public.users": 3, "public.roles": 7, "public.alembic_version": 1}


class FakeBackupCommands:
    def __init__(
        self,
        *,
        size_bytes: int = 4096,
        table_counts: dict[str, int] | None = None,
        fail_with: str | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.size_bytes = size_bytes
        self.table_counts = dict(table_counts or DEFAULT_TABLE_COUNTS)
        self.fail_with = fail_with
        self._clock = clock or (lambda: datetime.now(UTC))
        self.files: dict[str, BackupFile] = {}
        self.dumps: list[tuple[str, str, float]] = []
        self.deleted: list[str] = []
        # 應用 schema 備份（P5-e1 #139）
        self.schemas: set[str] = set()  # 「存在」的 schema
        self.schema_dumps: list[tuple[str, str]] = []

    def add_file(
        self, directory: str, name: str, *, modified_at: datetime, size_bytes: int = 1024
    ) -> BackupFile:
        location = str(PurePosixPath(directory) / name)
        entry = BackupFile(name, location, size_bytes, modified_at)
        self.files[location] = entry
        return entry

    async def dump(
        self, database_url: str, target: str, *, timeout_seconds: float, schema: str | None = None
    ) -> DumpResult:
        self.dumps.append((database_url, target, timeout_seconds))
        if schema is not None:
            self.schema_dumps.append((schema, target))
        if self.fail_with is not None:
            raise BackupError(self.fail_with)
        path = PurePosixPath(target)
        self.files[target] = BackupFile(path.name, target, self.size_bytes, self._clock())
        return DumpResult(target, self.size_bytes, dict(self.table_counts))

    async def list_files(self, directory: str) -> list[BackupFile]:
        base = PurePosixPath(directory)
        return sorted(
            (f for f in self.files.values() if PurePosixPath(f.location).parent == base),
            key=lambda f: f.name,
        )

    async def delete_file(self, location: str) -> None:
        self.deleted.append(location)
        self.files.pop(location, None)

    async def schema_exists(self, database_url: str, schema: str) -> bool:
        return schema in self.schemas

    async def list_app_backups(self, directory: str) -> list[BackupFile]:
        base = PurePosixPath(directory)
        return sorted(
            (
                f
                for f in self.files.values()
                if PurePosixPath(f.location).parent == base and is_app_backup_name(f.name)
            ),
            key=lambda f: (f.modified_at, f.name),
        )

    async def delete_app_backup(self, location: str) -> None:
        if not is_app_backup_name(PurePosixPath(location).name):
            raise BackupError(f"拒絕刪除不是應用備份檔的檔案：{location}")
        self.deleted.append(location)
        self.files.pop(location, None)
