# API 規格

反映 `apps/api` 目前（Phase 2 結束，加上 P4-a #47 的 Application 端點）的實作；端點清單與 FastAPI 實際註冊的路由逐一核對過。開發環境可看互動文件 <http://127.0.0.1:8000/docs>（`/openapi.json`）；`APP_ENV=production` 時兩者都關閉。

## 總覽

- **Base path**：`/api/v1`（健康檢查例外，在 `/health*`）。
- **認證**：除健康檢查、`/auth/login`、`/auth/refresh`、`/auth/logout`、SSO 兩個端點外，全部需要 `Authorization: Bearer <access token>`；沒帶或無效回 401。SSE 端點是例外，改用一次性 ticket（見「SSE 事件表」）。
- **授權**：權限碼（`core/permissions.py`）決定能不能呼叫；Project 相關資源另外套用可見性（ADR-0010）：看不到所屬專案一律 404，看得到但不能寫回 403。部門範圍見「使用者、部門、角色」。
- **資料格式**：JSON、UTF-8；時間為 ISO 8601（含時區）；ID 為 UUID。金額欄位 `cost_twd` 以 float（小數 4 位）回傳，只供顯示，資料庫存 `NUMERIC(14,4)`。
- **端點分組**：

| 群組 | 路徑前綴 | 章節 |
|---|---|---|
| 健康檢查 | `/health*` | 健康檢查 |
| 認證與 SSO | `/auth*` | 認證 |
| Dashboard | `/dashboard` | Dashboard |
| 使用者、部門、角色 | `/users`、`/departments`、`/permissions`、`/roles` | 使用者、部門、角色 |
| 稽核 | `/audit-logs` | 稽核 |
| Project 與成員 | `/projects` | Project 與成員 |
| 對話、訊息、附件 | `/projects/{id}/conversations`、`/conversations`、`/attachments` | 對話、訊息、附件 |
| AI 用量與 Provider | `/ai/usage`、`/ai/providers` | AI 用量與模型供應商 |
| AI 任務與 SSE | `/ai/generate`、`/ai/tasks`、`/ai/events/ticket`、`/projects/{id}/events` | AI 任務與 SSE |
| 規格文件與專案上下文 | `/projects/{id}/specifications`、`/specifications`、`/projects/{id}/context` | 規格文件與專案上下文 |
| Agent 管理 | `/agents` | Agent 管理 |
| Application 與應用 repo | `/projects/{id}/application`、`/applications` | Application 與應用 repo |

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

這三個端點不需要認證（`/health` 公開版本與環境名稱，見 `SECURITY.md`）。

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
| GET | `/departments` | 依階層深度優先排序的扁平清單，每筆有 `depth`、`parent_id`、`user_count`、`child_count` |
| POST | `/departments` | `code`、`name`、`parent_id`（null 為頂層，只有不受限的角色可建） |
| PATCH | `/departments/{id}` | `code`、`name`、`parent_id`；上層不能是自己或下層（409） |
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

目前會寫入的 action 前綴：`auth.`（登入成敗、rate limit、登出、refresh 重用、改密碼、`auth.sso.*`）、`user.`、`department.`、`role.`、`agent.`、`project.`（含 `project.member.add`／`remove`）。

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
| GET | `/ai/providers` | Provider 狀態：`name`（`anthropic`／`openai`／`local`）、`label`、`implemented`、`configured`（只表示伺服器端有沒有設定 key）、`default_model`、`circuit_open`、`circuit_retry_after_seconds` | `agents.read` | 401、403 |
| POST | `/ai/providers/{provider}/test` | 送固定訊息「請回覆 OK」經 Gateway（遮罩、預算、熔斷、寫 `llm_calls`，`agent_code` 記為 `system.test`）。回 `provider`、`model`、`reply`（≤200 字）、`input_tokens`、`output_tokens`、`latency_ms`、`cost_twd`、`call_id`；寫稽核 `ai.provider.test` | `agents.manage` | 401、403、404（沒有這個 Provider）、402、429、501（OpenAI、Local 未實作）、502、503、504（Gateway 錯誤碼見「錯誤碼」） |

## AI 任務與 SSE（`/api/v1`）

```
POST /ai/generate ──► 父任務（A01 generate）＋ 7 個階段子任務（需求分析、架構設計由 worker 執行；程式碼階段待服務合約確認）
                      └─ worker 逐階段執行；進度經 SSE 推給前端
```

