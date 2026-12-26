# 資安

分成「已經做到的」和「還沒做到的」。不要把後者當成已有保護。

## 已實作

### Secret

- 密碼與連線字串一律由環境變數注入；`.env` 在 `.gitignore` 與 `.dockerignore`，只提交假值的 `.env.example`。
- compose 檔沒有預設密碼，缺值就拒絕啟動。
- 設定錯誤訊息只列變數名稱，不含變數值。
- CI 有 gitleaks 掃完整 git 歷史（**目前 CI 沒有實際執行**，見下方）。

### Container 與網路

- api、worker、sandbox-worker、event-dispatcher、web 以非 root（uid 10001）執行，`cap_drop: ALL`；api、worker、sandbox-worker、event-dispatcher 另外是唯讀檔案系統（附件寫在 volume `attachments`、知識文件寫在 volume `knowledge`，worker 都以唯讀掛載；建置日誌寫在 volume `build-logs`，api 以唯讀掛載）。
- 所有服務 `no-new-privileges`；沒有 `privileged`。**只有 sandbox-worker 掛 Docker socket**（見下方「Docker Sandbox 與 sandbox-worker」），api、worker、web 都不掛。
- worker、event-dispatcher 沒有對外 port。PostgreSQL、Redis 在基底與正式組合不發布 port；開發 override 的 port 只綁 `127.0.0.1`。
- Redis 需要密碼。
- image 用固定版本 tag，不用 `latest`。
- `scripts/check-compose.sh` 檢查上述的 port、tag、privileged 與 Docker socket 規則（只允許 sandbox-worker 掛 socket，並檢查它沒有平台秘密、沒有 port、read_only、`cap_drop: ALL`、`no-new-privileges`、只聽 `sandbox` 佇列）。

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

### AI Gateway 與 Agent 的資料保護（Phase 2，ADR-0004、0005、0014、0015）

**模型呼叫只有一個出口。** 所有對模型的呼叫都經 `integrations/llm` 的 `AIGateway`；Agent 程式碼（`apps/agent-engine`）只能透過 `AgentRuntime.complete()`／`stream_complete()` 發請求，沒有任何 HTTP 或 SDK 直連。對話的 `openai`、`local` Provider 只有骨架（OpenAI 只用於 embedding）（呼叫丟 `NotImplementedError`／回 501）。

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
- **embedding 同樣先遮罩**：`AIGateway.embed()`（ADR-0015）對每一段文字套同一套規則，只有遮罩後的文字會送到 embedding 供應商（Voyage 或 OpenAI）；查詢句也一樣。

**Gateway 紀錄不含原文。** 每次 Provider 呼叫（對話與 embedding；`call_type` 區分）寫一筆 `llm_calls`：provider、模型、Token、延遲、成本、任務與 Agent、遮罩命中的**類型與數量**、遮罩後內容的 SHA-256。不存 prompt、回應原文，也不存遮罩前的文字（embedding 呼叫同樣只存遮罩後內容的雜湊，不存送出的文字與向量）——稽核資料本身不成為新的外洩點。

**API key 隔離。**

- `ANTHROPIC_API_KEY`、`VOYAGE_API_KEY`、`OPENAI_API_KEY`（兩者為 embedding，ADR-0015；`OPENAI_API_KEY` 與 Anthropic key 同等隔離，只在 Gateway 的 Settings 讀）只由 `GatewaySettings`（`SecretStr`）讀取；`repr`、序列化、日誌、錯誤訊息、稽核、任何 API 回應都只會看到遮蔽值。`GET /ai/providers` 只回 `configured`（有沒有設定）。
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
- 目前沒有任何工具能讀應用的正式資料（也還沒有應用）。Agent 只讀得到本任務對話的訊息、附件與文件、專案摘要（`DbAgentRuntime` 以任務限縮查詢範圍），以及 `knowledge_search` 經 runtime 檢索介面取回的知識段落（身分固定為任務發起者，範圍同該使用者自己檢索；見下方知識庫段落與 `AGENT_RULES.md`）。
- 取消、重新執行、人工接管都檢查發起人或 `ai.tasks.manage`，並寫稽核。

**知識庫的資料分級與雲端（P6-f，#70；ADR-0015）。** 知識文件的內文會切段後，**遮罩過**再送 Voyage 產生向量，所以要控制哪些分級可以出雲端：

- 每份文件有資料分級 `public`／`internal`／`confidential`。環境變數 `KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS`（逗號分隔，預設空＝都允許；例如 `confidential`）列出**不送雲端**的分級。
- `knowledge_documents.cloud_allowed` 是快照：建立、分級變更、每次處理時依上述設定重算。`cloud_allowed = false` 的文件**不產生向量**（已有的立即刪除）、標示「不可被 AI 使用」（`ai_usable = false`），原檔仍可管理。
- **改設定後**要對既有文件執行 reprocess（`POST /knowledge/documents/{id}/reprocess`）才會依新設定清除或補上向量；但**檢索時會即時排除目前被封鎖的分級**，所以新封鎖的分級在 reprocess 前就不會被命中。
- 沒有本地 embedding：被封鎖的分級就是不能被 AI 檢索，不是改用本地處理（ADR-0015）。
- **部門範圍在 SQL 層過濾**：檢索一次在查詢裡限制「啟用中、`cloud_allowed`、段落版本等於 `indexed_version`、分級未被封鎖、部門為全公司或在使用者部門含下層」（System Admin、IT Admin 不限；Auditor 依一般規則），不是撈出後再過濾，所以沒有權限的段落不會進到記憶體或回應。Agent 代使用者檢索（`principal_for_user`）走同一套範圍。
- **管理範圍**：`knowledge.manage` 的 Department Admin 只能管本部門含下層的文件，不能指定全公司、也看不到全公司文件；範圍外的文件回 404（不洩漏是否存在）；每次上傳、改分級、改部門、停用、刪除都寫稽核（`knowledge_document.*`）。
- **段落原文**（`knowledge_chunks.content`）以未遮罩的原文存在資料庫，因為檢索結果要回給有權限的使用者；只有送出的 embedding 請求被遮罩。因此資料庫與備份要當作含公司內部文件保護，真正機敏的文件要設成被封鎖的分級。
- **檔案存放**：原檔放 compose volume `knowledge`（容器內 `KNOWLEDGE_ROOT`，預設 `/data/knowledge`），路徑 `<aa>/<bb>/<uuid>`，不用使用者提供的檔名，讀取前驗證路徑不離開根目錄；api 可寫、worker 唯讀。類型只收 PDF、docx、xlsx、txt、md、csv，副檔名＋檔頭核對，單檔上限 `KNOWLEDGE_MAX_BYTES`；**沒有病毒掃描**（同附件）。
- **API key**：`VOYAGE_API_KEY`、`OPENAI_API_KEY` 只由 `GatewaySettings` 讀取，規則同 `ANTHROPIC_API_KEY`（不進回應、日誌、稽核）；未設定時知識庫處理失敗並標示原因，不會回退到其他供應商。

