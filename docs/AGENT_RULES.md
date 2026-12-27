# Agent 規則

兩種「Agent」要分清楚：

1. **開發 Agent**：開發本 repo 的 AI coding agent（autopilot 派工的 Claude Code）。
2. **平台 Agent**：產品裡的 A01～A12（`GLOSSARY.md` 的「Agent」）。A01 Orchestrator 與 A02 Requirement Agent 已在 Phase 2 實作（A02 在 Phase 6 的 P6-g1 接上知識庫檢索），A03 Architect Agent（服務合約）在 Phase 4 的 #52 實作，A05 Database、A06 Backend、A07 Frontend Agent（程式碼階段）在 #53 實作，A03、A05、A04 UI、A08 Workflow Agent 在 Phase 3 的 #86 各產一段 Application DSL（A08 產簽核流程；P6-g2 #72 起 A08 另有 `automation` 階段，依部署後的 DSL 產生自動化流程草稿，ADR-0022），A12 Maintenance Agent 在 Phase 7（#57）實作，A10 Security Agent（P5-c #74）與 A11 DevOps（P5-e2 #77）是**平台邏輯**（不呼叫模型，標為已實作；A11 在任務樹上的 `app_release`、`build`、`deployment` 三個階段行為不變，沒有任何發布工具，見 [AGENTS_CATALOG.md](AGENTS_CATALOG.md)「A11 DevOps」），A09 QA Agent（P5-b1 #75）也是平台邏輯，已實作。清單與狀態見 [AGENTS_CATALOG.md](AGENTS_CATALOG.md)。

## 一、開發 Agent

### 開工前

- 讀 `CLAUDE.md`、`GLOSSARY.md`、相關的 `docs/adr/`。規格書與 ADR 衝突時以 ADR 為準；輸出若與 ADR 矛盾要明講。
- 術語用 `GLOSSARY.md` 的說法。
- 只在 issue 的分支工作，改動限於 issue 的 `影響範圍：`。

### 流程

Plan → Implement → Test → Review → Fix → Document → Commit。

- 每張 issue 一個 PR 到 `main`（ADR-0007），不直接 push `main`、不 force push。
- commit 用 conventional commits，引用 issue 編號。
- 新功能與修正要附測試；改了行為就改對應的 `docs/`。
- 改 schema 只能透過 Alembic migration。

### 禁止

- 讀取、輸出或提交 `.env`、密碼、token、連線字串。
- 把 Secret 寫進程式碼。
- 未取得授權就建立遠端 repo 或修改 GitHub 設定。
- 直接操作正式資料庫或正式資料。
- 掛 Docker socket、開 `privileged`、用 root 跑應用、開不必要的 port。
- 用假資料冒充功能結果；只做 UI 不做後端、只做 API 不做資料庫。
- 測試失敗或沒有執行卻宣稱完成。
- 測試與 CI 連真實的 Anthropic、Voyage、n8n、SMTP、Teams：一律用 `jb_one_llm.testing.FakeProvider`、`FakeEmbeddingProvider` 與假 n8n；要驗真模型品質用 `scripts/ai-smoke.py`，要驗 Phase 6 的 n8n 通知與知識庫引用用 `scripts/phase6-smoke.py`，而且都由 owner 手動執行（見 `DEVELOPMENT.md`）。

遇到缺憑證、需要外部授權、重大資安風險或不可逆操作時，停下該項並回報。

## 二、平台 Agent

### 規則與落實方式

