# jb-one：AI Enterprise Builder

企業內用自然語言提出需求、由 AI Agent 團隊完成開發與部署的平台。產品定位見 `PRODUCT.md`，術語見 `GLOSSARY.md`，架構決策見 `docs/adr/`（與規格書衝突時以 ADR 為準）。

目前進度：Phase 0～5 與 Phase 7 已完成（**Phase 5 完成，P5-b2〔QA Agent 呼叫模型、Playwright E2E、QA 失敗自動修正迴圈，#140〕hold**，見下方「Phase 5」與 [PHASE_5_REPORT.md](PHASE_5_REPORT.md)），**Phase 6 企業自動化整合**不依賴 Phase 3 的部分也已完成（見下方「Phase 6」）。**Phase 7 自主維運及正式上線**的程式與文件已完成（P7-h #60：發布觀察期與自動回復、應用健康檢查、異常的 Teams／Email 通知路由、Gitea 每日備份、災難復原手冊、試行清單、go／no-go 判斷表、上線 runbook），故障演練、災難復原演練與兩週試行的實際數字待 owner 在真環境執行，見 [PHASE_7_REPORT.md](PHASE_7_REPORT.md)。

最新一段是 **Phase 3 Metadata 生成引擎與 MVP**（程式與文件已完成，MVP 的真環境驗收劇本待 owner 實跑；完成項目、測試結果與尚未驗證的部分見 [PHASE_3_REPORT.md](PHASE_3_REPORT.md)）。員工在 Project 的 AI 工作區用一句話描述需求，Requirement Agent 產出需求文件，**Project Owner 確認文件後**，Architect、Database、UI、Workflow 四個 Agent 各產一段 Application DSL，平台組裝、驗證並**自動部署到測試環境**；Metadata Runtime 直接讀 DSL 執行，提供動態表單、列表、CRUD、依部門的資料列範圍、簽核流程（含「我的待簽」）與應用 Dashboard，不產生程式碼（ADR-0001、0011、0012）。MVP「IT 工作需求管理系統」的完整驗收步驟在 [docs/MVP_ACCEPTANCE.md](docs/MVP_ACCEPTANCE.md)。

**Phase 6 已完成的部分**：事件 outbox 與內建 n8n 執行器、自動化流程（版本、啟用同步 n8n、事件分送、平台排程、執行紀錄與重跑）與自動化中心、外部連線管理（憑證加密）、Email／Teams 通知與通知偏好、n8n 平台節點套件、知識庫與文件檢索（pgvector、Voyage embedding）、Requirement Agent 引用知識庫；n8n 只當受控執行器（ADR-0019）；Metadata Runtime 的資料異動與簽核事件在同一個應用交易裡寫進平台 outbox、收件人規則「目前簽核人」、簽核逾期提醒（P6-a2 #68，[ADR-0021](docs/adr/0021-runtime-writes-platform-event-outbox.md)）；應用對外 API 金鑰（權限碼、每把金鑰的速率限制、呼叫紀錄、由 DSL 產生的 OpenAPI 與應用明細的「API」分頁，P6-d2 #67）；DSL 報表（統計與明細報表、表格／長條／折線／圓餅／數字卡、日期與部門篩選、Excel／PDF 匯出、Dashboard 的報表 widget），以及以收件人本人權限匯出的排程寄送報表（P6-e #66）。Workflow Agent 產生自動化流程草稿與 A04 產生報表（任務樹的 `automation` 階段，Project Owner 在工作區右欄「確認啟用」，P6-g2 #72，[ADR-0022](docs/adr/0022-workflow-agent-compiles-flow-specs-into-drafts.md)）。完成狀況、測試數、尚未驗證與待 owner 決定的項目見 [PHASE_6_REPORT.md](PHASE_6_REPORT.md)。

建立在 Phase 0 工程底座、Phase 1 身分／權限／專案、Phase 2 AI 工作區與需求分析之上；**Phase 4 程式碼服務**與 Phase 7 的監控與維運底座也已併入（見下）：DSL 做不到的需求由 Architect 拆成**服務合約**（Project Owner 確認後才進入程式碼階段），Agent 在內部 Gitea 的應用 repo 開 feature branch 與 PR 寫程式、在 Docker Sandbox 建置與品質檢查（失敗自動修正）、合併後建正式 image 並部署到測試環境（鎖定 image digest 的新版本、健康檢查失敗自動退回、可手動回復），進度經 SSE 即時顯示；IT Admin 有 AI Agent 中心、應用程式中心的程式碼服務、版本與憑證設定。正式環境發布、QA 與資安閘門在 Phase 5 完成（見下方「Phase 5」）。Phase 4 的完成狀況與尚未驗證項目見 [PHASE_4_REPORT.md](PHASE_4_REPORT.md)（前期見 [PHASE_2_REPORT.md](PHASE_2_REPORT.md)、[PHASE_0_REPORT.md](PHASE_0_REPORT.md)）。

