# Agent 目錄

平台的 12 個 Agent（規格書 2.3，代碼 A01～A12）。Agent 的 prompt、工具與流程定義在程式碼（ADR-0005），資料庫 `agents` 表只存執行設定；清單的**唯一來源**是 [`integrations/llm/jb_one_llm/agents_catalog.py`](../integrations/llm/jb_one_llm/agents_catalog.py)，`database/seeds/seed.py` 依它同步 `agents` 表。規則與工具見 [AGENT_RULES.md](AGENT_RULES.md)，API 見 [API_SPEC.md](API_SPEC.md) 的 Agent 管理。

**implemented**：程式碼是否已實作。`false` 的 Agent 會出現在清單與任務樹上，但資料庫 CHECK 與 API 都不允許啟用（啟用、調整回 409）。目前 12 個都是 `true`：A01～A08（#52、#53、#86；A08 的自動化流程是 P6-g2 #72）、A09（P5-b1 #75，平台邏輯）、A10（P5-c #74，平台邏輯）、A11（P5-e2 #77，平台邏輯）與 A12（預設停用）。A11 掛在 `app_release`、`build`、`deployment` 三個任務樹階段，都是平台邏輯、不呼叫模型，**沒有任何發布工具**；正式環境的發布由人工核准觸發（ADR-0008，見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)）。

**platform_logic**（P5-c #74 建立，A11〔P5-e2 #77〕、A09〔P5-b1 #75〕沿用）：Agent 的程式碼定義（`agents_catalog.py` 的 `AgentDefinition.platform_logic`，ADR-0005）標示「這個 Agent 的工作由平台程式碼完成、不呼叫模型」。`GET /agents` 回傳這個欄位；Agent 中心對這類 Agent 顯示「平台邏輯，不呼叫模型」，不顯示模型、Token 預算、逾時、重試設定；`PATCH /agents/{id}` 帶任何執行設定欄位回 409 `AGENT_PLATFORM_LOGIC`。啟停照常可以改，但**不影響流程**（平台邏輯階段不看啟停，沿用現行 `app_release`、`build`、`deployment` 的行為），畫面上有註明。目前 A09、A10、A11 是 `true`。

## 清單

預設值是 seed 新增時寫入的初值，IT Admin 之後可在「AI Agent 中心 › Agent 管理」調整模型、Token 預算、逾時、重試與啟停；seed 重跑不會覆寫。

| 代碼 | 名稱 | 工作 | implemented | 預設模型 | Token 預算 | 逾時（秒） | 重試 | 所屬 Phase |
|---|---|---|---|---|---|---|---|---|
| A01 | Orchestrator | 任務總控及協調 | **是** | `claude-sonnet-5-5` | 50,000 | 600 | 2 | 2 |
| A02 | Requirement Agent | 需求分析 | **是** | `claude-sonnet-5-5` | 300,000 | 900 | 2 | 2 |
| A03 | Architect Agent | 系統架構 | **是** | `claude-opus-5-5` | 200,000 | 600 | 2 | 3（應用架構 DSL，#86）、4（服務合約，#52；見下） |
| A04 | UI Agent | 介面設計 | **是** | `claude-sonnet-5-5` | 300,000 | 900 | 2 | 3（UI 生成，#86；見下） |
| A05 | Database Agent | 資料庫設計 | **是** | `claude-sonnet-5-5` | 300,000 | 900 | 3 | 3（資料模型 DSL，#86）、4（程式碼服務的 migration，#53；見下） |
| A06 | Backend Agent | 後端開發 | **是** | `claude-sonnet-5-5` | 600,000 | 1,800 | 3 | 4（#53） |
| A07 | Frontend Agent | 前端開發 | **是** | `claude-sonnet-5-5` | 600,000 | 1,800 | 3 | 4（#53） |
| A08 | Workflow Agent | 流程自動化 | **是**（兩個子圖：簽核流程 DSL〔`workflow` 階段〕與自動化流程草稿〔`automation` 階段，P6-g2 #72〕） | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 3（簽核流程 DSL，#86）、6（自動化流程，P6-g2 #72；見下） |
| A09 | QA Agent | 自動測試（平台邏輯：依 DSL 產生 API、權限、流程測試並在 QA 環境執行） | **是**（平台邏輯，不呼叫模型；右邊的模型、預算、逾時、重試只是 seed 的初值，不使用，見下；P5-b1 #75） | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 5（P5-b1 #75；模型版 P5-b2 #140） |
| A10 | Security Agent | 資安檢查（平台邏輯：Semgrep、Trivy、gitleaks 掃描閘門） | **是**（平台邏輯，不呼叫模型；右邊的模型、預算、逾時、重試只是 seed 的初值，不使用，見下） | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 5（P5-c #74） |
| A11 | DevOps Agent | 建置及部署（平台邏輯：建置與檢查、合併、測試環境部署；正式發布需人工核准） | **是**（平台邏輯，不呼叫模型；右邊的模型、預算、逾時、重試只是 seed 的初值，不使用，見下；P5-e2 #77） | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 5 |
| A12 | Maintenance Agent | 維運及修復 | **是**（預設停用） | `claude-sonnet-5-5` | 60,000 | 300 | 0 | 7 |

- 預算＝一次執行可用的 Token（輸入＋輸出）；逾時＝階段逾時；重試＝「重新執行」的上限，**不是**階段自動重試（見 AGENT_RULES.md）。例外：A03 的重試是服務合約重交上限（＋1）；A03、A05、A04、A08 在 Metadata 階段（#86）的重試同時是 **DSL 片段重交上限（＋1）**；**A05～A07 在程式碼階段的重試是檢查失敗後的自動修正輪數上限**（預設 3，#53）。
- 模型 provider 一律 `anthropic`（ADR-0014）；模型名稱限 `ANTHROPIC_PRICES_JSON` 的允許清單（預設 `claude-sonnet-5-5`、`claude-opus-5-5`）。
- **A12 預設停用**：會自動執行修復動作，新安裝與既有環境都由 IT Admin 在 Agent 管理頁啟用（`agents_catalog.py` 的 `enabled_by_default=False`）；停用時異常紀錄照常建立，只是沒有自動診斷。A12 的重試是 0：診斷任務不能「重新執行」，要重新診斷請在異常紀錄按「重新診斷」。
- **A01 的模型、Token 預算、逾時目前沒有作用**：Orchestrator 是純邏輯、不呼叫模型，父任務的預算與逾時是可執行子任務的加總；只有 A01 的「重試」被用來當整個任務的重新執行上限。
- **所屬 Phase** 依規格書 v1.0 第九章：Architect、Database、Frontend、Backend 列在 Phase 4，QA、Security 與 DevOps（CI/CD、部署）在 Phase 5，Workflow 在 Phase 6，Maintenance 在 Phase 7。但 ADR-0001／0012 讓 Phase 3 先做 Application DSL 的生成，所以 A04、A05（介面、資料模型的 DSL 版本）在 Phase 3 的 #86 啟用：A05 在 `agents/database/dsl/` 加 DSL 子圖（資料模型），A03 在 `agents/architect/dsl/` 加 DSL 子圖（應用架構：app、roles、menu），A04 做頁面與儀表板，A08 做簽核流程；A03 的服務合約（#52）與 A05 的程式碼服務 migration（#53）仍是 Phase 4 的另一條線。**A06、A07 不適用於 Metadata 應用**：Metadata 應用只由 A03／A05／A04／A08 產生的 DSL 組成（ADR-0001），沒有程式碼服務，這兩個 Agent 只在 Phase 4 的程式碼服務階段（`backend`、`frontend`）使用；A09 在 P5-b1（#75）以平台邏輯實作（依 DSL 產生測試，不呼叫模型），模型產生案例與 E2E 在 P5-b2（#140）；A10 在 P5-c（#74）、A11 在 P5-e2（#77）也是平台邏輯。確切歸屬以各 Phase 規劃時的 issue 為準，這一欄是目前的最佳推定。

