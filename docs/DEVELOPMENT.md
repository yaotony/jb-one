# 開發指南

快速啟動見根目錄 [README.md](../README.md)；本文件是完整版。

## 工具

| 工具 | 版本 | 何時需要 |
|---|---|---|
| Docker Desktop／Engine＋Compose v2 | — | 用 compose 啟動 |
| GNU Make | — | `make` 指令 |
| uv | CI 用 0.14.0 | 主機上跑後端、worker、測試、lint |
| Python | 3.13 | 由 uv 管理 |
| Node.js | 24（`.nvmrc`） | 主機上跑前端 |
| pnpm | 10.15.0（`package.json` 的 `packageManager`） | 主機上跑前端 |
| psql | — | `make seed-verify`、臨時 PostgreSQL 的檢查 |
| PostgreSQL 18＋pgvector | compose 的 `postgres` 已是 `pgvector/pgvector:0.8.7-pg18-trixie`，CI 也用它 | 在主機直接跑後端測試或 migration 時，資料庫**一定要裝 pgvector**（migration `0021` 會 `CREATE EXTENSION vector`），見下方「臨時 PostgreSQL」 |

## 啟動

```bash
cp .env.example .env   # 改密碼：POSTGRES_PASSWORD、REDIS_PASSWORD（DATABASE_URL、REDIS_URL 裡同一組）、RUNTIME_DB_PASSWORD、RUNTIME_ADMIN_DB_PASSWORD
make up                # docker compose up -d --build：postgres、redis、api、runtime、worker、sandbox-worker、ops-worker、event-dispatcher、n8n（含一次性的 n8n-db-init、n8n-nodes-build、n8n-import）、web、gitea、registry（COMPOSE_PROFILES=monitoring 時連監控元件）
make migrate           # alembic upgrade head（用 migrate 服務；設定 runtime、runtime_admin 角色的密碼；之後 `docker compose restart runtime`）
make seed              # 冪等 seed（含 12 個 Agent；.env 或目前 shell 有設定 SEED_ADMIN_* 時建立初始 System Admin）
curl -s http://127.0.0.1:8000/health/ready
```

`make seed` 用一次性的 `migrate` 服務執行，只有它拿得到 `SEED_ADMIN_*` 與 `SEED_DEMO_FLOW_*`（api、worker 等常駐服務沒有）。
`.env` 的值含 `$` 時要用單引號包起來，否則 compose 會當成變數代換。

知識文件原檔的 volume `knowledge` 由 api image 內的目錄決定擁有者（uid 10001），全新的 volume 不需要任何手動步驟。
舊環境上傳知識文件回 500，且重新 build image、重建容器後仍然如此時（volume 不是空的、擁有者仍是 root），執行一次：

```bash
docker compose run --rm --no-deps --user root --cap-add CHOWN api chown -R 10001:10001 /data/knowledge
```

| 服務 | 主機位址 | 說明 |
|---|---|---|
| api | `127.0.0.1:8000` | FastAPI |
| runtime | `127.0.0.1:8001` | Metadata Runtime（#82）：應用的 manifest、部署與重設測試資料；`/docs` 在開發環境開啟 |
| worker | 無 | Celery worker（queue `agents`），執行 AI 任務與應用部署（#82）；沒有對外 port |
| ops-worker | 無 | Celery worker（queue `ops`）＋內嵌 beat：每日資料庫備份（#46）、偵測任務卡住與熔斷、產生告警規則檔（#48），見 `docs/OPERATIONS.md`；只能一個實例 |
| web | `127.0.0.1:3000` | Next.js |
| postgres | `127.0.0.1:5432` | 只在開發 override 綁本機 |
| redis | `127.0.0.1:6379` | 只在開發 override 綁本機 |
| gitea | `127.0.0.1:3001` | 內部 Gitea（應用 repo）；首次啟動要設定管理 token，見下方 |
| registry | `127.0.0.1:5001` | 內部 image registry：Sandbox base image（選用）與合併後的正式服務 image（P4-f，主機 Docker daemon 推送與拉取） |
| Grafana（監控） | `127.0.0.1:3002` | 帳號見 `infrastructure/monitoring/README.md` |
| Prometheus（監控） | `127.0.0.1:9090` | |
| Alertmanager（監控） | `127.0.0.1:9093` | |

監控元件屬於 compose profile `monitoring`，`.env` 的 `COMPOSE_PROFILES=monitoring`（`.env.example` 預設值）時 `make up` 會一起啟動；設成空字串就只跑平台。`make monitoring-up`／`monitoring-down` 單獨啟停監控，平台不受影響。

壓力測試與上線前資安複檢：`make loadtest-up`／`loadtest`／`loadtest-down`、`make security-recheck`，說明見 [`OPERATIONS.md`](OPERATIONS.md)。
| event-dispatcher | 無 | 事件投遞程序，把 outbox 事件簽章後送到 n8n；沒有對外 port |
| n8n | `127.0.0.1:5678` | 只在開發 override 綁本機；webhook 與 `/healthz`。編輯器請經平台 `/api/v1/automation/n8n/` 開（見 `integrations/n8n/README.md`） |

`.env` 另外要設 `N8N_ENCRYPTION_KEY`、`N8N_WEBHOOK_SECRET`（各至少 32 字元）與 `N8N_DB_PASSWORD`，
compose 缺值拒絕啟動。啟動順序：`n8n-db-init`（建 n8n 的受限 DB Role 與 schema）→ `n8n-nodes-build`
（build 平台節點套件並裝進 n8n，需要連 npm registry，#63）→ `n8n-import`（匯入驗章範例流程）→ `n8n`；`event-dispatcher` 負責把事件送到 n8n（outbox 表要先 `make migrate`）。
`n8n-db-init` 給 n8n 角色資料庫層級的 `CONNECT`、`CREATE`（n8n 啟動時要 `CREATE SCHEMA IF NOT EXISTS`），public 的平台資料表仍沒有任何權限；
`n8n-nodes-build` 以 `npm ci --include=dev` 安裝（n8n image 是 `NODE_ENV=production`，build 需要 devDependencies 的 `tsc`）。

`event-dispatcher` 與 `worker` 一樣沒有對外 port，healthcheck 看心跳檔。`n8n` 的編輯器要用平台反向代理開，需要 `automation.manage`，第一次開啟會出現 n8n 的 owner 設定畫面，完成後到 Settings › n8n API 建立 API key 填進 `.env` 的 `N8N_API_KEY`，自動化中心才能「啟用」流程。

`make down` 停止服務（保留資料 volume），`make logs`、`make ps` 看狀態，`make config` 驗證 compose 檔，`make help` 列出全部指令。`make up` 會把目前的 git commit 當 `ENGINE_VERSION` 傳給 image，`agent_executions.engine_version` 才記得到是哪一版 prompt 跑的。

### AI 功能需要的設定（Phase 2）

在 `.env` 設 `ANTHROPIC_API_KEY`（api 與 worker 都會讀；沒設時模型管理頁顯示「未設定」，任務會失敗：原因代碼 `provider_unavailable`、`detail_code` 為 `AI_PROVIDER_NOT_CONFIGURED`），再 `make up` 讓兩個服務重新讀取。其餘 AI 變數在 `.env.example` 的「AI Gateway」「Embedding」「對話附件」「知識庫」「AI 任務」段落，預設值通常不用改：

| 變數 | 預設 | 說明 |
|---|---|---|
| `ANTHROPIC_API_KEY` | 空 | 只有 Gateway 讀 |
| `ANTHROPIC_DEFAULT_MODEL`、`ANTHROPIC_PRICES_JSON`、`USD_TWD_RATE` | `claude-sonnet-5-5`、內建價格表、32.0 | 價格表也是 Agent 可選模型的允許清單 |
| `AI_MONTHLY_BUDGET_TWD` | 3000 | 每月（UTC）成本上限，達到後拒絕新任務 |
| `AI_MAX_CONCURRENT_TASKS` | 10 | 全平台同時執行的任務數 |
| `AI_WORKER_CONCURRENCY` | 4 | 單一 worker container 的 Celery 並行數 |
| `AI_CONTEXT_MAX_MESSAGES`、`AI_CONTEXT_MAX_TOKENS`、`AI_CONTEXT_SUMMARY_MAX_TOKENS` | 30、60000、800 | 專案上下文上限 |
| `ATTACHMENT_ROOT`、`ATTACHMENT_MAX_BYTES` | `/data/attachments`、20 MB | 附件 volume 與單檔上限 |
| `VOYAGE_API_KEY` | 空 | 知識庫 embedding 的供應商 key（Voyage AI，ADR-0018）；只有 Gateway 讀；沒設時知識文件處理失敗並標示原因 |
| `OPENAI_API_KEY`、`OPENAI_BASE_URL` | 空 | `AI_EMBEDDING_PROVIDER=openai` 時的 embedding key 與選填相容端點（#115）；只有 Gateway 讀，對話仍只有 Anthropic |
| `AI_EMBEDDING_PROVIDER`、`AI_EMBEDDING_MODEL`、`AI_EMBEDDING_DIMENSIONS`、`AI_EMBEDDING_MAX_BATCH` | `voyage`（或 `openai`）、空（依供應商：`voyage-3.5`／`text-embedding-3-small`）、1024、64 | **維度要和資料庫 `vector(N)` 一致**：`make migrate` 跑 0021 時取這個值，之後改維度要新 migration 並重新處理全部文件 |
| `AI_EMBEDDING_PRICES_JSON` | 內建 | embedding 價格（USD／百萬 token），需 owner 確認後覆寫 |
| `KNOWLEDGE_ROOT`、`KNOWLEDGE_MAX_BYTES` | `/data/knowledge`、20 MB | 知識文件 volume（api 可寫、worker 唯讀）與單檔上限 |
| `KNOWLEDGE_CHUNK_TOKENS`、`KNOWLEDGE_CHUNK_OVERLAP` | 500、50 | 切段長度與重疊（重疊須小於段長） |
| `KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS` | 空 | 不送雲端 embedding 的分級（逗號分隔，例 `confidential`）；改了要對既有文件 reprocess |
| `KNOWLEDGE_SEARCH_MAX_LIMIT` | 20 | 檢索一次最多回幾段 |
| `KNOWLEDGE_AGENT_MIN_SCORE` | 0.3 | Agent 檢索的最低 cosine 相似度（#64）；低於不算命中。與 embedding 模型有關，換模型後要用真資料校準（`scripts/ai-smoke.py`） |
| `SSE_TICKET_TTL_SECONDS`、`SSE_HEARTBEAT_SECONDS` | 60、15 | SSE ticket 與心跳 |

驗證整條流程：`scripts/ai-smoke.py`（見下方「ai-smoke」）。

### Metadata Runtime 資料庫角色與 migrate 服務（P3-b #81）

migration 0010 建立資料庫角色 `runtime`、`runtime_admin`（權限見 `docs/ERD.md`「資料庫角色」與 `docs/SECURITY.md`）。密碼由兩個環境變數提供：

