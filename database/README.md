# database

| 目錄 | 內容 |
|---|---|
| `alembic.ini`、`migrations/` | Alembic 設定與 migration（可升可降）。資料表定義在 `apps/api/app/models/` |
| `seeds/seed.py` | 冪等 seed：1 個 organization（ADR-0009）、1 個預設部門、7 個角色、基本權限碼；不建立任何使用者 |
| `seeds/snapshot.sql` | 驗證 seed 冪等用的資料快照查詢 |
| `init/` | PostgreSQL container 首次初始化時執行（只建立 `vector` 擴充） |
| `schemas/` | schema 文件（之後） |

## 執行

應用程式啟動**不會**執行 migration，一律用獨立指令：

```bash
make migrate     # docker compose run --rm api alembic -c /srv/database/alembic.ini upgrade head
make seed        # docker compose run --rm api python /srv/database/seeds/seed.py

# 不用 docker（需要 DATABASE_URL=postgresql+asyncpg://...）
make migrate-local
make seed-local
make seed-verify # 執行兩次 seed 並比對（需要 psql）
```

## 新增 migration

```bash
cd apps/api
DATABASE_URL=postgresql+asyncpg://... uv run alembic -c ../../database/alembic.ini \
  revision --autogenerate --rev-id 0002 -m "說明"
```

產生後檢查內容，把檔名改成英文 slug（例如 `0002_add_project_members.py`）。CI 會跑 `alembic check` 確認 model 與 migration 一致。

## 第一批資料表（0001）

organizations、departments（`parent_id` 自參照）、users、roles、permissions、user_roles、role_permissions、projects。
全部 UUID 主鍵（`gen_random_uuid()`）、`created_at`／`updated_at`（timestamptz）。

- `users.employee_no`、`username`、`email`、`external_subject` 各自 unique；`external_subject` 可為 NULL，存 Entra ID 的 `tid`＋`oid`（ADR-0013，Phase 0 只建欄位）。
- `users.password_hash` 可為 NULL（只用 SSO 的帳號）。
- `user_roles`、`role_permissions` 有 `(user_id, role_id)`／`(role_id, permission_id)` unique。
- `projects.owner_id`、`projects.department_id` 有外鍵與索引。
