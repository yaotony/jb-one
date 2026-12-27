# database

| 目錄 | 內容 |
|---|---|
| `alembic.ini`、`migrations/` | Alembic 設定與 migration（可升可降）。資料表定義在 `apps/api/app/models/` |
| `seeds/seed.py` | 冪等 seed：1 個 organization（ADR-0009）、1 個預設部門、7 個角色、權限碼與角色權限對應（定義在 `apps/api/app/core/permissions.py`）、12 個 Agent（定義在 `integrations/llm/jb_one_llm/agents_catalog.py`；已存在時不覆寫模型、預算、逾時、重試與啟用狀態）、初始 System Admin（有設定環境變數時） |
| `seeds/import_example_dsl.py` | 把範例 Application DSL 匯入成某個 Project 的應用版本（開發與驗收用，見 `docs/DEVELOPMENT.md`） |
| `seeds/snapshot.sql` | 驗證 seed 冪等用的資料快照查詢 |
| `init/` | PostgreSQL container 首次初始化時執行（只建立 `vector` 擴充） |
| `schemas/` | schema 文件（之後） |

## 執行

應用程式啟動**不會**執行 migration，一律用獨立指令：

```bash
make migrate     # docker compose run --rm migrate（alembic upgrade head；只有這個服務拿得到 RUNTIME_DB_PASSWORD、RUNTIME_ADMIN_DB_PASSWORD）
make seed        # docker compose run --rm migrate python /srv/database/seeds/seed.py

# 不用 docker（需要 DATABASE_URL=postgresql+asyncpg://...）
make migrate-local
make seed-local
make seed-verify # 執行兩次 seed 並比對（需要 psql）
make import-example-dsl PROJECT_ID=<uuid>  # 把範例 DSL 匯入成某個 Project 的應用版本（-local 為主機版）
```

### 初始 System Admin

seed 只有在設定下列環境變數時才建立第一個 System Admin，缺少時不建帳號並印出說明：

| 變數 | 必填 | 說明 |
|---|---|---|
| `SEED_ADMIN_EMAIL` | 是 | 登入用 email |
| `SEED_ADMIN_PASSWORD` | 是 | 至少 12 字元；只用來產生 Argon2id 雜湊，不會寫進日誌 |
| `SEED_ADMIN_EMPLOYEE_NO` | 否 | 員工編號，預設 `admin` |
| `SEED_ADMIN_USERNAME` | 否 | 預設 `admin` |

帳號已存在（email、員工編號或 username 任一相同）時不覆寫密碼，只補上 System Admin 角色，可重複執行。
用 docker 時寫在 `.env`（含 `$` 的值要用單引號）或先在 shell 匯出，再執行 `make seed`：compose 只把它們帶進
一次性的 `migrate` 服務，api、worker 等常駐服務拿不到。建好管理員後清除 `.env` 的 `SEED_ADMIN_PASSWORD`。

角色權限只新增、不刪除：之後在介面上調整的權限，重跑 seed 不會被蓋掉。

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

## 登入與稽核（0002）

- `users.password_login_enabled`（預設 true）：可依帳號停用帳密登入（例如只允許 SSO）。`external_subject` 維持 unique，格式 `<tid>:<oid>`；非空代表已綁定 SSO。
- `refresh_tokens`：只存 token 的 SHA-256（`token_hash` unique）、`expires_at`、`revoked_at`、`replaced_by`（輪替後指向新的那一列）、`user_agent`、`ip`。
- `audit_logs`：`user_id`（可 NULL，例如找不到帳號的登入失敗）、`action`、`resource_type`、`resource_id`、`ip`（INET）、`request_id`、`details`（JSONB）。
  **append-only**：trigger `audit_logs_no_update_delete`、`audit_logs_no_truncate` 拒絕 UPDATE、DELETE、TRUNCATE。
  沒有改用「應用 DB role 只授 INSERT／SELECT」，因為目前應用連線用的是資料表擁有者，擁有者不受 GRANT 限制；trigger 對擁有者也有效。
- `audit_logs.user_id` 外鍵 `ON DELETE RESTRICT`：使用者以停用代替刪除。

## 對話與附件（0004）

- `conversations`、`messages`、`attachments`，欄位見 `docs/ERD.md`。可見性沿用 Project（ADR-0010），表上不存權限。
- `messages.attachments` 是附件 id 的 JSONB 陣列；`messages.task_id` 的 FK 由 0006 補上。
- 降級只刪三張表，`ATTACHMENT_ROOT` 裡的檔案要另外清理。

## AI Agent 與模型呼叫紀錄（0005）

