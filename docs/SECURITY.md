# 資安

分成「已經做到的」和「還沒做到的」。不要把後者當成已有保護。

## 已實作

### Secret

- 密碼與連線字串一律由環境變數注入；`.env` 在 `.gitignore` 與 `.dockerignore`，只提交假值的 `.env.example`。
- compose 檔沒有預設密碼，缺值就拒絕啟動。
- 設定錯誤訊息只列變數名稱，不含變數值。
- CI 有 gitleaks 掃完整 git 歷史（**目前 CI 沒有實際執行**，見下方）。

### Container 與網路

- api、worker、web 以非 root（uid 10001）執行，`cap_drop: ALL`；api 與 worker 另外是唯讀檔案系統（附件寫在 volume `attachments`，worker 以唯讀掛載）。
- 所有服務 `no-new-privileges`；沒有 `privileged`、沒有掛 Docker socket。
- worker 沒有對外 port。PostgreSQL、Redis 在基底與正式組合不發布 port；開發 override 的 port 只綁 `127.0.0.1`。
- Redis 需要密碼。
- image 用固定版本 tag，不用 `latest`。
- `scripts/check-compose.sh` 檢查上述的 port、tag、privileged 與 Docker socket 規則。

### API

- 錯誤回應不含 stack trace；驗證錯誤不回傳輸入值；健康檢查只回報例外類別。
- `X-Request-ID` 只接受安全字元，避免日誌注入。
- `APP_ENV=production` 關閉 `/docs` 與 `/openapi.json`。
- 應用日誌只記路徑，不記 query string；uvicorn 自己的 access log 已關閉（`core/logging.py`），所以 SSE 網址裡的 ticket 不會出現在應用日誌。

### 認證與授權（Phase 1）

- 密碼用 Argon2id；access token 是 JWT（預設 15 分鐘），refresh token 預設 14 天、只放 httpOnly cookie（路徑限 `/api/v1/auth`、預設 SameSite=Strict），資料庫只存雜湊。
- refresh 每次輪替；重用已輪替的 token 會撤銷整串並寫稽核 `auth.refresh.reuse_detected`。停用使用者或管理者重設密碼會撤銷該使用者所有 refresh token；自己改密碼會撤銷其他裝置的登入。
- 登入與 refresh 依 IP 與帳號 rate limit（Redis），超過回 429；登入失敗訊息不區分「帳號不存在」或「密碼錯」。
- 權限碼（`core/permissions.py`）管能不能呼叫；Project 相關資源另套用可見性（ADR-0010）：看不到的專案、對話、任務、文件一律 404，不洩漏是否存在。部門範圍由 `services/scope.py` 限制，Department Admin 不能提權。
- 稽核紀錄 `audit_logs` 是 append-only（資料庫 trigger 拒絕 UPDATE、DELETE、TRUNCATE）；寫入前遞迴移除名稱含 `password`、`token`、`secret`、`authorization`、`cookie` 的欄位，查詢回應再遮蔽一次。

### SSO（Entra ID，ADR-0013）

- OIDC Authorization Code + PKCE（S256）；ID Token 只接受 RS256，驗簽章、`iss`、`aud`、`exp`／`iat`、`nonce`，且 `tid` 必須等於 `ENTRA_TENANT_ID`（必須是 GUID，不接受 `common`／`organizations`）。
- state、nonce、PKCE verifier 存 Redis，callback 用 `GETDEL` 一次性取出，重放即失效；有效秒數 `SSO_STATE_TTL_SECONDS`（預設 600）。
- **state cookie 防 login CSRF**：`/sso/login` 在路徑 `/api/v1/auth/sso` 放一個 httpOnly、SameSite=Lax 的隨機值（cookie 名 `SSO_STATE_COOKIE_NAME`），Redis 只存它的雜湊；callback 比對不符就拒絕（稽核 reason `state_browser_mismatch`）。攻擊者把自己的 callback 網址丟給受害者時，受害者的瀏覽器沒有這個 cookie，所以不會變成以攻擊者身分登入。用 Lax 是因為 Entra 導回 callback 是跨站頂層 GET，Strict cookie 不會被帶上；cookie 在 callback 結束時清除。
- 失敗一律 302 回前端並只給粗分類代碼，實際原因只寫稽核（`auth.sso.failed`）。兩個端點依 IP 限流，超過寫 `auth.sso.rate_limited`。
- 前端與 API 要同站（same-site），`/auth/refresh` 的 Strict refresh cookie 才帶得到。
- 不自動建立帳號：先以 `<tid>:<oid>` 比對，再以 email（只看 `email` claim，不用 `preferred_username`）找啟用中且尚未綁定的帳號。

