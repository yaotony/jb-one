"""對渲染出的模板真的安裝並執行工具鏈（make test-templates）。

預設 skip（要連網安裝套件，每次 1～3 分鐘）；設 `RUN_TEMPLATE_TOOLCHAIN=1` 才跑。設了這個變數但
uv、pnpm 不存在時要失敗，不是 skip（CI 的 templates job 不能因為少了工具就默默通過）。

不涵蓋 `next build` 與 docker build（屬於 Sandbox 票 P4-d）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from jb_one_codegen import render_repo

pytestmark = [
    pytest.mark.toolchain,
    pytest.mark.skipif(
        os.environ.get("RUN_TEMPLATE_TOOLCHAIN") != "1",
        reason="工具鏈測試預設不跑（要連網）；用 make test-templates 或設 RUN_TEMPLATE_TOOLCHAIN=1",
    ),
]

COMMAND_TIMEOUT_SECONDS = 900

API_CONTRACT: dict[str, Any] = {
    "title": "報表 API",
    "purpose": "提供報表資料",
    "required_secrets": ["ERP_API_KEY"],
    "endpoints": [
        {"method": "GET", "path": "/items", "summary": "列出項目"},
        {"method": "GET", "path": "/items/{item_id}", "summary": "取得項目"},
        {"method": "POST", "path": "/items/{item_id}/approve", "summary": "核可"},
        {"method": "GET", "path": "/misc/{not_implemented}", "summary": "雜項"},
    ],
}
PAGE_CONTRACT: dict[str, Any] = {
    "title": "報表頁",
    "routes": [{"path": "/", "title": "報表首頁"}, {"path": "/reports/monthly", "title": "月報"}],
    "api_service": "report_api",
}


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("rendered-repo")
    files = render_repo(
        [("api", "report_api", API_CONTRACT), ("page", "report_page", PAGE_CONTRACT)]
    )
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


def _require(tool: str) -> str:
    path = shutil.which(tool)
    assert path is not None, (
        f"RUN_TEMPLATE_TOOLCHAIN=1 但找不到 {tool}，請先安裝（見 docs/DEVELOPMENT.md）"
    )
    return path


def _run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> None:
    result = subprocess.run(  # noqa: S603 - 指令全部是這個檔案寫死的
        command,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=COMMAND_TIMEOUT_SECONDS,
        check=False,
    )
    assert result.returncode == 0, (
        f"{' '.join(command)} 失敗（exit {result.returncode}）\n"
        f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    )


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    # 平台自己的 venv 不能影響模板的環境
    for name in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "PYTHONPATH"):
        env.pop(name, None)
    return env


def test_api_template_passes_ruff_mypy_and_pytest(repo: Path) -> None:
    uv = _require("uv")
    service = repo / "report_api"
    env = _clean_env()

    _run([uv, "sync"], service, env)
    _run([uv, "run", "ruff", "check", "."], service, env)
    _run([uv, "run", "ruff", "format", "--check", "."], service, env)
    _run([uv, "run", "mypy", "."], service, env)
    _run([uv, "run", "pytest", "-q"], service, env)


def test_page_template_passes_eslint_tsc_and_vitest(repo: Path) -> None:
    pnpm = _require("pnpm")
    service = repo / "report_page"
    env = _clean_env()

    _run([pnpm, "install", "--ignore-workspace"], service, env)
    _run([pnpm, "run", "lint"], service, env)
    _run([pnpm, "run", "typecheck"], service, env)
    _run([pnpm, "run", "test"], service, env)
