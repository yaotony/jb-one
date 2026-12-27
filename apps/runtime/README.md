# apps/runtime

Metadata Runtime：讀取 Application DSL、提供 Metadata 應用的畫面描述（manifest）與 API，並執行部署與簽核引擎（ADR-0001、ADR-0011、ADR-0016）。#82 做 manifest、部署與重設測試資料；#83 做資料 CRUD、驗證與資料列範圍；#84 做簽核引擎、我的待簽、應用 Dashboard 與 outbox（發送給 n8n 的程序還沒有）。

| 目錄 | 內容 |
|---|---|
| `jb_one_runtime/` | Python 套件 `jb_one_runtime`（#82）：獨立的 FastAPI 服務。見下方 |
| `sandbox/` | Docker Sandbox runner（Python 套件 `jb_one_sandbox`，P4-c #51）：程式碼服務的建置與品質檢查，只有 sandbox-worker 使用。見 [sandbox/README.md](sandbox/README.md) |
| `tests/` | `jb_one_runtime` 的單元測試（planner、manifest、設定、token、內部介面驗證、模組邊界、記錄的驗證與查詢、條件求值與簽核狀態計算），不需要資料庫。**不放 `__init__.py` 與 `conftest.py`**，檔名一律 `test_runtime_*.py`（避免和 api 的 `tests` 套件重複模組名稱） |

## jb_one_runtime

```bash
uvicorn jb_one_runtime.main:create_app --factory --host 0.0.0.0 --port 8001   # compose 服務 `runtime`，與 api 同一個 image
```

**不 import `app.*`**（`tests/test_runtime_boundaries.py` 用 ast 守住）：runtime 只信任 api 簽的 access token 與自己的資料庫角色；需要的設定、日誌、錯誤格式各複製最小一份。api、worker 以 path dependency 安裝它，只用 `contracts`。

| 模組 | 內容 |
|---|---|
| `settings.py` | `RuntimeSettings`、`load_runtime_settings()`（失敗丟 `ConfigurationError`，只列變數名稱不印值） |
| `logging.py`、`errors.py`、`responses.py`、`request_context.py` | 與 api 相同格式的日誌、`{success, data}`／`{success: false, error}`、`X-Request-ID` |
| `security.py` | `decode_access_token`：驗證 api 簽的 JWT，取出使用者 id（不信任 token 裡的 roles） |
| `db.py` | `runtime`／`runtime_admin` 兩個 engine；`app_role_connection`（`SET LOCAL ROLE` ＋ `RESET ROLE`）；連線池 `checkin` 再 `RESET ROLE` |
| `identity.py` | `resolve_app_roles`：使用者在某應用的角色（指派＋DSL default），在 `SET ROLE` 之前用 `runtime` 角色查 |
| `cache.py` | `AppCache`（TTL）、`DslCache`（LRU 64）、`InvalidationSubscriber`（訂閱 Redis 失效通知） |
| `contracts.py` | 內部介面的資料模型與常數（`DeployRequest`、`DeployResult`、`ResetResult`、`INVALIDATION_CHANNEL`） |
| `manifest.py` | `build_manifest`：純函式，產生使用者看得到的 manifest |
| `ddl/` | `types`（型別對應與 `physical` 模型）、`fixed_tables`（固定表，`RUNTIME_SCHEMA_VERSION = 2`，已部署的舊版 schema 在下次部署時 `upgrade_operations` 補欄位）、`planner`（差異規劃）、`sql`（DDL 字串，識別字先 regex 驗證再加雙引號）、`deployer`（執行部署）、`reset`（重設測試資料） |
| `records/` | 資料 CRUD（#83）：`context`（請求前置、`allow_no_roles`）、`access`（資料列範圍）、`validation`、`query`、`serialize`、`service`、`directory`，以及 `conditions`（DSL 條件的 Python 求值與 SQL，#84） |
| `approvals/` | 簽核引擎（#84）：`engine`（transition、核准、退回）、`resolver`（核准人解析）、`view`（簽核鏈與可用動作）、`inbox`（我的待簽、跨應用彙總）、`outbox`（事件）、`access`（核准人的檢視權）、`tables` |
| `dashboards.py` | 應用 Dashboard 的 widget 計算（#84） |
| `api_keys/` | 應用對外 API 金鑰（P6-d2 #67）：`codes`（金鑰格式、SHA-256、權限碼 `<實體>:<動作>` 與 DSL 的對照，api 也用）、`auth`（records 路由的金鑰認證）、`rate_limit`（Redis 滑動視窗，每把金鑰）、`call_log`（`ApiCallLogMiddleware`＋佇列批次寫 `app_api_calls`） |
| `openapi.py` | `build_openapi`：由 DSL 產生資料 API 的 OpenAPI 3.1 文件（api 的 `GET /applications/{id}/openapi.json` 用） |
| `api/` | `health`（`/runtime/health/live`、`/ready`）、`apps`（manifest）、`records`、`directory`、`approvals`（transition、核准退回、簽核鏈、待簽、Dashboard）、`internal`（部署、重設測試資料、使用者待簽彙總） |
| `main.py` | `create_app(settings=None)`：engine 與 Redis client 在這裡建立（不連線），lifespan 才啟動訂閱與 API 金鑰呼叫紀錄的批次寫入（沒跑 lifespan 的測試用 `app.state.api_call_log.flush()`） |