### AI Gateway 與 Agent 的資料保護（Phase 2，ADR-0004、0005、0014）

**模型呼叫只有一個出口。** 所有對模型的呼叫都經 `integrations/llm` 的 `AIGateway`；Agent 程式碼（`apps/agent-engine`）只能透過 `AgentRuntime.complete()`／`stream_complete()` 發請求，沒有任何 HTTP 或 SDK 直連。`openai`、`local` Provider 只有骨架（呼叫丟 `NotImplementedError`／回 501）。

**Gateway 遮罩（送出前）。** 規則式（正則＋檢查碼）遮罩 `system`、所有訊息文字與工具結果，再送給 Provider：

| 類型 | 標記 | 判斷 |
|---|---|---|
| 信用卡 | `[信用卡]` | 13～19 位數且通過 Luhn |
| 身分證字號 | `[身分證]` | 格式＋檢查碼 |
| 居留證 | `[居留證]` | 新舊式，格式＋檢查碼 |
| Email | `[Email]` | 格式 |
| 銀行帳號 | `[銀行帳號]` | 需要「帳號、戶頭、匯款帳號…」等關鍵字在前，10～16 位數 |
| 統一編號 | `[統編]` | 需要「統編、統一編號…」關鍵字在前，8 位數且通過檢查碼 |
| 手機 | `[手機]` | `09xx-xxx-xxx`、`+886 9…` |
| 市話 | `[市話]` | 含區碼，9～10 位數 |

- 統編與銀行帳號要求前面有關鍵字，避免誤殺訂單編號與一般 8 位數字；可用 `AI_MASK_EXTRA_RULES_JSON` 追加規則。
- **限制**：遮罩是規則式，**不涵蓋姓名、地址、護照、生日、自由文字描述的個資**；**圖片附件的像素不會被遮罩**——圖片以 base64 經 Gateway 送給 Anthropic 辨識，只有辨識回傳的文字會再套同一套遮罩（`AIGateway.mask_text`）後才寫回資料庫或進入後續上下文。所以不要上傳含個資的截圖。
- 工具定義與模型自己產生的 `tool_use` 不遮罩。

**Gateway 紀錄不含原文。** 每次 Provider 呼叫寫一筆 `llm_calls`：provider、模型、Token、延遲、成本、任務與 Agent、遮罩命中的**類型與數量**、遮罩後內容的 SHA-256。不存 prompt、回應原文，也不存遮罩前的文字——稽核資料本身不成為新的外洩點。

**API key 隔離。**

- `ANTHROPIC_API_KEY` 只由 `GatewaySettings`（`SecretStr`）讀取；`repr`、序列化、日誌、錯誤訊息、稽核、任何 API 回應都只會看到遮蔽值。`GET /ai/providers` 只回 `configured`（有沒有設定）。
- agent-engine 的程式碼不讀這個變數、拿不到 key 的原文（程式碼層面的隔離：Gateway 與 Agent 在同一個 worker 程序內執行，程序環境變數裡有 key，沒有自動測試強制這點，靠 review 把關）。
- **key 在哪些程序**：Gateway 在 `api` 程序與 `worker` 程序內執行（api：測試連線、專案摘要重新整理；worker：Agent 任務），所以這兩個 container 的環境變數都有它（compose 以 YAML anchor 共用同一組環境）。web、postgres、redis 沒有。已知限制：能進 api／worker container 或 `docker inspect` 的人看得到 key（見下方風險表）。
- 測試用 `FakeProvider`，CI 不連真模型、不需要 key。