## 已實作

### A01 Orchestrator

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/orchestrator/`（`stages.py`、`planner.py`） |
| 工作 | 依 `POST /ai/generate` 建立任務樹：一個父任務（A01、`task_type` generate）＋ 14 個階段子任務；決定下一個可執行階段；由子任務彙總父任務狀態；定義合法的狀態轉換（`TRANSITIONS`） |
| 輸入 | 一句話需求、對話、附件 id（由 API 層交給 Orchestrator 規劃） |
| 輸出 | 任務樹（`agent_tasks`）、狀態與 SSE 事件、`estimated_steps`；不產出文件，不呼叫模型 |
| 工具 | 無 |
| 階段 | 14 個，依序：`requirement`（A02）→ 確認文件閘門 → `app_skeleton`（A03）→ `data_model`（A05）→ `ui`（A04）→ `workflow`（A08）→ `app_release`（A11）→ `automation`（A08，自動化流程，P6-g2 #72）→ `architecture`（A03，服務合約）→ `database`（A05）→ `backend`（A06）→ `frontend`（A07）→ `build`（A11）→ `deployment`（A11）→ `testing`（A09，P5-b1 #75）。`requirement` 之後父任務停在**確認文件閘門**（`waiting_user`、`waiting_reason=confirm_documents`），專案 Owner 或發起人確認六份文件後 `POST /ai/tasks/{id}/continue`，worker 才依序執行四個 DSL 階段與 `app_release`（Metadata 階段，#86，見下）；`app_release` 之後 `automation`（A08）依部署後的 DSL 產生自動化流程草稿，需求沒有自動化需要時 `skipped`（見下方「A08 自動化流程」）；之後 `architecture` 產出服務合約：沒有任何服務時 `database`／`backend`／`frontend`／`build`／`deployment` 改成 `skipped`（Metadata 應用不需要程式碼服務）；有服務時等 Project Owner 確認合約（第二道閘門），確認後 worker 依序執行 `database`（A05）、`backend`（A06）、`frontend`（A07）、`build`（建置與檢查）、`deployment`（測試環境部署：合併閘門、合併 PR、正式 image、新版本（DSL 沿用測試版本）、部署，P4-f #54）。`app_release`、`build` 與 `deployment` 都是平台邏輯、不呼叫模型（A11 在 AI Agent 中心顯示「平台邏輯，不呼叫模型」，模型、預算等設定對這些階段沒有作用）。worker 設 `CODE_AUTO_MERGE_ENABLED=false` 時不執行 `deployment`，停在「建置通過、待合併」（父任務 queued、`result.code_status=awaiting_merge`）。`testing`（A09）是最後一個階段（平台邏輯，見下方 A09）：`deployment` 成功之後、或程式碼階段全部 skipped 時接在 `architecture` 之後執行，QA 沒有通過時父任務 `failed`（`qa_failed`）。`security`（A10）不在新任務樹上，但保留 key 與名稱給舊任務樹（Phase 2 建立的 `not_implemented` 子任務）顯示；舊任務樹上 `not_implemented` 的 `testing` 子任務也照樣顯示（不改舊資料）。安全檢查（P5-c #74）併入 `build`／`deployment` 的建置（A10 平台邏輯），不另建階段。#86 之前建立的任務樹沒有 Metadata 階段，不受閘門影響；P6-g2 之前建立的任務樹沒有 `automation` 階段，照樣顯示。`automation` 失敗時父任務 `failed`（失敗原因 `automation_invalid`），但應用已部署在測試環境。A12 不在任務樹上 |
| 併發 | 全平台同時執行上限由 worker 的 `concurrency` 控制（`AI_MAX_CONCURRENT_TASKS`，預設 10） |

### A02 Requirement Agent

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/agents/requirement/`（`prompt.py`、`schema.py`、`graph.py`） |
| 工作 | 讀專案上下文與附件，判斷新應用／修改既有／純問答；缺關鍵資訊時最多問 5 題並進入 `waiting_user`；產出需求文件並寫成 `specifications` 新版本；更新專案摘要 |
| 輸入 | 本對話的使用者訊息（最近 `AI_CONTEXT_MAX_MESSAGES` 則）、附件抽出的文字（圖片經 Gateway 視覺辨識）、專案摘要（`project_context`）、各類型已確認（否則最新）的文件、同對話上一版文件（修改指令時）、之前的釐清問答 |
| 輸出 | 五份 Markdown：`PRD.md`、`SRS.md`、`USER_STORIES.md`、`ACCEPTANCE_CRITERIA.md`、`BUSINESS_RULES.md`；結構化 `REQUIREMENTS.json`（`summary`、`modules`、`roles`、`processes`、`entities`、`open_issues`、`conflicts`，給 Phase 3 讀）；Agent 訊息（摘要或編號的釐清問題；修改指令附「這一版改了什麼」）；更新後的專案摘要 |
| 工具 | `read_attachment_text`、`write_document`、`knowledge_search`（內部，由 LangGraph 節點呼叫）；`submit_requirements`、`ask_clarification`、`answer_question`（模型的結構化輸出）。不碰任何正式資料；知識庫只能經 runtime 的檢索介面讀（見下） |
| 流程 | LangGraph：`context → vision → retrieve → generate →（ask_clarification → clarify）、（answer_question → answer）或（submit_requirements → documents → summary）`；等待回覆後從 `resume` → `retrieve` 接續（checkpoint 存在子任務 `result.checkpoint`），已完成的附件辨識不重跑 |
| 知識庫（#64） | `retrieve` 節點以使用者最新訊息（太短時補專案摘要前 200 字）呼叫 `knowledge_search`（最多 5 段），命中段落以「來源編號 K1…＋標題＋段落序號＋文件 ID」放進上下文，prompt 要求引用時標注編號、不捏造來源。模型在 `cited_sources` 回報實際引用的編號，**五份文件末尾的「## 引用來源」與 `structured.citations`（`document_id`、`chunk_id`、`title`）由程式依檢索結果產生**，沒有命中或沒有引用就沒有這個區塊、`citations` 為空；模型自己寫的區塊與不存在的編號一律丟棄。檢索失敗（Gateway 未設定 embedding、供應商 503、資料庫錯誤）只記 `warning`（`knowledge_search_failed`）並繼續。**純問答**（例如「公司差旅規定是什麼」）模型呼叫 `answer_question`：有命中且答得出來就在 Agent 訊息回答並附來源清單（不產文件、不更新專案摘要）；沒有命中或 `answerable=false` 一律回固定訊息「知識庫沒有相關文件」，不採用模型的內容。純問答的結果帶 `remaining_stages="skipped"`，worker 把之後的 Metadata 生成、發布、架構設計與程式碼階段全部改成 `skipped`（不呼叫 A03～A08、不停在確認文件閘門），任務直接成功 |
| 模型呼叫 | 一次成功的任務至少 2 次：`generate`（產生文件）與 `summary`（更新專案摘要，失敗只記警告）；有圖片附件每張多 1 次；上下文超過上限時多 1 次 `summarize` |
| 限制 | 檢索低於 `KNOWLEDGE_AGENT_MIN_SCORE`（預設 0.3，cosine）的段落不算命中，門檻與 embedding 模型有關，換模型要重新校準；輸出不合格最多再試 3 次；同一任務最多問兩輪釐清；單次輸出受 Token 預算與 `AI_MAX_TOKENS_PER_CALL` 限制 |