| 變數 | 說明 |
|---|---|
| `RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD` | 只能英數與 `-_`（8～128 字元）；staging／production 必填且至少 16 字元；development 可以留空（migration 只會警告「沒有密碼的角色無法用密碼登入」，不會清掉既有密碼） |

**只有 `migrate` 與 `runtime` 服務拿得到這兩個變數**（api、worker 都沒有；runtime 用它們連資料庫），所以 `make migrate` 改成 `docker compose run --rm migrate`（compose profile `tools`，不隨 `make up` 啟動；開發時掛載原始碼，與 api 同一個 image）。改密碼後重跑 `make migrate` 即可。不用 docker 時，`make migrate-local` 直接讀目前 shell 的環境變數。

### 啟動 Metadata Runtime（#82）

runtime 是獨立的 FastAPI 服務（compose 服務 `runtime`，開發時 `127.0.0.1:8001`，hot reload）。第一次：

1. `.env` 設好 `RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD`（英數與 `-_`），`make migrate` 把密碼套到 `runtime`、`runtime_admin` 角色（改密碼後重跑並 `docker compose restart runtime`）。
2. `RUNTIME_INTERNAL_SECRET`（api、worker、runtime 共用）與 `JWT_SECRET`（api、runtime 相同）：開發 override 已給固定的開發用預設值，不用設定；要自己設時三個服務必須同一個值。
3. 確認 `curl -s http://127.0.0.1:8001/runtime/health/ready` 回 200（`database` 檢查會確認 runtime 角色不是 superuser）。

不用 docker 跑：在 `apps/api` 以 `RUNTIME_DATABASE_URL`、`RUNTIME_ADMIN_DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`、`RUNTIME_INTERNAL_SECRET` 環境變數執行 `uv run --frozen uvicorn jb_one_runtime.main:create_app --factory --port 8001`；worker 要看得到 `RUNTIME_INTERNAL_URL`（預設 `http://runtime:8001`，本機改 `http://127.0.0.1:8001`）與 `RUNTIME_INTERNAL_SECRET`。

**從範例 DSL 到開啟測試環境**：

```bash
make import-example-dsl PROJECT_ID=<project uuid>   # 建立應用版本 v1（見下方）
# 瀏覽器：應用程式中心 → 這個應用 → 「版本」分頁 → v1 的「部署到測試環境」→ 確認
#   部署由 worker 執行，狀態面板每 2 秒輪詢 GET /api/v1/deployments/{id}，成功後應用狀態變 testing
# 應用明細頂部「開啟測試環境」→ http://127.0.0.1:3000/apps/<應用代碼>/test（頁面向 runtime 的 /runtime/test/apps/<應用代碼>/manifest 取 manifest）
#   /apps/<應用代碼>（沒有 /test）是正式環境，應用還沒發布時只顯示「這個應用尚未發布」與測試環境連結
```

runtime 的對外路徑依環境分三組：`/runtime/prod/apps/<應用代碼>/...`（正式，讀 `current_version_id`）、`/runtime/test/apps/<應用代碼>/...`（測試，讀 `test_version_id`）、舊別名 `/runtime/apps/<應用代碼>/...`（= 測試，Phase 5 期間保留、之後移除）；用 curl 檢查時請用前兩者，路徑與 `?env=` 的規則見 [API_SPEC.md](API_SPEC.md)「Metadata Runtime API」。正式環境只能由平台內部函式（`jb_one_worker.production.deploy_production`）部署，開發時沒有按鈕或 API 可以按；要在本機驗證，跑 `apps/api/tests/test_production_runtime.py` 與 worker 的正式部署測試。

進入測試環境需要應用角色：範例 DSL 的 `applicant` 是預設角色（所有啟用中的使用者都有）；`it_staff`、`manager` 要在應用明細的「應用角色」指派。要看部署做了什麼：`GET /api/v1/deployments/{id}` 的 `plan`（`operations` 是實際執行的 DDL）與 `log`；有破壞性變更時部署失敗、日誌列出欄位，可改用新的欄位代碼，或先「重設測試資料」再部署。

### 匯入範例 DSL（P3-b #81）

AI 生成流程（#86）會自己建立應用版本；不想花模型費用、或只想驗證 runtime（表單、列表、簽核、Dashboard）時，可以把套件內附的範例 DSL（預設 `it_request`，也是 MVP 驗收時比對 AI 產出的參考）匯入成某個 Project 的應用版本，再到應用程式中心「版本」分頁部署：

```bash
make import-example-dsl PROJECT_ID=<project uuid>          # 在 api container 執行
make import-example-dsl-local PROJECT_ID=<project uuid>     # 在主機執行（需要 DATABASE_URL）
# 已建立 it_request_a1b2c3 v1（app_versions.id=...）
```

腳本會把範例的 `app.code` 改成該應用的代碼、經 `jb_one_dsl.validate` 驗證後建立下一個版本；DSL 不合格時印出每個錯誤的路徑與說明並以 1 結束。進階參數：`--example <名稱>`、`--created-by <員工編號>`、`--change-summary <文字>`（直接執行 `database/seeds/import_example_dsl.py`）。匯入後用 `GET /api/v1/app-versions/{id}`（輸出的 `app_versions.id`）或應用程式中心的「版本」分頁查看 DSL 原文。

### 重設測試資料與測試帳號（#82、#83、#84）

測試環境的資料（實體表、簽核、異動紀錄、outbox）可以隨時清空重來，結構與 `schema_meta` 保留：

```bash
# 瀏覽器：應用程式中心 → 這個應用 → 概覽 → 「重設測試資料」→ 輸入應用代碼確認
# 或 API（Project Owner 或有 applications.manage；有部署進行中時 409）：
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"confirm_code": "<應用代碼>"}' http://127.0.0.1:8000/api/v1/applications/<application id>/test-data/reset
```

重設不會動使用者、部門與應用角色指派（它們在平台表）。要整個重來（連 schema 都砍掉）只能直接刪資料庫的 `app_<code>_test` schema 與同名角色，部署會重新建立；這不是受支援的操作，只用在開發環境。

要在測試環境走簽核流程，需要有部門、部門主管與不同應用角色的使用者：

1. System Admin 在 `/settings/departments` 建部門、在編輯畫面「搜尋主管」設部門主管（`departments.manager_user_id`，ADR-0017；簽核的「申請人部門主管」從這裡解析，沒設而且上層部門也沒有時送出簽核回 422 `APPROVER_UNRESOLVED`）。
2. 在 `/settings/users` 建使用者（員工編號、部門、平台角色 General User、密碼至少 12 字元並勾「允許帳號密碼登入」），或用 CSV 匯入。
3. 應用明細「應用角色指派」把應用角色（例如 `it_staff`、`manager`）指派給個人、部門（可含下層）或平台角色；DSL 宣告 `default: true` 的角色（如 `applicant`）不用指派。
4. 各使用者用自己的帳號登入，開 `http://127.0.0.1:3000/apps/<應用代碼>/test`（測試環境）。完整的兩部門劇本見 [MVP_ACCEPTANCE.md](MVP_ACCEPTANCE.md)。

直接查看測試環境資料（開發環境，平台擁有者帳號）：

```bash
docker compose exec postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c '\dt app_<code>_test.*'
docker compose exec postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'select entity, status, current_step from app_<code>_test.approval_instances'
```

### Gitea 首次設定（應用 repo，P4-a #47）

建立 Project 時平台會在 Gitea 建一個應用 repo（ADR-0006）。**沒有設定 `GITEA_ADMIN_TOKEN` 時 Project 照樣建立**，只是應用 repo 記為失敗（`GIT_NOT_CONFIGURED`），設定好之後再補建。

1. `make up` 啟動後等 gitea 變成 healthy（`make ps`）。compose 已設定 `INSTALL_LOCK=true`，不會出現網頁安裝精靈；內部金鑰首次啟動時自動產生並存在 volume `gitea-config`。
2. 建立管理員並產生管理 token（已有同名管理員時只產生 token）：

   ```bash
   make gitea-admin-token                       # 預設管理員帳號 jb-one-admin
   # 等同於：
   # docker compose exec gitea gitea admin user create --admin --username jb-one-admin \
   #   --email jb-one-admin@jb-one.local --random-password --must-change-password=false
   # docker compose exec gitea gitea admin user generate-access-token --username jb-one-admin \
   #   --token-name jb-one-platform --scopes all --raw
   ```

   第一次執行會印出管理員的隨機密碼（登入 <http://127.0.0.1:3001> 用）與 token；**token 只顯示這一次**。
3. 把 token 貼進 `.env` 的 `GITEA_ADMIN_TOKEN=`，`make up` 讓 api 與 worker 重新讀取。`GITEA_URL` 在 compose 裡預設 `http://gitea:3000`，不用改。
4. 之前建立、還沒有 repo 的 Project（包括 migration 0009 回填的）：以 Project owner 或 IT Admin 呼叫 `POST /api/v1/applications/{id}/repo/provision` 補建（application id 用 `GET /api/v1/projects/{id}/application` 查）。

平台會在 organization `GITEA_ORG`（預設 `jb-one-apps`，不存在時自動建立）底下建私有 repo、設定 main 分支保護（禁止直接 push、合併前要通過 `jb-one/checks`），並為每個 repo 建一個 `app-<代碼>` 的受限 Agent 帳號與 token（加密存在平台，見 `SECURITY.md`）。正式環境另外要在 `.env` 設 `GITEA_ROOT_URL`（Gitea 對外網址）與 `SECRETS_ENCRYPTION_KEY`。

Gitea 的資料（repo 與 SQLite）在 volume `gitea-data`、設定在 `gitea-config`，`make down` 不會刪；兩個都要納入備份。測試一律用 `jb_one_git.testing.FakeGitClient`，不需要 Gitea。

### 程式碼服務建置：sandbox-worker 與 Sandbox base image（P4-c #51）

`make up` 會一起啟動 `sandbox-worker`（只聽 Celery 佇列 `sandbox`、掛主機 Docker socket）。第一次要先在**主機的 Docker** 建好兩個 base image（建置與檢查都離線，套件來自這兩個 image 的快取）：

```bash
make sandbox-images          # jb-one/sandbox-python:3.13.18-1、jb-one/sandbox-node:24.24-1（需要連網，約 3～5 分鐘）
make sandbox-images-push     # 選用：推到內部 registry（127.0.0.1:5001）
```

