"""任務樹的階段定義（Orchestrator 依此建立子任務）。

第一版（Phase 2）只有需求分析會執行；其餘階段先列在任務樹上（status `not_implemented`），
畫面才能顯示整條流程（#24 Implementation Decisions「Orchestrator」）。
"""

from __future__ import annotations

from dataclasses import dataclass

ORCHESTRATOR_CODE = "A01"


@dataclass(frozen=True)
class StageDefinition:
    key: str
    agent_code: str
    name: str
    implemented: bool


STAGES: tuple[StageDefinition, ...] = (
    StageDefinition("requirement", "A02", "需求分析", implemented=True),
    StageDefinition("architecture", "A03", "架構設計", implemented=False),
    StageDefinition("database", "A05", "資料庫設計", implemented=False),
    StageDefinition("ui", "A04", "UI 生成", implemented=False),
    StageDefinition("backend", "A06", "後端", implemented=False),
    StageDefinition("frontend", "A07", "前端", implemented=False),
    StageDefinition("workflow", "A08", "流程", implemented=False),
    StageDefinition("testing", "A09", "測試", implemented=False),
    StageDefinition("security", "A10", "安全檢查", implemented=False),
    StageDefinition("deployment", "A11", "部署", implemented=False),
)

STAGES_BY_KEY: dict[str, StageDefinition] = {stage.key: stage for stage in STAGES}
