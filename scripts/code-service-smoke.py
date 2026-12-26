"""程式碼服務 Docker Sandbox 的真實流程 smoke test（P4-c #51）。**CI 不跑**，owner 驗收時手動執行。

對「本機 compose 的 Gitea」與「主機 Docker」跑一次真的建置：用平台模板渲染一個服務、推到 Gitea
的臨時 repo、產生只限該 repo 的 Agent token，
再用 `DockerSandboxRunner`（與 sandbox-worker 同一份程式）
建 image、跑全部品質檢查、
回報 Gitea 狀態檢查，最後印出每項結果。

需要：
- 環境旗標 `JB_ONE_CODE_SERVICE_SMOKE=1`（沒設就直接結束，避免誤跑）
- `make sandbox-images` 建好的 base image（tag 與 SANDBOX_PYTHON_IMAGE／SANDBOX_NODE_IMAGE 一致）
- Gitea：`GITEA_URL`（主機上是 http://127.0.0.1:3001）與 `GITEA_ADMIN_TOKEN`
  （`make gitea-admin-token`）；
  只用來建臨時 repo 與 Agent token，建置本身只用 Agent token（與 sandbox-worker 相同）
- `--fake-git`：不連 Gitea，改用記憶體假 repo（只驗證 Docker 那一段）

    cd apps/api
    JB_ONE_CODE_SERVICE_SMOKE=1 GITEA_URL=http://127.0.0.1:3001 GITEA_ADMIN_TOKEN=... \\
        uv run --frozen python ../../scripts/code-service-smoke.py --kind api
    JB_ONE_CODE_SERVICE_SMOKE=1 uv run --frozen python ../../scripts/code-service-smoke.py \\
        --fake-git

結束代碼：0＝全部通過；1＝有檢查失敗；2＝環境不完整（沒設旗標、缺 Gitea 設定、Docker 不可用）。
臨時 repo（`smoke_<隨機>`）留在 Gitea 方便檢查，不需要時到 Gitea 網頁刪除。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import sys
import time
from typing import Any

from pydantic import SecretStr

from jb_one_codegen import render_repo
from jb_one_git import GitClient, GiteaClient, GiteaSettings, GitError, StatusState
from jb_one_git.testing import FakeGitClient
from jb_one_sandbox import (
    DockerSandboxRunner,
    SandboxError,
    ServiceSpec,
    load_sandbox_settings,
)

FLAG = "JB_ONE_CODE_SERVICE_SMOKE"
CONTEXT = "jb-one/checks"
CONTRACTS: dict[str, dict[str, Any]] = {
    "api": {"endpoints": [{"method": "GET", "path": "/items", "summary": "列出項目"}]},
    "page": {"routes": [{"path": "/", "title": "Smoke"}]},
}


def _print(message: str) -> None:
    print(message, flush=True)


async def _gitea_repo(kind: str, service: str) -> tuple[GitClient, GitClient, str, str]:
    """建臨時 repo＋分支保護＋Agent token，推一個服務到分支。

    回傳（管理 client, Agent client, repo, commit）。
    """
    url = os.environ.get("GITEA_URL", "").strip()
    token = os.environ.get("GITEA_ADMIN_TOKEN", "").strip()
    if not url or not token:
        _print("缺少 GITEA_URL 或 GITEA_ADMIN_TOKEN（或改用 --fake-git）")
        raise SystemExit(2)
    admin = GiteaClient(GiteaSettings(gitea_url=url, gitea_admin_token=SecretStr(token)))
    name = f"smoke_{secrets.token_hex(4)}"
    info = await admin.create_repo(name, description="code-service-smoke 臨時 repo")
    await admin.protect_branch(info.full_name, "main", required_status_contexts=(CONTEXT,))
    agent_token = await admin.create_repo_token(info.full_name)
    files: dict[str, str | None] = dict(render_repo([(kind, service, CONTRACTS[kind])]))
    commit = await admin.commit_files(info.full_name, "smoke/build", files, "smoke：新增服務")
    agent = GiteaClient(
        GiteaSettings(gitea_url=url, gitea_admin_token=SecretStr(agent_token.token))
    )
    _print(f"Gitea repo：{info.full_name}（分支 smoke/build，commit {commit.sha[:12]}）")
    return admin, agent, info.full_name, commit.sha


async def _fake_repo(kind: str, service: str) -> tuple[GitClient, GitClient, str, str]:
    fake = FakeGitClient()
    info = await fake.create_repo("smoke_fake")
    files: dict[str, str | None] = dict(render_repo([(kind, service, CONTRACTS[kind])]))
    commit = await fake.commit_files(info.full_name, "smoke/build", files, "smoke")
    _print(f"假 Gitea repo：{info.full_name}（commit {commit.sha[:12]}）")
    return fake, fake, info.full_name, commit.sha


async def main(args: argparse.Namespace) -> int:
    if os.environ.get(FLAG) != "1":
        _print(f"沒有設定 {FLAG}=1，不執行（這個腳本會真的建 Docker image 與容器）")
        return 2
    service = f"smoke_{args.kind}"
    settings = load_sandbox_settings()
    make_repo = _fake_repo if args.fake_git else _gitea_repo
    try:
        admin, agent, repo, commit = await make_repo(args.kind, service)
    except GitError as exc:
        _print(f"Gitea 失敗：{exc.message}")
        return 2
    lines: list[str] = []

    def log(line: str) -> None:
        lines.append(line)
        if args.verbose:
            _print(f"  │ {line}")

    runner = DockerSandboxRunner(agent, log, settings=settings)
    spec = ServiceSpec(name=service, kind=args.kind, build_id=f"smoke-{secrets.token_hex(4)}")
    started = time.monotonic()
    exit_code = 0
    try:
        await agent.set_status(repo, commit, "pending", context=CONTEXT, description="smoke 建置中")
        try:
            image = await runner.build(repo, commit, spec)
        except SandboxError as exc:
            _print(f"✗ 建置失敗（{exc.code}）：{exc.message}")
            for detail in exc.details[-20:]:
                _print(f"    {detail}")
            await agent.set_status(repo, commit, "failure", context=CONTEXT, description="建置失敗")
            return 1 if exc.code != "SANDBOX_UNAVAILABLE" else 2
        _print(f"✓ image：{image.reference}（{image.digest[:19]}）")
        try:
            results = await runner.run_checks(image, spec)
        finally:
            await runner.release(image)
        for result in results:
            mark = "✓" if result.status == "passed" else "✗"
            _print(f"{mark} {result.name:16} {result.summary}（{result.duration_ms} ms）")
            if result.status == "failed":
                exit_code = 1
                for detail in result.details[-15:]:
                    _print(f"    {detail}")
        state: StatusState = "success" if exit_code == 0 else "failure"
        await agent.set_status(repo, commit, state, context=CONTEXT, description=f"smoke：{state}")
        _print(f"Gitea 狀態檢查 {CONTEXT} = {state}")
    finally:
        await runner.aclose()
        await agent.aclose()
        if admin is not agent:
            await admin.aclose()
        _print(f"耗時 {time.monotonic() - started:.1f} 秒；日誌 {len(lines)} 行（--verbose 顯示）")
    return exit_code


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="程式碼服務 Docker Sandbox smoke test（CI 不跑）")
    parser.add_argument("--kind", choices=("api", "page"), default="api", help="服務種類")
    parser.add_argument("--fake-git", action="store_true", help="不連 Gitea，用記憶體假 repo")
    parser.add_argument("--verbose", action="store_true", help="即時印出建置日誌")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args(sys.argv[1:]))))