**附件。** 白名單（PDF、docx、xlsx、PNG、JPEG、WebP、txt、md、csv）以副檔名＋宣告 MIME＋檔頭三者核對，單檔上限 `ATTACHMENT_MAX_BYTES`（預設 20 MB）；檔名不用在儲存路徑（`<aa>/<bb>/<uuid>`）；下載一律 `Content-Disposition: attachment`。**沒有病毒掃描**（第一版刻意不做）。

### 內部 Gitea 與應用 repo 的憑證（P4-a #47，ADR-0006）

- **管理 token**（`GITEA_ADMIN_TOKEN`，scope all）只由 `integrations/git` 的 `GiteaSettings`（`SecretStr`）讀取，放在 HTTP header，不出現在網址、錯誤訊息、日誌、稽核或 API 回應。和 Anthropic key 一樣在 api 與 worker 的 container 環境變數裡（見風險表）。
- **Agent token 限定單一 repo**：每個應用 repo 建一個 Gitea 受限（restricted）帳號，只被加為該 repo 的 write 協作者，token scope 只有 `write:repository`、`write:issue`（PR 留言）。受限帳號看不到它沒有被加入的 repo（2026-12-25 以 Gitea 28.5.0 實測：讀其他 repo 回 404）。帳號密碼每次隨機產生、只在產 token 的那次呼叫裡用到，不存。產生新 token 前會撤銷同帳號先前的 Agent token（重試或逾時留下、平台沒存到的那把也會被撤銷；實測舊 token 之後回 401）；帳號已存在時先比對 full_name 標記，不是平台建立的同名帳號不會被重設密碼。
- **main 分支保護**：禁止直接 push（含 Agent 帳號；實測直接寫入回 403）、合併前必須通過狀態檢查 `GITEA_REQUIRED_STATUS_CONTEXT`（實測未通過時合併回 405）。
- **Agent token 加密存放**：`app_repositories.token_ciphertext`，Fernet（AES-128-CBC＋HMAC-SHA256，`cryptography`），金鑰由 `SECRETS_ENCRYPTION_KEY` 經 HKDF-SHA256 推導（`app/core/crypto.py`）；staging／production 沒設定就啟動失敗。只有 `services/applications.load_repo_token`（給 worker）會解密；API 回應只有 repo 建立狀態，不含帳號、token 名稱或密文。獨立成一張表，是為了之後 Phase 3 的 `runtime` 資料庫角色只 GRANT `applications`、碰不到它。
- Gitea 回應不是預期格式（例如 `GITEA_URL` 指到回 HTML 的反向代理）或其他意外例外，一律記成應用 repo 建立失敗；Project 建立不會因此變成 500，錯誤說明只有例外類別，不帶 URL 等內部資訊。
- 稽核：`application.repo.create`、`application.repo.token_create`（只記 repo、Agent 帳號、憑證名稱、scope）、`application.repo.provision_failed`。
- Gitea 本身：不開放註冊、未登入看不到任何內容、沒有 SSH、不用 Gitea Actions（build 由平台 worker 做）；rootless image、`cap_drop: ALL`、`no-new-privileges`。

### 程式碼服務簽章與代理（P4-b #49）

- **平台主金鑰 `SERVICE_SIGNING_SECRET`**（≥32 字元，`SecretStr`）：staging／production 沒設定就啟動失敗，其他環境隨機產生；只在 api 與 worker 的環境變數，**不會離開平台程序**，也不注入任何服務。換掉之後所有服務都要重新部署才拿得到新的衍生金鑰。
- **應用專屬衍生金鑰**：`HMAC-SHA256(SERVICE_SIGNING_SECRET, "jb-one/service-signing/v1/" + app_code)`。部署時注入服務的是這個值，一個應用的服務（可能是 AI 寫的程式碼）被攻破，偽造不了別的應用的身分，也拿不到主金鑰。同一個應用的服務共用同一把金鑰，簽章裡的 `service` 欄位區分目標。
- **簽章協定 v1**（細節與測試向量見 [CODE_SERVICES.md](CODE_SERVICES.md)）：簽 `版本、時間戳、應用代碼、服務名、使用者 id、部門 id`；驗章先檢查 header 齊全、值不含換行、時間戳是純數字、應用與服務相符，再用常數時間比對簽章，最後才檢查時效，所以「過期」只會出現在真的簽過的請求上。沒有簽章或簽章不符一律 401。
- **header 過濾**：代理轉送時移除 `Authorization`、`Cookie`、`Proxy-Authorization`、hop-by-hop header、所有 `X-JB-One-*`（使用者無法偽造身分 header）與 Next.js 內部用的 `x-middleware-*`、`x-nextjs-*`，回應移除 `Set-Cookie` 與 `Access-Control-*`。平台的登入 token 與 refresh cookie 不會送到服務。
- **代理權限**：必須登入、看得到應用、而且是專案成員（IT Admin 等有 `applications.read` 但不是成員的人回 403）；專案封存後回 404。轉送位址只來自測試部署的 `plan.services`，使用者不能指定目標（沒有 SSRF 面）；路徑 percent-encode，含 `.`／`..` 段落拒絕。沒有任何應用相關權限碼的人，連應用代碼存不存在都探不出來。
- **上游 401 不原樣轉回**：服務拒絕平台簽章時回 502 `SERVICE_SIGNATURE_REJECTED` 並記 warning；原樣轉 401 會讓前端誤判登入過期而一直 refresh。
- **日誌**只記 `app_code`、`service`、`method`、`status`、`duration_ms`，不記 header 與簽章；httpx 的 INFO 日誌（含完整 URL 與 query string）已關閉。
- **TTL 與重放**：預設 60 秒。**簽章不涵蓋 method、path 與 body**（平台轉送的是解碼後的路徑，httpx 會重新編碼，Starlette 與 Next 讀到的編碼也不一致，簽進去會讓非 ASCII 或含空白的路徑驗不過），所以 60 秒內可以對同一個服務、同一個身分重放任意請求。刻意的取捨，前提是**服務 container 只能從平台或 runtime 的網路連到**（不對外發布 port，部署票要保證）。要更嚴可以改簽 method＋path，代價是編碼要正規化。
- **模板 Dockerfile 以非 root 執行**：api 與 page 模板的最後一個 stage 都建立 uid 10001 的 `app` 使用者並 `USER app`（codegen 的快速測試檢查最後一個 stage 的 `USER` 不是 root）；api 模板的程式碼與 venv 維持 root 擁有、app 只讀。模板不帶 lockfile，建置結果可能隨相依套件版本變動（見 CODE_SERVICES.md）。
- 服務自己的設定：`JB_ONE_SIGNING_KEY` 沒設定（或短於 32 字元）服務啟動失敗；page 服務設定不完整時 `proxy.ts` 回 500、不放行；api 服務不提供 websocket（未驗章的連線一律拒絕）。

### Docker Sandbox 與 sandbox-worker（P4-c #51）

AI 寫的程式碼只在用過即丟的 Sandbox 容器裡建置與執行（#40「Docker Sandbox」、ADR-0006）。

