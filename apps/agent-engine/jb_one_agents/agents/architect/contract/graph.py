"""Architect Agent（A03）的服務合約子圖（#52）。

    START → context（讀需求文件、專案上下文、上一版合約、既有服務、修改意見）
          → generate（強制呼叫 submit_service_contract；Pydantic＋既有服務檢查，不合格以
                      tool_result(is_error) 回給模型重交，上限＝agents.max_retries＋1 次）
          → contract（寫 specifications 的 service_contract 新版本、以 Agent 身分回摘要）→ END

結果：
- 合約沒有任何服務：`AgentResult(data.code_stages="skipped")`，worker 把程式碼階段標 skipped。
- 合約有服務：`AgentResult(waiting_user=True, data.waiting_reason="confirm_contract")`，
  子任務與父任務
  進 `waiting_user`，等 Project Owner 用 `POST /specifications/{id}/confirm` 確認；
  checkpoint 記下暫停時的訊息數，Owner 在對話回覆修改意見後子任務重新排隊，
  從這個子圖再跑一次產生新版
  （上一版保留）。

工具邊界（ADR-0004／0005）：只有內部工具 `write_document` 與交給模型的 `submit_service_contract`；
上下文全部由 `AgentRuntime` 唯讀提供，沒有資料庫、HTTP、shell 工具。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError

from jb_one_agents.agents.architect.contract.prompt import (
    CALL_TOOL_REMINDER,
    MAX_DOCUMENT_CHARS,
    MIN_DOCUMENT_CHARS,
    SYSTEM_PROMPT,
    assemble_contract_prompt,
)
from jb_one_agents.agents.architect.contract.schema import (
    SUBMIT_CONTRACT_TOOL,
    SUBMIT_CONTRACT_TOOL_NAME,
    ServiceContractOutput,
)
from jb_one_agents.agents.base import (
    DOCUMENT_FILENAMES,
    REQUIREMENT_DOCUMENTS,
    SERVICE_CONTRACT,
    AgentError,
    AgentResult,
    AgentRuntime,
    ContextDocument,
    ContractInputs,
    ConversationMessage,
    DocumentRef,
    ExistingService,
    ProjectContext,
)
from jb_one_agents.tools.documents import write_document
from jb_one_llm import GatewayRequest, GatewayResponse, Message, ToolChoice, ToolResultBlock
from jb_one_llm.types import ContentBlock, ToolCall

GENERATE_MAX_TOKENS = 16_000
CHECKPOINT_VERSION = 1
WAITING_REASON = "confirm_contract"
_ERROR_DETAIL_LIMIT = 20


@dataclass(frozen=True)
class ContractContext:
    runtime: AgentRuntime


class ContractState(TypedDict, total=False):
    checkpoint: dict[str, Any] | None
    messages: list[ConversationMessage]
    project: ProjectContext
    inputs: ContractInputs
    requirements: list[ContextDocument]
    feedback: list[ConversationMessage]
    output: ServiceContractOutput
    attempts: int
    document: DocumentRef


async def _step(runtime: AgentRuntime, step: str, status: str, **data: Any) -> None:
    await runtime.log("step", step=step, status=status, **data)


# ---- context ----


def _requirement_documents(project: ProjectContext) -> tuple[list[ContextDocument], list[Any]]:
    """這次的需求文件：本對話最新一版（剛產出的）優先，沒有就用專案各類型已確認（否則最新）版。

    其餘專案文件（例如已確認的服務合約）當作背景放在後面。
    """
    current = [d for d in project.previous if d.document_type in REQUIREMENT_DOCUMENTS]
    others = [d for d in project.documents if d.document_type not in REQUIREMENT_DOCUMENTS]
    if not current:
        current = [d for d in project.documents if d.document_type in REQUIREMENT_DOCUMENTS]
    return current, others


async def load_context(state: ContractState, runtime: Runtime[ContractContext]) -> ContractState:
    rt = runtime.context.runtime
    await _step(rt, "context", "started")
    messages = await rt.load_messages()
    project = await rt.load_project_context()
    inputs = await rt.load_contract_inputs()
    requirements, _ = _requirement_documents(project)
    if not requirements:
        raise AgentError("AI_NO_REQUIREMENTS", "找不到需求文件，請先完成需求分析再進行架構設計")
    checkpoint = state.get("checkpoint") or {}
    since = int(checkpoint.get("message_index") or 0)
    feedback = [m for m in messages[since:] if m.role == "user"] if checkpoint else []
    await _step(
        rt,
        "context",
        "completed",
        requirements=len(requirements),
        existing_services=len(inputs.existing_services),
        previous_contract=None
        if inputs.previous_contract is None
        else inputs.previous_contract.version,
        feedback=len(feedback),
    )
    return {
        "messages": messages,
        "project": project,
        "inputs": inputs,
        "requirements": requirements,
        "feedback": feedback,
    }


# ---- generate ----


def contract_problems(
    output: ServiceContractOutput,
    existing: tuple[ExistingService, ...],
    *,
    revision: bool,
) -> list[str]:
    """Pydantic 之外、需要知道既有服務的檢查；回傳給模型看的問題清單。"""
    problems: list[str] = []
    by_name = {s.name: s for s in existing}
    for service in output.services:
        known = by_name.get(service.name)
        if service.change == "existing" and known is None:
            names = "、".join(by_name) or "（沒有）"
            problems.append(
                f"services.{service.name}：change 為 existing，但應用沒有這個服務；"
                f"既有服務：{names}"
            )
        if service.change == "new" and known is not None:
            problems.append(
                f"services.{service.name}：與既有服務同名，修改既有服務時 change 要填 existing，"
                "新增服務請換一個名稱"
            )
        if known is not None and service.change == "existing" and known.kind != service.kind:
            problems.append(
                f"services.{service.name}：既有服務的種類是 {known.kind}，不能改成 {service.kind}"
            )
    api_names = {s.name for s in output.services if s.kind == "api"}
    api_names |= {s.name for s in existing if s.kind == "api"}
    for service in output.services:
        if service.api_service is not None and service.api_service not in api_names:
            problems.append(
                f"services.{service.name}.api_service：{service.api_service} "
                "不是這份合約或應用裡的 api 服務"
            )
    if revision and not output.change_summary.strip():
        problems.append("這是修改版（mode 為 revision）：change_summary 必填，說明這版改了什麼")
    return problems


def _validation_summary(exc: ValidationError) -> list[str]:
    return [
        f"{'.'.join(str(p) for p in error['loc']) or '合約'}：{error['msg']}"
        for error in exc.errors()[:_ERROR_DETAIL_LIMIT]
    ]


def _feedback_text(problems: list[str]) -> str:
    lines = "\n".join(f"- {p}" for p in problems[:_ERROR_DETAIL_LIMIT])
    return (
        f"提交的服務合約不合格，請修正後重新呼叫 {SUBMIT_CONTRACT_TOOL_NAME} "
        f"提交完整內容：\n{lines}"
    )


def _assistant_turn(response: GatewayResponse) -> Message:
    content: list[ContentBlock] = [*response.content]
    return Message(role="assistant", content=content)


def _tool_feedback(calls: list[ToolCall], chosen: ToolCall | None, feedback: str) -> Message:
    """每個 tool_use 都要有對應的 tool_result：選中的回饋錯誤，其餘提醒用哪個工具。"""
    return Message(
        role="user",
        content=[
            ToolResultBlock(
                tool_use_id=c.id,
                content=feedback
                if chosen is not None and c.id == chosen.id
                else CALL_TOOL_REMINDER,
                is_error=True,
            )
            for c in calls
        ],
    )


async def _assemble(rt: AgentRuntime, state: ContractState) -> str:
    project = state["project"]
    _, others = _requirement_documents(project)
    inputs = state["inputs"]

    def build(chars: int) -> Any:
        return assemble_contract_prompt(
            summary=project.summary,
            requirements=state["requirements"],
            project_documents=others,
            existing_services=inputs.existing_services,
            previous_contract=inputs.previous_contract,
            feedback=state.get("feedback", []),
            limits=project.limits,
            document_chars=chars,
        )

    chars = MAX_DOCUMENT_CHARS
    assembled = build(chars)
    while assembled.over_limit and chars > MIN_DOCUMENT_CHARS:
        chars = max(chars // 2, MIN_DOCUMENT_CHARS)
        assembled = build(chars)
    await rt.log(
        "context",
        step="generate",
        token_estimate=assembled.token_estimate,
        document_chars=chars,
        over_limit=assembled.over_limit,
    )
    text: str = assembled.text
    return text


async def generate_contract(
    state: ContractState, runtime: Runtime[ContractContext]
) -> ContractState:
    rt = runtime.context.runtime
    await _step(rt, "generate", "started")
    prompt = await _assemble(rt, state)
    inputs = state["inputs"]
    revision = inputs.previous_contract is not None
    max_attempts = max(rt.max_retries, 0) + 1
    conversation: list[Message] = [Message(role="user", content=prompt)]
    for attempt in range(1, max_attempts + 1):
        response = await rt.stream_complete(
            GatewayRequest(
                system=SYSTEM_PROMPT,
                messages=conversation,
                tools=[SUBMIT_CONTRACT_TOOL],
                tool_choice=ToolChoice(type="tool", name=SUBMIT_CONTRACT_TOOL_NAME),
                max_tokens=GENERATE_MAX_TOKENS,
            ),
            step="generate",
        )
        truncated = response.stop_reason == "max_tokens"
        calls = response.tool_calls
        submit = next((c for c in calls if c.name == SUBMIT_CONTRACT_TOOL_NAME), None)
        if submit is None:
            if truncated:
                raise _truncated()
            await rt.log("warning", step="generate", attempt=attempt, reason="no_tool_call")
            conversation.append(_assistant_turn(response))
            conversation.append(
                _tool_feedback(calls, None, "")
                if calls
                else Message(role="user", content=CALL_TOOL_REMINDER)
            )
            continue
        try:
            output = ServiceContractOutput.model_validate(submit.input)
        except ValidationError as exc:
            if truncated:
                raise _truncated() from None
            problems = _validation_summary(exc)
        else:
            if revision and output.mode != "revision":
                output = output.model_copy(update={"mode": "revision"})
            if not revision and output.mode != "new":
                output = output.model_copy(update={"mode": "new"})
            problems = contract_problems(output, inputs.existing_services, revision=revision)
            if not problems:
                await _step(
                    rt,
                    "generate",
                    "completed",
                    attempts=attempt,
                    services=len(output.services),
                    mode=output.mode,
                )
                return {"output": output, "attempts": attempt}
        await rt.log(
            "warning",
            step="generate",
            attempt=attempt,
            reason="invalid_output",
            tool=SUBMIT_CONTRACT_TOOL_NAME,
            errors=len(problems),
        )
        conversation += [
            _assistant_turn(response),
            _tool_feedback(calls, submit, _feedback_text(problems)),
        ]
    raise AgentError(
        "AI_INVALID_OUTPUT",
        f"模型連續 {max_attempts} 次沒有交出合格的服務合約；請稍後重新執行，或把需求描述得更具體",
    )


def _truncated() -> AgentError:
    return AgentError(
        "AI_OUTPUT_TRUNCATED",
        "服務合約內容太多，模型回覆在完成前就達到長度上限；請把需求拆成較小的範圍再送出",
    )


# ---- contract（寫文件、回摘要）----

_KIND = {"api": "API 服務", "page": "自訂頁面"}
_CHANGE = {"new": "新增", "existing": "修改既有"}


def contract_markdown(output: ServiceContractOutput, version: int) -> str:
    """服務合約的 Markdown 說明（`specifications.content`）。"""
    lines = [f"# 服務合約 v{version}", "", "## 摘要", "", output.summary.strip()]
    if output.mode == "revision" and output.change_summary.strip():
        lines += ["", "## 這一版改了什麼", "", output.change_summary.strip()]
    lines += ["", "## 由 Application DSL 涵蓋", ""]
    lines += [f"- {item}" for item in output.dsl_scope] or ["- （無）"]
    lines += ["", "## 程式碼服務", ""]
    if not output.services:
        lines.append("全部需求都能由 Application DSL 涵蓋，不需要程式碼服務。")
    for index, service in enumerate(output.services, start=1):
        title = f"（{service.title}）" if service.title else ""
        lines += [
            f"### {index}. `{service.name}`{title}："
            f"{_KIND[service.kind]}・{_CHANGE[service.change]}",
            "",
            f"- 用途：{service.purpose}",
            f"- 為什麼 DSL 做不到：{service.rationale}",
        ]
        if service.requirement_refs:
            lines.append(f"- 對應需求：{'、'.join(service.requirement_refs)}")
        if service.api_service:
            lines.append(f"- 呼叫的 api 服務：`{service.api_service}`")
        if service.endpoints:
            lines += ["", "| Method | Path | 說明 |", "|---|---|---|"]
            lines += [f"| {e.method} | `{e.path}` | {e.summary} |" for e in service.endpoints]
        if service.routes:
            lines += ["", "頁面："]
            lines += [f"- `{r.path}`：{r.title}" for r in service.routes]
        if service.tables:
            lines += ["", "資料表："]
            lines += [f"- `{t.name}`：{t.purpose}" for t in service.tables]
        if service.required_secrets:
            secrets = "、".join(f"`{name}`" for name in service.required_secrets)
            lines += ["", f"需要的憑證（部署時由平台注入）：{secrets}"]
        lines.append("")
    if output.open_questions:
        lines += ["## 待釐清", ""]
        lines += [f"{i}. {q}" for i, q in enumerate(output.open_questions, start=1)]
    return "\n".join(lines).rstrip() + "\n"


def contract_message(output: ServiceContractOutput, version: int, previous: int | None) -> str:
    """對話裡的 Agent 摘要。"""
    filename = DOCUMENT_FILENAMES[SERVICE_CONTRACT]
    if output.mode == "revision" and previous is not None:
        first = f"已依修改產出服務合約 v{version}（上一版 v{previous}，{filename}）。"
    else:
        first = f"架構設計完成，已產出服務合約 v{version}（{filename}）。"
    lines = [first]
    if output.mode == "revision" and output.change_summary.strip():
        lines += ["", "這一版改了什麼：", output.change_summary.strip()]
    lines += ["", f"- 由 Application DSL 涵蓋：{len(output.dsl_scope)} 項"]
    if not output.services:
        lines += [
            "- 程式碼服務：不需要",
            "",
            "全部需求都能由 Application DSL 涵蓋，"
            "程式碼階段（資料庫、後端、前端、建置、部署）已略過。",
        ]
        return "\n".join(lines)
    lines.append(f"- 程式碼服務：{len(output.services)} 個")
    for service in output.services:
        lines.append(
            f"  - `{service.name}`（{service.kind}，{_CHANGE[service.change]}）：{service.purpose}"
        )
    lines += [
        "",
        "請 Project Owner 在右欄「產出文件」開啟服務合約確認；確認後才會進入程式碼階段。"
        "要調整的話，直接在這段對話回覆修改意見，我會產出新版合約。",
    ]
    return "\n".join(lines)


async def save_contract(state: ContractState, runtime: Runtime[ContractContext]) -> ContractState:
    rt = runtime.context.runtime
    await _step(rt, "contract", "started")
    output = state["output"]
    version = await rt.next_document_version(SERVICE_CONTRACT)
    ref = await write_document(
        rt,
        SERVICE_CONTRACT,
        version=version,
        content=contract_markdown(output, version),
        structured=output.structured(),
    )
    previous = state["inputs"].previous_contract
    await rt.post_message(
        contract_message(output, version, None if previous is None else previous.version)
    )
    await _step(rt, "contract", "completed", version=version, services=len(output.services))
    return {"document": ref}


def build_contract_graph() -> Any:
    builder = StateGraph(ContractState, context_schema=ContractContext)
    builder.add_node("context", load_context)
    builder.add_node("generate", generate_contract)
    builder.add_node("contract", save_contract)
    builder.add_edge(START, "context")
    builder.add_edge("context", "generate")
    builder.add_edge("generate", "contract")
    builder.add_edge("contract", END)
    return builder.compile()


CONTRACT_GRAPH = build_contract_graph()


async def run_contract_agent(runtime: AgentRuntime) -> AgentResult:
    checkpoint = await runtime.load_checkpoint()
    initial: ContractState = {"checkpoint": checkpoint} if checkpoint else {}
    final: ContractState = await CONTRACT_GRAPH.ainvoke(
        initial, context=ContractContext(runtime=runtime)
    )
    output = final["output"]
    ref = final["document"]
    data: dict[str, Any] = {
        "contract_id": str(ref.id),
        "contract_version": ref.version,
        "services": len(output.services),
        # 父任務 result 會合併各階段的 result：用 contract_ 開頭避免蓋掉需求分析的 mode
        "contract_mode": output.mode,
        "contract_attempts": final.get("attempts", 1),
    }
    if not output.services:
        return AgentResult(
            summary=f"服務合約 v{ref.version}：全部需求由 Application DSL 涵蓋",
            data={**data, "code_stages": "skipped"},
        )
    # 暫停時的訊息數：之後的使用者訊息就是修改意見
    message_index = len(await runtime.load_messages())
    return AgentResult(
        summary=f"等待 Project Owner 確認服務合約 v{ref.version}",
        waiting_user=True,
        data={
            **data,
            "waiting_reason": WAITING_REASON,
            "questions": [],
            "checkpoint": {
                "version": CHECKPOINT_VERSION,
                "contract_id": str(ref.id),
                "contract_version": ref.version,
                "message_index": message_index,
            },
        },
    )
