# 系統架構

本文件分兩部分：**現在已經做出來的**（Phase 0～4，加上 Phase 5 的資安掃描閘門、應用正式環境、發布與回復、QA 與部署管理中心（P5-c、P5-e1、P5-e2、P5-b1、P5-f；P5-b2 #140 hold），加上 Phase 7 的監控與維運底座，以及 Phase 6 不依賴 Phase 3 的部分：事件 outbox、n8n 執行器、自動化流程、外部連線、通知、知識庫與 Agent 檢索；Phase 3 的 MVP 範圍——生成、Runtime、簽核、Dashboard、測試環境部署——已全部實作，見 [../PHASE_3_REPORT.md](../PHASE_3_REPORT.md)），以及**已決定但還沒做的**（依 `docs/adr/`）。Phase 4 程式碼服務的端到端流程（合約→程式碼→建置→合併→部署→回復）見 [CODE_SERVICES.md](CODE_SERVICES.md) 開頭的流程圖。術語見 `GLOSSARY.md`。與規格書衝突時以 ADR 為準。

## 一、目前的架構（Phase 0～5、Phase 6 的可獨立部分、Phase 7）

```mermaid
flowchart LR
    B[瀏覽器] -->|"127.0.0.1:3000"| W["web（Next.js 16）"]
    B -->|"REST（Bearer）＋SSE（ticket）"| A["api（FastAPI）127.0.0.1:8000"]
    A --> P[("postgres（PostgreSQL 18 + pgvector）")]
    A --> R[("redis（Redis 8）")]
    A -->|"Celery delay（queue agents）"| R
    R -->|"取任務"| K["worker（Celery）"]
    K --> AE["agent-engine（LangGraph）<br/>程序內函式庫"]
    AE --> GW["AI Gateway（integrations/llm）<br/>程序內函式庫"]
    GW -->|"遮罩後的請求"| LLM["Anthropic Messages API"]
    GW -->|"llm_calls"| P
    K -->|"agent_tasks、task_events、specifications"| P
    K -->|"PUBLISH project:id"| R
    A -->|"測試連線、專案摘要重新整理、知識庫上傳與檢索"| GW
    GW -->|"embed()：遮罩後的文字"| VOY["Voyage AI"]
    DP["event-dispatcher<br/>（同 api image）"] -->|"認領 event_outbox、排程到期"| P
    DP -->|"POST＋HMAC 簽章"| N8N["n8n（內部網路）"]
    A -->|"啟用／停用流程：n8n REST API"| N8N
    N8N -->|"平台節點：內部簽章呼叫"| A
    A -->|"SMTP、Teams、外部 HTTP（憑證在平台）"| EXT["郵件伺服器、Teams、外部系統"]
    N8N -.->|"n8n schema（受限 Role）"| P
    A -->|"建立應用 repo（integrations/git）"| G["gitea（內部 Gitea）"]
    A -->|"Celery（queue sandbox）"| R
    K -->|"程式碼階段：Agent token 讀寫 feature branch、開 PR（#53）"| G
    K -->|"程式碼階段：建置排入 sandbox 佇列（#53）"| R
    B -->|"manifest（Bearer）127.0.0.1:8001"| RT["runtime（Metadata Runtime）"]
    RT -->|"runtime／runtime_admin 角色"| P
    RT -->|"訂閱 app-invalidated"| R
    A -->|"重設測試資料（內部密鑰）"| RT
    K -->|"部署（內部密鑰）"| RT
    K -->|"PUBLISH app-invalidated"| R
    R -->|"取建置"| SW["sandbox-worker（Celery）"]
    SW -->|"Agent token：讀程式碼、狀態檢查"| G
    SW -->|"code_service_builds、task_events"| P
    SW -->|"Docker socket"| D["主機 Docker：用過即丟的 Sandbox 容器<br/>（--network none／internal 網路＋臨時 PostgreSQL）"]
    RG["registry（內部 image registry）"]
    SW -->|"docker push／依 digest 拉取"| RG
    SW -->|"啟動、移除服務 container"| SC["服務 container（internal 網路 code-services）"]
    A -->|"代理 /api/v1/apps/{code}/svc/…（簽章身分，暫放 api）"| SC
    K -->|"部署階段：管理 token 合併 PR（P4-f）"| G
    K -->|"派 sandbox 工作：正式 image、啟動服務"| R
```

P4-a（#47）先把 Phase 4 的基礎放進來：`gitea`、`registry` 兩個 compose 服務，`integrations/git` 的 Gitea client，以及 `applications` 等資料表與唯讀 API。`registry` 放 Sandbox 的 base image（`make sandbox-images-push`，選用）與 P4-f（#54）起合併後建出來的正式服務 image（依 digest 拉取）。

\#82 加入 **Metadata Runtime**（`apps/runtime/jb_one_runtime`）：獨立的 FastAPI 服務（compose 服務 `runtime`、port 8001，與 api 同一個 image），只用 `runtime`／`runtime_admin` 兩個受限的資料庫角色。它提供應用的 manifest（使用者看得到的選單、頁面、實體與權限）、並經內部介面為 worker 執行部署（建立 `app_<code>_test` schema 與資料表）、為 api 重設測試資料。見下方「Metadata Runtime 與部署」。

P5-e1（#139）建立**應用正式環境**（ADR-0020）：runtime 同時服務正式（`/runtime/prod/apps/{code}/...`，讀 `applications.current_version_id`）與測試（`/runtime/test/apps/{code}/...`，讀 `test_version_id`；舊的 `/runtime/apps/{code}/...` 是 Phase 5 期間保留的測試別名）兩個環境；正式環境的資料庫角色拆成擁有者與請求角色；worker 的內部函式 `deploy_production`／`rollback_production` 負責備份、套用、服務、健康檢查與部署當下的自動回復，**沒有任何公開端點能建立正式部署**；prod compose 組合新增 Nginx 反向代理。見下方「Metadata Runtime 與部署」「應用正式環境」。

P4-c（#51）加入程式碼服務的建置與品質檢查：`code_services`／`code_service_builds` 資料表與 API、`apps/runtime/sandbox`（`jb_one_sandbox`）的 Sandbox runner，以及獨立的 `sandbox-worker`（只聽 `sandbox` 佇列、唯一掛 Docker socket 的容器）。流程：api 建 `queued` 的建置並排入佇列 → sandbox-worker 取併發名額 → 用該應用 repo 的 Agent token 取出服務目錄 → Docker 建 image → 檢查容器跑 Ruff／mypy／pytest 或 ESLint／tsc／vitest，worker 程序內跑秘密掃描與 Dockerfile 檢查 → 結果寫 `checks`、推 `build.*` 事件、回報 Gitea 狀態檢查。見 [CODE_SERVICES.md](CODE_SERVICES.md)「建置與品質檢查」、[SECURITY.md](SECURITY.md)「Docker Sandbox 與 sandbox-worker」。

P5-c（#74）在建置與品質檢查加上資安掃描閘門：既有檢查之後，sandbox-worker 在無網路的掃描容器（`jb-one/sandbox-security`）跑 Semgrep、Trivy（服務 image）、gitleaks，依門檻與例外判定（`app/services/security_gate.py`）；合併後的正式 image 在 push 之前跑 Trivy。Trivy 的弱點資料庫由 **ops-worker**（有對外網路）每日下載到 volume `trivy-db`，sandbox-worker 與掃描容器唯讀掛載。A10 Security Agent 是這段平台邏輯（不呼叫模型）。見 [CODE_SERVICES.md](CODE_SERVICES.md)「資安掃描」、[SECURITY.md](SECURITY.md)「程式碼服務的資安掃描閘門」。

P4-e（#53）加入程式碼階段：服務合約確認後，`worker` 依序執行 A05 Database、A06 Backend、A07 Frontend Agent 與建置與檢查階段（`apps/agent-engine/jb_one_agents/agents/{database,backend,frontend,code}`、`apps/worker/jb_one_worker/code_runtime.py`）。Agent 只透過程式碼定義的工具（`tools/code.py`）碰外界：用該應用 repo 的 **Agent token** 讀寫自己的 feature branch（`ai/<父任務 id>/<服務>`）、開 PR；建置一律建 `code_service_builds`（trigger=agent）交給 sandbox-worker，agents worker 只輪詢結果——agents worker 沒有 Docker，sandbox-worker 沒有模型 key，兩邊的權限仍然分開。檢查失敗時把遮罩後的失敗項目交回 Agent 修正，最多 N 輪；全部通過後接著執行測試環境部署階段（P4-f #54，見下方〈程式碼服務的合併與測試環境部署〉；只有 `CODE_AUTO_MERGE_ENABLED=false` 時父任務停在「建置通過、待合併」）。見 [CODE_SERVICES.md](CODE_SERVICES.md)「程式碼階段」。

- **agent-engine 與 AI Gateway 不是獨立服務**，而是以 path dependency 安裝的 Python 套件。`worker` 程序載入它們執行 Agent；`api` 程序也載入 Gateway（模型管理頁的「測試連線」、`POST /projects/{id}/context/refresh`）。
- 長任務的狀態一律寫 PostgreSQL；Redis 只做 Celery 佇列、SSE 的 pub/sub、同時執行名額、熔斷與月用量快取、一次性 ticket、rate limit。
- Agent 與 agent-engine 沒有任何工具連到應用資料（ADR-0004）；只有 Metadata Runtime 以應用專屬的資料庫角色存取各應用的 schema（#82）、程式碼服務 container 在維運設定了 `CODE_SERVICE_DATABASE_URL_TEMPLATE` 時才拿到該應用的連線字串（見 `SECURITY.md` 風險表）。
- **event-dispatcher 與 n8n 是獨立的 compose 服務**：event-dispatcher 與 api 同一個 image，只需要 PostgreSQL，負責事件投遞與平台排程（不跟 Agent 任務搶 Celery 名額）；n8n 只在內部網路，資料放 PostgreSQL 的 `n8n` schema。邊界見 ADR-0019 與下方「事件管線與 n8n 邊界」。