| Method | Path | 說明 | 權限 |
|---|---|---|---|
| POST | `/ai/generate` | `{project_id, conversation_id?, request, attachment_ids?}`：寫入使用者訊息（沒給對話就新建）、建立父任務＋全部階段子任務（需求分析、架構設計由 worker 執行；資料庫設計、後端、前端、建置與檢查、測試環境部署為程式碼階段，建立時 `queued`，由服務合約決定略過或待後續票執行），交給 Celery worker；回 202 `{task_id, conversation_id, message, estimated_steps, task}`。對話已有進行中任務 409；需求分析或架構設計 Agent 停用 409；佇列無法使用 503（任務記為 failed）；本月成本達上限 429 `AI_MONTHLY_BUDGET_EXCEEDED` | `conversations.write`＋可寫入 |
| GET | `/ai/tasks/{id}` | 任務樹（children 為各階段）、status、error、累計 usage（Token／成本）、`last_event_id` | `conversations.read`＋看得到 |
| GET | `/ai/tasks/{id}/logs` | 每次執行：模型、Token、成本、`engine_version`、`log`（不含 prompt 原文）。輸出前再清一次金鑰（`api_key`、`Authorization`、`sk-ant-…`、Bearer／JWT）、遮罩前原文欄位（`prompt`、`raw`、`messages`…）與個資（#31） | 同上，且須是發起人或有 `ai.tasks.manage`／`agents.read`；同專案其他成員 403、看不到專案 404 |
| GET | `/ai/tasks` | 任務管理列表（#31，只列父任務、全平台）：`id`、`project_id`／`project_name`、`created_by`／`creator_username`／`creator_employee_no`、`agent_code`（A01）、`current_agent_code`／`current_stage`／`current_stage_name`（目前或最後的階段）、`status`、`error`、`cancel_requested`、`retry_count`／`max_retries`、`queue_position`、`created_at`／`started_at`／`completed_at`、`input_tokens`／`output_tokens`／`cost_twd`（所有階段 `agent_executions` 彙總）。篩選 `status`、`project_id`、`agent_code`（父任務或任一階段）、`from`／`to`（建立時間，含）；`page`（1 起）、`page_size`（1～200，預設 20）、`sort`（`created_at`、`started_at`、`completed_at`、`status`、`project`、`input_tokens`、`output_tokens`、`cost_twd`，前面加 `-` 由大到小，預設 `-created_at`）；`meta` 有 `page`、`page_size`、`total`。不支援的排序、未知狀態、`from` 晚於 `to` 422 | `ai.tasks.manage`（管理）或 `agents.read`（唯讀，例如 Auditor），否則 403 |
| GET | `/ai/tasks/{id}/overview` | 任務明細頁表頭（#31）：同列表的一列；`{id}` 可為父任務或子任務。任務樹與日誌用 `GET /ai/tasks/{id}`、`/logs` | 同 `GET /ai/tasks` |
| POST | `/ai/events/ticket` | `{project_id}` → `{ticket, expires_in: 60}`：一次性（Redis GETDEL）、綁使用者與專案 | `conversations.read`＋看得到 |
| GET | `/projects/{id}/events?ticket=` | 整個專案的任務事件（`text/event-stream`）。帶 `Last-Event-ID` header 或 `last_event_id` query 時先補發資料庫內較新的事件；沒帶只送新事件 | ticket |
| GET | `/ai/tasks/{id}/events?ticket=` | 單一任務（含子任務）事件；沒帶 Last-Event-ID 時從頭補發，任務結束（succeeded／failed…）後關閉串流 | ticket |
| POST | `/ai/tasks/{id}/cancel` | 取消（#29）。queued／waiting_user 直接轉 cancelled；running 設 `cancel_requested`，worker 在下一個步驟邊界（階段開始前、每次模型呼叫前）停止後轉 cancelled。對話寫系統訊息「任務已取消」、狀態回 open。已結束 409。回 202 任務樹 | `conversations.read`＋看得到＋（發起人或 `ai.tasks.manage`），否則 403 |
| POST | `/ai/tasks/{id}/retry` | 重新執行 failed 的任務（#29）：同一任務 `retry_count+1`、失敗的子任務回 queued、worker 建新的 `agent_executions`（attempt+1，各次執行有完整 Token 預算）。非 failed 409 `CONFLICT`；`retry_count >= max_retries` 409 `AI_RETRY_LIMIT_REACHED` | 同上 |
| POST | `/ai/tasks/{id}/handover` | 人工接管（#29）：queued／running／waiting_user → handed_over、設 `cancel_requested`（worker 停止）、對話寫系統訊息「已由資訊中心接管」。已結束 409 | `ai.tasks.manage`＋看得到 |

## SSE 事件表

`POST /ai/events/ticket`（`Authorization: Bearer`）換一次性 ticket，再用 `EventSource` 連 `GET /projects/{id}/events?ticket=…` 或 `GET /ai/tasks/{id}/events?ticket=…`（EventSource 不能帶 Authorization header，長效 token 不放在網址）。ticket：Redis 儲存、綁使用者與專案、`SSE_TICKET_TTL_SECONDS`（預設 60 秒）過期、`GETDEL` 只能用一次。

ticket 無效／已用過／過期 401；ticket 不是這個專案或使用者已看不到該專案 404。事件 `id` 是 `task_events.id`；沒有事件時每 15 秒送 `event: heartbeat`（不帶 id）。事件型別與 payload 見下表。

一次到底的事件順序：`message.created`（使用者）→ `task.status` queued → running → `stage.started` → `usage.updated`（generate）→ `document.created` ×5 → `message.created`（Agent 摘要）→ `usage.updated`（summary，更新專案摘要）→ `stage.completed`（需求分析）；接著架構設計：`stage.started` → `usage.updated` → `document.created`（`service_contract`）→ `message.created`（Agent 的合約摘要）。合約沒有任何服務：`stage.completed` → 每個程式碼階段各一個 `task.status`（skipped）→ 父任務 `task.status` succeeded。合約有服務：架構設計子任務 `task.status` waiting_user（帶 `waiting_reason=confirm_contract`）→ 父任務 waiting_user，等 Project Owner 確認或在對話給修改意見（見「服務合約確認」）。失敗時改為 `stage.failed` → `task.status` failed，`error.message` 是給使用者看的原因。

