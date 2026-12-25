# 資料庫 ERD

反映 Alembic migration `0001`～`0009`（`database/migrations/versions/`）與 ORM（`apps/api/app/models/`）。目前共 **26 張資料表**（不含 Alembic 自己的 `alembic_version`），以 PostgreSQL 15 實際 `alembic upgrade head` 後的結構核對過。改 schema 一律新增 migration，並同步本文件。

| migration | 新增 |
|---|---|
| `0001` | `organizations`、`departments`、`users`、`roles`、`permissions`、`user_roles`、`role_permissions`、`projects` |
| `0002` | `refresh_tokens`、`audit_logs`；`users.password_login_enabled` |
| `0003` | `project_members` |
| `0004` | `conversations`、`messages`、`attachments` |
| `0005` | `agents`、`llm_calls` |
| `0006` | `agent_tasks`、`agent_executions`、`task_events`、`specifications`；`messages.task_id`、`llm_calls.task_id` 補 FK |
| `0007` | `project_context`；`specifications` 加 `superseded` 狀態、`supersedes_id`、`confirmed_at`、`confirmed_by` 與「同專案同類型只有一份已確認」的唯一索引 |
| `0008` | `backup_runs`（資料庫備份紀錄，Phase 7） |
| `0009` | `incidents`、`incident_events`、`alert_rules`、`notifications`（異常紀錄、告警規則、平台內通知，Phase 7 #48） |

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
    users |o--o{ backup_runs : "requested_by"
    incidents ||--o{ incident_events : "incident_id"
    users |o--o{ incidents : "assigned_to"
    users |o--o{ incident_events : "actor_user_id"
    agent_tasks |o--o{ incident_events : "task_id"
    users |o--o{ alert_rules : "updated_by"
    users ||--o{ notifications : "user_id"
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

seed 的 **24 個**權限碼（定義在 `apps/api/app/core/permissions.py`）：`users.read`、`users.manage`、`departments.read`、`departments.manage`、`roles.read`、`roles.manage`、`projects.read`、`projects.create`、`projects.manage`、`conversations.read`、`conversations.write`、`audit_logs.read`、`settings.manage`、`system.health.read`，以及 Phase 2 的 `agents.read`、`agents.manage`、`ai.usage.read`、`ai.tasks.manage`，Phase 7 的 `ops.backups.read`、`ops.backups.manage`、`ops.incidents.read`、`ops.incidents.manage`、`ops.rules.manage`、`ops.overview.read`。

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
| `status` | varchar(30) | queued／running／waiting_user／succeeded／failed／cancelled／handed_over／not_implemented |
| `input`、`result`、`error` | jsonb | `error`＝{code, message, stage, suggestion, detail_code}（失敗時 `result.error` 同一份；`code` 是原因代碼，見 `app/services/task_failures.py`）；因同時執行上限排隊時 `result.queue_position`＝第幾位；等待回覆時子任務 `result.questions`、`result.checkpoint`；重新執行後子任務 `input.budget_from_attempt`＝Token 預算從第幾次執行起算 |
| `budget_tokens`、`timeout_seconds`、`max_retries`、`retry_count` | int | 建立時取自 `agents`；`retry_count` 是父任務被重新執行的次數（`POST /ai/tasks/{id}/retry`，上限 `max_retries`；CHECK `retry_count <= max_retries + 1`） |
| `cancel_requested` | bool | 取消／接管請求：worker 在階段開始前與每次模型呼叫前檢查後停止 |
| `started_at`、`completed_at` | timestamptz | 可 NULL |

索引 `(project_id, created_at)`。

## agent_executions（0006）

沒有 `updated_at`。`task_id`（FK CASCADE，索引）、`attempt`（與 task_id unique）、`agent_code`、`model_name`、`token_input`、`token_output`、`cost_twd` numeric(14,4)、`engine_version`（git commit，ADR-0005）、`log` jsonb（`{at, type, ...}` 清單：status／step／llm_call／llm_error／tool／warning）、`status`（running／succeeded／failed／cancelled）、`started_at`、`completed_at`。

## task_events（0006）

SSE 的來源（事件先寫這張表、commit 後才經 Redis 推播）；沒有 `updated_at`、主鍵不是 uuid：`id` bigint identity（SSE event id）、`task_id`（FK CASCADE）、`project_id`（FK CASCADE）、`event_type`（`task.status`、`stage.started`、`stage.completed`、`stage.failed`、`message.created`、`document.created`、`usage.updated`；`heartbeat` 不寫入）、`payload` jsonb、`created_at`。索引 `(project_id, id)`、`(task_id, id)`。

## specifications（0006）

`project_id`（FK CASCADE）、`conversation_id`（FK SET NULL）、`source_task_id`（FK → agent_tasks，SET NULL）、`document_type`（prd／srs／user_stories／acceptance_criteria／business_rules／structured）、`content` text（Markdown）或 `structured` jsonb（只有 structured 類型，CHECK）、`version`（> 0）、`status`（draft／confirmed／superseded，0007 加 superseded）。`(conversation_id, document_type, version)` unique。

0007 新增：`supersedes_id`（FK → specifications，SET NULL；同對話同類型的上一版）、`confirmed_at`、`confirmed_by`（FK → users，SET NULL）；partial unique index `uq_specifications_confirmed_project_type`（`project_id, document_type` WHERE `status = 'confirmed'`）保證同專案同類型只有一份已確認。

## project_context（0007）

每個專案一筆 AI 專案摘要：`project_id`（FK CASCADE，unique）、`summary` text、`token_estimate`（>= 0）、`source_task_id`（FK → agent_tasks，SET NULL；最後一次由任務更新）、`updated_by`（FK → users，SET NULL；手動重新整理的人）、`created_at`、`updated_at`。

## backup_runs（0008）

資料庫備份紀錄（#46），每次備份（排程或手動）一筆；寫入者是 ops-worker（`jb_one_worker.backups`），api 只建手動觸發的 queued 紀錄。說明見 `docs/OPERATIONS.md`〈備份與還原〉。

| 欄位 | 型別 | 說明 |
|---|---|---|
| `kind` | varchar(20)，預設 `postgres` | 種類，CHECK `postgres`／`gitea`；目前只有 `postgres`（平台庫 pg_dump），`gitea` 為母單 #43 預留 |
| `status` | varchar(20) | CHECK `queued`／`running`／`succeeded`／`failed` |
| `trigger` | varchar(20) | CHECK `scheduled`（beat）／`manual`（API 或 `make backup-now`） |
| `requested_by` | uuid，FK → users（SET NULL） | 手動觸發的人；排程與 `make backup-now` 為 NULL |
| `size_bytes` | bigint | 備份檔大小（成功才有；CHECK >= 0） |
| `location` | varchar(1024) | 備份檔在 ops-worker 裡的路徑（成功才有；保留天數到期的檔案會被刪，紀錄保留） |
| `started_at`、`finished_at` | timestamptz | 可 NULL；`finished_at` 有索引（Dashboard 取最後結束的一筆） |
| `error` | text | 失敗原因（給人看，最多 2000 字；失敗另寫稽核 `ops.backup.failed`） |
| `details` | jsonb，預設 `{}` | 成功時的摘要：`tables`（資料表數）、`rows`（總筆數）、`pruned`（這次清除的過期檔名）、清除失敗時 `prune_error` |

另有 `created_at`（索引，列表排序）、`updated_at`。

## incidents（0009）

異常紀錄（#48）：一筆可以追蹤到關閉的異常，來源是 Alertmanager 告警或 worker 偵測到的內部事件。狀態機與合併規則見 `docs/API_SPEC.md`〈異常紀錄與告警〉。

| 欄位 | 型別 | 說明 |
|---|---|---|
| `rule_code` | varchar(100)，索引 | 告警規則代碼（沒有對應規則的告警是 alertname） |
| `target` | varchar(255)，預設 `''` | 目標（服務、佇列、掛載點、任務 id、agent_code…） |
| `fingerprint` | varchar(255) | `<rule_code>:<target>`（太長時改雜湊）；partial unique index `uq_incidents_open_fingerprint`（WHERE `status` 不是 resolved／false_positive）保證同指紋只有一筆未關閉 |
| `severity` | varchar(20) | CHECK `critical`／`high`／`medium`／`low` |
| `status` | varchar(30)，預設 `open` | CHECK `open`／`acknowledged`／`diagnosing`／`auto_fixing`／`waiting_human`／`resolved`／`false_positive` |
| `source` | varchar(20) | CHECK `alertmanager`／`internal` |
| `service` | varchar(100)，索引 | 受影響的服務 |
| `application_id` | uuid，索引 | 受影響的 Application；**暫無 FK**（`applications` 在 Phase 3 建立後補上） |
| `title`、`summary` | varchar(200)、text | 標題與說明 |
| `first_seen`、`last_seen` | timestamptz | CHECK `last_seen >= first_seen`；`last_seen` 有索引，另有 `(status, last_seen)` 索引 |
| `resolved_at` | timestamptz | 關閉時間（resolved 與 false_positive 都寫） |
| `source_recovered_at` | timestamptz | Alertmanager 回報已恢復的時間（不代表關閉；再次觸發時清掉） |
| `occurrence_count` | integer，預設 1 | CHECK >= 1；同指紋未關閉時每次新的觸發 +1 |
| `diagnosis` | jsonb | Maintenance Agent 的診斷（P7-d） |
| `assigned_to` | uuid，FK → users（SET NULL），索引 | 負責人 |

另有 `id`、`created_at`、`updated_at`。

## incident_events（0009）

異常的時間軸，也是維運中心 SSE 的來源（先寫這張表、commit 後才經 Redis 推播）；沒有 `updated_at`、主鍵 `id` bigint identity（SSE event id）。`incident_id`（FK CASCADE）、`type`（CHECK `alert`／`diagnosis`／`action`／`verification`／`note`／`status_change`）、`actor`（CHECK `system`／`agent`／`user`）、`actor_user_id`（FK → users，SET NULL）、`payload` jsonb（`kind` 細分：created、merged、recovered、status_change、assigned、note、notified、silenced…）、`task_id`（FK → agent_tasks，SET NULL，索引）、`created_at`。索引 `(incident_id, id)`。

## alert_rules（0009）

平台可調的告警規則參數（#48）。規則集合固定在 `apps/api/app/services/alert_rule_catalog.py`，seed 寫入 12 條預設規則（已存在時只更新 `description`）；Prometheus 規則檔由 ops-worker 依這張表產生。

| 欄位 | 型別 | 說明 |
|---|---|---|
| `code` | varchar(100)，unique | 規則代碼 |
| `enabled` | boolean，預設 true | 停用時 Prometheus 規則從規則檔移除、內部事件不建立異常 |
| `thresholds` | jsonb，預設 `{}` | 閾值（鍵與範圍由規則目錄決定；缺的鍵用預設值） |
| `severity` | varchar(20) | CHECK `critical`／`high`／`medium`／`low` |
| `silence_windows` | jsonb，預設 `[]` | 靜音時段 `[{id, starts_at, ends_at, reason, created_by, created_at, updated_at}]`；結束 30 天以上的在下次寫入時清掉 |
| `description` | text | 說明（seed 依規則目錄更新） |
| `updated_by` | uuid，FK → users（SET NULL） | 最後調整的人 |

另有 `id`、`created_at`、`updated_at`。

## notifications（0009）

平台內通知（#48 的最小版本；Teams／Email 在 Phase 6）：`user_id`（FK CASCADE）、`category`（目前只有 `incident`）、`severity`（可 NULL，CHECK 四種嚴重度）、`title` varchar(200)、`body` text、`resource_type`、`resource_id`、`link`（前端路由）、`read_at`、`created_at`；沒有 `updated_at`。索引 `(user_id, created_at)`、partial index `(user_id)` WHERE `read_at IS NULL`（未讀數）。

## 與規格書 5.1、5.2 的差異

- 連結表（`user_roles`、`role_permissions`）另有自己的 `id` 與時間欄位。
- 規格書 5.1 列的 `created_by`、`deleted_at`：只有部分表有 `created_by`（`conversations`、`attachments`、`agent_tasks`），沒有任何表有 `deleted_at`；Project 與對話用 `status = archived` 封存，不實體刪除。
- `status` 只有 `organizations`、`users`、`projects`、`conversations`、`agents`、`agent_tasks`、`agent_executions`、`specifications`、`backup_runs`、`incidents` 有。
- 母單 #43 的 `incidents` 另加 `rule_code`、`target`（組成指紋）、`title`、`summary`、`source_recovered_at`；`incident_events` 另加 `actor_user_id`；`alert_rules` 另加 `description`、`updated_by`（#48）。
- `projects` 多了 `department_id`（ADR-0010 的部門可見範圍需要）。
- `agents` 沒有 `system_prompt`、`tool_permissions`（ADR-0005），多 `implemented`，`model_provider` 只允許 `anthropic`（ADR-0014）。
- 任務表的 `output` 改為 `result`（jsonb）；新增 `task_events`、`llm_calls`、`project_context`（Phase 2 決定）。
- `users.auth_provider` 已不適用（ADR-0013），見 `users` 一節。

## 尚未建立

需求（requirements）、應用與版本（含 `applications.project_id` unique，ADR-0003）、測試與部署、知識庫（`knowledge_*`，Phase 6）等表。

平台資料表目前建在 PostgreSQL 預設的 `public` schema；各應用獨立 schema 與 DB Role（規格書 5.4、ADR-0001）尚未實作，平台自己仍用 PostgreSQL 超級使用者連線（見 `SECURITY.md`）。