### A03 Architect Agent（服務合約）

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/agents/architect/contract/`（`prompt.py`、`schema.py`、`graph.py`）；階段 key `architecture`（P4-d，#52） |
| 工作 | 讀最新需求文件，判斷哪些需求由 Application DSL 涵蓋、哪些要拆成程式碼服務（api／page），產出服務合約；合約沒有服務時程式碼階段直接 `skipped`，有服務時進入 `waiting_user` 等 Project Owner 確認 |
| 輸入 | 本對話最新的需求文件（沒有就專案已確認／最新版）；專案摘要（`project_context`）；專案其他文件；本對話上一版服務合約（修改時）；Application 既有的程式碼服務清單（名稱、種類、用途，由 runtime 唯讀提供）；Owner 的修改意見（上一次暫停之後的使用者訊息，即 checkpoint 之後） |
| 輸出 | `service_contract` 文件（`SERVICE_CONTRACT.md` 的 Markdown，加上 `structured` JSON，格式見 [CODE_SERVICES.md](CODE_SERVICES.md)「服務合約」）；Agent 訊息（摘要與請 Owner 確認的說明） |
| 工具 | `write_document`（內部）；`submit_service_contract`（模型的結構化輸出，強制呼叫）。沒有資料庫、HTTP、shell 工具，不碰正式資料 |
| 流程 | LangGraph：`context → generate → contract`；暫停時 checkpoint 記下訊息數，Owner 在對話回覆修改意見後子任務重新排隊，從這個子圖重跑產新版（上一版保留） |
| 模型呼叫 | 一次成功的任務 1 次（`generate`）；輸出不合格時重交，每次多 1 次 |
| 限制 | 重交上限＝`agents.max_retries`＋1（預設 3 次），仍不合格 → `AI_INVALID_OUTPUT`；服務最多 10 個；找不到需求文件 → `AI_NO_REQUIREMENTS`；單次輸出受 Token 預算與 `AI_MAX_TOKENS_PER_CALL` 限制 |
| 與 DSL 子圖並存 | A03 是同一個模組 `agents/architect/`，每個子圖一個子套件、各自註冊成一個階段：`contract/`（#52，階段 `architecture`）與 `dsl/`（#86，階段 `app_skeleton`，見下）。兩者共用 Agent 代碼與 `agents` 表的執行設定，但 prompt、工具、輸出 schema 與圖各自獨立（`dsl/` 與 `contract/` 互不 import），任務樹上是不同的階段子任務 |

### Metadata 階段：A03／A05／A04／A08 的 DSL 子圖與 `app_release`（#86）

需求文件確認後（continue），任務樹依序產生 Application DSL 的四個階段並部署到測試環境。四個 Agent 共用同一個生成迴圈（`agents/generation/core.py`），各自只交自己負責的段落；A08 另有第二個子圖 `automation`（部署後產生自動化流程草稿，P6-g2 #72，見「A08 自動化流程」）：

| 階段 | Agent | 位置 | 提交工具 | 交付的段落（DSL 片段） | 產出卡 |
|---|---|---|---|---|---|
| `app_skeleton` | A03 | `agents/architect/dsl/` | `submit_app_skeleton` | `app`（名稱、說明，沒有 code）、`roles`、`menu`，加上給後面階段的 `skeleton`（modules、entities、pages、row_scopes；pages 的型別含 `report`，P6-g2 #72） | 模組與選單 |
| `data_model` | A05 | `agents/database/dsl/` | `submit_data_model` | `entities`、`permissions` | 資料模型 |
| `ui` | A04 | `agents/ui/` | `submit_pages` | `pages`、`dashboards`、`reports`（P6-g2 #72 起報表由 A04 產生） | 頁面（counts 含 `report`、`reports`） |
| `workflow` | A08 | `agents/workflow/` | `submit_approvals` | `approvals`（可為空陣列） | 簽核流程 |

- **工具**：只有模型的提交工具與唯讀的 `read_dsl_schema`（`section` 為 `app`／`roles`／`menu`／`entities`／`fields`／`permissions`／`pages`／`dashboards`／`approvals`／`reports`／`conditions`，回傳 `jb_one_dsl.json_schema()` 對應段落）。**沒有資料庫、HTTP、shell、repo 工具，輸入不含任何應用資料列**；工具邊界由 `apps/agent-engine/tests/test_engine_generation.py` 固定（每個階段 `tools ⊆ {read_dsl_schema}`、`GenerationInputs` 欄位固定）。
- **輸入**：已確認的五份 Markdown 與 `REQUIREMENTS.json` 的 `structured`、專案摘要、前面階段的 `dsl_fragment`、應用代碼與名稱，以及（修改時）測試環境目前版本的 DSL。
- **流程**：LangGraph `context → generate → finish`。`generate` 強制呼叫工具；提交後先過 Pydantic 與「段落驗證」（用 `jb_one_dsl.validate` 組一份暫時 DSL，只保留路徑落在本階段段落的錯誤，再加自訂檢查），不合格就回 `is_error` 的 tool_result（列出 JSON 路徑與訊息，最多 20 條）讓模型重交。提交次數上限＝`max(agents.max_retries, 0) + 1`，回合上限 12（含查 Schema）；超過 → `AI_DSL_INVALID`（任務失敗原因 `dsl_invalid`，訊息列出前 5 條路徑）；`max_tokens` 截斷 → `AI_OUTPUT_TRUNCATED`。
- **報表（P6-g2 #72）**：報表（`reports`，P6-e #66）改由 A04 產生。A03 的 skeleton 在需求提到報表時為每份報表規劃一個 `report` 頁（`report` 欄位填報表代碼）並放進選單；A04 的 `submit_pages` 一起交 report 頁、報表 widget 與 `reports` 報表定義（`read_dsl_schema` 的 `pages`、`dashboards` 不再隱藏 `report` 型別，也可查 `reports`），三者放同一個片段才能一起驗證引用。`app_release` 組裝時用 UI 片段的 `reports`；**舊任務的 UI 片段沒有 `reports` 鍵時沿用上一版 DSL 的報表**（P6-g2 之前的行為）。修改時保留既有報表代碼（自動化流程的「匯出報表」節點會引用它們）。
- **修改（修改既有應用）**：有上一版 DSL 時 `mode=revision`，prompt 要求**保留既有 code 與欄位型別、只做加法**（ADR-0015）。
- **子任務 `result`**：`summary`、`dsl_fragment`、`artifact`（產出卡，由程式從片段產生、不靠模型）、`attempts`、`mode`；片段不寫進 `specifications`、也不發訊息。
- `max_tokens`：A03／A08 16,000、A05／A04 32,000。每次成功的階段至少 1 次模型呼叫。

**`app_release`（A11，平台邏輯、不呼叫模型）**：`assemble_dsl` 把四個片段組成一份 DSL（`app.code` 一律用 `applications.code`、`services` 沿用上一版）→ `jb_one_dsl.validate` → 建 `app_versions`（`validated`）→ 呼叫 runtime dry-run → 建 `deployments`（`queued`）→ 在同一個 worker 程序內 `run_deployment`（不排 Celery，避免單一並行名額自己等自己）→ 在對話發訊息「應用「X」vN 已部署到測試環境…開啟測試環境：/apps/{code}」。步驟：組裝並驗證、建立應用版本、檢查資料結構變更、部署到測試環境。dry-run 回 `rejected`（有破壞性變更）→ 版本標 `rejected`、失敗原因 `deploy_rejected`；部署失敗或 runtime 連不上 → `deploy_failed`。`app_release` 與 `build`、`deployment`（#53、P4-f #54）一樣沒有 prompt、不呼叫模型，所以 A11 在 Agent 管理頁仍是未實作、不可啟用；`app_release` 不看 Agent 啟停（`AGENT_DEFINITIONS["app_release"].uses_model = False`）。

**A06／A07**：不適用於 Metadata 應用，不參與 Metadata 階段（上表沒有它們），維持已實作、可在 Agent 管理頁啟停（只有 Phase 4 的程式碼階段要用；Agent 管理頁沒有「不適用」標示，#44 原先規劃的 `not_applicable` 任務狀態沒有做，改沿用 `skipped`）。Metadata 應用的服務合約沒有服務，`backend`／`frontend` 子任務在畫面上顯示「Metadata 應用不需要（沒有程式碼服務）」（狀態 `skipped`）。

### A05 Database Agent、A06 Backend Agent、A07 Frontend Agent（程式碼階段，#53）

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/agents/database/`（A05）、`backend/`（A06）、`frontend/`（A07）各有 `prompt.py`；共用流程在 `agents/code/`（`workspace.py` 模板骨架與 PR、`loop.py` 工具迴圈、`pipeline.py` 修正迴圈、`graph.py` A06／A07 子圖、`build_stage.py` 建置與檢查階段）；工具在 `tools/code.py`；階段 key `database`、`backend`、`frontend`（＋`build`） |
| 工作 | 合約確認後依序執行。A05：合約宣告 `tables` 的 api 服務 → 開 feature branch（模板骨架＋manifest）、寫 Alembic migration（只在應用 schema）與合成資料腳本。A06：api 服務 → 依合約實作 API、驗證、錯誤處理、pytest 測試 → 開 PR → 建置與檢查 → 失敗時自動修正。A07：page 服務 → 依合約實作頁面、在 server 端呼叫合約指定的 api 服務、vitest 測試 → 開 PR → 建置與檢查 → 自動修正 |
| 輸入 | 已確認的服務合約（`parse_service_contract`）、應用 repo（模板與現有程式碼，經工具讀）、已確認的 Application DSL（`dsl.read`）、上次的建置結果（修正時）、Owner 的 PR 意見（`input.revisions`） |
| 輸出 | feature branch `ai/<父任務 id>/<服務>` 上的 commit、每個服務一個 PR（描述含合約摘要）、`code_service_builds`（trigger=agent）、`pr.opened`／`build.*` 事件、對話裡的進度訊息；階段 `result`：`code_database`、`code_backend`、`code_frontend`（每個服務的 PR、建置、attempt、修正輪數）。建置與檢查階段 `result`：`code_status=awaiting_merge`、`pull_requests` |
| 工具 | A05：`repo.read_tree`、`repo.read_file`、`repo.write_files`（只能寫 `<服務>/migrations/versions/` 與 `<服務>/tests/synthetic_data.py`）、`contract.read`、`dsl.read`。A06／A07：8 個程式碼工具全部（`repo.open_pr`、`sandbox.run_checks` 由流程呼叫，不交給模型）。結構化輸出 `submit_work`。**沒有 shell、資料庫、網路工具**；細節見 AGENT_RULES.md |
| 流程 | A06／A07 的 LangGraph：`context → service（每個服務一次：prepare → implement／revise → open_pr → checks ⇄ fix）↺ → summary`；A05：`context → migration ↺ → summary`。已通過且沒有新 commit／新意見的服務略過 |
| 模型呼叫 | 每個服務：實作 1 次以上的工具迴圈（每輪 1 次呼叫，直到 `submit_work`）；每次修正再一個工具迴圈 |
| 限制 | 自動修正輪數＝`agents.max_retries`（預設 3）；工具迴圈 `CODE_AGENT_MAX_TURNS`（25）；程式碼階段合計 `CODE_GENERATION_TOKEN_BUDGET`（2,000,000，每次派送重新計算）；建置合計 `CODE_BUILD_TOTAL_TIMEOUT_SECONDS`（3,600）。超過輪數 → 對話「需要人處理」、任務 failed、PR 保留不合併 |

