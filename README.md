# jb-one：AI Enterprise Builder

企業內用自然語言提出需求、由 AI Agent 團隊完成開發與部署的平台。產品定位見 `PRODUCT.md`，術語見 `GLOSSARY.md`，架構決策見 `docs/adr/`（與規格書衝突時以 ADR 為準）。

目前進度：**Phase 0 工程底座**（後端、前端、資料庫、Docker Compose、CI）。完成狀況與尚未驗證的項目見 [PHASE_0_REPORT.md](PHASE_0_REPORT.md)。

文件：[架構](docs/ARCHITECTURE.md)｜[ERD](docs/ERD.md)｜[API](docs/API_SPEC.md)｜[資安](docs/SECURITY.md)｜[開發指南](docs/DEVELOPMENT.md)｜[Agent 規則](docs/AGENT_RULES.md)｜[PRD](docs/PRD.md)｜[SRS](docs/SRS.md)

## 目錄

```
apps/
  api/            FastAPI 後端（已實作）
  web/            Next.js 前端
  agent-engine/   generator/   runtime/   worker/     之後的 Phase，目前只有 README
packages/         shared-types（已實作）、ui-components、application-dsl、api-client、config（目前只有 README）
database/         Alembic migration、seed、PostgreSQL 初始化 SQL
integrations/     Entra ID、n8n、Git、LLM、Storage（之後的 Phase）
infrastructure/   docker、nginx、monitoring、ci-cd、deployment 說明
scripts/          CI 與維運腳本
tests/            跨服務測試（之後）
docs/             ADR、agent 設定與開發文件
```

## 需要的工具

- Docker Desktop（或 Docker Engine）與 Docker Compose v2
- GNU Make
- [uv](https://docs.astral.sh/uv/)（只有在主機上直接跑後端、測試、lint 時需要）
- Node.js 24（見 `.nvmrc`）與 [pnpm](https://pnpm.io/) 10（只有在主機上直接跑前端、測試、lint 時需要；版本由根 `package.json` 的 `packageManager` 指定）

## 啟動

```bash
cp .env.example .env      # 修改 change-me 密碼（DATABASE_URL、REDIS_URL 裡的也要一起改）
make up                   # docker compose up -d --build：postgres、redis、api、web
make migrate              # 建立資料表（應用啟動不會自動 migrate）
make seed                 # 建立 organization、預設部門、7 個角色、權限碼（可重複執行）
curl -s http://127.0.0.1:8000/health/ready
```

`/health/ready` 回 200 且 `data.checks` 的 database、redis 都是 `ok` 就代表啟動完成。API 文件在 <http://127.0.0.1:8000/docs>（`APP_ENV=production` 時關閉）。

其他指令：`make help`。停止服務用 `make down`（資料 volume 會保留）。

登入帳號：`make seed` 會依 `.env` 的 `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD` 建立初始 System Admin（見 `database/README.md`），再到 <http://127.0.0.1:3000/login> 登入。

### 服務與 port

| 服務 | 開發時主機位址 | 說明 |
|---|---|---|
| api | `127.0.0.1:8000` | FastAPI，`apps/api/app` 改了會自動重新載入 |
| web | `127.0.0.1:3000` | Next.js（production build，改程式碼要重新 `make up`） |
| postgres | `127.0.0.1:5432` | PostgreSQL 18＋pgvector，只在開發 override 綁本機 |
| redis | `127.0.0.1:6379` | Redis 8（有密碼），只在開發 override 綁本機 |

正式環境用 `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d`：PostgreSQL、Redis 不開 port，api、web 必須指定固定版本的 image tag（`WEB_IMAGE_TAG`；web image 建置時要帶 `NEXT_PUBLIC_API_URL`）。

## 登入流程

- 員工在 `/login` 輸入員工編號或 Email 與密碼，前端呼叫 `POST /api/v1/auth/login`。成功後 access token 只放在瀏覽器記憶體（重新整理頁面就消失），refresh token 由後端設成 httpOnly cookie（Path `/api/v1/auth`，JavaScript 讀不到）。
- 前端 API client 自動帶 `Authorization: Bearer`；收到 401 時呼叫 `/auth/refresh`（`credentials: include`）換新 token 並重試一次，同時只會送一個 refresh。refresh 失敗就清掉登入狀態並導向 `/login`。
- 重新整理頁面後，前端會先 `/auth/refresh` 取回 access token，再載入 `/auth/me`（側欄底部的姓名、部門、角色）。
- 因為 refresh cookie 的 Path 限定在 `/api/v1/auth`，Next.js middleware 看不到它；前端另外在登入／refresh 成功時設一個非 httpOnly 的標記 cookie `aeb_session=1`，middleware 用它判斷「有沒有登入過」：沒有標記就把非 `/login*` 的頁面導到 `/login?next=<原路徑>`。標記只是導向用的提示，不是憑證，資料權限一律由後端驗證 access token。
- 「使用 Microsoft 公司帳號登入」連到 `${NEXT_PUBLIC_API_URL}/api/v1/auth/sso/login`（後端 SSO 由 #10 實作）；SSO 完成後導到 `/login/callback`，由它呼叫 `/auth/refresh` 取得 access token。SSO 失敗時後端導回 `/login?error=<代碼>`，登入頁會顯示對應訊息。
- 後端與 compose 的登入相關環境變數（`JWT_SECRET`、`CORS_ORIGINS`、`FRONTEND_URL`、rate limit 等）見 `.env.example`；正式環境缺 `JWT_SECRET`、`CORS_ORIGINS`、`FRONTEND_URL` 時 `docker compose config` 會直接失敗。本機開發沒設 `JWT_SECRET` 會用固定的開發金鑰，且 `AUTH_COOKIE_SECURE` 預設 `false`（本機是 http://）。

## 測試與檢查

```bash
make install   # uv sync --frozen
make lint      # ruff check、ruff format --check、mypy
make test      # pytest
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

前端用 `NEXT_PUBLIC_API_URL`（預設 `http://127.0.0.1:8000`）呼叫後端；它在 build 時寫進前端，改了要重新 build。五個頁面：`/`、`/login`、`/dashboard`（後端健康狀態卡片）、`/projects`、`/settings`。細節見 `apps/web/README.md`。

CI（`.github/workflows/ci.yml`）在每個 PR 與 push 到 main 時執行 frontend、backend 與 infrastructure 三個 job，整合測試一定會真的連 PostgreSQL 與 Redis（`REQUIRE_SERVICES=1`）。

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

**5432／6379／8000／3000 port 被占用**
在 `.env` 改 `POSTGRES_HOST_PORT`、`REDIS_HOST_PORT`、`API_HOST_PORT`、`WEB_HOST_PORT`。

**密碼有特殊字元連不上**
密碼會直接組進連線 URL，請只用英數字與 `-`、`_`。

**整合測試都被 skip**
沒有設定 `DATABASE_URL`／`REDIS_URL` 或連不上。用 `uv run pytest -rs` 可看到 skip 原因。
