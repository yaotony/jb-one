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

### CI 與供應鏈

- 第三方 GitHub Actions 鎖完整 commit SHA；workflow 權限只有 `contents: read`；不用任何 secret。
- 相依套件鎖在 `uv.lock`、`pnpm-lock.yaml`；pnpm 只允許 `sharp`、`unrs-resolver` 執行 install script。
- pip-audit 掃 Python 相依套件。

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
| 沒有掃前端相依套件與 image | 只有 pip-audit；沒有 `pnpm audit`、Trivy、Semgrep | Phase 5 或更早 |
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
