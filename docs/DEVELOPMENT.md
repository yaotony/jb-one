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
| PostgreSQL 18＋pgvector | compose 的 `postgres` 已是 `pgvector/pgvector:0.8.7-pg18-trixie`，CI 也用它 | 在主機直接跑後端測試或 migration 時，資料庫**一定要裝 pgvector**（migration `0020` 會 `CREATE EXTENSION vector`），見下方「臨時 PostgreSQL」 |

## 啟動

```bash
cp .env.example .env   # 改密碼：POSTGRES_PASSWORD、REDIS_PASSWORD（DATABASE_URL、REDIS_URL 裡同一組）、RUNTIME_DB_PASSWORD、RUNTIME_ADMIN_DB_PASSWORD
make up                # docker compose up -d --build：postgres、redis、api、worker、sandbox-worker、ops-worker、event-dispatcher、n8n（含一次性的 n8n-db-init、n8n-nodes-build、n8n-import）、web、gitea、registry（COMPOSE_PROFILES=monitoring 時連監控元件）
make migrate           # alembic upgrade head（用 migrate 服務；只有它拿得到 RUNTIME_* 密碼）
make seed              # 冪等 seed（含 12 個 Agent；有設定 SEED_ADMIN_* 時建立初始 System Admin）
curl -s http://127.0.0.1:8000/health/ready
```

| 服務 | 主機位址 | 說明 |
|---|---|---|
| api | `127.0.0.1:8000` | FastAPI |
| worker | 無 | Celery worker（queue `agents`），執行 AI 任務；沒有對外 port |
| ops-worker | 無 | Celery worker（queue `ops`）＋內嵌 beat：每日資料庫備份（#46）、偵測任務卡住與熔斷、產生告警規則檔（#48），見 `docs/OPERATIONS.md`；只能一個實例 |
| web | `127.0.0.1:3000` | Next.js |
| postgres | `127.0.0.1:5432` | 只在開發 override 綁本機 |
| redis | `127.0.0.1:6379` | 只在開發 override 綁本機 |
| gitea | `127.0.0.1:3001` | 內部 Gitea（應用 repo）；首次啟動要設定管理 token，見下方 |
| registry | `127.0.0.1:5001` | 內部 image registry（Phase 4 的 build 才會用到） |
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
| `VOYAGE_API_KEY` | 空 | 知識庫 embedding 的供應商 key（Voyage AI，ADR-0015）；只有 Gateway 讀；沒設時知識文件處理失敗並標示原因 |
| `OPENAI_API_KEY`、`OPENAI_BASE_URL` | 空 | `AI_EMBEDDING_PROVIDER=openai` 時的 embedding key 與選填相容端點（#115）；只有 Gateway 讀，對話仍只有 Anthropic |
| `AI_EMBEDDING_PROVIDER`、`AI_EMBEDDING_MODEL`、`AI_EMBEDDING_DIMENSIONS`、`AI_EMBEDDING_MAX_BATCH` | `voyage`（或 `openai`）、空（依供應商：`voyage-3.5`／`text-embedding-3-small`）、1024、64 | **維度要和資料庫 `vector(N)` 一致**：`make migrate` 跑 0020 時取這個值，之後改維度要新 migration 並重新處理全部文件 |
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

**只有 `migrate` 服務拿得到這兩個變數**（api、worker 都沒有），所以 `make migrate` 改成 `docker compose run --rm migrate`（compose profile `tools`，不隨 `make up` 啟動；開發時掛載原始碼，與 api 同一個 image）。改密碼後重跑 `make migrate` 即可。不用 docker 時，`make migrate-local` 直接讀目前 shell 的環境變數。

### 匯入範例 DSL（P3-b #81）

在還沒有 Agent 產生版本之前，可以把套件內附的範例 DSL（預設 `it_request`）匯入成某個 Project 的應用版本，用來看應用程式中心：

```bash
make import-example-dsl PROJECT_ID=<project uuid>          # 在 api container 執行
make import-example-dsl-local PROJECT_ID=<project uuid>     # 在主機執行（需要 DATABASE_URL）
# 已建立 it_request_a1b2c3 v1（app_versions.id=...）
```

腳本會把範例的 `app.code` 改成該應用的代碼、經 `jb_one_dsl.validate` 驗證後建立下一個版本；DSL 不合格時印出每個錯誤的路徑與說明並以 1 結束。進階參數：`--example <名稱>`、`--created-by <員工編號>`、`--change-summary <文字>`（直接執行 `database/seeds/import_example_dsl.py`）。匯入後用 `GET /api/v1/app-versions/{id}`（輸出的 `app_versions.id`）或應用程式中心的「版本」分頁查看 DSL 原文。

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
| `SEED_DEMO_FLOW_PROJECT_ID`、`SEED_DEMO_FLOW_SMTP_CONNECTION_ID` | 空 | seed 把示範流程（文件確認通知 Project Owner）以草稿寫進這個 Project，並取代流程裡的 SMTP 連線佔位字串 |

