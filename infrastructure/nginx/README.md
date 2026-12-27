# infrastructure/nginx

正式環境的反向代理（P5-e1 #139）。`docker-compose.prod.yml` 的 `nginx` 服務以唯讀掛載
[`nginx.conf`](nginx.conf)；開發環境沒有 Nginx（各服務直接綁 `127.0.0.1`）。

## 部署

1. 準備 TLS 憑證（憑證鏈與私鑰，PEM），放在主機上只有 root 讀得到的位置，`.env` 設定：

   ```bash
   NGINX_TLS_CERT_FILE=/etc/jb-one/tls/fullchain.pem
   NGINX_TLS_KEY_FILE=/etc/jb-one/tls/privkey.pem
   ```

   container 以 uid 101 執行，掛進去的兩個檔案要讓它讀得到（例如 `chmod 0644 fullchain.pem`、
   `chown 101 privkey.pem && chmod 0400 privkey.pem`）。
2. web image 建置時，`NEXT_PUBLIC_API_URL` 與 `NEXT_PUBLIC_RUNTIME_URL` 都設成對外的 https origin
   （例如 `https://jb-one.example.com`；`/api/` 與 `/runtime/` 由 Nginx 轉送，所以是同一個網域），
   `.env` 的 `CORS_ORIGINS`、`FRONTEND_URL` 也用這個 origin。
3. `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d`。prod 組合裡**只有 nginx
   對外發布 80／443**（`NGINX_HTTP_PORT`、`NGINX_HTTPS_PORT`）；api、web、runtime 等只綁 `127.0.0.1`
   給維運在主機上檢查。
4. 驗證：`./scripts/security-recheck.sh --nginx-conf infrastructure/nginx`（靜態檢查），上線後再加
   `--base-url https://jb-one.example.com` 做實際探測。

更新憑證後 `docker compose -f docker-compose.yml -f docker-compose.prod.yml restart nginx`。

## 路由

| 路徑 | 轉給 | 說明 |
|---|---|---|
| `/` | `web:3000` | 前端 |
| `/api/` | `api:8000` | 平台 API；不緩衝（SSE）；支援 WebSocket 升級（n8n 編輯器） |
| `/runtime/` | `runtime:8001` | Metadata Runtime（`/runtime/prod/apps/…`、`/runtime/test/apps/…`） |
| `/health/live`、`/runtime/health/live` | api、runtime | 只開存活檢查 |

http（80）只回 `/health/live`（負載平衡器用），其他一律 301 到 https。

## 擋下的端點（`deny all`，回 403）

這些端點只給 compose 內部網路呼叫（Prometheus、Alertmanager、n8n、worker 都直接連 `api:8000`／
`runtime:8001`，不經 Nginx）。清單依 `docs/SECURITY.md` 與程式碼的實際路由逐一核對：

| 路徑 | 呼叫者 | 端點本身的防護 |
|---|---|---|
| `/metrics`（含底下任何路徑） | Prometheus | `METRICS_TOKEN`＋來源 IP 白名單 |
| `/health`、`/health/ready` | 維運（主機上的 `127.0.0.1:8000`） | 無（含版本、環境與依賴狀態） |
| `/runtime/health/ready` | 同上 | 無 |
| `/runtime/internal/*`（部署、重設測試資料、使用者待簽彙總、應用健康） | worker、api | `RUNTIME_INTERNAL_SECRET` |
| `/api/v1/ops/alerts/webhook` | Alertmanager | `OPS_ALERT_WEBHOOK_TOKEN` |
| `/api/v1/automation/recipients/resolve`、`/api/v1/automation/runs/report` | n8n 平台節點 | 內部簽章（`INTERNAL_SERVICE_SECRET`） |
| `/api/v1/notifications/render`、`/api/v1/notifications/send` | n8n 平台節點 | 內部簽章 |
| `/api/v1/integrations/connections/{id}/resolve`、`…/invoke` | n8n | 內部簽章 |

Nginx 比對前會正規化網址（合併 `//`、解 `%XX`、處理 `./`），結尾多一個 `/` 也一樣擋。
`scripts/security-recheck.sh` 的 nginx 檢查會依 Nginx 的 location 選擇規則，確認上表每一個網址都不會
落到會轉送的 location，也確認 `/health/live`、登入與 runtime 仍會轉送。

## 其他設定

- **來源 IP**：`X-Forwarded-For` 一律覆寫成 `$remote_addr`（Nginx 是第一層，用戶端自己帶的值不採用）。
  nginx 在 `edge` 網路有固定位址 `NGINX_EDGE_IP`（預設 `172.31.250.10`，子網 `EDGE_SUBNET`），
  api 與 runtime 的 uvicorn 只信任這個位址（`FORWARDED_ALLOW_IPS`，即 `--forwarded-allow-ips`），
  所以登入限流與稽核記到的是真正的用戶端 IP。改了子網或位址要兩個變數一起改。
- **access log**：`ticket` query string（SSE 的一次性 ticket）記成 `ticket=[REDACTED]`；不記 Referer。
- **限流**（每個來源 IP，超過回 429）：`/runtime/` 每秒 50 次（burst 100）；登入、refresh、SSO
  登入與回呼每分鐘 30 次（burst 20）。api 本身另有每個 IP／帳號的登入限流。公司 NAT 後面大量使用者
  共用同一個 IP 時，請依實際流量調高 `nginx.conf` 的 `rate`／`burst`。
- **應用 API 金鑰（P6-d2 #67）**：外部系統用 `Authorization: Bearer jbk_…` 呼叫
  `/runtime/prod/apps/{code}/entities/...`（或 `/runtime/test/...`），走的就是上面的 `/runtime/`
  location：Nginx 原樣轉送 `Authorization` header，**不需要另外設定**。限流分兩層：
  - Nginx：依**來源 IP**，擋單一來源的洪水（不分金鑰、平台 token）；Nginx 的 429 是它自己的錯誤頁，
    不是 JSON，也沒有 `Retry-After`。
  - runtime：依**金鑰**，Redis 滑動視窗，每把金鑰的 `rate_limit_per_minute`（1～3000），超過回
    JSON 的 429 `RATE_LIMITED` 並帶 `Retry-After`、`X-RateLimit-Limit`、`X-RateLimit-Remaining`。
    Redis 故障時放行，靠 Nginx 這一層兜底。
  - 金鑰速率上限 3000 次／分（＝ Nginx 每秒 50 次）：同一個來源 IP 的所有呼叫加起來超過 Nginx 的
    額度時，先被 Nginx 擋。整合流量大的來源要同時調高 `nginx.conf` 的 `rate`／`burst`。
- **TLS**：TLS 1.2／1.3、HSTS（一年）、`X-Content-Type-Options: nosniff`。
- **上傳大小**：`client_max_body_size 25m`（附件與知識文件上限 20 MB）。
- **container 加固**：`nginxinc/nginx-unprivileged` 固定版本、uid 101、`read_only`（暫存都在 tmpfs
  `/tmp`）、`cap_drop: ALL` 只加回 `NET_BIND_SERVICE`、`no-new-privileges`；容器內的低號 port 以
  `net.ipv4.ip_unprivileged_port_start=0` 綁定。`scripts/check-compose.sh` 會檢查這些設定。
