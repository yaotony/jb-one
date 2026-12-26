"""A06／A07 的 LangGraph 子圖骨架（#53）：兩者流程相同，差在 `AgentProfile`。

    START → context（讀已確認的合約、應用 repo、服務進度；只挑這個 Agent 負責的服務種類）
          → service（一次處理一個服務：`pipeline.deliver_service`，含自動修正迴圈）
            ↺ 還有下一個服務就回到 service
          → summary（對話回報每個服務的 PR 與建置結果）→ END

合約裡沒有這個種類的服務時：回 `AgentResult(summary="沒有…服務")`，階段直接 succeeded。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from jb_one_agents.agents.architect.contract.schema import ContractService
from jb_one_agents.agents.base import AgentResult
from jb_one_agents.agents.code.pipeline import AgentProfile, ServiceReport, deliver_service
from jb_one_agents.agents.code.ports import CodeContext, CodeRuntime, require_agent_enabled

STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("context", "讀取服務合約與應用 repo"),
    ("implement", "撰寫程式碼"),
    ("checks", "建置與品質檢查"),
    ("fix", "自動修正"),
    ("summary", "回報結果"),
)


@dataclass(frozen=True)
class ServiceGraphContext:
    runtime: CodeRuntime
    profile: AgentProfile


class ServiceGraphState(TypedDict, total=False):
    context: CodeContext
    services: list[ContractService]
    index: int
    reports: list[ServiceReport]


async def load(
    state: ServiceGraphState, runtime: Runtime[ServiceGraphContext]
) -> ServiceGraphState:
    rt, profile = runtime.context.runtime, runtime.context.profile
    await rt.log("step", step="context", status="started")
    context = await rt.load_code_context()
    services = [s for s in context.contract.services if s.kind == profile.kind]
    require_agent_enabled(rt, profile.name, [s.name for s in services])
    await rt.log(
        "step",
        step="context",
        status="completed",
        contract_version=context.contract_version,
        services=[s.name for s in services],
    )
    return {"context": context, "services": services, "index": 0, "reports": []}


async def deliver(
    state: ServiceGraphState, runtime: Runtime[ServiceGraphContext]
) -> ServiceGraphState:
    rt, profile = runtime.context.runtime, runtime.context.profile
    service = state["services"][state["index"]]
    git = await rt.git_client()
    report = await deliver_service(rt, git, state["context"], profile, service)
    return {"index": state["index"] + 1, "reports": [*state["reports"], report]}


def _next(state: ServiceGraphState) -> str:
    return "service" if state["index"] < len(state["services"]) else "summary"


async def summarize(
    state: ServiceGraphState, runtime: Runtime[ServiceGraphContext]
) -> ServiceGraphState:
    rt, profile = runtime.context.runtime, runtime.context.profile
    reports = state["reports"]
    if reports:
        lines = [f"{profile.name}完成，{len(reports)} 個服務的建置與品質檢查全部通過："]
        for r in reports:
            note = "（沒有變更，沿用上次通過的建置）" if r.status == "skipped" else ""
            fixes = f"，自動修正 {r.fix_rounds} 輪" if r.fix_rounds else ""
            link = f" {r.pr_url}" if r.pr_url else ""
            lines.append(
                f"- `{r.service}`：PR #{r.pr_number}{link}，第 {r.attempt} 次建置通過{fixes}{note}"
            )
        await rt.post_message("\n".join(lines))
    await rt.log("step", step="summary", status="completed", services=len(reports))
    return {}


def build_service_graph() -> Any:
    builder = StateGraph(ServiceGraphState, context_schema=ServiceGraphContext)
    builder.add_node("context", load)
    builder.add_node("service", deliver)
    builder.add_node("summary", summarize)
    builder.add_edge(START, "context")
    builder.add_conditional_edges("context", _next, {"service": "service", "summary": "summary"})
    builder.add_conditional_edges("service", _next, {"service": "service", "summary": "summary"})
    builder.add_edge("summary", END)
    return builder.compile()


SERVICE_GRAPH = build_service_graph()


async def run_service_agent(
    runtime: CodeRuntime, profile: AgentProfile, result_key: str
) -> AgentResult:
    final: ServiceGraphState = await SERVICE_GRAPH.ainvoke(
        {}, context=ServiceGraphContext(runtime=runtime, profile=profile)
    )
    reports = final.get("reports", [])
    if not reports:
        return AgentResult(
            summary=f"服務合約沒有{profile.kind} 服務，不需要{profile.name}", data={result_key: []}
        )
    return AgentResult(
        summary=f"{len(reports)} 個 {profile.kind} 服務建置通過",
        data={result_key: [r.to_dict() for r in reports]},
    )