- `agents`：規格書 5.2 C 去掉 system_prompt／tool_permissions（ADR-0005），加 `implemented`；未實作的 Agent 只能是 disabled（CHECK），`model_provider` 第一版只有 `anthropic`（ADR-0014）。資料由 seed 依 `jb_one_llm.agents_catalog` 同步。
- `llm_calls`：AI Gateway 每次呼叫一筆（成功、失敗都記）；不存 prompt 或回應原文，只存遮罩後內容的 SHA-256 與遮罩命中類型／數量。`task_id` 的 FK 由 0006 補上。
- 降級直接刪兩張表（Agent 設定與呼叫紀錄會遺失）。

## Agent 任務與規格文件（0006）

- `agent_tasks`：Orchestrator 的任務樹（父任務 A01＋全部階段子任務），status 一次建好完整狀態機（queued／running／waiting_user／succeeded／failed／cancelled／handed_over／not_implemented）；未實作的階段固定 `not_implemented`（CHECK）。預算、逾時、重試建立時取自 `agents`。
- `agent_executions`：每次階段執行的模型、Token、成本、`engine_version`（git commit）、`log`（JSONB 步驟清單）。
- `task_events`：SSE 事件（bigint identity 當 event id，`Last-Event-ID` 補發）。
- `specifications`：五份 Markdown 存 `content`、結構化 JSON 存 `structured`（CHECK 二選一）；`(conversation_id, document_type, version)` unique。
- 補 FK：`messages.task_id`、`llm_calls.task_id` → `agent_tasks.id`（SET NULL）；升級時先把 0006 之前的孤兒 task_id 清成 NULL。
- 降級刪四張表並移除兩個 FK（任務、事件、文件會遺失）。

## 資料庫備份紀錄（0013）

- `backup_runs`：每次備份（排程或手動）一筆，`kind`（postgres／gitea／registry；`registry` 由 migration 0032 加入）、`status`（queued／running／succeeded／failed）、`trigger`（scheduled／manual）、`requested_by`（FK users，SET NULL）、`size_bytes`、`location`、`started_at`、`finished_at`、`error`、`details`。欄位見 `docs/ERD.md`，運作方式見 `docs/OPERATIONS.md`〈備份與還原〉。
- 權限碼 `ops.backups.read`、`ops.backups.manage` 由 seed 寫入（不在 migration）；既有資料庫升級後要重跑 `make seed`，IT Admin、Auditor 才會拿到新權限。
- 降級直接刪表（備份紀錄會遺失；備份 volume 裡的檔案不受影響）。

## 異常紀錄、告警規則、平台內通知（0014）

- `incidents`：異常紀錄（severity、status 狀態機、source、fingerprint、service、application_id（暫無 FK）、first_seen／last_seen、resolved_at、source_recovered_at、occurrence_count、diagnosis、assigned_to）；partial unique index `uq_incidents_open_fingerprint` 保證同指紋只有一筆未關閉。
- `incident_events`：時間軸與 SSE 來源（bigint identity 當 event id）。
- `alert_rules`：可調的告警規則參數；**12 條預設規則由 seed 寫入**（`app/services/alert_rule_catalog.py`，已存在時只更新說明，保留 IT Admin 的調整）。
- `notifications`：平台內通知。
- 權限碼 `ops.incidents.read`、`ops.incidents.manage`、`ops.rules.manage`、`ops.overview.read` 由 seed 寫入；既有資料庫升級後要重跑 `make seed`。
- 欄位見 `docs/ERD.md`；降級直接刪四張表（異常紀錄、規則調整、通知會遺失）。

## Maintenance Agent 與白名單修復（0015）

- `remediation_actions`：每次白名單修復動作一筆（Agent 自動或人工按，同一條路徑）；`ops_settings`：維運設定（key-value，沒有列時用程式碼預設值）。
- `agent_tasks.project_id` 改為可 NULL（Maintenance Agent 的診斷任務不屬於任何專案，`ck_agent_tasks_project_required` 保證其他任務仍有專案）；`incidents.diagnosis_task_id`：最近一次診斷任務。
- 權限碼 `ops.settings.manage` 由 seed 寫入；降級刪兩張表與欄位，診斷任務一併刪除。

## 維運報告（0016）

- `ops_reports`：週報、月報（`period_type`、`period_start`～`period_end`（不含）、`title`、`content` Markdown、`metrics` JSONB、`generated_at`、`generated_by` schedule／user、`generated_by_user_id`）。部分唯一索引 `(period_type, period_start) WHERE generated_by = 'schedule'`：同一期間的排程報告只有一份。
- 權限碼 `ops.reports.read`、`ops.reports.manage` 由 seed 寫入（不在 migration）；既有資料庫升級後要重跑 `make seed`。
- 降級直接刪表（報告內容會遺失）。
