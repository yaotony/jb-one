"""Gitea 的每日備份與還原演練（P7-h #60）：`jb_one_worker.backups.gitea`。

用暫存目錄模擬 Gitea rootless 的資料目錄（`git/repositories/<owner>/<repo>.git`、
`data/gitea.db` 的 SQLite）與設定目錄，不需要 Docker。
"""

from __future__ import annotations

import io
import json
import sqlite3
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from jb_one_worker.backups.__main__ import main
from jb_one_worker.backups.commands import BackupError
from jb_one_worker.backups.gitea import (
    GITEA_DIR_MODE,
    create_gitea_backup,
    gitea_backup_filename,
    gitea_dir,
    latest_gitea_backup,
    manifest_of,
    prepare_gitea_dir,
    prune_gitea_backups,
    render_gitea_report,
    restore_gitea_backup,
)

NOW = datetime(2026, 12, 28, 2, 30, tzinfo=UTC)


def _gitea(root: Path, repos: list[str]) -> tuple[Path, Path]:
    data, config = root / "gitea-data", root / "gitea-config"
    for full in repos:
        owner, name = full.split("/")
        repo = data / "git/repositories" / owner / f"{name}.git"
        (repo / "refs/heads").mkdir(parents=True)
        (repo / "HEAD").write_text("ref: refs/heads/main\n")
        (repo / "objects").mkdir()
    (data / "data/tmp/uploads").mkdir(parents=True)
    (data / "data/tmp/uploads/junk").write_text("暫存")
    (data / "data/queues").mkdir(parents=True)
    (data / "data/queues/q").write_text("queue")
    (data / "log").mkdir()
    (data / "log/gitea.log").write_text("log")
    db = sqlite3.connect(data / "data/gitea.db")
    db.execute("CREATE TABLE repository (id INTEGER PRIMARY KEY, name TEXT)")
    db.executemany("INSERT INTO repository (name) VALUES (?)", [(r,) for r in repos])
    db.commit()
    db.close()
    config.mkdir()
    (config / "app.ini").write_text("[security]\nINSTALL_LOCK = true\n")
    return data, config


def test_backup_and_drill_round_trip(tmp_path: Path) -> None:
    repos = ["jbone/crm", "jbone/hr_leave"]
    data, config = _gitea(tmp_path, repos)
    backups = tmp_path / "backups"
    target = backups / gitea_backup_filename(NOW)
    result = create_gitea_backup(data, config, target, now=NOW)
    assert result.repositories == repos and result.db_repositories == 2
    assert target.name == "jb-one-gitea-20261228T023000Z.tar.gz"
    assert not target.with_name(target.name + ".partial").exists()
    manifest = json.loads(manifest_of(target).read_text())
    assert manifest["repository_count"] == 2 and manifest["db_repositories"] == 2
    with tarfile.open(target) as archive:
        names = set(archive.getnames())
    assert "data/data/gitea.db" in names and "config/app.ini" in names
    assert "data/git/repositories/jbone/crm.git/HEAD" in names
    # 會重建的暫存、日誌不打包
    assert not any(n.startswith(("data/data/tmp", "data/data/queues", "data/log")) for n in names)

    assert latest_gitea_backup(backups) == target
    restored = restore_gitea_backup(target, tmp_path / "r-data", tmp_path / "r-config")
    assert restored.passed, render_gitea_report(restored, now=NOW)
    assert restored.repositories == repos and restored.db_repositories == 2
    assert restored.integrity == "ok"
    assert (tmp_path / "r-config/app.ini").read_text().startswith("[security]")
    report = render_gitea_report(restored, now=NOW)
    assert "**通過**" in report and "repo 數：備份 2／還原後 2" in report