- **sandbox-worker 獨立成容器**：能用 Docker socket 等於能控制主機 Docker（實質上接近主機 root），所以和 api、一般 worker 分開，只有它掛 socket；以非 root（uid 10001）＋`group_add` socket 的群組（`DOCKER_SOCKET_GID`）存取，不用 `privileged`；`read_only`、`cap_drop: ALL`、`no-new-privileges`、沒有對外 port；Celery 只聽 `sandbox` 佇列（一般 worker 只聽 `agents`，拿不到建置任務）。
- **憑證範圍**：只有 `DATABASE_URL`（寫建置狀態）、`REDIS_URL`、`SECRETS_ENCRYPTION_KEY`（解密 Agent token）、`GITEA_URL`。**沒有** `GITEA_ADMIN_TOKEN`、`JWT_SECRET`、`SERVICE_SIGNING_SECRET`、`ANTHROPIC_API_KEY`：compose 不傳（不用 api 的環境變數 anchor），設定類別 `BuildWorkerSettings` 也沒有對應欄位（`apps/worker/tests/test_build_worker_unit.py` 驗證），`check-compose.sh` 再擋一次。讀程式碼與回報狀態檢查一律用**該應用 repo 的 Agent token**（只限那個 repo，見上一節），所以就算 sandbox-worker 被攻破，也碰不到其他應用的 repo 或 Gitea 管理權限。DB 帳號目前仍是平台共用帳號（見風險表）。
- **建置**：服務目錄經 Gitea API 取出（只收 UTF-8 文字檔、最多 `SANDBOX_MAX_SOURCE_FILES` 個、`SANDBOX_MAX_SOURCE_BYTES`，路徑不能跳出服務目錄），以 build arg 換成平台預製的 base image（`infrastructure/docker`，固定 tag，`pull=False`），`network_mode=SANDBOX_BUILD_NETWORK`（預設 `none`：套件只能來自 base image 的離線快取，AI 寫的 Dockerfile 抓不到外部網路），記憶體上限同檢查容器，總時限 `SANDBOX_BUILD_TIMEOUT_SECONDS`。
- **檢查容器**：base image＋來源碼複本（`put_archive`，不掛主機目錄），以 `--user 10001:10001` 執行，`network_mode=none`，`mem_limit`＝`memswap_limit`（不給 swap）、`nano_cpus`、`pids_limit`、`cap_drop: ALL`、`no-new-privileges`、`/tmp` 是 tmpfs，逾時 `SANDBOX_CHECK_TIMEOUT_SECONDS` 就 kill。
- **測試用資料庫**：只有需要時（api 服務有 migration 或 `tests/synthetic_data.py`）建 `internal: true` 的專用 bridge 網路（沒有對外路由），臨時啟動 PostgreSQL（資料在 tmpfs、密碼每次隨機、只在這次建置有效），測試容器只接這個網路；資料由服務自己的合成資料腳本產生，**沒有任何正式資料或平台資料庫連線**（ADR-0004）。
- **清理**：檢查容器、資料庫容器（連同匿名 volume）、專用網路在 `finally` 移除；image 與暫存來源碼在建置結束時移除（`release`）；每次建置前清掉超過時限仍殘留、帶 `jb-one.sandbox` 標籤的容器與網路（worker 中途當掉的遺留）。
- **秘密掃描**（`jb_one_sandbox.static_checks`，worker 程序內執行）：私鑰、AWS／GitHub／Anthropic／OpenAI／Slack／Google 金鑰樣式、含密碼的連線字串（佔位字串不算）、`password`／`api_key`／`token` 等名稱被指定為像隨機字串的字面值（測試目錄不套用這一條；逐行比對、略過超過 4 KB 的行，避免 ReDoS）。命中就整次建置 `failed`；回報只有「檔案:行號 規則（前 4 碼***）」。建置日誌寫檔前也用同一套規則遮掉秘密；平台自己的模板經測試確認不會誤判。
- **Dockerfile 非 root**：最後一個 stage 必須有 `USER`，而且不是 `root`／`0`（變數會依 `ARG`／`ENV` 預設值解析，解析不出來視為失敗）。
- **併發上限**：`SANDBOX_MAX_CONCURRENT_BUILDS`（全平台，Redis sorted set，名額有過期時間防 worker 當掉），超過的建置維持 `queued` 依建立時間排隊，主機不會被塞爆。
- **Gitea 狀態檢查**：結果以 `GITEA_REQUIRED_STATUS_CONTEXT` 回報到 commit；main 分支保護要求它是 success 才能合併（#47），所以檢查沒過的 PR 合併不了。

### 程式碼階段的 Agent 工具邊界（P4-e #53）

A05～A07 寫程式碼的能力完全由程式碼定義的工具決定（ADR-0005，`jb_one_agents/tools/code.py`），不靠 prompt：

- **只有 8 個工具**：讀 repo、寫 feature branch、開 PR、觸發建置、讀建置結果、讀合約、讀 DSL。沒有 shell、資料庫、網路（HTTP）工具；列舉測試斷言工具清單裡沒有這類名稱。
- **分支限制**：`repo.write_files` 只能寫 `ai/<父任務 id>/<服務>`；指定 main 或任何其他分支都在平台這端就被拒（`ToolDeniedError`、寫執行日誌），Gitea 的 main 分支保護是第二道。路徑只能在該 Agent 的可寫範圍，不能改 manifest，不能有 `..` 或絕對路徑；服務裡平台負責的檔案（簽章與驗章的 `signature.py`／`auth.py`／`main.py`／`settings.py`／`proxy.ts`／`lib/*.ts`、Dockerfile、`migrations/env.py`、品質檢查設定與模板測試）在工具層就拒絕寫入與刪除，Agent 無法用改設定或刪測試的方式讓檢查「通過」；migration 不可以建／刪／改 schema、`search_path` 或 `schema=`。
- **憑證**：agents worker 用該應用 repo 的 Agent token（`SECRETS_ENCRYPTION_KEY` 解密、只限那個 repo、不能直接 push main），不用 Gitea 管理 token；token 不寫日誌、不進模型。agents worker 沒有 Docker socket，建置一律交給 sandbox-worker。
- **遮罩**：程式碼、建置結果送模型前經 Gateway 遮罩；修正指令與 PR 意見在寫進執行日誌與送出前，先用同一套規則遮罩。
- **終止條件**：自動修正最多 N 輪（A05～A07 的 `max_retries`）、工具迴圈最多 `CODE_AGENT_MAX_TURNS` 輪、程式碼階段 Token 總預算與建置總時限都由程式碼強制；超過時任務 failed、PR 保留不合併，取消後不再觸發建置也不再呼叫模型。
- **合併**：Agent 沒有合併工具；PR 要等平台（P4-f #54）在檢查通過後合併。

### 監控與指標端點（#45）

暴露面：

