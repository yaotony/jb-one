"""A08 流程片段（#86）：`submit_approvals` 的輸入（DSL 的 approvals 段落）。"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from jb_one_agents.agents.generation.fragments import FragmentModel, tool_schema
from jb_one_llm import ToolDefinition

SUBMIT_APPROVALS_TOOL_NAME = "submit_approvals"


class ApprovalsFragment(FragmentModel):
    approvals: list[dict[str, Any]] = Field(
        description="DSL approvals 段落（Approval[]）：每個有簽核流程的實體一筆"
        "（狀態機、動作、簽核步驟）；"
        "沒有簽核需求就給空陣列。結構用 read_dsl_schema（section=approvals、conditions）查",
    )


SUBMIT_APPROVALS_TOOL = ToolDefinition(
    name=SUBMIT_APPROVALS_TOOL_NAME,
    description=(
        "提交簽核流程：每個有流程的實體的狀態、動作（transition）、簽核步驟與退回規則。"
        "沒有簽核需求時 approvals 給空陣列。結構用 read_dsl_schema 查（approvals、conditions）。"
    ),
    input_schema=tool_schema(ApprovalsFragment),
)
