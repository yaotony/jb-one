# API 規格

反映 `apps/api` 與 Metadata Runtime（`apps/runtime`，獨立服務）目前（Phase 0～5，其中 Phase 5 為資安掃描閘門 P5-c #74、應用正式環境 P5-e1 #139、發布申請與回復 P5-e2 #77、QA P5-b1 #75、部署管理中心與環境卡 P5-f #78（P5-b2 #140 hold）；Phase 3 為應用／版本／部署／應用角色指派與部門主管 #81、Metadata Runtime 與部署 #82、記錄與名錄 #83、簽核引擎與我的待簽 #84、生成流程與 continue #86；Phase 6 不依賴 Phase 3 的 P6-a #69、P6-b #62、P6-c #63、P6-d #61、P6-f #70、P6-g1 #64（n8n 反向代理不在 OpenAPI）；以及 Phase 7 的監控底座 #45、資料庫備份 #46、異常紀錄 #48、Maintenance Agent #57、維運報告 #59）的實作；端點清單與 FastAPI 實際註冊的路由逐一核對過（Phase 4 的端點、SSE 事件與錯誤碼由 P4-h #58 再核對一次，`apps/api/tests/test_phase4_permission_matrix.py` 對 Phase 4 的 17 個寫入與程式碼服務端點驗證權限（代理見 `test_service_proxy.py`））。開發環境可看互動文件 <http://127.0.0.1:8000/docs>（`/openapi.json`）；`APP_ENV=production` 時兩者都關閉。

## 總覽

- **Base path**：`/api/v1`（健康檢查例外，在 `/health*`）。
- **認證**：除健康檢查、`/auth/login`、`/auth/refresh`、`/auth/logout`、SSO 兩個端點、Alertmanager 告警 webhook（共享密鑰，見「異常紀錄與告警」）外，全部需要 `Authorization: Bearer <access token>`；沒帶或無效回 401。SSE 端點是例外，改用一次性 ticket（見「SSE 事件表」）。內部端點（resolve、收件人解析、通知渲染／寄送、外部連線代呼叫、執行回報）只認 HMAC 簽章，不吃 Bearer（見各章）。
- **授權**：權限碼（`core/permissions.py`）決定能不能呼叫；Project 相關資源另外套用可見性（ADR-0010）：看不到所屬專案一律 404，看得到但不能寫回 403。部門範圍見「使用者、部門、角色」。
- **資料格式**：JSON、UTF-8；時間為 ISO 8601（含時區）；ID 為 UUID。金額欄位 `cost_twd` 以 float（小數 4 位）回傳，只供顯示，資料庫存 `NUMERIC(14,4)`。
- **端點分組**：

| 群組 | 路徑前綴 | 章節 |
|---|---|---|
| 健康檢查與指標 | `/health*`、`/metrics` | 健康檢查 |
| 認證與 SSO | `/auth*` | 認證 |
| Dashboard | `/dashboard` | Dashboard |
| 我的待簽 | `/me/inbox` | 我的待簽 |
| 使用者、部門（含部門主管 `manager_user_id`，#81）、角色 | `/users`、`/departments`、`/permissions`、`/roles` | 使用者、部門、角色 |
| 稽核 | `/audit-logs` | 稽核 |
| Project 與成員 | `/projects` | Project 與成員 |
| 對話、訊息、附件 | `/projects/{id}/conversations`、`/conversations`、`/attachments` | 對話、訊息、附件 |
| AI 用量與 Provider | `/ai/usage`、`/ai/providers` | AI 用量與模型供應商 |
| AI 任務與 SSE | `/ai/generate`、`/ai/tasks`（含 `/ai/tasks/{id}/continue`、`/cancel`、`/retry`、`/handover`、`/overview`、`/logs`）、`/ai/events/ticket`、`/projects/{id}/events`、`/ai/tasks/{id}/events` | AI 任務與 SSE |
| 規格文件與專案上下文 | `/projects/{id}/specifications`、`/specifications`、`/projects/{id}/context` | 規格文件與專案上下文 |
| Agent 管理 | `/agents` | Agent 管理 |
| Application、版本、應用角色指派與應用 repo | `/projects/{id}/application`、`/applications`、`/applications/{id}`、`/applications/{id}/versions`、`/app-versions/{id}`、`/applications/{id}/role-assignments`、`/applications/{id}/repo/provision` | Application 與應用 repo |
| 部署與重設測試資料 | `/applications/{id}/deployments`（GET、POST）、`/deployments`（跨應用部署管理中心，P5-f #78）、`/deployments/{id}`、`/applications/{id}/test-data/reset` | 部署到測試環境與重設測試資料 |
| 程式碼服務與建置 | `/applications/{id}/services`、`/applications/{id}/services/sync`、`/services/{id}`、`/services/{id}/builds`、`/builds/{id}`（`/log`、`/diff`、`/retry`）、`/services/{id}/pull-requests/{n}/comments` | 程式碼服務與建置 |
| 合併、回復、版本比較、已移除的發布端點與應用憑證 | `/applications/{id}/environments/test/rollback`、`/applications/{id}/versions/compare`、`/applications/{id}/publish`（410）、`/applications/{id}/secrets`（`?environment=test｜production`） | 合併、回復、版本比較與應用憑證 |
| 發布申請與核准、正式環境手動回復 | `/applications/{id}/releases*`、`/releases*`、`/applications/{id}/environments/production/rollback*` | 發布申請與核准（P5-e2 #77） |
| QA 執行與測試案例、QA 中心 | `/applications/{id}/qa/runs`（GET、POST）、`/qa/runs`、`/qa/runs/{id}`（`/cancel`、`/logs`）、`/applications/{id}/test-cases` | QA 執行（P5-b1 #75） |
| 程式碼服務代理 | `/apps/{app_code}/prod/svc/{service}/{path}`（正式）、`/apps/{app_code}/test/svc/{service}/{path}`（測試）、舊別名 `/apps/{app_code}/svc/{service}/{path}`（= 測試）（暫放在 api，不在 OpenAPI） | 程式碼服務代理 |
| Metadata Runtime | `/runtime/health*`、`/runtime/prod/apps/{code}/…`（正式）、`/runtime/test/apps/{code}/…`（測試）、舊別名 `/runtime/apps/{code}/…`（= 測試，deprecated；以下為路由範例）`/runtime/apps/{code}/manifest`、`/runtime/apps/{code}/entities/{entity}/records*`（含 `history`、`transitions/{transition}`、`approval/{approve｜reject}`、`approvals`）、`/runtime/apps/{code}/inbox`、`/runtime/apps/{code}/dashboards/{dashboard}`、`/runtime/apps/{code}/reports/{report}`（與 `/export`，P6-e #66）、`/runtime/apps/{code}/directory/{users｜departments}`、`/runtime/internal/*`（`deployments`、`apps/{code}/test-data/reset`、`users/{id}/inbox`、`apps/{code}/health`、`apps/{code}/records/{entity}/{record_id}/current-approvers`、`apps/{code}/reports/{report}/export`、`apps/{code}/roles/{role}/members`、`qa/{code}/prepare`、`qa/{code}/execute`、`qa/{code}/teardown`；獨立服務，port 8001，不在 `/api/v1` 底下） | Metadata Runtime API |
| 資料庫備份 | `/ops/backups` | 資料庫備份 |
| 異常紀錄與告警 | `/ops/alerts/webhook`、`/ops/incidents`、`/ops/events/ticket`、`/ops/alert-rules`、`/ops/silences`、`/ops/overview` | 異常紀錄與告警 |
| Maintenance Agent 與白名單修復 | `/ops/incidents/{id}/diagnose`、`/ops/incidents/{id}/actions`、`/ops/settings` | 異常紀錄與告警 › Maintenance Agent |
| 維運報告 | `/ops/reports` | 維運報告 |
| 平台內通知 | `/notifications` | 平台內通知 |
| 知識庫 | `/knowledge` | 知識庫 |
| 自動化：n8n 編輯器反向代理 | `/automation/editor-session`、`/automation/n8n/*` | 自動化：n8n 編輯器反向代理 |
| 外部連線 | `/integrations/connections*` | 外部連線 |
| 自動化流程 | `/automation/catalog`、`/automation-flows*`、`/projects/{id}/automation-flows*`、`/automation/runs/*` | 自動化流程 |
| 通知與平台節點 | `/me/notification-preferences`、`/automation/recipients/resolve`、`/notifications/*`、`/integrations/connections/{id}/invoke` | 通知與平台節點 |

## 統一回應格式

成功：

```json
{ "success": true, "data": {}, "meta": {} }
```

失敗：

```json
{ "success": false, "error": { "code": "NOT_FOUND", "message": "找不到請求的資源", "details": [] } }
```

型別定義：後端 `apps/api/app/schemas/common.py`、前端 `packages/shared-types/src/index.ts`，兩邊要一起改。

## Request ID

每個回應都帶 `X-Request-ID`。請求帶了合法值（`A-Z a-z 0-9 . _ : -`，最長 128 字元）就沿用，否則產生 UUID。同一個值會出現在該請求的日誌 `request_id` 欄位。

## 健康檢查

| Method | Path | 說明 | 成功 | 失敗 |
|---|---|---|---|---|
| GET | `/health/live` | 程序存活，不碰任何依賴 | 200 | — |
| GET | `/health/ready` | PostgreSQL `SELECT 1`＋Redis `PING` | 200 | 503 |
| GET | `/health` | 同 `ready`，另附版本與環境 | 200 | 503 |
| GET | `/metrics` | Prometheus 指標（text 格式）；來源網段＋`Authorization: Bearer <METRICS_TOKEN>`，**不在 OpenAPI**（#45，見 `SECURITY.md`） | 200 | 403 `FORBIDDEN` |

前三個端點不需要認證（`/health` 公開版本與環境名稱，見 `SECURITY.md`）。

### 回應格式

`GET /health/live`

```json
{ "success": true, "data": { "status": "alive" }, "meta": {} }
```

`GET /health/ready`（200）

```json
{
  "success": true,
  "data": {
    "status": "ready",
    "checks": [
      { "name": "database", "status": "ok", "latency_ms": 2.31, "error": null },
      { "name": "redis", "status": "ok", "latency_ms": 0.84, "error": null }
    ]
  },
  "meta": {}
}
```

`GET /health` 的 `data` 另有 `version`（`APP_VERSION`）與 `environment`（`APP_ENV`）。

依賴不可用（503）：`details` 列出**每一項**檢查結果；`error` 只放例外類別名稱，不含訊息（避免洩漏主機位址或連線字串）。

```json
{
  "success": false,
  "error": {
    "code": "SERVICE_UNAVAILABLE",
    "message": "依賴服務不可用：redis",
    "details": [
      { "name": "database", "status": "ok", "latency_ms": 2.1, "error": null },
      { "name": "redis", "status": "error", "latency_ms": null, "error": "ConnectionError" }
    ]
  }
}
```

兩項檢查並行，各自的逾時是 `HEALTH_CHECK_TIMEOUT_SECONDS`（預設 2 秒）。

## 認證（`/api/v1/auth`）

帳密登入使用員工編號或 email；refresh token 只放在 httpOnly cookie（名稱 `AUTH_COOKIE_NAME`、路徑 `/api/v1/auth`、預設 SameSite=Strict），不出現在回應本文；access token 放在回應本文，前端只存記憶體（預設 15 分鐘，`ACCESS_TOKEN_TTL_SECONDS`；refresh 預設 14 天，每次 refresh 都輪替，重用已輪替的 token 會撤銷整串並寫稽核）。實作在 `apps/api/app/api/v1/auth.py`、`services/auth.py`。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| POST | `/auth/login` | `{identifier, password}`（員工編號或 email，email 不分大小寫）。回 `{access_token, expires_in}`，並設定 refresh cookie | 401 `INVALID_CREDENTIALS`（帳號不存在、密碼錯、已停用、不能帳密登入一律同一則訊息）、422、429 `RATE_LIMITED` |
| POST | `/auth/refresh` | 用 cookie 裡的 refresh token 換新的 access token，同時輪替 refresh token | 401 `UNAUTHORIZED`、429 |
| POST | `/auth/logout` | 撤銷目前的 refresh token、清除 cookie；沒有 cookie 也回 200 | — |
| GET | `/auth/me` | 目前使用者：`id`、`employee_no`、`username`、`email`、`status`、`password_login_enabled`、`sso_bound`、`department`、`roles`、`permissions`（權限碼，前端據此決定選單與按鈕） | 401 |
| POST | `/auth/change-password` | `{current_password, new_password}`（新密碼至少 12 字元，不可與目前相同）。成功後撤銷其他裝置的登入 | 400 `INVALID_CURRENT_PASSWORD`、401、422 |
| GET | `/auth/sso/login` | Entra ID SSO 起點，302（見下） | 404 `SSO_DISABLED` |
| GET | `/auth/sso/callback` | Entra ID 導回，302（見下） | 404 `SSO_DISABLED` |

登入與 refresh 依 IP 與帳號限流（`LOGIN_RATE_LIMIT_*`、`REFRESH_RATE_LIMIT_*`），超過回 429 `RATE_LIMITED`；登入超限另寫稽核 `auth.login.rate_limited`。稽核 action：`auth.login.succeeded`、`auth.login.failed`、`auth.login.rate_limited`、`auth.logout`、`auth.refresh.reuse_detected`、`auth.password.changed`、`auth.password.change_failed`、`auth.sso.login`、`auth.sso.bind`、`auth.sso.failed`、`auth.sso.rate_limited`。

### SSO 端點（Entra ID，ADR-0013）

OIDC Authorization Code Flow + PKCE。兩個端點都是瀏覽器整頁導向，**一律回 302**，不回 JSON（`SSO_ENABLED=false` 時例外，回 404）。實作在 `apps/api/app/api/v1/sso.py`、`apps/api/app/services/sso.py`。

| Method | Path | 說明 |
|---|---|---|
| GET | `/api/v1/auth/sso/login?next=/path` | 產生 state、nonce、PKCE verifier 後 302 到 Entra 授權頁。`next` 只接受站內相對路徑，否則用 `/` |
| GET | `/api/v1/auth/sso/callback` | Entra 導回這裡（`code`、`state`、`error`）。驗證後依 ADR-0013 綁定或登入 |

成功：設定與帳密登入相同的 refresh token httpOnly cookie，302 到 `FRONTEND_URL/login/callback?next=<path>`；前端呼叫 `POST /api/v1/auth/refresh` 取得 access token（access token 不出現在任何網址）。

失敗：302 到 `FRONTEND_URL/login?error=<代碼>`。實際原因只寫進稽核（`auth.sso.failed` 的 `details.reason`），不回給前端。

| 代碼 | 回應方式 | 情境 | 前端訊息 |
|---|---|---|---|
| `SSO_NOT_LINKED` | 302 `?error=` | 找不到對應員工帳號，或 ID Token 沒有 `email` | 這個 Microsoft 帳號還沒對到員工帳號，請聯絡資訊中心。 |
| `SSO_REJECTED` | 302 `?error=` | 其餘拒絕：state 無效／重放、瀏覽器不符、nonce／PKCE／簽章／issuer／audience／tenant 錯、過期、帳號停用、已綁他人 | Microsoft 登入未通過驗證，請再試一次；持續發生請聯絡資訊中心。 |
| `SSO_UNAVAILABLE` | 302 `?error=` | 連不上 Entra | Microsoft 登入服務暫時無法使用。 |
| `RATE_LIMITED` | 302 `?error=` | 同一 IP 超過 `SSO_RATE_LIMIT_*`（兩個端點共用） | 嘗試次數太多，請稍後再試。 |
| `SSO_DISABLED` | 404 JSON（統一錯誤格式） | `SSO_ENABLED=false`，兩個端點都回 404 | 目前未啟用 Microsoft 登入。 |

前端 `apps/web/lib/auth/messages.ts` 的訊息表要與上表一致；沒有對應代碼時顯示通用訊息。登入頁的 Microsoft 按鈕只在 web build 時 `NEXT_PUBLIC_SSO_ENABLED=true` 才可按，否則顯示停用與說明。

相關環境變數：`SSO_ENABLED`、`ENTRA_TENANT_ID`、`ENTRA_CLIENT_ID`、`ENTRA_CLIENT_SECRET`、`SSO_REDIRECT_URI`、`FRONTEND_URL` 等，見 `.env.example` 與 `apps/api/README.md`。

## Dashboard（`/api/v1/dashboard/summary`）

`GET /dashboard/summary`（登入即可）。**沒有資料來源或沒有權限的欄位整個不出現**（不是 0、不是 null）：

| 欄位 | 出現條件 | 說明 |
|---|---|---|
| `projects_count` | 所有人 | 我看得到、未封存的專案數 |
| `users_count` | 管理角色且有 `users.read` | 使用者數（Department Admin 只算本部門樹） |
| `ai_tasks_running` | `conversations.read` | 我看得到的專案中，queued／running 的 AI 任務（父任務）數 |
| `conversations_waiting_me` | `conversations.read` | 我是專案成員、狀態為 `waiting_user` 的對話數 |
| `ai_cost_month_twd`、`ai_budget_pct` | `ai.usage.read` | 本月（UTC）模型成本（NT$）與佔每月上限的百分比（Gateway 用量；Redis 暫時不可用時整組不出現） |
| `ai_tasks_7d` | `ai.usage.read` | `{succeeded, failed}`：近 7 日結束的父任務數（取消、接管不計）；全平台 |
| `last_backup` | `ops.backups.read` 且至少有一筆結束的備份 | 最後結束（成功或失敗）的一次資料庫備份：`{id, kind, status, started_at, finished_at, size_bytes}`；進行中的不算（#46） |
| `open_incidents` | `ops.incidents.read` | 未關閉異常數：`{open_total, by_severity: {critical, high, medium, low}}`；0 筆也回（有資料的狀態，不是不出現）（#56） |
| `qa_pass_rate_month` | 看得到至少一個應用 | 本月（Asia/Taipei，月初含、下月初不含）**結束**（`completed_at`）的 QA 執行中，`passed ÷（`passed`＋`failed`）`，0～100、小數一位（四捨五入）；`error`、`cancelled` 不計入分母；本月沒有任何計入的執行時為 `null`（欄位在、值為 null，不是不出現）。範圍是我看得到的應用（P5-f #78） |
| `deployments_month` | 同上 | `{test, production}`：本月（`completed_at`）成功的部署數，依環境；回復部署（`rollback_from` 非 NULL）不算 |
| `rollbacks_month` | 同上 | `{auto, manual}`：本月（`created_at`）建立的回復部署數，所有環境、不分狀態；`triggered_by=auto_rollback` 算 `auto`，`triggered_by=user` 且 `rollback_from` 非 NULL 算 `manual` |
| `approvals_waiting_me` | 所有人，runtime 取得到時 | 等我處理的簽核數（「等我簽核」；來源同 `GET /me/inbox` 的 `pending_total`，#84）。**只算正式環境**；平台上沒有任何已發布的應用時才算測試環境（P5-e1） |
| `my_apps_count` | 所有人，runtime 取得到時 | 「我的應用」數（`GET /me/inbox` 的 `my_apps_count`，#84，兩邊規則相同）：已發布且我在正式環境有應用角色的應用，加上已部署到測試環境、我是 Project 成員且在測試環境有應用角色的應用（不重複計算；P5-e1） |

三個 P5-f 欄位的「看得到的應用」同應用可見性（`applications.read` 看全部，其餘依 ADR-0010 與應用角色指派）；一個應用都看不到（或兩個權限碼都沒有）時三個欄位都不出現。實作在 `services/dashboard_apps.py`；日期邊界用固定的 UTC+8（`core/timezone.py`）。

`approvals_waiting_me`、`my_apps_count` 由 api 呼叫 runtime 內部介面 `GET /runtime/internal/users/{id}/inbox?limit=0&environment=`（逾時 3 秒；`environment` 依上面的規則由 api 決定）；api 沒設定 `RUNTIME_INTERNAL_SECRET`、runtime 連不上或回錯誤時**兩個欄位都不出現**，其他數字照常回傳。

## 我的待簽（`/api/v1/me/inbox`，#84）

`GET /me/inbox?limit=50&environment=`（登入即可；`limit` 1～200，超出 422；`environment` 是 `test`／`production`，其他值 422）：跨所有已部署應用、等我處理的簽核。**不帶 `environment` 時**：平台上有任何已發布的應用就看正式環境，否則看測試環境；回應的 `environment` 是實際查詢的環境。api **不連應用 schema**，一律經 runtime 內部介面 `GET /runtime/internal/users/{user_id}/inbox?environment=` 取得（帶 `RUNTIME_INTERNAL_SECRET`；內部介面不帶時預設 `test`）。失敗：未設定密鑰 503 `RUNTIME_NOT_CONFIGURED`；runtime 連不上、逾時或回錯誤 503 `RUNTIME_UNAVAILABLE`。

```json
{
  "environment": "production",
  "pending_total": 3,
  "my_apps_count": 2,
  "apps": [{"code": "it_request", "name": "IT 工作需求", "has_access": true,
            "roles": [{"code": "manager", "name": "主管"}], "pending_count": 2}],
  "items": [{"app": {"code": "it_request", "name": "IT 工作需求"}, "...": "InboxItem 其餘欄位（見 runtime 的 inbox）"}],
  "unavailable_apps": []
}
```

- `pending_total` 是全部待簽數，不受 `limit` 影響；`items` 舊到新（`pending_since`），最多 `limit` 筆。
- `apps` 只列「我有角色」或「有待簽」的應用；`has_access: false` 表示我在這個應用沒有角色、只是被指派簽核（仍可開明細與簽核，見 runtime）。`my_apps_count` 與 Dashboard 的規則相同：已發布且我在正式環境有角色的應用，加上已部署到測試環境、我是 Project 成員且在測試環境有角色的應用（不重複），**不隨 `environment` 切換而變**。
- `unavailable_apps`：暫時讀不到的應用代碼（例如 schema 還沒建好），不影響其他應用。
- 前端開單：正式環境 `/apps/{app.code}`、測試環境 `/apps/{app.code}/test` 的 `detail_page` 頁加 `record_id`（`detail_page` 為 `null` 時沒有明細頁可開）。

## 使用者、部門、角色（`/api/v1`）

權限碼：讀取 `users.read`／`departments.read`／`roles.read`；寫入 `users.manage`／`departments.manage`／`roles.manage`。成功回 `{success, data, meta}`；列表的 `meta` 有 `page`、`page_size`、`total`。

**部門範圍**（`app/services/scope.py`）：System Admin、IT Admin、Auditor 不受限；其他人只能看／改自己部門含下層（以 `departments.parent_id` 遞迴）。範圍外的使用者與部門回 403。Department Admin 另外不能：建立頂層部門、把部門或使用者移出自己的範圍、指派或管理權限比自己高的角色與使用者（避免提權）。

| Method | Path | 說明 |
|---|---|---|
| GET | `/users` | `page`、`page_size`（≤100）、`sort`（`-` 開頭為遞減；`employee_no`、`username`、`email`、`status`、`department`、`created_at`、`last_login_at`）、`q`（姓名、員工編號、email）、`department_id`（含下層）、`status`（`active`／`disabled`） |
| POST | `/users` | 建立；`password` 選填，未設定時不能用帳密登入；email 一律存小寫 |
| GET | `/users/{id}` | 明細（含部門、角色、`sso_bound`） |
| PATCH | `/users/{id}` | 只更新有帶的欄位：`username`、`email`、`department_id`、`status`、`password_login_enabled`、`role_codes`（整組取代）、`password`（管理者重設）。停用或重設密碼會撤銷該使用者所有 refresh token；不能停用自己或改自己的角色 |
| POST | `/users/import` | 本文直接是 CSV（`Content-Type: text/csv`，UTF-8，上限 1 MB／5000 筆）。欄位 `employee_no,username,email,department_code,roles`，`roles` 用分號分隔、留空為 `general_user`。整批成功或整批失敗：欄位缺漏、格式錯誤、找不到部門或角色回 422；員工編號、帳號名稱或 email 重複（含檔案內重複）回 409；`error.details` 為 `[{row, field, message}]`，`row` 是檔案行號（標題列為 1）。匯入的帳號沒有密碼且不能帳密登入，等 SSO 首次登入綁定（ADR-0013） |
| POST | `/users/{id}/unbind-sso` | 解除 SSO 綁定並寫入稽核；未綁定回 409 |
| GET | `/departments` | 依階層深度優先排序的扁平清單，每筆有 `depth`、`parent_id`、`user_count`、`child_count`、`manager`（`{id, employee_no, username}`，沒有設定為 `null`；沒有部門明細端點，主管資訊由列表提供） |
| POST | `/departments` | `code`、`name`、`parent_id`（null 為頂層，只有不受限的角色可建） |
| PATCH | `/departments/{id}` | `code`、`name`、`parent_id`、`manager_user_id`（帶 `null` 清除主管，沒帶不動）；上層不能是自己或下層（409）。主管必須是存在（否則 422，`details: [{field: "manager_user_id"}]`）且啟用中（否則 409「停用的使用者不能設為部門主管」）的使用者；範圍受限者（Department Admin）只能指定自己部門範圍內的使用者（403）。主管變更併入 `department.updated` 稽核（`changes.manager_user_id: {from, to}`） |
| GET | `/permissions` | 全部權限碼與說明 |
| GET | `/roles` | 角色、`builtin`、權限碼、`user_count` |
| POST | `/roles` | 自訂角色：`code`（小寫英數底線）、`name`、`permission_codes` |
| PATCH | `/roles/{id}` | 只能改 `name`；內建角色 409 |
| DELETE | `/roles/{id}` | 內建角色或仍有使用者指派回 409；成功回 200 `{message}` |
| POST | `/roles/{id}/permissions` | `{permission_codes: [...]}` 取代全部權限；只能授予自己擁有的權限碼；內建角色 409 |

稽核 action：`user.created`、`user.updated`、`user.disabled`、`user.enabled`、`user.roles_changed`、`user.credential_reset`、`user.sso_unbound`、`user.imported`、`department.created`、`department.updated`、`role.created`、`role.updated`、`role.permissions_changed`、`role.deleted`。

## 稽核（`/api/v1/audit-logs`）

唯讀。權限碼 `audit_logs.read`（System Admin、IT Admin、Auditor、Department Admin）；沒有此權限碼回 403，未登入回 401。

**範圍**：System Admin、IT Admin、Auditor 看全部，含系統事件（`user` 為 null，例如查無此帳號的 SSO 失敗）。Department Admin（及其他持有此權限碼的自訂角色）只看「操作者屬於自己部門含下層」的紀錄，看不到系統事件；指定範圍外的 `user_id` 篩選回空清單（不洩漏該使用者是否存在）。

| Method | Path | 說明 |
|---|---|---|
| GET | `/audit-logs` | 分頁列表。`page`、`page_size`（預設 50，上限 200）、`sort`（`-` 開頭為遞減，預設 `-created_at`；可用 `created_at`、`action`、`resource_type`）。篩選：`from`／`to`（ISO 8601，含邊界；沒帶時區視為 UTC；`from` 晚於 `to` 回 422）、`user_id`、`action`（**前綴**比對，例如 `auth.`；`%`、`_` 不當萬用字元）、`resource_type`（完全相符）、`request_id`（完全相符） |
| GET | `/audit-logs/actions` | 目前（在可見範圍內）出現過的 `action` 清單，已排序，給前端下拉 |

每筆：`id`、`created_at`、`user`（`{id, username, employee_no}`，系統事件為 null）、`action`、`resource_type`、`resource_id`、`ip`、`request_id`、`details`。列表 `meta` 為 `page`、`page_size`、`total`。

**敏感值**：寫入時 `app/services/audit.py` 會遞迴移除名稱含 `password`、`token`、`secret`、`authorization`、`cookie` 的欄位；查詢回應再遮蔽一次（值為 `[已移除]`），即使舊資料或直接寫入的資料帶了這類鍵也不會外洩。

目前會寫入的 action 前綴：`auth.`（登入成敗、rate limit、登出、refresh 重用、改密碼、`auth.sso.*`）、`user.`、`department.`、`role.`、`agent.`、`project.`（含 `project.member.add`／`remove`）；Phase 4～6 起還有 `application.`（應用、部署、回復、憑證；正式環境是 `application.production_*`）、`code_service.`、`contract.`、`release.`（發布申請與核准，P5-e2）、`security.`（掃描門檻與例外，P5-c）、`ops.`、`automation.`、`integration.`、`knowledge_document.`、`notification.`，各章會列出自己的 action。

## Project 與成員（`/api/v1/projects`）

權限碼：讀取 `projects.read`；建立 `projects.create`。能不能**寫入**（修改、封存、異動成員）不看權限碼，看 Project 的身分：專案 owner 成員，或本部門樹內具 `projects.manage` 的管理者（System Admin、IT Admin 不受部門限制；Department Admin 限本部門含下層）。看不到的專案一律 404（ADR-0010，`services/project_scope.py`）。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/projects` | 我看得到的專案。`status`（`active`／`published`／`archived`）、`include_archived`（沒指定 `status` 時是否含已封存，預設 false）、`page`、`page_size`（≤100，預設 20）；`meta` 有 `page`、`page_size`、`total` | 401、403 |
| POST | `/projects` | `{name, description?, department_id?}`；部門預設是建立者所屬部門，指定其他部門要有該部門的管理權限。建立者自動成為 `owner` 成員，寫稽核 `project.create`。同一個交易建立專案的 Application（`application.create`），commit 後才在 Gitea 建應用 repo；**Gitea 失敗不影響專案建立**（見〈Application 與應用 repo〉） | 403、422 |
| GET | `/projects/{id}` | 明細：`department`、`owner`、`member_count`、`my_role`（不是成員為 null）、`can_write` | 404 |
| PATCH | `/projects/{id}` | 只能改 `name`、`description`；已封存 409，寫稽核 `project.update` | 403、404、409、422 |
| DELETE | `/projects/{id}` | **封存**（`status=archived`），不是真的刪除；重複呼叫仍 200，寫稽核 `project.archive` | 403、404 |
| GET | `/projects/{id}/members` | 成員清單：`user_id`、`employee_no`、`username`、`email`、`role`（`owner`／`member`） | 404 |
| POST | `/projects/{id}/members` | `{user_id 或 employee_no, role?}`；已是成員 409、找不到或已停用的使用者 422、已封存 409，寫稽核 `project.member.add` | 403、404、409、422 |
| DELETE | `/projects/{id}/members/{user_id}` | 移出成員；專案建立者不能移出 409，不是成員 404，寫稽核 `project.member.remove` | 403、404、409 |

`projects.status` 目前使用 `active`、`published`、`archived`；封存預設不出現在列表。

## 對話、訊息、附件（`/api/v1`）

可見性沿用 Project（ADR-0010）：看不到所屬專案一律 404；寫入需要 `conversations.write`，並且是專案成員或管理者（System Admin、IT Admin、本部門樹的 Department Admin）。Auditor 只有 `conversations.read`，寫入 403。已封存的專案寫入 409。

| Method | Path | 說明 | 權限 |
|---|---|---|---|
| GET | `/projects/{id}/conversations` | 對話列表，最近有訊息的在前；`status`、`include_archived`（預設 false）、`page`、`page_size`（≤100） | read |
| POST | `/projects/{id}/conversations` | 建立對話 `{title}`，寫稽核 `conversation.create` | write |
| PATCH | `/conversations/{id}` | 改名 `{title}`、封存／取消封存 `{status: "archived" \| "open"}`，寫稽核 `conversation.update` | write |
| GET | `/conversations/{id}/messages` | 訊息由舊到新；`page`、`page_size`（≤200），`meta.total` 可算最後一頁 | read |
| POST | `/conversations/{id}/messages` | `{content, attachment_ids}`（至少一個）；role 固定 `user`；已封存對話 409；附件必須同專案且未掛到其他訊息，否則 422 | write |
| POST | `/projects/{id}/attachments` | multipart：`file`，可選 `conversation_id`；寫稽核 `attachment.upload` | write |
| GET | `/attachments/{id}` | 下載原檔，`Content-Disposition: attachment` 帶原檔名（`filename*=utf-8''…`） | read |
| GET | `/attachments/{id}/thumbnail` | 圖片的 JPEG 縮圖（最長邊 320px）；不是圖片 404 | read |

訊息欄位：`role`（user／agent／system）、`agent_code`（Agent 訊息才有）、`author`、`is_mine`、`content`、`attachments`（展開成附件物件）、`task_id`、`created_at`。附件欄位：`filename`、`mime`、`size_bytes`、`has_text`、`excerpt`（抽出文字前 300 字）、`has_thumbnail`。

附件規則：

- 白名單：PDF、docx、xlsx、PNG、JPEG、WebP、txt、md、csv。以副檔名決定類型，宣告的 MIME 要相符（空白或 `application/octet-stream` 也可），再檢查檔頭；不符 422。
- 單檔上限 `ATTACHMENT_MAX_BYTES`（預設 20 MB），超過 422。
- PDF（pypdf）、Word（python-docx）、Excel（openpyxl，每個工作表前 200 列）、純文字抽出文字存 `attachments.extracted_text`；加密或損壞的檔案 422。圖片只產縮圖，辨識由之後的 AI Gateway 處理。
- 存放在 `ATTACHMENT_ROOT`（compose volume `attachments`），路徑 `<aa>/<bb>/<uuid>`，不用原檔名。

## AI 用量與模型供應商（`/api/v1/ai`）

AI Agent 中心 › 模型管理頁使用。所有回應都不含 API key。

| Method | Path | 說明 | 權限 | 失敗 |
|---|---|---|---|---|
| GET | `/ai/usage` | 本月（UTC）用量：`month`、`calls`、`input_tokens`、`output_tokens`、`cost_twd`、`budget_twd`（`AI_MONTHLY_BUDGET_TWD`）、`budget_percent`、`unpriced_calls`（缺價格而無法計成本的成功呼叫數）。數字最多延遲 1 分鐘（Redis 快取，每次寫入 `llm_calls` 後會清快取） | `ai.usage.read` | 401、403 |
| GET | `/ai/usage/stages` | 本月（UTC）依 `llm_calls.metadata.stage` 彙總的成本分項（#55，模型管理頁「成本分項」）：`month`、`stages[]`（`stage`、`calls`、`input_tokens`、`output_tokens`、`cost_twd`，依成本由大到小；沒有 stage 的呼叫不列入）。直接查 `llm_calls`，不經 Redis 快取 | `ai.usage.read` | 401、403 |
| GET | `/ai/providers` | Provider 狀態：`name`（`anthropic`／`openai`／`local`）、`label`、`implemented`、`configured`（只表示伺服器端有沒有設定 key）、`default_model`、`circuit_open`、`circuit_retry_after_seconds` | `agents.read` | 401、403 |
| POST | `/ai/providers/{provider}/test` | 送固定訊息「請回覆 OK」經 Gateway（遮罩、預算、熔斷、寫 `llm_calls`，`agent_code` 記為 `system.test`）。回 `provider`、`model`、`reply`（≤200 字）、`input_tokens`、`output_tokens`、`latency_ms`、`cost_twd`、`call_id`；寫稽核 `ai.provider.test` | `agents.manage` | 401、403、404（沒有這個 Provider）、402、429、501（OpenAI、Local 未實作）、502、503、504（Gateway 錯誤碼見「錯誤碼」） |

## AI 任務與 SSE（`/api/v1`）

```
POST /ai/generate ──► 父任務（A01 generate）＋ 14 個階段子任務（需求分析、四個 Metadata DSL 階段、`app_release`、`automation`（自動化流程草稿）、架構設計由 worker 執行；五個程式碼階段待服務合約確認，最後是 `testing` 的 QA）
                      └─ worker 逐階段執行；進度經 SSE 推給前端
