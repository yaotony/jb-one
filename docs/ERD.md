# 資料庫 ERD

反映 Alembic migration `0001`（`database/migrations/versions/0001_initial_platform_tables.py`）與 ORM（`apps/api/app/models/`）。目前共**八張表**。改 schema 一律新增 migration，並同步本文件。

```mermaid
erDiagram
    organizations ||--o{ departments : "organization_id"
    departments |o--o{ departments : "parent_id"
    departments ||--o{ users : "department_id"
    departments ||--o{ projects : "department_id"
    users ||--o{ projects : "owner_id"
    projects ||--o{ project_members : "project_id"
    users ||--o{ project_members : "user_id"
    users ||--o{ user_roles : "user_id"
    roles ||--o{ user_roles : "role_id"
    roles ||--o{ role_permissions : "role_id"
    permissions ||--o{ role_permissions : "permission_id"
```

## 共通欄位

八張表都有下列三欄：

| 欄位 | 型別 | 說明 |
|---|---|---|
| `id` | uuid，PK | 預設 `gen_random_uuid()`（ORM 端另有 `uuid4`） |
| `created_at` | timestamptz，NOT NULL | 預設 `now()` |
| `updated_at` | timestamptz，NOT NULL | 預設 `now()`；只有經 ORM／seed 更新時才會改，資料庫沒有 trigger |

## organizations

| 欄位 | 型別 | 限制 |
|---|---|---|
| `name` | varchar(150) | NOT NULL |
| `code` | varchar(50) | NOT NULL，unique |
| `status` | varchar(20) | NOT NULL，預設 `active` |

第一版只有一筆（ADR-0009）。

## departments

| 欄位 | 型別 | 限制 |
|---|---|---|
| `organization_id` | uuid | NOT NULL，FK → `organizations.id`（RESTRICT），索引 |
| `parent_id` | uuid | 可 NULL，FK → `departments.id`（RESTRICT），索引 |
| `name` | varchar(150) | NOT NULL |
| `code` | varchar(50) | NOT NULL；`(organization_id, code)` unique |

## users

| 欄位 | 型別 | 限制 |
|---|---|---|
| `employee_no` | varchar(50) | NOT NULL，unique |
| `username` | varchar(100) | NOT NULL，unique |
| `email` | varchar(255) | NOT NULL，unique |
| `password_hash` | varchar(255) | 可 NULL（只用 SSO 的帳號） |
| `auth_provider` | varchar(30) | NOT NULL，預設 `local` |
| `external_subject` | varchar(255) | 可 NULL，unique；Entra ID 的 `tid`＋`oid`（ADR-0013） |
| `department_id` | uuid | NOT NULL，FK → `departments.id`（RESTRICT），索引 |
| `status` | varchar(20) | NOT NULL，預設 `active` |
| `last_login_at` | timestamptz | 可 NULL |

Phase 0 只建欄位，沒有登入功能，seed 不建立任何使用者。

## roles

| 欄位 | 型別 | 限制 |
|---|---|---|
| `name` | varchar(100) | NOT NULL，unique |
| `code` | varchar(50) | NOT NULL，unique |

seed 的角色代碼：`system_admin`、`it_admin`、`department_admin`、`project_owner`、`developer`、`general_user`、`auditor`。

## permissions

| 欄位 | 型別 | 限制 |
|---|---|---|
| `code` | varchar(100) | NOT NULL，unique，格式 `<資源>.<動作>` |
| `description` | text | 可 NULL |

seed 的 12 個權限碼：`users.read`、`users.manage`、`departments.read`、`departments.manage`、`roles.read`、`roles.manage`、`projects.read`、`projects.create`、`projects.manage`、`audit_logs.read`、`settings.manage`、`system.health.read`。

## user_roles

| 欄位 | 型別 | 限制 |
|---|---|---|
| `user_id` | uuid | NOT NULL，FK → `users.id`（CASCADE） |
| `role_id` | uuid | NOT NULL，FK → `roles.id`（CASCADE），索引 |

`(user_id, role_id)` unique。

## role_permissions

| 欄位 | 型別 | 限制 |
|---|---|---|
| `role_id` | uuid | NOT NULL，FK → `roles.id`（CASCADE） |
| `permission_id` | uuid | NOT NULL，FK → `permissions.id`（CASCADE），索引 |

