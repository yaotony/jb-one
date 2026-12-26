"""任務樹的階段定義（Orchestrator 依此建立子任務）。

階段表（Phase 3 #86 接在 Phase 4 #52、#53 之上）：

    需求分析（A02）─［確認文件閘門］→ 應用架構（A03）→ 資料模型（A05）→ UI 生成（A04）
    → 流程（A08）→ 產生版本與測試部署（平台邏輯）→ 架構設計（A03 服務合約）→ 資料庫設計（A05）
    → 後端（A06）→ 前端（A07）→ 建置與檢查（A11）→ 測試環境部署（A11）

Metadata 階段（#86，`METADATA_STAGE_KEYS`）：需求分析成功後父任務停在
`waiting_user`（`waiting_reason=confirm_documents`），Project Owner 或發起人
確認文件後 `POST /ai/tasks/{id}/continue` 才往下跑（見 `orchestrator/generation.py`）。
四個 DSL 階段各產一段 Application DSL 片段；`app_release` 組裝整份 DSL、
建 `app_versions`、dry-run、部署到測試環境。服務合約放在 Metadata 部署之後：
合約判斷「DSL 做不到的部分」時 DSL 已經存在，程式碼 Agent 的 `dsl.read` 也讀得到。

階段分三種（`StageKind`）：

- `agent`：已實作、worker 會執行（需求分析、Metadata 階段、架構設計）。建立時 `queued`。
- `code`：程式碼階段。建立時 `queued`（資料庫的 `implemented`＝true），架構設計產出的服務合約
  沒有任何服務時由 worker 改成 `skipped`；有服務時合約確認後由 worker 依序執行（#53）：
  資料庫設計（A05）→ 後端（A06）→ 前端（A07）→ 建置與檢查（平台邏輯）；測試環境部署還沒有
  Agent，worker 停在「建置通過、待合併」（父任務 queued、`result.code_status="awaiting_merge"`），
  由 P4-f（#54）接手。建立任務時不要求這些 Agent 已啟用（多數需求不需要程式碼服務），
  worker 執行到該階段時才檢查。
- 不在階段表上的佔位（`DEFERRED_STAGES`）：測試、安全檢查（Phase 5）。新任務樹不再建立，
  但保留 key 與名稱，舊任務樹（Phase 2 建立的 `not_implemented` 子任務）照樣能顯示。
  UI 生成、流程已由 #86 接回 `STAGES`。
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
        """建立任務時就要執行的階段：要求對應 Agent 已啟用，預算與逾時也只加總這些。

        程式碼階段（`code`）由服務合約決定要不要執行，不算在內（見模組說明）。
        """
        return self.kind == "agent"


STAGES: tuple[StageDefinition, ...] = (
    StageDefinition("requirement", "A02", "需求分析", "agent"),
    StageDefinition("app_skeleton", "A03", "應用架構", "agent"),
    StageDefinition("data_model", "A05", "資料模型", "agent"),
    StageDefinition("ui", "A04", "UI 生成", "agent"),
    StageDefinition("workflow", "A08", "流程", "agent"),
    StageDefinition("app_release", "A11", "產生版本與測試部署", "agent"),
    StageDefinition("architecture", "A03", "架構設計", "agent"),
    StageDefinition("database", "A05", "資料庫設計", "code"),
    StageDefinition("backend", "A06", "後端", "code"),
    StageDefinition("frontend", "A07", "前端", "code"),
    StageDefinition("build", "A11", "建置與檢查", "code"),
    StageDefinition("deployment", "A11", "測試環境部署", "code"),
)

# 不在新任務樹上的佔位：保留 key 與名稱，舊任務樹與畫面的狀態對應仍查得到
DEFERRED_STAGES: tuple[StageDefinition, ...] = (
    StageDefinition("testing", "A09", "測試", "deferred", note="Phase 5 起提供"),
    StageDefinition("security", "A10", "安全檢查", "deferred", note="Phase 5 起提供"),
)

# Metadata 階段（#86）：四個 DSL 階段依序產片段，app_release 組裝、建版本與部署（平台邏輯）
GENERATION_STAGE_KEYS: tuple[str, ...] = ("app_skeleton", "data_model", "ui", "workflow")
RELEASE_STAGE_KEY = "app_release"
METADATA_STAGE_KEYS: frozenset[str] = frozenset({*GENERATION_STAGE_KEYS, RELEASE_STAGE_KEY})

# 架構設計之後、依服務合約決定要不要執行的程式碼階段
CODE_STAGE_KEYS: frozenset[str] = frozenset(s.key for s in STAGES if s.kind == "code")

STAGES_BY_KEY: dict[str, StageDefinition] = {
    stage.key: stage for stage in (*STAGES, *DEFERRED_STAGES)
}