```

| Method | Path | 說明 | 權限 |
|---|---|---|---|
| POST | `/ai/generate` | `{project_id, conversation_id?, request, attachment_ids?}`：寫入使用者訊息（沒給對話就新建）、建立父任務＋全部階段子任務（`requirement`、`app_skeleton`、`data_model`、`ui`、`workflow`、`app_release`、`automation`、`architecture` 由 worker 執行，需求分析之後停在確認文件閘門，見「AI 任務規則」；`database`、`backend`、`frontend`、`build`、`deployment` 為程式碼階段，建立時 `queued`，由服務合約決定略過或執行），交給 Celery worker；回 202 `{task_id, conversation_id, message, estimated_steps, task}`。對話已有進行中任務 409；需求分析、四個 Metadata DSL 階段、自動化流程（`automation`，A08）或架構設計的 Agent 停用 409（`app_release` 是平台邏輯，不看 Agent 啟停；A08 的 `workflow` 與 `automation` 是同一個 Agent，停用就兩個階段都不能跑）；佇列無法使用 503（任務記為 failed）；本月成本達上限 429 `AI_MONTHLY_BUDGET_EXCEEDED` | `conversations.write`＋可寫入 |
| GET | `/ai/tasks/{id}` | 任務樹（children 為各階段）、status、error、累計 usage（Token／成本）、`last_event_id`。需求分析子任務的 `result`：產文件時有 `version`、`documents`、`counts`、`knowledge_hits`（檢索到的段落數）、`citations`；純問答（#64）時是 `{mode: "qa", answered, citations, remaining_stages: "skipped"}`（沒有文件；之後的四個 Metadata DSL 階段、發布、架構設計與程式碼階段子任務都是 `skipped`，也不停在確認文件閘門） | `conversations.read`＋看得到 |
| GET | `/ai/tasks/{id}/logs` | 每次執行：模型、Token、成本、`engine_version`、`log`（不含 prompt 原文）、`knowledge`（#64：這次執行檢索到的知識文件 `[{document_id, chunk_id, title, score}]`，同一份文件取最高分、分數高的在前，沒檢索或沒命中為 `[]`；由已清理的 `log` 中 `type=tool, tool=knowledge_search` 的紀錄整理而來，`log` 裡的那筆另有 `query_chars`、`limit`、`hit_count`、`hits[]`，不含查詢句與段落全文）。輸出前再清一次金鑰（`api_key`、`Authorization`、`sk-ant-…`、Bearer／JWT）、遮罩前原文欄位（`prompt`、`raw`、`messages`…）與個資（#31） | 同上，且須是發起人或有 `ai.tasks.manage`／`agents.read`；同專案其他成員 403、看不到專案 404 |
| GET | `/ai/tasks` | 任務管理列表（#31，只列父任務、全平台；#57 起含 A12 的異常診斷任務：`task_type` diagnose、`project_id`／`project_name` 為 null、`incident_id` 連回異常）：`id`、`project_id`／`project_name`、`incident_id`、`task_type`、`created_by`／`creator_username`／`creator_employee_no`、`agent_code`（A01）、`current_agent_code`／`current_stage`／`current_stage_name`（目前或最後的階段）、`status`、`error`、`cancel_requested`、`retry_count`／`max_retries`、`queue_position`、`created_at`／`started_at`／`completed_at`、`input_tokens`／`output_tokens`／`cost_twd`（所有階段 `agent_executions` 彙總）。篩選 `status`、`project_id`、`agent_code`（父任務或任一階段）、`from`／`to`（建立時間，含）；`page`（1 起）、`page_size`（1～200，預設 20）、`sort`（`created_at`、`started_at`、`completed_at`、`status`、`project`、`input_tokens`、`output_tokens`、`cost_twd`，前面加 `-` 由大到小，預設 `-created_at`）；`meta` 有 `page`、`page_size`、`total`。不支援的排序、未知狀態、`from` 晚於 `to` 422 | `ai.tasks.manage`（管理）或 `agents.read`（唯讀，例如 Auditor），否則 403 |
| GET | `/ai/tasks/{id}/overview` | 任務明細頁表頭（#31）：同列表的一列；`{id}` 可為父任務或子任務。任務樹與日誌用 `GET /ai/tasks/{id}`、`/logs` | 同 `GET /ai/tasks` |
| POST | `/ai/events/ticket` | `{project_id}` → `{ticket, expires_in: 60}`：一次性（Redis GETDEL）、綁使用者與專案 | `conversations.read`＋看得到 |
| GET | `/projects/{id}/events?ticket=` | 整個專案的任務事件（`text/event-stream`）。帶 `Last-Event-ID` header 或 `last_event_id` query 時先補發資料庫內較新的事件；沒帶只送新事件 | ticket |
| GET | `/ai/tasks/{id}/events?ticket=` | 單一任務（含子任務）事件；沒帶 Last-Event-ID 時從頭補發，任務結束（succeeded／failed…）後關閉串流 | ticket |
| POST | `/ai/tasks/{id}/cancel` | 取消（#29）。queued／waiting_user 直接轉 cancelled；running 設 `cancel_requested`，worker 在下一個步驟邊界（階段開始前、每次模型呼叫前）停止後轉 cancelled。對話寫系統訊息「任務已取消」、狀態回 open。已結束 409。回 202 任務樹 | `conversations.read`＋看得到＋（發起人或 `ai.tasks.manage`），否則 403 |
| POST | `/ai/tasks/{id}/retry` | 重新執行 failed 的任務（#29）：同一任務 `retry_count+1`、失敗的子任務回 queued、worker 建新的 `agent_executions`（attempt+1，各次執行有完整 Token 預算）。非 failed 409 `CONFLICT`；`retry_count >= max_retries` 409 `AI_RETRY_LIMIT_REACHED` | 同上 |
| POST | `/ai/tasks/{id}/continue` | 確認文件後開始生成應用（#86）。無 body；`{id}` 可為父任務或子任務。父任務要是 `waiting_user` 且 `result.waiting_reason=confirm_documents`（需求分析完成後的確認文件閘門），而且這一版 `result.documents` 的六份文件都已 `confirmed`。成功：父任務 `waiting_user → queued`、`input.generation_continue`＝`{at, by, documents_version}`、`result` 拿掉 `waiting_reason`／`waiting_stage`／`questions` 並加 `generation_status=continued`、推 `task.status`、對話寫系統訊息「開始生成應用（依需求文件 vN）…」、寫稽核 `ai.task.continue`（`task_id`、`project_id`、`documents_version`），commit 後交給 worker 依序執行四個 DSL 階段與 `app_release`；佇列無法使用時父任務改 failed（`queue_unavailable`）並回 503。回 202 任務樹。錯誤依序檢查：404（不是 generate 任務或看不到）→ 403 `FORBIDDEN`「只有專案 Owner 或任務發起人可以開始生成應用」（沒有 IT Admin 例外）→ 409（專案已封存）→ 409「任務目前不在等待確認文件」→ 409「請先確認需求文件 vN 的 6 份文件（已確認 k/6）」→ 409「{階段名稱} Agent 目前停用，請聯絡資訊中心」（A03、A05、A04、A08）→ 429 `AI_MONTHLY_BUDGET_EXCEEDED`（與 generate 相同） | `conversations.write`＋專案 Owner 成員或任務發起人 |
| POST | `/ai/tasks/{id}/handover` | 人工接管（#29）：queued／running／waiting_user → handed_over、設 `cancel_requested`（worker 停止）、對話寫系統訊息「已由資訊中心接管」。已結束 409 | `ai.tasks.manage`＋看得到 |

A12 的異常診斷任務（#57，沒有專案）：`GET /ai/tasks/{id}`、`/logs` 只有 `ai.tasks.manage`／`agents.read`／`ops.incidents.read` 看得到（其他人 404）；`cancel` 只有 `ai.tasks.manage`，一律只設 `cancel_requested`（worker 停下後異常寫「診斷未完成」轉 waiting_human）；`retry`、`handover` 回 409（要重新診斷請用 `POST /ops/incidents/{id}/diagnose`）。診斷任務不寫 `task_events`，進度在異常時間軸。

## SSE 事件表

`POST /ai/events/ticket`（`Authorization: Bearer`）換一次性 ticket，再用 `EventSource` 連 `GET /projects/{id}/events?ticket=…` 或 `GET /ai/tasks/{id}/events?ticket=…`（EventSource 不能帶 Authorization header，長效 token 不放在網址）。ticket：Redis 儲存、綁使用者與專案、`SSE_TICKET_TTL_SECONDS`（預設 60 秒）過期、`GETDEL` 只能用一次。

ticket 無效／已用過／過期 401；ticket 不是這個專案或使用者已看不到該專案 404。事件 `id` 是 `task_events.id`；沒有事件時每 15 秒送 `event: heartbeat`（不帶 id）。事件型別與 payload 見下表。

一次到底的事件順序（#86 之後）：`message.created`（使用者）→ `task.status` queued → running → `stage.started` → `usage.updated`（generate）→ `document.created` ×5 → `message.created`（Agent 摘要）→ `usage.updated`（summary，更新專案摘要）→ `stage.completed`（需求分析）→ **確認文件閘門**：系統訊息 `message.created` → 父任務 `task.status` waiting_user（`waiting_reason=confirm_documents`）。Owner 或發起人確認六份文件並 `POST /ai/tasks/{id}/continue` 後：`task.status` queued（父）＋系統訊息 → running → 四個 DSL 階段各一組 `stage.started` → `usage.updated` → `stage.completed` → `artifact.created`（依序 `app_skeleton`、`data_model`、`pages`、`approvals`）→ `app_release`：`stage.started` → `message.created`（Agent：已部署 vN，開啟測試環境 `/apps/{code}`）→ `stage.completed` → `artifact.created`（`app_version`）；接著自動化流程（P6-g2 #72）：`stage.started` → `usage.updated` → `message.created`（Agent：產生了哪些流程草稿、需人工提供的項目、確認啟用的提示）→ `stage.completed` → `artifact.created`（`automation_flows`）；需求沒有自動化需要時只有 `stage.started` 與 `task.status`（子任務 `running → skipped`；沒有 `stage.completed`、`artifact.created`，也可能沒有 `usage.updated`）；接著架構設計：`stage.started` → `usage.updated` → `document.created`（`service_contract`）→ `message.created`（Agent 的合約摘要）。合約沒有任何服務：`stage.completed` → 每個程式碼階段各一個 `task.status`（skipped）→ 父任務 `task.status` succeeded。合約有服務：架構設計子任務 `task.status` waiting_user（帶 `waiting_reason=confirm_contract`）→ 父任務 waiting_user，等 Project Owner 確認或在對話給修改意見（見「服務合約確認」）。確認後進入程式碼階段（#53）：父任務 queued → running → 資料庫設計、後端、前端、建置與檢查各一組 `stage.started` … `stage.completed`；後端／前端階段每個服務一個 `pr.opened`，每次建置一組 `build.*`（失敗時 `build.failed` 之後是修正的 `usage.updated` 與下一組 `build.*`）→ 測試環境部署階段（P4-f #54，平台邏輯）：`stage.started` → 每個 PR 一個 `pr.merged` → 每個服務一組正式 image 的 `build.*`（`trigger=merge`，檢查只有 `build`、`push`）→ `deploy.completed` → `stage.completed` → 測試階段（P5-b1 #75，平台邏輯，A09）：`stage.started` → `qa.started` → `qa.case.completed` ×N → `qa.completed` → `message.created`（Agent：QA 通過與 QA 執行連結）→ `stage.completed` → 父任務 `task.status` succeeded（`result.code_status=deployed`）；QA 沒有通過時 `stage.failed`（`error.code=qa_failed`、`detail_code=QA_FAILED`）→ 父任務 `task.status` failed。合約沒有服務時，測試階段接在程式碼階段的 skipped 之後、父任務 succeeded 之前。服務健康檢查失敗時是 `deploy.rolled_back` → `stage.failed`；缺應用憑證時部署子任務 `task.status` waiting_user（`waiting_reason=secrets`、`missing_secrets`）→ 父任務 waiting_user，IT Admin 補齊後接續。worker 設 `CODE_AUTO_MERGE_ENABLED=false` 時不跑部署階段，改成父任務 `task.status` queued（`result.code_status=awaiting_merge`）＋系統訊息（建置通過、待合併）。失敗時改為 `stage.failed` → `task.status` failed，`error.message` 是給使用者看的原因。

SSE 事件的 wire 格式：`id: <task_events.id>`、`event: <event_type>`、`data: <JSON>`；`data` 是 `{id, task_id, project_id, event_type, payload, created_at}`。連線一開始先送 `retry: 3000`（毫秒）。型別定義：`packages/shared-types/src/tasks.ts`（`TaskEvent`）。

| `event` | 觸發 | payload |
|---|---|---|
| `task.status` | 任務（父或子）狀態改變 | `task_id`、`parent_task_id`（父任務為 null）、`conversation_id`、`stage`、`status`、`error`、`queue_position`、`waiting_reason`（任務 `waiting_user` 時取 `result.waiting_reason`，否則 null；#86）；子任務進入 `waiting_user` 時另帶 `questions`（釐清問題清單）；架構設計子任務等服務合約確認時改帶 `waiting_reason`（`confirm_contract`）、`contract_id`、`contract_version`；需求分析完成後父任務停在確認文件閘門：`waiting_user`、`waiting_reason=confirm_documents`，`result` 另有 `waiting_stage`（`requirement`）、`documents_version`、`documents`（六份 `{id, document_type, version}`）；父任務的 `result` 另有 `waiting_stage`、`waiting_reason`、`contract_id`、`contract_version`、`services`（合約裡的服務）、`questions`（固定 `[]`）。程式碼階段被略過時，每個被略過的子任務各推一個 `task.status`（`status=skipped`） |
| `stage.started` | 階段開始 | 子任務的 `task_id`、`stage`、`agent_code`、`name`、`order_index`、`status`、`error`，另帶 `steps`（進度清單 `{key, label}`）、`execution_id`、`engine_version` |
| `stage.completed` | 階段完成 | 同上，帶 `result` |
| `artifact.created` | Metadata 階段（`app_skeleton`／`data_model`／`ui`／`workflow`／`app_release`）與自動化流程階段（`automation`，P6-g2 #72）完成後的產出卡（#86；在 `stage.completed` 之後、同一個 commit 推） | `task_id`（子任務）、`parent_task_id`、`conversation_id`、`stage`、`agent_code`、`artifact`：`{kind（app_skeleton／data_model／pages／approvals／app_version／automation_flows）, title, summary（≤500 字）, counts, items[{label, detail}], link（/apps/{code} 或 null）}`；同一份也在子任務 `result.artifact`，重新載入任務樹就看得到 |
| `stage.failed` | 階段失敗 | 同上，`error` 為 `{code, message, stage, suggestion, detail_code}` |
| `message.created` | 對話新增訊息（使用者、Agent、系統） | `message`（同訊息 API 格式） |
| `document.created` | 產生一份規格文件 | `task_id`、`parent_task_id`、`specification`（同文件列表格式；需求的五份 Markdown 與 `service_contract` 會推，`REQUIREMENTS.json` 不推） |
| `usage.updated` | 每次模型呼叫後 | `task_id`、`parent_task_id`、`stage`、`step`、`model`、本次 `input_tokens`／`output_tokens`／`cost_twd`、整個任務累計 `total_*`、`budget_tokens`、`used_tokens` |
| `build.started` | 程式碼服務建置開始（sandbox-worker 取得名額，P4-c #51） | `build`（`build_id`、`service_id`、`service_name`、`application_id`、`status`、`trigger`、`attempt`、`git_branch`、`git_commit`、`pr_number`、`image_digest`、`duration_ms`、`error_code`、`error_message`、`failed_checks`） |
| `build.check` | 每一項檢查有結果（含 `build` 這一步） | `build`、`check`（`name`、`label`、`status`、`summary`、`details`、`duration_ms`） |
| `build.completed` | 全部檢查通過 | `build`（`status=passed`、`image_digest`、`duration_ms`） |
| `build.failed` | 任一項失敗、image 建不起來、Sandbox 不可用或佇列無法使用 | `build`（`status=failed`、`error_code`、`error_message`、`failed_checks`） |
| `pr.opened` | 程式碼階段的 Agent 在應用 repo 開了 PR（#53；每個服務一次，重新執行沿用同一個 PR 不再推） | `task_id`（後端／前端子任務）、`parent_task_id`、`stage`、`service`、`pr_number`、`pr_url`、`branch` |
| `pr.merged` | 測試環境部署階段用平台的 Gitea 管理 token 把 PR 合併到 main（P4-f #54，合併閘門通過後） | `task_id`（部署子任務）、`parent_task_id`、`stage`、`service`、`pr_number`、`pr_url`、`merge_commit` |
| `deploy.completed` | 部署成功（P4-f #54；手動部署、回復與 AI 任務的部署都推；自動退回那一筆不推；P5-e1 起正式部署也推） | `deployment_id`、`application_id`、`environment`（`test`／`production`）、`app_version_id`、`version`、`rollback_from`、`services`（這次啟動或沿用的服務名稱）；`task_id` 是部署子任務，手動部署為 `null` |
| `deploy.rolled_back` | 新版本的服務起不來或健康檢查失敗，平台已自動退回上一版（P4-f #54；正式環境 P5-e1 起也推） | `application_id`、`environment`、`failed_deployment_id`、`deployment_id`（回復那一筆）、`from_version`、`to_version`、`to_app_version_id`、`result`（回復本身 succeeded／failed）、`reason`、`error_code` |
| `release.requested`／`release.approved`／`release.rejected`／`release.deploying`／`release.deployed`／`release.failed` | 發布申請的狀態轉換（P5-e2 #77；與稽核、站內通知、平台事件同一個交易之後推）。`approved` 每一段核准都推（申請者是 Project owner 時 owner 階段自動通過也推，`auto=true`）；`deploying` 在 worker 開始部署時；`deployed`／`failed` 在部署結束或部署前確認失敗時 | `release_request_id`、`application_id`、`app_version_id`、`version`、`change_class`、`status`，另有 `stage`（`approved`／`rejected`）、`auto`（`approved`）、`error_code`（`failed`）；`task_id` 為 `null` |
| `rollback.started`／`rollback.completed` | 正式環境的回復（P5-e2 #77；手動回復、部署當下的自動回復與觀察期回復都推）：開始、結束 | `deployment_id`、`application_id`、`triggered_by`（`user`／`auto_rollback`／`maintenance`）、`from_version`、`to_version`；`completed` 另有 `result`（`succeeded`／`failed`） |
| `qa.started`／`qa.case.completed`／`qa.completed` | QA 執行（P5-b1 #75）：開始、每 10 個案例批次一次、結束。任務樹的 `testing` 階段 `task_id` 是那個子任務；手動執行 `task_id` 是 `null`（和手動部署、手動建置同一個專案頻道） | `started`：`qa_run_id`、`application_id`、`app_version_id`、`version`、`status`（`running`）、`task_id`；`case.completed`：`qa_run_id`、`completed`（目前完成幾個）、`total`、`results[]`（`test_case_id`、`title`、`type`、`status`）；`completed`：`qa_run_id`、`application_id`、`app_version_id`、`version`、`status`（`passed`／`failed`／`error`／`cancelled`）、`summary`（同 QaRunData）、`error_code` |
| `heartbeat` | 沒有事件時每 `SSE_HEARTBEAT_SECONDS`（預設 15）秒 | `{event_type, at}`；不帶 `id`，不影響 Last-Event-ID，不寫入 `task_events` |

`task_events.event_type` 是 `heartbeat` 以外的全部；`heartbeat` 只在串流中產生。`build.*` 走同一條 Project 事件流；手動建置不屬於任何 AI 任務，事件的 `task_id` 是 `null`（Agent 觸發的建置帶後端／前端子任務的 id，`trigger=agent`，#53）。一次建置的順序：`build.started` → `build.check` ×N（`build`、`secret_scan`、`dockerfile_user`，再依種類 `ruff`／`mypy`／`pytest` 或 `eslint`／`tsc`／`vitest`）→ `build.completed` 或 `build.failed`。

### 維運中心（異常紀錄，#48）

`POST /ops/events/ticket` 換 ticket，再連 `GET /ops/incidents/events?ticket=…`。wire 格式相同（`id: <incident_events.id>`、`event:`、`data:`、`retry: 3000`、每 `SSE_HEARTBEAT_SECONDS` 一次 `heartbeat`）；`data` 是時間軸事件（同 `GET /ops/incidents/{id}/events` 的一筆）再加 `incident`（當下的摘要：`id`、`rule_code`、`title`、`severity`、`status`、`service`、`application_id`、`occurrence_count`、`last_seen`、`assigned_to`、`source_recovered_at`）。Redis 推播之外，串流每 5 秒從資料庫補抓一次，推播失敗也不會漏。型別：`packages/shared-types/src/incidents.ts`（`IncidentStreamEvent`）。

| `event` | `payload.kind` |
|---|---|
| `incident.created` | `created`（新的一筆異常） |
| `incident.updated` | `merged`（同指紋再次觸發）、`recovered`（來源已恢復）、`status_change`、`assigned` |
| `incident.action` | `note`、`notified`、`silenced`；P7-d 起另有診斷、修復動作、驗證 |

一筆告警從建立到關閉：`incident.created` → `incident.action`（notified 或 silenced，依嚴重度的通知路由；路由沒有任何管道的嚴重度沒有這一筆）→ `incident.updated`（status_change open→acknowledged）→ `incident.updated`（assigned）→ … → `incident.updated`（status_change → resolved）。

### AI 任務規則

確認文件閘門與 Metadata 階段（#86）：

- **閘門**：任務樹的階段順序是 `requirement` → `app_skeleton` → `data_model` → `ui` → `workflow` → `app_release` → `automation` → `architecture` → 程式碼階段。需求分析成功後，worker 不繼續往下跑，父任務 `running → waiting_user`（`result.waiting_reason=confirm_documents`），對話出現系統訊息「需求文件 vN 已產出。請在右欄確認這一版文件，再按「開始生成應用」…」。沒有 Metadata 階段的舊任務樹（#86 之前建立）不受影響。
- **閘門期間回覆＝修改需求**：在對話送訊息時，需求分析子任務 `succeeded → queued`（Token 預算重算、`result` 清空），父任務維持 `waiting_user`，worker 接手後同一個任務重跑需求分析、產新版文件，再停回閘門（`documents_version` 加一）。Owner 要確認的是最新那一版。
- **continue**：見 `POST /ai/tasks/{id}/continue`。之後的重新執行不會再停在閘門。
- **Metadata 階段**：四個 DSL 階段（A03 應用架構、A05 資料模型、A04 UI 生成、A08 流程）依序交 DSL 片段，驗證不合格會回饋重交（上限＝`agents.max_retries`＋1）；`app_release`（A11，平台邏輯）組裝、驗證、建立應用版本、呼叫 runtime dry-run、在同一個 worker 程序內部署到測試環境。dry-run 回 `rejected`（有破壞性的資料結構變更）→ 版本標 `rejected`、任務 failed（`deploy_rejected`）、測試環境維持原版本。完成後對話出現「應用「X」vN 已部署到測試環境…開啟測試環境：/apps/{code}」。報表（`reports`）由 A04 一併產生（P6-g2 #72）：A03 的 skeleton 頁面型別多 `report`，A04 的 `submit_pages` 交 `pages`、`dashboards`、`reports`，`app_release` 組裝時用 UI 片段的 `reports`（舊任務的片段沒有 `reports` 鍵時沿用上一版）；UI 產出卡（`kind=pages`）的 `counts` 多 `report`（報表頁數）與 `reports`（報表定義數）。
- **自動化流程階段（`automation`，A08，P6-g2 #72、ADR-0022）**：`app_release` 之後，A08 依部署後的 DSL、已確認需求與知識庫檢索，產生 n8n 自動化流程**草稿**（寫入 `automation_flows`，見「自動化流程」的〈AI 產生的流程〉），不啟用、不同步 n8n。子任務 `result`：
  - `summary`（模型的摘要，≤2000 字）、`mode`（`new`／`revision`）、`attempts`（提交次數）。
  - `flows[]`：`id`、`key`、`name`、`trigger_event_type`、`trigger_label`、`cron`、`summary`、`manual_inputs[{item, reason}]`、`connections[{key, type, purpose}]`、`version`、`change`（`created`／`updated`／`unchanged`）、`status`（寫入當下）、`trigger_kept`（流程啟用中，觸發條件的變更沒有套用）。右欄「自動化流程草稿」以這份清單為索引，狀態以 `GET /automation-flows/{id}` 的即時資料為準。
  - `manual_inputs[]`：全部流程的需人工提供項目（`flow`、`item`、`reason`），含每條外部連線一項。
  - `knowledge[]`：檢索命中的文件（`document_id`、`title`）。
  - `artifact`：產出卡 `kind=automation_flows`，`counts` 為 `flows`、`nodes`、`manual_inputs`，`items` 每條流程一項（`label` 是流程名稱，`detail` 是變更、觸發、節點數與需人工提供的項目），`link` 為 null。
  - **跳過**：需求沒有自動化關鍵字（而且專案沒有 Agent 先前產生的流程）時不呼叫模型；模型判斷不需要（`flows` 給空陣列）也略過。`result` 為 `{summary, stage_status: "skipped", skip_reason: "no_signal"｜"no_flows"}`，子任務 `running → skipped`（推 `task.status`），父任務照常往下跑；這些欄位與 `flows`、`manual_inputs`、`knowledge`、`artifact` 一樣留在子任務，不合併進父任務 `result`。
  - **失敗**：模型多次修正仍交不出合格的流程定義，或平台寫入前的驗證不通過 → 階段 failed、父任務 failed，`error.code=automation_invalid`、`detail_code=AI_AUTOMATION_INVALID`；應用已部署在測試環境可以使用，「重新執行」只重跑這個階段之後的部分。舊任務樹（P6-g2 之前建立）沒有 `automation` 子任務，照樣顯示。
- **與服務合約確認的關係**：兩道閘門先後獨立。合約沒有服務時後端、前端等程式碼階段 `skipped`（Metadata 應用不需要），父任務 succeeded；合約有服務才會停在 `confirm_contract`。

釐清問答與修改指令（#28）：

- **釐清**：Requirement Agent 可呼叫 `ask_clarification`（1～5 題）。Agent 寫一則編號列出問題的訊息（`message.created`），子任務 running → waiting_user（`task.status` 帶 `questions`），父任務與對話狀態也轉 waiting_user。使用者在同一段對話 `POST /conversations/{id}/messages`（可帶 `reply_to_task_id`，值是**父任務**（`POST /ai/generate` 回的 `task_id`）而不是階段子任務；不帶時，對話有等待回覆的任務就視為回覆它；指定的任務不在等待回覆 409）：訊息 `task_id` 指向該任務，子任務改回 queued（`task.status`）、對話改回 open，交給 worker 從 checkpoint 接續：父任務 waiting_user → running → succeeded。已完成的步驟（附件辨識等）不重跑，checkpoint 存在子任務的 `result.checkpoint`。接續也要取執行名額，沒有名額時父任務改回 queued 排隊。同一個任務最多問兩輪，之後強制產出文件（缺的列進 `open_issues`）。
- **修改指令**：同一段對話已有文件時，Agent 的輸入含上一版五份文件與結構化 JSON，由 Agent 在 `submit_requirements` 標 `mode`（new／revision；沒有上一版一律 new）；revision 必須附 `change_summary`（段落層級的差異說明），寫成 version+1（`supersedes_id` 指向上一版），Agent 訊息附上差異說明，舊版保留可查。任務 `result` 帶 `mode`、`change_summary`。
- **專案上下文**：進模型前的組裝＝系統提示＋專案摘要＋各類型已確認（否則最新）文件＋本對話最近 N 則使用者訊息（`AI_CONTEXT_MAX_MESSAGES`，預設 30）。超過 `AI_CONTEXT_MAX_TOKENS`（預設 60000，token 以 UTF-8 位元組 / 3 估計）先截最舊的訊息，有截掉（或仍超過）就先呼叫模型重摘要（步驟 `summarize`）再組裝。任務成功後再以一次模型呼叫（步驟 `summary`，上限 `AI_CONTEXT_SUMMARY_MAX_TOKENS`，預設 800）更新摘要，失敗只記警告。AI 執行中送出的補充訊息會在下一次執行時納入輸入。

服務合約確認（#52，沒有新端點）：

- **產出**：需求分析成功後 Architect Agent（A03）產出 `service_contract` 文件，判斷哪些需求由 Application DSL 涵蓋、哪些拆成程式碼服務（格式見 [CODE_SERVICES.md](CODE_SERVICES.md)「服務合約」）。合約沒有任何服務時，5 個程式碼階段（`database`、`backend`、`frontend`、`build`、`deployment`）由 `queued` 改成 `skipped`，父任務照常 succeeded；有服務時架構設計子任務與父任務進入 `waiting_user`，對話狀態也轉 waiting_user。找不到需求文件時階段 failed，`detail_code` 為 `AI_NO_REQUIREMENTS`。
- **確認**：`POST /specifications/{id}/confirm`（`{id}` 是 `service_contract`）。權限與一般文件不同：專案 owner 成員，或具 `contracts.confirm` 且可寫入該專案的管理者（System Admin、IT Admin）；其他人 403，包含一般成員，以及平台角色是 Project Owner 但不是這個專案 owner 的人。任務正在等的是別版合約 → 409「任務正在等待確認服務合約 vN，請確認最新版」；合約正在依修改意見重產（架構設計子任務 queued／running）→ 409；worker 剛把子任務轉 waiting_user、還沒彙總父任務的瞬間 → 409「任務狀態正在更新，請稍候再確認」。確認後：架構設計子任務 waiting_user → succeeded（`stage.completed`）、父任務 waiting_user → queued（`result.contract_status=confirmed`、`code_stages=queued`）、對話狀態改回 open 並寫一則系統訊息、寫稽核 `contract.confirm`（取代 `specification.confirm`；`details`：`project_id`、`conversation_id`、`version`、`services`（服務數）、`task_id`、`superseded`）。commit 後**父任務交給 worker** 執行程式碼階段（#53，見下方「程式碼階段」）；佇列無法使用時父任務改 failed（`queue_unavailable`），可以「重新執行」。任務已結束（例如已取消）時只確認文件本身。
- **建置通過、待合併的父任務不算進行中**（#53；#52 時是「合約已確認」就不算）：`POST /ai/generate` 的「這段對話已有進行中的任務」409 不算它；同一段對話送出新需求時，它會被取消（系統訊息「任務已取消」，合約文件與 PR 保留），新任務照常執行。Dashboard 的 `ai_tasks_running` 也不算它。合約確認後、程式碼階段執行中的父任務算進行中。
- **修改意見**：Owner 在同一段對話 `POST /conversations/{id}/messages`（可帶 `reply_to_task_id`，值是父任務）：架構設計子任務重新排隊，Agent 以 checkpoint 之後的使用者訊息當修改意見產出新版（v1 保留，新版的 `supersedes_id` 指向上一版），再次進入等待確認。
- **任務狀態 `skipped`**：出現在兩種子任務：程式碼階段（服務合約沒有任何服務而略過，`queued → skipped`），以及 `automation` 階段（P6-g2 #72：需求沒有自動化需要，階段自己判斷略過，`running → skipped`，狀態機的 `TRANSITIONS["running"]` 因此多了 `skipped`）；不參與父任務彙總（同 `not_implemented`），也不能再轉成其他狀態。

程式碼階段（#53；流程、工具與修正迴圈見 [CODE_SERVICES.md](CODE_SERVICES.md)「程式碼階段」）：

- **順序**：資料庫設計（A05）→ 後端（A06）→ 前端（A07）→ 建置與檢查（平台邏輯，不呼叫模型）→ 測試環境部署（A11，平台邏輯，P4-f #54）。合約裡沒有該 Agent 要處理的服務時階段直接 succeeded（就算 Agent 停用）；有工作而 Agent 停用 → 階段 failed（`detail_code=AI_AGENT_DISABLED`）。
- **建置通過、待合併**：建置與檢查階段確認每個服務的 PR 都有通過的建置後，階段 `result` 帶 `code_status=awaiting_merge`、`pull_requests`（`service`、`kind`、`pr_number`、`pr_url`、`branch`、`build_id`、`attempt`、`commit`），**worker 緊接著執行測試環境部署階段**（父任務維持 running）。只有 worker 設 `CODE_AUTO_MERGE_ENABLED=false`（緊急停用自動合併）時才停在這裡：父任務 running → **queued**、`result.held_stage=deployment`、`result.code_status=awaiting_merge`，對話寫系統訊息「建置通過、待合併」，這種父任務不算進行中。
- **測試環境部署**（P4-f #54）：合併閘門（每個服務最新建置 passed 且 commit 是分支 head）→ 依服務名稱用管理 token 合併 PR（`pr.merged`）→ main commit 建正式 image 推到內部 registry → 新的 `app_versions`（DSL 沿用測試版本、`services` 鎖 image digest、`git_commit_hash`、`source_task_id`）→ 部署到測試環境。成功：階段 `result.code_status=deployed`、`app_version_id`、`version`、`deployment_id`、`merge_commit`、`images`，父任務 succeeded。健康檢查失敗：自動退回上一版，階段 failed（`detail_code=DEPLOY_ROLLED_BACK`，訊息含版本、原因與退回到哪一版）。缺應用憑證：階段 `waiting_user`（`result.waiting_reason=secrets`、`missing_secrets`、`deployment_id`），IT Admin `PUT /applications/{id}/secrets` 補齊後重新排入。進度存在父任務 `input.release`，重新執行不會重複合併或重建版本。
- **失敗**：自動修正 N 輪（A06／A07 的 `max_retries`，預設 3）仍未通過 → 階段 failed（`agent_error`、`detail_code=CODE_CHECKS_FAILED`），對話有 Agent 訊息「需要人處理」與最後錯誤，PR 保留不合併。平台問題（Sandbox 不可用、佇列、repo 未就緒）`detail_code=CODE_BUILD_PLATFORM_ERROR`，不交給 Agent 修。一次生成（確認、重新執行、PR 意見各算一次）的程式碼階段合計 Token 超過 `CODE_GENERATION_TOKEN_BUDGET` → `budget_exceeded`；建置合計等待超過 `CODE_BUILD_TOTAL_TIMEOUT_SECONDS` → `timeout`（`detail_code=CODE_BUILD_TIMEOUT`）。取消後不再觸發建置、不再呼叫模型（已在 sandbox-worker 執行中的那一次建置會跑完）。
- **重新執行**：`POST /ai/tasks/{id}/retry` 讓失敗的程式碼階段從上次的狀態接續：已經通過且沒有新 commit 的服務略過；上次修正輪數用完而失敗的服務直接從上次的檢查結果開始新一輪修正（沿用同一個 feature branch 與 PR）。

任務控制：`/ai/tasks/{id}/cancel|retry|handover` 的 `{id}` 可為父任務或子任務，一律作用在整棵任務樹，三者都寫稽核（`ai.task.cancel`／`ai.task.retry`／`ai.task.handover`）。

- **失敗原因**：`error` ＝ `{code, message, stage, suggestion, detail_code}`。`code` 是原因代碼：`budget_exceeded`（Token 預算用完）、`timeout`（模型逾時）、`provider_unavailable`（供應商暫時不可用）、`provider_error`（模型拒絕請求）、`attachment_parse_failed`（文件解析失敗）、`monthly_budget_exceeded`（本月成本上限）、`agent_error`（Agent 無法完成）、`queue_unavailable`（佇列無法使用）、`dsl_invalid`（AI 多次修正後應用定義仍沒有通過驗證，#86）、`deploy_rejected`（有破壞性的資料結構變更，測試環境只允許加法，#86）、`deploy_failed`（部署到測試環境失敗或 runtime 暫時不可用，#86）、`qa_failed`（QA 測試沒有通過：應用已在測試環境可以試用，但不能申請發布，P5-b1 #75）、`qa_error`（QA 環境無法使用，平台問題，P5-b1 #75）、`automation_invalid`（AI 多次修正後自動化流程仍沒有通過驗證：應用已在測試環境可以使用，只有流程沒有產生，P6-g2 #72）；`suggestion` 是下一步建議，`detail_code` 是原始錯誤代碼（`AI_PROVIDER_UNAVAILABLE`、`AI_TASK_TIMEOUT`…）。對照表：`apps/api/app/services/task_failures.py`，前端同一份在 `packages/shared-types/src/tasks.ts` 的 `TASK_FAILURE_REASONS`。
- **同時執行上限**：`AI_MAX_CONCURRENT_TASKS`（預設 10，全平台）。超過時任務維持 queued，`result.queue_position` 與 `task.status` 的 `queue_position` 為第幾位（依建立時間）；前面的任務結束後自動開始。
- **預算與逾時**：建立任務時從 Agent 設定帶入 `budget_tokens`、`timeout_seconds`、`max_retries`；每次模型呼叫前傳 `task_budget_remaining_tokens` 給 Gateway，用量超過預算 → failed `budget_exceeded`；階段超過 `timeout_seconds` → failed `timeout`。
- **SSE 重連**：前端 EventSource 出錯時關閉，指數退避（1 秒起、每次加倍、最多 30 秒）換新 ticket 並帶 `last_event_id` 重連；任務串流補發時以父任務目前狀態判斷是否結束（重新執行過的任務會補發到最新）。

## 規格文件與專案上下文（`/api/v1`）

| Method | Path | 說明 | 權限 |
|---|---|---|---|
| GET | `/projects/{id}/specifications` | 文件列表（不含內容）；`conversation_id`、`type`（或 `document_type`）、`status`（`draft`／`confirmed`／`superseded`）、`version`、`latest`（每段對話每種文件只回最新版本；沒給時，有 `status` 或 `version` 篩選就列全部版本，否則 true） | `conversations.read`＋看得到 |
| GET | `/specifications/{id}` | 文件內容：Markdown `content` 或結構化 `structured`；另有 `supersedes_id`（同對話同類型的上一版）、`confirmed_at`、`confirmed_by` | 同上 |
| POST | `/specifications/{id}/confirm` | 標為已確認。同專案同 `document_type` 只能有一份 `confirmed`：原本已確認的那份改成 `superseded`（partial unique index 保證）。重複確認回原資料；專案已封存 409。寫稽核 `specification.confirm`；同一個交易寫 outbox 事件 `specification.confirmed`（#69，重複確認不再寫）。`document_type=service_contract` 走服務合約確認的分支（權限、409 情境與後續轉換見「AI 任務規則」的服務合約確認；改寫稽核 `contract.confirm`，不寫 `specification.confirm`） | 專案 owner 或具 `projects.manage` 的管理者；成員、Auditor 403；看不到 404。服務合約：專案 owner 成員，或具 `contracts.confirm` 且可寫入該專案（System Admin、IT Admin）；其他人 403 |
| GET | `/projects/{id}/context` | AI 記得的專案摘要：`summary`（沒有時空字串）、`token_estimate`、`source_task_id`、`updated_at`、上下文上限（`max_tokens`、`max_messages`、`summary_max_tokens`）、組裝時帶入的 `documents`（各類型已確認版，沒有就最新版） | `conversations.read`＋看得到 |
| POST | `/projects/{id}/context/refresh` | 經 AI Gateway 重新產生摘要（`agent_code` A02；遮罩、預算、`llm_calls` 照常），回同上格式。模型失敗 503，原摘要不變。寫稽核 `project_context.refresh` | `conversations.write`＋可寫入專案內容（成員或管理者） |

`document_type`：`prd`、`srs`、`user_stories`、`acceptance_criteria`、`business_rules`、`structured`、`service_contract`；對應檔名 `PRD.md`、`SRS.md`、`USER_STORIES.md`、`ACCEPTANCE_CRITERIA.md`、`BUSINESS_RULES.md`、`REQUIREMENTS.json`、`SERVICE_CONTRACT.md`。需求文件（前六種）同一對話共用一個版本號；`service_contract` 的版本號在同對話的合約之間遞增，與需求文件各自獨立。`service_contract` 的 `content`（Markdown）與 `structured`（JSON）都有。專案上下文只取需求文件，不含服務合約。

## Agent 管理（`/api/v1/agents`）

ADR-0005：Agent 的 prompt、工具與流程在程式碼裡，**沒有 `POST /agents`**（建立回 405）；這裡只能改執行設定與啟停。

權限碼：讀取 `agents.read`（System Admin、IT Admin、Auditor）；`PATCH`、`enable`、`disable` 需 `agents.manage`（System Admin、IT Admin）。Auditor 讀 200、寫 403；其他角色一律 403；未登入 401。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/agents` | 12 個 Agent，依代碼排序。`meta`：`total`、`allowed_models`（Anthropic 模型允許清單，即 `ANTHROPIC_PRICES_JSON` 的模型名稱） | 401、403 |
| PATCH | `/agents/{id}` | 只能改 `model_name`、`token_budget`（1～10,000,000）、`timeout_seconds`（1～3600）、`max_retries`（0～10），至少一個欄位；其他欄位（含 `status`、`model_provider`）回 422；平台邏輯的 Agent（`platform_logic=true`）帶任何一個欄位回 409 `AGENT_PLATFORM_LOGIC` | 403、404、409、422 |
| POST | `/agents/{id}/enable` | 啟用 | 403、404、409 |
| POST | `/agents/{id}/disable` | 停用（已停用則維持，200） | 403、404 |

