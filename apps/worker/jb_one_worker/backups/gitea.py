"""Gitea 的每日備份與還原演練（P7-h #60）。

Gitea（ADR-0006）放 AI 寫的程式碼服務：repo 與 SQLite 資料庫在 volume `gitea-data`
（`/var/lib/gitea`），設定檔 `app.ini` 在 `gitea-config`（`/etc/gitea`）。Gitea rootless 以 uid 1000
執行，`git/`、`custom/`、`app.ini`、`jwt/private.pem` 等只有擁有者讀得到，所以打包由 compose 服務
`gitea-backup-worker`（api image、uid 1000、另加 ops-worker 的群組 10001）執行：它**唯讀**掛載這兩個
volume（`GITEA_DATA_DIR`、`GITEA_CONFIG_DIR`），只消費 `gitea-backup` 佇列。每天在平台資料庫備份之後
由 ops-worker 準備 `<BACKUP_DIR>/gitea/`（`prepare_gitea_dir`：群組 10001 可寫、setgid）並派工：

- 檔名 `<BACKUP_DIR>/gitea/jb-one-gitea-<UTC 時間>.tar.gz`（先寫 `.partial`，成功才改名），同目錄
  `<檔名>.manifest.json` 記錄 repo 清單與數量、SQLite 的 `repository` 筆數、檔案數。
- **SQLite 用線上備份 API 取一致的快照**（`sqlite3.Connection.backup`，唯讀開啟），不直接複製正在
  寫入的資料庫檔；壓縮檔裡的 `data/data/gitea.db` 是這份快照。`-wal`／`-shm`／`-journal` 不打包。
- 不打包會重建的暫存：`data/tmp`、`data/queues`、`data/sessions`、`log`。
- repo（bare git）直接打包：git 物件只增不改，備份期間有人 push 時最壞是少了那次 push 的物件或
  ref（下一次備份會有）；要零誤差就在維護時段停 Gitea 後手動執行 `make backup-gitea-now`。
- 保留天數與平台備份相同（`BACKUP_RETENTION_DAYS`），成功後清除更舊的 Gitea 備份。
- 結果寫 `backup_runs`（`kind=gitea`），失敗寫稽核並建立異常（`backup_failed`，目標 `gitea`）。

還原演練（`gitea-drill`）：把壓縮檔解到**空的**目標目錄（`--data-dir`、`--config-dir`，通常是
臨時 volume），比對 repo 目錄數與 manifest、`repository` 筆數與 manifest、SQLite
`PRAGMA integrity_check`；`infrastructure/deployment/restore-gitea-drill.sh` 再用這兩個臨時 volume
啟一個臨時 Gitea 確認能開起來。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from jb_one_worker.backups.commands import BackupError

GITEA_SUBDIR = "gitea"
GITEA_DIR_MODE = 0o2770  # setgid＋群組可寫：ops-worker 建、gitea-backup-worker（群組 10001）寫
GITEA_PREFIX = "jb-one-gitea-"
GITEA_SUFFIX = ".tar.gz"
MANIFEST_SUFFIX = ".manifest.json"
PARTIAL_SUFFIX = ".partial"
MANIFEST_FORMAT = 1
DB_RELATIVE = PurePosixPath("data/gitea.db")
REPOS_RELATIVE = PurePosixPath("git/repositories")
# 不打包的路徑（相對於 GITEA_DATA_DIR）：會重建的暫存與日誌
SKIP_DATA_PATHS = ("data/tmp", "data/queues", "data/sessions", "log", "tmp")
_SQLITE_SIDE_FILES = ("-wal", "-shm", "-journal")


def gitea_dir(backup_dir: Path) -> Path:
    """Gitea 備份的目錄（`<BACKUP_DIR>/gitea`）。"""
    return backup_dir / GITEA_SUBDIR


def prepare_gitea_dir(backup_dir: Path) -> Path:
    """ops-worker 在派工前建立 Gitea 備份目錄並設權限（已存在就只確認權限）。"""
    directory = gitea_dir(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, GITEA_DIR_MODE)
    return directory


def gitea_backup_filename(now: datetime) -> str:
    return f"{GITEA_PREFIX}{now.astimezone(UTC):%Y%m%dT%H%M%SZ}{GITEA_SUFFIX}"


def is_gitea_backup_name(name: str) -> bool:
    return name.startswith(GITEA_PREFIX) and name.endswith(GITEA_SUFFIX)


def manifest_of(archive: Path) -> Path:
    return archive.with_name(archive.name + MANIFEST_SUFFIX)


@dataclass(frozen=True)
class GiteaBackupResult:
    location: str
    size_bytes: int
    repositories: list[str]
    db_repositories: int | None
    files: int

    @property
    def repository_count(self) -> int:
        return len(self.repositories)


def list_repositories(data_dir: Path) -> list[str]:
    """`git/repositories/<owner>/<name>.git` → `owner/name`（依名稱排序）。"""
    root = data_dir / REPOS_RELATIVE
    if not root.is_dir():
        return []
    found: list[str] = []
    for owner in sorted(p for p in root.iterdir() if p.is_dir()):
        for repo in sorted(p for p in owner.iterdir() if p.is_dir() and p.name.endswith(".git")):
            found.append(f"{owner.name}/{repo.name[:-4]}")
    return found


def count_db_repositories(db_path: Path) -> int | None:
    """SQLite 的 `repository` 筆數；表不存在（Gitea 還沒初始化）回 None。"""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='repository'"
        ).fetchone()
        if not row or not row[0]:
            return None
        count = conn.execute("SELECT count(*) FROM repository").fetchone()
        return int(count[0]) if count else 0
    finally:
        conn.close()


def snapshot_sqlite(source: Path, target: Path) -> None:
    """以 SQLite 線上備份 API 取一致的快照（來源唯讀開啟）。"""
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _skipped(relative: PurePosixPath) -> bool:
    text = relative.as_posix()
    if relative == DB_RELATIVE or any(text == f"{DB_RELATIVE}{s}" for s in _SQLITE_SIDE_FILES):
        return True
    return any(text == skip or text.startswith(f"{skip}/") for skip in SKIP_DATA_PATHS)


def _walk(root: Path) -> Iterator[tuple[Path, PurePosixPath]]:
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        rel_dir = PurePosixPath(base.relative_to(root).as_posix())
        dirnames[:] = sorted(d for d in dirnames if not _skipped(rel_dir / d))
        for name in sorted(filenames):
            relative = rel_dir / name
            if not _skipped(relative):
                yield base / name, relative


def create_gitea_backup(
    data_dir: Path,
    config_dir: Path | None,
    target: Path,
    *,
    now: datetime | None = None,
    cancel: threading.Event | None = None,
) -> GiteaBackupResult:
    """打包 Gitea 的資料與設定到 `target`（完整路徑），並寫 manifest；失敗丟 `BackupError`。

    `cancel` 被設起時（呼叫端逾時）在下一個檔案前停下、刪掉 `.partial`，不留下看起來完整的備份。
    """

    def check_cancel() -> None:
        if cancel is not None and cancel.is_set():
            raise BackupError("Gitea 備份逾時，已中止（沒有留下備份檔）")

    if not data_dir.is_dir():
        raise BackupError(
            f"找不到 Gitea 資料目錄 {data_dir}（ops-worker 要唯讀掛載 volume gitea-data）"
        )
    moment = now or datetime.now(UTC)
    repositories = list_repositories(data_dir)
    partial = target.with_name(target.name + PARTIAL_SUFFIX)
    db_path = data_dir / DB_RELATIVE
    files = 0
    db_repositories: int | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with (
            tempfile.TemporaryDirectory(prefix="jb-one-gitea-") as tmp,
            tarfile.open(partial, "w:gz") as archive,
        ):
            if db_path.is_file():
                snapshot = Path(tmp) / "gitea.db"
                snapshot_sqlite(db_path, snapshot)
                db_repositories = count_db_repositories(snapshot)
                archive.add(snapshot, arcname=f"data/{DB_RELATIVE}")
                files += 1
            for path, relative in _walk(data_dir):
                check_cancel()
                if path.is_symlink() or not path.is_file():
                    continue
                archive.add(path, arcname=f"data/{relative}", recursive=False)
                files += 1
            if config_dir is not None and config_dir.is_dir():
                for path, relative in _walk(config_dir):
                    check_cancel()
                    if path.is_file() and not path.is_symlink():
                        archive.add(path, arcname=f"config/{relative}", recursive=False)
                        files += 1
        check_cancel()
        partial.replace(target)
    except BackupError:
        partial.unlink(missing_ok=True)
        raise
    except (OSError, sqlite3.Error, tarfile.TarError) as exc:
        partial.unlink(missing_ok=True)
        raise BackupError(f"Gitea 備份失敗（{type(exc).__name__}）：{exc}") from None
    size = target.stat().st_size
    manifest = {
        "format": MANIFEST_FORMAT,
        "kind": "gitea",
        "created_at": moment.astimezone(UTC).isoformat(timespec="seconds"),
        "repositories": repositories,
        "repository_count": len(repositories),
        "db_repositories": db_repositories,
        "files": files,
        "size_bytes": size,
    }
    manifest_of(target).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return GiteaBackupResult(str(target), size, repositories, db_repositories, files)


def prune_gitea_backups(
    directory: Path, *, retention_days: int, keep: str, now: datetime
) -> list[str]:
    """刪除超過保留天數的 Gitea 備份（連同 manifest）；`keep` 永遠保留。回傳刪掉的檔名。"""
    cutoff = (now - timedelta(days=retention_days)).timestamp()
    removed: list[str] = []
    if not directory.is_dir():
        return removed
    for path in sorted(directory.iterdir()):
        if not is_gitea_backup_name(path.name) or str(path) == keep:
            continue
        if path.stat().st_mtime >= cutoff:
            continue
        path.unlink(missing_ok=True)
        manifest_of(path).unlink(missing_ok=True)
        removed.append(path.name)
    return removed


def latest_gitea_backup(directory: Path) -> Path:
    if not directory.is_dir():
        raise BackupError(f"備份目錄不存在：{directory}")
    candidates = sorted(
        (p for p in directory.iterdir() if p.is_file() and is_gitea_backup_name(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    for path in candidates:
        if manifest_of(path).is_file():
            return path
    raise BackupError(f"{directory} 裡沒有可用的 Gitea 備份（需要 .tar.gz 與對應的 manifest）")


# ---- 還原演練 ----


@dataclass(frozen=True)
class GiteaDrillResult:
    archive: Path
    manifest: dict[str, Any]
    repositories: list[str]
    db_repositories: int | None
    integrity: str
    restore_seconds: float
    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        expected_db = self.manifest.get("db_repositories")
        return (
            not self.missing
            and not self.extra
            and len(self.repositories) == int(self.manifest.get("repository_count", -1))
            and (expected_db is None or expected_db == self.db_repositories)
            and self.integrity in ("ok", "無資料庫")
        )


def _empty(directory: Path) -> bool:
    return not directory.exists() or not any(directory.iterdir())


def _safe_members(archive: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members: list[tarfile.TarInfo] = []
    for member in archive.getmembers():
        path = PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or path.parts[0] not in ("data", "config"):
            raise BackupError(f"壓縮檔含不合法的路徑：{member.name}")
        if not (member.isfile() or member.isdir()):
            raise BackupError(f"壓縮檔含不允許的檔案類型：{member.name}")
        members.append(member)
    return members


def restore_gitea_backup(archive: Path, data_dir: Path, config_dir: Path) -> GiteaDrillResult:
    """把 Gitea 備份解到空的目錄並比對；目標不是空的就拒絕（避免蓋掉真的 Gitea）。"""
    manifest_file = manifest_of(archive)
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"讀不到 Gitea 備份清單 {manifest_file.name}：{exc}") from None
    for target in (data_dir, config_dir):
        if not _empty(target):
            raise BackupError(f"還原目標 {target} 不是空的，拒絕還原")
    started = time.monotonic()
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in _safe_members(tar):
                top, *rest = PurePosixPath(member.name).parts
                if not rest:
                    continue
                destination = (data_dir if top == "data" else config_dir).joinpath(*rest)
                if member.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    continue
                with source, destination.open("wb") as out:
                    shutil.copyfileobj(source, out)
                os.chmod(destination, member.mode & 0o755 or 0o644)
    except (OSError, tarfile.TarError) as exc:
        raise BackupError(f"解開 Gitea 備份失敗（{type(exc).__name__}）：{exc}") from None
    elapsed = time.monotonic() - started
    repositories = list_repositories(data_dir)
    db_path = data_dir / DB_RELATIVE
    db_repositories: int | None = None
    integrity = "無資料庫"
    if db_path.is_file():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                integrity = str(row[0]) if row else "沒有結果"
            finally:
                conn.close()
            db_repositories = count_db_repositories(db_path)
        except sqlite3.Error as exc:
            integrity = f"錯誤：{exc}"
    expected = {str(name) for name in manifest.get("repositories", [])}
    actual = set(repositories)
    return GiteaDrillResult(
        archive=archive,
        manifest=manifest,
        repositories=repositories,
        db_repositories=db_repositories,
        integrity=integrity,
        restore_seconds=elapsed,
        missing=sorted(expected - actual),
        extra=sorted(actual - expected),
    )


def render_gitea_report(result: GiteaDrillResult, *, now: datetime) -> str:
    manifest = result.manifest
    verdict = "通過" if result.passed else "不通過"
    lines = [
        "# Gitea 還原演練報告",
        "",
        f"- 執行時間：{now.astimezone(UTC).isoformat(timespec='seconds')}",
        f"- 備份檔：{result.archive.name}（{manifest.get('size_bytes', '不明')} bytes）",
        f"- 備份時間：{manifest.get('created_at', '不明')}",
        f"- 解開耗時：{result.restore_seconds:.1f} 秒",
        f"- repo 數：備份 {manifest.get('repository_count', '不明')}／還原後 "
        f"{len(result.repositories)}",
        f"- 資料庫的 repository 筆數：備份 {manifest.get('db_repositories', '不明')}／還原後 "
        f"{'不明' if result.db_repositories is None else result.db_repositories}",
        f"- SQLite integrity_check：{result.integrity}",
        f"- 結果：**{verdict}**",
    ]
    if result.missing:
        lines.append(f"- 還原後缺少的 repo：{'、'.join(result.missing)}")
    if result.extra:
        lines.append(f"- 還原後多出的 repo：{'、'.join(result.extra)}")
    return "\n".join(lines) + "\n"
