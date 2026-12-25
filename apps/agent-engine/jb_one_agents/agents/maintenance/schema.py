"""Maintenance Agent 的輸出 schema（`submit_diagnosis` 工具與驗證用的 Pydantic model）。

寫進 `incidents.diagnosis` 的完整報告（`MaintenanceReport`）：

```json
{
  "version": 1,
  "status": "completed" | "incomplete",
  "task_id": "…", "updated_at": "…",
  "diagnosis": {"category", "root_cause", "evidence": [{"source", "detail"}], "impact",
                "confidence": 0~1, "summary"},
  "decision": "remediate" | "manual" | "needs_data",
  "needs_data_reason": "…" | null,
  "recommended_actions": [{"action_code" | null, "target" | null, "reason", "manual_steps": []}],
  "executed_actions": [{"remediation_id", "action_code", "target", "status", "triggered_by",
                        "summary", "finished_at"}],
  "auto_remediation": "executed" | "paused" | "not_applicable" | null,
  "incomplete_reason": "…" | null
}
```

前端型別在 `packages/shared-types/src/incidents.ts`（`IncidentDiagnosis`），兩邊要一起改。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from jb_one_llm import ToolDefinition

SUBMIT_DIAGNOSIS_TOOL_NAME = "submit_diagnosis"
REPORT_VERSION = 1
MAX_EVIDENCE = 10
MAX_ACTIONS = 5
MAX_STEPS = 10

Category = Literal["platform", "application", "data", "external"]
Decision = Literal["remediate", "manual", "needs_data"]
EvidenceSource = Literal["logs", "metrics", "tasks", "deployments", "incident"]
AutoRemediation = Literal["executed", "paused", "not_applicable"]

CATEGORY_LABELS: dict[str, str] = {
    "platform": "平台",
    "application": "應用",
    "data": "資料",
    "external": "外部",
}
DECISION_LABELS: dict[str, str] = {
    "remediate": "執行白名單修復",
    "manual": "建議人工處置",
    "needs_data": "需要看實際資料",
}


class Evidence(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source: EvidenceSource
    detail: str = Field(min_length=1, max_length=1000)


class Diagnosis(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: Category
    root_cause: str = Field(min_length=1, max_length=2000)
    evidence: list[Evidence] = Field(min_length=1, max_length=MAX_EVIDENCE)
    impact: str = Field(min_length=1, max_length=1000)
    confidence: float = Field(ge=0, le=1)
    summary: str = Field(min_length=1, max_length=500)


class RecommendedAction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action_code: str | None = Field(default=None, max_length=100)
    target: str | None = Field(default=None, max_length=255)
    reason: str = Field(min_length=1, max_length=1000)
    manual_steps: list[str] = Field(default_factory=list, max_length=MAX_STEPS)

    @field_validator("action_code", "target")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        return value.strip() or None if isinstance(value, str) else value

    @model_validator(mode="after")
    def _code_or_steps(self) -> RecommendedAction:
        if self.action_code is None and not [s for s in self.manual_steps if s.strip()]:
            raise ValueError(
                "每個建議處置要有 action_code（白名單動作）或 manual_steps（人工步驟）"
            )
        return self


class DiagnosisSubmission(BaseModel):
    """模型呼叫 `submit_diagnosis` 的輸入。"""

    model_config = ConfigDict(extra="ignore")

    diagnosis: Diagnosis
    decision: Decision
    needs_data_reason: str | None = Field(default=None, max_length=1000)
    recommended_actions: list[RecommendedAction] = Field(
        default_factory=list, max_length=MAX_ACTIONS
    )

    @model_validator(mode="after")
    def _consistent(self) -> DiagnosisSubmission:
        if self.decision == "needs_data" and not (self.needs_data_reason or "").strip():
            raise ValueError(
                "decision 為 needs_data 時要填 needs_data_reason（為什麼要看實際資料）"
            )
        if self.decision == "remediate" and not any(
            a.action_code for a in self.recommended_actions
        ):
            raise ValueError(
                "decision 為 remediate 時 recommended_actions 至少要有一個白名單 action_code"
            )
        if self.decision == "needs_data" and any(a.action_code for a in self.recommended_actions):
            raise ValueError("decision 為 needs_data 時不能建議白名單動作（只能列人工步驟）")
        return self


class ExecutedAction(BaseModel):
    remediation_id: str | None
    action_code: str
    target: str
    status: str
    triggered_by: Literal["agent", "user"]
    summary: str
    finished_at: str | None = None


class MaintenanceReport(BaseModel):
    """寫進 `incidents.diagnosis` 的完整報告。"""

    version: int = REPORT_VERSION
    status: Literal["completed", "incomplete"]
    task_id: str | None = None
    updated_at: str
    diagnosis: Diagnosis | None = None
    decision: Decision | None = None
    needs_data_reason: str | None = None
    recommended_actions: list[RecommendedAction] = Field(default_factory=list)
    executed_actions: list[ExecutedAction] = Field(default_factory=list)
    auto_remediation: AutoRemediation | None = None
    incomplete_reason: str | None = None


_EVIDENCE = {
    "type": "object",
    "properties": {
        "source": {
            "type": "string",
            "enum": ["logs", "metrics", "tasks", "deployments", "incident"],
            "description": "證據來源",
        },
        "detail": {"type": "string", "description": "看到了什麼（引用具體的日誌、數值、時間）"},
    },
    "required": ["source", "detail"],
}
_ACTION = {
    "type": "object",
    "properties": {
        "action_code": {
            "type": ["string", "null"],
            "description": "白名單動作代碼（只能用清單裡的）；人工處置填 null",
        },
        "target": {"type": ["string", "null"], "description": "動作目標（依動作說明）"},
        "reason": {"type": "string", "description": "為什麼建議這個處置"},
        "manual_steps": {
            "type": "array",
            "items": {"type": "string"},
            "description": "人工處置的步驟或指令（白名單動作可留空）",
        },
    },
    "required": ["reason"],
}

SUBMIT_DIAGNOSIS_TOOL = ToolDefinition(
    name=SUBMIT_DIAGNOSIS_TOOL_NAME,
    description="提交診斷結論與處置決定（一定要呼叫一次才算完成）。",
    input_schema={
        "type": "object",
        "properties": {
            "diagnosis": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["platform", "application", "data", "external"],
                        "description": "平台／應用／資料／外部",
                    },
                    "root_cause": {"type": "string", "description": "根因（人話）"},
                    "evidence": {"type": "array", "items": _EVIDENCE, "minItems": 1},
                    "impact": {"type": "string", "description": "影響範圍"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "summary": {"type": "string", "description": "一句話結論"},
                },
                "required": [
                    "category",
                    "root_cause",
                    "evidence",
                    "impact",
                    "confidence",
                    "summary",
                ],
            },
            "decision": {
                "type": "string",
                "enum": ["remediate", "manual", "needs_data"],
                "description": (
                    "remediate：白名單動作可以處理；manual：建議人工處置；"
                    "needs_data：要看實際（正式）資料才能判斷"
                ),
            },
            "needs_data_reason": {"type": ["string", "null"]},
            "recommended_actions": {"type": "array", "items": _ACTION},
        },
        "required": ["diagnosis", "decision", "recommended_actions"],
    },
)


def report_dict(report: MaintenanceReport) -> dict[str, Any]:
    return report.model_dump(mode="json")
