"""維運指令：`python -m jb_one_worker.backups <run|drill|gitea-prepare|gitea|gitea-drill|
registry-prepare|registry|registry-drill|registry-restore>`。

- `run`：立即同步執行一次備份（不經 Celery；寫 `backup_runs`，trigger=manual，requested_by 為空）。
  用在 CI 的還原演練 job、或 ops-worker 沒在跑時人工補一次。結束碼 0 成功、1 失敗、3 已有備份在跑。
- `drill`：還原演練，見 `drill.py`。
- `gitea-prepare`（P7-h #60）：建立 `<BACKUP_DIR>/gitea/` 並設權限（setgid、群組 10001 可寫）；
  要在 ops-worker（備份目錄的擁有者）裡執行。每日排程會自動做，手動打包前先跑一次。
- `gitea`（P7-h #60）：立即打包一次 Gitea（`kind=gitea`），結束碼同 `run`。要在
  `gitea-backup-worker`（uid 1000）裡執行（`make backup-gitea-now`），ops-worker 讀不到
  Gitea 的檔案。
- `gitea-drill`（P7-h #60）：把 `<BACKUP_DIR>/gitea/` 最近一次（或 `--file`）Gitea 備份解到
  空的目錄並比對，見 `gitea.py`；
  結束碼 0 通過、1 不一致、2 無法執行。
- `registry-prepare`／`registry`（#159）：與 Gitea 的兩個指令相同做法，`registry` 要在
  `registry-backup-worker` 裡執行（`make backup-registry-now`）。
- `registry-drill`（#159）：把最近一次（或 `--file`）registry 備份解到空目錄，再向 `--url` 的
  registry 確認 `app_versions` 引用的 digest 都在；`--verify-only` 不解開、只驗證。結束碼同上。
- `registry-restore`（#159）：只把備份解到空目錄（災難復原用）。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.core.logging import configure_logging
from jb_one_worker.backups import drill, gitea, registry
from jb_one_worker.backups.commands import BackupError
from jb_one_worker.backups.service import open_service


async def _run_now() -> int:
    async with open_service() as service:
        run = await service.run_new("manual")
    if run is None:
        sys.stdout.write("已有備份正在進行，這次略過\n")
        return 3
    if run.status == "succeeded":
        sys.stdout.write(f"備份成功：{run.location}（{run.size_bytes} bytes）\n")
        return 0
    sys.stdout.write(f"備份失敗：{run.error}\n")
    return 1


async def _gitea_now() -> int:
    async with open_service() as service:
        run = await service.run_gitea("manual")
    if run is None:
        sys.stdout.write("已有備份正在進行，這次略過\n")
        return 3
    if run.status == "succeeded":
        sys.stdout.write(
            f"Gitea 備份成功：{run.location}（{run.size_bytes} bytes，"
            f"{run.details.get('repositories')} 個 repo）\n"
        )
        return 0
    sys.stdout.write(f"Gitea 備份失敗：{run.error}\n")
    return 1


def _gitea_drill(args: argparse.Namespace) -> int:
    now = datetime.now(UTC)
    try:
        directory = gitea.gitea_dir(Path(args.backup_dir))
        archive = directory / args.file if args.file else gitea.latest_gitea_backup(directory)
        if not archive.is_file():
            raise BackupError(f"找不到 Gitea 備份檔：{archive}")
        result = gitea.restore_gitea_backup(archive, Path(args.data_dir), Path(args.config_dir))
    except BackupError as exc:
        report = f"# Gitea 還原演練報告\n\n- 結果：**無法執行**\n- 原因：{exc}\n"
        code = drill.EXIT_ERROR
    else:
        report = gitea.render_gitea_report(result, now=now)
        code = drill.EXIT_OK if result.passed else drill.EXIT_MISMATCH
    sys.stdout.write(report)
    if args.report:
        Path(args.report).write_text(report, encoding="utf-8")
    return code


async def _registry_now() -> int:
    async with open_service() as service:
        run = await service.run_registry("manual")
    if run is None:
        sys.stdout.write("已有備份正在進行，這次略過\n")
        return 3
    if run.status == "succeeded":
        sys.stdout.write(
            f"registry 備份成功：{run.location}（{run.size_bytes} bytes，"
            f"引用的 image {run.details.get('references')} 個，"
            f"缺少 {run.details.get('missing')} 個）\n"
        )
        return 0
    sys.stdout.write(f"registry 備份失敗：{run.error}\n")
    return 1


def _registry_archive(args: argparse.Namespace) -> Path:
    directory = registry.registry_dir(Path(args.backup_dir))
    archive = directory / args.file if args.file else registry.latest_registry_backup(directory)
    if not archive.is_file():
        raise BackupError(f"找不到 registry 備份檔：{archive}")
    return archive


def _registry_restore(args: argparse.Namespace) -> int:
    try:
        archive = _registry_archive(args)
        seconds = registry.restore_registry_backup(archive, Path(args.data_dir))
    except BackupError as exc:
        sys.stdout.write(f"還原 registry 失敗：{exc}\n")
        return drill.EXIT_ERROR
    sys.stdout.write(f"已把 {archive.name} 解到 {args.data_dir}（{seconds:.1f} 秒）\n")
    return drill.EXIT_OK


def _registry_drill(args: argparse.Namespace) -> int:
    now = datetime.now(UTC)
    try:
        archive = _registry_archive(args)
        manifest = registry.load_registry_manifest(archive)
        seconds = (
            None
            if args.verify_only
            else registry.restore_registry_backup(archive, Path(args.data_dir))
        )
        problems = registry.verify_registry(args.url, manifest["references"])
    except BackupError as exc:
        report = f"# registry 還原演練報告\n\n- 結果：**無法執行**\n- 原因：{exc}\n"
        code = drill.EXIT_ERROR
    else:
        report, passed = registry.render_registry_report(
            archive, manifest, problems, restore_seconds=seconds, now=now
        )
        code = drill.EXIT_OK if passed else drill.EXIT_MISMATCH
    sys.stdout.write(report)
    if args.report:
        Path(args.report).write_text(report, encoding="utf-8")
    return code


def _add_registry_parsers(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    commands.add_parser("registry-prepare", help="建立 registry 備份目錄並設權限（#159）")
    commands.add_parser("registry", help="立即打包一次內部 registry（#159）")
    restore = commands.add_parser("registry-restore", help="把 registry 備份解到空目錄（#159）")
    registry_drill = commands.add_parser("registry-drill", help="registry 還原演練（#159）")
    for sub in (restore, registry_drill):
        sub.add_argument(
            "--backup-dir", default=os.environ.get("BACKUP_DIR", "/data/backups"), help="備份目錄"
        )
        sub.add_argument(
            "--file", help="指定備份檔名（`<BACKUP_DIR>/registry/` 裡；預設最新的一份）"
        )
        sub.add_argument(
            "--data-dir",
            default=os.environ.get("RESTORE_REGISTRY_DIR", "/restore/registry"),
            help="還原目標：空的 registry 儲存目錄",
        )
    registry_drill.add_argument(
        "--url",
        default=os.environ.get("RESTORE_REGISTRY_URL", "http://restore-registry:5000"),
        help="讀還原目標的 registry",
    )
    registry_drill.add_argument("--verify-only", action="store_true", help="不解開，只驗證")
    registry_drill.add_argument("--report", help="另外把報告寫到這個檔案")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jb_one_worker.backups")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="立即執行一次備份")
    drill.build_parser(commands.add_parser("drill", help="還原演練"))
    commands.add_parser("gitea-prepare", help="建立 Gitea 備份目錄並設權限（P7-h #60）")
    commands.add_parser("gitea", help="立即打包一次 Gitea（P7-h #60）")
    gitea_drill = commands.add_parser("gitea-drill", help="Gitea 還原演練（P7-h #60）")
    gitea_drill.add_argument(
        "--backup-dir", default=os.environ.get("BACKUP_DIR", "/data/backups"), help="備份目錄"
    )
    gitea_drill.add_argument(
        "--file", help="指定要還原的 Gitea 備份檔名（`<BACKUP_DIR>/gitea/` 裡；預設最新的一份）"
    )
    gitea_drill.add_argument(
        "--data-dir",
        default=os.environ.get("RESTORE_GITEA_DATA_DIR", "/restore/gitea-data"),
        help="還原目標：空的 Gitea 資料目錄",
    )
    gitea_drill.add_argument(
        "--config-dir",
        default=os.environ.get("RESTORE_GITEA_CONFIG_DIR", "/restore/gitea-config"),
        help="還原目標：空的 Gitea 設定目錄",
    )
    gitea_drill.add_argument("--report", help="另外把報告寫到這個檔案")
    _add_registry_parsers(commands)
    args = parser.parse_args(argv)
    if args.command == "run":
        configure_logging("INFO")
        return asyncio.run(_run_now())
    if args.command == "gitea-prepare":
        directory = gitea.prepare_gitea_dir(Path(os.environ.get("BACKUP_DIR", "/data/backups")))
        sys.stdout.write(f"Gitea 備份目錄：{directory}\n")
        return 0
    if args.command == "gitea":
        configure_logging("INFO")
        return asyncio.run(_gitea_now())
    if args.command == "gitea-drill":
        return _gitea_drill(args)
    if args.command == "registry-prepare":
        directory = registry.prepare_registry_dir(
            Path(os.environ.get("BACKUP_DIR", "/data/backups"))
        )
        sys.stdout.write(f"registry 備份目錄：{directory}\n")
        return 0
    if args.command == "registry":
        configure_logging("INFO")
        return asyncio.run(_registry_now())
    if args.command == "registry-restore":
        return _registry_restore(args)
    if args.command == "registry-drill":
        return _registry_drill(args)
    return drill.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
