"""Sandbox runner：假實作的腳本化結果、來源碼擷取，以及 Docker 實作中不需要 Docker 的部分
（檢查輸出解析、來源碼 tar、設定驗證）。Docker 的真實流程只在 scripts/code-service-smoke.py。"""

from __future__ import annotations

import io
import tarfile
from typing import Any
from unittest.mock import MagicMock

import pytest
from jb_one_codegen import render_repo
from pydantic import ValidationError

from jb_one_git.testing import FakeGitClient
from jb_one_sandbox import (
    BuiltImage,
    DockerSandboxRunner,
    SandboxBuildError,
    SandboxSettings,
    SandboxSourceError,
    SandboxUnavailableError,
    ServiceSpec,
    expected_checks,
    fetch_service_source,
    parse_check_output,
)
from jb_one_sandbox.docker_runner import needs_database, workspace_tar
from jb_one_sandbox.testing import FakeSandbox, Script

REPO_NAME = "demo_app"


async def seeded_repo(extra: dict[str, str | None] | None = None) -> tuple[FakeGitClient, str, str]:
    git = FakeGitClient()
    info = await git.create_repo(REPO_NAME)
    files: dict[str, str | None] = dict(
        render_repo(
            [
                (
                    "api",
                    "report_api",
                    {"endpoints": [{"method": "GET", "path": "/items", "summary": "列出項目"}]},
                )
            ]
        )
    )
    files.update(extra or {})
    commit = await git.commit_files(info.full_name, "feature/report", files, "add service")
    return git, info.full_name, commit.sha


async def test_fake_runner_passes_with_real_static_checks_and_scripted_tools() -> None:
    git, repo, sha = await seeded_repo()
    sandbox = FakeSandbox()
    logs: list[str] = []
    runner = sandbox.factory(git, logs.append)
    service = ServiceSpec("report_api", "api")

    image = await runner.build(repo, sha, service)
    results = await runner.run_checks(image, service)
    await runner.release(image)

    assert image.digest.startswith("sha256:")
    assert "Dockerfile" in image.files and "service/main.py" in image.files
    assert [r.name for r in results] == list(expected_checks("api"))
    assert all(r.status == "passed" for r in results)
    assert sandbox.calls == ["build:report_api", "run_checks:report_api", "release:report_api"]
    assert logs


async def test_fake_runner_scripts_by_service_then_attempt() -> None:
    git, repo, sha = await seeded_repo()
    sandbox = FakeSandbox(
        scripts={
            "report_api": Script(failed_checks={"pytest": "2 個測試失敗"}),
            ("report_api", 2): Script(),
            ("report_api", 3): Script(build_error="找不到套件 pandas"),
        }
    )
    runner = sandbox.factory(git, lambda _: None)

    first = ServiceSpec("report_api", "api", attempt=1)
    results = await runner.run_checks(await runner.build(repo, sha, first), first)
    assert {r.name: r.status for r in results}["pytest"] == "failed"

    second = ServiceSpec("report_api", "api", attempt=2)
    results = await runner.run_checks(await runner.build(repo, sha, second), second)
    assert all(r.status == "passed" for r in results)

    with pytest.raises(SandboxBuildError, match="pandas"):
        await runner.build(repo, sha, ServiceSpec("report_api", "api", attempt=3))


async def test_fake_runner_static_checks_see_repo_files() -> None:
    """Dockerfile 被改成沒有 USER → 共同檢查失敗（腳本沒寫也一樣）。"""
    git, repo, sha = await seeded_repo(
        {"report_api/Dockerfile": "FROM python:3.13-slim\nCMD ['python']\n"}
    )
    runner = FakeSandbox().factory(git, lambda _: None)
    service = ServiceSpec("report_api", "api")
    results = await runner.run_checks(await runner.build(repo, sha, service), service)
    assert {r.name: r.status for r in results}["dockerfile_user"] == "failed"


async def test_fetch_service_source_rejects_missing_directory_and_limits() -> None:
    git, repo, sha = await seeded_repo()
    with pytest.raises(SandboxSourceError, match="沒有服務目錄"):
        await fetch_service_source(git, repo, sha, "missing_api")
    with pytest.raises(SandboxSourceError, match="超過上限"):
        await fetch_service_source(git, repo, sha, "report_api", max_files=2)
    with pytest.raises(SandboxSourceError, match="MB 上限"):
        await fetch_service_source(git, repo, sha, "report_api", max_bytes=1024)