def test_drill_detects_missing_repository_and_refuses_non_empty_target(tmp_path: Path) -> None:
    data, config = _gitea(tmp_path, ["jbone/crm"])
    target = tmp_path / "backups" / gitea_backup_filename(NOW)
    create_gitea_backup(data, config, target, now=NOW)
    manifest = json.loads(manifest_of(target).read_text())
    manifest["repositories"].append("jbone/lost")
    manifest["repository_count"] = 2
    manifest_of(target).write_text(json.dumps(manifest))
    restored = restore_gitea_backup(target, tmp_path / "a", tmp_path / "b")
    assert not restored.passed and restored.missing == ["jbone/lost"]
    assert "還原後缺少的 repo：jbone/lost" in render_gitea_report(restored, now=NOW)

    with pytest.raises(BackupError, match="不是空的"):
        restore_gitea_backup(target, tmp_path / "a", tmp_path / "c")


def test_drill_rejects_path_traversal(tmp_path: Path) -> None:
    archive = tmp_path / gitea_backup_filename(NOW)
    with tarfile.open(archive, "w:gz") as tar:
        payload = b"x"
        info = tarfile.TarInfo("data/../../escape.txt")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    manifest_of(archive).write_text(json.dumps({"repositories": [], "repository_count": 0}))
    with pytest.raises(BackupError, match="不合法的路徑"):
        restore_gitea_backup(archive, tmp_path / "d", tmp_path / "c")
    assert not (tmp_path.parent / "escape.txt").exists()


def test_missing_data_dir_fails(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="找不到 Gitea 資料目錄"):
        create_gitea_backup(tmp_path / "none", None, tmp_path / "x.tar.gz", now=NOW)


def test_prune_keeps_recent_and_current(tmp_path: Path) -> None:
    import os

    old = tmp_path / gitea_backup_filename(NOW - timedelta(days=20))
    recent = tmp_path / gitea_backup_filename(NOW - timedelta(days=1))
    other = tmp_path / "jb-one-platform-20261201T000000Z.dump"
    for path in (old, recent, other):
        path.write_text("x")
        manifest_of(path).write_text("{}")
    stamp = (NOW - timedelta(days=20)).timestamp()
    os.utime(old, (stamp, stamp))
    os.utime(other, (stamp, stamp))
    removed = prune_gitea_backups(tmp_path, retention_days=14, keep=str(recent), now=NOW)
    assert removed == [old.name]
    assert not old.exists() and not manifest_of(old).exists()
    assert recent.exists() and other.exists()


def test_cli_gitea_drill(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data, config = _gitea(tmp_path, ["jbone/crm"])
    backups = tmp_path / "backups"
    create_gitea_backup(data, config, gitea_dir(backups) / gitea_backup_filename(NOW), now=NOW)
    report = tmp_path / "report.md"
    code = main(
        [
            "gitea-drill",
            "--backup-dir",
            str(backups),
            "--data-dir",
            str(tmp_path / "rd"),
            "--config-dir",
            str(tmp_path / "rc"),
            "--report",
            str(report),
        ]
    )
    assert code == 0
    assert "**通過**" in capsys.readouterr().out and report.read_text().startswith("# Gitea")
    assert main(["gitea-drill", "--backup-dir", str(tmp_path / "nothing")]) == 2


def test_prepare_gitea_dir_sets_group_writable_setgid(tmp_path: Path) -> None:
    import stat

    directory = prepare_gitea_dir(tmp_path)
    assert directory == tmp_path / "gitea"
    assert stat.S_IMODE(directory.stat().st_mode) == GITEA_DIR_MODE
    assert prepare_gitea_dir(tmp_path) == directory  # 已存在也可以


def test_cancelled_backup_leaves_no_files(tmp_path: Path) -> None:
    import threading

    data, config = _gitea(tmp_path, ["jbone/crm"])
    target = tmp_path / "backups" / gitea_backup_filename(NOW)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(BackupError, match="逾時"):
        create_gitea_backup(data, config, target, now=NOW, cancel=cancel)
    assert not target.exists() and not manifest_of(target).exists()
    assert not target.with_name(target.name + ".partial").exists()