**預算與熔斷。**

- 每次呼叫帶任務剩餘 Token 預算；單次 `max_tokens` 超過剩餘預算或 `AI_MAX_TOKENS_PER_CALL` 就拒絕。呼叫後用量超過預算，任務判定 `budget_exceeded`。
- **每月成本上限**：`AI_MONTHLY_BUDGET_TWD`（預設 3000，UTC 月）。達上限後 Gateway 回 `AI_BUDGET_EXCEEDED`、`POST /ai/generate` 回 429 `AI_MONTHLY_BUDGET_EXCEEDED` 並寫稽核 `ai.generate.rejected`；Dashboard 對 `ai.usage.read` 顯示警示。
- 同一 Provider 連續 5 次 5xx／連線失敗／逾時開路 60 秒（狀態存 Redis，多程序共用）；429 退避重試但不計熔斷。
- 全平台同時執行的任務上限 `AI_MAX_CONCURRENT_TASKS`（預設 10），防止單點塞爆與成本暴衝。

**SSE ticket 機制。** `EventSource` 不能帶 `Authorization`，所以前端先用 Bearer 呼叫 `POST /ai/events/ticket`，換到一次性 ticket 再放在網址 `?ticket=`：

- ticket 是 32 bytes 隨機值，存 Redis，綁定「使用者＋專案」，預設 60 秒過期，`GETDEL` 取用後即失效（不能重放）。
- 訂閱當下重新檢查可見性：使用者已看不到專案回 404；ticket 無效、過期、已用過回 401；ticket 屬於別的專案 404。
- 長效 access token 不會出現在網址；應用日誌不記 query string。**反向代理（Nginx）的 access log 預設會記 query string，要關掉或遮蔽 `ticket`**（Nginx 尚未建立，部署時要處理）。

**任務日誌輸出再遮罩。** `GET /ai/tasks/{id}/logs` 只給發起人與有 `ai.tasks.manage`／`agents.read` 的人；輸出前 `services/log_sanitizer.py` 再清一次：金鑰類欄位（`api_key`、`authorization`、`token`…）整個換掉、遮罩前原文欄位（`prompt`、`raw`、`messages`…）整個隱藏、字串內的 `sk-ant-…`、Bearer、JWT 換成 `[已遮蔽]`，其餘再套 Gateway 的個資遮罩。執行日誌設計上本來就不含 prompt 原文，這是第二層。

**Agent 的權限邊界。**

- Agent 的 prompt、工具清單、流程在程式碼裡（ADR-0005）；沒有 API 能新增 Agent、改 prompt 或放大工具權限。`PATCH /agents/{id}` 只能改模型（限允許清單）、Token 預算、逾時、重試與啟停，且需 `agents.manage`；每次變更寫稽核。
- 目前沒有任何工具能讀應用的正式資料（也還沒有應用）。Agent 只讀得到本任務對話的訊息、附件與文件、專案摘要（`DbAgentRuntime` 以任務限縮查詢範圍）。
- 取消、重新執行、人工接管都檢查發起人或 `ai.tasks.manage`，並寫稽核。

**附件。** 白名單（PDF、docx、xlsx、PNG、JPEG、WebP、txt、md、csv）以副檔名＋宣告 MIME＋檔頭三者核對，單檔上限 `ATTACHMENT_MAX_BYTES`（預設 20 MB）；檔名不用在儲存路徑（`<aa>/<bb>/<uuid>`）；下載一律 `Content-Disposition: attachment`。**沒有病毒掃描**（第一版刻意不做）。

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

### 資料庫備份（Phase 7，#46）

