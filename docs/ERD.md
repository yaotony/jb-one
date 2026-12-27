# 資料庫 ERD

反映 Alembic migration `0001`～`0007`、`0009`～`0031`（`database/migrations/versions/`；套用順序 0001～0007 → 0009 → 0011～0016 → 0010 → 0017 → 0018 → 0019 → 0020 → 0021 → 0022 → 0023 → 0024 → 0025 → 0026 → 0027 → 0028 → 0029 → 0030 → 0031，`0008` 未使用（原本保留給 #69 的 event_outbox，最後接在 main 之後編為 `0019`）；Phase 7 的四個 migration 整合時從 `0008`～`0011` 重編為 `0013`～`0016`）與 ORM（`apps/api/app/models/`）。目前共 **60 張資料表**（不含 Alembic 自己的 `alembic_version`），以 PostgreSQL 實際 `alembic upgrade head` 後的結構核對過。改 schema 一律新增 migration，並同步本文件。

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
| `0012` | `specifications.document_type` 加 `service_contract`、`agent_tasks.status` 加 `skipped`（服務合約，P4-d #52） |
| `0013` | `backup_runs`（資料庫備份紀錄，Phase 7） |
| `0014` | `incidents`、`incident_events`、`alert_rules`、`notifications`（異常紀錄、告警規則、平台內通知，Phase 7 #48） |
| `0015` | `remediation_actions`、`ops_settings`；`incidents.diagnosis_task_id`；`agent_tasks.project_id` 改可 NULL（A12 診斷任務，Phase 7 #57） |
| `0016` | `ops_reports`（維運報告：週報、月報，Phase 7 #59） |
| `0010` | 資料庫角色 `runtime`、`runtime_admin`（cluster 層級，不是資料表；P3-b #81，見下方「資料庫角色」） |
| `0017` | `llm_calls.metadata`（stage、service 追溯標籤，P4-e #53） |
| `0018` | `app_secrets`（應用憑證，加密存放）；`deployments.status` 加 `waiting_secrets`（P4-f #54） |
| `0019` | `event_outbox`、`automation_delivery_state`（事件 → n8n，P6-a #69） |
| `0020` | `external_connections`、`external_connection_projects`（外部連線，P6-d #61） |
| `0021` | `CREATE EXTENSION vector`；`knowledge_documents`、`knowledge_chunks`；`llm_calls.call_type`（P6-f，#70） |
| `0022` | `automation_flows`、`automation_flow_versions`、`automation_flow_runs`；`event_outbox.target_flow_id`（自動化流程，P6-b #62） |
| `0023` | `notification_preferences`、`notification_deliveries`（通知偏好與寄送紀錄，P6-c #63） |
| `0024` | `security_findings`、`security_exceptions`、`security_settings`（資安掃描閘門，預設門檻 high）；`app_versions.scan_status`（既有資料：沒有程式碼服務的版本 `not_applicable`、其餘 `not_run`）；`agents` 的 A10 改為已實作（P5-c #74） |
| `0025` | 應用正式環境（P5-e1 #139，ADR-0020；資料表數不變）：`deployments.environment` 加 `production`，新增 `triggered_by`（含回填）、`rollback_reason`、`backup_path`、`release_request_id`，部分唯一索引 `uq_deployments_production_in_progress`；`applications.status` 加 `published`、新增 `published_at`；`app_secrets.environment`，unique 改 `(application_id, environment, name)`；`app_versions.qa_status`。不建 DB 角色 |
| `0026` | 發布申請與兩段核准（P5-e2 #77，ADR-0008；新增 2 張表）：`release_requests`（部分唯一索引 `uq_release_requests_application_active`：同一個應用只能有一筆進行中的申請）、`release_approvals`；`app_versions.change_class`（可 NULL）；補上 `deployments.release_request_id` 的 FK（SET NULL）與索引（既有的值先清成 NULL）；`agents` 的 A11 改為已實作、啟用。新權限碼 `releases.approve.admin` 由 seed 寫入 |
| `0028` | Metadata Runtime 寫平台事件 outbox（P6-a2 #68，ADR-0021；資料表數不變）：`runtime` 角色對 `event_outbox` 的欄位層級 INSERT（`id`、`event_type`、`occurred_at`、`project_id`、`actor_user_id`、`payload`、`target_flow_id`）、對 `automation_flows` 的欄位層級 SELECT（`id`、`project_id`、`trigger_event_type`、`status`、`created_at`）；`event_outbox` 啟用 Row Level Security，policy `runtime_app_events`（只對 `runtime` 的 INSERT：`record.%`／`approval.%`、`project_id` 屬於某個應用、`target_flow_id` 為 NULL 或同 Project 同型別的 active 流程） |
| `0027` | QA 執行與測試案例（P5-b1 #75；新增 3 張表）：`qa_runs`（部分唯一索引 `uq_qa_runs_application_active`：同一個應用只能有一筆 `queued`／`running`）、`test_cases`（unique `(app_version_id, fingerprint)`）、`test_results`（unique `(qa_run_id, test_case_id)`）；`agents` 的 A09 改為已實作、啟用。`app_versions.qa_status`（0025）由這一版起寫入。不建 DB 角色（QA schema 的角色由 runtime 在執行時建立與刪除） |
| `0029` | 應用對外 API 金鑰與呼叫紀錄（P6-d2 #67；新增 2 張表）：`app_api_keys`（unique `key_hash`）、`app_api_calls`；`runtime` 角色對 `app_api_keys` 的欄位層級 SELECT 與 `last_used_at` 的 UPDATE、對 `app_api_calls` 的欄位層級 INSERT |
| `0030` | Workflow Agent 的自動化流程草稿（P6-g2 #72，ADR-0022；資料表數不變）：`automation_flows` 加 `source_task_id`（FK → `agent_tasks`，SET NULL，有索引）、`agent_key`（部分唯一索引 `uq_automation_flows_project_agent_key`：同一個 Project 內唯一，NULL 不算）、`agent_spec`（JSONB）；CHECK `agent_key_source`：`agent_key IS NULL OR source = 'agent'`。三欄都可 NULL，既有流程不受影響 |
| `0031` | 應用層維運（P7-h #60；新增 2 張表）：`deployment_observations`（正式發布的觀察期，部分唯一索引 `uq_deployment_observations_observing`：同一個應用只能有一筆 `observing`）、`incident_notifications`（異常的 Teams／Email 待寄清單，partial index `ix_incident_notifications_pending`）；`app_versions.rollback_safe`（boolean NOT NULL DEFAULT true，`change_class = 'destructive'` 的既有版本回填 false） |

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
    departments |o--o{ knowledge_documents : "department_id（NULL＝全公司）"
    users |o--o{ knowledge_documents : "created_by"
    knowledge_documents ||--o{ knowledge_chunks : "document_id"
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
    app_versions |o--o{ applications : "test_version_id（測試）／current_version_id（正式）"
    agent_tasks |o--o{ app_versions : "source_task_id"
    specifications |o--o{ app_versions : "source_specification_id"
    applications ||--o{ deployments : "application_id"
    app_versions ||--o{ deployments : "app_version_id"
    applications ||--o{ release_requests : "application_id"
    app_versions ||--o{ release_requests : "app_version_id／base_version_id"
    users ||--o{ release_requests : "requested_by"
    release_requests |o--o{ deployments : "release_request_id（SET NULL）"
    deployments |o--o{ release_requests : "deployment_id（SET NULL）"
    deployments ||--o| deployment_observations : "deployment_id（觀察期，P7-h）"
    applications ||--o{ deployment_observations : "application_id"
    release_requests ||--o{ release_approvals : "release_request_id"
    users ||--o{ release_approvals : "approver_id"
    applications ||--o{ qa_runs : "application_id"
    app_versions ||--o{ qa_runs : "app_version_id"
    agent_tasks |o--o{ qa_runs : "task_id（SET NULL）"
    users |o--o{ qa_runs : "requested_by（SET NULL）"
    app_versions ||--o{ test_cases : "app_version_id"
    qa_runs ||--o{ test_results : "qa_run_id"
    test_cases ||--o{ test_results : "test_case_id"
    applications ||--o{ app_role_assignments : "application_id"
    users |o--o{ app_role_assignments : "user_id"
    departments |o--o{ app_role_assignments : "department_id"
    roles |o--o{ app_role_assignments : "platform_role_code"
    applications ||--|| app_repositories : "application_id"
    applications ||--o{ app_secrets : "application_id"
    applications ||--o{ app_api_keys : "application_id"
    users |o--o{ app_api_keys : "created_by／revoked_by（SET NULL）"
    app_api_keys ||--o{ app_api_calls : "key_id"
    applications ||--o{ app_api_calls : "application_id"
    users |o--o{ app_secrets : "updated_by"
    users |o--o{ app_versions : "created_by"
    users |o--o{ deployments : "deployed_by"
    app_versions |o--o{ deployments : "rollback_from"
    applications ||--o{ code_services : "application_id"
    code_services ||--o{ code_service_builds : "service_id"
    code_service_builds |o--o| code_services : "current_build_id"
    agent_tasks |o--o{ code_service_builds : "task_id"
    users |o--o{ code_service_builds : "triggered_by"
    users |o--o{ backup_runs : "requested_by"
    incidents ||--o{ incident_events : "incident_id"
    users |o--o{ incidents : "assigned_to"
    users |o--o{ incident_events : "actor_user_id"
    agent_tasks |o--o{ incident_events : "task_id"
    users |o--o{ alert_rules : "updated_by"
    users ||--o{ notifications : "user_id"
    agent_tasks |o--o{ incidents : "diagnosis_task_id"
    incidents ||--o{ remediation_actions : "incident_id"
    incidents ||--o{ incident_notifications : "incident_id（Teams／Email 待寄，P7-h）"
    agent_tasks |o--o{ remediation_actions : "task_id"
    users |o--o{ remediation_actions : "triggered_by_user_id"
    users |o--o{ ops_settings : "updated_by"
    users |o--o{ ops_reports : "generated_by_user_id"
    projects |o--o{ event_outbox : "project_id"
    users |o--o{ event_outbox : "actor_user_id"
    external_connections ||--o{ external_connection_projects : "connection_id"
    projects ||--o{ external_connection_projects : "project_id"
    users |o--o{ external_connections : "created_by／updated_by"
    projects ||--o{ automation_flows : "project_id"
    automation_flows ||--o{ automation_flow_versions : "flow_id"
    automation_flows ||--o{ automation_flow_runs : "flow_id"
    automation_flows |o--o{ event_outbox : "target_flow_id"
    agent_tasks |o--o{ automation_flows : "source_task_id"
    event_outbox |o--o{ automation_flow_runs : "event_id"
    automation_flow_runs |o--o{ automation_flow_runs : "rerun_of"
    users ||--o{ notification_preferences : "user_id"
    projects |o--o{ notification_preferences : "project_id（NULL＝全部專案）"
    external_connections |o--o{ notification_deliveries : "connection_id"
    users |o--o{ notification_deliveries : "recipient_user_id"
    automation_flows |o--o{ notification_deliveries : "flow_id"
    projects |o--o{ notification_deliveries : "project_id"
    code_service_builds ||--o{ security_findings : "build_id"
    security_exceptions |o--o{ security_findings : "exception_id"
    applications ||--o{ security_exceptions : "application_id"
    users |o--o{ security_exceptions : "created_by／revoked_by"
    users |o--o{ security_settings : "updated_by"
```

## 共通欄位

多數表有下列三欄（ORM 的 `UUIDPrimaryKeyMixin` 與 `TimestampMixin`）：

| 欄位 | 型別 | 說明 |
|---|---|---|
| `id` | uuid，PK | 預設 `gen_random_uuid()`（ORM 端另有 `uuid4`） |
| `created_at` | timestamptz，NOT NULL | 預設 `now()` |
| `updated_at` | timestamptz，NOT NULL | 預設 `now()`；只有經 ORM／seed 更新時才會改，資料庫沒有 trigger |

**例外**（只有 `id` 與 `created_at`，沒有 `updated_at`）：`external_connection_projects`（只有複合 PK 與 `created_at`）、`refresh_tokens`、`audit_logs`、`messages`、`attachments`、`llm_calls`、`knowledge_chunks`、`agent_executions`（改用 `started_at`／`completed_at`）。`task_events` 的主鍵是 `bigint` identity（即 SSE 的事件 `id`），不是 uuid。下方各表只列共通欄位以外的欄位。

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
| `manager_user_id` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引（0009）；部門主管，給 Phase 3 簽核的「申請人部門主管」用；由 `PATCH /departments/{id}` 設定（#81），必須是啟用中的使用者 |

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

seed 的 **39 個**權限碼（定義在 `apps/api/app/core/permissions.py`）：`users.read`、`users.manage`、`departments.read`、`departments.manage`、`roles.read`、`roles.manage`、`projects.read`、`projects.create`、`projects.manage`、`conversations.read`、`conversations.write`、`audit_logs.read`、`settings.manage`、`system.health.read`，Phase 2 的 `agents.read`、`agents.manage`、`ai.usage.read`、`ai.tasks.manage`，Phase 4 的 `applications.read`、`applications.manage`、`contracts.confirm`、`gitea.admin`（P4-a #47；#40 的 `code_services.read` 併入 `applications.read`，`code_services.manage` 依 #44 改用 `applications.manage`）、`app_secrets.manage`（P4-f #54），Phase 5 的 `security.manage`（P5-c #74）、`releases.approve.admin`（P5-e2 #77），Phase 7 的 `ops.backups.read`、`ops.backups.manage`、`ops.incidents.read`、`ops.incidents.manage`、`ops.rules.manage`、`ops.overview.read`、`ops.settings.manage`（#57）、`ops.reports.read`、`ops.reports.manage`（#59），以及 Phase 6 的 `automation.read`、`automation.manage`（#69）、`integrations.manage`（#61）、`knowledge.read`、`knowledge.manage`（#70）。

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
| `metadata` | jsonb | NOT NULL，預設 `{}`（0017）：`stage`（任務階段）、`service`（程式碼服務名稱）等追溯標籤，不含 prompt 或回應 |
| `call_type` | varchar(20) | NOT NULL，預設 `completion`，CHECK 只能是 `completion`／`embedding`（0021）；embedding 呼叫的 `output_tokens` 為 0 |

## agent_tasks（0006）

Orchestrator 的任務樹：父任務（`agent_code` A01、`task_type` generate、`parent_task_id` NULL）代表整次生成，子任務對應各階段。A12 Maintenance Agent 的異常診斷（#57）是單層任務：`task_type` diagnose、`agent_code` A12，沒有父任務、子任務、專案與對話，`input`＝`{incident_id, trigger: auto／user, note}`，不寫 `task_events`。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `project_id` | uuid | 可 NULL（0010 起），FK → `projects.id`（CASCADE）；CHECK `ck_agent_tasks_project_required`：`project_id IS NOT NULL OR task_type = 'diagnose'` |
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

SSE 的來源（事件先寫這張表、commit 後才經 Redis 推播）；沒有 `updated_at`、主鍵不是 uuid：`id` bigint identity（SSE event id）、`task_id`（FK CASCADE；0011 起可 NULL：手動建置的 `build.*` 事件不屬於任何 AI 任務）、`project_id`（FK CASCADE）、`event_type`（`task.status`、`stage.started`、`stage.completed`、`stage.failed`、`message.created`、`document.created`、`usage.updated`、`build.started`、`build.check`、`build.completed`、`build.failed`，以及 P5-e2 起的 `release.requested`／`approved`／`rejected`／`deploying`／`deployed`／`failed`、`rollback.started`／`completed`；`heartbeat` 不寫入）、`payload` jsonb、`created_at`。索引 `(project_id, id)`、`(task_id, id)`。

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
| `code` | varchar(40) | NOT NULL，unique，CHECK `^[a-z][a-z0-9_]{1,39}$`；應用代碼＝Gitea repo 名稱＝應用 schema 名稱的一部分（測試 `app_<code>_test`、正式 `app_<code>`） |
| `name` | varchar(200) | NOT NULL（預設沿用 Project 名稱） |
| `status` | varchar(20) | NOT NULL，預設 `draft`，只能是 `draft`／`testing`／`published`（0025：第一次正式部署成功後；之後測試部署成功，已發布的應用狀態維持 `published`） |
| `test_version_id` | uuid | 可 NULL，FK → `app_versions.id`（SET NULL）；測試環境目前的版本 |
| `current_version_id` | uuid | 可 NULL，FK → `app_versions.id`（SET NULL）；正式環境目前的版本（0025 起由正式部署與回復切換；之前是預留） |
| `published_at` | timestamptz | 可 NULL；第一次正式部署成功的時間（0025） |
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
| `services` | jsonb | NOT NULL，預設 `{}`；程式碼服務名稱 → `{kind, image, image_digest, port, health_path, required_secrets, api_service?, build_id, migrations?}`（P4-f #54；`migrations` 是 P5-e1 起合併 PR 時依 repo 樹寫入的布林：服務目錄有 `migrations/versions/*.py`，正式部署據此擋下，見 [CODE_SERVICES.md](CODE_SERVICES.md)；`image` 是以 digest 鎖定的 `repository@sha256:…`，部署一律用它拉取） |
| `git_commit_hash` | varchar(64) | 可 NULL；應用 repo 的 main commit（合併 PR 後建正式 image 的那一個） |
| `scan_status` | varchar(20) | NOT NULL，預設 `not_run`，只能是 `not_run`／`passed`／`failed`／`not_applicable`（0024，P5-c #74）：合併建置的 `trivy_image` 結果；`services` 為空是 `not_applicable`；只改 DSL 沿用測試版本 `services` 的版本沿用那一版的狀態 |
| `qa_status` | varchar(20) | NOT NULL，預設 `not_run`，只能是 `not_run`／`running`／`passed`／`failed`（0025）：P5-b1（#75）寫入——QA 開始 `running`，結束 `passed`／`failed`，QA 環境錯誤（`error`）或取消時回到 `not_run`；P5-e2 讀取（發布閘門在 `RELEASE_REQUIRE_QA_PASSED=true`，預設，時要求 `passed`） |
| `change_class` | varchar(20) | 可 NULL，CHECK `change_class IS NULL OR change_class IN ('dsl_only', 'code', 'destructive')`（`ck_app_versions_change_class_valid`，0026，P5-e2 #77）：最近一次發布申請算出的變更類型，供版本頁顯示；還沒申請過是 NULL |
| `rollback_safe` | boolean | NOT NULL，預設 true（0031，P7-h #60）：發布後觀察期健康檢查失敗時能不能自動回復（ADR-0008）。建立發布申請時寫入：`change_class` 是 `destructive` 為 false，其他為 true；0031 依既有的 `change_class` 回填。false 的版本觀察期失敗只開 critical 異常 `app_observation_failed`，不自動回復 |

版本怎麼產生（P4-f #54）：AI 任務的測試環境部署階段合併 PR 後，以 main commit 建正式 image，產生新版本（`dsl`／`dsl_version` 沿用目前測試版本、`services` 鎖每個服務的 digest、`git_commit_hash`、`source_task_id`）。**只改 DSL 的版本不重新 build**：`create_app_version` 沒有帶 `services` 時，`services` 與 `git_commit_hash` 沿用**目前的測試版本**（還沒有測試版本時用最大版本號的那一版），不會沿用到部署失敗被退回的 image。

## deployments（0009）

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；索引 `(application_id, created_at)` |
| `app_version_id` | uuid | NOT NULL，FK → `app_versions.id`（RESTRICT），索引 |
| `environment` | varchar(20) | NOT NULL，預設 `test`，只能是 `test`／`production`（0025；正式部署只由發布核准後的 worker 任務或手動回復建立，沒有直接建立正式部署的公開端點） |
| `status` | varchar(20) | NOT NULL，預設 `queued`，只能是 `queued`／`running`／`succeeded`／`failed`／`waiting_secrets`（0018：版本缺應用憑證，補齊後改回 `queued`） |
| `plan`、`log` | jsonb | NOT NULL，預設 `{}`、`[]`；DDL 計畫與執行結果（#82 起 `plan` 是 `{status, operations, destructive, retained, is_rollback, from_app_version_id}`，`log` 每筆 `{at, level, event, message}`，見 `API_SPEC.md`〈部署到測試環境與重設測試資料〉）。`plan.services` 是程式碼服務代理讀的位址表，格式見 [CODE_SERVICES.md](CODE_SERVICES.md)「`deployments.plan.services` 的格式」（P4-f #54 起由部署步驟寫入：`{服務: {kind, image_digest, base_url, port, health_path, status, detail}}`，不含任何環境變數或憑證） |
| `deployed_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |
| `rollback_from` | uuid | 可 NULL，FK → `app_versions.id`（SET NULL）；切回舊版與手動回復（`POST …/environments/test/rollback`）時存「**目前測試版本**的 id」（部署當下的 `applications.test_version_id`）；健康檢查失敗的自動退回存「**失敗的那個版本**」（P4-f #54）；一般部署為 NULL |
| `triggered_by` | varchar(20) | NOT NULL，只能是 `user`／`agent`／`release`／`auto_rollback`／`maintenance`（0025）：畫面部署 `user`、AI 任務 `agent`、發布核准 `release`、部署失敗的自動回復 `auto_rollback`、維運 `maintenance`。既有資料回填：`rollback_from` 非 NULL 且 `log` 有帶 `failed_deployment_id` 的為 `auto_rollback`，其他有 `deployed_by` 的為 `user`，其餘 `agent` |
| `rollback_reason` | text | 可 NULL（0025）；回復的原因，部署當下的自動回復存「錯誤碼：摘要」，發布觀察期的自動回復（P7-h #60，`triggered_by=maintenance`）以 `observation：` 開頭 |
| `backup_path` | varchar(500) | 可 NULL（0025）；只有正式部署有值：部署前的應用 schema 備份檔（見 `OPERATIONS.md`「應用正式環境的備份與還原」）；第一次發布 schema 不存在時為 NULL |
| `release_request_id` | uuid | 可 NULL，FK → `release_requests.id`（SET NULL），索引 `ix_deployments_release_request_id`（0025 建欄位、0026 補 FK）；發布觸發的正式部署與它的自動回復帶發布申請 id |
| `started_at`、`completed_at` | timestamptz | 可 NULL |

部分唯一索引 `uq_deployments_production_in_progress`（0025）：同一個應用同時只能有一筆 `queued`／`running` 的正式部署（測試部署不受影響）。`rollback_from` 在正式環境的意義同測試環境：切回舊版與手動回復存「**目前正式版本**的 id」，部署當下的自動回復存「**失敗的那個版本**」。

## deployment_observations（0031，P7-h #60）

正式發布成功後的觀察期，一筆對一筆正式部署（不含回復部署）。狀態機與檢查方式見 `jb_one_worker.observation`、`docs/OPERATIONS.md`〈發布後的觀察期〉。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE），索引 |
| `deployment_id` | uuid | NOT NULL，unique，FK → `deployments.id`（CASCADE）：被觀察的正式部署 |
| `app_version_id` | uuid | NOT NULL，FK → `app_versions.id`（CASCADE）：被觀察的版本 |
| `previous_version_id` | uuid | 可 NULL，FK → `app_versions.id`（SET NULL）：發布前的正式版本（自動回復的目標）；第一次發布為 NULL |
| `status` | varchar(20) | NOT NULL，預設 `observing`，只能是 `observing`／`passed`（期滿）／`rolled_back`（自動回復成功）／`rollback_failed`（回復失敗，另開 critical 異常）／`alerted`（`rollback_safe=false` 或沒有上一版，只開 critical 異常）／`superseded`（期間內正式版本被其他發布或回復改變） |
| `started_at`、`ends_at` | timestamptz | NOT NULL，CHECK `ends_at > started_at`；觀察期＝維運設定的 `observation.minutes` |
| `failure_threshold` | int | NOT NULL，CHECK >= 1；開始時的維運設定 `observation.failure_threshold` |
| `checks`、`failures`、`consecutive_failures` | int | NOT NULL，預設 0；有結果的檢查次數（「不明」不算）、失敗總數、目前連續失敗次數 |
| `last_checked_at` | timestamptz | 可 NULL；最近一次有結果的檢查 |
| `last_check` | jsonb | NOT NULL，預設 `{}`；最近一次檢查摘要 `{healthy, runtime: {ok, detail}, services: {名稱: {ok, detail}}}`（`ok` 為 null＝不明） |
| `rollback_deployment_id` | uuid | 可 NULL，FK → `deployments.id`（SET NULL）：自動回復建立的部署 |
| `incident_id` | uuid | 可 NULL，FK → `incidents.id`（SET NULL）：`alerted`／`rollback_failed` 時建立的異常 |
| `reason` | text | 可 NULL；結束原因 |
| `finished_at` | timestamptz | 可 NULL |

另有 `id`、`created_at`、`updated_at`。部分唯一索引 `uq_deployment_observations_observing`：同一個應用同時只能有一筆 `observing`（新的發布開始觀察時，舊的一筆改 `superseded`）。開始與結束各寫稽核 `application.observation_started`／`application.observation_finished`。

不建 `app_environments`：環境目前指向哪個版本看 `applications.test_version_id`（測試）與 `applications.current_version_id`（正式），部署歷程看這張表（#44）。

## release_requests（0026，P5-e2 #77）

發布申請：把一個應用版本發布到正式環境（ADR-0008）。流程、核准矩陣與閘門見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)，端點見 `API_SPEC.md`〈發布申請與核准〉。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；索引 `ix_release_requests_application_id_created_at (application_id, created_at)` |
| `app_version_id` | uuid | NOT NULL，FK → `app_versions.id`（RESTRICT），索引 |
| `base_version_id` | uuid | 可 NULL，FK → `app_versions.id`（RESTRICT）；申請當時的正式版本，NULL＝第一次發布；部署前若正式版本已經不是它，申請轉 `failed`（`RELEASE_BASE_CHANGED`） |
| `change_class` | varchar(20) | NOT NULL，CHECK `dsl_only`／`code`／`destructive`（`ck_release_requests_change_class_valid`）：建立申請時計算，決定需要幾段核准 |
| `status` | varchar(20) | NOT NULL，預設 `pending`，CHECK `pending`／`owner_approved`／`approved`／`deploying`／`deployed`／`failed`／`rejected`／`cancelled`／`rolled_back`（`ck_release_requests_status_valid`）；轉換規則見 RELEASE_PROCESS.md |
| `requested_by` | uuid | NOT NULL，FK → `users.id`（RESTRICT），索引 |
| `note` | text | 可 NULL；申請說明（只進稽核與申請明細，不進平台事件） |
| `gate_snapshot` | jsonb | NOT NULL，預設 `{}`；申請時的閘門結果（`gates`、`test_deployment`、`schema_check`、`services`） |
| `deployment_id` | uuid | 可 NULL，FK → `deployments.id`（SET NULL）；發布觸發的正式部署，失敗時是失敗的那一筆 |
| `decided_at` | timestamptz | 可 NULL；核准流程有結果的時間（最後核准、退回、取消） |
| `error_code`、`error_message` | varchar(50)、text | 可 NULL；`failed` 的原因（`RELEASE_BASE_CHANGED`、`QUEUE_UNAVAILABLE`、部署的錯誤碼）；訊息是平台產生的說明，不含使用者輸入 |

索引：`ix_release_requests_status_created_at (status, created_at)`；**部分唯一索引** `uq_release_requests_application_active`（`application_id`，條件 `status IN ('pending', 'owner_approved', 'approved', 'deploying')`）：同一個應用同時只能有一筆進行中的申請（應用層回 409 `RELEASE_IN_PROGRESS`）。

## release_approvals（0026，P5-e2 #77）

每個階段的核准或退回決定；沒有 `updated_at`（只有 `id` 與 `created_at`）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `release_request_id` | uuid | NOT NULL，FK → `release_requests.id`（CASCADE） |
| `stage` | varchar(20) | NOT NULL，CHECK `owner`／`it_admin`（`ck_release_approvals_stage_valid`）；`(release_request_id, stage)` unique：每個階段最多一筆決定 |
| `approver_id` | uuid | NOT NULL，FK → `users.id`（RESTRICT），索引 |
| `decision` | varchar(20) | NOT NULL，CHECK `approved`／`rejected`（`ck_release_approvals_decision_valid`） |
| `comment` | text | 可 NULL；核准意見選填、退回必填（由 API 檢查） |
| `auto` | boolean | NOT NULL，預設 `false`；CHECK `NOT auto OR stage = 'owner'`（`ck_release_approvals_auto_only_owner_stage`）：只有 owner 階段能自動通過（申請者本人就是 Project owner） |

IT Admin 階段的核准者不能是申請者、也不能是 owner 階段的核准者：這兩條由應用層檢查（`services/releases.py`），不是資料庫約束。

## qa_runs（0027，P5-b1 #75）

一次 QA 執行：平台依 Application DSL 自動產生的測試，在每次重建的 QA schema `app_<code>_qa` 以合成身分執行（見下方〈應用 schema〉、[ARCHITECTURE.md](ARCHITECTURE.md)「QA 執行環境」），端點見 `API_SPEC.md`〈QA 執行〉。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；索引 `ix_qa_runs_application_id_created_at (application_id, created_at)` |
| `app_version_id` | uuid | NOT NULL，FK → `app_versions.id`（CASCADE），索引；測試的版本 |
| `task_id` | uuid | 可 NULL，FK → `agent_tasks.id`（SET NULL），索引；任務樹的 `testing` 子任務（手動執行為 NULL） |
| `status` | varchar(20) | NOT NULL，預設 `queued`，CHECK `queued`／`running`／`passed`／`failed`／`cancelled`／`error`（`ck_qa_runs_status_valid`）；`error` 是平台問題（runtime 不可用、prepare 失敗、整次逾時），不算應用失敗 |
| `triggered_by` | varchar(10) | NOT NULL，CHECK `agent`／`user`（`ck_qa_runs_triggered_by_valid`） |
| `requested_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引；手動觸發的人，或發起任務的人 |
| `summary` | jsonb | NOT NULL，預設 `{}`；`total`／`passed`／`failed`／`error`／`skipped`、`by_type`（每個類型同樣的數字）、`failed_cases`（失敗案例的標題與類型，最多 20 筆） |
| `error_code`、`error_message` | varchar(50)、text | 可 NULL；`error`／`cancelled` 的原因（`QA_ENVIRONMENT_UNAVAILABLE`、`QA_RUN_TIMEOUT`、`SERVICE_UNAVAILABLE`）；訊息是平台產生的說明 |
| `log_path` | varchar(500) | 可 NULL；相對於 `QA_LOG_ROOT` 的完整日誌 `<application_id>/<qa_run_id>.log` |
| `started_at`、`completed_at` | timestamptz | 可 NULL |

索引：`ix_qa_runs_status_created_at (status, created_at)`；**部分唯一索引** `uq_qa_runs_application_active`（`application_id`，條件 `status IN ('queued', 'running')`）：同一個應用同時只能有一筆進行中的執行（應用層回 409 `QA_RUN_IN_PROGRESS`）。

## test_cases（0027，P5-b1 #75）

一個版本的測試案例。平台產生的（`source=platform`）同一份 DSL 一定產生相同的案例；重跑同一版沿用同一批列（`fingerprint` 唯一）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE），索引 |
| `app_version_id` | uuid | NOT NULL，FK → `app_versions.id`（CASCADE）；`(app_version_id, fingerprint)` unique |
| `type` | varchar(20) | NOT NULL，CHECK `api`／`permission`／`workflow`／`unit`／`e2e`（`ck_test_cases_type_valid`；`e2e` 留給 P5-b2 #140） |
| `source` | varchar(20) | NOT NULL，預設 `platform`，CHECK `platform`／`agent`（`ck_test_cases_source_valid`；`agent` 留給 P5-b2） |
| `title` | varchar(300) | NOT NULL |
| `steps` | jsonb | NOT NULL，預設 `[]`；步驟（以哪位合成使用者呼叫哪個應用 API、預期狀態碼與檢查；`unit` 是「引用建置結果」），格式見 `apps/agent-engine/jb_one_agents/agents/qa/model.py` |
| `expected` | jsonb | NOT NULL，預設 `{}`；預期結果的摘要（依 DSL 規格推導），無法自動產生時有 `skip_reason` |
| `fingerprint` | varchar(64) | NOT NULL；類型＋目標＋情境的 SHA-256 |

## test_results（0027，P5-b1 #75）

一次執行裡每個案例的結果；沒有 `updated_at`。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `qa_run_id` | uuid | NOT NULL，FK → `qa_runs.id`（CASCADE）；`(qa_run_id, test_case_id)` unique |
| `test_case_id` | uuid | NOT NULL，FK → `test_cases.id`（CASCADE），索引 |
| `status` | varchar(20) | NOT NULL，CHECK `passed`／`failed`／`error`／`skipped`（`ck_test_results_status_valid`） |
| `duration_ms` | integer | 可 NULL |
| `message` | text | 可 NULL；失敗原因（第幾步、預期與實際狀態碼、錯誤碼），已遮罩 |
| `log_excerpt` | text | 可 NULL；失敗步驟的請求與回應（截斷、遮罩；資料都是合成的） |

## app_role_assignments（0009）

把使用者、部門或平台角色指派到 DSL 宣告的應用角色（`GET`／`PUT /applications/{id}/role-assignments`，#81；整組取代）。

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

應用 repo 的建立狀態與加密的 Agent token（ADR-0006）。和 `applications` 分開，讓只有平台擁有者帳號（api、worker）讀得到；`runtime` 資料庫角色沒有這張表的權限（見〈資料庫角色〉）。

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

## app_secrets（0018）

程式碼服務 manifest 宣告的應用憑證（`required_secrets`，例如外部 API key），IT Admin 用 `PUT /applications/{id}/secrets` 填寫（P4-f #54）。沒有 GRANT 給 runtime 角色。0025 起憑證分環境：測試與正式各一組，正式環境的憑證只注入正式容器。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；`(application_id, environment, name)` unique（0025；之前是 `(application_id, name)`） |
| `environment` | varchar(20) | NOT NULL，只能是 `test`／`production`，既有資料回填 `test`（0025） |
| `name` | varchar(64) | NOT NULL，CHECK `^[A-Z][A-Z0-9_]{1,63}$`（保留名稱由 API 擋：`JB_ONE_*`、`DATABASE_URL`、`APP_DB_SCHEMA`、`API_SERVICE_URL`、`PORT`） |
| `value_ciphertext` | text | NOT NULL；Fernet 密文（金鑰 `SECRETS_ENCRYPTION_KEY`）。只有部署時的 worker 解密，再加密後交給 sandbox-worker 注入 container |
| `updated_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |

## app_api_keys（0029）

應用對外 API 的金鑰（P6-d2 #67）。只存雜湊與前綴，明文只在建立的回應出現一次；撤銷是軟刪除。runtime 以欄位層級 SELECT 驗證金鑰、只能更新 `last_used_at`（見 SECURITY.md「應用 API 金鑰」）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；索引 `(application_id, environment, created_at)` |
| `environment` | varchar(20) | NOT NULL，只能是 `test`／`production` |
| `name` | varchar(100) | NOT NULL，用途說明 |
| `key_prefix` | varchar(24) | NOT NULL，金鑰前 17 字元（例如 `jbk_test_AbCd1234`），畫面辨識用 |
| `key_hash` | varchar(64) | NOT NULL，unique，CHECK 長度 64；金鑰的 SHA-256（十六進位） |
| `permissions` | jsonb | NOT NULL，預設 `[]`；權限碼陣列（`<實體>:<動作>`） |
| `rate_limit_per_minute` | integer | NOT NULL，預設 60，CHECK 1～3000 |
| `expires_at` | timestamptz | 可 NULL（不過期） |
| `created_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引；金鑰寫入的記錄以他為建立者，NULL 或停用時金鑰 401 |
| `revoked_at` | timestamptz | 可 NULL；有值＝已撤銷 |
| `revoked_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |
| `last_used_at` | timestamptz | 可 NULL；runtime 批次更新（只算認證通過的呼叫） |

## app_api_calls（0029）

用 API 金鑰呼叫資料 API 的紀錄（P6-d2 #67），runtime 以佇列批次寫入（只有 INSERT 權限）；保留 `API_CALL_RETENTION_DAYS` 天，ops-worker 每小時清除。沒有 `created_at`／`updated_at`。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `key_id` | uuid | NOT NULL，FK → `app_api_keys.id`（CASCADE）；索引 `(key_id, occurred_at)` |
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；從金鑰複製，索引 `(application_id, environment, occurred_at)` |
| `environment` | varchar(20) | NOT NULL，`test`／`production`（金鑰的環境） |
| `occurred_at` | timestamptz | NOT NULL，請求開始時間；索引（保留期限清除用） |
| `method` | varchar(10) | NOT NULL |
| `path` | varchar(500) | NOT NULL，不含 query string |
| `status` | integer | NOT NULL，回應狀態碼（含 401、403、429） |
| `duration_ms` | integer | NOT NULL |
| `source_ip` | varchar(45) | 可 NULL；Nginx 之後的真實來源 IP |
| `request_id` | varchar(128) | 可 NULL；`X-Request-ID` |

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
| `checks` | jsonb | NOT NULL，預設 `[]`；每項檢查 `{name, label, status, summary, details[], duration_ms}`（`build`、`secret_scan`、`dockerfile_user`、`ruff`／`mypy`／`pytest` 或 `eslint`／`tsc`／`vitest`，再加資安掃描 `semgrep`、`trivy_image`、`gitleaks`〔P5-c #74〕；`status` 為 `passed`／`failed`／`skipped`／`error`） |
| `image_digest` | varchar(128) | 可 NULL；image 建出來就有（檢查失敗也保留）。`trigger=merge`（P4-f #54，合併後的正式 image）是 registry 的 digest，完整參照在 `checks` 的 `push.details[0]` |
| `duration_ms` | int | 可 NULL，>= 0 |
| `log_path` | varchar(500) | 可 NULL；相對於 `BUILD_LOG_ROOT` 的路徑 `<service_id>/<build_id>.log` |
| `attempt` | int | NOT NULL，預設 1，> 0；第幾次修正（重試＋1） |
| `task_id` | uuid | 可 NULL，FK → `agent_tasks.id`（SET NULL），索引；觸發的 AI 任務 |
| `error_code`、`error_message` | varchar(50)、text | 可 NULL；`CHECKS_FAILED`、`SANDBOX_BUILD_FAILED`、`SANDBOX_UNAVAILABLE`、`SANDBOX_SOURCE_INVALID`、`REPO_NOT_READY`、`QUEUE_UNAVAILABLE`、`STALE_BUILD`、`INTERNAL_ERROR`、`SECURITY_GATE_BLOCKED`、`SECURITY_DB_STALE`（P5-c #74） |
| `triggered_by` | uuid | 可 NULL，FK → `users.id`（SET NULL），索引 |
| `retry_of` | uuid | 可 NULL，FK → `code_service_builds.id`（SET NULL） |
| `started_at`、`finished_at` | timestamptz | 可 NULL |

與 #40 的差異：`duration` 落成 `duration_ms`；另加 `error_code`／`error_message`、`triggered_by`、`retry_of`、`started_at`／`finished_at`。`merged` 狀態沒有加：P4-f（#54）合併後的正式 image 是另一筆 `trigger=merge` 的建置（branch `main`、main commit），狀態一樣走到 `passed`／`failed`，checks 只有 `build`、`trivy_image`（P5-c #74，push 之前）、`push`（不再跑品質檢查）。

## security_findings（0024，P5-c #74）

每次建置的資安掃描發現（三種工具轉成同一個格式）；命中例外的也寫入。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `build_id` | uuid | NOT NULL，FK → `code_service_builds.id`（CASCADE）；索引 `ix_security_findings_build_id` |
| `tool` | varchar(20) | NOT NULL，只能是 `semgrep`／`trivy_image`／`gitleaks`；索引 `(tool, rule_id)` |
| `rule_id` | varchar(200) | NOT NULL；Semgrep 規則 ID、CVE 編號、gitleaks 規則 |
| `severity` | varchar(10) | NOT NULL，只能是 `critical`／`high`／`medium`／`low`／`unknown` |
| `file`、`line` | varchar(500)、int | 可 NULL；`line` > 0 |
| `package`、`installed_version`、`fixed_version` | varchar(255)、varchar(100)、varchar(255) | 可 NULL；Trivy 才有 |
| `message` | text | NOT NULL；不含秘密本身（gitleaks 只存規則說明） |
| `fingerprint` | varchar(64) | NOT NULL；sha256（工具、規則、檔案、行、套件、版本） |
| `exception_id` | uuid | 可 NULL，FK → `security_exceptions.id`（SET NULL）；被例外蓋掉時指向那筆例外 |
| `created_at` | timestamptz | NOT NULL，預設 now() |

## security_exceptions（0024，P5-c #74）

掃描例外：以「應用＋工具＋規則 ID（＋套件，可省略）」比對；撤銷只寫 `revoked_at`／`revoked_by`，不刪除。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `application_id` | uuid | NOT NULL，FK → `applications.id`（CASCADE）；索引 `(application_id, tool, rule_id)` |
| `tool` | varchar(20) | NOT NULL，只能是 `semgrep`／`trivy_image`／`gitleaks` |
| `rule_id` | varchar(200) | NOT NULL |
| `package` | varchar(255) | 可 NULL；NULL＝這條規則的全部 finding |
| `reason` | text | NOT NULL，CHECK 去掉空白後不可空 |
| `expires_at` | timestamptz | NOT NULL，CHECK `expires_at > created_at AND expires_at <= created_at + 90 days` |
| `created_by`、`revoked_by` | uuid | 可 NULL，FK → `users.id`（SET NULL） |
| `revoked_at` | timestamptz | 可 NULL |
| `created_at`、`updated_at` | timestamptz | 共通欄位 |

## security_settings（0024，P5-c #74）

單列設定：`id` smallint 主鍵（CHECK `id = 1`）、`severity_threshold` varchar(10)（CHECK `critical`／`high`／`medium`／`low`，預設 `high`；migration 寫入那一列）、`updated_by`（FK → users，SET NULL）、`updated_at`。

## backup_runs（0013）

資料庫備份紀錄（#46），每次備份（排程或手動）一筆；寫入者是 ops-worker（`jb_one_worker.backups`），api 只建手動觸發的 queued 紀錄。說明見 `docs/OPERATIONS.md`〈備份與還原〉。

| 欄位 | 型別 | 說明 |
|---|---|---|
| `kind` | varchar(20)，預設 `postgres` | 種類，CHECK `postgres`／`gitea`／`registry`：`postgres` 是平台庫 pg_dump；`gitea`（P7-h #60）是每日排程在平台庫之後打包的 Gitea 資料與設定（`jb-one-gitea-<時間>.tar.gz`）；`registry`（#159，migration 0032）是內部 registry 的儲存區（`jb-one-registry-<時間>.tar`） |
| `status` | varchar(20) | CHECK `queued`／`running`／`succeeded`／`failed` |
| `trigger` | varchar(20) | CHECK `scheduled`（beat）／`manual`（API 或 `make backup-now`） |
| `requested_by` | uuid，FK → users（SET NULL） | 手動觸發的人；排程與 `make backup-now` 為 NULL |
| `size_bytes` | bigint | 備份檔大小（成功才有；CHECK >= 0） |
| `location` | varchar(1024) | 備份檔在 ops-worker 裡的路徑（成功才有；保留天數到期的檔案會被刪，紀錄保留） |
| `started_at`、`finished_at` | timestamptz | 可 NULL；`finished_at` 有索引（Dashboard 取最後結束的一筆） |
| `error` | text | 失敗原因（給人看，最多 2000 字；失敗另寫稽核 `ops.backup.failed`） |
| `details` | jsonb，預設 `{}` | 成功時的摘要：`postgres` 是 `tables`（資料表數）、`rows`（總筆數）、`pruned`（這次清除的過期檔名）、清除失敗時 `prune_error`；`gitea` 是 `repositories`（repo 目錄數）、`db_repositories`（SQLite `repository` 筆數）、`files`、`pruned` |

另有 `created_at`（索引，列表排序）、`updated_at`。

## incidents（0014）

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
| `application_id` | uuid，索引 | 受影響的 Application；**沒有 FK**（0014 建立時 `applications` 表還不存在，之後的 migration 沒有補上） |
| `title`、`summary` | varchar(200)、text | 標題與說明 |
| `first_seen`、`last_seen` | timestamptz | CHECK `last_seen >= first_seen`；`last_seen` 有索引，另有 `(status, last_seen)` 索引 |
| `resolved_at` | timestamptz | 關閉時間（resolved 與 false_positive 都寫） |
| `source_recovered_at` | timestamptz | Alertmanager 回報已恢復的時間（不代表關閉；再次觸發時清掉） |
| `occurrence_count` | integer，預設 1 | CHECK >= 1；同指紋未關閉時每次新的觸發 +1 |
| `diagnosis` | jsonb | Maintenance Agent 的診斷報告（#57；格式見 `docs/API_SPEC.md`〈Maintenance Agent 與白名單修復〉） |
| `diagnosis_task_id` | uuid，FK → agent_tasks（SET NULL），索引 | 最近一次診斷任務（0015） |
| `assigned_to` | uuid，FK → users（SET NULL），索引 | 負責人 |

另有 `id`、`created_at`、`updated_at`。

## incident_events（0014）

異常的時間軸，也是維運中心 SSE 的來源（先寫這張表、commit 後才經 Redis 推播）；沒有 `updated_at`、主鍵 `id` bigint identity（SSE event id）。`incident_id`（FK CASCADE）、`type`（CHECK `alert`／`diagnosis`／`action`／`verification`／`note`／`status_change`）、`actor`（CHECK `system`／`agent`／`user`）、`actor_user_id`（FK → users，SET NULL）、`payload` jsonb（`kind` 細分：created、merged、recovered、status_change、assigned、note、notified、silenced…）、`task_id`（FK → agent_tasks，SET NULL，索引）、`created_at`。索引 `(incident_id, id)`。

## alert_rules（0014）

平台可調的告警規則參數（#48）。規則集合固定在 `apps/api/app/services/alert_rule_catalog.py`，seed 寫入 16 條預設規則（已存在時只更新 `description`；P5-c #74 加 `security_db_refresh_failed`；P7-h #60 加 `app_unhealthy`、`code_service_unhealthy`、`app_observation_failed`）；Prometheus 規則檔由 ops-worker 依這張表產生。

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

## notifications（0014）

平台內通知（#48 的最小版本；Teams／Email 在 Phase 6）：`user_id`（FK CASCADE）、`category`（`incident`、`release` 等）、`severity`（可 NULL，CHECK 四種嚴重度）、`title` varchar(200)、`body` text、`resource_type`、`resource_id`、`link`（前端路由）、`read_at`、`created_at`；沒有 `updated_at`。索引 `(user_id, created_at)`、partial index `(user_id)` WHERE `read_at IS NULL`（未讀數）。

## incident_notifications（0031，P7-h #60）

異常要送 Teams／Email 的待寄清單（outbox）。異常建立或轉「待人工處置」時，依維運設定的通知路由（`ops_settings.notification_routing`）在同一個交易寫入 `pending`；ops-worker 每次掃描（`OPS_MONITOR_INTERVAL_SECONDS`）用 P6-c 的寄送邏輯寄出，每一封照常寫 `notification_deliveries`。

| 欄位 | 型別 | 說明 |
|---|---|---|
| `incident_id` | uuid，FK → incidents（CASCADE），索引 | 所屬異常 |
| `kind` | varchar(20) | CHECK `created`（異常建立）／`waiting_human`（轉待人工處置） |
| `channel` | varchar(20) | CHECK `teams`／`email` |
| `connection_id` | uuid，FK → external_connections（SET NULL） | 寫入當下路由指定的連線；連線刪除後為 NULL（寄送時標 `skipped`） |
| `severity`、`title`、`body` | varchar(20)、varchar(200)、text | 寫入當下的嚴重度、標題、說明（與平台內通知相同） |
| `status` | varchar(20)，預設 `pending` | CHECK `pending`／`sent`／`failed`／`skipped` |
| `attempts` | integer，預設 0 | CHECK >= 0；寄送嘗試次數，失敗到 3 次（`MAX_ATTEMPTS`）改 `failed` |
| `last_error` | text | 最近一次失敗的原因（不含憑證） |
| `sent_at`、`created_at` | timestamptz | `created_at` 預設 now()；partial index `(created_at)` WHERE `status = 'pending'` |

沒有 `updated_at`。

## remediation_actions（0015）

白名單修復動作（#57）：Agent 自動執行與人工按「執行建議的修復」各一筆，走同一條路徑。

| 欄位 | 型別 | 說明 |
|---|---|---|
| `incident_id` | uuid，FK → incidents（CASCADE） | 所屬異常 |
| `action_code` | varchar(100) | 白名單動作代碼（程式碼固定，`app/services/remediation/registry.py`） |
| `target` | varchar(255) | 動作目標（父任務 id、佇列名稱、`attachments`、`<環境>/<應用代碼>/<服務>`、應用代碼）；每小時上限依它計算 |
| `status` | varchar(30) | CHECK `running`／`succeeded`／`verification_failed`／`failed`／`refused`／`precheck_failed` |
| `triggered_by` | varchar(10) | CHECK `agent`／`user` |
| `triggered_by_user_id` | uuid，FK → users（SET NULL） | 人工觸發的人 |
| `task_id` | uuid，FK → agent_tasks（SET NULL），索引 | Agent 執行時的診斷任務 |
| `reason` | text | 執行原因（Agent 的理由或人工備註） |
| `precheck`、`result`、`verification` | jsonb | 動作前驗證、執行摘要、動作後驗證（只放摘要） |
| `error` | text | 執行失敗的原因 |
| `started_at`、`finished_at` | timestamptz | `started_at` 預設 now() |
| `audit_log_id` | uuid | 這次動作的稽核紀錄；**不加 FK**（`audit_logs` 是 append-only，不讓其他表參照） |

索引 `(target, started_at)`（每小時上限）、`(incident_id, started_at)`。

## ops_settings（0015）

維運設定（key-value，#57）：`key` varchar(100) 主鍵、`value` jsonb、`updated_by`（FK → users，SET NULL）、`updated_at`。目前的 key：`auto_remediation_enabled`（bool）、`hourly_limit_default`（int）、`actions`（`{代碼: {enabled, hourly_limit}}`）、`report_ai_summary_enabled`（bool，#59）、`observation`（`{minutes, failure_threshold}`，P7-h #60）、`notification_routing`（`{severities: {critical|high|medium|low: [in_app|teams|email]}, teams_connection_id, email_connection_id}`，P7-h #60）。沒有那一列時用環境變數或程式碼的預設值（`OPS_AUTO_REMEDIATION_ENABLED`、`OPS_REMEDIATION_HOURLY_LIMIT`、`PROD_OBSERVATION_MINUTES`、`PROD_OBSERVATION_FAILURE_THRESHOLD`；通知路由預設 critical／high 平台內＋Teams＋Email、medium／low 只有平台內），所以 migration 與 seed 都不寫資料。

## ops_reports（0016）

維運報告（#59）：每週一與每月 1 日由 ops-worker 產生，IT Admin 也能手動產生。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `id` | uuid | 主鍵 |
| `period_type` | varchar(20) | CHECK `weekly`／`monthly` |
| `period_start`、`period_end` | timestamptz | `period_end > period_start`；起含、迄**不含**（`BACKUP_TIMEZONE` 當地午夜） |
| `title` | varchar(200) | 例如「維運週報 2026-11-02 ～ 2026-11-08」 |
| `content` | text | Markdown（固定模板渲染；AI 摘要有開才有該段） |
| `metrics` | jsonb | 所有數字（可用性、異常、MTTR、修復、誤報、Token 與成本、容量、備份、`ai_summary` 狀態） |
| `generated_at` | timestamptz | 預設 now() |
| `generated_by` | varchar(20) | CHECK `schedule`／`user` |
| `generated_by_user_id` | uuid，FK → users（SET NULL） | 手動產生的人；排程為 NULL |

索引 `(period_start)`；部分唯一索引 `(period_type, period_start) WHERE generated_by = 'schedule'`（同一期間的排程報告只有一份，手動產生可重複）。

`ops_settings` 另有 key `report_ai_summary_enabled`（bool）：報告是否加 AI 摘要，沒有那一列時用 `OPS_REPORT_AI_SUMMARY_ENABLED`（ops_settings 的完整 key 清單見上一節）。

## event_outbox（0019，#69）

平台業務事件的 outbox：與觸發它的業務寫入在同一個交易新增（`app/services/events.py`；Metadata Runtime 的應用事件由 runtime 在應用交易裡直接寫，`apps/runtime/jb_one_runtime/app_events.py`，P6-a2 #68），
投遞程序（`event-dispatcher`）以 at-least-once 送到 n8n（`app/services/event_delivery.py`）。
啟用 Row Level Security（0028）：平台擁有者（表擁有者、superuser）不受影響；`runtime` 只能 INSERT 應用事件（見上方 0028 與 `SECURITY.md` 資料庫角色矩陣）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `id` | uuid，PK | 事件 ID＝冪等鍵（header `X-JB-Event-Id` 與 body `event_id`） |
| `event_type` | varchar(100) | NOT NULL；`specification.confirmed`／`agent_task.completed`／`agent_task.failed`／`release.requested`／`release.approved`／`release.rejected`／`release.deployed`／`release.failed`／`deployment.rolled_back`（P5-e2 #77）／`schedule.tick`／`qa.completed`（#152）／應用事件 `record.created`／`record.updated`／`record.deleted`／`record.transitioned`／`record.closed`／`approval.submitted`／`approval.approved`／`approval.rejected`／`approval.returned`／`approval.completed`／`approval.overdue`（P6-a2 #68）（程式碼白名單） |
| `occurred_at` | timestamptz | NOT NULL，業務發生時間 |
| `project_id` | uuid | 可 NULL，FK → `projects.id`（SET NULL） |
| `actor_user_id` | uuid | 可 NULL，FK → `users.id`（SET NULL）；觸發者 |
| `payload` | jsonb | NOT NULL，預設 `{}`；只放摘要（ID、名稱、狀態、Project），不含正式資料與遮罩前原文 |
| `status` | varchar(20) | NOT NULL，預設 `pending`；CHECK pending／delivered／failed |
| `attempts` | int | NOT NULL，預設 0，>= 0 |
| `next_attempt_at` | timestamptz | NOT NULL，預設 `now()`；最早可送的時間（退避中＝下次重試時間） |
| `locked_until` | timestamptz | 可 NULL；投遞程序認領後的租約到期時間，回寫結果時清掉（認領中的事件不會被別的副本再拿、恢復時也不會被重置） |
| `last_error` | text | 可 NULL；最後一次失敗原因（`HTTP 503：…`、`逾時（ReadTimeout）`…） |
| `delivered_at` | timestamptz | 可 NULL |
| `target_flow_id` | uuid | 可 NULL，FK → `automation_flows.id`（CASCADE）；NULL＝廣播事件（送 `jb-one-events`），有值＝送給這條流程的副本（送 `jb-one-flows/{flow_id}`，0022） |
| `created_at` | timestamptz | NOT NULL，預設 `now()` |

索引 `(status, next_attempt_at)`（投遞程序撈到期的 pending）、`(project_id, occurred_at)`、
部分索引 `ix_event_outbox_target_flow_id`（`WHERE target_flow_id IS NOT NULL`，停用流程時擋下未送出的副本）。

## automation_delivery_state（0019，#69）

每個投遞通道一筆（第一版只有 `n8n`）：`channel` varchar(50) PK、`consecutive_failures` int（>= 0）、
`failing_since`、`alerting` bool（已寫 `automation.delivery_failed`、尚未恢復）、`last_error`、
`last_failure_at`、`last_success_at`、`updated_at`。投遞程序在更新 outbox 的同一個交易裡以列鎖更新。

## external_connections（0020，#61）

外部系統連線（HTTP、SMTP、Teams Webhook、資料庫）。`id` 在 Python 端先產生，因為加密時要綁進 AAD。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `name` | varchar(100) | NOT NULL；唯一索引 `uq_external_connections_name_lower` ON `lower(name)`（不分大小寫） |
| `type` | varchar(30) | NOT NULL，CHECK `http`／`smtp`／`teams_webhook`／`database`，索引 |
| `config` | jsonb | NOT NULL，預設 `{}`；依類型的非機密設定（不含任何憑證） |
| `encrypted_credentials` | text | 可 NULL；`v1.<kid>.<base64url>`（AES-256-GCM，AAD 綁連線 id），見 `SECURITY.md` |
| `credential_hint` | varchar(16) | 可 NULL；只有末 4 碼（`****1234`） |
| `status` | varchar(20) | NOT NULL，預設 `active`；CHECK `active`／`disabled`，索引 |
| `last_tested_at` | timestamptz | 可 NULL |
| `last_test_ok` | boolean | 可 NULL |
| `last_test_message` | varchar(500) | 可 NULL；已遮罩憑證 |
| `created_by`、`updated_by` | uuid | 可 NULL，FK → `users.id`（SET NULL） |

降級（`alembic downgrade 0019`）會刪除兩張表，**已加密儲存的憑證會遺失**。刪除連線是硬刪除。

## external_connection_projects（0020，#61）

允許使用某條連線的 Project。**沒有任何一列＝沒有任何 Project 可以使用這條連線。**

| 欄位 | 型別 | 限制 |
|---|---|---|
| `connection_id` | uuid | PK（複合），FK → `external_connections.id`（CASCADE） |
| `project_id` | uuid | PK（複合），FK → `projects.id`（CASCADE），索引 |
| `created_at` | timestamptz | NOT NULL，預設 `now()`（沒有 `id`、`updated_at`） |

## automation_flows（0022，#62）

自動化流程：屬於一個 Project，由 n8n 執行（`app/services/automation_flows.py`）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `id` | uuid，PK | 也是 n8n 觸發節點的 `webhookId`，webhook path＝`jb-one-flows/{id}` |
| `project_id` | uuid | NOT NULL，FK → `projects.id`（CASCADE） |
| `name` | varchar(200) | NOT NULL；同一個 Project 內唯一（UNIQUE `(project_id, name)`） |
| `description` | text | 可 NULL |
| `trigger_event_type` | varchar(100) | NOT NULL；訂閱的事件型別（`app/services/events.py` 的 `EVENT_TYPES`） |
| `cron` | varchar(100) | 可 NULL；5 欄位 cron，以 `AUTOMATION_SCHEDULE_TIMEZONE` 解讀。CHECK `cron_matches_trigger`：`(trigger_event_type = 'schedule.tick') = (cron IS NOT NULL)` |
| `status` | varchar(20) | NOT NULL，預設 `draft`；CHECK draft／active／disabled |
| `source` | varchar(20) | NOT NULL，預設 `manual`；CHECK manual／agent（`agent`＝Workflow Agent 產生的草稿，P6-g2 #72） |
| `current_version` | int | NOT NULL，預設 1，>= 1；最新版本號 |
| `active_version` | int | 可 NULL；推送到 n8n、目前在跑的版本 |
| `n8n_workflow_id` | varchar(64) | 可 NULL；n8n 裡的 workflow id（啟用時建立，失敗也保留） |
| `next_run_at` | timestamptz | 可 NULL；排程型流程的下次觸發時間（UTC），停用時清空 |
| `activated_at`、`deactivated_at` | timestamptz | 可 NULL |
| `created_by` | uuid | 可 NULL，FK → `users.id`（SET NULL） |
| `source_task_id` | uuid | 可 NULL，FK → `agent_tasks.id`（SET NULL）；`source='agent'`：產生這條流程（最新一版）的生成父任務（0030，P6-g2 #72） |
| `agent_key` | varchar(64) | 可 NULL；Agent 給的流程代碼，修改需求時同 key 產新版本。UNIQUE `(project_id, agent_key)`（部分索引，`WHERE agent_key IS NOT NULL`）。CHECK `agent_key_source`：`agent_key IS NULL OR source = 'agent'`（0030） |
| `agent_spec` | jsonb | 可 NULL；Agent 交的流程規格（觸發、節點圖、需要的外部連線、需人工提供的項目；確認啟用時在 `connections[].connection_id` 記下綁定的連線 ID）。不含 secret 與應用資料（0030） |
| `created_at`、`updated_at` | timestamptz | NOT NULL |

索引 `(project_id, status)`；`ix_automation_flows_source_task_id`（`source_task_id`）；`uq_automation_flows_project_agent_key`（唯一，見上）；部分索引 `ix_automation_flows_due`（`next_run_at`，`WHERE status = 'active' AND next_run_at IS NOT NULL`，平台排程撈到期）、`ix_automation_flows_subscription`（`(project_id, trigger_event_type)`，`WHERE status = 'active'`，事件分送）。
刪除是硬刪除（只允許 draft／disabled），版本、執行紀錄、副本事件一起 CASCADE。

## automation_flow_versions（0022，#62）

`id` PK、`flow_id`（FK CASCADE）、`version` int、`definition` jsonb NOT NULL（正規化後的 n8n workflow：`nodes`、`connections`、`settings`；**不含 secret**，只有佔位字串）、`node_types` varchar[] NOT NULL（去重排序）、`note` varchar(500)、`created_by`（FK → users，SET NULL）、`created_at`。UNIQUE `(flow_id, version)`；舊版本不修改。

## automation_flow_runs（0022，#62）

執行紀錄：n8n 回報（`POST /automation/runs/report`）或重跑時建立。
`id` PK、`flow_id`（FK CASCADE）、`flow_version` int（建立時的 `active_version`）、`event_id`（FK → event_outbox，SET NULL）、`n8n_execution_id` varchar(64)、`status`（CHECK queued／running／succeeded／failed）、`started_at`、`finished_at`、`error` text（存前 2000 字）、`rerun_of`（FK → 自己，SET NULL）、`created_by`（FK → users，SET NULL；重跑的人）、`created_at`、`updated_at`。
索引 `(flow_id, created_at)`、`(event_id)`；部分 UNIQUE `uq_automation_flow_runs_flow_execution`（`(flow_id, n8n_execution_id) WHERE n8n_execution_id IS NOT NULL`，同一次 n8n 執行只有一筆）。

## notification_preferences（0023，#63）

使用者的通知偏好（使用者 × Project × 事件型別 × 管道）。**沒有任何一列＝全部開啟**；判斷時越具體越優先：
(Project, 事件) > (Project, 全部事件) > (全部專案, 事件) > (全部專案, 全部事件) > 預設開
（`app/services/notification_preferences.py`）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `id` | uuid，PK | |
| `user_id` | uuid | NOT NULL，FK → `users.id`（CASCADE）；索引 |
| `project_id` | uuid | 可 NULL（＝全部專案），FK → `projects.id`（CASCADE） |
| `event_type` | varchar(100) | 可 NULL（＝全部事件）；API 只接受 `schedule.tick` 以外的事件型別 |
| `channel` | varchar(20) | NOT NULL；CHECK `email`／`teams` |
| `enabled` | boolean | NOT NULL，預設 true |
| `created_at`、`updated_at` | timestamptz | NOT NULL |

UNIQUE `uq_notification_preferences_scope`：`(user_id, project_id, event_type, channel)` **NULLS NOT DISTINCT**（PostgreSQL 15+），NULL 也算同一個值。`PUT /me/notification-preferences` 整份取代該使用者的列。

## notification_deliveries（0023，#63）

平台每寄一封信（或送一則 Teams）一列（`app/services/notification_delivery.py`）。只記摘要，不存內文。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `id` | uuid，PK | 也是失敗稽核 `notification.delivery_failed` 的 resource_id |
| `channel` | varchar(20) | NOT NULL；CHECK `email`／`teams` |
| `connection_id` | uuid | 可 NULL，FK → `external_connections.id`（SET NULL） |
| `recipient_user_id` | uuid | 可 NULL，FK → `users.id`（SET NULL）；Teams 一則送整個頻道時為 NULL |
| `to_address` | varchar(320) | NOT NULL；實際寄到的地址（改寄時是測試信箱；Teams 是 `teams:{頻道標籤或連線名稱}`） |
| `original_address` | varchar(320) | 可 NULL；測試環境改寄時的原收件人 |
| `event_id` | uuid | 可 NULL；**不設 FK**（outbox 之後可能清理，紀錄要留著）；索引 |
| `flow_id` | uuid | 可 NULL，FK → `automation_flows.id`（SET NULL） |
| `project_id` | uuid | 可 NULL，FK → `projects.id`（SET NULL）；投遞告警為 NULL |
| `status` | varchar(20) | NOT NULL；CHECK `sent`／`failed`／`skipped` |
| `error` | text | 可 NULL；不含憑證的中文原因（例：「SMTP 登入被拒」「使用者關閉了這個管道」「不在通知白名單」） |
| `sent_at` | timestamptz | 可 NULL；sent 時的時間 |
| `created_at` | timestamptz | NOT NULL；索引 |

## n8n schema（#69，不在 migration）

compose 的一次性服務 `n8n-db-init`（`integrations/n8n/db-init.sh`）建立受限 Role `N8N_DB_USER` 與它擁有的
`n8n` schema，給 n8n 放它自己的表（`DB_POSTGRESDB_SCHEMA=n8n`）。表由 n8n 管理，不在 ORM、migration
與本文件內；Alembic 只比對 `public`。

## knowledge_documents（0021，#70）

一份公司知識文件（原檔在 `KNOWLEDGE_ROOT`，段落與向量在 `knowledge_chunks`）。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `title` | varchar(200) | NOT NULL |
| `filename` | varchar(255) | NOT NULL，原檔名（只用在顯示，不用在儲存路徑） |
| `department_id` | uuid | 可 NULL，FK → `departments.id`（RESTRICT）；NULL＝全公司 |
| `classification` | varchar(20) | NOT NULL，CHECK 只能是 `public`／`internal`／`confidential` |
| `status` | varchar(20) | NOT NULL，預設 `active`，CHECK 只能是 `active`／`disabled`／`deleted`（`deleted`＝軟刪除） |
| `version` | int | NOT NULL，預設 1，>= 1；最新上傳的版本 |
| `indexed_version` | int | 可 NULL；目前可被檢索的段落版本（NULL＝沒有）。新版處理完成前仍是舊版 |
| `file_path` | varchar(500) | NOT NULL，相對於 `KNOWLEDGE_ROOT`（`<aa>/<bb>/<uuid>`） |
| `mime_type` | varchar(100) | NOT NULL |
| `size_bytes` | bigint | NOT NULL，>= 0 |
| `processing_status` | varchar(20) | NOT NULL，預設 `pending`，CHECK 只能是 `pending`／`processing`／`ready`／`failed` |
| `processing_error` | text | 可 NULL，給人看的失敗原因 |
| `processed_at` | timestamptz | 可 NULL |
| `chunk_count` | int | NOT NULL，預設 0，>= 0 |
| `hit_count` | int | NOT NULL，預設 0，>= 0；檢索命中次數 |
| `last_hit_at` | timestamptz | 可 NULL（命中時更新，不改 `updated_at`） |
| `cloud_allowed` | boolean | NOT NULL，預設 true；建立、分級變更、每次處理時依 `KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS` 算出的快照；false＝不產生向量、不可被 AI 使用 |
| `created_by` | uuid | 可 NULL，FK → `users.id`（SET NULL） |

索引 `ix_knowledge_documents_department_id_status`（`department_id`, `status`）。

## knowledge_chunks（0021，#70）

文件的檢索段落（只有 `id` 與 `created_at`，沒有 `updated_at`）。每次處理新版本時整批換掉。

| 欄位 | 型別 | 限制 |
|---|---|---|
| `document_id` | uuid | NOT NULL，FK → `knowledge_documents.id`（CASCADE），索引 |
| `document_version` | int | NOT NULL；段落屬於哪個版本，檢索只取等於 `indexed_version` 的段落 |
| `ordinal` | int | NOT NULL，>= 0，段落順序 |
| `content` | text | NOT NULL；**原文（未遮罩）**，只在資料庫內保存，送 embedding 的版本才經 Gateway 遮罩 |
| `token_estimate` | int | NOT NULL，>= 0 |
| `embedding` | vector(N) | NOT NULL；N 是 upgrade 當下環境變數 `AI_EMBEDDING_DIMENSIONS`（預設 1024、上限 2000，須與 Gateway 設定一致）；ORM 以不指定維度的 `Vector()` 宣告，migration 以 DDL 建立實際的 `vector(N)` |
| `metadata` | jsonb | NOT NULL，預設 `{}`；`filename`、`mime_type`（ORM 屬性名 `chunk_metadata`） |
| `created_at` | timestamptz | NOT NULL |

索引 `ix_knowledge_chunks_document_id`；HNSW 索引 `ix_knowledge_chunks_embedding_hnsw`（`vector_cosine_ops`，cosine 距離排序用）。換模型或維度要新增 migration 改欄位型別，並把全部文件重新處理。

## 與規格書 5.1、5.2 的差異

- 連結表（`user_roles`、`role_permissions`）另有自己的 `id` 與時間欄位。
- 規格書 5.1 列的 `created_by`、`deleted_at`：只有部分表有 `created_by`（`conversations`、`attachments`、`agent_tasks`、`app_versions`、`external_connections`、`knowledge_documents`、`automation_flows`、`automation_flow_versions`、`automation_flow_runs`），沒有任何表有 `deleted_at`；Project 與對話用 `status = archived` 封存，不實體刪除。
- `status` 只有 `organizations`、`users`、`projects`、`conversations`、`agents`、`llm_calls`、`agent_tasks`、`agent_executions`、`specifications`、`applications`、`app_versions`、`deployments`、`app_repositories`、`code_services`、`code_service_builds`、`backup_runs`、`incidents`、`incident_notifications`、`remediation_actions`、`deployment_observations`、`external_connections`、`knowledge_documents`（另有 `processing_status`）、`event_outbox`、`automation_flows`、`automation_flow_runs`、`notification_deliveries` 有。
- 規格書 5.2 E 的 `data_models`、`pages`、`api_definitions`、`workflows` 不建表，都在 `app_versions.dsl` 裡（ADR-0001）；`applications` 沒有 `generation_mode`、`app_type`（ADR-0002）；`app_environments` 不建，改看 `deployments` 與 `applications.test_version_id`（#44）。
- 母單 #43 的 `incidents` 另加 `rule_code`、`target`（組成指紋）、`title`、`summary`、`source_recovered_at`；`incident_events` 另加 `actor_user_id`；`alert_rules` 另加 `description`、`updated_by`（#48）。
- 母單 #43 的 `remediation_actions` 另加 `triggered_by`、`triggered_by_user_id`、`task_id`、`reason`、`precheck`、`result`、`error`；`incidents` 加 `diagnosis_task_id`；新增 `ops_settings`（#57）。
- `projects` 多了 `department_id`（ADR-0010 的部門可見範圍需要）。
- `agents` 沒有 `system_prompt`、`tool_permissions`（ADR-0005），多 `implemented`，`model_provider` 只允許 `anthropic`（ADR-0014）。
- 任務表的 `output` 改為 `result`（jsonb）；新增 `task_events`、`llm_calls`、`project_context`（Phase 2 決定）。
- `users.auth_provider` 已不適用（ADR-0013），見 `users` 一節。

## 尚未建立

需求（requirements）等表。

平台資料表建在 PostgreSQL 預設的 `public` schema；各應用的獨立 schema 與 DB Role（規格書 5.4、ADR-0001）由 Metadata Runtime 在部署時建立（#82，見下方〈應用 schema〉），平台自己仍用 PostgreSQL 超級使用者連線（見 `SECURITY.md`）。

## 資料庫角色（0010）

migration 0010 建立兩個 PostgreSQL 角色，給 Metadata Runtime（#82）使用。角色屬於整個 cluster（不是某個資料庫），所以建立、設定屬性與 GRANT 都冪等；密碼來自 `RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD`（只有 migrate 服務讀，見 `docs/SECURITY.md`）。

| 角色 | 屬性 | 權限 |
|---|---|---|
| `runtime` | LOGIN、**NOINHERIT**、NOSUPERUSER、NOCREATEDB、NOCREATEROLE、NOREPLICATION、NOBYPASSRLS | `CONNECT` 資料庫、`USAGE` schema `public`；`SELECT`：`applications`、`app_versions`、`app_role_assignments`、`departments`、`user_roles`、`roles`；`users` 只有欄位層級的 `SELECT (id, employee_no, username, email, department_id, status, created_at, updated_at)`（沒有 `password_hash`、`external_subject`、`auth_provider`、`password_login_enabled`、`last_login_at`）。沒有 `app_repositories`、`audit_logs`、`llm_calls` 與其他任何表的權限，也不能寫入 |
| `runtime_admin` | LOGIN、**CREATEROLE**、NOINHERIT、NOSUPERUSER、NOCREATEDB、NOREPLICATION、NOBYPASSRLS | `CONNECT` 資料庫、`CREATE` 資料庫（部署時建立應用 schema 與應用角色：測試 `app_<code>_test`，正式 `app_<code>_owner`、`app_<code>`；#82、P5-e1）；**沒有任何資料表權限** |

- NOINHERIT：#82 把各應用的 NOLOGIN 角色 GRANT 給 `runtime`、`runtime_admin`（`WITH SET TRUE, INHERIT FALSE`）時，只能靠 `SET ROLE` 取得，不會自動繼承全部應用的權限。
- P5-e1 的 migration 0025 不建任何 DB 角色、也不需要給 `runtime_admin` 額外權限：`CREATEROLE` 自己建立的角色在 PostgreSQL 16 以上自動有 ADMIN OPTION，可再 GRANT 給 `runtime`，預設權限由擁有者角色自己設定。
- 兩個角色都不 GRANT 給任何人（包含 api、worker 使用的平台擁有者帳號）。
- 降級：收回上述權限並 `DROP OWNED`；若其他資料庫仍有該角色的權限，`DROP ROLE` 會失敗，migration 只發出 NOTICE 並保留角色。

## 應用 schema（#82，不屬於 Alembic）

Metadata Runtime 在**部署**時為每個應用建立 PostgreSQL schema（`<code>` 是 `applications.code`），測試與正式環境各一個：

| 環境 | schema | 角色 |
|---|---|---|
| 測試 | `app_<code>_test` | 同名單一角色 `app_<code>_test`（NOLOGIN、NOINHERIT）：schema 與所有表的擁有者，同時是請求角色（Phase 3 的取捨，owner 決定維持，見 `SECURITY.md`）；以 `WITH SET TRUE, INHERIT FALSE` GRANT 給 `runtime` 與 `runtime_admin` |
| 正式（P5-e1，ADR-0020） | `app_<code>` | **擁有者** `app_<code>_owner`（NOLOGIN、NOINHERIT）：擁有 schema 與所有表，只 GRANT 給 `runtime_admin`（`WITH SET`），**不** GRANT 給 `runtime`，部署時 `SET ROLE` 後做 DDL。**請求角色** `app_<code>`（NOLOGIN、NOINHERIT）：只 GRANT 給 `runtime`（`WITH SET`）；schema `USAGE`、表 `SELECT`／`INSERT`／`UPDATE`／`DELETE`、sequence `USAGE`／`SELECT`，新表靠 `ALTER DEFAULT PRIVILEGES FOR ROLE app_<code>_owner IN SCHEMA app_<code>` 自動授權；`schema_meta` 只有 `SELECT`。兩個角色都在第一次正式部署時由 `runtime_admin` 建立 |
| QA（P5-b1 #75） | `app_<code>_qa` | 角色模型比照正式環境：擁有者 `app_<code>_qa_owner`（只 GRANT 給 `runtime_admin`）、只有 DML 的請求角色 `app_<code>_qa`（只 GRANT 給 `runtime`）。**每次 QA 執行前重建**（runtime 內部介面 `prepare`：`DROP SCHEMA … CASCADE`、`DROP ROLE` 再重建，套用該版 DSL），結束時 `teardown` 刪除（`QA_KEEP_SCHEMA=true` 時保留到下一次 prepare）。資料都是合成身分建立的測試資料，`created_by` 是 `uuid5(qa_runs.id, 夾具 key)` |

下文的表結構三個環境相同（`outbox` 事件的 `environment` 依環境是 `test`、`production` 或 `qa`；QA 環境的事件不投遞，schema 刪除時一起消失）。

這些物件由 runtime 依 DSL 管理，**不屬於 Alembic migration**（`alembic check` 不會看到它們）。`public` 對這個 schema 沒有 `USAGE`。

**實體表**（每個 DSL 實體一張，表名＝實體代碼，所有識別字都加雙引號）：

| 欄位 | 型別 | 說明 |
|---|---|---|
| `id` | uuid | 主鍵，預設 `gen_random_uuid()` |
| `created_by` | uuid | NOT NULL；建立者（平台使用者 id，不建外鍵） |
| `created_department_id` | uuid | 可 NULL；建立者當時的部門 |
| `created_at`、`updated_at` | timestamptz | NOT NULL，預設 `now()` |
| `deleted_at` | timestamptz | 可 NULL；軟刪除 |
| `state` | varchar(48) | 可 NULL；簽核狀態，一律建立 |
| 自訂欄位 | 見下表 | **一律可空**（`required` 由 runtime 在寫入時檢查）；不建外鍵 |

DSL 型別 → SQL：`string` → `varchar(max_length 或 255)`、`text` → `text`、`integer` → `bigint`、`decimal` → `numeric(24,6)`、`boolean` → `boolean`、`date` → `date`、`datetime` → `timestamptz`、`enum` → `varchar(100)`、`reference`／`user`／`department` → `uuid`。

**索引**：系統索引 `sx_<實體前 24 字>_<sha1 前 10 碼>` 建在 `(created_by)`、`(state)`；DSL `indexes` 的索引 `ix_...`；欄位 `unique: true` 的唯一索引 `ux_...`。唯一索引一律 `WHERE deleted_at IS NULL`（軟刪除的資料不佔用唯一值）。名稱的 sha1 輸入是 `實體|欄位(逗號)|unique`，同一個定義永遠是同一個名稱。

**固定表**（每個應用 schema 都有，`runtime_schema_version = 3`；改這些表時提高版本號且只做加法。首次部署建最新版；已部署的 schema 在下一次部署（含同版本重跑）時以 `upgrade_fixed_table` 操作 `ADD COLUMN IF NOT EXISTS` 補上，見 `apps/runtime/jb_one_runtime/ddl/fixed_tables.py`）：

| 表 | 用途與欄位 |
|---|---|
| `schema_meta` | 部署歷程，每次部署（含切版本）一列：`id`（bigserial）、`app_version_id`、`version`、`dsl_version`、`dsl`（jsonb，當時的 DSL）、`physical`（jsonb，見下）、`ddl`（jsonb，執行過的 SQL 清單）、`runtime_schema_version`、`deployment_id`、`applied_at`。**最新一列（`ORDER BY id DESC LIMIT 1`）就是目前狀態** |
| `approval_instances` | 一次送簽（一張單）：`entity`、`record_id`、`transition`、`status`（`in_progress`／`approved`／`rejected`）、`current_step`（目前這一關的 `seq`）、`requested_by`、`requested_department_id`、`created_at`、`completed_at`；v2 加 `from_state`（送出時的狀態）、`target_state`（transition 的 `to`）、`reject_to`（送出當下的快照，DSL 之後改版不影響進行中的單）；索引 `(entity, record_id)` |
| `approval_steps` | **每一關的每位核准人一列**（送出當下解析）：`instance_id`（FK → `approval_instances`，CASCADE）、`step_code`、`seq`（DSL `steps` 的索引）、`mode`（all／any）、`approver_user_id`、`status`（`waiting`／`pending`／`approved`／`rejected`／`skipped`／`cancelled`）、`comment`、`acted_at`、`created_at`；v2 加 `step_name`、`step_state`、`approver_group`（`approvers[]` 的索引）、`approver_type`、`activated_at`（輪到這一關的時間）；v3（#68）加 `overdue_notified_at`（已發過 `approval.overdue`，同一關只提醒一次）；索引 `(approver_user_id, status)`、v2 加 `(instance_id, seq)` |
| `record_history` | 異動紀錄：`id`（bigserial）、`entity`、`record_id`、`action`（`create`／`update`／`delete`／`transition`／`submit`／`approve`／`reject`）、`actor_id`、`from_state`、`to_state`、`changes`（jsonb）、`comment`、`created_at`；v2 加 `transition`、`step_code`；索引 `(entity, record_id, created_at)` |
| `outbox` | 應用 schema 的事件表：`id`（bigserial）、`event_type`、`payload`（jsonb）、`created_at`、`published_at`、`attempts`；部分索引 `(id) WHERE published_at IS NULL`。**自 #68 起只有 QA 環境寫入**（QA 的事件不送出）；測試與正式環境的事件改寫平台 `event_outbox`（ADR-0021），這張表保留不 DROP（ADR-0020），#68 之前寫入的舊事件不會補送 |

**`physical` 登錄表**（`schema_meta.physical`）記錄 schema 裡實際存在的表、欄位與索引，planner 以它（而不是 DSL）判斷哪些已建立；**被移除的欄位保留在裡面**（不實際 DROP；正式環境另外保留被拿掉的實體、enum 選項與簽核狀態，記在部署計畫的 `retained`）：

```json
{"tables": {"work_request": {"columns": {"title": {"type": "string", "sql": "varchar(200)", "reference": null}}}},
 "indexes": {"ix_work_request_ab12cd34ef": {"entity": "work_request", "fields": ["assignee"], "unique": false}}}
```

系統索引不記在 `indexes`；`indexes` 只記從 DSL 產生的 `ix_`／`ux_`。

**重設測試資料**（只對測試環境；正式環境沒有這條退路，ADR-0020）：清空 schema 內除 `schema_meta` 以外所有表（含被移除但保留的實體表）的資料並重設序列，保留結構與 `schema_meta`。

## 平台 schema、應用 schema 與資料庫角色的關係

平台表在 `public` schema，各應用資料在自己的 schema；兩邊由 DB 角色隔開，runtime 只用受限的 `runtime`／`runtime_admin`，不用平台擁有者帳號。

```mermaid
flowchart LR
    subgraph platform["平台 public schema（migration 管理）"]
        P1["applications／app_versions／app_role_assignments<br/>departments／user_roles／roles"]
        P2["users（只開 8 個非敏感欄位）"]
        P3["deployments／app_repositories／app_secrets<br/>audit_logs…（runtime 沒有權限）"]
    end
    subgraph app["應用 schema app_#lt;code#gt;_test／app_#lt;code#gt;（runtime 部署時建立，不在 Alembic）"]
        A1["實體表（DSL 的 entities）"]
        A2["固定表：schema_meta／approval_instances／approval_steps／record_history／outbox"]
    end
    owner["平台擁有者帳號<br/>（api、worker、migrate）"]
    rt["runtime（LOGIN、NOINHERIT）<br/>唯讀 public 的身分資料"]
    adm["runtime_admin（LOGIN、CREATEROLE、NOINHERIT）<br/>只有 CREATE ON DATABASE"]
    role["測試：應用角色 app_#lt;code#gt;_test（NOLOGIN、NOINHERIT）<br/>＝同名 schema 與所有表的擁有者，也是請求角色<br/>正式：擁有者 app_#lt;code#gt;_owner（只給 runtime_admin）<br/>＋請求角色 app_#lt;code#gt;（只給 runtime，只有 DML）"]
    owner -->|"讀寫"| P1
    owner --> P3
    rt -->|"SELECT"| P1
    rt -->|"欄位層級 SELECT"| P2
    adm -->|"首次部署：CREATE ROLE、CREATE SCHEMA"| role
    rt -->|"SET ROLE（每個請求的交易內 SET LOCAL）"| role
    adm -->|"SET ROLE（部署的 DDL）"| role
    role -->|"擁有"| A1
    role -->|"擁有"| A2
```

- 測試環境的應用角色用 `GRANT "app_<code>_test" TO runtime／runtime_admin WITH SET TRUE, INHERIT FALSE` 交給兩個 runtime 角色；正式環境的擁有者 `app_<code>_owner` 只交給 `runtime_admin`、請求角色 `app_<code>` 只交給 `runtime`（所以 runtime 不能 `SET ROLE` 成擁有者，請求處理做不了 DDL）。都只能 `SET ROLE`，不會自動繼承；讀寫應用資料一律先切成應用角色，連線還回連線池前 `RESET ROLE`（`apps/runtime/jb_one_runtime/db.py`）。
- 平台庫的資料（哪個應用、哪個版本、誰有哪個應用角色、部門與使用者）由 `runtime` 在切換角色**之前**唯讀查詢；沒有任何 migration 把 `public` 的平台表權限授予應用角色。
- 部署（`runtime_admin`）：第一次部署建角色與 schema，再切成應用角色（正式環境是擁有者角色）建表與寫 `schema_meta`；之後的部署都在該角色底下執行 DDL。正式環境第一次部署另有 `grant_privileges` 操作：設定 `ALTER DEFAULT PRIVILEGES`（新表自動授權給請求角色），並收回請求角色對 `schema_meta` 的寫入。
