"""Database Agent（A05）的子圖（#53）。

    START → context（已確認合約裡有 tables 的 api 服務）
          → migration（一次一個服務：模板骨架＋工具迴圈寫 migration 與合成資料）↺
          → summary → END

工具範圍比 A06 更窄：只能寫 `<服務>/migrations/versions/` 與 `<服務>/tests/synthetic_data.py`，
migration 內容不可以切換或指定 schema（`CodeTools` 檢查）；不開 PR、不觸發建置——同一個 feature
branch 接著由 Backend Agent 實作、開 PR、建置，檢查失敗時由 A06 修正（A06 也可以改 migration）。
已經開過 PR（重新執行、PR 意見）或這次生成已經在分支上新增過 migration 的服務略過；
修改既有服務時只比對「分支相對 main 新增的 migration」，main 上原有的不算。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from jb_one_agents.agents.architect.contract.schema import ContractService
from jb_one_agents.agents.base import AgentResult
from jb_one_agents.agents.code.loop import run_tool_loop
from jb_one_agents.agents.code.ports import CodeContext, CodeRuntime, require_agent_enabled
from jb_one_agents.agents.code.prompt import migration_instruction
from jb_one_agents.agents.code.workspace import prepare_branch
from jb_one_agents.agents.database.prompt import SYSTEM_PROMPT
from jb_one_agents.tools import DATABASE_TOOLS
from jb_one_agents.tools.code import CodeTools, ToolScope, feature_branch

RESULT_KEY = "code_database"


@dataclass(frozen=True)
class DatabaseGraphContext:
    runtime: CodeRuntime


class DatabaseState(TypedDict, total=False):
    context: CodeContext
    services: list[ContractService]
    index: int
    reports: list[dict[str, Any]]


def _scope(context: CodeContext, service: ContractService) -> ToolScope:
    return ToolScope(
        repo=context.repo,
        branch=feature_branch(context.task_ref, service.name),
        service=service.name,
        kind=service.kind,
        write_prefixes=(
            f"{service.name}/migrations/versions/",
            f"{service.name}/tests/synthetic_data.py",
        ),
        allowed=DATABASE_TOOLS,
    )


async def load(state: DatabaseState, runtime: Runtime[DatabaseGraphContext]) -> DatabaseState:
    rt = runtime.context.runtime
    await rt.log("step", step="context", status="started")
    context = await rt.load_code_context()
    services = [s for s in context.contract.services if s.kind == "api" and s.tables]
    require_agent_enabled(rt, "Database Agent", [s.name for s in services])
    await rt.log("step", step="context", status="completed", services=[s.name for s in services])
    return {"context": context, "services": services, "index": 0, "reports": []}


def _migrations(paths: list[str], service: str) -> set[str]:
    prefix = f"{service}/migrations/versions/"
    return {p for p in paths if p.startswith(prefix) and p.endswith(".py")}


async def migrate(state: DatabaseState, runtime: Runtime[DatabaseGraphContext]) -> DatabaseState:
    rt = runtime.context.runtime
    context = state["context"]
    service = state["services"][state["index"]]
    git = await rt.git_client()
    tools = CodeTools(rt, git, _scope(context, service), context)
    report: dict[str, Any] = {"service": service.name, "tables": [t.name for t in service.tables]}
    if context.state(service.name).pr_number is not None:
        await rt.log("step", step="migration", status="skipped", service=service.name, reason="pr")
        report["status"] = "skipped"
    else:
        await prepare_branch(tools, git, context, service)
        # 既有服務的分支可能還沒開：read_tree() 沒給 ref 時退回 main
        paths = await tools.read_tree()
        on_main = _migrations(await tools.read_tree("main"), service.name)
        if _migrations(paths, service.name) - on_main:
            # 這次生成已經寫過 migration（重新執行）：不重寫
            await rt.log(
                "step", step="migration", status="skipped", service=service.name, reason="exists"
            )
            report["status"] = "skipped"
        else:
            result = await run_tool_loop(
                rt,
                tools,
                system=SYSTEM_PROMPT,
                instruction=migration_instruction(service, context, paths),
                step="migration",
                # 既有服務已有 migration：合約的資料表可能都已存在，允許不寫檔
                require_write=not on_main,
            )
            report.update(
                {
                    "status": "written" if tools.writes else "unchanged",
                    "summary": result.summary,
                    "commit": tools.head,
                }
            )
    return {"index": state["index"] + 1, "reports": [*state["reports"], report]}


def _next(state: DatabaseState) -> str:
    return "migration" if state["index"] < len(state["services"]) else "summary"


async def summarize(state: DatabaseState, runtime: Runtime[DatabaseGraphContext]) -> DatabaseState:
    rt = runtime.context.runtime
    written = [r for r in state["reports"] if r.get("status") == "written"]
    if written:
        lines = ["Database Agent 已寫好 migration（只在應用自己的 schema）："]
        for r in written:
            lines.append(f"- `{r['service']}`：{'、'.join(r['tables'])}")
        await rt.post_message("\n".join(lines))
    await rt.log("step", step="summary", status="completed", services=len(state["reports"]))
    return {}


def build_database_graph() -> Any:
    builder = StateGraph(DatabaseState, context_schema=DatabaseGraphContext)
    builder.add_node("context", load)
    builder.add_node("migration", migrate)
    builder.add_node("summary", summarize)
    builder.add_edge(START, "context")
    builder.add_conditional_edges(
        "context", _next, {"migration": "migration", "summary": "summary"}
    )
    builder.add_conditional_edges(
        "migration", _next, {"migration": "migration", "summary": "summary"}
    )
    builder.add_edge("summary", END)
    return builder.compile()


DATABASE_GRAPH = build_database_graph()


async def run_database_agent(runtime: CodeRuntime) -> AgentResult:
    final: DatabaseState = await DATABASE_GRAPH.ainvoke(
        {}, context=DatabaseGraphContext(runtime=runtime)
    )
    reports = final.get("reports", [])
    if not reports:
        return AgentResult(summary="服務合約沒有需要資料表的服務", data={RESULT_KEY: []})
    return AgentResult(
        summary=f"{len(reports)} 個服務的 migration 已就緒", data={RESULT_KEY: reports}
    )
