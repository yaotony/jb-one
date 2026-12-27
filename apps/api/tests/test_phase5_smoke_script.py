"""`scripts/phase5-smoke.py`（P5-h #79）：CI 不跑真實環境的 smoke，但要確保腳本沒有跟平台脫鉤，
以及沒設旗標時不會碰 Docker、平台或任何服務。

這裡只跑「離線」模式（`--dry-run`：假 Sandbox、記憶體內的假平台），不需要 Docker、網路或資料庫。
真 Docker＋Trivy DB、真平台、worker 容器內的段落用環境旗標手動啟用
（見 README「Phase 5 手動驗證」）。另外用真實的 FastAPI 路由表核對：離線執行時腳本對（假）平台
發出的每個請求，都對得上真實的端點，所以端點改名或移除時這裡會失敗，
不會等到 owner 手動跑腳本才發現。
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from app.main import create_app
from tests.conftest import build_settings

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "phase5-smoke.py"
FLAGS = (
    "JB_ONE_PHASE5_SMOKE",
    "JB_ONE_PHASE5_DOCKER",
    "JB_ONE_PHASE5_PLATFORM",
    "JB_ONE_PHASE5_WORKER_EXEC",
    "SEED_ADMIN_EMAIL",
    "SEED_ADMIN_PASSWORD",
    "PHASE5_SMOKE_PROJECT_ID",
    "PHASE5_SMOKE_BASE_URL",
    "PHASE5_SMOKE_COMPOSE",
    "DOCKER_HOST",
)
FAST = ("--exception-seconds", "1")


def run_script(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if k not in FLAGS}
    clean.update(env)
    return subprocess.run(  # noqa: S603 - 固定的腳本路徑與測試給的參數
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=clean,
        timeout=180,
        check=False,
    )


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("phase5_smoke_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_script_does_nothing_without_the_master_flag() -> None:
    result = run_script()

    assert result.returncode == 2
    assert "JB_ONE_PHASE5_SMOKE=1" in result.stdout
    assert "▶" not in result.stdout  # 沒有進到任何情境


def test_real_flags_without_the_master_flag_still_do_nothing() -> None:
    result = run_script(JB_ONE_PHASE5_DOCKER="1", JB_ONE_PHASE5_PLATFORM="1")

    assert result.returncode == 2
    assert "JB_ONE_PHASE5_SMOKE=1" in result.stdout
    assert "▶" not in result.stdout


@pytest.mark.parametrize(
    ("args", "env", "missing"),
    [
        (
            ("--scenario", "qa"),
            {"JB_ONE_PHASE5_PLATFORM": "1"},
            "SEED_ADMIN_EMAIL",
        ),
        (
            ("--scenario", "release"),
            {
                "JB_ONE_PHASE5_PLATFORM": "1",
                "SEED_ADMIN_EMAIL": "admin@example.com",
                "SEED_ADMIN_PASSWORD": "x",
            },
            "--project-id",
        ),
        (
            ("--scenario", "release"),
            {"JB_ONE_PHASE5_WORKER_EXEC": "1"},
            "JB_ONE_PHASE5_PLATFORM=1",
        ),
        (
            ("--scenario", "scan-gate"),
            {"JB_ONE_PHASE5_DOCKER": "1", "DOCKER_HOST": "unix:///nonexistent/docker.sock"},
            "Docker",
        ),
        (("--scenario", "nope"), {}, "nope"),
    ],
)
def test_enabled_flag_without_its_settings_is_an_environment_error(
    args: tuple[str, ...], env: dict[str, str], missing: str
) -> None:
    result = run_script(*args, JB_ONE_PHASE5_SMOKE="1", **env)

    assert result.returncode == 2, result.stdout + result.stderr
    assert missing in result.stdout
    assert "▶" not in result.stdout
    assert "password" not in result.stdout.lower().replace("seed_admin_password", "")


@pytest.mark.parametrize("scenario", ["scan-gate", "qa", "release"])
def test_dry_run_runs_each_scenario_offline(scenario: str) -> None:
    result = run_script("--dry-run", "--scenario", scenario, *FAST)

    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert f"▶ {scenario}" in out
    assert "模擬" in out
    assert "✗" not in out
    assert f"  {scenario}." in out and "通過" in out


def test_dry_run_reports_the_expected_numbers() -> None:
    result = run_script("--dry-run", *FAST)

    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    # scan-gate：被擋 → 例外放行 → 到期再擋 → 資料庫過期
    for segment in ("scan", "blocked", "excepted", "expired", "db-stale"):
        assert f"scan-gate.{segment}" in out
    assert "SECURITY_DB_STALE" in out
    # qa：MVP 範例 DSL 的案例數（api 3、permission 6、workflow 11）
    assert "共 20 個案例" in out
    for line in ("api         共 3", "permission  共 6", "workflow    共 11"):
        assert line in out, out
    # release：兩次發布、自動回復、手動回復
    for segment in ("publish-a", "publish-b", "auto-rollback", "manual-rollback"):
        assert f"release.{segment}" in out
    assert "↷" not in out  # 模擬時 worker 內的步驟也走完，沒有略過


def test_dry_run_ignores_the_real_environment_flags() -> None:
    result = run_script(
        "--dry-run",
        "--scenario",
        "scan-gate",
        *FAST,
        JB_ONE_PHASE5_DOCKER="1",
        DOCKER_HOST="unix:///nonexistent/docker.sock",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "模擬（假 Sandbox）" in result.stdout


def test_master_flag_alone_is_the_offline_flow() -> None:
    result = run_script("--scenario", "qa", JB_ONE_PHASE5_SMOKE="1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "模擬（假平台）" in result.stdout


def test_release_without_worker_exec_skips_the_forced_failure_steps() -> None:
    """沒有 WORKER_EXEC 時，人為健康檢查失敗與手動回復略過、不算失敗（用假平台走這條分支）。"""
    module = load_script()
    cfg = module.build_config(module.parse_args(["--dry-run", "--scenario", "release"]), {})
    api, _fake = module.open_fake_api(cfg)
    report = module.Report()
    try:
        module.scenario_release(cfg, report, api, None)
    finally:
        api.client.close()

    assert not report.failed
    statuses = {name: status for name, status, _ in report.rows if name.startswith("release.a")}
    assert statuses == {"release.auto-rollback": "skip"}
    assert ("release.manual-rollback", "skip") in {(n, s) for n, s, _ in report.rows}


def _normalize(path: str) -> str:
    path = re.sub(r"\{[^}]*\}", "{}", path)
    return re.sub(
        r"(?<=/)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?=/|$)", "{}", path
    )


def test_every_request_the_script_makes_exists_in_the_real_api() -> None:
    module = load_script()
    code = module.main(["--dry-run", "--scenario", "qa,release", *FAST])
    fake = module.LAST_FAKE

    assert code == 0 and fake is not None and fake.calls
    app = create_app(build_settings())
    real = {
        (method.upper(), _normalize(path))
        for path, item in app.openapi()["paths"].items()
        for method in item
    }
    unknown = sorted({(m, _normalize(p)) for m, p in fake.calls} - real)
    assert not unknown, f"腳本呼叫了真實 API 沒有的端點：{unknown}"
    # 路徑要涵蓋 Phase 5 的兩個主要流程
    called = {_normalize(p) for _, p in fake.calls}
    for needed in (
        "/api/v1/applications/{}/qa/runs",
        "/api/v1/applications/{}/releases",
        "/api/v1/applications/{}/environments/production/rollback",
        "/api/v1/releases/{}",
    ):
        assert needed in called, needed


def test_ci_workflows_never_run_the_phase5_smoke_script() -> None:
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert workflows, "找不到 CI workflow"
    for workflow in workflows:
        text = workflow.read_text()
        assert "phase5-smoke" not in text, workflow.name
        assert "JB_ONE_PHASE5" not in text, workflow.name
