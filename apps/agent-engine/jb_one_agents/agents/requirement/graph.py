"""Requirement Agent 的 LangGraph 流程（此票：一次到底，不含釐清與修改）。

    START → context（讀對話與附件）→ vision（圖片附件辨識）→ generate（產五份文件＋JSON）
          → documents（寫 specifications、回覆摘要）→ END

依賴（AgentRuntime）以 LangGraph 的 runtime context 注入，不放進 graph state。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError

from jb_one_agents.agents.base import (
    DOCUMENT_FILENAMES,
    MARKDOWN_DOCUMENTS,
    AgentError,
    AgentResult,
    AgentRuntime,
    AttachmentInput,
    ConversationMessage,
    DocumentRef,
)
from jb_one_agents.agents.requirement.prompt import (
    CALL_TOOL_REMINDER,
    SYSTEM_PROMPT,
    build_user_prompt,
)
from jb_one_agents.agents.requirement.schema import (
    SUBMIT_REQUIREMENTS_TOOL,
    SUBMIT_TOOL_NAME,
    RequirementOutput,
)
from jb_one_agents.tools.attachments import AttachmentText, read_attachment_text
from jb_one_agents.tools.documents import write_document
from jb_one_llm import GatewayRequest, GatewayResponse, Message, ToolChoice, ToolResultBlock
from jb_one_llm.types import ContentBlock

REQUIREMENT_AGENT_CODE = "A02"
GENERATE_MAX_TOKENS = 32_000
MAX_GENERATE_ATTEMPTS = 3
_ERROR_DETAIL_LIMIT = 20


@dataclass(frozen=True)
class RequirementContext:
    runtime: AgentRuntime


class RequirementState(TypedDict, total=False):
    messages: list[ConversationMessage]
    attachments: list[AttachmentInput]
    texts: list[AttachmentText]
    output: RequirementOutput
    version: int
    documents: list[DocumentRef]


async def _step(runtime: AgentRuntime, step: str, status: str, **data: Any) -> None:
    await runtime.log("step", step=step, status=status, **data)


async def load_context(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    rt = runtime.context.runtime
    await _step(rt, "context", "started")
    messages = await rt.load_messages()
    attachments = await rt.load_attachments()
    if not any(m.role == "user" and m.content.strip() for m in messages) and not attachments:
        raise AgentError("AI_EMPTY_REQUEST", "對話裡沒有可以分析的需求內容，請先描述想要的系統")
    await _step(rt, "context", "completed", messages=len(messages), attachments=len(attachments))
    return {"messages": messages, "attachments": attachments}


async def recognize_attachments(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    rt = runtime.context.runtime
    await _step(rt, "vision", "started")
    texts = [await read_attachment_text(rt, a) for a in state.get("attachments", [])]
    await _step(rt, "vision", "completed", recognized=sum(1 for t in texts if t.recognized))
    return {"texts": texts}


def _validation_summary(exc: ValidationError) -> str:
    lines = [
        f"- {'.'.join(str(p) for p in error['loc'])}：{error['msg']}"
        for error in exc.errors()[:_ERROR_DETAIL_LIMIT]
    ]
    return "提交的內容不完整或格式不符，請修正後重新呼叫 submit_requirements：\n" + "\n".join(lines)


def _assistant_turn(response: GatewayResponse) -> Message:
    content: list[ContentBlock] = [*response.content]
    return Message(role="assistant", content=content)


def _truncated() -> AgentError:
    return AgentError(
        "AI_OUTPUT_TRUNCATED",
        "需求內容太多，模型回覆在完成前就達到長度上限；請把需求拆成較小的範圍再送出",
    )


async def generate_documents(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """強制呼叫 `submit_requirements`；沒呼叫或內容不合格時把原因回給模型再交一次（最多 3 次）。

    多輪時 assistant 的 content（含 thinking 區塊）原樣帶回，
    每個 tool_use 都要有對應的 tool_result。
    """
    rt = runtime.context.runtime
    await _step(rt, "generate", "started")
    conversation: list[Message] = [
        Message(
            role="user",
            content=build_user_prompt(state.get("messages", []), state.get("texts", [])),
        )
    ]
    for attempt in range(1, MAX_GENERATE_ATTEMPTS + 1):
        response = await rt.stream_complete(
            GatewayRequest(
                system=SYSTEM_PROMPT,
                messages=conversation,
                tools=[SUBMIT_REQUIREMENTS_TOOL],
                tool_choice=ToolChoice(type="tool", name=SUBMIT_TOOL_NAME),
                max_tokens=GENERATE_MAX_TOKENS,
            ),
            step="generate",
        )
        truncated = response.stop_reason == "max_tokens"
        calls = response.tool_calls
        submit = next((c for c in calls if c.name == SUBMIT_TOOL_NAME), None)
        if submit is None:
            if truncated:
                raise _truncated()
            await rt.log("warning", step="generate", attempt=attempt, reason="no_tool_call")
            conversation += [_assistant_turn(response)]
            if calls:
                conversation.append(
                    Message(
                        role="user",
                        content=[
                            ToolResultBlock(
                                tool_use_id=c.id, content=CALL_TOOL_REMINDER, is_error=True
                            )
                            for c in calls
                        ],
                    )
                )
            else:
                conversation.append(Message(role="user", content=CALL_TOOL_REMINDER))
            continue
        try:
            output = RequirementOutput.model_validate(submit.input)
        except ValidationError as exc:
            if truncated:
                raise _truncated() from None
            await rt.log(
                "warning",
                step="generate",
                attempt=attempt,
                reason="invalid_output",
                errors=len(exc.errors()),
            )
            feedback = _validation_summary(exc)
            conversation += [
                _assistant_turn(response),
                Message(
                    role="user",
                    content=[
                        ToolResultBlock(
                            tool_use_id=c.id,
                            content=feedback if c.id == submit.id else CALL_TOOL_REMINDER,
                            is_error=True,
                        )
                        for c in calls
                    ],
                ),
            ]
            continue
        await _step(rt, "generate", "completed", attempts=attempt)
        return {"output": output}
    raise AgentError(
        "AI_INVALID_OUTPUT",
        f"模型連續 {MAX_GENERATE_ATTEMPTS} 次沒有交出完整的需求文件；"
        "請稍後重試，或把需求描述得更具體",
    )


def _names(items: list[Any]) -> str:
    return "、".join(str(item.name) for item in items)


def summary_message(output: RequirementOutput, version: int, texts: list[AttachmentText]) -> str:
    structured = output.structured
    files = "、".join(DOCUMENT_FILENAMES[t] for t in MARKDOWN_DOCUMENTS)
    lines = [
        f"需求分析完成，已產出 {len(MARKDOWN_DOCUMENTS)} 份文件（v{version}）：{files}。",
        "",
        f"- 功能模組：{len(structured.modules)} 個（{_names(structured.modules)}）",
        f"- 角色：{len(structured.roles)} 個（{_names(structured.roles)}）",
        f"- 業務流程：{len(structured.processes)} 個",
        f"- 待釐清問題：{len(structured.open_issues)} 個",
        f"- 需求衝突：{len(structured.conflicts)} 個",
    ]
    if structured.open_issues:
        lines += ["", "需要你確認的問題："]
        lines += [f"{i}. {issue.question}" for i, issue in enumerate(structured.open_issues, 1)]
    recognized = [t for t in texts if t.recognized and t.text]
    if recognized:
        lines += ["", "圖片附件辨識結果（摘要）："]
        for item in recognized:
            excerpt = (item.text or "").replace("\n", " ")[:120]
            lines.append(f"- {item.attachment.filename}：{excerpt}")
    lines += ["", "文件在右欄「產出文件」可以點開預覽。"]
    return "\n".join(lines)


async def save_documents(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    rt = runtime.context.runtime
    await _step(rt, "documents", "started")
    output = state["output"]
    version = await rt.next_document_version()
    documents = [
        await write_document(rt, doc_type, version=version, content=output.markdown(doc_type))
        for doc_type in MARKDOWN_DOCUMENTS
    ]
    documents.append(
        await write_document(
            rt,
            "structured",
            version=version,
            structured=output.structured.model_dump(mode="json"),
        )
    )
    await rt.post_message(summary_message(output, version, state.get("texts", [])))
    await _step(rt, "documents", "completed", version=version, documents=len(documents))
    return {"version": version, "documents": documents}


def build_requirement_graph() -> Any:
    builder = StateGraph(RequirementState, context_schema=RequirementContext)
    builder.add_node("context", load_context)
    builder.add_node("vision", recognize_attachments)
    builder.add_node("generate", generate_documents)
    builder.add_node("documents", save_documents)
    builder.add_edge(START, "context")
    builder.add_edge("context", "vision")
    builder.add_edge("vision", "generate")
    builder.add_edge("generate", "documents")
    builder.add_edge("documents", END)
    return builder.compile()


REQUIREMENT_GRAPH = build_requirement_graph()


async def run_requirement_agent(runtime: AgentRuntime) -> AgentResult:
    final: RequirementState = await REQUIREMENT_GRAPH.ainvoke(
        {}, context=RequirementContext(runtime=runtime)
    )
    output = final["output"]
    structured = output.structured
    version = final["version"]
    return AgentResult(
        summary=f"已產出需求文件 v{version}",
        data={
            "version": version,
            "documents": [
                {"id": str(d.id), "document_type": d.document_type, "version": d.version}
                for d in final["documents"]
            ],
            "counts": {
                "modules": len(structured.modules),
                "roles": len(structured.roles),
                "processes": len(structured.processes),
                "entities": len(structured.entities),
                "open_issues": len(structured.open_issues),
                "conflicts": len(structured.conflicts),
            },
        },
    )
