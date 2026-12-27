"""備份的純單元測試（不需要資料庫、不跑 pg_dump）：設定驗證、beat 排程與路由、檔名、
連線資訊不外洩密碼、外部命令失敗的訊息、正式實作的列檔／刪檔、還原演練的比對與報告。"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from celery.schedules import crontab

from app.core.backup_config import BackupConfig, load_backup_config
from app.core.config import ConfigurationError
from jb_one_worker.backups import drill
from jb_one_worker.backups.commands import (
    BackupError,
    PgConnection,
    PgDumpCommands,
    backup_filename,
    is_backup_name,
    manifest_path,
    quote_ident,
    run_command,
)
from jb_one_worker.backups.schedule import (
    BEAT_ENTRY,
    OPS_QUEUE,
    RUN_SCHEDULED_BACKUP,
    backup_celery_settings,
)
from jb_one_worker.backups.testing import FakeBackupCommands
from jb_one_worker.celery_app import celery_app, create_celery_app

# ---- 設定與排程 ----


def test_backup_config_defaults() -> None:
    config = BackupConfig()
    assert config.backup_enabled is True
    assert config.backup_dir == "/data/backups"
    assert (config.schedule_hour, config.schedule_minute) == (2, 30)
    assert config.backup_timezone == "Asia/Taipei"
    assert config.backup_retention_days == 14
    assert config.backup_timeout_seconds == 3600


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BACKUP_SCHEDULE", "25:00"),
        ("BACKUP_SCHEDULE", "2:30"),
        ("BACKUP_TIMEZONE", "Mars/Olympus"),
        ("BACKUP_RETENTION_DAYS", "0"),
        ("BACKUP_TIMEOUT_SECONDS", "5"),
    ],
)
def test_invalid_backup_config_names_variable_only(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigurationError) as excinfo:
        load_backup_config()
    assert name in str(excinfo.value)
    assert value not in str(excinfo.value)


def test_beat_schedule_from_config() -> None:
    settings = backup_celery_settings(BackupConfig(backup_schedule="03:15", backup_timezone="UTC"))
    entry = settings["beat_schedule"][BEAT_ENTRY]
    assert entry["task"] == RUN_SCHEDULED_BACKUP
    assert entry["schedule"] == crontab(hour=3, minute=15)
    assert entry["options"] == {"queue": OPS_QUEUE}
    assert settings["timezone"] == "UTC"
    assert settings["task_routes"] == {
        # Gitea 的打包（P7-h #60）只給 gitea-backup-worker；完全相符的名稱優先於萬用字元
        "jb_one.backup.gitea": {"queue": "gitea-backup"},
        # registry 的打包（#159）只給 registry-backup-worker
        "jb_one.backup.registry": {"queue": "registry-backup"},
        "jb_one.backup.*": {"queue": OPS_QUEUE},
    }


def test_disabled_backup_has_no_beat_entry() -> None:
    assert backup_celery_settings(BackupConfig(backup_enabled=False))["beat_schedule"] == {}


def test_celery_app_routes_backups_to_ops_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "jb_one_worker.backups.tasks" in celery_app.conf.include
    assert celery_app.conf.task_default_queue == "agents"  # Agent 任務的佇列不變
    monkeypatch.setenv("BACKUP_SCHEDULE", "04:05")
    monkeypatch.setenv("BACKUP_TIMEZONE", "Asia/Tokyo")
    app = create_celery_app()
    assert app.conf.beat_schedule[BEAT_ENTRY]["schedule"] == crontab(hour=4, minute=5)
    assert str(app.conf.timezone) == "Asia/Tokyo"
    # 觀察期與應用健康檢查（P7-h #60）：beat 在 ops-worker，任務排到 agents 佇列
    observe = app.conf.beat_schedule["app-observation"]
    assert observe["task"] == "jb_one.observe_production"
    assert observe["options"]["queue"] == "agents"
    assert app.amqp.router.route({}, "jb_one.backup.gitea")["queue"].name == "gitea-backup"
    assert app.amqp.router.route({}, "jb_one.backup.run")["queue"].name == OPS_QUEUE
    # 異常紀錄（#48）的 jb_one.ops.* 也走同一個佇列，兩邊的路由合併；
    # 程式碼服務建置（P4-c #51）與啟動、清理服務 container（P4-f #54）
    # 固定走 sandbox 佇列的路由也要保留
    assert app.conf.task_routes == {
        "jb_one.run_code_service_build": {"queue": "sandbox"},
        "jb_one.run_service_deploy": {"queue": "sandbox"},
        "jb_one.run_service_cleanup": {"queue": "sandbox"},
        # 重啟服務（白名單動作）與觀察期的服務探測（P7-h #60）
        "jb_one.run_service_restart": {"queue": "sandbox"},
        "jb_one.run_service_probe": {"queue": "sandbox"},
        "jb_one.backup.gitea": {"queue": "gitea-backup"},
        "jb_one.backup.registry": {"queue": "registry-backup"},
        "jb_one.backup.*": {"queue": OPS_QUEUE},
        "jb_one.ops.*": {"queue": OPS_QUEUE},
        # 弱點資料庫更新（P5-c #74）
        "jb_one.security.*": {"queue": OPS_QUEUE},
    }


# ---- 檔名與連線資訊 ----


def test_backup_filename_is_utc_and_sortable() -> None:
    local = datetime(2026, 12, 25, 18, 30, 5, tzinfo=ZoneInfo("Asia/Taipei"))
    name = backup_filename(local)
    assert name == "jb-one-platform-20261225T103005Z.dump"
    assert is_backup_name(name)
    assert not is_backup_name(name + ".manifest.json")
    assert not is_backup_name("other.dump")
    assert manifest_path(Path("/b") / name) == Path("/b") / f"{name}.manifest.json"


def test_pg_connection_keeps_password_out_of_arguments() -> None:
    info = PgConnection.from_url("postgresql+asyncpg://jb:s3cret-pw@postgres:5433/jb_one")
    assert (info.host, info.port, info.user, info.database) == ("postgres", 5433, "jb", "jb_one")
    env = info.libpq_env()
    assert env["PGPASSWORD"] == "s3cret-pw"
    assert env["PGHOST"] == "postgres"
    assert "DATABASE_URL" not in env
    assert info.label == "postgres:5433/jb_one"
    assert info.scrub("FATAL: s3cret-pw is wrong") == "FATAL: *** is wrong"


def test_pg_connection_rejects_non_postgres() -> None:
    with pytest.raises(BackupError):
        PgConnection.from_url("mysql://u:p@h/db")
    with pytest.raises(BackupError):
        PgConnection.from_url("postgresql://h/")


def test_quote_ident() -> None:
    assert quote_ident('we"ird') == '"we""ird"'


# ---- 外部命令 ----


async def test_run_command_missing_binary() -> None:
    with pytest.raises(BackupError, match="找不到 pg_dump"):
        await run_command(["/nonexistent/pg_dump"], env={}, timeout_seconds=5, label="pg_dump")


async def test_run_command_nonzero_exit_includes_stderr() -> None:
    script = "import sys; sys.stderr.write('connection refused'); sys.exit(3)"
    with pytest.raises(BackupError) as excinfo:
        await run_command(
            [sys.executable, "-c", script],
            env={"PATH": os.environ.get("PATH", "")},
            timeout_seconds=30,
            label="pg_dump",
        )
    assert "結束碼 3" in str(excinfo.value)
    assert "connection refused" in str(excinfo.value)


async def test_run_command_timeout() -> None:
    with pytest.raises(BackupError, match="超過 1 秒"):
        await run_command(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            env={"PATH": os.environ.get("PATH", "")},
            timeout_seconds=1,
            label="pg_dump",
        )


async def test_pg_dump_commands_list_and_delete(tmp_path: Path) -> None:
    old = tmp_path / "jb-one-platform-20261201T000000Z.dump"
    new = tmp_path / "jb-one-platform-20261224T000000Z.dump"
    for path in (old, new):
        path.write_bytes(b"x" * 10)
        manifest_path(path).write_text("{}")
    (tmp_path / "notes.txt").write_text("不是備份")
    (tmp_path / "jb-one-platform-20261225T000000Z.dump.partial").write_bytes(b"half")

    commands = PgDumpCommands()
    files = await commands.list_files(str(tmp_path))
    assert [f.name for f in files] == [old.name, new.name]
    assert files[0].size_bytes == 10
    assert files[0].modified_at.tzinfo is not None

    await commands.delete_file(str(old))
    assert not old.exists() and not manifest_path(old).exists()
    assert new.exists()
    with pytest.raises(BackupError):
        await commands.delete_file(str(tmp_path / "notes.txt"))
    assert (tmp_path / "notes.txt").exists()
    assert await commands.list_files(str(tmp_path / "missing")) == []


async def test_fake_commands_record_calls() -> None:
    now = datetime(2026, 12, 25, tzinfo=UTC)
    fake = FakeBackupCommands(size_bytes=10, clock=lambda: now)
    result = await fake.dump("db", "/b/x.dump", timeout_seconds=9)
    assert (result.size_bytes, result.table_count, result.row_count) == (10, 3, 11)
    assert [f.name for f in await fake.list_files("/b")] == ["x.dump"]
    await fake.delete_file("/b/x.dump")
    assert fake.deleted == ["/b/x.dump"]
    fake.fail_with = "壞了"
    with pytest.raises(BackupError, match="壞了"):
        await fake.dump("db", "/b/y.dump", timeout_seconds=9)


# ---- 還原演練 ----


def _write_backup(directory: Path, name: str, tables: dict[str, int]) -> Path:
    path = directory / name
    path.write_bytes(b"dump")
    manifest_path(path).write_text(
        json.dumps({"tables": tables, "created_at": "2026-12-25T02:30:00+00:00"})
    )
    return path


def test_latest_backup_requires_manifest(tmp_path: Path) -> None:
    older = _write_backup(tmp_path, "jb-one-platform-20261223T023000Z.dump", {"public.a": 1})
    (tmp_path / "jb-one-platform-20261224T023000Z.dump").write_bytes(b"no manifest")
    assert drill.latest_backup(tmp_path) == older
    newest = _write_backup(tmp_path, "jb-one-platform-20261225T023000Z.dump", {"public.a": 1})
    assert drill.latest_backup(tmp_path) == newest
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(BackupError, match="沒有可用的備份"):
        drill.latest_backup(empty)
    with pytest.raises(BackupError, match="備份目錄不存在"):
        drill.latest_backup(tmp_path / "missing")


def _result(actual: dict[str, int], expected: dict[str, int]) -> drill.DrillResult:
    return drill.DrillResult(
        backup=Path("/b/jb-one-platform-20261225T023000Z.dump"),
        backup_size=2048,
        manifest={"tables": expected, "created_at": "2026-12-25T02:30:00+00:00"},
        actual=actual,
        restore_seconds=1.25,
        target="restore-db:5432/restore_drill",
    )


def test_drill_result_passes_when_everything_matches() -> None:
    result = _result({"public.a": 2, "public.b": 0}, {"public.a": 2, "public.b": 0})
    assert result.passed
    report = drill.render_report(result, now=datetime(2026, 12, 25, 3, tzinfo=UTC))
    assert "結果：**通過**" in report
    assert "資料表數：備份 2／還原後 2" in report
    assert "| public.a | 2 | 2 | 一致 |" in report
    assert "2.0 KB" in report


def test_drill_result_reports_differences() -> None:
    result = _result({"public.a": 1, "public.extra": 5}, {"public.a": 2, "public.gone": 3})
    assert not result.passed
    assert result.missing == ["public.gone"]
    assert result.extra == ["public.extra"]
    assert result.mismatched == ["public.a"]
    report = drill.render_report(result, now=datetime(2026, 12, 25, 3, tzinfo=UTC))
    assert "結果：**不通過**" in report
    assert "| public.a | 2 | 1 | 不一致 |" in report
    assert "| public.gone | 3 | — | 不一致 |" in report
    assert "還原後缺少的資料表：public.gone" in report


def test_policy_roles_come_from_the_dump() -> None:
    """還原前要補建的角色從備份的 schema SQL 抓（#68 的 RLS policy 引用 `runtime`）。"""
    sql = "\n".join(
        [
            "CREATE TABLE public.event_outbox (id uuid);",
            "CREATE POLICY runtime_app_events ON public.event_outbox FOR INSERT TO runtime "
            "WITH CHECK (((event_type)::text ~~ 'record.%'::text));",
            'CREATE POLICY p2 ON public.t AS RESTRICTIVE TO "Mixed, Role", app_x USING (true);',
            "CREATE POLICY p3 ON public.t TO PUBLIC USING (true);",
            "CREATE POLICY p4 ON public.t FOR SELECT TO CURRENT_USER;",
        ]
    )
    assert drill.policy_roles(sql) == {"runtime", "Mixed, Role", "app_x"}
    assert drill.policy_roles("CREATE TABLE public.a (id int);") == set()


