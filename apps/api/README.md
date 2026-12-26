# apps/api

AI Enterprise Builder 平台後端：Python 3.13、FastAPI、Pydantic 2、SQLAlchemy 2 async（asyncpg）、Alembic、redis-py（asyncio）、structlog。套件管理用 uv（`uv.lock` 已提交）。

## 結構

```
app/
  main.py            create_app() 應用工廠（uvicorn app.main:create_app --factory）
  api/health.py      /health、/health/live、/health/ready
  api/metrics.py     GET /metrics（Prometheus；來源網段＋bearer token，不在 OpenAPI，#45）
  api/v1/            /api/v1 業務 API（auth.py：登入、refresh、登出、me、改密碼；sso.py：Entra ID SSO）
  api/deps.py        get_current_user、require_permissions（權限檢查 dependency）
  core/config.py     Pydantic Settings，缺必填環境變數時啟動失敗並列出變數名
  core/permissions.py 權限碼與七個內建角色的權限對應（唯一定義處，seed 依此寫入）
  core/security.py   Argon2id 密碼雜湊、JWT access token、refresh token 雜湊
  core/crypto.py     SecretCipher：平台內秘密（應用 repo 的 Agent token）的 Fernet 加密
  core/database.py   async engine／session
  core/redis.py      RedisManager（ping／set／get／delete／expire／ttl）
  core/errors.py     統一錯誤格式
  core/logging.py    JSON 結構化日誌（stdout）
  core/metrics.py    HTTP 指標、指標端點存取規則（MetricsAccess）、多程序 registry
  middleware/        Request ID 與存取日誌
  models/            ORM model（Alembic 依此比對）
  schemas/           回應 schema
  services/          商業邏輯（auth、sso、oidc provider、audit 稽核寫入、rate_limit、health、
                     applications：Application 建立、可見性與應用 repo 建立）
tests/               pytest（httpx AsyncClient 對 ASGI app 發請求）
```

## 環境變數