- 備份檔是整個平台資料庫（含密碼雜湊、稽核、對話內容），只存在 volume `backups`，只有 ops-worker 掛載可寫、還原演練容器唯讀掛載；api、worker 都沒有掛。備份檔沒有另外加密，主機與備份磁碟的存取權限要和資料庫同等級（移到 NAS 或異地時同樣適用）。
- 連線密碼只經 `PGPASSWORD` 環境變數傳給 pg_dump，不在指令列、日誌、錯誤訊息或稽核；錯誤訊息另外把密碼字串換成 `***`。
- 還原演練的臨時 PostgreSQL（`restore-db`）只在 compose 內部網路、不對主機開 port、用 trust 認證，演練結束連同 volume 刪除；它不連正式資料庫。
- 查看紀錄需 `ops.backups.read`、手動觸發需 `ops.backups.manage`；手動觸發與備份失敗都寫稽核。

### 告警 webhook 與異常紀錄（Phase 7，#48）

- **告警 webhook**（`POST /api/v1/ops/alerts/webhook`）是唯一不用使用者登入就能寫資料的業務端點，只給 Alertmanager 用：必須帶 `Authorization: Bearer <OPS_ALERT_WEBHOOK_TOKEN>`（至少 16 字元，常數時間比較）。沒帶、帶錯，或伺服器沒設定密鑰，一律 401（統一錯誤格式、`WWW-Authenticate: Bearer`），而且**先驗密鑰才解析內容**，未認證的請求不會進到 JSON 解析或資料庫。內容上限 1 MB、1000 則；label／annotation 值截斷到 500 字、最多 50 個，避免灌爆時間軸。
- **密鑰的位置**：api 由環境變數讀（`OPS_ALERT_WEBHOOK_TOKEN`，`SecretStr`，不出現在日誌與錯誤訊息；設定錯誤只列變數名稱）；Alertmanager 由 compose config `alert_webhook_token` 掛成檔案（`credentials_file`），不寫進 `alertmanager.yml`。prod compose 必填（`${OPS_ALERT_WEBHOOK_TOKEN:?…}`），開發 override 有固定的開發值，`.env.example` 是假值。輪替：改 `.env` 後重建 api 與 alertmanager（兩邊同時換，中間幾秒的告警會 401，Alertmanager 會重送）。
- **暴露面**：webhook 與 API 同一個 port。Alertmanager 在 compose 內部網路呼叫 `http://api:8000`；反向代理（Nginx，之後的票）**不應把 `/api/v1/ops/alerts/webhook` 對外公開**，只讓內部網段呼叫。知道密鑰的人可以偽造告警（只會建立異常與通知，不會執行任何動作）。
- **權限**：讀異常、規則、靜音時段需 `ops.incidents.read`（Auditor 也有）；處置需 `ops.incidents.manage`；改規則與靜音需 `ops.rules.manage`；系統監控彙總需 `ops.overview.read`。一般成員一律 403。處置、規則與靜音的變更都寫稽核。
- **SSE**：`GET /ops/incidents/events` 用「範圍 ticket」（`scope=ops`，綁使用者、60 秒、一次性）；Project 的 ticket 不能拿來連，反之亦然；連線當下重新檢查 `ops.incidents.read`。
- **資料內容**：異常與時間軸只存告警的 labels／annotations、內部事件的 id 與錯誤訊息（例如備份失敗原因、任務名稱與 agent_code），不存 prompt、正式資料或連線字串（備份錯誤訊息在 #46 已遮蔽密碼）。平台內通知只寄給有 `ops.incidents.manage` 的人。
- **Prometheus reload**：ops-worker 呼叫 Prometheus 的 `POST /-/reload`（`--web.enable-lifecycle`）。這個 lifecycle API 沒有認證，任何能連到 Prometheus 的容器都能叫它 reload 或 `/-/quit`；Prometheus 只在 compose 內部網路、prod 不對主機開 port（見下方已知風險）。規則檔只由平台依規則目錄＋數字閾值產生，沒有使用者輸入的自由文字。

### Maintenance Agent 的工具邊界與白名單修復（Phase 7，#57，ADR-0004、0005）