文件：[架構](docs/ARCHITECTURE.md)｜[Application DSL](docs/APPLICATION_DSL.md)｜[ERD](docs/ERD.md)｜[API](docs/API_SPEC.md)｜[程式碼服務](docs/CODE_SERVICES.md)｜[發布流程](docs/RELEASE_PROCESS.md)｜[資安](docs/SECURITY.md)｜[開發指南](docs/DEVELOPMENT.md)｜[維運手冊](docs/OPERATIONS.md)｜[Agent 規則](docs/AGENT_RULES.md)｜[Agent 目錄](docs/AGENTS_CATALOG.md)｜[MVP 驗收劇本](docs/MVP_ACCEPTANCE.md)｜[PRD](docs/PRD.md)｜[SRS](docs/SRS.md)

## 目錄

```
apps/
  api/            FastAPI 後端
  web/            Next.js 前端
  agent-engine/   Agent 引擎：Orchestrator（A01）、Requirement（A02，含知識庫檢索工具）、Architect（A03）、UI（A04）、Database（A05）、Backend／Frontend（A06、A07，只用於程式碼服務）、Workflow（A08）、Maintenance（A12）；A03／A05／A04／A08 在 Metadata 階段各產一段 DSL，A08 另在 `automation` 階段產生自動化流程草稿，`agents/generation/` 組裝與驗證
  worker/         Celery worker：AI 任務、知識文件處理、程式碼階段、建置（sandbox-worker）、合併與部署、備份與維運（ops-worker）；事件投遞程序 event-dispatcher（與 api 同一個 image）
  generator/      code/：程式碼服務模板（api＝FastAPI、page＝Next.js）、manifest、簽章協定
  runtime/        jb_one_runtime（Metadata Runtime：manifest、部署、表單／列表／CRUD、簽核引擎、Dashboard）、sandbox/（Docker Sandbox runner）
packages/         shared-types（前後端共用型別）、application-dsl（Application DSL 的 Schema、驗證與範例，見 docs/APPLICATION_DSL.md）；
                  ui-components、api-client、config 目前只有 README
database/         Alembic migration、seed、PostgreSQL 初始化 SQL
integrations/     llm（AI Gateway）、git（Gitea client 與記憶體假實作）、n8n（驗章範例流程、示範流程、匯入與安裝腳本）；Entra ID、Storage（之後的 Phase）
  n8n/nodes/      平台節點套件 n8n-nodes-jb-one（TypeScript，獨立 npm 套件，不在 pnpm workspace）
infrastructure/   docker（Sandbox base image）、monitoring、nginx、ci-cd、deployment 說明
scripts/          CI 與維運腳本、ai-smoke.py（手動驗證 AI 流程：需求文件、生成並部署）、check-docs-alignment.py（文件與程式碼對照抽查）、code-service-smoke.py（手動驗證程式碼服務完整流程：Gitea、Docker、registry、container）、phase5-smoke.py（手動驗證 Phase 5 的資安掃描閘門、QA、發布與回復）、phase6-smoke.py（手動驗證 Phase 6 的 n8n 通知、知識庫引用），四個 smoke 腳本 CI 都不跑；integrations-rekey.py（外部連線換金鑰）
tests/            跨服務測試（e2e）
docs/             ADR（0001～0020）、agent 設定與開發文件
apps/api/app/templates/   通知版型（Jinja2：Email HTML／純文字、Teams Adaptive Card）
```

## 需要的工具