SSE 事件的 wire 格式：`id: <task_events.id>`、`event: <event_type>`、`data: <JSON>`；`data` 是 `{id, task_id, project_id, event_type, payload, created_at}`。連線一開始先送 `retry: 3000`（毫秒）。型別定義：`packages/shared-types/src/tasks.ts`（`TaskEvent`）。

| `event` | 觸發 | payload |
|---|---|---|
| `task.status` | 任務（父或子）狀態改變 | `task_id`、`parent_task_id`（父任務為 null）、`conversation_id`、`stage`、`status`、`error`、`queue_position`；子任務進入 `waiting_user` 時另帶 `questions`（釐清問題清單）；架構設計子任務等服務合約確認時改帶 `waiting_reason`（`confirm_contract`）、`contract_id`、`contract_version`；父任務的 `result` 另有 `waiting_stage`、`waiting_reason`、`contract_id`、`contract_version`、`services`（合約裡的服務）、`questions`（固定 `[]`）。程式碼階段被略過時，每個被略過的子任務各推一個 `task.status`（`status=skipped`） |
| `stage.started` | 階段開始 | 子任務的 `task_id`、`stage`、`agent_code`、`name`、`order_index`、`status`、`error`，另帶 `steps`（進度清單 `{key, label}`）、`execution_id`、`engine_version` |
| `stage.completed` | 階段完成 | 同上，帶 `result` |
| `stage.failed` | 階段失敗 | 同上，`error` 為 `{code, message, stage, suggestion, detail_code}` |
| `message.created` | 對話新增訊息（使用者、Agent、系統） | `message`（同訊息 API 格式） |
| `document.created` | 產生一份規格文件 | `task_id`、`parent_task_id`、`specification`（同文件列表格式；需求的五份 Markdown 與 `service_contract` 會推，`REQUIREMENTS.json` 不推） |
| `usage.updated` | 每次模型呼叫後 | `task_id`、`parent_task_id`、`stage`、`step`、`model`、本次 `input_tokens`／`output_tokens`／`cost_twd`、整個任務累計 `total_*`、`budget_tokens`、`used_tokens` |
| `build.started` | 程式碼服務建置開始（sandbox-worker 取得名額，P4-c #51） | `build`（`build_id`、`service_id`、`service_name`、`application_id`、`status`、`trigger`、`attempt`、`git_branch`、`git_commit`、`pr_number`、`image_digest`、`duration_ms`、`error_code`、`error_message`、`failed_checks`） |
| `build.check` | 每一項檢查有結果（含 `build` 這一步） | `build`、`check`（`name`、`label`、`status`、`summary`、`details`、`duration_ms`） |
| `build.completed` | 全部檢查通過 | `build`（`status=passed`、`image_digest`、`duration_ms`） |
| `build.failed` | 任一項失敗、image 建不起來、Sandbox 不可用或佇列無法使用 | `build`（`status=failed`、`error_code`、`error_message`、`failed_checks`） |
| `heartbeat` | 沒有事件時每 `SSE_HEARTBEAT_SECONDS`（預設 15）秒 | `{event_type, at}`；不帶 `id`，不影響 Last-Event-ID，不寫入 `task_events` |

`task_events.event_type` 是 `heartbeat` 以外的全部；`heartbeat` 只在串流中產生。`build.*` 走同一條 Project 事件流；手動建置不屬於任何 AI 任務，事件的 `task_id` 是 `null`（Agent 觸發的建置帶該任務 id）。一次建置的順序：`build.started` → `build.check` ×N（`build`、`secret_scan`、`dockerfile_user`，再依種類 `ruff`／`mypy`／`pytest` 或 `eslint`／`tsc`／`vitest`）→ `build.completed` 或 `build.failed`。

### AI 任務規則

釐清問答與修改指令（#28）：

- **釐清**：Requirement Agent 可呼叫 `ask_clarification`（1～5 題）。Agent 寫一則編號列出問題的訊息（`message.created`），子任務 running → waiting_user（`task.status` 帶 `questions`），父任務與對話狀態也轉 waiting_user。使用者在同一段對話 `POST /conversations/{id}/messages`（可帶 `reply_to_task_id`，值是**父任務**（`POST /ai/generate` 回的 `task_id`）而不是階段子任務；不帶時，對話有等待回覆的任務就視為回覆它；指定的任務不在等待回覆 409）：訊息 `task_id` 指向該任務，子任務改回 queued（`task.status`）、對話改回 open，交給 worker 從 checkpoint 接續：父任務 waiting_user → running → succeeded。已完成的步驟（附件辨識等）不重跑，checkpoint 存在子任務的 `result.checkpoint`。接續也要取執行名額，沒有名額時父任務改回 queued 排隊。同一個任務最多問兩輪，之後強制產出文件（缺的列進 `open_issues`）。
- **修改指令**：同一段對話已有文件時，Agent 的輸入含上一版五份文件與結構化 JSON，由 Agent 在 `submit_requirements` 標 `mode`（new／revision；沒有上一版一律 new）；revision 必須附 `change_summary`（段落層級的差異說明），寫成 version+1（`supersedes_id` 指向上一版），Agent 訊息附上差異說明，舊版保留可查。任務 `result` 帶 `mode`、`change_summary`。
- **專案上下文**：進模型前的組裝＝系統提示＋專案摘要＋各類型已確認（否則最新）文件＋本對話最近 N 則使用者訊息（`AI_CONTEXT_MAX_MESSAGES`，預設 30）。超過 `AI_CONTEXT_MAX_TOKENS`（預設 60000，token 以 UTF-8 位元組 / 3 估計）先截最舊的訊息，有截掉（或仍超過）就先呼叫模型重摘要（步驟 `summarize`）再組裝。任務成功後再以一次模型呼叫（步驟 `summary`，上限 `AI_CONTEXT_SUMMARY_MAX_TOKENS`，預設 800）更新摘要，失敗只記警告。AI 執行中送出的補充訊息會在下一次執行時納入輸入。