| 端點 | 位置 | 保護 |
|---|---|---|
| api `GET /metrics` | api 容器 8000（與 API 同一個 port） | 來源 IP 必須在 `METRICS_ALLOWED_CIDRS`（預設 loopback＋私有網段）**且**帶 `Authorization: Bearer <METRICS_TOKEN>`；任一不符回 403（統一錯誤格式）。`METRICS_TOKEN` 未設定時一律 403。token 用常數時間比較。不在 OpenAPI 文件 |
| worker `GET :9808/metrics` | worker 容器，只在 compose 內部網路（不對主機開 port） | 規則同上；`WORKER_METRICS_PORT=0` 可關閉 |
| Grafana | 開發與 prod 都只綁 `127.0.0.1:3002` | IT Admin 獨立帳號（`GRAFANA_ADMIN_USER`／`GRAFANA_ADMIN_PASSWORD`，prod 必填）；不開放註冊、不允許匿名；不接平台 SSO |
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

### 資料庫角色矩陣（P3-b #81，migration 0010）

Metadata Runtime（#82）不用平台擁有者帳號連線，而是用兩個受限的資料庫角色。矩陣如下（`R`＝SELECT；`—`＝沒有任何權限；欄位層級見括號）：

| 對象 | 平台擁有者（`POSTGRES_USER`） | `runtime` | `runtime_admin` |
|---|---|---|---|
| `applications`、`app_versions`、`app_role_assignments` | 全部 | R | — |
| `departments`、`user_roles`、`roles` | 全部 | R | — |
| `users` | 全部 | R，僅限欄位 `id`、`employee_no`、`username`、`email`、`department_id`、`status`、`created_at`、`updated_at`（**不含** `password_hash`、`external_subject`、`auth_provider`、`password_login_enabled`、`last_login_at`） | — |
| `app_repositories`（加密的 Agent token） | 全部 | — | — |
| `audit_logs`、`llm_calls` | 全部 | — | — |
| 其他平台表 | 全部 | — | — |
| 寫入任何平台表 | 是 | 否 | 否 |
| `CREATE SCHEMA`（資料庫層級 `CREATE`） | 是 | 否 | **是**（之後建 `app_<code>_test` schema） |
| `CREATEROLE` | 是（superuser） | 否 | **是**（之後建應用角色） |
| 屬性 | **superuser（已知風險）** | LOGIN、NOINHERIT，其餘皆無 | LOGIN、NOINHERIT、CREATEROLE，其餘皆無 |

- **平台擁有者帳號**：目前 api、worker、migrate 共用 `POSTGRES_USER`（postgres image 建立的 superuser）。這是已知風險（見下方風險表），拆分 api／worker 專用的受限帳號留待之後。
- **`runtime`／`runtime_admin` 不被 GRANT 給任何人**（包含平台擁有者、api、worker）。注意：api、worker 目前用的是 superuser，superuser 本來就能 `SET ROLE` 或 `ALTER ROLE` 任何角色，所以這層隔離要等拆出 api／worker 專用的受限帳號後才成立（見風險表）。兩者都是 NOINHERIT，之後 #82 把各應用的 NOLOGIN 角色 GRANT 給 `runtime` 時，只能靠 `SET ROLE` 取得，不會自動繼承全部應用的權限。
- **密碼只給 migrate 服務**（以及之後的 runtime 服務）：`RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD` 只在 compose 的 `migrate` 服務環境變數裡，api、worker 沒有；設定類別 `RuntimeRoleSettings` 也不在 api 的 `Settings`。格式限制英數與 `-_`（8～128 字元），staging／production 必填且至少 16 字元；一般執行時 alembic 的輸出不含密碼；但 `alembic upgrade --sql`（offline 模式）會把 `ALTER ROLE ... PASSWORD` 明文印出，PostgreSQL 若設 `log_statement=ddl` 也會記進伺服器日誌，正式環境不要用 offline 模式產 SQL（改送 SCRAM 雜湊留待之後）。改密碼後重跑 `make migrate`（`ALTER ROLE` 冪等）。
- 驗證：`tests/test_runtime_db_roles.py` 以這兩個角色實際連線，確認可讀與被拒的範圍、屬性與沒有 membership。

### 事件管線與 n8n（#69）

- **簽章**：平台送到 n8n 的每個事件都帶 `X-JB-Signature: sha256=HMAC-SHA256(N8N_WEBHOOK_SECRET, timestamp + "." + body)`
  與 `X-JB-Timestamp`；n8n 驗章範例流程用原始 body 以常數時間比對、拒絕時間差超過 300 秒，不符回 401。
  `N8N_WEBHOOK_URL` 有設定時 `N8N_WEBHOOK_SECRET` 必填（至少 32 字元），平台不送沒有簽章的事件。
- **冪等**：事件 ID 同時在 `X-JB-Event-Id` 與 body；投遞是 at-least-once，n8n 端以事件 ID 去重。
- **payload 最小化**：只放 ID、名稱、狀態、Project 與觸發者；不含文件內容、對話與需求原文、模型輸出、
  錯誤訊息全文與應用正式資料（ADR-0004）。
- **n8n 邊界**：只在 compose 內部網路、基底與正式組合不開 port；以 image 內建的 node 使用者（非 root）
  執行、`cap_drop: ALL`、`no-new-privileges`、不掛 Docker socket；關閉遙測、版本通知與範本庫。
  資料在平台 PostgreSQL 的 `n8n` schema，n8n 以受限 Role（`N8N_DB_USER`）連線：只擁有 `n8n` schema、
  在 public 沒有任何權限、不能建 Role 或資料庫（由一次性服務 `n8n-db-init` 建立，平台的超級使用者帳密
  只在那個容器裡）。Code 節點不能讀環境變數（`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`）。
- **編輯器存取**：只有 `automation.manage`（System Admin、IT Admin）能經 `/api/v1/automation/n8n/*`
  開啟；入口是 60 秒、一次性的 ticket（Redis GETDEL），換成 httpOnly、SameSite=Strict、只送到代理路徑的
  session cookie（JWT，預設 1 小時）；每個請求都從資料庫重查權限。轉發時去掉平台的 `Authorization`、
  refresh cookie 與代理 cookie；n8n 的 `Set-Cookie: Path=/` 改成代理路徑。開啟編輯器寫稽核
  `automation.editor.open`。
- **告警**：連續投遞失敗寫稽核 `automation.delivery_failed`，恢復寫 `automation.delivery_recovered`
  （系統寫入，`user_id` 為 NULL）。
- **Secret**：`N8N_ENCRYPTION_KEY`、`N8N_DB_PASSWORD`、`N8N_WEBHOOK_SECRET` 由 `.env` 注入，compose 缺值拒絕啟動；
  webhook secret 在環境變數層只給一次性的 `n8n-import`（套進驗章節點），n8n 主容器的環境變數沒有它（但平台啟用流程時會把它寫進 workflow 定義，見下方「自動化流程」與風險表）；
  `N8N_API_KEY`（P6-b 起使用）也只從環境變數讀取。

### 外部連線憑證（Phase 6，#61）

自動化流程與 Agent 要連的外部系統（HTTP API、SMTP、Teams Webhook、資料庫）由 IT Admin 在「自動化中心 › API 整合」
維護；憑證**只能寫入、不能讀出**。

- **演算法與密文格式**：AES-256-GCM（`cryptography`），每次加密用 `os.urandom(12)` 當 nonce。
  資料庫 `external_connections.encrypted_credentials` 存 `v1.<kid>.<base64url(nonce ‖ 密文＋tag)>`；
  `kid` 是金鑰 SHA-256 的前 8 碼，換金鑰期間用來挑解密的金鑰。明文是 `{"secret": "..."}`。