- Linux 主機要把 `.env` 的 `DOCKER_SOCKET_GID` 設成 `stat -c %g /var/run/docker.sock` 的值（Docker Desktop 通常是 `0`，預設就是）；sandbox-worker 以 uid 10001 執行，靠這個群組存取 socket。日誌出現「連不上 Docker daemon」就是這裡沒設對。
- 建置前應用 repo 要建好（上一節），而且要有服務清單：`POST /api/v1/applications/{id}/services/sync {"branch": "<分支>"}` 讀該分支的 `jb-one.manifest.json`。之後在畫面「應用程式中心 → 程式碼服務」（`/projects/{id}/application`）選服務、輸入分支按「開始建置」，或 `POST /api/v1/services/{id}/builds {"branch": "..."}`。
- 沒有啟動 sandbox-worker 時，建置會一直停在 `queued`。同時建置數上限 `SANDBOX_MAX_CONCURRENT_BUILDS`（預設 2），超過的排隊。
- 建置日誌在 volume `build-logs`（`<service_id>/<build_id>.log`），`GET /api/v1/builds/{id}/log` 讀得到。
- 服務要用 base image 快取裡沒有的套件時建置會失敗；改 `infrastructure/docker/sandbox-*/` 的相依清單並把 tag 加一（同步 `.env` 的 `SANDBOX_*_IMAGE`）。細節見 [CODE_SERVICES.md](CODE_SERVICES.md)「建置與品質檢查」。

### 合併與測試環境部署（P4-f #54）

建置全部通過後，worker 會自動合併 PR（用 `.env` 的 `GITEA_ADMIN_TOKEN`）、在 sandbox-worker 建正式 image 推到 registry、產生新的應用版本並部署到測試環境（啟動服務 container、健康檢查）。

- registry 要讓**主機的 Docker daemon** 連得到：開發與正式都綁 `127.0.0.1:${REGISTRY_HOST_PORT:-5001}`，sandbox-worker 的 `CODE_SERVICE_REGISTRY` 預設就是 `127.0.0.1:5001`。
- 服務 container 只接 compose 建立的 internal 網路 `jb-one-code-services`（`CODE_SERVICE_NETWORK`，名稱固定；`make up` 會建立）。用 `docker ps --filter label=jb-one.code-service=1` 看目前跑著的服務 container。
- 服務需要的憑證（manifest 的 `required_secrets`）要由 IT Admin 在 `PUT /api/v1/applications/{id}/secrets` 填寫；沒填時部署停在「等待憑證」，填了會自動重新部署。憑證分環境：`?environment=test｜production`（預設 `test`），正式環境的憑證只注入正式容器。
- 服務要連應用資料庫時，先在 PostgreSQL 建一個可登入、只有 `app_<code>_test` schema 權限的角色，再把 `.env` 的 `CODE_SERVICE_DATABASE_URL_TEMPLATE` 設成例如 `postgresql://{role}_svc:<密碼>@postgres:5432/<資料庫>`；留空時不注入 `DATABASE_URL`。
- 要暫停自動合併（例如調查問題時），把 `.env` 的 `CODE_AUTO_MERGE_ENABLED=false` 後重啟 worker；任務會停在「建置通過、待合併」。

### 自動化、外部連線、通知的設定（Phase 6）

下表是 Phase 6 新增的環境變數（預設值與說明以 `.env.example` 為準）。標「必填」的變數 compose 缺值就拒絕啟動。

| 變數 | 預設 | 說明 |
|---|---|---|
| `N8N_ENCRYPTION_KEY`（必填）、`N8N_DB_PASSWORD`（必填）、`N8N_DB_USER` | — ／ — ／ `n8n` | n8n 加密 credential 的金鑰（設定後不要改，遺失就解不開）、n8n 受限 DB Role 的帳密（`n8n-db-init` 建立） |
| `N8N_WEBHOOK_SECRET`（必填） | — | 事件投遞、執行回報的 HMAC 金鑰（至少 32 字元、只能用英數字與 `-`、`_`） |
| `N8N_WEBHOOK_URL`、`N8N_INTERNAL_URL` | compose 內 `http://n8n:5678/…` | 事件 webhook 與 n8n 內部位址；`N8N_WEBHOOK_URL` 設成空字串＝不投遞（事件留在 outbox） |
| `N8N_API_KEY`、`N8N_API_TIMEOUT_SECONDS` | 空、15 | 平台呼叫 n8n REST API 的 key（要先開編輯器建立）；沒設定時啟用流程回 503 `N8N_NOT_CONFIGURED` |
| `N8N_EDITOR_BASE_URL`、`N8N_PATH`、`N8N_SECURE_COOKIE`、`N8N_LOG_LEVEL`、`N8N_HOST_PORT` | 見 `.env.example` | 編輯器對外網址與反向代理路徑、cookie、日誌、開發時綁在本機的 port |
| `N8N_PROXY_SESSION_TTL_SECONDS` | 3600 | 編輯器代理 session cookie 有效秒數 |
| `AUTOMATION_DELIVERY_INTERVAL_SECONDS`、`AUTOMATION_DELIVERY_BATCH_SIZE`、`AUTOMATION_DELIVERY_TIMEOUT_SECONDS` | 5、50、10 | 投遞程序輪詢間隔、每批筆數、單次 POST 逾時 |
| `AUTOMATION_RETRY_BASE_SECONDS`、`AUTOMATION_RETRY_MAX_SECONDS` | 10、300 | 退避：第 n 次失敗後等 base × 2^(n-1) 秒、最多 max 秒（不設次數上限） |
| `AUTOMATION_ALERT_FAILURE_THRESHOLD`、`AUTOMATION_ALERT_AFTER_SECONDS` | 5、300 | 連續失敗幾次或持續幾秒（先到先算）寫稽核 `automation.delivery_failed` |
| `AUTOMATION_ALERT_CONNECTION_ID` | 空 | 投遞告警要寄信或送 Teams 用的外部連線 ID；空白＝只寫稽核 |
| `AUTOMATION_SCHEDULE_INTERVAL_SECONDS`、`AUTOMATION_SCHEDULE_TIMEZONE` | 30、`Asia/Taipei` | 平台排程多久檢查一次、cron 用哪個時區解讀（錯過的不補發） |
| `INTEGRATIONS_ENCRYPTION_KEY`、`INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS` | 空 | 外部連線憑證加密金鑰（base64 的 32 bytes；staging／production 必填）與換金鑰期間的舊金鑰 |
| `INTERNAL_SERVICE_SECRET` | 空 | 內部端點（resolve、收件人解析、通知渲染／寄送、外部連線代呼叫）的 HMAC 金鑰（至少 32 字元）；沒設定時這些端點回 503 |
| `INTEGRATIONS_TEST_TIMEOUT_SECONDS`、`INTEGRATIONS_BLOCKED_HOSTS` | 5、`localhost,postgres,redis,api,worker,web,n8n` | 測試連線逾時與禁止的主機名稱（SSRF） |
| `INTEGRATIONS_INVOKE_TIMEOUT_SECONDS`、`INTEGRATIONS_INVOKE_MAX_RESPONSE_BYTES` | 15、262144 | 平台代呼叫 HTTP 連線的逾時與回應大小上限 |
| `NOTIFICATIONS_REDIRECT_TO`、`NOTIFICATIONS_ALLOWLIST` | 空 | 測試環境改寄／白名單（見下），正式環境不要設 |
| `NOTIFICATIONS_SEND_TIMEOUT_SECONDS`、`WEB_BASE_URL` | 15、空（用 `FRONTEND_URL`） | 寄送逾時、通知「開啟」連結的前端網址 |
| `REPORT_ATTACHMENT_TTL_SECONDS`、`REPORT_ATTACHMENT_MAX_BYTES` | 3600、10485760 | 排程寄送報表（P6-e #66）：匯出檔在 Redis 暫存的秒數、平台接受的附件大小上限 |
| `SEED_DEMO_FLOW_PROJECT_ID`、`SEED_DEMO_FLOW_SMTP_CONNECTION_ID` | 空 | seed 把示範流程（文件確認通知 Project Owner）以草稿寫進這個 Project，並取代流程裡的 SMTP 連線佔位字串 |

進階變數（程式讀得到，但 `.env.example` 與 compose 都沒有列，要用就自己加進 `environment`）：`INTERNAL_SIGNATURE_MAX_SKEW_SECONDS`（內部簽章允許的時間差，預設 300）、`N8N_PROXY_TICKET_TTL_SECONDS`、`N8N_PROXY_TIMEOUT_SECONDS`（編輯器代理的 ticket 有效秒數與上游逾時）、`ANTHROPIC_BASE_URL`、`VOYAGE_BASE_URL`（`.env.example` 只有註解說明，compose 同樣不傳），以及各功能的 Redis key 前綴（`AUTOMATION_REDIS_KEY_PREFIX`、`INTEGRATIONS_REDIS_KEY_PREFIX`、`SSE_REDIS_KEY_PREFIX`）。

**測試環境不要打擾真人**：用 `NOTIFICATIONS_REDIRECT_TO=<測試信箱>`，白名單外的收件人（含所有 Project Owner、部門主管）一律改寄到那裡，信件頂部標示原收件人；Teams 的目的地是連線本身，請另建指向測試頻道的連線。`NOTIFICATIONS_REDIRECT_TO`、`NOTIFICATIONS_ALLOWLIST` 都沒設定時，通知會寄給真實收件人。

### 不用 docker 跑應用

PostgreSQL（含 pgvector）與 Redis 仍需另外提供。**worker 要連真的 Redis**（Celery 用到 Lua 腳本；測試用的 fakeredis 伺服器撐不起真正的 worker，只能配 eager 模式，見下方）。

```bash
set -a; source .env; set +a
make install && make migrate-local seed-local
cd apps/api
uv run uvicorn app.main:create_app --factory --reload --port 8000
# 另一個終端機，同樣載入環境變數後
uv run celery -A jb_one_worker.celery_app worker --loglevel=INFO --queues=agents --concurrency=2
# 另一個終端機，在 repo 根目錄
pnpm install --frozen-lockfile
pnpm --filter @jb-one/web dev
```

worker 沒有 hot reload；改了 `apps/worker` 或 `apps/agent-engine` 要重啟（compose 開發 override 用 `watchfiles` 自動重啟）。沒有啟動 worker 時，`POST /ai/generate` 會成功受理，但任務會一直停在 `queued`。資料庫備份另外需要 `celery ... worker --beat --queues=ops` 與 PostgreSQL 18 的 `pg_dump`（主機上通常沒有，建議用 compose 的 ops-worker）。

## 環境變數

完整清單與說明在 `.env.example`；後端的必填與預設值見 `apps/api/README.md`，Gateway 的見 `integrations/llm/README.md`，worker 的見 `apps/worker/README.md`。新增變數要同步更新 `.env.example` 與 `docker-compose.yml`（api 與 worker 共用同一組 `environment` anchor；runtime 有自己的 `environment`，不共用）。前端的 `NEXT_PUBLIC_API_URL`、`NEXT_PUBLIC_RUNTIME_URL` 在 build 時寫死。runtime 的變數說明見 `apps/runtime/README.md`。

### 程式碼服務（Phase 4）相關設定變數

`.env.example` 是唯一的完整清單（每個變數有說明與預設值）；compose 只把下列變數轉給對應的服務，**沒有列在 `.env.example` 的只有程式碼裡的預設值**（最後一列）。誰讀＝哪個 compose 服務的程序會讀。