服務合約確認（#52，沒有新端點）：

- **產出**：需求分析成功後 Architect Agent（A03）產出 `service_contract` 文件，判斷哪些需求由 Application DSL 涵蓋、哪些拆成程式碼服務（格式見 [CODE_SERVICES.md](CODE_SERVICES.md)「服務合約」）。合約沒有任何服務時，5 個程式碼階段（`database`、`backend`、`frontend`、`build`、`deployment`）由 `queued` 改成 `skipped`，父任務照常 succeeded；有服務時架構設計子任務與父任務進入 `waiting_user`，對話狀態也轉 waiting_user。找不到需求文件時階段 failed，`detail_code` 為 `AI_NO_REQUIREMENTS`。
- **確認**：`POST /specifications/{id}/confirm`（`{id}` 是 `service_contract`）。權限與一般文件不同：專案 owner 成員，或具 `contracts.confirm` 且可寫入該專案的管理者（System Admin、IT Admin）；其他人 403，包含一般成員，以及平台角色是 Project Owner 但不是這個專案 owner 的人。任務正在等的是別版合約 → 409「任務正在等待確認服務合約 vN，請確認最新版」；合約正在依修改意見重產（架構設計子任務 queued／running）→ 409；worker 剛把子任務轉 waiting_user、還沒彙總父任務的瞬間 → 409「任務狀態正在更新，請稍候再確認」。確認後：架構設計子任務 waiting_user → succeeded（`stage.completed`）、父任務 waiting_user → queued（`result.contract_status=confirmed`、`code_stages=queued`）、對話狀態改回 open 並寫一則系統訊息、寫稽核 `contract.confirm`（取代 `specification.confirm`；`details`：`project_id`、`conversation_id`、`version`、`services`（服務數）、`task_id`、`superseded`）。**父任務不會交給 worker**，程式碼階段維持 `queued`，由 P4-e（#53）之後的票接手；就算被排入，下一個階段沒有 Agent 時 worker 也不接手。任務已結束（例如已取消）時只確認文件本身。
- **合約已確認、等待程式碼生成的父任務不算進行中**：`POST /ai/generate` 的「這段對話已有進行中的任務」409 不算它；同一段對話送出新需求時，它會被取消（系統訊息「任務已取消」，合約文件保留），新任務照常執行。Dashboard 的 `ai_tasks_running` 也不算它。
- **修改意見**：Owner 在同一段對話 `POST /conversations/{id}/messages`（可帶 `reply_to_task_id`，值是父任務）：架構設計子任務重新排隊，Agent 以 checkpoint 之後的使用者訊息當修改意見產出新版（v1 保留，新版的 `supersedes_id` 指向上一版），再次進入等待確認。
- **任務狀態 `skipped`**：只出現在程式碼階段子任務，表示服務合約沒有任何服務而略過；不參與父任務彙總（同 `not_implemented`），也不能再轉成其他狀態。

任務控制：`/ai/tasks/{id}/cancel|retry|handover` 的 `{id}` 可為父任務或子任務，一律作用在整棵任務樹，三者都寫稽核（`ai.task.cancel`／`ai.task.retry`／`ai.task.handover`）。

- **失敗原因**：`error` ＝ `{code, message, stage, suggestion, detail_code}`。`code` 是原因代碼：`budget_exceeded`（Token 預算用完）、`timeout`（模型逾時）、`provider_unavailable`（供應商暫時不可用）、`provider_error`（模型拒絕請求）、`attachment_parse_failed`（文件解析失敗）、`monthly_budget_exceeded`（本月成本上限）、`agent_error`（Agent 無法完成）、`queue_unavailable`（佇列無法使用）；`suggestion` 是下一步建議，`detail_code` 是原始錯誤代碼（`AI_PROVIDER_UNAVAILABLE`、`AI_TASK_TIMEOUT`…）。對照表：`apps/api/app/services/task_failures.py`，前端同一份在 `packages/shared-types/src/tasks.ts` 的 `TASK_FAILURE_REASONS`。
- **同時執行上限**：`AI_MAX_CONCURRENT_TASKS`（預設 10，全平台）。超過時任務維持 queued，`result.queue_position` 與 `task.status` 的 `queue_position` 為第幾位（依建立時間）；前面的任務結束後自動開始。
- **預算與逾時**：建立任務時從 Agent 設定帶入 `budget_tokens`、`timeout_seconds`、`max_retries`；每次模型呼叫前傳 `task_budget_remaining_tokens` 給 Gateway，用量超過預算 → failed `budget_exceeded`；階段超過 `timeout_seconds` → failed `timeout`。
- **SSE 重連**：前端 EventSource 出錯時關閉，指數退避（1 秒起、每次加倍、最多 30 秒）換新 ticket 並帶 `last_event_id` 重連；任務串流補發時以父任務目前狀態判斷是否結束（重新執行過的任務會補發到最新）。

## 規格文件與專案上下文（`/api/v1`）

