# API 規格

反映 `apps/api` 目前的實作。開發環境可看互動文件 <http://127.0.0.1:8000/docs>（`/openapi.json`）；`APP_ENV=production` 時兩者都關閉。

## 目前的端點

| Method | Path | 說明 | 成功 | 失敗 |
|---|---|---|---|---|
| GET | `/health/live` | 程序存活，不碰任何依賴 | 200 | — |
| GET | `/health/ready` | PostgreSQL `SELECT 1`＋Redis `PING` | 200 | 503 |
| GET | `/health` | 同 `ready`，另附版本與環境 | 200 | 503 |

`/api/v1` 是業務 API 的 base path（規格書 6.1），目前**沒有任何端點**。所有端點目前都**不需要認證**。

## SSO 端點（Entra ID，ADR-0013）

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

## 健康檢查回應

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

## 錯誤代碼

| HTTP | `code` | 情境 |
|---|---|---|
| 422 | `VALIDATION_ERROR` | 請求驗證失敗；`details` 是 `{loc, msg, type}`，不回傳輸入值 |
| 404 | `NOT_FOUND` | 路徑不存在 |
| 409 | `CONFLICT` | 重複（員工編號、email、部門代碼、角色代碼）、內建角色唯讀、角色仍有使用者指派、不能停用自己或最後一位 System Admin；`details` 可帶 `{row, field, message}` |
| 405 | `METHOD_NOT_ALLOWED` | 方法不允許 |
| 503 | `SERVICE_UNAVAILABLE` | 依賴不可用 |
| 其他 4xx／5xx | `HTTP_ERROR` | 其他 `HTTPException` |
| 500 | `INTERNAL_ERROR` | 未預期例外；不含 stack trace，完整內容只寫進伺服器日誌 |

## 使用者、部門、角色管理（`/api/v1`）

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

## 稽核查詢（`/api/v1/audit-logs`）

唯讀。權限碼 `audit_logs.read`（System Admin、IT Admin、Auditor、Department Admin）；沒有此權限碼回 403，未登入回 401。

**範圍**：System Admin、IT Admin、Auditor 看全部，含系統事件（`user` 為 null，例如查無此帳號的 SSO 失敗）。Department Admin（及其他持有此權限碼的自訂角色）只看「操作者屬於自己部門含下層」的紀錄，看不到系統事件；指定範圍外的 `user_id` 篩選回空清單（不洩漏該使用者是否存在）。

| Method | Path | 說明 |
|---|---|---|
| GET | `/audit-logs` | 分頁列表。`page`、`page_size`（預設 50，上限 200）、`sort`（`-` 開頭為遞減，預設 `-created_at`；可用 `created_at`、`action`、`resource_type`）。篩選：`from`／`to`（ISO 8601，含邊界；沒帶時區視為 UTC；`from` 晚於 `to` 回 422）、`user_id`、`action`（**前綴**比對，例如 `auth.`；`%`、`_` 不當萬用字元）、`resource_type`（完全相符）、`request_id`（完全相符） |
| GET | `/audit-logs/actions` | 目前（在可見範圍內）出現過的 `action` 清單，已排序，給前端下拉 |

每筆：`id`、`created_at`、`user`（`{id, username, employee_no}`，系統事件為 null）、`action`、`resource_type`、`resource_id`、`ip`、`request_id`、`details`。列表 `meta` 為 `page`、`page_size`、`total`。

**敏感值**：寫入時 `app/services/audit.py` 會遞迴移除名稱含 `password`、`token`、`secret`、`authorization`、`cookie` 的欄位；查詢回應再遮蔽一次（值為 `[已移除]`），即使舊資料或直接寫入的資料帶了這類鍵也不會外洩。

目前會寫入的 action 前綴：`auth.`（登入成敗、rate limit、登出、refresh 重用、改密碼、`auth.sso.*`）、`user.`、`department.`、`role.`、`project.`（含 `project.member.add`／`remove`）。

## Request ID

每個回應都帶 `X-Request-ID`。請求帶了合法值（`A-Z a-z 0-9 . _ : -`，最長 128 字元）就沿用，否則產生 UUID。同一個值會出現在該請求的日誌 `request_id` 欄位。

## 之後的端點

規格書第六章的 Auth、User、Project、AI、Agent、Application、Metadata、Testing、Deployment API 由之後的 Phase 實作。實作前要注意 ADR 的修改：

- 沒有 `POST /agents`；`PATCH /agents/{id}` 只能改執行設定（ADR-0005）。
- 生成請求沒有 `generation_mode`（ADR-0002）。
- 正式環境發布需要人工核准（ADR-0008）。
- 回復的路徑維持 `/rollback`，中文稱「回復」。

規格書 6.11 的權限檢查、稽核、Rate Limiting、Idempotency Key、分頁排序目前都還沒做。CORS 也尚未設定。