| 變數 | 預設 | 誰讀 | 說明 |
|---|---|---|---|
| `SECRETS_ENCRYPTION_KEY` | 開發時隨機（正式必填，≥32 字元） | api、worker、sandbox-worker | 加密應用 repo 的 Agent token、應用憑證與交給 sandbox-worker 的服務環境變數 |
| `SERVICE_SIGNING_SECRET` | 開發時隨機（正式必填，≥32 字元） | api、worker | 代理簽章主金鑰；服務拿到的是依應用衍生的金鑰 |
| `SERVICE_PROXY_TIMEOUT_SECONDS`、`SERVICE_PROXY_MAX_BODY_BYTES` | 30、10 MB | api | 代理逾時與請求內容上限 |
| `GITEA_URL`、`GITEA_ADMIN_TOKEN`、`GITEA_ORG` | `http://gitea:3000`、空、`jb-one-apps` | api、worker（sandbox-worker 只拿 `GITEA_URL`） | 內部 Gitea；沒有管理 token 時 Project 照建、repo 記為待重試 |
| `GITEA_TIMEOUT_SECONDS`、`GITEA_PROVISION_TIMEOUT_SECONDS`、`GITEA_REQUIRED_STATUS_CONTEXT`、`GITEA_AGENT_EMAIL_DOMAIN`、`GITEA_ROOT_URL`、`GITEA_HOST_PORT`、`REGISTRY_HOST_PORT` | 10、30、`jb-one/checks`、`agents.jb-one.local`、`http://127.0.0.1:3001/`、3001、5001 | api、worker、compose | Gitea 逾時、分支保護的狀態檢查名稱、對外網址與主機 port |
| `DOCKER_SOCKET_GID` | 0 | sandbox-worker（compose `group_add`） | Docker socket 的群組 id；Linux 正式環境必填 |
| `SANDBOX_WORKER_CONCURRENCY`、`SANDBOX_MAX_CONCURRENT_BUILDS` | 2、2 | sandbox-worker | Celery 併發；全平台同時建置上限（Redis，超過的排隊） |
| `SANDBOX_CPUS`、`SANDBOX_MEMORY_MB`、`SANDBOX_PIDS_LIMIT` | 1、1024、256 | sandbox-worker | 每個 Sandbox 容器的資源上限 |
| `SANDBOX_BUILD_TIMEOUT_SECONDS`、`SANDBOX_CHECK_TIMEOUT_SECONDS`、`SANDBOX_BUILD_NETWORK` | 900、600、`none` | sandbox-worker | 建置與檢查時限；建置網路（只有 owner 接受風險時才改 `bridge`） |
| `SANDBOX_PYTHON_IMAGE`、`SANDBOX_NODE_IMAGE`、`SANDBOX_POSTGRES_IMAGE` | `jb-one/sandbox-python:3.13.18-1`、`jb-one/sandbox-node:24.24-1`、`pgvector/pgvector:0.8.7-pg18-trixie` | sandbox-worker | base image 與臨時資料庫 image（固定 tag，不可用 `latest`） |
| `SANDBOX_SECURITY_IMAGE`、`SANDBOX_SCAN_TIMEOUT_SECONDS` | `jb-one/sandbox-security:2026.12-1`、600 | sandbox-worker | 資安掃描 image（Semgrep、Trivy、gitleaks，`make sandbox-images` 一起建）與一個掃描容器的時限（P5-c #74） |
| `SANDBOX_TRIVY_DB_VOLUME`、`SANDBOX_TRIVY_DB_DIR`、`SECURITY_DB_MAX_AGE_HOURS` | `jb-one-trivy-db`、`/data/trivy-db`、72 | sandbox-worker | Trivy DB 的 volume 名稱（掃描容器唯讀掛載）、sandbox-worker 唯讀掛載的位置；超過幾小時沒更新就擋下建置（`SECURITY_DB_STALE`） |
| `SECURITY_DB_REFRESH_ENABLED`、`SECURITY_DB_REFRESH_HOURS`、`SECURITY_DB_CHECK_INTERVAL_MINUTES`、`SECURITY_DB_REPOSITORY`、`SECURITY_DB_TIMEOUT_SECONDS`、`SECURITY_DB_DIR` | true、24、60、空、900、`/data/trivy-db` | ops-worker | 弱點資料庫更新：每 N 分鐘檢查、超過 N 小時才下載（預設＝每日）、來源（空白＝Trivy 預設）、下載時限、volume 掛載位置；見 [OPERATIONS.md](OPERATIONS.md)「弱點資料庫（Trivy DB）」 |
| `BUILD_LOG_MAX_BYTES`、`BUILD_LOG_TAIL_BYTES` | 5 MB、512 KB | sandbox-worker、api | 建置日誌單次上限、`GET /builds/{id}/log` 回傳的結尾長度（`BUILD_LOG_ROOT` 在 compose 固定為 `/data/build-logs`） |
| `CODE_GENERATION_TOKEN_BUDGET`、`CODE_BUILD_TOTAL_TIMEOUT_SECONDS`、`CODE_BUILD_POLL_SECONDS`、`CODE_AGENT_MAX_TURNS` | 2,000,000、3600、3、25 | worker | 一次生成的 Token 總預算、建置合計等待上限、輪詢間隔、工具迴圈輪數 |
| `CODE_AUTO_MERGE_ENABLED` | true | worker | false＝緊急停用自動合併，任務停在「建置通過、待合併」 |
| `CODE_SERVICE_DATABASE_URL_TEMPLATE` | 空（不注入 `DATABASE_URL`） | worker | 服務連應用資料庫的連線字串樣板（`{role}`、`{schema}`、`{code}`） |
| `CODE_SERVICE_DEPLOY_TIMEOUT_SECONDS`、`CODE_SERVICE_DEPLOY_POLL_SECONDS` | 600、2 | worker | 等服務啟動與健康檢查的上限與輪詢間隔 |
| `PROD_HEALTH_CHECK_RETRIES`、`PROD_HEALTH_CHECK_TIMEOUT_SECONDS` | 3、60 | worker | 正式部署（P5-e1 #139）的健康檢查：runtime 應用健康與每個服務各檢查幾次、每次的時限（秒） |
| `RELEASE_REQUIRE_QA_PASSED` | true | api | 發布閘門（P5-e2 #77）是否要求版本的 `qa_status` 為 `passed`；P5-b1（#75）起預設 true，false 只限緊急情況（QA 不擋發布）。見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)、[OPERATIONS.md](OPERATIONS.md)「應用的發布與回復」 |
| `QA_CASE_TIMEOUT_SECONDS`、`QA_RUN_TIMEOUT_SECONDS`、`QA_MAX_CASES` | 30、900、500 | worker | QA 執行（P5-b1 #75）：每個案例的時限、整次的時限（超過結果是 `error`、`error_code=QA_RUN_TIMEOUT`）、一次最多執行幾個案例（超過的標 skipped）。任務樹 `testing` 階段的逾時＝A09 的逾時與 `QA_RUN_TIMEOUT_SECONDS`＋60 取大者 |
| `QA_LOG_ROOT`、`QA_LOG_TAIL_BYTES` | `/data/qa-logs`、512 KB | worker、api | QA 完整日誌目錄（compose 固定為 volume `qa-logs`，worker 寫、api 唯讀）與 `GET /qa/runs/{id}/logs` 回傳的結尾長度 |
| `APPROVAL_OVERDUE_HOURS`、`APPROVAL_OVERDUE_SCAN_INTERVAL_SECONDS` | 24、300 | runtime | 簽核的某一關等待超過幾小時發 `approval.overdue`（同一關只提醒一次，換關重新計時；0＝不提醒、不啟動背景任務）；背景任務多久掃一次（秒，10～86400）。只掃測試與正式環境（P6-a2 #68） |
| `RUNTIME_REPORT_STATEMENT_TIMEOUT_MS`、`RUNTIME_REPORT_MAX_ROWS`、`RUNTIME_REPORT_EXPORT_MAX_BYTES`、`RUNTIME_REPORT_PDF_FONT_PATH` | 10000、10000、10485760、空 | runtime | 報表（P6-e #66）：查詢的 `SET LOCAL statement_timeout`（毫秒）、最多幾列、匯出檔大小上限、PDF 內嵌字型（空白＝內建 CID 字型 MSung-Light），見 [OPERATIONS.md](OPERATIONS.md)「報表」 |
| `QA_KEEP_SCHEMA`、`QA_SESSION_TTL_SECONDS` | false、7200 | runtime | true＝QA 結束時不刪 `app_<code>_qa` 與角色（保留到下一次 prepare，除錯用）；`prepare` 登記的身分夾具在 Redis 保留的秒數（過期後 `execute` 回 409 `QA_NOT_PREPARED`） |
| `PROD_OBSERVATION_MINUTES`、`PROD_OBSERVATION_FAILURE_THRESHOLD`、`PROD_OBSERVATION_INTERVAL_SECONDS` | 10、3、60 | api、worker、ops-worker | 正式發布後的觀察期（P7-h #60）：觀察幾分鐘（0＝不觀察）、健康檢查連續失敗幾次就自動回復；這兩個是預設值，維運設定頁改過就以資料庫 `ops_settings.observation` 為準。間隔是 ops-worker beat 排 `jb_one.observe_production`（agents worker 執行）的秒數，改了要重啟 ops-worker。見 [OPERATIONS.md](OPERATIONS.md)「發布後的觀察期」 |
| `GITEA_BACKUP_ENABLED`、`GITEA_DATA_DIR`、`GITEA_CONFIG_DIR` | true、`/data/gitea`、`/data/gitea-config` | ops-worker | 每日排程是否也打包 Gitea（P7-h #60）；兩個目錄是 ops-worker 唯讀掛載 volume `gitea-data`、`gitea-config` 的位置（compose 固定，不從 `.env` 讀）。見 [OPERATIONS.md](OPERATIONS.md)「Gitea 的備份與還原演練」 |
| `APP_BACKUP_KEEP`、`APP_BACKUP_TIMEOUT_SECONDS` | 10、1800 | worker | 正式部署前的應用 schema 備份：每個應用保留最近幾份、worker 等 ops-worker 備份完成的上限（秒）；備份目錄沿用 ops-worker 的 `BACKUP_DIR`，檔案在 `<BACKUP_DIR>/apps/<應用代碼>/`，見 [OPERATIONS.md](OPERATIONS.md)「應用正式環境的備份與還原」 |
| `NGINX_TLS_CERT_FILE`、`NGINX_TLS_KEY_FILE`、`NGINX_HTTP_PORT`、`NGINX_HTTPS_PORT`、`NGINX_EDGE_IP`、`EDGE_SUBNET` | 見 `.env.example`（憑證路徑必填） | compose（nginx 服務） | **只在 `docker-compose.prod.yml`**，開發環境沒有 Nginx；TLS 憑證主機路徑、對外 port、nginx 在 `edge` 網路的固定位址與子網（api、runtime 的 `FORWARDED_ALLOW_IPS` 只信任它），說明見 [`infrastructure/nginx/README.md`](../infrastructure/nginx/README.md) |
| `CODE_SERVICE_REGISTRY`、`CODE_SERVICE_REPOSITORY_PREFIX`、`CODE_SERVICE_NETWORK` | `127.0.0.1:5001`、`jb-one-apps`、`jb-one-code-services` | sandbox-worker、compose | 正式 image 推去哪裡；服務 container 唯一連接的 internal 網路 |
| `CODE_SERVICE_HEALTH_TIMEOUT_SECONDS`、`CODE_SERVICE_MEMORY_MB`、`CODE_SERVICE_CPUS`、`CODE_SERVICE_PIDS_LIMIT`、`CODE_SERVICE_LOCK_WAIT_SECONDS` | 60、512、1、256、600 | sandbox-worker | 每個服務的健康檢查時限、資源上限、同應用工作排隊上限 |
| `SANDBOX_MAX_SOURCE_FILES`、`SANDBOX_MAX_SOURCE_BYTES`、`SANDBOX_IMAGE_PREFIX`、`SANDBOX_PREVIEW_NETWORK`、`SANDBOX_PREVIEW_TTL_SECONDS` | 2000、20 MB、`jb-one-sandbox`、`jb-one-sandbox-preview`、3600 | sandbox-worker | **不在 `.env.example`、compose 也沒有轉傳**（`SANDBOX_WORKDIR` 在 compose 固定為 `/tmp/jb-one-sandbox`），只有 `jb_one_sandbox.settings` 的預設值；要改要同時改 compose |

