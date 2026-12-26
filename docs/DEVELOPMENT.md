# 開發指南

快速啟動見根目錄 [README.md](../README.md)；本文件是完整版。

## 工具

| 工具 | 版本 | 何時需要 |
|---|---|---|
| Docker Desktop／Engine＋Compose v2 | — | 用 compose 啟動 |
| GNU Make | — | `make` 指令 |
| uv | CI 用 0.14.0 | 主機上跑後端、測試、lint |
| Python | 3.13 | 由 uv 管理 |
| Node.js | 24（`.nvmrc`） | 主機上跑前端 |
| pnpm | 10.15.0（`package.json` 的 `packageManager`） | 主機上跑前端 |
| psql | — | 只有 `make seed-verify` |

## 啟動

```bash
cp .env.example .env   # 改密碼：POSTGRES_PASSWORD、REDIS_PASSWORD，以及 DATABASE_URL、REDIS_URL 裡的同一組密碼
make up                # docker compose up -d --build
make migrate           # alembic upgrade head（在 api container）
make seed              # 冪等 seed
curl -s http://127.0.0.1:8000/health/ready
```

| 服務 | 主機位址 |
|---|---|
| api | `127.0.0.1:8000` |
| web | `127.0.0.1:3000` |
| postgres | `127.0.0.1:5432` |
| redis | `127.0.0.1:6379` |
| Grafana（監控） | `127.0.0.1:3001`（帳號見 `infrastructure/monitoring/README.md`） |
| Prometheus（監控） | `127.0.0.1:9090` |
| Alertmanager（監控） | `127.0.0.1:9093` |

監控元件屬於 compose profile `monitoring`，`.env` 的 `COMPOSE_PROFILES=monitoring`（`.env.example` 預設值）時 `make up` 會一起啟動；設成空字串就只跑平台。`make monitoring-up`／`monitoring-down` 單獨啟停監控，平台不受影響。

壓力測試與上線前資安複檢：`make loadtest-up`／`loadtest`／`loadtest-down`、`make security-recheck`，說明見 [`OPERATIONS.md`](OPERATIONS.md)。

`make down` 停止服務（保留資料 volume），`make logs`、`make ps` 看狀態，`make config` 驗證 compose 檔，`make help` 列出全部指令。

### 不用 docker 跑應用

PostgreSQL（含 pgvector）與 Redis 仍需另外提供。

```bash
set -a; source .env; set +a
make install && make migrate-local seed-local
cd apps/api && uv run uvicorn app.main:create_app --factory --reload --port 8000
# 另一個終端機，在 repo 根目錄
pnpm install --frozen-lockfile
pnpm --filter @jb-one/web dev
```

## 環境變數

完整清單與說明在 `.env.example`；後端的必填與預設值見 `apps/api/README.md`。新增變數要同步更新 `.env.example`。前端的 `NEXT_PUBLIC_API_URL` 在 build 時寫死。

## 測試與檢查

```bash
# 後端
make lint    # ruff check、ruff format --check、mypy strict（含 database/）
make test    # pytest

# 前端（repo 根目錄）
pnpm lint && pnpm typecheck && pnpm test && pnpm build
```

- 標記 `integration` 的測試需要 PostgreSQL 與 Redis；沒設定或連不上就 skip，`REQUIRE_SERVICES=1` 時改為失敗。
- 後端透過 HTTP client 測對外行為；前端每個頁面至少有渲染測試。
- seed 冪等：`make seed-verify`。

## Migration

```bash
cd apps/api
DATABASE_URL=postgresql+asyncpg://... uv run alembic -c ../../database/alembic.ini \
  revision --autogenerate --rev-id 0002 -m "說明"
```

檢查產出的內容、把檔名改成英文 slug，更新 `docs/ERD.md`。應用啟動不會執行 migration。

## CI

`.github/workflows/ci.yml`，PR 與 push `main` 時執行：

| job | 內容 |
|---|---|
| frontend | install、lint、typecheck、test、build |
| backend | ruff、mypy、`alembic upgrade head`、`alembic check`、seed 兩次比對、pytest（含真實 PostgreSQL／Redis） |
| infrastructure | `scripts/check-compose.sh`（含監控服務與解耦檢查）、`scripts/check-monitoring.sh`（promtool、amtool、loki、儀表板 JSON）、gitleaks、pip-audit |

另有手動觸發的 `.github/workflows/loadtest.yml`（`workflow_dispatch`，不在必跑流程）：壓力測試與資安複檢，見 [`OPERATIONS.md`](OPERATIONS.md)。

CI 不會 build Docker image，也不會啟動 compose（上述手動 workflow 除外）。

> 截至 2026-12-25，三個 job 都因 GitHub 帳單問題沒有啟動，見 `PHASE_0_REPORT.md`。

## 分支與派工（ADR-0007）

只有 `main` 與短命的 issue 分支；每張 issue 一個 PR，CI 綠燈後 squash 合併，發布用 git tag。不直接 push `main`。開單規則見 `docs/agents/issue-tracker.md`。

## 常見問題

README 的「常見問題」涵蓋密碼、port、migration、503 等。另外：

**Dashboard 顯示「無法連線到後端」，但 `curl /health/ready` 正常**
後端還沒設定 CORS，瀏覽器擋掉 `:3000` → `:8000` 的請求。這是已知缺口，不是環境問題。

**`/health/ready` 的 database 失敗，但 postgres 是 healthy**
多半是 `.env` 改過密碼而舊 volume 還是舊密碼。

**主機上跑 `make migrate-local` 認證失敗**
`.env` 的 `DATABASE_URL` 裡的密碼沒有跟 `POSTGRES_PASSWORD` 一起改。

**`alembic check` 失敗**
model 改了但沒有新增 migration。
