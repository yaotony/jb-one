"""A03 應用架構片段（#86）：`submit_app_skeleton` 的輸入。

`app`／`roles`／`menu` 是 Application DSL 的段落（結構以 `jb_one_dsl` 驗證為準，模型用
`read_dsl_schema` 查）；`skeleton` 是給 A05、A04、A08 看的規劃（不進最終 DSL）。
`app` 沒有 code：組裝時一律填 `applications.code`。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from jb_one_agents.agents.generation.fragments import FragmentModel, tool_schema
from jb_one_llm import ToolDefinition

SUBMIT_APP_SKELETON_TOOL_NAME = "submit_app_skeleton"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AppInfo(BaseModel):
    # 模型若多寫了 code 直接忽略（組裝時一律用 applications.code）
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100, description="應用名稱（繁體中文）")
    description: str | None = Field(default=None, max_length=1000)


class SkeletonModule(_Model):
    code: str = Field(description="模組代碼：小寫英文、數字與底線")
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    entities: list[str] = Field(default_factory=list, description="這個模組的實體代碼")
    pages: list[str] = Field(default_factory=list, description="這個模組的頁面代碼")


class ApprovalState(_Model):
    code: str = Field(description="狀態代碼：小寫英文、數字與底線")
    name: str = Field(min_length=1, max_length=100)


class SkeletonEntity(_Model):
    code: str
    name: str = Field(min_length=1, max_length=100)
    purpose: str = Field(min_length=1, max_length=500, description="這個實體存什麼、給誰用")
    approval_states: list[ApprovalState] = Field(
        default_factory=list,
        description="簽核流程的狀態（依流程順序，第一個是初始狀態）；空陣列＝這個實體沒有簽核流程",
    )


class SkeletonPage(_Model):
    code: str
    type: Literal["list", "form", "detail", "dashboard", "report"]
    title: str = Field(min_length=1, max_length=100)
    entity: str | None = Field(default=None, description="list／form／detail 頁的實體代碼")
    dashboard: str | None = Field(default=None, description="dashboard 頁的 Dashboard 代碼")
    report: str | None = Field(
        default=None, description="report 頁的報表代碼（報表定義由 UI 階段產生，P6-g2）"
    )
    roles: list[str] = Field(default_factory=list, description="能看到這一頁的角色代碼")


class RowScopeGuide(_Model):
    role: str
    scope: Literal["own", "department", "department_tree", "all"]
    reason: str = Field(min_length=1, max_length=300)


class Skeleton(_Model):
    modules: list[SkeletonModule] = Field(default_factory=list)
    entities: list[SkeletonEntity] = Field(min_length=1)
    pages: list[SkeletonPage] = Field(min_length=1)
    row_scopes: list[RowScopeGuide] = Field(
        default_factory=list, description="各角色的資料列範圍（給資料模型階段的指引）"
    )


class AppSkeletonFragment(FragmentModel):
    app: AppInfo
    roles: list[dict[str, Any]] = Field(
        min_length=1,
        description="DSL roles 段落（Role[]）；結構用 read_dsl_schema（section=roles）查",
    )
    menu: list[dict[str, Any]] = Field(
        description="DSL menu 段落（MenuItem[]）；引用的頁面代碼必須在 skeleton.pages；"
        "結構用 read_dsl_schema（section=menu）查"
    )
    skeleton: Skeleton


SUBMIT_APP_SKELETON_TOOL = ToolDefinition(
    name=SUBMIT_APP_SKELETON_TOOL_NAME,
    description=(
        "提交應用架構：應用名稱、角色、選單，以及模組、實體、頁面與各角色資料列範圍的規劃。"
        "DSL 段落（roles、menu）的結構用 read_dsl_schema 查。"
    ),
    input_schema=tool_schema(AppSkeletonFragment),
)
