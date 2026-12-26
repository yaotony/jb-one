"""Requirement Agent 的輸出 schema。

`submit_requirements` 工具（強制呼叫）與驗證用的 Pydantic model。

工具的 JSON Schema 手寫（不用 `$ref`），讓模型看到的結構一目了然；收到後用 Pydantic 驗證，
不合格就把錯誤用 tool_result（is_error）回給模型再交一次。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from jb_one_llm import ToolDefinition

SUBMIT_TOOL_NAME = "submit_requirements"
ASK_TOOL_NAME = "ask_clarification"
ANSWER_TOOL_NAME = "answer_question"
MAX_CLARIFICATION_QUESTIONS = 5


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


_CITED_SOURCES = {
    "type": "array",
    "items": {"type": "string"},
    "description": (
        "實際引用的知識庫來源編號（例如 K1），只能填「知識庫檢索結果」裡出現過的編號；"
        "沒有引用或沒有檢索結果時給空陣列，不要自己編造來源"
    ),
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
            "mode": {
                "type": "string",
                "enum": ["new", "revision"],
                "description": "new＝新需求；revision＝依使用者的修改指令更新本對話目前的文件"
                "（沒有目前的文件時一律 new）",
            },
            "change_summary": {
                "type": "string",
                "description": (
                    "mode=revision 時必填：依文件與段落列出這版改了什麼（新增／修改／刪除）"
                ),
            },
            "cited_sources": _CITED_SOURCES,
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


ASK_CLARIFICATION_TOOL = ToolDefinition(
    name=ASK_TOOL_NAME,
    description=(
        "需求缺少關鍵資訊、無法合理產出文件時，向使用者提出釐清問題（最多 5 題）。"
        "提出後會等使用者回覆再繼續；能用一般企業慣例補上的細節不要問。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": MAX_CLARIFICATION_QUESTIONS,
                "description": "要問使用者的問題，每題一句、可以直接回答",
            },
            "reason": {"type": "string", "description": "為什麼需要先釐清這些問題"},
        },
        "required": ["questions", "reason"],
    },
)


ANSWER_QUESTION_TOOL = ToolDefinition(
    name=ANSWER_TOOL_NAME,
    description=(
        "使用者只是在詢問公司規定、流程等問題、並沒有要建立或修改系統時，依「知識庫檢索結果」回答。"
        "只能根據檢索結果作答；檢索結果沒有答案時 answerable 填 false，不要憑印象回答。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "answerable": {
                "type": "boolean",
                "description": "檢索結果足以回答問題時 true；沒有相關內容或不足以回答時 false",
            },
            "answer": {
                "type": "string",
                "description": "用繁體中文回答，引用處標注來源編號，例如「…上限 2,500 元 [K1]」",
            },
            "cited_sources": _CITED_SOURCES,
        },
        "required": ["answerable", "answer", "cited_sources"],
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


class Citation(BaseModel):
    """產出文件引用的知識庫來源（由程式依 `cited_sources` 與檢索結果產生，不是模型自己寫的）。"""

    document_id: str
    chunk_id: str
    title: str


class StructuredRequirements(_Lenient):
    summary: str = ""
    modules: list[ModuleItem] = Field(min_length=1)
    roles: list[RoleItem] = Field(min_length=1)
    processes: list[ProcessItem] = Field(default_factory=list)
    entities: list[EntityItem] = Field(default_factory=list)
    open_issues: list[OpenIssue] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class ClarificationRequest(BaseModel):
    questions: list[str] = Field(min_length=1, max_length=MAX_CLARIFICATION_QUESTIONS)
    reason: str = ""

    @field_validator("questions")
    @classmethod
    def _questions_not_blank(cls, value: list[str]) -> list[str]:
        cleaned = [q.strip() for q in value]
        if any(not q for q in cleaned):
            raise ValueError("問題不可空白")
        return cleaned


class RequirementOutput(BaseModel):
    mode: Literal["new", "revision"] = "new"
    change_summary: str = ""
    prd: str
    srs: str
    user_stories: str
    acceptance_criteria: str
    business_rules: str
    cited_sources: list[str] = Field(default_factory=list)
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


class AnswerOutput(BaseModel):
    answerable: bool
    answer: str = ""
    cited_sources: list[str] = Field(default_factory=list)
