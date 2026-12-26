# 資料庫 ERD

反映 Alembic migration `0001`～`0007`、`0009`、`0011`（`database/migrations/versions/`；`0008` 保留給 #69 的 event_outbox，`0010` 保留給 #81）與 ORM（`apps/api/app/models/`）。目前共 **28 張資料表**（不含 Alembic 自己的 `alembic_version`），以 PostgreSQL 15 實際 `alembic upgrade head` 後的結構核對過。改 schema 一律新增 migration，並同步本文件。

| migration | 新增 |
|---|---|
| `0001` | `organizations`、`departments`、`users`、`roles`、`permissions`、`user_roles`、`role_permissions`、`projects` |
| `0002` | `refresh_tokens`、`audit_logs`；`users.password_login_enabled` |
| `0003` | `project_members` |
| `0004` | `conversations`、`messages`、`attachments` |
| `0005` | `agents`、`llm_calls` |
| `0006` | `agent_tasks`、`agent_executions`、`task_events`、`specifications`；`messages.task_id`、`llm_calls.task_id` 補 FK |
| `0007` | `project_context`；`specifications` 加 `superseded` 狀態、`supersedes_id`、`confirmed_at`、`confirmed_by` 與「同專案同類型只有一份已確認」的唯一索引 |
| `0009` | `applications`、`app_versions`、`deployments`、`app_role_assignments`、`app_repositories`；`departments.manager_user_id`；既有 Project 回填 Application（P4-a #47，欄位依 Phase 3 #44） |
| `0011` | `code_services`、`code_service_builds`；`task_events.task_id` 改為可 NULL（建置事件，P4-c #51） |

```mermaid
erDiagram
    organizations ||--o{ departments : "organization_id"
    departments |o--o{ departments : "parent_id"
    departments ||--o{ users : "department_id"
    departments ||--o{ projects : "department_id"
    users ||--o{ projects : "owner_id"
    users ||--o{ user_roles : "user_id"
    roles ||--o{ user_roles : "role_id"
    roles ||--o{ role_permissions : "role_id"
    permissions ||--o{ role_permissions : "permission_id"
    users ||--o{ refresh_tokens : "user_id"
    users |o--o{ audit_logs : "user_id"
    projects ||--o{ project_members : "project_id"
    users ||--o{ project_members : "user_id"
    projects ||--o{ conversations : "project_id"
    users ||--o{ conversations : "created_by"
    conversations ||--o{ messages : "conversation_id"
    projects ||--o{ attachments : "project_id"
    conversations |o--o{ attachments : "conversation_id"
    messages |o--o{ attachments : "message_id"
    projects ||--o{ agent_tasks : "project_id"
    conversations |o--o{ agent_tasks : "conversation_id"
    agent_tasks |o--o{ agent_tasks : "parent_task_id"
    agents |o--o{ agent_tasks : "agent_id"
    agent_tasks ||--o{ agent_executions : "task_id"
    agent_tasks ||--o{ task_events : "task_id"
    projects ||--o{ task_events : "project_id"
    agent_tasks |o--o{ messages : "task_id"
    agent_tasks |o--o{ llm_calls : "task_id"
    projects |o--o{ llm_calls : "project_id"
    projects ||--o{ specifications : "project_id"
    conversations |o--o{ specifications : "conversation_id"
    agent_tasks |o--o{ specifications : "source_task_id"
    specifications |o--o{ specifications : "supersedes_id"
    projects ||--|| project_context : "project_id"
    agent_tasks |o--o{ project_context : "source_task_id"
    users |o--o{ departments : "manager_user_id"
    projects ||--|| applications : "project_id"
    users ||--o{ applications : "owner_id"
    departments ||--o{ applications : "department_id"
    applications ||--o{ app_versions : "application_id"
    app_versions |o--o{ applications : "test_version_id／current_version_id"
    agent_tasks |o--o{ app_versions : "source_task_id"
    specifications |o--o{ app_versions : "source_specification_id"
    applications ||--o{ deployments : "application_id"
    app_versions ||--o{ deployments : "app_version_id"
    applications ||--o{ app_role_assignments : "application_id"
    users |o--o{ app_role_assignments : "user_id"
    departments |o--o{ app_role_assignments : "department_id"
    roles |o--o{ app_role_assignments : "platform_role_code"
    applications ||--|| app_repositories : "application_id"
    applications ||--o{ code_services : "application_id"
    code_services ||--o{ code_service_builds : "service_id"
    code_service_builds |o--o| code_services : "current_build_id"
    agent_tasks |o--o{ code_service_builds : "task_id"
    users |o--o{ code_service_builds : "triggered_by"
```

