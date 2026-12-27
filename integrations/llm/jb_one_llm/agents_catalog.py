"""12 個 Agent 的清單（規格書 2.3；ADR-0005：Agent 定義在程式碼）。

`database/seeds/seed.py` 依這份清單同步 `agents` 表：
- 新增：寫入全部欄位（模型、預算等用這裡的預設值）。
- 已存在：只更新 name、agent_type、implemented（程式碼決定的欄位）；model_provider、model_name、
  token_budget、timeout_seconds、max_retries、status 是 IT Admin 可調的執行設定，不覆寫。
  例外：implemented=False 的 Agent 一律維持 disabled（未實作的 Agent 不可啟用）；
  從未實作變成已實作（例如 #52 的 A03、#53 的 A05～A07、#74 的 A10、#75 的 A09）時改成該 Agent 的
  預設狀態
  （`default_status`：A03～A08 已實作者是 enabled，會自動動手的 A12 仍是 disabled），
  並把執行設定換成這裡的預設值：原本的 disabled 是被強制的、未實作的 Agent 也不能調整設定，
  所以舊值都不是 IT Admin 的選擇（之後 IT Admin 停用或調整的設定不會再被覆寫）。

`max_retries` 的意思依 Agent 而定：A01 是整個任務「重新執行」的上限；A03 是服務合約重交上限
（＋1）；A03／A05 在 Metadata 階段（#86）同時是 DSL 片段的重交上限（＋1），A04、A08 也一樣；
A05～A07（#53）是程式碼服務檢查失敗後的**自動修正輪數上限**（預設 3）。

prompt、工具與 LangGraph 流程會在 `apps/agent-engine` 各 Agent 的模組裡定義（#27 起）；
這份清單只放 seed 需要的識別與預設執行設定，agent-engine 之後可以改成從這裡讀。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentDefinition:
    code: str
    name: str
    agent_type: str
    description: str
    implemented: bool
    model_provider: str = "anthropic"
    model_name: str = "claude-sonnet-5-5"
    token_budget: int = 200_000
    timeout_seconds: int = 600
    max_retries: int = 2
    # 已實作但預設不啟用（新安裝時由 IT Admin 決定何時打開，例如會自動動手的 A12）
    enabled_by_default: bool = True
    # 平台邏輯（P5-c #74 建立，A11〔P5-e2 #77〕、A09〔P5-b1 #75〕沿用）：這個 Agent 的工作由平台
    # 程式碼完成、不呼叫模型，
    # 所以模型、Token 預算、逾時、重試這些執行設定沒有意義（`PATCH /agents/{id}` 回 409
    # AGENT_PLATFORM_LOGIC）；啟停也不影響流程（平台邏輯階段不看啟停）。
    platform_logic: bool = False

    @property
    def default_status(self) -> str:
        return "enabled" if self.implemented and self.enabled_by_default else "disabled"


AGENTS: tuple[AgentDefinition, ...] = (
    AgentDefinition(
        "A01",
        "Orchestrator",
        "orchestrator",
        "任務總控及協調",
        implemented=True,
        token_budget=50_000,
    ),
    AgentDefinition(
        "A02",
        "Requirement Agent",
        "requirement",
        "需求分析",
        implemented=True,
        token_budget=300_000,
        timeout_seconds=900,
    ),
    AgentDefinition(
        "A03",
        "Architect Agent",
        "architect",
        "系統架構",
        implemented=True,
        model_name="claude-opus-5-5",
    ),
    # A04（#86）：UI 生成（頁面與儀表板 DSL 片段）；一次交整份頁面，預算與逾時比預設大
    AgentDefinition(
        "A04",
        "UI Agent",
        "ui",
        "介面設計",
        implemented=True,
        token_budget=300_000,
        timeout_seconds=900,
        max_retries=2,
    ),
    # A05～A07（#53）：max_retries＝檢查失敗後的自動修正輪數上限。寫程式是多輪工具迴圈，
    # 一個階段要處理合約裡全部同種類的服務（含修正），預算與逾時比合約階段大
    AgentDefinition(
        "A05",
        "Database Agent",
        "database",
        "資料庫設計",
        implemented=True,
        token_budget=300_000,
        timeout_seconds=900,
        max_retries=3,
    ),
    AgentDefinition(
        "A06",
        "Backend Agent",
        "backend",
        "後端開發",
        implemented=True,
        token_budget=600_000,
        timeout_seconds=1_800,
        max_retries=3,
    ),
    AgentDefinition(
        "A07",
        "Frontend Agent",
        "frontend",
        "前端開發",
        implemented=True,
        token_budget=600_000,
        timeout_seconds=1_800,
        max_retries=3,
    ),
    # A08：兩個任務樹階段——`workflow`（Metadata 階段產簽核流程 DSL，#86）與 `automation`
    # （依部署後的 DSL 產生 n8n 自動化流程草稿，P6-g2 #72；ADR-0022）
    AgentDefinition(
        "A08",
        "Workflow Agent",
        "workflow",
        "流程自動化（簽核流程 DSL、自動化流程草稿）",
        implemented=True,
    ),
    # A09（P5-b1 #75 起標成已實作）：任務樹的測試（testing）階段是平台邏輯，**不呼叫模型**——
    # 依 Application DSL 產生 API、權限、流程測試，在每次重建的 QA schema 以合成身分執行，
    # 單元測試引用建置結果。模型產生案例、E2E 與失敗自動修正屬於 P5-b2（#140）
    AgentDefinition(
        "A09",
        "QA Agent",
        "qa",
        "自動測試（平台邏輯：依 DSL 產生 API、權限、流程測試並在 QA 環境執行）",
        implemented=True,
        platform_logic=True,
    ),
    # A10（P5-c #74）：資安掃描閘門。掃描併入建置與檢查
    # （Sandbox 的 semgrep、trivy_image、gitleaks），門檻與例外由平台判斷，**不呼叫模型**；
    # 沒過交給 A06／A07 的自動修正迴圈
    AgentDefinition(
        "A10",
        "Security Agent",
        "security",
        "資安檢查（平台邏輯：Semgrep、Trivy、gitleaks 掃描閘門）",
        implemented=True,
        platform_logic=True,
    ),
    # A11（P5-e2 #77 起標成已實作）：建置與檢查（build）、測試環境部署（deployment）、版本與測試
    # 部署（app_release）三個階段都是平台邏輯，**不呼叫模型**；正式環境的發布由人工核准觸發
    # （ADR-0008），A11 沒有任何發布工具
    AgentDefinition(
        "A11",
        "DevOps Agent",
        "devops",
        "建置及部署（平台邏輯：建置與檢查、合併、測試環境部署；正式發布需人工核准）",
        implemented=True,
        platform_logic=True,
    ),
    # A12（#57）：異常紀錄的診斷與白名單修復。會自動動手，新安裝預設停用，由 IT Admin 啟用；
    # 已存在的環境 seed 不改 status（原本未實作時是 disabled，所以一樣要手動啟用）。
    AgentDefinition(
        "A12",
        "Maintenance Agent",
        "maintenance",
        "維運及修復",
        implemented=True,
        token_budget=60_000,
        timeout_seconds=300,
        max_retries=0,
        enabled_by_default=False,
    ),
)

AGENTS_BY_CODE: dict[str, AgentDefinition] = {agent.code: agent for agent in AGENTS}

# Gateway 的系統用途呼叫（不是 Agent），例如模型管理頁的「測試連線」。
SYSTEM_TEST_AGENT_CODE = "system.test"