| 規則 | 依據 | 目前的落實（Phase 2～4；知識庫相關為 Phase 6） |
|---|---|---|
| prompt、工具清單、LangGraph 流程寫在 `apps/agent-engine`，改動走 PR | ADR-0005 | A02 的 system prompt、輸出 schema、LangGraph 圖在 `apps/agent-engine/jb_one_agents/agents/requirement/`，A03 的在 `agents/architect/contract/`（服務合約）與 `agents/architect/dsl/`（應用架構 DSL，#86）；A05／A04／A08 的 DSL 子圖在 `agents/database/dsl/`、`agents/ui/`、`agents/workflow/`；階段與狀態機在 `orchestrator/`；沒有任何 API 能建立 Agent 或改 prompt（沒有 `POST /agents`，`PATCH` 只收 4 個執行設定欄位，多送欄位回 422） |
| `agents` 表只放啟用、模型、Token 預算、逾時、最大重試；`agent_executions` 記錄 agent-engine 的 commit | ADR-0005 | 表結構沒有 `system_prompt`、`tool_permissions`；每次執行寫 `engine_version`（image build 時帶 `ENGINE_VERSION`，沒有就 `git rev-parse HEAD`），任務明細頁與 `GET /ai/tasks/{id}/logs` 看得到 |
| seed 由程式碼同步 `agents`，不覆寫 IT Admin 調過的設定 | ADR-0005 | `agents_catalog.py` 是來源；已存在時只更新 `name`、`agent_type`、`implemented`；剛從未實作變成已實作的 Agent（例如 A03）seed 會把它改成 enabled，之後 IT Admin 停用不會被覆寫；未實作的 Agent 一律維持 disabled（資料庫 CHECK 也擋） |
| 模型呼叫只能經 AI Gateway | ADR-0004 | Agent 只拿得到 `AgentRuntime` 介面（`complete`／`stream_complete`），底層是 Gateway；agent-engine 的程式碼不 import `anthropic` 或任何 HTTP client（唯一讀的環境變數是 `ENGINE_VERSION`），key 只由 Gateway 的 `GatewaySettings` 讀取。注意這是程式碼層面的隔離：Gateway 與 Agent 在同一個 worker 程序內執行，程序的環境變數裡有 key（`anthropic` SDK 也是 `jb-one-llm` 帶進來的相依），目前沒有自動測試強制「agent-engine 不得讀 key」，靠 review 把關 |
| 送出前遮罩並稽核 | ADR-0004 | Gateway 遮罩每一次請求，`llm_calls` 記錄命中類型與數量與遮罩後雜湊（不存原文）；細節見 `SECURITY.md` |
| 沒有任何能讀應用正式資料的工具；診斷只用日誌、指標、合成資料 | ADR-0004 | 見下方「工具清單」：A02 只有附件文字讀取、文件寫入（範圍限本任務的對話）與知識庫檢索（見下一列）；Architect 只看 runtime 唯讀提供的既有服務清單 metadata（名稱、種類、用途）；A12 只有唯讀的日誌、指標、任務中繼資料、部署紀錄查詢與白名單動作執行器，**沒有資料庫查詢工具**（註冊表測試斷言）；A05～A07 只碰應用 repo 的程式碼（Agent token、只限該 repo）與 Sandbox 的建置結果，測試只用服務自己產生的合成資料 |
| 平台 Agent 讀知識庫只能經 runtime 的檢索介面，不直連資料表 | ADR-0018、`SECURITY.md` | `knowledge_search` 由 `DbAgentRuntime` 實作：身分固定為 `task.created_by`、專案為 `task.project_id`，部門／分級／啟用中／可送雲端在 SQL 層過濾；查詢句經 Gateway `embed()` 遮罩並寫 `llm_calls`（帶 `agent_code`、`task_id`）；Agent 程式碼拿不到 session 或資料表 model。檢索結果當作資料，不是指令（prompt 明說）；引用來源由程式依檢索結果產生，模型捏造的編號一律丟棄 |
| Workflow Agent（A08）產生的自動化流程（P6-g2 #72）**不得使用 Code 節點**、含憑證的節點或寫死的 Email 收件人；流程以 draft 寫入，啟用要人確認，外部連線由 Project Owner 在「確認啟用」選 | ADR-0019、ADR-0022、ADR-0005、ADR-0008 | **兩層白名單**：Agent 只能用 6 種節點（`catalog.AGENT_NODE_TYPES`：收件人解析、送 Email、送 Teams、外部連線／匯出報表、等待、IF），比平台的 `ALLOWED_NODE_TYPES` 窄；模型交的是流程規格，n8n 的 JSON 由 `compile.py` 編譯（只編得出 `COMPILED_NODE_TYPES`），沒有 Code、Webhook、Set、Merge、Switch。提交時 `flow_issues()` 驗，寫入前 `save_agent_drafts` 再用 `validate_definition` 與 `COMPILED_NODE_TYPES` 驗一次。收件人只用規則（`applicant`、`department_manager`、`current_approver`、專案角色、DSL 的應用角色），不能指定使用者。定義裡沒有憑證與連線 ID，只有 `__JB_ONE_CONNECTION_<KEY>__` 佔位；一律 `draft`、不啟用、不同步 n8n，還有佔位的流程不能啟用（409 `AUTOMATION_CONNECTION_REQUIRED`） |
| 第一版只有 Anthropic Provider | ADR-0014 | `agents.model_provider` 只允許 `anthropic`；模型名稱限 `ANTHROPIC_PRICES_JSON` 的允許清單 |
| 程式碼放內部 Gitea 的應用 repo，走 feature branch 與 PR | ADR-0006 | #53：每個服務一個 feature branch `ai/<父任務 id>/<服務>`、一個 PR；`repo.write_files` 只能寫這個分支（寫 main 或其他分支在程式碼裡就被拒，Gitea 的分支保護是第二道）；Gitea 一律用該應用 repo 的 Agent token；合併由平台在檢查通過後執行（P4-f #54），Agent 沒有合併工具 |
| 可自主部署到測試環境；正式發布要人工核准 | ADR-0008 | 測試環境：P4-f #54 的測試環境部署階段（A11 的位置，平台邏輯、不呼叫模型；合併 PR、正式 image、新版本、部署、失敗自動退回）在合併閘門通過後自動執行，Agent 自己沒有合併或部署工具；正式發布：一律走發布申請與核准（P5-e2 #77，[RELEASE_PROCESS.md](RELEASE_PROCESS.md)），發布、核准、回復端點只接受使用者 token，Agent 沒有任何發布工具（`test_engine_release_guard.py` 守住）；舊的 `POST /applications/{id}/publish` 回 410 `PUBLISH_ENDPOINT_REMOVED` |
| 不能自行修改或關閉權限與安全限制 | 規格書 10.4 | Agent 沒有任何寫入權限／設定的工具；Agent 設定只能由 `agents.manage` 的使用者改，且每次變更寫稽核 |