- 每項回傳：`id`、`code`、`name`、`agent_type`、`model_provider`、`model_name`、`token_budget`、`timeout_seconds`、`max_retries`、`status`（`enabled`／`disabled`）、`implemented`、`platform_logic`（平台邏輯、不呼叫模型，P5-c #74 起；目前 A09、A10、A11）、`description`（負責的工作）、`calls_7d`、`cost_7d_twd`、`updated_at`。
- **平台邏輯**（`platform_logic=true`，ADR-0005 的程式碼定義）：模型、Token 預算、逾時、重試不適用，`PATCH` 帶任何一個回 409（`AGENT_PLATFORM_LOGIC`）；啟用、停用照常可以，但平台邏輯階段不看啟停，不影響流程。
- **7 日成本**：`llm_calls` 依 `agent_code` 彙總最近 7 日（缺價格的呼叫計入次數、不計入成本；沒有 `agent_code` 的呼叫不算在任何 Agent）。
- **未實作**（`implemented=false`）：啟用與 `PATCH` 回 409（`CONFLICT`）。目前 12 個 Agent 都是 `implemented=true`（A09、A10、A11 在 Phase 5 完成，P5-b1 #75、P5-c #74、P5-e2 #77），所以現在不會觸發；機制保留給之後新增的 Agent。
- **模型**不在允許清單回 422（`VALIDATION_ERROR`）。
- **稽核**：`agent.updated`、`agent.enabled`、`agent.disabled`；`resource_type` 為 `agent`、`resource_id` 為 Agent id，`details` 為 `{code, changes: [{field, from, to}]}`。沒有實際變更（值相同、已是目標狀態）不寫稽核。`changes` 用清單，因為稽核會遮蔽名稱含 `token` 的 key（`token_budget`）。

## Application 與應用 repo（`/api/v1`）

一個 Project 一個 Application（ADR-0003），建立 Project 時自動建立；P4-a 之前就存在的 Project 由 migration 0009 回填。欄位依 Phase 3（#44）的定義，後端 `api/v1/applications.py`、`services/applications.py`，型別 `packages/shared-types/src/applications.ts`。

**可見性**：有 `applications.read`（System Admin、IT Admin、Auditor）看全部；否則要有 `projects.read`，且看得到所屬 Project（ADR-0010 的同一個過濾器：成員、本部門樹的 Department Admin），**或在這個應用有明確的應用角色指派**（指派給本人、本人所屬部門、本人上層部門且 `include_descendants=true`、或本人持有的平台角色；DSL 的 default 角色不算）。兩個權限碼都沒有回 403，看不到回 404。**管理**（修改應用、指派應用角色、重建應用 repo）：Project 的 owner 成員，或有 `applications.manage`（System Admin、IT Admin）；看得到但不能管理回 403（只有應用角色、Auditor 等只能看）。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/projects/{id}/application` | Project 的 Application | 401、403、404 |
| GET | `/applications` | 應用程式中心列表（依 `updated_at` 新到舊）。Query：`page`、`page_size`（≤100，預設 20）、`q`（名稱或代碼，不分大小寫，≤100 字）、`department_id`、`status`（`draft`／`testing`／`published`）、`published`（`true` 只列已發布到正式環境〔`current_version_id` 有值〕的應用，`false` 只列尚未發布的；P5-f #78）、`mine`（`true` 只列「我的應用」：自己有應用角色指派的應用，加上已發布、而且正式版本的 DSL 有 `default: true` 角色的應用——後者所有人都能使用，所以即使看不到所屬 Project 也會列出，P5-e1 #139）。其餘只列看得到的應用。`meta`：`page`、`page_size`、`total`。每筆同下方 ApplicationData | 401、403、422 |
| GET | `/applications/{id}` | 明細（ApplicationData）：`code`、`name`、`status`（`draft`／`testing`／`published`）、`owner`、`department`、`test_version_id`、`test_version`（測試版本的版本號）、`latest_version`（最大版本號）、`test_environment_status`（測試環境最新一筆部署的 `queued`／`running`／`succeeded`／`failed`／`waiting_secrets`，沒有部署為 `null`）、`current_version_id`（正式環境目前版本，P5-e1 起有值，未發布為 `null`）、`current_version`（其版本號）、`published_at`（第一次正式部署成功的時間）、`production_environment_status`（正式環境最新一筆部署的狀態，沒有為 `null`）、`production_deployed_at`（正式環境最後一次部署成功的完成時間）、`environments`（P5-f #78，見下方〈`environments`〉；上面的平面欄位保持不變）、`gitea_repo`、`repo`（`status` pending／ready／failed、`attempts`、`last_error_code`、`last_error`、`last_attempt_at`、`provisioned_at`）、`can_manage` | 401、403、404 |
| GET | `/applications/{id}/versions` | 版本列表（`version` 新到舊），`page`、`page_size`（≤100）；每筆 `version`、`dsl_version`、`status`、`change_summary`、`source_task_id`、`source_specification_id`、`created_by`、`services`、`git_commit_hash`、`qa_status`（`not_run`／`running`／`passed`／`failed`：QA 開始 `running`，結束 `passed`／`failed`，QA 環境錯誤或取消時回到 `not_run`；P5-b1 #75 起寫入）、`scan_status`、`change_class`（最近一次發布申請算出的變更類型，沒申請過為 `null`）、`latest_release`（P5-f #78：這個版本最近一筆發布申請 `{id, status, change_class, decided_at}`，沒申請過為 `null`）、`environments`（P5-f #78：這個版本目前在哪些環境，`["test"]`、`["production"]`、兩者都有或 `[]`）。不含 DSL 原文（用 `GET /app-versions/{id}`，同樣有這些欄位） | 401、403、404 |
| GET | `/applications/{id}/deployments` | 部署紀錄（新到舊），`page`、`page_size`、`environment`（`test`／`production`，P5-e2 #77，只列這個環境；不給＝全部，其他值 422）；每筆 `app_version_id`、`version`、`environment`（`test`／`production`）、`status`、`deployed_by`、`triggered_by`（`user`／`agent`／`release`／`auto_rollback`／`maintenance`）、`rollback_from`、`rollback_reason`、`backup_path`（只有正式部署有值）、`started_at`、`completed_at`。環境狀態由部署紀錄推導，**沒有** `/environments` 端點（不建 `app_environments`，依 #44） | 401、403、404 |
| POST | `/applications/{id}/deployments` | 部署到測試環境，回 **202**（見下方〈部署到測試環境與重設測試資料〉）；**沒有任何公開端點能建立正式部署** | 401、403、404、409、422、503 |
| GET | `/deployments` | 部署管理中心（P5-f #78）：跨應用的部署列表（`created_at` 新到舊），見下方〈部署管理中心〉 | 401、403、422 |
| GET | `/deployments/{id}` | 單一部署（含 `plan`、`log`） | 401、403、404 |
| POST | `/applications/{id}/test-data/reset` | 重設測試資料，回 200 | 401、403、404、409、422、503 |
| POST | `/applications/{id}/environments/test/rollback` | 把測試環境切回指定版本，回 **202**（P4-f #54，見下方〈合併、回復、版本比較與應用憑證〉） | 401、403、404、409、422、503 |
| GET | `/applications/{id}/versions/compare?from=&to=` | 兩個版本的比較：每個服務的 image digest 與檔案差異、DSL 差異 | 401、403、404、422、503 |
| POST | `/applications/{id}/publish` | **已移除**：固定 **410** `PUBLISH_ENDPOINT_REMOVED`，改用發布申請（見〈發布申請與核准〉，P5-e2 #77，ADR-0008） | 401、403、404、410 |
| GET | `/applications/{id}/secrets` | 應用憑證的名稱與是否已設定（不回值）；`?environment=test｜production`（預設 `test`） | 401、403、404 |
| PUT | `/applications/{id}/secrets` | 設定或刪除應用憑證（`app_secrets.manage`）；`?environment=test｜production`（預設 `test`） | 401、403、404、409、422 |
| PATCH | `/applications/{id}` | 修改 `name`（strip 後不可空）、負責人（`owner_id` 或 `owner_employee_no`，擇一，同時給 422）。順序：可見性（404）→ 管理權限（403「只有專案 owner 或應用管理者可以修改應用」）→ 專案已封存（409）→ 負責人不存在（422，`details: [{field: "owner_id"｜"owner_employee_no", message}]`）、負責人已停用（409）。有變更才寫入並記稽核 `application.updated`（`changes.name`、`changes.owner`）。回 ApplicationData | 401、403、404、409、422 |
| GET | `/app-versions/{id}` | 單一版本，含 `application_id` 與 `dsl` 原文（其餘欄位同版本列表）。版本不存在或所屬應用看不到都回 404「找不到這個版本」 | 401、403、404 |
| GET | `/applications/{id}/role-assignments` | 應用角色與指派。`role_source`：測試版本（`kind: "test"`），沒有則為狀態不是 `rejected` 的最大版本（`kind: "latest"`），都沒有為 `null`；`roles` 讀該版本 DSL 的 `roles`（`code`、`name`、`description`、`default`）；`assignments` 每筆 `role_code`、`role_known`（角色是否還在目前來源版本的 DSL 裡）、`target_type`（`user`／`department`／`platform_role`）、`user`／`department`／`platform_role`、`include_descendants`、`created_at`；`department_options`（階層深度優先，含 `depth`）與 `platform_role_options` 只有 `can_manage` 才有內容，否則 `[]`；`can_manage` | 401、403、404 |
| PUT | `/applications/{id}/role-assignments` | 整組取代：body `{assignments: [{role_code, user_id｜employee_no｜department_id｜platform_role_code, include_descendants}]}`（≤500 筆）。順序：可見性（404）→ 管理權限（403）→ 專案已封存（409）→ 沒有角色來源 422「這個應用還沒有任何版本，無法指派應用角色」→ 逐筆檢查並收集全部錯誤，422 `VALIDATION_ERROR`「應用角色指派有誤」，`details: [{path: "assignments[i].欄位", message}]`：對象必須恰好一個（`assignments[i]`）、`include_descendants` 只能配部門、`role_code` 不在來源 DSL、使用者不存在（`.user_id`／`.employee_no`；停用的使用者只有「新增」時才擋，已存在的指派可保留）、部門不存在（`.department_id`）、平台角色不存在（`.platform_role_code`）、重複（`assignments[i]`）。以 `(role_code, 對象, include_descendants)` 比對：刪掉移除的、新增新的、不變的保留（含 `created_at`）。有新增或移除才記稽核 `application.role_assignments_changed`（`role_source_version`、`added`／`removed`，每筆 `role_code`、`target_type`、`target_id`、`target_label`、`include_descendants`）。回與 GET 相同的資料 | 401、403、404、409、422 |
| POST | `/applications/{id}/repo/provision` | 重新建立應用 repo（建 repo → main 分支保護 → 限定 repo 的 Agent token），每一步冪等。已建立好的直接回 200、不重建。成功回 Application；失敗回 503（`GIT_PROVISION_FAILED`，或尚未設定 Gitea 的 `GIT_NOT_CONFIGURED`），原因同時寫進 `repo.last_error`。已封存的專案 409 | 401、403、404、409、503 |

**應用 repo**（ADR-0006）：repo 建在 `GITEA_ORG`（預設 `jb-one-apps`）底下、名稱等於 `code`、私有；main 禁止直接 push、合併前必須通過 `GITEA_REQUIRED_STATUS_CONTEXT`（預設 `jb-one/checks`）；每個 repo 一個受限（restricted）Agent 帳號，只是該 repo 的 write 協作者，token scope 只有 `write:repository`、`write:issue`。token 加密存在 `app_repositories`，**不出現在任何 API 回應、日誌或稽核**。三步都成功才填 `gitea_repo`。

**稽核**：`application.updated`、`application.role_assignments_changed`（見上表）、`application.create`（`project_id`、`code`）、`application.repo.create`（`repo`、`protected_branch`、`required_status_contexts`、`attempt`）、`application.repo.token_create`（`repo`、`agent_username`、`credential_name`、`scopes`）、`application.repo.provision_failed`（`step`、`error_code`、`message`、`attempt`）。

**應用代碼**：Project 名稱轉 slug（小寫英數，其他字元變 `_`；沒有英數字時用 `app`，不是英文字母開頭時前面加 `app_`），截到 33 字，再加 `_` 與 Project id 前 6 碼（已被使用時加長）；例如「IT Request 管理」→ `it_request_a1b2c3`、「設備報修」→ `app_a1b2c3`。符合 Application DSL 的 AppCode（`^[a-z][a-z0-9_]*$`，2～40 字）。

## 部署到測試環境與重設測試資料（`/api/v1`，#82）

後端 `api/v1/applications.py`、`services/deployments.py`；實際部署在 worker（`jb_one_worker.deploys`）呼叫 runtime 的內部介面完成。型別 `packages/shared-types/src/applications.ts`。

### `environments`（P5-f #78）

`GET /applications`、`GET /applications/{id}`、`GET /projects/{id}/application` 的每筆 ApplicationData 多一個 `environments`，兩個環境各自沒有版本時為 `null`：

| 欄位 | 說明 |
|---|---|
| `environments.test` | 還沒有測試版本為 `null`；否則 `{version_id, version, last_deployment}`，`last_deployment` 是測試環境最新一筆部署 `{id, status, completed_at}`（沒有部署紀錄為 `null`） |
| `environments.production` | 還沒發布為 `null`；否則 `{version_id, version, published_at, last_deployment}`，`last_deployment` 是正式環境最新一筆部署（含自動與手動回復）`{id, status, triggered_by, completed_at}` |

「最新一筆」依 `created_at` 新到舊。既有的平面欄位（`test_version`、`test_environment_status`、`current_version`、`production_environment_status`、`production_deployed_at`、`published_at`）不變。已發布應用的應用使用者（有應用角色指派而看得到應用的人）在列表與明細都看得到 `environments.production`。

### 部署管理中心：`GET /deployments`（P5-f #78）

跨應用的部署列表，依 `created_at` 新到舊。Query：`page`、`page_size`（≤100，預設 20）、`application_id`、`environment`（`test`／`production`）、`status`（`queued`／`running`／`succeeded`／`failed`／`waiting_secrets`）、`triggered_by`（`user`／`agent`／`release`／`auto_rollback`／`maintenance`）、`from`（建立時間起，**含**）、`to`（建立時間迄，**不含**）；不合法的值 422，`from` 不早於 `to` 也是 422。`from`、`to` 是 ISO 8601，沒帶時區視為台灣時間（`2026-12-01` ＝ `2026-12-01T00:00:00+08:00`）。

**可見性**同應用可見性（ADR-0010）：有 `applications.read`（System Admin、IT Admin、Auditor）看全部，其他人只看得到自己看得到的應用的部署（Project 成員、本部門樹的 Department Admin、有應用角色指派的人）；看不到的應用在列表裡**不出現**（不是 404，`application_id` 指到看不到的應用得到空列表）。兩個權限碼都沒有回 403。唯讀端點，不改變任何權限規則。

`meta`：`page`、`page_size`、`total`。每筆（DeploymentListItem）＝上面〈`GET /applications/{id}/deployments`〉的欄位，加上 `application_id`、`application_code`、`application_name`、`rollback_from_version`（`rollback_from` 對應的版本號）、`release_request_id`（發布申請 id，發布觸發的部署與它的自動回復才有）。**不回傳 `plan` 與 `log`**，要看用 `GET /deployments/{id}`。回復部署判斷：`rollback_from` 非 NULL；`triggered_by=auto_rollback` 是自動回復，`triggered_by=user` 是手動回復。

### `POST /applications/{id}/deployments`

body `{app_version_id, environment?: "test"}`（`environment` 只接受 `test`；帶 `production` 回 422，正式部署沒有公開端點，只由 worker 的內部函式建立，見〈部署到正式環境〉）。`triggered_by`：畫面操作是 `user`、AI 任務是 `agent`。**回 202** 與 `DeploymentData`（`status: "queued"`）；用 `GET /deployments/{id}` 輪詢到 `succeeded` 或 `failed`。檢查順序：

1. 可見性：看不到 404（兩個權限碼都沒有 403）。
2. 管理權限：Project owner 或 `applications.manage`，否則 403「只有專案 owner 或應用管理者可以部署應用」。
3. 專案已封存 → 409。
4. 版本不存在或不屬於這個應用 → 422 `VALIDATION_ERROR`，`details: [{field: "app_version_id", message: "找不到這個版本，或它不屬於這個應用"}]`。
5. 版本 `status` 是 `rejected` → 409「已退回的版本不能部署」。
6. 鎖住應用後，**測試環境**已有 `queued`／`running` 的部署 → 409（正式部署進行中不擋測試部署） `DEPLOYMENT_IN_PROGRESS`「這個應用有部署正在進行，請等它完成」。

通過後建立 `queued` 的部署（`deployed_by` 是目前使用者）。目標版本號**小於**目前測試版本號時是「切回舊版」，`rollback_from` 記**目前測試版本的 id**（`app_versions.id`），一般部署為 `null`。任務 `jb_one.run_app_deployment` 走預設的 `agents` 佇列；佇列不可用時部署標成 `failed`（日誌 `error_code: QUEUE_UNAVAILABLE`），回 503 `SERVICE_UNAVAILABLE`。

**worker 執行**：`queued → running → succeeded／failed`。成功（runtime 回 `applied` 或 `noop`）時同一個交易更新：`applications.test_version_id` 指向目標版本、`applications.status = testing`（已是 `published` 的應用維持 `published`）、目標版本 `deployed`、同應用其他 `deployed` 的版本改 `superseded`，commit 後 publish 快取失效通知。有破壞性變更（`rejected`）時部署 `failed`，版本與應用都不動。**worker 中途死掉時 `running` 的部署不會自動轉成失敗**（目前不處理）。

`deployments.plan`（成功與 `rejected` 都有）：

```json
{
  "status": "applied",
  "operations": [{"kind": "add_column", "target": "work_request.remark", "sql": "ALTER TABLE ..."}],
  "destructive": [{"entity": "work_request", "field": "description", "code": "type_changed",
                   "message": "欄位 work_request.description 的型別從 text 改成 string，但資料表已有資料",
                   "suggestion": "改用新的欄位代碼，或在應用程式中心「重設測試資料」後再部署"}],
  "retained": [{"entity": "work_request", "field": "remark", "message": "..."}],
  "is_rollback": false,
  "from_app_version_id": null
}
```

`operations[].kind`：`create_role`、`create_schema`、`grant_privileges`（正式環境：預設權限與收回 `schema_meta` 寫入，P5-e1）、`create_fixed_table`、`upgrade_fixed_table`（已部署的 schema 補上新版 runtime 固定表的欄位，#84）、`create_table`、`add_column`、`widen_column`、`recreate_column`、`create_index`、`drop_index`。`destructive[].code`：`entity_removed`、`field_removed`、`type_changed`、`length_shortened`、`reference_target_changed`、`required_added`、`unique_added`、`unique_violation`、`enum_option_in_use`、`state_in_use`。規則見 ADR-0015。`deployments.log` 每筆 `{at, level, event, message}`，失敗時多 `error_code`，`rejected` 時多 `fields`（就是 `destructive` 的內容）。

### `GET /deployments/{id}`

`DeploymentDetailData`：`DeploymentData` 加 `application_id`、`plan`、`log`。依部署找應用、用 `visible_application` 判斷；**部署不存在或看不到都回 404「找不到這筆部署」**。

### `POST /applications/{id}/test-data/reset`

body `{confirm_code}`（要輸入應用代碼確認）。清空測試環境所有資料表的資料（含簽核、異動紀錄、outbox），**保留資料表結構與 `schema_meta`**。順序：可見性 404 → 管理權限 403 → 專案已封存 409 → `confirm_code` 不等於應用代碼 422（`details: [{field: "confirm_code", message: "請輸入應用代碼確認"}]`）→ 沒有測試版本 409 `APP_NOT_DEPLOYED` → 有部署進行中 409 `DEPLOYMENT_IN_PROGRESS` → 未設定 `RUNTIME_INTERNAL_SECRET` 503 `RUNTIME_NOT_CONFIGURED` → runtime 失敗或逾時 503 `RUNTIME_UNAVAILABLE`。回 `{tables: [{name, rows_deleted}], rows_deleted_total, reset_at}`。

**稽核**（成功與失敗都寫）：

| action | resource | details |
|---|---|---|
| `application.deployed` | `application` | `deployment_id`、`app_version_id`、`version`、`result`（`succeeded`／`failed`）、`rollback_from`、`operations_count`、`destructive_count`、（失敗時）`error_code`；`user_id` 是送出部署的人，由 worker 寫入 |
| `application.test_data_reset` | `application` | `result`（`succeeded`／`failed`）、`code`、`test_version_id`、`rows_deleted_total`、`tables`、（失敗時）`error_code` |

## 合併、回復、版本比較與應用憑證（`/api/v1`，P4-f #54）

後端 `api/v1/app_releases.py`、`services/app_secrets.py`、`services/version_compare.py`、`services/deployments.py`；worker `jb_one_worker.deploy_flow`（部署流程）、`release_runtime`（AI 任務的部署階段）、`service_deploy_step`（啟動服務 container 的部署步驟）、`service_deploys`（sandbox-worker 端）。流程與設計見 [CODE_SERVICES.md](CODE_SERVICES.md)「合併與部署」。

### 部署流程的變化（#82 的 `POST /applications/{id}/deployments` 也一樣）

1. **等待憑證**：目標版本 `services[*].required_secrets` 有還沒設定的 → 部署 `queued → waiting_secrets`，不呼叫 runtime、不啟動 container；日誌 `{event: "waiting_secrets", level: "warning", message, missing_secrets}`。不算「進行中」：建立新的部署時，同應用還在等憑證的舊部署改成 `failed`（`error_code: SUPERSEDED`）。
2. runtime 套用 schema 後執行部署步驟 `services`：啟動每個服務 container 並健康檢查（目標版本與目前測試版本都沒有服務時這一步不做任何事，只有 DSL 的應用行為與 #82 相同）。
3. 步驟失敗（`SERVICE_START_FAILED`、`SERVICE_HEALTH_CHECK_FAILED`、`STEP_TIMEOUT`）→ 部署 `failed`、`test_version_id` 不切換（原本版本的服務一直在跑）→ **自動退回**：建立一筆 `rollback_from`＝失敗版本、`app_version_id`＝目前測試版本的部署並立刻執行，推 `deploy.rolled_back`。沒有上一版時只標失敗。
4. 成功推 `deploy.completed`，並另派清理工作移除同應用不在這一版的服務 container（測試環境切換之後才停舊版）。

`deployments.plan.services`（成功與步驟失敗時都有；平台代理只讀 succeeded 那一筆）：

```json
{"services": {"report_api": {"kind": "api", "image_digest": "sha256:…",
  "base_url": "http://jb-one-svc-1a2b3c4d5e6f708192:8000", "port": 8000, "health_path": "/healthz",
  "status": "healthy", "detail": "HTTP 200"}}}
```

`status`：`healthy`（新啟動且健康）、`reused`（同一份 image 與環境變數的 container 還在跑，沿用）、`unhealthy`、`start_failed`、`not_started`（前一個服務失敗）。**環境變數與憑證值不會出現在 plan、log 或任何回應裡。**

### `POST /applications/{id}/environments/test/rollback`

body `{app_version_id}`。順序：可見性 404 → 管理權限（Project owner 或 `applications.manage`）403 → 專案已封存 409 → 版本不存在或不屬於這個應用 422 → 已退回的版本 409 → 沒有測試版本 409 `APP_NOT_DEPLOYED` → 目標就是目前測試版本 409 → 有部署進行中 409 `DEPLOYMENT_IN_PROGRESS`。建立 `queued` 的部署（`rollback_from`＝目前測試版本），寫稽核 `application.rollback_requested`，交給 worker，回 **202** `DeploymentData`。worker 重新啟動該版本的服務（還在跑就沿用）、健康檢查通過才切換測試版本；切換之後才另派清理工作停掉原本版本的服務。佇列不可用 503。

### `GET /applications/{id}/versions/compare?from=&to=`

看得到應用就能比較。`from`、`to` 是 `app_versions.id`，不屬於這個應用 422（`details[].field` 是 `from`／`to`）。回：

- `from_version`／`to_version`：`id`、`version`、`git_commit_hash`、`dsl_version`。
- `services[]`：兩版 `services` 的聯集，每筆 `name`、`status`（`added`／`removed`／`changed`／`unchanged`）、`from_image_digest`、`to_image_digest`、`files[]`（`path`、`status` added／modified／deleted、`diff` unified diff、`truncated`）、`truncated`。檔案差異是兩版 `git_commit_hash` 之間、該服務目錄底下的變更（每個服務最多 200 個檔案，單檔太大時只回狀態）；commit 相同時 `files` 是空的。需要讀 repo 但沒有設定 Gitea 503 `GIT_NOT_CONFIGURED`，讀取失敗 503 `SERVICE_UNAVAILABLE`。
- `dsl_changes[]`：兩版 `app_versions.dsl` 的 JSON 差異（物件依 key、陣列依索引），每筆 `path`（例如 `$.entities[0].fields[2].label`）、`change`（`added`／`removed`／`changed`）、`before`、`after`；最多 500 筆，超過時 `dsl_changes_truncated=true`。

### `POST /applications/{id}/publish`

**已移除**（P5-e2 #77）：看得到應用時固定回 **410** `{"success": false, "error": {"code": "PUBLISH_ENDPOINT_REMOVED", "message": "這個端點已移除：正式發布改用發布申請（POST /api/v1/applications/{id}/releases）…"}}`；看不到應用 404（順序同其他應用端點）。OpenAPI 標示 `deprecated`，前端不再呼叫。正式發布改走〈發布申請與核准〉。

### `GET|PUT /applications/{id}/secrets`

程式碼服務 manifest 宣告的憑證（`required_secrets`）。值以 `SECRETS_ENCRYPTION_KEY` 加密存在 `app_secrets`，**任何回應、稽核、日誌都只有名稱**。**憑證分環境**（P5-e1）：query `environment=test｜production`，預設 `test`（相容既有呼叫），其他值 422；測試與正式各存一組，部署時只解密並注入同一個環境的容器。

- `GET`：Project owner、`applications.manage` 或 `app_secrets.manage` 可以看，其他 403。回 `{environment, items: [{name, required_by, is_set, updated_at, updated_by}], missing, can_edit}`；`required_by` 取自測試版本與最新版本的 `services`（`environment=production` 另加正式版本），`missing` 是需要但還沒設定的名稱，`can_edit` 表示有 `app_secrets.manage`。
- `PUT`：只有 `app_secrets.manage`（IT Admin、System Admin），否則 403；專案已封存 409。body `{secrets: {NAME: "值" | null}}`（1～50 筆；`null` 刪除；名稱 `^[A-Z][A-Z0-9_]{1,63}$`，`JB_ONE_` 開頭與 `DATABASE_URL`、`APP_DB_SCHEMA`、`API_SERVICE_URL`、`PORT` 是保留名稱；值 1～8192 字），不合格 422。只有列出的名稱會變動。寫入後，**同一個環境**中需要的名稱都已設定的 `waiting_secrets` 部署改回 `queued` 並交給 worker（正式環境的部署等到補齊後同樣自動重新部署）；它若是 AI 任務「測試環境部署」階段在等的，就讓那個階段重新排入、父任務接續。回與 `GET` 相同的資料。

**稽核**（P4-f 新增）：

| action | details |
|---|---|
| `application.pr_merged` | `service`、`pr_number`、`merge_commit`、`task_id`、`gate`（Phase 4 固定 `checks_passed`）；由 worker 寫，`user_id` 為 null |
| `application.deployed` | 同 #82，`result` 多了 `waiting_secrets`（另帶 `missing_secrets`）；**只有測試環境部署**寫這一筆 |
| `application.production_deployed` | 正式環境部署（P5-e1）：同 `application.deployed` 的 details，另有 `environment`（`production`）、`triggered_by`、`backup_path`、`rollback_reason`、`release_request_id`；`user_id` 是觸發者（`actor_id`，內部觸發可為 null） |
| `application.production_rolled_back` | 正式環境的回復（`rollback_from` 非 NULL，含部署當下的自動回復，P5-e1；發布觀察期的自動回復 `triggered_by=maintenance`，P7-h #60）：details 同上 |
| `application.observation_started` | 正式發布成功後開始觀察期（P7-h #60）：`observation_id`、`deployment_id`、`app_version_id`、`previous_version_id`、`minutes`、`failure_threshold`、`superseded`（被取代的舊觀察期）；`user_id` 為 null |
| `application.observation_finished` | 觀察期結束（P7-h #60）：`observation_id`、`deployment_id`、`app_version_id`、`previous_version_id`、`result`（`passed`／`rolled_back`／`rollback_failed`／`alerted`／`superseded`）、`reason`、`checks`、`failures`、`consecutive_failures`、`rollback_deployment_id`、`incident_id`；`user_id` 為 null |
| `application.rollback_requested` | `deployment_id`、`to_app_version_id`、`from_app_version_id`、`automatic=false` |
| `application.rolled_back` | 自動退回：`automatic=true`、`failed_deployment_id`、`deployment_id`、`from_app_version_id`、`to_app_version_id`、`result`、`error_code` |
| `application.secrets_updated` | `environment`、`set`、`removed`（名稱）、`requeued_deployments`、`resumed_tasks` |

### 部署到正式環境（內部函式，沒有公開端點，P5-e1 #139、ADR-0020）

**沒有任何 HTTP 端點能直接建立或執行正式部署**（AI 不能部署正式環境，ADR-0008；OpenAPI 測試斷言沒有建立 `environment=production` 部署的路由）。正式部署只由發布申請核准後的 worker 任務 `jb_one.run_release` 觸發；正式環境的手動回復端點（〈發布申請與核准〉）只建立一筆 `queued` 的回復部署，交給 worker 任務 `jb_one.run_production_rollback`。底層只有 worker 的 `jb_one_worker.production.deploy_production(session, application_id, version_id, *, triggered_by, release_request_id=None, actor_id=None)` 與 `rollback_production(session, application_id, target_version_id, *, triggered_by, reason, actor_id)` 能建立；發布核准（P5-e2 #77）與手動回復呼叫它們，P7-h（#60）的發布觀察期在健康檢查連續失敗時呼叫 `rollback_production(triggered_by="maintenance")`（見 `docs/OPERATIONS.md`〈發布後的觀察期〉）。結果看 `GET /deployments/{id}`、`GET /applications/{id}/deployments`（`environment: production`）。

步驟與失敗碼（`deployments.log[].error_code`，見〈錯誤碼〉）：

1. **鎖**：同一個應用已有 `queued`／`running` 的正式部署 → 內部錯誤 409 `DEPLOYMENT_IN_PROGRESS`（資料庫的部分唯一索引也保證）。
2. **服務 migration 檢查**：版本任何服務的 `services[*].migrations` 為 true，或沒有這個欄位的 api 服務 → 部署 `failed`（`SERVICE_MIGRATION_UNSUPPORTED`），什麼都不做。
3. **憑證**：缺**正式環境**憑證 → `waiting_secrets`，補齊後自動重新部署。
4. **備份**（`AppBackupStep`）：ops 佇列 `jb_one.backup.app_schema` 對 `app_<code>` 做 `pg_dump`，路徑寫入 `backup_path`；第一次發布 schema 不存在略過；失敗 → `failed`（`APP_BACKUP_FAILED`），runtime 沒被呼叫。回復另有前置的 runtime dry-run，被擋 → `DEPLOYMENT_REJECTED`。
5. **runtime 套用**（`environment=production` 的規則見下方〈Metadata Runtime API〉）。
6. **程式碼服務**（`ServicesDeployStep`）：正式容器、正式環境憑證、正式環境簽章金鑰；服務健康檢查重試 `PROD_HEALTH_CHECK_RETRIES` 次、每次 `PROD_HEALTH_CHECK_TIMEOUT_SECONDS` 秒。
7. **應用健康**（`ProductionHealthStep`，`GET /runtime/internal/apps/{code}/health?environment=production`，同樣的次數與逾時）：失敗 → `APP_HEALTH_CHECK_FAILED`。
8. **成功**：`current_version_id` 切換、`status = published`、第一次寫 `published_at`，清理不在新版名單上的**正式**容器；推 `deploy.completed`（`environment: production`）。
9. **schema 套用後任何一步失敗**：`current_version_id` 不動，建立 `triggered_by=auto_rollback`、`rollback_from`＝失敗版本、`rollback_reason`＝「錯誤碼：摘要」的部署並立即執行，推 `deploy.rolled_back`（`environment: production`）；第一次發布沒有上一版，只標失敗並移除這次啟動的正式容器。

`rollback_production`：目標版本必須曾在正式環境成功過（否則 409 `CONFLICT`）、不能是目前正式版本（409）、應用還沒發布 409 `APP_NOT_DEPLOYED`；同樣先備份、再 dry-run、再套用與切換，只切版本指標與服務 image，不還原資料。

## 發布申請與核准（`/api/v1`，P5-e2 #77）

把版本從測試環境放上正式環境一律走「發布申請 → 核准 → 部署」（[ADR-0008](adr/0008-production-publish-requires-human-approval.md)）。核准矩陣、閘門、狀態機與回復規則見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)，本章只列端點與資料格式。後端 `api/v1/releases.py`、`schemas/release.py`、`services/releases.py`、`release_gates.py`、`release_events.py`、`production_rollback.py`，型別 `packages/shared-types/src/releases.ts`。

**只接受使用者的 access token**：沒有內部簽章、服務 token 或 Agent 的入口（AI 不能發布，見 [SECURITY.md](SECURITY.md)）；沒帶或無效 401。

**權限**：新增權限碼 `releases.approve.admin`（System Admin、IT Admin，IT Admin 階段的核准者）；其他動作沿用 Project 成員資格與 `applications.read`／`applications.manage`，不新增其他權限碼。

- 申請（preview 與 POST）：該 Project 的成員（owner 或一般成員），或有 `applications.manage`；其他看得到應用的人 403。
- owner 階段核准／退回：Project 的 owner 成員，**不能是申請者**。
- IT Admin 階段核准／退回：有 `releases.approve.admin`，**不能是申請者，也不能是 owner 階段的核准者**。
- 取消：只有申請者。回復預覽與回復：Project owner 或有 `applications.manage`。
- 讀取：看得到應用就能看（`applications.read` 的 IT Admin、Auditor 看全部）；看不到應用或申請 404。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/applications/{id}/releases/preview?version_id=` | 申請前預覽（不建立資料）：`version`、`base_version`（目前正式版本，第一次發布為 `null`）、`change_class`（資料結構會被擋下時為 `null`）、`required_stages`（`owner`／`it_admin`）、`owner_auto_approved`（申請者本人是 Project owner）、`gates[]`（`key`、`label`、`passed`、`message`、`code`、`fields`）、`gates_passed`、`schema_check`（正式環境 dry-run：`status`、`is_rollback`、`operations`、`blocked[]`、`retained[]`；閘門沒過或 runtime 無法使用時為 `null`）、`schema_blocked`、`services[]`（`name`、`status` added／removed／changed／unchanged、`from_image_digest`、`to_image_digest`）、`in_progress_release_id`、`can_request`。runtime 無法使用時不回 503，`can_request` 為 false | 401、403、404、422 |
| POST | `/applications/{id}/releases` | 申請發布，body `{version_id, note?}`（`note` ≤ 2000 字，選填），回 **201** ReleaseDetailData。申請者是 Project owner 時 owner 階段在建立時自動通過（`auto=true`、稽核 `release.owner_auto_approved`）；`dsl_only` 因此直接 `approved` 並交給 worker 部署 | 401、403、404、409、422、503 |
| GET | `/applications/{id}/releases` | 這個應用的申請（新到舊），`page`、`page_size`（≤100，預設 20）；`meta`：`page`、`page_size`、`total`；每筆 ReleaseData | 401、403、404、422 |
| GET | `/releases` | 全部申請（新到舊），依應用可見性過濾。Query：`status`（`pending`／`owner_approved`／`approved`／`deploying`／`deployed`／`failed`／`rejected`／`cancelled`／`rolled_back`）、`application_id`、`awaiting_me`（`true` 只列待我核准的：我是 Project owner 且申請在 `pending` 且不是我申請的；或我有 `releases.approve.admin`、申請在 `owner_approved`、不是我申請也不是我做 owner 階段核准）、`page`、`page_size`（≤100，預設 20）。`meta` 同上 | 401、403、422 |
| GET | `/releases/{id}` | 明細 ReleaseDetailData：ReleaseData 加 `approvals[]`、`gate_snapshot`、`compare`、`deployment` | 401、403、404 |
| POST | `/releases/{id}/approve` | 核准目前的階段，body `{comment?}`；回 ReleaseDetailData。最後一段核准時（`dsl_only` 的 owner 階段、`code`／`destructive` 的 IT Admin 階段）再檢查一次閘門，通過後 `approved` 並交給 worker | 401、403、404、409、422、503 |
| POST | `/releases/{id}/reject` | 退回，body `{comment}`（**必填**，1～2000 字）；資格同核准。`pending`、`owner_approved` 才能退回，退回後不能再核准 | 401、403、404、409、422 |
| POST | `/releases/{id}/cancel` | 申請者取消，只有 `pending`、`owner_approved` | 401、403、404、409 |
| GET | `/applications/{id}/environments/production/rollback-preview?to=` | 回復預覽：`from_version`（目前正式版本）、`to_version`、`schema_check`（同上，`environment=production` dry-run：會保留哪些欄位、是否被擋下）、`blocked`、`services[]`（digest 差異）。權限與錯誤同回復 | 401、403、404、409、422、503 |
| POST | `/applications/{id}/environments/production/rollback` | 手動回復，body `{to_version_id, reason}`（`reason` **必填**，1～1000 字），回 **202** DeploymentData（`triggered_by=user`、`rollback_from`＝目前正式版本、`queued`），用 `GET /deployments/{id}` 輪詢；worker 任務 `jb_one.run_production_rollback` 先備份、再 dry-run、再套用與切換。成功後原本 `deployed` 的申請改成 `rolled_back`。稽核 `application.production_rollback_requested`（含原因） | 401、403、404、409、422、503 |

