# AI Enterprise Builder

企業 AI 自主應用程式生成平台。目前在 Phase 0（工程底座）：後端 API、資料庫與 CI 已建立，尚無登入與 AI 功能。

術語見 [GLOSSARY.md](GLOSSARY.md)，架構決策見 [docs/adr/](docs/adr/)。

## 啟動

需要 Docker Compose v2。

```bash
make env                # 由 .env.example 建立 .env（已存在時不覆蓋）
docker compose up       # 啟動 PostgreSQL 18（pgvector）、Redis 8 與後端
```

另開一個終端機建立資料表與基本資料：

```bash
make migrate            # 執行 Alembic migration
make seed               # 寫入組織、部門、角色、權限碼（可重複執行）
curl http://127.0.0.1:8000/health/ready
```

應用程式啟動時**不會**自動執行 migration，每次更新程式後要自己執行 `make migrate`。其他指令用 `make help` 查看。

## 健康檢查

| 端點 | 用途 |
|---|---|
| `GET /health/live` | 程序存活，不碰外部依賴 |
| `GET /health/ready` | 實際連線 PostgreSQL 與 Redis，任一失敗回 503 並逐項列出 |
| `GET /health` | 同 ready，另附版本與環境名稱 |

成功與失敗的格式：

```json
{ "success": true, "data": {}, "meta": {} }
{ "success": false, "error": { "code": "NOT_FOUND", "message": "Not Found", "details": [] } }
```

每個回應都帶 `X-Request-ID`，可以用它在日誌中找到同一個請求。

## 後端開發與測試

需要 [uv](https://docs.astral.sh/uv/)，Python 3.13 由 uv 管理。

```bash
make api-install
make api-check          # ruff、mypy
make api-test           # pytest
```

整合測試需要 PostgreSQL 18 與 Redis 8，設定 `TEST_DATABASE_URL` 與 `TEST_REDIS_URL` 後才會執行，沒設定時略過；CI 一律執行。測試會自行建立並刪除暫時資料庫，不會動到既有資料。

新增 migration（在 `apps/api`，需要 `DATABASE_URL`）：

```bash
uv run alembic revision --autogenerate --rev-id 0002 -m "說明"
```

## 正式環境

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

必須換掉 `.env` 中 `change-me` 開頭的密碼，否則後端會拒絕啟動。PostgreSQL、Redis 與 API 都不對主機開 port，對外的 Nginx 尚未建立。

## 常見問題

- **`請先執行 make env 建立 .env`**：還沒有 `.env`。
- **改了 `.env` 的資料庫密碼後連不上**：PostgreSQL 只在 volume 第一次建立時設定密碼，要進資料庫用 `ALTER ROLE` 修改。
- **port 8000 被占用**：在 `.env` 修改 `API_PORT`。

## 目錄

| 目錄 | 內容 |
|---|---|
| `apps/api` | FastAPI 後端 |
| `database` | Alembic migration、seed 資料、PostgreSQL 初始化 SQL |
| `infrastructure` | Dockerfile、CI 檢查腳本 |
| `apps/`、`packages/`、`integrations/` 其餘目錄 | 只有 README 佔位，尚未實作 |

## 開發流程

只有 `main` 與短命的 issue 分支，每張 issue 一個 PR，CI 通過後 squash 合併（ADR-0007）。
