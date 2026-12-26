"""建置與檢查階段（任務樹的 `build`，代碼 A11；#53）。

A06／A07 已經在自己的階段裡把每個服務建置到通過（含自動修正迴圈）；這個階段是**平台邏輯、不呼叫
模型**：確認合約的每個服務都有開啟中的 PR，而且最近一次建置 passed、建置的 commit 就是 feature
branch 目前的 head（中間沒有人另外 push）。全部符合 → `code_status="awaiting_merge"`
（「建置通過、待合併」）；合併、產生 `app_versions` 與部署由 P4-f（#54）接手。

有服務不符合時丟 `AgentError("CODE_BUILD_NOT_PASSED")`（例如有人在 Gitea 直接 push 了新 commit）：
重新執行會讓 A06／A07 對新的 head 重跑檢查。
"""

from __future__ import annotations

from typing import Any

from jb_one_agents.agents.base import AgentError, AgentResult
from jb_one_agents.agents.code.ports import CodeRuntime
from jb_one_agents.agents.code.workspace import branch_head
from jb_one_agents.tools.code import feature_branch

AWAITING_MERGE = "awaiting_merge"
STEP_LABELS: tuple[tuple[str, str], ...] = (("verify", "確認每個服務的建置結果"),)


async def run_build_stage(runtime: CodeRuntime) -> AgentResult:
    await runtime.log("step", step="verify", status="started")
    context = await runtime.load_code_context()
    git = await runtime.git_client()
    pull_requests: list[dict[str, Any]] = []
    problems: list[str] = []
    for service in context.contract.services:
        state = context.state(service.name)
        latest = await runtime.latest_build(service.name)
        await runtime.log(
            "tool",
            tool="sandbox.read_result",
            status="ok",
            service=service.name,
            build_id=None if latest is None else latest.build_id,
            result=None if latest is None else latest.status,
        )
        head = await branch_head(git, context.repo, feature_branch(context.task_ref, service.name))
        if state.pr_number is None or latest is None or not latest.passed:
            problems.append(f"{service.name}：沒有通過的建置")
        elif head != latest.commit:
            problems.append(f"{service.name}：分支有新的 commit 還沒建置（{(head or '')[:12]}）")
        else:
            pull_requests.append(
                {
                    "service": service.name,
                    "kind": service.kind,
                    "pr_number": state.pr_number,
                    "pr_url": state.pr_url,
                    "branch": state.branch,
                    "build_id": latest.build_id,
                    "attempt": latest.attempt,
                    "commit": latest.commit,
                }
            )
    if problems:
        await runtime.log("step", step="verify", status="failed", problems=problems)
        raise AgentError(
            "CODE_BUILD_NOT_PASSED",
            "有服務的建置還沒通過：" + "；".join(problems) + "。請重新執行",
        )
    await runtime.log("step", step="verify", status="completed", services=len(pull_requests))
    return AgentResult(
        summary=f"{len(pull_requests)} 個服務建置通過，等待合併",
        data={"code_status": AWAITING_MERGE, "pull_requests": pull_requests},
    )