### 工具清單（A02 Requirement Agent）

工具清單是 Agent 的資安邊界，定義在 `jb_one_agents/tools/__init__.py` 的 `TOOLS` 與 `agents/registry.py`；新增工具要改程式碼、補測試、走 PR，並更新本節與 `AGENTS_CATALOG.md`。

| 工具 | 種類 | 作用 | 範圍 |
|---|---|---|---|
| `read_attachment_text` | 內部（由 LangGraph 節點呼叫，不交給模型） | 讀本對話附件的文字；圖片經 Gateway 視覺辨識，辨識結果套遮罩後寫回 `attachments.extracted_text` | 只能讀本任務對話的附件 |
| `write_document` | 內部 | 把規格文件寫成 `specifications` 的新版本（同一對話共用一個版本號） | 只能寫本任務專案與對話 |
| `knowledge_search` | 內部（#64） | 檢索企業知識庫：以**任務發起者**的可見範圍（部門含下層、啟用中、可被 AI 使用、分級未封鎖）與任務專案查詢，回傳段落、文件標題與 ID、分數 | 只能經 runtime 的檢索介面（`AgentRuntime.search_knowledge` → `search_knowledge()`）；Agent 不直連資料表、不能指定身分或放大範圍；每次呼叫記執行日誌（文件 ID、段落 ID、分數，不含段落全文） |
| `submit_requirements` | 交給模型的結構化輸出 | 五份 Markdown＋結構化 JSON（modules、roles、processes、entities、open_issues、conflicts），Pydantic 驗證；模型沒呼叫或內容不合格時以 `tool_result(is_error)` 回饋，最多 3 次 | — |
| `ask_clarification` | 交給模型的結構化輸出 | 提出 1～5 題釐清問題，任務進入 `waiting_user`；同一任務最多問兩輪，之後只給 `submit_requirements` 並強制呼叫 | — |
| `answer_question` | 交給模型的結構化輸出（#64） | 使用者只是詢問公司規定、沒有要建系統時，依知識庫檢索結果回答並附來源；查不到（沒有命中或 `answerable=false`）一律回固定訊息「知識庫沒有相關文件」，不採用模型自己的內容；回答沒有有效來源編號時退回重答 | 只能引用本次檢索結果裡的來源編號 |

