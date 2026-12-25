# Phase 0 報告：工程底座

日期：2026-12-25　｜　範圍：issue #1（子票 #3、#4、#5）

## 摘要

Phase 0 的程式與文件已完成，但**驗收尚未通過**：

1. **GitHub Actions 一次都沒有實際執行**（帳單問題），`main` 上的程式沒有經過 CI 驗證。
2. **Docker image 沒有 build 過、compose 沒有啟動過**。
3. **後端沒有 CORS 設定**，Dashboard 的健康狀態卡片在瀏覽器裡會失敗。

## 1. 已完成

| 票 | PR | 內容 |
|---|---|---|
| #3 | #11 | Monorepo 骨架、FastAPI 健康檢查與統一格式、八張表的 migration、冪等 seed、三份 compose、CI backend／infrastructure job |
| #4 | #13 | pnpm workspace、Next.js 五個頁面與 layout、`shared-types`、API client、健康狀態卡片、CI frontend job |
| #5 | 本 PR | `docs/` 八份文件、規格書的 ADR 對照表、本報告、README 更新 |

## 2. 專案目錄

```
apps/api            FastAPI 後端（已實作）
apps/web            Next.js 前端（已實作）
apps/{agent-engine,generator,runtime,worker}   只有 README
packages/shared-types                          已實作
packages/{ui-components,application-dsl,api-client,config}  只有 README
database/           alembic.ini、migrations/、seeds/、init/
integrations/       只有 README
infrastructure/     只有 README
scripts/            check-compose.sh、verify-seed-idempotent.sh
docs/               八份開發文件、adr/、agents/
tests/              只有 README
```

## 3. 技術版本（依 lockfile 與 image tag）

| 項目 | 版本 |
|---|---|
| Python | 3.13（image `python:3.13.18-slim-trixie`） |
| FastAPI／Pydantic／pydantic-settings | 0.168.4／2.14.4／2.16.4 |
| SQLAlchemy／Alembic／asyncpg | 2.1.10／1.20.1／0.32.0 |
| redis-py／structlog／Uvicorn | 8.2.1／26.1.0／0.58.0 |
| pytest／ruff／mypy | 9.2.0／0.17.8／2.5.0 |
| Node.js | 24（image `node:24.24-alpine3.25`） |
| pnpm | 10.15.0 |
| Next.js／React／TypeScript | 16.5.3／19.3.1／6.0.3 |
| Tailwind CSS／Vite／Vitest／ESLint | 4.3.5／8.4.6／5.1.2／9.39.5 |
| PostgreSQL | `pgvector/pgvector:0.8.7-pg18-trixie` |
| Redis | `redis:8.12.2-trixie` |
| uv | 0.14.0（CI 與 image） |

Master Prompt 指定 FastAPI 0.168.1，實際鎖 0.168.4（同一 minor 的 patch）。LangGraph 屬於之後的 Phase，尚未安裝。

## 4. 測試與 CI 結果

### CI（GitHub Actions）：全部失敗，job 沒有啟動

| Run | 觸發 | commit | 結果 |
|---|---|---|---|
| [51717804666](https://github.com/yaotony/jb-one/actions/runs/51717804666) | PR（#3） | `587c014` | failure |
| [51718089209](https://github.com/yaotony/jb-one/actions/runs/51718089209) | push `main`（#11 合併） | `d56a8e1` | failure |
| [51719190506](https://github.com/yaotony/jb-one/actions/runs/51719190506) | PR（#4） | `6645d9c` | failure |
| [51719515063](https://github.com/yaotony/jb-one/actions/runs/51719515063) | push `main`（#13 合併） | `45b7442` | failure |

run 51719515063 三個 job（frontend、backend、infrastructure）的 annotation：

> The job was not started because recent account payments have failed or your spending limit needs to be increased. Please check the 'Billing & plans' section in your settings

也就是說：lint、測試、`alembic check`、seed 冪等、compose 檢查、gitleaks、pip-audit **在 CI 上都沒有跑過**。其他三個 run 同樣在數秒內失敗，推定原因相同（沒有逐一查 annotation）。PR #11、#13 是在 CI 紅燈下合併的。

### 本機（2026-12-25，在 `45b7442` 的程式上）

| 項目 | 結果 |
|---|---|
| `uv run mypy .` | 通過 |
| `uv run mypy`（`database/seeds`、`migrations`） | 通過 |
| `uv run pytest -q -rs` | 14 通過、9 略過（沒有 PostgreSQL／Redis 的整合測試） |
| `ruff check`／`ruff format --check` | **本次沒有執行**（派工環境不允許） |
| `pnpm lint`、`pnpm typecheck` | 通過 |
| `pnpm test` | 3 個檔案、24 個測試通過 |
| `pnpm build` | 通過，五個路由都是靜態頁 |

本機 Node.js 是 26.12.1，不是 `.nvmrc` 的 24。

先前 PR #11 的描述記載曾用臨時的 PostgreSQL 15 跑過 migration 升降級與 seed 冪等；本次沒有重現，且版本不是目標的 PostgreSQL 18。

### 規格書 Master Prompt 要求的其他狀態

| 項目 | 狀態 |
|---|---|
| Docker Container | 未驗證（沒有啟動過） |
| Database（PostgreSQL 18） | 未驗證 |
| Redis 8 | 未驗證 |
| API 測試 | 僅不需服務的部分通過 |
| Frontend Build | 通過（本機） |

## 5. 尚未完成

- CI 實際綠燈（issue #1 的完成定義之一）。
- compose 啟動、`make migrate`、`make seed`、`/health/ready` 回 200 的實機驗證。
- 後端 CORS 設定。
- 受限的應用 DB Role。
- Nginx／HTTPS、image 發布流程、image digest 鎖定。
- CI 不 build image、不啟動 compose、沒有掃前端相依套件。
- Master Prompt 的 `TASKS.md` 沒有建立：任務改用 GitHub issue 追蹤（ADR-0007）。

## 6. 已知問題

1. **CI 因帳單問題無法執行。**
2. **瀏覽器跨來源呼叫被擋**：`apps/api/app/main.py` 沒有 CORS middleware（PR #13 已記載）。
3. **PR #12 仍是開啟狀態**，內容是 #3 的另一份實作（已由 #11 取代），其中的描述（`uuidv7()`、複合主鍵等）與 `main` 不符，建議關閉。
4. 規格書 5.1 的 `created_by`、`deleted_at` 沒有實作（見 `docs/ERD.md`）。
5. `updated_at` 沒有資料庫 trigger，繞過 ORM 的更新不會改它。

## 7. 安全風險

完整清單見 `docs/SECURITY.md`。最需要注意的：

- 資安掃描（gitleaks、pip-audit）目前沒有在跑。
- 沒有認證授權（目前只有健康檢查端點）。
- 後端用 PostgreSQL 超級使用者連線。
- 沒有 HTTPS；正式環境不會拒絕範例密碼。

## 8. 下一階段建議

依序：

1. owner 處理 GitHub 帳單，重跑 `main` 的 CI，紅燈就先修。
2. 在有 Docker 的機器照 README 啟動一次，確認 `/health/ready` 回 200。
3. 開單補後端 CORS（含測試），讓 Dashboard 能顯示健康狀態。
4. 上述三項完成後再結掉 #1、進入 Phase 1。
5. Phase 1 一開始就建立受限的 DB Role、`audit_logs` 與 `project_members`（ADR-0010），登入依 ADR-0013。