## 共通欄位

多數表有下列三欄（ORM 的 `UUIDPrimaryKeyMixin` 與 `TimestampMixin`）：

| 欄位 | 型別 | 說明 |
|---|---|---|
| `id` | uuid，PK | 預設 `gen_random_uuid()`（ORM 端另有 `uuid4`） |
| `created_at` | timestamptz，NOT NULL | 預設 `now()` |
| `updated_at` | timestamptz，NOT NULL | 預設 `now()`；只有經 ORM／seed 更新時才會改，資料庫沒有 trigger |

**例外**（只有 `id` 與 `created_at`，沒有 `updated_at`）：`refresh_tokens`、`audit_logs`、`messages`、`attachments`、`llm_calls`、`agent_executions`（改用 `started_at`／`completed_at`）。`task_events` 的主鍵是 `bigint` identity（即 SSE 的事件 `id`），不是 uuid。下方各表只列共通欄位以外的欄位。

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
| `manager_user_id` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引（0009）；部門主管，給 Phase 3 簽核的「申請人部門主管」用，設定介面在 #81 |

## users

| 欄位 | 型別 | 限制 |
|---|---|---|
| `employee_no` | varchar(50) | NOT NULL，unique |
| `username` | varchar(100) | NOT NULL，unique |
| `email` | varchar(255) | NOT NULL，unique |
| `password_hash` | varchar(255) | 可 NULL（只用 SSO 的帳號）；Argon2id |
| `auth_provider` | varchar(30) | NOT NULL，預設 `local`（舊欄位，見下） |
| `external_subject` | varchar(255) | 可 NULL，unique；Entra ID 的 `<tid>:<oid>`（ADR-0013） |
| `department_id` | uuid | NOT NULL，FK → `departments.id`（RESTRICT），索引 |
| `password_login_enabled` | boolean | NOT NULL，預設 true（0002）；false 的帳號不能帳密登入，只能 SSO |
| `status` | varchar(20) | NOT NULL，預設 `active` |
| `last_login_at` | timestamptz | 可 NULL |

`auth_provider` 是 0001 留下的舊欄位：ADR-0013 之後登入方式不再用它區分（一人一個帳號、兩種登入方式），**程式沒有讀寫它**（只有 ORM 定義與預設值 `local`），保留是為了不破壞既有資料；要不要移除另開 issue。SSO 綁定看 `external_subject`。seed 只在設定 `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD` 時建立初始 System Admin（見 `database/README.md`）。

## roles

| 欄位 | 型別 | 限制 |
|---|---|---|
| `name` | varchar(100) | NOT NULL，unique |
| `code` | varchar(50) | NOT NULL，unique |

seed 的內建角色代碼：`system_admin`、`it_admin`、`department_admin`、`project_owner`、`developer`、`general_user`、`auditor`。可在畫面新增自訂角色。

## permissions

| 欄位 | 型別 | 限制 |
|---|---|---|
| `code` | varchar(100) | NOT NULL，unique，格式 `<資源>.<動作>` |
| `description` | text | 可 NULL |