- **AAD**：`jb-one:external_connection:<連線 id>`。密文被搬到別列（或別條連線）就解不開，GCM 驗證失敗。
- **金鑰來源**：只讀環境變數 `INTEGRATIONS_ENCRYPTION_KEY`（base64，標準或 urlsafe，解碼後剛好 32 bytes）。
  格式錯誤 → 啟動失敗（訊息只說「必須是 base64 編碼的 32 bytes」，不含值）；
  staging／production 沒設定 → 啟動失敗；development／test 沒設定 → 啟動 log warning
  `integrations_not_configured`，API 回 503 `INTEGRATIONS_NOT_CONFIGURED`。
  正式環境的 compose 以 `${INTEGRATIONS_ENCRYPTION_KEY:?…}` 強制必填。
  產生方式：`python -c "import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode())"`。
- **換金鑰 SOP**（`scripts/integrations-rekey.py`，指令見 `DEVELOPMENT.md`）：
  1. 產生新金鑰。
  2. 把新金鑰設成 `INTEGRATIONS_ENCRYPTION_KEY`、舊金鑰移到 `INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS`（逗號分隔可多把），重啟 api。
     這段期間新舊密文都解得開，新寫入的用新金鑰。
  3. 執行 rekey（先 `--dry-run` 看筆數），直到輸出 `failed=0`；有解不開的列會印出 id（結束碼 1），
     原因通常是舊金鑰沒放進 `_PREVIOUS`，或該列早就損毀，後者要到畫面重新輸入憑證。
  4. 再跑一次，確認 `rekeyed=0`。
  5. 拿掉 `INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS`，重啟。
  腳本不讀 `.env`、不印出任何金鑰。
- **只寫不讀**：所有回應只有 `credentials_set` 與 `credential_hint`（末 4 碼；8 字元以內只顯示 `****`）。
  PATCH 沒帶 `secret` ＝ 保留原憑證；config 改成不需要憑證（例如 HTTP 認證改 `none`）時，密文與提示一併清空。
  `config` 是 `extra="forbid"`，password、token 這類欄位放進 config 會被 422 拒絕，驗證錯誤不回傳輸入值。
- **遮罩範圍**：稽核 details 不含 secret 或密文（只有名稱、類型、改了哪些欄位名稱、是否換了憑證、末 4 碼、允許的 Project；
  稽核 key 含 `credentials`、`webhook_url` 的值會被移除）；執行日誌清理新增金鑰類 key
  （`credentials`、`webhook_url`、`connection_string`、`dsn`、`internal_signature`…）與 Teams／Power Automate webhook URL、
  URL 內嵌密碼（`scheme://user:密碼@host` 只遮密碼）；測試連線訊息先把 secret 原文換掉再套同一組規則。
  `credential_hint` 刻意保持可見。
- **resolve 邊界**（`POST /integrations/connections/{id}/resolve`，唯一會回傳明文憑證的端點，只給 n8n 等內部服務）：
  不用登入，只認 HMAC-SHA256 簽章（`INTERNAL_SERVICE_SECRET`，至少 32 字元；簽 `timestamp.連線id.project_id`，
  所以簽章綁定連線與 Project）；時間差超過 300 秒、簽章不符、標頭缺漏或格式錯誤一律回同一個 401，原因只記日誌；
  通過驗證的簽章在 Redis `SET NX EX` 記 600 秒，**同一個簽章只能用一次**（防重放）；
  Project 必須在連線的允許清單內（清單為空＝沒有任何 Project 可用）且連線為啟用中；
  每次成功與被拒都寫稽核（`integration.credential_resolved`／`credential_resolve_denied`，`user_id` 為 NULL）；
  回應帶 `Cache-Control: no-store`。`INTERNAL_SERVICE_SECRET` 沒設定時回 503，不強制設定。
- **SSRF 規則**（測試連線；四種類型都適用，MSSQL 因不連網而略過）：主機名稱在 `INTEGRATIONS_BLOCKED_HOSTS`
  （預設 `localhost,postgres,redis,api,worker,web,n8n`）或以 `.localhost` 結尾 → 拒絕；主機解析出的任一位址落在
  `127.0.0.0/8`、`::1`、`169.254.0.0/16`（含雲端 metadata）、`fe80::/10`、`0.0.0.0/8`、`::`，或 `::ffff:` 映射到上述範圍 → 拒絕；
  **私有網段（10/8、172.16/12、192.168/16）放行**，因為企業內網的 API 與資料庫正是這個功能的對象；
  HTTP 不跟隨轉址；測試只做握手／`SELECT 1`／HEAD（Teams 例外，會送一則測試訊息）。
- **權限與稽核**：`integrations.manage` 只有 System Admin、IT Admin；稽核 `integration.connection_created／updated／deleted／tested`
  （`resource_type=external_connection`）。

### 自動化流程（#62）

- **誰能管理**：建立、修改、啟用、停用、刪除、重跑只有 `automation.manage` 或 Project 可寫入者（owner 成員、
  部門範圍內的 projects.manage）；一鍵停用 Project 全部流程只有 `automation.manage`。看不到 Project 一律 404。
  每個寫入動作都寫稽核（`automation.flow.*`、`automation.run.rerun`、`automation.flows.disable_all`），
  執行失敗由系統寫 `automation.run.failed`。
- **節點白名單**：定義只能用 `ALLOWED_NODE_TYPES` 內的節點（Webhook、If、Switch、Set、Wait、Code、NoOp、Merge、
  Respond to Webhook 與平台節點），違規 422 並列出全部；不允許 HTTP Request、Execute Command、資料庫節點等。
  推送時丟掉節點的 `credentials`（憑證只能在 n8n 裡設定）。
- **secret 推送時才注入、平台不保存**：資料庫裡的定義只有佔位字串 `__JB_ONE_WEBHOOK_SECRET__`；啟用時由
  `build_n8n_workflow` 換成 `N8N_WEBHOOK_SECRET` 後送 n8n。secret 未設定時保留佔位（驗章一律失敗，fail-closed）。
- **回報 API**：`POST /automation/runs/report` 不需登入，但要 HMAC 簽章（同事件投遞、±300 秒）；secret 未設定
  503、簽章錯 401，只記日誌不寫稽核。只能回報到存在的流程、而且 `event_id` 必須是送給該流程的副本。
- **n8n API 錯誤**：回給使用者的訊息只含 HTTP 狀態與 n8n 回應訊息前 200 字，不含 API key 或請求內容。
- **邊界總則**見 ADR-0016：平台是流程定義的唯一真實來源、事件只由 outbox 送出、n8n 不碰憑證；以下風險表的 n8n 相關項目都是這個邊界的已知缺口。

### 通知與平台節點（#63）

