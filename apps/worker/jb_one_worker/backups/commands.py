"""備份的外部命令介面與正式實作。

`BackupCommands` 是測試接縫（母單 #43 Testing Decisions）：正式環境用 `PgDumpCommands`
（真的執行 pg_dump、操作備份目錄），測試用 `jb_one_worker.backups.testing.FakeBackupCommands`。

備份檔與清單（manifest）：
- `jb-one-platform-<UTC 時間>.dump`：`pg_dump --format=custom`，先寫 `.partial` 成功後才改名，
  失敗或逾時不會留下看起來完整的檔案。
- `<備份檔>.manifest.json`：同一個 snapshot 下每張表的筆數（還原演練用來比對）。pg_dump 以
  `--snapshot` 匯入計數用交易匯出的 snapshot，兩者看到的資料完全一致。
- 密碼只經環境變數 `PGPASSWORD` 傳給 pg_dump，不出現在指令列、日誌或錯誤訊息。
- 應用正式 schema 的備份（P5-e1 #139，ADR-0020）：`dump(..., schema="app_<code>")` 只 dump 那個
  schema（`pg_dump --schema`），清單也只算那個 schema 的表；檔名是 `<部署 id>.dump`，放在
  `<BACKUP_DIR>/apps/<應用代碼>/`（平台備份的清除只看 `jb-one-platform-*.dump`，不會動到它們）。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import asyncpg
from sqlalchemy.engine import make_url

BACKUP_PREFIX = "jb-one-platform-"
BACKUP_SUFFIX = ".dump"
MANIFEST_SUFFIX = ".manifest.json"
PARTIAL_SUFFIX = ".partial"
MANIFEST_FORMAT = 1
_STDERR_TAIL = 1500
# 應用 schema 備份檔：`<部署 id（uuid）>.dump`
_APP_BACKUP_NAME = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.dump$"
)
_SCHEMA_NAME = re.compile(r"^app_[a-z][a-z0-9_]{1,45}$")


class BackupError(Exception):
    """備份命令失敗。訊息給人看（寫進 `backup_runs.error` 與稽核），不得含密碼。"""


@dataclass(frozen=True)
class BackupFile:
    name: str
    location: str
    size_bytes: int
    modified_at: datetime


@dataclass(frozen=True)
class DumpResult:
    location: str
    size_bytes: int
    table_counts: dict[str, int]

    @property
    def table_count(self) -> int:
        return len(self.table_counts)

    @property
    def row_count(self) -> int:
        return sum(self.table_counts.values())


class BackupCommands(Protocol):
    async def dump(
        self, database_url: str, target: str, *, timeout_seconds: float, schema: str | None = None
    ) -> DumpResult:
        """把整個資料庫（或只有 `schema`）dump 到 `target`（完整路徑）；失敗丟 `BackupError`。"""
        ...

    async def schema_exists(self, database_url: str, schema: str) -> bool:
        """資料庫裡有沒有這個 schema（第一次正式部署時還沒有，不需要備份）。"""
        ...

    async def list_app_backups(self, directory: str) -> list[BackupFile]:
        """應用 schema 的備份檔（`<部署 id>.dump`），依修改時間舊到新。"""
        ...

    async def delete_app_backup(self, location: str) -> None:
        """刪除一個應用 schema 備份檔（連同 manifest）；檔名不符合規則就拒絕。"""
        ...

    async def list_files(self, directory: str) -> list[BackupFile]:
        """目錄裡的備份檔（只含本平台命名規則的 `.dump`，不含 manifest 與暫存檔）。"""
        ...

    async def delete_file(self, location: str) -> None:
        """刪除一個備份檔（連同 manifest）；檔案不存在不算錯。"""
        ...


def backup_filename(now: datetime) -> str:
    return f"{BACKUP_PREFIX}{now.astimezone(UTC):%Y%m%dT%H%M%SZ}{BACKUP_SUFFIX}"


def is_backup_name(name: str) -> bool:
    return name.startswith(BACKUP_PREFIX) and name.endswith(BACKUP_SUFFIX)


def is_app_backup_name(name: str) -> bool:
    return _APP_BACKUP_NAME.fullmatch(name) is not None


def check_schema_name(schema: str) -> str:
    """只接受 `app_<代碼>` 形式的 schema 名稱（會放進 pg_dump 參數與 SQL 識別字）。"""
    if _SCHEMA_NAME.fullmatch(schema) is None:
        raise BackupError(f"不接受的 schema 名稱：{schema!r}")
    return schema


def manifest_path(dump_path: Path) -> Path:
    return dump_path.with_name(dump_path.name + MANIFEST_SUFFIX)


# ---- 連線資訊 ----


@dataclass(frozen=True)
class PgConnection:
    host: str
    port: int
    user: str
    password: str | None
    database: str

    @classmethod
    def from_url(cls, url: str) -> PgConnection:
        """接受 `postgresql+asyncpg://` 或 `postgresql://`。"""
        parsed = make_url(url)
        if not parsed.drivername.startswith("postgresql"):
            raise BackupError("DATABASE_URL 不是 PostgreSQL 連線字串")
        if not parsed.database or not parsed.username:
            raise BackupError("DATABASE_URL 缺少資料庫名稱或使用者")
        return cls(
            host=parsed.host or "127.0.0.1",
            port=parsed.port or 5432,
            user=parsed.username,
            password=parsed.password,
            database=parsed.database,
        )

    @property
    def label(self) -> str:
        return f"{self.host}:{self.port}/{self.database}"

    def libpq_env(self) -> dict[str, str]:
        """給 pg_dump／pg_restore 子程序的環境變數（只帶必要的，不繼承整個環境）。"""
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "LANG": "C.UTF-8",
            "PGHOST": self.host,
            "PGPORT": str(self.port),
            "PGUSER": self.user,
            "PGDATABASE": self.database,
            "PGAPPNAME": "jb-one-backup",
            "PGCONNECT_TIMEOUT": "10",
        }
        if self.password:
            env["PGPASSWORD"] = self.password
        return env

    async def connect(self) -> Any:
        return await asyncpg.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            database=self.database,
            timeout=10,
        )

    def scrub(self, text: str) -> str:
        """保險：萬一外部工具把密碼印出來，換掉。"""
        return text.replace(self.password, "***") if self.password else text


# ---- 每表筆數（備份與還原演練共用） ----

_TABLES_SQL = """
SELECT n.nspname AS schema_name, c.relname AS table_name
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_toast%'
  AND n.nspname NOT LIKE 'pg\\_temp%'
  AND ($1::text IS NULL OR n.nspname = $1::text)
