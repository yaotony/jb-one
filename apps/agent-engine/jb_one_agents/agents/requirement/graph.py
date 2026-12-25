"""Requirement Agent 的 LangGraph 流程（#27 一次到底；#28 加釐清、修改指令、專案上下文）。

    START ─┬─ context（讀對話、附件、專案上下文）→ vision（圖片附件辨識）─┐
           └─ resume（等待釐清後接續：還原 checkpoint，只處理新附件）────────┤
                                                                            ↓
           generate（組裝上下文，必要時先重摘要；模型選 submit_requirements 或 ask_clarification）
             ├─ ask_clarification → clarify（Agent 訊息列出問題）→ END（子任務轉 waiting_user）
             └─ submit_requirements → documents（寫 specifications 新版本、回覆摘要）
                                       → summary（第二次模型呼叫更新專案摘要）→ END

接續執行（checkpoint）：暫停時把 LangGraph state 中已完成步驟的結果（附件文字、釐清紀錄）序列化，
由 worker 存在子任務的 `agent_tasks.result.checkpoint`；回覆後重新執行時從 `resume` 進入，
已辨識的附件不再呼叫模型，`context`／`vision` 的模型呼叫不重跑。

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
    ContextDocument,
    ConversationMessage,
    DocumentRef,
    ProjectContext,
)
from jb_one_agents.agents.context import (
    RESUMMARIZE_STEP,
    SUMMARY_STEP,
    build_summary_request,
    clean_summary,
)
from jb_one_agents.agents.requirement.prompt import (
    CALL_TOOL_REMINDER,
    CHOOSE_TOOL_REMINDER,
    MAX_DOCUMENT_CHARS,
    MIN_DOCUMENT_CHARS,
    SYSTEM_PROMPT,
    AssembledPrompt,
    Clarification,
    assemble_user_prompt,
)
from jb_one_agents.agents.requirement.schema import (
    ASK_CLARIFICATION_TOOL,
    ASK_TOOL_NAME,
    SUBMIT_REQUIREMENTS_TOOL,
    SUBMIT_TOOL_NAME,
    ClarificationRequest,
    RequirementOutput,
)
from jb_one_agents.tools.attachments import AttachmentText, read_attachment_text
from jb_one_agents.tools.documents import write_document
from jb_one_llm import (
    GatewayError,
    GatewayRequest,
    GatewayResponse,
    Message,
    ToolChoice,
    ToolResultBlock,
)
from jb_one_llm.types import ContentBlock, ToolCall

REQUIREMENT_AGENT_CODE = "A02"
GENERATE_MAX_TOKENS = 32_000
MAX_GENERATE_ATTEMPTS = 3
# 同一個任務最多問幾輪；問滿後只給 submit_requirements（強制產出，缺的列進 open_issues）
MAX_CLARIFICATION_ROUNDS = 2
CHECKPOINT_VERSION = 1
_ERROR_DETAIL_LIMIT = 20


@dataclass(frozen=True)
class RequirementContext:
    runtime: AgentRuntime


class RequirementState(TypedDict, total=False):
    checkpoint: dict[str, Any] | None
    messages: list[ConversationMessage]
    attachments: list[AttachmentInput]
    texts: list[AttachmentText]
    project: ProjectContext
    summary: str | None
    clarifications: list[Clarification]
    clarification: ClarificationRequest
    output: RequirementOutput
    version: int
    documents: list[DocumentRef]
    summary_updated: bool


async def _step(runtime: AgentRuntime, step: str, status: str, **data: Any) -> None:
    await runtime.log("step", step=step, status=status, **data)


# ---- checkpoint（序列化 LangGraph state 中已完成的步驟）----


def _text_to_json(item: AttachmentText) -> dict[str, Any]:
    return {
        "attachment_id": str(item.attachment.id),
        "filename": item.attachment.filename,
        "mime": item.attachment.mime,
        "text": item.text,
        "recognized": item.recognized,
        "note": item.note,
    }


def _clarification_to_json(item: Clarification) -> dict[str, Any]:
    return {
        "questions": list(item.questions),
        "reason": item.reason,
        "message_index": item.message_index,
    }


def _clarifications_from(checkpoint: dict[str, Any] | None) -> list[Clarification]:
    return [
        Clarification(
            questions=tuple(str(q) for q in raw.get("questions", [])),
            reason=str(raw.get("reason") or ""),
            message_index=int(raw.get("message_index") or 0),
        )
        for raw in (checkpoint or {}).get("clarifications", [])
    ]


def build_checkpoint(state: RequirementState) -> dict[str, Any]:
    return {
        "version": CHECKPOINT_VERSION,
        "resume_at": "generate",
        "texts": [_text_to_json(t) for t in state.get("texts", [])],
        "clarifications": [_clarification_to_json(c) for c in state.get("clarifications", [])],
    }


# ---- 節點 ----


def route_start(state: RequirementState) -> str:
    return "resume" if state.get("checkpoint") else "context"


async def _load_inputs(
    rt: AgentRuntime,
) -> tuple[list[ConversationMessage], list[AttachmentInput], ProjectContext]:
    messages = await rt.load_messages()
    attachments = await rt.load_attachments()
    if not any(m.role == "user" and m.content.strip() for m in messages) and not attachments:
        raise AgentError("AI_EMPTY_REQUEST", "對話裡沒有可以分析的需求內容，請先描述想要的系統")
    return messages, attachments, await rt.load_project_context()


async def load_context(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    rt = runtime.context.runtime
    await _step(rt, "context", "started")
    messages, attachments, project = await _load_inputs(rt)
    await _step(
        rt,
        "context",
        "completed",
        messages=len(messages),
        attachments=len(attachments),
        summary=bool(project.summary),
        documents=len(project.documents),
        previous_version=project.previous_version,
    )
    return {
        "messages": messages,
        "attachments": attachments,
        "project": project,
        "summary": project.summary,
        "clarifications": [],
    }


async def recognize_attachments(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    rt = runtime.context.runtime
    await _step(rt, "vision", "started")
    texts = [await read_attachment_text(rt, a) for a in state.get("attachments", [])]
    await _step(rt, "vision", "completed", recognized=sum(1 for t in texts if t.recognized))
    return {"texts": texts}


async def resume_from_checkpoint(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """等待釐清後接續：附件文字從 checkpoint 還原，只處理回覆時新附上的附件。"""
    rt = runtime.context.runtime
    checkpoint = state.get("checkpoint") or {}
    await _step(rt, "context", "started", resumed=True)
    messages, attachments, project = await _load_inputs(rt)
    saved = {raw.get("attachment_id"): raw for raw in checkpoint.get("texts", [])}
    texts: list[AttachmentText] = []
    new_attachments = 0
    for attachment in attachments:
        raw = saved.get(str(attachment.id))
        if raw is None:
            new_attachments += 1
            texts.append(await read_attachment_text(rt, attachment))
            continue
        texts.append(
            AttachmentText(
                attachment,
                raw.get("text"),
                recognized=bool(raw.get("recognized")),
                note=raw.get("note"),
            )
        )
    clarifications = _clarifications_from(checkpoint)
    await _step(
        rt,
        "context",
        "completed",
        resumed=True,
        messages=len(messages),
        new_attachments=new_attachments,
        clarifications=len(clarifications),
    )
    return {
        "messages": messages,
        "attachments": attachments,
        "texts": texts,
        "project": project,
        "summary": project.summary,
        "clarifications": clarifications,
    }


def _validation_summary(exc: ValidationError, tool: str) -> str:
    lines = [
        f"- {'.'.join(str(p) for p in error['loc'])}：{error['msg']}"
        for error in exc.errors()[:_ERROR_DETAIL_LIMIT]
    ]
    return f"提交的內容不完整或格式不符，請修正後重新呼叫 {tool}：\n" + "\n".join(lines)


def _assistant_turn(response: GatewayResponse) -> Message:
    content: list[ContentBlock] = [*response.content]
    return Message(role="assistant", content=content)


def _truncated() -> AgentError:
    return AgentError(
        "AI_OUTPUT_TRUNCATED",
        "需求內容太多，模型回覆在完成前就達到長度上限；請把需求拆成較小的範圍再送出",
    )


def _tool_feedback(calls: list[ToolCall], chosen: ToolCall | None, feedback: str) -> Message:
    """每個 tool_use 都要有對應的 tool_result：選中的那個回饋錯誤原因，其餘提醒用哪個工具。"""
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


def _can_ask(state: RequirementState) -> bool:
    return len(state.get("clarifications", [])) < MAX_CLARIFICATION_ROUNDS


async def _resummarize(
    rt: AgentRuntime, state: RequirementState, assembled: AssembledPrompt
) -> str | None:
    """上下文超過上限：把截掉的舊訊息併進專案摘要（模型呼叫），失敗時沿用舊摘要。"""
    project = state["project"]
    await rt.log(
        "context",
        step="generate",
        action="resummarize",
        dropped_messages=len(assembled.dropped_messages),
        token_estimate=assembled.token_estimate,
        max_tokens=project.limits.max_tokens,
    )
    request = build_summary_request(
        current_summary=state.get("summary"),
        documents=[*project.documents, *project.previous],
        messages=assembled.dropped_messages,
        limits=project.limits,
        note=(
            "上面的對話內容是因為上下文長度限制、這次無法直接交給 AI 的較舊訊息，"
            "請把其中的需求重點併進專案摘要。"
        ),
    )
    try:
        response = await rt.complete(request, step=RESUMMARIZE_STEP)
    except GatewayError as exc:
        await rt.log("warning", step=RESUMMARIZE_STEP, reason="resummarize_failed", code=exc.code)
        return state.get("summary")
    summary, tokens = clean_summary(response.text, project.limits)
    if not summary:
        return state.get("summary")
    await rt.save_project_summary(summary, tokens)
    return summary


async def _assemble(rt: AgentRuntime, state: RequirementState) -> tuple[str, str | None]:
    """組裝 user prompt；超過上限時先截舊訊息，有截（或仍超過）就重摘要再組一次。"""
    project = state["project"]
    reminder = CHOOSE_TOOL_REMINDER if _can_ask(state) else CALL_TOOL_REMINDER

    def build(summary: str | None, chars: int) -> AssembledPrompt:
        return assemble_user_prompt(
            state.get("messages", []),
            state.get("texts", []),
            summary=summary,
            documents=project.documents,
            previous=project.previous,
            clarifications=state.get("clarifications", []),
            limits=project.limits,
            document_chars=chars,
            reminder=reminder,
        )

    summary = state.get("summary")
    assembled = build(summary, MAX_DOCUMENT_CHARS)
    if assembled.needs_resummarize:
        summary = await _resummarize(rt, state, assembled)
        chars = MAX_DOCUMENT_CHARS
        assembled = build(summary, chars)
        while assembled.over_limit and chars > MIN_DOCUMENT_CHARS:
            chars = max(chars // 2, MIN_DOCUMENT_CHARS)
            assembled = build(summary, chars)
    await rt.log(
        "context",
        step="generate",
        token_estimate=assembled.token_estimate,
        messages=assembled.included_messages,
        dropped_messages=len(assembled.dropped_messages),
        over_limit=assembled.over_limit,
    )
    return assembled.text, summary


async def generate_documents(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """模型選一個工具：`submit_requirements`（產出文件）或 `ask_clarification`（提問）。

    沒呼叫工具或內容不合格時把原因回給模型再交一次（最多 3 次）；多輪時 assistant 的 content
    （含 thinking 區塊）原樣帶回，每個 tool_use 都要有對應的 tool_result。
    釐清已問滿 `MAX_CLARIFICATION_ROUNDS` 輪時只給 `submit_requirements` 並強制呼叫。
    """
    rt = runtime.context.runtime
    await _step(rt, "generate", "started")
    prompt, summary = await _assemble(rt, state)
    can_ask = _can_ask(state)
    has_previous = bool(state["project"].previous)
    if can_ask:
        tools = [SUBMIT_REQUIREMENTS_TOOL, ASK_CLARIFICATION_TOOL]
        choice = ToolChoice(type="any")
        reminder = CHOOSE_TOOL_REMINDER
    else:
        tools = [SUBMIT_REQUIREMENTS_TOOL]
        choice = ToolChoice(type="tool", name=SUBMIT_TOOL_NAME)
        reminder = CALL_TOOL_REMINDER
    conversation: list[Message] = [Message(role="user", content=prompt)]
    for attempt in range(1, MAX_GENERATE_ATTEMPTS + 1):
        response = await rt.stream_complete(
            GatewayRequest(
                system=SYSTEM_PROMPT,
                messages=conversation,
                tools=tools,
                tool_choice=choice,
                max_tokens=GENERATE_MAX_TOKENS,
            ),
            step="generate",
        )
        truncated = response.stop_reason == "max_tokens"
        calls = response.tool_calls
        submit = next((c for c in calls if c.name == SUBMIT_TOOL_NAME), None)
        ask = None
        if submit is None and can_ask:
            ask = next((c for c in calls if c.name == ASK_TOOL_NAME), None)
        chosen = submit or ask
        if chosen is None:
            if truncated:
                raise _truncated()
            await rt.log("warning", step="generate", attempt=attempt, reason="no_tool_call")
            conversation.append(_assistant_turn(response))
            conversation.append(
                _tool_feedback(calls, None, "") if calls else Message(role="user", content=reminder)
            )
            continue
        try:
            if ask is not None:
                clarification = ClarificationRequest.model_validate(ask.input)
                await _step(rt, "generate", "completed", attempts=attempt, clarification=True)
                return {"clarification": clarification, "summary": summary}
            output = RequirementOutput.model_validate(chosen.input)
        except ValidationError as exc:
            if truncated:
                raise _truncated() from None
            await rt.log(
                "warning",
                step="generate",
                attempt=attempt,
                reason="invalid_output",
                tool=chosen.name,
                errors=len(exc.errors()),
            )
            conversation += [
                _assistant_turn(response),
                _tool_feedback(calls, chosen, _validation_summary(exc, chosen.name)),
            ]
            continue
        if not has_previous and output.mode != "new":
            output = output.model_copy(update={"mode": "new"})
        if output.mode == "revision" and not output.change_summary.strip():
            await rt.log(
                "warning", step="generate", attempt=attempt, reason="missing_change_summary"
            )
            conversation += [
                _assistant_turn(response),
                _tool_feedback(
                    calls,
                    chosen,
                    "mode 為 revision 時 change_summary 必填：請依文件與段落說明這版改了什麼，"
                    "並重新呼叫 submit_requirements 提交完整內容。",
                ),
            ]
            continue
        await _step(rt, "generate", "completed", attempts=attempt, mode=output.mode)
        return {"output": output, "summary": summary}
    raise AgentError(
        "AI_INVALID_OUTPUT",
        f"模型連續 {MAX_GENERATE_ATTEMPTS} 次沒有交出完整的需求文件；"
        "請稍後重試，或把需求描述得更具體",
    )


def route_after_generate(state: RequirementState) -> str:
    return "documents" if state.get("output") is not None else "clarify"


def clarification_message(clarification: ClarificationRequest) -> str:
    lines = ["在產出需求文件之前，有幾個關鍵問題需要你先確認："]
    if clarification.reason.strip():
        lines += ["", clarification.reason.strip()]
    lines.append("")
    lines += [f"{i}. {q}" for i, q in enumerate(clarification.questions, start=1)]
    lines += ["", "請直接在這段對話回覆（可以依編號逐題回答），我會接著完成需求文件。"]
    return "\n".join(lines)


async def ask_user(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """把問題寫成 Agent 訊息；checkpoint 記下目前的釐清紀錄，等使用者回覆後從 resume 接續。"""
    rt = runtime.context.runtime
    clarification = state["clarification"]
    await rt.post_message(clarification_message(clarification))
    asked = Clarification(
        questions=tuple(clarification.questions),
        reason=clarification.reason,
        message_index=len(state.get("messages", [])) + 1,
    )
    await rt.log("tool", tool=ASK_TOOL_NAME, questions=len(asked.questions))
    return {"clarifications": [*state.get("clarifications", []), asked]}


def _names(items: list[Any]) -> str:
    return "、".join(str(item.name) for item in items)


def summary_message(
    output: RequirementOutput,
    version: int,
    texts: list[AttachmentText],
    previous_version: int | None = None,
) -> str:
    structured = output.structured
    files = "、".join(DOCUMENT_FILENAMES[t] for t in MARKDOWN_DOCUMENTS)
    if output.mode == "revision":
        since = f"，上一版 v{previous_version}" if previous_version else ""
        first = f"已依你的修改更新需求文件（v{version}{since}）：{files}。"
    else:
        first = f"需求分析完成，已產出 {len(MARKDOWN_DOCUMENTS)} 份文件（v{version}）：{files}。"
    lines = [first]
    if output.mode == "revision" and output.change_summary.strip():
        lines += ["", "這一版改了什麼：", output.change_summary.strip()]
    lines += [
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
    lines += ["", "文件在右欄「產出文件」可以點開預覽，舊版本可以在預覽中切換。"]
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
    previous_version = state["project"].previous_version
    await rt.post_message(
        summary_message(output, version, state.get("texts", []), previous_version)
    )
    await _step(rt, "documents", "completed", version=version, documents=len(documents))
    return {"version": version, "documents": documents}


def _new_documents(output: RequirementOutput, refs: list[DocumentRef]) -> list[ContextDocument]:
    structured = output.structured.model_dump(mode="json")
    return [
        ContextDocument(
            id=ref.id,
            document_type=ref.document_type,
            version=ref.version,
            status="draft",
            content=None
            if ref.document_type == "structured"
            else output.markdown(ref.document_type),
            structured=structured if ref.document_type == "structured" else None,
        )
        for ref in refs
    ]


async def update_project_summary(
    state: RequirementState, runtime: Runtime[RequirementContext]
) -> RequirementState:
    """任務成功後以第二次模型呼叫更新專案摘要；失敗只記警告，不影響任務結果。"""
    rt = runtime.context.runtime
    await _step(rt, SUMMARY_STEP, "started")
    project = state["project"]
    fresh = _new_documents(state["output"], state.get("documents", []))
    confirmed = [d for d in project.documents if d.status == "confirmed"]
    request = build_summary_request(
        current_summary=state.get("summary"),
        documents=[*confirmed, *fresh],
        messages=state.get("messages", []),
        limits=project.limits,
        note=f"本次任務剛產出需求文件 v{state.get('version')}，請據此更新摘要。",
    )
    try:
        response = await rt.complete(request, step=SUMMARY_STEP)
    except GatewayError as exc:
        await rt.log("warning", step=SUMMARY_STEP, reason="summary_failed", code=exc.code)
        await _step(rt, SUMMARY_STEP, "completed", updated=False)
        return {"summary_updated": False}
    summary, tokens = clean_summary(response.text, project.limits)
    if summary:
        await rt.save_project_summary(summary, tokens)
    await _step(rt, SUMMARY_STEP, "completed", updated=bool(summary), token_estimate=tokens)
    return {"summary_updated": bool(summary)}


def build_requirement_graph() -> Any:
    builder = StateGraph(RequirementState, context_schema=RequirementContext)
    builder.add_node("context", load_context)
    builder.add_node("vision", recognize_attachments)
    builder.add_node("resume", resume_from_checkpoint)
    builder.add_node("generate", generate_documents)
    builder.add_node("clarify", ask_user)
    builder.add_node("documents", save_documents)
    builder.add_node(SUMMARY_STEP, update_project_summary)
    builder.add_conditional_edges(START, route_start, ["context", "resume"])
    builder.add_edge("context", "vision")
    builder.add_edge("vision", "generate")
    builder.add_edge("resume", "generate")
    builder.add_conditional_edges("generate", route_after_generate, ["clarify", "documents"])
    builder.add_edge("clarify", END)
    builder.add_edge("documents", SUMMARY_STEP)
    builder.add_edge(SUMMARY_STEP, END)
    return builder.compile()


REQUIREMENT_GRAPH = build_requirement_graph()


async def run_requirement_agent(runtime: AgentRuntime) -> AgentResult:
    checkpoint = await runtime.load_checkpoint()
    initial: RequirementState = {"checkpoint": checkpoint} if checkpoint else {}
    final: RequirementState = await REQUIREMENT_GRAPH.ainvoke(
        initial, context=RequirementContext(runtime=runtime)
    )
    if final.get("output") is None:
        clarification = final["clarification"]
        return AgentResult(
            summary="等待使用者回覆釐清問題",
            waiting_user=True,
            data={
                "questions": list(clarification.questions),
                "reason": clarification.reason,
                "checkpoint": build_checkpoint(final),
            },
        )
    output = final["output"]
    structured = output.structured
    version = final["version"]
    return AgentResult(
        summary=f"已產出需求文件 v{version}",
        data={
            "version": version,
            "mode": output.mode,
            "change_summary": output.change_summary.strip() or None,
            "clarification_rounds": len(final.get("clarifications", [])),
            "project_summary_updated": bool(final.get("summary_updated")),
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
