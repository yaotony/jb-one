"""四個 DSL Agent 共用的生成子圖（#86）：A03 應用架構、A05 資料模型、A04 UI、A08 流程。

    START → context（讀已確認文件、前面階段片段、上一版 DSL）
          → generate（強制用工具；提交工具 submit_xxx＋唯讀的 read_dsl_schema；
                      Pydantic＋`stage_issues()` 驗證，不合格以 tool_result(is_error) 帶 JSON 路徑
                      回給模型重交）
          → finish（產出卡、結果）→ END

每個 Agent 只提供一份 `GenerationSpec`（階段、prompt、提交工具、片段模型）：

- 提交次數上限＝`max(rt.max_retries, 0) + 1`（`agents.max_retries`，與 A03 服務合約相同），
  超過 → `AgentError("AI_DSL_INVALID")`，訊息含出錯的 JSON 路徑。
- 回合上限 `GENERATION_MAX_TURNS`（含查詢 Schema 的回合）；`stop_reason == "max_tokens"` 且沒有
  可用的提交 → `AgentError("AI_OUTPUT_TRUNCATED")`。
- 工具邊界（ADR-0004／0005）：只有提交工具與唯讀的 `read_dsl_schema`；沒有資料庫、HTTP、shell，
  輸入沒有任何應用資料列。不寫 specifications、不發訊息（結果由 worker 寫進子任務 `result`）。

結果 `AgentResult.data`：`{"summary", "dsl_fragment", "artifact", "attempts", "mode"}`
（`mode`：有上一版 DSL＝`revision`，否則 `new`）。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError

from jb_one_agents.agents.base import (
    AgentError,
    AgentResult,
    AgentRuntime,
    ContextLimits,
    GenerationInputs,
)
from jb_one_agents.agents.context import clip, estimate_tokens, format_documents
from jb_one_agents.agents.generation.artifacts import build_artifact
from jb_one_agents.agents.generation.fragments import (
    FragmentModel,
    pydantic_issues,
    stage_issues,
)
from jb_one_agents.agents.generation.schema_tool import (
    READ_DSL_SCHEMA_TOOL,
    read_dsl_schema,
)
from jb_one_agents.orchestrator.stages import GENERATION_STAGE_KEYS, STAGES_BY_KEY
from jb_one_dsl import ValidationIssue
from jb_one_llm import (
    GatewayRequest,
    GatewayResponse,
    Message,
    ToolChoice,
    ToolDefinition,
    ToolResultBlock,
)
from jb_one_llm.types import ContentBlock

GENERATION_MAX_TURNS = 12
MAX_DOCUMENT_CHARS = 12_000
MIN_DOCUMENT_CHARS = 1_500
FRAGMENT_CHARS = 20_000
PREVIOUS_DSL_CHARS = 48_000
_ISSUE_LIMIT = 20
_SUMMARY_ISSUES = 5
_STORED_SUMMARY_LIMIT = 2000


def generation_step_labels(section: str) -> tuple[tuple[str, str], ...]:
    """進度清單（`.progress-list`）：節點 key → 顯示文字。"""
    return (
        ("context", "讀取已確認文件與前面階段"),
        ("generate", f"產生{section}"),
        ("finish", "驗證通過、整理產出"),
    )


@dataclass(frozen=True)
class GenerationSpec:
    stage: str
    agent_code: str
    # 給使用者看的階段名稱（錯誤訊息用），例如「應用架構」
    name: str
    system_prompt: str
    submit_tool: ToolDefinition
    fragment_model: type[FragmentModel]
    # 這個 Agent 專屬的 user prompt 段落（例如要涵蓋的 skeleton 頁面）；共用上下文由 core 組
    build_user_prompt: Callable[[GenerationInputs], str]
    step_labels: tuple[tuple[str, str], ...]
    max_tokens: int = 16_000


@dataclass(frozen=True)
class GenerationContext:
    runtime: AgentRuntime
    spec: GenerationSpec


class GenerationState(TypedDict, total=False):
    inputs: GenerationInputs
    prompt: str
    fragment: dict[str, Any]
    summary: str
    attempts: int
    result: AgentResult


async def _step(runtime: AgentRuntime, step: str, status: str, **data: Any) -> None:
    await runtime.log("step", step=step, status=status, **data)


# ---- context ----


def _json(value: Any, limit: int) -> str:
    return "```json\n" + clip(json.dumps(value, ensure_ascii=False, indent=1), limit) + "\n```"


def assemble_context(
    spec: GenerationSpec, inputs: GenerationInputs, *, limits: ContextLimits, document_chars: int
) -> tuple[str, int]:
    """user prompt（文字，token 估計）：應用、專案摘要、已確認文件、前面階段片段、上一版 DSL。"""
    parts = [f"## 應用\n代碼：{inputs.app_code}\n名稱：{inputs.app_name}"]
    if inputs.project_summary:
        parts.append("## 專案摘要\n" + inputs.project_summary.strip())
    if inputs.documents:
        parts.append("## 已確認的需求文件")
        parts += format_documents(inputs.documents, document_chars)
    if inputs.structured:
        parts.append(
            "## 已確認的結構化需求（REQUIREMENTS.json）\n"
            + _json(inputs.structured, document_chars * 2)
        )
    for stage in GENERATION_STAGE_KEYS:
        if stage == spec.stage:
            break
        fragment = inputs.fragments.get(stage)
        if fragment is not None:
            label = STAGES_BY_KEY[stage].name
            parts.append(
                f"## 前面階段的產出：{label}（{stage}）\n" + _json(fragment, FRAGMENT_CHARS)
            )
    if inputs.previous_dsl is not None:
        version = f" v{inputs.previous_version}" if inputs.previous_version else ""
        parts.append(
            f"## 應用目前測試環境的版本{version}（這次是修改，要在它的基礎上調整）\n"
            + _json(inputs.previous_dsl, document_chars * 4)
        )
    parts.append(spec.build_user_prompt(inputs))
    text = "\n\n".join(parts)
    return text, estimate_tokens(spec.system_prompt) + estimate_tokens(text)


async def load_context(
    state: GenerationState, runtime: Runtime[GenerationContext]
) -> GenerationState:
    rt, spec = runtime.context.runtime, runtime.context.spec
    await _step(rt, "context", "started")
    inputs = await rt.load_generation_inputs()
    if not inputs.documents and not inputs.structured:
        raise AgentError("AI_NO_REQUIREMENTS", "找不到已確認的需求文件，請先確認需求文件再生成應用")
    for stage in GENERATION_STAGE_KEYS:
        if stage == spec.stage:
            break
        if stage not in inputs.fragments:
            raise AgentError(
                "AI_NO_PREVIOUS_STAGE",
                f"找不到「{STAGES_BY_KEY[stage].name}」階段的產出，請重新執行這個任務",
            )
    limits = (await rt.load_project_context()).limits
    chars = MAX_DOCUMENT_CHARS
    prompt, tokens = assemble_context(spec, inputs, limits=limits, document_chars=chars)
    while tokens > limits.max_tokens and chars > MIN_DOCUMENT_CHARS:
        chars = max(chars // 2, MIN_DOCUMENT_CHARS)
        prompt, tokens = assemble_context(spec, inputs, limits=limits, document_chars=chars)
    await rt.log(
        "context",
        step="generate",
        token_estimate=tokens,
        document_chars=chars,
        over_limit=tokens > limits.max_tokens,
    )
    await _step(
        rt,
        "context",
        "completed",
        documents=len(inputs.documents),
        fragments=sorted(inputs.fragments),
        previous_version=inputs.previous_version,
    )
    return {"inputs": inputs, "prompt": prompt}


# ---- generate ----


def _assistant_turn(response: GatewayResponse) -> Message:
    content: list[ContentBlock] = [*response.content]
    return Message(role="assistant", content=content)


def _issue_line(issue: ValidationIssue) -> str:
    return f"{issue.path}：{issue.message}（{issue.code}）"


def _validate(
    spec: GenerationSpec, inputs: GenerationInputs, arguments: dict[str, Any]
) -> tuple[FragmentModel | None, list[ValidationIssue]]:
    try:
        model = spec.fragment_model.model_validate(arguments)
    except ValidationError as exc:
        return None, pydantic_issues(exc)
    return model, stage_issues(spec.stage, inputs, model.fragment())


def _read_schema(arguments: dict[str, Any]) -> tuple[str, bool]:
    """(回傳文字, 是否錯誤)：section 不在清單內以 tool_result(is_error) 告訴模型。"""
    try:
        return read_dsl_schema(str(arguments.get("section"))), False
    except ValueError as exc:
        return str(exc), True


@dataclass(frozen=True)
class SubmitLoopSpec:
    """強制用工具的提交迴圈（#86 的 DSL 階段、P6-g2 #72 的自動化流程共用）。

    - `submit_tool`：模型提交結果的工具；`validate(arguments)` 回 (合格的模型, 錯誤清單)，錯誤清單
      非空（或模型為 None）就以 tool_result(is_error) 帶 JSON 路徑回給模型重交。
    - `extra_tools`：其他唯讀工具（名稱 → 處理函式，回 (文字, 是否錯誤)），例如 `read_dsl_schema`。
    - 提交次數上限＝`max(rt.max_retries, 0) + 1`（`agents.max_retries`）；回合上限
      `GENERATION_MAX_TURNS`；超過丟 `AgentError("AI_DSL_INVALID")`（`invalid_code` 可換）。
    """

    name: str
    system_prompt: str
    submit_tool: ToolDefinition
    max_tokens: int
    validate: Callable[[dict[str, Any]], Awaitable[tuple[Any, list[ValidationIssue]]]]
    extra_tools: tuple[
        tuple[ToolDefinition, Callable[[dict[str, Any]], tuple[str, bool]]], ...
    ] = ()
    invalid_code: str = "AI_DSL_INVALID"
    invalid_noun: str = "應用定義"
    step: str = "generate"


def _feedback(loop: SubmitLoopSpec, issues: list[ValidationIssue]) -> str:
    lines = "\n".join(f"- {_issue_line(i)}" for i in issues[:_ISSUE_LIMIT])
    return (
        f"提交的{loop.name}不合格，請修正後重新呼叫 {loop.submit_tool.name} 提交完整內容：\n{lines}"
    )


def _loop_reminder(loop: SubmitLoopSpec) -> str:
    extra = "、".join(tool.name for tool, _ in loop.extra_tools)
    hint = f"不確定結構時先用 {extra} 查，" if extra else ""
    return f"請呼叫 {loop.submit_tool.name} 提交完整的{loop.name}；{hint}不要用一般文字回覆。"


def _loop_truncated(loop: SubmitLoopSpec) -> AgentError:
    return AgentError(
        "AI_OUTPUT_TRUNCATED",
        f"{loop.name}內容太多，模型回覆在完成前就達到長度上限；請把需求拆成較小的範圍再送出",
    )


async def submit_loop(rt: AgentRuntime, loop: SubmitLoopSpec, prompt: str) -> tuple[Any, int, int]:
    """跑提交迴圈，回 (合格的模型, 提交次數, 回合數)。"""
    max_submits = max(rt.max_retries, 0) + 1
    conversation: list[Message] = [Message(role="user", content=prompt)]
    handlers = {tool.name: handler for tool, handler in loop.extra_tools}
    tools = [loop.submit_tool, *(tool for tool, _ in loop.extra_tools)]
    submits = 0
    for turn in range(1, GENERATION_MAX_TURNS + 1):
        response = await rt.stream_complete(
            GatewayRequest(
                system=loop.system_prompt,
                messages=conversation,
                tools=tools,
                tool_choice=ToolChoice(type="any"),
                max_tokens=loop.max_tokens,
            ),
            step=loop.step,
        )
        truncated = response.stop_reason == "max_tokens"
        calls = response.tool_calls
        if not calls:
            if truncated:
                raise _loop_truncated(loop)
            await rt.log("warning", step=loop.step, turn=turn, reason="no_tool_call")
            conversation += [
                _assistant_turn(response),
                Message(role="user", content=_loop_reminder(loop)),
            ]
            continue
        results: list[ToolResultBlock] = []
        submitted = False
        for call in calls:
            handler = handlers.get(call.name)
            if handler is not None:
                text, is_error = handler(call.input)
                results.append(
                    ToolResultBlock(tool_use_id=call.id, content=text, is_error=is_error)
                )
                await rt.log("tool", step=loop.step, tool=call.name, turn=turn)
            elif call.name == loop.submit_tool.name and not submitted:
                submitted = True
                submits += 1
                model, issues = await loop.validate(call.input)
                if model is not None and not issues:
                    return model, submits, turn
                if truncated:
                    raise _loop_truncated(loop)
                await rt.log(
                    "warning",
                    step=loop.step,
                    attempt=submits,
                    reason="invalid_output",
                    tool=loop.submit_tool.name,
                    errors=len(issues),
                    paths=[i.path for i in issues[:_SUMMARY_ISSUES]],
                )
                if submits >= max_submits:
                    detail = "；".join(f"{i.path}：{i.message}" for i in issues[:_SUMMARY_ISSUES])
                    noun = loop.invalid_noun
                    raise AgentError(
                        loop.invalid_code,
                        f"{loop.name}連續 {submits} 次交出的{noun}沒有通過驗證：{detail}",
                    )
                results.append(
                    ToolResultBlock(
                        tool_use_id=call.id,
                        content=_feedback(loop, issues),
                        is_error=True,
                    )
                )
            else:
                results.append(
                    ToolResultBlock(
                        tool_use_id=call.id, content=_loop_reminder(loop), is_error=True
                    )
                )
        conversation += [_assistant_turn(response), Message(role="user", content=list(results))]
    raise AgentError(
        loop.invalid_code,
        f"{loop.name}沒有在 {GENERATION_MAX_TURNS} 回合內提交通過驗證的{loop.invalid_noun}"
        f"（已提交 {submits} 次）；請稍後按「重新執行」，或把需求描述得更具體",
    )


async def generate_fragment(
    state: GenerationState, runtime: Runtime[GenerationContext]
) -> GenerationState:
    rt, spec = runtime.context.runtime, runtime.context.spec
    await _step(rt, "generate", "started")
    inputs = state["inputs"]

    async def validate(arguments: dict[str, Any]) -> tuple[Any, list[ValidationIssue]]:
        return _validate(spec, inputs, arguments)

    loop = SubmitLoopSpec(
        name=spec.name,
        system_prompt=spec.system_prompt,
        submit_tool=spec.submit_tool,
        max_tokens=spec.max_tokens,
        validate=validate,
        extra_tools=((READ_DSL_SCHEMA_TOOL, _read_schema),),
    )
    model, submits, turns = await submit_loop(rt, loop, state["prompt"])
    await _step(rt, "generate", "completed", attempts=submits, turns=turns)
    return {"fragment": model.fragment(), "summary": model.summary, "attempts": submits}


# ---- finish ----


async def finish(state: GenerationState, runtime: Runtime[GenerationContext]) -> GenerationState:
    rt, spec = runtime.context.runtime, runtime.context.spec
    await _step(rt, "finish", "started")
    inputs, fragment = state["inputs"], state["fragment"]
    summary = state["summary"].strip()[:_STORED_SUMMARY_LIMIT]
    entity_names = {
        str(e.get("code")): str(e.get("name"))
        for e in inputs.fragments.get("data_model", {}).get("entities", [])
        if isinstance(e, dict)
    }
    artifact = build_artifact(spec.stage, fragment, summary, entity_names=entity_names)
    mode = "revision" if inputs.previous_dsl is not None else "new"
    await _step(rt, "finish", "completed", mode=mode)
    result = AgentResult(
        summary=summary,
        data={
            "summary": summary,
            "dsl_fragment": fragment,
            "artifact": artifact,
            "attempts": state["attempts"],
            "mode": mode,
        },
    )
    return {"result": result}


def build_generation_graph() -> Any:
    builder = StateGraph(GenerationState, context_schema=GenerationContext)
    builder.add_node("context", load_context)
    builder.add_node("generate", generate_fragment)
    builder.add_node("finish", finish)
    builder.add_edge(START, "context")
    builder.add_edge("context", "generate")
    builder.add_edge("generate", "finish")
    builder.add_edge("finish", END)
    return builder.compile()


# 圖的結構四個 Agent 都一樣，spec 由執行時的 context 帶入
GENERATION_GRAPH = build_generation_graph()


async def run_generation_stage(runtime: AgentRuntime, spec: GenerationSpec) -> AgentResult:
    final: GenerationState = await GENERATION_GRAPH.ainvoke(
        {}, context=GenerationContext(runtime=runtime, spec=spec)
    )
    result: AgentResult = final["result"]
    return result