| 元件 | 位置 | 內容 |
|---|---|---|
| web | `apps/web` | Next.js App Router。AI 工作區 `/projects/[id]/workspace`（三欄：對話列表、對話、進度與產出）、AI Agent 中心 `/agents`（Agent 管理）、`/agents/tasks`（任務管理與明細，含檢索的知識文件）、`/agents/models`（模型管理）、應用程式中心 `/applications`（分頁：全部應用、我的應用 `/applications/mine`、我的待簽 `/applications/inbox`、部署管理中心 `/applications/deployments`〔P5-f #78〕）、`/projects/[id]/application`（程式碼服務、版本、憑證設定三個分頁）、自動化中心 `/automation/*`（工作流程、排程管理、API 整合）、Dashboard、專案、設定（使用者、部門、角色、稽核、知識庫 `/settings/knowledge`、通知偏好） |
| api | `apps/api` | FastAPI 應用工廠 `app.main:create_app`；`/api/v1` 的全部端點見 `API_SPEC.md`；建立任務並交給 Celery，負責權限、SSE 推播、稽核；寫事件 outbox（`services/events.py`）、自動化流程與 n8n 同步、n8n 編輯器反向代理、外部連線、通知收件人解析／渲染／寄送、知識庫上傳與檢索 |
| worker | `apps/worker`（`jb_one_worker`） | Celery worker，queue `agents`。`TaskRunner` 逐階段執行任務、寫 `task_events` 並推播；`DbAgentRuntime` 是 agent-engine 要求的 `AgentRuntime` 的資料庫實作（含 `search_knowledge()`）；程式碼階段用 `DbCodeRuntime`（`code_runtime.py`）、測試環境部署階段用 `DbReleaseRuntime`（`release_runtime.py`）；`concurrency` 管全平台同時執行名額；知識文件切段與 embedding 任務 `jb_one.process_knowledge_document` |
| sandbox-worker | 同上（`jb_one_worker.builds`、`build_tasks`、`build_runtime`），compose 服務 `sandbox-worker` | 同一個 image、只聽 queue `sandbox`：`BuildRunner` 執行建置狀態機、寫 `code_service_builds` 與 `build.*` 事件、回報 Gitea 狀態檢查；`SANDBOX_MAX_CONCURRENT_BUILDS` 全平台併發上限（Redis，同 #29 的做法）。設定 `BuildWorkerSettings` 刻意不含 Gitea 管理 token 等平台秘密 |
| runtime | `apps/runtime`（`jb_one_runtime`），compose 服務 `runtime` | Metadata Runtime：`GET /runtime/prod/apps/{code}/manifest`（正式）、`/runtime/test/apps/{code}/manifest`（測試；舊別名 `/runtime/apps/{code}/manifest`）、健康檢查、內部介面（部署、重設測試資料、待簽彙總、應用健康）。`settings`／`db`（兩個 engine、`app_role_connection`）／`identity`（應用角色解析）／`cache`／`manifest`／`ddl/`（型別對應、固定表、planner、deployer、reset）。**不 import `app.*`**（`test_runtime_boundaries.py` 守住）。見 [apps/runtime/README.md](../apps/runtime/README.md) |
| deploy 任務 | `apps/worker`（`jb_one_worker.deploys`、`deploy_tasks`、`deploy_runtime`） | 任務 `jb_one.run_app_deployment`，走預設 `agents` 佇列（一般 worker 只消費它，不另開 worker）：呼叫 runtime 內部介面、更新 `deployments`／`applications`／`app_versions`、寫稽核、publish 快取失效通知。`DeployWorkerSettings` 只有 `RUNTIME_INTERNAL_SECRET` 等，不含 runtime 角色的密碼 |
| 發布任務 | `apps/worker`（`jb_one_worker.production_release`、`release_tasks`） | 任務 `jb_one.run_release`（只帶 `release_request_id`）與 `jb_one.run_production_rollback`（只帶手動回復的部署 id），同樣走預設 `agents` 佇列（P5-e2 #77）：核准後的正式部署、手動回復，與正式部署前後的掛勾（回復通知、發布申請收尾）。見下方〈發布申請與核准〉 |
| sandbox | `apps/runtime/sandbox`（`jb_one_sandbox`） | Sandbox runner 介面（`build`、`run_checks`、`scan`、`start_preview`、`stop_preview`、`push`、`release`）、Docker 實作 `DockerSandboxRunner`（docker SDK）、假實作 `testing.FakeSandbox`、秘密掃描與 Dockerfile 檢查（`static_checks`）、資安掃描的輸出解析與弱點資料庫新鮮度（`security`，P5-c #74）。base image 與 `sandbox-security` 掃描 image 在 `infrastructure/docker` |
| event-dispatcher | `apps/worker/jb_one_worker/dispatcher.py`（compose 服務，與 api 同一個 image） | `python -m jb_one_worker.dispatcher`：認領 `event_outbox` 簽章後送 n8n（at-least-once、退避、告警）；每 `AUTOMATION_SCHEDULE_INTERVAL_SECONDS`（預設 30）秒檢查到期的平台排程並發 `schedule.tick`；healthcheck 看心跳檔 |
| n8n | compose `n8n`（`n8nio/n8n:1.123.112`）、`integrations/n8n/` | 自動化流程執行器；內部網路、不開 port（開發 override 綁 `127.0.0.1:5678`）；非 root、`cap_drop: ALL`；資料在 `n8n` schema；編輯器只經 api 反向代理給 `automation.manage` |
| n8n-db-init、n8n-nodes-build、n8n-import | compose 一次性服務（`restart: "no"`） | 啟動順序 `n8n-db-init`（建 n8n 的受限 Role 與 schema）→ `n8n-nodes-build`（build 平台節點套件 `n8n-nodes-jb-one` 並裝進 n8n-data volume，需連 npm registry）→ `n8n-import`（匯入並啟用驗章範例流程）→ `n8n`；每次 `up` 都冪等重跑 |
| agent-engine | `apps/agent-engine`（`jb_one_agents`） | A01 Orchestrator 的階段與狀態機（純邏輯，`orchestrator/`）、A02 Requirement Agent（`agents/requirement/`，工具含 `knowledge_search`）、A03 Architect Agent 的服務合約子圖（`agents/architect/contract/`，#52）與應用架構 DSL 子圖（`agents/architect/dsl/`，#86）、A05／A04／A08 的 DSL 子圖（`agents/database/dsl/`、`agents/ui/`、`agents/workflow/`；A08 另有 `agents/workflow/automation/`：自動化流程階段，P6-g2 #72）、共用的生成迴圈與 `app_release` 平台邏輯（`agents/generation/`，#86）、A05 Database／A06 Backend／A07 Frontend Agent（`agents/{database,backend,frontend}/`，共用流程在 `agents/code/`：工作區與 PR、工具迴圈、自動修正迴圈、建置與檢查階段、測試環境部署階段 `deploy_stage.py`；工具在 `tools/code.py`，#53）；各有 prompt、工具、LangGraph 圖；不碰資料庫，只依賴 `AgentRuntime`／`CodeRuntime`／`ReleaseRuntime`／`AppReleaseRuntime` 介面 |
| AI Gateway | `integrations/llm`（`jb_one_llm`） | 唯一能呼叫模型的出口：遮罩、預算、熔斷、重試、`llm_calls`、成本；Provider：Anthropic 已實作，OpenAI 與本地模型只有骨架（ADR-0014）；`embed()` 的 embedding Provider：Voyage 與 OpenAI 皆已實作（ADR-0018） |
| Gitea client | `integrations/git`（`jb_one_git`） | `GitClient` 介面（`create_repo`、`get_tree`、`resolve_ref`、`read_file`、`commit_files`、`open_pr`、`get_diff`、`comment_pr`、`merge_pr`、`set_status`、`protect_branch`、`create_repo_token`）、HTTP 實作 `GiteaClient`（Gitea API v1）、記憶體假實作 `testing.FakeGitClient`（測試注入 `app.state.git_client`） |
| shared-types | `packages/shared-types` | 前後端共用型別（含 SSE 事件型別），對齊 `apps/api/app/schemas/` |
| codegen | `apps/generator/code`（`jb_one_codegen`） | 程式碼服務模板（api＝FastAPI、page＝Next.js）、`jb-one.manifest.json` 的建置與驗證、代理簽章協定 v1（`signing.py` 只用標準函式庫，渲染 api 模板時原封不動複製進服務）、應用專屬衍生金鑰。api 以 path dependency 安裝。見 [CODE_SERVICES.md](CODE_SERVICES.md) |
| application-dsl | `packages/application-dsl` | Python 套件 `jb_one_dsl`：Application DSL 的 JSON Schema（`dsl_version` 1.0）、Pydantic 模型、`validate()`／`load_dsl()`、MVP 範例 DSL；api 與 agent-engine 以 path dependency 安裝。TypeScript 型別在 `packages/shared-types`。見 [APPLICATION_DSL.md](APPLICATION_DSL.md) |
| database | `database/` | Alembic migration `0001`～`0007`、`0009`～`0031`（鏈：0009 → 0011～0016 → 0010 → 0017 → 0018 → 0019 → 0020 → 0021 → 0022 → 0023 → 0024 → 0025 → 0026 → 0027 → 0028 → 0029 → 0030 → 0031；`0019`～`0023` 是 Phase 6 的事件 outbox、外部連線、知識庫、自動化流程、通知，`0024` 是 P5-c #74 的資安掃描閘門，`0025` 是 P5-e1 #139 的應用正式環境：部署、憑證、版本欄位，資料表數不變，`0026` 是 P5-e2 #77 的發布申請：`release_requests`、`release_approvals`，`0027` 是 P5-b1 #75 的 QA 執行：`qa_runs`、`test_cases`、`test_results`，`0028` 是 P6-a2 #68 讓 runtime 寫 `event_outbox` 的權限與 RLS，資料表數不變，`0029` 是 P6-d2 #67 的應用 API 金鑰：`app_api_keys`、`app_api_calls`，`0030` 是 P6-g2 #72 的 Workflow Agent 流程草稿：`automation_flows` 加 `source_task_id`、`agent_key`、`agent_spec`，資料表數不變，`0031` 是 P7-h #60 的應用層維運：`deployment_observations`、`incident_notifications`、`app_versions.rollback_safe`）；共 60 張資料表，見 `ERD.md`。冪等 seed（含 12 個 Agent；`SEED_DEMO_FLOW_PROJECT_ID` 有設定時寫入示範流程草稿）、`vector` 擴充初始化 |
| postgres、redis | `docker-compose.yml` | 只在 compose 內部網路；開發 override 才綁 `127.0.0.1` |
| gitea | `docker-compose.yml`（`gitea/gitea:28.5.0-rootless`） | 內部 Gitea（ADR-0006），每個 Application 一個私有 repo（org `jb-one-apps`）。SQLite，資料在 volume `gitea-data`、設定在 `gitea-config`；不開註冊、未登入看不到內容、沒有 SSH、不用 Gitea Actions。開發綁 `127.0.0.1:3001` |
| registry | `docker-compose.yml`（`registry:3.1.5`） | 內部 image registry（`registry:5000`），資料在 volume `registry-data`；正式環境不對主機開 port，開發綁 `127.0.0.1:5001` |
| attachments volume | compose volume `attachments` | 對話附件原檔；api 可寫，worker 唯讀（讀圖片附件辨識） |
| build-logs volume | compose volume `build-logs` | 建置日誌（`<service_id>/<build_id>.log`，已遮掉秘密）；sandbox-worker 可寫，api 唯讀 |
| knowledge volume | compose volume `knowledge` | 知識文件原檔（`KNOWLEDGE_ROOT`，`/data/knowledge`）；api 可寫，worker 唯讀（讀檔切段）。段落與向量在 PostgreSQL 的 `knowledge_chunks` |
| n8n-data volume | compose volume `n8n-data` | n8n 的使用者設定目錄與社群節點（`nodes/node_modules/n8n-nodes-jb-one`）；n8n 的資料本身在 PostgreSQL 的 `n8n` schema，不在這個 volume |
| 通知版型 | `apps/api/app/templates/notifications/` | Jinja2 版型（Email HTML＋純文字、Teams Adaptive Card）；版型在平台，不寫在 n8n 裡 |

### 依賴方向

以各套件實際的 `import` 掃描核對（P4-h #58）：

```mermaid
flowchart TB
    API["apps/api"] --> WK["apps/worker"]
    API --> AE["apps/agent-engine"]
    API --> LLM["integrations/llm"]
    API --> GITC["integrations/git"]
    API --> CG["apps/generator/code（jb_one_codegen）"]
    API --> DSL["packages/application-dsl（jb_one_dsl）"]
    WK --> AE
    WK --> LLM
    WK --> GITC
    WK --> CG
    WK --> SB["apps/runtime/sandbox（jb_one_sandbox）"]
    WK --> RTP["apps/runtime（jb_one_runtime，只用 contracts）"]
    AE --> LLM
    AE --> GITC
    AE --> CG
    AE --> SB
    SB --> GITC
    RTP --> DSL
    WK -.->|"執行時 import app.models、app.services（同一個 image）"| API
```

- `jb_one_codegen` 與 `jb_one_dsl` 互不相依：DSL 對照 manifest 的 `check_service_references` 只讀 manifest 的 `name`／`kind`（鴨子型別）。
- **程式碼服務代理（P4-b #49）暫放在 api**（`/api/v1/apps/{app_code}/svc/...`，`services/service_proxy.py`）：驗證專案成員、依測試部署的 `plan.services` 找位址、用應用專屬金鑰簽章後轉送。Phase 3 runtime（#82）出現後搬到 runtime。見 [CODE_SERVICES.md](CODE_SERVICES.md)。
- `jb_one_runtime` 是獨立服務，**不 import `app.*`**：只信任 api 簽的 access token 與自己的資料庫角色；設定、日誌、錯誤格式各複製最小一份。api 與 worker 以 path dependency 安裝它，只用它的 `contracts`（內部介面的資料模型與常數）。
- agent-engine 對 api、worker 一無所知，純邏輯、可用記憶體版 runtime 與假 Provider 測試；它依賴 `jb_one_sandbox` 只為了建置結果的型別與測試用的 `FakeSandbox`，不會呼叫 Docker（Agent 拿不到 Sandbox runner，建置一律交給 sandbox-worker）。
- `jb_one_sandbox` 只依賴 `jb_one_git`（取服務目錄）；Docker SDK 只在這個套件與 sandbox-worker 的程序裡用到。api 不 import 它，所以 api 容器沒有 Docker 的能力。
- worker 不在 `pyproject` 宣告對 api 的相依（避免循環），靠同一個 image 與環境在執行時 import `app.models`、`app.services`。
- api、worker 共用同一個 image，compose 只換 command；環境變數用 YAML anchor 共用。

### Gateway 內部（`integrations/llm`）

```mermaid
flowchart LR
    REQ["GatewayRequest<br/>（含 task_id、agent_code、剩餘預算）"] --> MASK["遮罩（規則式）"]
    MASK --> CHK["單次 max_tokens、任務預算、每月上限檢查"]
    CHK --> CB{"熔斷開路？"}
    CB -->|是| ERR1["AI_CIRCUIT_OPEN 503"]
    CB -->|否| PRV["Provider 呼叫<br/>逾時、429／5xx 退避重試"]
    PRV --> LOG["寫 llm_calls<br/>（成功、失敗都寫，不存原文）"]
    LOG --> RES["GatewayResponse<br/>（content、tool_calls、usage、cost_twd）"]
```

Gateway 另有 `embed()`（P6-f，#70；ADR-0018）：每段文字先遮罩，只把遮罩後文字送 embedding Provider（Voyage），一樣經每月上限、熔斷、重試，寫 `llm_calls`（`call_type = embedding`）。知識庫用它產生文件段落與查詢句的向量，存在 PostgreSQL（pgvector）；上傳與檢索由 api 處理，切段與 embedding 由 worker 任務 `jb_one.process_knowledge_document` 執行，檢索 service `search_knowledge` 也供 Agent 代使用者呼叫（#64）。

規則細節見 `SECURITY.md`（遮罩、金鑰、知識庫分級）與 `integrations/llm/README.md`（呼叫方式、環境變數）。

### SSE 與任務流程

```mermaid
sequenceDiagram
    participant U as 瀏覽器
    participant A as api
    participant DB as PostgreSQL
    participant R as Redis
    participant K as worker
    participant G as AI Gateway
    U->>A: POST /ai/generate
    A->>DB: 使用者訊息、父任務與全部階段子任務（14 個階段）
    A->>R: Celery delay（run_agent_task）
    A-->>U: 202 task_id
    U->>A: POST /ai/events/ticket
    A->>R: SET ticket（60 秒、綁使用者與專案）
    A-->>U: ticket
    U->>A: GET /projects/id/events?ticket=（EventSource）
    A->>R: GETDEL ticket，訂閱 channel project:id
    R->>K: 取任務
    K->>R: 取同時執行名額（上限 AI_MAX_CONCURRENT_TASKS）
    K->>DB: 狀態轉換與 task_events（同一交易）
    K->>R: PUBLISH project:id
    R-->>A: 事件
    A-->>U: task.status、stage.started
    K->>G: complete／stream
    G->>DB: llm_calls
    K->>DB: specifications、agent_executions、task_events
    K->>R: PUBLISH
    A-->>U: usage.updated、document.created、message.created、stage.completed、task.status
    Note over K,A: 需求分析完成後父任務停在確認文件閘門（waiting_user＋confirm_documents，#86）
    U->>A: 確認六份文件、POST /ai/tasks/id/continue（Owner 或發起人）
    A->>DB: 父任務 waiting_user → queued、input.generation_continue
    A->>R: Celery delay
    K->>G: 應用架構、資料模型、UI 生成、流程（四個 DSL Agent，各交一段 DSL 片段）
    K->>DB: 組裝並驗證 DSL、app_versions、runtime dry-run、deployments、run_deployment（測試環境）
    A-->>U: stage.*、artifact.created（產出卡）、message.created（已部署 vN，/apps/code）
    K->>G: 自動化流程（A08 的 automation 階段；知識庫檢索＋流程規格）
    K->>DB: 編譯成 n8n 定義，寫 automation_flows 草稿（不啟用）；需求沒有自動化需要 → skipped
    Note over K,A: 接著執行架構設計（A03）：產出 service_contract；沒有服務 → 程式碼階段 skipped；有服務 → waiting_user，等 Project Owner 確認（第二道閘門）
    Note over U,A: 斷線時換新 ticket 並帶 Last-Event-ID，api 先從 task_events 補發 id 較大的事件，再接即時推播（去重）
```

- 事件**先寫 PostgreSQL**（`task_events`，bigint identity 即 SSE `id`）、commit 後才經 Redis 推播；因此重連補發不會漏，Redis 掛掉最多少了即時推播。
- 事件型別與 payload 見 `API_SPEC.md`「SSE 事件表」；前端型別在 `packages/shared-types/src/tasks.ts`。

