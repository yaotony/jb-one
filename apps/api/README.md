# apps/api

AI Enterprise Builder 平台後端：Python 3.13、FastAPI、Pydantic 2、SQLAlchemy 2 async（asyncpg）、Alembic、redis-py（asyncio）、structlog。套件管理用 uv（`uv.lock` 已提交）。

## 結構

```
app/
  main.py            create_app() 應用工廠（uvicorn app.main:create_app --factory）
  api/health.py      /health、/health/live、/health/ready
  api/v1/            /api/v1 業務 API（auth.py：登入、refresh、登出、me、改密碼）
  api/deps.py        get_current_user、require_permissions（權限檢查 dependency）
  core/config.py     Pydantic Settings，缺必填環境變數時啟動失敗並列出變數名
  core/permissions.py 權限碼與七個內建角色的權限對應（唯一定義處，seed 依此寫入）
  core/security.py   Argon2id 密碼雜湊、JWT access token、refresh token 雜湊
  core/database.py   async engine／session
  core/redis.py      RedisManager（ping／set／get／delete／expire／ttl）
  core/errors.py     統一錯誤格式
  core/logging.py    JSON 結構化日誌（stdout）
  middleware/        Request ID 與存取日誌
  models/            ORM model（Alembic 依此比對）
  schemas/           回應 schema
  services/          商業邏輯（auth、audit 稽核寫入、rate_limit、health）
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
| `CORS_ORIGINS` | 否 | 允許的前端 origin，逗號分隔，預設 `http://localhost:3000,http://127.0.0.1:3000`；不可用 `*` |
| `JWT_SECRET` | staging／production 必填 | access token 簽章金鑰，至少 32 字元；development／test 未設定時每次啟動隨機產生 |
| `JWT_ALGORITHM` | 否 | `HS256`（預設）／`HS384`／`HS512` |
| `JWT_ISSUER` | 否 | 預設 `jb-one` |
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
- 來源 IP 取 ASGI 連線的 client；放在反向代理後面時要用 uvicorn `--proxy-headers --forwarded-allow-ips` 讓它解析 `X-Forwarded-For`。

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