| 變數 | 必填 | 說明 |
|---|---|---|
| `DATABASE_URL` | 是 | `postgresql+asyncpg://user:pass@host:5432/db` |
| `REDIS_URL` | 是 | `redis://:pass@host:6379/0` |
| `APP_ENV` | 否 | `development`（預設）／`test`／`staging`／`production`；production 會關閉 `/docs` |
| `APP_VERSION` | 否 | 顯示在 `/health`，預設 `0.1.0` |
| `LOG_LEVEL` | 否 | 預設 `INFO` |
| `HEALTH_CHECK_TIMEOUT_SECONDS` | 否 | 每項依賴檢查逾時秒數，預設 2 |
| `DATABASE_POOL_SIZE` | 否 | 每個 api 程序的常駐資料庫連線數，程式碼預設 5、compose 預設 20（1～200） |
| `DATABASE_MAX_OVERFLOW` | 否 | 尖峰時額外連線數，程式碼預設 10、compose 預設 20（0～200）；總連線數 ≈ （兩者相加）× api 程序數，不可超過 PostgreSQL `max_connections` |
| `CORS_ORIGINS` | 否 | 允許的前端 origin，逗號分隔，預設 `http://localhost:3000,http://127.0.0.1:3000`；不可用 `*` |
| `JWT_SECRET` | staging／production 必填 | access token 簽章金鑰，至少 32 字元；development／test 未設定時每次啟動隨機產生 |
| `JWT_ALGORITHM` | 否 | `HS256`（預設）／`HS384`／`HS512` |
| `JWT_ISSUER` | 否 | 預設 `jb-one` |
| `SECRETS_ENCRYPTION_KEY` | staging／production 必填 | 加密平台內秘密（應用 repo 的 Agent token）的金鑰，至少 32 字元，api 與 worker 要同一把；development／test 未設定時每次啟動隨機產生（`app/core/crypto.py`） |
| `ACCESS_TOKEN_TTL_SECONDS` | 否 | access token 有效秒數，預設 900（15 分鐘） |
| `REFRESH_TOKEN_TTL_SECONDS` | 否 | refresh token 有效秒數，預設 1209600（14 天） |
| `AUTH_COOKIE_NAME` | 否 | refresh token cookie 名稱，預設 `jb_one_refresh` |
| `AUTH_COOKIE_SECURE` | 否 | cookie 是否只在 HTTPS 傳送，預設 `true` |
| `AUTH_COOKIE_SAMESITE` | 否 | `strict`（預設）／`lax` |
| `AUTH_COOKIE_PATH` | 否 | 預設 `/api/v1/auth`（cookie 只送到登入相關端點） |
| `RATE_LIMIT_KEY_PREFIX` | 否 | Redis 計數 key 前綴，預設 `jb-one:ratelimit` |
| `LOGIN_RATE_LIMIT_IP_MAX` | 否 | 每個 IP 在視窗內最多登入嘗試次數，預設 30 |
| `LOGIN_RATE_LIMIT_ACCOUNT_MAX` | 否 | 每個帳號連續失敗幾次後回 429，預設 5（登入成功歸零） |
| `LOGIN_RATE_LIMIT_WINDOW_SECONDS` | 否 | 登入計數視窗秒數，預設 900 |
| `REFRESH_RATE_LIMIT_IP_MAX` | 否 | 每個 IP 在視窗內最多 refresh 次數，預設 60 |
| `REFRESH_RATE_LIMIT_ACCOUNT_MAX` | 否 | 每個帳號在視窗內最多 refresh 次數，預設 30 |
| `REFRESH_RATE_LIMIT_WINDOW_SECONDS` | 否 | refresh 計數視窗秒數，預設 300 |
| `SSO_ENABLED` | 否 | 預設 `false`；`false` 時 `/api/v1/auth/sso/*` 回 404（`SSO_DISABLED`） |
| `ENTRA_TENANT_ID` | SSO 啟用時必填 | Entra 目錄（tenant）ID，必須是 GUID（只接受這個 tenant 的使用者） |
| `ENTRA_CLIENT_ID` | SSO 啟用時必填 | 應用程式（client）ID，也是 ID Token 的 audience |
| `ENTRA_CLIENT_SECRET` | SSO 啟用時必填 | 用戶端密碼 |
| `SSO_REDIRECT_URI` | SSO 啟用時必填 | 應用程式註冊的 Web redirect URI，指向 `/api/v1/auth/sso/callback` |
| `FRONTEND_URL` | 否 | SSO 完成或失敗後導回的前端網址，預設 `http://localhost:3000`，結尾不加 `/` |
| `ENTRA_AUTHORITY_HOST` | 否 | 預設 `https://login.microsoftonline.com` |
| `SSO_STATE_TTL_SECONDS` | 否 | state／nonce／PKCE verifier 在 Redis 的有效秒數，預設 600 |
| `SSO_METADATA_CACHE_TTL_SECONDS` | 否 | discovery 文件與 JWKS 在 Redis 的快取秒數，預設 3600 |
| `SSO_HTTP_TIMEOUT_SECONDS` | 否 | 呼叫 Entra 的逾時秒數，預設 10 |
| `SSO_REDIS_KEY_PREFIX` | 否 | SSO 在 Redis 的 key 前綴，預設 `jb-one:sso` |
| `SSO_RATE_LIMIT_IP_MAX` | 否 | SSO 端點每個 IP 在視窗內最多次數，預設 30 |
| `SSO_RATE_LIMIT_WINDOW_SECONDS` | 否 | SSO 計數視窗秒數，預設 900 |
| `METRICS_TOKEN` | 否 | Prometheus 抓 `/metrics` 用的 bearer token，至少 16 字元；未設定時 `/metrics` 一律 403（prod compose 必填） |
| `METRICS_ALLOWED_CIDRS` | 否 | 允許抓 `/metrics` 的來源網段（CIDR，逗號分隔），預設 `127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7` |
| `N8N_WEBHOOK_URL` | 否 | 平台事件 webhook（#69）；未設定時投遞程序不投遞、事件留在 outbox |
| `N8N_WEBHOOK_SECRET` | 設了 `N8N_WEBHOOK_URL` 時必填 | 事件 HMAC-SHA256 簽章金鑰，至少 32 字元 |
| `N8N_INTERNAL_URL` | 否 | n8n 內部位址（編輯器反向代理的目的地），預設 `http://n8n:5678` |
| `N8N_API_KEY` | 否 | 平台呼叫 n8n REST API 的 key（P6-b 起使用） |
| `N8N_PROXY_TICKET_TTL_SECONDS`、`N8N_PROXY_SESSION_TTL_SECONDS`、`N8N_PROXY_TIMEOUT_SECONDS` | 否 | 編輯器代理的一次性 ticket（預設 60 秒）、session cookie（預設 3600 秒）、轉發逾時（預設 60 秒） |
| `AUTOMATION_DELIVERY_*`、`AUTOMATION_RETRY_*`、`AUTOMATION_ALERT_*` | 否 | 投遞程序（`python -m jb_one_worker.dispatcher`）的間隔、批次、逾時、退避與告警門檻，說明見 `.env.example` |
| `ANTHROPIC_API_KEY`、`AI_*` 等 | 否 | AI Gateway 設定，由 `integrations/llm` 的 `GatewaySettings` 讀取（不在 `app/core/config.py`）；完整清單與說明見根目錄 `.env.example` 的「AI Gateway」段落 |
| `GITEA_URL`、`GITEA_ADMIN_TOKEN`、`GITEA_*` | 否 | 內部 Gitea 設定，由 `integrations/git` 的 `GiteaSettings` 讀取；兩者沒設定時建立 Project 不建應用 repo（記為待重試）。見 `integrations/git/README.md`、`.env.example` 的「內部 Gitea」段落 |