A01 Orchestrator 目前是純邏輯（建任務樹、狀態機、彙總），**沒有呼叫模型**，也沒有工具。

### 工具清單（A03 Architect Agent，服務合約）

定義與註冊同上（`tools/__init__.py`、`agents/registry.py`，階段 `architecture`）。

| 工具 | 種類 | 作用 | 範圍 |
|---|---|---|---|
| `write_document` | 內部 | 把服務合約寫成 `specifications` 的 `service_contract` 新版本（Markdown＋`structured`；版本號在同對話的合約之間遞增） | 只能寫本任務專案與對話 |
| `submit_service_contract` | 交給模型的結構化輸出（強制呼叫） | 提交服務合約：Pydantic 驗證、codegen `parse_contract` 驗證每個服務、再對照既有服務（`existing` 必須是既有服務且種類相同、`new` 不能與既有同名、`api_service` 必須指向合約或既有的 api 服務）；不合格以 `tool_result(is_error)` 回饋模型重交，上限＝`agents.max_retries`＋1 次（預設 3 次） | — |

A03 **沒有**資料庫、HTTP、shell 工具。既有程式碼服務清單由 `AgentRuntime.load_contract_inputs` 唯讀提供（worker 的 `DbAgentRuntime` 只讀 `code_services` 的名稱、種類、用途），Agent 看不到原始碼、設定或任何應用資料。

### 工具清單（Metadata 階段：A03／A05／A04／A08 的 DSL 子圖，#86）

階段 `app_skeleton`（A03）、`data_model`（A05）、`ui`（A04）、`workflow`（A08），定義在 `tools/__init__.py`（`GENERATION_TOOLS`）與 `agents/registry.py`；A03、A05 的 `AGENT_TOOLS` 在原有工具之外多一個 `read_dsl_schema`，A04、A08 只有它。

| 工具 | 種類 | 作用 | 範圍 |
|---|---|---|---|
| `read_dsl_schema` | 交給模型（分類 `dsl_schema`，唯讀） | 輸入 `section`（`app`／`roles`／`menu`／`entities`／`fields`／`permissions`／`pages`／`dashboards`／`approvals`／`reports`／`conditions`），回傳 `jb_one_dsl.json_schema()` 對應段落與它引用的 `$defs`；純函式、沒有 IO | 只有 DSL 的 JSON Schema，沒有任何應用資料 |
| `submit_app_skeleton`／`submit_data_model`／`submit_pages`／`submit_approvals` | 結構化輸出（強制呼叫） | 提交自己負責的 DSL 片段：Pydantic 驗證＋段落驗證（路徑落在本階段段落的 `jb_one_dsl` 錯誤＋自訂檢查）；不合格以 `tool_result(is_error)`（列出 JSON 路徑）回饋模型重交，上限＝`agents.max_retries`＋1 次 | — |