## 測試與檢查

### 各套件的 lint 與型別檢查範圍

Python 的檢查都從 `apps/api` 執行（共用同一個 uv 環境），`make lint` 與 CI 跑的是同一組：

| 套件 | 位置 | ruff（check、format --check） | mypy（strict） | pytest |
|---|---|---|---|---|
| api | `apps/api` | `.` | `mypy .` | `tests/` |
| database | `database/` | `../../database` | `mypy ../../database/seeds ../../database/migrations/env.py ../../database/migrations/versions` | `tests/test_migrations_and_seed.py` 等（在 api 的 tests 裡） |
| AI Gateway | `integrations/llm` | `../../integrations/llm` | `mypy ../../integrations/llm ../../integrations/git ../agent-engine ../worker` | `tests/test_llm_*.py`（在 api 的 tests 裡） |
| Gitea client | `integrations/git` | `../../integrations/git` | 同上 | `tests/test_git_client.py`、`tests/test_applications*.py`（在 api 的 tests 裡） |
| agent-engine | `apps/agent-engine` | `../agent-engine` | 同上 | `../agent-engine/tests` |
| worker | `apps/worker` | `../worker` | 同上 | `../worker/tests` |
| codegen | `apps/generator/code` | `../generator/code` | `mypy ../../integrations/llm ../../integrations/git ../../packages/application-dsl ../generator/code ../runtime/sandbox ../runtime/jb_one_runtime ../runtime/tests ../agent-engine ../worker` | `../generator/code/tests`（快速測試）；`make test-templates`（工具鏈） |
| sandbox | `apps/runtime/sandbox` | `../runtime/sandbox` | 同上 | `../runtime/sandbox/tests`；Docker 真實流程用 `scripts/code-service-smoke.py` |
| runtime | `apps/runtime` | `../runtime/jb_one_runtime ../runtime/tests` | 同上 | `../runtime/tests`（planner、manifest、設定、token、內部介面驗證與模組邊界，不需要資料庫）；整合測試（部署、隔離、manifest、worker）在 api 的 `tests/test_runtime_*.py`、`test_deploy*.py`、`test_deployments_api.py`、`test_test_data_reset.py`，需要 PostgreSQL 與 Redis |

（上表 mypy 欄的「同上」就是這一條：`mypy ../../integrations/llm ../../integrations/git ../../packages/application-dsl ../generator/code ../runtime/sandbox ../runtime/jb_one_runtime ../runtime/tests ../agent-engine ../worker`。）

```bash
make lint    # 上表的 ruff check、ruff format --check、三組 mypy
make test    # pytest（api tests ＋ agent-engine、worker、runtime tests 等，設定在 apps/api/pyproject.toml 的 testpaths）
make format  # ruff format＋ruff check --fix（同樣的範圍）
```

各套件有自己的 `pyproject.toml` 與 ruff 設定（行寬 100；agent-engine 等另外忽略全形標點規則 RUF001～003），ruff 依檔案所在位置找最近的設定。`scripts/` 不在 lint 範圍內（`ai-smoke.py` 目前也有 E501 行寬違規；`phase5-smoke.py`、`phase6-smoke.py` 另外手動檢查過，指令見下方 phase5-smoke、phase6-smoke）。

前端（repo 根目錄，涵蓋 `apps/web` 與 `packages/shared-types`）：

```bash
pnpm lint && pnpm typecheck && pnpm test && pnpm build
```

### 程式碼服務模板的測試（P4-b #49）

`make test` 已涵蓋 codegen 的快速測試（渲染、manifest、簽章，以及把 api 模板渲染到暫存目錄後在程序內驗章），不需要網路。**對渲染出的模板真的跑工具鏈**另用：

```bash
make test-templates   # api：uv sync、ruff check、ruff format --check、mypy、pytest；page：pnpm install、lint、typecheck、test
```

需要 uv、Node 24（`.nvmrc`）、pnpm 10.15.0，**第一次執行要連網**安裝套件，約 1～3 分鐘。這些測試標記 `toolchain`，沒設 `RUN_TEMPLATE_TOOLCHAIN=1` 時 skip（`make test-templates` 會設）；設了但找不到 uv 或 pnpm 會失敗，不是 skip。CI 的 `templates` job 必跑。不涵蓋 `next build` 與 docker build。見 [CODE_SERVICES.md](CODE_SERVICES.md)。

平台節點套件（`integrations/n8n/nodes`，獨立的 npm 套件，不在 pnpm workspace；#63）：

```bash
cd integrations/n8n/nodes
npm ci && npm run lint && npm run build && npm test
```

### 整合測試需要的服務

- 標記 `integration` 的測試需要 PostgreSQL 與 Redis；沒設定 `DATABASE_URL`／`REDIS_URL` 或連不上就 skip，`REQUIRE_SERVICES=1` 時改為失敗（CI 設定了它）。用 `uv run pytest -rs` 看 skip 原因。
- 後端透過 HTTP client 測對外行為；前端每個頁面至少有渲染測試。
- `make lint`／`make test` 也涵蓋 `packages/application-dsl`（Application DSL 套件）；它的 TypeScript 對齊測試在 `pnpm test`（`packages/shared-types`）。改 DSL Schema 的規則見 `docs/APPLICATION_DSL.md`。
- seed 冪等：`make seed-verify`。
- runtime 的整合測試用 `tests/runtime_helpers.py` 的 `runtime_db` fixture：每個測試開始前用 superuser 重設 `runtime`、`runtime_admin` 的密碼（環境有 `RUNTIME_DB_PASSWORD`／`RUNTIME_ADMIN_DB_PASSWORD` 就用那個值，角色是 cluster 共用，`test_runtime_db_roles.py` 會把密碼改成隨機值），結束時刪掉測試建立的應用 schema 與角色；測試用的資料庫帳號必須是 superuser（compose 與 CI 的 `POSTGRES_USER` 都是）。

### 假 Provider（不連真模型）

所有 Gateway、Agent、worker、API 測試都用 `jb_one_llm.testing`，CI 不連真模型、不需要 API key：

```python
from jb_one_llm.testing import FakeProvider, FakeStep, make_test_gateway

fake = FakeProvider([
    FakeStep.error(429), FakeStep.error(429),     # 先限流兩次（Gateway 會退避重試）
    FakeStep.reply("OK", input_tokens=12, output_tokens=3),
    # 結構化輸出：tool_calls 的格式是 (id, 工具名稱, 輸入)
    FakeStep.reply("", tool_calls=[("toolu_1", "submit_requirements", {...})]),
])
gateway = make_test_gateway(providers=[fake])      # 全部用記憶體實作
fake.requests                                       # 每次收到的（已遮罩）請求，可斷言內容
```

腳本用完後重複 `default`（預設回 "OK"）。步驟種類：`reply`、`error(狀態碼)`、`timeout()`、`delay(秒)`。注入的位置：

| 層級 | 做法 | 範例 |
|---|---|---|
| Gateway 單元測試 | `make_test_gateway(providers=[fake])` | `tests/test_llm_gateway.py` |
| Agent 流程（不需要資料庫） | `InMemoryAgentRuntime(gateway, messages=[...])` ＋ `run_requirement_agent(runtime)` | `apps/agent-engine/tests/`、`scripts/ai-smoke.py --dry-run` |
| API ＋ worker（需要 PostgreSQL、Redis） | `with agent_worker(fake, ...)`：worker 設定指向測試資料庫，Celery 改 eager（`POST /ai/generate` 在同一個請求內跑完任務） | `apps/api/tests/task_helpers.py` 與 `test_ai_tasks.py` |
| API 的模型管理端點 | `app.state.ai_gateway.set_provider(fake)` | `tests/test_ai_api.py` |
| embedding（知識庫；需要 PostgreSQL＋pgvector） | `FakeEmbeddingProvider`（確定性向量，共用詞越多越相近）＋ `app.state.ai_gateway.set_embedding_provider(fake)` | `tests/test_knowledge_api.py`、`tests/test_llm_embedding.py` |

要手動對「真的在跑的 api」試流程但不花錢：目前沒有內建的假 Provider 啟動模式；`ai-smoke.py --dry-run` 是在程序內跑假 Provider，不經過 API。

### 臨時 PostgreSQL ＋ fakeredis 跑整合測試（不用 docker）

沒有 docker 或不想動 compose 的資料時，可以在 scratchpad 起一個臨時資料庫與假 Redis。**資料庫必須有 pgvector**（migration `0021` 起會 `CREATE EXTENSION vector`，沒裝 migration 會失敗）：compose 與 CI 用的 `pgvector/pgvector:0.8.7-pg18-trixie` 已內建；臨時資料庫在 macOS 用 Homebrew 的 `postgresql@18` 加 `brew install pgvector`（HNSW 索引與 `hnsw.iterative_scan` 需要 pgvector 0.8 以上）。以下步驟實測過：後端測試全部通過（`uv run --frozen pytest -q -rs`）。

