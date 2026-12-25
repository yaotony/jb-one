"""還原演練：把最近一次備份還原到一個空的臨時資料庫，比對資料表數與每表筆數，輸出報告。

通常由 `infrastructure/deployment/restore-drill.sh` 在 compose profile `restore-drill` 裡執行
（臨時 PostgreSQL `restore-db`，演練完就刪掉），也可以直接：

    python -m jb_one_worker.backups drill --backup-dir /data/backups \\
        --target-url postgresql://restore@restore-db:5432/restore_drill

比對基準是備份當下寫的 manifest（與 pg_dump 同一個 snapshot 的每表筆數），不是現在的正式庫，
所以正式庫在備份後有異動也不影響判斷。

結束碼：0＝全部一致；1＝有資料表或筆數不一致；2＝無法執行（找不到備份、目標不是空的、還原失敗）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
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


@dataclass(frozen=True)
class DrillResult:
    backup: Path
    backup_size: int
    manifest: dict[str, Any]
    actual: dict[str, int]
    restore_seconds: float
    target: str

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