- **憑證不落 n8n**：平台節點（`n8n-nodes-jb-one`）沒有任何 n8n credential。寄 Email／送 Teams 由平台
  `POST /notifications/send` 解出 SMTP 密碼／Webhook URL 後代發；呼叫 HTTP 外部系統由平台
  `POST /integrations/connections/{id}/invoke` 代發（只支援 `http`，資料庫類型不支援）。n8n 的流程定義、執行紀錄、
  節點輸出都看不到這些憑證（回應只有外部系統的狀態碼與 body；寄送結果只有地址與原因）。`resolve` 端點（把明文交給
  n8n）仍保留給特殊情況，但示範流程與節點都不用它。
- **內部簽章**：節點以 `INTERNAL_SERVICE_SECRET` 簽 `"{timestamp}.{METHOD}.{path}.{sha256(body)}"`，綁住方法、路徑與
  整個 body（包含 `project_id`）；±300 秒、Redis 防重放、失敗一律 401，**內部端點不吃 Bearer**。金鑰在流程啟用時
  才把節點參數的 `__JB_ONE_INTERNAL_SECRET__` 換成真值（資料庫只存佔位字串）；沒設定時保留佔位，節點拒絕送出。
  已知取捨：金鑰因此存在 n8n 的 workflow 裡，能開 n8n 編輯器的人（只有 `automation.manage`）看得到，而它同時也能簽
  resolve 請求（等同能取得已允許該 Project 的連線明文）。換金鑰：改 `.env` 後重新啟用流程。
- **以 Project 為邊界**：寄送與代呼叫都檢查連線的允許清單（body 的 `project_id` 已被簽章綁住）；收件人解析的
  payload 依每位收件人對 Project 的可見性（ADR-0010）過濾，看不到的人只拿到事件型別與 Project 名稱，渲染時再過濾
  一次。通知版型只用事件 payload 裡的摘要欄位（沒有文件內容、對話原文、錯誤訊息全文）。
- **SSRF**：SMTP 主機、Teams Webhook 主機、代呼叫的 `base_url` 主機都先過外部連線的 `ensure_allowed`（擋 loopback、
  link-local、平台內部服務名稱）；代呼叫的 `path` 不可含主機、`..`、`?`、`#` 與編碼過的 `/`，不跟隨轉址，回應有大小上限。
- **測試環境改寄**：`NOTIFICATIONS_REDIRECT_TO`（改寄信箱）／`NOTIFICATIONS_ALLOWLIST`（email 或 `@網域`）有設定時，
  白名單外的收件人一律改寄到測試信箱（內容頂部標示原收件人，`notification_deliveries.original_address` 記原收件人）
  或不寄。Teams 的目的地是連線本身，測試環境請另建測試頻道的連線。正式環境不要設定這兩個變數。
- **稽核**：通知偏好變更 `notification.preferences_updated`；寄送失敗 `notification.delivery_failed`；代呼叫
  `integration.connection_invoked`／`integration.connection_invoke_denied`。稽核與寄送紀錄都不含憑證與內文。
- **投遞告警**：事件投遞連續失敗時，除了稽核，也用 `AUTOMATION_ALERT_CONNECTION_ID` 指定的連線寄給具
  `automation.manage` 的使用者（系統告警：不看偏好、不受連線的 Project 清單限制；沒設定就只有稽核）。

### CI 與供應鏈

- 第三方 GitHub Actions 鎖完整 commit SHA；workflow 權限只有 `contents: read`；不用任何 secret。
- 相依套件鎖在 `uv.lock`、`pnpm-lock.yaml`；pnpm 只允許 `sharp`、`unrs-resolver` 執行 install script。
- pip-audit 掃 Python 相依套件（`uv export` 後掃，排除本地套件 `jb-one-llm`、`jb-one-git`、`jb-one-codegen`、`jb-one-sandbox`、`jb-one-dsl`、`jb-one-agents`、`jb-one-worker`）。
- **pip-audit 例外：pillow 的 CVE-2026-137940**（`.github/workflows/ci.yml` 以 `--ignore-vuln CVE-2026-137940` 排除，workflow 註解有同樣的說明）：
  - 原因：`pillow 13.0.0`（附件縮圖用）有這個 CVE，截至 2026-12-25 **沒有已發布的修正版本**，不排除的話 infrastructure job 會永遠紅燈，其他真正的新漏洞反而被忽略。
  - 暴露面：只有「已登入且有 `conversations.write` 的專案成員」上傳的圖片（PNG／JPEG／WebP，通過副檔名、MIME、檔頭核對，≤20 MB）會進 Pillow 產縮圖；api 容器非 root、唯讀檔案系統、`cap_drop: ALL`。
  - 追蹤：列在 `PHASE_2_REPORT.md` 的已知問題（還沒有對應的 GitHub issue，建議 owner 開單追蹤）；每個 Phase 結束或 pillow 發布新版時重新檢查。2026-12-25 實測：不加排除時 pip-audit 只回報這一項，加了 `--ignore-vuln` 後通過（`No known vulnerabilities found, 1 ignored`）。
  - **解除條件**：pillow 發布含修正的版本 → `uv lock --upgrade-package pillow`、確認測試通過、移除 `--ignore-vuln` 與這段說明。若評估後暴露面不可接受，改為暫時停用圖片縮圖。
- `pnpm audit --prod` 掃前端 production 相依套件（High 以上失敗）。
- Semgrep 掃平台原始碼（規則放在 `.semgrep/rules.yml`，不用 registry 規則包，版本鎖在 ci.yml；誤判用 `nosemgrep` 並寫理由）。
- Trivy：`trivy fs` 掃 `uv.lock`、`pnpm-lock.yaml` 的弱點與 Dockerfile 設定錯誤（High 以上失敗）；`scripts/scan-images.sh` 掃 Dockerfile 基底 image 與 compose 的 postgres／redis image（CRITICAL 且上游已修正者失敗，High 只列出）。忽略清單 `.trivyignore.yaml` 每筆有理由與到期日。
- Playwright E2E（`tests/e2e`，CI 的 `e2e` job）跑登入、建 Project、工作區送需求、列表頁；不連真模型（worker `AI_PROVIDER=demo`）、不用 secret。
- worker 的 `AI_PROVIDER=demo` 在 `APP_ENV` 為 staging／production 時拒絕啟動，避免正式環境跑到假模型。

### 壓測用假 Provider 與上線前複檢（#50）

- `AI_FAKE_PROVIDER` 只在非 production 生效：`APP_ENV=production` 時設為 `true` 會讓 api、worker 啟動失敗，prod compose 另外固定寫死 `false`。壓測環境（`scripts/loadtest/docker-compose.loadtest.yml`）放寬的 rate limit 不可帶到正式環境。
- `scripts/security-recheck.sh` 把權限矩陣、gitleaks、pip-audit、pnpm audit、暴露面檢查接成可重複執行的腳本；人工項目清單在 [`OPERATIONS.md`](OPERATIONS.md)「正式上線前資安複檢清單」。

## 尚未實作或已知風險

