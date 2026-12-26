# Agent 目錄

平台的 12 個 Agent（規格書 2.3，代碼 A01～A12）。Agent 的 prompt、工具與流程定義在程式碼（ADR-0005），資料庫 `agents` 表只存執行設定；清單的**唯一來源**是 [`integrations/llm/jb_one_llm/agents_catalog.py`](../integrations/llm/jb_one_llm/agents_catalog.py)，`database/seeds/seed.py` 依它同步 `agents` 表。規則與工具見 [AGENT_RULES.md](AGENT_RULES.md)，API 見 [API_SPEC.md](API_SPEC.md) 的 Agent 管理。

**implemented**：程式碼是否已實作。`false` 的 Agent 會出現在清單與任務樹上，但資料庫 CHECK 與 API 都不允許啟用（啟用、調整回 409）。目前只有 A01、A02 為 `true`。

## 清單

預設值是 seed 新增時寫入的初值，IT Admin 之後可在「AI Agent 中心 › Agent 管理」調整模型、Token 預算、逾時、重試與啟停；seed 重跑不會覆寫。

| 代碼 | 名稱 | 工作 | implemented | 預設模型 | Token 預算 | 逾時（秒） | 重試 | 所屬 Phase |
|---|---|---|---|---|---|---|---|---|
| A01 | Orchestrator | 任務總控及協調 | **是** | `claude-sonnet-5-5` | 50,000 | 600 | 2 | 2 |
| A02 | Requirement Agent | 需求分析 | **是** | `claude-sonnet-5-5` | 300,000 | 900 | 2 | 2 |
| A03 | Architect Agent | 系統架構 | 否 | `claude-opus-5-5` | 200,000 | 600 | 2 | 3～4（見下） |
| A04 | UI Agent | 介面設計 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 3～4（見下） |
| A05 | Database Agent | 資料庫設計 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 3～4（見下） |
| A06 | Backend Agent | 後端開發 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 4 |
| A07 | Frontend Agent | 前端開發 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 4 |
| A08 | Workflow Agent | 流程自動化 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 6 |
| A09 | QA Agent | 自動測試 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 5 |
| A10 | Security Agent | 資安檢查 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 5 |
| A11 | DevOps Agent | 建置及部署 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 5 |
| A12 | Maintenance Agent | 維運及修復 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 7 |

- 預算＝一次執行可用的 Token（輸入＋輸出）；逾時＝階段逾時；重試＝「重新執行」的上限，**不是**階段自動重試（見 AGENT_RULES.md）。
- 模型 provider 一律 `anthropic`（ADR-0014）；模型名稱限 `ANTHROPIC_PRICES_JSON` 的允許清單（預設 `claude-sonnet-5-5`、`claude-opus-5-5`）。
- **A01 的模型、Token 預算、逾時目前沒有作用**：Orchestrator 是純邏輯、不呼叫模型，父任務的預算與逾時是可執行子任務的加總；只有 A01 的「重試」被用來當整個任務的重新執行上限。
- **所屬 Phase** 依規格書 v1.0 第九章：Architect、Database、Frontend、Backend 列在 Phase 4，QA、Security 與 DevOps（CI/CD、部署）在 Phase 5，Workflow 在 Phase 6，Maintenance 在 Phase 7。但 ADR-0001／0012 讓 Phase 3 先做 Application DSL 的生成，所以 A03～A05（架構、介面、資料模型的 DSL 版本）很可能在 Phase 3 就要啟用；issue #24 也寫「其他 Agent 的實作（Phase 3 起）」。確切歸屬以 Phase 3 規劃時的 issue 為準，這一欄是目前的最佳推定。

## 已實作

