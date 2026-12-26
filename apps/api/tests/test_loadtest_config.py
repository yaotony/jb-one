"""壓力測試與資安複檢的靜態檢查與報告產生器單元測試（#50）：不啟動容器、不需要 k6。"""

# ruff: noqa: S603, S607 - 測試只執行 repo 內的固定腳本與 bash -n
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from app.core.config import ConfigurationError, Settings, load_settings
from app.core.database import create_engine
from tests.conftest import REPO_ROOT

LOADTEST = REPO_ROOT / "scripts" / "loadtest"


def _load_report() -> ModuleType:
    spec = importlib.util.spec_from_file_location("loadtest_report", LOADTEST / "report.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


report = _load_report()


def _yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# ---- compose：假 Provider 只在壓測疊加檔開啟，正式組合固定關閉 ----


def test_fake_provider_defaults_off_in_base_and_forced_off_in_prod() -> None:
    base = _yaml(REPO_ROOT / "docker-compose.yml")["services"]["api"]["environment"]
    assert base["AI_FAKE_PROVIDER"] == "${AI_FAKE_PROVIDER:-false}"
    prod = _yaml(REPO_ROOT / "docker-compose.prod.yml")["services"]
    for name in ("api", "worker"):
        assert prod[name]["environment"]["AI_FAKE_PROVIDER"] == "false", name


def test_loadtest_overlay_enables_fake_provider_without_reload() -> None:
    overlay = _yaml(LOADTEST / "docker-compose.loadtest.yml")["services"]
    for name in ("api", "worker"):
        assert overlay[name]["environment"]["AI_FAKE_PROVIDER"] == "true", name
    api_command = overlay["api"]["command"]
    assert "--reload" not in api_command
    assert "--workers" in api_command
    assert "watchfiles" not in overlay["worker"]["command"]


def test_loadtest_overlay_is_only_used_by_makefile() -> None:
    assert "scripts/loadtest/docker-compose.loadtest.yml" in (REPO_ROOT / "Makefile").read_text(
        encoding="utf-8"
    )
    for name in ("docker-compose.yml", "docker-compose.prod.yml", "docker-compose.override.yml"):
        assert "docker-compose.loadtest.yml" not in (REPO_ROOT / name).read_text(encoding="utf-8")


def test_workflow_is_manual_only() -> None:
    workflow = _yaml(REPO_ROOT / ".github" / "workflows" / "loadtest.yml")
    # PyYAML 把 `on` 解析成 True
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"workflow_dispatch"}
    ci = _yaml(REPO_ROOT / ".github" / "workflows" / "ci.yml")
    ci_triggers = ci.get("on", ci.get(True))
    assert "workflow_dispatch" not in ci_triggers


# ---- 資料庫連線池設定 ----


def test_database_pool_defaults_match_sqlalchemy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    monkeypatch.delenv("DATABASE_POOL_SIZE", raising=False)
    monkeypatch.delenv("DATABASE_MAX_OVERFLOW", raising=False)
    settings = load_settings()
    assert (settings.database_pool_size, settings.database_max_overflow) == (5, 10)


def test_database_pool_is_configurable_and_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    monkeypatch.setenv("DATABASE_POOL_SIZE", "20")
    monkeypatch.setenv("DATABASE_MAX_OVERFLOW", "20")
    settings: Settings = load_settings()
    assert (settings.database_pool_size, settings.database_max_overflow) == (20, 20)
    monkeypatch.setenv("DATABASE_POOL_SIZE", "0")
    with pytest.raises(ConfigurationError, match="DATABASE_POOL_SIZE"):
        load_settings()


async def test_create_engine_applies_pool_size() -> None:
    engine = create_engine("postgresql+asyncpg://u:p@127.0.0.1:1/db", pool_size=7, max_overflow=3)
    try:
        pool = engine.pool
        assert pool.size() == 7  # type: ignore[attr-defined]
        assert pool._max_overflow == 3  # type: ignore[attr-defined]
    finally:
        await engine.dispose()


# ---- 腳本語法 ----


@pytest.mark.skipif(shutil.which("bash") is None, reason="需要 bash")
@pytest.mark.parametrize("script", ["scripts/security-recheck.sh", "scripts/loadtest/run.sh"])
def test_shell_scripts_parse_and_are_executable(script: str) -> None:
    path = REPO_ROOT / script
    assert os.access(path, os.X_OK)
    result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="需要 bash")