### A11 DevOps：`app_release`、`build`、`deployment` 階段（平台邏輯，P5-e2 #77 起標為已實作）

任務樹的 `app_release`（產生版本與測試部署，Metadata 應用，#86，說明見上一節）、`build`（建置與檢查）與 `deployment`（測試環境部署，程式碼服務）三個階段掛 A11 的代碼，但**不呼叫模型、沒有 prompt**，也沒有交給模型的工具（`tools/__init__.py` 的 `RELEASE_TOOLS` 是空的，`BUILD_STAGE_TOOLS`、`DEPLOY_STAGE_TOOLS` 只記讀取建置結果），是 worker 內的平台邏輯。P5-e2（#77）起 `agents_catalog.py` 把 A11 標成 `implemented=true`、`platform_logic=true`（沿用 P5-c #74 的機制，migration 0026 同步既有環境的 `agents` 列為已實作、啟用）：Agent 中心顯示「平台邏輯，不呼叫模型」，`PATCH /agents/{id}` 調整模型、Token 預算、逾時、重試回 409 `AGENT_PLATFORM_LOGIC`；啟停不影響流程。`app_release`、`build`、`deployment` 三個階段的行為**沒有改變**（設定的模型、Token 預算對這些階段沒有作用；`build`、`deployment` 的階段逾時取 A11 的逾時＋建置總時限）。**A11 沒有任何發布、核准或回復的工具**：正式環境的發布申請、核准與回復只有使用者透過 API 能做（見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)、[SECURITY.md](SECURITY.md)「發布申請與兩段核准」），測試守住（`apps/agent-engine/tests/test_engine_release_guard.py`）。下表是程式碼服務的兩個階段。