| Method | Path | 說明 | 權限 |
|---|---|---|---|
| GET | `/projects/{id}/specifications` | 文件列表（不含內容）；`conversation_id`、`type`（或 `document_type`）、`status`（`draft`／`confirmed`／`superseded`）、`version`、`latest`（每段對話每種文件只回最新版本；沒給時，有 `status` 或 `version` 篩選就列全部版本，否則 true） | `conversations.read`＋看得到 |
| GET | `/specifications/{id}` | 文件內容：Markdown `content` 或結構化 `structured`；另有 `supersedes_id`（同對話同類型的上一版）、`confirmed_at`、`confirmed_by` | 同上 |
| POST | `/specifications/{id}/confirm` | 標為已確認。同專案同 `document_type` 只能有一份 `confirmed`：原本已確認的那份改成 `superseded`（partial unique index 保證）。重複確認回原資料；專案已封存 409。寫稽核 `specification.confirm`。`document_type=service_contract` 走服務合約確認的分支（權限、409 情境與後續轉換見「AI 任務規則」的服務合約確認；改寫稽核 `contract.confirm`，不寫 `specification.confirm`） | 專案 owner 或具 `projects.manage` 的管理者；成員、Auditor 403；看不到 404。服務合約：專案 owner 成員，或具 `contracts.confirm` 且可寫入該專案（System Admin、IT Admin）；其他人 403 |
| GET | `/projects/{id}/context` | AI 記得的專案摘要：`summary`（沒有時空字串）、`token_estimate`、`source_task_id`、`updated_at`、上下文上限（`max_tokens`、`max_messages`、`summary_max_tokens`）、組裝時帶入的 `documents`（各類型已確認版，沒有就最新版） | `conversations.read`＋看得到 |
| POST | `/projects/{id}/context/refresh` | 經 AI Gateway 重新產生摘要（`agent_code` A02；遮罩、預算、`llm_calls` 照常），回同上格式。模型失敗 503，原摘要不變。寫稽核 `project_context.refresh` | `conversations.write`＋可寫入專案內容（成員或管理者） |

`document_type`：`prd`、`srs`、`user_stories`、`acceptance_criteria`、`business_rules`、`structured`、`service_contract`；對應檔名 `PRD.md`、`SRS.md`、`USER_STORIES.md`、`ACCEPTANCE_CRITERIA.md`、`BUSINESS_RULES.md`、`REQUIREMENTS.json`、`SERVICE_CONTRACT.md`。需求文件（前六種）同一對話共用一個版本號；`service_contract` 的版本號在同對話的合約之間遞增，與需求文件各自獨立。`service_contract` 的 `content`（Markdown）與 `structured`（JSON）都有。專案上下文只取需求文件，不含服務合約。

## Agent 管理（`/api/v1/agents`）

ADR-0005：Agent 的 prompt、工具與流程在程式碼裡，**沒有 `POST /agents`**（建立回 405）；這裡只能改執行設定與啟停。

權限碼：讀取 `agents.read`（System Admin、IT Admin、Auditor）；`PATCH`、`enable`、`disable` 需 `agents.manage`（System Admin、IT Admin）。Auditor 讀 200、寫 403；其他角色一律 403；未登入 401。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/agents` | 12 個 Agent，依代碼排序。`meta`：`total`、`allowed_models`（Anthropic 模型允許清單，即 `ANTHROPIC_PRICES_JSON` 的模型名稱） | 401、403 |
| PATCH | `/agents/{id}` | 只能改 `model_name`、`token_budget`（1～10,000,000）、`timeout_seconds`（1～3600）、`max_retries`（0～10），至少一個欄位；其他欄位（含 `status`、`model_provider`）回 422 | 403、404、409、422 |
| POST | `/agents/{id}/enable` | 啟用 | 403、404、409 |
| POST | `/agents/{id}/disable` | 停用（已停用則維持，200） | 403、404 |

- 每項回傳：`id`、`code`、`name`、`agent_type`、`model_provider`、`model_name`、`token_budget`、`timeout_seconds`、`max_retries`、`status`（`enabled`／`disabled`）、`implemented`、`description`（負責的工作）、`calls_7d`、`cost_7d_twd`、`updated_at`。
- **7 日成本**：`llm_calls` 依 `agent_code` 彙總最近 7 日（缺價格的呼叫計入次數、不計入成本；沒有 `agent_code` 的呼叫不算在任何 Agent）。
- **未實作**（`implemented=false`，目前 A04～A12）：啟用與 `PATCH` 回 409（`CONFLICT`）。
- **模型**不在允許清單回 422（`VALIDATION_ERROR`）。
- **稽核**：`agent.updated`、`agent.enabled`、`agent.disabled`；`resource_type` 為 `agent`、`resource_id` 為 Agent id，`details` 為 `{code, changes: [{field, from, to}]}`。沒有實際變更（值相同、已是目標狀態）不寫稽核。`changes` 用清單，因為稽核會遮蔽名稱含 `token` 的 key（`token_budget`）。

## Application 與應用 repo（`/api/v1`）

一個 Project 一個 Application（ADR-0003），建立 Project 時自動建立；P4-a 之前就存在的 Project 由 migration 0009 回填。欄位依 Phase 3（#44）的定義，後端 `api/v1/applications.py`、`services/applications.py`，型別 `packages/shared-types/src/applications.ts`。

**可見性**：有 `applications.read`（System Admin、IT Admin、Auditor）看全部；否則要有 `projects.read` 且看得到所屬 Project（ADR-0010 的同一個過濾器：成員、本部門樹的 Department Admin）。兩個權限碼都沒有回 403，看不到回 404。**管理**（目前只有重建應用 repo）：Project 的 owner 成員，或有 `applications.manage`（System Admin、IT Admin）；看得到但不能管理回 403。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/projects/{id}/application` | Project 的 Application | 401、403、404 |
| GET | `/applications/{id}` | 明細：`code`、`name`、`status`（`draft`／`testing`）、`owner`、`department`、`test_version_id`、`current_version_id`、`gitea_repo`、`repo`（`status` pending／ready／failed、`attempts`、`last_error_code`、`last_error`、`last_attempt_at`、`provisioned_at`）、`can_manage` | 401、403、404 |
| GET | `/applications/{id}/versions` | 版本列表（`version` 新到舊），`page`、`page_size`（≤100）；每筆 `version`、`dsl_version`、`status`、`change_summary`、`source_task_id`、`source_specification_id`、`created_by`、`services`、`git_commit_hash`。不含 DSL 原文（之後由 `GET /app-versions/{id}` 提供，#81） | 401、403、404 |
| GET | `/applications/{id}/deployments` | 部署紀錄（新到舊），`page`、`page_size`；每筆 `app_version_id`、`version`、`environment`（目前只有 `test`）、`status`、`deployed_by`、`rollback_from`、`started_at`、`completed_at`。環境狀態由部署紀錄推導，**沒有** `/environments` 端點（不建 `app_environments`，依 #44） | 401、403、404 |
| POST | `/applications/{id}/repo/provision` | 重新建立應用 repo（建 repo → main 分支保護 → 限定 repo 的 Agent token），每一步冪等。已建立好的直接回 200、不重建。成功回 Application；失敗回 503（`GIT_PROVISION_FAILED`，或尚未設定 Gitea 的 `GIT_NOT_CONFIGURED`），原因同時寫進 `repo.last_error`。已封存的專案 409 | 401、403、404、409、503 |