- **想做也做不到**：A12 的能力由 runtime 介面（`jb_one_agents.agents.maintenance.base.MaintenanceRuntime`）決定，介面上只有：經 Gateway 的模型呼叫、執行日誌、讀異常紀錄、四個唯讀查詢（Loki 日誌、Prometheus 指標、任務中繼資料、部署紀錄）、寫診斷、執行白名單動作。**沒有任何資料庫查詢工具**、沒有讀正式資料或應用 schema 的方法、沒有 Docker API、沒有改權限或設定的工具；`tests/test_engine_maintenance.py` 以工具註冊表（`AGENT_TOOLS["A12"]` 與每個工具的分類）斷言這件事。邊界不是靠 prompt 約束。
- **交給模型的只有唯讀查詢**：模型可以自由呼叫的工具只有 `query_logs`、`query_metrics`、`query_task_records`、`query_deployments`；輸入先用 Pydantic 驗證並夾上限（日誌最近 6 小時、200 行，PromQL 一行 300 字）。LogQL 的服務名稱只接受 `[a-z0-9_-]`，關鍵字以 JSON 字串跳脫，不能注入選擇器。任務查詢只回狀態、錯誤代碼與原因、時間、Token，不回 input／result、對話、需求內容。查詢結果進模型前一律經 Gateway 遮罩。
- **白名單動作**：只有程式碼固定的三個（`rerun_task`、`purge_expired_queue`、`release_temp_attachments`，見 AGENTS_CATALOG.md），每個都是可逆或只清掉過期暫存的操作性動作，透過既有服務執行（`task_controls.prepare_retry`、Redis `LREM` 已過期的 Celery 訊息、附件儲存區內的過期暫存檔）。模型只能「建議」，執行由 LangGraph 節點呼叫 `app.services.remediation.service.run_action`，一筆異常最多自動一個動作。API 不能新增動作（`PUT /ops/settings` 遇到不認得的代碼回 400）；`POST /ops/incidents/{id}/actions` 不在白名單回 400 且不留紀錄。
- **煞車**：自動修復總開關（`ops.settings.manage`）關閉時 Agent 只診斷不動手；同一目標一小時內修復次數達上限（預設 2，人工與 Agent 一起算）時拒絕並轉「待人工處置」；動作前驗證沒過不執行；動作後驗證沒過轉「待人工處置」並通知；A12 停用時完全沒有診斷與自動修復（異常照常建立，監控不依賴 AI）。
- **稽核**：每次動作（含被拒絕、前置檢查沒過）寫一筆 `ops.remediation.<status>`，Agent 觸發時 `user_id` 為空、`details` 帶診斷任務 id；人工觸發帶使用者、IP、request id。`remediation_actions.audit_log_id` 指向它（不加 FK，維持 `audit_logs` append-only 不被參照）。維運設定變更寫 `ops.settings.updated`（`changes` 前後值），重新診斷寫 `ops.incident.diagnose`。
- **權限**：重新診斷與執行動作需 `ops.incidents.manage`；修復紀錄需 `ops.incidents.read`；維運設定讀取需 `ops.incidents.read` 或 `ops.settings.manage`，修改需 `ops.settings.manage`（seed 給 System Admin、IT Admin）。沒有專案的診斷任務只有 `ai.tasks.manage`／`agents.read`／`ops.incidents.read` 看得到，只有 `ai.tasks.manage` 能取消，不能重新執行或接管。
- **自己診斷自己**：A12 連續失敗、診斷任務卡住這兩種異常不會自動交給 A12，避免迴圈。

### CI 與供應鏈