| 階段 | 位置 | 做什麼 |
|---|---|---|
| `build`（建置與檢查，#53） | `apps/agent-engine/jb_one_agents/agents/code/build_stage.py`（`run_build_stage`、`verify_services`） | 確認每個服務的 PR 都有通過的建置、建置的 commit 就是分支目前的 head；結果 `code_status=awaiting_merge`、`pull_requests` |
| `deployment`（測試環境部署，P4-f #54） | `agents/code/deploy_stage.py`＋`apps/worker/jb_one_worker/release_runtime.py`（`DbReleaseRuntime`）、`deploy_flow.py` | 合併閘門再查一次 → 管理 token 合併 PR（鎖 head commit）→ main commit 建正式 image 推 registry → 新 `app_versions` → 部署（等待憑證、啟動 container、健康檢查、失敗自動退回） |

`CODE_AUTO_MERGE_ENABLED=false` 時 `deployment` 不執行，父任務停在「建置通過、待合併」。流程與失敗代碼見 [CODE_SERVICES.md](CODE_SERVICES.md)「合併與部署」；工具邊界見 [AGENT_RULES.md](AGENT_RULES.md)「工具一覽」。A11 若之後要讓模型分析部署失敗原因，仍要走 AGENT_RULES.md 的工具審查，且不能有任何發布相關的工具。