`(role_id, permission_id)` unique。seed 只把全部權限指派給 `system_admin`，其他角色的對應留到 Phase 1。

## projects

| 欄位 | 型別 | 限制 |
|---|---|---|
| `name` | varchar(200) | NOT NULL |
| `description` | text | 可 NULL |
| `owner_id` | uuid | NOT NULL，FK → `users.id`（RESTRICT），索引 |
| `department_id` | uuid | NOT NULL，FK → `departments.id`（RESTRICT），索引 |
| `status` | varchar(30) | NOT NULL，預設 `active` |

## project_members

專案成員（ADR-0010，migration 0003）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `project_id` | uuid | NOT NULL，FK → `projects.id`（CASCADE） |
| `user_id` | uuid | NOT NULL，FK → `users.id`（CASCADE），索引 |
| `role` | varchar(20) | NOT NULL，預設 `member`，只能是 `owner`／`member` |

`(project_id, user_id)` unique。建立專案時建立者自動寫入 `owner`；`projects.owner_id` 是建立者，不能被移出成員。`projects.status` 目前使用 `active`、`published`、`archived`，封存（`archived`）預設不出現在列表。

## conversations

Project 底下的對話（migration 0004）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `project_id` | uuid | NOT NULL，FK → `projects.id`（CASCADE） |
| `title` | varchar(200) | NOT NULL |
| `status` | varchar(20) | NOT NULL，預設 `open`，只能是 `open`／`waiting_user`／`completed`／`archived` |
| `created_by` | uuid | NOT NULL，FK → `users.id`（RESTRICT），索引 |
| `last_message_at` | timestamptz | 可 NULL |

索引 `(project_id, last_message_at)`。

## messages

| 欄位 | 型別 | 限制 |
|---|---|---|
| `conversation_id` | uuid | NOT NULL，FK → `conversations.id`（CASCADE） |
| `role` | varchar(20) | NOT NULL，只能是 `user`／`agent`／`system` |
| `agent_code` | varchar(20) | 可 NULL（Agent 訊息才有） |
| `author_id` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |
| `content` | text | NOT NULL |
| `attachments` | jsonb | NOT NULL，預設 `[]`，附件 id 清單 |
| `task_id` | uuid | 可 NULL，FK → `agent_tasks.id`（SET NULL），索引；需求訊息與 Agent 回覆都指向父任務 |
| `created_at` | timestamptz | NOT NULL（沒有 `updated_at`） |

索引 `(conversation_id, created_at)`。

## attachments

| 欄位 | 型別 | 限制 |
|---|---|---|
| `project_id` | uuid | NOT NULL，FK → `projects.id`（CASCADE），索引 |
| `conversation_id` | uuid | 可 NULL，FK → `conversations.id`（SET NULL），索引 |
| `message_id` | uuid | 可 NULL，FK → `messages.id`（SET NULL），索引 |
| `filename` | varchar(255) | NOT NULL，原檔名（只用在下載時的 Content-Disposition） |
| `mime` | varchar(100) | NOT NULL |
| `size_bytes` | bigint | NOT NULL |
| `storage_path` | varchar(500) | NOT NULL，相對於 `ATTACHMENT_ROOT` |
| `extracted_text` | text | 可 NULL |
| `thumbnail_path` | varchar(500) | 可 NULL（圖片才有） |
| `classification` | varchar(30) | 可 NULL，資料分級（預留） |
| `created_by` | uuid | NOT NULL，FK → `users.id`（RESTRICT），索引 |
| `created_at` | timestamptz | NOT NULL |

## agent_tasks（0006）