初始 System Admin 的 `SEED_ADMIN_*` 只有 seed 使用，見 `database/README.md`。

## 回應格式

成功：`{"success": true, "data": {...}, "meta": {}}`
失敗：`{"success": false, "error": {"code": "...", "message": "...", "details": [...]}}`

| 情境 | HTTP | code |
|---|---|---|
| 請求驗證失敗 | 422 | `VALIDATION_ERROR`（details 列出 loc／msg／type，不回傳輸入值） |
| 未登入、token 無效或過期 | 401 | `UNAUTHORIZED`（帶 `WWW-Authenticate: Bearer`） |
| 帳號或密碼錯誤（含帳號不存在、停用、不允許帳密登入） | 401 | `INVALID_CREDENTIALS` |
| 修改密碼時目前密碼錯誤 | 400 | `INVALID_CURRENT_PASSWORD` |
| 沒有權限 | 403 | `FORBIDDEN` |
| 登入／refresh 太頻繁 | 429 | `RATE_LIMITED`（帶 `Retry-After`） |
| 未知路徑 | 404 | `NOT_FOUND` |
| 方法不允許 | 405 | `METHOD_NOT_ALLOWED` |
| 依賴不可用（/health、/health/ready） | 503 | `SERVICE_UNAVAILABLE`（details 是每項檢查結果） |
| 未預期例外 | 500 | `INTERNAL_ERROR`（不含 stack trace，完整錯誤只寫在伺服器日誌） |

每個回應都有 `X-Request-ID` header：請求帶了合法值（英數與 `._:-`，最長 128）就沿用，否則產生 UUID。

## 登入與權限

| 方法 | 路徑 | 說明 |
|---|---|---|
| POST | `/api/v1/auth/login` | `{"identifier": 員工編號或 email, "password": ...}`；回 access token，refresh token 設在 httpOnly cookie |
| POST | `/api/v1/auth/refresh` | 讀 cookie 的 refresh token，回新 access token 並輪替 refresh token |
| POST | `/api/v1/auth/logout` | 撤銷目前 refresh token、清 cookie（沒有 cookie 也回 200） |
| GET | `/api/v1/auth/me` | 基本資料、部門、角色、權限碼（需要 access token） |
| POST | `/api/v1/auth/change-password` | `{"current_password", "new_password"}`（新密碼 12～128 字元）；成功後撤銷其他裝置的登入 |

- access token：JWT（HS256），含 `sub`（user id）、`roles`、`exp`，預設 15 分鐘；前端放記憶體，以 `Authorization: Bearer` 傳送。
- refresh token：384 bits 隨機字串，資料庫只存 SHA-256。每次 refresh 輪替；已輪替的舊 token 被重用時，沿 `replaced_by` 撤銷整條鏈並回 401。
- 端點宣告權限：`Depends(require_permissions("users.read"))`；需要使用者本身時用 `CurrentUserDep`（`app/api/deps.py`）。權限每次請求從資料庫讀取，角色異動立即生效。
- 稽核：`AuditRecorder.record(action, resource_type, resource_id, details)`（dependency `get_audit_recorder`）自動帶 user_id、IP、request_id；details 會移除名稱含 password／token／secret 的欄位。目前寫入的事件：`auth.login.succeeded`、`auth.login.failed`、`auth.login.rate_limited`、`auth.logout`、`auth.refresh.reuse_detected`、`auth.password.changed`、`auth.password.change_failed`。
- 稽核另有 SSO 事件：`auth.sso.login`、`auth.sso.bind`、`auth.sso.failed`（details.reason 是實際原因）、`auth.sso.rate_limited`。
- 來源 IP 取 ASGI 連線的 client；放在反向代理後面時要用 uvicorn `--proxy-headers --forwarded-allow-ips` 讓它解析 `X-Forwarded-For`。

