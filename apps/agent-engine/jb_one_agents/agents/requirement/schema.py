"""Requirement Agent 的輸出 schema。

`submit_requirements` 工具（強制呼叫）與驗證用的 Pydantic model。

工具的 JSON Schema 手寫（不用 `$ref`），讓模型看到的結構一目了然；收到後用 Pydantic 驗證，
不合格就把錯誤用 tool_result（is_error）回給模型再交一次。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from jb_one_llm import ToolDefinition

SUBMIT_TOOL_NAME = "submit_requirements"


def _string_list(description: str) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}, "description": description}


_MODULE = {
    "type": "object",
    "properties": {
        "code": {"type": "string", "description": "小寫英文與底線"},
        "name": {"type": "string"},
        "description": {"type": "string"},
        "features": _string_list("功能清單"),
    },
    "required": ["code", "name"],
}
_ROLE = {
    "type": "object",
    "properties": {
        "code": {"type": "string"},
        "name": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": ["code", "name"],
}
_PROCESS = {
    "type": "object",
    "properties": {
        "code": {"type": "string"},
        "name": {"type": "string"},
        "module": {"type": "string", "description": "所屬模組代碼"},
        "roles": _string_list("參與角色代碼"),
        "steps": _string_list("依序的步驟"),
    },
    "required": ["code", "name", "steps"],
}
_FIELD = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "label": {"type": "string"},
        "type": {"type": "string", "description": "string、text、integer、decimal、date、…"},
        "required": {"type": "boolean"},
        "description": {"type": "string"},
    },
    "required": ["name", "type"],
}
_ENTITY = {
    "type": "object",
    "properties": {
        "code": {"type": "string"},
        "name": {"type": "string"},
        "description": {"type": "string"},
        "fields": {"type": "array", "items": _FIELD},
    },
    "required": ["code", "name"],
}
_OPEN_ISSUE = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "要問使用者的問題"},
        "reason": {"type": "string", "description": "為什麼需要確認"},
    },
    "required": ["question"],
}
_CONFLICT = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "items": _string_list("互相衝突的需求"),
    },
    "required": ["description"],
}


def _markdown(filename: str) -> dict[str, Any]:
    return {"type": "string", "description": f"{filename} 的完整 Markdown 內容"}


SUBMIT_REQUIREMENTS_TOOL = ToolDefinition(
    name=SUBMIT_TOOL_NAME,
    description="提交需求分析結果：五份 Markdown 文件與結構化資料（一次提交全部）。",
    input_schema={
        "type": "object",
        "properties": {
            "prd": _markdown("PRD.md"),
            "srs": _markdown("SRS.md"),
            "user_stories": _markdown("USER_STORIES.md"),
            "acceptance_criteria": _markdown("ACCEPTANCE_CRITERIA.md"),
            "business_rules": _markdown("BUSINESS_RULES.md"),
            "structured": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "一兩句話的系統摘要"},
                    "modules": {"type": "array", "items": _MODULE},
                    "roles": {"type": "array", "items": _ROLE},
                    "processes": {"type": "array", "items": _PROCESS},
                    "entities": {"type": "array", "items": _ENTITY},
                    "open_issues": {"type": "array", "items": _OPEN_ISSUE},
                    "conflicts": {"type": "array", "items": _CONFLICT},
                },
                "required": [
                    "modules",
                    "roles",
                    "processes",
                    "entities",
                    "open_issues",
                    "conflicts",
                ],
            },
        },
        "required": [
            "prd",
            "srs",
            "user_stories",
            "acceptance_criteria",
            "business_rules",
            "structured",
        ],
    },
)


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="allow")


class ModuleItem(_Lenient):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    features: list[str] = Field(default_factory=list)


class RoleItem(_Lenient):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = ""


class ProcessItem(_Lenient):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    module: str | None = None
    roles: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)


class FieldItem(_Lenient):
    name: str = Field(min_length=1)
    label: str | None = None
    type: str = "string"
    required: bool = False
    description: str = ""


class EntityItem(_Lenient):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    fields: list[FieldItem] = Field(default_factory=list)


class OpenIssue(_Lenient):
    question: str = Field(min_length=1)
    reason: str = ""


class Conflict(_Lenient):
    description: str = Field(min_length=1)
    items: list[str] = Field(default_factory=list)


class StructuredRequirements(_Lenient):
    summary: str = ""
    modules: list[ModuleItem] = Field(min_length=1)
    roles: list[RoleItem] = Field(min_length=1)
    processes: list[ProcessItem] = Field(default_factory=list)
    entities: list[EntityItem] = Field(default_factory=list)
    open_issues: list[OpenIssue] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)


class RequirementOutput(BaseModel):
    prd: str
    srs: str
    user_stories: str
    acceptance_criteria: str
    business_rules: str
    structured: StructuredRequirements

    @field_validator("prd", "srs", "user_stories", "acceptance_criteria", "business_rules")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("文件內容不可空白")
        return value

    def markdown(self, document_type: str) -> str:
        value = getattr(self, document_type)
        assert isinstance(value, str)  # noqa: S101 - 只會傳 MARKDOWN_DOCUMENTS
        return value
