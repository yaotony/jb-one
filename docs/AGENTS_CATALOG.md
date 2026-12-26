# Agent 目錄

平台的 12 個 Agent（規格書 2.3，代碼 A01～A12）。Agent 的 prompt、工具與流程定義在程式碼（ADR-0005），資料庫 `agents` 表只存執行設定；清單的**唯一來源**是 [`integrations/llm/jb_one_llm/agents_catalog.py`](../integrations/llm/jb_one_llm/agents_catalog.py)，`database/seeds/seed.py` 依它同步 `agents` 表。規則與工具見 [AGENT_RULES.md](AGENT_RULES.md)，API 見 [API_SPEC.md](API_SPEC.md) 的 Agent 管理。

**implemented**：程式碼是否已實作。`false` 的 Agent 會出現在清單與任務樹上，但資料庫 CHECK 與 API 都不允許啟用（啟用、調整回 409）。目前 A01～A03、A05～A07（#53）與 A12 為 `true`（A12 預設停用）。

## 清單

預設值是 seed 新增時寫入的初值，IT Admin 之後可在「AI Agent 中心 › Agent 管理」調整模型、Token 預算、逾時、重試與啟停；seed 重跑不會覆寫。

| 代碼 | 名稱 | 工作 | implemented | 預設模型 | Token 預算 | 逾時（秒） | 重試 | 所屬 Phase |
|---|---|---|---|---|---|---|---|---|
| A01 | Orchestrator | 任務總控及協調 | **是** | `claude-sonnet-5-5` | 50,000 | 600 | 2 | 2 |
| A02 | Requirement Agent | 需求分析 | **是** | `claude-sonnet-5-5` | 300,000 | 900 | 2 | 2 |
| A03 | Architect Agent | 系統架構 | **是** | `claude-opus-5-5` | 200,000 | 600 | 2 | 4（服務合約，#52；見下） |
| A04 | UI Agent | 介面設計 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 3～4（見下） |
| A05 | Database Agent | 資料庫設計 | **是** | `claude-sonnet-5-5` | 300,000 | 900 | 3 | 4（程式碼服務的 migration，#53；見下） |
| A06 | Backend Agent | 後端開發 | **是** | `claude-sonnet-5-5` | 600,000 | 1,800 | 3 | 4（#53） |
| A07 | Frontend Agent | 前端開發 | **是** | `claude-sonnet-5-5` | 600,000 | 1,800 | 3 | 4（#53） |
| A08 | Workflow Agent | 流程自動化 | 否（**尚未實作，P6-g2，#72**） | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 6（等 Phase 3） |
| A09 | QA Agent | 自動測試 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 5 |
| A10 | Security Agent | 資安檢查 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 5 |
| A11 | DevOps Agent | 建置及部署 | 否 | `claude-sonnet-5-5` | 200,000 | 600 | 2 | 5 |
| A12 | Maintenance Agent | 維運及修復 | **是**（預設停用） | `claude-sonnet-5-5` | 60,000 | 300 | 0 | 7 |

- 預算＝一次執行可用的 Token（輸入＋輸出）；逾時＝階段逾時；重試＝「重新執行」的上限，**不是**階段自動重試（見 AGENT_RULES.md）。例外：A03 的重試是服務合約重交上限（＋1）；**A05～A07 的重試是檢查失敗後的自動修正輪數上限**（預設 3，#53）。
- 模型 provider 一律 `anthropic`（ADR-0014）；模型名稱限 `ANTHROPIC_PRICES_JSON` 的允許清單（預設 `claude-sonnet-5-5`、`claude-opus-5-5`）。
- **A12 預設停用**：會自動執行修復動作，新安裝與既有環境都由 IT Admin 在 Agent 管理頁啟用（`agents_catalog.py` 的 `enabled_by_default=False`）；停用時異常紀錄照常建立，只是沒有自動診斷。A12 的重試是 0：診斷任務不能「重新執行」，要重新診斷請在異常紀錄按「重新診斷」。
- **A01 的模型、Token 預算、逾時目前沒有作用**：Orchestrator 是純邏輯、不呼叫模型，父任務的預算與逾時是可執行子任務的加總；只有 A01 的「重試」被用來當整個任務的重新執行上限。
- **所屬 Phase** 依規格書 v1.0 第九章：Architect、Database、Frontend、Backend 列在 Phase 4，QA、Security 與 DevOps（CI/CD、部署）在 Phase 5，Workflow 在 Phase 6，Maintenance 在 Phase 7。但 ADR-0001／0012 讓 Phase 3 先做 Application DSL 的生成，所以 A04、A05（介面、資料模型的 DSL 版本）很可能在 Phase 3 就要啟用（A05 目前實作的是程式碼服務的 migration，#53；DSL 資料模型若要由 A05 產生，另外在同一個模組加子圖）；A03 已在 Phase 4 的 #52 先實作「服務合約」，Application DSL 的骨架（app、menu、roles）由 #86 在同一個 A03 模組加子圖。確切歸屬以各 Phase 規劃時的 issue 為準，這一欄是目前的最佳推定。

