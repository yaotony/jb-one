"""寫程式的工具迴圈（A05／A06／A07 共用，#53）。

模型每一輪必須呼叫工具（`tool_choice=any`）：讀 repo、讀合約／DSL／建置結果、寫檔，做完呼叫
`submit_work`（結構化輸出，帶一段摘要）結束。工具的執行一律經 `CodeTools`（分支與路徑限制、
每次呼叫寫 `agent_executions.log`）；工具失敗（含越權被拒）以 `tool_result(is_error)` 回給模型。

終止條件（都寫在程式碼，不靠模型自律）：
- 呼叫 `submit_work`（`require_write=True` 時這次迴圈至少要成功寫入一次，否則退回要求先寫）；
- 超過 `CodeRuntime.max_turns` 輪 → `AgentError("AI_CODE_TURNS_EXCEEDED")`；
- 模型回覆被長度截斷且沒有工具呼叫 → `AgentError("AI_OUTPUT_TRUNCATED")`；
- Token 預算、取消由 runtime 在每次模型呼叫前檢查（`BudgetExceededError`、取消例外）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jb_one_agents.agents.base import AgentError
from jb_one_agents.agents.code.ports import CodeRuntime
from jb_one_agents.tools.code import CodeTools, ToolError, model_tool_definitions
from jb_one_llm import (
    GatewayRequest,
    GatewayResponse,
    Message,
    ToolChoice,
    ToolDefinition,
    ToolResultBlock,
)
from jb_one_llm.types import ContentBlock

SUBMIT_WORK_TOOL_NAME = "submit_work"
LOOP_MAX_TOKENS = 16_000
_REMINDER = "請用工具完成工作；做完時呼叫 submit_work 並附上這次改了什麼的摘要。"
_NO_WRITE = (
    "還沒有用 repo_write_files 寫入任何檔案。請先把需要的程式碼寫進 feature branch，"
    "再呼叫 submit_work。"
)

SUBMIT_WORK_TOOL = ToolDefinition(
    name=SUBMIT_WORK_TOOL_NAME,
    description="這次的工作做完時呼叫：附上改了什麼的摘要（給 Owner 與下一個 Agent 看）。",
    input_schema={
        "type": "object",
        "properties": {
            "summary": {"type": "string", "minLength": 1, "maxLength": 2000},
        },
        "required": ["summary"],
        "additionalProperties": False,
    },
)


@dataclass(frozen=True)
class LoopResult:
    summary: str
    turns: int
    writes: int


def _assistant_turn(response: GatewayResponse) -> Message:
    content: list[ContentBlock] = [*response.content]
    return Message(role="assistant", content=content)


def _summary_of(arguments: dict[str, Any]) -> str:
    value = arguments.get("summary")
    return value.strip()[:2000] if isinstance(value, str) and value.strip() else "（沒有摘要）"


async def run_tool_loop(
    rt: CodeRuntime,
    tools: CodeTools,
    *,
    system: str,
    instruction: str,
    step: str,
    require_write: bool = True,
) -> LoopResult:
    service = tools.scope.service
    definitions = [*model_tool_definitions(tools.scope.allowed), SUBMIT_WORK_TOOL]
    conversation: list[Message] = [Message(role="user", content=instruction)]
    writes_before = tools.writes
    max_turns = max(rt.max_turns, 1)
    await rt.log("step", step=step, status="started", service=service)
    for turn in range(1, max_turns + 1):
        response = await rt.stream_complete(
            GatewayRequest(
                system=system,
                messages=conversation,
                tools=definitions,
                tool_choice=ToolChoice(type="any"),
                max_tokens=LOOP_MAX_TOKENS,
            ),
            step=step,
            service=service,
        )
        calls = response.tool_calls
        if not calls:
            if response.stop_reason == "max_tokens":
                raise AgentError(
                    "AI_OUTPUT_TRUNCATED",
                    f"{service}：模型回覆在呼叫工具前就達到長度上限，請把服務拆小後重新執行",
                )
            await rt.log("warning", step=step, service=service, turn=turn, reason="no_tool_call")
            conversation += [_assistant_turn(response), Message(role="user", content=_REMINDER)]
            continue
        results: dict[str, ToolResultBlock] = {}
        submit = None
        for call in calls:
            if call.name == SUBMIT_WORK_TOOL_NAME:
                submit = call
                continue
            try:
                text = await tools.call_model_tool(call.name, call.input)
                results[call.id] = ToolResultBlock(tool_use_id=call.id, content=text)
            except ToolError as exc:
                results[call.id] = ToolResultBlock(
                    tool_use_id=call.id, content=exc.message, is_error=True
                )
        finished: str | None = None
        if submit is not None:
            if require_write and tools.writes == writes_before:
                results[submit.id] = ToolResultBlock(
                    tool_use_id=submit.id, content=_NO_WRITE, is_error=True
                )
                await rt.log("warning", step=step, service=service, turn=turn, reason="no_write")
            else:
                finished = _summary_of(submit.input)
                results[submit.id] = ToolResultBlock(tool_use_id=submit.id, content="已收到")
        conversation += [
            _assistant_turn(response),
            Message(role="user", content=[results[c.id] for c in calls]),
        ]
        if finished is not None:
            writes = tools.writes - writes_before
            await rt.log(
                "step", step=step, status="completed", service=service, turns=turn, writes=writes
            )
            return LoopResult(finished, turn, writes)
    raise AgentError(
        "AI_CODE_TURNS_EXCEEDED",
        f"{service}：模型在 {max_turns} 輪內沒有完成（沒有呼叫 submit_work），已停止",
    )