**應用 repo**（ADR-0006）：repo 建在 `GITEA_ORG`（預設 `jb-one-apps`）底下、名稱等於 `code`、私有；main 禁止直接 push、合併前必須通過 `GITEA_REQUIRED_STATUS_CONTEXT`（預設 `jb-one/checks`）；每個 repo 一個受限（restricted）Agent 帳號，只是該 repo 的 write 協作者，token scope 只有 `write:repository`、`write:issue`。token 加密存在 `app_repositories`，**不出現在任何 API 回應、日誌或稽核**。三步都成功才填 `gitea_repo`。

**稽核**：`application.create`（`project_id`、`code`）、`application.repo.create`（`repo`、`protected_branch`、`required_status_contexts`、`attempt`）、`application.repo.token_create`（`repo`、`agent_username`、`credential_name`、`scopes`）、`application.repo.provision_failed`（`step`、`error_code`、`message`、`attempt`）。

**應用代碼**：Project 名稱轉 slug（小寫英數，其他字元變 `_`；沒有英數字時用 `app`，不是英文字母開頭時前面加 `app_`），截到 33 字，再加 `_` 與 Project id 前 6 碼（已被使用時加長）；例如「IT Request 管理」→ `it_request_a1b2c3`、「設備報修」→ `app_a1b2c3`。符合 Application DSL 的 AppCode（`^[a-z][a-z0-9_]*$`，2～40 字）。

## 程式碼服務與建置（`/api/v1`，P4-c #51）

後端 `api/v1/code_services.py`、`services/code_services.py`、`services/code_service_builds.py`，建置在 sandbox-worker 執行（`apps/worker/jb_one_worker/builds.py`），型別 `packages/shared-types/src/code-services.ts`。說明見 [CODE_SERVICES.md](CODE_SERVICES.md)「建置與品質檢查」。

**權限**：讀取沿用 Application 的可見性（Project 成員或 `applications.read`；兩個權限碼都沒有 403、看不到 404，服務或建置不存在也一律 404）。觸發建置、重試、同步服務清單要 `can_manage`（Project owner 或 `applications.manage`），看得到但不能管理 403；已封存的專案或服務 409。#40 的 `code_services.read`／`.manage` 已併入 `applications.read`／`.manage`。