seed 的 **22 個**權限碼（定義在 `apps/api/app/core/permissions.py`）：`users.read`、`users.manage`、`departments.read`、`departments.manage`、`roles.read`、`roles.manage`、`projects.read`、`projects.create`、`projects.manage`、`conversations.read`、`conversations.write`、`audit_logs.read`、`settings.manage`、`system.health.read`，Phase 2 的 `agents.read`、`agents.manage`、`ai.usage.read`、`ai.tasks.manage`，以及 P4-a（#47）的 `applications.read`、`applications.manage`、`contracts.confirm`、`gitea.admin`（#40 的 `code_services.read` 併入 `applications.read`；`code_services.manage` 依 #44 改用 `applications.manage`）。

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

`(role_id, permission_id)` unique。內建角色的權限對應由 seed 依 `permissions.py` 的 `ROLES` 寫入（只新增、不刪除，介面上調整過的不會被覆蓋）：System Admin 全部；IT Admin 全部扣掉 `users.manage`、`roles.manage`；Auditor 只有各資源的 `*.read`；其餘角色見該檔註解。

## refresh_tokens（0002）

| 欄位 | 型別 | 限制 |
|---|---|---|
| `user_id` | uuid | NOT NULL，FK → `users.id`（CASCADE），索引 |
| `token_hash` | varchar(64) | NOT NULL，unique；只存雜湊，不存 token 原文 |
| `expires_at` | timestamptz | NOT NULL |
| `revoked_at` | timestamptz | 可 NULL |
| `replaced_by` | uuid | 可 NULL，FK → `refresh_tokens.id`（SET NULL）；輪替後指向新 token，重用舊 token 即偵測到竊用 |
| `user_agent` | text | 可 NULL |
| `ip` | inet | 可 NULL |

## audit_logs（0002）

| 欄位 | 型別 | 限制 |
|---|---|---|
| `user_id` | uuid | 可 NULL（系統事件），FK → `users.id`（RESTRICT），索引 |
| `action` | varchar(100) | NOT NULL，索引 |
| `resource_type` | varchar(100) | NOT NULL |
| `resource_id` | varchar(255) | 可 NULL |
| `ip` | inet | 可 NULL |
| `request_id` | varchar(128) | 可 NULL |
| `details` | jsonb | NOT NULL，預設 `{}`；寫入前移除名稱含 `password`、`token`、`secret`、`authorization`、`cookie` 的欄位 |
| `created_at` | timestamptz | NOT NULL，索引 |

**append-only**：資料庫 trigger（`audit_logs_no_update_delete`、`audit_logs_no_truncate`）拒絕 UPDATE、DELETE、TRUNCATE，因此有稽核紀錄的使用者不能被刪除（RESTRICT），只能停用。

## projects

| 欄位 | 型別 | 限制 |
|---|---|---|
| `name` | varchar(200) | NOT NULL |
| `description` | text | 可 NULL |
| `owner_id` | uuid | NOT NULL，FK → `users.id`（RESTRICT），索引 |
| `department_id` | uuid | NOT NULL，FK → `departments.id`（RESTRICT），索引 |
| `status` | varchar(30) | NOT NULL，預設 `active` |

## project_members

專案成員（ADR-0010，0003）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `project_id` | uuid | NOT NULL，FK → `projects.id`（CASCADE） |
| `user_id` | uuid | NOT NULL，FK → `users.id`（CASCADE），索引 |
| `role` | varchar(20) | NOT NULL，預設 `member`，只能是 `owner`／`member` |

`(project_id, user_id)` unique。建立專案時建立者自動寫入 `owner`；`projects.owner_id` 是建立者，不能被移出成員。`projects.status` 目前使用 `active`、`published`、`archived`，封存（`archived`）預設不出現在列表。

## conversations（0004）