## 已實作

### A01 Orchestrator

| 項目 | 內容 |
|---|---|
| 位置 | `apps/agent-engine/jb_one_agents/orchestrator/`（`stages.py`、`planner.py`） |
| 工作 | 依 `POST /ai/generate` 建立任務樹：一個父任務（A01、`task_type` generate）＋ 7 個階段子任務；決定下一個可執行階段；由子任務彙總父任務狀態；定義合法的狀態轉換（`TRANSITIONS`） |
| 輸入 | 一句話需求、對話、附件 id（由 API 層交給 Orchestrator 規劃） |
| 輸出 | 任務樹（`agent_tasks`）、狀態與 SSE 事件、`estimated_steps`；不產出文件，不呼叫模型 |
| 工具 | 無 |
| 階段 | `requirement`（A02）、`architecture`（A03）、`database`（A05）、`backend`（A06）、`frontend`（A07）、`build`（A11）、`deployment`（A11）共 7 個。`requirement`、`architecture` 由 worker 執行；其餘 5 個是程式碼階段，建立時 `queued`：架構設計的服務合約沒有任何服務時，worker 把它們改成 `skipped`；有服務時等 Project Owner 確認合約，確認後 worker 依序執行 `database`（A05）、`backend`（A06）、`frontend`（A07）、`build`（建置與檢查，平台邏輯、不呼叫模型；A11 仍未實作），跑到 `deployment`（還沒有 Agent）就停在「建置通過、待合併」（父任務 queued、`result.code_status=awaiting_merge`，#53），由 P4-f（#54）接手。`ui`（A04）、`workflow`（A08）、`testing`（A09）、`security`（A10）不在新任務樹上，但保留 key 與名稱給舊任務樹（Phase 2 建立的 `not_implemented` 子任務）顯示；UI 與流程由 #86 接回，測試與安全檢查在 Phase 5。A12 不在任務樹上 |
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
| 知識庫（#64） | `retrieve` 節點以使用者最新訊息（太短時補專案摘要前 200 字）呼叫 `knowledge_search`（最多 5 段），命中段落以「來源編號 K1…＋標題＋段落序號＋文件 ID」放進上下文，prompt 要求引用時標注編號、不捏造來源。模型在 `cited_sources` 回報實際引用的編號，**五份文件末尾的「## 引用來源」與 `structured.citations`（`document_id`、`chunk_id`、`title`）由程式依檢索結果產生**，沒有命中或沒有引用就沒有這個區塊、`citations` 為空；模型自己寫的區塊與不存在的編號一律丟棄。檢索失敗（Gateway 未設定 embedding、供應商 503、資料庫錯誤）只記 `warning`（`knowledge_search_failed`）並繼續。**純問答**（例如「公司差旅規定是什麼」）模型呼叫 `answer_question`：有命中且答得出來就在 Agent 訊息回答並附來源清單（不產文件、不更新專案摘要）；沒有命中或 `answerable=false` 一律回固定訊息「知識庫沒有相關文件」，不採用模型的內容。純問答的結果帶 `remaining_stages="skipped"`，worker 把之後的架構設計與程式碼階段全部改成 `skipped`（不呼叫 A03～A07），任務直接成功 |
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
| 與 #86 並存 | A03 是同一個模組 `agents/architect/`，每個子圖一個子套件、各自註冊成一個階段：`contract/`（#52，階段 `architecture`）與預留的 `dsl/`（#86，Application DSL 的 app、menu、roles，階段 key 由 #86 決定）。兩者共用 Agent 代碼與 `agents` 表的執行設定，但 prompt、工具、輸出 schema 與圖各自獨立，任務樹上是不同的階段子任務 |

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

API 只能啟用／停用與調每小時上限（`PUT /ops/settings`），不能新增；新增動作要寫模組、補測試、走 PR，並更新這張表。人工按「執行建議的修復」與 Agent 自動執行走同一條路徑（`remediation.service.run_action`）。

| 代碼 | 名稱 | 目標 | 前置檢查 | 執行 | 驗證 |
|---|---|---|---|---|---|
| `rerun_task` | 重跑卡住或逾時的任務（最多一次） | 父任務 id（`task_stuck` 的 target） | AI 生成任務（不是診斷任務）；running 且這次執行超過逾時，或 failed 且原因是逾時；這個任務沒被這個動作重跑過；未達重試上限 | 卡住的先標成逾時失敗，再走 #29 的 `task_controls.prepare_retry`，釋放名額後排入 Celery | 任務回到 queued／running／waiting_user／succeeded 且 retry_count +1 |
| `purge_expired_queue` | 清除過期的佇列訊息 | 佇列名稱（`OPS_REMEDIATION_QUEUES`，預設 agents、ops） | 佇列在允許清單、Redis 可用、有 `expires` 已過的訊息 | 逐筆 `LREM` 過期訊息（沒有 expires 的不動） | 重新掃描，過期訊息為 0 |
| `release_temp_attachments` | 釋放過期的附件暫存檔 | 固定 `attachments` | 儲存目錄存在、有上傳後沒送出且超過 `OPS_TEMP_ATTACHMENT_MAX_AGE_HOURS`（24 小時）的附件 | 刪檔（原檔與縮圖，路徑限制在儲存根目錄）再刪資料列，一次最多 500 筆 | 過期暫存檔為 0、刪掉的檔案已不存在 |

