"""還原演練：把最近一次備份還原到一個空的臨時資料庫，比對資料表數與每表筆數，輸出報告。

通常由 `infrastructure/deployment/restore-drill.sh` 在 compose profile `restore-drill` 裡執行
（臨時 PostgreSQL `restore-db`，演練完就刪掉），也可以直接：

    python -m jb_one_worker.backups drill --backup-dir /data/backups \\
        --target-url postgresql://restore@restore-db:5432/restore_drill

比對基準是備份當下寫的 manifest（與 pg_dump 同一個 snapshot 的每表筆數），不是現在的正式庫，
所以正式庫在備份後有異動也不影響判斷。

**角色**：資料庫角色屬於整個 cluster，`pg_dump` 不會備份。還原時用 `--no-owner --no-privileges`
略過擁有者與 GRANT，但 Row Level Security 的 policy 的 `TO <角色>` 仍會引用角色（例如 migration 0028
的 `runtime_app_events ... TO runtime`），目標 cluster 沒有該角色就還原失敗。所以還原前先用
`pg_restore --schema-only --no-owner --no-privileges -f -` 產生 SQL，從**備份本身**列出所有
`CREATE POLICY ... TO` 引用的角色，目標沒有的一律建成 NOLOGIN（不給任何權限），報告列出補建了哪些。
之後新增的 policy 或角色不需要改這裡。

結束碼：0＝全部一致；1＝有資料表或筆數不一致；2＝無法執行（找不到備份、目標不是空的、還原失敗）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jb_one_worker.backups.commands import (
    BackupError,
    PgConnection,
    count_rows,
    is_backup_name,
    manifest_path,
    run_command,
)

EXIT_OK = 0
EXIT_MISMATCH = 1
EXIT_ERROR = 2
DEFAULT_TIMEOUT_SECONDS = 3600
# pg_dump 輸出的 policy：
# `CREATE POLICY 名稱 ON 表 [AS 種類] [FOR 指令] TO 角色[, 角色] [USING|WITH CHECK]`
_POLICY_TO = re.compile(
    r"^CREATE POLICY .+? ON \S+(?: AS \w+)?(?: FOR \w+)? TO (.+?)(?: USING | WITH CHECK |;)",
    re.MULTILINE,
)
# 不是真的角色（關鍵字）
_ROLE_KEYWORDS = frozenset({"public", "current_user", "session_user", "current_role"})


@dataclass(frozen=True)
class DrillResult:
    backup: Path
    backup_size: int
    manifest: dict[str, Any]
    actual: dict[str, int]
    restore_seconds: float
    target: str
    created_roles: tuple[str, ...] = ()

    @property
    def expected(self) -> dict[str, int]:
        tables = self.manifest.get("tables", {})
        return {str(name): int(count) for name, count in tables.items()}

    @property
    def missing(self) -> list[str]:
        return sorted(self.expected.keys() - self.actual.keys())

    @property
    def extra(self) -> list[str]:
        return sorted(self.actual.keys() - self.expected.keys())

    @property
    def mismatched(self) -> list[str]:
        return sorted(
            name
            for name in self.expected.keys() & self.actual.keys()
            if self.expected[name] != self.actual[name]
        )

    @property
    def passed(self) -> bool:
        return not (self.missing or self.extra or self.mismatched)


def _split_roles(text: str) -> list[str]:
    """`runtime, "Mixed Role"` → `["runtime", "Mixed Role"]`。

    雙引號內的逗號不切，`""` 還原成 `"`。
    """
    roles: list[str] = []
    current: list[str] = []
    quoted = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == '"':
            if quoted and index + 1 < len(text) and text[index + 1] == '"':
                current.append('"')
                index += 2
                continue
            quoted = not quoted
        elif char == "," and not quoted:
            roles.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    roles.append("".join(current).strip())
    return [role for role in roles if role]


def policy_roles(schema_sql: str) -> set[str]:
    """備份的 schema SQL 裡，`CREATE POLICY ... TO` 引用的角色（不含 PUBLIC 等關鍵字）。"""
    found: set[str] = set()
    for match in _POLICY_TO.finditer(schema_sql):
        for role in _split_roles(match.group(1)):
            if role.lower() not in _ROLE_KEYWORDS:
                found.add(role)
    return found


async def ensure_roles(info: PgConnection, roles: set[str]) -> tuple[str, ...]:
    """目標 cluster 沒有的角色建成 NOLOGIN（不給權限）；回傳這次補建的角色。"""
    if not roles:
        return ()
    conn = await info.connect()
    try:
        existing = {
            row["rolname"]
            for row in await conn.fetch(
                "SELECT rolname FROM pg_roles WHERE rolname = ANY($1::text[])", sorted(roles)
            )
        }
        created = tuple(sorted(roles - existing))
        for role in created:
            # 角色名稱以參數交給 PostgreSQL 的 format('%I') 加引號，Python 端不組 SQL 字串
            statement = await conn.fetchval(
                "SELECT format('CREATE ROLE %I NOLOGIN', $1::text)", role
            )
            await conn.execute(statement)
    finally:
        await conn.close()
    return created


def latest_backup(directory: Path) -> Path:
    """檔名含 UTC 時間，字典序最大的就是最新；必須有對應的 manifest。"""
    if not directory.is_dir():
        raise BackupError(f"備份目錄不存在：{directory}")
    candidates = sorted(
        (p for p in directory.iterdir() if p.is_file() and is_backup_name(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    for path in candidates:
        if manifest_path(path).is_file():
            return path
    raise BackupError(f"{directory} 裡沒有可用的備份（需要 .dump 與對應的 .manifest.json）")


def load_manifest(backup: Path) -> dict[str, Any]:
    try:
        data = json.loads(manifest_path(backup).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"讀不到備份清單 {manifest_path(backup).name}：{exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get("tables"), dict):
        raise BackupError(f"備份清單格式不正確：{manifest_path(backup).name}")
    return data


async def _table_counts(info: PgConnection) -> dict[str, int]:
    conn = await info.connect()
    try:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            return await count_rows(conn)
    finally:
        await conn.close()


async def restore(backup: Path, target_url: str, *, timeout_seconds: float) -> DrillResult:
    manifest = load_manifest(backup)
    info = PgConnection.from_url(target_url)
    try:
        existing = await _table_counts(info)
    except Exception as exc:
        reason = info.scrub(str(exc)) or type(exc).__name__
        raise BackupError(f"無法連線還原目標 {info.label}：{reason}") from None
    if existing:
        raise BackupError(
            f"還原目標 {info.label} 不是空的資料庫（已有 {len(existing)} 張表），拒絕還原"
        )
    started = time.monotonic()
    schema_sql = await run_command(
        ["pg_restore", "--schema-only", "--no-owner", "--no-privileges", "--file=-", str(backup)],
        env=info.libpq_env(),
        timeout_seconds=timeout_seconds,
        label="pg_restore（列出 schema）",
        capture_stdout=True,
    )
    try:
        created_roles = await ensure_roles(
            info, policy_roles(schema_sql.decode("utf-8", errors="replace"))
        )
    except Exception as exc:
        reason = info.scrub(str(exc)) or type(exc).__name__
        raise BackupError(f"無法在還原目標補建備份引用的角色：{reason}") from None
    await run_command(
        [
            "pg_restore",
            "--no-owner",
            "--no-privileges",
            "--exit-on-error",
            f"--dbname={info.database}",
            str(backup),
        ],
        env=info.libpq_env(),
        timeout_seconds=timeout_seconds,
        label="pg_restore",
    )
    elapsed = time.monotonic() - started
    actual = await _table_counts(info)
    return DrillResult(
        backup=backup,
        backup_size=(await asyncio.to_thread(backup.stat)).st_size,
        manifest=manifest,
        actual=actual,
        restore_seconds=elapsed,
        target=info.label,
        created_roles=created_roles,
    )


def _size(num: int) -> str:
    if num < 1024:
        return f"{num} B"
    if num < 1024 * 1024:
        return f"{num / 1024:.1f} KB"
    if num < 1024**3:
        return f"{num / 1024 / 1024:.1f} MB"
    return f"{num / 1024**3:.2f} GB"


def render_report(result: DrillResult, *, now: datetime) -> str:
    expected, actual = result.expected, result.actual
    verdict = "通過" if result.passed else "不通過"
    lines = [
        "# 還原演練報告",
        "",
        f"- 執行時間：{now.astimezone(UTC).isoformat(timespec='seconds')}",
        f"- 備份檔：{result.backup.name}（{_size(result.backup_size)}）",
        f"- 備份時間：{result.manifest.get('created_at', '不明')}"
        f"（PostgreSQL {result.manifest.get('server_version', '不明')}）",
        f"- 還原目標：{result.target}",
        f"- 還原耗時：{result.restore_seconds:.1f} 秒",
        "- 還原前補建的角色（policy 引用、NOLOGIN）："
        + ("、".join(result.created_roles) if result.created_roles else "無"),
        f"- 資料表數：備份 {len(expected)}／還原後 {len(actual)}",
        f"- 總筆數：備份 {sum(expected.values())}／還原後 {sum(actual.values())}",
        f"- 結果：**{verdict}**",
        "",
    ]
    if result.missing:
        lines.append(f"還原後缺少的資料表：{'、'.join(result.missing)}")
    if result.extra:
        lines.append(f"還原後多出的資料表：{'、'.join(result.extra)}")
    if result.missing or result.extra:
        lines.append("")
    lines += ["| 資料表 | 備份時筆數 | 還原後筆數 | 結果 |", "|---|---:|---:|---|"]
    for name in sorted(expected.keys() | actual.keys()):
        before = expected.get(name)
        after = actual.get(name)
        status = "一致" if before == after else "不一致"
        lines.append(
            f"| {name} | {'—' if before is None else before} | "
            f"{'—' if after is None else after} | {status} |"
        )
    return "\n".join(lines) + "\n"


def render_error(message: str, *, now: datetime) -> str:
    return (
        "# 還原演練報告\n\n"
        f"- 執行時間：{now.astimezone(UTC).isoformat(timespec='seconds')}\n"
        "- 結果：**無法執行**\n"
        f"- 原因：{message}\n"
    )


def build_parser(parser: argparse.ArgumentParser | None = None) -> argparse.ArgumentParser:
    parser = parser or argparse.ArgumentParser(prog="python -m jb_one_worker.backups drill")
    parser.add_argument(
        "--backup-dir",
        default=os.environ.get("BACKUP_DIR", "/data/backups"),
        help="備份目錄（預設 BACKUP_DIR）",
    )
    parser.add_argument("--file", help="指定要還原的備份檔名（預設最新的一份）")
    parser.add_argument(
        "--target-url",
        default=os.environ.get("RESTORE_DATABASE_URL"),
        help="還原目標（空的資料庫；預設 RESTORE_DATABASE_URL）",
    )
    parser.add_argument("--report", help="另外把報告寫到這個檔案")
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=int(os.environ.get("BACKUP_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)),
    )
    return parser


def run(args: argparse.Namespace) -> int:
    now = datetime.now(UTC)
    code = EXIT_ERROR
    try:
        if not args.target_url:
            raise BackupError("沒有指定還原目標（--target-url 或 RESTORE_DATABASE_URL）")
        directory = Path(args.backup_dir)
        backup = directory / args.file if args.file else latest_backup(directory)
        if not backup.is_file():
            raise BackupError(f"找不到備份檔：{backup}")
        result = asyncio.run(restore(backup, args.target_url, timeout_seconds=args.timeout_seconds))
        report = render_report(result, now=now)
        code = EXIT_OK if result.passed else EXIT_MISMATCH
    except BackupError as exc:
        report = render_error(str(exc), now=now)
    sys.stdout.write(report)
    if args.report:
        Path(args.report).write_text(report, encoding="utf-8")
    return code


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