### A01 Orchestrator

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/orchestrator/`（`stages.py`、`planner.py`） |
| 工作 | 依 `POST /ai/generate` 建立任務樹：一個父任務（A01、`task_type` generate）＋ 10 個階段子任務；決定下一個可執行階段；由子任務彙總父任務狀態；定義合法的狀態轉換（`TRANSITIONS`） |
| 輸入 | 一句話需求、對話、附件 id（由 API 層交給 Orchestrator 規劃） |
| 輸出 | 任務樹（`agent_tasks`）、狀態與 SSE 事件、`estimated_steps`；不產出文件，不呼叫模型 |
| 工具 | 無 |
| 階段 | `requirement`（A02，implemented）、`architecture`（A03）、`database`（A05）、`ui`（A04）、`backend`（A06）、`frontend`（A07）、`workflow`（A08）、`testing`（A09）、`security`（A10）、`deployment`（A11）；除 `requirement` 外建立時就是 `not_implemented`，畫面標示「Phase 3 起提供」。A12 不在任務樹上 |
| 併發 | 全平台同時執行上限由 worker 的 `concurrency` 控制（`AI_MAX_CONCURRENT_TASKS`，預設 10） |

### A02 Requirement Agent

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/agents/requirement/`（`prompt.py`、`schema.py`、`graph.py`） |
| 工作 | 讀專案上下文與附件，判斷新應用／修改既有／純問答；缺關鍵資訊時最多問 5 題並進入 `waiting_user`；產出需求文件並寫成 `specifications` 新版本；更新專案摘要 |
| 輸入 | 本對話的使用者訊息（最近 `AI_CONTEXT_MAX_MESSAGES` 則）、附件抽出的文字（圖片經 Gateway 視覺辨識）、專案摘要（`project_context`）、各類型已確認（否則最新）的文件、同對話上一版文件（修改指令時）、之前的釐清問答 |
| 輸出 | 五份 Markdown：`PRD.md`、`SRS.md`、`USER_STORIES.md`、`ACCEPTANCE_CRITERIA.md`、`BUSINESS_RULES.md`；結構化 `REQUIREMENTS.json`（`summary`、`modules`、`roles`、`processes`、`entities`、`open_issues`、`conflicts`，給 Phase 3 讀）；Agent 訊息（摘要或編號的釐清問題；修改指令附「這一版改了什麼」）；更新後的專案摘要 |
| 工具 | `read_attachment_text`、`write_document`（內部）；`submit_requirements`、`ask_clarification`（模型的結構化輸出）。不碰任何正式資料 |
| 流程 | LangGraph：`context → vision → generate →（ask_clarification → clarify）或（submit_requirements → documents → summary）`；等待回覆後從 `resume` 接續（checkpoint 存在子任務 `result.checkpoint`），已完成的步驟不重跑 |
| 模型呼叫 | 一次成功的任務至少 2 次：`generate`（產生文件）與 `summary`（更新專案摘要，失敗只記警告）；有圖片附件每張多 1 次；上下文超過上限時多 1 次 `summarize` |
| 限制 | 輸出不合格最多再試 3 次；同一任務最多問兩輪釐清；單次輸出受 Token 預算與 `AI_MAX_TOKENS_PER_CALL` 限制 |

## 尚未實作（A03～A12）

下列「輸入／輸出」是**規劃方向**（依規格書與 ADR 推導），不是已定案的介面；實作時以該 Phase 的 issue 為準。尚未實作的 Agent 在清單與任務樹上只是佔位：不可啟用、不會被排程、沒有 prompt 與工具。

| 代碼 | 規劃的輸入 | 規劃的輸出 | 備註 |
|---|---|---|---|
| A03 Architect | 已確認的需求文件與 `REQUIREMENTS.json` | 架構設計：模組切分、哪些用 Metadata（DSL）、哪些需要程式碼服務 | ADR-0001、0002；預設用 Opus，因為需要深度推理 |
| A04 UI | 需求、架構 | 頁面、表單、列表、選單的設計（DSL 頁面定義或設計稿） | 遵守 `DESIGN.md` |
| A05 Database | `REQUIREMENTS.json` 的 `entities`、架構 | 資料模型（DSL 的資料模型、schema、migration） | 每個應用獨立 schema 與 DB Role（ADR-0001） |
| A06 Backend | 架構、資料模型 | 程式碼服務的後端程式碼，提交到應用 repo | ADR-0006（內部 Gitea）；Docker Sandbox build |
| A07 Frontend | UI 設計、API 契約 | 程式碼服務的前端程式碼 | 同上 |
| A08 Workflow | `processes`、簽核需求 | 簽核與自動化流程定義 | 簽核在 Metadata Runtime（ADR-0011），n8n 只做周邊 |
| A09 QA | DSL 或程式碼、驗收條件 | 測試案例、測試報告、錯誤分析 | 只用合成資料（ADR-0004） |
| A10 Security | DSL 或程式碼、相依套件 | 掃描報告與修正建議 | — |
| A11 DevOps | 通過測試的版本 | 建置、測試環境部署紀錄 | 正式發布一律人工核准（ADR-0008） |
| A12 Maintenance | 日誌、指標、合成資料 | 診斷、低風險修復提案、維運報告 | 只看日誌與指標，看不到正式資料列（ADR-0004） |

## 新增或啟用一個 Agent 的步驟

1. 開 issue（說明 Agent 的輸入、輸出、工具與驗收），不要直接改 `agents` 表——沒有 `POST /agents`。
2. 在 `apps/agent-engine/jb_one_agents/agents/<名稱>/` 寫 prompt、輸出 schema、LangGraph 圖與工具；在 `agents/registry.py` 註冊階段；工具要列入 `tools/__init__.py` 的 `TOOLS`。
3. 用 `FakeProvider` 寫流程測試（一次到底、失敗、取消、預算用完）。
4. 把 `agents_catalog.py` 與 `orchestrator/stages.py` 的 `implemented` 改為 `True`、補預設模型與預算；跑 seed（已存在的列只更新 `implemented`，**不會**自動啟用，需要 IT Admin 在 Agent 管理頁啟用）。
5. 更新本文件與 `AGENT_RULES.md` 的工具清單。