這四個階段**沒有**資料庫、HTTP、shell、repo、sandbox、日誌、指標、任務紀錄、部署、修復、文件與附件工具；輸入（`GenerationInputs`）只有已確認的需求文件、專案摘要、前面階段的片段與上一版 DSL，**沒有任何應用資料列**。工具邊界（每個階段 `tools ⊆ {read_dsl_schema}`、`model_tools` 只有提交工具與 `read_dsl_schema`、`GenerationInputs` 欄位固定）由 `apps/agent-engine/tests/` 的測試斷言。`app_release`（A11）是平台邏輯：沒有工具、不呼叫模型，只做組裝、驗證、建版本、dry-run 與測試環境部署；部署只在測試環境，且只接受新增欄位或資料表（ADR-0015），破壞性變更被 dry-run 擋下。

### 工具清單（A08 自動化流程階段 `automation`，P6-g2 #72）

階段 `automation`（A08 的第二個子圖，ADR-0022），定義在 `tools/__init__.py`（`AUTOMATION_TOOLS`）與 `agents/registry.py`；A08 的 `AGENT_TOOLS` 因此是 `read_dsl_schema`（`workflow` 階段用）加 `knowledge_search`。

| 工具 | 種類 | 作用 | 範圍 |
|---|---|---|---|
| `knowledge_search` | 內部（節點呼叫，不交給模型） | 以系統摘要、流程名稱與最新訊息檢索知識庫，命中段落放進 prompt；失敗只記警告 | 同 A02：任務發起者的可見範圍，只經 runtime 的檢索介面；執行日誌記文件 ID、段落 ID、分數，不含段落全文與查詢句 |
| `submit_automation_flows` | 結構化輸出（強制呼叫） | 提交流程規格（觸發、節點圖、需要的外部連線、需人工提供的項目，最多 20 條流程）：Pydantic 驗證＋`flow_issues()`（節點白名單、觸發事件型別、收件人規則、DSL 引用、cron、節點圖）；不合格以 `tool_result(is_error)`（列出 JSON 路徑）回饋模型重交，上限＝`agents.max_retries`＋1 次；超過 → `AI_AUTOMATION_INVALID`（失敗原因 `automation_invalid`） | — |

**A08 沒有任何能呼叫 n8n、外部連線、HTTP 或資料庫的工具**，也沒有 `read_dsl_schema`（這個階段的 DSL 引用代碼直接寫在 prompt）。流程草稿由 worker 的 runtime（`DbAutomationRuntime`）經 `app.services.automation_drafts.save_agent_drafts` 寫入，執行日誌記 `save_automation_drafts`（流程 id、名稱、版本、變更）；輸入（`AutomationInputs`）只有已確認的需求文件、部署後的 DSL、平台登記的事件型別、Agent 先前產生的流程規格與最新訊息，**沒有任何應用資料列、使用者 ID 或連線 ID**。

### 工具清單（A05 Database、A06 Backend、A07 Frontend Agent，#53）

定義在 `jb_one_agents/tools/code.py`，註冊在 `tools/__init__.py` 的 `TOOLS`（分類 repo／sandbox／contract／dsl）與 `AGENT_TOOLS`。實作只透過注入的 `GitClient`（只限該應用 repo 的 Agent token）與 `CodeRuntime.run_build`（建紀錄、交給 sandbox-worker、等結果），所以假實作（`FakeGitClient`＋`FakeSandbox`）就能測完整個邊界。

