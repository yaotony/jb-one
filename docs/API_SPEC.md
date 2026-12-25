# API 規格

反映 `apps/api` 目前的實作。開發環境可看互動文件 <http://127.0.0.1:8000/docs>（`/openapi.json`）；`APP_ENV=production` 時兩者都關閉。

## 目前的端點

| Method | Path | 說明 | 成功 | 失敗 |
|---|---|---|---|---|
| GET | `/health/live` | 程序存活，不碰任何依賴 | 200 | — |
| GET | `/health/ready` | PostgreSQL `SELECT 1`＋Redis `PING` | 200 | 503 |
| GET | `/health` | 同 `ready`，另附版本與環境 | 200 | 503 |

`/api/v1` 是業務 API 的 base path（規格書 6.1），目前**沒有任何端點**。所有端點目前都**不需要認證**。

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
| DELETE | `/roles/{id}` | 內建角色或仍有使用者指派回 409；成功 204 |
| POST | `/roles/{id}/permissions` | `{permission_codes: [...]}` 取代全部權限；只能授予自己擁有的權限碼；內建角色 409 |

稽核 action：`user.created`、`user.updated`、`user.disabled`、`user.enabled`、`user.roles_changed`、`user.credential_reset`、`user.sso_unbound`、`user.imported`、`department.created`、`department.updated`、`role.created`、`role.updated`、`role.permissions_changed`、`role.deleted`。

## Request ID

每個回應都帶 `X-Request-ID`。請求帶了合法值（`A-Z a-z 0-9 . _ : -`，最長 128 字元）就沿用，否則產生 UUID。同一個值會出現在該請求的日誌 `request_id` 欄位。

## 之後的端點

規格書第六章的 Auth、User、Project、AI、Agent、Application、Metadata、Testing、Deployment API 由之後的 Phase 實作。實作前要注意 ADR 的修改：

- 沒有 `POST /agents`；`PATCH /agents/{id}` 只能改執行設定（ADR-0005）。
- 生成請求沒有 `generation_mode`（ADR-0002）。
- 正式環境發布需要人工核准（ADR-0008）。
- 回復的路徑維持 `/rollback`，中文稱「回復」。

規格書 6.11 的權限檢查、稽核、Rate Limiting、Idempotency Key、分頁排序目前都還沒做。CORS 也尚未設定。
