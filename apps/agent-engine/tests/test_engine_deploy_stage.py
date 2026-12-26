"""測試環境部署階段（P4-f #54）：合併閘門、合併順序、接續、等待憑證與自動退回的結果。

用記憶體版 runtime（`InMemoryCodeRuntime`＋這裡補上的合併／正式 image／版本／部署），假 Provider、
`FakeGitClient`、`FakeSandbox`。worker／資料庫整合（SSE、部署紀錄、container 參數）在
apps/api/tests/test_release_deploy.py。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from typing import Any

import pytest

from jb_one_agents.agents import AgentError, agent_for_stage
from jb_one_agents.agents.architect.contract import parse_service_contract
from jb_one_agents.agents.backend import run_backend_agent
from jb_one_agents.agents.code import (
    DEPLOYED,
    DeploymentResult,
    ReleaseImage,
    ReleaseVersion,
    run_build_stage,
    run_deployment_stage,
)
from jb_one_agents.agents.database import run_database_agent
from jb_one_agents.testing import (
    InMemoryCodeRuntime,
    code_turn,
    sample_api_code,
    sample_api_service,
    sample_contract,
    sample_migration,
)
from jb_one_agents.tools.code import feature_branch
from jb_one_codegen import MANIFEST_FILENAME
from jb_one_git import GitConflictError
from jb_one_git.testing import FakeGitClient
from jb_one_llm.testing import FakeProvider, make_test_gateway
from jb_one_sandbox.testing import FakeSandbox

API = "workhour_report"


@dataclass
class ReleaseBench(InMemoryCodeRuntime):
    """`ReleaseRuntime` 的記憶體版：合併直接呼叫 FakeGitClient（force），部署結果可腳本化。"""

    release: dict[str, Any] = field(default_factory=dict)
    merged: list[tuple[str, int]] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
    versions: list[dict[str, Any]] = field(default_factory=list)
    deploy_results: list[DeploymentResult] = field(default_factory=list)
    resumed: list[str] = field(default_factory=list)

    async def release_state(self) -> dict[str, Any]:
        state: dict[str, Any] = json.loads(json.dumps(self.release))
        return state

    async def save_release_state(self, state: dict[str, Any]) -> None:
        self.release = json.loads(json.dumps(state))

    async def merge_pull_request(self, service: str, pr_number: int, head_commit: str) -> str:
        pull = await self.git.merge_pr(self.repo, pr_number, force=True, head_commit_id=head_commit)
        self.merged.append((service, pr_number))
        return str(pull.merge_commit_sha)

    async def main_head(self) -> str:
        return str(await self.git.resolve_ref(self.repo, "main"))

    async def read_manifest(self, commit: str) -> dict[str, dict[str, Any]]:
        data = json.loads(await self.git.read_file(self.repo, MANIFEST_FILENAME, commit))
        return {entry["name"]: entry for entry in data["services"]}

    async def build_release(
        self, service: Any, *, commit: str, pr_number: int | None
    ) -> ReleaseImage:
        self.released.append(f"{service.name}@{commit}")
        digest = "sha256:" + "ab" * 32
        return ReleaseImage(
            service.name, f"registry.test/app/{service.name}@{digest}", digest, "b1"
        )

    async def create_release_version(
        self, *, services: dict[str, dict[str, Any]], commit: str, summary: str
    ) -> ReleaseVersion:
        self.versions.append({"services": services, "commit": commit, "summary": summary})
        return ReleaseVersion(id="00000000-0000-0000-0000-000000000002", version=2)

    async def deploy_release(self, app_version_id: str) -> DeploymentResult:
        return self.deploy_results.pop(0)

    async def resume_deployment(self, deployment_id: str, app_version_id: str) -> DeploymentResult:
        self.resumed.append(deployment_id)
        return self.deploy_results.pop(0)


async def bench() -> ReleaseBench:
    git = FakeGitClient()
    info = await git.create_repo("workhour_ab12cd")
    await git.protect_branch(info.full_name, "main", required_status_contexts=("jb-one/checks",))
    fake = FakeProvider([code_turn(sample_migration()), code_turn(sample_api_code())])
    rt = ReleaseBench(
        make_test_gateway(providers=[fake]),
        git=git,
        runner_factory=FakeSandbox().factory,
        contract=parse_service_contract(sample_contract(sample_api_service())),
        repo=info.full_name,
        app_code="workhour_ab12cd",
        budget_tokens=200_000,
    )
    # A05 → A06 → 建置與檢查：停在「建置通過、待合併」
    rt.stage, rt.agent_code = "database", "A05"
    await run_database_agent(rt)
    rt.stage, rt.agent_code = "backend", "A06"
    await run_backend_agent(rt)
    rt.stage, rt.agent_code = "build", "A11"
    await run_build_stage(rt)
    rt.stage, rt.agent_code = "deployment", "A11"
    return rt


def _ok(version: int = 2) -> DeploymentResult:
    return DeploymentResult("succeeded", "dep-1", version)


def test_deployment_stage_is_registered_as_platform_logic() -> None:
    definition = agent_for_stage("deployment")
    assert definition is not None
    assert (definition.code, definition.code_stage, definition.uses_model) == ("A11", True, False)
    assert definition.model_tools == ()


async def test_gate_passes_then_merges_builds_versions_and_deploys() -> None:
    rt = await bench()
    rt.deploy_results = [_ok()]
    result = await run_deployment_stage(rt)

    [pull] = rt.git.repo(rt.repo).pulls.values()
    assert rt.merged == [(API, pull.number)] and pull.merged
    main = rt.git.repo(rt.repo).branches["main"].head
    assert rt.released == [f"{API}@{main}"]
    [version] = rt.versions
    entry = version["services"][API]
    assert version["commit"] == main
    assert entry["image"].endswith("@sha256:" + "ab" * 32)
    assert (entry["port"], entry["health_path"], entry["required_secrets"]) == (
        8000,
        "/healthz",
        ["HR_API_KEY"],
    )
    assert f"PR #{pull.number}" in version["summary"]
    assert result.data["code_status"] == DEPLOYED and result.data["version"] == 2
    assert rt.release["deployment_id"] == "dep-1" and rt.release["merged"] == {API: main}


async def test_gate_blocks_merge_when_branch_has_unbuilt_commit() -> None:
    rt = await bench()
    branch = feature_branch(rt.task_ref, API)
    await rt.git.commit_files(rt.repo, branch, {f"{API}/extra.py": "x = 1\n"}, "人工 push")

    with pytest.raises(AgentError) as caught:
        await run_deployment_stage(rt)

    assert caught.value.code == "CODE_BUILD_NOT_PASSED"
    assert "還沒建置" in caught.value.message
    assert rt.merged == [] and rt.versions == [] and rt.git.merges == []
    assert not rt.git.repo(rt.repo).pulls[1].merged


async def test_push_between_gate_and_merge_is_not_merged() -> None:
    """閘門檢查之後、合併之前有人 push：只合併閘門確認過的 commit，所以 Gitea 拒絕合併。"""

    @dataclass
    class RacyBench(ReleaseBench):
        async def merge_pull_request(self, service: str, pr_number: int, head_commit: str) -> str:
            branch = feature_branch(self.task_ref, service)
            await self.git.commit_files(
                self.repo, branch, {f"{service}/late.py": "y\n"}, "晚到的 push"
            )
            return await super().merge_pull_request(service, pr_number, head_commit)

    base = await bench()
    rt = RacyBench(**{f.name: getattr(base, f.name) for f in fields(ReleaseBench)})
    with pytest.raises(GitConflictError):
        await run_deployment_stage(rt)
    assert rt.merged == [] and not rt.git.repo(rt.repo).pulls[1].merged


async def test_resume_skips_merge_and_version_and_continues_deployment() -> None:
    rt = await bench()
    rt.deploy_results = [
        DeploymentResult("waiting_secrets", "dep-1", 2, missing_secrets=("HR_API_KEY",))
    ]
    waiting = await run_deployment_stage(rt)
    assert waiting.waiting_user
    assert waiting.data["waiting_reason"] == "secrets"
    assert waiting.data["missing_secrets"] == ["HR_API_KEY"]
    assert waiting.data["deployment_id"] == "dep-1"

    # IT Admin 補齊憑證後重新排入：不重複合併、不重建版本，直接接續那一筆部署
    rt.deploy_results = [_ok()]
    done = await run_deployment_stage(rt)
    assert done.data["code_status"] == DEPLOYED
    assert rt.resumed == ["dep-1"]
    assert len(rt.merged) == 1 and len(rt.versions) == 1 and len(rt.released) == 1


async def test_rolled_back_and_failed_deployments_fail_with_readable_reason() -> None:
    rt = await bench()
    rt.deploy_results = [
        DeploymentResult(
            "rolled_back",
            "dep-1",
            2,
            message="workhour_report 健康檢查失敗：HTTP 500",
            rollback_version=1,
            rollback_status="succeeded",
        )
    ]
    with pytest.raises(AgentError) as caught:
        await run_deployment_stage(rt)
    assert caught.value.code == "DEPLOY_ROLLED_BACK"
    assert "v2" in caught.value.message and "已自動退回 v1" in caught.value.message
    assert "HTTP 500" in caught.value.message

    rt.deploy_results = [DeploymentResult("failed", "dep-2", 2, message="runtime 回傳錯誤")]
    with pytest.raises(AgentError) as again:
        await run_deployment_stage(rt)
    assert again.value.code == "DEPLOY_FAILED" and "runtime 回傳錯誤" in again.value.message