Project 底下的對話。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `project_id` | uuid | NOT NULL，FK → `projects.id`（CASCADE） |
| `title` | varchar(200) | NOT NULL |
| `status` | varchar(20) | NOT NULL，預設 `open`，只能是 `open`／`waiting_user`／`completed`／`archived` |
| `created_by` | uuid | NOT NULL，FK → `users.id`（RESTRICT），索引 |
| `last_message_at` | timestamptz | 可 NULL |

索引 `(project_id, last_message_at)`。

## messages（0004）

| 欄位 | 型別 | 限制 |
|---|---|---|
| `conversation_id` | uuid | NOT NULL，FK → `conversations.id`（CASCADE） |
| `role` | varchar(20) | NOT NULL，只能是 `user`／`agent`／`system` |
| `agent_code` | varchar(20) | 可 NULL（Agent 訊息才有） |
| `author_id` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |
| `content` | text | NOT NULL |
| `attachments` | jsonb | NOT NULL，預設 `[]`，附件 id 清單 |
| `task_id` | uuid | 可 NULL，FK → `agent_tasks.id`（SET NULL），索引（0006 補 FK）；需求訊息與 Agent 回覆都指向父任務 |
| `created_at` | timestamptz | NOT NULL（沒有 `updated_at`） |

索引 `(conversation_id, created_at)`。

## attachments（0004）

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

## agents（0005）

Agent 的**執行設定**（ADR-0005）：沒有 `system_prompt`、`tool_permissions`，那些在 `apps/agent-engine` 的程式碼裡。`code` 對應程式碼裡的 Agent。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `code` | varchar(50) | NOT NULL，unique（A01～A12） |
| `name` | varchar(100) | NOT NULL |
| `agent_type` | varchar(50) | NOT NULL |
| `model_provider` | varchar(50) | NOT NULL，預設 `anthropic`，CHECK 只能是 `anthropic`（ADR-0014） |
| `model_name` | varchar(100) | NOT NULL |
| `token_budget` | int | NOT NULL，> 0 |
| `timeout_seconds` | int | NOT NULL，> 0 |
| `max_retries` | int | NOT NULL，0～10 |
| `status` | varchar(20) | NOT NULL，預設 `disabled`，只能是 `enabled`／`disabled` |
| `implemented` | boolean | NOT NULL，預設 false；CHECK：`implemented OR status = 'disabled'`（未實作的 Agent 不能啟用） |

資料由 `database/seeds/seed.py` 依 `integrations/llm/jb_one_llm/agents_catalog.py` 同步：新增時寫預設值；已存在時只更新 `name`、`agent_type`、`implemented`，不覆寫 IT Admin 調過的模型、預算、逾時、重試與啟用狀態。12 個 Agent 見 `AGENTS_CATALOG.md`。

## llm_calls（0005）

