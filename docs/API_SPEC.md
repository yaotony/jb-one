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
| 405 | `METHOD_NOT_ALLOWED` | 方法不允許 |
| 503 | `SERVICE_UNAVAILABLE` | 依賴不可用 |
| 其他 4xx／5xx | `HTTP_ERROR` | 其他 `HTTPException` |
| 500 | `INTERNAL_ERROR` | 未預期例外；不含 stack trace，完整內容只寫進伺服器日誌 |

## Request ID

每個回應都帶 `X-Request-ID`。請求帶了合法值（`A-Z a-z 0-9 . _ : -`，最長 128 字元）就沿用，否則產生 UUID。同一個值會出現在該請求的日誌 `request_id` 欄位。

## 之後的端點

規格書第六章的 Auth、User、Project、AI、Agent、Application、Metadata、Testing、Deployment API 由之後的 Phase 實作。實作前要注意 ADR 的修改：

- 沒有 `POST /agents`；`PATCH /agents/{id}` 只能改執行設定（ADR-0005）。
- 生成請求沒有 `generation_mode`（ADR-0002）。
- 正式環境發布需要人工核准（ADR-0008）。
- 回復的路徑維持 `/rollback`，中文稱「回復」。

規格書 6.11 的權限檢查、稽核、Rate Limiting、Idempotency Key、分頁排序目前都還沒做。CORS 也尚未設定。