進階變數（程式讀得到，但 `.env.example` 與 compose 都沒有列，要用就自己加進 `environment`）：`INTERNAL_SIGNATURE_MAX_SKEW_SECONDS`（內部簽章允許的時間差，預設 300）、`N8N_PROXY_TICKET_TTL_SECONDS`、`N8N_PROXY_TIMEOUT_SECONDS`（編輯器代理的 ticket 有效秒數與上游逾時）、`ANTHROPIC_BASE_URL`、`VOYAGE_BASE_URL`，以及各功能的 Redis key 前綴（`AUTOMATION_REDIS_KEY_PREFIX`、`INTEGRATIONS_REDIS_KEY_PREFIX`、`SSE_REDIS_KEY_PREFIX`）。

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

完整清單與說明在 `.env.example`；後端的必填與預設值見 `apps/api/README.md`，Gateway 的見 `integrations/llm/README.md`，worker 的見 `apps/worker/README.md`。新增變數要同步更新 `.env.example` 與 `docker-compose.yml`（api 與 worker 共用同一組 `environment` anchor）。前端的 `NEXT_PUBLIC_API_URL` 在 build 時寫死。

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
| codegen | `apps/generator/code` | `../generator/code` | `mypy ../../integrations/llm ../../integrations/git ../../packages/application-dsl ../generator/code ../runtime/sandbox ../agent-engine ../worker` | `../generator/code/tests`（快速測試）；`make test-templates`（工具鏈） |
| sandbox | `apps/runtime/sandbox` | `../runtime/sandbox` | 同上 | `../runtime/sandbox/tests`；Docker 真實流程用 `scripts/code-service-smoke.py` |

（上表 mypy 欄的「同上」就是這一條：`mypy ../../integrations/llm ../../integrations/git ../../packages/application-dsl ../generator/code ../runtime/sandbox ../agent-engine ../worker`。）

```bash
make lint    # 上表的 ruff check、ruff format --check、三組 mypy
make test    # pytest（api tests ＋ agent-engine tests ＋ worker tests，設定在 apps/api/pyproject.toml 的 testpaths）
make format  # ruff format＋ruff check --fix（同樣的範圍）
```

各套件有自己的 `pyproject.toml` 與 ruff 設定（行寬 100；agent-engine 等另外忽略全形標點規則 RUF001～003），ruff 依檔案所在位置找最近的設定。`scripts/` 不在 lint 範圍內（`ai-smoke.py` 目前也有 E501 行寬違規；`phase6-smoke.py` 另外手動檢查過，指令見下方 phase6-smoke）。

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

沒有 docker 或不想動 compose 的資料時，可以在 scratchpad 起一個臨時資料庫與假 Redis。**資料庫必須有 pgvector**（migration `0020` 起會 `CREATE EXTENSION vector`，沒裝 migration 會失敗）：compose 與 CI 用的 `pgvector/pgvector:0.8.7-pg18-trixie` 已內建；臨時資料庫在 macOS 用 Homebrew 的 `postgresql@18` 加 `brew install pgvector`（HNSW 索引與 `hnsw.iterative_scan` 需要 pgvector 0.8 以上）。以下步驟實測過：後端測試全部通過（`uv run --frozen pytest -q -rs`）。

```bash
export PATH=/opt/homebrew/opt/postgresql@18/bin:$PATH   # 需要 pgvector：brew install pgvector
SCRATCH=$(mktemp -d)            # 用完整個刪掉即可，不碰任何專案資料

# 1. 臨時 PostgreSQL（CI 用 pg18＋pgvector；migration 0020 起會 `CREATE EXTENSION vector`，臨時資料庫也要裝 pgvector）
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

### code-service-smoke：Docker Sandbox 的真實流程（P4-c #51）

`scripts/code-service-smoke.py` 對**本機 compose 的 Gitea 與主機 Docker** 跑一次真的建置：用平台模板渲染一個服務 → 在 Gitea 建臨時 repo（`smoke_<隨機>`，含 main 分支保護與 Agent token）→ 推到分支 → 用 `DockerSandboxRunner`（與 sandbox-worker 同一份程式，只用 Agent token）建 image、跑全部檢查 → 回報 Gitea 狀態檢查 → 印出每項結果。**CI 不跑**，owner 驗收時手動執行；必須設 `JB_ONE_CODE_SERVICE_SMOKE=1`，沒設就直接結束。

```bash
make up && make sandbox-images          # Gitea 與 base image；GITEA_ADMIN_TOKEN 見「Gitea 首次設定」
cd apps/api
JB_ONE_CODE_SERVICE_SMOKE=1 GITEA_URL=http://127.0.0.1:3001 GITEA_ADMIN_TOKEN=<管理 token> \
  uv run --frozen python ../../scripts/code-service-smoke.py --kind api      # 或 --kind page