def test_report_lists_created_roles() -> None:
    result = drill.DrillResult(
        backup=Path("/b/jb-one-platform-20261225T023000Z.dump"),
        backup_size=10,
        manifest={"tables": {}},
        actual={},
        restore_seconds=0.5,
        target="restore-db:5432/restore_drill",
        created_roles=("runtime",),
    )
    report = drill.render_report(result, now=datetime(2026, 12, 25, 3, tzinfo=UTC))
    assert "還原前補建的角色（policy 引用、NOLOGIN）：runtime" in report
    assert "還原前補建的角色（policy 引用、NOLOGIN）：無" in drill.render_report(
        _result({}, {}), now=datetime(2026, 12, 25, 3, tzinfo=UTC)
    )


async def test_run_command_can_capture_stdout() -> None:
    out = await run_command(
        [sys.executable, "-c", "print('hello')"],
        env={},
        timeout_seconds=10,
        label="python",
        capture_stdout=True,
    )
    assert out.strip() == b"hello"


def test_drill_cli_without_target_or_backup_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report_file = tmp_path / "report.md"
    code = drill.main(
        [
            "--backup-dir",
            str(tmp_path),
            "--target-url",
            "postgresql://u@h/db",
            "--report",
            str(report_file),
        ]
    )
    assert code == drill.EXIT_ERROR
    out = capsys.readouterr().out
    assert "無法執行" in out
    assert report_file.read_text(encoding="utf-8") == out
    assert drill.main(["--backup-dir", str(tmp_path), "--target-url", ""]) == drill.EXIT_ERROR
