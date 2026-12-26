"""A05 資料模型片段（#86）：`submit_data_model` 的輸入（DSL 的 entities、permissions 段落）。"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from jb_one_agents.agents.generation.fragments import FragmentModel, tool_schema
from jb_one_llm import ToolDefinition

SUBMIT_DATA_MODEL_TOOL_NAME = "submit_data_model"


class DataModelFragment(FragmentModel):
    entities: list[dict[str, Any]] = Field(
        min_length=1,
        description="DSL entities 段落（Entity[]）；"
        "結構用 read_dsl_schema（section=entities、fields）查",
    )
    permissions: list[dict[str, Any]] = Field(
        description="DSL permissions 段落（Permission[]）：角色對實體的動作與資料列範圍；"
        "結構用 read_dsl_schema（section=permissions）查",
    )


SUBMIT_DATA_MODEL_TOOL = ToolDefinition(
    name=SUBMIT_DATA_MODEL_TOOL_NAME,
    description=(
        "提交資料模型：實體（欄位、驗證、參照、索引）與各角色的權限。"
        "結構用 read_dsl_schema 查（entities、fields、permissions、conditions）。"
    ),
    input_schema=tool_schema(DataModelFragment),
)
