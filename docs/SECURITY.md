# 資安

分成「已經做到的」和「還沒做到的」。不要把後者當成已有保護。

## 已實作（Phase 0）

### Secret

- 密碼與連線字串一律由環境變數注入；`.env` 在 `.gitignore` 與 `.dockerignore`，只提交假值的 `.env.example`。
- compose 檔沒有預設密碼，缺值就拒絕啟動。
- 設定錯誤訊息只列變數名稱，不含變數值。
- CI 有 gitleaks 掃完整 git 歷史（**目前 CI 沒有實際執行**，見下方）。

### Container 與網路

- api、web 以非 root（uid 10001）執行，`cap_drop: ALL`；api 另外是唯讀檔案系統。
- 所有服務 `no-new-privileges`；沒有 `privileged`、沒有掛 Docker socket。
- PostgreSQL、Redis 在基底與正式組合不發布 port；開發 override 的 port 只綁 `127.0.0.1`。
- Redis 需要密碼。
- image 用固定版本 tag，不用 `latest`。
- `scripts/check-compose.sh` 檢查上述的 port、tag、privileged 與 Docker socket 規則。

### API

- 錯誤回應不含 stack trace；驗證錯誤不回傳輸入值；健康檢查只回報例外類別。
- `X-Request-ID` 只接受安全字元，避免日誌注入。
- `APP_ENV=production` 關閉 `/docs` 與 `/openapi.json`。

### SSO（Entra ID，ADR-0013）

- OIDC Authorization Code + PKCE（S256）；ID Token 只接受 RS256，驗簽章、`iss`、`aud`、`exp`／`iat`、`nonce`，且 `tid` 必須等於 `ENTRA_TENANT_ID`（必須是 GUID，不接受 `common`／`organizations`）。
- state、nonce、PKCE verifier 存 Redis，callback 用 `GETDEL` 一次性取出，重放即失效；有效秒數 `SSO_STATE_TTL_SECONDS`（預設 600）。
- **state cookie 防 login CSRF**：`/sso/login` 在路徑 `/api/v1/auth/sso` 放一個 httpOnly、SameSite=Lax 的隨機值（cookie 名 `SSO_STATE_COOKIE_NAME`），Redis 只存它的雜湊；callback 比對不符就拒絕（稽核 reason `state_browser_mismatch`）。攻擊者把自己的 callback 網址丟給受害者時，受害者的瀏覽器沒有這個 cookie，所以不會變成以攻擊者身分登入。用 Lax 是因為 Entra 導回 callback 是跨站頂層 GET，Strict cookie 不會被帶上；cookie 在 callback 結束時清除。
- 失敗一律 302 回前端並只給粗分類代碼，實際原因只寫稽核（`auth.sso.failed`）。兩個端點依 IP 限流，超過寫 `auth.sso.rate_limited`。
- 前端與 API 要同站（same-site），`/auth/refresh` 的 Strict refresh cookie 才帶得到。
- 不自動建立帳號：先以 `<tid>:<oid>` 比對，再以 email（只看 `email` claim，不用 `preferred_username`）找啟用中且尚未綁定的帳號。

### CI 與供應鏈

- 第三方 GitHub Actions 鎖完整 commit SHA；workflow 權限只有 `contents: read`；不用任何 secret。
- 相依套件鎖在 `uv.lock`、`pnpm-lock.yaml`；pnpm 只允許 `sharp`、`unrs-resolver` 執行 install script。
- pip-audit 掃 Python 相依套件；`pnpm audit --prod` 掃前端 production 相依套件（High 以上失敗）。
- Semgrep 掃平台原始碼（規則放在 `.semgrep/rules.yml`，不用 registry 規則包，版本鎖在 ci.yml；誤判用 `nosemgrep` 並寫理由）。
- Trivy：`trivy fs` 掃 `uv.lock`、`pnpm-lock.yaml` 的弱點與 Dockerfile 設定錯誤（High 以上失敗）；`scripts/scan-images.sh` 掃 Dockerfile 基底 image 與 compose 的 postgres／redis image（CRITICAL 且上游已修正者失敗，High 只列出）。忽略清單 `.trivyignore.yaml` 每筆有理由與到期日。
- Playwright E2E（`tests/e2e`，CI 的 `e2e` job）跑登入、建 Project、工作區送需求、列表頁；不連真模型（worker `AI_PROVIDER=demo`）、不用 secret。
- worker 的 `AI_PROVIDER=demo` 在 `APP_ENV` 為 staging／production 時拒絕啟動，避免正式環境跑到假模型。

## 尚未實作或已知風險

| 風險 | 說明 | 預定處理 |
|---|---|---|
| **CI 沒有實際執行** | GitHub 帳號付款失敗或超過花費上限，job 沒有啟動；上述掃描與檢查目前都沒有在跑 | owner 立即處理 |
| 沒有認證與授權 | 所有端點公開（目前只有健康檢查） | Phase 1 |
| `/health` 公開版本與環境名稱 | 未認證即可讀 | Phase 1／Nginx |
| 沒有 HTTPS 與反向代理 | Nginx 尚未建立 | 部署前 |
| 沒有稽核紀錄、Rate Limiting | 規格書 6.11、Phase 1 | Phase 1 |
| 平台用 PostgreSQL 超級使用者連線 | api 使用 `POSTGRES_USER`（image 建立的是超級使用者），違反規格書 5.4「不得使用最高權限帳號」 | Phase 1 前建立受限 DB Role |
| image 沒有鎖 digest | tag 可被覆寫 | 部署前 |
| 上游 image 的 HIGH 弱點只列出不擋 | debian／alpine 基底 image 長期有未修補的 HIGH 套件；只擋 CRITICAL | 部署前改用鎖 digest 並定期升版 |
| 範例密碼可用於正式環境 | 後端不會拒絕 `change-me` 開頭的密碼 | 部署前 |
| Redis 密碼出現在行程參數與 container 環境變數 | 能進 container 或 `docker inspect` 的人看得到 | 可改用設定檔或 Secret Manager |

## 之後要守的規則（ADR）

- Agent 讀不到任何應用的正式資料；模型呼叫只能經 AI Gateway，送出前遮罩並稽核（ADR-0004）。
- Agent 的工具權限定義在程式碼，不能用 API 放大（ADR-0005）。
- Agent 對 Gitea 的權限限縮到單一應用 repo，不能直接 push `main`（ADR-0006）。
- 正式環境發布一律人工核准（ADR-0008）。
- Project 相關 API（含 Agent 任務、日誌、SSE）套用同一套可見性檢查，且要有權限測試（ADR-0010）。
- SSO 不自動建立帳號（ADR-0013）。
- 密碼用 Argon2id；SSO 用 OIDC Authorization Code + PKCE（規格書 3.2、6.2）。