| Method | Path | 說明 | 失敗 |
|---|---|---|---|
| GET | `/applications/{id}/services` | 服務列表（依名稱）：`id`、`name`、`kind`（api／page）、`purpose`、`status`（active／archived）、`current_build`（最近一次建置摘要）、`can_manage` | 401、403、404 |
| POST | `/applications/{id}/services/sync` | `{branch?: "main"}`：讀該分支的 `jb-one.manifest.json`（`validate_manifest`），新增或更新服務；manifest 沒列的服務不動。回服務列表。稽核 `code_service.sync` | 401、403、404、409（repo 未建立）、422（找不到或不合格的 manifest）、503 |
| GET | `/services/{id}` | 單一服務（同列表一筆） | 401、403、404 |
| GET | `/services/{id}/builds` | 建置歷史（新到舊），`page`、`page_size`（≤100）；每筆 `trigger`、`git_branch`、`git_commit`、`pr_number`、`status`、`attempt`、`image_digest`、`duration_ms`、`error_code`、`error_message`、`failed_checks`、`task_id`、`retry_of`、`triggered_by`、時間 | 401、403、404 |
| POST | `/services/{id}/builds` | `{branch}`：手動建置該分支目前的 head（`trigger=manual`，用 Gitea 管理 client 解析 commit）。回 **202** 建置詳情（`status=queued`，佇列處理後經 SSE 推進度）。稽核 `code_service.build.trigger` | 401、403、404、409、422（分支不存在或名稱不合法）、503（Gitea 未設定 `GIT_NOT_CONFIGURED`、Gitea 不可用、佇列無法使用，後者建置記為 failed `QUEUE_UNAVAILABLE`） |
| GET | `/builds/{id}` | 建置詳情：摘要欄位＋`service_name`、`application_id`、`checks`（每項 `name`、`label`、`status` passed／failed／skipped、`summary`、`details`、`duration_ms`）、`has_log`、`can_manage` | 401、403、404 |
| GET | `/builds/{id}/log` | `{build_id, available, content, size, truncated}`：日誌已遮掉秘密；超過 `BUILD_LOG_TAIL_BYTES`（預設 512 KB）只回結尾 | 401、403、404 |
| GET | `/builds/{id}/diff` | `{source, pr_number, base, head, files_changed, diff, truncated}`：有 PR 時 `source=pull_request`（`GitClient.get_diff`）；沒有 PR 時 `source=branch`，比較這次的 commit 與 main 目前內容（`get_tree`＋`read_file`，unified diff）。最多 300 個檔案、2 MB | 401、403、404、409、503 |
| POST | `/builds/{id}/retry` | 重建同一個 commit（`attempt+1`、`retry_of`＝原建置）。`failed`，或超過 2 小時還沒結束的建置（sandbox-worker 中途當掉留下的，先標成 failed `STALE_BUILD`）可以重試，其他 409。回 **202** 新建置。稽核 `code_service.build.retry` | 401、403、404、409、503 |

**狀態機**：`queued → building → checking → passed | failed`（`queued`、`building` 也可以直接 `failed`）。超過 `SANDBOX_MAX_CONCURRENT_BUILDS`（預設 2）時維持 `queued`，名額空出來依建立時間派送。任一檢查失敗整次 `failed`（`error_code=CHECKS_FAILED`、`failed_checks` 列出未通過的檢查）；結果同時以 Gitea 狀態檢查（context `GITEA_REQUIRED_STATUS_CONTEXT`）回報到該 commit：開始 `pending`、通過 `success`、檢查失敗 `failure`、Sandbox 本身不可用 `error`。

## 程式碼服務代理（`/api/v1/apps/{app_code}/svc/...`）

登入的專案成員透過平台呼叫自己應用的程式碼服務（P4-b #49）。**不在 OpenAPI**（同一條路由有五個 method）；後端 `api/v1/service_proxy.py`、`services/service_proxy.py`。**Phase 3 runtime（#82）出現後這條代理搬到 runtime 的 `/apps/{app_code}/svc/...`。** 簽章協定、header 過濾與 `deployments.plan.services` 的格式見 [CODE_SERVICES.md](CODE_SERVICES.md)。

| Method | Path | 說明 |
|---|---|---|
| GET、POST、PUT、PATCH、DELETE | `/apps/{app_code}/svc/{service}/{path}` | `app_code` 是應用代碼（不是 id）、`service` 是服務名稱、`path` 轉給服務（可為空）。query string 與 body 原樣轉送（body ≤ `SERVICE_PROXY_MAX_BODY_BYTES`，預設 10 MB）；服務的狀態碼、body、header 原樣轉回（移除 `Set-Cookie`、hop-by-hop、`Access-Control-*`） |

權限：Bearer token → 應用看得到（沿用 `visible_application`：沒有應用相關權限碼 403、看不到 404）→ **必須是專案成員**（有 `applications.read` 但不是成員回 403）→ 專案已封存回 404。轉送位址只讀測試版本最新一筆成功的測試部署的 `plan.services`，使用者不能指定。平台簽 `X-JB-One-*` header（使用者 id、部門 id、應用代碼、服務、時間戳、簽章），並移除請求裡的 `Authorization`、`Cookie` 與偽造的 `X-JB-One-*`。失敗碼見下方「程式碼服務代理」。

## 錯誤碼

統一格式見上方「統一回應格式」。`code` 一律是下列字串之一；前端依 `code` 判斷，`message` 是給人看的繁體中文。

### 通用