```bash
export PATH=/opt/homebrew/opt/postgresql@18/bin:$PATH   # 需要 pgvector：brew install pgvector
SCRATCH=$(mktemp -d)            # 用完整個刪掉即可，不碰任何專案資料

# 1. 臨時 PostgreSQL（CI 用 pg18＋pgvector；migration 0021 起會 `CREATE EXTENSION vector`，臨時資料庫也要裝 pgvector）
initdb -D "$SCRATCH/pg" -U jb_one_test --auth=trust -E UTF8
# unix_socket_directories 設空：路徑太長（>103 bytes）會讓 postgres 起不來
pg_ctl -D "$SCRATCH/pg" -o "-p 55472 -c unix_socket_directories= -c listen_addresses=127.0.0.1" -l "$SCRATCH/pg.log" start
createdb -h 127.0.0.1 -p 55472 -U jb_one_test jb_one_test

# 2. 臨時 Redis：fakeredis 的 TCP 伺服器（支援 pub/sub；SSE 測試要用）
mkdir "$SCRATCH/redis" && cat > "$SCRATCH/redis/server.py" <<'EOF'
from fakeredis import TcpFakeServer
TcpFakeServer(("127.0.0.1", 56472), server_type="redis").serve_forever()
EOF
# 注意：腳本不要取名 fakeredis.py，會蓋過套件
(cd "$SCRATCH/redis" && uvx --with fakeredis --from fakeredis python server.py &)

# 3. 跑 migration 與測試
cd apps/api
export DATABASE_URL=postgresql+asyncpg://jb_one_test@127.0.0.1:55472/jb_one_test \
       REDIS_URL=redis://127.0.0.1:56472/0 REQUIRE_SERVICES=1 APP_ENV=test
uv run --frozen alembic -c ../../database/alembic.ini upgrade head
uv run --frozen alembic -c ../../database/alembic.ini check
uv run --frozen pytest -q -rs

# 4. 收掉
pg_ctl -D "$SCRATCH/pg" stop
# 再停掉背景的 fakeredis 行程，最後把 $SCRATCH 移到垃圾桶
```

限制：fakeredis 伺服器不支援 `evalsha`，所以撐不起真正的 Celery worker（任務測試一律用 eager 模式，不受影響）；`scripts/verify-seed-idempotent.sh` 需要 `psql` 與 `PSQL_URL`（格式 `postgresql://jb_one_test@127.0.0.1:55472/jb_one_test`）。

### code-service-smoke：程式碼服務完整流程的真實環境驗證（P4-c #51、P4-h #58）

`scripts/code-service-smoke.py` 在同一個程序內串起程式碼服務的完整流程（不經過平台的 api 與資料庫），用的是和平台同一份程式：

| 段落 | 做什麼 | 真的外部系統 |
|---|---|---|
| 1 contract | Architect Agent（A03）提交服務合約，`parse_service_contract` 驗證 | 模型（旗標） |
| 2 repo | 建 Gitea 臨時 repo（`smoke_<隨機>`）、main 分支保護、只限該 repo 的 Agent token | Gitea（旗標） |
| 3 code | A05／A06／A07 在 feature branch 寫程式、開 PR、Sandbox 建置與品質檢查（含自動修正） | 模型、Gitea、Docker（旗標） |
| 4 merge | 合併閘門＋管理 token 合併 PR（鎖 head commit、force_merge）＋ Gitea 狀態檢查 | Gitea |
| 5 release | main commit 建正式 image、推到 registry、取得 digest | Docker、registry |
| 6 deploy | 依 digest 啟動服務 container（非 root、唯讀、`cap_drop ALL`、不發布 port、只接 internal 網路）、健康檢查、簽章請求（有簽章 200、沒簽章 401） | Docker |
| 7 upgrade | v2：Agent token 在 feature branch 改一行 → PR → 建置 → 合併 → 新 image（digest 必須不同）→ 部署新版、切換後移除舊版 | Gitea、Docker |
| 8 rollback | 新版起不來（簽章金鑰太短）時只移除新 container、v2 仍健康；再手動回復到 v1（本機 image 先清掉，從 registry 依 digest 拉回） | Docker |

**沒有的環境就略過對應段落**（印出 `SKIP` 與原因，略過不算失敗）。**CI 不跑**，owner 驗收時手動執行；必須先設總旗標 `JB_ONE_CODE_SERVICE_SMOKE=1`（沒設就直接結束，結束碼 2），三個「真」的環境各一個旗標：

| 旗標 | 需要 | 沒設時 |
|---|---|---|
| `JB_ONE_SMOKE_GITEA=1` | `GITEA_URL`（主機上 `http://127.0.0.1:3001`）、`GITEA_ADMIN_TOKEN`（`make gitea-admin-token`） | 用記憶體假 Gitea（`--fake-git` 強制用假的） |
| `JB_ONE_SMOKE_DOCKER=1` | 主機 Docker、`make sandbox-images` 建好的 base image | 第 3 段用假 Sandbox（腳本化的通過結果），第 5～8 段略過 |
| `JB_ONE_SMOKE_MODEL=1` | `ANTHROPIC_API_KEY`（**會花錢**；只在本程序讀、經 AI Gateway 遮罩） | 合約與程式碼都是腳本化的（固定的假模型回覆），同一條流程照走 |

```bash
make up && make sandbox-images           # Gitea 與 base image；GITEA_ADMIN_TOKEN 見「Gitea 首次設定」
cd apps/api
# 離線：假 Gitea、假 Sandbox、腳本化模型，只驗證腳本與流程的接線（約 1 秒）
JB_ONE_CODE_SERVICE_SMOKE=1 uv run --frozen python ../../scripts/code-service-smoke.py
# 真 Gitea＋真 Docker，模型腳本化（不花錢；api 服務約 2 分鐘，--kind page 的建置約 3～4 分鐘）
JB_ONE_CODE_SERVICE_SMOKE=1 JB_ONE_SMOKE_GITEA=1 JB_ONE_SMOKE_DOCKER=1 \
  GITEA_URL=http://127.0.0.1:3001 GITEA_ADMIN_TOKEN=<管理 token> \
  uv run --frozen python ../../scripts/code-service-smoke.py --kind api
# 再加上真模型（花錢；由模型決定合約裡有哪些服務）
... JB_ONE_SMOKE_MODEL=1 ANTHROPIC_API_KEY=<key> \
  uv run --frozen python ../../scripts/code-service-smoke.py --request "每週依規則算工時並匯出 Excel"
```

| 選項 | 說明 |
|---|---|
| `--kind api`／`page` | 腳本化模式的服務種類（預設 api；真模型時由合約決定） |
| `--request "…"` | 真模型時交給 Architect Agent 的需求 |
| `--fake-git` | 強制用 `FakeGitClient`（即使設了真 Gitea 旗標） |
| `--registry host:port` | 用現成的 registry（例如 compose 的 `127.0.0.1:5001`）；預設自己起一個臨時的 `registry:3.1.5` |
| `--skip-upgrade` | 略過第 7、8 段（v2 升級與回復），page 服務建議加（每次建置約 3 分鐘） |
| `--keep` | 結束時保留臨時 container 與網路（除錯用） |
| `--verbose` | 結束時印出建置日誌 |

結束碼：0 執行到的段落全部通過；1 有段落失敗；2 環境不完整（沒設總旗標、旗標啟用了但缺設定、Docker 或 base image 不可用）。臨時 registry、internal 網路、container 與從 registry 拉回的 image 結束時移除；Gitea 的臨時 repo 留著，不需要時到網頁刪除。

**限制**：只驗證 Git、Docker、container 與簽章這些「真的外部系統」；平台的資料庫狀態機（`app_versions`、`deployments`、`test_version_id` 切換、`waiting_secrets`）、api 代理、Celery 路徑的 sandbox-worker 與 `ServiceDeployer` 的 Redis 世代鎖，仍只有 pytest 以假實作驗證。結果與已知問題見 `PHASE_4_REPORT.md`。

**Docker Desktop 的注意事項**（跑 smoke 時踩到）：

- 臨時 registry 必須綁**固定的主機 port**（腳本自己挑一個空的）。用 `-p 127.0.0.1::5000`（動態指派）時，Docker Desktop 的 daemon 推送多層 image 會失敗：`failed to do request: Head "https://127.0.0.1:…": connection refused`。compose 的 registry 用固定的 `REGISTRY_HOST_PORT`，沒有這個問題。
- 啟用 containerd image store 的 Docker（Docker Desktop 預設），push 的串流沒有 `aux.Digest`，只有最後一行 `<tag>: digest: sha256:… size: …`；`DockerSandboxRunner.push` 兩種都會讀（P4-h 補上，有單元測試）。

### ai-smoke：用真模型手動驗證

`scripts/ai-smoke.py` 對「已啟動的本機 api＋worker」走一次「幫我建一套設備管理系統」並印出文件路徑、Token 與成本。兩個情境（`--scenario`）：`requirement`（預設，到需求文件為止；任務停在確認文件閘門視為正常結束）與 `generate-deploy`（#86，確認文件、continue、生成應用並部署到測試環境）。**CI 不跑；真實模式會呼叫 Anthropic、花錢**，由 owner 或有授權的人手動執行。

```bash
# 先確認參數與輸出格式（不連網路、不需要 key；用假 Provider 在程序內跑 Requirement Agent）
cd apps/api && uv run --frozen python ../../scripts/ai-smoke.py --dry-run
# #86：用假 Provider 跑四個 DSL Agent、組裝並驗證 DSL（不部署）
uv run --frozen python ../../scripts/ai-smoke.py --dry-run --scenario generate-deploy
# 同上，用 MVP 的需求文字
uv run --frozen python ../../scripts/ai-smoke.py --dry-run --scenario generate-deploy --mvp

# 真實模式：api 與 worker 已啟動、.env 已設 ANTHROPIC_API_KEY（由伺服器端讀，腳本不碰它）
cd apps/api
set -a; source ../../.env; set +a        # 或改用 --env-file ../../.env（腳本只取登入帳密與位址）
uv run --frozen python ../../scripts/ai-smoke.py
```

| 選項 | 說明 |
|---|---|
| `--dry-run` | 假 Provider、記憶體 runtime，不連 API、資料庫、Redis |
| `--scenario` | `requirement`（預設）或 `generate-deploy`（#86）。後者真實模式需要 api、worker、runtime（`AI_SMOKE_RUNTIME_URL`，預設 `http://127.0.0.1:8001`）、部署相依（runtime 與測試環境資料庫）都已啟動；dry-run 不需要任何服務 |
| `--request "…"` | 換需求（預設「幫我建一套設備管理系統」） |
| `--mvp` | 改用 MVP 驗收的需求（「IT 工作需求管理系統」，與 [MVP_ACCEPTANCE.md](MVP_ACCEPTANCE.md) 第 3 步同一段文字，內容來自規格書 11.1）；不能和 `--request` 一起用 |
| `--base-url` | api 位址；預設 `AI_SMOKE_BASE_URL`，再不然 `http://127.0.0.1:${API_HOST_PORT:-8000}` |
| `--env-file PATH` | 指向 `.env`；只讀 `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`、`AI_SMOKE_BASE_URL`、`AI_SMOKE_RUNTIME_URL`、`API_HOST_PORT`，已存在的環境變數優先，不印出也不寫出內容 |
| `--output-dir DIR` | 文件輸出目錄（預設在系統暫存目錄建新資料夾） |
| `--timeout 秒` | 整體逾時（預設 900） |
| `--auto-reply`、`--max-replies N` | Agent 回問釐清問題時自動回覆的內容與次數上限（預設 2 次；0＝遇到回問就停止） |
| `--archive-project` | 結束後封存這次建立的 Project（預設保留，方便在畫面上看） |
| `--json` | 最後多印一行 JSON 摘要 |