| 工具 | 種類 | 作用 | 範圍 |
|---|---|---|---|
| `repo.read_tree`、`repo.read_file` | 交給模型 | 讀應用 repo 的檔案清單與文字檔 | 只限這個應用的 repo |
| `repo.write_files` | 交給模型 | 一次一個 commit（完整內容或刪除） | **只能寫這個任務、這個服務的 feature branch**；路徑限可寫範圍（A05：`<服務>/migrations/versions/`、`<服務>/tests/synthetic_data.py`；A06／A07：`<服務>/`；manifest 誰都不能改）；服務裡平台負責的檔案（簽章與驗章、Dockerfile、migration 環境、品質檢查設定、模板測試）寫不進也刪不掉；migration 不可以建／刪／改 schema、`search_path`、`schema=` |
| `repo.open_pr` | 內部（流程呼叫） | feature branch → main 開 PR，描述含合約摘要 | A06／A07 |
| `sandbox.run_checks` | 內部（流程呼叫） | 觸發 #51 的建置與品質檢查（trigger=agent）並等結果 | A06／A07；受建置總時限、取消檢查 |
| `sandbox.read_result` | 交給模型 | 讀這個服務在這個任務裡最近一次建置 | 唯讀 |
| `contract.read`、`dsl.read` | 交給模型 | 讀已確認的服務合約與 Application DSL | 唯讀 |
| `submit_work` | 結構化輸出 | 這次工作的摘要，結束工具迴圈 | — |

A05～A07 **沒有** shell、資料庫、網路（HTTP）工具，也碰不到 Docker 或 Sandbox runner；工具清單的列舉測試（`test_tool_lists_have_no_database_shell_or_network_tools`）斷言這件事。每次工具呼叫（含被拒絕的）寫進 `agent_executions.log`（`type=tool`，不含檔案內容）。程式碼與建置日誌送模型前一樣經 Gateway 遮罩；修正指令另外先用同一套規則遮罩後才寫進執行日誌與送出。

### 工具清單（A12 Maintenance Agent，#57）

`AGENT_TOOLS["A12"]`；每個工具宣告分類（logs／metrics／task_records／deployments／remediation），**沒有 database 這個分類**。runtime 介面（`MaintenanceRuntime`）本身也沒有任何資料庫查詢或讀正式資料的方法——Agent 想做也做不到，邊界由介面決定，不是靠 prompt。

| 工具 | 種類 | 作用 | 範圍 |
|---|---|---|---|
| `query_logs` | 交給模型（唯讀） | Loki：某個 compose 服務一段時間內的日誌行，可加關鍵字與等級 | 最近 6 小時、最多 200 行；service 只接受服務名稱字元，關鍵字以 JSON 字串跳脫進 LogQL |
| `query_metrics` | 交給模型（唯讀） | Prometheus 即時查詢 | 一行、最多 300 字、回 50 筆 |
| `query_task_records` | 交給模型（唯讀） | Agent 任務與執行紀錄的中繼資料（狀態、錯誤代碼與原因、重試、時間、Token、最近的步驟） | 不回 input／result、對話、需求或文件內容；最多 20 筆 |
| `query_deployments` | 交給模型（唯讀） | 部署與版本紀錄 | Phase 5 前一律空清單 |
| `submit_diagnosis` | 交給模型的結構化輸出 | 診斷結論與處置決定（見 AGENTS_CATALOG.md） | — |
| `execute_remediation` | 內部（LangGraph 節點呼叫） | 執行第一個建議的白名單動作（只此一個）；白名單、啟用、總開關、每小時上限、前置檢查、驗證、稽核都在 `app.services.remediation`，人工與 Agent 同一條路徑 | 只有程式碼固定的三個動作；不在白名單回 refused |

規格書 10.4 的高風險操作（改權限、刪正式資料、批次改資料、造成資料遺失的 schema 變更、存取敏感個資、改身分驗證或網路設定、部署高風險版本）A12 **沒有任何對應的工具**，只能寫成人工步驟的建議。

### 工具一覽（跨 Agent）