- Docker Desktop（或 Docker Engine）與 Docker Compose v2
- GNU Make
- [uv](https://docs.astral.sh/uv/)（只有在主機上直接跑後端、測試、lint 時需要）
- Node.js 24（見 `.nvmrc`）與 [pnpm](https://pnpm.io/) 10（只有在主機上直接跑前端、測試、lint 時需要；版本由根 `package.json` 的 `packageManager` 指定）

## 啟動

```bash
cp .env.example .env      # 修改 change-me 密碼（DATABASE_URL、REDIS_URL 裡的也要一起改）
make up                   # docker compose up -d --build：postgres、redis、api、runtime、worker、sandbox-worker、ops-worker、event-dispatcher、n8n（含一次性服務）、web、gitea、registry
make migrate              # 建立資料表（應用啟動不會自動 migrate）
make seed                 # 建立 organization、預設部門、7 個角色、權限碼、12 個 Agent（可重複執行）
curl -s http://127.0.0.1:8000/health/ready
```

`/health/ready` 回 200 且 `data.checks` 的 database、redis 都是 `ok` 就代表啟動完成。API 文件在 <http://127.0.0.1:8000/docs>（`APP_ENV=production` 時關閉）。

其他指令：`make help`。停止服務用 `make down`（資料 volume 會保留）。

登入帳號：`make seed` 會依 `.env` 的 `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD` 建立初始 System Admin（見 `database/README.md`），再到 <http://127.0.0.1:3000/login> 登入。

### 服務與 port

| 服務 | 開發時主機位址 | 說明 |
|---|---|---|
| api | `127.0.0.1:8000` | FastAPI，`apps/api/app` 改了會自動重新載入 |
| worker | 無 | Celery worker，執行 AI 任務；與 api 同一個 image，沒有對外 port，改了 `apps/worker`、`apps/agent-engine` 會自動重啟 |
| runtime | `127.0.0.1:8001` | Metadata Runtime（manifest、部署、重設測試資料） |
| sandbox-worker | 無 | 唯一掛 Docker socket 的容器：程式碼服務的建置與品質檢查、正式 image 推送、測試環境服務 container 的啟動與清理 |
| web | `127.0.0.1:3000` | Next.js（production build，改程式碼要重新 `make up`） |
| gitea | `127.0.0.1:3001` | 內部 Gitea（應用 repo）；首次設定見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#gitea-首次設定應用-repop4-a-47) |
| registry | `127.0.0.1:5001` | 內部 image registry（Sandbox base image、正式服務 image） |
| ops-worker | 無 | 備份與維運：平台資料庫每日備份、**正式部署前的應用 schema 備份**（`pg_dump`）、Trivy 弱點資料庫更新（寫進 volume `jb-one-trivy-db`）、告警與報告；沒有對外 port |
| nginx | 主機 `80`／`443`（**只在 prod 組合**） | 反向代理與 TLS 終結（P5-e1 #139）：prod 組合中只有它對主機發布 port，`/` → web、`/api/` → api、`/runtime/` → runtime，擋下 `/runtime/internal/*`、`/metrics`、告警 webhook 等內部端點；開發 override 沒有 nginx，設定與部署見 [infrastructure/nginx/README.md](infrastructure/nginx/README.md)、[docs/OPERATIONS.md](docs/OPERATIONS.md#nginx-反向代理正式環境) |
| event-dispatcher | 無 | 事件投遞程序（與 api 同一個 image）：把 outbox 事件簽章後送到 n8n，也負責平台排程；沒有對外 port |
| n8n | `127.0.0.1:5678` | 自動化流程執行器（`n8nio/n8n:1.123.112`），只在開發 override 綁本機；編輯器請經 api 的 `/api/v1/automation/n8n/` 開（IT Admin） |
| n8n-db-init、n8n-nodes-build、n8n-import | 無 | 一次性服務（跑完即結束）：建 n8n 的受限 DB Role、build 並安裝平台節點（需連 npm registry）、匯入驗章範例流程；順序 `n8n-db-init` → `n8n-nodes-build` → `n8n-import` → `n8n` |
| postgres | `127.0.0.1:5432` | PostgreSQL 18＋pgvector（`pgvector/pgvector` 映像），只在開發 override 綁本機 |
| redis | `127.0.0.1:6379` | Redis 8（有密碼），只在開發 override 綁本機 |

`.env` 要先設 `N8N_ENCRYPTION_KEY`、`N8N_WEBHOOK_SECRET`、`N8N_DB_PASSWORD`（`.env.example` 有說明，缺值 compose 拒絕啟動）。

正式環境用 `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d`：PostgreSQL、Redis 不開 port，只有 nginx 對主機發布 80／443（要先備好 TLS 憑證與 `NGINX_*` 設定），api（worker 用同一個 image）、web 必須指定固定版本的 image tag（`API_IMAGE_TAG`、`WEB_IMAGE_TAG`；api image 建置時帶 `ENGINE_VERSION`，web image 建置時要帶 `NEXT_PUBLIC_API_URL`）。

## Phase 2 啟動與驗證（AI 工作區）

AI 功能需要 **Anthropic API key** 與 **worker**：

1. 在 `.env` 設定 `ANTHROPIC_API_KEY=<你的 key>`（只有 api 與 worker 的 AI Gateway 會讀；不要提交 `.env`）。可選：`AI_MONTHLY_BUDGET_TWD`（每月成本上限，預設 3000）、`AI_MAX_CONCURRENT_TASKS`（同時執行任務數，預設 10）。
2. `make up`（會一併啟動 `worker`；改了 `.env` 要重新執行讓 api、worker 讀到），再 `make migrate`、`make seed`。`make ps` 確認 `worker` 是 healthy；worker 沒起來時任務會一直停在「排隊中」。
3. 用初始 System Admin 登入 <http://127.0.0.1:3000/login>，到「AI Agent 中心 › 模型管理」按「測試連線」，應該看到回應摘要、Token 與成本（這一步會呼叫一次 Anthropic，金額很小）。
4. 建立 Project，進「開啟 AI 開發工作區」，輸入「幫我建一套設備管理系統」。右欄應該依序出現階段、Token 用量，完成後列出 `PRD.md`、`SRS.md`、`USER_STORIES.md`、`ACCEPTANCE_CRITERIA.md`、`BUSINESS_RULES.md`，點開可預覽；AI 若回問會以編號列出問題，回覆後接續。#86 起需求分析完成後任務會停在「確認文件閘門」，要確認文件並按「開始生成應用」才會繼續（見下一節）。
5. 不用開瀏覽器也能走一次同樣的流程並印出文件路徑與成本：

```bash
cd apps/api
uv run --frozen python ../../scripts/ai-smoke.py --dry-run     # 假 Provider，不連網路、不花錢，驗證腳本與輸出格式
set -a; source ../../.env; set +a                                # 真實模式：呼叫 Anthropic，會花錢
uv run --frozen python ../../scripts/ai-smoke.py
```

`ai-smoke.py` 不會被 CI 執行；選項與結束碼見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#ai-smoke用真模型手動驗證)。Phase 2 還有哪些沒在真環境驗證過（真模型品質、docker 實跑、瀏覽器畫面、真 Entra）見 [PHASE_2_REPORT.md](PHASE_2_REPORT.md)。

## Metadata 應用生成與測試環境（Phase 3）

流程：需求文件（Requirement Agent）→ **確認文件閘門**（Project Owner 或任務發起人逐份確認，再按「開始生成應用」，即 `POST /api/v1/ai/tasks/{id}/continue`）→ 四個 Agent 各產一段 DSL（A03 應用架構、A05 資料模型、A04 UI、A08 簽核流程，每段完成就在右欄出現一張產出卡）→ 組裝、驗證 DSL 並建立應用版本 → runtime 乾跑確認沒有破壞性變更 → 自動部署到測試環境（為應用建立獨立的資料庫 schema 與角色）→ 對話出現測試環境連結 `/apps/<應用代碼>` → 需求有通知、提醒、排程或串接時，A08 再依部署後的 DSL 產生自動化流程草稿（`automation` 階段，右欄「自動化流程草稿」逐條確認啟用）。DSL 全涵蓋需求時程式碼服務階段直接略過。語法見 [docs/APPLICATION_DSL.md](docs/APPLICATION_DSL.md)，端點見 [docs/API_SPEC.md](docs/API_SPEC.md)「Metadata Runtime API」。

在測試環境（`/apps/<應用代碼>`，頂端有「資料可能被重設」條）可以：依應用角色看到的選單與頁面、新增與編輯表單、列表（篩選、排序、搜尋、分頁）、軟刪除與異動紀錄、依資料列範圍（本人、本部門、部門含下層、全部）隔離資料、簽核流程（送出、核准、退回、補件重送）、「我的待簽」（`/applications/inbox`）與應用 Dashboard。應用角色由管理者或 Project Owner 在應用程式中心的「應用角色指派」設定；部門主管在 `/settings/departments` 設定（簽核的「申請人部門主管」從這裡解析）。

第一次啟動 runtime 要先設好 `RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD`、跑 `make migrate`（見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#啟動-metadata-runtime82)）。**不想花模型費用**時，用 `make import-example-dsl PROJECT_ID=<project uuid>` 把範例 DSL 匯入成應用版本，再到應用程式中心「版本」分頁部署。

驗收與驗證：

```bash
# MVP 驗收劇本（owner 手動、用真模型）：docs/MVP_ACCEPTANCE.md
cd apps/api
uv run --frozen python ../../scripts/ai-smoke.py --dry-run --scenario generate-deploy --mvp   # 假 Provider，驗證四個 DSL Agent 與組裝，不連網路、不花錢
set -a; source ../../.env; set +a                                                              # 真實模式：api、worker、runtime 已啟動，會呼叫 Anthropic、花錢
uv run --frozen python ../../scripts/ai-smoke.py --scenario generate-deploy --mvp
python3 ../../scripts/check-docs-alignment.py                                                  # 文件與程式碼對照抽查：端點、資料表、權限碼、錯誤碼、環境變數、Agent 清單
```

`ai-smoke.py` 兩個情境（`requirement`、`generate-deploy`）、`--mvp` 與結束碼見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#ai-smoke用真模型手動驗證)；Phase 3 還沒在真環境驗證的部分（真模型生成品質、docker 全開的流程、瀏覽器畫面、owner 照 MVP 劇本實跑）見 [PHASE_3_REPORT.md](PHASE_3_REPORT.md)。

## 程式碼服務（Phase 4）

流程：服務合約確認 → Agent 在 feature branch 寫程式、開 PR → Docker Sandbox 建置與品質檢查（失敗自動修正）→ 合併 → 正式 image 推 registry → 新版本（鎖 image digest）→ 部署到測試環境（缺應用憑證時等 IT Admin 填寫）→ 失敗自動退回、可手動回復；流程圖與每一段的事件、稽核與失敗代碼見 [docs/CODE_SERVICES.md](docs/CODE_SERVICES.md)。在「應用程式中心」（`/projects/{id}/application`）有「程式碼服務」（服務、建置、檢查結果、日誌、diff、對 PR 留意見）、「版本」（兩版比較、回復）與「憑證設定」三個分頁。

第一次啟動要先建好 Sandbox 的 base image 與 Gitea 管理 token：

```bash
make sandbox-images       # 在主機 Docker 建 Sandbox 的 python／node base image（需要連網，約 3～5 分鐘）
make gitea-admin-token    # 首次啟動 Gitea 後建立管理員並印出管理 token，填進 .env 的 GITEA_ADMIN_TOKEN
# Linux 主機另在 .env 設 DOCKER_SOCKET_GID=$(stat -c %g /var/run/docker.sock)
```

真實環境的完整流程驗證（手動，CI 不跑；真 Gitea、真 Docker、真模型各用環境旗標啟用，沒設就略過那一段）：

```bash
cd apps/api
JB_ONE_CODE_SERVICE_SMOKE=1 JB_ONE_SMOKE_GITEA=1 JB_ONE_SMOKE_DOCKER=1 \
  GITEA_URL=http://127.0.0.1:3001 GITEA_ADMIN_TOKEN=<管理 token> \
  uv run --frozen python ../../scripts/code-service-smoke.py --kind api     # 模型是腳本化的，不花錢
JB_ONE_CODE_SERVICE_SMOKE=1 uv run --frozen python ../../scripts/code-service-smoke.py   # 離線：假 Gitea、假 Sandbox
```

選項、旗標與限制見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#code-service-smoke程式碼服務完整流程的真實環境驗證p4-c-51p4-h-58)；隔離與憑證範圍見 [docs/SECURITY.md](docs/SECURITY.md)；Phase 4 沒驗證到的部分見 [PHASE_4_REPORT.md](PHASE_4_REPORT.md)。

## Phase 5：QA、資安掃描與正式環境發布

Phase 5 把 Application 從「測試環境可試用」補到「正式環境運作」，正式發布仍由人核准（ADR-0008）：

- **資安掃描閘門**（P5-c #74）：程式碼服務的建置檢查加入 Semgrep、Trivy（掃 image，離線弱點資料庫由 ops-worker 每日更新）、gitleaks；達到門檻（預設 `high`）且沒有例外就擋下，例外有理由與到期日（最長 90 天）。設定在「設定 › 資安掃描」（`security.manage`）。**第一次啟用前要重建 Sandbox base image**，見 [docs/OPERATIONS.md](docs/OPERATIONS.md#弱點資料庫trivy-db)。
- **正式環境**（P5-e1 #139，[ADR-0020](docs/adr/0020-production-schema-changes-backup-and-rollback.md)）：每個應用有正式 schema `app_<代碼>`（擁有者與請求角色分開）、只做加法、每次正式部署前備份、部署當下健康檢查失敗自動回復上一版；`/apps/<代碼>` 是正式環境、`/apps/<代碼>/test` 是測試環境。
- **發布與回復**（P5-e2 #77）：發布申請 → 依變更類型由 Project owner、或 Project owner＋IT Admin 核准 → 正式部署；Project owner 與 IT Admin 可手動回復到曾發布過的版本；頁首有站內通知鈴鐺。流程與規則見 [docs/RELEASE_PROCESS.md](docs/RELEASE_PROCESS.md)，維運步驟見 [docs/OPERATIONS.md](docs/OPERATIONS.md#應用的發布與回復)。
- **QA**（P5-b1 #75）：測試環境部署後，平台依 Application DSL 自動產生 API、權限、流程測試（不呼叫模型），在每次重建的 QA schema `app_<代碼>_qa` 以合成身分執行；結果擋發布申請（`RELEASE_REQUIRE_QA_PASSED`，預設 true）。QA 中心在 `/qa`。
- **應用程式中心**（P5-f #78）：測試與正式兩張環境卡、每個版本的掃描／QA／發布標記、跨應用的部署管理中心（`/applications/deployments`）、Dashboard 的測試通過率、部署與回復次數。

資安掃描、QA、發布與回復的完整流程沒有在真環境一起跑過；`scripts/phase5-smoke.py` 提供三個手動情境（**CI 不跑**，只讀環境變數、不讀 `.env` 檔）。沒設旗標什麼都不做；每個真實環境各用一個旗標啟用，沒啟用的環境用模擬：

```bash
cd apps/api
# 離線：驗證腳本本身與判定邏輯（假 Sandbox、記憶體內的假平台，不需要任何服務）
uv run --frozen python ../../scripts/phase5-smoke.py --dry-run
# (a) scan-gate：真 Docker＋離線 Trivy DB。需要 make sandbox-images 建好的掃描 image，
#     以及 ops-worker 已下載弱點資料庫（make up && make security-db-refresh）
JB_ONE_PHASE5_SMOKE=1 JB_ONE_PHASE5_DOCKER=1 \
  uv run --frozen python ../../scripts/phase5-smoke.py --scenario scan-gate
# (b) qa、release：真平台（make up 之後）。Project 要先匯入範例 DSL：qa 至少 1 個版本、
#     release 至少 3 個版本（make import-example-dsl PROJECT_ID=<uuid> 跑三次）；
#     登入帳號要是這個 Project 的 owner。WORKER_EXEC 讓「人為健康檢查失敗」那一步在 worker 容器內執行
set -a; source ../../.env; set +a
JB_ONE_PHASE5_SMOKE=1 JB_ONE_PHASE5_PLATFORM=1 JB_ONE_PHASE5_WORKER_EXEC=1 \
  uv run --frozen python ../../scripts/phase5-smoke.py --scenario qa,release --project-id <Project ID>
```

三個情境：`scan-gate`（含已知 High 弱點的 image 被擋 → 新增例外放行 → 例外到期再擋 → 弱點資料庫過期擋下）、`qa`（MVP 範例 DSL 跑一次 QA，回報各類型案例數與結果）、`release`（發布 A、B → 版本 C 健康檢查失敗自動回復 → 手動回復到 A；每一步核對部署、發布申請、稽核與通知）。結束碼 0 通過、1 有段落失敗、2 環境不完整。旗標、選項與限制見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#phase5-smokephase-5-的三段手動情境)；Phase 5 沒驗證到的部分、待 owner 決定的事項與 P5-b2 的接手點見 [PHASE_5_REPORT.md](PHASE_5_REPORT.md)。

## Phase 6 手動驗證（n8n 通知、知識庫）

Phase 6 的自動化與知識庫都沒有在真環境跑過；`scripts/phase6-smoke.py` 提供兩段手動情境（**CI 不跑**，只讀環境變數、不讀 `.env` 檔）：

```bash
cd apps/api
set -a; source ../../.env; set +a
# (a) 文件確認 → outbox 事件 → n8n 執行 → Project Owner 通知（需真 n8n；要寄真信需真 SMTP，或伺服器設 NOTIFICATIONS_REDIRECT_TO 改寄測試信箱）
uv run --frozen python ../../scripts/phase6-smoke.py notify --project-id <有草稿文件的 Project ID> --smtp-connection-id <smtp 連線 ID>
# (b) 上傳知識文件 → 檢索 → 需求分析引用知識庫（需 api 與 worker 都有真的 VOYAGE_API_KEY、ANTHROPIC_API_KEY，會花錢）
uv run --frozen python ../../scripts/phase6-smoke.py knowledge
```

前置條件（`N8N_API_KEY`、smtp 連線與允許的 Project、`Project` 要有草稿文件）、選項與結束碼見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#phase6-smokephase-6-的兩段手動情境)；n8n 的完整 owner 驗證步驟見 [integrations/n8n/README.md](integrations/n8n/README.md)。通過只代表機制運作，信有沒有收到、引用是否貼切要人工確認。尚未驗證的項目與待 owner 決定的事項見 [PHASE_6_REPORT.md](PHASE_6_REPORT.md)。

## 登入流程

- 員工在 `/login` 輸入員工編號或 Email 與密碼，前端呼叫 `POST /api/v1/auth/login`。成功後 access token 只放在瀏覽器記憶體（重新整理頁面就消失），refresh token 由後端設成 httpOnly cookie（Path `/api/v1/auth`，JavaScript 讀不到）。
- 前端 API client 自動帶 `Authorization: Bearer`；收到 401 時呼叫 `/auth/refresh`（`credentials: include`）換新 token 並重試一次，同時只會送一個 refresh。refresh 失敗就清掉登入狀態並導向 `/login`。
- 重新整理頁面後，前端會先 `/auth/refresh` 取回 access token，再載入 `/auth/me`（側欄底部的姓名、部門、角色）。
- 因為 refresh cookie 的 Path 限定在 `/api/v1/auth`，Next.js 的 `middleware.ts`（Next 16 已改稱 proxy，見 PHASE_2_REPORT.md 已知問題）看不到它；前端另外在登入／refresh 成功時設一個非 httpOnly 的標記 cookie `aeb_session=1`，middleware 用它判斷「有沒有登入過」：沒有標記就把非 `/login*` 的頁面導到 `/login?next=<原路徑>`。標記只是導向用的提示，不是憑證，資料權限一律由後端驗證 access token。
- 「使用 Microsoft 公司帳號登入」連到 `${NEXT_PUBLIC_API_URL}/api/v1/auth/sso/login`（後端 SSO 由 #10 實作）；SSO 完成後導到 `/login/callback`，由它呼叫 `/auth/refresh` 取得 access token。SSO 失敗時後端導回 `/login?error=<代碼>`，登入頁會顯示對應訊息。
- 後端與 compose 的登入相關環境變數（`JWT_SECRET`、`CORS_ORIGINS`、`FRONTEND_URL`、rate limit 等）見 `.env.example`；正式環境缺 `JWT_SECRET`、`CORS_ORIGINS`、`FRONTEND_URL` 時 `docker compose config` 會直接失敗。本機開發沒設 `JWT_SECRET` 會用固定的開發金鑰，且 `AUTH_COOKIE_SECURE` 預設 `false`（本機是 http://）。

## 測試與檢查

```bash
make install   # uv sync --frozen
make lint      # ruff check、ruff format --check、mypy
make test      # pytest（含 apps/agent-engine、apps/worker 的測試）
```

需要 PostgreSQL／Redis 的整合測試會讀 `DATABASE_URL`、`REDIS_URL`；沒設定或連不上就 skip。先 `make up`，再：

```bash
set -a; source .env; set +a
make test
make migrate-local seed-verify   # 在主機跑 migration，並驗證 seed 冪等（需要 psql）
```

### 前端（apps/web）

```bash
pnpm install --frozen-lockfile                 # 安裝整個 workspace（依 pnpm-lock.yaml）
pnpm --filter @jb-one/web dev                  # 開發伺服器 http://localhost:3000（要 hot reload 用這個）
pnpm lint && pnpm typecheck && pnpm test && pnpm build
```

前端用 `NEXT_PUBLIC_API_URL`（預設 `http://127.0.0.1:8000`）呼叫後端；它在 build 時寫進前端，改了要重新 build。主要頁面：`/login`、`/dashboard`、`/projects`（含 `/projects/[id]/workspace` AI 工作區）、`/applications`（應用程式中心，含 `/applications/releases` 發布核准、`/applications/deployments` 部署管理中心、`/applications/inbox` 我的待簽）、`/qa`（QA 中心）、`/apps/[code]`（應用正式環境）與 `/apps/[code]/test`（測試環境）、`/agents`（AI Agent 中心：Agent 管理、任務管理、模型管理）、`/automation`（自動化中心：工作流程、排程管理、API 整合）、`/settings`（使用者、部門、角色、稽核、資安掃描、知識庫、通知偏好）。細節見 `apps/web/README.md`。

CI（`.github/workflows/ci.yml`）在每個 PR 與 push 到 main 時執行 frontend、backend、templates、infrastructure、e2e 與 restore-drill 六個 job，整合測試一定會真的連 PostgreSQL 與 Redis（`REQUIRE_SERVICES=1`）。截至 2026-12-26 CI 已在 GitHub 上實際執行（main 最近一次 push 的六個 job 全數通過，歷史見 DEVELOPMENT.md「CI」）；沒有 docker 時可用臨時 PostgreSQL 與 fakeredis 在本機跑整合測試，做法見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)（**資料庫要裝 pgvector**：migration `0021` 起會建立 `vector` 擴充；compose 的 postgres 已是 pgvector 映像）。平台節點套件 `integrations/n8n/nodes` 沒有 CI job，要在本機跑 `npm ci && npm run lint && npm run build && npm test`。

## 分支與合併

依 ADR-0007：只有 `main` 與短命的 issue 分支，每張 issue 一個 PR，CI 綠燈後 squash 合併。不直接 push 到 `main`。

## 常見問題

**`make up` 出現「請在 .env 設定 POSTGRES_PASSWORD」**
還沒有 `.env`，先 `cp .env.example .env`。

**api 一直是 unhealthy／`/health/ready` 回 503**
看 `error.details` 是哪一項失敗，再 `make ps`、`docker compose logs api postgres redis`。如果改過 `.env` 的密碼，舊的 PostgreSQL volume 仍是舊密碼：確定資料不需要後，執行 `docker compose down -v` 重建（會刪除資料）。

**api 啟動就退出，日誌寫「缺少必要環境變數」**
後端啟動時會驗證設定，訊息會列出缺少或格式錯誤的變數名稱（例如 `DATABASE_URL` 必須以 `postgresql+asyncpg://` 開頭）。

**資料表不存在**
應用啟動不會自動 migrate，需要執行 `make migrate`。

**AI 任務一直「排隊中」**
`worker` 沒有啟動或不 healthy（`make ps`、`docker compose logs worker`）。

**模型管理頁顯示「未設定」**
`.env` 沒有 `ANTHROPIC_API_KEY`，或設定後沒有重新 `make up`（api 與 worker 都要重啟）。

**自動化中心「啟用」流程回 503 `N8N_NOT_CONFIGURED`／502 `N8N_SYNC_FAILED`**
`.env` 的 `N8N_API_KEY` 還沒建立（先經 `/api/v1/automation/n8n/` 開 n8n 編輯器、完成 owner 設定後到 Settings › n8n API 建立，填入後重啟 api），或 n8n／`n8n-nodes-build` 沒有正常啟動（`docker compose logs n8n n8n-nodes-build`）。

**事件沒有送到 n8n／通知沒收到**
看 `event-dispatcher` 是不是 healthy、`N8N_WEBHOOK_URL` 是否被設成空字串、`event_outbox` 有沒有卡在 pending；通知另外看 `notification_deliveries` 的 `status`、使用者的通知偏好，以及伺服器有沒有設 `NOTIFICATIONS_REDIRECT_TO`（改寄到測試信箱）。

**5432／6379／8000／3000 port 被占用**
在 `.env` 改 `POSTGRES_HOST_PORT`、`REDIS_HOST_PORT`、`API_HOST_PORT`、`WEB_HOST_PORT`。

**密碼有特殊字元連不上**
密碼會直接組進連線 URL，請只用英數字與 `-`、`_`。

**migration 在 `0021` 失敗（`extension "vector" is not available`）**
資料庫沒有 pgvector。用 compose 的 `postgres`（pgvector 映像），或在主機的 PostgreSQL 安裝 pgvector 0.8 以上。

**整合測試都被 skip**
沒有設定 `DATABASE_URL`／`REDIS_URL` 或連不上。用 `uv run pytest -rs` 可看到 skip 原因。