- 第三方 GitHub Actions 鎖完整 commit SHA；workflow 權限只有 `contents: read`；不用任何 secret。
- 相依套件鎖在 `uv.lock`、`pnpm-lock.yaml`；pnpm 只允許 `sharp`、`unrs-resolver` 執行 install script。
- pip-audit 掃 Python 相依套件（`uv export` 後掃，排除本地套件 `jb-one-llm`、`jb-one-agents`、`jb-one-worker`）。
- **pip-audit 例外：pillow 的 CVE-2026-137940**（`.github/workflows/ci.yml` 以 `--ignore-vuln CVE-2026-137940` 排除，workflow 註解有同樣的說明）：
  - 原因：`pillow 13.0.0`（附件縮圖用）有這個 CVE，截至 2026-12-25 **沒有已發布的修正版本**，不排除的話 infrastructure job 會永遠紅燈，其他真正的新漏洞反而被忽略。
  - 暴露面：只有「已登入且有 `conversations.write` 的專案成員」上傳的圖片（PNG／JPEG／WebP，通過副檔名、MIME、檔頭核對，≤20 MB）會進 Pillow 產縮圖；api 容器非 root、唯讀檔案系統、`cap_drop: ALL`。
  - 追蹤：列在 `PHASE_2_REPORT.md` 的已知問題（還沒有對應的 GitHub issue，建議 owner 開單追蹤）；每個 Phase 結束或 pillow 發布新版時重新檢查。2026-12-25 實測：不加排除時 pip-audit 只回報這一項，加了 `--ignore-vuln` 後通過（`No known vulnerabilities found, 1 ignored`）。
  - **解除條件**：pillow 發布含修正的版本 → `uv lock --upgrade-package pillow`、確認測試通過、移除 `--ignore-vuln` 與這段說明。若評估後暴露面不可接受，改為暫時停用圖片縮圖。

## 尚未實作或已知風險

| 風險 | 說明 | 預定處理 |
|---|---|---|
| **CI 沒有實際執行** | GitHub 帳號付款失敗或超過花費上限，job 沒有啟動；上述掃描與檢查目前都沒有在跑 | owner 立即處理 |
| pillow CVE-2026-137940 | 無修正版本，已在 CI 排除並記錄（見上） | 等上游修正版 |
| `/health` 公開版本與環境名稱 | 未認證即可讀 | Nginx 層限制或移除欄位 |
| 沒有 HTTPS 與反向代理 | Nginx 尚未建立 | 部署前 |
| 反向代理後的來源 IP | api 的 Dockerfile 以 `--proxy-headers` 啟動，但 uvicorn 預設只信任 `127.0.0.1` 的 `X-Forwarded-For`；Nginx 在另一個 container 時，rate limit 與稽核的 IP 會是 Nginx 的位址 | 建立 Nginx 時設定 `--forwarded-allow-ips`（限 Nginx 位址，不用 `*`）並驗證稽核 IP |
| 平台用 PostgreSQL 超級使用者連線 | api 與 worker 使用 `POSTGRES_USER`（image 建立的是超級使用者），違反規格書 5.4「不得使用最高權限帳號」 | Phase 3 建立應用 schema 時一併建立受限 DB Role |
| API key 在 api 與 worker 的環境變數 | 能進 container 或 `docker inspect` 的人看得到 | 改用 Secret Manager 或唯讀掛載的 secret 檔；至少限制誰能登入主機 |
| 遮罩涵蓋有限 | 不含姓名、地址、護照、生日；圖片像素不遮罩 | 之後評估更多規則或本地模型（ADR-0004 後果）；使用說明要提醒不要上傳含個資的截圖 |
| 附件沒有病毒掃描 | 只限制類型、檔頭、大小 | 之後評估 |
| worker 掛掉時 running 任務會卡住 | 取消旗標不會被處理，任務停在 running／queued | 由 IT Admin「人工接管」（`ai.tasks.manage`）收尾；之後可加逾時回收 |
| Nginx access log 會記 SSE ticket | ticket 一次性、60 秒，風險低，但仍不該進日誌 | 建立 Nginx 時設定（見上） |
| image 沒有鎖 digest | tag 可被覆寫 | 部署前 |
| 沒有掃前端相依套件與 image | 只有 pip-audit；沒有 `pnpm audit`、Trivy、Semgrep | Phase 5 或更早 |
| 範例密碼可用於正式環境 | 後端不會拒絕 `change-me` 開頭的密碼 | 部署前 |
| Redis 密碼出現在行程參數與 container 環境變數 | 能進 container 或 `docker inspect` 的人看得到 | 可改用設定檔或 Secret Manager |
| 沒有 Idempotency Key | 規格書 6.11 | 之後 |
| 告警 webhook 只靠共享密鑰 | 沒有來源 IP 限制；密鑰外洩可偽造告警（建立異常與通知，不會執行動作） | 反向代理建立時擋掉外部對 `/api/v1/ops/alerts/webhook` 的存取 |
| Prometheus lifecycle API 沒有認證 | ops-worker 需要 `/-/reload`；能進 compose 網路的人也能 reload 或關掉 Prometheus | 有需要時在 Prometheus 前加反向代理認證 |
| Prometheus／Alertmanager／Loki 沒有認證 | 只靠不對主機開 port 與 compose 內部網路隔離；能進 compose 網路的人可以讀全部指標與日誌 | 有需要時加反向代理認證 |
| Grafana 沒有 HTTPS、沒有 MFA | 只綁 127.0.0.1；對外要等 Nginx＋HTTPS | 部署前（Nginx） |
| A12 的 `rerun_task` 會停止「看起來卡住」的任務 | 前置檢查以「這次執行超過任務逾時」判斷卡住；若 worker 其實還活著，舊的執行可能與重跑的執行同時存在（舊的那次在下一次模型呼叫前檢查時，任務狀態是 queued／running，不會停下）。同一任務最多重跑一次 | 觀察實際發生率；必要時在 worker 加執行 id 比對 |
| A12 查詢結果可能夾帶日誌裡的個資 | 日誌是平台與 Agent 的結構化日誌，進模型前經 Gateway 遮罩；遮罩涵蓋有限（見上） | 同「遮罩涵蓋有限」 |
| postgres-exporter 用超級使用者連線 | 同「平台用 PostgreSQL 超級使用者連線」 | 改成 `pg_monitor` 唯讀帳號 |

