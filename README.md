# jb-one：AI Enterprise Builder

企業內用自然語言提出需求、由 AI Agent 團隊完成開發與部署的平台。產品定位見 `PRODUCT.md`，術語見 `GLOSSARY.md`，架構決策見 `docs/adr/`（與規格書衝突時以 ADR 為準）。

目前進度：**Phase 6 企業自動化整合（可獨立於 Phase 3 的部分已完成）**，建立在 Phase 0 工程底座、Phase 1 身分／權限／專案與 Phase 2 AI 工作區之上。**Phase 3～5 尚未開始**，所以 Phase 6 裡依賴 Metadata Runtime 與 Application DSL 的部分（簽核事件、目前簽核人、報表、應用對外 API 金鑰、Workflow Agent）還在等 Phase 3。

- Phase 2：員工在 Project 的 AI 工作區用一句話描述需求，Orchestrator 與 Requirement Agent 產出 PRD、SRS、使用者故事、驗收條件、業務規則五份文件與結構化 JSON，進度經 SSE 即時顯示。
- Phase 6 已完成：事件 outbox 與內建 n8n 執行器、自動化流程（版本、啟用同步 n8n、事件分送、平台排程、執行紀錄與重跑）與自動化中心、外部連線管理（憑證加密）、Email／Teams 通知與通知偏好、n8n 平台節點套件、知識庫與文件檢索（pgvector、Voyage embedding）、Requirement Agent 引用知識庫。

完成狀況、測試數與尚未驗證的項目見 [PHASE_6_REPORT.md](PHASE_6_REPORT.md)（Phase 2 見 [PHASE_2_REPORT.md](PHASE_2_REPORT.md)，Phase 0 見 [PHASE_0_REPORT.md](PHASE_0_REPORT.md)）。**這些都只用假資料與本機臨時資料庫驗證過，真 n8n、真 SMTP／Teams、真 Voyage／Anthropic、docker 實跑與 CI 都還沒有**，見報告的「尚未驗證」。

文件：[架構](docs/ARCHITECTURE.md)｜[Application DSL](docs/APPLICATION_DSL.md)｜[ERD](docs/ERD.md)｜[API](docs/API_SPEC.md)｜[資安](docs/SECURITY.md)｜[開發指南](docs/DEVELOPMENT.md)｜[維運手冊](docs/OPERATIONS.md)｜[Agent 規則](docs/AGENT_RULES.md)｜[Agent 目錄](docs/AGENTS_CATALOG.md)｜[PRD](docs/PRD.md)｜[SRS](docs/SRS.md)

## 目錄

