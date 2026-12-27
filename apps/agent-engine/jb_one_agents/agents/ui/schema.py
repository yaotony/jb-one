"""A04 UI 片段（#86）：`submit_pages` 的輸入（DSL 的 pages、dashboards）。

P6-g2 #72 起加上 reports（報表頁與報表 widget 引用的報表定義）。
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from jb_one_agents.agents.generation.fragments import FragmentModel, tool_schema
from jb_one_llm import ToolDefinition

SUBMIT_PAGES_TOOL_NAME = "submit_pages"


class PagesFragment(FragmentModel):
    pages: list[dict[str, Any]] = Field(
        min_length=1,
        description="DSL pages 段落（Page[]）：list／form／detail／dashboard 頁；"
        "結構用 read_dsl_schema（section=pages、conditions）查",
    )
    dashboards: list[dict[str, Any]] = Field(
        description="DSL dashboards 段落（Dashboard[]）：dashboard 頁引用的 Dashboard 與 widgets；"
        "結構用 read_dsl_schema（section=dashboards）查",
    )
    reports: list[dict[str, Any]] = Field(
        default_factory=list,
        description="DSL reports 段落（Report[]）：report 頁與 report widget 引用的報表；"
        "需求沒有報表就給空陣列。結構用 read_dsl_schema（section=reports）查",
    )


SUBMIT_PAGES_TOOL = ToolDefinition(
    name=SUBMIT_PAGES_TOOL_NAME,
    description=(
        "提交頁面：列表、表單、明細、儀表板與報表頁面，Dashboard 的數字卡與統計，以及報表定義。"
        "結構用 read_dsl_schema 查（pages、dashboards、reports、conditions）。"
    ),
    input_schema=tool_schema(PagesFragment),
)
