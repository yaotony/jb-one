"""任務樹的階段定義（Orchestrator 依此建立子任務）。

Phase 4（#52）的階段表：

    需求分析（A02）→ 架構設計（A03）→ 資料庫設計（A05）→ 後端（A06）→ 前端（A07）
    → 建置與檢查（A11）→ 測試環境部署（A11）

階段分三種（`StageKind`）：

- `agent`：已實作、worker 會執行（需求分析、架構設計）。建立時 `queued`。
- `code`：程式碼階段。建立時 `queued`（資料庫的 `implemented`＝true），架構設計產出的服務合約
  沒有任何服務時由 worker 改成 `skipped`；有服務時合約確認後維持 `queued`，由 P4-e（#53）之後
  的票接手執行。這一版 worker 不會執行它們。
- 不在階段表上的佔位（`DEFERRED_STAGES`）：UI 生成、流程、測試、安全檢查。新任務樹不再建立，
  但保留 key 與名稱，舊任務樹（Phase 2 建立的 `not_implemented` 子任務）照樣能顯示；
  UI／流程由 Phase 3（#86）接回，測試／安全檢查在 Phase 5。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ORCHESTRATOR_CODE = "A01"

StageKind = Literal["agent", "code", "deferred"]


@dataclass(frozen=True)
class StageDefinition:
    key: str
    agent_code: str
    name: str
    kind: StageKind
    # 給畫面的補充說明（佔位階段屬於哪個 Phase）
    note: str | None = None

    @property
    def implemented(self) -> bool:
        """任務樹上的 `implemented` 欄位：agent 與 code 階段都是 true（會參與流程）。"""
        return self.kind != "deferred"

    @property
    def runnable(self) -> bool:
        """worker 這一版會執行的階段（Agent 已實作）。"""
        return self.kind == "agent"


STAGES: tuple[StageDefinition, ...] = (
    StageDefinition("requirement", "A02", "需求分析", "agent"),
    StageDefinition("architecture", "A03", "架構設計", "agent"),
    StageDefinition("database", "A05", "資料庫設計", "code"),
    StageDefinition("backend", "A06", "後端", "code"),
    StageDefinition("frontend", "A07", "前端", "code"),
    StageDefinition("build", "A11", "建置與檢查", "code"),
    StageDefinition("deployment", "A11", "測試環境部署", "code"),
)

# 不在新任務樹上的佔位：保留 key 與名稱，舊任務樹與畫面的狀態對應仍查得到
DEFERRED_STAGES: tuple[StageDefinition, ...] = (
    StageDefinition("ui", "A04", "UI 生成", "deferred", note="Phase 3 起提供"),
    StageDefinition("workflow", "A08", "流程", "deferred", note="Phase 3 起提供"),
    StageDefinition("testing", "A09", "測試", "deferred", note="Phase 5 起提供"),
    StageDefinition("security", "A10", "安全檢查", "deferred", note="Phase 5 起提供"),
)

# 架構設計之後、依服務合約決定要不要執行的程式碼階段
CODE_STAGE_KEYS: frozenset[str] = frozenset(s.key for s in STAGES if s.kind == "code")

STAGES_BY_KEY: dict[str, StageDefinition] = {
    stage.key: stage for stage in (*STAGES, *DEFERRED_STAGES)
}