AI Gateway 每次 Provider 呼叫（含重試）一筆，成功與失敗都寫。**不存 prompt 或回應原文**，只存遮罩後內容的 SHA-256 與遮罩命中類型與數量（ADR-0004）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `created_at` | timestamptz | NOT NULL，索引（沒有 `updated_at`） |
| `provider`、`model` | varchar | NOT NULL |
| `status` | varchar(20) | NOT NULL，只能是 `succeeded`／`failed` |
| `error_code`、`stop_reason` | varchar | 可 NULL |
| `stream` | boolean | NOT NULL，預設 false |
| `attempts` | int | NOT NULL，預設 1（這次呼叫實際打了幾次 Provider） |
| `input_tokens`、`output_tokens`、`latency_ms` | int | NOT NULL，>= 0 |
| `cost_twd` | numeric(14,4) | 可 NULL（缺價格的模型為 NULL，Gateway 同時記警告） |
| `masked_hits` | jsonb | NOT NULL，預設 `{}`；遮罩命中的類型與數量，不含原文 |
| `masked_prompt_hash` | varchar(64) | NOT NULL |
| `task_id` | uuid | 可 NULL，FK → `agent_tasks.id`（SET NULL），索引（0006 補 FK） |
| `agent_code` | varchar(50) | 可 NULL，索引（`system.test` 是模型管理頁的測試連線） |
| `project_id` | uuid | 可 NULL，FK → `projects.id`（SET NULL），索引 |
| `user_id` | uuid | 可 NULL，FK → `users.id`（SET NULL） |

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
| `implemented` | bool | false 時 status 只能是 `not_implemented`（CHECK） |
| `status` | varchar(30) | queued／running／waiting_user／succeeded／failed／cancelled／handed_over／not_implemented／skipped（0012 起；服務合約沒有服務時程式碼階段略過） |
| `input`、`result`、`error` | jsonb | `error`＝{code, message, stage, suggestion, detail_code}（失敗時 `result.error` 同一份；`code` 是原因代碼，見 `app/services/task_failures.py`）；因同時執行上限排隊時 `result.queue_position`＝第幾位；等待回覆時子任務 `result.questions`、`result.checkpoint`；等服務合約確認時子任務與父任務 `result` 另有 `waiting_reason`（`confirm_contract`）、`contract_id`、`contract_version`；重新執行後子任務 `input.budget_from_attempt`＝Token 預算從第幾次執行起算 |
| `budget_tokens`、`timeout_seconds`、`max_retries`、`retry_count` | int | 建立時取自 `agents`；`retry_count` 是父任務被重新執行的次數（`POST /ai/tasks/{id}/retry`，上限 `max_retries`；CHECK `retry_count <= max_retries + 1`） |
| `cancel_requested` | bool | 取消／接管請求：worker 在階段開始前與每次模型呼叫前檢查後停止 |
| `started_at`、`completed_at` | timestamptz | 可 NULL |

索引 `(project_id, created_at)`。

## agent_executions（0006）

沒有 `updated_at`。`task_id`（FK CASCADE，索引）、`attempt`（與 task_id unique）、`agent_code`、`model_name`、`token_input`、`token_output`、`cost_twd` numeric(14,4)、`engine_version`（git commit，ADR-0005）、`log` jsonb（`{at, type, ...}` 清單：status／step／llm_call／llm_error／tool／warning）、`status`（running／succeeded／failed／cancelled）、`started_at`、`completed_at`。

## task_events（0006）

SSE 的來源（事件先寫這張表、commit 後才經 Redis 推播）；沒有 `updated_at`、主鍵不是 uuid：`id` bigint identity（SSE event id）、`task_id`（FK CASCADE；0011 起可 NULL：手動建置的 `build.*` 事件不屬於任何 AI 任務）、`project_id`（FK CASCADE）、`event_type`（`task.status`、`stage.started`、`stage.completed`、`stage.failed`、`message.created`、`document.created`、`usage.updated`、`build.started`、`build.check`、`build.completed`、`build.failed`；`heartbeat` 不寫入）、`payload` jsonb、`created_at`。索引 `(project_id, id)`、`(task_id, id)`。

## specifications（0006）

`project_id`（FK CASCADE）、`conversation_id`（FK SET NULL）、`source_task_id`（FK → agent_tasks，SET NULL）、`document_type`（prd／srs／user_stories／acceptance_criteria／business_rules／structured／service_contract）、`content` text（Markdown）或 `structured` jsonb（structured 類型只有 `structured`；0012 起 `service_contract` 兩者都有，CHECK）、`version`（> 0）、`status`（draft／confirmed／superseded，0007 加 superseded）。`(conversation_id, document_type, version)` unique。

0007 新增：`supersedes_id`（FK → specifications，SET NULL；同對話同類型的上一版）、`confirmed_at`、`confirmed_by`（FK → users，SET NULL）；partial unique index `uq_specifications_confirmed_project_type`（`project_id, document_type` WHERE `status = 'confirmed'`）保證同專案同類型只有一份已確認。

## project_context（0007）

