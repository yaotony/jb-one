"""一個服務從「寫程式」到「建置通過」的流程（A06 後端、A07 前端共用，#53）。

    prepare（feature branch＋模板骨架）
      → implement（工具迴圈；PR 意見時改成 revise；上次失敗後重新執行時直接用上次的結果進修正）
      → open_pr（描述含合約摘要，推 pr.opened）
      → checks（sandbox.run_checks：#51 的建置與品質檢查，trigger=agent、帶 task_id）
      → 失敗：fix（失敗項目＋重點錯誤，**經 Gateway 遮罩**後交回同一個 Agent）→ checks …

自動修正的終止條件：
- 全部檢查通過 → 回傳 passed；
- 已修正 N 輪仍失敗（N＝該 Agent 的 `agents.max_retries`，預設 3）→ 對話寫「需要人處理」與最後錯誤，
  丟 `AgentError("CODE_CHECKS_FAILED")`（任務 failed、PR 保留不合併）；
- 平台本身的問題（Sandbox 不可用、佇列、repo 未就緒、建置總時限）不交給 Agent 修，直接失敗；
- Token 預算、取消、建置總時限由 runtime 檢查（模型呼叫前、觸發建置前、等待建置時）。

已經通過、分支沒有新 commit、也沒有新的 PR 意見的服務直接略過
（重新執行與 PR 意見只重跑需要的服務）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jb_one_agents.agents.architect.contract.schema import ContractService
from jb_one_agents.agents.base import AgentError
from jb_one_agents.agents.code.loop import run_tool_loop
from jb_one_agents.agents.code.ports import BuildOutcome, CodeContext, CodeRuntime, ServiceState
from jb_one_agents.agents.code.prompt import (
    fix_instruction,
    implement_instruction,
    revision_instruction,
)
from jb_one_agents.agents.code.workspace import branch_head, pr_body, pr_title, prepare_branch
from jb_one_agents.tools.code import CodeTools, ToolScope, feature_branch
from jb_one_git import GitClient

_INSTRUCTION_PREVIEW = 800


@dataclass(frozen=True)
class AgentProfile:
    """A06／A07 的差異：system prompt、工具、要處理的服務種類、工具迴圈的步驟名稱。"""

    code: str
    name: str
    kind: str
    system_prompt: str
    tools: tuple[str, ...]


@dataclass(frozen=True)
class ServiceReport:
    service: str
    status: str  # passed／skipped（已通過、沒有變更）
    pr_number: int | None
    pr_url: str | None
    build_id: str | None
    attempt: int | None
    fix_rounds: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "service": self.service,
            "status": self.status,
            "pr_number": self.pr_number,
            "pr_url": self.pr_url,
            "build_id": self.build_id,
            "attempt": self.attempt,
            "fix_rounds": self.fix_rounds,
        }


def scope_for(profile: AgentProfile, context: CodeContext, service: ContractService) -> ToolScope:
    return ToolScope(
        repo=context.repo,
        branch=feature_branch(context.task_ref, service.name),
        service=service.name,
        kind=service.kind,
        write_prefixes=(f"{service.name}/",),
        allowed=profile.tools,
    )


async def masked(rt: CodeRuntime, text: str) -> tuple[str, dict[str, int]]:
    result = rt.mask(text)
    return result.text, dict(result.hits)


def _last_error_lines(outcome: BuildOutcome) -> list[str]:
    lines: list[str] = []
    if outcome.error_message:
        lines.append(outcome.error_message)
    for check in outcome.failed_checks:
        lines.append(f"{check.name}：{check.summary}")
        lines += [f"  {line}" for line in check.details[:5]]
    return lines[:20]


async def _needs_human(
    rt: CodeRuntime,
    profile: AgentProfile,
    service: ContractService,
    state: ServiceState,
    outcome: BuildOutcome,
    rounds: int,
) -> None:
    error, _ = await masked(rt, "\n".join(_last_error_lines(outcome)))
    pr = f"PR #{state.pr_number}" if state.pr_number else "PR"
    link = f"：{state.pr_url}" if state.pr_url else ""
    await rt.post_message(
        "\n".join(
            [
                f"`{service.name}` 的建置與品質檢查在自動修正 {rounds} 輪後仍未通過，"
                "**需要人處理**。",
                "",
                f"- {pr}（保留、不會合併）{link}",
                f"- 最後一次建置：第 {outcome.attempt} 次（commit {outcome.commit[:12]}）",
                f"- 失敗項目：{'、'.join(c.name for c in outcome.failed_checks) or '建置'}",
                "",
                "最後錯誤：",
                "```",
                error or "（沒有錯誤訊息）",
                "```",
                "",
                "可以到 Gitea 直接修改這個 feature branch，或在平台的程式碼服務頁對這個 PR 留意見，"
                f"讓 {profile.name}再修一輪。",
            ]
        )
    )


async def _fix_round(
    rt: CodeRuntime,
    tools: CodeTools,
    profile: AgentProfile,
    outcome: BuildOutcome,
    round_no: int,
    max_rounds: int,
) -> None:
    instruction, hits = await masked(rt, fix_instruction(outcome, round_no, max_rounds))
    await rt.log(
        "fix",
        service=outcome.service,
        round=round_no,
        max_rounds=max_rounds,
        attempt=outcome.attempt,
        build_id=outcome.build_id,
        failed_checks=[c.name for c in outcome.failed_checks],
        masked_hits=hits,
        instruction=instruction[:_INSTRUCTION_PREVIEW],
    )
    await run_tool_loop(
        rt, tools, system=profile.system_prompt, instruction=instruction, step="fix"
    )


async def deliver_service(
    rt: CodeRuntime,
    git: GitClient,
    context: CodeContext,
    profile: AgentProfile,
    service: ContractService,
) -> ServiceReport:
    tools = CodeTools(rt, git, scope_for(profile, context, service), context)
    branch = tools.scope.branch
    state = context.state(service.name)
    revisions = await rt.pending_revisions(service.name)
    latest = await rt.latest_build(service.name)
    head = await branch_head(git, context.repo, branch)
    if (
        not revisions
        and latest is not None
        and latest.passed
        and head is not None
        and latest.commit == head
        and state.pr_number is not None
    ):
        await rt.log("step", step="checks", status="skipped", service=service.name, reason="passed")
        return ServiceReport(
            service.name,
            "skipped",
            state.pr_number,
            state.pr_url,
            latest.build_id,
            latest.attempt,
            0,
        )

    await prepare_branch(tools, git, context, service)
    outcome: BuildOutcome | None = None
    if revisions:
        instruction, hits = await masked(rt, revision_instruction(service, revisions))
        await rt.log("revision", service=service.name, revisions=len(revisions), masked_hits=hits)
        await run_tool_loop(
            rt, tools, system=profile.system_prompt, instruction=instruction, step="revise"
        )
        await rt.complete_revisions(service.name, [r.id for r in revisions])
    elif (
        latest is not None
        and not latest.passed
        and not latest.platform_error
        and head is not None
        and latest.commit == head
        and state.pr_number is not None
    ):
        # 上次修正輪數用完而失敗、重新執行：不重寫，直接從上次的檢查結果開始新一輪修正
        await rt.log(
            "step", step="implement", status="skipped", service=service.name, reason="retry"
        )
        outcome = latest
    elif state.pr_number is not None and head is not None:
        # PR 已開：上次是平台問題、中途停掉，或有人另外 push 了新 commit → 不重寫，直接重跑檢查
        await rt.log(
            "step", step="implement", status="skipped", service=service.name, reason="recheck"
        )
    else:
        # 新服務讀 feature branch（模板）；既有服務的分支可能還沒開，read_tree 會退回 main
        paths = await tools.read_tree()
        goal = "依合約實作這個服務" if service.change == "new" else "依合約修改這個既有服務"
        await run_tool_loop(
            rt,
            tools,
            system=profile.system_prompt,
            instruction=implement_instruction(service, context, paths, goal=goal),
            step="implement",
        )

    if state.pr_number is None:
        pull = await tools.open_pr(pr_title(service), pr_body(service, context))
        state = ServiceState(branch=branch, pr_number=pull.number, pr_url=pull.html_url or None)
        await rt.pull_request_opened(service.name, state)
    if outcome is None:
        outcome = await tools.run_checks(state.pr_number)

    max_rounds = max(rt.max_retries, 0)
    rounds = 0
    while not outcome.passed:
        if outcome.platform_error:
            raise AgentError(
                "CODE_BUILD_PLATFORM_ERROR",
                f"{service.name} 的建置因平台問題沒有完成"
                f"（{outcome.error_message or outcome.error_code}），"
                "PR 保留；請稍後重新執行，持續發生請聯絡資訊中心",
            )
        if rounds >= max_rounds:
            await _needs_human(rt, profile, service, state, outcome, rounds)
            raise AgentError(
                "CODE_CHECKS_FAILED",
                f"{service.name} 自動修正 {rounds} 輪後品質檢查仍未通過，需要人處理"
                f"（PR #{state.pr_number} 保留、不會合併）",
            )
        rounds += 1
        await _fix_round(rt, tools, profile, outcome, rounds, max_rounds)
        outcome = await tools.run_checks(state.pr_number)
    return ServiceReport(
        service.name,
        "passed",
        state.pr_number,
        state.pr_url,
        outcome.build_id,
        outcome.attempt,
        rounds,
    )