## 之後要守的規則（ADR）

- Agent 讀不到任何應用的正式資料；模型呼叫只能經 AI Gateway，送出前遮罩並稽核（ADR-0004；Phase 2 已落實，新增 Agent 與工具時要維持）。
- Agent 的工具權限定義在程式碼，不能用 API 放大（ADR-0005）。新增任何能讀取資料的工具都要先更新 `AGENT_RULES.md` 並經 review。
- 第一版只有 Anthropic Provider；新增 Provider 要走同一個 Gateway、同一套遮罩與 `llm_calls`（ADR-0014）。
- Agent 對 Gitea 的權限限縮到單一應用 repo，不能直接 push `main`（ADR-0006）。
- 正式環境發布一律人工核准（ADR-0008）。
- Project 相關 API（含 Agent 任務、日誌、SSE）套用同一套可見性檢查，且要有權限測試（ADR-0010）。
- SSO 不自動建立帳號（ADR-0013）。
- 密碼用 Argon2id；SSO 用 OIDC Authorization Code + PKCE（規格書 3.2、6.2）。

### 維運報告（Phase 7，#59，ADR-0004）

- **AI 只看彙整數字**：「摘要與建議」只把統計後的 metrics（次數、比例、成本）交給 AI Gateway，不含異常內文、日誌、使用者資料或正式資料；Gateway 照常遮罩、受每月預算與熔斷限制，呼叫記在 `llm_calls`（`agent_code` 為 `ops_report`）。可用 `OPS_REPORT_AI_SUMMARY_ENABLED` 或 `ops_settings.report_ai_summary_enabled` 完全關閉。
- **AI 輸出不改變報告結構**：AI 文字的標題一律降到第三層以下，數字以模板產生的表格為準；前端用 react-markdown 渲染（不解析原始 HTML）。
- **權限**：讀取與下載 PDF 需 `ops.reports.read`（System Admin、IT Admin、Auditor）；手動產生需 `ops.reports.manage`（System Admin、IT Admin），並寫稽核 `ops.report.generated`。PDF 下載回應帶 `Cache-Control: no-store`。
- **PDF 轉換**是純 Python（`reportlab`），不呼叫外部程式、不抓遠端資源。