```
apps/
  api/            FastAPI 後端
  web/            Next.js 前端
  agent-engine/   Agent 引擎：Orchestrator、Requirement Agent（LangGraph，含知識庫檢索工具）
  worker/         Celery worker（執行 AI 任務、知識文件處理）與事件投遞程序 event-dispatcher
  generator/   runtime/                    之後的 Phase，目前只有 README
packages/         shared-types（前後端共用型別）、application-dsl（Application DSL 的 Schema、驗證與範例，見 docs/APPLICATION_DSL.md）；
                  ui-components、api-client、config 目前只有 README
database/         Alembic migration、seed、PostgreSQL 初始化 SQL
integrations/     llm（AI Gateway，已實作）；n8n（已實作：驗章範例流程、示範流程、匯入與安裝腳本）
  n8n/nodes/      平台節點套件 n8n-nodes-jb-one（TypeScript，獨立 npm 套件，不在 pnpm workspace）
                  Entra ID、Git、Storage（之後的 Phase）
infrastructure/   docker（Sandbox base image）、nginx、monitoring、ci-cd、deployment 說明
scripts/          CI 與維運腳本、ai-smoke.py（手動驗證 AI 流程）、code-service-smoke.py（手動驗證 Docker Sandbox 建置）、phase6-smoke.py（手動驗證 Phase 6 的 n8n 通知、知識庫引用），三者 CI 都不跑；integrations-rekey.py（外部連線換金鑰）
tests/            跨服務測試（之後）
docs/             ADR（0001～0016）、agent 設定與開發文件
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
make up                   # docker compose up -d --build：postgres、redis、api、worker、sandbox-worker、event-dispatcher、n8n（含一次性服務）、web、gitea、registry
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
| web | `127.0.0.1:3000` | Next.js（production build，改程式碼要重新 `make up`） |
| event-dispatcher | 無 | 事件投遞程序（與 api 同一個 image）：把 outbox 事件簽章後送到 n8n，也負責平台排程；沒有對外 port |
| n8n | `127.0.0.1:5678` | 自動化流程執行器（`n8nio/n8n:1.123.112`），只在開發 override 綁本機；編輯器請經 api 的 `/api/v1/automation/n8n/` 開（IT Admin） |
| n8n-db-init、n8n-nodes-build、n8n-import | 無 | 一次性服務（跑完即結束）：建 n8n 的受限 DB Role、build 並安裝平台節點（需連 npm registry）、匯入驗章範例流程；順序 `n8n-db-init` → `n8n-nodes-build` → `n8n-import` → `n8n` |
| postgres | `127.0.0.1:5432` | PostgreSQL 18＋pgvector（`pgvector/pgvector` 映像），只在開發 override 綁本機 |
| redis | `127.0.0.1:6379` | Redis 8（有密碼），只在開發 override 綁本機 |

`.env` 要先設 `N8N_ENCRYPTION_KEY`、`N8N_WEBHOOK_SECRET`、`N8N_DB_PASSWORD`（`.env.example` 有說明，缺值 compose 拒絕啟動）。

正式環境用 `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d`：PostgreSQL、Redis 不開 port，api（worker 用同一個 image）、web 必須指定固定版本的 image tag（`API_IMAGE_TAG`、`WEB_IMAGE_TAG`；api image 建置時帶 `ENGINE_VERSION`，web image 建置時要帶 `NEXT_PUBLIC_API_URL`）。

## Phase 2 啟動與驗證（AI 工作區）

AI 功能需要 **Anthropic API key** 與 **worker**：

1. 在 `.env` 設定 `ANTHROPIC_API_KEY=<你的 key>`（只有 api 與 worker 的 AI Gateway 會讀；不要提交 `.env`）。可選：`AI_MONTHLY_BUDGET_TWD`（每月成本上限，預設 3000）、`AI_MAX_CONCURRENT_TASKS`（同時執行任務數，預設 10）。
2. `make up`（會一併啟動 `worker`；改了 `.env` 要重新執行讓 api、worker 讀到），再 `make migrate`、`make seed`。`make ps` 確認 `worker` 是 healthy；worker 沒起來時任務會一直停在「排隊中」。
3. 用初始 System Admin 登入 <http://127.0.0.1:3000/login>，到「AI Agent 中心 › 模型管理」按「測試連線」，應該看到回應摘要、Token 與成本（這一步會呼叫一次 Anthropic，金額很小）。
4. 建立 Project，進「開啟 AI 開發工作區」，輸入「幫我建一套設備管理系統」。右欄應該依序出現階段、Token 用量，完成後列出 `PRD.md`、`SRS.md`、`USER_STORIES.md`、`ACCEPTANCE_CRITERIA.md`、`BUSINESS_RULES.md`，點開可預覽；AI 若回問會以編號列出問題，回覆後接續。
5. 不用開瀏覽器也能走一次同樣的流程並印出文件路徑與成本：

```bash
cd apps/api
uv run --frozen python ../../scripts/ai-smoke.py --dry-run     # 假 Provider，不連網路、不花錢，驗證腳本與輸出格式
set -a; source ../../.env; set +a                                # 真實模式：呼叫 Anthropic，會花錢
uv run --frozen python ../../scripts/ai-smoke.py
```

`ai-smoke.py` 不會被 CI 執行；選項與結束碼見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#ai-smoke用真模型手動驗證)。Phase 2 還有哪些沒在真環境驗證過（真模型品質、docker 實跑、瀏覽器畫面、真 Entra）見 [PHASE_2_REPORT.md](PHASE_2_REPORT.md)。

## 程式碼服務建置（P4-c，Docker Sandbox）

在「應用程式中心 → 程式碼服務」（`/projects/{id}/application`）可以看到服務、建置、每項檢查結果、日誌與 diff，Project owner 可以指定分支手動建置與重試。建置由獨立的 `sandbox-worker`（唯一掛 Docker socket 的容器）在用過即丟的容器執行：

```bash
make sandbox-images       # 第一次：在主機 Docker 建 Sandbox 的 python／node base image（需要連網）
# Linux 主機另在 .env 設 DOCKER_SOCKET_GID=$(stat -c %g /var/run/docker.sock)
```

真實流程的手動驗證（CI 不跑，必須設環境旗標）：

```bash
cd apps/api
JB_ONE_CODE_SERVICE_SMOKE=1 GITEA_URL=http://127.0.0.1:3001 GITEA_ADMIN_TOKEN=<管理 token> \
  uv run --frozen python ../../scripts/code-service-smoke.py --kind api
JB_ONE_CODE_SERVICE_SMOKE=1 uv run --frozen python ../../scripts/code-service-smoke.py --fake-git   # 不連 Gitea
```

選項與結束碼見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#code-service-smokedocker-sandbox-的真實流程p4-c-51)；檢查項目與 base image 見 [docs/CODE_SERVICES.md](docs/CODE_SERVICES.md)，隔離與憑證範圍見 [docs/SECURITY.md](docs/SECURITY.md)。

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

前端用 `NEXT_PUBLIC_API_URL`（預設 `http://127.0.0.1:8000`）呼叫後端；它在 build 時寫進前端，改了要重新 build。主要頁面：`/login`、`/dashboard`、`/projects`（含 `/projects/[id]/workspace` AI 工作區）、`/agents`（AI Agent 中心：Agent 管理、任務管理、模型管理）、`/automation`（自動化中心：工作流程、排程管理、API 整合）、`/settings`（使用者、部門、角色、稽核、知識庫、通知偏好）。細節見 `apps/web/README.md`。

CI（`.github/workflows/ci.yml`）在每個 PR 與 push 到 main 時執行 frontend、backend 與 infrastructure 三個 job，整合測試一定會真的連 PostgreSQL 與 Redis（`REQUIRE_SERVICES=1`）。目前 GitHub Actions 因帳戶計費問題沒有實際執行（見 PHASE_2_REPORT.md）；沒有 docker 時可用臨時 PostgreSQL 與 fakeredis 在本機跑整合測試，做法見 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)（**資料庫要裝 pgvector**：migration `0011` 起會建立 `vector` 擴充；compose 的 postgres 已是 pgvector 映像）。平台節點套件 `integrations/n8n/nodes` 沒有 CI job，要在本機跑 `npm ci && npm run lint && npm run build && npm test`。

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

**migration 在 `0011` 失敗（`extension "vector" is not available`）**
資料庫沒有 pgvector。用 compose 的 `postgres`（pgvector 映像），或在主機的 PostgreSQL 安裝 pgvector 0.8 以上。

**整合測試都被 skip**
沒有設定 `DATABASE_URL`／`REDIS_URL` 或連不上。用 `uv run pytest -rs` 可看到 skip 原因。