def test_security_recheck_reports_failures_with_exit_code(tmp_path: Path) -> None:
    """Nginx 設定沒擋 /metrics → 該項失敗、結束碼 1；擋住就通過。"""
    script = REPO_ROOT / "scripts" / "security-recheck.sh"
    skips = [
        arg
        for name in ("permission-matrix", "gitleaks", "pip-audit", "pnpm-audit", "compose", "live")
        for arg in ("--skip", name)
    ]
    bad = tmp_path / "bad.conf"
    bad.write_text("server { location / { proxy_pass http://api:8000; } }\n", encoding="utf-8")
    good = tmp_path / "good.conf"
    good.write_text(
        "server {\n location = /metrics { return 404; }\n location = /health { deny all; }\n"
        " location / { proxy_pass http://api:8000; }\n}\n",
        encoding="utf-8",
    )
    failed = subprocess.run(
        [str(script), *skips, "--nginx-conf", str(bad)], capture_output=True, text=True, check=False
    )
    assert failed.returncode == 1
    assert "[失敗] Nginx 暴露面" in failed.stdout
    passed = subprocess.run(
        [str(script), *skips, "--nginx-conf", str(good)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert passed.returncode == 0, passed.stdout
    assert "[通過] Nginx 暴露面" in passed.stdout
    strict = subprocess.run(
        [str(script), *skips, "--strict", "--nginx-conf", str(good)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert strict.returncode == 1  # 其餘項目被略過，strict 視為失敗


# ---- report.py ----


def _trend(p50: float, p95: float, p99: float) -> dict[str, Any]:
    return {"values": {"p(50)": p50, "p(95)": p95, "p(99)": p99, "med": p50}}


def _summary(*, vus: int = 100, dashboard_p95: float = 200.0, ai_ok: float = 1.0) -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "http_reqs": {"values": {"count": 1000}},
        "iterations": {"values": {"count": 400}},
        "page_load{page:dashboard}": _trend(30, 800, 1200),
        "ai_task_ok": {"values": {"rate": ai_ok, "passes": 20 if ai_ok == 1 else 19, "fails": 0}},
        "ai_task_complete": _trend(5000, 8000, 9000),
        "sse_hold_ok": {"values": {"rate": 1, "passes": 30, "fails": 0}},
        "sse_hold_seconds": {"values": {"avg": 30.0, "min": 30.0}},
    }
    for op in report.API_OPS:
        p95 = dashboard_p95 if op == "dashboard_summary" else 100.0
        metrics[f"http_req_duration{{op:{op}}}"] = _trend(20, p95, p95 * 2)
        metrics[f"http_req_failed{{op:{op}}}"] = {"values": {"rate": 0.0}}
        metrics[f"http_reqs{{op:{op}}}"] = {"values": {"count": 100}}
    meta = {"vus": vus, "duration": "2m", "aiTasks": 10, "aiRounds": 2, "runId": "t"}
    return {"meta": meta, "metrics": metrics}


def test_report_passes_when_all_targets_met() -> None:
    markdown, passed = report.build_report(_summary())
    assert passed
    assert "整體結果：**通過**" in markdown
    assert "| 同時使用者 | ≥ 100 | 100（另有 10 個 AI 任務 VU） | 通過 |" in markdown
    assert "| Dashboard 摘要 | 100 | 0.00% | 20 ms | 200 ms | 400 ms |" in markdown


def test_report_fails_when_api_p95_over_target() -> None:
    markdown, passed = report.build_report(_summary(dashboard_p95=650.0))
    assert not passed
    assert "整體結果：**不通過**" in markdown
    assert "最慢：Dashboard 摘要 650 ms" in markdown
    assert "最慢：Dashboard 摘要 650 ms | 不通過 |" in markdown


def test_report_marks_scaled_down_run_as_not_meeting_user_target() -> None:
    markdown, passed = report.build_report(_summary(vus=20))
    assert not passed
    assert "| 同時使用者 | ≥ 100 | 20（另有 10 個 AI 任務 VU） | 不通過 |" in markdown
    assert "縮小規模" in markdown


def test_report_fails_when_ai_task_not_completed() -> None:
    _, passed = report.build_report(_summary(ai_ok=0.95))
    assert not passed


def test_report_aggregates_docker_stats() -> None:
    lines = [
        json.dumps(
            {
                "Project": "jb-one-loadtest",
                "Name": "jb-one-loadtest-api-1",
                "CPUPerc": "50.0%",
                "MemUsage": "200MiB / 7.7GiB",
            }
        ),
        json.dumps(
            {
                "Project": "jb-one-loadtest",
                "Name": "jb-one-loadtest-api-1",
                "CPUPerc": "150.0%",
                "MemUsage": "1GiB / 7.7GiB",
            }
        ),
        "not json",
    ]
    stats = report.aggregate_stats(lines)
    assert set(stats) == {"api"}
    assert stats["api"]["cpu_avg"] == 100.0
    assert stats["api"]["cpu_max"] == 150.0
    assert stats["api"]["mem_max"] == 1024.0
    markdown, _ = report.build_report(_summary(), lines)
    assert "| api | 2 | 100.0% | 150.0% |" in markdown


def test_report_cli_exit_codes(tmp_path: Path) -> None:
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps(_summary()), encoding="utf-8")
    out = tmp_path / "report.md"
    assert report.main(["--summary", str(summary), "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8").startswith("# 壓力測試報告")
    summary.write_text(json.dumps(_summary(vus=5)), encoding="utf-8")
    assert report.main(["--summary", str(summary)]) == 1
    assert report.main(["--summary", str(tmp_path / "missing.json")]) == 2