每個專案一筆 AI 專案摘要：`project_id`（FK CASCADE，unique）、`summary` text、`token_estimate`（>= 0）、`source_task_id`（FK → agent_tasks，SET NULL；最後一次由任務更新）、`updated_by`（FK → users，SET NULL；手動重新整理的人）、`created_at`、`updated_at`。

## applications（0009）

一個 Project 一個 Application（ADR-0003），建立 Project 時同一個交易建立；0009 回填既有 Project。欄位依 Phase 3（#44），#47 另加 `gitea_repo`。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `project_id` | uuid | NOT NULL，unique，FK → `projects.id`（CASCADE） |
| `code` | varchar(40) | NOT NULL，unique，CHECK `^[a-z][a-z0-9_]{1,39}$`；應用代碼＝Gitea repo 名稱＝之後的應用 schema `app_<code>_test` |
| `name` | varchar(200) | NOT NULL（預設沿用 Project 名稱） |
| `status` | varchar(20) | NOT NULL，預設 `draft`，只能是 `draft`／`testing` |
| `test_version_id` | uuid | 可 NULL，FK → `app_versions.id`（SET NULL）；測試環境目前的版本 |
| `current_version_id` | uuid | 可 NULL，FK → `app_versions.id`（SET NULL）；預留給正式環境（Phase 5） |
| `owner_id` | uuid | NOT NULL，FK → `users.id`（RESTRICT），索引 |
| `department_id` | uuid | NOT NULL，FK → `departments.id`（RESTRICT），索引 |
| `gitea_repo` | varchar(200) | 可 NULL，unique；`owner/name`，repo、分支保護、Agent token 都完成才填 |

代碼規則：Project 名稱轉 slug（小寫英數，其他字元變 `_`；沒有英數字時 `app`；不是英文字母開頭時加 `app_`）截到 33 字＋`_`＋Project id 前 6 碼，重複時加長（`services/applications.py` 與 migration 0009 同一套規則）。

## app_versions（0009）

一個版本＝一份 Application DSL（ADR-0001）＋程式碼服務的 image digest（ADR-0002）＋應用 repo 的 commit（ADR-0006）。欄位依 #44，#47 另加 `services`、`git_commit_hash`。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；`(application_id, version)` unique |
| `version` | int | NOT NULL，> 0，同一應用內遞增 |
| `dsl` | jsonb | NOT NULL |
| `dsl_version` | varchar(20) | NOT NULL |
| `status` | varchar(20) | NOT NULL，預設 `validated`，只能是 `validated`／`deployed`／`superseded`／`rejected` |
| `change_summary` | text | 可 NULL |
| `source_task_id` | uuid | 可 NULL，FK → `agent_tasks.id`（SET NULL），索引 |
| `source_specification_id` | uuid | 可 NULL，FK → `specifications.id`（SET NULL），索引 |
| `created_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |
| `services` | jsonb | NOT NULL，預設 `{}`；程式碼服務名稱 → image digest |
| `git_commit_hash` | varchar(64) | 可 NULL；應用 repo 的 commit |

## deployments（0009）

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；索引 `(application_id, created_at)` |
| `app_version_id` | uuid | NOT NULL，FK → `app_versions.id`（RESTRICT），索引 |
| `environment` | varchar(20) | NOT NULL，預設 `test`，目前只能是 `test`（正式環境 Phase 5 再擴充） |
| `status` | varchar(20) | NOT NULL，預設 `queued`，只能是 `queued`／`running`／`succeeded`／`failed` |
| `plan`、`log` | jsonb | NOT NULL，預設 `{}`、`[]`；DDL 計畫與執行結果。`plan.services` 是程式碼服務代理讀的位址表，格式見 [CODE_SERVICES.md](CODE_SERVICES.md)「`deployments.plan.services` 的格式」 |
| `deployed_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |
| `rollback_from` | uuid | 可 NULL，FK → `app_versions.id`（SET NULL）；回復部署時從哪個版本切回來 |
| `started_at`、`completed_at` | timestamptz | 可 NULL |