端點（見 `docs/API_SPEC.md`〈Metadata Runtime API〉）：`/runtime/apps/{code}/manifest`、`/entities/{entity}/records*`（含 `transitions/{t}`、`approval/{approve|reject}`、`approvals`）、`/inbox`、`/dashboards/{d}`、`/directory/*`（Bearer access token；`/entities/{entity}/records*` 的六個資料端點也接受 API 金鑰 `Bearer jbk_…`）；內部介面 `POST /runtime/internal/deployments`、`POST /runtime/internal/apps/{code}/test-data/reset`、`GET /runtime/internal/users/{id}/inbox`（用 `RUNTIME_INTERNAL_SECRET`，**反向代理必須擋下**）。

### 環境變數

| 變數 | 預設 | 說明 |
|---|---|---|
| `RUNTIME_DATABASE_URL`、`RUNTIME_ADMIN_DATABASE_URL` | 必填 | `postgresql+asyncpg://runtime:…`／`runtime_admin:…`；兩個角色與密碼由 migration 0010（`make migrate`）建立 |
| `REDIS_URL` | 必填 | 快取失效通知（訂閱）與 `/runtime/health/ready` |
| `JWT_SECRET` | 必填（沒有隨機預設值） | 至少 32 字元，與 api 相同；`JWT_ALGORITHM`（HS256）、`JWT_ISSUER`（jb-one）同 api |
| `RUNTIME_INTERNAL_SECRET` | staging／production 必填 | 至少 32 字元；空字串視為未設定，未設定時內部介面一律 401（啟動記 warning） |
| `APP_ENV`、`APP_VERSION`、`LOG_LEVEL`、`HEALTH_CHECK_TIMEOUT_SECONDS`、`CORS_ORIGINS` | 同 api | production 關閉 `/docs`、`/openapi.json` |
| `RUNTIME_DATABASE_POOL_SIZE`、`RUNTIME_DATABASE_MAX_OVERFLOW`、`RUNTIME_ADMIN_POOL_SIZE` | 10、10、2 | 兩個資料庫連線池 |
| `RUNTIME_APP_CACHE_TTL_SECONDS` | 300（1～3600） | 應用快取；部署完成會立即失效 |
| `RUNTIME_DEPLOY_STATEMENT_TIMEOUT_SECONDS` | 60 | 部署交易的 `statement_timeout` |

### 測試

單元測試（`tests/`，不需要資料庫）：`make test` 涵蓋；整合測試（部署、隔離、manifest、worker、重設）在 `apps/api/tests/`（`runtime_helpers.py`、`test_runtime_deploy.py`、`test_runtime_isolation.py`、`test_runtime_manifest_api.py`、`test_deployments_api.py`、`test_deploy_worker.py`、`test_test_data_reset.py`；#83 的 `test_runtime_records_*.py`；#84 的 `runtime_approval_helpers.py`、`test_runtime_approvals.py`、`test_runtime_inbox_dashboards.py`），需要 PostgreSQL 與 Redis（測試資料庫帳號必須是 superuser）。