ORDER BY 1, 2
"""


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


async def count_rows(conn: Any, schema: str | None = None) -> dict[str, int]:
    """`{"schema.table": 筆數}`（`schema` 有給就只算那個 schema）。

    在呼叫端的交易（snapshot）內執行。
    """
    counts: dict[str, int] = {}
    for row in await conn.fetch(_TABLES_SQL, schema):
        schema, table = str(row["schema_name"]), str(row["table_name"])
        qualified = f"{quote_ident(schema)}.{quote_ident(table)}"
        # 名稱來自系統目錄並經 quote_ident，不是使用者輸入
        value = await conn.fetchval(f"SELECT count(*) FROM {qualified}")  # noqa: S608
        counts[f"{schema}.{table}"] = int(value)
    return counts


def _tail(data: bytes) -> str:
    text = data.decode("utf-8", errors="replace").strip()
    return text[-_STDERR_TAIL:] if len(text) > _STDERR_TAIL else text


async def run_command(
    args: list[str],
    *,
    env: dict[str, str],
    timeout_seconds: float,
    label: str,
    capture_stdout: bool = False,
) -> bytes:
    """執行外部命令；找不到、逾時、非 0 結束碼都轉成 `BackupError`（附 stderr 末段）。

    `capture_stdout=True` 時回傳標準輸出（例如 `pg_restore -f -` 產生的 SQL），否則回傳空 bytes。
    """
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if capture_stdout else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        raise BackupError(f"找不到 {label} 指令（{args[0]}）") from None
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout_seconds)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise BackupError(f"{label} 超過 {int(timeout_seconds)} 秒未完成，已中止") from None
    if process.returncode != 0:
        detail = _tail(stderr) or "（沒有錯誤輸出）"
        raise BackupError(f"{label} 失敗（結束碼 {process.returncode}）：{detail}")
    return stdout or b""


# ---- 正式實作 ----


class PgDumpCommands:
    """真的執行 pg_dump（PostgreSQL 18 client，api image 內建）與檔案操作。"""

    def __init__(self, pg_dump: str = "pg_dump") -> None:
        self._pg_dump = pg_dump

    async def dump(
        self, database_url: str, target: str, *, timeout_seconds: float, schema: str | None = None
    ) -> DumpResult:
        info = PgConnection.from_url(database_url)
        schema_args = [f"--schema={check_schema_name(schema)}"] if schema is not None else []
        target_path = Path(target)
        partial = target_path.with_name(target_path.name + PARTIAL_SUFFIX)
        await asyncio.to_thread(target_path.parent.mkdir, parents=True, exist_ok=True)
        try:
            try:
                conn = await info.connect()
            except Exception as exc:
                reason = info.scrub(str(exc)) or type(exc).__name__
                raise BackupError(f"無法連線資料庫 {info.label}：{reason}") from None
            try:
                transaction = conn.transaction(isolation="repeatable_read", readonly=True)
                await transaction.start()
                try:
                    snapshot = str(await conn.fetchval("SELECT pg_export_snapshot()"))
                    server_version = str(await conn.fetchval("SHOW server_version"))
                    counts = await count_rows(conn, schema)
                    await run_command(
                        [
                            self._pg_dump,
                            "--format=custom",
                            f"--file={partial}",
                            f"--snapshot={snapshot}",
                            "--no-password",
                            *schema_args,
                        ],
                        env=info.libpq_env(),
                        timeout_seconds=timeout_seconds,
                        label="pg_dump",
                    )
                finally:
                    await transaction.rollback()
            finally:
                await conn.close()
            manifest = {
                "format": MANIFEST_FORMAT,
                "database": info.database,
                "schema": schema,
                "server_version": server_version,
                "created_at": datetime.now(UTC).isoformat(),
                "table_count": len(counts),
                "row_count": sum(counts.values()),
                "tables": counts,
            }
            size = await asyncio.to_thread(_finalize, partial, target_path, manifest)
        except BackupError as exc:
            await asyncio.to_thread(partial.unlink, missing_ok=True)
            raise BackupError(info.scrub(str(exc))) from None
        except BaseException:
            await asyncio.to_thread(partial.unlink, missing_ok=True)
            raise
        return DumpResult(location=str(target_path), size_bytes=size, table_counts=counts)

    async def list_files(self, directory: str) -> list[BackupFile]:
        return await asyncio.to_thread(_list_backups, Path(directory))

    async def delete_file(self, location: str) -> None:
        await asyncio.to_thread(_delete_backup, Path(location))

    async def schema_exists(self, database_url: str, schema: str) -> bool:
        info = PgConnection.from_url(database_url)
        try:
            conn = await info.connect()
        except Exception as exc:
            reason = info.scrub(str(exc)) or type(exc).__name__
            raise BackupError(f"無法連線資料庫 {info.label}：{reason}") from None
        try:
            return bool(
                await conn.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = $1)",
                    check_schema_name(schema),
                )
            )
        finally:
            await conn.close()

    async def list_app_backups(self, directory: str) -> list[BackupFile]:
        return await asyncio.to_thread(_list_app_backups, Path(directory))

    async def delete_app_backup(self, location: str) -> None:
        await asyncio.to_thread(_delete_app_backup, Path(location))


def _finalize(partial: Path, target: Path, manifest: dict[str, Any]) -> int:
    """先寫 manifest，再把 dump 從 .partial 改成正式檔名；回傳檔案大小。"""
    manifest_file = manifest_path(target)
    tmp_manifest = manifest_file.with_name(manifest_file.name + PARTIAL_SUFFIX)
    tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_manifest, manifest_file)
    os.replace(partial, target)
    return target.stat().st_size


def _list_backups(directory: Path) -> list[BackupFile]:
    if not directory.is_dir():
        return []
    files: list[BackupFile] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or not is_backup_name(path.name):
            continue
        stat = path.stat()
        files.append(
            BackupFile(
                name=path.name,
                location=str(path),
                size_bytes=stat.st_size,
                modified_at=datetime.fromtimestamp(stat.st_mtime, UTC),
            )
        )
    return files


def _delete_backup(path: Path) -> None:
    if not is_backup_name(path.name):
        raise BackupError(f"拒絕刪除不是備份檔的檔案：{path.name}")
    path.unlink(missing_ok=True)
    manifest_path(path).unlink(missing_ok=True)


def _list_app_backups(directory: Path) -> list[BackupFile]:
    if not directory.is_dir():
        return []
    files: list[BackupFile] = []
    for path in directory.iterdir():
        if not path.is_file() or not is_app_backup_name(path.name):
            continue
        stat = path.stat()
        files.append(
            BackupFile(
                name=path.name,
                location=str(path),
                size_bytes=stat.st_size,
                modified_at=datetime.fromtimestamp(stat.st_mtime, UTC),
            )
        )
    return sorted(files, key=lambda f: (f.modified_at, f.name))


def _delete_app_backup(path: Path) -> None:
    if not is_app_backup_name(path.name):
        raise BackupError(f"拒絕刪除不是應用備份檔的檔案：{path.name}")
    path.unlink(missing_ok=True)
    manifest_path(path).unlink(missing_ok=True)