真實模式的步驟：以 `SEED_ADMIN_*` 登入 → `GET /ai/providers` 確認伺服器已設定 key → 建 Project → `POST /ai/generate` → `POST /ai/events/ticket` 換 ticket 訂閱任務 SSE 直到結束（自動回覆釐清問題）→ 把五份 Markdown 與 `REQUIREMENTS.json` 存到輸出目錄 → 印 Token 與成本。`generate-deploy` 在需求完成停在閘門後，對 `result.documents` 逐一 `POST /specifications/{id}/confirm`、再 `POST /ai/tasks/{id}/continue`，訂閱 SSE 直到父任務 succeeded 或停在 `confirm_contract`，印出版本號、deployment 狀態與 `/apps/{code}`，再用登入 token 讀 runtime `GET /runtime/apps/{code}/manifest?env=test` 印出選單與頁面數；有部署成功的版本才算成功。結束碼：0 成功（且有 5 份以上文件）、1 失敗、2 參數或設定錯誤、3 逾時或等待回覆未回覆。

### 文件對照抽查（P3-g #85）

`scripts/check-docs-alignment.py` 從文件抽出可以在程式碼找到對應的名稱，逐一對程式碼確認，列出找不到的（找得到的不印，`--verbose` 才印）。需要 uv（用 `apps/api` 的環境載入 api 與 runtime 兩個 FastAPI app 取得實際註冊的路由，不連資料庫、不需要 `.env`）：

```bash
python3 scripts/check-docs-alignment.py            # 有找不到的項目時結束碼為 1
python3 scripts/check-docs-alignment.py --verbose  # 列出每一項的對照結果
```

| 文件 | 抽出 | 對照 |
|---|---|---|
| `API_SPEC.md` | inline code 的端點路徑（有寫方法就連方法一起比對）、錯誤碼與 SSE 事件名稱 | 兩個 app 的 OpenAPI 路由（加上 `include_in_schema=False` 的代理與 `/metrics`）、原始碼 |
| `ERD.md` | 章節標題的資料表、應用 schema 的固定表 | ORM `__tablename__`、migration 的 `create_table`、`ddl/fixed_tables.py` |
| `SECURITY.md` | 權限碼、錯誤碼與常數、資料庫角色 | `core/permissions.py`、原始碼、建立角色的 migration |
| `AGENTS_CATALOG.md` | 清單表（代碼、名稱、implemented、模型、預算、逾時、重試） | `integrations/llm/jb_one_llm/agents_catalog.py` |
| `DEVELOPMENT.md` | 環境變數 | `.env.example`、compose、Settings 類別、腳本 |
| Phase 5（P5-h #79） | 腳本內寫死的清單：Phase 5 新增的路由（api 與 runtime）、資料表與欄位、權限碼、錯誤碼、SSE 與平台事件、稽核 action、A09～A11 的 `platform_logic`、文件段落與 GLOSSARY 詞條 | 要**同時**在程式碼與對應的文件（API_SPEC、ERD、SECURITY、AGENTS_CATALOG、OPERATIONS、GLOSSARY、README…）找得到 |
| 數字與版本 | ERD、ARCHITECTURE 的資料表總數、ERD、ARCHITECTURE、DEVELOPMENT 的 migration 最新編號、ARCHITECTURE、API_SPEC 的任務樹階段數 | ORM、`database/migrations/versions/` 的檔名、`orchestrator/stages.py` 的 `STAGES` |

另外反向列出「程式碼有、文件沒有」的路由與資料表（只提示，不算失敗）。**它只確認「名稱存在」**，不比對欄位、狀態碼與行為，內容對不對仍要靠 review。改了端點、資料表、權限碼或環境變數的 PR，請在送出前跑一次。

文件的相對連結（檔案與標題錨點）另有 `scripts/check-doc-links.py`：

```bash
python3 scripts/check-doc-links.py          # 根目錄與 docs/ 的 *.md；有壞連結時結束碼為 1
npx markdownlint-cli2                       # 規則與範圍在根目錄的 .markdownlint-cli2.jsonc（關掉中文長行等不適用的規則）
```

兩者 CI 都不跑。

### phase6-smoke：Phase 6 的兩段手動情境

`scripts/phase6-smoke.py` 驗證 `ai-smoke.py` 涵蓋不到的兩段端到端流程。**CI 不跑**；兩段都需要真服務，沒有 dry-run。另外寫一支而不是延伸 `ai-smoke.py`，是因為它的前置條件（n8n、SMTP、Voyage）與 `--dry-run` 語意完全不同。

只讀環境變數（**不讀 `.env` 檔**、不印密碼與金鑰；伺服器端的 key 腳本碰不到）：`SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`（System Admin 登入）、`PHASE6_SMOKE_BASE_URL`（沒設依序看 `AI_SMOKE_BASE_URL`、`http://127.0.0.1:${API_HOST_PORT:-8000}`）。

```bash
cd apps/api
set -a; source ../../.env; set +a                 # 腳本自己不讀 .env，由你載入環境變數
uv run --frozen python ../../scripts/phase6-smoke.py notify --project-id <Project ID> --smtp-connection-id <smtp 連線 ID>
uv run --frozen python ../../scripts/phase6-smoke.py knowledge
```

| 子指令 | 驗證 | 前置條件 |
|---|---|---|
| `notify` | 確認文件 → outbox 事件 → event-dispatcher 投遞 → n8n 執行示範流程 → 回報執行結果；請人工確認 Project Owner 收到通知 | `make up` 全部服務（含 `n8n`、`event-dispatcher`）、`.env` 的 `N8N_API_KEY` 已建立、`N8N_WEBHOOK_URL` 沒被清空、自動化中心已有 smtp 連線且**允許該 Project**；`--project-id` 的 Project 要有**草稿**規格文件（先跑 `ai-smoke.py`，預設情境 `requirement` 會停在確認文件閘門、文件都是草稿，並印出 Project ID、預設保留 Project）；要避免打擾真人，伺服器設 `NOTIFICATIONS_REDIRECT_TO`；有真 SMTP 才收得到信 |
| `knowledge` | 上傳知識文件 → worker 切段與 embedding → 檢索命中 → 需求分析的文件與 `citations` 引用這份文件（需求分析完成後任務停在確認文件閘門，#86；腳本到此判定，不按「開始生成應用」，沒加 `--keep` 時取消該任務） | api 與 worker 都有 `VOYAGE_API_KEY`、`ANTHROPIC_API_KEY`；worker 在跑；`KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS` 沒有封鎖 `--classification`（預設 `internal`）；會花錢（一份文件的 embedding 加一次需求分析，金額以腳本結尾印出的成本為準） |

`notify` 的選項：`--project-id`（必填）、`--smtp-connection-id`（Project 還沒有示範流程時必填，腳本用 `integrations/n8n/workflows/jb-one-spec-confirmed-notify.json` 建立並啟用）、`--flow-name`、`--timeout`（等 n8n 執行結果，預設 180 秒）、`--keep-flow`（預設跑完會停用本次啟用的流程、刪除本次建立的流程）。`knowledge` 的選項：`--file`／`--title`（預設內建的差旅費用範例，不含個資）、`--classification`、`--query`（檢索用的問題）、`--request`（需求，要和文件內容相關）、`--embed-timeout`、`--timeout`、`--max-replies`、`--keep`（預設跑完刪除測試用的知識文件並封存 Project）。

結束碼：0 通過；1 失敗（流程執行失敗、文件處理失敗、需求分析完成但沒有引用上傳的文件）；2 參數、設定或前置條件不足；3 逾時（不代表一定失敗，印出的提示列出該查哪裡）。通過**只代表機制運作**：通知信有沒有真的寄到、引用是否貼切，腳本無法判斷，要人工確認。

這支腳本不在 `make lint` 範圍內；改動後手動檢查：`cd apps/api && uv run ruff check ../../scripts/phase6-smoke.py && uv run ruff format --check ../../scripts/phase6-smoke.py && uv run mypy ../../scripts/phase6-smoke.py`。

### phase5-smoke：Phase 5 的三段手動情境

`scripts/phase5-smoke.py` 驗證 Phase 5 的資安掃描閘門、QA、發布與回復。**CI 不跑**（`test_phase5_smoke_script.py` 斷言 workflow 不含它）；單元測試只跑 `--dry-run` 的離線模式，並用真實的 FastAPI 路由表核對腳本發出的每個請求。**沒有旗標什麼都不做**（結束碼 2）；總旗標 `JB_ONE_PHASE5_SMOKE=1` 必須設，每個「真」的環境各一個旗標，沒啟用的環境用模擬（`--dry-run` 一律強制模擬、不需要旗標）：

| 旗標 | 啟用什麼 | 需要 |
|---|---|---|
| `JB_ONE_PHASE5_SMOKE=1` | 總旗標（沒設就結束） | — |
| `JB_ONE_PHASE5_DOCKER=1` | `scan-gate` 用真 Docker＋離線 Trivy DB：腳本用 `FROM scratch` 建一個只含 urllib3 1.26.4 套件記錄的 image（不連網路、不受 base image 弱點影響），用平台的 `DockerSandboxRunner.scan` 掃描；結束時移除 image 與暫存 | 主機 Docker、`make sandbox-images` 建好的資安掃描 image（`SANDBOX_SECURITY_IMAGE`）、已有弱點資料庫的 volume（`SANDBOX_TRIVY_DB_VOLUME`，預設 `jb-one-trivy-db`；`make up && make security-db-refresh`）。缺任何一項都在印出任何段落之前以結束碼 2 回報 |
| `JB_ONE_PHASE5_PLATFORM=1` | `qa` 與 `release` 用真平台（以 api 的 HTTP 端點操作已啟動的平台） | `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`（**必須是該 Project 的 owner**，申請發布時 owner 階段才會自動通過；腳本不能核准自己的申請）、`--project-id`（或 `PHASE5_SMOKE_PROJECT_ID`）、位址 `PHASE5_SMOKE_BASE_URL`（沒設依序看 `AI_SMOKE_BASE_URL`、`http://127.0.0.1:${API_HOST_PORT:-8000}`）；Project 的應用要先匯入範例 DSL（`make import-example-dsl PROJECT_ID=<uuid>`）：qa 至少 1 個版本，release 至少 3 個比目前正式版本新的版本，不夠時結束碼 2 |
| `JB_ONE_PHASE5_WORKER_EXEC=1` | `release` 的「人為讓健康檢查失敗」在 worker 容器內執行（`docker compose exec -T worker python -`，前綴可用 `PHASE5_SMOKE_COMPOSE` 改，例如加 `-f docker-compose.prod.yml`）：呼叫內部函式 `deploy_production`，只讓前 `PROD_HEALTH_CHECK_RETRIES` 次健康檢查失敗，所以自動回復還原上一版時能通過 | 要和 `JB_ONE_PHASE5_PLATFORM=1` 一起設；沒設時這一步與後面的手動回復略過（不算失敗） |