# 只驗證 Docker 那一段（不連 Gitea，用記憶體假 repo）
JB_ONE_CODE_SERVICE_SMOKE=1 uv run --frozen python ../../scripts/code-service-smoke.py --fake-git
```

| 選項 | 說明 |
|---|---|
| `--kind api`／`page` | 服務種類（預設 api） |
| `--fake-git` | 不連 Gitea，用 `FakeGitClient` |
| `--verbose` | 即時印出建置日誌 |

結束碼：0 全部通過、1 有檢查失敗、2 環境不完整（沒設旗標、缺 Gitea 設定、Docker 或 base image 不可用）。Sandbox 設定（`SANDBOX_*`）照環境變數讀，預設值同 `.env.example`。臨時 repo 留在 Gitea，不需要時到網頁刪除。

### ai-smoke：用真模型手動驗證

`scripts/ai-smoke.py` 對「已啟動的本機 api＋worker」走一次「幫我建一套設備管理系統」並印出文件路徑、Token 與成本。**CI 不跑；真實模式會呼叫 Anthropic、花錢**，由 owner 或有授權的人手動執行。

```bash
# 先確認參數與輸出格式（不連網路、不需要 key；用假 Provider 在程序內跑 Requirement Agent）
cd apps/api && uv run --frozen python ../../scripts/ai-smoke.py --dry-run

# 真實模式：api 與 worker 已啟動、.env 已設 ANTHROPIC_API_KEY（由伺服器端讀，腳本不碰它）
cd apps/api
set -a; source ../../.env; set +a        # 或改用 --env-file ../../.env（腳本只取登入帳密與位址）
uv run --frozen python ../../scripts/ai-smoke.py
```

| 選項 | 說明 |
|---|---|
| `--dry-run` | 假 Provider、記憶體 runtime，不連 API、資料庫、Redis |
| `--request "…"` | 換需求（預設「幫我建一套設備管理系統」） |
| `--base-url` | api 位址；預設 `AI_SMOKE_BASE_URL`，再不然 `http://127.0.0.1:${API_HOST_PORT:-8000}` |
| `--env-file PATH` | 指向 `.env`；只讀 `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`、`AI_SMOKE_BASE_URL`、`API_HOST_PORT`，已存在的環境變數優先，不印出也不寫出內容 |
| `--output-dir DIR` | 文件輸出目錄（預設在系統暫存目錄建新資料夾） |
| `--timeout 秒` | 整體逾時（預設 900） |
| `--auto-reply`、`--max-replies N` | Agent 回問釐清問題時自動回覆的內容與次數上限（預設 2 次；0＝遇到回問就停止） |
| `--archive-project` | 結束後封存這次建立的 Project（預設保留，方便在畫面上看） |
| `--json` | 最後多印一行 JSON 摘要 |

真實模式的步驟：以 `SEED_ADMIN_*` 登入 → `GET /ai/providers` 確認伺服器已設定 key → 建 Project → `POST /ai/generate` → `POST /ai/events/ticket` 換 ticket 訂閱任務 SSE 直到結束（自動回覆釐清問題）→ 把五份 Markdown 與 `REQUIREMENTS.json` 存到輸出目錄 → 印 Token 與成本。結束碼：0 成功（且有 5 份以上文件）、1 失敗、2 參數或設定錯誤、3 逾時或等待回覆未回覆。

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
| `notify` | 確認文件 → outbox 事件 → event-dispatcher 投遞 → n8n 執行示範流程 → 回報執行結果；請人工確認 Project Owner 收到通知 | `make up` 全部服務（含 `n8n`、`event-dispatcher`）、`.env` 的 `N8N_API_KEY` 已建立、`N8N_WEBHOOK_URL` 沒被清空、自動化中心已有 smtp 連線且**允許該 Project**；`--project-id` 的 Project 要有**草稿**規格文件（先跑 `ai-smoke.py`，它會印出 Project ID，且預設保留 Project）；要避免打擾真人，伺服器設 `NOTIFICATIONS_REDIRECT_TO`；有真 SMTP 才收得到信 |
| `knowledge` | 上傳知識文件 → worker 切段與 embedding → 檢索命中 → 需求分析的文件與 `citations` 引用這份文件 | api 與 worker 都有 `VOYAGE_API_KEY`、`ANTHROPIC_API_KEY`；worker 在跑；`KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS` 沒有封鎖 `--classification`（預設 `internal`）；會花錢（一份文件的 embedding 加一次需求分析，金額以腳本結尾印出的成本為準） |