不建 `app_environments`：環境目前指向哪個版本看 `applications.test_version_id`，部署歷程看這張表（#44）。

## app_role_assignments（0009）

把使用者、部門或平台角色指派到 DSL 宣告的應用角色（API 在 #81）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE） |
| `role_code` | varchar(48) | NOT NULL；DSL 的角色代碼 |
| `user_id` | uuid | 可 NULL，FK → `users.id`（CASCADE），索引 |
| `department_id` | uuid | 可 NULL，FK → `departments.id`（CASCADE），索引 |
| `platform_role_code` | varchar(50) | 可 NULL，FK → `roles.code`（CASCADE，ON UPDATE CASCADE），索引 |
| `include_descendants` | boolean | NOT NULL，預設 false；只有部門指派可以是 true（CHECK） |

CHECK：`user_id`、`department_id`、`platform_role_code` 恰好一個有值。唯一索引 `uq_app_role_assignments_target`（`application_id, role_code, user_id, department_id, platform_role_code`，`NULLS NOT DISTINCT`）避免重複指派。

## app_repositories（0009）

應用 repo 的建立狀態與加密的 Agent token（ADR-0006）。和 `applications` 分開，讓之後只給 worker 讀（Phase 3 的 `runtime` 資料庫角色只 GRANT `applications`）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，unique，FK → `applications.id`（CASCADE） |
| `status` | varchar(20) | NOT NULL，預設 `pending`，只能是 `pending`／`ready`／`failed` |
| `attempts` | int | NOT NULL，預設 0，>= 0；實際呼叫 Gitea 的次數 |
| `last_error_code`、`last_error` | varchar(50)、text | 可 NULL；上次失敗的原因（不含憑證） |
| `last_attempt_at`、`provisioned_at` | timestamptz | 可 NULL |
| `agent_username` | varchar(100) | 可 NULL；repo 專屬的受限 Gitea 帳號 |
| `token_name` | varchar(100) | 可 NULL |
| `token_ciphertext` | text | 可 NULL；Agent token 的 Fernet 密文（金鑰 `SECRETS_ENCRYPTION_KEY`），只有 worker 解密 |
| `token_created_at` | timestamptz | 可 NULL |

## code_services（0011）

程式碼服務（ADR-0002，P4-c #51）：一個服務＝應用 repo 的一個子目錄（`name`）＝一個 container。由 `POST /applications/{id}/services/sync` 讀 `jb-one.manifest.json` 建立，P4-f 的 Agent 之後也會呼叫同一個 service 函式（`upsert_service`）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；`(application_id, name)` unique |
| `name` | varchar(32) | NOT NULL，CHECK `^[a-z][a-z0-9_]{1,31}$`（與 `jb_one_codegen` 的服務名稱規則相同） |
| `kind` | varchar(10) | NOT NULL，只能是 `api`／`page` |
| `purpose` | text | 可 NULL |
| `status` | varchar(20) | NOT NULL，預設 `active`，只能是 `active`／`archived` |
| `current_build_id` | uuid | 可 NULL，FK → `code_service_builds.id`（SET NULL；循環 FK 最後才加）；最近一次觸發的建置 |

## code_service_builds（0011）