**ReleaseData**：`id`、`application`（`id`、`code`、`name`、`project_id`）、`version`（`id`、`version`）、`base_version`、`change_class`（`dsl_only`／`code`／`destructive`）、`status`、`current_stage`（`pending`＝`owner`、`owner_approved`＝`it_admin`，其他 `null`）、`required_stages`、`requested_by`、`note`、`scan_status`、`qa_status`、`deployment_id`、`decided_at`、`error_code`／`error_message`（`failed` 的原因）、`can_approve`（目前的使用者可以核准或退回目前的階段）、`can_cancel`、`created_at`、`updated_at`。

**ReleaseDetailData** 多：`approvals[]`（`id`、`stage`、`approver`、`decision`、`comment`、`auto`、`created_at`）、`gate_snapshot`（申請時的 `gates`、`test_deployment`、`schema_check`、`services`）、`compare`（`from_version_id`、`to_version_id`、`api_path`＝`GET /applications/{id}/versions/compare?from=&to=`，第一次發布為 `null`）、`deployment`（DeploymentData）。

**錯誤與順序**：

- 申請（POST）：看不到應用 404 → 不是成員也沒有 `applications.manage` 403 → 版本不存在或不屬於應用 422（`details[].field` 是 `version_id`）→ 已退回的版本 409 `CONFLICT` → 同一個應用有進行中的申請 409 `RELEASE_IN_PROGRESS` → 閘門沒過 409（只有一項不通過時是那一項的代碼：`SERVICE_MIGRATION_UNSUPPORTED`、`SECRETS_NOT_CONFIGURED`，其他或多項不通過是 `RELEASE_GATE_FAILED`；`details` 列出每一項未通過的閘門）→ 正式環境 dry-run 會擋下 409 `RELEASE_SCHEMA_BLOCKED`（`details` 是擋下的欄位與建議）→ 沒設定 runtime 內部密鑰 503 `RUNTIME_NOT_CONFIGURED`、runtime 連不上或回應不正確 503 `RUNTIME_UNAVAILABLE`。申請後正式版本剛好被改變 409 `RELEASE_BASE_CHANGED`。
- 核准、退回：看不到 404 → 申請者本人或不符合該階段資格 403 → 順序錯誤或狀態不對 409 `RELEASE_INVALID_TRANSITION`（例如 `code` 申請在 `pending` 時 IT Admin 就按核准；已 `rejected` 再核准）→ 最後一段核准時閘門沒過 409（同上，申請狀態不變）→ 佇列無法使用 503（申請轉 `failed`，`error_code=QUEUE_UNAVAILABLE`，要重新申請）。
- 取消：不是申請者 403、狀態不是 `pending`／`owner_approved` 409 `RELEASE_INVALID_TRANSITION`。
- 回復預覽與回復：不是 owner 或管理者 403 → 還沒發布 409 `APP_NOT_DEPLOYED` → 版本不存在或不屬於應用 422 → 目標就是目前正式版本 409 `CONFLICT` → 目標從沒在正式環境部署成功過 409 `CONFLICT` → 預覽的資料結構不相容時 `blocked=true`（回復本身會被 dry-run 擋下，部署失敗 `DEPLOYMENT_REJECTED`）→ 有正式部署進行中 409 `DEPLOYMENT_IN_PROGRESS` → 佇列無法使用 503。

**稽核**（`resource_type=release_request`；每筆有 `user_id`、時間、應用、版本、`change_class`、`status`、意見）：`release.requested`、`release.owner_auto_approved`、`release.approved`（含 `stage`、`final`）、`release.rejected`、`release.cancelled`、`release.deploying`、`release.deployed`、`release.failed`、`release.rolled_back`。正式部署與回復沿用 `application.production_deployed`、`application.production_rolled_back`，手動回復另有 `application.production_rollback_requested`。

**平台事件**（`event_outbox`，給 Phase 6 的自動化流程訂閱；payload 只有摘要，沒有申請說明與意見）：`release.requested`、`release.approved`、`release.rejected`、`release.deployed`、`release.failed`、`deployment.rolled_back`。通知偏好頁與自動化中心的觸發型別自動列出；版型的重點欄位在 `services/notification_render.py`，見 [ARCHITECTURE.md](ARCHITECTURE.md)「通知與平台節點」。**站內通知**（category `release`）送給申請者、Project owner 與 IT Admin，收件人見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)「稽核、通知與事件」。**SSE** 見上方〈SSE 事件表〉的 `release.*`、`rollback.*`。

## QA 執行（`/api/v1`，P5-b1 #75）

平台依 Application DSL **自動產生**（不呼叫模型）API、權限、流程測試，在每次重建的 QA schema `app_<code>_qa` 以合成身分執行；程式碼服務的 pytest／vitest 引用最近一次通過的建置結果，不重跑。結果寫進 `app_versions.qa_status`，擋發布申請（`RELEASE_REQUIRE_QA_PASSED`，預設 true），**不擋**測試環境部署。設計見 [ARCHITECTURE.md](ARCHITECTURE.md)「QA 執行環境」，涵蓋的規則見 [APPLICATION_DSL.md](APPLICATION_DSL.md)「平台自動測試」。後端 `api/v1/qa.py`、`schemas/qa.py`、`services/qa_runs.py`，worker `jb_one_worker/qa_runs.py`（Celery 任務 `jb_one.run_qa`，`agents` 佇列），型別 `packages/shared-types/src/qa.ts`。

**權限**（不新增權限碼）：觸發與取消要看得到應用，而且是 Project 成員（任何角色）或有 `applications.manage`（IT Admin）；Auditor（`applications.read`）可以讀但觸發 403；看不到應用 404。讀取（列表、明細、日誌、測試案例、QA 中心）看得到應用就能讀。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| POST | `/applications/{id}/qa/runs` | 執行一次 QA，body `{version_id?}`（省略＝目前的測試版本），回 **202** QaRunData（`queued`）並交給 worker；用 `GET /qa/runs/{id}` 輪詢或看 SSE `qa.*`。順序：看不到 404 → 不是成員也沒有 `applications.manage` 403 → 專案已封存 409 `CONFLICT` → 沒有測試版本 409 `APP_NOT_DEPLOYED` → 版本不存在或不屬於這個應用 422（`details[].field` 是 `version_id`）→ 版本沒有成功部署到測試環境 409 `APP_NOT_DEPLOYED` → 已有 `queued`／`running` 的執行 409 `QA_RUN_IN_PROGRESS`（部分唯一索引保證並行時也只有一筆）→ 佇列無法使用 503 `SERVICE_UNAVAILABLE`（執行記為 `error`） | 401、403、404、409、422、503 |
| POST | `/qa/runs/{id}/cancel` | 取消（權限同觸發）：`queued` 直接 `cancelled`；`running` 標成 `cancelled`、版本的 `qa_status` 回到 `not_run`，worker 在下一個案例之前（以及每次呼叫 runtime 之前）看到就停下，**之後不再呼叫 runtime**（也不 teardown，QA schema 留到下一次 prepare 重建）。已結束 409 `CONFLICT` | 401、403、404、409 |
| GET | `/applications/{id}/qa/runs` | 這個應用的執行（新到舊），`page`、`page_size`（≤100，預設 20）；`meta`：`page`、`page_size`、`total`、`can_run`（目前的使用者可以觸發） | 401、403、404、422 |
| GET | `/qa/runs` | QA 中心：全平台最近的執行（新到舊，依應用可見性過濾）。Query：`application_id`、`status`（`queued`／`running`／`passed`／`failed`／`cancelled`／`error`）、`page`、`page_size`。`meta` 另有 `pass_rates[]`：看得到而且有執行的應用（給了 `application_id` 時只有那一個）最近 30 天已完成（`passed`／`failed`）的執行的通過率 `{application, total, passed, rate}`（`rate` 0～1，沒有已完成的執行為 `null`） | 401、403、422 |
| GET | `/qa/runs/{id}` | 明細 QaRunDetailData：QaRunData 加 `results[]`（`id`、`test_case`（`id`、`type`、`source`、`title`、`fingerprint`）、`status`（`passed`／`failed`／`error`／`skipped`）、`duration_ms`、`message`、`log_excerpt`（失敗步驟的請求與回應，截斷、遮罩）、`created_at`） | 401、403、404 |
| GET | `/qa/runs/{id}/logs` | 完整日誌（`QA_LOG_ROOT/<application_id>/<qa_run_id>.log`，逐行加時間、遮罩秘密）：`qa_run_id`、`available`、`content`（太長時只回結尾 `QA_LOG_TAIL_BYTES`）、`size`、`truncated` | 401、403、404 |
| GET | `/applications/{id}/test-cases?version_id=` | 一個版本的測試案例（省略＝目前的測試版本；還沒執行過 QA 的版本是空清單）：`id`、`app_version_id`、`type`（`api`／`permission`／`workflow`／`unit`／`e2e`）、`source`（`platform`／`agent`）、`title`、`steps`、`expected`、`fingerprint`、`created_at`。重跑同一版沿用同一批案例 | 401、403、404、422 |

**QaRunData**：`id`、`application`（`id`、`code`、`name`、`project_id`）、`app_version_id`、`version`、`task_id`（任務樹的 `testing` 子任務，手動為 `null`）、`status`、`triggered_by`（`agent`／`user`）、`requested_by`（`{id, username}` 或 `null`）、`summary`（`total`、`passed`、`failed`、`error`、`skipped`、`by_type`（每個類型同樣的數字；只改 DSL、沒有程式碼服務的版本沒有 `unit`）、`failed_cases`（失敗或錯誤的案例 `{title, type}`，最多 20 筆））、`error_code`（`QA_ENVIRONMENT_UNAVAILABLE`：runtime 不可用或 prepare 失敗；`QA_RUN_TIMEOUT`：整次超過 `QA_RUN_TIMEOUT_SECONDS`；`SERVICE_UNAVAILABLE`：佇列無法使用）、`error_message`、`started_at`、`completed_at`、`created_at`、`updated_at`、`can_cancel`、`can_run`。

**執行結果**：有案例 `failed`／`error`（例如單一案例逾時）→ `failed`；全部 `passed`（或 `skipped`）→ `passed`；runtime 不可用、prepare 失敗、整次逾時 → `error`（平台問題，不算應用失敗）。`app_versions.qa_status`：`passed`／`failed`，`error`、`cancelled` 回到 `not_run`。超過 `QA_MAX_CASES` 的案例標成 `skipped`。

**稽核、通知與平台事件**（#152；`services/qa_events.py`，和執行狀態同一個交易）：執行結束是 `passed`／`failed`／`error` 時（取消不算）寫稽核 `qa.run_completed`（`resource_type=qa_run`）與平台事件 `qa.completed`；`failed`／`error` 另外寫站內通知（category `qa`）給觸發者與 Project owner（同一人只收一則），`passed` 不通知。

| 平台事件（`event_outbox`） | 觸發點 | `actor_user_id` | `data` |
|---|---|---|---|
| `qa.completed` | QA 執行結束（`passed`／`failed`／`error`） | 觸發者 | `application`（id、code、name）、`version`（id、version）、`qa_run`（id、status）、`by_type`（每個案例類型的 `total`、`passed`、`failed`；沒有執行任何案例時是空物件）、`project`（id、name）。**不含**案例標題、訊息與日誌 |

通知偏好頁與自動化中心的觸發型別自動列出；通知版型的重點欄位在 `services/notification_render.py`。和上方同名的 SSE 事件 `qa.completed` 是兩回事。

**任務樹**：`testing`（A09，平台邏輯）在測試環境部署之後（程式碼階段全部 skipped 時接在架構設計之後）對當時的 `test_version_id` 執行一次（`triggered_by=agent`）。QA 沒有通過時子任務與父任務 `failed`（`error.code=qa_failed`、`detail_code=QA_FAILED`），訊息列出失敗的案例標題（最多 20 筆）與 QA 執行連結 `/applications/{id}?tab=tests&run={qa_run_id}`；QA 環境無法使用是 `qa_error`（`detail_code=QA_ENVIRONMENT_UNAVAILABLE`）。子任務 `result`（成功與失敗都有）帶 `qa_run_id`、`qa_status`、`qa_summary`、`qa_url`、`app_version_id`、`version`。不做自動修正迴圈（P5-b2 #140），使用者處理後在應用的「測試」分頁重新執行。

## 應用對外 API 金鑰、呼叫紀錄與 OpenAPI（`/api/v1`、runtime，P6-d2 #67）

外部系統只能透過應用的資料 API（runtime 的 `entities/{entity}/records`）以 **API 金鑰**交換資料（規格 4.2、ADR-0004）。金鑰綁定一個應用的一個環境（`test`／`production`），權限碼決定能做哪些動作，有速率限制與有效期，可撤銷；每次呼叫都有紀錄。前端在應用明細的「API」分頁操作（`apps/web/components/applications/application-api.tsx`）。

**權限**：建立、列表、撤銷、呼叫紀錄、可核發權限碼＝Project owner 或 `applications.manage`（應用的 `can_manage`；看得到應用但不能管理 403，看不到 404）。OpenAPI 文件＝看得到應用的人都能取得。已封存的專案不能建立金鑰（撤銷仍可以）。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/applications/{id}/api-keys?environment=` | 金鑰列表（新到舊，含已撤銷與已過期），`data: ApiKey[]`；沒帶 `environment` 列兩個環境 | 401、403、404、422 |
| POST | `/applications/{id}/api-keys` | 建立，201 `{key: ApiKey, secret}`；**`secret` 是明文，只出現這一次**。body `{environment, name（1～100 字）, permissions: [權限碼]（1～200 個）, rate_limit_per_minute?（1～3000，預設 60）, expires_at?（未來、兩年內；null＝不過期；沒帶時區視為台灣時間）}` | 401、403、404、409（環境還沒部署 `APP_NOT_DEPLOYED`、有效金鑰已達每個環境 20 把、專案已封存 `CONFLICT`）、422 |
| POST | `/applications/{id}/api-keys/{key_id}/revoke` | 撤銷（軟刪除，寫 `revoked_at`、`revoked_by`），200 `ApiKey`；runtime 下一個請求就 401 | 401、403、404、409（已撤銷） |
| GET | `/applications/{id}/api-calls` | 呼叫紀錄（新到舊），`data: ApiCall[]`、`meta: {page, page_size, total}`。篩選：`environment`、`key_id`、`status`（100～599）、`status_class`（`2xx`／`3xx`／`4xx`／`5xx`）、`from`（含）、`to`（不含；沒帶時區視為台灣時間）、`page`、`page_size`（≤100） | 401、403、404、422（`from` 不早於 `to`） |
| GET | `/applications/{id}/api-permissions?environment=` | 這個環境目前版本可核發的權限碼：`{environment, version, options: [{code, entity, entity_name, action}]}`；還沒部署時 `version: null`、`options: []` | 401、403、404、422 |
| GET | `/applications/{id}/openapi.json?environment=` | 由這個環境**目前版本**的 DSL 產生的 OpenAPI 3.1 文件，放在 `data`（和其他端點一樣包在 `{success, data}` 裡；前端可下載成 openapi.json）。`environment` 預設 `test` | 401、403、404（看不到應用 `NOT_FOUND`、環境還沒部署 `APP_NOT_DEPLOYED`）、422 |

**ApiKey**：`id`、`application_id`、`environment`、`name`、`key_prefix`（例如 `jbk_test_AbCd1234`，辨識用）、`permissions`、`rate_limit_per_minute`、`expires_at`、`status`（`active`／`revoked`／`expired`）、`created_at`、`created_by`、`revoked_at`、`revoked_by`（`UserRef`）、`last_used_at`。**不含**明文與雜湊。**ApiCall**：`id`、`key: {id, name, key_prefix}`、`environment`、`occurred_at`、`method`、`path`（不含 query string）、`status`、`duration_ms`、`source_ip`、`request_id`。

**權限碼**：`<實體代碼>:<動作>`，動作是 `read`、`create`、`update`、`delete`。只能核發這個環境目前版本 DSL 的 `permissions` 裡**至少一個角色有**的組合；`update`、`delete` 要同時有同一實體的 `read`。建立時的 422 `details: [{field, code, message}]`：`permissions[i]` 的 `invalid_format`／`duplicate`／`not_available`／`requires_read`，`expires_at` 的 `in_past`／`too_far`。

**金鑰格式**：`jbk_test_…` 或 `jbk_prod_…`（後面 43 字元 base64url，256 bits 隨機）。平台只存 SHA-256 雜湊與前 17 字元（見 SECURITY.md「應用 API 金鑰」）。

**稽核**：

| action | resource | details |
|---|---|---|
| `api_key.created` | `app_api_key` | `application_id`、`environment`、`name`、`key_prefix`、`permissions`、`rate_limit_per_minute`、`expires_at`（不含明文） |
| `api_key.revoked` | `app_api_key` | `application_id`、`environment`、`name`、`key_prefix` |

### 用金鑰呼叫資料 API（runtime）

`Authorization: Bearer jbk_…` 打 `/runtime/prod/apps/{code}/entities/{entity}/records…`（正式金鑰）或 `/runtime/test/apps/{code}/…`、舊別名 `/runtime/apps/{code}/…`（測試金鑰）。**只有 records 的六個端點**（列表、新增、明細、修改、刪除、異動紀錄）接受金鑰；manifest、簽核、待簽、Dashboard、報表（P6-e #66）、名錄帶金鑰一律 401「API 金鑰只能呼叫資料 API」。QA 環境（內部介面的子請求）不接受金鑰。

處理順序：金鑰格式不對或查不到 → 401「API 金鑰無效」→ 已撤銷 401「API 金鑰已撤銷」→ 已過期 401「API 金鑰已過期」→ 環境和前綴不同 401「這把 API 金鑰不能用在這個環境」→ 不屬於路徑上的應用 401「這把 API 金鑰不屬於這個應用」→ 速率限制 429 `RATE_LIMITED`（帶 `Retry-After` 秒數、`X-RateLimit-Limit`、`X-RateLimit-Remaining: 0`）→ 404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED` → 建立金鑰的使用者已停用或刪除 401 → 之後同「實體記錄與名錄」的錯誤順序，只是動作與範圍改由權限碼決定：

- 有 `<實體>:<動作>` 就是該動作的 `all` 範圍（金鑰不是人，沒有 own／department）；沒有就 403 `FORBIDDEN`。DSL 改版拿掉的組合立刻失效（以「金鑰權限碼 ∩ 目前版本可核發的權限碼」判斷）。
- 寫入時 `created_by`、`created_department_id`、`from: current_user` 的預設值、異動紀錄的 `actor`、事件的 actor 都是**建立金鑰的人**；異動紀錄的 `comment` 是「經由API 金鑰「名稱」（前綴…）」。
- 金鑰不會是核准人（明細與異動紀錄不適用 #84 的核准人例外）。
- 401 都帶 `WWW-Authenticate: Bearer`。

**呼叫紀錄**：能辨識出是哪一把金鑰的呼叫都會記（包含因撤銷、過期、錯環境、錯應用、超過速率被拒絕的；查不到的金鑰不記）。runtime 先放進記憶體佇列、背景每秒批次寫入（不拖慢請求、寫入失敗不影響回應），所以紀錄最多晚幾秒出現；runtime 異常結束時佇列裡還沒寫的會遺失。`last_used_at` 只算認證通過的呼叫。保留 `API_CALL_RETENTION_DAYS` 天（見 OPERATIONS.md）。

**OpenAPI 的內容**（對應規則見 APPLICATION_DSL.md「對外 API 與 OpenAPI」）：`servers[0].url` 是 `/runtime/prod/apps/{code}` 或 `/runtime/test/apps/{code}`；只列 DSL 至少一個角色有動作的實體與操作，每個操作的 `x-jb-permission` 是需要的權限碼；`components.schemas` 有 `<Entity>Values`、`<Entity>Record`、`<Entity>Create`、`<Entity>Update`、`Error`、`PageMeta`、`DeletedRecord`、`HistoryEntry`；安全定義是 HTTP Bearer `ApiKey`；錯誤回應 401、403、404、409、422、429。

## Metadata Runtime API（獨立服務，port 8001，#82）

runtime（`apps/runtime/jb_one_runtime`）是另一個 FastAPI 程序，**不在 `/api/v1` 底下**，回應格式與錯誤格式和平台 api 完全相同（`{success, data}`／`{success: false, error: {code, message, details}}`，`X-Request-ID` 同樣生效）。瀏覽器直接呼叫它（CORS 同 `CORS_ORIGINS`、不帶 cookie），前端用平台的 access token。

**依環境服務（P5-e1，ADR-0020）**：應用 API 有三組前綴，路由完全相同，環境由前綴決定：

| 前綴 | 環境 | 讀取的版本 |
|---|---|---|
| `/runtime/prod/apps/{code}/...` | 正式 | `applications.current_version_id` |
| `/runtime/test/apps/{code}/...` | 測試 | `applications.test_version_id` |
| `/runtime/apps/{code}/...` | 測試（Phase 5 期間保留的別名，OpenAPI 標 deprecated，之後移除） | 同測試 |

下面各表與範例以 `/runtime/apps/{code}/...` 的寫法列出路由，三個前綴通用；新程式請用 `/runtime/prod/...`、`/runtime/test/...`。`?env=` 仍接受，但必須等於前綴的環境（`test`／`production`），否則 422 `VALIDATION_ERROR`；不帶 `env` 即可。兩個環境共用 `app_role_assignments`（同一份應用角色指派）；應用與 DSL 的快取 key 含環境，部署完成的失效通知讓兩個環境一起失效。正式環境還沒發布時 manifest 與其他應用端點回 404 `APP_NOT_DEPLOYED`「這個應用還沒有發布到正式環境」。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/runtime/health/live` | 存活，`{status: "ok"}` | — |
| GET | `/runtime/health/ready` | `database`（`runtime` 角色可連線且**不是 superuser**）、`database_admin`（`runtime_admin` 可連線）、`redis`，`details` 列出每一項 | 503 `SERVICE_UNAVAILABLE` |
| GET | `/runtime/prod/apps/{code}/manifest` | 正式環境：使用者在這個應用的畫面描述（見下）；`data.environment` 是 `production` | 401、403 `APP_ACCESS_DENIED`、404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED`、422 |
| GET | `/runtime/test/apps/{code}/manifest` | 測試環境：同上，`data.environment` 是 `test` | 同上 |
| GET | `/runtime/apps/{code}/manifest` | 舊別名（= 測試，deprecated；以前寫成 `?env=test`） | 同上 |
| GET | `/runtime/apps/{code}/entities/{entity}/records` | 記錄列表（`list_page`、`filter[...]`、`sort`、`q`、`page`、`page_size`，見下），`data: Record[]`、`meta: {page, page_size, total}` | 401、403 `APP_ACCESS_DENIED`／`FORBIDDEN`、404、422 |
| POST | `/runtime/apps/{code}/entities/{entity}/records` | 新增，201 `Record` | 401、403、404、422 |
| GET | `/runtime/apps/{code}/entities/{entity}/records/{id}` | 明細，200 `Record` | 401、403、404 |
| PATCH | `/runtime/apps/{code}/entities/{entity}/records/{id}` | 修改（只送要改的欄位），200 `Record` | 401、403、404、409 `RECORD_NOT_EDITABLE`、422 |
| DELETE | `/runtime/apps/{code}/entities/{entity}/records/{id}` | 刪除（軟刪除；`soft_delete: false` 的實體真的刪除），200 `{id, deleted_at}` | 401、403、404、409 `RECORD_NOT_EDITABLE` |
| GET | `/runtime/apps/{code}/entities/{entity}/records/{id}/history` | 異動紀錄（舊到新），200 `HistoryEntry[]` | 401、403、404 |
| POST | `/runtime/apps/{code}/entities/{entity}/records/{id}/transitions/{transition}` | 執行 transition（body `{comment?, values?}`），200 `{record, approvals}`（#84） | 401、403、404、409 `INVALID_TRANSITION`、422 `VALIDATION_ERROR`／`APPROVER_UNRESOLVED` |
| POST | `/runtime/apps/{code}/entities/{entity}/records/{id}/approval/approve`、`/approval/reject` | 核准／退回目前這一關（body `{comment?}`，退回必填），200 `{record, approvals}`（#84） | 401、403、404、409 `INVALID_TRANSITION`／`APPROVER_INACTIVE`、422 |
| GET | `/runtime/apps/{code}/entities/{entity}/records/{id}/approvals` | 目前狀態、我可以做的動作、整條簽核鏈，200 `ApprovalView`（#84） | 401、403、404 |
| GET | `/runtime/apps/{code}/inbox` | 這個應用等我處理的簽核（舊到新），200 `InboxItem[]`、`meta: {total}`（#84） | 401、404 |
| GET | `/runtime/apps/{code}/dashboards/{dashboard}` | Dashboard 的 widget 結果，200 `DashboardData`（#84） | 401、403、404 |
| GET | `/runtime/apps/{code}/reports/{report}?from=&to=&range=&department_id=&page=&page_size=` | 報表查詢，200 `ReportData`、`meta: {total, truncated, max_rows, page, page_size}`（P6-e #66，見下方「報表」） | 401、403 `APP_ACCESS_DENIED`／`FORBIDDEN`、404、422、504 `REPORT_TIMEOUT` |
| GET | `/runtime/apps/{code}/reports/{report}/export?format=xlsx｜pdf&from=&to=&range=&department_id=` | 匯出 Excel／PDF（同樣的權限與參數、不分頁），200 檔案 | 401、403、404、413 `REPORT_TOO_LARGE`、422、504 `REPORT_TIMEOUT` |
| GET | `/runtime/apps/{code}/directory/users?q=&department_id=&limit=` | 使用者名錄，200 `DirectoryUser[]` | 401、403 `APP_ACCESS_DENIED`、404、422 |
| GET | `/runtime/apps/{code}/directory/departments` | 部門名錄（階層深度優先排序），200 `DirectoryDepartment[]` | 401、403 `APP_ACCESS_DENIED`、404 |
| POST | `/runtime/internal/deployments` | **內部介面**：部署（worker 呼叫）。body `{application_id, app_version_id, environment?: "test"｜"production", dry_run?, deployment_id?}`，`environment` 預設 `test`；回應 `DeployResult` 多了 `environment`；dry-run 也支援 | 401、404、422 `DSL_INVALID`、500 |
| GET | `/runtime/internal/apps/{code}/health?environment=` | **內部介面**：應用層健康（worker 的正式部署用）。回 `AppHealth`：`code`、`environment`、`status`（`ok`／`not_deployed`／`error`）、`version_id`（應用指標）、`schema_ready`、`schema_version_id`、`schema_version`、`dsl_version`、`query_ok`（以請求角色讀 `schema_meta` 成功）、`error`、`checked_at` | 401、404 `APP_NOT_FOUND`、422 |
| POST | `/runtime/internal/apps/{code}/test-data/reset` | **內部介面**：重設測試資料（api 呼叫；只對測試環境） | 401、404 `APP_NOT_FOUND`、409 `APP_NOT_DEPLOYED` |
| GET | `/runtime/internal/apps/{code}/records/{entity}/{record_id}/current-approvers?environment=` | **內部介面**（P6-a2 #68，api 的收件人解析 `current_approver` 呼叫）：這筆記錄進行中的單、目前這一關還在等（`pending`）的核准人。回 `{code, environment, entity, record_id, instance_id, approver_ids}`；沒有進行中的單時 `instance_id: null`、`approver_ids: []`（不分辨記錄是否存在）。只回 id，姓名與 email 由 api 查。`environment` 只能是 `test`／`production`（QA 不提供） | 401、404（應用代碼不存在或不合法 `APP_NOT_FOUND`、該環境沒部署 `APP_NOT_DEPLOYED`、實體代碼格式不合法 `NOT_FOUND`）、422 |
| POST | `/runtime/internal/apps/{code}/reports/{report}/export` | **內部介面**（P6-e #66，api 的 `POST /api/v1/automation/reports/export` 呼叫）：body `{environment: "test"｜"production"（預設 production）, user_id, format: "xlsx"｜"pdf", from?, to?, range?, department_id?}`，**以 `user_id` 的身分**匯出（應用角色、報表的 `roles`、資料列範圍、逾時、大小上限都和使用者自己匯出相同），回應同對外的匯出 | 401、403（沒有應用角色 `APP_ACCESS_DENIED`、看不到報表或沒有實體 read `FORBIDDEN`）、404、413、422（使用者不存在或停用 `details[].code=user_inactive`、參數錯誤）、504 |
| GET | `/runtime/internal/apps/{code}/roles/{role}/members?environment=` | **內部介面**（P6-e #66，收件人解析的 `app_role` 規則）：擁有這個應用角色的啟用中使用者，`{user_ids, truncated}`（最多 500 人）。指派規則同簽核的 `role` 核准人；`environment` 預設 `production` | 401、404（應用不存在或沒部署、角色不在該環境的 DSL `NOT_FOUND`）、422 |
| POST | `/runtime/internal/qa/{code}/prepare` | **內部介面**（P5-b1 #75，worker 呼叫）：body `{run_id, version_id, fixtures}`。`DROP` 舊的 `app_<code>_qa` 與角色（`CASCADE`），重建（角色模型比照正式環境）並套用這一版 DSL（全新 schema，沒有 ADR-0015 的限制），在 Redis 登記這次的身分夾具（`QA_SESSION_TTL_SECONDS`）。`fixtures`：`departments: [{key, parent_key?, manager_user_key?, name?}]`、`users: [{key, department_key, app_roles: [...], name?, employee_no?, active?}]`（key 不可重複、引用要存在、部門樹不可有環；`app_roles` 必須是 DSL 宣告的角色）。回 `QaPrepareResult`：`code`、`schema_name`、`run_id`、`version_id`、`version`、`operations`、`departments`、`users`、`prepared_at` | 401、404（應用代碼不合法 `APP_NOT_FOUND`、版本不存在或不屬於這個應用 `NOT_FOUND`）、422（`DSL_INVALID`、夾具不合法 `VALIDATION_ERROR`）、500、503（Redis） |
| POST | `/runtime/internal/qa/{code}/execute` | **內部介面**：body `{user_key, method, path, body?}`（`method` 是 `GET`／`POST`／`PATCH`／`DELETE`；`path` 是應用 API 在 `/runtime/{test,prod}/apps/{code}` 之後的部分，可帶 query，例如 `/entities/work_request/records?page_size=100`）。以夾具中的合成使用者（id＝`uuid5(run_id, key)`）走和一般請求**完全相同**的處理管線（同一組 router：路由、驗證、應用角色解析、資料列範圍、簽核），只是資料庫用 `app_<code>_qa`、身分來源是夾具（不讀平台的 `users`、`departments`、`app_role_assignments`）。回 `{status_code, body}`（應用 API 自己的狀態碼與回應本文，HTTP 一律 200） | 401、404、409 `QA_NOT_PREPARED`（沒有 prepare、已過期或已 teardown）、422（`user_key` 不在夾具、`path` 格式不合法） |
| POST | `/runtime/internal/qa/{code}/teardown` | **內部介面**：刪除 QA schema、兩個角色與登記，回 `{code, dropped, kept}`。`QA_KEEP_SCHEMA=true` 時全部保留到下一次 prepare（`kept: true`，除錯用） | 401、404、500 |
| GET | `/runtime/internal/users/{user_id}/inbox?limit=50&environment=` | **內部介面**：使用者在所有已部署應用的待簽數與清單（api 的 `/me/inbox` 與 Dashboard 數字用；`limit` 0～200，0 只算數字；`environment` 預設 `test`），格式同 `GET /api/v1/me/inbox` 再加 `user_id`，回應有 `environment`（#84、P5-e1） | 401、422 |

