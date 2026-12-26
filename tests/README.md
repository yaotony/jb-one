# tests

跨服務的測試（E2E、契約測試）。各服務自己的測試放在服務目錄內，例如後端在 `apps/api/tests/`。

## 瀏覽器 E2E（`tests/e2e/`）

Playwright（只跑 chromium），四條核心情境：登入、建立專案、工作區產生需求文件、列表頁。
測試只走 UI，不直接打 API；服務需先啟動，測試本身不負責啟動。

### 本機跑法

1. 用 compose 或主機啟動 api（:8000）、worker、web（:3000）。
   - worker 設 `AI_PROVIDER=demo`（不呼叫真實模型，任務會直接跑完並產出五份需求文件）。
   - seed 設 `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`，建立 System Admin 測試帳號。
2. 安裝依賴與瀏覽器：

   ```bash
   pnpm install --frozen-lockfile
   pnpm --filter @jb-one/e2e exec playwright install chromium
   ```

3. 執行：

   ```bash
   pnpm --filter @jb-one/e2e e2e           # 無頭
   pnpm --filter @jb-one/e2e e2e:headed    # 看得到瀏覽器
   pnpm --filter @jb-one/e2e report         # 開啟 HTML 報告
   pnpm --filter @jb-one/e2e typecheck      # 型別檢查
   ```

失敗時的 trace、截圖在 `tests/e2e/test-results/`，CI 的 HTML 報告在 `tests/e2e/playwright-report/`（皆已 gitignore）。

### 環境變數

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `E2E_BASE_URL` | `http://127.0.0.1:3000` | web 位址 |
| `E2E_API_URL` | `http://127.0.0.1:8000` | api 位址（目前 spec 只走 UI，保留備用） |
| `E2E_ADMIN_EMAIL` | `e2e-admin@example.com` | 測試帳號，需與 seed 的 `SEED_ADMIN_EMAIL` 一致 |
| `E2E_ADMIN_PASSWORD` | `E2e-admin-password-1` | 測試密碼，需與 seed 的 `SEED_ADMIN_PASSWORD` 一致 |
| `CI` | 未設 | 設了就啟用 retries: 1、`github` + `html` reporter |

每個 spec 自己登入、自己建立專案，不共享跨檔案狀態；專案名稱帶時間戳，重跑不會互相干擾。
