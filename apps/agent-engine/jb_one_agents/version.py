"""agent-engine 版本：執行當下的 git commit（ADR-0005：追溯當時用了哪一版 prompt）。

- image build 時以 `--build-arg ENGINE_VERSION=$(git rev-parse HEAD)` 寫入環境變數 `ENGINE_VERSION`
- 沒有環境變數時（本機開發、測試）改跑 `git rev-parse HEAD`
- 兩者都拿不到時回傳 `unknown`
"""

from __future__ import annotations

import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

ENV_NAME = "ENGINE_VERSION"
UNKNOWN = "unknown"


def _git_commit() -> str | None:
    git = shutil.which("git")
    if git is None:
        return None
    try:
        result = subprocess.run(  # noqa: S603 - 固定參數，不含外部輸入
            [git, "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = result.stdout.strip()
    return commit if result.returncode == 0 and commit else None


@lru_cache(maxsize=1)
def engine_version() -> str:
    value = os.environ.get(ENV_NAME, "").strip()
    if value:
        return value
    return _git_commit() or UNKNOWN