### 任務狀態機

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    queued --> skipped : 服務合約沒有服務（程式碼階段）
    running --> waiting_user : Requirement Agent 回問釐清／需求文件待確認（父任務，#86）／Architect Agent 等合約確認
    waiting_user --> queued : 使用者回覆（子任務）／continue 開始生成（父任務，#86）／確認合約（父任務）
    waiting_user --> running : 父任務接續
    waiting_user --> succeeded : 確認服務合約（架構設計子任務）
    running --> succeeded
    running --> failed
    running --> queued : 程式碼階段完成、停在待合併（父任務，#53）
    succeeded --> queued : Owner 對 PR 留意見（程式碼階段子任務，#53）
    failed --> queued : 重新執行
    queued --> cancelled
    running --> cancelled
    waiting_user --> cancelled
    queued --> handed_over
    running --> handed_over
    waiting_user --> handed_over
    succeeded --> [*]
    skipped --> [*]
    cancelled --> [*]
    handed_over --> [*]
```

- 規則在 `apps/agent-engine/jb_one_agents/orchestrator/planner.py` 的 `TRANSITIONS`；API 與 worker 轉換前都檢查。
- 任務樹有 14 個階段（#86；P5-b1 #75 加 `testing`；P6-g2 #72 加 `automation`）：`requirement`（A02）→ **確認文件閘門** → `app_skeleton`（A03）→ `data_model`（A05）→ `ui`（A04）→ `workflow`（A08）→ `app_release`（A11，平台邏輯）→ `automation`（A08 自動化流程）→ `architecture`（A03 服務合約）→ `database`（A05）→ `backend`（A06）→ `frontend`（A07）→ `build`（建置與檢查）→ `deployment`（測試環境部署）→ `testing`（A09，QA 執行，平台邏輯）。前面七個（含四個 DSL 階段、`app_release` 與 `automation`）建立時就會依序執行；`database`／`backend`／`frontend`／`build`／`deployment` 是程式碼階段，建立時 `queued`，由服務合約決定（#53 起 worker 執行前四個，P4-f #54 起 `deployment` 也由 worker 執行；`app_release`、`build` 與 `deployment` 掛 A11 的代碼，但都是平台邏輯、不呼叫模型）。`testing` 是最後一個階段（QA 沒有通過時父任務 `failed`，見〈QA 執行環境〉）；資安掃描（A10）併入 `build`／`deployment` 的建置檢查，不另建階段，`security` 只保留 key 給舊任務樹的 `not_implemented` 子任務顯示。`not_implemented` 與 `skipped` 都不參與彙總。
- **兩道閘門（#86）**：先後獨立、不合併。① **確認文件閘門**：需求分析成功後，worker 把父任務 `running → waiting_user`（`result.waiting_reason=confirm_documents`、`documents_version`、六份 `documents`），需求子任務維持 succeeded、Metadata 階段維持 queued；專案 Owner 或發起人確認六份文件後 `POST /ai/tasks/{id}/continue`，父任務 `waiting_user → queued` 並在 `input.generation_continue` 記下操作者與文件版本，worker 才執行 Metadata 階段（continue 前不會排生成；之後重新執行也不再停）。閘門期間在對話回覆＝修改需求：需求子任務 `succeeded → queued`，同一個任務重跑需求分析、產新版文件、再停回閘門。② **服務合約閘門**（下一項）。沒有 Metadata 階段的舊任務樹不受閘門影響。
- **生成到部署（#86）**：四個 DSL 階段各交一段 DSL 片段（存在子任務 `result.dsl_fragment`，每段驗證不合格就回饋模型重交，次數用盡任務 failed、原因 `dsl_invalid`），每段完成推一張產出卡（`artifact.created`）。`app_release`（A11，不呼叫模型）組裝 DSL、驗證、建 `app_versions`、呼叫 runtime dry-run（破壞性變更 → 版本 `rejected`、原因 `deploy_rejected`）、建 `deployments`（queued，與 api 的部署共用 `deployments.prepare_test_deployment`：檢查進行中、取代「等待憑證」的舊部署）後**在同一個 worker 程序內直接執行 `run_deployment`**（走 #54 的完整部署流程；不排 Celery 輪詢：一般 worker 只有一個並行名額時會自己等自己；階段逾時＝A11 的逾時＋建置總時限，逾時或取消時部署標 failed），成功後 `applications.test_version_id` 指向新版本並在對話發出測試環境連結。之後 `automation`（A08）產生自動化流程草稿（見〈Workflow Agent 的自動化流程草稿〉；`automation` 失敗時父任務 `failed`、原因 `automation_invalid`，但應用已在測試環境）；再之後才是服務合約；程式碼階段的 `dsl.read` 讀的就是這個測試版本的 DSL。
- **服務合約**（#52）：架構設計產出的合約沒有任何服務 → worker 把程式碼階段從 `queued` 改成 `skipped`，父任務照常 succeeded。有服務 → 架構設計子任務與父任務 `waiting_user`；Project Owner 用 `POST /specifications/{id}/confirm` 確認後，架構設計 `waiting_user → succeeded`，父任務 `waiting_user → queued` 並**交給 worker** 執行程式碼階段（#53）。Owner 在對話給修改意見則架構設計子任務重新排隊、產新版。
- **程式碼階段**（#53、#54）：建置與檢查通過後 worker 緊接著執行 `deployment`（合併 PR、正式 image、新版本、部署）；只有 `CODE_AUTO_MERGE_ENABLED=false` 時 `deployment` 沒有執行者，父任務 `running → queued`、`result.code_status=awaiting_merge`（建置通過、待合併），這種父任務不算進行中（同一段對話送出新需求會取消它、Dashboard 不算它），worker 被重送時也不接手。缺應用憑證時 `deployment` 子任務與父任務 `waiting_user`（`waiting_reason=secrets`），IT Admin 補齊後接續。Owner 對 PR 留意見時，該程式碼階段與建置與檢查階段 `succeeded → queued`、父任務回 queued 並交給 worker 再跑一輪。
- 父任務狀態由子任務彙總；`failed → queued` 只給重新執行用，`cancelled`、`handed_over` 不可重來。

### 後端分層（`apps/api/app`）

```
api/          路由（health.py、v1/*.py）
services/     商業邏輯（認證、稽核、Project 可見性、任務、SSE、上下文…）
models/       SQLAlchemy ORM（Alembic 依此比對）
schemas/      Pydantic 請求與回應
core/         設定、資料庫、Redis、日誌、錯誤處理、權限碼
middleware/   Request ID 與存取日誌
```

- 設定一律由環境變數讀取（`core/config.py`），缺值時啟動失敗；Gateway 與 worker 各有自己的設定類別（`GatewaySettings`、`WorkerSettings`），讀同一組環境變數。
- 所有回應用統一格式，見 `API_SPEC.md`。
- 應用啟動**不會**執行 migration。
- 專案可見性（ADR-0010）一律走 `services/project_scope.visible_projects`：看不到的專案回 404。Application 的可見性也從這裡延伸（`services/applications.visible_application`）。
- 建立 Project 時同一個交易建立 Application（ADR-0003）；commit 之後才呼叫 Gitea 建應用 repo（repo → main 分支保護 → 限定 repo 的 Agent token），Gitea 失敗只把 `app_repositories.status` 記成 `failed`，用 `POST /applications/{id}/repo/provision` 重試。Agent token 用 `core/crypto.SecretCipher`（Fernet，金鑰 `SECRETS_ENCRYPTION_KEY`）加密存放，只有 `services/applications.load_repo_token`（給 worker）會解密。

### 尚未建立的目錄

`apps/generator` 只有 `code/`（程式碼服務模板，P4-b）；Metadata 應用不產生程式碼（ADR-0001），生成流程是 agent-engine 的 DSL 子圖與 `app_release`（#86），不在 `apps/generator`。`apps/runtime` 有 `jb_one_runtime`（Metadata Runtime 的 manifest、部署與重設 #82、資料 CRUD #83、簽核引擎、我的待簽、Dashboard #84；應用事件寫平台 `event_outbox`、逾期提醒、目前簽核人內部介面 P6-a2 #68）與 `sandbox/`（P4-c）；程式碼服務代理搬遷由之後的票接手。`integrations/{entra-id,storage}`（Entra ID 的 SSO 實作在 `apps/api/app/services/sso.py`，不在這個目錄）、`packages/{ui-components,api-client,config}`、`infrastructure/*`（`docker/` 的 Sandbox base image 除外）目前只有 README。前端的 API client 在 `apps/web/lib/api-client.ts`，不在 `packages/api-client`。`integrations/n8n/` 已有內容（驗章範例流程、示範流程、`nodes/` 平台節點套件、匯入與安裝腳本）。

## 監控層（#45，Phase 7 P7-a）

```mermaid
flowchart LR
    subgraph 平台
      A["api<br/>GET /metrics"]
      W["worker（Celery prefork）<br/>:9808/metrics"]
    end
    PE[postgres-exporter] --> P[("postgres")]
    RE[redis-exporter] --> R[("redis")]
    NE["node-exporter（主機）"]
    PR[Prometheus] -->|"bearer token＋來源網段"| A
    PR -->|"bearer token＋來源網段"| W
    PR --> PE & RE & NE
    PR --> AM["Alertmanager"]
    AM -->|"告警 webhook（Bearer 共享密鑰，#48）"| A
    A & W -->|"JSON 日誌（stdout）"| D[("Docker json-file")]
    PT[promtail] -->|"讀檔，不掛 Docker socket"| D
    PT --> L[Loki]
    G["Grafana（IT Admin 獨立帳號）"] --> PR & L
```

| 項目 | 做法 |
|---|---|
| 指標 | api 的 `/metrics`：HTTP（路徑樣板、方法、狀態碼、延遲直方圖）、api 程序內的 AI Gateway、Celery 佇列長度與熔斷狀態（抓取時讀 Redis）。worker 主程序的指標 server（`WORKER_METRICS_PORT`，預設 9808）：Celery 任務數、耗時、等待時間、執行中數量、worker 程序內的 AI Gateway；prefork 子程序經 `PROMETHEUS_MULTIPROC_DIR` 彙總 |
| AI Gateway 指標 | `jb_one_llm.metrics`：呼叫（provider、model、agent_code、結果）、失敗（錯誤代碼）、Token、成本（NT$）、耗時、熔斷開路／拒絕次數。只記數字與分類，不記內容 |
| 指標權限 | 來源 IP 在 `METRICS_ALLOWED_CIDRS` 且帶 `Authorization: Bearer <METRICS_TOKEN>`，否則 403；不在 OpenAPI（見 `SECURITY.md`） |
| 日誌 | api 與 worker 同一種 JSON（`app.core.logging`），帶 `request_id`；api 發佈 Celery 任務時把 request_id 放進訊息 header，worker 綁回日誌上下文，另帶 `task_id`、`agent_code`、`celery_task_id`。promtail 依 compose 服務名稱設 Loki 的 `service` 標籤 |
| 部署 | compose profile `monitoring`（`.env.example` 預設啟用）：prometheus、alertmanager、grafana、loki、promtail、postgres-exporter、redis-exporter、node-exporter；prod 固定版本。設定與儀表板在 `infrastructure/monitoring/` |
| 解耦 | api／worker 不 `depends_on` 監控服務、啟動時不連 Prometheus／Loki（指標被動讓人抓、日誌寫 stdout）；監控元件停掉平台照常運作 |
| 儀表板 | Grafana provisioning：平台總覽、AI 任務、資料庫與 Redis、容量 |

Maintenance Agent 讀 Prometheus／Loki 的查詢介面在 P7-d。

## 異常紀錄（#48，Phase 7 P7-c）

所有異常都是一筆 incident，不管來源：

```mermaid
flowchart LR
    subgraph 來源
      AM["Alertmanager<br/>（Prometheus 規則）"]
      RUN["worker runner<br/>階段失敗後"]
      SCAN["ops-worker beat<br/>每 60 秒掃描"]
      BK["ops-worker 備份<br/>（與 api 的 503 路徑）"]
    end
    AM -->|"POST /ops/alerts/webhook"| RI
    RUN -->|"Agent 連續失敗、熔斷"| RI
    SCAN -->|"任務卡住、熔斷"| RI
    BK -->|"備份失敗"| RI
    RI["incidents.report_incident<br/>指紋＝規則＋目標<br/>未關閉就合併"] --> DB[("incidents<br/>incident_events")]
    RI -->|"依嚴重度路由、不在靜音時段"| N[("notifications<br/>incident_notifications")]
    DB -->|"commit 後 PUBLISH ops:incidents"| SSE["GET /ops/incidents/events（SSE）"]
    UI["維運人員（API）"] -->|"確認、轉人工、解決、誤報、指派、備註"| ST["incidents.transition"] --> DB
    RULES[(alert_rules)] --> SYNC["ops-worker<br/>產生 rules 檔＋reload"] --> PROM[Prometheus] --> AM
```

| 項目 | 做法 |
|---|---|
| 單一入口 | `app/services/incidents.py`：`report_incident`（建立或合併）、`mark_recovered`（來源恢復，不關閉）、`transition`（狀態機）、`assign`、`add_note`。api 與 worker 共用；內部事件的偵測在 `app/services/internal_incidents.py`（savepoint 包住，失敗不影響原本流程） |
| 去重 | 指紋＝規則代碼＋目標；advisory lock 串行化同指紋，partial unique index 保證只有一筆未關閉；`occurrence_key`（Alertmanager 的 startsAt、內部事件的執行或備份 id）相同的重複訊號只更新 `last_seen` |
| 狀態機 | `open → acknowledged → diagnosing → auto_fixing → resolved`；`diagnosing／auto_fixing → waiting_human → resolved`；`acknowledged → waiting_human`（人工直接接手）；任一 → `false_positive`。非法轉換 409。關閉後同指紋再觸發開新的一筆 |
| 事件與 SSE | 每次建立、合併、恢復、轉換、指派、備註、通知都寫 `incident_events`，commit 後 PUBLISH `ops:incidents`；SSE 沿用 Phase 2 的格式、心跳與 Last-Event-ID，另外每 5 秒從資料庫補抓。ticket 改用不綁 Project 的範圍 ticket（`scope=ops`） |
| 告警規則 | 規則集合固定在 `app/services/alert_rule_catalog.py`（16 條，8 條 Prometheus、8 條內部事件；P5-c #74 加「弱點資料庫更新失敗」，P7-h #60 加應用健康、程式碼服務健康、觀察期失敗）；`alert_rules` 只存可調參數。ops-worker 依表產生 rules 檔到 volume `prometheus-rules` 並 `POST /-/reload`；API 改規則後立刻排一次，beat 也定期同步（reload 失敗會重試） |
| 靜音 | 每條規則的靜音時段（`alert_rules.silence_windows`）；期間內照常記錄、不建立通知 |
| 通知 | `app/services/notifications.py`＋`notification_routing.py`（P7-h #60）：依維運設定的嚴重度路由送平台內通知（`notifications`），Teams／Email 先寫 `incident_notifications`（同一個交易），ops-worker 掃描時用 P6-c 的 `NotificationSender` 寄出（`incident_delivery.py`，重試 3 次） |
| 外部系統 | Prometheus、Alertmanager、備份狀態查詢是介面（`app/services/ops_clients.py`），有假實作（`ops_testing.py`）；查不到時系統監控彙總降級，不影響平台 |

## Metadata Runtime 與部署（#82）

```mermaid
sequenceDiagram
    autonumber
    actor U as 使用者
    participant W as web
    participant A as api
    participant R as Redis
    participant K as worker
    participant T as runtime
    participant D as PostgreSQL

    U->>W: 應用明細按「部署到測試環境」
    W->>A: POST /applications/{id}/deployments
    A->>D: 建立 queued 的 deployments（鎖住 applications、擋重複部署）
    A->>R: Celery 任務 jb_one.run_app_deployment（agents 佇列）
    A-->>W: 202 DeploymentData
    R->>K: 取任務 run_deployment
    K->>D: deployment → running
    K->>T: POST /runtime/internal/deployments（Bearer 內部密鑰）
    T->>D: runtime 讀 app_versions；runtime_admin 開交易取 advisory lock
    T->>D: planner 比對 schema_meta 與目標 DSL（資料檢查在應用角色底下）
    alt 沒有破壞性變更
        T->>D: 建立角色與 schema（首次）、執行 DDL、寫 schema_meta、commit
        T-->>K: applied（operations、retained）
        K->>D: deployment succeeded、applications.test_version_id、版本 deployed、稽核
        K->>R: PUBLISH app-invalidated
        R->>T: 失效 AppCache
    else 有破壞性變更
        T-->>K: rejected（destructive 清單；整個交易 rollback）
        K->>D: deployment failed（日誌列出欄位）、稽核
    end
    loop 每 2 秒
        W->>A: GET /deployments/{id}
        A-->>W: status、plan、log
    end
    U->>W: 開啟測試環境 /apps/{code}/test
    W->>T: GET /runtime/test/apps/{code}/manifest（Bearer access token）
    T->>D: runtime 角色解析使用者的應用角色
    T-->>W: 只含這位使用者看得到的選單、頁面、實體
```

- **兩個資料庫角色，兩個連線池**：`runtime`（讀平台身分資料與版本，之後處理應用請求時 `SET ROLE` 成應用角色）與 `runtime_admin`（只用在部署：建立角色與 schema）。runtime 的 `/runtime/health/ready` 會確認 `runtime` 角色不是 superuser。
- **部署是 `runtime_admin` 的一個交易**：advisory lock（每個應用一把）讓同一個應用一次只有一個部署；任何資料庫錯誤整個 rollback；`statement_timeout`、`lock_timeout` 都有上限。首次部署建立 NOLOGIN 的應用角色與 schema；測試環境的表擁有者就是應用角色 `app_<code>_test`，正式環境拆成擁有者 `app_<code>_owner` 與請求角色 `app_<code>`（見「應用正式環境」）；固定表 `schema_meta`、`approval_instances`、`approval_steps`、`record_history`、`outbox` 一併建立（`outbox` 自 #68 起只有 QA 環境寫入，測試與正式環境的事件寫平台 `event_outbox`）。
- **planner**（`ddl/planner.py`）比對目前 DSL、`physical` 登錄表與目標 DSL：加法一律允許，破壞性變更只在資料表有資料時擋，切回舊版一律不因資料而擋（移除項、縮短長度、必填、唯一、使用中的選項與狀態都記成保留，只有型別不同仍檢查，ADR-0015）。**正式環境**（`environment=production`）的規則更嚴：改型別、關聯實體、縮短長度、既有欄位改必填或唯一、新唯一索引遇重複，一律擋下（空表也擋，建議不提「重設測試資料」）；拿掉的實體、欄位、enum 選項、簽核狀態一律保留（`retained`），不做 DDL（ADR-0020）。`dry_run` 只回計畫、不改任何東西，兩個環境都支援。
- **manifest** 由 `manifest.build_manifest` 產生（純函式）：依使用者的應用角色過濾選單與頁面、彙總實體權限、列出可用的簽核 transition。應用角色來源：直接指派、部門指派（可含下層）、平台角色指派、DSL 的 `default` 角色（所有啟用中的使用者）。
- **快取**：`AppCache`（應用代碼＋環境 → 該環境目前版本，TTL `RUNTIME_APP_CACHE_TTL_SECONDS`）與 `DslCache`（環境＋版本 id → 解析好的 DSL，LRU 64）；部署完成由 worker publish `jb-one:runtime:app-invalidated`，runtime 的背景訂閱立刻讓快取失效（兩個環境一起失效），訂閱（重新）連線成功後一律清空。
- **內部介面** `/runtime/internal/*` 只給 api、worker 在 compose 內部網路呼叫，以共享密鑰 `RUNTIME_INTERNAL_SECRET` 驗證；正式環境的 Nginx 已擋下它（[SECURITY.md](SECURITY.md)、`infrastructure/nginx/README.md`）。部署介面的 body 有 `environment`（預設 `test`），使用者待簽彙總（`/runtime/internal/users/{user_id}/inbox`）也有；另有 `GET /runtime/internal/apps/{code}/health?environment=`（應用健康：以請求角色讀 `schema_meta`，回 DSL 版本、schema 是否就緒、能否查詢）。

## 應用正式環境（P5-e1 #139，ADR-0020）

```mermaid
sequenceDiagram
    autonumber
    participant P as 呼叫者（發布核准後的 worker 任務 jb_one.run_release；P7-h 觀察期回復呼叫 rollback_production）
    participant W as worker（production.py）
    participant O as ops-worker
    participant T as runtime
    participant S as sandbox-worker
    participant D as PostgreSQL

    P->>W: deploy_production(application_id, version_id, triggered_by)
    W->>D: 鎖：同應用只能有一筆 queued／running 的正式部署
    W->>W: 版本有自帶 migration 的服務 → failed SERVICE_MIGRATION_UNSUPPORTED
    W->>O: ops 佇列 jb_one.backup.app_schema（pg_dump app_#lt;code#gt;）
    O-->>W: backup_path（失敗 → APP_BACKUP_FAILED，runtime 沒被呼叫）
    W->>T: POST /runtime/internal/deployments（environment=production）
    T->>D: runtime_admin SET ROLE app_#lt;code#gt;_owner 做 DDL、GRANT 給 app_#lt;code#gt;
    W->>S: 啟動正式服務 container（正式憑證、正式簽章金鑰）
    W->>T: GET /runtime/internal/apps/{code}/health?environment=production
    alt 全部健康
        W->>D: current_version_id 切換、status=published、第一次寫 published_at
    else schema 套用後任何一步失敗
        W->>D: 建立 triggered_by=auto_rollback 的部署並執行（current_version_id 不動）
    end
```

- **沒有公開入口**：`POST /applications/{id}/deployments` 只接受 `environment=test`；正式部署只能由 `jb_one_worker.production.deploy_production`／`rollback_production` 執行（AI 不能部署正式環境，ADR-0008）。發布核准後的 worker 任務與手動回復的 worker 任務（P5-e2 #77，見〈發布申請與核准〉）呼叫這組函式，P7-h（#60）的發布觀察期回復也呼叫 `rollback_production`（見〈發布後的觀察期與應用健康〉）。
- **步驟**：鎖 → 檢查服務 migration → `AppBackupStep`（`pg_dump` 到 `<BACKUP_DIR>/apps/<code>/<deployment_id>.dump`，保留最近 `APP_BACKUP_KEEP` 份；第一次發布 schema 還不存在則略過）→ 回復才有的 `RuntimeDryRunStep` → runtime 套用 → `ServicesDeployStep`（正式容器 `jb-one-svc-prod-<雜湊>`、標籤 `jb-one.environment=production`）→ `ProductionHealthStep`（runtime 應用健康與服務健康，重試 `PROD_HEALTH_CHECK_RETRIES` 次、每次 `PROD_HEALTH_CHECK_TIMEOUT_SECONDS` 秒）→ 切換版本並清理不在新版名單上的**正式**容器（測試容器不動）。缺正式環境憑證時部署停在 `waiting_secrets`，補齊後自動重新部署。
- **部署當下的自動回復**：schema 套用之後任何一步失敗，`current_version_id` 不動，建立 `triggered_by=auto_rollback`、`rollback_from`＝失敗版本的部署並立即執行（舊容器還在跑就沿用），SSE 發 `deploy.rolled_back`；第一次發布沒有上一版，只標失敗並移除這次啟動的正式容器。`rollback_production` 只切版本指標與服務 image、不還原資料；目標必須曾在正式環境成功過。
- **兩個環境共用的東西**：`app_role_assignments`（同一份應用角色指派）、應用 DSL 的驗證；分開的東西：schema 與角色、`app_secrets`（`environment` 欄位）、服務容器與簽章金鑰、`AppCache`／`DslCache` 的 key、outbox 事件的 `environment`、待簽彙總。
- **狀態與指標**：`applications.current_version_id` 是正式環境目前版本，`test_version_id` 是測試環境；第一次正式部署成功後 `status=published`、寫 `published_at`，之後測試部署成功不改狀態。
- **web 路由**：`/apps/{code}` 是正式環境（未發布顯示「這個應用尚未發布」與測試環境連結），`/apps/{code}/test/...` 是測試環境；頁首標示目前環境。頁面代碼 `test` 因此是 DSL 的保留字。
- **程式碼服務的限制**：版本有服務自帶 migration 時不能上正式環境（服務 migration 機制完成前）；平台的程式碼服務代理依環境分路徑：`/api/v1/apps/{code}/prod/svc/...`（正式，要有應用角色、用正式環境的簽章金鑰，P5-e2 #77）、`/test/svc/...`（測試），舊的 `/svc/...` 是測試別名（見 [CODE_SERVICES.md](CODE_SERVICES.md)）。

## 發布申請與核准（P5-e2 #77，ADR-0008）

正式環境本身與部署見上一節；這一節是把它們接上「發布申請 → 核准 → 部署」的人工流程。規則（核准矩陣、閘門、狀態機、回復）見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)，端點見 [API_SPEC.md](API_SPEC.md)「發布申請與核准」。

```mermaid
sequenceDiagram
    autonumber
    participant U as 使用者（access token）
    participant A as api（api/v1/releases.py）
    participant D as PostgreSQL
    participant W as worker（jb_one.run_release）
    participant P as production.deploy_production
    participant R as Redis（SSE）

    U->>A: POST /applications/{id}/releases
    A->>A: release_gates：閘門、變更類型（runtime dry-run environment=production）
    A->>D: release_requests（pending；申請者是 owner 則 owner 階段自動通過）＋稽核、通知、outbox 事件
    U->>A: POST /releases/{id}/approve（owner；code／destructive 再 IT Admin）
    A->>A: 最後一段核准：閘門再檢查一次
    A->>D: status=approved（同一交易：稽核、通知、outbox 事件）
    A->>W: enqueue_release(release_request_id)（失敗 → failed QUEUE_UNAVAILABLE、503）
    W->>D: 鎖申請：approved、核准紀錄完整、正式版本仍是 base_version_id → deploying
    W->>P: deploy_production(triggered_by="release", release_request_id)
    P-->>W: 部署結果（成功，或失敗含部署當下已自動回復）
    W->>D: finalize_release：deployed／failed（稽核、通知、outbox 事件）
    W->>R: release.deploying／deployed／failed（SSE）
```

- **模組**：`apps/api/app/services/releases.py`（狀態機、核准資格、列表與明細）、`release_gates.py`（閘門與變更類型）、`release_events.py`（一個動作的副作用：稽核、站內通知、平台事件、SSE 事件，同一個交易累積、commit 後才推播）、`production_rollback.py`（回復預覽與目標檢查）；`api/v1/releases.py`；worker 的 `production_release.py`（`execute_release`、`finalize_release`、`before_production_deployment`／`after_production_deployment`）與 `release_tasks.py`；`production.create_production_rollback`（api 建立 `queued` 的手動回復部署）。
- **api 不部署**：api 只負責檢查、記錄與交給 worker；部署永遠在 worker 的 `deploy_production`。worker 任務只接受 id，自己再驗證申請已核准、核准紀錄完整、正式版本沒變。
- **掛勾**：`deploy_flow.execute_deployment` 在正式部署前後呼叫 `before_production_deployment`／`after_production_deployment`：回復部署開始時推 `rollback.started`，結束時寫 `deployment.rolled_back` 事件、通知 Project owner 與 IT Admin、推 `rollback.completed`，並把被回復版本的 `deployed` 申請改成 `rolled_back`；`triggered_by=release` 的部署結束時 `finalize_release`。部署當下的自動回復與 P7-h 的觀察期回復走同一個掛勾。
- **手動回復**：`POST …/environments/production/rollback` 在 api 建立 `triggered_by=user` 的 `queued` 回復部署，交給 `jb_one.run_production_rollback`，由 worker 呼叫 `rollback_production`（先備份、再 dry-run、再切換）。
- **事件與通知**：6 個平台事件（`release.requested`、`release.approved`、`release.rejected`、`release.deployed`、`release.failed`、`deployment.rolled_back`）寫進 `event_outbox`，給 Phase 6 的自動化流程訂閱；通知版型的重點欄位在 `notification_render.py`。站內通知寫 `notifications`（category `release`），前端頁首的通知鈴鐺每 60 秒與視窗取得焦點時讀 `GET /notifications`。
- **web**：應用總覽的測試／正式兩張環境卡與「申請發布」對話框、版本頁每版的掃描／QA／變更類型／發布申請／環境標記（P5-f #78）、發布核准頁 `/applications/releases`（與 `[id]` 明細）、應用明細的「發布」分頁（申請紀錄、正式環境部署紀錄、手動回復）、頁首通知鈴鐺（`components/layout/notification-bell.tsx`）。

## 發布後的觀察期與應用健康（P7-h #60，ADR-0008）

```mermaid
flowchart LR
    REL["正式發布成功<br/>（after_production_deployment）"] -->|start_observation| OBS[("deployment_observations<br/>observing")]
    BEAT["ops-worker beat<br/>每 PROD_OBSERVATION_INTERVAL_SECONDS"] -->|"jb_one.observe_production<br/>（agents 佇列）"] W["worker<br/>observation.observe_once"]
    W -->|"GET /runtime/internal/apps/{code}/health"| RT[runtime]
    W -->|"jb_one.run_service_probe<br/>（sandbox 佇列）"| SB["sandbox-worker<br/>打每個服務的 health_path"]
    SB -->|Redis 結果| W
    W -->|"觀察中：連續失敗達門檻"| RB["rollback_production<br/>triggered_by=maintenance"]
    W -->|"rollback_safe=false／第一次發布／回復失敗"| INC1["critical 異常<br/>app_observation_failed"]
    W -->|"觀察期以外：連續失敗達規則門檻"| INC2["app_unhealthy／<br/>code_service_unhealthy"]
    INC2 -->|"A12 診斷 → 白名單 restart_code_service"| SB
```

- **觀察期**：正式發布（不是回復）成功後建一筆 `deployment_observations`，期間與連續失敗門檻來自維運設定（`ops_settings.observation`，預設 10 分鐘、3 次）。每一輪檢查 runtime 的應用健康（`status=ok`、`query_ok`、schema 是觀察中的版本）與各服務的 health_path；連續失敗達門檻就呼叫 `rollback_production(triggered_by="maintenance")` 回到發布前的版本（`rollback_reason` 以 `observation：` 開頭）。版本 `rollback_safe=false`（發布申請算出 `destructive`）或第一次發布只開 critical 異常、通知 Project owner 與 IT Admin，不回復。回復成功後的事件、通知與發布申請 `rolled_back` 走 P5-e2 的掛勾。
- **不明不算失敗**：連不上 runtime 本身（平台層故障，由 `service_unhealthy` 告警處理）與 sandbox-worker 沒有回探測結果（忙於建置）都算「不明」，不累計，不會因為平台重啟而回復正常的發布。
- **誰執行**：beat 在 ops-worker（只能一個實例），但檢查與回復在一般 worker：它有 runtime 內部介面與正式部署需要的設定，ops-worker 刻意沒有。worker 不在 code-services 網路，服務健康由 sandbox-worker 探測（`ServiceDeployer.probe`，不改任何 container）。Redis 鎖保證同一時間只有一輪；有正式部署進行中的應用該輪略過。
- **應用健康檢查**：同一輪也檢查觀察期以外的已發布應用，連續失敗次數記在 Redis；達規則門檻建立 `app_unhealthy`（目標 `production/<code>`）或 `code_service_unhealthy`（`production/<code>/<服務>`），恢復時標「來源已恢復」。指標 `jb_one_app_health{app, component}`。
- **白名單動作**：`restart_code_service`（派 `ServiceRestartJob` 給 sandbox-worker，只重啟標籤相符的既有 container，再做健康檢查）、`restore_test_environment`（用部署服務的 `prepare_test_deployment` 建部署交給部署任務）。兩者都不在 api／worker 直接呼叫 Docker。

## QA 執行環境（P5-b1 #75，ADR-0004）

QA 在**測試環境部署之後**執行，結果寫進 `app_versions.qa_status`，用來擋發布申請（發布閘門 `qa`，`RELEASE_REQUIRE_QA_PASSED` 預設 true），**不擋**測試環境部署。測試不跑在 Project Owner 試用的 `app_<code>_test`，而是跑在每次重建的 QA schema `app_<code>_qa`，用合成身分：不汙染試用資料，也碰不到正式資料。測試由平台依 Application DSL **自動產生、不經模型**（A09 是平台邏輯）；模型產生案例、E2E、失敗自動修正屬於 P5-b2（#140）。

```mermaid
sequenceDiagram
    autonumber
    participant T as 觸發（任務樹 testing 階段／POST /applications/{id}/qa/runs）
    participant W as worker（jb_one_worker.qa_runs）
    participant G as jb_one_agents.agents.qa（純函式）
    participant R as runtime 內部介面
    participant S as app_<code>_qa
    participant D as PostgreSQL（平台）

    T->>D: qa_runs（queued）
    W->>D: running、app_versions.qa_status=running、SSE qa.started
    W->>G: generate_platform_cases(DSL)＋generate_unit_cases(services)、generate_fixtures(DSL)
    W->>D: test_cases（同一版同一個 fingerprint 沿用）
    W->>R: POST /runtime/internal/qa/{code}/prepare {run_id, version_id, fixtures}
    R->>S: DROP SCHEMA／DROP ROLE → 重建（擁有者＋只有 DML 的請求角色）→ 套用 DSL；夾具登記在 Redis
    loop 每個案例（檢查取消、案例逾時、整次逾時、QA_MAX_CASES）
        W->>R: POST …/execute {user_key, method, path, body}（每一步）
        R->>R: ASGI 子請求交給內部 QA 子應用（同一組 router，身分來自夾具）
        R->>S: SET LOCAL ROLE app_<code>_qa
        W->>D: test_results（每 10 筆 SSE qa.case.completed）
    end
    W->>R: POST …/teardown（取消時不呼叫）
    W->>D: passed／failed／error、qa_status、SSE qa.completed
    W->>D: 同一交易：稽核、outbox qa.completed；failed／error 另寫站內通知
```

- **QA schema 與角色**（runtime `jb_one_runtime/qa/environment.py`）：`AppTarget(code, "qa")` 是 `app_<code>_qa`，角色模型比照正式環境——擁有者 `app_<code>_qa_owner`（只給 `runtime_admin`）、只有 DML 的請求角色 `app_<code>_qa`（只給 `runtime`），權限測試反映正式環境的行為。`prepare` 在一個交易裡刪除舊的再重建並套用該版 DSL（全新 schema，沒有 ADR-0015 的加法限制，部署程式與正式、測試環境共用 `ddl/deployer.py` 的 `bootstrap_operations`、`apply_operations`）；`teardown` 刪除；`QA_KEEP_SCHEMA=true` 時保留到下一次 prepare。
- **同一套處理管線**（`jb_one_runtime/identities.py`、`qa/state.py`、`qa/dispatch.py`）：身分與部門解析抽成 `IdentitySource` 介面，平台資料實作（`PlatformIdentity`，讀 `users`、`departments`、`app_role_assignments`）與夾具實作（`FixtureIdentity`，合成使用者 id＝`uuid5(run_id, key)`）兩種；請求處理（應用角色解析、資料列範圍、欄位驗證、名錄、核准人解析、簽核）一律經 `RequestContext.identity` 查，沒有為 QA 複製一份 CRUD。`execute` 組一個 ASGI 子請求，`scope["state"]` 帶 QA 狀態，交給 `main.py` 建立的**內部 QA 子應用**（和對外 API 同一組 router，只多一個要求 QA 狀態的依賴，不掛在任何 HTTP 路徑上）；`load_application` 在 QA 模式回傳 prepare 登記的版本、`AppTarget` 用 `qa` 環境。
- **測試產生**（`jb_one_agents/agents/qa/`，純函式、不呼叫模型）：`generate_platform_cases(dsl)` 依 DSL 規格推導預期結果，涵蓋規則見 [APPLICATION_DSL.md](APPLICATION_DSL.md)「平台自動測試」；`generate_fixtures(dsl)` 產生四個部門（含上下層與平行部門）、每個角色在每個部門的使用者、每個部門的主管。案例步驟與檢查是 JSON（`test_cases.steps`），`executor.run_case` 依序執行。
- **執行**（worker `qa_runs.py`，Celery 任務 `jb_one.run_qa`，`agents` 佇列；只用 HTTP 呼叫 runtime，不需要 Docker）：每個案例逾時 `QA_CASE_TIMEOUT_SECONDS`、整次 `QA_RUN_TIMEOUT_SECONDS`、上限 `QA_MAX_CASES`；每個案例之前與每次呼叫 runtime 之前檢查取消，取消後不再呼叫 runtime。完整日誌寫 `QA_LOG_ROOT/<application_id>/<qa_run_id>.log`（逐行時間、遮罩）。runtime 不可用或 prepare 失敗是 `error`（平台問題，`qa_status` 回到 `not_run`）。
- **任務樹的位置**：`testing`（A09）是 `STAGES` 的最後一個，`agent` 種類的平台邏輯階段：`deployment` 成功之後、或程式碼階段全部 skipped 時接在架構設計之後，對當時的 `test_version_id` 在**同一個 worker 程序內**執行一次 QA（`qa_stage_runtime.py`，同 `app_release` 的部署，不排 Celery 再輪詢）。QA 沒有通過：子任務與父任務 `failed`（`qa_failed`），應用已經在測試環境可以試用，只是不能申請發布。
- **web**：工作區任務樹的「測試」階段卡（各類型通過、失敗數與 QA 執行連結）、應用明細的「測試」分頁（執行列表、明細、日誌下載、重新執行、取消）、版本頁的 `qa_status`、QA 中心 `/qa`（全平台最近的執行與各應用最近 30 天的通過率）。

## 應用對外 API 與 API 金鑰（P6-d2 #67）

外部系統（ERP、報表工具等）只能透過應用的資料 API 交換資料（規格 4.2、ADR-0004）：不連資料庫、不經 Agent。平台 api 管金鑰，runtime 驗金鑰與記錄呼叫。

```mermaid
flowchart LR
    EXT["外部系統<br/>Authorization: Bearer jbk_prod_…"] --> NG["Nginx<br/>/runtime/ 依來源 IP 限流"]
    NG --> RT["runtime<br/>entities/{entity}/records"]
    RT -->|"key_hash 查表（runtime 角色，欄位層級 SELECT）"| PG[("app_api_keys")]
    RT -->|"每把金鑰滑動視窗"| RD[("Redis")]
    RT -->|"SET LOCAL ROLE app_&lt;code&gt;"| APP[("應用 schema")]
    RT -.->|"佇列＋每秒批次 INSERT"| CALLS[("app_api_calls")]
    WEB["web：應用明細 › API 分頁"] --> API["api<br/>/applications/{id}/api-keys、api-calls、openapi.json"]
    API --> PG
    API --> CALLS
    OPS["ops-worker<br/>每小時清除過期紀錄"] --> CALLS
```

- **身分來源**：金鑰是 runtime 的第三種身分來源（平台 access token、QA 身分夾具之外），只接在 records 的六個路由（`records.context.load_request_context(allow_api_key=True)`）。認證後的 `RequestContext` 帶 `api_key`，`action_scopes()` 改由權限碼決定（一律 `all` 範圍），其餘處理管線（驗證、寫入、異動紀錄、事件）完全共用；寫入以建立金鑰的人為操作人。
- **權限碼**：`<實體>:<動作>`（`jb_one_runtime/api_keys/codes.py`），只能核發 DSL 至少一個角色有的組合；api 建立時與 runtime 請求時用同一份程式判斷。
- **速率限制**：Nginx 依來源 IP（全部 `/runtime/`，擋單一來源的洪水）＋ runtime 依金鑰（Redis 滑動視窗，`rate_limit_per_minute`，429＋`Retry-After`），分工見 `infrastructure/nginx/README.md`。
- **呼叫紀錄**：`ApiCallLogMiddleware` 在回應後把紀錄丟進記憶體佇列，lifespan 的背景任務每秒批次寫入（不拖慢請求、失敗只記 warning）；保留期限由 ops-worker 清除（runtime 沒有 DELETE 權限）。
- **OpenAPI**：`jb_one_runtime/openapi.py` 由環境目前版本的 DSL 產生（實體 CRUD、查詢參數、錯誤格式、Bearer 安全定義），api 的 `GET /applications/{id}/openapi.json` 提供給前端的「API」分頁。

## 應用報表與排程寄送（P6-e #66）

DSL 的 `reports` 由 runtime 即時查詢應用 schema（沒有預先彙總的表），畫面、Dashboard widget、匯出檔與排程寄送共用同一段查詢程式與同一種結果格式。

```mermaid
flowchart LR
    WEB["web：報表頁、Dashboard 的 report widget"] -->|"Bearer access token<br/>GET …/reports/{report}、/export"| RT["runtime<br/>reports/（params → query → export）"]
    RT -->|"SET LOCAL ROLE 請求角色<br/>SET LOCAL statement_timeout<br/>資料列範圍＋日期／部門參數"| APP[("應用 schema")]
    RT -->|"使用者、部門名稱"| PG[("平台 users／departments")]
    SCH["平台排程<br/>schedule.tick"] --> N8N["n8n 流程"]
    N8N -->|"收件人解析（app_role）"| API["api"]
    N8N -->|"匯出應用報表（每位收件人）"| API
    API -->|"RUNTIME_INTERNAL_SECRET<br/>POST /runtime/internal/apps/{code}/reports/{report}/export<br/>（以收件人身分）"| RT
    API -->|"附件（base64，TTL）"| RD[("Redis")]
    N8N -->|"送 Email（附件 ID）"| API
    API -->|"SMTP（附件只寄給檢視者本人）"| MAIL["郵件伺服器"]
```

- **查詢**（`apps/runtime/jb_one_runtime/reports/query.py`）：DSL 報表 → SQLAlchemy Core。統計報表是 `GROUP BY` 分組欄位（日期欄位用 `date_trunc` 換算 Asia/Taipei 的期間）加聚合（count、sum、avg、min、max），明細報表是欄位清單；WHERE 一律含 `deleted_at IS NULL`、資料列範圍（`records/access.scope_condition`，和列表同一套）、報表的固定條件（`records/conditions.to_sql`，和 Dashboard 同一套）、日期區間與部門子樹。筆數先 `count(*)`（統計報表是分組數）再 `LIMIT/OFFSET`，上限 `min(max_rows, RUNTIME_REPORT_MAX_ROWS)`。查詢在 `app_role_connection` 的交易內先 `set_config('statement_timeout', …, true)`，PostgreSQL 取消查詢（SQLSTATE 57014）時回 504。
- **結果格式**：`columns[]`＋`rows[][]`（每格 `{value, label}`），值的格式和 Record 相同，`label` 是顯示文字（選項名稱、使用者與部門名稱、reference 的 title、日期期間）。前端的表格與圖表、Excel、PDF 都從這一份產生。
- **匯出**（`reports/export.py`）：openpyxl（write-only）與 reportlab（PDF 內建 CID 字型或設定的 TrueType），純 Python、在背景執行緒產生，和 api 同一個 image 已有的相依，不需要系統套件。
- **排程寄送**：沒有新的排程機制，用 #62 的 `schedule.tick` 自動化流程；平台節點只多了「收件人解析」的 `app_role` 規則、「呼叫外部連線」的「匯出應用報表」操作、「送 Email」的附件參數。api 經 runtime 內部介面以**收件人本人**的身分匯出（`records.context.user_context`），附件暫存 Redis、不進 n8n 與資料庫，寄送時再確認附件的檢視者就是收件人。資料保護見 `docs/SECURITY.md`「報表與匯出的資料保護」。
- **前端**（`apps/web/components/runtime/runtime-report.tsx`）：篩選列（日期區間、部門）、表格（分頁）、自製 SVG 圖表（長條、折線、圓餅、數字卡；不引入圖表函式庫）、匯出按鈕（帶 Bearer 取 blob 後下載）。

| 元件 | 位置 |
|---|---|
| DSL | `packages/application-dsl`（`Report*` 模型、Schema、引用檢查） |
| runtime | `apps/runtime/jb_one_runtime/reports/`、`api/reports.py`、`api/internal.py`（內部匯出、角色成員） |
| api | `apps/api/app/services/report_exports.py`、`api/v1/notification_delivery.py`（`/automation/reports/export`、`/notifications/send` 的附件） |
| n8n | `integrations/n8n/nodes/`（三個節點的擴充）、`integrations/n8n/workflows/jb-one-scheduled-report.json` |
| web | `apps/web/components/runtime/runtime-report.tsx`、`lib/runtime-api.ts` |

## Workflow Agent 的自動化流程草稿（P6-g2 #72，ADR-0022）

A08 Workflow Agent 在 `app_release` 之後多一個 `automation` 階段：依部署後的 DSL、已確認需求與知識庫，產生 n8n 自動化流程**草稿**，由 Project Owner 確認後才啟用。平台側的流程表、版本、節點白名單與收件人解析（P6-b、P6-c）原本就有，這張票補上「誰來產生」。

```mermaid
flowchart LR
    REL["app_release<br/>部署後的 DSL"] --> AU["automation（A08）<br/>流程規格（6 種節點）"]
    KB[("知識庫")] -.->|"knowledge_search"| AU
    AU -->|"compile.py<br/>補觸發、篩選事件 IF、回報節點"| DEF["n8n 定義<br/>連線只有佔位"]
    DEF -->|"save_agent_drafts<br/>validate_definition"| FL[("automation_flows<br/>draft、source=agent")]
    FL -->|"工作區右欄 確認啟用<br/>POST /automation-flows/id/confirm"| ACT["綁定連線 → 新版本 → 推送 n8n 並啟用"]
```

- **階段與跳過**：`automation` 是任務樹的第七個階段（共 14 個階段），掛 A08 的代碼，排在 `app_release` 之後、`architecture` 之前（程式碼階段可能停在「建置通過、待合併」，排後面會讓流程永遠等不到；`testing` 仍是最後一個）。需求、結構化需求與最新訊息都沒有自動化關鍵字（而且專案沒有 Agent 先前產生的流程）時不呼叫模型直接略過；模型交空陣列也略過。Agent 回 `stage_status="skipped"`，worker 把子任務 `running → skipped`（狀態機多這個轉換），父任務照常往下跑。
- **流程規格而不是 n8n JSON**：模型交觸發、節點圖（6 種：收件人解析、送 Email、送 Teams、呼叫外部連線／匯出報表、等待、IF）、需要的外部連線與需人工提供的項目；`compile.py`（純函式、結果固定）補平台的固定參數、觸發節點、篩選事件的 IF（應用事件依實體與環境過濾）與回報執行結果節點。**兩層白名單**：Agent 的 6 種比平台的 `ALLOWED_NODE_TYPES` 窄，不能用 Code 節點；提交時 `flow_issues()` 驗、寫入前 `validate_definition` 與 `COMPILED_NODE_TYPES` 再驗。不合格沿用 Metadata 階段的提交迴圈重交，次數用盡 → `AI_AUTOMATION_INVALID`（失敗原因 `automation_invalid`）。
- **草稿寫入**：`automation_flows` 多 `source_task_id`、`agent_key`（同 Project 唯一）、`agent_spec`（migration `0030`）。新 key → draft v1；既有 key → 定義或觸發有變才產新版本；啟用中的流程不改觸發事件型別與 cron。不啟用、不同步 n8n。需求修改走既有的修改機制，`automation` 拿到先前的規格沿用 key 產新版本，並在對話說明差異。
- **外部連線由人選**：Agent 不知道連線 ID，定義裡是 `__JB_ONE_CONNECTION_<KEY>__` 佔位。Project Owner「確認啟用」時每個佔位換成一條啟用中、允許這個 Project、類型相符的連線（剛好一條可用就自動用；沒有或多條而沒指定 → 409 `AUTOMATION_CONNECTION_REQUIRED`），產新版本後走既有的啟用；`POST /activate` 遇到佔位也回 409。連線名稱與 ID 會出現在 Project Owner 的選單，設定與憑證不會。
- **預設只處理正式環境**：規格的 `environment` 預設 `production`，避免測試資料寄給真人。
- **報表也由生成流程產生**：同一張票讓 A04 產生 `reports`（skeleton 的頁面型別多 `report`），自動化流程的「匯出報表」只能引用 DSL 裡的報表代碼。

## 程式碼服務的合併與測試環境部署（P4-f #54）

```mermaid
sequenceDiagram
    autonumber
    participant K as worker（agents）
    participant G as Gitea
    participant S as sandbox-worker
    participant Reg as registry
    participant T as runtime
    participant D as PostgreSQL
    participant C as 服務 container

    Note over K: 建置與檢查通過 → 測試環境部署階段（A11，平台邏輯）
    K->>G: 合併閘門：每個服務最新建置 passed、commit＝分支 head（Agent token 讀）
    K->>G: 依序 merge PR（管理 token、force）→ pr.merged
    K->>D: code_service_builds（trigger=merge、main commit）
    K->>S: sandbox 佇列：建置正式 image
    S->>G: 取 main 的服務目錄
    S->>Reg: docker push → repository@sha256:…
    K->>D: 新的 app_versions（DSL 沿用測試版本、services 鎖 digest、git_commit_hash）
    K->>D: deployments（queued）；缺應用憑證 → waiting_secrets 並停下
    K->>T: POST /runtime/internal/deployments（#82：schema）
    K->>S: sandbox 佇列：啟動服務（環境變數整包加密）
    S->>Reg: 依 digest 拉 image
    S->>C: 建立 container（非 root、唯讀、只接 code-services 網路）
    S->>C: GET http://<container>:<port><health_path>
    alt 全部健康
        S-->>K: 結果寫 Redis（plan.services）
        K->>D: deployment succeeded、test_version_id → 新版 → deploy.completed
        K->>S: sandbox 佇列：清理（切換之後才移除舊版 container）
    else 失敗
        S->>S: 移除這次新建的 container（舊版不動）
        S-->>K: 失敗（SERVICE_HEALTH_CHECK_FAILED…）
        K->>D: deployment failed；建立 rollback_from 的部署並執行 → deploy.rolled_back
    end
```

- **誰做什麼**：agents worker 的部署階段（`jb_one_worker.release_runtime.DbReleaseRuntime`）負責合併、產生版本、建立部署，並在**同一個程序**直接執行部署流程（`deploy_flow.execute_deployment`，不再排進 `agents` 佇列等自己）；要用 Docker 的兩件事（建正式 image、啟動服務 container）派到 `sandbox` 佇列，由唯一掛 Docker socket 的 sandbox-worker 執行。手動部署與回復（`POST …/deployments`、`POST …/environments/test/rollback`）走 `jb_one.run_app_deployment`，同一套流程。
- **#82 的 `DeploymentRunner` 介面不變**：程式碼服務是插入的 `DeployStep`（`ServicesDeployStep`，`DispatchAndPollStep` 範本），寫 `plan.services`；步驟失敗時 `test_version_id` 不切換，外層的 `deploy_flow` 再決定要不要自動退回。
- **網路**：compose 的 internal 網路 `code-services`（名稱固定 `CODE_SERVICE_NETWORK`）只有 api（代理 `/api/v1/apps/{code}/svc/...`）、postgres、sandbox-worker 與服務 container。
- **registry**：推送與拉取都是主機的 Docker daemon，所以開發與正式都把 registry 綁在主機的 `127.0.0.1:REGISTRY_HOST_PORT`（`CODE_SERVICE_REGISTRY`）。
- **停用**：`CODE_AUTO_MERGE_ENABLED=false` 時部署階段不執行，任務停在「建置通過、待合併」（緊急停用自動合併用）。

### 資料庫角色與應用 schema（#81、#82，ADR-0016）

```mermaid
flowchart LR
    subgraph clients["連線的服務"]
        API["api、worker、migrate<br/>平台擁有者帳號（POSTGRES_USER，superuser，已知風險）"]
        RTS["runtime"]
    end
    subgraph db["PostgreSQL（同一個資料庫）"]
        subgraph pub["public schema：平台表"]
            P1["applications、app_versions、<br/>app_role_assignments、departments、<br/>user_roles、roles、users（部分欄位）"]
            P2["其他平台表（audit_logs、llm_calls、<br/>app_repositories…）"]
        end
        subgraph appschema["應用 schema（每個應用兩個：測試 app_#lt;code#gt;_test、正式 app_#lt;code#gt;）"]
            T1["實體表（每個 DSL 實體一張）"]
            T2["固定表：schema_meta、approval_instances、<br/>approval_steps、record_history、outbox"]
        end
    end
    API -->|"全部權限"| P1
    API -->|"全部權限"| P2
    RTS -->|"runtime 角色：只讀 P1（欄位層級限制）"| P1
    RTS -->|"runtime_admin 角色：部署時 CREATE ROLE／SCHEMA，<br/>SET LOCAL ROLE 成應用角色執行 DDL"| appschema
    RTS -->|"測試環境請求：SET LOCAL ROLE app_#lt;code#gt;_test（schema 與表的擁有者）<br/>正式環境請求：SET LOCAL ROLE app_#lt;code#gt;（只有 DML，不是擁有者）"| appschema
```

- 只有 `runtime` 服務拿到 `runtime`、`runtime_admin` 兩個角色的密碼（`RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD`；migrate 服務為了建立角色也有）；api 與 worker 都沒有，部署與重設測試資料（只對測試環境）要經 runtime 的內部介面（`RUNTIME_INTERNAL_SECRET`）。
- **正式環境拆成擁有者與請求角色**（ADR-0020）：schema `app_<code>`；擁有者 `app_<code>_owner`（NOLOGIN NOINHERIT，只 GRANT 給 `runtime_admin` WITH SET，部署時 `SET ROLE` 後做 DDL）；請求角色 `app_<code>`（NOLOGIN NOINHERIT，只 GRANT 給 `runtime` WITH SET；schema USAGE、表 SELECT／INSERT／UPDATE／DELETE、sequence USAGE／SELECT，新表靠 `ALTER DEFAULT PRIVILEGES FOR ROLE app_<code>_owner IN SCHEMA app_<code>` 自動授權，`schema_meta` 只有 SELECT）。兩個角色都在**第一次正式部署**時由 `runtime_admin` 建立（0025 不建角色）。請求處理即使有 SQL 注入也做不了 DDL。測試環境維持單一角色 `app_<code>_test`（同時是擁有者與請求角色，owner 決定）。
- 應用 schema 與應用角色**不在 Alembic**：部署時由 runtime 依 DSL 建立與升級（固定表的版本號是 `runtime_schema_version`，目前為 2），`alembic check` 看不到它們。表結構見 [ERD.md](ERD.md)「應用 schema」，角色矩陣與取捨見 [SECURITY.md](SECURITY.md)「資料庫角色矩陣」「Metadata Runtime 的資料隔離與內部介面」。
- **Redis 的快取失效**：部署完成後 worker `PUBLISH jb-one:runtime:app-invalidated`，runtime 的背景訂閱讓 `AppCache` 失效（訂閱重新連線時一律清空）；`DslCache` 以版本 id 為 key，內容不可變，不需要失效。runtime 對 Redis 只做這個訂閱與健康檢查的 ping。

## 二、目標架構（已決定，尚未全部實作）

```mermaid
flowchart TB
    U[使用者] --> WEB[平台前端] --> API[平台 API]
    API --> DB[("PostgreSQL")]
    API --> Q[("Redis / Celery")]
    Q --> AE["agent-engine（LangGraph）"]
    AE --> GW[AI Gateway] --> LLM[雲端模型]
    AE --> GIT[內部 Gitea]
    API --> RT["Metadata Runtime（含簽核引擎）"]
    RT --> APPDB[("各應用 schema／Database")]
    RT -->|事件| N8N[n8n]
    RT -.引用.-> CS["程式碼服務 container"]
```

上圖中 API、Redis／Celery、agent-engine、AI Gateway、雲端模型已在 Phase 2 實作；Phase 4 補齊內部 Gitea（#47）、程式碼服務模板（#49）、Docker Sandbox 建置與品質檢查（#51）、Architect Agent 與服務合約（#52）、Database／Backend／Frontend Agent 與自動修正（#53）、合併、正式 image、`app_versions` 鎖 digest、測試環境部署與回復（#54）、應用程式中心的前端（#55），端到端流程見 [CODE_SERVICES.md](CODE_SERVICES.md)；**只有「Metadata Runtime 代理到程式碼服務 container」這一段仍暫放在 api**（Phase 3 的 runtime #82 沒有承接，搬遷留給 #83 之後的 runtime 票）。Metadata Runtime 的 manifest、部署與重設測試資料、各應用 schema 的建立在 #82 實作；資料 CRUD 在 #83；簽核引擎、我的待簽（含平台 `GET /api/v1/me/inbox`，經 runtime 內部介面取得）、應用 Dashboard 與應用 schema 的 outbox 寫入在 #84。n8n 與平台事件 outbox 已在 Phase 6 的平台層實作；Metadata Runtime 的簽核與資料異動事件在 P6-a2（#68，ADR-0021）接進同一條管線（runtime 在應用交易裡直接寫平台 `event_outbox`）。Metadata 應用的生成（A03／A05／A04／A08 產 DSL 片段、確認文件閘門、`continue`、組裝與自動部署）在 #86（見〈生成到部署〉）；MVP 的端到端驗收劇本見 [MVP_ACCEPTANCE.md](MVP_ACCEPTANCE.md)。

| 決策 | 內容 | 影響 |
|---|---|---|
| [ADR-0001](adr/0001-metadata-apps-run-on-shared-runtime.md) | Metadata 應用由共用的 Metadata Runtime 讀 Application DSL 執行 | 不產生程式碼、不各自部署；發布＝切換版本指標；每個應用獨立 schema 與 DB Role；**已實作**（Phase 3：#82 runtime 服務與部署、#83 表單／列表／CRUD、#84 簽核與 Dashboard、#86 生成；Phase 5：P5-e1 #139 正式環境的版本切換與內部部署函式，P5-e2 #77 發布申請與核准） |
| [ADR-0002](adr/0002-code-services-attach-to-metadata-apps.md) | DSL 做不到的部分寫成附掛的程式碼服務 | 沒有 `generation_mode`；版本同時鎖 DSL 與 image digest；**已實作**（Phase 4：`app_versions.services` 鎖 digest、只改 DSL 的版本沿用服務；runtime 代理暫放 api） |
| [ADR-0003](adr/0003-one-project-one-application.md) | 一個 Project 一個 Application | `applications.project_id` unique；**已實作**（#47，建立 Project 時自動建立） |
| [ADR-0004](adr/0004-cloud-models-agents-never-see-production-data.md) | 雲端模型為主，Agent 不接觸正式資料 | 模型呼叫只能經 AI Gateway（遮罩、稽核、成本）；**已實作**，見 `SECURITY.md`、`AGENT_RULES.md` |
| [ADR-0005](adr/0005-agents-defined-in-code.md) | Agent 的 prompt、工具、流程定義在程式碼 | DB 只存執行設定；沒有「建立 Agent」；**已實作** |
| [ADR-0006](adr/0006-app-code-in-internal-gitea.md) | 應用程式碼放內部 Gitea | 一個應用一個 repo；build 在 Docker Sandbox；Gitea 要備份；**已實作**（Phase 4：#47 Gitea 服務、repo 與分支保護、限定 repo 的 token；#51 Docker Sandbox 建置與品質檢查、Gitea 狀態檢查；#54 合併與正式 image）；QA 與 Security Scan 閘門在 Phase 5；Gitea 的備份流程還沒建立 |
| [ADR-0007](adr/0007-trunk-based-with-autopilot.md) | 平台 repo 用 trunk-based，由 autopilot 派工 | `main` 隨時可部署 |
| [ADR-0008](adr/0008-production-publish-requires-human-approval.md) | 正式發布一律人工核准，回復可自動 | 需要發布申請與稽核；Phase 4 只做到測試環境（自動部署與自動退回）；**已實作**（P5-e2 #77：發布申請與兩段核准〔Project owner、IT Admin〕、發布閘門、手動回復；`POST /applications/{id}/publish` 改回 410 `PUBLISH_ENDPOINT_REMOVED`；AI 不能發布，見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)） |
| [ADR-0009](adr/0009-single-organization.md) | 單一公司 | 權限邊界是部門；查詢不帶 organization 條件 |
| [ADR-0010](adr/0010-project-visibility.md) | Project 只有成員與管理者可見 | `project_members` 與一致的可見性檢查；**已實作**（Phase 1） |
| [ADR-0011](adr/0011-approvals-run-in-metadata-runtime.md) | 簽核在 Metadata Runtime，n8n 只做周邊自動化 | runtime 需要事件 outbox；**已實作**（#84：簽核引擎、我的待簽；P6-a，#69：平台 `event_outbox` 與 n8n；P6-a2，#68：runtime 在應用交易裡直接寫平台 `event_outbox`，見 ADR-0021） |
| [ADR-0012](adr/0012-mvp-at-end-of-phase-3.md) | MVP 在 Phase 3 結束時驗證 | Phase 3 含簽核與 Dashboard，約 6 週；**程式與驗收劇本已完成**（[MVP_ACCEPTANCE.md](MVP_ACCEPTANCE.md)），真環境與真模型的驗收由 owner 照劇本跑（見 [../PHASE_3_REPORT.md](../PHASE_3_REPORT.md)） |
| [ADR-0013](adr/0013-sso-binds-to-pre-provisioned-users.md) | SSO 只認預先建立的帳號 | 首次用 email 綁定，之後比對 `tid`＋`oid`；**已實作**（Phase 1） |
| [ADR-0014](adr/0014-anthropic-primary-model-provider.md) | AI Gateway 以 Anthropic Claude 為主要供應商，預留 OpenAI | `agents.model_provider` 第一版只有 `anthropic`；價格表放設定；**已實作** |
| [ADR-0015](adr/0015-test-deployments-apply-additive-schema-changes-only.md) | 應用版本部署到測試環境只做加法變更 | 刪欄位、改型別等破壞性變更部署失敗；欄位代碼不可改作他用；**已實作**（#82 planner） |
| [ADR-0016](adr/0016-runtime-uses-platform-token-and-per-app-db-roles.md) | runtime 以平台 access token 認證，切換應用專屬 DB Role 隔離 | `runtime`／`runtime_admin` 角色；每個應用一個 schema 與 NOLOGIN 角色，請求時 `SET ROLE`；**已實作**（#81 角色、#82 runtime） |
| [ADR-0017](adr/0017-department-manager-on-departments.md) | 部門主管記在 `departments.manager_user_id` | 簽核的「申請人部門主管」從這裡解析；空缺時沿上層部門往上找（找不到才送出失敗）；**已實作**（#81 欄位與 API、#84 解析） |
| [ADR-0018](adr/0018-embedding-provider.md) | embedding 走 AI Gateway 的 `embed()`，第一版用 Voyage AI（voyage-3.5、1024 維） | 只送遮罩後文字；維度寫死在 migration；OpenAI 為第二個可用供應商（#115）、本地 embedding 不做；**已實作**（P6-f，#70） |
| [ADR-0019](adr/0019-n8n-as-controlled-executor.md) | n8n 只當受控執行器 | 流程定義由平台保管並為唯一真實來源（啟用時覆寫）；事件只由平台 outbox 送出；每條流程獨立 webhook；n8n 不保存業務狀態、不碰憑證；停用以平台為準；Code 節點風險與未來限制；**已實作**（P6-a／b／c，#69、#62、#63） |
| [ADR-0020](adr/0020-production-schema-changes-backup-and-rollback.md) | 正式環境的資料結構只做加法、每次部署前備份，回復只切版本指標 | 永不 DROP（拿掉的項目保留）、沒有空表例外；每次正式部署前 `pg_dump` 應用 schema；回復不還原資料；有自帶 migration 的服務不能上正式環境；正式環境擁有者與請求角色拆開；**已實作**（P5-e1，#139） |
| [ADR-0021](adr/0021-runtime-writes-platform-event-outbox.md) | Metadata Runtime 在應用交易裡直接寫平台的事件 outbox | 同一個交易暫時回到 `runtime` 角色寫 `event_outbox`（欄位層級 INSERT＋RLS，只能寫 `record.*`／`approval.*`）；QA 不送出；應用 schema 的 `outbox` 不再寫入；payload 只有 `title` 一個欄位值；目前簽核人與逾期提醒也由 runtime 提供；**已實作**（P6-a2，#68） |
| [ADR-0022](adr/0022-workflow-agent-compiles-flow-specs-into-drafts.md) | Workflow Agent 交流程規格、平台編成 n8n 草稿，由人確認啟用 | A08 兩個子圖同一個代碼（`workflow`、`automation`）；`automation` 排在 `app_release` 之後、`architecture` 之前（任務樹 14 個階段），沒有自動化需要時 `skipped`；模型交流程規格、`compile.py` 編成 n8n 定義；兩層白名單，Agent 不能用 Code 節點；草稿 `draft`、不啟用、不同步 n8n；外部連線用佔位、Project Owner 確認啟用時選；預設只處理正式環境；**已實作**（P6-g2，#72） |

## 事件管線與 n8n 邊界（已實作，#69）

ADR-0011 的「runtime 要有可靠的事件 outbox」先在平台層落地；Metadata Runtime 的簽核與資料異動事件（P6-a2 #68，ADR-0021）沿用同一條管線：runtime 在應用交易裡暫時回到登入角色 `runtime`，直接寫 `event_outbox`（欄位層級 INSERT＋RLS），QA 環境不寫。

```mermaid
flowchart LR
    BIZ["業務交易<br/>（文件確認、任務結束、發布）"] -->|同一個交易| OB[("event_outbox<br/>pending")]
    RT["Metadata Runtime<br/>（資料異動、簽核、逾期提醒）"] -->|同一個應用交易| OB
    OB --> DP["event-dispatcher<br/>python -m jb_one_worker.dispatcher"]
    DP -->|"POST＋HMAC 簽章<br/>X-JB-Event-Id"| N8N["n8n（內部網路）<br/>驗章 → 去重 → 自動化流程"]
    DP -->|連續失敗／恢復| AU[("audit_logs<br/>automation.delivery_*")]
    IT["IT Admin 瀏覽器"] -->|"/api/v1/automation/n8n/*<br/>automation.manage"| API["api 反向代理"] --> N8N
```

| 元件 | 位置 | 內容 |
|---|---|---|
| 寫事件 | `apps/api/app/services/events.py` | `emit_event(session, …)` 在呼叫端的交易裡新增 outbox 列；業務 rollback 時事件一起消失。第一批：`specification.confirmed`、`agent_task.completed`、`agent_task.failed`；P5-e2 加上發布事件 `release.requested`／`approved`／`rejected`／`deployed`／`failed` 與 `deployment.rolled_back`。payload 只放摘要 |
| 寫應用事件 | `apps/runtime/jb_one_runtime/app_events.py`（P6-a2 #68） | runtime 在應用交易裡寫 `record.created`／`updated`／`deleted`／`transitioned`／`closed`、`approval.submitted`／`approved`／`rejected`／`returned`／`completed`／`overdue`（廣播＋副本，同 `emit_event`）；payload 只有識別資訊、DSL 名稱、`title`、申請人與目前簽核人 id。逾期提醒是 runtime 的背景任務（`approvals/overdue.py`）。型別與名稱也登記在 `services/events.py` 的 `APP_EVENT_TYPES` |
| 投遞 | `apps/api/app/services/event_delivery.py`、`apps/worker/jb_one_worker/dispatcher.py` | 獨立程序（compose `event-dispatcher`），`FOR UPDATE SKIP LOCKED`＋`locked_until` 租約認領，at-least-once；2xx delivered、5xx／404／429／逾時退避重試、其他 4xx failed；連續失敗寫稽核 |
| 通道狀態 | `automation_delivery_state` | 連續失敗次數、是否已告警；放資料庫（不放 Redis），與 outbox 更新同一個交易、多副本以列鎖序列化 |
| n8n | compose `n8n`（`n8nio/n8n:1.123.112`）、`integrations/n8n/` | 內部網路、不開 port；資料在 `n8n` schema、以受限 Role 連線（`n8n-db-init` 建立）；`n8n-import` 啟動前匯入驗章範例流程並套入 secret |
| 編輯器代理 | `apps/api/app/api/v1/automation.py`、`app/services/n8n_proxy.py` | 一次性 ticket → session cookie；每個請求重查 `automation.manage`；不支援 WebSocket（n8n 改用 SSE） |

邊界（ADR-0011、ADR-0004、ADR-0019）：

- n8n **不保存業務狀態**，只收事件；簽核狀態、文件、任務都在平台資料庫。
- n8n 停機不影響業務：事件留在 outbox，恢復後自動補投；平台不會同步等 n8n。
- 事件 payload 不含正式資料與遮罩前原文；n8n 要細節時經平台 API（受權限控管）取得。
- n8n 的 webhook 只在內部網路；平台呼叫 n8n 一律帶簽章，n8n 端驗章失敗回 401。
- 一般使用者不接觸 n8n 介面；只有 `automation.manage` 經平台反向代理開啟編輯器。
- 流程定義由平台保管、為唯一真實來源：啟用時推送並覆寫 n8n 的 workflow，在 n8n 裡人工改的不會同步回平台（見下方「自動化流程」）。
- n8n 不碰憑證：平台節點只以內部簽章呼叫平台，SMTP、Teams、外部系統的憑證在平台解密並代發（見下方「通知與平台節點」）。
- 停用以平台為準：平台先停、n8n 盡力而為；啟用則 n8n 推送成功才算啟用。

事件格式、簽章、重試規則與匯入方式：`integrations/n8n/README.md`。

## 知識庫處理與檢索流程（已實作，P6-f，#70）

```mermaid
flowchart LR
    UP["IT／Department Admin<br/>上傳、換版"] -->|"POST /knowledge/documents<br/>knowledge.manage"| API["api：驗類型與大小、存 volume `knowledge`、<br/>寫 knowledge_documents（pending）＋稽核"]
    API -->|"Celery<br/>jb_one.process_knowledge_document"| WK["worker：抽文字 → 切段<br/>（KNOWLEDGE_CHUNK_TOKENS／OVERLAP）"]
    WK -->|"分批 embed(input_type=document)"| GW["AI Gateway<br/>遮罩 → Voyage → llm_calls"]
    GW --> WK
    WK -->|"同一個交易：刪舊段落、寫新段落、<br/>indexed_version = version"| PG[("PostgreSQL<br/>knowledge_chunks（pgvector＋HNSW）")]
    Q["使用者／Agent 代使用者"] -->|"POST /knowledge/search<br/>knowledge.read"| S["search_knowledge"]
    S -->|"embed(input_type=query)"| GW
    S -->|"cosine 排序，SQL 層過濾部門、狀態、<br/>cloud_allowed、indexed_version"| PG
```

**處理（非同步）**：

1. api 收檔、檢查類型與大小、存到 `KNOWLEDGE_ROOT`（volume `knowledge`），建立 `knowledge_documents`（`processing_status = pending`）並排入 worker；排程失敗只記日誌，文件停在 `pending`，可用 reprocess 重試。
2. worker 任務 `jb_one.process_knowledge_document`（`services/knowledge_processing.py`）認領文件（`processing`）、依目前設定重算 `cloud_allowed`。分級被設為不送雲端 → 刪除段落、`indexed_version = NULL`、標 `ready`（不可被 AI 使用），**不呼叫 embedding**。
3. 否則讀檔抽文字、切段（`services/knowledge_chunking.py`），每批最多 `AI_EMBEDDING_MAX_BATCH` 段呼叫 `gateway.embed()`；處理前會檢查資料庫 `vector(N)` 與 `AI_EMBEDDING_DIMENSIONS` 一致。
4. 全部向量到手後，**同一個交易**刪除這份文件所有段落、寫入新段落、設 `indexed_version = version`、標 `ready`。處理期間文件若被刪除、換版或改成不送雲端，結果丟棄。
5. 任何失敗標 `failed` 並寫給人看的原因（不含檔案內容），不留半套段落。

**版本切換**：上傳新版本時 `version` +1、狀態回 `pending`，但 `indexed_version` 仍指向舊版——新版處理完成（步驟 4）前檢索照舊版回答，完成後才換版，不會有「查不到」的空窗；新版失敗時舊版段落繼續可用。

**檢索（同步）**：`search_knowledge`（`services/knowledge_search.py`）先把查詢句經 `embed()` 轉向量（同樣遮罩、記 `llm_calls` 與 `user_id`），再在**一條 SQL** 裡以 cosine 距離排序並過濾：文件啟用中、`cloud_allowed`、分級未被封鎖、段落版本等於 `indexed_version`、部門為全公司或在使用者部門含下層（System Admin、IT Admin 不限）。命中的文件累加 `hit_count`、更新 `last_hit_at`。停用、刪除（軟刪除並清向量）與改分級在下一次查詢就生效。Agent 代使用者檢索走同一個函式與範圍（#64 接上）。

規則與風險見 `SECURITY.md`，端點見 `API_SPEC.md` 的知識庫，選型理由見 ADR-0018。

## Requirement Agent 的知識庫檢索與引用（已實作，P6-g1，#64）

```mermaid
flowchart LR
    CTX["context<br/>專案上下文、對話"] --> VIS["vision<br/>圖片附件辨識"] --> RET["retrieve<br/>knowledge_search"]
    RET -->|"AgentRuntime.search_knowledge"| RT["DbAgentRuntime（worker）"]
    RT -->|"任務發起者＋任務的 Project<br/>min_score＝KNOWLEDGE_AGENT_MIN_SCORE"| S["search_knowledge<br/>（api 的 service，同 POST /knowledge/search）"]
    S -->|"embed(input_type=query)"| GW["AI Gateway"]
    S -->|"SQL 層過濾部門、分級、狀態"| PG[("knowledge_chunks")]
    RET -->|"來源編號 K1…進 prompt"| GEN["generate<br/>submit_requirements／ask_clarification／answer_question"]
    GEN --> OUT["程式依檢索結果產生<br/>「## 引用來源」與 structured.citations"]
    RT -->|"每次檢索一筆執行日誌<br/>（文件 ID、段落 ID、分數；不含全文與查詢句）"| LOG[("agent_executions.log")]
```

- Agent 只定義工具介面（`apps/agent-engine/jb_one_agents/tools/knowledge.py`），檢索由 worker 的 `DbAgentRuntime` 以**任務發起者**的身分執行，Agent 拿不到 session 或資料表，也不能放大範圍（`AGENT_RULES.md`）。
- 向量檢索不論相關與否都會回 top-k，所以 SQL 層有 `min_score` 門檻（預設 0.3，cosine）；低於門檻不算命中、不累加 `hit_count`。檢索失敗（embedding 未設定、供應商 503）只記 warning，任務照常完成、沒有引用區塊。
- 模型只回報**引用了哪些編號**（`cited_sources`）；引用區塊與 `citations` 由程式產生，模型自己寫的區塊與不存在的編號一律丟棄。**純問答**（`answer_question`）沒有命中或答不出來時固定回「知識庫沒有相關文件」，不採用模型自己的內容。
- 檢索結果在 prompt 裡當作資料而不是指令；知識文件內若夾帶惡意指令的抵抗力尚未用真模型驗證（`PHASE_6_REPORT.md`）。embedding 費用記在 `llm_calls`，**不計入任務 Token 預算**，只受每月成本上限約束。

## 自動化流程：排程與執行回報（已實作，#62）

自動化流程（`automation_flows`）的定義存在平台、版本化；啟用時平台把目前版本推送到 n8n
（`app/services/n8n_api.py`，n8n REST API＋`N8N_API_KEY`）。n8n 只負責執行，流程清單、版本、狀態、
排程與執行紀錄以平台為準。

```mermaid
flowchart LR
    BIZ["業務交易"] -->|"emit_event（同一個交易）"| OB[("event_outbox")]
    OB -.->|"廣播（target_flow_id NULL）"| W1["n8n /webhook/jb-one-events"]
    OB -.->|"副本（target_flow_id＝流程）"| W2["n8n /webhook/jb-one-flows/{flow_id}"]
    SCH["event-dispatcher 排程迴圈<br/>每 30 秒 run_due_schedules"] -->|"schedule.tick（只有副本）"| OB
    W2 --> FLOW["流程執行"] -->|"POST /automation/runs/report<br/>HMAC 簽章"| RUNS[("automation_flow_runs")]
```

- **分送**：`emit_event` 先寫一筆廣播事件（`target_flow_id` NULL，照舊送 `jb-one-events`），在同一個交易查
  同 Project、同觸發型別、`active` 的流程，每條各寫一筆副本（payload 多 `flow_id`、`source_event_id`）。
  每條流程有自己的 webhook path：啟用時平台把定義裡唯一的觸發節點改寫成 `jb-one-flows/{flow_id}`，
  投遞程序把副本送到 `{N8N_INTERNAL_URL}/webhook/jb-one-flows/{flow_id}`。簽章、退避、at-least-once 與
  廣播事件相同。投遞程序認領時若副本的流程已不是 active，直接改 failed（「流程未啟用，未投遞」）。
- **排程**：放在 `event-dispatcher` 的迴圈（不跑 Celery beat），每 `AUTOMATION_SCHEDULE_INTERVAL_SECONDS`
  呼叫 `run_due_schedules`：撈 `status='active' AND next_run_at <= now` 的流程，每條一個交易
  `UPDATE … SET next_run_at=:new WHERE id=:id AND status='active' AND next_run_at=:old`（樂觀鎖，多個投遞
  程序同時跑也只有一個更新得到），更新到的才寫 `schedule.tick` 副本。`:new` 是「現在之後」的下一次，
  **錯過不補發**（停機一小時，恢復後每條只發一次）。cron 以 `AUTOMATION_SCHEDULE_TIMEZONE`（預設
  Asia/Taipei）解讀，資料庫存 UTC。
- **停用平台優先**：停用時平台先把狀態改 disabled、清 `next_run_at`、把這條流程未送出的副本改 failed，
  commit 後才盡力呼叫 n8n deactivate；n8n 失敗不影響平台停用（回 `meta.n8n_synced=false`）。平台不會再送
  事件給它，n8n 那邊的 workflow 就算還開著也收不到平台事件。啟用則相反：n8n 推送與 activate 都成功才改
  active，失敗 502 狀態不變。在 n8n 介面直接停用 workflow **不會**同步回平台。
- **執行回報**：n8n 流程結束（或失敗）時用 Code 節點簽章 POST `/api/v1/automation/runs/report`；平台依
  `(flow_id, n8n_execution_id)` upsert 執行紀錄，failed 寫稽核。重跑發一筆新的副本事件（新事件 ID）並建立
  queued 執行紀錄。

| 元件 | 位置 |
|---|---|
| 定義驗證、推送組裝、權限、停用 | `apps/api/app/services/automation_flows.py` |
| n8n REST API | `apps/api/app/services/n8n_api.py` |
| 排程 | `apps/api/app/services/automation_schedule.py`、`apps/worker/jb_one_worker/dispatcher.py` |
| API | `apps/api/app/api/v1/automation_flows.py` |
| 前端 | `apps/web/app/automation/`、`apps/web/components/automation/`（側欄「自動化中心」） |

## 通知與平台節點（已實作，P6-c，#63）

n8n 裡的「平台節點」（community node 套件 `n8n-nodes-jb-one`，`integrations/n8n/nodes/`）只負責**呼叫平台**；
收件人解析、版型、寄送、外部系統的憑證都在平台。SMTP 密碼、Teams Webhook URL、HTTP API key 不進 n8n
（不在 n8n credential、流程定義、執行紀錄裡）。

```mermaid
flowchart LR
    OB[("event_outbox 副本")] -->|"POST /webhook/jb-one-flows/{flow_id}<br/>X-JB-Signature"| T["平台事件觸發<br/>驗章＋去重"]
    T --> R["收件人解析"]
    R -->|"內部簽章<br/>POST /automation/recipients/resolve"| API1["平台：規則 → 使用者<br/>通知偏好 → 管道<br/>可見性 → payload 過濾"]
    R --> E["送 Email／送 Teams"]
    E -->|"內部簽章<br/>POST /notifications/render"| API2["平台：Jinja2 版型<br/>（Email HTML＋純文字／Adaptive Card）"]
    E -->|"內部簽章<br/>POST /notifications/send"| API3["平台：解出 SMTP／Teams 憑證<br/>偏好再檢查、測試環境改寄"]
    API3 -->|"SMTP（to_thread）"| MAIL["郵件伺服器"]
    API3 -->|"HTTPS"| TEAMS["Teams Incoming Webhook"]
    API3 --> DEL[("notification_deliveries")]
    X["呼叫外部連線"] -->|"內部簽章<br/>POST /integrations/connections/{id}/invoke"| API4["平台：解出憑證、代發 HTTP<br/>（SSRF 檢查、大小上限）"] --> EXT["外部系統"]
    E --> RR["回報執行結果"] -->|"X-JB-Signature<br/>POST /automation/runs/report"| RUNS[("automation_flow_runs")]
```

- **內部簽章**（`app/services/internal_auth.py`）：`X-JB-Internal-Signature = HMAC_SHA256(INTERNAL_SERVICE_SECRET,
  "{timestamp}.{METHOD}.{path}.{sha256(body)}")`，時間差 300 秒、Redis 防重放。綁住方法、路徑與整個 body
  （包含 body 裡的 `project_id`），所以一組簽章不能改打別的端點或換 Project。內部端點不看 `Authorization`。
  金鑰在流程啟用時由平台把節點參數裡的 `__JB_ONE_INTERNAL_SECRET__` 換成真值（資料庫只存佔位字串）。
- **收件人解析**（`app/services/recipients.py`）：申請人＝事件 `actor_user_id`；部門主管＝申請人部門的
  `departments.manager_user_id`（ADR-0017，空缺時沿上層找；都沒有才退回 Department Admin 並列在
  `fallbacks`）；指定角色＝`project:owner`／`project:member`
  或平台角色（專案成員中具該角色者，沒有就全平台）；指定使用者；目前簽核人回 501（Phase 3）。每位收件人的
  管道＝請求的管道 ∩ 通知偏好；payload 依「這個人看不看得到 Project」（同 ADR-0010 的可見性規則）過濾，
  看不到的人只拿到事件型別與 Project 名稱。渲染時再依收件人過濾一次。
- **寄送**（`app/services/notification_delivery.py`）：Email 每人一封（一次 send 共用一條 SMTP 連線），Teams
  一次 send 只 POST 一次（Incoming Webhook 是頻道）。偏好再檢查一次；`NOTIFICATIONS_REDIRECT_TO`／
  `NOTIFICATIONS_ALLOWLIST` 開啟時改寄測試信箱（內容頂部標示原收件人）或略過白名單外的人。每封寫
  `notification_deliveries`，失敗寫稽核 `notification.delivery_failed`。連線必須允許該 Project、必須 active。
- **投遞告警**：`event_delivery.OutboxDispatcher` 寫完 `automation.delivery_failed` 稽核並 commit 後，交給
  `AutomationAlerter`（`app/services/automation_alerts.py`），用 `AUTOMATION_ALERT_CONNECTION_ID` 的連線寄給
  所有具 `automation.manage` 的使用者（系統告警，不看偏好、不受連線的 Project 清單限制）。
- **安裝**：compose 一次性服務 `n8n-nodes-build`（n8n image）build 套件後放進 n8n-data volume 的
  `nodes/node_modules/n8n-nodes-jb-one`（社群節點目錄）；用 `N8N_CUSTOM_EXTENSIONS` 的話節點型別會變成
  `CUSTOM.*`，對不上平台白名單 `n8n-nodes-jb-one.*`。

| 元件 | 位置 |
|---|---|
| 節點套件 | `integrations/n8n/nodes/`（安裝腳本 `integrations/n8n/build-nodes.sh`） |
| 內部簽章 | `apps/api/app/services/internal_auth.py` |
| 收件人、偏好、版型、寄送、告警 | `apps/api/app/services/{recipients,notification_preferences,notification_render,notification_delivery,automation_alerts}.py`、`apps/api/app/templates/notifications/` |
| 外部連線代呼叫 | `apps/api/app/services/integration_invoke.py` |
| 匯出應用報表（排程寄送，P6-e #66） | `apps/api/app/services/report_exports.py`（見〈應用報表與排程寄送〉） |
| API | `apps/api/app/api/v1/notification_delivery.py`、`apps/api/app/api/v1/integrations.py`（invoke） |
| 前端 | `apps/web/components/settings/notification-preferences.tsx`（設定頁；側欄使用者區有入口） |
| 示範流程 | `integrations/n8n/workflows/jb-one-spec-confirmed-notify.json`（seed 寫成草稿）、`jb-one-scheduled-report.json`（排程寄送報表，手動建立） |

## 部署原則

On-Premise 放平台、資料庫、Redis、Gitea、Sandbox、應用執行環境、n8n 與日誌；雲端只提供模型 API。雲端服務不得直接連內部資料庫（規格書 4.1）。

正式環境 compose：`docker-compose.yml` ＋ `docker-compose.prod.yml`（api、runtime、worker、sandbox-worker 用同一個固定版本 image；gitea、registry、Sandbox base image 也是固定版本）。P5-e1（#139）起 prod 組合多一個 `nginx` 服務（`infrastructure/nginx/`）：TLS 終結、`/` → web、`/api/` → api、`/runtime/` → runtime，**只有它對主機發布 80／443**；擋下內部端點（`/runtime/internal/*`、`/metrics`、`/health`、Alertmanager webhook、n8n 用的 resolve／render／send／invoke 等，清單見 `infrastructure/nginx/README.md`）、遮蔽 access log 的 `ticket`、對 `/runtime/` 與登入類端點限流、`X-Forwarded-For` 覆寫成 `$remote_addr`；nginx 在 `edge` 網路有固定位址 `NGINX_EDGE_IP`，api 與 runtime 的 `FORWARDED_ALLOW_IPS` 只信任它。`scripts/check-compose.sh` 與 `scripts/security-recheck.sh --nginx-conf infrastructure/nginx` 會驗證。