## Entra ID SSO（ADR-0013）

| 方法 | 路徑 | 說明 |
|---|---|---|
| GET | `/api/v1/auth/sso/login?next=/path` | 產生 state、nonce、PKCE（S256）存 Redis，302 到 Entra 授權頁；`next` 只接受站內相對路徑，其他一律當 `/` |
| GET | `/api/v1/auth/sso/callback` | Entra 導回這裡；成功時設定 refresh token cookie 並 302 到前端，失敗 302 到前端 `/login?error=<代碼>` |

- 成功：302 到 `FRONTEND_URL/login/callback?next=<path>`，refresh token 與帳密登入一樣放在 httpOnly cookie；前端在這頁呼叫 `POST /api/v1/auth/refresh` 取得 access token。access token 不會出現在網址。
- 失敗代碼（前端只看這個，實際原因在稽核）：`SSO_NOT_LINKED`（找不到對應帳號或 ID Token 沒有 email）、`SSO_REJECTED`（帳號停用、已綁其他 oid、state／nonce／PKCE／ID Token 驗證失敗、Entra 回錯誤）、`SSO_UNAVAILABLE`（連不上 Entra）、`RATE_LIMITED`。
- 綁定規則：ID Token 的 `<tid>:<oid>` 已存在於 `users.external_subject` → 該帳號登入（不看 email）；否則用 `email` claim（不分大小寫）找帳號，帳號啟用且 `external_subject` 為空才寫入並登入。解綁（清空 `external_subject`）後可再綁定。SSO 不會自動建立帳號，也不看 `password_login_enabled`。
- state 用 Redis `GETDEL` 一次性取出，重放即失效；另外在 `/api/v1/auth/sso` 路徑放一個 httpOnly、SameSite=Lax 的 cookie 綁定瀏覽器，callback 時比對，防止別人把自己的 callback 網址丟給受害者完成登入。
- ID Token 驗證：只接受 RS256，檢查簽章（JWKS）、`iss`（discovery 的 issuer）、`aud`（`ENTRA_CLIENT_ID`）、`exp`／`iat`（容許 60 秒時差）、`nonce`，並要求 `tid` 等於 `ENTRA_TENANT_ID`。找不到 `kid` 時重抓一次 JWKS（金鑰輪替）。
- Entra 應用程式註冊：平台類型選 Web、redirect URI 設為 `SSO_REDIRECT_URI`；ID Token 要有 `email` claim（在「Token 設定」加 `email` 選用宣告），否則會被當成找不到帳號。
- OIDC provider 以 `app/services/oidc.py` 的 `OidcProvider` 介面抽象；正式是 `EntraProvider`，測試把 `app.state.oidc_provider` 換成本機簽發 ID Token 的 `FakeProvider`（`tests/sso_helpers.py`），不連外網。

## AI Gateway（ADR-0004、0014）

模型呼叫一律經 `app.state.ai_gateway`（`integrations/llm` 的 `jb_one_llm.AIGateway`，path dependency）：
遮罩 → 預算 → 熔斷 → Provider → 寫 `llm_calls`。`llm_calls` 的 SQL 實作在 `app/services/llm_calls.py`，
Gateway 錯誤由 `core/errors.py` 轉成統一錯誤格式（`AI_BUDGET_EXCEEDED` 402、`AI_CIRCUIT_OPEN` 503 等）。

| 端點 | 權限碼 |
|---|---|
| `GET /api/v1/ai/usage` | `ai.usage.read` |
| `GET /api/v1/ai/providers` | `agents.read` |
| `POST /api/v1/ai/providers/{provider}/test` | `agents.manage` |
| `GET /api/v1/agents` | `agents.read` |
| `POST /api/v1/ai/tasks/{id}/cancel`、`/retry` | 發起人，或 `ai.tasks.manage`（System Admin、IT Admin） |
| `POST /api/v1/ai/tasks/{id}/handover` | `ai.tasks.manage` |
| `POST /api/v1/ai/generate` 本月成本達上限 | 429 `AI_MONTHLY_BUDGET_EXCEEDED`，寫稽核 `ai.generate.rejected` |