| HTTP | `code` | 情境 |
|---|---|---|
| 401 | `UNAUTHORIZED` | 沒帶、過期或無效的 access／refresh token |
| 401 | `INVALID_CREDENTIALS` | 帳號或密碼錯誤（不區分原因） |
| 400 | `INVALID_CURRENT_PASSWORD` | 改密碼時目前密碼不正確 |
| 403 | `FORBIDDEN` | 沒有權限碼、不是專案 owner／管理者、超出部門範圍 |
| 404 | `NOT_FOUND` | 路徑或資源不存在；**看不到的專案、任務、文件也回 404**（不洩漏是否存在） |
| 405 | `METHOD_NOT_ALLOWED` | 方法不允許（例如 `POST /agents`，ADR-0005） |
| 409 | `CONFLICT` | 重複（員工編號、email、部門代碼、角色代碼、專案成員）、內建角色唯讀、角色仍有使用者指派、不能停用自己或最後一位 System Admin、已封存的專案或對話不能寫入、已結束的任務不能取消、同一對話已有進行中任務、Agent 停用或未實作；`details` 可帶 `{row, field, message}` |
| 422 | `VALIDATION_ERROR` | 請求驗證失敗；`details` 是 `{loc, msg, type}`，不回傳輸入值；附件類型、大小、檔頭、解析失敗也是 422 |
| 429 | `RATE_LIMITED` | 登入、refresh、SSO 超過限流 |
| 503 | `SERVICE_UNAVAILABLE` | 依賴服務不可用（健康檢查）；任務佇列不可用（`POST /ai/generate`，任務記為 failed）；專案摘要重新整理時模型失敗 |
| 503 | `GIT_NOT_CONFIGURED` | 重建應用 repo 時尚未設定 Gitea（`GITEA_URL`、`GITEA_ADMIN_TOKEN`） |
| 503 | `GIT_PROVISION_FAILED` | 重建應用 repo 失敗（Gitea 不可用、權限不足等），原因在 `message` 與 `repo.last_error_code`：`GIT_UNAVAILABLE`、`GIT_PERMISSION_DENIED`、`GIT_CONFLICT`、`GIT_NOT_FOUND`、`GIT_REQUEST_REJECTED`（`integrations/git/jb_one_git/errors.py`） |
| 其他 4xx／5xx | `HTTP_ERROR` | 其他 `HTTPException` |
| 500 | `INTERNAL_ERROR` | 未預期例外；不含 stack trace，完整內容只寫進伺服器日誌 |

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
| 503 | `AI_PROVIDER_NOT_CONFIGURED` | Provider 沒有設定（例如缺 `ANTHROPIC_API_KEY`） |
| 501 | `AI_PROVIDER_NOT_IMPLEMENTED` | OpenAI、Local 只有骨架 |
| 503 | `AI_CIRCUIT_OPEN` | 熔斷中，回應帶 `Retry-After` |
| 429 | `AI_PROVIDER_RATE_LIMITED` | 供應商 429 且重試耗盡 |
| 502 | `AI_PROVIDER_UNAVAILABLE` | 供應商 5xx 或連線失敗且重試耗盡 |
| 504 | `AI_PROVIDER_TIMEOUT` | 供應商逾時（不重試，但計入熔斷） |
| 502 | `AI_PROVIDER_REJECTED` | 供應商拒絕請求（4xx） |

### 程式碼服務代理（`api/v1/service_proxy.py`，#49）

| HTTP | `code` | 情境 |
|---|---|---|
| 413 | `PAYLOAD_TOO_LARGE` | 請求內容超過 `SERVICE_PROXY_MAX_BODY_BYTES` |
| 502 | `SERVICE_UNREACHABLE` | 連不到程式碼服務 |
| 502 | `SERVICE_SIGNATURE_REJECTED` | 服務回 401（拒絕了平台的簽章）；不原樣轉回 401，避免前端誤判登入過期而 refresh |
| 503 | `SERVICE_NOT_DEPLOYED` | 沒有測試版本、沒有成功的測試部署，或 `plan.services` 裡沒有這個服務／內容不合格 |
| 504 | `SERVICE_TIMEOUT` | 服務逾時（`SERVICE_PROXY_TIMEOUT_SECONDS`，預設 30 秒） |

另外會用到通用的 401、403、404（應用代碼不存在、看不到、專案已封存、服務名稱格式不合格、路徑含 `.`／`..`）。

### 任務失敗原因（`agent_tasks.error.code`，不是 HTTP 錯誤碼）

`budget_exceeded`、`timeout`、`provider_unavailable`、`provider_error`、`attachment_parse_failed`、`monthly_budget_exceeded`、`agent_error`、`queue_unavailable`；對照表見「AI 任務規則」的失敗原因。`detail_code` 可能是 Gateway 錯誤碼，或 `AI_TASK_TIMEOUT`、`AI_QUEUE_UNAVAILABLE`、`AI_ATTACHMENT_UNREADABLE`、`AI_AGENT_ERROR`、`AI_INVALID_OUTPUT`、`AI_NO_REQUIREMENTS`（架構設計找不到需求文件）。

### SSO（302 `?error=`，不是 JSON）

`SSO_NOT_LINKED`、`SSO_REJECTED`、`SSO_UNAVAILABLE`、`RATE_LIMITED`；`SSO_DISABLED` 是 404 JSON。見「認證」。

## 之後的端點

規格書第六章的 Application、Metadata、Testing、Deployment API 由之後的 Phase 實作（Phase 3 起；P4-a #47 先做了〈Application 與應用 repo〉的唯讀端點與 repo 重建，其餘見 #81）。實作前要注意 ADR 的修改：

- 沒有 `POST /agents`；`PATCH /agents/{id}` 只能改執行設定（ADR-0005；已實作，見〈Agent 管理〉）。
- 規格書 6.5 的 `POST /ai/analyze`、`POST /ai/specifications` 不做，由 `POST /ai/generate` 的流程涵蓋。
- 生成請求沒有 `generation_mode`（ADR-0002）。
- 正式環境發布需要人工核准（ADR-0008）。
- 回復的路徑維持 `/rollback`，中文稱「回復」。

規格書 6.11 的 Idempotency Key 尚未做；列表端點的分頁與排序各端點自訂（見各章），沒有統一的 `sort` 白名單機制。CORS 已設定（`CORS_ORIGINS`，`app/main.py` 的 `CORSMiddleware`）。