**內部部署介面的環境規則**（P5-e1，ADR-0020）：`environment=test` 沿用 ADR-0015。`environment=production` 只做加法且永不 DROP：改型別、關聯實體、縮短長度、既有欄位改必填或唯一、新唯一索引遇到重複資料，一律擋下（空表也擋；`destructive[].suggestion` 只建議改用新欄位代碼，不提「重設測試資料」）；DSL 拿掉的實體、欄位、enum 選項、簽核狀態一律保留（記在 `plan.retained`，不做 DDL）；切回舊版的規則同測試環境；拿掉的索引照樣 `DROP INDEX`。正式環境的 schema 是 `app_<code>`，部署由 `app_<code>_owner` 執行 DDL，請求由請求角色 `app_<code>` 處理；重設測試資料只對測試環境。

**manifest**：環境由路徑前綴決定（見上），`env` 若有帶必須等於前綴的環境（否則 422 `VALIDATION_ERROR`）。處理順序：Bearer access token（api 簽發的 JWT）解不開 → 401 `UNAUTHORIZED`（沒帶 token「請先登入」、無效「登入已失效，請重新登入」，帶 `WWW-Authenticate: Bearer`）→ 找應用與該環境的版本（沒有這個應用 404 `APP_NOT_FOUND`「找不到這個應用」；測試環境沒有測試版本 404 `APP_NOT_DEPLOYED`「這個應用還沒有部署到測試環境」，正式環境沒有 `current_version_id` 404 `APP_NOT_DEPLOYED`「這個應用還沒有發布到正式環境」）→ 解析使用者的應用角色（使用者不存在或已停用 401；沒有任何角色 403 `APP_ACCESS_DENIED`「你沒有這個應用的使用權限」）。應用角色來源：直接指派、部門指派（可含下層）、平台角色指派，加上 DSL 宣告 `default: true` 的角色（所有啟用中的使用者都有）。

`data`：

```json
{
  "app": {"code": "...", "name": "...", "description": null},
  "environment": "test",
  "version": {"id": "...", "version": 3, "dsl_version": "1.0"},
  "user": {"id": "...", "name": "wang", "department": {"id": "...", "name": "資訊部"},
           "roles": [{"code": "applicant", "name": "申請人"}]},
  "menu": [
    {"type": "group", "name": "需求管理", "children": [{"type": "page", "name": "需求單", "page": "request_list"}]},
    {"type": "service_page", "name": "...", "service": "...", "page": "..."}
  ],
  "pages": ["DSL 原樣的 page 物件，只含看得到的"],
  "entities": [{"code": "...", "name": "...", "title_field": null, "soft_delete": true,
                "fields": ["DSL 原樣"], "system_fields": [{"code": "id", "type": "id"}],
                "actions": ["create", "read"], "scope": "own", "initial_state": "draft", "states": [],
                "transitions": [{"code": "...", "name": "...", "from": ["..."], "to": "..."}]}],
  "dashboards": ["只含看得到的 dashboard 頁引用到的 dashboard"]
}
```

可見性：`roles` 空陣列＝所有應用角色都看得到，否則要與使用者角色有交集。選單項目要本身通過**且**指到的頁面看得到才顯示（`service_page` 只看本身的 `roles`）；群組要本身通過且至少有一個看得到的子項。`actions` 是使用者各角色在該實體權限的聯集（依 create／read／update／delete 排序）、`scope` 取最寬（`all` > `department_tree` > `department` > `own`），沒有權限時 `actions: []`、`scope: null`；`transitions` 只列使用者角色可用的；`system_fields` 不含 `deleted_at`。`user.name` 是使用者的 `username`（平台沒有姓名欄位）、`user.department` 是目前的部門（查不到為 `null`）；每個實體的 `initial_state` 是簽核流程的初始狀態（沒有簽核流程為 `null`）。`scope` 只用來顯示，實際的資料列範圍規則見下。

### 實體記錄與名錄（#83）

前綴 `/runtime/apps/{code}`（也可換成 `/runtime/prod/apps/{code}`、`/runtime/test/apps/{code}`；環境由前綴決定，`?env=` 可省略，有帶必須等於前綴的環境，否則 422），全部要 Bearer access token；記錄的六個端點也接受 API 金鑰（見上方「用金鑰呼叫資料 API」，P6-d2 #67）。**錯誤順序**：401（token）→ 404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED` → 403 `APP_ACCESS_DENIED`（沒有任何應用角色）→ 404 `NOT_FOUND`「找不到這個資料類型」（實體不存在）→ 403 `FORBIDDEN`（對這個實體沒有 read；新增是沒有 create）→ 404 `NOT_FOUND`「找不到這筆資料」（記錄不存在、已刪除、不在讀取範圍內，**三種情況回應完全相同**；`{id}` 不是合法 UUID 也是 404，不是 422）→ 403 `FORBIDDEN`（看得到，但不在 update／delete 的範圍內，或根本沒有那個動作）→ 409 `RECORD_NOT_EDITABLE`（實體有簽核流程且記錄目前的狀態不是 `editable: true`；PATCH 與 DELETE 都適用，沒有簽核流程的實體不受限）→ 422 `VALIDATION_ERROR`。名錄只需要有任何應用角色。**例外（#84）**：明細與 `/history` 對「這筆記錄的核准人」開放，即使他沒有 read、記錄不在讀取範圍內、或在這個應用沒有任何角色（沒有角色又不是核准人時才回 403 `APP_ACCESS_DENIED`），見下方「簽核引擎」。

**Record**（列表、明細、新增、修改都回這個格式）：

```json
{
  "id": "uuid",
  "values": {
    "title": "…", "estimated_hours": "12.5", "progress": 0, "expected_date": "2027-01-10",
    "closed_at": null, "assignee": "uuid", "state": "draft",
    "created_by": "uuid", "created_department_id": "uuid",
    "created_at": "2026-12-26T03:00:00+00:00", "updated_at": "2026-12-26T03:00:00+00:00"
  },
  "display": {"assignee": "wang", "created_by": "lee", "created_department_id": "資訊部"},
  "actions": ["update", "delete"]
}
```

- `values`：DSL 宣告的**全部**自訂欄位，加上系統欄位 `state`、`created_by`、`created_department_id`、`created_at`、`updated_at`（不含 `id`、`deleted_at`）。型別：string／text／enum／state → 字串；integer → 數字；**decimal → 字串**（依 `scale` 補齊小數位，例如 scale 1 → `"12.5"`、`"3.0"`；沒寫 `scale` 為 2）；boolean → bool；date → `YYYY-MM-DD`；datetime → ISO 8601 UTC（`...+00:00`）；reference／user／department → uuid 字串；沒有值 → `null`。
- `display`：只有 user、department、reference 欄位與 `created_by`、`created_department_id` 會出現。user 與 `created_by` 是 `username`、department 是部門名稱；reference 是被參照記錄的 `title_field`。**查不到或無權檢視時為 `null`**（欄位有值但 `display` 是 `null`，前端顯示「無法檢視」）：reference 的被參照記錄已刪除、不在使用者對被參照實體的讀取範圍內、使用者對被參照實體沒有 read、被參照實體沒有 `title_field`，都是 `null`。
- `actions`：使用者對**這筆**記錄能做的動作（只會有 `update`、`delete`），已考慮資料列範圍與「不可編輯狀態」。

**列表查詢參數**：

| 參數 | 說明 |
|---|---|
| `list_page` | 選填，list 頁代碼。必須是使用者看得到的 list 頁，而且 `entity` 等於路徑上的實體，否則 422（`details: [{field: "list_page", code: "invalid_value"}]`） |
| `filter[<field>]=v` | 相等；同一欄位可重複，多個值是 `IN` |
| `filter[<field>][gte]=v`、`[lte]=v` | 範圍，只給 integer、decimal、date、datetime（含 `created_at`、`updated_at`） |
| `filter[<field>][contains]=v` | 包含（不分大小寫），只給 string、text；`%`、`_`、`\` 會跳脫 |
| `sort=<field>`／`sort=-<field>` | 一次只能一個欄位；一律再加上 `id` 當第二排序 |
| `q` | 先 `strip()`，空字串視為沒帶；長度上限 200；對搜尋欄位做不分大小寫的包含比對，各欄位之間 OR |
| `page`（≥ 1）、`page_size`（1 到 100） | 超出範圍 422 |

**白名單**（使用者給的名稱只拿來在白名單裡查找，絕不會進到 SQL 識別字）：

| | 有 `list_page` | 沒有 `list_page`（給 reference 選擇器用） |
|---|---|---|
| 可篩選欄位 | `page.filters` | 實體所有自訂欄位與系統欄位（不含 `id`、`deleted_at`；沒有簽核流程的實體不含 `state`） |
| 可排序欄位 | `page.columns` ∪ `{default_sort.field}` | 同上 |
| `q` 搜尋 | `page.search_fields`；清單是空的又帶了 `q` → 422 | 只搜 `title_field`；實體沒有 `title_field` 又帶了 `q` → 422 |
| 預設排序 | `page.default_sort`，沒有就 `created_at desc` | `created_at desc` |
| 預設每頁筆數 | `page.page_size`，沒有就 20 | 20 |

篩選值：boolean 只接受 `true`／`false`；enum 與 `state` 必須是選項或狀態代碼；uuid 型別必須是合法 UUID；日期是 `YYYY-MM-DD`；datetime 必須帶時區（`Z` 或 `+08:00`）。**不合法的輸入一律 422，不會是 500**：欄位不在白名單、`filter[...]` 的 key 格式不對（例如 `filter[title;drop]`、`filter[a][b][c]`）→ `unknown_field`；運算子不合法或不適用於該型別 → `invalid_operator`；值不合法、`q` 太長、單一值的參數重複 → `invalid_value`。`details` 是 `[{field, code, message}]`，`field` 是原始參數名（截到 100 字）。未知的查詢參數（`env`、`list_page`、`q`、`sort`、`page`、`page_size`、`filter[...]` 以外）一律忽略。列表一律只含 `deleted_at IS NULL` 且在讀取範圍內的記錄。

**寫入**：body 必須是 JSON object。系統欄位（`id`、`created_by`、`created_department_id`、`created_at`、`updated_at`、`deleted_at`）、`state` 與 DSL 沒宣告的欄位會被拒絕（`not_allowed`／`unknown_field`），不會默默忽略。新增時 `created_by` 是 token 使用者、`created_department_id` 是使用者目前的部門、`state` 是簽核流程的 `initial_state`（沒有簽核流程為 `null`）；即使使用者沒有 read 權限，新增仍回 201 加上剛建立的記錄。修改用 PATCH，只驗證與寫入有帶的欄位；值都沒變就不寫入、不寫異動紀錄、`updated_at` 不變。驗證失敗回 422 `VALIDATION_ERROR`，`details` 逐欄列出 `{field, code, message}`（一次回報所有錯誤），`code` 與判斷規則見 [APPLICATION_DSL.md](APPLICATION_DSL.md)「寫入時的驗證」：`unknown_field`、`not_allowed`、`required`、`invalid_type`、`too_short`、`too_long`、`out_of_range`、`scale`、`pattern`、`invalid_option`、`user_inactive`、`department_not_found`、`reference_not_found`、`unique`；body 不是 JSON object 時 `field` 是 `_record`、`code` 是 `invalid_type`。DELETE 回 `{id, deleted_at}`（軟刪除是刪除時間，硬刪除為 `null`）。寫入、檢查與異動紀錄在同一個資料庫交易內完成。

**HistoryEntry**（`GET .../history`，由舊到新；已刪除的記錄 404）：

```json
{
  "id": 12, "action": "create",
  "actor": {"id": "uuid", "name": "lee"},
  "from_state": null, "to_state": "draft",
  "changes": [{"field": "title", "from": null, "to": "…", "from_display": null, "to_display": null}],
  "comment": null, "transition": null, "step": null,
  "created_at": "2026-12-26T03:00:00+00:00"
}
```

`action` 是 `create`／`update`／`delete`，簽核引擎（#84）另外寫 `transition`（沒有簽核步驟的 transition）、`submit`（送簽）、`approve`、`reject`；這四種的 `transition` 是 `{code, name}`，`approve`／`reject` 另有 `step: {code, name}`（DSL 已經沒有該代碼時 `name` 用代碼），其他為 `null`。`comment` 是執行 transition 或簽核時填的意見。`actor` 為 `null` 表示系統；`changes` 依 DSL 欄位順序，`from`／`to` 是 `values` 的 JSON 格式（建立時列所有非 null 的自訂欄位、修改時只列有變的、刪除時是空陣列）；user、department 欄位的 `from_display`／`to_display` 是名稱，reference 欄位遵守讀取範圍（範圍外為 `null`），其他型別都是 `null`。

**名錄**（只給 user、department 欄位的選擇器用，回傳欄位刻意很少）：`GET /directory/users?q=&department_id=&limit=` 回 `[{id, name, employee_no, department: {id, name}}]`（`name` 就是 `username`，**不回 email、狀態**；只含啟用中的使用者；`q` 比對 `username` 與 `employee_no`、不分大小寫、`%`／`_` 跳脫、先 `strip()`；`department_id` 不是 UUID 422；`limit` 預設 20、上限 50、超出 422；依 `username` 排序）。`GET /directory/departments` 回 `[{id, name, parent_id, depth}]`，依階層深度優先排序（同層依名稱）。

### 簽核引擎、我的待簽、應用 Dashboard（#84）

依 ADR-0011，簽核在 runtime 內執行。語法見 [APPLICATION_DSL.md](APPLICATION_DSL.md)「approvals（簽核）」與「簽核引擎的執行規則」。所有寫入（記錄欄位、`state`、`approval_instances`／`approval_steps`、`record_history`、應用事件）在**同一個應用交易**內完成，任何錯誤整筆 rollback（事件一起消失）。前綴、`?env=test`、Bearer token 同上。

**執行 transition**：`POST .../records/{id}/transitions/{transition}`，body（可以沒有 body）：

```json
{"comment": "請核准", "values": {"assignee": "uuid"}}
```

- `values` 只能是 transition 的 `fields`：DSL 其他自訂欄位 `not_allowed`（「這個動作不能修改這個欄位」）、系統欄位與 `state` `not_allowed`、沒有的欄位 `unknown_field`；值的驗證同 PATCH（`invalid_type`、`user_inactive`、`reference_not_found`、`unique`…）。`fields[].required: true` 是**執行後必須有值**（body 帶的或記錄原本就有的）。`set_fields` 在執行當下自動寫入（`now`、`current_user`…），蓋過 body 的同一欄位。
- `comment`：字串，最多 2000 字；空白視為沒填。`require_comment: true` 時必填（`comment` `required`）。
- 錯誤順序：401 → 404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED` → 403 `APP_ACCESS_DENIED` → 404「找不到這個資料類型」→ 404「找不到這個動作」（transition 不存在或實體沒有簽核流程）→ 403（對實體沒有 read）→ 404「找不到這筆資料」（不存在、已刪除、不在讀取範圍、id 不合法）→ 403「你沒有執行「X」的權限」（沒有 transition 的 `roles` 裡的角色，或記錄不在**這些角色**的讀取範圍內）→ 409 `INVALID_TRANSITION`（已有進行中的簽核；目前狀態不在 `from`，訊息帶狀態名稱；`condition` 不成立）→ 422 `VALIDATION_ERROR`（`details: [{field, code, message}]`；body 不是物件時 `field` 是 `_record`）→ 422 `APPROVER_UNRESOLVED`（送出當下解析不到核准人；`message` 說明原因，`details: [{step, group, type, message}]`，`group` 是 `approvers[]` 的索引）。
- 有 `steps` 的 transition：建立 `approval_instances`（`in_progress`），每一關每位核准人一列 `approval_steps`；第一個條件成立的步驟是 `pending`、之後的是 `waiting`；記錄的 `state` 變成第一關的 `state`。所有步驟的條件都不成立時，簽核直接完成（instance `approved`），記錄進入 `to`。
- 沒有 `steps` 的 transition：直接進入 `to`。

**核准、退回**：`POST .../records/{id}/approval/approve`、`.../approval/reject`，body `{"comment": "..."}`（退回必填；不能帶 `values`，`not_allowed`）。

- 錯誤順序：401 → 404／403 應用 → 404 實體不存在、實體沒有簽核流程 → 403 `APP_ACCESS_DENIED`（沒有應用角色而且不是這筆的核准人）→ 403（沒有 read 而且不是核准人）→ 404（看不到這筆而且不是核准人）→ 409 `INVALID_TRANSITION`「這筆資料目前沒有進行中的簽核」→ 403「你不是這一關的核准人」→ 409 `INVALID_TRANSITION`「這一關你已經簽核過，或已經不需要你簽核」→ 422（退回沒填意見）→ 409 `APPROVER_INACTIVE`（`all` 模式下，其他還沒簽的群所有核准人都已停用：這一關不可能全部同意，**不寫入任何東西**；`message` 列出停用的人，`details: [{step, group, approver_ids}]`。仍可退回，申請人重新送出時會重新解析核准人）。
- 規則：同一群任一人簽就代表整群（同群其他人變 `skipped`）；`all` 要每一群都同意、任一群退回就退回；`any` 任一群同意就通過、全部群都退回才退回。這一關通過 → 下一關的列變 `pending`（`state` 變成下一關的 `state`），沒有下一關 → instance `approved`、記錄進入 transition 的 `to`。退回 → instance `rejected`、還沒簽的列都變 `cancelled`、記錄回到 `reject_to`（之後重新送出是一張新的 instance，舊的保留在簽核鏈）。同一位核准人同時在這一關的多個群時，一次決定套用到他所有的群。
- **核准人的檢視權**：被指派簽核某筆記錄的人（任何一張 instance、任何一關），即使不在讀取範圍內、甚至在這個應用沒有角色，也可以 `GET` 明細、`/history`、`/approvals` 與核准／退回。這些端點對沒有角色的人不先回 `APP_ACCESS_DENIED`，而是確認不是核准人之後才回。

執行 transition 與核准／退回都回 `{record: Record, approvals: ApprovalView}`。`record` 不加讀取範圍（核准人或發動者事後不一定看得到），`record.actions` 是**呼叫者**對這筆的動作。

**ApprovalView**（`GET .../records/{id}/approvals`；明細頁用，可見性同明細）：

```json
{
  "record_id": "uuid", "entity": "work_request",
  "state": {"code": "pending_manager", "name": "待主管核准", "editable": false, "final": false},
  "transitions": [
    {"code": "assign", "name": "指派", "to": {"code": "assigned", "name": "已指派", "editable": false, "final": false},
     "require_comment": false, "has_approval": false,
     "fields": [{"field": "assignee", "name": "處理人員", "required": true}]}
  ],
  "approval_actions": ["approve", "reject"],
  "current_instance_id": "uuid",
  "instances": [
    {"id": "uuid", "transition": {"code": "submit", "name": "送出"}, "status": "in_progress",
     "from_state": {"code": "draft", "...": "同 state"}, "target_state": {"code": "pending_assignment", "...": ""},
     "reject_to": {"code": "returned", "...": ""},
     "requested_by": {"id": "uuid", "name": "lee", "active": true},
     "created_at": "...", "completed_at": null, "current_step": "manager_approval",
     "steps": [
       {"code": "manager_approval", "name": "主管核准", "state": "pending_manager", "seq": 0, "mode": "any",
        "status": "pending", "skipped_reason": null, "activated_at": "...",
        "groups": [{"index": 0, "type": "department_manager", "status": "pending",
                    "approvers": [{"user": {"id": "uuid", "name": "wang", "active": true},
                                   "status": "pending", "comment": null, "acted_at": null}]}]},
       {"code": "it_review", "name": "資訊部評估", "state": "pending_it_review", "seq": 1, "mode": "any",
        "status": "skipped", "skipped_reason": "condition", "activated_at": null, "groups": []}
     ]}
  ]
}
```

- `state`：記錄目前的狀態（NULL 視為 `initial_state`）；沒有簽核流程的實體是 `null`，其他欄位是空的。
- `transitions`：**我現在能執行**的 transition（角色在 `roles` 裡、記錄在這些角色的讀取範圍內、目前狀態在 `from`、沒有進行中的簽核、`condition` 成立），前端只顯示這些按鈕；`fields` 是對話框要填的欄位（依 DSL 順序，`name` 是欄位名稱），`require_comment` 決定意見是否必填，`has_approval` 表示執行後會進入簽核。
- `approval_actions`：我是目前這一關、還沒簽的核准人時是 `["approve", "reject"]`，否則 `[]`。退回一律必填意見。
- `instances`：這筆記錄所有簽核（新到舊），包含已退回的。`status`：`in_progress`、`approved`、`rejected`。`current_step` 只有 `in_progress` 時有值。
- `steps[].status`：`waiting`（還沒輪到）、`pending`、`approved`、`rejected`、`cancelled`（單被退回時還沒輪到）、`skipped`（送出時條件不成立，`skipped_reason: "condition"`，`groups: []`）。`seq` 是 DSL `steps` 的索引。
- `groups[].status` 與 `approvers[].status`：`waiting`、`pending`、`approved`、`rejected`、`skipped`（同群有人簽了、或這一關已經有結果，不需要他簽）、`cancelled`。`type` 是 `approvers[].type`。`user.active: false` 表示核准人已停用（前端標示「已停用」）；查不到的使用者 `name` 是「（已刪除的使用者）」。
- 時間一律 ISO 8601 UTC。

**InboxItem**（`GET /runtime/apps/{code}/inbox`；跨應用版本見 `/api/v1/me/inbox`，多一個 `app`）：

```json
{"instance_id": "uuid", "entity": {"code": "work_request", "name": "需求單"}, "detail_page": "request_detail",
 "record_id": "uuid",
 "title": "新增報表", "state": {"code": "pending_manager", "name": "待主管核准"},
 "transition": {"code": "submit", "name": "送出"}, "step": {"code": "manager_approval", "name": "主管核准"},
 "requested_by": {"id": "uuid", "name": "lee"}, "requested_department": {"id": "uuid", "name": "資訊部"},
 "submitted_at": "...", "pending_since": "..."}
```

只列 `approval_steps.status = pending`、我是核准人、instance 還在簽核中、而且就是目前這一關的項目；同一張單只列一次。`detail_page` 是該實體在 DSL 裡第一個 `type: "detail"` 頁的代碼（前端直接用它開明細頁，不必用實體代碼拼網址；實體沒有 detail 頁為 `null`）。`title` 是 `title_field` 的值（文字；沒有 `title_field` 為 `null`）。`pending_since` 是輪到這一關的時間，排序依它舊到新。沒有應用角色的人也可以呼叫（只會看到自己被指派的）。

**DashboardData**（`GET /runtime/apps/{code}/dashboards/{dashboard}`）：

```json
{"code": "overview", "name": "需求總覽", "generated_at": "...",
 "widgets": [
   {"code": "closed_this_month", "type": "count", "title": "本月結案數", "entity": "work_request", "value": 3},
   {"code": "hours", "type": "sum", "title": "工時", "entity": "work_request", "field": "estimated_hours", "value": "15.5"},
   {"code": "by_state", "type": "group_by", "title": "各狀態件數", "entity": "work_request",
    "group_by": "state", "aggregate": "count", "field": null,
    "groups": [{"key": "draft", "label": "草稿", "value": 2}, {"key": null, "label": "（未填）", "value": 1}]}
 ]}
```

- 只能查**看得到的 dashboard 頁**引用的 Dashboard：不存在 404 `NOT_FOUND`、看不到 403 `FORBIDDEN`。
- 每個 widget 套用使用者對該實體的讀取範圍（和列表同一套聯集規則），不算軟刪除的記錄；對實體沒有 read 一律 0。沒有資料時 `count` 是 0、`sum` 是 0（decimal 是 `"0.0"` 這種字串）。
- `value`：count 與 integer 加總是數字，decimal 加總是字串（依 `scale` 補齊，同 Record）。
- `groups`：enum、`state`、boolean 列出全部選項（沒資料的是 0，依 DSL 順序；boolean 是 `true`「是」、`false`「否」）；user、department、reference 只列有資料的群，依數值大到小，`key` 是 id、`label` 是名稱（user 是 username、department 是部門名稱、reference 是 `title_field`，不在讀取範圍內為 `null`）。值是 null 的群排最後，`key: null`、`label: "（未填）"`。
- 條件的 `within` 以 Asia/Taipei 的日曆計算（`this_week` 從週一開始）。

### 報表（P6-e #66）

DSL 的 `reports`（語法見 [APPLICATION_DSL.md](APPLICATION_DSL.md)「reports」）。後端 `jb_one_runtime/api/reports.py`、`reports/`（`query`、`params`、`export`），型別 `packages/shared-types/src/runtime.ts` 的 `RuntimeReport*`。只接受使用者的 Bearer access token（**不接受 API 金鑰**：金鑰沒有應用角色，無法判斷報表的 `roles`）。

**錯誤順序**：401 → 404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED` → 403 `APP_ACCESS_DENIED`（沒有任何應用角色）→ 404 `NOT_FOUND`「找不到這份報表」→ 403 `FORBIDDEN`「你沒有檢視這份報表的權限」（報表的 `roles` 與使用者角色沒有交集）→ 422 `VALIDATION_ERROR`（參數）→ 403 `FORBIDDEN`（對報表實體沒有 read；不回空結果，避免誤以為沒有資料）→ 504 `REPORT_TIMEOUT`（查詢超過 `RUNTIME_REPORT_STATEMENT_TIMEOUT_MS`）→ 匯出另有 413 `REPORT_TOO_LARGE`（檔案超過 `RUNTIME_REPORT_EXPORT_MAX_BYTES`）。

**參數**（都選填；不合法一律 422，`details[].field` 是參數名稱）：

| 參數 | 說明 |
|---|---|
| `from`、`to` | `YYYY-MM-DD`，**含頭含尾**，以 Asia/Taipei 的日曆解讀（datetime 欄位換成 `[from 00:00, to+1 00:00)` 的 UTC 區間）；只給一邊是開放區間；`from` 晚於 `to` 422 |
| `range` | `today`、`this_week`（週一起）、`this_month`、`this_year`、`last_7_days`、`last_30_days`（含今天）、`last_week`、`last_month`、`last_year`，或 `all`（不限日期，用來覆蓋 DSL 的 `default_range`）；不能和 `from`／`to` 一起給 |
| `department_id` | 部門 UUID，篩選 `parameters.department_field`，**包含所有下層部門**；部門不存在 422。只會縮小範圍，不會放寬資料列範圍 |
| `page`、`page_size` | 只有查詢有（匯出不分頁）。`page_size` 1～1000，預設 100 |
| `format` | 只有匯出有，`xlsx` 或 `pdf`，必填 |

報表沒有 `date_field` 卻帶了 `from`／`to`／`range`、沒有 `department_field` 卻帶了 `department_id`：422 `unknown_field`。三個日期參數都沒帶時套 DSL 的 `default_range`。

**筆數上限**：最多 `min(DSL max_rows（預設 1000）, RUNTIME_REPORT_MAX_ROWS)` 列（統計報表是分組數、明細報表是記錄數），超過的不回傳、`meta.truncated: true`、`meta.total` 等於上限；分頁只在上限之內分。匯出回應的 `X-Report-Rows`、`X-Report-Truncated` 是同樣的資訊，檔案開頭也會註明。

**ReportData**（`GET /runtime/apps/{code}/reports/{report}`）：

```json
{"code": "requests_by_department", "name": "各部門需求統計", "description": "…",
 "entity": {"code": "work_request", "name": "需求單"},
 "kind": "aggregate",
 "chart": {"type": "bar", "measure": "total", "category": "created_department_id", "series": null},
 "parameters": {"date_field": "created_at", "department_field": "created_department_id",
                "default_range": "this_month", "from": "2026-12-01", "to": "2026-12-31",
                "range": "this_month", "department": null},
 "columns": [
   {"key": "created_department_id", "label": "建立部門", "kind": "group", "type": "department"},
   {"key": "total", "label": "件數", "kind": "measure", "type": "integer", "aggregate": "count", "field": null},
   {"key": "hours", "label": "預估工時合計", "kind": "measure", "type": "decimal", "aggregate": "sum",
    "field": "estimated_hours", "scale": 1}
 ],
 "rows": [[{"value": "uuid", "label": "資訊部"}, {"value": 12, "label": null}, {"value": "80.5", "label": null}]],
 "generated_at": "..."}