### A12 Maintenance Agent（#57）

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/agents/maintenance/`（`base.py` 介面、`prompt.py`、`schema.py`、`graph.py`）；唯讀工具 `tools/ops.py`；白名單動作 `apps/api/app/services/remediation/`；診斷任務 `apps/api/app/services/maintenance.py`、`apps/worker/jb_one_worker/maintenance/` |
| 觸發 | medium 以上的異常建立後自動排診斷（A12 啟用時；Alertmanager webhook 建立後立刻排，內部事件由 ops-worker 每 `OPS_MONITOR_INTERVAL_SECONDS` 秒補排，只排建立不超過 `OPS_AUTO_DIAGNOSE_WINDOW_SECONDS` 的）；維運人員在異常紀錄按「重新診斷」（可附補充資訊）。與 A12 自己有關的異常（A12 連續失敗、診斷任務卡住）不自動診斷 |
| 任務 | 走 Phase 2 任務機制：`agent_tasks`（task_type `diagnose`、agent_code A12、沒有專案與對話、`input.incident_id`）＋`agent_executions`；Token 預算、逾時、取消、同時執行上限都沿用。`incidents.diagnosis_task_id` 與時間軸事件的 `task_id` 連回任務，任務管理頁可篩 A12 並連回異常 |
| 輸入 | 異常紀錄（規則、目標、服務、次數、時間、告警 details）、重新診斷的補充資訊、上一次的診斷摘要、白名單動作清單（含啟用與建議的目標）、自動修復總開關；固定先查一輪證據：該服務最近的 error 日誌、`up{job=…}`、相關的 Agent 任務、最近的部署 |
| 輸出 | `submit_diagnosis`（強制）：`diagnosis`（category：platform／application／data／external、root_cause、evidence[]（source＋detail）、impact、confidence 0～1、summary）、`decision`（remediate／manual／needs_data）、`needs_data_reason`、`recommended_actions[]`（action_code 或 manual_steps）；寫進 `incidents.diagnosis`，執行過的白名單動作附加在 `executed_actions[]` |
| 工具 | 交給模型：`query_logs`（Loki）、`query_metrics`（Prometheus）、`query_task_records`（任務中繼資料）、`query_deployments`（部署紀錄，Phase 5 前為空），全部唯讀；LangGraph 節點呼叫：`execute_remediation`（白名單動作）。**沒有資料庫查詢工具**（`tests/test_engine_maintenance.py` 以註冊表斷言） |
| 流程 | LangGraph：`context → collect → diagnose（最多 6 回合，每回合最多 4 個查詢，最後一回合只給 submit_diagnosis）→ report →（decision＝remediate 且總開關開）remediate → END` |
| 處置 | remediate：執行第一個建議的白名單動作（一筆異常最多一個），前置檢查→執行→驗證，通過 → resolved；驗證失敗、超過每小時上限、動作停用、前置檢查沒過 → waiting_human 並通知。manual／needs_data／總開關關閉 → 只寫診斷，異常轉 waiting_human 並通知，不執行任何動作 |
| 失敗 | 逾時、Token 預算用完、取消、模型錯誤 → 任務 failed／cancelled，異常寫「診斷未完成」（`diagnosis.status=incomplete`、`incomplete_reason`）並轉 waiting_human、通知 |
| 限制 | 輸出不合格最多再試 3 次；action_code 不在白名單時回饋給模型重交；查詢輸入一律驗證與夾上限（日誌最近 6 小時、200 行；PromQL 300 字） |

#### 白名單動作（程式碼固定，`app/services/remediation/registry.py`）

API 只能啟用／停用與調每小時上限（`PUT /ops/settings`），不能新增（P7-h #60 加了兩個，共五個）；新增動作要寫模組、補測試、走 PR，並更新這張表。人工按「執行建議的修復」與 Agent 自動執行走同一條路徑（`remediation.service.run_action`）。

| 代碼 | 名稱 | 目標 | 前置檢查 | 執行 | 驗證 |
|---|---|---|---|---|---|
| `rerun_task` | 重跑卡住或逾時的任務（最多一次） | 父任務 id（`task_stuck` 的 target） | AI 生成任務（不是診斷任務）；running 且這次執行超過逾時，或 failed 且原因是逾時；這個任務沒被這個動作重跑過；未達重試上限 | 卡住的先標成逾時失敗，再走 #29 的 `task_controls.prepare_retry`，釋放名額後排入 Celery | 任務回到 queued／running／waiting_user／succeeded 且 retry_count +1 |
| `purge_expired_queue` | 清除過期的佇列訊息 | 佇列名稱（`OPS_REMEDIATION_QUEUES`，預設 agents、ops） | 佇列在允許清單、Redis 可用、有 `expires` 已過的訊息 | 逐筆 `LREM` 過期訊息（沒有 expires 的不動） | 重新掃描，過期訊息為 0 |
| `release_temp_attachments` | 釋放過期的附件暫存檔 | 固定 `attachments` | 儲存目錄存在、有上傳後沒送出且超過 `OPS_TEMP_ATTACHMENT_MAX_AGE_HOURS`（24 小時）的附件 | 刪檔（原檔與縮圖，路徑限制在儲存根目錄）再刪資料列，一次最多 500 筆 | 過期暫存檔為 0、刪掉的檔案已不存在 |
| `restart_code_service`（P7-h #60） | 重啟不健康的程式碼服務 | `<環境>/<應用代碼>/<服務>`，例如 `production/crm/report_api`（`code_service_unhealthy` 的 target） | 應用存在且這個環境有目前版本；目前版本最近一次成功的部署有這個服務（取 container 名稱、port、health_path）；這個環境沒有進行中的部署；有設定 sandbox 派工。每小時上限預設 2 | commit 後派 `ServiceRestartJob` 到 sandbox 佇列，sandbox-worker 的 `ServiceDeployer.restart` 只重啟**標籤相符**（同應用、同環境、同服務、同名）的既有 container，不建立、不換版本 | 等 sandbox-worker 的結果（最多 120 秒）：重啟成功而且健康檢查通過 |
| `restore_test_environment`（P7-h #60） | 回復測試環境失敗部署 | 應用代碼 | 測試環境最近一筆部署是 `failed`、沒有進行中的部署、有部署成功過的其他版本（且沒有被退回）；有設定部署任務派工。每小時上限預設 1 | 用部署服務的 `prepare_test_deployment`（與 `POST …/environments/test/rollback` 同一個函式；`triggered_by=maintenance`）建部署，commit 後交給部署任務 | 等部署結束（最多 120 秒）：`succeeded` 而且測試版本是目標版本 |

- **總開關**（`ops_settings.auto_remediation_enabled`，預設 `OPS_AUTO_REMEDIATION_ENABLED=true`）：關閉＝「暫停自動修復」，Agent 只診斷不動手；人工按的修復不受影響。
- **每小時上限**：同一個 target 最近一小時實際執行過的次數（人工與 Agent 一起算；refused、precheck_failed 不算）達到上限（動作設定 → 動作模組預設 → `hourly_limit_default`，預設 `OPS_REMEDIATION_HOURLY_LIMIT=2`）時，下一次被拒絕（refused）並轉 waiting_human、通知。
- **稽核**：每次動作結束寫一筆 `ops.remediation.<status>`（觸發者、目標、前置檢查、執行結果、驗證），`remediation_actions.audit_log_id` 指向它；時間軸有 `precheck_*`（動作前驗證）、`action_*`、`verification_*`（動作後驗證）。
- 母單 #43 列的「重啟不健康的程式碼服務 container」「回復健康檢查失敗的正式發布」「回復測試環境的失敗部署」要等 Phase 5 的部署／回復服務，不在這張票。

### A10 Security Agent（平台邏輯，P5-c #74）

| 項目 | 內容 |
|---|---|
| 位置 | 不在 agent-engine：掃描在 `apps/runtime/sandbox/jb_one_sandbox`（`SandboxRunner.scan`、`security.py`），閘門判定在 `apps/api/app/services/security_gate.py`，由 sandbox-worker 的 `jb_one_worker/builds.py` 呼叫 |
| 工作 | 程式碼服務的資安掃描閘門：Agent 與手動建置在既有檢查之後跑 `semgrep`、`trivy_image`、`gitleaks`；合併後的正式 image 在 push 之前跑 `trivy_image`。依門檻（預設 high）與例外清單判定，沒過＝建置沒過，交給 A06／A07 的自動修正迴圈 |
| 輸入 | 剛建好的服務 image 與服務原始碼（Sandbox 內）、`security_settings`、`security_exceptions` |
| 輸出 | 建置的 `semgrep`／`trivy_image`／`gitleaks` 三項檢查、`security_findings`、`app_versions.scan_status` |
| 模型與工具 | **不呼叫模型、沒有 prompt、沒有任何工具**（`platform_logic=True`）；不在任務樹上另建階段（掃描併入 `build` 與 `deployment` 階段的建置） |
| 細節 | [CODE_SERVICES.md](CODE_SERVICES.md)「資安掃描」、[SECURITY.md](SECURITY.md)「程式碼服務的資安掃描閘門」 |

### A09 QA Agent（平台邏輯，P5-b1 #75）

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/agents/qa/`（`generator.py` 依 DSL 產生案例、`fixtures.py` 身分夾具與權限範圍推導、`values.py` 欄位值、`conditions.py` 條件預測、`executor.py` 執行一個案例、`stage.py` 任務樹的 `testing` 階段）；worker `jb_one_worker/qa_runs.py`（執行一次 QA）、`qa_stage_runtime.py`；runtime `jb_one_runtime/qa/`（QA schema 與內部介面） |
| 工作 | 任務樹的 `testing` 階段（最後一個）：對當時的 `test_version_id` 建立一次 QA 執行（`triggered_by=agent`），在每次重建的 `app_<code>_qa` 以合成身分跑平台依 DSL 自動產生的 `api`／`permission`／`workflow` 案例，加上程式碼服務 `unit` 案例（引用最近一次通過的建置的 pytest／vitest，不重跑）；結果寫 `qa_runs`、`test_cases`、`test_results` 與 `app_versions.qa_status`。也可以由使用者在應用的「測試」分頁手動觸發（`POST /applications/{id}/qa/runs`） |
| 輸入 | 版本的 DSL 與 `services`、程式碼服務的建置紀錄 |
| 輸出 | 測試案例與結果、QA 執行摘要；失敗時任務失敗原因 `qa_failed`（列出失敗案例標題，最多 20 筆，與 QA 執行連結） |
| 模型與工具 | **不呼叫模型、沒有 prompt、沒有任何工具**（`platform_logic=True`，`QA_STAGE_TOOLS` 是空的）；預期結果依 DSL 規格推導，不讀 runtime 的實作 |
| 不做的事 | 不做自動修正迴圈、不產生 E2E、不用模型產生案例（P5-b2 #140）；QA 失敗只回報，使用者處理後手動重跑 |
| 細節 | [APPLICATION_DSL.md](APPLICATION_DSL.md)「平台自動測試」、[ARCHITECTURE.md](ARCHITECTURE.md)「QA 執行環境」、[API_SPEC.md](API_SPEC.md)〈QA 執行〉、[SECURITY.md](SECURITY.md)「QA 執行環境與合成身分」 |

### A08 自動化流程（`automation` 階段，P6-g2 #72，ADR-0022）