```bash
cd apps/api
uv run --frozen python ../../scripts/phase5-smoke.py --dry-run                      # 離線，三個情境全部走一遍（約 10 秒）
JB_ONE_PHASE5_SMOKE=1 JB_ONE_PHASE5_DOCKER=1 \
  uv run --frozen python ../../scripts/phase5-smoke.py --scenario scan-gate         # 真 Docker
set -a; source ../../.env; set +a
JB_ONE_PHASE5_SMOKE=1 JB_ONE_PHASE5_PLATFORM=1 JB_ONE_PHASE5_WORKER_EXEC=1 \
  uv run --frozen python ../../scripts/phase5-smoke.py --scenario qa,release --project-id <Project ID>
```

| 情境 | 步驟與判定 |
|---|---|
| `scan-gate` | `scan`：三項掃描（semgrep、trivy_image、gitleaks）都跑完 → `blocked`：已知 High 弱點被門檻 `high` 擋下 → `excepted`：對每個擋下的 finding 新增例外（`--exception-seconds`，預設 4 秒）後放行、例外生效 → `expired`：到期後例外狀態 `expired`、再次被擋 → `db-stale`：弱點資料庫下載時間過舊時 `trivy_image` 是 error（`SECURITY_DB_STALE`），閘門擋下。判定用平台同一份程式（`security_gate.evaluate`、`match_exception`、`exception_status`）；例外清單在記憶體，`security_exceptions` 資料表與 API 由 pytest 驗證 |
| `qa` | 把最新版本部署到測試環境 → 執行 QA → 通過、每個類型的案例數與結果；與平台依同一份 DSL 產生的預期案例數核對（MVP 範例 DSL：api 3、permission 6、workflow 11，共 20）；`qa_status=passed`；測試案例清單來源都是 `platform` |
| `release` | 版本 A、B 各自 部署測試 → QA → 發布預覽 → 申請（owner 自動通過，`dsl_only`）→ 正式部署成功，核對部署（第一次沒有備份、第二次起有）、應用正式版本、稽核（`release.requested`、`release.owner_auto_approved`、`release.deploying`、`release.deployed`；owner 自動通過時沒有 `release.approved` 稽核）、站內通知；版本 C 健康檢查失敗 → 部署 `failed`＋`auto_rollback` 部署回到 B、稽核與通知；手動回復到 A（預覽、`triggered_by=user`、有備份、B 的申請改 `rolled_back`、稽核 `production_rollback_requested`／`production_rolled_back`／`release.rolled_back`） |

結束碼：0 通過（略過的段落不算失敗）；1 有段落失敗；2 環境不完整（沒設總旗標、旗標啟用了但缺設定、Docker／image／volume 不可用、版本數不足）。**不涵蓋**：資料庫層細節與瀏覽器畫面；QA 結束後 `app_<code>_qa` schema 與角色是否清乾淨、備份檔是否真的存在，腳本讀不到資料庫與備份目錄，請照 `PHASE_5_REPORT.md` 的指令人工確認。通過只代表機制運作。

這支腳本不在 `make lint` 範圍內；改動後手動檢查：`cd apps/api && uv run ruff check ../../scripts/phase5-smoke.py && uv run ruff format --check ../../scripts/phase5-smoke.py && uv run mypy ../../scripts/phase5-smoke.py`。

## Migration

```bash
cd apps/api
DATABASE_URL=postgresql+asyncpg://... uv run alembic -c ../../database/alembic.ini \
  revision --autogenerate --rev-id 0032 -m "說明"
```

目前最新是 `0031`（鏈為 `0001`～`0007` → `0009` → `0011`～`0016` → `0010` → `0017` → `0018` → `0019` → `0020` → `0021` → `0022` → `0023` → `0024` → `0025` → `0026` → `0027` → `0028` → `0029` → `0030` → `0031`；`0010` 沿用先前保留的編號；`0008` 未使用（原本保留給 #69，#69 的 event_outbox 最後接在 main 之後編為 `0019`）；Phase 7 的四個 migration 整合時重編為 `0013`～`0016`；`0020` 是外部連線 #61、`0021` 是知識庫 #70、`0022` 是自動化流程 #62、`0023` 是通知 #63、`0024` 是資安掃描閘門 #74、`0025` 是應用正式環境 #139、`0026` 是發布申請 #77、`0027` 是 QA 執行 #75、`0028` 是 runtime 寫事件 outbox 的權限與 RLS #68、`0029` 是應用 API 金鑰與呼叫紀錄 #67、`0030` 是 Workflow Agent 的流程草稿欄位 #72、`0031` 是發布觀察期與異常通知待寄清單 #60），下一個用 `0032`，`down_revision` 接 `0031`。檢查產出的內容、把檔名改成英文 slug，更新 `docs/ERD.md`。應用啟動不會執行 migration。

## 外部連線本機設定與 rekey 指令（#61）

「自動化中心 › API 整合」的憑證用 `INTEGRATIONS_ENCRYPTION_KEY` 加密；本機要使用這個功能，先產生金鑰寫進 `.env`
（不設定時 API 回 503，頁面提示要設定金鑰）：

```bash
python -c "import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode())"   # → INTEGRATIONS_ENCRYPTION_KEY
python -c "import secrets;print(secrets.token_urlsafe(48))"                                      # → INTERNAL_SERVICE_SECRET（n8n 取憑證的簽章金鑰，選填）
```

`INTEGRATIONS_TEST_TIMEOUT_SECONDS`（預設 5）與 `INTEGRATIONS_BLOCKED_HOSTS`（測試連線禁止的主機名稱）見 `.env.example`。
開發環境的測試連線連不到 `localhost`、`postgres` 等平台內部服務（SSRF 規則，見 `SECURITY.md`）。

**換金鑰**（完整 SOP 見 `SECURITY.md`「外部連線憑證」）：新金鑰設成 `INTEGRATIONS_ENCRYPTION_KEY`、舊金鑰移到
`INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS`、重啟後執行：

```bash
cd apps/api
uv run python ../../scripts/integrations-rekey.py --dry-run     # 只計數，不寫入
uv run python ../../scripts/integrations-rekey.py               # 可加 --batch-size 100；可重複執行
```

腳本讀 `DATABASE_URL`、`INTEGRATIONS_ENCRYPTION_KEY`、`INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS`（環境變數，不讀 `.env` 檔、
不印出金鑰），輸出 `total= rekeyed= skipped= failed=`，有解不開的列另印 `failed_id=`。
結束碼：0 全部完成；1 有列解不開（其餘列仍已處理）；2 設定錯誤。

## CI

`.github/workflows/ci.yml`，PR 與 push `main` 時執行：

| job | 內容 |
|---|---|
| frontend | install、lint、typecheck、test、build |
| backend | ruff（api、database、integrations/llm、integrations/git、application-dsl、generator/code、runtime/sandbox、agent-engine、worker）、mypy（三組）、`alembic upgrade head`、`alembic check`、seed 兩次比對、pytest（含真實 PostgreSQL／Redis；testpaths 含 agent-engine、worker、application-dsl、generator/code、runtime/sandbox） |
| e2e | 跨服務 Playwright E2E（P5-g #71）：api、worker（`AI_PROVIDER=demo`）、web 直接在 runner 上啟動，跑登入、建 Project、工作區送需求、列表頁，不連真模型 |
| templates | `make test-templates`：把渲染出的 api／page 程式碼服務真的裝起來跑 ruff／mypy／pytest 與 eslint／tsc／vitest（P4-b #49） |
| infrastructure | `scripts/check-compose.sh`（含 sandbox-worker 加固、監控服務與解耦、主機 port 不重複檢查）、`scripts/check-monitoring.sh`（promtool、amtool、loki、儀表板 JSON）、gitleaks、pip-audit（排除 pillow 的 CVE-2026-137940，理由與解除條件見 `SECURITY.md`） |

另有獨立的 **restore-drill** job（#46）：build api image、以 compose 啟 PostgreSQL／Redis、migrate＋seed（最小資料集）、ops-worker 真的跑一次 pg_dump，再執行 `infrastructure/deployment/restore-drill.sh`（臨時 PostgreSQL 還原並比對資料表數與每表筆數），報告寫進 job summary。這是必跑流程中唯一會 build Docker image、啟動 compose、執行 pg_dump 的地方；其他 job 都不會，也不會跑 `scripts/ai-smoke.py` 與 `scripts/code-service-smoke.py`。

另有手動觸發的 `.github/workflows/loadtest.yml`（`workflow_dispatch`，不在必跑流程）：壓力測試與資安複檢，會 build image 並啟動 compose，見 [`OPERATIONS.md`](OPERATIONS.md)。

CI 不跑 `scripts/ai-smoke.py`、`scripts/phase6-smoke.py`。**平台節點套件（`integrations/n8n/nodes`）沒有 CI job**：它的 lint、build、Jest 目前只在本機執行；建議在 `.github/workflows/ci.yml` 加一個 job（`npm ci && npm run lint && npm run build && npm test`，可加 `npm audit --omit=dev`），見 `PHASE_6_REPORT.md`。

> 截至 2026-12-26，CI 已在 GitHub 上實際執行：main 的 push（`d3d1ee8`，P4-g 第二部分）六個 job（backend、infrastructure、e2e、restore-drill、frontend、templates）全部通過。Phase 0～2 期間因 GitHub 帳單問題整個沒有啟動的歷史見 `PHASE_0_REPORT.md`、`PHASE_2_REPORT.md`。

## 分支與派工（ADR-0007）

只有 `main` 與短命的 issue 分支；每張 issue 一個 PR，CI 綠燈後 squash 合併，發布用 git tag。不直接 push `main`。開單規則見 `docs/agents/issue-tracker.md`。

## 常見問題

README 的「常見問題」涵蓋密碼、port、migration、503 等。另外：

**`/health/ready` 的 database 失敗，但 postgres 是 healthy**
多半是 `.env` 改過密碼而舊 volume 還是舊密碼。

**主機上跑 `make migrate-local` 認證失敗**
`.env` 的 `DATABASE_URL` 裡的密碼沒有跟 `POSTGRES_PASSWORD` 一起改。

**`alembic check` 失敗**
model 改了但沒有新增 migration。

**AI 任務一直停在「排隊中」／`queued`**
worker 沒有啟動（`make ps` 看 `worker` 是不是 healthy；`docker compose logs worker`），或同時執行已達 `AI_MAX_CONCURRENT_TASKS`（任務的 `queue_position` 會顯示第幾位）。

**任務失敗（`detail_code` 為 `AI_PROVIDER_NOT_CONFIGURED`，畫面顯示「供應商暫時不可用」）／模型管理頁顯示「未設定」**
`.env` 沒有 `ANTHROPIC_API_KEY`，或設了之後沒有重新 `make up`（api 與 worker 都要重啟才會讀到）。

**任務卡在 `running` 很久，取消沒反應**
worker 可能已經掛了：取消旗標要由 worker 處理。用 AI Agent 中心的「人工接管」收尾（需要 `ai.tasks.manage`），再重新送出需求。

**SSE 連線 401**
ticket 只有 60 秒、只能用一次；前端斷線會自動換新 ticket 重連。自己用 curl 測時，每次連線都要先 `POST /api/v1/ai/events/ticket`。