```

- `kind`：`aggregate`（`group_by`＋`measures`）或 `detail`（`columns`，`columns[].kind` 是 `field`）。`chart.measure` 預設第一個 measure；`category` 是第一個分組欄位，`series` 是第二個（只有 bar／line）。
- `rows` 與 `columns` 依序對齊，每格 `{value, label}`：`value` 是和 Record 相同格式的 JSON 值（decimal 是依 `scale` 補齊的字串、datetime 是 UTC、日期分組是期間起日 `YYYY-MM-DD`）；`label` 是顯示文字——enum／state 是選項名稱、boolean「是／否」、user 是 username、department 是部門名稱、reference 是被參照記錄的 `title_field`（不在讀取範圍內為 `null`）、日期分組是期間（`2026`、`2026-12`、`2026-12-28 當週`、`2026-12-28`）、分組值是 null 的群是「（未填）」；其他型別是 `null`，由前端依 `type` 格式化。
- 量值：count 是整數；sum 依欄位型別（decimal 是字串），沒有資料是 0；avg 是 decimal 字串（四捨五入到欄位的 `scale`，integer 欄位是 2 位）；min／max 同欄位型別，沒有資料是 `null`。
- 排序：DSL 的 `sort`，再依分組欄位遞增（enum、state 依 DSL 的選項順序；null 排最後）；明細報表沒有 `sort` 時依 `created_at` 遞減，最後一律加 `id`。

**匯出**：`Content-Type` 是 `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` 或 `application/pdf`；`Content-Disposition: attachment; filename="<報表代碼>_<YYYYMMDD>.xlsx"; filename*=UTF-8''<報表名稱>_<YYYYMMDD>.xlsx`（日期是 Asia/Taipei）；`Cache-Control: no-store`；CORS 會 expose `Content-Disposition`、`X-Report-Rows`、`X-Report-Truncated`。檔案開頭是報表名稱、日期區間、部門、產生時間與截斷提示，接著是表頭與資料。Excel 的數字是數值格、日期是日期格（datetime 換成 Asia/Taipei），其他一律是文字格（`=` 開頭的值不會變成公式）。PDF 只有表格（A4，超過 6 欄改橫式、表頭每頁重複），中文字型見 OPERATIONS「報表」。

**Dashboard 的報表 widget**：`DashboardData.widgets` 裡 `type: "report"` 的項目只回 `{code, type, title, report}`，前端另外呼叫報表 API（各自套用報表的 `roles` 與上述限制）。**manifest** 多一個 `reports`：使用者能看的報表定義（報表的 `roles` 與使用者角色有交集或沒寫），DSL 原樣。

**應用事件**（P6-a2 #68，ADR-0021）：資料 CRUD、transition 與簽核在**同一個應用交易**裡寫進平台的 `event_outbox`（runtime 在交易內暫時回到登入角色 `runtime` 寫入，權限只有這張表的 INSERT，見 `SECURITY.md`），由 event-dispatcher 以 HMAC 簽章送到 n8n（ADR-0019），訂閱的 active 自動化流程各有一筆副本。測試與正式環境都會送出（payload 帶 `environment`，流程自己決定要不要處理測試環境）；**QA 環境只寫 QA schema 自己的 `outbox` 表，不送出**。測試與正式 schema 的 `outbox` 表自 #68 起不再寫入（保留不 DROP）。同一個交易的多筆事件 `occurred_at` 依序各加 1 微秒，n8n 收到的順序與發生順序一致。

| `event_type` | 什麼時候 | 觸發者（envelope 的 `actor_user_id`） | payload 額外欄位 |
|---|---|---|---|
| `record.created` | 新增記錄 | 新增的人 | — |
| `record.updated` | 修改記錄（欄位真的有變時才發） | 修改的人 | `changed_fields`（改了哪些欄位代碼，**不含值**） |
| `record.deleted` | 刪除記錄（軟刪除或硬刪除） | 刪除的人 | — |
| `record.transitioned` | 沒有簽核步驟的 transition | 執行的人 | — |
| `record.closed` | 記錄進入 `final: true` 的狀態 | 執行的人 | — |
| `approval.submitted` | 送簽（有步驟的 transition） | 送出的人 | `current_approver_ids` 是第一關的核准人 |
| `approval.approved` | 某位核准人核准 | 核准人 | `step_completed`（這一關是否因此完成） |
| `approval.rejected` | 某位核准人退回 | 退回的人 | `step_rejected`（這一關是否因此退回） |
| `approval.returned` | 這張單被退回，記錄回到 `reject_to` 等申請人補件 | 退回的人 | — |
| `approval.completed` | 一張 instance 全部通過，記錄進入 `to` | 最後核准的人（送出時全部步驟都跳過則是送出的人） | — |
| `approval.overdue` | 目前這一關等待超過 `APPROVAL_OVERDUE_HOURS`（runtime 背景任務每 `APPROVAL_OVERDUE_SCAN_INTERVAL_SECONDS` 掃一次；同一關只提醒一次，換關重新計時；QA 不提醒） | 無（NULL） | `pending_since`（輪到這一關的時間）、`overdue_hours`；`current_approver_ids` 是還沒簽、已逾期的核准人 |

共同欄位（envelope 的 `data`）：`application`（`id`、`code`、`name`）、`environment`（`test`／`production`）、`entity`（`code`、`name`）、`record_id`、`title`（`title_field` 的值）、`detail_page`（前端明細頁代碼，沒有為 null）、`applicant_id`（申請人：簽核事件是送出這張單的人，資料事件是記錄的建立者）、`current_approver_ids`（事件發生後目前這一關還在等的核准人，排序、不重複；沒有進行中的單為 `[]`）、`transition`／`from_state`／`to_state`／`step`（`{code, name}` 或 null）、`instance_id`。**不放 `title` 以外的欄位值**（DSL 1.0 沒有欄位分級，一律最嚴格；ADR-0021），也不放姓名、email 等個資，使用者一律用 id。envelope 的 `project_id` 是應用所屬的 Project。

**內部介面**一律要 `Authorization: Bearer <RUNTIME_INTERNAL_SECRET>`（常數時間比對）；沒帶、不符、runtime 沒有設定密鑰一律 401（使用者的登入 token 也是 401）。**不可經反向代理對外**，見 `SECURITY.md`。部署（`/runtime/internal/deployments`）回 `DeployResult`：`status`（`applied`／`noop`／`planned`／`rejected`）、`app_version_id`、`from_app_version_id`、`is_rollback`、`operations`、`destructive`、`retained`、`applied_at`；版本不存在或不屬於該應用 404 `NOT_FOUND`；DSL 驗證不過 422 `DSL_INVALID`；資料庫錯誤 500（整個交易 rollback）。`dry_run: true` 只回計畫（`planned`），不改任何東西。

## 程式碼服務與建置（`/api/v1`，P4-c #51）

後端 `api/v1/code_services.py`、`services/code_services.py`、`services/code_service_builds.py`，建置在 sandbox-worker 執行（`apps/worker/jb_one_worker/builds.py`），型別 `packages/shared-types/src/code-services.ts`。說明見 [CODE_SERVICES.md](CODE_SERVICES.md)「建置與品質檢查」。

**權限**：讀取沿用 Application 的可見性（Project 成員或 `applications.read`；兩個權限碼都沒有 403、看不到 404，服務或建置不存在也一律 404）。觸發建置、重試、同步服務清單、對 PR 留意見要 `can_manage`（Project owner 或 `applications.manage`），看得到但不能管理 403；已封存的專案或服務 409。#40 的 `code_services.read`／`.manage` 已併入 `applications.read`／`.manage`。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/applications/{id}/services` | 服務列表（依名稱）：`id`、`name`、`kind`（api／page）、`purpose`、`status`（active／archived）、`current_build`（最近一次建置摘要）、`can_manage` | 401、403、404 |
| POST | `/applications/{id}/services/sync` | `{branch?: "main"}`：讀該分支的 `jb-one.manifest.json`（`validate_manifest`），新增或更新服務；manifest 沒列的服務不動。回服務列表。稽核 `code_service.sync` | 401、403、404、409（repo 未建立）、422（找不到或不合格的 manifest）、503 |
| GET | `/services/{id}` | 單一服務（同列表一筆） | 401、403、404 |
| GET | `/services/{id}/builds` | 建置歷史（新到舊），`page`、`page_size`（≤100）；每筆 `trigger`、`git_branch`、`git_commit`、`pr_number`、`status`、`attempt`、`image_digest`、`duration_ms`、`error_code`、`error_message`、`failed_checks`、`task_id`、`retry_of`、`triggered_by`、時間 | 401、403、404 |
| POST | `/services/{id}/builds` | `{branch}`：手動建置該分支目前的 head（`trigger=manual`，用 Gitea 管理 client 解析 commit）。回 **202** 建置詳情（`status=queued`，佇列處理後經 SSE 推進度）。稽核 `code_service.build.trigger` | 401、403、404、409、422（分支不存在或名稱不合法）、503（Gitea 未設定 `GIT_NOT_CONFIGURED`、Gitea 不可用、佇列無法使用，後者建置記為 failed `QUEUE_UNAVAILABLE`） |
| GET | `/builds/{id}` | 建置詳情：摘要欄位＋`service_name`、`application_id`、`checks`（每項 `name`、`label`、`status` passed／failed／skipped／error〔工具無法執行，P5-c #74〕、`summary`、`details`、`duration_ms`）、`has_log`、`can_manage` | 401、403、404 |
| GET | `/builds/{id}/log` | `{build_id, available, content, size, truncated}`：日誌已遮掉秘密；超過 `BUILD_LOG_TAIL_BYTES`（預設 512 KB）只回結尾 | 401、403、404 |
| GET | `/builds/{id}/diff` | `{source, pr_number, base, head, files_changed, diff, truncated}`：有 PR 時 `source=pull_request`（`GitClient.get_diff`）；沒有 PR 時 `source=branch`，比較這次的 commit 與 main 目前內容（`get_tree`＋`read_file`，unified diff）。最多 300 個檔案、2 MB | 401、403、404、409、503 |
| POST | `/services/{id}/pull-requests/{number}/comments` | `{body}`（1～4000 字）：對 AI 開的 PR 留意見（#53）。意見先留言到 Gitea 的 PR，再寫進該服務程式碼階段子任務的 `input.revisions`；該階段、建置與檢查階段（以及其他 failed 的程式碼階段）改回 queued、父任務回 queued 並交給 worker：Agent 依意見產生新 commit、重跑建置與檢查（含自動修正），通過後再次停在待合併。任務必須是「建置通過、待合併」或 failed。回 **202** `{service_id, pr_number, task_id, stage, revision_id, gitea_comment_id, task_status}`。稽核 `code_service.pr_comment` | 401、403、404（不是 AI 任務開的 PR）、409（任務正在執行或已結束、專案已封存）、422、503（Gitea 不可用或未設定） |
| POST | `/builds/{id}/retry` | 重建同一個 commit（`attempt+1`、`retry_of`＝原建置）。`failed`，或超過 2 小時還沒結束的建置（sandbox-worker 中途當掉留下的，先標成 failed `STALE_BUILD`）可以重試，其他 409。回 **202** 新建置。稽核 `code_service.build.retry` | 401、403、404、409、503 |

**狀態機**：`queued → building → checking → passed | failed`（`queued`、`building` 也可以直接 `failed`）。超過 `SANDBOX_MAX_CONCURRENT_BUILDS`（預設 2）時維持 `queued`，名額空出來依建立時間派送。任一檢查失敗整次 `failed`（`error_code=CHECKS_FAILED`、`failed_checks` 列出未通過的檢查）；結果同時以 Gitea 狀態檢查（context `GITEA_REQUIRED_STATUS_CONTEXT`）回報到該 commit：開始 `pending`、通過 `success`、檢查失敗 `failure`、Sandbox 本身不可用 `error`。

## 資安掃描閘門（`/api/v1`，P5-c #74）

後端 `api/v1/security.py`、`services/security.py`（查詢與管理）、`services/security_gate.py`（建置時的門檻與例外判定），型別 `packages/shared-types/src/security.ts`。說明見 [CODE_SERVICES.md](CODE_SERVICES.md)「資安掃描」。

**權限**：讀取不新增權限碼——findings 與最近掃描沿用 Application 的可見性（Project 成員或 `applications.read`；兩個權限碼都沒有 403、看不到的應用或建置 404，沿用 #51 的規則），門檻登入即可讀。門檻與例外的異動需要 `security.manage`（System Admin、IT Admin），沒有回 403。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/builds/{id}/findings` | 這次建置的全部 finding（含被例外蓋掉的），嚴重度高到低。每筆 `id`、`build_id`、`application_id`、`service_id`、`service_name`、`tool`（semgrep／trivy_image／gitleaks）、`rule_id`、`severity`（critical／high／medium／low／unknown）、`file`、`line`、`package`、`installed_version`、`fixed_version`、`message`、`fingerprint`、`exception_id`（非 null＝被例外蓋掉）、`created_at`；`meta.total` | 401、403、404 |
| GET | `/security/findings` | 看得到的應用的 finding（新到舊）；篩選 `application_id`、`severity`、`tool`，分頁 `page`、`page_size`（預設 50、≤100）；指定看不到的應用回 404 | 401、403、404、422 |
| GET | `/security/scans` | 每個看得到的、未封存的程式碼服務**最近一次結束的建置**的掃描結果：`application_id`、`application_code`、`application_name`、`project_id`、`service_id`、`service_name`、`build_id`、`trigger`、`build_status`、`finished_at`、`checks`（這次建置的掃描項目）、`scan_status`（passed／failed／error／not_run）、`finding_counts`（未被例外蓋掉的數量，依嚴重度）、`excepted_count` | 401、403 |
| GET | `/security/settings` | `{severity_threshold, updated_by, updated_at, can_manage}`；登入即可讀 | 401 |
| PUT | `/security/settings` | `{severity_threshold}`（critical／high／medium／low；不能是 unknown）。有變更時寫稽核 `security.settings.updated`（`details.changes`：`[{field, from, to}]`） | 401、403、422 |
| GET | `/security/exceptions` | 全部例外（新到舊，含已到期與已撤銷），可用 `application_id` 篩選。每筆 `id`、`application_id`、`application_code`、`application_name`、`tool`、`rule_id`、`package`、`reason`、`expires_at`、`created_by`、`created_at`、`revoked_at`、`revoked_by`、`status`（active／expired／revoked）；`meta.total` | 401、403 |
| POST | `/security/exceptions` | `{application_id, tool, rule_id, package?, reason, expires_at}`：理由與到期日必填；到期日必須在未來、最晚為現在起 90 天（資料庫另有 CHECK），必須帶時區。回 **201**。稽核 `security.exception.created`（應用、工具、規則、套件、理由、到期日） | 401、403、404（應用不存在）、422 |
| DELETE | `/security/exceptions/{id}` | 撤銷（不實際刪除，寫 `revoked_at`、`revoked_by`），下一次建置起不再生效。回 200 與撤銷後的例外。稽核 `security.exception.revoked` | 401、403、404、409（已撤銷） |

- **例外比對**：應用＋工具＋規則 ID（＋套件：例外有填才比對）；只看沒撤銷、沒到期的。命中例外的 finding 仍寫入（`exception_id`），並由 sandbox-worker 寫稽核 `security.exception.applied`（`resource_type` 為 `code_service_build`，`details` 有 `exception_ids`、`rules`）。
- **版本的掃描狀態**：`GET /applications/{id}/versions` 與 `GET /app-versions/{id}` 每版多 `scan_status`（not_run／passed／failed／not_applicable）。

## 程式碼服務代理（`/api/v1/apps/{app_code}/{prod｜test}/svc/...`）

登入的使用者透過平台呼叫應用的程式碼服務（P4-b #49；正式環境路徑 P5-e2 #77）。**不在 OpenAPI**（同一條路由有五個 method）；後端 `api/v1/service_proxy.py`、`services/service_proxy.py`。**代理目前仍在 api，runtime 沒有承接這條路由；之後規劃搬到 runtime（見 CODE_SERVICES.md）。** 簽章協定、header 過濾與 `deployments.plan.services` 的格式見 [CODE_SERVICES.md](CODE_SERVICES.md)。

| Method | Path | 說明 |
|---|---|---|
| GET、POST、PUT、PATCH、DELETE | `/apps/{app_code}/prod/svc/{service}/{path}` | **正式環境**（P5-e2 #77）：轉到正式環境的容器（`jb-one-svc-prod-…`），用**正式環境**的應用專屬簽章金鑰。`app_code` 是應用代碼（不是 id）、`service` 是服務名稱、`path` 轉給服務（可為空），其餘同下一列 |
| GET、POST、PUT、PATCH、DELETE | `/apps/{app_code}/test/svc/{service}/{path}` | **測試環境**：舊路徑 `/apps/{app_code}/svc/{service}/{path}` 是它的別名（與 runtime 的 `/runtime/apps/…` 同一種做法）。`app_code` 是應用代碼（不是 id）、`service` 是服務名稱、`path` 轉給服務（可為空）。query string 與 body 原樣轉送（body ≤ `SERVICE_PROXY_MAX_BODY_BYTES`，預設 10 MB）；服務的狀態碼、body、header 原樣轉回（移除 `Set-Cookie`、hop-by-hop、`Access-Control-*`） |

權限依環境不同：

- **測試環境**（`/api/v1/apps/{app_code}/test/svc/...`，舊的 `/api/v1/apps/{app_code}/svc/...` 是別名）：Bearer token → 應用看得到（沿用 `visible_application`：沒有應用相關權限碼 403、看不到 404）→ **必須是專案成員**（有 `applications.read` 但不是成員回 403）→ 專案已封存回 404。轉送位址只讀測試版本最新一筆成功的**測試**部署的 `plan.services`。
- **正式環境**（`/api/v1/apps/{app_code}/prod/svc/...`）：應用存在、Project 未封存（否則 404）、應用已發布（`current_version_id` 不是空，否則 503 `SERVICE_NOT_DEPLOYED`），而且使用者在正式版本的 DSL 有**應用角色**（明確指派或 `default: true` 的角色，與 runtime 的 `resolve_app_roles` 同一套規則；沒有角色 403 `APP_ACCESS_DENIED`）。**不要求是 Project 成員**：正式環境的使用者是應用使用者。轉送位址只讀正式版本最新一筆成功的**正式**部署的 `plan.services`。

兩個環境的簽章金鑰不同，測試環境的金鑰簽不過正式環境的服務。使用者都不能指定轉送位址。平台簽 `X-JB-One-*` header（使用者 id、部門 id、應用代碼、服務、時間戳、簽章），並移除請求裡的 `Authorization`、`Cookie` 與偽造的 `X-JB-One-*`。失敗碼見下方「程式碼服務代理」。

## 資料庫備份（`/api/v1/ops/backups`）

維運中心（Phase 7，#46）。運作方式、設定值與還原步驟見 `docs/OPERATIONS.md`〈備份與還原〉。

權限碼：讀取 `ops.backups.read`（System Admin、IT Admin、Auditor）；手動觸發 `ops.backups.manage`（System Admin、IT Admin）。Auditor 讀 200、觸發 403；其他角色一律 403；未登入 401。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/ops/backups` | 備份紀錄，依建立時間新到舊。查詢參數：`page`（預設 1）、`page_size`（1～200，預設 20）、`status`（queued／running／succeeded／failed）、`kind`（postgres／gitea／registry）。`meta`：`page`、`page_size`、`total` | 401、403、422 |
| POST | `/ops/backups/run` | 手動觸發一次平台資料庫備份：建一筆 `queued` 紀錄、交給 ops-worker（Celery 佇列 `ops`），回 **202** 與該筆紀錄；結果之後看 `GET /ops/backups` | 401、403、409（已有 queued／running 的備份）、503（佇列不可用，該筆改為 failed） |

- 每筆欄位：`id`、`kind`、`status`、`trigger`（scheduled／manual）、`requested_by`（手動觸發的人，排程為 null）、`size_bytes`、`location`（備份檔在 ops-worker 裡的路徑；成功才有）、`started_at`、`finished_at`、`error`（失敗原因）、`details`（成功時 `tables`、`rows`、`pruned`）、`created_at`。
- 409 的 `details`：`[{backup_run_id, status}]`（進行中的那筆）。「進行中」只算建立時間在 `BACKUP_TIMEOUT_SECONDS` 以內的紀錄，更舊的視為中斷，下一次備份時改為 failed。
- **稽核**：手動觸發 `ops.backup.requested`（操作者為觸發的人，`resource_type` 為 `backup_run`）；備份失敗 `ops.backup.failed`（操作者為系統，`details` 含 `kind`、`trigger`、`error`、`requested_by`）。備份成功不寫稽核，只寫 `backup_runs`。

## 維運報告（`/api/v1/ops/reports`）

維運中心（Phase 7，#59）。每週一與每月 1 日由 ops-worker 自動產生，IT Admin 也能手動指定期間產生。指標定義、設定值與排錯見 `docs/OPERATIONS.md`〈維運報告〉。

權限碼：讀取 `ops.reports.read`（System Admin、IT Admin、Auditor）；手動產生 `ops.reports.manage`（System Admin、IT Admin）。Auditor 讀 200、產生 403；其他角色一律 403；未登入 401。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/ops/reports` | 報告列表（不含內容），期間新到舊。查詢參數：`page`（預設 1）、`page_size`（1～100，預設 20）、`period_type`（weekly／monthly）。`meta`：`page`、`page_size`、`total` | 401、403、422 |
| GET | `/ops/reports/{id}` | 詳情：列表欄位加 `content`（Markdown）與 `metrics`（所有數字，JSON） | 401、403、404、422 |
| GET | `/ops/reports/{id}/pdf` | 下載 PDF（`application/pdf`，`Content-Disposition: attachment`）；不是統一回應格式 | 401、403、404、422 |
| POST | `/ops/reports/generate` | 手動產生指定期間的報告（同步，回 **201** 與詳情）。Body：`period_type`（weekly／monthly）、`period_start`（日期，含）、`period_end`（日期，含，省略時週報＝起日起 7 天、月報＝起日所在月月底）、`ai_summary`（預設 true；false＝這次不要 AI 摘要） | 401、403、422（結束早於起始、起始是未來、超過 366 天） |

- 日期都是 `BACKUP_TIMEZONE`（預設 `Asia/Taipei`）的當地日期；回傳的 `period_start`／`period_end` 是 UTC 時間戳，`period_end` **不含**。
- 每筆列表欄位：`id`、`period_type`、`period_start`、`period_end`、`title`、`generated_at`、`generated_by`（schedule／user）、`generated_by_user_id`（排程為 null）、`headline`（`availability_percent`、`incident_total`、`cost_twd`、`ai_summary`：generated／disabled／skipped／failed）。
- `metrics` 的頂層鍵：`period`、`availability`、`incidents`、`mttr`、`remediation`、`false_positive`、`llm`、`capacity`、`backups`、`ai_summary`（定義見 `app/services/ops_reports/metrics.py`）。
- 手動產生每次都新增一份（不覆蓋排程那份）；**稽核** `ops.report.generated`（`resource_type` 為 `ops_report`，`details` 含 `period_type`、`period_start`、`period_end`）。

## 異常紀錄與告警（`/api/v1/ops`）

維運中心（Phase 7，#48）。每一個告警都變成一筆可以追蹤到關閉的「異常紀錄」（incident）：Alertmanager 經 webhook 送進來的告警、與 worker 偵測到的平台內部事件（任務卡住、同一個 Agent 連續失敗、AI Gateway 熔斷、備份失敗）都走同一個建立／合併邏輯（`app/services/incidents.py`）。運作方式、設定值與 runbook 見 `docs/OPERATIONS.md`〈異常紀錄與告警〉。

### 權限

| 權限碼 | 角色 | 端點 |
|---|---|---|
| `ops.incidents.read` | System Admin、IT Admin、Auditor | 異常列表、詳情、時間軸、SSE ticket 與串流、規則列表、靜音時段列表 |
| `ops.incidents.manage` | System Admin、IT Admin | 確認、轉人工、解決、誤報、指派、備註、重新診斷、執行白名單動作 |
| `ops.rules.manage` | System Admin、IT Admin | 改規則閾值／嚴重度、啟用停用、靜音時段新增修改刪除 |
| `ops.overview.read` | System Admin、IT Admin、Auditor | 系統監控彙總 |
| `ops.settings.manage` | System Admin、IT Admin | 修改維運設定（自動修復總開關、白名單動作啟用與上限）（#57） |

維運報告的權限碼（`ops.reports.read`、`ops.reports.manage`）見〈維運報告〉。

其他角色一律 403；未登入 401。`GET /ops/settings` 有 `ops.incidents.read` 或 `ops.settings.manage` 任一即可。

### 告警 webhook

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| POST | `/ops/alerts/webhook` | Alertmanager 專用（webhook version 4）。`Authorization: Bearer <OPS_ALERT_WEBHOOK_TOKEN>`；一次最多 1000 則、1 MB。回 `{received, created, merged, repeated, recovered, ignored}` | 401（沒帶、帶錯、伺服器沒設定密鑰；先驗密鑰才解析內容）、413、422 |

每則告警的處理：

- **規則代碼**＝label `rule_code`（平台產生的規則都有），沒有時用 `alertname`；**目標**＝label `target`，沒有時由 `instance`／`job`／`provider`／`queue`／`datname`／`mountpoint` 依序以 `/` 串起來。**指紋**＝`<規則代碼>:<目標>`（超過 255 字元時改用雜湊）。
- `firing`：同指紋有未關閉（open／acknowledged／diagnosing／auto_fixing／waiting_human）的異常就合併：`startsAt` 與上次相同（Alertmanager 的重複通知）只更新 `last_seen`（`repeated`）；不同則 `occurrence_count + 1`（`merged`）。沒有就建立新的一筆（`created`）。關閉（resolved／false_positive）後再觸發一律開新的一筆。規則停用時忽略（`ignored`）。
- `resolved`：只把未關閉異常的 `source_recovered_at` 設為 `endsAt` 並寫事件（`recovered`），**不會自動關閉**；沒有未關閉的異常時 `ignored`。
- 嚴重度：有對應規則時用規則表的嚴重度；沒有時依 label `severity`（critical／page → critical、high／error → high、warning／medium → medium、info／low → low，其他 medium）。服務取 label `service`，沒有時用 `job`，再沒有時用規則的預設服務。

### 異常紀錄

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/ops/incidents` | 列表，依 `last_seen` 新到舊。查詢參數：`severity`、`status`（皆可重複）、`open_only`、`service`、`application_id`、`rule_code`、`source`、`assigned_to`、`from`（`last_seen` ≥）、`to`（`first_seen` ≤，兩者一起＝與區間重疊）、`page`、`page_size`（1～200，預設 20）。`meta`：`page`、`page_size`、`total` | 401、403、422 |
| GET | `/ops/incidents/{id}` | 詳情：列表欄位＋`diagnosis`（Maintenance Agent 的診斷報告，格式見下方 Maintenance Agent）、`diagnosis_task_id`、`maintenance`（`{agent_enabled, auto_remediation_enabled}`，只有這個端點帶）、`allowed_transitions`、`created_at`、`updated_at` | 401、403、404 |
| GET | `/ops/incidents/{id}/events` | 時間軸（依事件 id，最多 1000 筆） | 401、403、404 |
| POST | `/ops/incidents/{id}/acknowledge` | 確認：open → acknowledged；還沒有負責人時指派給確認的人。body 可省略或 `{note}` | 401、403、404、409、422 |
| POST | `/ops/incidents/{id}/escalate` | 轉人工處理：acknowledged／diagnosing／auto_fixing → waiting_human | 同上 |
| POST | `/ops/incidents/{id}/resolve` | 解決：auto_fixing／waiting_human → resolved（寫 `resolved_at`） | 同上 |
| POST | `/ops/incidents/{id}/false-positive` | 誤報：任一狀態（已是誤報除外）→ false_positive（寫 `resolved_at`） | 同上 |
| POST | `/ops/incidents/{id}/assign` | `{assignee_id, note?}`；`assignee_id` 要是有 `ops.incidents.manage` 的啟用中使用者，`null`＝取消指派。已關閉回 409 | 401、403、404、409、422 |
| POST | `/ops/incidents/{id}/notes` | `{note}`（1～2000 字）人工備註，回 **201** 與該筆事件 | 401、403、404、422 |

- 列表與詳情欄位：`id`、`rule_code`、`target`、`fingerprint`、`severity`（critical／high／medium／low）、`status`、`source`（alertmanager／internal）、`service`、`application_id`、`title`、`summary`、`first_seen`、`last_seen`、`resolved_at`、`source_recovered_at`、`occurrence_count`、`assigned_to`。
- **狀態機**（非法轉換回 409，`details` 為 `[{status, allowed}]`）：

```
open → acknowledged → diagnosing → auto_fixing → resolved
  └→ diagnosing     │            │             └→ waiting_human
                    │            └→ waiting_human → resolved
                    ├→ auto_fixing（人工直接執行白名單動作）
                    └→ waiting_human（人工直接接手）
waiting_human → diagnosing（重新診斷）／auto_fixing（執行建議的修復）
任一狀態（false_positive 除外）→ false_positive
```

  `diagnosing` 由自動診斷（open → diagnosing）與 `POST /ops/incidents/{id}/diagnose` 進入，`auto_fixing` 由白名單動作（Agent 或 `POST /ops/incidents/{id}/actions`）進入（#57）。`acknowledged → waiting_human` 讓 Agent 停用時人也能把異常處理到關閉。

- **時間軸事件**：`{id, incident_id, event_type, type, actor, actor_user_id, task_id, payload, created_at}`。`type`：alert／diagnosis／action／verification／note／status_change；`actor`：system／agent／user。`payload.kind`：`created`（建立，含 `source`、`rule_code`、`target`、`severity`、`occurrence_key`、`details`：告警的 labels／annotations 或內部事件的細節）、`merged`（`occurrence_count`，嚴重度升高時另帶 `severity_from`／`severity_to`）、`recovered`、`status_change`（`from`、`to`、`note`）、`assigned`（`from`、`to`、`note`）、`note`、`notified`（`channels`、`recipients`）、`silenced`（`silence_id`、`silence_ends_at`、`reason`）；#57 加上 `diagnosis_requested`（`trigger`：auto／user、`note`）、`diagnosis_completed`（`category`、`summary`、`root_cause`、`confidence`、`decision`、`needs_data_reason`、`auto_remediation`）、`diagnosis_incomplete`（`reason`）、`precheck_passed`／`precheck_failed`（type verification、`phase: before`）、`action_started`／`action_executed`／`action_failed`／`action_refused`（type action）、`verification_passed`／`verification_failed`（type verification、`phase: after`）；動作類事件都帶 `remediation_id`、`action_code`、`action_name`、`target`、`triggered_by`、`summary`。
- **通知**（P7-h #60 起依嚴重度路由）：異常**建立**時，依維運設定 `notification_routing` 對該嚴重度的管道通知所有有 `ops.incidents.manage` 的啟用中使用者（時間軸記 `notified`，`channels` 是實際送出或排入的管道）；預設 critical／high＝平台內＋Teams＋Email、medium／low＝只有平台內。Teams／Email 要指定外部連線才會送，先寫 `incident_notifications`（pending），ops-worker 每次掃描用 P6-c 的寄送邏輯寄出（不看使用者的通知偏好、不受連線的允許 Project 限制，失敗重試到 3 次），每一封寫 `notification_deliveries`。轉「待人工處置」的通知（#57）同樣依該異常的嚴重度路由。在該規則的靜音時段內只記錄不通知（時間軸記 `silenced`）。合併不通知。
- **稽核**：`ops.incident.acknowledged`、`.escalated`、`.resolved`、`.false_positive`（`details`：`from`、`to`、`note`、`rule_code`）、`ops.incident.assigned`（`from`、`to`、`note`）；`resource_type` 為 `incident`。webhook 與內部事件不寫稽核（時間軸就是紀錄）。

### Maintenance Agent 與白名單修復（#57）

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| POST | `/ops/incidents/{id}/diagnose` | 重新診斷。body 可省略或 `{note}`（≤2000 字，交給 Agent 當補充資訊）。建立 A12 診斷任務（Phase 2 任務機制，沒有專案）、異常轉 diagnosing，交給 Celery；回 **202** `{task_id, incident}` | 401、403、404、409（A12 沒啟用、已有進行中的診斷、已關閉、狀態不允許）、422、503（佇列不可用：任務 failed，異常寫「診斷未完成」轉 waiting_human） |
| POST | `/ops/incidents/{id}/actions` | 執行白名單動作 `{action_code, target?, note?}`（`target` 省略時由異常推導，例如 `task_stuck` 的父任務 id）。與 Agent 同一條路徑：動作停用或同目標一小時內達上限 → refused；前置檢查沒過 → precheck_failed；執行並驗證 → succeeded（異常 resolved）／verification_failed、failed（waiting_human 並通知）。總開關只管 Agent，人工不受影響。回 200 `{action, incident}`，結果看 `action.status` | 400 `REMEDIATION_ACTION_UNKNOWN`（不在白名單，不留紀錄）、401、403、404、409（已關閉或狀態不能執行）、422 |
| GET | `/ops/incidents/{id}/actions` | 這筆異常的修復紀錄（新到舊） | 401、403、404 |
| GET | `/ops/settings` | `{auto_remediation_enabled, hourly_limit_default, actions: [{code, name, description, target_type（agent_task／queue／attachment_temp／code_service／test_environment）, enabled, hourly_limit, effective_hourly_limit}], maintenance_agent: {code, status, implemented}, observation: {minutes, failure_threshold}, notification_routing: {severities: {critical, high, medium, low: [in_app／teams／email]}, teams_connection_id, email_connection_id}, updated_at, updated_by}`（`observation`、`notification_routing` 是 P7-h #60） | 401、403 |
| PUT | `/ops/settings` | 只改有給的欄位：`{auto_remediation_enabled?, hourly_limit_default?（1～20）, actions?: {代碼: {enabled?, hourly_limit?（1～20，null＝沿用預設）}}, observation?: {minutes?（0～1440，0＝不觀察）, failure_threshold?（1～20）}, notification_routing?: {severities?: {嚴重度: [管道]}, teams_connection_id?（teams_webhook 連線或 null）, email_connection_id?（smtp 連線或 null）}}`；至少一個欄位。連線不存在或類型不對 422（`details[].loc` 指到欄位） | 400 `REMEDIATION_ACTION_UNKNOWN`（白名單不能新增）、401、403、422 |

- **修復紀錄**（`remediation_actions`）：`id`、`incident_id`、`action_code`、`action_name`、`target`、`status`（running／succeeded／verification_failed／failed／refused／precheck_failed）、`triggered_by`（agent／user）、`triggered_by_user_id`、`task_id`（Agent 執行時的診斷任務）、`reason`、`precheck`（動作前驗證 `{ok, summary, details}`）、`result`（執行摘要）、`verification`（動作後驗證 `{passed, summary, details}`）、`error`、`started_at`、`finished_at`、`audit_log_id`。
- **診斷報告**（`incidents.diagnosis`）：`version`、`status`（completed／incomplete）、`task_id`、`updated_at`、`diagnosis`（`category`：platform／application／data／external、`root_cause`、`evidence[]`（`{source: logs／metrics／tasks／deployments／incident, detail}`）、`impact`、`confidence`（0～1）、`summary`）、`decision`（remediate／manual／needs_data）、`needs_data_reason`、`recommended_actions[]`（`{action_code, target, reason, manual_steps[]}`）、`executed_actions[]`（`{remediation_id, action_code, target, status, triggered_by, summary, finished_at}`）、`auto_remediation`（executed／paused／not_applicable）、`incomplete_reason`。前端型別 `IncidentDiagnosis`。
- **自動診斷**：A12 啟用時，medium 以上、仍是 open、建立不超過 `OPS_AUTO_DIAGNOSE_WINDOW_SECONDS` 的異常自動排診斷（webhook 建立後立刻、ops-worker 每次掃描補排）。A12 停用時異常照常建立，沒有診斷任務。
- **稽核**：`ops.incident.diagnose`（`task_id`、`note`）、`ops.remediation.<status>`（`resource_type` incident；觸發者、目標、前置檢查、執行結果、驗證；Agent 觸發 `user_id` 為空）、`ops.settings.updated`（`changes: [{field, from, to}]`）。
- 白名單動作與規則見 `docs/AGENTS_CATALOG.md`〈A12 Maintenance Agent〉。

### 異常的 SSE

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| POST | `/ops/events/ticket` | 換一次性 ticket（綁使用者、不綁 Project，60 秒、`GETDEL`） | 401、403 |
| GET | `/ops/incidents/events?ticket=…` | 全域串流；`incident_id=` 只看一筆；`Last-Event-ID`（header 或 `last_event_id`）補發較新的事件，沒帶時只送連線之後的事件 | 401（ticket 無效、已用過、過期，或是 Project 的 ticket）、403（連線當下已沒有 `ops.incidents.read`）、422 |

事件型別見「SSE 事件表」的維運中心部分。

### 告警規則

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/ops/alert-rules` | 16 條預設規則（P5-c #74 加 `security_db_refresh_failed`；P7-h #60 加 `app_unhealthy`、`code_service_unhealthy`、`app_observation_failed`）：`code`、`name`、`description`、`source`（prometheus／internal）、`severity`、`enabled`、`thresholds`（生效值，含預設值）、`threshold_specs`（`key`、`label`、`unit`、`default`、`minimum`、`maximum`、`integer`）、`silences`（尚未結束的靜音時段）、`updated_by`、`updated_at` | 401、403 |
| PATCH | `/ops/alert-rules/{code}` | `{thresholds?, severity?}`（至少一個；`thresholds` 只給要改的鍵）。沒有這個閾值、不是數字、超出範圍、該是整數卻有小數回 422 | 401、403、404、422 |
| POST | `/ops/alert-rules/{code}/enable`、`/disable` | 啟用／停用；停用後 Prometheus 規則從規則檔移除、內部事件不再建立異常（已有的異常不受影響） | 401、403、404 |

- 回應 `{rule, rules_sync}`：Prometheus 規則有變更時交給 ops-worker 重新產生規則檔並 reload（`queued`）；佇列不可用回 `failed`（ops-worker 每 `OPS_RULES_SYNC_INTERVAL_SECONDS` 的定期同步會補上）；沒有變更或內部事件規則回 `not_needed`。
- 規則集合固定在程式碼（`app/services/alert_rule_catalog.py`），沒有新增、刪除規則的 API。
- **稽核**：`ops.alert_rule.updated`／`.enabled`／`.disabled`（`details`：`code`、`changes: [{field, from, to}]`）；沒有實際變更不寫。

### 靜音時段

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/ops/silences` | 依開始時間排序；`rule_code`、`include_expired`（含結束 30 天內的） | 401、403、422 |
| POST | `/ops/silences` | `{rule_code, starts_at, ends_at, reason}`，回 **201**。結束須晚於開始、須在未來、最長 31 天 | 401、403、404（沒有這條規則）、422 |
| PATCH | `/ops/silences/{id}` | `{starts_at?, ends_at?, reason?}`，驗證同上 | 401、403、404、422 |
| DELETE | `/ops/silences/{id}` | 刪除（提前結束），回 200 與被刪除的那筆 | 401、403、404 |

- 欄位：`id`、`rule_code`、`starts_at`、`ends_at`、`reason`、`created_by`、`created_at`、`updated_at`、`active`（現在是否在時段內）。存在 `alert_rules.silence_windows`。
- **稽核**：`ops.silence.created`、`.updated`、`.deleted`（`resource_type` 為 `alert_rule`）。

### 系統監控彙總

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/ops/overview` | 系統監控頁的彙總 | 401、403 |

`data`：`generated_at`；`prometheus`、`alertmanager`（`{available, error}`）；`active_alerts`；`services`（Prometheus `up`：`{name, status: up／down／degraded, instances_up, instances_total}`）；`dependencies`（api 自己檢查的 database、redis）；`http`（最近 24 小時 `requests_24h`、`error_ratio_24h`（%）、`p95_ms_24h`）；`queues`（Celery `agents`、`ops` 的長度，直接讀 Redis）；`ai_gateway`（`{provider, configured, circuit_open, circuit_open_seconds}`）；`disks`（`{instance, mountpoint, usage_percent}`）；`last_backup`（最近一次結束的備份，含 `error`）；`incidents`（`{open_total, by_severity}`）；`links.grafana`（`OPS_GRAFANA_URL`）。Prometheus／Alertmanager 查不到時對應欄位為 `null` 或空清單、`available=false`，其餘照常回 200。

## 平台內通知（`/api/v1/notifications`）

\#48 的最小版本（Teams／Email 在 Phase 6）。登入即可使用，只看得到、改得到自己的通知（別人的回 404）。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/notifications` | 新到舊；`unread_only`、`page`、`page_size`（1～100）。`meta`：`page`、`page_size`、`total`、`unread`（未讀總數） | 401、422 |
| POST | `/notifications/{id}/read` | 標記已讀（已讀過不變），回該筆 | 401、404 |
| POST | `/notifications/read-all` | 全部標記已讀，回 `{updated}` | 401 |

欄位：`id`、`category`（`incident`：異常告警；`release`：發布申請、核准、部署與回復，P5-e2 #77）、`severity`、`title`、`body`、`resource_type`、`resource_id`、`link`（前端路由，例如 `/ops/incidents/{id}`）、`read_at`、`created_at`。