測試注入假 Provider：`app.state.ai_gateway.set_provider(FakeProvider(...))`（`jb_one_llm.testing`，見 `tests/test_ai_api.py`）。

## 資料庫備份（#46）

| 端點 | 權限碼 |
|---|---|
| `GET /api/v1/ops/backups` | `ops.backups.read`（System Admin、IT Admin、Auditor） |
| `POST /api/v1/ops/backups/run` | `ops.backups.manage`（System Admin、IT Admin） |

手動觸發建 queued 紀錄後交給 ops-worker（`jb_one_worker.backups.tasks.enqueue_backup`）；測試用
`app.state.enqueue_backup` 換掉（與 AI 任務的 `enqueue_agent_task` 相同做法）。設定 `BACKUP_*` 由
`app/core/backup_config.py` 讀取，說明見 `docs/OPERATIONS.md`〈備份與還原〉。

## 異常紀錄與告警（#48）

| 端點 | 權限碼 |
|---|---|
| `POST /api/v1/ops/alerts/webhook` | 不需登入；`Authorization: Bearer <OPS_ALERT_WEBHOOK_TOKEN>`（Alertmanager 專用） |
| `GET /api/v1/ops/incidents`、`/{id}`、`/{id}/events`、`POST /api/v1/ops/events/ticket` | `ops.incidents.read` |
| `GET /api/v1/ops/incidents/events?ticket=`（SSE） | 一次性 ticket（範圍 `ops`） |
| `POST /api/v1/ops/incidents/{id}/acknowledge`、`escalate`、`resolve`、`false-positive`、`assign`、`notes` | `ops.incidents.manage` |
| `GET /api/v1/ops/alert-rules`、`GET /api/v1/ops/silences` | `ops.incidents.read` |
| `PATCH /api/v1/ops/alert-rules/{code}`、`enable`、`disable`、靜音時段新增／修改／刪除 | `ops.rules.manage` |
| `GET /api/v1/ops/overview` | `ops.overview.read` |
| `GET /api/v1/notifications`、`POST .../{id}/read`、`.../read-all` | 登入即可（只限自己的通知） |

- 狀態機、建立與合併：`app/services/incidents.py`；內部事件：`app/services/internal_incidents.py`；
  規則目錄：`app/services/alert_rule_catalog.py`；規則檔產生：`app/services/alert_rules.py`。
- 外部監控系統（Prometheus、Alertmanager、備份狀態）是介面（`app/services/ops_clients.py`），測試用
  `app.state.ops_clients = fake_ops_clients(...)`（`app/services/ops_testing.py`）；規則同步用
  `app.state.enqueue_rules_sync` 換掉；設定 `OPS_*` 由 `app/core/ops_config.py` 讀取（`app.state.ops_config`）。
- 說明見 `docs/API_SPEC.md`〈異常紀錄與告警〉、`docs/OPERATIONS.md`〈異常紀錄與告警〉。

## 健康檢查

- `GET /health/live`：不碰任何依賴，永遠 200。
- `GET /health/ready`：PostgreSQL `SELECT 1`＋Redis `PING`，逐項回報；任一失敗回 503。
- `GET /health`：同 ready，成功時另附 `version` 與 `environment`。

## 開發

```bash
uv sync
uv run ruff check . ../../database && uv run mypy . && uv run pytest -q -rs
```

需要 PostgreSQL／Redis 的測試標記 `integration`，沒有設定 `DATABASE_URL`／`REDIS_URL` 或連不上時自動 skip；CI 設 `REQUIRE_SERVICES=1`，連不上就失敗。

## 維運報告（#59）

| 端點 | 權限碼 |
|---|---|
| `GET /api/v1/ops/reports`、`/{id}`、`/{id}/pdf` | `ops.reports.read`（System Admin、IT Admin、Auditor） |
| `POST /api/v1/ops/reports/generate` | `ops.reports.manage`（System Admin、IT Admin） |

產生邏輯在 `app/services/ops_reports/`（`metrics.py` 彙整數字、`render.py` Markdown 模板、`ai_summary.py` 經 Gateway 的摘要、`pdf.py` reportlab 轉 PDF、`service.py` 串起來）；排程在 ops-worker（`apps/worker/jb_one_worker/ops_reports`）。測試：`tests/test_ops_reports.py`（固定假資料逐項核對數字）。說明見 `docs/OPERATIONS.md`〈維運報告〉。