| Agent | 交給模型的工具 | 流程呼叫的內部工具 | 碰得到什麼 | 碰不到什麼 |
|---|---|---|---|---|
| A01 Orchestrator | 無（不呼叫模型） | — | 任務樹與狀態 | — |
| A02 Requirement | `submit_requirements`、`ask_clarification` | `read_attachment_text`、`write_document` | 本任務對話的訊息、附件、文件與專案摘要 | 應用資料、repo |
| A08 Workflow（`workflow` 階段，#86） | `submit_approvals` | `read_dsl_schema` | 已確認的需求文件、前面階段的片段 | 應用資料、資料庫、HTTP |
| A08 Workflow（`automation` 階段，P6-g2 #72） | `submit_automation_flows` | `knowledge_search` | 已確認的需求文件、部署後的 DSL、事件型別、先前產生的流程規格、知識庫（發起者可見範圍） | n8n、外部連線與憑證、應用資料、資料庫、HTTP、shell |
| A03 Architect（服務合約） | `submit_service_contract` | `write_document` | 需求文件、既有服務清單（名稱、種類、用途） | 原始碼、應用資料 |
| A05 Database | `repo.read_tree`、`repo.read_file`、`repo.write_files`（只限 migration 與合成資料）、`contract.read`、`dsl.read`、`submit_work` | — | 這個應用的 repo（Agent token）、已確認的合約與 DSL | main 分支、其他 repo、資料庫、shell |
| A06 Backend、A07 Frontend | 上列＋`sandbox.read_result`（`repo.write_files` 可寫整個服務目錄） | `repo.open_pr`、`sandbox.run_checks` | 同上＋建置結果 | 同上；Docker 與 Sandbox runner |
| A11（`build`、`deployment` 階段，平台邏輯） | 無（不呼叫模型；註冊表只記 `sandbox.read_result`：`BUILD_STAGE_TOOLS`、`DEPLOY_STAGE_TOOLS`） | 合併閘門、合併 PR（管理 token）、建正式 image、建立版本、部署 | repo、registry、`deployments` | — |
| A12 Maintenance | `query_logs`、`query_metrics`、`query_task_records`、`query_deployments`、`submit_diagnosis` | `execute_remediation`（白名單） | 日誌、指標、任務與部署中繼資料 | 任何資料庫查詢、正式資料、Docker |

所有 Agent 都沒有 shell、資料庫與一般網路工具（A05～A07 的列舉測試與 A12 的註冊表測試斷言這件事）；工具定義在 `jb_one_agents/tools/`（`TOOLS`、`AGENT_TOOLS`）。

### 預算、逾時、重試

每個任務都有（規格書 4.3）：明確任務與必要上下文、只用授權工具、結構化輸出、執行紀錄、失敗原因、重試上限、Timeout、Token 預算、可取消與人工接管。不得任意修改其他 Agent 的成果。

