# apps/api

AI Enterprise Builder 平台後端：Python 3.13、FastAPI、Pydantic 2、SQLAlchemy 2 async（asyncpg）、Alembic、redis-py（asyncio）、structlog。套件管理用 uv（`uv.lock` 已提交）。

## 結構

```
app/
  main.py            create_app() 應用工廠（uvicorn app.main:create_app --factory）
  api/health.py      /health、/health/live、/health/ready
  api/v1/            /api/v1 業務 API（Phase 1 起）
  core/config.py     Pydantic Settings，缺必填環境變數時啟動失敗並列出變數名
  core/database.py   async engine／session
  core/redis.py      RedisManager（ping／set／get／delete／expire／ttl）
  core/errors.py     統一錯誤格式
  core/logging.py    JSON 結構化日誌（stdout）
  middleware/        Request ID 與存取日誌
  models/            ORM model（Alembic 依此比對）
  schemas/           回應 schema
  services/          依賴檢查等商業邏輯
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

## 回應格式

成功：`{"success": true, "data": {...}, "meta": {}}`
失敗：`{"success": false, "error": {"code": "...", "message": "...", "details": [...]}}`

| 情境 | HTTP | code |
|---|---|---|
| 請求驗證失敗 | 422 | `VALIDATION_ERROR`（details 列出 loc／msg／type，不回傳輸入值） |
| 未知路徑 | 404 | `NOT_FOUND` |
| 方法不允許 | 405 | `METHOD_NOT_ALLOWED` |
| 依賴不可用（/health、/health/ready） | 503 | `SERVICE_UNAVAILABLE`（details 是每項檢查結果） |
| 未預期例外 | 500 | `INTERNAL_ERROR`（不含 stack trace，完整錯誤只寫在伺服器日誌） |

每個回應都有 `X-Request-ID` header：請求帶了合法值（英數與 `._:-`，最長 128）就沿用，否則產生 UUID。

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
