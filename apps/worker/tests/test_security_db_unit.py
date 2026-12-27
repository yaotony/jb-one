"""弱點資料庫（Trivy DB）更新的單元測試（P5-c #74）：不連網、不跑 trivy、不需要資料庫。

失敗時建立異常的部分（需要 PostgreSQL）在 apps/api/tests/test_security_db_refresh.py。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from jb_one_sandbox import TRIVY_DB_MARKER, write_trivy_db_marker

from jb_one_worker import security_db
from jb_one_worker.backups.schedule import OPS_QUEUE
from jb_one_worker.celery_app import celery_app, create_celery_app
from jb_one_worker.security_db import (
    BEAT_ENTRY,
    SECURITY_DB_REFRESH,
    DownloadResult,
    SecurityDbSettings,
    needs_refresh,
    override_security_db,
    refresh,
    security_db_celery_settings,
    trivy_command,
)


def _settings(tmp_path: Path, **extra: object) -> SecurityDbSettings:
    return SecurityDbSettings(security_db_dir=str(tmp_path), **extra)  # type: ignore[arg-type]


def _fake_download(calls: list[str]) -> security_db.Downloader:
    def download(settings: SecurityDbSettings) -> DownloadResult:
        calls.append(settings.security_db_dir)
        db = Path(settings.security_db_dir) / "db"
        db.mkdir(parents=True, exist_ok=True)
        (db / "trivy.db").write_bytes(b"bolt")
        return DownloadResult(True, "下載完成")

    return download


def test_trivy_command_downloads_db_only_into_the_volume(tmp_path: Path) -> None:
    command = trivy_command(_settings(tmp_path))
    assert command[:3] == ["trivy", "image", "--download-db-only"]
    assert command[command.index("--cache-dir") + 1] == str(tmp_path)
    assert "--db-repository" not in command
    mirrored = trivy_command(
        _settings(tmp_path, security_db_repository="registry.local/trivy-db:2"), "/usr/bin/trivy"
    )
    assert mirrored[0] == "/usr/bin/trivy"
    assert mirrored[-2:] == ["--db-repository", "registry.local/trivy-db:2"]


def test_beat_schedule_routes_to_ops_and_can_be_disabled(tmp_path: Path) -> None:
    settings = security_db_celery_settings(
        _settings(tmp_path, security_db_check_interval_minutes=30)
    )
    entry = settings["beat_schedule"][BEAT_ENTRY]
    assert entry["task"] == SECURITY_DB_REFRESH
    assert entry["schedule"] == timedelta(minutes=30)
    assert entry["options"]["queue"] == OPS_QUEUE
    assert settings["task_routes"] == {"jb_one.security.*": {"queue": OPS_QUEUE}}
    disabled = security_db_celery_settings(_settings(tmp_path, security_db_refresh_enabled=False))
    assert disabled["beat_schedule"] == {}

    app = create_celery_app()
    assert app.conf.beat_schedule[BEAT_ENTRY]["task"] == SECURITY_DB_REFRESH
    assert app.conf.task_routes["jb_one.security.*"] == {"queue": OPS_QUEUE}
    import jb_one_worker.security_db_tasks  # noqa: F401 - 註冊任務

    assert SECURITY_DB_REFRESH in celery_app.tasks


async def test_refresh_downloads_when_missing_then_skips_until_due(tmp_path: Path) -> None:
    calls: list[str] = []
    settings = _settings(tmp_path)
    assert needs_refresh(settings)
    with override_security_db(settings=settings, downloader=_fake_download(calls)):
        first = await refresh()
        second = await refresh()
        forced = await refresh(force=True)

    assert first.status == "refreshed" and first.downloaded_at is not None
    assert second.status == "fresh"
    assert forced.status == "refreshed"
    assert calls == [str(tmp_path), str(tmp_path)]
    marker = json.loads((tmp_path / TRIVY_DB_MARKER).read_text(encoding="utf-8"))
    assert marker["trivy_version"] == "0.77.0" and marker["downloaded_at"]
    assert not needs_refresh(settings)


async def test_refresh_runs_again_after_refresh_hours(tmp_path: Path) -> None:
    calls: list[str] = []
    settings = _settings(tmp_path, security_db_refresh_hours=24)
    _fake_download([])(settings)
    write_trivy_db_marker(tmp_path, datetime.now(UTC) - timedelta(hours=25))
    with override_security_db(settings=settings, downloader=_fake_download(calls)):
        outcome = await refresh()
    assert outcome.status == "refreshed" and calls == [str(tmp_path)]


async def test_refresh_disabled_does_nothing(tmp_path: Path) -> None:
    calls: list[str] = []
    settings = _settings(tmp_path, security_db_refresh_enabled=False)
    with override_security_db(settings=settings, downloader=_fake_download(calls)):
        outcome = await refresh()
    assert outcome.status == "disabled" and calls == []


async def test_refresh_failure_reports_an_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reported: list[str] = []

    async def fake_report(settings: SecurityDbSettings, message: str) -> None:
        reported.append(message)

    monkeypatch.setattr(security_db, "_report_failure", fake_report)
    settings = _settings(tmp_path)
    with override_security_db(
        settings=settings, downloader=lambda s: DownloadResult(False, "連線逾時")
    ):
        outcome = await refresh()

    assert outcome.status == "failed" and outcome.message == "連線逾時"
    assert reported == ["連線逾時"]
    assert not (tmp_path / TRIVY_DB_MARKER).exists()  # 沒有寫下載時間


def test_run_trivy_download_without_binary(tmp_path: Path) -> None:
    result = security_db.run_trivy_download(_settings(tmp_path, trivy_binary="no-such-trivy-x"))
    assert not result.ok and "找不到" in result.message


def test_cli_requires_refresh_subcommand() -> None:
    assert security_db.main([]) == 2
    assert security_db.main(["oops"]) == 2