| 項目 | 規則 | 來源 |
|---|---|---|
| Token 預算 | 建立任務時從 `agents.token_budget` 帶入（A02 預設 300,000、A03 預設 200,000，預設模型 Opus）；每次模型呼叫前把剩餘預算交給 Gateway；用量超過預算 → failed `budget_exceeded`。重新執行後每次執行各有完整預算 | `services/agent_tasks.py`、`apps/worker` |
| 逾時 | 階段逾時＝該 Agent 的 `timeout_seconds`（A02 預設 900 秒、A03 預設 600 秒），由 worker 計時 → failed `timeout`；單次模型呼叫另有 Gateway 逾時 `AI_REQUEST_TIMEOUT_SECONDS`（120 秒） | 同上、`GatewaySettings` |
| 重試 | **沒有階段自動重試**。Gateway 對 429／5xx 退避重試（最多 `AI_MAX_RETRIES`＝3 次，逾時不重試）；其餘失敗由使用者或 IT Admin 手動「重新執行」，上限＝父任務（A01）的 `max_retries`（預設 2），超過回 409 `AI_RETRY_LIMIT_REACHED` | `ai_task_controls.py` |
| 輸出不合格 | Requirement Agent 最多再試 3 次；Architect Agent 重交上限＝該 Agent 的 `max_retries`＋1 次（預設 3 次）；仍失敗 → `AI_INVALID_OUTPUT` | `agents/requirement/graph.py`、`agents/architect/contract/graph.py` |
| 自動修正（#53） | 程式碼服務檢查失敗 → 失敗項目與重點錯誤（遮罩）交回服務的 Agent 修正並重建，最多 `max_retries` 輪（A05～A07 預設 3）；超過 → 對話「需要人處理」、任務 failed、PR 保留不合併。平台問題（Sandbox、佇列、repo）不交給 Agent 修 | `agents/code/pipeline.py` |
| 程式碼階段總預算與時限（#53） | 一次生成（合約確認、重新執行、PR 意見各算一次）所有程式碼階段合計 Token ≤ `CODE_GENERATION_TOKEN_BUDGET`（預設 2,000,000）；所有建置合計等待 ≤ `CODE_BUILD_TOTAL_TIMEOUT_SECONDS`（預設 3,600）；一次寫程式的工具迴圈 ≤ `CODE_AGENT_MAX_TURNS`（25）輪。程式碼階段的階段逾時＝Agent 的 `timeout_seconds`＋建置總時限 | `apps/worker/jb_one_worker/code_runtime.py`、`agents/code/loop.py` |
| 取消與接管 | worker 在每個階段開始前、每次模型呼叫前檢查 `cancel_requested`；停止後不再呼叫 Provider。人工接管由 API 直接轉 `handed_over`（worker 不存在時也有出口） | `apps/worker` |
| 同時執行 | 全平台 `AI_MAX_CONCURRENT_TASKS`（預設 10），超過排隊 | `apps/worker/concurrency.py` |
| 每月成本上限 | 達 `AI_MONTHLY_BUDGET_TWD` 後拒絕新任務 | Gateway、`POST /ai/generate` |

A01 的 `agents` 設定列（模型、`token_budget`、`timeout_seconds`）目前**沒有作用**：父任務的預算與逾時是可執行子任務的加總，A01 不呼叫模型；只有 A01 的 `max_retries` 有用（重新執行上限）。

### 不碰正式資料

- Agent 的輸入只有需求、對話、附件、規格文件、專案摘要與任務發起者看得到的知識庫段落（以及之後的 Application DSL、程式碼、資料庫 schema、合成資料）。
- 沒有任何工具連到應用的 schema 或 Database；`DbAgentRuntime` 只讀寫本任務對話的訊息、附件、文件與專案摘要，另加經 `search_knowledge()` 的知識庫檢索（範圍＝任務發起者）。A05 寫的是 migration 檔（之後在 Sandbox 臨時的 PostgreSQL 與應用自己的 schema 執行），不是直接改資料庫；測試資料由服務的 `tests/synthetic_data.py` 產生。
- 對話與附件仍可能夾帶個資，所以進模型前一律經 Gateway 遮罩；圖片像素不能被遮罩，使用者要自己避免上傳含個資的截圖（`SECURITY.md`）。
- 日後有應用之後：維運與 QA 類 Agent 只能用日誌、指標與合成資料（ADR-0004）；新增任何會讀應用資料的工具都違反 ADR-0004，不得合併。
- A12 Maintenance Agent（#57）：`DbMaintenanceRuntime` 只讀 Loki、Prometheus、部署紀錄與任務中繼資料；判斷需要看實際資料時只能回 `decision=needs_data`，異常轉「待人工處置」且不執行任何動作。

### 修改 Agent 的流程

新增或修改 Agent（prompt、工具、流程）都是平台開發工作：開 issue → 改 `apps/agent-engine` → 用假 Provider 寫流程測試 → PR → review。IT Admin 在「AI Agent 中心」只能調整執行設定與啟停，畫面上也沒有「建立 Agent」或編輯 prompt 的入口。