A08 有兩個子圖、同一個 Agent 代碼：`workflow`（Metadata 階段，產 DSL 的 `approvals`，#86）與 `automation`（部署後產生 n8n 自動化流程**草稿**）。兩個階段共用 A08 的模型、Token 預算、逾時與重試設定（Agent 管理頁只有一列 A08）。簽核本身屬於 DSL、由 Metadata Runtime 執行（ADR-0011），自動化流程只做簽核與資料異動周邊的通知、提醒、排程寄送報表與外部串接（n8n 只當受控執行器，ADR-0019）。

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/agents/workflow/automation/`（`catalog.py` 節點與參數目錄、`schema.py` 提交工具的輸入、`validate.py` 驗證、`compile.py` 流程規格 → n8n 定義、`graph.py` 子圖、`prompt.py`、`summary.py` 對話訊息與產出卡、`ports.py` 與 worker 的介面、`examples.py` prompt 範例）；worker `jb_one_worker/automation_runtime.py`（`DbAutomationRuntime`）；平台寫入 `apps/api/app/services/automation_drafts.py` |
| 階段 | 任務樹的第七個階段 `automation`，排在 `app_release` 之後、`architecture` 之前：流程要引用**部署後**的 DSL（實體、狀態、動作、簽核關卡、角色、報表）；不排在程式碼階段之後，因為 `CODE_AUTO_MERGE_ENABLED=false` 時任務會停在 `deployment` 之前，流程永遠等不到；`testing`（A09）仍是最後一個階段 |
| 輸入 | 已確認的需求文件與 `REQUIREMENTS.json` 的 `structured`、這次 `app_release` 部署版本的 DSL（沒有就用應用目前的測試版本）、平台登記的事件型別（`EVENT_TYPES`）、這個專案先前由 Agent 產生的流程與規格（修改時沿用 key）、對話最新一則使用者訊息、知識庫檢索結果。**沒有任何應用資料列、使用者 ID 或外部連線 ID** |
| 輸出 | 自動化流程草稿：寫入 `automation_flows`（`source='agent'`、`status='draft'`）與 `automation_flow_versions`，不啟用、不同步 n8n；對話裡的說明訊息（新增或差異、需人工提供的項目、確認啟用的提示）；產出卡 kind `automation_flows`；子任務 `result`：`summary`、`flows`、`manual_inputs`、`knowledge`、`artifact`、`attempts`、`mode`（`new`／`revision`），欄位見 [API_SPEC.md](API_SPEC.md) 的 `automation` 子任務 |
| 流程 | LangGraph `context → retrieve → generate → save`：`context` 讀輸入並判斷有沒有自動化訊號；`retrieve` 檢索知識庫；`generate` 強制呼叫 `submit_automation_flows`，驗證不合格以 `tool_result(is_error)` 帶 JSON 路徑重交；`save` 編譯並寫成草稿、發對話訊息 |
| 模型與工具 | 模型只有提交工具 `submit_automation_flows`（沒有 `read_dsl_schema`：DSL 的實體、狀態、動作、關卡、角色、報表代碼直接寫在 prompt）；內部工具只有節點呼叫的 `knowledge_search`。**沒有任何能呼叫 n8n、外部連線、HTTP、shell 或資料庫的工具**；草稿由 worker 的 runtime 寫入 |
| 流程規格 | 模型交的是**流程規格**（`flows`，最多 20 條），不是 n8n JSON：`key`（小寫代碼，修改時沿用）、`name`、`description`、`trigger`（`event_type`、`entity`、`cron`、`environment`，預設 `production`）、`connections`（外部連線的 key、類型 `smtp`／`teams_webhook`／`http`、用途）、`nodes`（最多 30 個，`after`／`branch` 組成樹狀分支）、`manual_inputs`（外部連線以外需人工提供的項目） |
| 節點白名單 | Agent 只能用 6 種節點（`AGENT_NODE_TYPES`）：收件人解析 `jbOneRecipients`、送 Email `jbOneSendEmail`、送 Teams `jbOneSendTeams`、呼叫外部連線／匯出報表 `jbOneExternalCall`（`operation` 為 `invoke` 或 `reportExport`）、等待 `wait`、IF `if`。比平台的 `ALLOWED_NODE_TYPES` 窄：**不能用 Code 節點**（可發任意 HTTP 請求）、Webhook、Set、Merge、Switch。觸發節點、篩選事件的 IF 與回報執行結果節點由平台編譯時補（模型放了會被擋）；`baseUrl`、簽章金鑰佔位、`flowId` 等固定參數也由平台補 |
| 驗證規則 | 先過 Pydantic（工具的 JSON Schema），再過 `flow_issues()`：節點型別在白名單；觸發事件型別存在於平台登記的事件；`record.*`／`approval.*` 要指定存在於 DSL 的實體，其他事件不能指定實體；`schedule.tick` 要有合法的 5 欄位 cron（`Asia/Taipei`），其他事件不能有 cron；收件人規則合法（不能指定個別使用者；`role` 只能是 `project:owner`、`project:member`；`app_role` 要是 DSL 的角色；`current_approver` 只能用在應用事件）；IF 的欄位值（狀態、動作、簽核關卡）要在 DSL，且只能用在應用事件；`reportExport` 的報表代碼要在 DSL；引用的連線要已宣告且類型相符、宣告的連線要被用到；節點名稱不重複也不用保留名稱；`after`／`branch` 找得到對象；送 Email／Teams 前要先有收件人解析；至少一個動作節點。寫入前平台再驗一次：`validate_definition`、`normalize_cron`、節點 ⊆ `COMPILED_NODE_TYPES`（兩層白名單） |
| 提交與重試 | 沿用 Metadata 階段的提交迴圈（`submit_loop`）：提交次數上限＝`max(agents.max_retries, 0) + 1`，回合上限 12；超過 → `AI_AUTOMATION_INVALID`（任務失敗原因 `automation_invalid`，父任務 `failed`，但應用已部署在測試環境，重新執行只重跑這個階段之後的部分）；`max_tokens`（16,000）截斷 → `AI_OUTPUT_TRUNCATED` |
| 跳過規則 | 先看已確認的需求文件、結構化需求與最新訊息有沒有「通知、提醒、排程、每月、逾期、Email、Teams、串接、API、報表…」等關鍵字（`SIGNAL_KEYWORDS`；英文要完整的字，避免 `rapid` 誤判 `api`），都沒有而且專案沒有 Agent 先前產生的流程 → **不呼叫模型**直接略過；模型判斷不需要（`flows` 給空陣列）也略過。Agent 回 `stage_status="skipped"`、`skip_reason`（`no_signal`／`no_flows`），worker 把子任務 `running → skipped`（`TRANSITIONS["running"]` 多了 `skipped`），父任務照常往下跑 |
| 草稿寫入 | `save_agent_drafts`：新 key → `draft` v1；既有 key → 定義或觸發有變才產新版本（舊版本不改），沒變就 `unchanged`；**流程啟用中時不改觸發事件型別與 cron**（已在 n8n 跑的版本是照原本的觸發設計的），對話說明要停用後再改；新版本不會自動推送，要「啟用新版本」。名稱撞到既有流程時加「（AI）」。一律不啟用、不同步 n8n；系統稽核 `automation.flow.create`／`automation.flow.version.create` 帶 `details.source="agent"` |
| 確認啟用 | Agent 不知道連線 ID，定義裡放 `__JB_ONE_CONNECTION_<KEY>__` 佔位。Project Owner（有流程管理權限者）在工作區右欄「自動化流程草稿」按「確認啟用」（`POST /automation-flows/{id}/confirm`）：每個佔位換成一條啟用中、允許這個 Project、類型相符的外部連線（剛好一條可用就自動用，多條要選，沒有就 409 `AUTOMATION_CONNECTION_REQUIRED` 請 IT Admin 建立），產新版本後走既有的啟用流程。綁定記在 `agent_spec.connections[].connection_id`，Agent 之後重新產生同一條流程時沿用。還有佔位的流程 `POST /activate` 也回 409 |
| 修改 | 沿用需求修改機制：在同一段對話說「逾期三天再提醒一次」＝新的生成任務（需求文件新版 → 確認 → continue → DSL 修改 → 部署 → `automation`）。`automation` 拿到先前的流程規格與最新訊息，沿用 key 產新版本；程式（不靠模型）比對兩版規格，在對話說明差異（觸發、節點增減與調整、新的外部連線） |
| 知識庫 | 以系統摘要、流程名稱與最新訊息（加上「通知 提醒 時限 簽核」，最多 600 字）檢索（`knowledge_search`，最多 5 段，任務發起者的可見範圍，ADR-0018），命中段落以來源編號放進 prompt；檢索失敗只記警告、不中斷。**執行日誌**（`agent_executions.log`）：`knowledge_search`（`query_chars`、`limit`、`hit_count`、`hits`，不寫段落全文與查詢句）、`save_automation_drafts`（寫入的流程 id、名稱、版本、`created`／`updated`／`unchanged`），以及各步驟（`context`、`retrieve`、`generate`、`save`）的 `started`／`completed` |
| 預設環境 | 規格的 `environment` 預設 `production`：Agent 產生的流程預設只處理**正式環境**的應用事件，避免測試資料寄給真人（ADR-0021）；需求明確要測試環境才用 `test` |
| 細節 | [ADR-0022](adr/0022-workflow-agent-compiles-flow-specs-into-drafts.md)、[API_SPEC.md](API_SPEC.md)「自動化流程」、[integrations/n8n/README.md](../integrations/n8n/README.md)「AI 產生的流程」、[AGENT_RULES.md](AGENT_RULES.md) |

## Gateway 與知識庫給 Agent 的能力（P6-f，#70）

Agent 只透過 `AgentRuntime` 與 AI Gateway 取得下列能力，不直連任何供應商或資料表。Requirement Agent 已在 #64 接上知識庫檢索（見上方 A02 的「知識庫」）；Workflow Agent（A08）的 `automation` 階段在 P6-g2（#72）也接上知識庫檢索（見上方「A08 自動化流程」）；A08 的 `workflow` 階段（簽核流程 DSL）仍不讀知識庫。

### Gateway：`embed()`

| 項目 | 內容 |
|---|---|
| 介面 | `await gateway.embed(texts, metadata=RequestMetadata(...), input_type="document" \| "query" \| None) -> EmbedResponse`（`call_id`、`provider`、`model`、`vectors`、`usage`、`latency_ms`、`cost_twd`、`masked_hits`、`dimensions`） |
| 限制 | 單次最多 `AI_EMBEDDING_MAX_BATCH`（預設 64）段，呼叫端自己分批；向量維度一定等於 `AI_EMBEDDING_DIMENSIONS`，不符拒絕且不重試 |
| 資料保護 | 每段先遮罩，只送遮罩後文字（ADR-0004、0018）；每月成本上限、熔斷、逾時與退避重試同 `complete()` |
| 紀錄 | 寫 `llm_calls`，`call_type = embedding`、`output_tokens = 0`；不存原文與向量 |
| Provider | `voyage`（預設 `voyage-3.5`，已實作）、`openai`（預設 `text-embedding-3-small`，已實作，#115，以 `AI_EMBEDDING_PROVIDER` 切換）；embedding Provider 與對話 Provider 分開註冊，不出現在 Agent 管理頁的對話 Provider 清單 |

### 知識庫檢索：`search_knowledge`

位置 `apps/api/app/services/knowledge_search.py`：

```python
hits = await search_knowledge(
    session, gateway=gateway, settings=settings,
    query="差旅住宿上限", user=principal,        # SearchPrincipal
    project_id=project.id, limit=8,
    agent_code="A02", task_id=task.id,           # 記進 llm_calls，方便歸戶成本
)
principal = await principal_for_user(session, task.created_by)  # Agent 代使用者檢索
```

- 回傳 `list[KnowledgeHit]`（`chunk_id`、`document_id`、`document_title`、`document_version`、`ordinal`、`content`、`score`、`classification`、`department_id`），依 cosine 相似度排序。
- **範圍一律以「代誰檢索」的使用者為準**：只含該使用者部門含下層與全公司、啟用中、可被 AI 使用（`cloud_allowed`）且分級未被封鎖的文件；Agent 不能放大範圍（見 `SECURITY.md`）。
- 查詢句也經 `embed()`（遮罩、`input_type=query`）；命中的文件更新 `hit_count`、`last_hit_at`。
- 呼叫端：`POST /api/v1/knowledge/search`，以及 worker 的 `DbAgentRuntime.search_knowledge()`（#64）。後者以**任務發起者**（`agent_tasks.created_by`，已停用或不存在就拒絕）的 `SearchPrincipal` 與任務的 `project_id` 呼叫，帶 `agent_code`、`task_id`（`llm_calls` 可歸戶），並傳 `min_score=KNOWLEDGE_AGENT_MIN_SCORE`（低於門檻的段落在 SQL 層就不取回，不算命中、不累加統計）。
- Agent 端的工具介面在 `apps/agent-engine/jb_one_agents/tools/knowledge.py`：`knowledge_search(runtime, query, limit)`（`limit` 上限 8）回傳 `KnowledgePassage`（`chunk_id`、`document_id`、`document_title`、`ordinal`、`content`、`score`、`classification`）。每次呼叫寫一筆 `agent_executions.log`：`{type: "tool", tool: "knowledge_search", query_chars, limit, hit_count, hits: [{document_id, chunk_id, title, ordinal, score}]}`，**不寫段落全文與查詢句**。
- `hit_count`／`last_hit_at` 由 `search_knowledge()` 累加（每次檢索每份文件最多 +1），Agent 路徑與 API 共用同一個函式，沒有繞過。

## 新增或啟用一個 Agent 的步驟

1. 開 issue（說明 Agent 的輸入、輸出、工具與驗收），不要直接改 `agents` 表——沒有 `POST /agents`。
2. 在 `apps/agent-engine/jb_one_agents/agents/<名稱>/` 寫 prompt、輸出 schema、LangGraph 圖與工具；在 `agents/registry.py` 註冊階段；工具要列入 `tools/__init__.py` 的 `TOOLS`（宣告分類）與 `AGENT_TOOLS`。
3. 用 `FakeProvider` 寫流程測試（一次到底、失敗、取消、預算用完）。
4. 把 `agents_catalog.py` 的 `implemented` 改為 `True`、補預設模型與預算，並在 `orchestrator/stages.py` 把該階段加進 `STAGES`（`kind` 為 `agent` 或 `code`；`implemented` 由 `kind` 推導，佔位階段 `deferred` 放在 `DEFERRED_STAGES`）；跑 seed（已存在的列只更新 `implemented`；剛從未實作變成已實作的 Agent，seed 會把狀態與執行設定改成目錄的預設值〔`enabled`，A12 這類 `enabled_by_default=False` 的維持 `disabled`〕，之後 IT Admin 在 Agent 管理頁停用或調整不會被 seed 覆寫）。
5. 更新本文件與 `AGENT_RULES.md` 的工具清單。