Orchestrator 的任務樹：父任務（`agent_code` A01、`task_type` generate、`parent_task_id` NULL）代表整次生成，子任務對應各階段。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `project_id` | uuid | NOT NULL，FK → `projects.id`（CASCADE） |
| `conversation_id` | uuid | 可 NULL，FK → `conversations.id`（SET NULL），索引 |
| `parent_task_id` | uuid | 可 NULL，FK → `agent_tasks.id`（CASCADE），索引 |
| `agent_id` | uuid | 可 NULL，FK → `agents.id`（SET NULL），索引 |
| `agent_code` | varchar(50) | NOT NULL |
| `created_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |
| `task_type`、`stage`、`name` | varchar | 子任務的 `stage`：requirement、architecture… |
| `order_index` | int | 階段順序 |
| `implemented` | bool | false 時 status 只能是 `not_implemented` |
| `status` | varchar(30) | queued／running／waiting_user／succeeded／failed／cancelled／handed_over／not_implemented |
| `input`、`result`、`error` | jsonb | `error`＝{code, message, stage, suggestion, detail_code}（失敗時 `result.error` 同一份；`code` 是原因代碼，見 `app/services/task_failures.py`，#29）；因同時執行上限排隊時 `result.queue_position`＝第幾位；重新執行後子任務 `input.budget_from_attempt`＝Token 預算從第幾次執行起算 |
| `budget_tokens`、`timeout_seconds`、`max_retries`、`retry_count` | int | 建立時取自 `agents`；`retry_count` 是父任務被重新執行的次數（`POST /ai/tasks/{id}/retry`，上限 `max_retries`） |
| `cancel_requested` | bool | 取消／接管請求（#29）：worker 在階段開始前與每次模型呼叫前檢查後停止 |
| `started_at`、`completed_at` | timestamptz | 可 NULL |

索引 `(project_id, created_at)`。

## agent_executions（0006）

`task_id`（FK CASCADE）、`attempt`（與 task_id unique）、`agent_code`、`model_name`、`token_input`、`token_output`、`cost_twd` numeric(14,4)、`engine_version`（git commit，ADR-0005）、`log` jsonb（`{at, type, ...}` 清單：status／step／llm_call／llm_error／tool／warning）、`status`（running／succeeded／failed／cancelled）、`started_at`、`completed_at`。

## task_events（0006）

SSE 的來源：`id` bigint identity（SSE event id）、`task_id`（FK CASCADE）、`project_id`（FK CASCADE）、`event_type`、`payload` jsonb、`created_at`。索引 `(project_id, id)`、`(task_id, id)`。

## specifications（0006）

`project_id`（FK CASCADE）、`conversation_id`（FK SET NULL）、`source_task_id`（FK → agent_tasks，SET NULL）、`document_type`（prd／srs／user_stories／acceptance_criteria／business_rules／structured）、`content` text（Markdown）或 `structured` jsonb（只有 structured 類型，CHECK）、`version`（> 0）、`status`（draft／confirmed／superseded，0007 加 superseded）。`(conversation_id, document_type, version)` unique。

0007（#28）新增：`supersedes_id`（FK → specifications，SET NULL；同對話同類型的上一版）、`confirmed_at`、`confirmed_by`（FK → users，SET NULL）；partial unique index `uq_specifications_confirmed_project_type`（`project_id, document_type` WHERE `status = 'confirmed'`）保證同專案同類型只有一份已確認。

## project_context（0007）

每個專案一筆 AI 專案摘要：`project_id`（FK CASCADE，unique）、`summary` text、`token_estimate`（>= 0）、`source_task_id`（FK → agent_tasks，SET NULL；最後一次由任務更新）、`updated_by`（FK → users，SET NULL；手動重新整理的人）、`created_at`、`updated_at`。

## 與規格書 5.1、5.2 的差異

- 連結表（`user_roles`、`role_permissions`）另有自己的 `id` 與時間欄位。
- 規格書 5.1 列的 `created_by`、`deleted_at` 目前沒有任何表有。
- `status` 只有 `organizations`、`users`、`projects` 有。
- `projects` 多了 `department_id`（ADR-0010 的部門可見範圍需要）。

## 尚未建立

`audit_logs` 已在 migration 0002 建立，Agent 任務與規格文件在 0006 建立，專案上下文（project_context）在 0007 建立，以下尚未建立：需求（requirements）、應用與版本（含 `applications.project_id` unique，ADR-0003）、測試與部署、知識庫等表。`agents` 不含 `system_prompt`、`tool_permissions`（ADR-0005）。

平台資料表目前建在 PostgreSQL 預設的 `public` schema；各應用獨立 schema 與 DB Role（規格書 5.4、ADR-0001）尚未實作。