## 知識庫（`/api/v1/knowledge`，P6-f，#70）

公司知識文件的管理與檢索（ADR-0018；分級與雲端規則見 `SECURITY.md`）。上傳後由 worker 任務 `jb_one.process_knowledge_document` 切段、經 AI Gateway `embed()` 產生向量；處理是非同步的，上傳端點回 201 時 `processing_status` 是 `pending`。

權限碼：管理端點需 `knowledge.manage`（System Admin、IT Admin 管全部；Department Admin 只限本部門含下層，看不到也不能指定全公司，範圍外的文件回 404）；檢索 `POST /knowledge/search` 需 `knowledge.read`（七個內建角色都有）。未登入 401，沒有權限碼 403。

| Method | Path | 說明 | 權限 | 失敗 |
|---|---|---|---|---|
| GET | `/knowledge/options` | 上傳表單用：`departments`（可指定的部門，含 `depth`）、`allow_company_wide`、`classifications`、`cloud_blocked_classifications`（目前不送雲端的分級）、`max_upload_bytes`、`accepted_extensions` | manage | 401、403 |
| GET | `/knowledge/documents` | 文件列表（不含已刪除），最後更新在前；`page`、`page_size`（≤100）、`status`（`active`／`disabled`）、`classification`、`processing_status`、`q`（標題或檔名關鍵字，≤100 字）；`meta`：`page`、`page_size`、`total` | manage | 401、403 |
| POST | `/knowledge/documents` | multipart：`file`、`title`（1～200 字）、`classification`（`public`／`internal`／`confidential`）、`department_id`（空字串＝全公司）。回 201，排入 worker 處理。寫稽核 `knowledge_document.uploaded` | manage | 401、403、422 |
| GET | `/knowledge/documents/{id}` | 單一文件 | manage | 401、403、404 |
| PATCH | `/knowledge/documents/{id}` | 可改 `title`、`department_id`（`null`＝全公司）、`classification`、`status`（`active`／`disabled`）。分級改成不送雲端 → 立即刪除向量；改回允許 → 自動重新處理；停用 → 立即不再被檢索 | manage | 401、403、404、422 |
| DELETE | `/knowledge/documents/{id}` | 軟刪除（`status=deleted`），並刪除所有段落與向量；原檔保留。之後列表與檢索都看不到 | manage | 401、403、404 |
| POST | `/knowledge/documents/{id}/versions` | multipart：`file`。`version`+1 並重新處理；新版處理完成（`ready`）前檢索仍用舊版段落，完成後才切換並刪除舊版段落；舊檔在新版上傳後刪除。寫稽核 `knowledge_document.version_uploaded` | manage | 401、403、404、422 |
| POST | `/knowledge/documents/{id}/reprocess` | 重新處理目前版本（失敗後重試，或改了切段設定後重建向量）。寫稽核 `knowledge_document.reprocess_requested` | manage | 401、403、404 |
| GET | `/knowledge/stats` | `total_documents`、`by_status`、`by_processing_status`、`never_hit_documents`（從未被命中）、`ai_unusable_documents`（`cloud_allowed=false`）、`top_documents`（最常被命中前 10）；範圍同上 | manage | 401、403 |
| POST | `/knowledge/search` | 請求 `{query, project_id?, limit?}`：`query` 1～2000 字，`limit` 1～100（預設 8，實際上限是 `KNOWLEDGE_SEARCH_MAX_LIMIT`，預設 20，超過時以上限為準）。查詢句經 Gateway 遮罩後 embed（`input_type=query`），`llm_calls` 記 `user_id` 與 `project_id`。`data` 是命中清單 `hits[]`（依 cosine 相似度由高到低，沒有命中為空陣列） | read | 401、403、422，以及 Gateway 錯誤 402、429、501、502、503、504 |

**上傳規則**：類型是附件白名單去掉圖片，即 `.pdf`、`.docx`、`.xlsx`、`.txt`、`.md`、`.markdown`、`.csv`；以副檔名決定類型並檢查檔頭；單檔上限 `KNOWLEDGE_MAX_BYTES`（預設 20 MB）；不符或檔案是空的回 422。檔案存在 `KNOWLEDGE_ROOT`（compose volume `knowledge`），路徑 `<aa>/<bb>/<uuid>`，不用原檔名。

**文件欄位**：`id`、`title`、`filename`、`department_id`、`department_name`、`classification`、`status`（`active`／`disabled`／`deleted`）、`version`、`indexed_version`（目前可被檢索的段落版本，沒有則 null）、`mime_type`、`size_bytes`、`processing_status`（`pending`／`processing`／`ready`／`failed`）、`processing_error`（給人看的原因）、`chunk_count`、`hit_count`、`last_hit_at`、`cloud_allowed`、`ai_usable`（同 `cloud_allowed`；false 表示該分級不送雲端、沒有向量）、`searchable`（啟用中且有向量）、`created_by`、`created_at`、`updated_at`。

**檢索命中欄位**（`hits[]`）：`chunk_id`、`document_id`、`document_title`、`document_version`、`ordinal`、`content`、`score`（cosine 相似度）、`classification`、`department_id`。範圍在 SQL 一次過濾：文件啟用中、`cloud_allowed`、有 `indexed_version` 且段落版本相符、分級不在目前不送雲端的清單、部門為全公司或在使用者部門含下層（System Admin、IT Admin 不限；Auditor 依一般規則）。命中的文件 `hit_count`+1、更新 `last_hit_at`。

**錯誤**：範圍外（或已刪除）的文件 404；指定範圍外的部門、或 Department Admin 指定全公司 403；指定不存在的部門 422。Gateway 錯誤沿用既有對應（見「AI Gateway」錯誤碼）。

**稽核**（`resource_type` 為 `knowledge_document`）：`knowledge_document.uploaded`、`.version_uploaded`、`.updated`（標題）、`.classification_changed`、`.department_changed`、`.disabled`、`.enabled`、`.deleted`、`.reprocess_requested`。

## 自動化：n8n 編輯器反向代理（`/api/v1/automation`，#69）

n8n 只在 compose 內部網路；IT Admin 經這裡打開 n8n 編輯器。權限碼：`automation.manage`（System Admin、
IT Admin）。`automation.read`（七個內建角色都有）給下一節的自動化流程使用。

| Method | Path | 說明 | 權限 |
|---|---|---|---|
| POST | `/automation/editor-session` | 簽發一次性網址 `{url: "/api/v1/automation/n8n/?jb_ticket=…", expires_in: 60}`（Redis GETDEL，只能用一次）。寫稽核 `automation.editor.open` | `automation.manage`（Bearer）；其他角色 403、未登入 401 |
| GET | `/automation/n8n/?jb_ticket=…` | 換掉 ticket：設 httpOnly session cookie `jb_one_n8n`（Path `/api/v1/automation/n8n`、SameSite=Strict、`N8N_PROXY_SESSION_TTL_SECONDS` 預設 3600 秒），303 到不帶 ticket 的同一個網址。ticket 無效／用過／過期 401 | ticket 所屬帳號要啟用中且有 `automation.manage` |
| GET、HEAD、POST、PUT、PATCH、DELETE、OPTIONS | `/automation/n8n/{path}` | 轉發到 `N8N_INTERNAL_URL/{path}`（去掉前綴、保留 query 與 body），回應以串流轉回。不在 OpenAPI 文件裡 | session cookie 或 Bearer；每個請求都從資料庫重查 `automation.manage`：沒有 403、未登入或帳號停用 401；n8n 連不上 503 `SERVICE_UNAVAILABLE` |
| 任意 | `/automation/n8n` | 307 到 `/automation/n8n/` | — |

轉發規則：去掉 hop-by-hop header、`Authorization`、平台的 cookie（`jb_one_n8n`、refresh cookie、SSO state），
加上 `X-Forwarded-For／Proto／Host`；n8n 回應的 `Set-Cookie` 若是 `Path=/` 改成 `Path=/api/v1/automation/n8n/`，
相對的 `Location` 補上代理前綴。不支援 WebSocket（n8n 設 `N8N_PUSH_BACKEND=sse`）。

事件 webhook 不是平台 API：平台的投遞程序主動 POST 到 n8n（`N8N_WEBHOOK_URL`），格式與簽章見
`integrations/n8n/README.md`。

## 外部連線（`/api/v1/integrations`）

自動化中心 › API 整合（#61）。權限碼 `integrations.manage`（System Admin、IT Admin）；沒權限 403、未登入 401。
沒有設定 `INTEGRATIONS_ENCRYPTION_KEY`（development／test）時，管理端點回 503 `INTEGRATIONS_NOT_CONFIGURED`
（權限檢查在前）。**憑證只能寫入、不能讀出**：回應只有 `credentials_set` 與末 4 碼 `credential_hint`。

| Method | Path | 說明 | 權限 |
|---|---|---|---|
| GET | `/integrations/connections?type=&status=&project_id=` | 不分頁，依名稱排序，`meta.total` | `integrations.manage` |
| GET | `/integrations/connections/{id}` | 404 不存在 | 同上 |
| POST | `/integrations/connections` | 201；名稱不分大小寫唯一（409 `CONFLICT`）；`allowed_project_ids` 有不存在的 Project → 422 並列出 id。稽核 `integration.connection_created` | 同上 |
| PATCH | `/integrations/connections/{id}` | 全部欄位選填；**送 `type` 回 422**；`config` 整份取代；沒帶 `secret`＝保留原憑證。稽核 `integration.connection_updated` | 同上 |
| DELETE | `/integrations/connections/{id}` | 硬刪除（允許清單 CASCADE、憑證銷毀），回 `{message}`。稽核 `integration.connection_deleted` | 同上 |
| POST | `/integrations/connections/{id}/test` | 回 `{ok, message, latency_ms, tested_at}`；**測試失敗也是 200**（`ok=false`）；停用中的連線也可測試；結果寫回 `last_test_*`。稽核 `integration.connection_tested` | 同上 |
| POST | `/integrations/connections/{id}/resolve` | 內部服務取得明文憑證，見下方「簽章」 | HMAC 簽章（不用登入） |
| POST | `/integrations/connections/{id}/invoke` | 平台代 n8n 呼叫 HTTP 連線（#63），見〈通知與平台節點〉 | 通用內部簽章（不用登入） |

### 請求與設定

`ConnectionCreate`：`name`（去頭尾空白，1～100 字）、`type`、`config`、`secret`、`allowed_project_ids`（去重）、`status`（`active`｜`disabled`，預設 `active`）。
`config` 依 `type` 驗證，**所有欄位 `extra="forbid"`**：

| `type` | `config` 欄位 |
|---|---|
| `http` | `base_url`（http／https、≤2000 字、不可含帳號密碼與 `#`）、`auth_mode`（`none`｜`api_key_header`｜`bearer`｜`basic`）、`header_name`（`api_key_header` 必填，英數字與 `-`、≤64）、`username`（`basic` 必填）、`verify_tls`（預設 true） |
| `smtp` | `host`、`port`（預設 587）、`security`（`starttls`｜`ssl`｜`none`，預設 `starttls`）、`username`（選填）、`from_address` |
| `teams_webhook` | `channel_label`（選填） |
| `database` | `kind`（`postgresql`｜`mssql`）、`host`、`port`、`database`、`username`、`ssl_mode`（`disable`｜`prefer`｜`require`，預設 `prefer`） |

**secret 規則**：`http` 的 `auth_mode=none` → 不可有 secret；其他認證方式必填。`smtp` 有 `username` → 必填，否則不可有。
`teams_webhook`（內容必須 `https://` 開頭）、`database` 一律必填。建立時缺必填 → 422（`loc` 為 `["body","secret"]`）；
不需要卻送 → 422。更新時：沒給 secret＝保留；合併後 config 需要憑證但資料庫沒有 → 422；config 變成不需要憑證 → 清空密文與提示。
允許清單為空＝**沒有任何 Project 可以使用這條連線**。

回應 `ConnectionItem`：`id、name、type、status、config、credentials_set、credential_hint、allowed_project_ids、last_tested_at、last_test_ok、last_test_message、created_by、updated_by、created_at、updated_at`。

測試連線的行為（SSRF 規則見 `SECURITY.md`）：HTTP 先 HEAD（405／501／連線錯誤改 GET）、不跟隨轉址；
SMTP 只做 EHLO／STARTTLS／登入／QUIT、不寄信；Teams 送一則「jb-one 測試訊息」；
PostgreSQL 連線後 `SELECT 1`；MSSQL 回 `ok=false`「尚未支援 MSSQL 連線測試」。訊息不含憑證。

### 內部 resolve 的簽章

標頭（三個都必填）：

| 標頭 | 內容 |
|---|---|
| `X-JB-Internal-Timestamp` | unix 秒 |
| `X-JB-Project-Id` | 這次呼叫代表的 Project（UUID） |
| `X-JB-Internal-Signature` | 小寫 hex 的 `HMAC_SHA256(INTERNAL_SERVICE_SECRET, "{timestamp}.{connection_id}.{project_id}")`（UUID 小寫、帶連字號） |

```python
import hashlib, hmac, time, uuid

ts = int(time.time())
message = f"{ts}.{connection_id}.{project_id}"
signature = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
# POST /api/v1/integrations/connections/{connection_id}/resolve
#   X-JB-Internal-Timestamp: <ts>   X-JB-Project-Id: <project_id>   X-JB-Internal-Signature: <signature>
```

驗證順序：`INTERNAL_SERVICE_SECRET` 沒設定 → 503 `INTERNAL_SERVICE_NOT_CONFIGURED`；標頭缺漏或格式錯誤、時間差超過 `INTERNAL_SIGNATURE_MAX_SKEW_SECONDS`（預設 300）、
簽章不符 → **一律 401 `INTERNAL_SIGNATURE_INVALID`「內部服務簽章無效」**（不寫稽核）；同一個簽章第二次使用 → 401（Redis 防重放）；
加密金鑰沒設定 → 503 `INTEGRATIONS_NOT_CONFIGURED`；連線不存在 → 404；Project 不在允許清單 → 403 `INTEGRATION_PROJECT_NOT_ALLOWED`
（稽核 `integration.credential_resolve_denied`，`reason=project_not_allowed`）；連線已停用 → 409 `INTEGRATION_DISABLED`（`reason=disabled`）；
解密失敗 → 503 `INTEGRATIONS_KEY_MISMATCH`。成功回 `{connection_id, name, type, config, credentials: {secret}}`
（無憑證的連線 `credentials` 為 `{}`），標頭 `Cache-Control: no-store`，稽核 `integration.credential_resolved`（`user_id` 為 NULL）。

## 通知與平台節點（`/api/v1`，P6-c，#63）

n8n 的平台節點（`integrations/n8n/nodes`）呼叫的內部端點，與使用者的通知偏好。寄送邏輯在平台：SMTP／Teams／HTTP
的憑證只在平台解密，不進 n8n。

| Method | Path | 說明 | 認證 |
|---|---|---|---|
| GET | `/me/notification-preferences` | 自己的通知偏好：`{channels: [{code, label}], event_types: [{code, label}], preferences: [{project_id, event_type, channel, enabled}]}`；**沒有任何列＝全部開啟** | 任何登入者（Bearer） |
| PUT | `/me/notification-preferences` | body `{preferences: [...]}`（≤500 列）**整份取代**自己的偏好，回應同 GET；有變更時稽核 `notification.preferences_updated`（`details.changed` 列出變更的鍵與新值，`null`＝回到預設） | 同上 |
| POST | `/automation/recipients/resolve` | 收件人解析 | 通用內部簽章 |
| POST | `/notifications/render` | 產生 Email／Teams 內容（不寄出） | 通用內部簽章 |
| POST | `/notifications/send` | 平台解出憑證後寄送，每封寫 `notification_deliveries` | 通用內部簽章 |
| POST | `/integrations/connections/{id}/invoke` | 平台代呼叫 HTTP 外部連線 | 通用內部簽章 |
| POST | `/automation/reports/export` | 以收件人的身分匯出應用報表，暫存成 Email 附件（排程寄送報表，P6-e #66） | 通用內部簽章 |

偏好驗證（422 `VALIDATION_ERROR`）：`event_type` 只能是 `specification.confirmed`、`agent_task.completed`、`agent_task.failed`、
`release.requested`、`release.approved`、`release.rejected`、`release.deployed`、`release.failed`、
`deployment.rolled_back`（發布事件，P5-e2 #77）、`qa.completed`（QA 執行，#152）、應用事件 `record.created`、`record.updated`、
`record.deleted`、`record.transitioned`、`record.closed`、`approval.submitted`、`approval.approved`、`approval.rejected`、
`approval.returned`、`approval.completed`、`approval.overdue`（P6-a2 #68）或 `null`（全部事件；`schedule.tick` 不通知人）；`channel` 只能是 `email`／`teams`；`project_id` 必須存在；同一個
`(project_id, event_type, channel)` 不能重複。判斷順序：(Project, 事件) > (Project, 全部事件) > (全部專案, 事件) >
(全部專案, 全部事件) > 預設開。

### 通用內部簽章

```
X-JB-Internal-Timestamp: <unix 秒>
X-JB-Internal-Signature: hex(HMAC_SHA256(INTERNAL_SERVICE_SECRET, "{timestamp}.{METHOD}.{path}.{sha256_hex(body)}"))
```

`METHOD` 大寫、`path` 不含 query（例：`/api/v1/notifications/render`）、`body` 是送出的原始 bytes。時間差超過
`INTERNAL_SIGNATURE_MAX_SKEW_SECONDS`（預設 300）、簽章不符、同一個簽章第二次使用（Redis 防重放）→ 一律 401
`INTERNAL_SIGNATURE_INVALID`；`INTERNAL_SERVICE_SECRET` 沒設定 → 503 `INTERNAL_SERVICE_NOT_CONFIGURED`。
**不看 `Authorization`**：只帶 Bearer 是 401。body 驗證失敗 422（`details` 只有 `loc`／`msg`）。
固定向量：secret＝32 個 `k`、timestamp＝`1700000000`、`POST`、`/api/v1/notifications/render`、body＝`{"a":1}` →
`46e5198d839ab75720cd98b49dbb7338a48996d0444fd3925d9239864751c890`（pytest 與 Jest 都驗）。
resolve 端點的簽法維持 #61 的格式（見〈外部連線〉）。

### 收件人解析

request：`{project_id, event: <事件 envelope>, rules: [{type, role_code?, user_ids?, application_code?, environment?}]（1～20 條）, channels?: ["email","teams"]}`

| `type` | 解析 |
|---|---|
| `applicant` | 應用事件（`record.*`／`approval.*`）是 `data.applicant_id`（送出這張單的人或記錄的建立者；核准、逾期提醒的觸發者不是申請人）；其他事件是 `actor_user_id` |
| `department_manager` | 申請人部門的 `departments.manager_user_id`（ADR-0017）；沒有主管、主管已停用或主管就是申請人時沿上層部門往上找（同簽核）。整條都找不到才退回 Department Admin（同樣由下往上、排除申請人），並列在 `fallbacks` |
| `role` | `role_code`＝`project:owner`（Project 的 owner 成員，含 `projects.owner_id`）、`project:member`（一般成員），或平台角色代碼（Project 成員中具該角色者；一個都沒有時退回全平台具該角色的人）；角色不存在 422 |
| `users` | `user_ids`（≤200） |
| `app_role` | P6-e #66：`application_code`（必須屬於 `project_id`，否則 422）、`role_code`（DSL 的角色代碼）、`environment`（`test`／`production`，預設 `production`）。經 runtime 內部介面 `GET /runtime/internal/apps/{code}/roles/{role}/members` 解析擁有這個應用角色的啟用中使用者（指派規則同簽核的 `role` 核准人，最多 500 人）；應用沒部署到該環境或沒有這個角色 422；可以用在任何事件（例如 `schedule.tick`）。runtime 錯誤同 `current_approver` |
| `current_approver` | 只能用在應用事件（P6-a2 #68）：`data.application.code` 的應用必須屬於 `project_id`（否則 422），`data.entity.code`、`data.environment`（`test`／`production`）、`data.record_id` 格式不對 422。經 runtime 內部介面 `GET /runtime/internal/apps/{code}/records/{entity}/{record_id}/current-approvers` 查**呼叫當下**目前這一關還在等的核准人（事件 payload 的 `current_approver_ids` 是事件當下的快照）；沒有進行中的單是空的。api 沒設定 `RUNTIME_INTERNAL_SECRET` 503 `RUNTIME_NOT_CONFIGURED`，runtime 連不上或回錯誤 503 `RUNTIME_UNAVAILABLE` |

只取 active 使用者、去重保留順序；`event.project_id` 與 `project_id` 不同 422、Project 不存在 404。
response：`{recipients: [{user_id, display_name, email, channels, visibility: "full"|"limited", payload}], skipped: [{user_id, reason}], fallbacks: [{rule_index, reason}]}`。
`fallbacks` 標示走了退路的規則（目前只有 `no_department_manager`；`rule_index` 從 0 起算，退路也找不到人時照樣列出），
沒有走退路是空陣列。
`channels`＝請求的管道 ∩ 通知偏好，全部關閉的人列在 `skipped`（`channels_disabled`）；停用或不存在的人 `inactive_or_missing`。
`payload`：看得到 Project（ADR-0010 的可見性）→ 原樣 envelope；看不到 → 只留 `event_type` 與 `data.project.name`
（`actor_user_id` 也清掉）。應用事件另外把**這張單的關係人**（`applicant_id`、`current_approver_ids`、觸發者、
`current_approver` 解析出來的人）視為看得到（核准人在 runtime 本來就看得到他要簽的單，不一定是 Project 成員）；渲染時同一套規則。

### 渲染

request：`{channel: "email"|"teams", event, recipient?: {user_id?, display_name?, email?}}`。有 `user_id` 時依該使用者的可見性
**再過濾一次** payload。Email 回 `{channel, subject, html, text}`（HTML 自動跳脫），Teams 回 `{channel, card, text}`
（Adaptive Card 1.4，重點欄位是 FactSet、「開啟」是 `Action.OpenUrl`）。內容：Project 名稱、事件名稱、重點欄位
（文件檔名／版本／狀態、任務名稱／狀態／錯誤代碼、時間）、開啟連結 `{WEB_BASE_URL 或 FRONTEND_URL}/projects/{id}/workspace`；
看不到 Project 的人沒有專案連結。版型：`apps/api/app/templates/notifications/`。

### 寄送

request：`{channel, connection_id, project_id, event_id?, event_type?, flow_id?, recipients: [{user_id?, display_name?, email?}]（1～200）, rendered: {subject?, html?, text, card?}, attachments?: [附件 ID]（≤5，P6-e #66）}`

- **報表附件**（`attachments`，`POST /automation/reports/export` 回的 ID）：只能用在 `email`（否則 422）、只能有**一位有 `user_id` 的收件人**（否則 422）；每個附件必須是同一個 `project_id`、而且是**以這位收件人的身分匯出的**，否則 403 `FORBIDDEN`；過期或不存在 404 `NOT_FOUND`（重新匯出）。這些檢查在檢查連線之前。帶附件時收件地址**一律用平台帳號的 email**（不採用請求的 `email`），信件內文最後加「附件：檔名」。

- 連線：不存在 404；`email` 要 `smtp`、`teams` 要 `teams_webhook`，不符 422 `INTEGRATION_TYPE_NOT_SUPPORTED`；
  Project 不在允許清單 403 `INTEGRATION_PROJECT_NOT_ALLOWED`；停用 409 `INTEGRATION_DISABLED`；解不開 503 `INTEGRATIONS_KEY_MISMATCH`。
- 有 `user_id` 且有 `event_type` 的收件人，偏好關閉該管道 → skipped；Email 沒有地址時用平台使用者的 email。
- 測試環境：`NOTIFICATIONS_REDIRECT_TO` 有值 → 不在 `NOTIFICATIONS_ALLOWLIST` 的收件人改寄到這些信箱，內容頂部加
  「【測試環境改寄】原收件人：…」，`original_address` 記原收件人；只設白名單 → 白名單外 skipped。Teams 的目的地是頻道，
  改寄模式下只在卡片頂部標示。
- Email 每人一封；Teams 一次 send 只 POST 一次（`to_address`＝`teams:{頻道標籤或連線名稱}`）。
- response：`{deliveries: [{id, recipient_user_id, to_address, original_address, status: "sent"|"failed"|"skipped", error}], sent, failed, skipped}`；
  **部分失敗也是 200**。失敗另寫稽核 `notification.delivery_failed`（`user_id` NULL）。錯誤訊息不含憑證。

### 外部連線代呼叫

request：`{project_id, method: "GET"|"POST"|"PUT"|"PATCH"|"DELETE", path, query?: {k: 字串／數字／布林}, body?: 任意 JSON, flow_id?, event_id?}`

- URL＝連線 `base_url`（去掉結尾 `/`）＋`/`＋`path`。`path` 不可含主機（含 `://` 或以兩個斜線開頭）、`\`、`?`、`#`、`..` 片段或
  `%2e%2e`／`%2f`／`%5c` → 422。認證依連線的 `auth_mode` 由平台加上；不跟隨轉址；主機先過 SSRF 檢查。
- 只支援 `http` 類型：`database`、`smtp`、`teams_webhook` → 422 `INTEGRATION_TYPE_NOT_SUPPORTED`。允許清單、停用同 resolve
  （拒絕寫稽核 `integration.connection_invoke_denied`）。
- response：`{status_code, ok, content_type, body, truncated}`（`Cache-Control: no-store`）；**外部系統回 4xx／5xx 也是 200**。
  回應超過 `INTEGRATIONS_INVOKE_MAX_RESPONSE_BYTES`（預設 256 KB）截斷並回字串；JSON 才解析。連不上、逾時
  （`INTEGRATIONS_INVOKE_TIMEOUT_SECONDS`）、目標不允許 → 502 `INTEGRATION_INVOKE_FAILED`。
- 每次呼叫稽核 `integration.connection_invoked`（方法、路徑、狀態碼、Project、流程；不含 body 與憑證）。

### 匯出應用報表（排程寄送，P6-e #66）

`POST /automation/reports/export`，n8n「呼叫外部連線」節點的「匯出應用報表」操作呼叫（示範流程 `integrations/n8n/workflows/jb-one-scheduled-report.json`）。後端 `app/services/report_exports.py`。

request：`{project_id, application_code, environment?: "test"｜"production"（預設 production）, report, format?: "xlsx"｜"pdf"（預設 xlsx）, user_id, range?, from?, to?, department_id?, flow_id?, event_id?}`

- 應用不存在 404；應用不屬於 `project_id` 422。
- 平台經 runtime 內部介面 `POST /runtime/internal/apps/{code}/reports/{report}/export` **以 `user_id` 的身分**匯出（主管群的每個人各自匯出，收到的是自己資料列範圍內的資料）。這位使用者沒有應用角色、看不到報表或沒有實體的 read → **200 `{skipped: true, reason: "no_access"}`**（不產生附件，節點不寄給他）。runtime 的 404（應用沒部署、報表不存在）、422（參數，`details` 沿用 runtime 的 `{field, code, message}`）、413 `REPORT_TOO_LARGE`、504 `REPORT_TIMEOUT` 原樣轉回；api 沒設定 `RUNTIME_INTERNAL_SECRET` 503 `RUNTIME_NOT_CONFIGURED`，runtime 連不上或其他錯誤 503 `RUNTIME_UNAVAILABLE`。
- 成功：檔案暫存在 Redis（`{AUTOMATION_REDIS_KEY_PREFIX}:report-attachment:{id}`，`REPORT_ATTACHMENT_TTL_SECONDS`，預設 3600 秒；超過 `REPORT_ATTACHMENT_MAX_BYTES` 413），回 `{skipped: false, reason: null, attachment: {id, filename, content_type, size, expires_at}, rows, truncated}`。`id` 交給 `POST /notifications/send` 的 `attachments`。
- 每次匯出（含 skipped）寫稽核 `report.exported`（`resource_type` 是 `application`；`details`：`project_id`、`application_code`、`environment`、`report`、`format`、`viewer_user_id`、`flow_id`、`event_id`、`skipped`、`size`、`rows`；不含資料內容）。

## 自動化流程（`/api/v1`，#62）

流程屬於一個 Project，定義是 n8n workflow JSON；平台負責驗證、版本、推送到 n8n、事件分送、排程與執行紀錄
（`app/api/v1/automation_flows.py`、`app/services/automation_flows.py`）。

權限：讀＝`automation.read`＋看得到流程所屬 Project（看不到 404）；「管理」＝`automation.manage`
（System Admin、IT Admin），或 `ProjectScope.can_write`（Project 的 owner 成員、部門範圍內的
`projects.manage`），不符 403「只有專案 owner 或 IT Admin 可以管理自動化流程」；Project 已封存時
建立、修改、新版本、啟用、重跑回 409（停用、刪除、一鍵停用不擋）。

| Method | Path | 說明 | 權限 |
|---|---|---|---|
| GET | `/automation/catalog` | `{event_types: [{code, label}], allowed_node_types, trigger_node_types, schedule_timezone}` | read |
| GET | `/automation-flows` | 跨 Project 列表（只含看得到的 Project）。query：`project_id`、`status`、`trigger_event_type`、`has_schedule`、`page`、`page_size`（≤100）。`has_schedule=true` 依 `next_run_at`（NULL 最後），否則依 `updated_at` 新到舊。`meta`：page、page_size、total、schedule_timezone | read |
| GET | `/projects/{pid}/automation-flows` | 同上，限定 Project；看不到 404 | read |
| POST | `/projects/{pid}/automation-flows` | `{name, description?, trigger_event_type, cron?, definition, note?}`；觸發型別要在白名單；`schedule.tick` 必填 cron（5 欄位，正規化成單一空白），其他型別帶 cron 422；建版本 1、`draft`、`manual`；同 Project 同名 409。201 `FlowData`。稽核 `automation.flow.create` | 管理 |
| GET | `/automation-flows/{id}` | `FlowData` | read |
| PATCH | `/automation-flows/{id}` | 只改有送的 `name`、`description`、`trigger_event_type`、`cron`；觸發改離排程時 cron 自動清空；啟用中且排程變更時重算 `next_run_at`。稽核 `automation.flow.update` `{fields}` | 管理 |
| GET | `/automation-flows/{id}/versions` | `VersionData[]`（不含定義），新到舊 | read |
| GET | `/automation-flows/{id}/versions/{version}` | `VersionDetail`（含 `definition`） | read |
| POST | `/automation-flows/{id}/versions` | `{definition, note?}` → 版本號＝current+1；啟用中的流程**不會**自動推送。201。稽核 `automation.flow.version.create` `{version, node_count}` | 管理 |
| POST | `/automation-flows/{id}/activate` | 推送目前版本到 n8n 並啟用（見下方「啟用」）；已啟用時用最新版本覆寫。AI 產生的流程定義裡還有外部連線佔位時 409 `AUTOMATION_CONNECTION_REQUIRED`（P6-g2 #72，要用 `confirm`） | 管理 |
| POST | `/automation-flows/{id}/confirm` | 確認啟用 AI 產生的流程（P6-g2 #72，見下方〈AI 產生的流程〉）：body `{connections?: {連線 key: 外部連線 ID}}`，綁定外部連線（必要時產新版本）後推送並啟用，回 `FlowData` | 管理 |
| POST | `/automation-flows/{id}/deactivate` | 平台先停，再盡力停用 n8n（見下方「停用」）。草稿 409；已停用 200 | 管理 |
| DELETE | `/automation-flows/{id}` | 只能刪 draft／disabled（啟用中 409「流程啟用中，請先停用再刪除」）；有 n8n workflow 且 key 已設定時盡力刪除 n8n 那邊。硬刪除（版本、執行紀錄、副本事件一起刪）。稽核 `automation.flow.delete` `{name, status, n8n_deleted}` | 管理 |
| POST | `/projects/{pid}/automation-flows/disable-all` | 一鍵停用 Project 全部啟用中的流程（一個交易），再逐一盡力停用 n8n。回 `{disabled_count, flow_ids, n8n_failed: [{flow_id, message}]}`。稽核 `automation.flows.disable_all`（resource_type `project`） | 只有 `automation.manage` |
| GET | `/automation-flows/{id}/runs` | `RunData[]` 分頁（`status` 篩選，新到舊）；`event_type` 由 outbox 帶出 | read |
| POST | `/automation/runs/report` | n8n 回報執行狀態（見下方「執行回報」） | HMAC 簽章，不需登入 |
| POST | `/automation/runs/{run_id}/rerun` | 重跑失敗的執行（見下方「重跑」）。201 `RunData` | 管理（依執行紀錄的流程） |

`FlowData`：`id`、`project {id, name}`、`name`、`description`、`trigger_event_type`、`cron`、`status`
（draft／active／disabled）、`source`、`current_version`、`active_version`、`n8n_workflow_id`、`next_run_at`、
`last_run {id, status, started_at, finished_at, created_at} | null`、`can_manage`、`created_by {id, username} | null`、
`activated_at`、`created_at`、`updated_at`、`source_task_id`（AI 產生的流程：產生它最新一版的生成任務，否則 null；任務刪除後為 null）、`agent`（只有 `source=agent` 才有，否則 null；P6-g2 #72）：`{key, summary, manual_inputs: [{item, reason}], connections: [{key, type（smtp／teams_webhook／http）, purpose}]}`，來自 Agent 交的流程規格（`automation_flows.agent_spec`；連線 ID 不回傳）。列表的 `last_run` 用 `DISTINCT ON (flow_id)` 一次查完。
`VersionData`：`id`、`flow_id`、`version`、`node_types`、`node_count`、`note`、`created_by`、`created_at`；
`VersionDetail` 另有 `definition`。`RunData`：`id`、`flow_id`、`flow_version`、`event_id`、`event_type`、
`n8n_execution_id`、`status`（queued／running／succeeded／failed）、`started_at`、`finished_at`、`error`、
`rerun_of`、`created_at`。

**定義驗證**：序列化後 ≤ 512 KB、`nodes` 是 1～200 個節點的陣列、`connections` 是物件、每個節點有非空的
`type` 與不重複的 `name`，否則 422 `AUTOMATION_DEFINITION_INVALID`（`details: [{index, problem}]`）；
節點型別不在白名單 422 `AUTOMATION_NODE_NOT_ALLOWED`（`details` 列出**全部**違規 `[{name, type}]`）；
觸發節點（`n8n-nodes-base.webhook`、`n8n-nodes-jb-one.jbOneEventTrigger`）不是剛好一個 422
`AUTOMATION_DEFINITION_INVALID`。存入時只留 `nodes`、`connections`、`settings`。白名單見
`ALLOWED_NODE_TYPES`（或 `GET /automation/catalog`）。

**啟用**：鎖住流程列 → `N8N_API_KEY` 未設定 503 `N8N_NOT_CONFIGURED` → 組 workflow（觸發節點的 path 改寫成
`jb-one-flows/{flow_id}`、`httpMethod=POST`、`webhookId=flow_id`；字串裡的 `__JB_ONE_WEBHOOK_SECRET__` 換成
`N8N_WEBHOOK_SECRET`、`__JB_ONE_FLOW_ID__` 換成流程 ID；丟掉 credentials；只送 name、nodes、connections、settings）
→ 已有 n8n workflow 就 `PUT`（404 改建立）否則 `POST` → `activate`。任何一步失敗：狀態不變（新建的
workflow id 保留）、502 `N8N_SYNC_FAILED`「n8n 同步失敗：…」`details: [{step, status, message}]`，寫稽核
`automation.flow.activate_failed`。成功：`active`、`active_version`＝目前版本、排程型算 `next_run_at`，稽核
`automation.flow.activate` `{version, n8n_workflow_id}`。

**停用**：平台先停（`disabled`、清 `next_run_at`、這條流程未送出的副本事件改 failed「流程已停用，未投遞」），
commit 後才呼叫 n8n deactivate；n8n 失敗或 key 未設定仍回 200，`meta: {n8n_synced: false, n8n_error}`
（n8n 找不到 workflow 視為已同步）。稽核 `automation.flow.deactivate`。