- **總開關**（`ops_settings.auto_remediation_enabled`，預設 `OPS_AUTO_REMEDIATION_ENABLED=true`）：關閉＝「暫停自動修復」，Agent 只診斷不動手；人工按的修復不受影響。
- **每小時上限**：同一個 target 最近一小時實際執行過的次數（人工與 Agent 一起算；refused、precheck_failed 不算）達到上限（動作設定 → 動作模組預設 → `hourly_limit_default`，預設 `OPS_REMEDIATION_HOURLY_LIMIT=2`）時，下一次被拒絕（refused）並轉 waiting_human、通知。
- **稽核**：每次動作結束寫一筆 `ops.remediation.<status>`（觸發者、目標、前置檢查、執行結果、驗證），`remediation_actions.audit_log_id` 指向它；時間軸有 `precheck_*`（動作前驗證）、`action_*`、`verification_*`（動作後驗證）。
- 母單 #43 列的「重啟不健康的程式碼服務 container」「回復健康檢查失敗的正式發布」「回復測試環境的失敗部署」要等 Phase 5 的部署／回復服務，不在這張票。

## 尚未實作（A04、A08～A11）

下列「輸入／輸出」是**規劃方向**（依規格書與 ADR 推導），不是已定案的介面；實作時以該 Phase 的 issue 為準。尚未實作的 Agent 在清單與任務樹上只是佔位：不可啟用、不會被排程、沒有 prompt 與工具。

| 代碼 | 規劃的輸入 | 規劃的輸出 | 備註 |
|---|---|---|---|
| A04 UI | 需求、架構 | 頁面、表單、列表、選單的設計（DSL 頁面定義或設計稿） | 遵守 `DESIGN.md` |
| A08 Workflow | 已確認需求的 `processes`、`roles`、應用 DSL（資料模型、簽核定義、頁面）、知識庫檢索結果 | 自動化流程定義清單（觸發、節點圖、收件人規則、需要的外部連線，以 draft 寫入 `automation_flows`）與「需人工提供」清單；簽核定義屬於 DSL，不由它產生自動化流程 | **P6-g2（#72），要等 Phase 3**（DSL 與簽核定義）；簽核在 Metadata Runtime（ADR-0011），n8n 只做周邊；產出前以白名單驗證節點（ADR-0016），**不得使用 Code 節點**；平台側的流程表、API、節點與收件人解析已在 P6-b、P6-c 完成 |
| A09 QA | DSL 或程式碼、驗收條件 | 測試案例、測試報告、錯誤分析 | 只用合成資料（ADR-0004） |
| A10 Security | DSL 或程式碼、相依套件 | 掃描報告與修正建議 | — |
| A11 DevOps | 通過測試的版本 | 建置、測試環境部署紀錄 | 正式發布一律人工核准（ADR-0008） |

## Gateway 與知識庫給 Agent 的能力（P6-f，#70）

Agent 只透過 `AgentRuntime` 與 AI Gateway 取得下列能力，不直連任何供應商或資料表。Requirement Agent 已在 #64 接上知識庫檢索（見上方 A02 的「知識庫」）；Workflow Agent（A08）**尚未實作**，P6-g2（#72）等 Phase 3。

### Gateway：`embed()`

| 項目 | 內容 |
|---|---|
| 介面 | `await gateway.embed(texts, metadata=RequestMetadata(...), input_type="document" \| "query" \| None) -> EmbedResponse`（`call_id`、`provider`、`model`、`vectors`、`usage`、`latency_ms`、`cost_twd`、`masked_hits`、`dimensions`） |
| 限制 | 單次最多 `AI_EMBEDDING_MAX_BATCH`（預設 64）段，呼叫端自己分批；向量維度一定等於 `AI_EMBEDDING_DIMENSIONS`，不符拒絕且不重試 |
| 資料保護 | 每段先遮罩，只送遮罩後文字（ADR-0004、0015）；每月成本上限、熔斷、逾時與退避重試同 `complete()` |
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
4. 把 `agents_catalog.py` 與 `orchestrator/stages.py` 的 `implemented` 改為 `True`、補預設模型與預算；跑 seed（已存在的列只更新 `implemented`；剛從未實作變成已實作的 Agent，seed 會把它改成 `enabled`，之後 IT Admin 在 Agent 管理頁停用不會被 seed 覆寫）。
5. 更新本文件與 `AGENT_RULES.md` 的工具清單。
