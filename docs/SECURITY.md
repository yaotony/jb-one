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

### 監控與指標端點（#45）

暴露面：

| 端點 | 位置 | 保護 |
|---|---|---|
| api `GET /metrics` | api 容器 8000（與 API 同一個 port） | 來源 IP 必須在 `METRICS_ALLOWED_CIDRS`（預設 loopback＋私有網段）**且**帶 `Authorization: Bearer <METRICS_TOKEN>`；任一不符回 403（統一錯誤格式）。`METRICS_TOKEN` 未設定時一律 403。token 用常數時間比較。不在 OpenAPI 文件 |
| worker `GET :9808/metrics` | worker 容器，只在 compose 內部網路（不對主機開 port） | 規則同上；`WORKER_METRICS_PORT=0` 可關閉 |
| Grafana | 開發與 prod 都只綁 `127.0.0.1:3001` | IT Admin 獨立帳號（`GRAFANA_ADMIN_USER`／`GRAFANA_ADMIN_PASSWORD`，prod 必填）；不開放註冊、不允許匿名；不接平台 SSO |
| Prometheus、Alertmanager | 開發只綁 `127.0.0.1`；prod 不對主機開 port | 沒有登入機制，只能靠網路隔離 |
| Loki、promtail、exporter | 只在 compose 內部網路 | 沒有登入機制，只能靠網路隔離 |

- 指標內容只有數字與低基數分類（路徑樣板、狀態碼、provider、model、agent_code、錯誤代碼），不含使用者資料、prompt、request_id 或路徑參數值；沒對到路由的請求一律記成 `unmatched`。
- `METRICS_TOKEN` 在 api、worker、Prometheus 共用（Prometheus 以 compose config 掛成檔案讀取，不寫進設定檔）；prod 必填，開發 compose 有固定的開發 token。`.env.example` 的值是假值。
- `/metrics` 不可經反向代理對外公開（Nginx 尚未建立，建立時要擋掉這個路徑）；uvicorn 的 `--proxy-headers` 只信任 127.0.0.1 送來的 `X-Forwarded-For`，來源 IP 不能被外部偽造。
- promtail 讀 `/var/lib/docker/containers`（唯讀、以 root 執行才能讀 root 擁有的日誌檔、`cap_drop: ALL`），**不掛 Docker socket**；node-exporter 唯讀掛載主機 `/`、`/proc`、`/sys`。兩者都會讀到主機上其他 container 的日誌檔或檔案系統資訊，promtail 只送 compose 專案 `jb-one` 的日誌到 Loki。
- 日誌集中到 Loki 之後，能進 Grafana 的人就看得到所有服務的日誌：Grafana 只給 IT Admin；應用日誌本來就不寫密碼、token 與原文 prompt（稽核與 Gateway 只存雜湊）。
- postgres-exporter 目前沿用 `POSTGRES_USER` 連線（與平台相同的超級使用者，見下方已知風險），之後建立受限 DB Role 時一併改成唯讀監控帳號（`pg_monitor`）。

### CI 與供應鏈

- 第三方 GitHub Actions 鎖完整 commit SHA；workflow 權限只有 `contents: read`；不用任何 secret。
- 相依套件鎖在 `uv.lock`、`pnpm-lock.yaml`；pnpm 只允許 `sharp`、`unrs-resolver` 執行 install script。
- pip-audit 掃 Python 相依套件。

### 壓測用假 Provider 與上線前複檢（#50）

- `AI_FAKE_PROVIDER` 只在非 production 生效：`APP_ENV=production` 時設為 `true` 會讓 api、worker 啟動失敗，prod compose 另外固定寫死 `false`。壓測環境（`scripts/loadtest/docker-compose.loadtest.yml`）放寬的 rate limit 不可帶到正式環境。
- `scripts/security-recheck.sh` 把權限矩陣、gitleaks、pip-audit、pnpm audit、暴露面檢查接成可重複執行的腳本；人工項目清單在 [`OPERATIONS.md`](OPERATIONS.md)「正式上線前資安複檢清單」。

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
| Prometheus／Alertmanager／Loki 沒有認證 | 只靠不對主機開 port 與 compose 內部網路隔離；能進 compose 網路的人可以讀全部指標與日誌 | 有需要時加反向代理認證 |
| Grafana 沒有 HTTPS、沒有 MFA | 只綁 127.0.0.1；對外要等 Nginx＋HTTPS | 部署前（Nginx） |
| postgres-exporter 用超級使用者連線 | 同「平台用 PostgreSQL 超級使用者連線」 | 改成 `pg_monitor` 唯讀帳號 |

## 之後要守的規則（ADR）

- Agent 讀不到任何應用的正式資料；模型呼叫只能經 AI Gateway，送出前遮罩並稽核（ADR-0004）。
- Agent 的工具權限定義在程式碼，不能用 API 放大（ADR-0005）。
- Agent 對 Gitea 的權限限縮到單一應用 repo，不能直接 push `main`（ADR-0006）。
- 正式環境發布一律人工核准（ADR-0008）。
- Project 相關 API（含 Agent 任務、日誌、SSE）套用同一套可見性檢查，且要有權限測試（ADR-0010）。
- SSO 不自動建立帳號（ADR-0013）。
- 密碼用 Argon2id；SSO 用 OIDC Authorization Code + PKCE（規格書 3.2、6.2）。