`notify` 的選項：`--project-id`（必填）、`--smtp-connection-id`（Project 還沒有示範流程時必填，腳本用 `integrations/n8n/workflows/jb-one-spec-confirmed-notify.json` 建立並啟用）、`--flow-name`、`--timeout`（等 n8n 執行結果，預設 180 秒）、`--keep-flow`（預設跑完會停用本次啟用的流程、刪除本次建立的流程）。`knowledge` 的選項：`--file`／`--title`（預設內建的差旅費用範例，不含個資）、`--classification`、`--query`（檢索用的問題）、`--request`（需求，要和文件內容相關）、`--embed-timeout`、`--timeout`、`--max-replies`、`--keep`（預設跑完刪除測試用的知識文件並封存 Project）。

結束碼：0 通過；1 失敗（流程執行失敗、文件處理失敗、任務成功但沒有引用上傳的文件）；2 參數、設定或前置條件不足；3 逾時（不代表一定失敗，印出的提示列出該查哪裡）。通過**只代表機制運作**：通知信有沒有真的寄到、引用是否貼切，腳本無法判斷，要人工確認。

這支腳本不在 `make lint` 範圍內；改動後手動檢查：`cd apps/api && uv run ruff check ../../scripts/phase6-smoke.py && uv run ruff format --check ../../scripts/phase6-smoke.py && uv run mypy ../../scripts/phase6-smoke.py`。

## Migration

```bash
cd apps/api
DATABASE_URL=postgresql+asyncpg://... uv run alembic -c ../../database/alembic.ini \
  revision --autogenerate --rev-id 0023 -m "說明"
```

目前最新是 `0022`（鏈為 `0009` → `0011`～`0016` → `0010` → `0017` → `0018` → `0019` → `0020` → `0021` → `0022`；`0010` 沿用先前保留的編號（#81）、`0008` 未使用；Phase 7 的四個 migration 整合時重編為 `0013`～`0016`，Phase 6 從 `0018` 起編），下一個用 `0023`，`down_revision` 接 `0022`。檢查產出的內容、把檔名改成英文 slug，更新 `docs/ERD.md`。應用啟動不會執行 migration。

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
| templates | `make test-templates`：把渲染出的 api／page 程式碼服務真的裝起來跑 ruff／mypy／pytest 與 eslint／tsc／vitest（P4-b #49） |
| infrastructure | `scripts/check-compose.sh`（含 sandbox-worker 加固、監控服務與解耦、主機 port 不重複檢查）、`scripts/check-monitoring.sh`（promtool、amtool、loki、儀表板 JSON）、gitleaks、pip-audit（排除 pillow 的 CVE-2026-137940，理由與解除條件見 `SECURITY.md`） |

另有獨立的 **restore-drill** job（#46）：build api image、以 compose 啟 PostgreSQL／Redis、migrate＋seed（最小資料集）、ops-worker 真的跑一次 pg_dump，再執行 `infrastructure/deployment/restore-drill.sh`（臨時 PostgreSQL 還原並比對資料表數與每表筆數），報告寫進 job summary。這是必跑流程中唯一會 build Docker image、啟動 compose、執行 pg_dump 的地方；其他 job 都不會，也不會跑 `scripts/ai-smoke.py` 與 `scripts/code-service-smoke.py`。

另有手動觸發的 `.github/workflows/loadtest.yml`（`workflow_dispatch`，不在必跑流程）：壓力測試與資安複檢，會 build image 並啟動 compose，見 [`OPERATIONS.md`](OPERATIONS.md)。

CI 不跑 `scripts/ai-smoke.py`、`scripts/phase6-smoke.py`。**平台節點套件（`integrations/n8n/nodes`）沒有 CI job**：它的 lint、build、Jest 目前只在本機執行；建議在 `.github/workflows/ci.yml` 加一個 job（`npm ci && npm run lint && npm run build && npm test`，可加 `npm audit --omit=dev`），見 `PHASE_6_REPORT.md`。

> 截至 2026-12-25，三個 job 都因 GitHub 帳單問題沒有啟動，見 `PHASE_0_REPORT.md`、`PHASE_2_REPORT.md`。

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