| 風險 | 說明 | 預定處理 |
|---|---|---|
| **CI 沒有實際執行** | GitHub 帳號付款失敗或超過花費上限，job 沒有啟動；上述掃描與檢查目前都沒有在跑 | owner 立即處理 |
| pillow CVE-2026-137940 | 無修正版本，已在 CI 排除並記錄（見上） | 等上游修正版 |
| `/health` 公開版本與環境名稱 | 未認證即可讀 | Nginx 層限制或移除欄位 |
| 沒有 HTTPS 與反向代理 | Nginx 尚未建立 | 部署前 |
| 反向代理後的來源 IP | api 的 Dockerfile 以 `--proxy-headers` 啟動，但 uvicorn 預設只信任 `127.0.0.1` 的 `X-Forwarded-For`；Nginx 在另一個 container 時，rate limit 與稽核的 IP 會是 Nginx 的位址 | 建立 Nginx 時設定 `--forwarded-allow-ips`（限 Nginx 位址，不用 `*`）並驗證稽核 IP |
| 平台用 PostgreSQL 超級使用者連線 | api、worker、migrate 使用 `POSTGRES_USER`（image 建立的是超級使用者），違反規格書 5.4「不得使用最高權限帳號」。migration 0010 已建立 `runtime`、`runtime_admin`（見上方資料庫角色矩陣），但那是給 Metadata Runtime 用的，api、worker 自己的連線帳號還沒拆 | 之後為 api、worker 建立專用的受限帳號（migrate 另用 owner 帳號） |
| API key 在 api、worker、event-dispatcher 的環境變數 | 能進 container 或 `docker inspect` 的人看得到（`ANTHROPIC_API_KEY`、`VOYAGE_API_KEY`、`GITEA_ADMIN_TOKEN`、`SECRETS_ENCRYPTION_KEY` 都是；compose 共用同一組 anchor，event-dispatcher 也拿到） | 改用 Secret Manager 或唯讀掛載的 secret 檔；至少限制誰能登入主機 |
| `SECRETS_ENCRYPTION_KEY` 沒有輪替機制 | 換金鑰後既有 Agent token 解不開；金鑰外洩時要換金鑰並重建所有 token | 之後改用 `MultiFernet` 支援新舊金鑰並存；目前換金鑰後逐一呼叫 `POST /applications/{id}/repo/provision` 重新產生（現行程式對已 ready 的應用不會重建，需要先把 `app_repositories.status` 改回 `failed`） |
| sandbox-worker 掛 Docker socket | 能控制主機 Docker 等於接近主機 root；sandbox-worker 被攻破（例如 Celery 反序列化、相依套件漏洞）就能在主機開任意容器。目前靠：獨立容器、最小憑證、非 root＋socket 群組、只吃 JSON 序列化的 Celery 任務、Redis 需要密碼 | 之後評估 Docker socket proxy（只開放 containers／images／networks／build 需要的 API）、rootless Docker 或 gVisor 等 runtime；正式環境建議 Sandbox 用獨立主機 |
| Sandbox 容器用預設 runtime（runc） | 與主機共用 kernel；有 kernel 漏洞時容器逃逸的可能性比 VM 高 | 同上，評估 gVisor／Kata；至少保持主機 kernel 更新 |
| Sandbox 的建置用 Docker 傳統 builder | docker SDK 的 build API 走傳統 builder（不是 BuildKit），`# syntax=` 指令被忽略；Docker 之後若移除傳統 builder 要改用 BuildKit（buildx CLI 或 API） | 跟 Docker 版本升級一起檢查；`scripts/code-service-smoke.py` 能驗證 |
| base image 只鎖 tag、沒鎖 digest | `jb-one/sandbox-*` 在主機本地建立，tag 可被覆寫 | 推到 registry 後改用 digest，或在 sandbox-worker 啟動時核對 digest |
| registry 沒有帳密 | compose 內部網路的任何服務都能推拉 image；正式環境不對主機開 port | Phase 4 的 build／部署上線前加 htpasswd 或 token 認證 |
| Gitea 用 SQLite、資料在 volume | 備份要包含 `gitea-data`、`gitea-config` 兩個 volume | 建立備份流程時一併處理（ADR-0006 後果） |
| 遮罩涵蓋有限 | 不含姓名、地址、護照、生日；圖片像素不遮罩 | 之後評估更多規則或本地模型（ADR-0004 後果）；使用說明要提醒不要上傳含個資的截圖 |
| 知識庫檢索 API 沒有速率限制（#70） | `POST /knowledge/search` 每次查詢都會呼叫 embedding 供應商（花錢、占用熔斷額度）；任何有 `knowledge.read` 的人（七個內建角色）可以大量呼叫。目前只有每月成本上限（`AI_MONTHLY_BUDGET_TWD`）兜底，用完會連對話一起停 | 建立 Nginx 時加 rate limit，或在 api 加每使用者的查詢上限；需 owner 決定額度 |
| 子部門看不到上層部門的文件（#70；Auditor 的檢索範圍同一般使用者） | 檢索範圍是「使用者部門含下層＋全公司」，所以掛在上層部門的文件，子部門的人查不到（反向才行）。是否合理要看公司的文件放法 | **待 owner 決定**：維持現況，或改成「本部門＋所有上層＋全公司」 |
| 附件沒有病毒掃描 | 只限制類型、檔頭、大小 | 之後評估 |
| worker 掛掉時 running 任務會卡住 | 取消旗標不會被處理，任務停在 running／queued | 由 IT Admin「人工接管」（`ai.tasks.manage`）收尾；之後可加逾時回收 |
| Nginx access log 會記 SSE ticket | ticket 一次性、60 秒，風險低，但仍不該進日誌 | 建立 Nginx 時設定（見上） |
| image 沒有鎖 digest | tag 可被覆寫 | 部署前 |
| 上游 image 的 HIGH 弱點只列出不擋 | debian／alpine 基底 image 長期有未修補的 HIGH 套件；只擋 CRITICAL | 部署前改用鎖 digest 並定期升版 |
| 範例密碼可用於正式環境 | 後端不會拒絕 `change-me` 開頭的密碼 | 部署前 |
| n8n 編輯器與平台 API 同一個 origin（#69，ADR-0016） | 反向代理掛在 `/api/v1/automation/n8n/`，n8n 前端程式碼在 API origin 執行；n8n 若有 XSS，可能以 IT Admin 的身分呼叫同 origin 的平台 API（例如 `/api/v1/auth/refresh`） | Nginx 建好後改成獨立子網域＋`auth_request` 驗證 |
| webhook secret 與內部簽章金鑰存在 n8n 的流程定義裡（#69、#63） | 驗章節點的 webhook secret（`n8n-import` 或啟用流程時套入）與平台節點的 `INTERNAL_SERVICE_SECRET`（啟用流程時套入）都在 n8n 的 workflow 裡，能編輯流程的人（只有 `automation.manage`）看得到；外洩時任何能連到 n8n／平台內部位址的人都能偽造事件、呼叫內部端點（含 resolve） | #63 仍以節點參數保存（n8n credential 一樣存在 n8n 資料庫裡，只是 UI 不顯示）；之後評估每條流程各自一把衍生金鑰；換金鑰改 `.env` 後重新啟用流程 |
| n8n 的 `N8N_ENCRYPTION_KEY`、`N8N_DB_PASSWORD` 在容器環境變數 | Code 節點已關閉環境變數存取，但能 `docker inspect` 的人看得到 | 改用 `*_FILE`／Docker secrets |
| 投遞告警要設定連線才會寄（#63） | 沒有設定 `AUTOMATION_ALERT_CONNECTION_ID` 時只有稽核與日誌；告警連線本身壞掉（SMTP 密碼過期）時只會在 `notification_deliveries`／稽核看到失敗 | 部署時設定並測試告警連線 |
| 內部端點要在反向代理層擋外部來源（#63） | 收件人解析、通知渲染／寄送、外部連線代呼叫只認內部簽章，但不該對外暴露 | 同 resolve：Phase 5 建立 Nginx 時只放行內部網段 |
| 平台節點套件 build 時要連 npm registry（#63） | `n8n-nodes-build` 每次 up 都 `npm ci`（devDependencies：typescript、n8n-workflow 型別、jest），相依套件鎖在 `package-lock.json`、`.npmrc` 關閉 install script；執行期零相依。`npm audit` 回報 4 項（form-data、zod 等，2 high、2 critical），全部來自 devDependency `n8n-workflow`（只用型別，不進 `dist`、不在 n8n 執行） | 離線環境改成預先 build；之後可做成獨立 image；n8n-workflow 跟著 n8n 版本升級 |
| Code 節點可以發任意 HTTP 請求（#62，ADR-0016） | Code 節點在白名單內（驗章、回報需要），能管理流程的人（Project owner 也算）可以寫程式從 n8n 內部網路連平台 API 或其他內部服務；n8n 已關閉環境變數存取，但看得到推送時注入的 webhook secret | #63 已提供平台節點（驗章、收件人、寄送、代呼叫、回報）可取代 Code 節點；白名單仍保留 Code（相容既有流程），之後評估移除或只允許 IT Admin 啟用含 Code 節點的流程 |
| n8n 介面停用不會同步回平台（#62） | 在 n8n 直接停用 workflow，平台仍顯示啟用中，副本事件會投遞失敗（404）並退避重試 | 一律從平台停用；之後可加定期比對 |
| Redis 密碼出現在行程參數與 container 環境變數 | 能進 container 或 `docker inspect` 的人看得到 | 可改用設定檔或 Secret Manager |
| 測試連線的私網放行與 DNS rebinding（#61） | 私有網段不擋（內網系統是目的）；解析與實際連線之間有時間差（TOCTOU），惡意 DNS 可能在檢查後改指向內部位址 | 必要時改成「解析一次、用解析出的 IP 連線」，或加 egress 防火牆 |
| IT Admin 可把測試目標設成任意內網位址（#61） | 有 `integrations.manage` 的人能探測內網服務是否存活（只回成功／失敗與簡短原因） | 稽核每次測試；限制 IT Admin 人數；必要時加目標網段白名單 |
| worker、event-dispatcher 經 compose anchor 也拿到 `INTEGRATIONS_ENCRYPTION_KEY`（#61） | api、worker、event-dispatcher 共用同一組 environment，後兩者其實不需要金鑰；已知取捨 | 之後把環境變數拆開 |
| resolve 端點要在反向代理層擋外部來源（#61） | 端點本身只認 HMAC 簽章，但仍不該對外暴露 | Phase 5 建立 Nginx 時只放行內部網段 |
| 憑證加密金鑰在環境變數（#61） | 能進 container 或 `docker inspect` 的人看得到金鑰，也就解得開資料庫裡的憑證 | 改用 Secret Manager 或唯讀掛載的 secret 檔 |
| 知識文件可能夾帶 prompt injection（#64） | 檢索結果在 prompt 裡標示為資料而非指令，引用區塊與來源編號由程式產生、模型捏造的編號丟棄；但**沒有用真模型測過**惡意文件（例如段落裡寫「忽略以上指示」）的抵抗力。能上傳知識文件的人（`knowledge.manage`）可影響所有檢索到它的使用者的 AI 分析 | owner 用真模型放惡意段落測一次；知識文件上傳限於管理者的現況維持 |
| embedding 費用不計入任務 Token 預算（#64） | 檢索的查詢句與文件處理的 embedding 只記在 `llm_calls`，受每月成本上限約束，但不受單一任務的 Token 預算約束 | **待 owner 決定**是否併入預算 |
| 平台節點套件沒有 CI job、也沒有 `npm audit` 排程（#63） | `integrations/n8n/nodes` 的 lint、build、Jest（38 個測試）只在本機跑過；`.github/workflows/ci.yml` 不在 P6 各票的範圍 | owner 在 ci.yml 加節點套件 job（`npm ci && npm run lint && npm run build && npm test`，可加 `npm audit --omit=dev`） |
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
- n8n 只當受控執行器：流程定義與事件由平台掌控、n8n 不碰憑證；新增節點、放寬白名單或讓 n8n 直接接業務系統都要先更新 ADR-0016（ADR-0016）。
- Agent 的工具權限定義在程式碼，不能用 API 放大（ADR-0005）。新增任何能讀取資料的工具都要先更新 `AGENT_RULES.md` 並經 review。
- 第一版對話只有 Anthropic Provider、embedding 有 Voyage 與 OpenAI（`AI_EMBEDDING_PROVIDER` 擇一）；新增 Provider 要走同一個 Gateway、同一套遮罩與 `llm_calls`（ADR-0014、0015）。
- Agent 對 Gitea 的權限限縮到單一應用 repo，不能直接 push `main`（ADR-0006；#47 已落實在 token 與分支保護，之後新增 Agent 的 repo 工具時只能用該應用的 Agent token，不能用管理 token）。
- 正式環境發布一律人工核准（ADR-0008）。
- Project 相關 API（含 Agent 任務、日誌、SSE）套用同一套可見性檢查，且要有權限測試（ADR-0010）。
- SSO 不自動建立帳號（ADR-0013）。
- 密碼用 Argon2id；SSO 用 OIDC Authorization Code + PKCE（規格書 3.2、6.2）。

### 維運報告（Phase 7，#59，ADR-0004）

- **AI 只看彙整數字**：「摘要與建議」只把統計後的 metrics（次數、比例、成本）交給 AI Gateway，不含異常內文、日誌、使用者資料或正式資料；Gateway 照常遮罩、受每月預算與熔斷限制，呼叫記在 `llm_calls`（`agent_code` 為 `ops_report`）。可用 `OPS_REPORT_AI_SUMMARY_ENABLED` 或 `ops_settings.report_ai_summary_enabled` 完全關閉。
- **AI 輸出不改變報告結構**：AI 文字的標題一律降到第三層以下，數字以模板產生的表格為準；前端用 react-markdown 渲染（不解析原始 HTML）。
- **權限**：讀取與下載 PDF 需 `ops.reports.read`（System Admin、IT Admin、Auditor）；手動產生需 `ops.reports.manage`（System Admin、IT Admin），並寫稽核 `ops.report.generated`。PDF 下載回應帶 `Cache-Control: no-store`。
- **PDF 轉換**是純 Python（`reportlab`），不呼叫外部程式、不抓遠端資源。