一次建置與品質檢查。狀態機 `queued → building → checking → passed | failed`（`queued`、`building` 也可以直接 `failed`）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `service_id` | uuid | NOT NULL，FK → `code_services.id`（CASCADE）；索引 `(service_id, created_at)` |
| `trigger` | varchar(20) | NOT NULL，只能是 `agent`／`manual`／`merge` |
| `git_branch` | varchar(255) | NOT NULL |
| `git_commit` | varchar(64) | NOT NULL；手動建置在觸發時解析分支的 head |
| `pr_number` | int | 可 NULL，> 0；Agent 開 PR 後的建置才有 |
| `status` | varchar(20) | NOT NULL，預設 `queued`，只能是 `queued`／`building`／`checking`／`passed`／`failed`；索引 `(status, created_at)` |
| `checks` | jsonb | NOT NULL，預設 `[]`；每項檢查 `{name, label, status, summary, details[], duration_ms}`（`build`、`secret_scan`、`dockerfile_user`、`ruff`／`mypy`／`pytest` 或 `eslint`／`tsc`／`vitest`） |
| `image_digest` | varchar(128) | 可 NULL；image 建出來就有（檢查失敗也保留） |
| `duration_ms` | int | 可 NULL，>= 0 |
| `log_path` | varchar(500) | 可 NULL；相對於 `BUILD_LOG_ROOT` 的路徑 `<service_id>/<build_id>.log` |
| `attempt` | int | NOT NULL，預設 1，> 0；第幾次修正（重試＋1） |
| `task_id` | uuid | 可 NULL，FK → `agent_tasks.id`（SET NULL），索引；觸發的 AI 任務 |
| `error_code`、`error_message` | varchar(50)、text | 可 NULL；`CHECKS_FAILED`、`SANDBOX_BUILD_FAILED`、`SANDBOX_UNAVAILABLE`、`SANDBOX_SOURCE_INVALID`、`REPO_NOT_READY`、`QUEUE_UNAVAILABLE`、`STALE_BUILD`、`INTERNAL_ERROR` |
| `triggered_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |
| `retry_of` | uuid | 可 NULL，FK → `code_service_builds.id`（SET NULL） |
| `started_at`、`finished_at` | timestamptz | 可 NULL |

與 #40 的差異：`duration` 落成 `duration_ms`；另加 `error_code`／`error_message`、`triggered_by`、`retry_of`、`started_at`／`finished_at`。`merged` 狀態留給 P4-g（合併時再擴充 CHECK）。`app_versions.services` 與 `deployments` 這張票不動。

## 與規格書 5.1、5.2 的差異

- 連結表（`user_roles`、`role_permissions`）另有自己的 `id` 與時間欄位。
- 規格書 5.1 列的 `created_by`、`deleted_at`：只有部分表有 `created_by`（`conversations`、`attachments`、`agent_tasks`），沒有任何表有 `deleted_at`；Project 與對話用 `status = archived` 封存，不實體刪除。
- `status` 只有 `organizations`、`users`、`projects`、`conversations`、`agents`、`agent_tasks`、`agent_executions`、`specifications`、`applications`、`app_versions`、`deployments`、`app_repositories`、`code_services`、`code_service_builds` 有。
- 規格書 5.2 E 的 `data_models`、`pages`、`api_definitions`、`workflows` 不建表，都在 `app_versions.dsl` 裡（ADR-0001）；`applications` 沒有 `generation_mode`、`app_type`（ADR-0002）；`app_environments` 不建，改看 `deployments` 與 `applications.test_version_id`（#44）。
- `projects` 多了 `department_id`（ADR-0010 的部門可見範圍需要）。
- `agents` 沒有 `system_prompt`、`tool_permissions`（ADR-0005），多 `implemented`，`model_provider` 只允許 `anthropic`（ADR-0014）。
- 任務表的 `output` 改為 `result`（jsonb）；新增 `task_events`、`llm_calls`、`project_context`（Phase 2 決定）。
- `users.auth_provider` 已不適用（ADR-0013），見 `users` 一節。

## 尚未建立

需求（requirements）、測試與正式部署、知識庫（`knowledge_*`，Phase 6）等表。

平台資料表目前建在 PostgreSQL 預設的 `public` schema；各應用獨立 schema 與 DB Role（規格書 5.4、ADR-0001）尚未實作，平台自己仍用 PostgreSQL 超級使用者連線（見 `SECURITY.md`）。
