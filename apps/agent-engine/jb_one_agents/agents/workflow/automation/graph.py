"""A08 自動化流程子圖（P6-g2 #72）：階段 key `automation`。

    START → context（讀需求文件、部署後的 DSL、事件型別、Agent 先前產生的流程）
          ├─（需求沒有自動化訊號、也沒有先前的流程）→ skipped → END
          → retrieve（`knowledge_search`：公司規定與流程；失敗只記警告）
          → generate（強制用工具 `submit_automation_flows`；Pydantic＋`flow_issues` 驗證，
                      不合格以 tool_result(is_error) 帶 JSON 路徑重交，沿用 `submit_loop`）
          ├─（模型交空陣列）→ skipped → END
          → save（編成 n8n 定義 → runtime 寫成草稿：新流程 v1、同 key 產新版本；不啟用、不同步 n8n；
                  對話說明產出與差異）→ END

skipped 時結果帶 `stage_status="skipped"`，worker 把子任務 running → skipped。
提交次數上限＝`max(agents.max_retries, 0) + 1`；超過 → `AI_AUTOMATION_INVALID`。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError

from jb_one_agents.agents.base import AgentResult, KnowledgePassage, KnowledgeSearchError
from jb_one_agents.agents.context import estimate_tokens
from jb_one_agents.agents.generation.core import SubmitLoopSpec, submit_loop
from jb_one_agents.agents.generation.fragments import pydantic_issues
from jb_one_agents.agents.workflow.automation import catalog as c
from jb_one_agents.agents.workflow.automation.compile import compile_flow
from jb_one_agents.agents.workflow.automation.ports import (
    AutomationInputs,
    AutomationRuntime,
    FlowDraft,
    SavedFlow,
)
from jb_one_agents.agents.workflow.automation.prompt import SYSTEM_PROMPT, build_user_prompt
from jb_one_agents.agents.workflow.automation.schema import (
    SUBMIT_AUTOMATION_TOOL,
    AutomationFragment,
)
from jb_one_agents.agents.workflow.automation.summary import (
    build_artifact,
    conversation_message,
    flow_refs,
    manual_items,
)
from jb_one_agents.agents.workflow.automation.validate import flow_issues
from jb_one_agents.orchestrator.planner import STAGE_SKIPPED, STAGE_STATUS_KEY
from jb_one_agents.tools.knowledge import knowledge_search
from jb_one_dsl import ValidationIssue
from jb_one_llm import GatewayError

AUTOMATION_STAGE = "automation"
KNOWLEDGE_LIMIT = 5
QUERY_CHARS = 600
MAX_DOCUMENT_CHARS = 8_000
MIN_DOCUMENT_CHARS = 1_500
MAX_TOKENS = 16_000
_STORED_SUMMARY_LIMIT = 2000

SKIPPED_NO_SIGNAL = "需求沒有通知、提醒、排程、報表寄送或外部串接，不需要自動化流程"
SKIPPED_NO_FLOWS = "AI 判斷這次的需求不需要新增或修改自動化流程"

SkipReason = Literal["no_signal", "no_flows"]


@dataclass(frozen=True)
class AutomationContext:
    runtime: AutomationRuntime


class AutomationState(TypedDict, total=False):
    inputs: AutomationInputs
    skip: SkipReason
    passages: list[KnowledgePassage]
    fragment: dict[str, Any]
    summary: str
    attempts: int
    result: AgentResult


async def _step(rt: AutomationRuntime, step: str, status: str, **data: Any) -> None:
    await rt.log("step", step=step, status=status, **data)


def has_signal(inputs: AutomationInputs) -> bool:
    """需求文件、結構化需求或最新訊息裡有沒有自動化的關鍵字（`catalog.SIGNAL_KEYWORDS`）。"""
    texts = [d.content or "" for d in inputs.documents]
    if inputs.structured:
        texts.append(json.dumps(inputs.structured, ensure_ascii=False))
    if inputs.latest_request:
        texts.append(inputs.latest_request)
    haystack = "\n".join(texts).lower()
    for keyword in c.SIGNAL_KEYWORDS:
        # 英文關鍵字（api、email、teams）要是完整的字，避免 rapid、steams 之類誤判
        if keyword.isascii():
            if re.search(rf"(?<![a-z]){re.escape(keyword)}(?![a-z])", haystack):
                return True
        elif keyword in haystack:
            return True
    return False


def knowledge_query(inputs: AutomationInputs) -> str:
    """檢索查詢：系統摘要＋流程名稱＋最新訊息，加上「通知 提醒 時限」讓命中偏向規定與流程。"""
    structured = inputs.structured or {}
    processes = [
        str(p.get("name"))
        for p in structured.get("processes") or []
        if isinstance(p, dict) and p.get("name")
    ]
    parts = [
        str(structured.get("summary") or inputs.project_summary or inputs.app_name),
        "、".join(processes),
        inputs.latest_request or "",
        "通知 提醒 時限 簽核",
    ]
    return " ".join(p.strip() for p in parts if p and p.strip())[:QUERY_CHARS]


# ---- 節點 ----


async def load_context(
    state: AutomationState, runtime: Runtime[AutomationContext]
) -> AutomationState:
    rt = runtime.context.runtime
    await _step(rt, "context", "started")
    inputs = await rt.load_automation_inputs()
    signal = has_signal(inputs)
    await _step(
        rt,
        "context",
        "completed",
        documents=len(inputs.documents),
        app_version=inputs.app_version,
        existing_flows=len(inputs.existing_flows),
        signal=signal,
    )
    if not signal and not inputs.existing_flows:
        return {"inputs": inputs, "skip": "no_signal"}
    return {"inputs": inputs}


async def retrieve(state: AutomationState, runtime: Runtime[AutomationContext]) -> AutomationState:
    rt = runtime.context.runtime
    await _step(rt, "retrieve", "started")
    passages: list[KnowledgePassage] = []
    try:
        passages = await knowledge_search(
            rt, knowledge_query(state["inputs"]), limit=KNOWLEDGE_LIMIT
        )
    except (GatewayError, KnowledgeSearchError) as exc:
        await rt.log("warning", step="retrieve", reason="knowledge_search_failed", code=exc.code)
    await _step(rt, "retrieve", "completed", hits=len(passages))
    return {"passages": passages}


async def generate(state: AutomationState, runtime: Runtime[AutomationContext]) -> AutomationState:
    rt = runtime.context.runtime
    await _step(rt, "generate", "started")
    inputs = state["inputs"]
    passages = state.get("passages", [])
    limits = (await rt.load_project_context()).limits
    chars = MAX_DOCUMENT_CHARS
    prompt = build_user_prompt(inputs, passages, document_chars=chars)
    while estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(prompt) > limits.max_tokens and (
        chars > MIN_DOCUMENT_CHARS
    ):
        chars = max(chars // 2, MIN_DOCUMENT_CHARS)
        prompt = build_user_prompt(inputs, passages, document_chars=chars)
    await rt.log(
        "context",
        step="generate",
        token_estimate=estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(prompt),
        document_chars=chars,
        knowledge_hits=len(passages),
    )

    async def validate(arguments: dict[str, Any]) -> tuple[Any, list[ValidationIssue]]:
        try:
            model = AutomationFragment.model_validate(arguments)
        except ValidationError as exc:
            return None, pydantic_issues(exc)
        return model, flow_issues(model.model_dump(mode="json", exclude_none=True), inputs)

    loop = SubmitLoopSpec(
        name="自動化流程",
        system_prompt=SYSTEM_PROMPT,
        submit_tool=SUBMIT_AUTOMATION_TOOL,
        max_tokens=MAX_TOKENS,
        validate=validate,
        invalid_code="AI_AUTOMATION_INVALID",
        invalid_noun="流程定義",
    )
    model, submits, turns = await submit_loop(rt, loop, prompt)
    fragment = model.model_dump(mode="json", exclude_none=True, exclude={"summary"})
    await _step(
        rt, "generate", "completed", attempts=submits, turns=turns, flows=len(fragment["flows"])
    )
    update: AutomationState = {"fragment": fragment, "summary": model.summary, "attempts": submits}
    if not fragment["flows"]:
        update["skip"] = "no_flows"
    return update


async def save(state: AutomationState, runtime: Runtime[AutomationContext]) -> AutomationState:
    rt = runtime.context.runtime
    await _step(rt, "save", "started")
    inputs = state["inputs"]
    specs: dict[str, dict[str, Any]] = {str(f["key"]): f for f in state["fragment"]["flows"]}
    definitions = {key: compile_flow(spec, app_code=inputs.app_code) for key, spec in specs.items()}
    drafts = [
        FlowDraft(
            key=key,
            name=str(spec["name"]),
            description=str(spec["description"]),
            trigger_event_type=str(spec["trigger"]["event_type"]),
            cron=spec["trigger"].get("cron"),
            definition=definitions[key],
            spec=spec,
            note="AI 產生（Workflow Agent）",
        )
        for key, spec in specs.items()
    ]
    saved: list[SavedFlow] = await rt.save_flow_drafts(drafts)
    await rt.log(
        "tool",
        step="save",
        tool="save_automation_drafts",
        flows=[
            {"id": str(s.id), "name": s.name, "version": s.version, "change": s.change}
            for s in saved
        ],
    )
    await rt.post_message(conversation_message(saved, specs, inputs))
    summary = state["summary"].strip()[:_STORED_SUMMARY_LIMIT]
    passages = state.get("passages", [])
    manual = [{"flow": s.name, **item} for s in saved for item in manual_items(specs[s.key])]
    await _step(rt, "save", "completed", flows=len(saved))
    result = AgentResult(
        summary=summary,
        data={
            "summary": summary,
            "flows": flow_refs(saved, specs, inputs),
            "manual_inputs": manual,
            "knowledge": [
                {"document_id": str(p.document_id), "title": p.document_title} for p in passages
            ],
            "artifact": build_artifact(saved, specs, definitions, inputs, summary),
            "attempts": state["attempts"],
            "mode": "revision" if inputs.existing_flows else "new",
        },
    )
    return {"result": result}


async def skipped(state: AutomationState, runtime: Runtime[AutomationContext]) -> AutomationState:
    rt = runtime.context.runtime
    reason = state["skip"]
    summary = SKIPPED_NO_SIGNAL if reason == "no_signal" else SKIPPED_NO_FLOWS
    model_summary = state.get("summary")
    if reason == "no_flows" and model_summary:
        summary = f"{summary}：{model_summary.strip()}"[:_STORED_SUMMARY_LIMIT]
    await rt.log("status", status="skipped", stage=AUTOMATION_STAGE, reason=reason)
    return {
        "result": AgentResult(
            summary=summary,
            data={"summary": summary, STAGE_STATUS_KEY: STAGE_SKIPPED, "skip_reason": reason},
        )
    }


def _after_context(state: AutomationState) -> str:
    return "skipped" if state.get("skip") else "retrieve"


def _after_generate(state: AutomationState) -> str:
    return "skipped" if state.get("skip") else "save"


def build_automation_graph() -> Any:
    builder = StateGraph(AutomationState, context_schema=AutomationContext)
    builder.add_node("context", load_context)
    builder.add_node("retrieve", retrieve)
    builder.add_node("generate", generate)
    builder.add_node("save", save)
    builder.add_node("skipped", skipped)
    builder.add_edge(START, "context")
    builder.add_conditional_edges("context", _after_context, ["retrieve", "skipped"])
    builder.add_edge("retrieve", "generate")
    builder.add_conditional_edges("generate", _after_generate, ["save", "skipped"])
    builder.add_edge("save", END)
    builder.add_edge("skipped", END)
    return builder.compile()


AUTOMATION_GRAPH = build_automation_graph()


async def run_automation_agent(runtime: AutomationRuntime) -> AgentResult:
    final: AutomationState = await AUTOMATION_GRAPH.ainvoke(
        {}, context=AutomationContext(runtime=runtime)
    )
    result: AgentResult = final["result"]
    return result