**執行回報**（`POST /automation/runs/report`）：簽章與事件投遞相同——`X-JB-Timestamp`（Unix 秒）、
`X-JB-Signature: sha256=HMAC-SHA256(N8N_WEBHOOK_SECRET, "{timestamp}." + 原始 body)`，時間差 ±300 秒；
`N8N_WEBHOOK_SECRET` 未設定 503，缺簽章或不符 401。body：`{flow_id, event_id?, n8n_execution_id?(≤64),
status: running|succeeded|failed, error?(≤4000，存前 2000 字), started_at?, finished_at?}`。流程不存在 404；
`event_id` 有帶但不存在或不是送給這條流程的副本 404。對應規則：同流程同 `n8n_execution_id` 的紀錄 →
更新；否則同流程同 `event_id`、還沒有 execution id 的 queued 紀錄（重跑建立的）→ 更新並補 execution id；
都沒有 → 新增（`flow_version`＝目前啟用版本）。終態（succeeded／failed）不會被 running 蓋回；終態缺
`finished_at` 補現在。轉成 failed 時同一個交易寫稽核 `automation.run.failed`
`{run_id, event_id, n8n_execution_id, error（前 500 字）}`。回 `{run_id, status}`。範例 Code 節點見
`integrations/n8n/README.md`。

**重跑**：執行紀錄要是 failed（否則 409）、流程要 active（否則 409「流程未啟用，請先啟用再重跑」）。原事件還在：
用原事件的型別、Project、觸發者、發生時間與 payload（加 `rerun_of_event_id`、`flow_id`）發一筆**新的**副本事件
（新事件 ID）；原事件已清掉：排程型發一筆新的 `schedule.tick`（`scheduled_for`＝現在、加 `rerun_of_run_id`），
其他型別 409「原事件已不存在，無法重跑」。另建一筆 queued 執行紀錄（`event_id`＝新事件、`rerun_of`）。稽核
`automation.run.rerun` `{flow_id, run_id, new_run_id, event_id}`。

稽核的 `resource_type` 一律 `automation_flow`（`resource_id`＝流程 ID），一鍵停用是 `project`。

### AI 產生的流程（Workflow Agent，P6-g2 #72，ADR-0022）

任務樹的 `automation` 階段（A08）把需求裡的通知、提醒、排程寄送報表與外部串接設計成流程，由 worker 寫成**草稿**：`source=agent`、`status=draft`、版本 1，不啟用、不同步 n8n。流程的 `agent_key`（同 Project 唯一）讓後續的需求修改沿用同一條流程：同 key 的流程定義或觸發有變才產新版本（`current_version` 加一、舊版本不改），沒變不產新版本；**流程啟用中時不改觸發事件型別與 cron**（已在 n8n 跑的版本是照原本的觸發設計的），新版本也不會自動推送，要按「啟用新版本」（`activate`）。名稱與同 Project 其他流程重複時加「（AI）」「（AI 2）」…。Agent 只能使用 6 種節點（收件人解析、送 Email、送 Teams、呼叫外部連線／匯出報表、等待、IF），**不能用 Code 節點**；觸發節點、篩選事件的 IF 與回報執行結果節點由平台編譯時補上。寫入前平台再用 `validate_definition`、`normalize_cron` 驗一次，節點限於 Agent 編譯得出的型別。

Agent 不知道外部連線的 ID，定義裡放佔位 `__JB_ONE_CONNECTION_<KEY>__`（`<KEY>` 是規格裡連線 key 的大寫）。有佔位的流程不能啟用，要先「確認啟用」。

**`POST /automation-flows/{id}/confirm`**（工作區右欄「自動化流程草稿」的「確認啟用」）：

- **權限**：同 `activate`，「管理」（`automation.manage`，或 Project 的 owner 成員、部門範圍內的 `projects.manage`）；看不到流程 404、不是管理者 403、Project 已封存 409。
- **請求**：`{connections?: {<連線 key>: <外部連線 ID>}}`，可省略或給 `{}`。每個佔位要換成一條**啟用中、允許這個 Project、類型相符**（`smtp`／`teams_webhook`／`http`）的外部連線：請求有指定就驗證後使用；沒指定而且剛好一條可用就自動用；沒有或有多條可用而沒指定 → 409。
- **流程**：鎖住流程列 → 有佔位就換成連線 ID、經 `validate_definition` 後產新版本（`current_version` 加一，`note`＝「確認啟用：綁定外部連線」），綁定記在 `agent_spec.connections[].connection_id`（Agent 之後重新產生同一條流程、同 key 同類型時沿用，不用再選一次）→ 沒有佔位（已綁過）就不產新版本 → 推送目前版本到 n8n 並啟用（同 `activate`，見上方「啟用」）。
- **回應**：200 `SuccessResponse[FlowData]`（`status=active`、`active_version`＝綁定後的版本）。
- **稽核**：有產新版本時 `automation.flow.version.create` `{version, node_count, connections: {key: 連線 ID}}`，之後是 `automation.flow.activate`（同 `activate`）。
- **錯誤**：
  - 409 `AUTOMATION_CONNECTION_REQUIRED`：還有佔位沒有可用的連線。`details` 是每個缺的連線 `[{key, type, purpose, candidates: [{id, name}]}]`（`type` 是規格宣告的連線類型，查不到宣告時為 null；`candidates` 是這個專案可用的同類型連線，只有 `id` 與 `name`，沒有設定與憑證，可能是空陣列）。訊息請使用者選擇連線；`candidates` 為空時要請 IT Admin 在「自動化中心 › API 整合」建立連線並允許這個專案。
  - 409 `CONFLICT`：流程不是 AI 產生的（`source` 不是 `agent`，請直接用 `activate`）、Project 已封存。
  - 422 `VALIDATION_ERROR`：`connections` 的 key 不是這條流程的佔位（`details: [{key}]`）、指定的連線不存在、已停用、類型不符或沒有允許這個專案（`details: [{key, type, purpose, candidates}]`）；綁定後的定義沒通過驗證時為 `AUTOMATION_DEFINITION_INVALID`／`AUTOMATION_NODE_NOT_ALLOWED`。
  - 502 `N8N_SYNC_FAILED`、503 `N8N_NOT_CONFIGURED`：同 `activate`。推送失敗時流程狀態不變，但已綁定連線的新版本會保留（已沒有佔位），排除 n8n 問題後再按一次確認啟用或 `activate` 即可。
  - 401、404 同其他流程端點。

**稽核**：Agent 寫入草稿是**系統**操作（`actor` 為系統）：新流程 `automation.flow.create`（`details`：`project_id`、`name`、`trigger_event_type`、`cron`、`node_types`、`source: "agent"`、`source_task_id`），新版本 `automation.flow.version.create`（`details`：`version`、`node_count`、`source: "agent"`、`source_task_id`、`trigger_kept`）。人手動建立的流程沒有 `details.source`。

## 錯誤碼

統一格式見上方「統一回應格式」。`code` 一律是下列字串之一；前端依 `code` 判斷，`message` 是給人看的繁體中文。

### 通用

| HTTP | `code` | 情境 |
|---|---|---|
| 401 | `UNAUTHORIZED` | 沒帶、過期或無效的 access／refresh token；SSE ticket 無效；告警 webhook 的共享密鑰沒帶、錯誤或未設定；runtime 的內部介面密鑰沒帶、錯誤或未設定（#82）；runtime 的 API 金鑰無效、已撤銷、已過期、環境或應用不符、建立者已停用，或用在資料 API 以外的路由（P6-d2 #67） |
| 401 | `INVALID_CREDENTIALS` | 帳號或密碼錯誤（不區分原因） |
| 400 | `INVALID_CURRENT_PASSWORD` | 改密碼時目前密碼不正確 |
| 403 | `FORBIDDEN` | 沒有權限碼、不是專案 owner／管理者、超出部門範圍 |
| 404 | `NOT_FOUND` | 路徑或資源不存在；**看不到的專案、任務、文件也回 404**（不洩漏是否存在） |
| 405 | `METHOD_NOT_ALLOWED` | 方法不允許（例如 `POST /agents`，ADR-0005） |
| 409 | `CONFLICT` | 重複（員工編號、email、部門代碼、角色代碼、專案成員）、內建角色唯讀、角色仍有使用者指派、不能停用自己或最後一位 System Admin、已封存的專案或對話不能寫入、已結束的任務不能取消、同一對話已有進行中任務、Agent 停用或未實作、已有進行中的資料庫備份、異常紀錄的狀態轉換不合法（`details`：`[{status, allowed}]`）或已關閉不能再指派；`details` 可帶 `{row, field, message}` |
| 409 | `AGENT_PLATFORM_LOGIC` | `PATCH /agents/{id}`：平台邏輯的 Agent（`platform_logic=true`，目前 A09、A10、A11）不呼叫模型，不能調整模型、Token 預算、逾時或重試（P5-c #74） |
| 422 | `VALIDATION_ERROR` | 請求驗證失敗；`details` 是 `{loc, msg, type}`，不回傳輸入值；附件類型、大小、檔頭、解析失敗也是 422 |
| 429 | `RATE_LIMITED` | 登入、refresh、SSO 超過限流；runtime：API 金鑰超過 `rate_limit_per_minute`（帶 `Retry-After`，P6-d2 #67） |
| 503 | `SERVICE_UNAVAILABLE` | 依賴服務不可用（健康檢查）；任務佇列不可用（`POST /ai/generate`，任務記為 failed；`POST /ops/backups/run`，備份紀錄記為 failed；`POST /applications/{id}/deployments`，部署記為 failed）；專案摘要重新整理時模型失敗 |
| 422 | `DSL_INVALID` | Application DSL 驗證失敗（`create_app_version`，生成流程的 `app_release`（#86）與匯入腳本使用；runtime 的 `POST /runtime/internal/deployments` 也回這個碼）；`details` 是 `[{path, code, message}]`，`path` 為 JSON 路徑如 `$.entities[0].type`；`app.code` 與應用代碼不同時是 `$.app.code`、`app.code_mismatch` |
| 403 | `APP_ACCESS_DENIED` | runtime（manifest、記錄、名錄）：使用者在這個應用沒有任何應用角色（#82、#83）；明細、異動紀錄、簽核鏈、核准／退回則是「沒有角色而且不是這筆的核准人」（#84） |
| 404 | `APP_NOT_FOUND` | runtime：找不到這個應用（manifest、記錄、名錄、簽核、Dashboard、待簽、內部的重設測試資料，#82～#84） |
| 409 | `RECORD_NOT_EDITABLE` | runtime：實體有簽核流程，記錄目前的狀態不是 `editable: true`，不能修改或刪除（PATCH、DELETE，#83） |
| 409 | `INVALID_TRANSITION` | runtime：目前狀態不能執行這個 transition、`condition` 不成立、已有進行中的簽核、沒有進行中的簽核、這一關已經簽過（#84） |
| 409 | `APPROVER_INACTIVE` | runtime：`all` 會簽時其他群的核准人都已停用，這一關無法全部同意（#84） |
| 422 | `APPROVER_UNRESOLVED` | runtime：送出時解析不到核准人（找不到部門主管、user 欄位沒有值或停用、角色沒有成員、員工編號不存在），`details: [{step, group, type, message}]`（#84） |
| 504 | `REPORT_TIMEOUT` | runtime：報表查詢超過 `RUNTIME_REPORT_STATEMENT_TIMEOUT_MS`（`SET LOCAL statement_timeout`，P6-e #66）；縮小日期區間或加上篩選條件再試 |
| 413 | `REPORT_TOO_LARGE` | runtime：報表匯出檔超過 `RUNTIME_REPORT_EXPORT_MAX_BYTES`（P6-e #66） |
| 404／409 | `APP_NOT_DEPLOYED` | 還沒有部署到該環境（測試環境「還沒有部署到測試環境」、正式環境「還沒有發布到正式環境」）：runtime 的 manifest、記錄、名錄、簽核、Dashboard 是 404；`POST /applications/{id}/test-data/reset` 沒有測試版本是 409；`rollback_production` 還沒發布是 409 |
| 409 | `DEPLOYMENT_IN_PROGRESS` | 這個應用有 `queued`／`running` 的部署：不能再部署、也不能重設測試資料（測試與正式環境各算各的；正式環境只有內部函式會碰到） |
| 503 | `RUNTIME_NOT_CONFIGURED` | 重設測試資料、`GET /me/inbox`、申請發布與回復預覽（正式環境 dry-run，P5-e2）時 api 尚未設定 `RUNTIME_INTERNAL_SECRET` |
| 503 | `RUNTIME_UNAVAILABLE` | 重設測試資料、`GET /me/inbox`、申請發布與回復預覽時 runtime 連不上、逾時或回錯誤（重設測試資料的細節寫進稽核 `application.test_data_reset` 的 `error_code`） |
| 410 | `PUBLISH_ENDPOINT_REMOVED` | `POST /applications/{id}/publish`：端點已移除，改用發布申請（`POST /applications/{id}/releases`，ADR-0008）；看得到應用的人一律回這個（P5-e2 #77；P4-f 時是 501） |
| 503 | `GIT_NOT_CONFIGURED` | 重建應用 repo 時尚未設定 Gitea（`GITEA_URL`、`GITEA_ADMIN_TOKEN`） |
| 503 | `GIT_PROVISION_FAILED` | 重建應用 repo 失敗（Gitea 不可用、權限不足等），原因在 `message` 與 `repo.last_error_code`：`GIT_UNAVAILABLE`、`GIT_PERMISSION_DENIED`、`GIT_CONFLICT`、`GIT_NOT_FOUND`、`GIT_REQUEST_REJECTED`（`integrations/git/jb_one_git/errors.py`） |
| 其他 4xx／5xx | `HTTP_ERROR` | 其他 `HTTPException` |
| 500 | `INTERNAL_ERROR` | 未預期例外；不含 stack trace，完整內容只寫進伺服器日誌 |

### 發布申請與核准（`api/v1/releases.py`，P5-e2 #77）

| HTTP | `code` | 情境 |
|---|---|---|
| 409 | `RELEASE_GATE_FAILED` | 發布閘門有不通過的項目（Project 已封存、版本已是正式版本、不是目前測試版本或最近一次測試部署不是它且成功、資安掃描沒過、`RELEASE_REQUIRE_QA_PASSED=true` 時 QA 沒過）；多項不通過時也是這個碼。`details` 列出每一項未通過的閘門（`key`、`label`、`message`、`code`、`fields`）。建立申請與最後一段核准時都檢查 |
| 409 | `RELEASE_SCHEMA_BLOCKED` | 正式環境 dry-run 會擋下這個版本的資料結構變更（改欄位型別或關聯實體、縮短長度、改必填或唯一等），正式部署不會成功：申請直接被拒，`details` 是擋下的欄位與建議，修改 DSL 後重新產生版本 |
| 409 | `RELEASE_BASE_CHANGED` | 申請當時的正式版本已經不是目前的正式版本（另一個發布或回復剛完成）：建立申請的競爭情況回這個；核准後 worker 部署前才發現的，申請轉 `failed`（`error_code`）。要重新申請 |
| 409 | `RELEASE_IN_PROGRESS` | 同一個應用已有 `pending`、`owner_approved`、`approved`、`deploying` 的申請（部分唯一索引也保證） |
| 409 | `RELEASE_INVALID_TRANSITION` | 順序錯誤或狀態不對：IT Admin 階段在 owner 階段通過前核准、已 `rejected`／`approved`／`deployed` 等不能再核准或退回、不能取消 |
| 409 | `SERVICE_MIGRATION_UNSUPPORTED` | 閘門：版本有程式碼服務自帶 migration（或無法確認），服務 migration 機制完成前不能上正式環境（ADR-0020；與 P5-e1 部署日誌同一個代碼） |
| 409 | `SECRETS_NOT_CONFIGURED` | 閘門：正式環境的應用憑證沒有設定齊全；`details` 只列名稱，不列值 |

另外會用到通用的 401、403（不是成員、不符合核准資格、申請者核准自己的申請、owner 階段的核准者核准 IT Admin 階段、沒有 `releases.approve.admin`）、404（看不到應用或申請）、409 `CONFLICT`（已退回的版本、回復目標就是目前版本或從沒在正式環境成功過）、409 `APP_NOT_DEPLOYED`（回復時還沒發布）、409 `DEPLOYMENT_IN_PROGRESS`、422 `VALIDATION_ERROR`、503 `SERVICE_UNAVAILABLE`（佇列無法使用）、503 `RUNTIME_NOT_CONFIGURED`／`RUNTIME_UNAVAILABLE`（申請與回復預覽要 dry-run）。

### QA 執行（`api/v1/qa.py`、runtime 內部介面，P5-b1 #75）

| HTTP | `code` | 情境 |
|---|---|---|
| 409 | `QA_RUN_IN_PROGRESS` | 同一個應用已有 `queued`／`running` 的 QA 執行（部分唯一索引也保證）；任務樹的 `testing` 階段遇到時階段失敗（`qa_error`） |
| — | `QA_FAILED` | 不是 HTTP 錯誤碼：任務樹 `testing` 子任務失敗的 `detail_code`（失敗原因 `qa_failed`），QA 有案例沒有通過 |
| — | `QA_ENVIRONMENT_UNAVAILABLE` | 不是 HTTP 錯誤碼：QA 執行 `error` 的 `error_code`（runtime 不可用、prepare 失敗、DSL 無法產生測試），以及 `testing` 子任務失敗的 `detail_code`（失敗原因 `qa_error`）。整次逾時的 `error_code` 是 `QA_RUN_TIMEOUT` |
| 409 | `QA_NOT_PREPARED` | runtime 的 `POST /runtime/internal/qa/{code}/execute`：這個應用沒有 prepare 過、登記已過期或已 teardown |

另外會用到通用的 401、403（不是成員也沒有 `applications.manage`）、404、409 `CONFLICT`（已封存的專案、取消已結束的執行）、409 `APP_NOT_DEPLOYED`（沒有測試版本或版本沒有成功部署到測試環境）、422、503 `SERVICE_UNAVAILABLE`。

### 自動化流程（`api/v1/automation_flows.py`，#62）

| HTTP | `code` | 情境 |
|---|---|---|
| 422 | `AUTOMATION_NODE_NOT_ALLOWED` | 定義含有不在白名單的節點；`details` 是全部違規 `[{name, type}]` |
| 422 | `AUTOMATION_DEFINITION_INVALID` | 定義格式錯誤、觸發節點不是剛好一個；`details` 是 `[{index, problem}]` |
| 409 | `AUTOMATION_CONNECTION_REQUIRED` | AI 產生的流程（P6-g2 #72）還有外部連線佔位沒有換成連線：`POST /automation-flows/{id}/confirm` 沒指定且沒有剛好一條可用的連線，或 `POST /automation-flows/{id}/activate` 遇到佔位；`details` 是 `[{key, type, purpose, candidates: [{id, name}]}]` |
| 502 | `N8N_SYNC_FAILED` | 啟用（含確認啟用）時推送到 n8n 失敗（狀態不變）；`details` 是 `[{step, status, message}]` |
| 503 | `N8N_NOT_CONFIGURED` | 啟用時 `N8N_API_KEY` 未設定 |

cron 格式錯誤、觸發型別不在白名單是 422 `VALIDATION_ERROR`；回報簽章錯誤 401 `UNAUTHORIZED`。

### AI 任務（`app/services`、`api/v1/ai_tasks*.py`）

| HTTP | `code` | 情境 |
|---|---|---|
| 429 | `AI_MONTHLY_BUDGET_EXCEEDED` | 本月 AI 成本已達 `AI_MONTHLY_BUDGET_TWD`，`POST /ai/generate` 拒絕新任務（寫稽核 `ai.generate.rejected`） |
| 409 | `AI_RETRY_LIMIT_REACHED` | 任務的 `retry_count` 已達 `max_retries`，不能再重新執行 |

### AI Gateway（`integrations/llm/jb_one_llm/errors.py`；HTTP 狀態由 Gateway 決定）

| HTTP | `code` | 情境 |
|---|---|---|
| 402 | `AI_BUDGET_EXCEEDED` | 單次呼叫會超過任務剩餘預算，或本月上限已達 |
| 422 | `AI_MAX_TOKENS_EXCEEDED` | `max_tokens` 超過 `AI_MAX_TOKENS_PER_CALL` |
| 503 | `AI_PROVIDER_NOT_CONFIGURED` | Provider 沒有設定（例如缺 `ANTHROPIC_API_KEY`、embedding 缺 `VOYAGE_API_KEY`／`OPENAI_API_KEY`） |
| 501 | `AI_PROVIDER_NOT_IMPLEMENTED` | 對話的 OpenAI、Local 只有骨架 |
| 503 | `AI_CIRCUIT_OPEN` | 熔斷中，回應帶 `Retry-After` |
| 429 | `AI_PROVIDER_RATE_LIMITED` | 供應商 429 且重試耗盡 |
| 502 | `AI_PROVIDER_UNAVAILABLE` | 供應商 5xx 或連線失敗且重試耗盡 |
| 504 | `AI_PROVIDER_TIMEOUT` | 供應商逾時（不重試，但計入熔斷） |
| 502 | `AI_PROVIDER_REJECTED` | 供應商拒絕請求（4xx）；embedding 回傳的向量數量或維度與 `AI_EMBEDDING_DIMENSIONS` 不符也是這個碼（不重試） |

### 程式碼服務代理（`api/v1/service_proxy.py`，#49）

| HTTP | `code` | 情境 |
|---|---|---|
| 413 | `PAYLOAD_TOO_LARGE` | 請求內容超過 `SERVICE_PROXY_MAX_BODY_BYTES` |
| 502 | `SERVICE_UNREACHABLE` | 連不到程式碼服務 |
| 502 | `SERVICE_SIGNATURE_REJECTED` | 服務回 401（拒絕了平台的簽章）；不原樣轉回 401，避免前端誤判登入過期而 refresh |
| 503 | `SERVICE_NOT_DEPLOYED` | 沒有該環境的版本（測試：沒有測試版本；正式：還沒發布）、沒有該環境成功的部署，或 `plan.services` 裡沒有這個服務／內容不合格 |
| 403 | `APP_ACCESS_DENIED` | 正式環境的程式碼服務代理路徑：使用者在這個應用沒有任何應用角色（P5-e2 #77） |
| 504 | `SERVICE_TIMEOUT` | 服務逾時（`SERVICE_PROXY_TIMEOUT_SECONDS`，預設 30 秒） |

另外會用到通用的 401、403（測試環境：不是專案成員）、404（應用代碼不存在、看不到、專案已封存、服務名稱格式不合格、路徑含 `.`／`..`）。

### 程式碼服務的建置、程式碼階段與部署（不是 HTTP 錯誤碼）

這些代碼出現在建置（`code_service_builds.error_code`、`build.failed` 事件）、任務失敗的 `error.detail_code`（見下一節）與部署（`deployments.log[].error_code`、`deploy.rolled_back` 事件），**不會直接當成 HTTP 回應的 `error.code`**。

建置（`code_service_builds.error_code`）：

| 代碼 | 意思 |
|---|---|
| `CHECKS_FAILED` | 任一品質檢查未通過（`failed_checks` 列出名稱）；資安掃描（semgrep／trivy_image／gitleaks）有達到門檻、未被例外蓋掉的 finding 也是這個（交給 Agent 修） |
| `SECURITY_GATE_BLOCKED` | 合併後的正式 image（`trigger=merge`）的 `trivy_image` 沒過，**沒有推送**；部署階段（任務 `error.detail_code`）也以這個代碼失敗（P5-c #74） |
| `SECURITY_DB_STALE` | 弱點資料庫（Trivy DB）過期（超過 `SECURITY_DB_MAX_AGE_HOURS`）或不存在，`trivy_image` 為 `error`、擋下建置（平台問題，不交給 Agent；請確認 ops-worker 的 security_db_refresh，P5-c #74） |
| `SANDBOX_BUILD_FAILED` | image 建不起來（Dockerfile 或相依套件的問題，程式碼本身的錯，交給 Agent 修） |
| `SANDBOX_SOURCE_INVALID` | 服務目錄不合規則（非文字檔、檔案太多或太大、路徑跳出服務目錄，交給 Agent 修） |
| `SANDBOX_UNAVAILABLE` | Docker 連不上、base image 或資安掃描 image 不存在、掃描工具無法執行、推送 registry 失敗（平台問題，不交給 Agent） |
| `QUEUE_UNAVAILABLE` | 無法排入 sandbox 佇列（建置記為 failed） |
| `REPO_NOT_READY` | 應用 repo 還沒建立完成或沒有 Agent token |
| `STALE_BUILD` | 超過 2 小時沒結束的建置（sandbox-worker 中途停止），被重試時標成失敗 |
| `INTERNAL_ERROR` | 建置時的非預期例外；建置轉 failed、Gitea 狀態 error，名額照常釋放 |

程式碼階段與測試環境部署階段（任務 `error.detail_code`，`error.code` 是上一節的原因代碼）：

| 代碼 | 意思 |
|---|---|
| `CODE_CHECKS_FAILED` | 自動修正 N 輪後檢查仍未通過，需要人處理（PR 保留不合併） |
| `CODE_BUILD_PLATFORM_ERROR` | 建置因平台問題沒有完成，不交給 Agent 修 |
| `CODE_BUILD_TIMEOUT` | 這次生成的建置合計等待時間達 `CODE_BUILD_TOTAL_TIMEOUT_SECONDS` |
| `CODE_NO_APPLICATION`、`CODE_CONTRACT_NOT_CONFIRMED`、`CODE_CONTRACT_INVALID` | 專案沒有 Application、找不到已確認的服務合約、合約格式不符 |
| `CODE_NOT_CONFIGURED`、`CODE_REPO_NOT_READY` | worker 沒設 `SECRETS_ENCRYPTION_KEY`；應用 repo 或 Agent token 還沒建好 |
| `AI_AGENT_DISABLED` | 合約有該 Agent 要處理的服務，但 Agent 停用 |
| `DEPLOY_NOT_CONFIGURED` | worker 沒有 Gitea 管理 client（`GITEA_ADMIN_TOKEN`） |
| `DEPLOY_NO_DSL` | 應用還沒有任何 DSL 版本，無法產生可部署的版本 |
| `DEPLOY_MANIFEST_INVALID` | main 的 `jb-one.manifest.json` 讀不到或沒有這個服務 |
| `DEPLOY_MERGE_FAILED` | 合併閘門或合併失敗：PR 已被關閉、已合併的不是建置過的 commit、head 在檢查之後變了 |
| `DEPLOY_RELEASE_BUILD_FAILED` | main commit 的正式 image 建置或推送失敗 |
| `SECURITY_GATE_BLOCKED`、`SECURITY_DB_STALE` | 正式 image 的資安掃描沒過（沒有推送）、弱點資料庫過期；見上表（P5-c #74） |
| `DEPLOY_ROLLED_BACK` | 新版本服務起不來或健康檢查失敗，已自動退回上一版（PR 已合併） |
| `DEPLOY_FAILED` | 其他部署失敗 |
| `DEPLOY_SUPERSEDED` | 等待憑證的部署被新的部署取代，AI 任務不再等待 |

部署（`deployments.log[].error_code`、`deploy.rolled_back.error_code`）：

| 代碼 | 意思 |
|---|---|
| `DEPLOYMENT_REJECTED` | runtime 判定有破壞性變更（ADR-0015），版本與應用都不動 |
| `SERVICE_MIGRATION_UNSUPPORTED` | 正式部署：版本有程式碼服務自帶 migration（或無法確認），服務 migration 機制完成前不能上正式環境；不備份、不碰 schema、不啟動 container（ADR-0020，P5-e1） |
| `APP_BACKUP_FAILED` | 正式部署前的應用 schema 備份失敗（或無法派到 ops 佇列）：runtime 沒被呼叫、schema 不動 |
| `APP_HEALTH_CHECK_FAILED` | 正式部署的 runtime 應用健康檢查在重試後仍未通過：觸發自動回復 |
| `SECRETS_MISSING` | 缺應用憑證（部署停在 `waiting_secrets`，日誌帶 `missing_secrets`；測試與正式各看自己環境的憑證） |
| `SUPERSEDED` | 等待憑證的舊部署被新的部署取代 |
| `DEPLOY_ABORTED` | 生成流程的 `app_release` 階段逾時或被取消，還在 `queued`／`running` 的部署被標成 failed（測試版本不切換，#86；按「重新執行」） |
| `QUEUE_UNAVAILABLE` | 無法排入 `agents` 佇列（`POST …/deployments`、回復回 503） |
| `SERVICE_START_FAILED`、`SERVICE_HEALTH_CHECK_FAILED`、`STEP_TIMEOUT` | 服務 container 起不來、健康檢查沒過、部署步驟逾時：觸發自動退回 |
| `SERVICE_DEPLOY_NOT_CONFIGURED`、`SERVICE_VERSION_INVALID` | worker 沒設服務部署所需的金鑰；版本的 `services` 內容不合格 |
| `SERVICE_IMAGE_REJECTED` | image 不是設定的 registry、或不是以 digest 鎖定 |
| `SERVICE_SECRETS_UNREADABLE` | 部署交給 sandbox-worker 的環境變數解不開（`SECRETS_ENCRYPTION_KEY` 不一致） |
| `SERVICE_DEPLOY_SUPERSEDED`、`SERVICE_DEPLOY_EXPIRED` | 已有較新的部署，這份舊的服務工作直接放棄；工作超過期限不執行（只移除自己新建的 container） |

### 任務失敗原因（`agent_tasks.error.code`，不是 HTTP 錯誤碼）

`budget_exceeded`、`timeout`、`provider_unavailable`、`provider_error`、`attachment_parse_failed`、`monthly_budget_exceeded`、`agent_error`、`queue_unavailable`、`dsl_invalid`、`deploy_rejected`、`deploy_failed`、`qa_failed`、`qa_error`（P5-b1 #75）、`automation_invalid`（P6-g2 #72）；對照表見「AI 任務規則」的失敗原因。`detail_code` 可能是 Gateway 錯誤碼，或 `AI_TASK_TIMEOUT`、`AI_QUEUE_UNAVAILABLE`、`AI_ATTACHMENT_UNREADABLE`、`AI_AGENT_ERROR`、`AI_INVALID_OUTPUT`、`AI_NO_REQUIREMENTS`（架構設計找不到需求文件）、`AI_DSL_INVALID`、`AI_NO_PREVIOUS_STAGE`（Metadata 階段找不到前面階段的產出，請重新執行任務）、`AI_OUTPUT_TRUNCATED`、`APP_DEPLOY_REJECTED`、`APP_DEPLOY_FAILED`、`APP_RUNTIME_UNAVAILABLE`、`APP_DEPLOYMENT_IN_PROGRESS`（#86 的 Metadata 階段）、`QA_FAILED`、`QA_ENVIRONMENT_UNAVAILABLE`（P5-b1 #75 的測試階段）、`AI_AUTOMATION_INVALID`（P6-g2 #72 的自動化流程階段：多次修正後流程規格仍不合格，或寫入草稿前平台驗證不通過）。另外 Agent 流程自己丟的代碼：`AI_EMPTY_REQUEST`（對話裡沒有可以分析的需求內容）、`AI_AGENT_NOT_IMPLEMENTED`（階段對應的 Agent 尚未提供）、`AI_CODE_TURNS_EXCEEDED`（程式碼階段的工具迴圈超過輪數上限）、`CODE_BUILD_NOT_PASSED`（建置與檢查階段發現服務的最新建置沒有通過或不是分支 head，例如有人在 Gitea 直接 push）、`AI_TASK_STUCK`（Maintenance Agent 的白名單動作停止「卡住超過逾時」的任務、準備重跑時，舊任務記下的原因）；`AI_GATEWAY_ERROR` 是 Gateway 錯誤的基底代碼。

### 外部連線（#61）

| HTTP | `code` | 情境 |
|---|---|---|
| 503 | `INTEGRATIONS_NOT_CONFIGURED` | 沒有設定 `INTEGRATIONS_ENCRYPTION_KEY`（管理端點與 resolve） |
| 503 | `INTEGRATIONS_KEY_MISMATCH` | resolve 時憑證解不開（加密金鑰與儲存時不符） |
| 409 | `INTEGRATION_DISABLED` | resolve 一條已停用的連線 |
| 403 | `INTEGRATION_PROJECT_NOT_ALLOWED` | resolve 時 Project 不在連線的允許清單內 |
| 401 | `INTERNAL_SIGNATURE_INVALID` | resolve 的簽章無效、過期或重放 |
| 503 | `INTERNAL_SERVICE_NOT_CONFIGURED` | 沒有設定 `INTERNAL_SERVICE_SECRET` |

名稱重複回通用的 409 `CONFLICT`；允許清單裡的 Project 不存在回 422 `VALIDATION_ERROR` 並列出 id。

### 通知與平台節點（#63）

| HTTP | `code` | 情境 |
|---|---|---|
| 401 | `INTERNAL_SIGNATURE_INVALID` | 通用內部簽章無效、過期、重放，或只帶 Bearer |
| 503 | `RUNTIME_NOT_CONFIGURED`／`RUNTIME_UNAVAILABLE` | 收件人規則 `current_approver` 要經 runtime 內部介面查目前簽核人（P6-a2 #68）；`app_role` 規則與匯出應用報表也要經 runtime（P6-e #66） |
| 413 | `REPORT_TOO_LARGE` | 匯出應用報表：檔案超過 runtime 的 `RUNTIME_REPORT_EXPORT_MAX_BYTES` 或平台的 `REPORT_ATTACHMENT_MAX_BYTES`（P6-e #66） |
| 504 | `REPORT_TIMEOUT` | 匯出應用報表：runtime 的查詢逾時（P6-e #66） |
| 422 | `INTEGRATION_TYPE_NOT_SUPPORTED` | 寄送用錯連線類型；代呼叫非 `http` 連線 |
| 502 | `INTEGRATION_INVOKE_FAILED` | 代呼叫時外部系統連不上、逾時或目標位址不允許 |

連線的允許清單、停用、解密錯誤沿用上表（`INTEGRATION_PROJECT_NOT_ALLOWED`、`INTEGRATION_DISABLED`、`INTEGRATIONS_KEY_MISMATCH`）。

### SSO（302 `?error=`，不是 JSON）

`SSO_NOT_LINKED`、`SSO_REJECTED`、`SSO_UNAVAILABLE`、`RATE_LIMITED`；`SSO_DISABLED` 是 404 JSON。見「認證」。

## 之後的端點

規格書第六章的 Application、Metadata、Testing、Deployment API：Application、版本、應用角色指派、部署、程式碼服務與建置、回復、版本比較、應用憑證已在 Phase 3～4 實作，發布申請與核准、正式環境手動回復在 Phase 5（P5-e2 #77）實作，Metadata Runtime 的記錄、簽核、待簽與 Dashboard 端點（`/runtime/*`）也已實作（見各章）。**Phase 4 票上規劃但還沒有的端點**：`POST /services/{id}/preview`（啟動預覽並回網址與到期時間；`DockerSandboxRunner.start_preview`／`stop_preview` 已有，API 與前端按鈕沒做）、查看 Gitea 設定與備份狀態的端點（權限碼 `gitea.admin` 已定義，沒有端點使用它）。Testing 由 Phase 5 的 QA Agent（P5-b1）實作。實作前要注意 ADR 的修改：

- 沒有 `POST /agents`；`PATCH /agents/{id}` 只能改執行設定（ADR-0005；已實作，見〈Agent 管理〉）。
- 規格書 6.5 的 `POST /ai/analyze`、`POST /ai/specifications` 不做，由 `POST /ai/generate` 的流程涵蓋。
- 生成請求沒有 `generation_mode`（ADR-0002）。
- 正式環境發布需要人工核准（ADR-0008；已實作，見〈發布申請與核准〉）。
- 回復的路徑維持 `/rollback`，中文稱「回復」。

規格書 6.11 的 Idempotency Key 尚未做；列表端點的分頁與排序各端點自訂（見各章），沒有統一的 `sort` 白名單機制。CORS 已設定（`CORS_ORIGINS`，`app/main.py` 的 `CORSMiddleware`）。
