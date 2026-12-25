"""維運指令：`python -m jb_one_worker.backups <run|drill>`。

- `run`：立即同步執行一次備份（不經 Celery；寫 `backup_runs`，trigger=manual，requested_by 為空）。
  用在 CI 的還原演練 job、或 ops-worker 沒在跑時人工補一次。結束碼 0 成功、1 失敗、3 已有備份在跑。
- `drill`：還原演練，見 `drill.py`。
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from app.core.logging import configure_logging
from jb_one_worker.backups import drill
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m jb_one_worker.backups")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="立即執行一次備份")
    drill.build_parser(commands.add_parser("drill", help="還原演練"))
    args = parser.parse_args(argv)
    if args.command == "run":
        configure_logging("INFO")
        return asyncio.run(_run_now())
    return drill.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
