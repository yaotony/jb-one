"""`scripts/code-service-smoke.py`（P4-h #58）：CI 不跑真實環境的 smoke，但要確保腳本沒有跟
agent-engine、Gitea client、Sandbox 的介面脫鉤，以及沒設旗標時不會碰 Docker、Gitea 或模型。

這裡只跑「離線」模式（記憶體假 Gitea、假 Sandbox、腳本化模型），不需要 Docker、網路或資料庫；
真 Gitea、真 Docker、真模型的段落用環境旗標手動啟用（見 docs/DEVELOPMENT.md）。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "code-service-smoke.py"
FLAGS = (
    "JB_ONE_CODE_SERVICE_SMOKE",
    "JB_ONE_SMOKE_GITEA",
    "JB_ONE_SMOKE_DOCKER",
    "JB_ONE_SMOKE_MODEL",
    "GITEA_URL",
    "GITEA_ADMIN_TOKEN",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
)


def run_script(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if k not in FLAGS}
    clean.update(env)
    return subprocess.run(  # noqa: S603 - 固定的腳本路徑與測試給的參數
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=clean,
        timeout=120,
        check=False,
    )


def test_script_does_nothing_without_the_master_flag() -> None:
    result = run_script()

    assert result.returncode == 2
    assert "JB_ONE_CODE_SERVICE_SMOKE=1" in result.stdout
    assert "▶" not in result.stdout  # 沒有進到任何段落


@pytest.mark.parametrize(
    ("flags", "missing"),
    [
        ({"JB_ONE_SMOKE_GITEA": "1"}, "GITEA_URL"),
        ({"JB_ONE_SMOKE_MODEL": "1"}, "ANTHROPIC_API_KEY"),
    ],
)
def test_enabled_flag_without_its_settings_is_an_environment_error(
    flags: dict[str, str], missing: str
) -> None:
    result = run_script(JB_ONE_CODE_SERVICE_SMOKE="1", **flags)

    assert result.returncode == 2
    assert missing in result.stdout
    assert "▶" not in result.stdout


@pytest.mark.parametrize("kind", ["api", "page"])
def test_offline_flow_runs_every_segment_it_can_and_skips_the_real_environments(kind: str) -> None:
    result = run_script("--kind", kind, JB_ONE_CODE_SERVICE_SMOKE="1")

    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "Gitea：假；Docker：略過／假；模型：腳本化" in out
    # 合約、程式碼（A05／A06／A07、PR、假 Sandbox 的建置與檢查）、合併都真的走完
    for segment in ("contract", "code", "merge"):
        assert f"  {segment:10} ✓ 通過" in out, out
    # 沒有旗標的真環境段落明確略過（SKIP），不算失敗
    assert "SKIP：沒有設 JB_ONE_SMOKE_GITEA=1" in out
    assert "SKIP：沒有設 JB_ONE_SMOKE_MODEL=1" in out
    for segment in ("release", "deploy", "upgrade", "rollback"):
        assert f"  {segment:10} ↷ 略過" in out, out
    assert "✗" not in out


def test_ci_workflows_never_run_the_real_environment_smoke_scripts() -> None:
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert workflows, "找不到 CI workflow"
    for workflow in workflows:
        text = workflow.read_text()
        assert "code-service-smoke" not in text, workflow.name
        assert "JB_ONE_CODE_SERVICE_SMOKE" not in text, workflow.name
        assert "ai-smoke" not in text, workflow.name