def test_parse_check_output_maps_markers_to_results() -> None:
    output = "\n".join(
        [
            "Resolved 12 packages",
            "::jb-one-begin::ruff",
            "All checks passed!",
            "::jb-one-check::ruff::0",
            "::jb-one-begin::mypy",
            "service/main.py:3: error: Incompatible types",
            "::jb-one-check::mypy::1",
        ]
    )
    ruff, mypy = parse_check_output(output, ("ruff", "mypy"))
    assert (ruff.status, mypy.status) == ("passed", "failed")
    assert mypy.details == ("service/main.py:3: error: Incompatible types",)


def test_parse_check_output_install_failure_and_timeout() -> None:
    failed = parse_check_output("error: no network\n::jb-one-install-failed::", ("eslint", "tsc"))
    assert [r.status for r in failed] == ["failed", "failed"]
    assert "離線快取" in failed[0].summary and failed[0].details == ("error: no network",)

    partial = parse_check_output("::jb-one-begin::pytest\nrunning...", ("pytest",), timed_out=True)
    assert partial[0].status == "failed" and "逾時" in partial[0].summary

    hinted = parse_check_output("::jb-one-begin::pytest\n::jb-one-check::pytest::90", ("pytest",))
    assert "migration" in hinted[0].summary


def test_workspace_tar_owned_by_sandbox_user() -> None:
    data = workspace_tar({"service/main.py": "print(1)\n", "Dockerfile": "FROM x\n"})
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        members = {m.name: m for m in archive.getmembers()}
    assert {"workspace", "workspace/service", "workspace/service/main.py"} <= members.keys()
    assert all(m.uid == 10001 and m.gid == 10001 for m in members.values())


def test_needs_database_only_for_api_with_migrations_or_synthetic_data() -> None:
    api = ServiceSpec("a", "api")
    assert not needs_database(api, {"migrations/versions/.gitkeep": ""})
    assert needs_database(api, {"migrations/versions/0001_init.py": ""})
    assert needs_database(api, {"tests/synthetic_data.py": ""})
    assert not needs_database(ServiceSpec("p", "page"), {"tests/synthetic_data.py": ""})


def test_sandbox_settings_require_pinned_images() -> None:
    assert SandboxSettings().sandbox_build_network == "none"
    for bad in ("python", "python:latest", "registry:5000/python"):
        with pytest.raises(ValidationError):
            SandboxSettings(sandbox_python_image=bad)


# ---- push（P4-f #54）：從串流取得 registry 的 digest ----

DIGEST = "sha256:" + "ab12" * 16


def _push_runner(chunks: list[dict[str, Any]]) -> tuple[DockerSandboxRunner, MagicMock]:
    client = MagicMock()
    client.api.push.return_value = iter(chunks)
    runner = DockerSandboxRunner(
        FakeGitClient(),
        lambda line: None,
        settings=SandboxSettings(),
        client_factory=lambda settings: client,
    )
    return runner, client


def _image() -> BuiltImage:
    return BuiltImage(
        reference="jb-one-sandbox/report_api:abc",
        digest="sha256:local",
        service=ServiceSpec("report_api", "api"),
        commit="0123456789abcdef",
    )


async def test_push_reads_digest_from_aux_of_the_classic_image_store() -> None:
    runner, client = _push_runner(
        [{"status": "Pushed"}, {"aux": {"Tag": "0123456789ab", "Digest": DIGEST, "Size": 856}}]
    )

    ref = await runner.push(_image(), "127.0.0.1:5001/jb-one-apps/demo/report_api")

    assert ref == f"127.0.0.1:5001/jb-one-apps/demo/report_api@{DIGEST}"
    client.images.remove.assert_called_once_with(
        "127.0.0.1:5001/jb-one-apps/demo/report_api:0123456789ab"
    )


async def test_push_reads_digest_from_the_status_line_of_the_containerd_image_store() -> None:
    # containerd image store（Docker Desktop 預設）的串流沒有 aux.Digest，只有最後一行 status
    runner, _ = _push_runner(
        [
            {"status": "Pushed", "id": "a41bd753a09b"},
            {"aux": {"manifestPushedInsteadOfIndex": True}},
            {"status": f"0123456789ab: digest: {DIGEST} size: 856"},
        ]
    )

    ref = await runner.push(_image(), "registry.local:5000/jb-one-apps/demo/report_api")

    assert ref.endswith(f"@{DIGEST}")


async def test_push_without_a_digest_or_with_an_error_is_unavailable() -> None:
    runner, _ = _push_runner([{"status": "Pushed"}])
    with pytest.raises(SandboxUnavailableError, match="digest"):
        await runner.push(_image(), "registry.local:5000/x/y")

    runner, _ = _push_runner([{"error": "denied: requested access to the resource is denied"}])
    with pytest.raises(SandboxUnavailableError, match="推送 image 失敗"):
        await runner.push(_image(), "registry.local:5000/x/y")
