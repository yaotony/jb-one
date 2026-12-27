"""A08 自動化流程（P6-g2 #72）：`submit_automation_flows` 的輸入。

模型交的是**流程規格**（觸發、節點圖、收件人規則、需要的外部連線、需人工提供的項目），不是 n8n
的 workflow JSON：節點型別限定在 `catalog.AGENT_NODE_TYPES`，參數只寫語意（收件人規則、報表代碼、
等待時間…），平台的固定參數、觸發節點與回報節點由 `compile.py` 補上。
結構由 Pydantic 驗（工具的 input_schema 由這裡產生）；引用與白名單由 `validate.flow_issues` 驗。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from jb_one_agents.agents.generation.fragments import FragmentModel, tool_schema
from jb_one_llm import ToolDefinition

SUBMIT_AUTOMATION_TOOL_NAME = "submit_automation_flows"
CODE_PATTERN = r"^[a-z][a-z0-9_]*$"
MAX_FLOWS = 20
MAX_NODES = 30


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ConnectionNeed(_Model):
    key: str = Field(
        pattern=CODE_PATTERN, max_length=40, description="連線代碼（小寫英文），節點用它引用"
    )
    type: Literal["smtp", "teams_webhook", "http"] = Field(
        description="smtp＝寄 Email、teams_webhook＝送 Teams 頻道、http＝呼叫外部 HTTP API"
    )
    purpose: str = Field(min_length=1, max_length=200, description="這條連線用來做什麼（繁體中文）")


class ManualInput(_Model):
    item: str = Field(min_length=1, max_length=200, description="需要人工提供或確認的項目")
    reason: str | None = Field(default=None, max_length=300, description="為什麼需要")


class FlowTrigger(_Model):
    event_type: str = Field(description="觸發事件型別（只能用 user prompt 列出的事件型別）")
    entity: str | None = Field(
        default=None,
        description="record.*／approval.* 事件必填：只處理這個實體的事件（DSL 的實體代碼）",
    )
    cron: str | None = Field(
        default=None,
        description="schedule.tick 必填：5 欄位 cron（分 時 日 月 週，Asia/Taipei），其他事件不填",
    )
    environment: Literal["production", "test"] = Field(
        default="production",
        description="只處理哪個環境的應用事件，也是應用角色與報表匯出用的環境；預設正式環境",
    )


class FlowNode(_Model):
    name: str = Field(min_length=1, max_length=60, description="節點名稱（繁體中文，流程內不重複）")
    type: str = Field(description="節點型別（只能用 system prompt 列出的六種）")
    after: str | None = Field(
        default=None,
        description="接在哪個節點後面（節點名稱，或 trigger＝觸發）；不填＝接在上一個節點後面"
        "（第一個節點接在觸發後面）",
    )
    branch: Literal["true", "false"] | None = Field(
        default=None, description="after 是 IF 節點時必填：接在條件成立（true）或不成立（false）"
    )
    parameters: dict[str, Any] = Field(
        default_factory=dict, description="節點參數（依型別，見 system prompt 的節點目錄）"
    )


class FlowSpec(_Model):
    key: str = Field(
        pattern=CODE_PATTERN,
        max_length=64,
        description="流程代碼（小寫英文）；修改時沿用上一版的 key，平台依它產新版本",
    )
    name: str = Field(min_length=1, max_length=100, description="流程名稱（繁體中文）")
    description: str = Field(
        min_length=1, max_length=1000, description="給 Project Owner 看的摘要：何時觸發、做什麼"
    )
    trigger: FlowTrigger
    connections: list[ConnectionNeed] = Field(
        default_factory=list, description="這條流程需要的外部連線（送 Email、Teams、呼叫 API）"
    )
    nodes: list[FlowNode] = Field(min_length=1, max_length=MAX_NODES)
    manual_inputs: list[ManualInput] = Field(
        default_factory=list,
        description="外部連線以外、需要人工提供或確認的事項（例如外部 API 的路徑與欄位對照）",
    )


class AutomationFragment(FragmentModel):
    flows: list[FlowSpec] = Field(
        max_length=MAX_FLOWS,
        description="自動化流程清單；需求沒有通知、排程、串接或報表寄送時給空陣列",
    )


SUBMIT_AUTOMATION_TOOL = ToolDefinition(
    name=SUBMIT_AUTOMATION_TOOL_NAME,
    description=(
        "提交自動化流程：每條流程的觸發、節點圖（收件人、送 Email／Teams、呼叫外部連線、匯出報表、"
        "等待、條件）、需要的外部連線與需人工提供的項目。沒有自動化需求時 flows 給空陣列。"
    ),
    input_schema=tool_schema(AutomationFragment),
)
