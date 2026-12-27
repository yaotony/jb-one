# 資安

分成「已經做到的」和「還沒做到的」。不要把後者當成已有保護。

## 已實作

### Secret

- 密碼與連線字串一律由環境變數注入；`.env` 在 `.gitignore` 與 `.dockerignore`，只提交假值的 `.env.example`。
- compose 檔沒有預設密碼，缺值就拒絕啟動。
- 設定錯誤訊息只列變數名稱，不含變數值。
- CI 有 gitleaks 掃完整 git 歷史（截至 2026-12-26 CI 已在 GitHub 上實際執行，main 最近一次 push 的六個 job 全數通過；之前因帳單問題沒有啟動的歷史見 `PHASE_2_REPORT.md`）。

### Container 與網路

- api、worker、sandbox-worker、event-dispatcher、web 以非 root（uid 10001）執行，`cap_drop: ALL`；api、worker、sandbox-worker、event-dispatcher 另外是唯讀檔案系統（附件寫在 volume `attachments`、知識文件寫在 volume `knowledge`，worker 都以唯讀掛載；建置日誌寫在 volume `build-logs`，api 以唯讀掛載）。
- 所有服務 `no-new-privileges`；沒有 `privileged`。**只有 sandbox-worker 掛 Docker socket**（見下方「Docker Sandbox 與 sandbox-worker」），api、worker、web 都不掛。
- worker、event-dispatcher 沒有對外 port。PostgreSQL、Redis 在基底與正式組合不發布 port；開發 override 的 port 只綁 `127.0.0.1`。
- Redis 需要密碼。
- 程式碼服務的測試環境 container（P4-f #54）只接 internal 網路 `code-services`，非 root、唯讀、不發布 port（見下方〈程式碼服務的測試環境 container 與憑證注入〉）。
- image 用固定版本 tag，不用 `latest`。
- `scripts/check-compose.sh` 檢查上述的 port、tag、privileged 與 Docker socket 規則（只允許 sandbox-worker 掛 socket，並檢查它沒有平台秘密、沒有 port、read_only、`cap_drop: ALL`、`no-new-privileges`、只聽 `sandbox` 佇列），以及 `code-services` 網路是 internal、只有 api、postgres、sandbox-worker 接在上面（第 10 項，P4-f #54）。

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

### AI Gateway 與 Agent 的資料保護（Phase 2，ADR-0004、0005、0014、0018）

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
- **embedding 同樣先遮罩**：`AIGateway.embed()`（ADR-0018）對每一段文字套同一套規則，只有遮罩後的文字會送到 embedding 供應商（Voyage 或 OpenAI）；查詢句也一樣。

**Gateway 紀錄不含原文。** 每次 Provider 呼叫（對話與 embedding；`call_type` 區分）寫一筆 `llm_calls`：provider、模型、Token、延遲、成本、任務與 Agent、遮罩命中的**類型與數量**、遮罩後內容的 SHA-256。不存 prompt、回應原文，也不存遮罩前的文字（embedding 呼叫同樣只存遮罩後內容的雜湊，不存送出的文字與向量）——稽核資料本身不成為新的外洩點。

**API key 隔離。**

- `ANTHROPIC_API_KEY`、`VOYAGE_API_KEY`、`OPENAI_API_KEY`（兩者為 embedding，ADR-0018；`OPENAI_API_KEY` 與 Anthropic key 同等隔離，只在 Gateway 的 Settings 讀）只由 `GatewaySettings`（`SecretStr`）讀取；`repr`、序列化、日誌、錯誤訊息、稽核、任何 API 回應都只會看到遮蔽值。`GET /ai/providers` 只回 `configured`（有沒有設定）。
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
- 長效 access token 不會出現在網址；應用日誌不記 query string。**反向代理（Nginx）的 access log 預設會記 query string，所以正式環境的 Nginx 把 `ticket` 記成 `ticket=[REDACTED]`、不記 Referer**（P5-e1 #139，`infrastructure/nginx/nginx.conf`；見〈Nginx 反向代理〉）。

**任務日誌輸出再遮罩。** `GET /ai/tasks/{id}/logs` 只給發起人與有 `ai.tasks.manage`／`agents.read` 的人；輸出前 `services/log_sanitizer.py` 再清一次：金鑰類欄位（`api_key`、`authorization`、`token`…）整個換掉、遮罩前原文欄位（`prompt`、`raw`、`messages`…）整個隱藏、字串內的 `sk-ant-…`、Bearer、JWT 換成 `[已遮蔽]`，其餘再套 Gateway 的個資遮罩。執行日誌設計上本來就不含 prompt 原文，這是第二層。

**Agent 的權限邊界。**

- Agent 的 prompt、工具清單、流程在程式碼裡（ADR-0005）；沒有 API 能新增 Agent、改 prompt 或放大工具權限。`PATCH /agents/{id}` 只能改模型（限允許清單）、Token 預算、逾時、重試與啟停，且需 `agents.manage`；每次變更寫稽核。
- 沒有任何工具能讀應用的正式資料（ADR-0004）。A02／A03 只讀得到本任務對話的訊息、附件與文件、專案摘要（`DbAgentRuntime` 以任務限縮查詢範圍），A02 另外能用 `knowledge_search` 經 runtime 檢索介面取回知識段落（身分固定為任務發起者，範圍同該使用者自己檢索；見下方知識庫段落與 `AGENT_RULES.md`）；A03／A05／A04／A08 的 DSL 子圖（#86）只有提交工具與唯讀的 `read_dsl_schema`，輸入沒有任何應用資料列；A05～A07 只碰應用 repo 的程式碼與 Sandbox 的建置結果（見〈程式碼階段的 Agent 工具邊界〉）；A12 只讀日誌、指標與任務中繼資料。逐一列表與守住這件事的測試見〈Agent 工具清單：沒有任何資料存取〉。
- 取消、重新執行、人工接管都檢查發起人或 `ai.tasks.manage`，並寫稽核。

**知識庫的資料分級與雲端（P6-f，#70；ADR-0018）。** 知識文件的內文會切段後，**遮罩過**再送 Voyage 產生向量，所以要控制哪些分級可以出雲端：

- 每份文件有資料分級 `public`／`internal`／`confidential`。環境變數 `KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS`（逗號分隔，預設空＝都允許；例如 `confidential`）列出**不送雲端**的分級。
- `knowledge_documents.cloud_allowed` 是快照：建立、分級變更、每次處理時依上述設定重算。`cloud_allowed = false` 的文件**不產生向量**（已有的立即刪除）、標示「不可被 AI 使用」（`ai_usable = false`），原檔仍可管理。
- **改設定後**要對既有文件執行 reprocess（`POST /knowledge/documents/{id}/reprocess`）才會依新設定清除或補上向量；但**檢索時會即時排除目前被封鎖的分級**，所以新封鎖的分級在 reprocess 前就不會被命中。
- 沒有本地 embedding：被封鎖的分級就是不能被 AI 檢索，不是改用本地處理（ADR-0018）。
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
- **Agent token 加密存放**：`app_repositories.token_ciphertext`，Fernet（AES-128-CBC＋HMAC-SHA256，`cryptography`），金鑰由 `SECRETS_ENCRYPTION_KEY` 經 HKDF-SHA256 推導（`app/core/crypto.py`）；staging／production 沒設定就啟動失敗。只有 `services/applications.load_repo_token`（給 worker）會解密；API 回應只有 repo 建立狀態，不含帳號、token 名稱或密文。獨立成一張表，是為了讓 Phase 3 的 `runtime` 資料庫角色只 GRANT `applications` 等表、碰不到它（P3-b #81 已落實，見〈資料庫角色矩陣〉）。
- Gitea 回應不是預期格式（例如 `GITEA_URL` 指到回 HTML 的反向代理）或其他意外例外，一律記成應用 repo 建立失敗；Project 建立不會因此變成 500，錯誤說明只有例外類別，不帶 URL 等內部資訊。
- 稽核：`application.repo.create`、`application.repo.token_create`（只記 repo、Agent 帳號、憑證名稱、scope）、`application.repo.provision_failed`。
- Gitea 本身：不開放註冊、未登入看不到任何內容、沒有 SSH、不用 Gitea Actions（build 由平台 worker 做）；rootless image、`cap_drop: ALL`、`no-new-privileges`。

### 程式碼服務簽章與代理（P4-b #49）

- **平台主金鑰 `SERVICE_SIGNING_SECRET`**（≥32 字元，`SecretStr`）：staging／production 沒設定就啟動失敗，其他環境隨機產生；只在 api 與 worker 的環境變數，**不會離開平台程序**，也不注入任何服務。換掉之後所有服務都要重新部署才拿得到新的衍生金鑰。
- **應用專屬衍生金鑰**：`HMAC-SHA256(SERVICE_SIGNING_SECRET, "jb-one/service-signing/v1/" + app_code)`（測試環境；P5-e1 起正式環境的 context 是 `"jb-one/service-signing/v1/production/" + app_code`，兩個環境的金鑰不同，見〈應用正式環境〉）。部署時注入服務的是這個值，一個應用的服務（可能是 AI 寫的程式碼）被攻破，偽造不了別的應用的身分，也拿不到主金鑰。同一個應用的服務共用同一把金鑰，簽章裡的 `service` 欄位區分目標。
- **簽章協定 v1**（細節與測試向量見 [CODE_SERVICES.md](CODE_SERVICES.md)）：簽 `版本、時間戳、應用代碼、服務名、使用者 id、部門 id`；驗章先檢查 header 齊全、值不含換行、時間戳是純數字、應用與服務相符，再用常數時間比對簽章，最後才檢查時效，所以「過期」只會出現在真的簽過的請求上。沒有簽章或簽章不符一律 401。
- **header 過濾**：代理轉送時移除 `Authorization`、`Cookie`、`Proxy-Authorization`、hop-by-hop header、所有 `X-JB-One-*`（使用者無法偽造身分 header）與 Next.js 內部用的 `x-middleware-*`、`x-nextjs-*`，回應移除 `Set-Cookie` 與 `Access-Control-*`。平台的登入 token 與 refresh cookie 不會送到服務。
- **代理權限**：測試環境路徑（`/apps/{code}/test/svc/...`，舊的 `/apps/{code}/svc/...` 是別名）必須登入、看得到應用、而且是專案成員（IT Admin 等有 `applications.read` 但不是成員的人回 403）；專案封存後回 404。**正式環境路徑（`/apps/{code}/prod/svc/...`，P5-e2 #77）要求應用已發布，而且使用者在正式版本的 DSL 有應用角色（明確指派或 `default: true` 的角色，與 runtime 同一套規則；沒有角色 403 `APP_ACCESS_DENIED`），不要求是專案成員**，專案封存後同樣回 404，簽章用正式環境的金鑰。轉送位址只來自該環境目前版本最新一筆成功部署的 `plan.services`，使用者不能指定目標（沒有 SSRF 面）；路徑 percent-encode，含 `.`／`..` 段落拒絕。沒有任何應用相關權限碼的人，連應用代碼存不存在都探不出來。
- **上游 401 不原樣轉回**：服務拒絕平台簽章時回 502 `SERVICE_SIGNATURE_REJECTED` 並記 warning；原樣轉 401 會讓前端誤判登入過期而一直 refresh。
- **日誌**只記 `app_code`、`service`、`method`、`status`、`duration_ms`，不記 header 與簽章；httpx 的 INFO 日誌（含完整 URL 與 query string）已關閉。
- **TTL 與重放**：預設 60 秒。**簽章不涵蓋 method、path 與 body**（平台轉送的是解碼後的路徑，httpx 會重新編碼，Starlette 與 Next 讀到的編碼也不一致，簽進去會讓非 ASCII 或含空白的路徑驗不過），所以 60 秒內可以對同一個服務、同一個身分重放任意請求。刻意的取捨，前提是**服務 container 只能從平台或 runtime 的網路連到**（不對外發布 port，部署票要保證）。要更嚴可以改簽 method＋path，代價是編碼要正規化。
- **模板 Dockerfile 以非 root 執行**：api 與 page 模板的最後一個 stage 都建立 uid 10001 的 `app` 使用者並 `USER app`（codegen 的快速測試檢查最後一個 stage 的 `USER` 不是 root）；api 模板的程式碼與 venv 維持 root 擁有、app 只讀。模板不帶 lockfile，建置結果可能隨相依套件版本變動（見 CODE_SERVICES.md）。
- 服務自己的設定：`JB_ONE_SIGNING_KEY` 沒設定（或短於 32 字元）服務啟動失敗；page 服務設定不完整時 `proxy.ts` 回 500、不放行；api 服務不提供 websocket（未驗章的連線一律拒絕）。

### Docker Sandbox 與 sandbox-worker（P4-c #51）

AI 寫的程式碼只在用過即丟的 Sandbox 容器裡建置與執行（#40「Docker Sandbox」、ADR-0006）。

- **sandbox-worker 獨立成容器**：能用 Docker socket 等於能控制主機 Docker（實質上接近主機 root），所以和 api、一般 worker 分開，只有它掛 socket；以非 root（uid 10001）＋`group_add` socket 的群組（`DOCKER_SOCKET_GID`）存取，不用 `privileged`；`read_only`、`cap_drop: ALL`、`no-new-privileges`、沒有對外 port；Celery 只聽 `sandbox` 佇列（一般 worker 只聽 `agents`，拿不到建置任務）。
- **憑證範圍**：只有 `DATABASE_URL`（寫建置狀態）、`REDIS_URL`、`SECRETS_ENCRYPTION_KEY`（解密 Agent token；P4-f 起也用來解密部署時交給它的服務環境變數）、`GITEA_URL`。**沒有** `GITEA_ADMIN_TOKEN`、`JWT_SECRET`、`SERVICE_SIGNING_SECRET`、`ANTHROPIC_API_KEY`：compose 不傳（不用 api 的環境變數 anchor），設定類別 `BuildWorkerSettings` 也沒有對應欄位（`apps/worker/tests/test_build_worker_unit.py` 驗證），`check-compose.sh` 再擋一次。讀程式碼與回報狀態檢查一律用**該應用 repo 的 Agent token**（只限那個 repo，見上一節），所以就算 sandbox-worker 被攻破，也碰不到其他應用的 repo 或 Gitea 管理權限。DB 帳號目前仍是平台共用帳號（見風險表）。
- **建置**：服務目錄經 Gitea API 取出（只收 UTF-8 文字檔、最多 `SANDBOX_MAX_SOURCE_FILES` 個、`SANDBOX_MAX_SOURCE_BYTES`，路徑不能跳出服務目錄），以 build arg 換成平台預製的 base image（`infrastructure/docker`，固定 tag，`pull=False`），`network_mode=SANDBOX_BUILD_NETWORK`（預設 `none`：套件只能來自 base image 的離線快取，AI 寫的 Dockerfile 抓不到外部網路），記憶體上限同檢查容器，總時限 `SANDBOX_BUILD_TIMEOUT_SECONDS`。
- **檢查容器**：base image＋來源碼複本（`put_archive`，不掛主機目錄），以 `--user 10001:10001` 執行，`network_mode=none`，`mem_limit`＝`memswap_limit`（不給 swap）、`nano_cpus`、`pids_limit`、`cap_drop: ALL`、`no-new-privileges`、`/tmp` 是 tmpfs，逾時 `SANDBOX_CHECK_TIMEOUT_SECONDS` 就 kill。
- **測試用資料庫**：只有需要時（api 服務有 migration 或 `tests/synthetic_data.py`）建 `internal: true` 的專用 bridge 網路（沒有對外路由），臨時啟動 PostgreSQL（資料在 tmpfs、密碼每次隨機、只在這次建置有效），測試容器只接這個網路；資料由服務自己的合成資料腳本產生，**沒有任何正式資料或平台資料庫連線**（ADR-0004）。
- **清理**：檢查容器、資料庫容器（連同匿名 volume）、專用網路在 `finally` 移除；image 與暫存來源碼在建置結束時移除（`release`）；每次建置前清掉超過時限仍殘留、帶 `jb-one.sandbox` 標籤的容器與網路（worker 中途當掉的遺留）。
- **秘密掃描**（`jb_one_sandbox.static_checks`，worker 程序內執行）：私鑰、AWS／GitHub／Anthropic／OpenAI／Slack／Google 金鑰樣式、含密碼的連線字串（佔位字串不算）、`password`／`api_key`／`token` 等名稱被指定為像隨機字串的字面值（測試目錄不套用這一條；逐行比對、略過超過 4 KB 的行，避免 ReDoS）。命中就整次建置 `failed`；回報只有「檔案:行號 規則（前 4 碼***）」。建置日誌寫檔前也用同一套規則遮掉秘密；平台自己的模板經測試確認不會誤判。P5-c（#74）起再加一層 **gitleaks**（完整的規則集，在無網路的掃描容器裡跑，`--redact`，finding 只存規則說明、不存秘密本身），規則式的 `secret_scan` 保留（見下一節）。
- **Dockerfile 非 root**：最後一個 stage 必須有 `USER`，而且不是 `root`／`0`（變數會依 `ARG`／`ENV` 預設值解析，解析不出來視為失敗）。
- **併發上限**：`SANDBOX_MAX_CONCURRENT_BUILDS`（全平台，Redis sorted set，名額有過期時間防 worker 當掉），超過的建置維持 `queued` 依建立時間排隊，主機不會被塞爆。
- **Gitea 狀態檢查**：結果以 `GITEA_REQUIRED_STATUS_CONTEXT` 回報到 commit；main 分支保護要求它是 success 才能合併（#47），所以檢查沒過的 PR 合併不了。

### 程式碼服務的資安掃描閘門（P5-c #74）

掃描併入上一節的 Sandbox 品質檢查（不另外建 Orchestrator 子圖）：掃描沒過＝建置沒過，A06／A07 的自動修正迴圈像處理其他檢查失敗一樣接手。

- **三項掃描**（`SandboxRunner.scan`，Docker 實作在 `jb_one_sandbox/docker_runner.py`）：`semgrep`（原始碼，規則集 `infrastructure/docker/sandbox-security/semgrep-rules.yml` 打包在 image 內，不從網路抓規則、`--metrics=off`）、`trivy_image`（剛建好的服務 image，`docker save` 成 tar 交給 `trivy image --input … --skip-db-update --offline-scan --ignore-unfixed`；上游還沒有修正版的弱點不判定，同 CI 的 `scripts/scan-images.sh`）、`gitleaks`（原始碼，`--redact`）。Agent 與手動建置在既有檢查之後跑三項；合併後的正式 image 在 **push 之前** 跑 `trivy_image`（模板沒有 lockfile，合併後重建可能裝到不同版本的套件），沒過不推送，部署階段以 `SECURITY_GATE_BLOCKED` 失敗。
- **掃描容器的隔離**：image `jb-one/sandbox-security:<tag>`（`SANDBOX_SECURITY_IMAGE`，固定 tag、image 內 `USER 10001`）；容器 `network_mode=none`、`user=10001:10001`、**唯讀 rootfs**（只有 `/tmp` tmpfs 與放來源碼或 image tar 的匿名 volume `/workspace` 可寫）、`cap_drop: ALL`、`no-new-privileges`、記憶體（不給 swap）／CPU／PID 上限同檢查容器、時限 `SANDBOX_SCAN_TIMEOUT_SECONDS`；用完連同匿名 volume 移除。測試以 MagicMock 的 docker client 對這些參數斷言（`apps/runtime/sandbox/tests/test_security_scan.py`）。
- **sandbox-security image 的信任邊界**：Semgrep 1.146.0 與全部相依套件以 `pip install --require-hashes` 安裝（`sandbox-security/requirements.txt`，hash 鎖死）；Trivy 0.77.0、gitleaks 8.30.1 下載官方 release 後比對 sha256（amd64、arm64 各一組，與 CI 同版本）。image 在主機本地建立、只鎖 tag（同上一節 base image 的風險）。掃描工具處理的是 AI 寫的程式碼與它的 image，工具本身的漏洞（例如解析惡意檔案）被上面的容器隔離限制住：沒有網路、不能寫 rootfs、拿不到任何平台憑證。
- **弱點資料庫（Trivy DB）的信任邊界**：只有 **ops-worker**（有對外網路）可寫 volume `trivy-db`（固定名稱 `jb-one-trivy-db`）：每 `SECURITY_DB_CHECK_INTERVAL_MINUTES` 檢查一次，超過 `SECURITY_DB_REFRESH_HOURS`（預設 24）就以 `trivy image --download-db-only` 下載（來源是 Trivy 預設的公開 OCI repository，可用 `SECURITY_DB_REPOSITORY` 改成內部鏡像），寫入下載時間 `jb-one-refresh.json`。sandbox-worker **唯讀**掛載（只讀下載時間），掃描容器再以**唯讀**方式掛同一個 volume；`scripts/check-compose.sh` 檢查「只有 ops-worker 可寫、sandbox-worker 唯讀、其他服務不能掛」。下載時間超過 `SECURITY_DB_MAX_AGE_HOURS`（預設 72）或資料庫不存在時 `trivy_image` 為 `error`、**擋下建置**（`SECURITY_DB_STALE`，平台問題，不交給 Agent 修），下載失敗寫日誌並建立一筆 medium 異常（`security_db_refresh_failed`）。資料庫被竄改的影響是「漏報或誤報」，不會在掃描容器外執行任何東西。
- **門檻與例外**（`app/services/security_gate.py`）：嚴重度 critical／high／medium／low／unknown（Semgrep 的 ERROR／WARNING／INFO→high／medium／low；gitleaks 一律 high）。門檻 `security_settings.severity_threshold` 預設 high；未被例外蓋掉、嚴重度 ≥ 門檻的 finding 讓該項 `failed`，`unknown` 不擋。例外以「應用＋工具＋規則 ID（＋套件，可省略）」比對，理由與到期日必填、到期日最晚建立後 90 天（資料庫 CHECK），到期或撤銷後下一次建置再擋；命中例外的 finding 仍寫進 `security_findings`（`exception_id`），並寫稽核 `security.exception.applied`。
- **修正迴圈收到的內容**：`details` 只列擋下的 finding——工具、規則、檔案:行、嚴重度、說明（Trivy 另含套件與修正版本）；gitleaks 只有規則說明、沒有秘密本身。修正指令送模型前照 #53 經 Gateway 遮罩。
- **權限與稽核**：findings 與「最近掃描」依應用可見性（看不到 404），門檻登入即可讀；改門檻、新增與撤銷例外需要 `security.manage`（System Admin、IT Admin），寫稽核 `security.settings.updated`（前後值）、`security.exception.created`、`security.exception.revoked`（應用、工具、規則、套件、理由、到期日）。
- **A10 Security Agent** 是平台邏輯、不呼叫模型（`platform_logic`），沒有任何工具，也沒有模型可調。

### 程式碼階段的 Agent 工具邊界（P4-e #53）

A05～A07 寫程式碼的能力完全由程式碼定義的工具決定（ADR-0005，`jb_one_agents/tools/code.py`），不靠 prompt：

- **只有 8 個工具**：讀 repo、寫 feature branch、開 PR、觸發建置、讀建置結果、讀合約、讀 DSL。沒有 shell、資料庫、網路（HTTP）工具；列舉測試斷言工具清單裡沒有這類名稱。
- **分支限制**：`repo.write_files` 只能寫 `ai/<父任務 id>/<服務>`；指定 main 或任何其他分支都在平台這端就被拒（`ToolDeniedError`、寫執行日誌），Gitea 的 main 分支保護是第二道。路徑只能在該 Agent 的可寫範圍，不能改 manifest，不能有 `..` 或絕對路徑；服務裡平台負責的檔案（簽章與驗章的 `signature.py`／`auth.py`／`main.py`／`settings.py`／`proxy.ts`／`lib/*.ts`、Dockerfile、`migrations/env.py`、品質檢查設定與模板測試）在工具層就拒絕寫入與刪除，Agent 無法用改設定或刪測試的方式讓檢查「通過」；migration 不可以建／刪／改 schema、`search_path` 或 `schema=`。
- **憑證**：agents worker 用該應用 repo 的 Agent token（`SECRETS_ENCRYPTION_KEY` 解密、只限那個 repo、不能直接 push main），不用 Gitea 管理 token；token 不寫日誌、不進模型。agents worker 沒有 Docker socket，建置一律交給 sandbox-worker。
- **遮罩**：程式碼、建置結果送模型前經 Gateway 遮罩；修正指令與 PR 意見在寫進執行日誌與送出前，先用同一套規則遮罩。
- **終止條件**：自動修正最多 N 輪（A05～A07 的 `max_retries`）、工具迴圈最多 `CODE_AGENT_MAX_TURNS` 輪、程式碼階段 Token 總預算與建置總時限都由程式碼強制；超過時任務 failed、PR 保留不合併，取消後不再觸發建置也不再呼叫模型。
- **合併**：Agent 沒有合併工具；PR 由平台的測試環境部署階段（P4-f #54，平台邏輯、不呼叫模型）在合併閘門通過後合併，見下一節。

### 程式碼服務的測試環境 container 與憑證注入（P4-f #54）

- **合併閘門與管理 token**：Phase 4 的閘門只有「每個服務最近一次建置 passed，而且建置的 commit 就是 feature branch 目前的 head」（`verify_services`，建置階段與部署階段各檢查一次，中間有人 push 新 commit 就不合併）。合併用平台的 Gitea 管理 token（`GITEA_ADMIN_TOKEN`，只有 agents worker 的部署階段用來合併），帶 `head_commit_id`＝閘門檢查過的 commit（PR 的 head 在檢查之後變了，Gitea 回 409、不合併，沒有檢查與合併之間的時間差）與 `force_merge` 略過 Gitea 分支保護（依序合併多個 PR 時後面的一定落後 main）——**所以 Gitea 的必要狀態檢查不再是第二道防線，平台的閘門是唯一的合併條件**。合併前先查 PR：已經合併而且 head 就是閘門檢查過的 commit 時直接採用，合併的是別的 commit 或 PR 被關閉時任務失敗。QA 與資安閘門在 Phase 5 加在同一個位置（ADR-0006）。每次合併寫稽核 `application.pr_merged`。
- **正式 image**：合併後以 main commit 在 sandbox-worker 建置（同一套 Sandbox 隔離）並推到內部 registry，`app_versions.services` 鎖 **digest**（`repository@sha256:…`），部署一律用 digest 拉取，tag 被覆寫也不影響已產生的版本。
- **container 隔離**（`jb_one_sandbox.containers.ContainerSpec`，sandbox-worker 以 docker SDK 建立；測試對啟動參數斷言）：`user=10001:10001`（不採用 image 自己的 USER）、`read_only`、只有 `/tmp` 是 tmpfs（`nosuid,nodev,noexec,size=64m`）、`cap_drop: ALL`、`no-new-privileges`、記憶體（不給 swap）／CPU／PID 上限（`CODE_SERVICE_*`）、只 expose manifest 宣告的那一個 port、**不發布任何 port 到主機**、`network_mode` 只有 `CODE_SERVICE_NETWORK`。
- **網路**：`code-services` 是 compose 建立的 internal 網路（沒有對外路由），平台這邊只有 api（代理）、postgres（應用資料庫）與 sandbox-worker（健康檢查）接在上面；服務連不到 Redis、Gitea、registry、runtime 與外部網路。簽章協定的重放前提（「服務只能從平台的網路連到」）由這裡保證。
- **憑證注入**：環境變數在 agents worker 組好（需要 `SECRETS_ENCRYPTION_KEY`、`SERVICE_SIGNING_SECRET`），**整包用 `SecretCipher` 加密後**才放進 Celery 工作交給 sandbox-worker，Redis／broker 裡沒有明文；sandbox-worker 解密後只交給 Docker。內容：`JB_ONE_SIGNING_KEY`＝應用專屬衍生金鑰（主金鑰不離開 api／worker，sandbox-worker 也拿不到）、`DATABASE_URL`（`CODE_SERVICE_DATABASE_URL_TEMPLATE`，見風險表）、`APP_DB_SCHEMA`、**只有這個服務 manifest 宣告的**應用憑證（least privilege：同應用的其他服務拿不到）。
- **應用憑證**（`app_secrets`）：IT Admin（`app_secrets.manage`）以 `PUT /applications/{id}/secrets` 填寫，Fernet 加密存放；API 回應、稽核（`application.secrets_updated` 只記名稱）、部署計畫與日誌、SSE 事件都沒有值，`ContainerSpec` 的 repr 也不含環境變數（整合測試逐一斷言）。缺憑證時部署停在 `waiting_secrets`、不啟動任何 container。
- **健康檢查與退回**：新版的 container 全部健康、`test_version_id` 切到新版之後，才另派清理工作移除舊版；任一失敗就移除這次新建的 container（舊版繼續服務）並自動退回上一版。同一個應用的服務工作以「世代」（最近一次派工的部署 id）、期限與 Redis 鎖保護：逾時後還在排隊的舊工作不會啟動，也不會刪到退回後正在用的 container。container 名稱由 image digest＋環境變數的雜湊決定，換憑證或換 image 一定是新 container。image 必須來自 `CODE_SERVICE_REGISTRY` 並以 digest 鎖定。

### 應用正式環境（P5-e1 #139，ADR-0020）

- **沒有任何公開端點能直接建立正式部署**：`POST /applications/{id}/deployments` 只接受 `environment=test`（帶 `production` 回 422），正式部署與回復只由 worker 的內部函式 `deploy_production`／`rollback_production` 執行；呼叫它們的只有發布申請核准後的 worker 任務、手動回復的 worker 任務（P5-e2 #77，見〈發布申請與兩段核准〉）與之後 P7-h 的觀察期回復。測試斷言 OpenAPI 沒有任何能建立 `environment=production` 部署的路由。AI 不能部署正式環境（ADR-0008）。
- **資料結構只做加法、永不 DROP**：正式部署遇到改型別、關聯實體、縮短長度、既有欄位改必填或唯一、新唯一索引遇重複一律擋下（空表也擋）；拿掉的實體、欄位、enum 選項、簽核狀態保留不動。回復只切版本指標，不還原資料。
- **每次正式部署前備份**：ops-worker 對 `app_<code>` 做 `pg_dump`，備份失敗就不部署（`APP_BACKUP_FAILED`，runtime 沒被呼叫）。備份檔是該應用正式資料的完整副本（含使用者輸入的業務資料），放在 `<BACKUP_DIR>/apps/<code>/<deployment_id>.dump`（volume `backups`，只有 ops-worker 掛載可寫），沒有另外加密，主機與備份磁碟的存取權限要和資料庫同等級；`deployments.backup_path` 只記路徑。保留份數 `APP_BACKUP_KEEP`。人工還原步驟見 [OPERATIONS.md](OPERATIONS.md)「應用正式環境的備份與還原」。
- **憑證分環境**：`app_secrets` 的 `environment` 欄位（`test`／`production`），部署只解密並注入同一個環境的憑證；正式環境的憑證不會進測試容器，反之亦然。缺正式憑證時部署停在 `waiting_secrets`，不啟動任何容器。
- **簽章金鑰分環境**：測試環境維持 P4-b 的 `HMAC-SHA256(SERVICE_SIGNING_SECRET, "jb-one/service-signing/v1/" + app_code)`（既有容器不用重建）；正式環境是 `"jb-one/service-signing/v1/production/" + app_code`，兩個環境的金鑰不同，測試容器偽造不了正式環境的簽章。
- **程式碼服務的正式容器**：容器名稱 `jb-one-svc-prod-<雜湊>`、標籤 `jb-one.environment=production`，隔離參數同測試環境（非 root、唯讀、不發布 port、只接 `code-services` 網路）；`DATABASE_URL` 樣板的 `{role}`／`{schema}` 是 `app_<code>`。平台的程式碼服務代理的正式環境路徑是 `/api/v1/apps/{code}/prod/svc/...`（P5-e2 #77，存取規則見〈程式碼服務簽章與代理〉）。
- **有服務自帶 migration 的版本不能上正式環境**（`SERVICE_MIGRATION_UNSUPPORTED`，不備份、不碰 schema、不啟動容器）：服務 migration 的資料庫角色與執行機制還沒有。
- **應用健康檢查**：`GET /runtime/internal/apps/{code}/health?environment=` 以請求角色讀 `schema_meta`，驗證角色與權限真的可用；失敗時 `current_version_id` 不切換並自動回復（`APP_HEALTH_CHECK_FAILED`）。
- **稽核**：`application.production_deployed`、`application.production_rolled_back`（誰觸發、版本、備份路徑、原因、結果）；SSE `deploy.completed`／`deploy.rolled_back` 的 payload 有 `environment`。

### 發布申請與兩段核准（P5-e2 #77，ADR-0008）

流程與核准矩陣見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)。

- **AI 不能發布**：發布申請、核准、退回、取消與正式環境回復的端點（`api/v1/releases.py`）只接受使用者的 access token（`CurrentUserDep`），沒有內部簽章、服務 token 或 Agent 的入口；測試（`apps/api/tests/test_release_rollback.py` 的 `test_release_endpoints_only_accept_user_tokens`）斷言沒帶 token 與帶偽造的內部簽章都回 401、OpenAPI 的每個發布與回復端點都要求 `HTTPBearer`。
- **Agent 沒有任何發布工具**：Agent 的工具清單（`TOOLS`、`AGENT_TOOLS`、各階段定義的 `tools`／`model_tools`）沒有名稱含 `publish`、`approve`、`rollback`、`production`、`release_request`、`deploy` 的工具，唯一碰到部署的是 A12 的唯讀 `query_deployments`，且沒有 `release`／`production` 分類，由 `apps/agent-engine/tests/test_engine_release_guard.py` 守住；A12 的白名單修復動作（唯一會自動動手的 Agent）沒有發布、核准、回復或部署的動作，由 `test_maintenance_agent_whitelist_cannot_publish_or_roll_back` 守住。A11 的三個階段（`app_release`、`build`、`deployment`）是平台邏輯、不呼叫模型，也沒有發布工具。
- **worker 任務自己再驗證**：`jb_one.run_release` 只接受 `release_request_id`（版本由申請決定，不接受任意應用或版本），申請必須是 `approved`、核准紀錄完整（owner 階段已核准；`code`／`destructive` 另有 IT Admin 階段核准，核准者不是申請者也不是 owner 階段的核准者）、正式版本仍是申請時的 `base_version_id`，才轉 `deploying` 呼叫 `deploy_production`。`jb_one.run_production_rollback` 只接受 `triggered_by=user`、`queued` 的正式回復部署（`auto_rollback`、`maintenance` 的不執行）。測試：`test_worker_tasks_only_run_approved_releases_and_user_rollbacks`。
- **兩段核准的職責分離**：owner 階段由該 Project 的 owner 成員核准，**不能是申請者**（申請者本人是 Project owner 時 owner 階段在建立申請時自動通過，寫 `auto=true` 與稽核 `release.owner_auto_approved`）；`code`、`destructive` 還要 IT Admin 階段，核准者需要權限碼 `releases.approve.admin`（System Admin、IT Admin），**不能是申請者，也不能是 owner 階段的核准者**（IT Admin 自己是 Project owner 並提出申請時，一定要另一位 IT Admin 核准）。順序錯誤 409、不符資格 403、看不到應用 404。退回必填意見，退回後不能再核准；取消只限申請者。同一個應用同時只能有一筆進行中的申請（部分唯一索引）。
- **閘門在最後一段核准時再檢查一次**：核准與部署之間版本、掃描、憑證或正式版本若改變，核准被擋下（409）或申請在部署前轉 `failed`（`RELEASE_BASE_CHANGED`），不會用過期的檢查結果部署。閘門不通過的錯誤只列項目與名稱（憑證只列名稱，不列值）。
- **正式環境回復的權限**：Project owner 或 `applications.manage`，原因必填並寫稽核 `application.production_rollback_requested`；目標必須曾在正式環境部署成功過；回復只切版本指標與服務 image，不還原資料（ADR-0020）。
- **稽核與通知**：每個狀態轉換都寫稽核（`release.*`，誰、何時、應用、版本、變更類型、意見）。平台事件（`release.requested`、`release.approved`、`release.rejected`、`release.deployed`、`release.failed`、`deployment.rolled_back`）的 payload 只有摘要，**不含申請說明與核准意見**；意見只在稽核與申請明細。站內通知依動作送給申請者、Project owner 或有 `releases.approve.admin` 的人（見 RELEASE_PROCESS.md）。
- **QA 閘門預設開啟**（P5-b1 #75）：`RELEASE_REQUIRE_QA_PASSED` 預設 `true`，版本的 `qa_status` 不是 `passed` 時申請與最後一段核准都回 409（閘門 `qa`）。QA 結果由平台依 DSL 自動產生的測試在 QA 環境寫入（見〈QA 執行環境與合成身分〉），使用者與 Agent 都沒有直接改 `qa_status` 的端點或工具。設成 `false` 只限緊急情況（QA 不擋發布，核准者要自行確認測試結果）。

### Nginx 反向代理（P5-e1 #139）

設定在 `infrastructure/nginx/`（`nginx.conf`、README），`docker-compose.prod.yml` 的 `nginx` 服務；prod 組合**只有它對主機發布 80／443**，api、web、runtime 等只綁 `127.0.0.1` 給維運在主機上檢查。

- **TLS**：由掛進來的憑證終結（`NGINX_TLS_CERT_FILE`、`NGINX_TLS_KEY_FILE`，主機路徑），TLS 1.2／1.3、HSTS（一年）、`X-Content-Type-Options: nosniff`；http（80）只回 `/health/live`，其他一律 301 到 https。
- **擋下的端點**（`deny all`，回 403；呼叫者都在 compose 內部網路，直接連 `api:8000`／`runtime:8001`，不經 Nginx）：`/metrics`、`/health`、`/health/ready`、`/runtime/health/ready`、`/runtime/internal/*`、`/api/v1/ops/alerts/webhook`、`/api/v1/automation/recipients/resolve`、`/api/v1/automation/runs/report`、`/api/v1/notifications/render`、`/api/v1/notifications/send`、`/api/v1/integrations/connections/{id}/resolve`、`…/invoke`。清單與各端點本身的防護見 `infrastructure/nginx/README.md`；Nginx 比對前會正規化網址（合併 `//`、解 `%XX`、處理 `./`），結尾多一個 `/` 也一樣擋。
- **來源 IP**：`X-Forwarded-For` 一律覆寫成 `$remote_addr`（Nginx 是第一層）。nginx 在 `edge` 網路有固定位址 `NGINX_EDGE_IP`（預設 `172.31.250.10`），api 與 runtime 的 `FORWARDED_ALLOW_IPS` 只信任它，所以登入限流與稽核記到真正的用戶端 IP；改子網或位址要兩個變數一起改。
- **access log**：`ticket` query string 記成 `ticket=[REDACTED]`，不記 Referer。
- **限流**（每個來源 IP，超過回 429）：`/runtime/` 每秒 50 次（burst 100）；登入、refresh、SSO 登入與回呼每分鐘 30 次（burst 20）。
- **container 加固**：`nginxinc/nginx-unprivileged` 固定版本、uid 101、`read_only`、`cap_drop: ALL` 只加回 `NET_BIND_SERVICE`、`no-new-privileges`。
- **驗證**：`scripts/check-compose.sh` 第 12 項檢查 nginx 服務的設定與「只有 nginx 發布 80／443」；`scripts/security-recheck.sh --nginx-conf infrastructure/nginx` 依 Nginx 的 location 選擇規則模擬每個內部端點，確認都落不到會轉送的 location，也確認 `/health/live`、登入與 runtime 仍會轉送（上線後再加 `--base-url` 做實際探測）。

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
- `/metrics` 不可經反向代理對外公開：正式環境的 Nginx 對 `/metrics`（含底下任何路徑）一律 `deny all`（P5-e1 #139，Prometheus 直接連 `api:8000`、不經 Nginx）；uvicorn 的 `--proxy-headers` 只信任 `FORWARDED_ALLOW_IPS`（開發預設 127.0.0.1，正式環境是 Nginx 的固定位址），來源 IP 不能被外部偽造。
- promtail 讀 `/var/lib/docker/containers`（唯讀、以 root 執行才能讀 root 擁有的日誌檔、`cap_drop: ALL`），**不掛 Docker socket**；node-exporter 唯讀掛載主機 `/`、`/proc`、`/sys`。兩者都會讀到主機上其他 container 的日誌檔或檔案系統資訊，promtail 只送 compose 專案 `jb-one` 的日誌到 Loki。
- 日誌集中到 Loki 之後，能進 Grafana 的人就看得到所有服務的日誌：Grafana 只給 IT Admin；應用日誌本來就不寫密碼、token 與原文 prompt（稽核與 Gateway 只存雜湊）。
- postgres-exporter 目前沿用 `POSTGRES_USER` 連線（與平台相同的超級使用者，見下方已知風險），之後建立受限 DB Role 時一併改成唯讀監控帳號（`pg_monitor`）。

### 資料庫備份（Phase 7，#46）

- 備份檔是整個平台資料庫（含密碼雜湊、稽核、對話內容），只存在 volume `backups`，只有 ops-worker 掛載可寫、還原演練容器唯讀掛載；api、worker 都沒有掛。備份檔沒有另外加密，主機與備份磁碟的存取權限要和資料庫同等級（移到 NAS 或異地時同樣適用）。
- 連線密碼只經 `PGPASSWORD` 環境變數傳給 pg_dump，不在指令列、日誌、錯誤訊息或稽核；錯誤訊息另外把密碼字串換成 `***`。
- 還原演練的臨時 PostgreSQL（`restore-db`）只在 compose 內部網路、不對主機開 port、用 trust 認證，演練結束連同 volume 刪除；它不連正式資料庫。
- 查看紀錄需 `ops.backups.read`、手動觸發需 `ops.backups.manage`；手動觸發與備份失敗都寫稽核。
- **Gitea 備份**（P7-h #60）：ops-worker **唯讀**掛載 volume `gitea-data`、`gitea-config`（compose 的 `:ro`，ops-worker 本身也是 `read_only` 容器），每天打包到 `backups`。壓縮檔含**所有應用的程式碼**與 Gitea 的 `app.ini`（Gitea 自己的內部金鑰、JWT 簽章金鑰）與 SQLite 資料庫（使用者、存取 token 的雜湊），同樣沒有另外加密，保護等級與平台資料庫備份相同。SQLite 以唯讀方式開啟、用線上備份 API 取快照，不會寫入 Gitea 的資料。
- **registry 備份**（#159）：`registry-backup-worker` **唯讀**掛載 `registry-data`，打包到 `backups` 的 `registry/`，壓縮檔含所有程式碼服務的 image，沒有另外加密。它以 uid 0（registry 資料的擁有者）執行，以 `cap_drop: ALL`、`no-new-privileges`、唯讀根檔案系統、不開 port 限制範圍，只拿到資料庫與 Redis 連線（`scripts/check-compose.sh` 檢查）。還原演練的臨時 registry 不對主機開 port，演練結束連同臨時 volume 刪除；解壓縮只接受 `docker/registry/v2/` 下的一般檔案。
- **Gitea 還原演練**：`restore-gitea-drill`（api image，uid 1000）只掛 `backups` 唯讀與兩個臨時 volume；解壓縮時拒絕絕對路徑、`..`、連結與裝置檔，目標目錄不是空的就拒絕（不會蓋掉真的 Gitea）。臨時 Gitea（`restore-gitea`）不對主機開 port，演練結束連同 volume 刪除。

### 告警 webhook 與異常紀錄（Phase 7，#48）

- **告警 webhook**（`POST /api/v1/ops/alerts/webhook`）是唯一不用使用者登入就能寫資料的業務端點，只給 Alertmanager 用：必須帶 `Authorization: Bearer <OPS_ALERT_WEBHOOK_TOKEN>`（至少 16 字元，常數時間比較）。沒帶、帶錯，或伺服器沒設定密鑰，一律 401（統一錯誤格式、`WWW-Authenticate: Bearer`），而且**先驗密鑰才解析內容**，未認證的請求不會進到 JSON 解析或資料庫。內容上限 1 MB、1000 則；label／annotation 值截斷到 500 字、最多 50 個，避免灌爆時間軸。
- **密鑰的位置**：api 由環境變數讀（`OPS_ALERT_WEBHOOK_TOKEN`，`SecretStr`，不出現在日誌與錯誤訊息；設定錯誤只列變數名稱）；Alertmanager 由 compose config `alert_webhook_token` 掛成檔案（`credentials_file`），不寫進 `alertmanager.yml`。prod compose 必填（`${OPS_ALERT_WEBHOOK_TOKEN:?…}`），開發 override 有固定的開發值，`.env.example` 是假值。輪替：改 `.env` 後重建 api 與 alertmanager（兩邊同時換，中間幾秒的告警會 401，Alertmanager 會重送）。
- **暴露面**：webhook 與 API 同一個 port。Alertmanager 在 compose 內部網路呼叫 `http://api:8000`；反向代理（Nginx，之後的票）**不應把 `/api/v1/ops/alerts/webhook` 對外公開**，只讓內部網段呼叫。知道密鑰的人可以偽造告警（只會建立異常與通知，不會執行任何動作）。
- **權限**：讀異常、規則、靜音時段需 `ops.incidents.read`（Auditor 也有）；處置需 `ops.incidents.manage`；改規則與靜音需 `ops.rules.manage`；系統監控彙總需 `ops.overview.read`。一般成員一律 403。處置、規則與靜音的變更都寫稽核。
- **SSE**：`GET /ops/incidents/events` 用「範圍 ticket」（`scope=ops`，綁使用者、60 秒、一次性）；Project 的 ticket 不能拿來連，反之亦然；連線當下重新檢查 `ops.incidents.read`。
- **資料內容**：異常與時間軸只存告警的 labels／annotations、內部事件的 id 與錯誤訊息（例如備份失敗原因、任務名稱與 agent_code），不存 prompt、正式資料或連線字串（備份錯誤訊息在 #46 已遮蔽密碼）。平台內通知只寄給有 `ops.incidents.manage` 的人。
- **Teams／Email 通知**（P7-h #60）：依維運設定的嚴重度路由，把異常的標題、嚴重度、規則、目標、服務、狀態與摘要送到 IT Admin 指定的外部連線（`teams_webhook`、`smtp`）。內容與平台內通知相同（不含正式資料、prompt、連線字串），但會離開平台：Teams 頻道的成員都看得到，要選只有維運人員的頻道。寄送沿用 P6-c 的 `NotificationSender`（憑證只在平台解密、SSRF 檢查、測試環境改寄、每一封寫 `notification_deliveries`、失敗寫稽核）；收件人固定是有 `ops.incidents.manage` 的人，不看通知偏好、不受連線的允許 Project 清單限制（系統告警）。維運設定只接受類型正確、存在的連線。
- **Prometheus reload**：ops-worker 呼叫 Prometheus 的 `POST /-/reload`（`--web.enable-lifecycle`）。這個 lifecycle API 沒有認證，任何能連到 Prometheus 的容器都能叫它 reload 或 `/-/quit`；Prometheus 只在 compose 內部網路、prod 不對主機開 port（見下方已知風險）。規則檔只由平台依規則目錄＋數字閾值產生，沒有使用者輸入的自由文字。

### 發布觀察期與應用健康檢查（P7-h #60，ADR-0008）

- **誰能自動回復正式環境**：只有平台的觀察期流程（`jb_one_worker.observation`），而且只在「正式發布後的觀察期內、健康檢查連續失敗達門檻、版本 `rollback_safe=true`、有上一版」時呼叫 `rollback_production`，只能切回發布前那個曾成功過的版本（ADR-0008：回復可以不經人工；發布一律人工核准）。沒有 API 能觸發它；A12 也不能（白名單沒有正式環境的回復）。`rollback_safe=false`（發布申請算出 `destructive`）的版本只開 critical 異常交給人判斷。
- **檢查只讀**：worker 呼叫 runtime 的內部介面 `GET /runtime/internal/apps/{code}/health`（內部密鑰，與部署相同）；服務健康由 sandbox-worker 對 `http://jb-one-svc-…:<port><health_path>` 發 GET（`ServiceProbeJob` 以 pydantic 限制 container 名稱格式與 health_path，不能指到其他主機），不改任何 container。worker 本身不在 code-services 網路，ops-worker 沒有 runtime 內部密鑰與部署設定，兩者都維持原本的隔離（`scripts/check-compose.sh` 第 10 項不變）。
- **不明不算失敗**：連不上 runtime 本身與 sandbox-worker 沒回探測結果不累計，避免平台重啟或建置佔滿 sandbox 時把正常的發布回復掉；runtime 停擺由 `service_unhealthy` 告警處理。
- **稽核**：`application.observation_started`／`application.observation_finished`（結果、檢查與失敗次數、回復部署、異常），回復本身照舊寫 `application.production_rolled_back`（`triggered_by=maintenance`，`user_id` 為空）。

### Maintenance Agent 的工具邊界與白名單修復（Phase 7，#57，ADR-0004、0005）

- **想做也做不到**：A12 的能力由 runtime 介面（`jb_one_agents.agents.maintenance.base.MaintenanceRuntime`）決定，介面上只有：經 Gateway 的模型呼叫、執行日誌、讀異常紀錄、四個唯讀查詢（Loki 日誌、Prometheus 指標、任務中繼資料、部署紀錄）、寫診斷、執行白名單動作。**沒有任何資料庫查詢工具**、沒有讀正式資料或應用 schema 的方法、沒有 Docker API、沒有改權限或設定的工具；`tests/test_engine_maintenance.py` 以工具註冊表（`AGENT_TOOLS["A12"]` 與每個工具的分類）斷言這件事。邊界不是靠 prompt 約束。
- **交給模型的只有唯讀查詢**：模型可以自由呼叫的工具只有 `query_logs`、`query_metrics`、`query_task_records`、`query_deployments`；輸入先用 Pydantic 驗證並夾上限（日誌最近 6 小時、200 行，PromQL 一行 300 字）。LogQL 的服務名稱只接受 `[a-z0-9_-]`，關鍵字以 JSON 字串跳脫，不能注入選擇器。任務查詢只回狀態、錯誤代碼與原因、時間、Token，不回 input／result、對話、需求內容。查詢結果進模型前一律經 Gateway 遮罩。
- **白名單動作**：只有程式碼固定的五個（`rerun_task`、`purge_expired_queue`、`release_temp_attachments`，P7-h #60 加 `restart_code_service`、`restore_test_environment`，見 AGENTS_CATALOG.md），每個都是可逆或只清掉過期暫存的操作性動作，透過既有服務執行（`task_controls.prepare_retry`、Redis `LREM` 已過期的 Celery 訊息、附件儲存區內的過期暫存檔、派工給 sandbox-worker 的 `ServiceDeployer.restart`、部署服務的 `prepare_test_deployment`）。**api 與 worker 都不碰 Docker**：重啟服務只能重啟標籤（應用、環境、服務）與名稱都相符的既有 container（`ServiceRestartJob` 以 pydantic 限制 container 名稱格式與 health_path），不能建立、刪除或換 image；回復測試環境只能部署回曾經在測試環境部署成功的版本，不碰正式環境。模型只能「建議」，執行由 LangGraph 節點呼叫 `app.services.remediation.service.run_action`，一筆異常最多自動一個動作。API 不能新增動作（`PUT /ops/settings` 遇到不認得的代碼回 400）；`POST /ops/incidents/{id}/actions` 不在白名單回 400 且不留紀錄。
- **煞車**：自動修復總開關（`ops.settings.manage`）關閉時 Agent 只診斷不動手；同一目標一小時內修復次數達上限（預設 2，人工與 Agent 一起算）時拒絕並轉「待人工處置」；動作前驗證沒過不執行；動作後驗證沒過轉「待人工處置」並通知；A12 停用時完全沒有診斷與自動修復（異常照常建立，監控不依賴 AI）。
- **稽核**：每次動作（含被拒絕、前置檢查沒過）寫一筆 `ops.remediation.<status>`，Agent 觸發時 `user_id` 為空、`details` 帶診斷任務 id；人工觸發帶使用者、IP、request id。`remediation_actions.audit_log_id` 指向它（不加 FK，維持 `audit_logs` append-only 不被參照）。維運設定變更寫 `ops.settings.updated`（`changes` 前後值），重新診斷寫 `ops.incident.diagnose`。
- **權限**：重新診斷與執行動作需 `ops.incidents.manage`；修復紀錄需 `ops.incidents.read`；維運設定讀取需 `ops.incidents.read` 或 `ops.settings.manage`，修改需 `ops.settings.manage`（seed 給 System Admin、IT Admin）。沒有專案的診斷任務只有 `ai.tasks.manage`／`agents.read`／`ops.incidents.read` 看得到，只有 `ai.tasks.manage` 能取消，不能重新執行或接管。
- **自己診斷自己**：A12 連續失敗、診斷任務卡住這兩種異常不會自動交給 A12，避免迴圈。

### Agent 工具清單：沒有任何資料存取（#85，ADR-0004、0005）

Agent 能做什麼完全由程式碼裡的工具清單決定（`apps/agent-engine/jb_one_agents/tools/__init__.py` 的 `TOOLS`、`AGENT_TOOLS`，與 `agents/registry.py` 的階段定義），不靠 prompt，也沒有 API 能改。「交給模型」是模型可以自己呼叫的；「流程呼叫」是 LangGraph 節點或平台邏輯呼叫、模型碰不到的。

| Agent／階段 | 交給模型的工具 | 流程呼叫的內部工具 | 碰得到的東西 |
|---|---|---|---|
| A01 Orchestrator | 無（不呼叫模型） | — | 任務樹與狀態 |
| A02 需求分析 | `submit_requirements`、`ask_clarification` | `read_attachment_text`、`write_document` | 本任務對話的訊息、附件、文件、專案摘要 |
| A03 服務合約（`architecture`） | `submit_service_contract` | `write_document` | 需求文件、既有服務清單（名稱、種類、用途） |
| A03 應用架構（`app_skeleton`）、A05 資料模型（`data_model`）、A04 UI（`ui`）、A08 流程（`workflow`） | 各自的提交工具（`submit_app_skeleton`、`submit_data_model`、`submit_pages`、`submit_approvals`）與唯讀的 `read_dsl_schema` | — | 已確認的需求文件、專案摘要、前面階段的 DSL 片段、上一版 DSL；`read_dsl_schema` 回傳的是 DSL 的 JSON Schema（純函式，沒有 IO），不是資料庫 schema |
| A08 自動化流程（`automation`，P6-g2 #72） | 提交工具 `submit_automation_flows` | `knowledge_search`（節點呼叫，發起者可見範圍） | 已確認的需求文件、部署後的 DSL、平台登記的事件型別、先前產生的流程規格；**沒有**呼叫 n8n、外部連線、HTTP、資料庫的工具，沒有連線 ID 與應用資料列；草稿由 runtime 經平台服務寫入 |
| A05 資料庫設計（`database`）、A06 後端、A07 前端 | `repo.read_tree`、`repo.read_file`、`repo.write_files`、`contract.read`、`dsl.read`、`sandbox.read_result`、`submit_work`（A05 不含 `sandbox.read_result`、寫入限 migration 與合成資料；細節見〈程式碼階段的 Agent 工具邊界〉） | `repo.open_pr`、`sandbox.run_checks`（A06、A07） | 該應用的 repo（Agent token）、已確認的合約與 DSL、建置結果 |
| A12 維運 | `query_logs`、`query_metrics`、`query_task_records`、`query_deployments`、`submit_diagnosis` | `execute_remediation` | 日誌、指標、任務與部署的中繼資料 |
| `app_release`、`build`、`deployment`（A11，平台邏輯、不呼叫模型；P5-e2 #77 起 A11 標為已實作） | 無 | `app_release`：無工具；`build`、`deployment`：註冊表只記 `sandbox.read_result` | — |

- **沒有任何工具能連資料庫或讀應用資料**：整份清單沒有資料庫、SQL、HTTP（一般網路）、shell 的工具，也沒有「資料庫」這個工具分類（`ToolCategory` 是封閉集合）；Metadata 的四個 DSL Agent 的輸入（`GenerationInputs`）沒有任何應用資料列欄位。Agent 需要的上下文（需求文件、合約、DSL、既有服務清單）一律由 worker 唯讀提供。
- **測試守住（`apps/agent-engine/tests/`）**：`test_engine_generation.py`（四個 DSL 階段的 `tools ⊆ {read_dsl_schema}`、`model_tools` 只有提交工具與 `read_dsl_schema`、`GenerationInputs` 與 `AppReleaseInputs` 欄位固定、`app_release` 沒有工具）、`test_engine_architect_contract.py`（逐一檢查所有已註冊階段的工具名稱不含 `db`／`sql`／`database`／`http`／`fetch`／`shell`／`exec`／`query`／`schema` 片段，唯一例外是 `read_dsl_schema`）、`test_engine_code_agents.py`（A05～A07 的工具清單沒有資料庫、shell、網路工具；沒有被授權的工具呼叫會被拒）、`test_engine_maintenance.py`（A12 的註冊表沒有 `database` 類工具、分類集合不含 `database`）。
- **沒有發布工具**（P5-e2 #77）：整份清單沒有任何發布、核准、回復或部署的工具（A12 只有唯讀的 `query_deployments`），由 `test_engine_release_guard.py` 守住，見〈發布申請與兩段核准〉。
- **限制**：這是程式碼層面的邊界。Agent 與 Gateway 跑在 worker 程序內，worker 的資料庫連線是平台擁有者帳號（見〈資料庫角色矩陣〉與風險表），所以資料庫權限本身不會擋住 worker 程式碼的改動；新增任何能讀資料的工具都要先更新 `AGENT_RULES.md` 並經 review（見「之後要守的規則」）。

### 資料庫角色矩陣（P3-b #81，migration 0010）

Metadata Runtime（#82）不用平台擁有者帳號連線，而是用兩個受限的資料庫角色。矩陣如下（`R`＝SELECT；`—`＝沒有任何權限；欄位層級見括號）：

| 對象 | 平台擁有者（`POSTGRES_USER`） | `runtime` | `runtime_admin` |
|---|---|---|---|
| `applications`、`app_versions`、`app_role_assignments` | 全部 | R | — |
| `departments`、`user_roles`、`roles` | 全部 | R | — |
| `users` | 全部 | R，僅限欄位 `id`、`employee_no`、`username`、`email`、`department_id`、`status`、`created_at`、`updated_at`（**不含** `password_hash`、`external_subject`、`auth_provider`、`password_login_enabled`、`last_login_at`） | — |
| `event_outbox`（P6-a2 #68，migration 0028） | 全部（擁有者，不受 RLS 限制） | **只有 INSERT**，欄位限 `id`、`event_type`、`occurred_at`、`project_id`、`actor_user_id`、`payload`、`target_flow_id`；Row Level Security 只放行 `record.*`／`approval.*`、`project_id` 屬於某個應用、`target_flow_id` 是 NULL 或同 Project 同型別的 active 流程。沒有 SELECT／UPDATE／DELETE | — |
| `automation_flows` | 全部 | R，僅限欄位 `id`、`project_id`、`trigger_event_type`、`status`、`created_at`（寫流程副本用） | — |
| `app_api_keys`（P6-d2 #67，migration 0029） | 全部 | R，僅限欄位 `id`、`application_id`、`environment`、`name`、`key_prefix`、`key_hash`、`permissions`、`rate_limit_per_minute`、`expires_at`、`revoked_at`、`created_by`、`last_used_at`（金鑰認證）；**UPDATE 只限 `last_used_at`**。不能新增、刪除金鑰，改不了權限碼、速率、到期與撤銷狀態 | — |
| `app_api_calls`（P6-d2 #67，migration 0029） | 全部 | **只有 INSERT**，欄位限 `key_id`、`application_id`、`environment`、`occurred_at`、`method`、`path`、`status`、`duration_ms`、`source_ip`、`request_id`；沒有 SELECT／UPDATE／DELETE（看不到、也刪不了呼叫紀錄；保留期限由 ops-worker 以平台帳號清除） | — |
| `app_repositories`（加密的 Agent token） | 全部 | — | — |
| `audit_logs`、`llm_calls` | 全部 | — | — |
| 其他平台表 | 全部 | — | — |
| 寫入任何平台表 | 是 | 只有 `event_outbox`、`app_api_calls` 的 INSERT 與 `app_api_keys.last_used_at` 的 UPDATE（上列） | 否 |
| `CREATE SCHEMA`（資料庫層級 `CREATE`） | 是 | 否 | **是**（部署時建 `app_<code>_test`、`app_<code>` schema，#82、P5-e1；QA 執行前建 `app_<code>_qa`，P5-b1） |
| `CREATEROLE` | 是（superuser） | 否 | **是**（部署時建應用角色，#82） |
| 屬性 | **superuser（已知風險）** | LOGIN、NOINHERIT，其餘皆無 | LOGIN、NOINHERIT、CREATEROLE，其餘皆無 |

**各連線身分一覽（Phase 3 完成後的現況）**：

| 身分 | 誰用它連線 | 屬性 | 碰得到什麼 |
|---|---|---|---|
| 平台擁有者（`POSTGRES_USER`） | **api**、**worker**（含 ops-worker，皆經 `*api-environment` 的 `DATABASE_URL`）、sandbox-worker、migrate | superuser（已知風險） | 全部。api、worker 的程式碼**不連應用 schema**：api 的 `/me/inbox` 與 Dashboard 數字經 runtime 內部介面（`services/runtime_inbox.py`），worker 部署與生成都呼叫 runtime 內部介面；這是程式碼約定，不是資料庫權限 |
| `runtime` | runtime 服務（`RUNTIME_DATABASE_URL`），處理請求與解析應用角色、核准人 | LOGIN、NOINHERIT | 見上表；`SET ROLE` 成應用角色後只剩該應用 schema |
| `runtime_admin` | runtime 服務（`RUNTIME_ADMIN_DATABASE_URL`），只在部署使用 | LOGIN、NOINHERIT、CREATEROLE | 資料庫層級 `CREATE`；沒有任何表權限；部署時 `SET LOCAL ROLE` 成應用角色 |
| `app_<code>_test`（測試環境） | 沒有人用它登入（NOLOGIN、NOINHERIT）；只有 `runtime`、`runtime_admin` 以 `SET ROLE` 取得 | NOLOGIN、NOINHERIT | 自己的 schema（擁有者，同時是請求角色）；其他應用與平台表都碰不到 |
| `app_<code>_owner`（正式環境擁有者，P5-e1） | 只有 `runtime_admin` 在部署時 `SET ROLE` 取得（GRANT 只給 `runtime_admin`，**不給 `runtime`**） | NOLOGIN、NOINHERIT | 正式 schema `app_<code>` 與所有表的擁有者：DDL 與全部資料 |
| `app_<code>`（正式環境請求角色，P5-e1） | 只有 `runtime` 處理正式請求時 `SET LOCAL ROLE` 取得（GRANT 只給 `runtime`） | NOLOGIN、NOINHERIT | 只有 schema `USAGE`、表 `SELECT`／`INSERT`／`UPDATE`／`DELETE`、sequence `USAGE`／`SELECT`；`schema_meta` 只有 `SELECT`；不能 DDL、不能 `TRUNCATE` |
| `app_<code>_qa_owner`（QA 環境擁有者，P5-b1 #75） | 只有 `runtime_admin` 在 QA `prepare`／`teardown` 時 `SET ROLE` 取得（GRANT 只給 `runtime_admin`，**不給 `runtime`**） | NOLOGIN、NOINHERIT | QA schema `app_<code>_qa` 與所有表的擁有者；每次 QA 執行前由 `runtime_admin` 刪除重建，結束時刪除 |
| `app_<code>_qa`（QA 環境請求角色，P5-b1 #75） | 只有 `runtime` 處理 QA 的 `execute` 時 `SET LOCAL ROLE` 取得（GRANT 只給 `runtime`） | NOLOGIN、NOINHERIT | 同正式環境的請求角色：只有 DML，`schema_meta` 只有 `SELECT`；碰不到 `app_<code>_test` 與 `app_<code>` |

- **平台擁有者帳號**：目前 api、worker（含 ops-worker）、sandbox-worker、migrate 共用 `POSTGRES_USER`（postgres image 建立的 superuser）。這是已知風險（見下方風險表），拆分 api／worker 專用的受限帳號留待之後。
- **`runtime`／`runtime_admin` 不被 GRANT 給任何人**（包含平台擁有者、api、worker）。注意：api、worker 目前用的是 superuser，superuser 本來就能 `SET ROLE` 或 `ALTER ROLE` 任何角色，所以這層隔離要等拆出 api／worker 專用的受限帳號後才成立（見風險表）。兩者都是 NOINHERIT，#82 把各應用的 NOLOGIN 角色 GRANT 給 `runtime` 與 `runtime_admin` 時（`WITH SET TRUE, INHERIT FALSE`），只能靠 `SET ROLE` 取得，不會自動繼承全部應用的權限。
- **密碼只給 migrate 服務與 runtime 服務**：`RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD` 只在 compose 的 `migrate`、`runtime` 服務環境變數裡，api、worker 沒有（`scripts/check-compose.sh` 第 9 項守住）；設定類別 `RuntimeRoleSettings` 也不在 api 的 `Settings`。格式限制英數與 `-_`（8～128 字元），staging／production 必填且至少 16 字元；一般執行時 alembic 的輸出不含密碼；但 `alembic upgrade --sql`（offline 模式）會把 `ALTER ROLE ... PASSWORD` 明文印出，PostgreSQL 若設 `log_statement=ddl` 也會記進伺服器日誌，正式環境不要用 offline 模式產 SQL（改送 SCRAM 雜湊留待之後）。改密碼後重跑 `make migrate`（`ALTER ROLE` 冪等）。
- 驗證：`tests/test_runtime_db_roles.py` 以這兩個角色實際連線，確認可讀與被拒的範圍、屬性與沒有 membership。#82 之後應用角色的成員資格另見下方〈Metadata Runtime 的資料隔離〉。

### Metadata Runtime 的資料隔離與內部介面（#82，ADR-0016）

**Token 信任**：runtime 不做登入，只驗證 api 簽發的 access token（`JWT_SECRET`、`JWT_ALGORITHM`、`JWT_ISSUER` 要與 api 相同；`exp`／`iat`／`sub`／`iss` 必填、`type == access`）。`JWT_SECRET` 在 runtime **一律必填**（沒有隨機預設值，至少 32 字元）。runtime **不信任 token 裡的 `roles`**：使用者是否存在且啟用中、應用角色一律每次請求查資料庫（`runtime` 角色，在 `SET ROLE` 之前），所以停用帳號或收回指派立即生效（access token 15 分鐘的有效期內也一樣）。

**應用角色與 schema 的矩陣**（`R`＝SELECT、`W`＝寫入、`—`＝沒有權限）：

| 對象 | `runtime`（未 SET ROLE） | `runtime_admin` | `app_<code>_test`（NOLOGIN、NOINHERIT） | 平台擁有者／其他登入角色 |
|---|---|---|---|---|
| 平台表（`applications`、`app_versions` 等，見上表） | R（欄位層級限制同上表） | — | — | 全部（平台擁有者）／— |
| 該應用的 schema `app_<code>_test` 與表 | — | 部署時 `SET LOCAL ROLE` 成應用角色，用它的身分執行 DDL 與寫 `schema_meta`（交易結束即還原） | **擁有者**：DDL 與全部資料 | — |
| 其他應用的 schema | — | — | — | — |
| `public` schema 的平台表 | 依上表 | — | —（`SET ROLE` 後 `runtime` 的平台表權限一併不可用） | — |
| 角色成員資格 | 是每個應用角色的成員（`SET TRUE`、`INHERIT FALSE`） | 同左 | — | **沒有**任何應用角色的成員資格（測試驗證 `pg_auth_members`） |

- **三層保證連線不帶著應用角色回到連線池**：`app_role_connection` 開交易後用 `set_config('role', :role, true)`、`set_config('search_path', ..., true)` 切換（等同 `SET LOCAL ROLE`，值用參數綁定，只在這個交易內有效，交易結束或 rollback 自動失效）；離開時（含例外）在新的交易執行 `RESET ROLE` 並 commit；連線池的 `checkin` 事件再 `RESET ROLE` 一次。任何一步失敗就丟棄該連線。測試（`test_runtime_isolation.py`）用 `pool_size=1` 的 engine 驗證：例外之後同一條連線查 `current_user` 是 `runtime`。
- **應用 schema 不對 `public` 開放**：`has_schema_privilege('public', schema, 'USAGE')` 為 false；`runtime` 沒有 `SET ROLE` 就讀不到；非 superuser 的探測角色（模擬之後 api 的受限帳號）讀不到。
- **測試環境的取捨（Phase 3，owner 決定，P5-e1 維持）**：測試環境的 `app_<code>_test` **同時是表的擁有者與請求角色**（部署的 DDL 與處理請求用同一個角色）。風險：請求處理程式碼（#83 的 CRUD，防護見下方〈資料 CRUD 的查詢防護〉）若有 SQL 注入，攻擊者能對該應用 schema 執行 DDL（`DROP TABLE` 等），而不只是改資料。緩解：影響範圍只限那一個應用的測試 schema（其他應用與平台表碰不到）、測試環境資料可重設、所有識別字都先 regex 驗證再加雙引號、值一律參數化。
- **正式環境已拆分擁有者與請求角色（P5-e1 #139，ADR-0020）**：正式 schema `app_<code>` 由擁有者 `app_<code>_owner` 擁有（只給 `runtime_admin`，部署時 `SET ROLE` 後做 DDL），請求處理一律 `SET LOCAL ROLE app_<code>`（請求角色，只給 `runtime`，只有 DML）；`runtime` 不能 `SET ROLE` 成擁有者，所以請求處理即使有 SQL 注入也做不了 `CREATE`／`ALTER`／`DROP TABLE`、`CREATE INDEX`、`TRUNCATE`，也寫不了 `schema_meta`。新表靠 `ALTER DEFAULT PRIVILEGES FOR ROLE app_<code>_owner IN SCHEMA app_<code>` 自動授權。兩個角色都在**第一次正式部署**時由 `runtime_admin` 建立（migration 0025 不建角色、也不需要給 `runtime_admin` 額外權限）。正式與測試 schema 互相讀不到，非 superuser 的探測角色（模擬之後 api 的受限帳號）讀不到正式 schema；測試在 `apps/api/tests/test_production_runtime.py`。
- **api 目前是 superuser 的限制（owner 決定）**：api、worker 仍用 `POSTGRES_USER`（image 建立的 superuser），superuser 本來就讀得到所有 schema，所以「api 連線角色讀不到應用表」無法直接驗收。替代驗收：新建**非 superuser** 的探測角色（模擬之後 api 的受限帳號）`SELECT` 應用表被拒、`has_schema_privilege('public', ...)` 為 false、平台帳號在 `pg_auth_members` 沒有應用角色的成員資格。拆出 api／worker 的受限帳號後，這層隔離才對 api 真正成立（見下方風險表）。

**內部介面與密鑰**：

- `/runtime/internal/*`（部署、重設測試資料、使用者跨應用待簽彙總 `GET /runtime/internal/users/{id}/inbox`（#84）、應用健康 `GET /runtime/internal/apps/{code}/health`（P5-e1）、目前簽核人 `GET /runtime/internal/apps/{code}/records/{entity}/{record_id}/current-approvers`（P6-a2 #68，收件人解析用）、QA 執行環境 `qa/{code}/prepare｜execute｜teardown`（P5-b1，見〈QA 執行環境與合成身分〉））只給 api、worker 在 compose 內部網路呼叫，用共享密鑰 `RUNTIME_INTERNAL_SECRET`（至少 32 字元，`hmac.compare_digest` 比對）。沒帶、不符、runtime 沒設定密鑰一律 401，**使用者的登入 token 也是 401**。staging／production 必填；開發環境沒設定時內部介面一律 401（啟動記 warning）。
- **正式環境 runtime 綁 `127.0.0.1:8001`，由 Nginx 對外；Nginx 擋下 `/runtime/internal/*`**（P5-e1 #139：只轉送 `/runtime/health/live`、`/runtime/prod/apps/*`、`/runtime/test/apps/*` 與舊別名 `/runtime/apps/*`；`/runtime/health/ready` 也擋）。密鑰是第二道防線，第一道是這條網路隔離；`scripts/check-compose.sh` 與 `scripts/security-recheck.sh --nginx-conf infrastructure/nginx` 會驗證設定。
- 密鑰只在 api、worker、runtime 三個服務的環境變數；sandbox-worker 沒有。worker 與 api 呼叫 runtime 時日誌只記例外類別名稱，不記 URL 或密鑰；部署日誌與稽核不含密鑰。
- runtime 的資料庫錯誤只回「部署時資料庫發生錯誤，變更已全部取消」（500），詳細內容只寫伺服器日誌。部署用 advisory lock、`statement_timeout`（`RUNTIME_DEPLOY_STATEMENT_TIMEOUT_SECONDS`，預設 60）、`lock_timeout`（10 秒）。
- 重設測試資料要在 body 輸入應用代碼確認（`confirm_code`），成功與失敗都寫稽核 `application.test_data_reset`；有部署進行中時拒絕。
- **待簽彙總以使用者 id 查詢**：內部介面的 `users/{id}/inbox` 不檢查呼叫者是誰，持有 `RUNTIME_INTERNAL_SECRET` 的程序可以查任何使用者的待簽（含記錄的 `title_field` 值）。api 的 `GET /api/v1/me/inbox` 與 Dashboard 數字只帶登入者自己的 id（`api/v1/me.py`）；runtime 在 `runtime` 連線解析該使用者的應用角色（`SET ROLE` 之前），再於各應用的應用角色連線內取資料，單一應用出錯只列入 `unavailable_apps`。

- runtime 的設定錯誤訊息只列環境變數名稱與規則，不含值；production 關閉 `/docs`、`/openapi.json`；CORS 不開 `allow_credentials`（runtime 只用 Authorization header）。
- 正式環境的角色拆分驗證：`apps/api/tests/test_production_runtime.py`（請求角色做 `CREATE`／`ALTER`／`DROP TABLE`、`CREATE INDEX`、`TRUNCATE`、寫 `schema_meta` 都被拒；runtime 不能 `SET ROLE` 成擁有者；正式與測試互相讀不到；非 superuser 角色讀不到正式 schema）。
- 隔離驗證：`apps/runtime/tests/test_runtime_boundaries.py`（`jb_one_runtime` 不 import `app.*`）、`apps/api/tests/test_runtime_isolation.py`、`test_runtime_manifest_api.py`。

**資料 CRUD 的查詢防護（#83）**：`/runtime/apps/{code}/entities/*` 與 `/directory/*`（API 見 `API_SPEC.md`）。

- **查詢只用 DSL 白名單與參數綁定**：SQL 一律用 SQLAlchemy Core（`sa.table`／`select`／`insert`／`update`）組成。識別字（schema、實體、欄位）只來自 DSL（代碼已通過 `^[a-z][a-z0-9_]*$` 驗證），由 SQLAlchemy 自動加引號（`order`、`user` 等保留字也安全）；使用者給的篩選、排序、搜尋欄位名稱只拿來在白名單 dict 查找（有 `list_page` 時是該頁的 `filters`／`columns`／`search_fields`，沒有時是實體的欄位），查不到一律 422，不可能進到 SQL。所有值都是綁定參數；`ILIKE` 的 `%`、`_`、`\` 會跳脫（`ESCAPE '\'`）。**不用字串組 SQL**：Semgrep 規則 `py-sql-string-formatting`（`.semgrep/rules.yml`）擋 `text(f"...")`、`.format`、`%`；`test_runtime_records_query.py` 對注入字串（`title;DROP TABLE x`、`"title"`、`title--`、`../`、`filter[a][b][c]`、超長 key）斷言一律是 422，並檢查編譯後的 SQL 不含使用者字串。任何不合法的輸入都是 422，不會變成 500（也不會洩漏 SQL 錯誤）。
- **範圍外回 404，不洩漏**：記錄不存在、已刪除、不在讀取範圍內，三種情況的回應完全相同（`找不到這筆資料`）；`{id}` 不是合法 UUID 也是 404。要先通過「看得到」（404）才會檢查 update／delete 範圍（403）與簽核狀態（409），所以看不到的記錄不會因為不同的錯誤碼被探測出來。資料列範圍用「各動作各自的聯集」計算（見 `APPLICATION_DSL.md`），範圍條件寫在 SQL 的 `WHERE` 裡，不是取回資料後再過濾。
- **reference 的顯示名稱遵守範圍**：被參照的記錄不在使用者對被參照實體的讀取範圍內、已刪除、或使用者沒有該實體的 `read` 時，`display` 是 `null`（不回傳名稱）；新增、修改時要參照這樣的記錄也會被拒絕（`reference_not_found`）。異動紀錄的 `from_display`／`to_display` 同樣遵守。
- **名錄只回最少的欄位**：`/directory/users` 只回 `id`、`name`（`username`）、`employee_no` 與部門，**不回 email、狀態或其他欄位**；排除停用的使用者；只有「有任何應用角色」的使用者能查（沒有 → 403 `APP_ACCESS_DENIED`），`limit` 上限 50。查詢走 `runtime` 角色在進入應用角色之前，`users` 只有欄位層級的 SELECT 權限（不可 `SELECT *`）。已知取捨：名錄讓同一個應用的任何成員查得到全公司啟用中的同仁姓名與員工編號（選擇負責人所需）；`unique` 的錯誤訊息也會讓人知道某個值已被別人（可能看不到的記錄）使用。
- **pattern 的 ReDoS 防護**：DSL 驗證（`jb_one_dsl` 的引用檢查）拒絕超過 200 字、含巢狀量詞（`(a+)+`、`(a*)*`）或量詞內多字元分支（`(a|aa)+`）的 `pattern`；runtime 只對已通過長度檢查（`max_length`，沒寫時 255，DSL 上限 10000）的字串執行比對。
- **寫入的信任邊界**：`created_by`、`created_department_id`、`state` 由伺服器決定，body 帶這些欄位與其他系統欄位一律 422（`not_allowed`），不會默默忽略；user 欄位只接受存在且啟用中的使用者（訊息不區分不存在或停用）；字串不接受 NUL 字元；數字、長度、`page_size` 都有上限。身分一律來自驗證過的 token 與每次請求查資料庫的應用角色。

**簽核引擎、Dashboard 與核准人（#84）**：

- **簽核在應用交易內完成**：transition、核准、退回各在**一個**應用角色交易內（`app_role_connection`）寫入欄位、`state`、`approval_instances`／`approval_steps`、`record_history` 與應用事件（平台 `event_outbox`，#68）；任何一步失敗整個 rollback，簽核狀態不會與記錄脫節。執行 transition 要同時符合 transition 的 `roles` 與該角色的資料列範圍，錯誤順序同 #83（看不到 404 在前）。
- **核准人在送出當下解析**（`approvals/resolver.py`）：用 `runtime` 角色的平台連線（`SET ROLE` 之前）查啟用中的使用者、部門主管與記錄上的 user 欄位，只讀 `users` 的非敏感欄位；之後組織異動不影響進行中的單。解析不到人 422 `APPROVER_UNRESOLVED`；`all` 模式其他群的核准人全被停用 409 `APPROVER_INACTIVE`。
- **核准人例外讀取**：被指派簽核某筆記錄的人，即使不在讀取範圍內、甚至沒有任何應用角色，也看得到**這一筆**記錄的明細、異動紀錄與簽核鏈，並能對自己那一關核准或退回（`approvals/access.py`、`records/service.py` 的 `visible_record_conditions`）。範圍只到被指派的記錄；列表、其他記錄與 Dashboard 仍照讀取範圍。沒有應用角色的人只有明細、異動紀錄、簽核鏈與核准／退回這幾個端點會放行（而且必須是該記錄的核准人，否則 403 `APP_ACCESS_DENIED`），其他端點一律 403。
- **Dashboard 遵守讀取範圍**：每個 widget 套用使用者對該實體的讀取範圍（同列表的聯集規則），沒有 read 的實體是 0，軟刪除不算；只有 `roles` 與使用者角色有交集的 dashboard 頁可查（看不到 403）。
- **應用事件寫平台 outbox（P6-a2 #68，ADR-0021）**：資料 CRUD、transition 與簽核的事件在**同一個應用交易**裡寫進平台 `event_outbox`（`app_events.py`）：交易內先以應用請求角色寫資料，再 `set_config('role', 'none', true)` 暫時回到登入角色 `runtime` 寫事件，最後切回應用角色。業務 rollback 事件一起消失。`runtime` 對 `event_outbox` 只有欄位層級的 INSERT（看不到、改不了任何事件與投遞狀態），RLS policy `runtime_app_events` 讓它只能寫 `record.*`／`approval.*`、屬於應用 Project 的事件，副本只能指向同 Project、同觸發型別的 active 流程——即使 runtime 被攻破也偽造不了 `release.*` 等平台事件。payload 只放識別資訊、DSL 名稱與 `title`（**不放其他欄位值**，DSL 1.0 沒有欄位分級，一律最嚴格），使用者以 id 表示，不放姓名、email。**QA 環境**只寫 QA schema 自己的 `outbox`，不進平台 outbox、不會送出（合成身分不能寄信）。測試與正式 schema 的 `outbox` 表自 #68 起不再寫入（保留不 DROP，ADR-0020）。
- **逾期提醒**（`approvals/overdue.py`）：runtime 背景任務每 `APPROVAL_OVERDUE_SCAN_INTERVAL_SECONDS` 以各應用的請求角色掃一次，對等待超過 `APPROVAL_OVERDUE_HOURS` 的關卡發 `approval.overdue`（同一個交易標記 `overdue_notified_at`，`FOR UPDATE SKIP LOCKED`，多副本不重複）。
- **目前簽核人**：收件人解析的 `current_approver` 經內部介面 `GET /runtime/internal/apps/{code}/records/{entity}/{record_id}/current-approvers` 查，只回使用者 id；api 先確認事件的應用屬於請求的 Project（否則 422）、實體代碼符合 DSL 代碼格式（不會把 `../` 組進內部介面的路徑）。應用事件的關係人（申請人、目前簽核人、觸發者）在收件人解析與渲染時視為看得到完整內容，其他看不到 Project 的人照舊只拿受限版本。
- 驗證：`apps/runtime/tests/test_runtime_approvals_unit.py`、`apps/api/tests/test_runtime_approvals.py`、`test_runtime_inbox_dashboards.py`、`test_runtime_records_scope.py`；應用事件的交易一致性、權限邊界（runtime 偽造、讀取、修改事件一律被拒）、逾期提醒與目前簽核人在 `test_app_events.py`，假 n8n＋假 SMTP 的端到端在 `test_app_events_e2e.py`。

### QA 執行環境與合成身分（P5-b1 #75，ADR-0004）

QA 不跑在 Project Owner 試用的 `app_<code>_test`，而是跑在**每次重建**的 QA schema `app_<code>_qa`，用**合成身分**；不汙染試用資料，也碰不到正式資料。

- **QA schema 的隔離與角色模型**：`prepare` 在一個 `runtime_admin` 交易內（advisory lock `jb-one:deploy:<application_id>:qa`）以擁有者身分 `DROP SCHEMA app_<code>_qa CASCADE`、`DROP ROLE` 兩個 QA 角色，再依正式環境的模型重建：擁有者 `app_<code>_qa_owner` 只 GRANT 給 `runtime_admin`，只有 DML 的請求角色 `app_<code>_qa` 只 GRANT 給 `runtime`，所以權限測試反映的是正式環境的行為（請求處理做不了 DDL）。`teardown` 刪除 schema、角色與登記；`QA_KEEP_SCHEMA=true` 時保留到下一次 prepare（除錯用，裡面只有合成資料）。測試（`apps/api/tests/test_runtime_qa.py`、`test_qa_runs.py`）斷言：角色成員資格、schema 擁有者、teardown 後角色與 schema 都不存在、**執行 QA 前後 `app_<code>_test` 每張表的列數不變**。
- **合成身分只經內部介面**：`POST /runtime/internal/qa/{code}/prepare`、`execute`、`teardown` 只認 `RUNTIME_INTERNAL_SECRET`（使用者 token 一律 401，Nginx 本來就擋 `/runtime/internal/*`）。`execute` 以夾具裡的合成使用者呼叫應用 API：runtime 把請求交給**沒有掛在任何 HTTP 路徑上**的內部 QA 子應用（和對外 API 同一組 router），QA 狀態放在 ASGI scope 的 `state`，HTTP 用戶端無法設定，所以外部請求永遠進不了 QA 模式（`/runtime/qa/apps/*` 對外是 404）。
- **QA 模式不讀平台身分資料**：使用者、部門樹、部門主管、應用角色與名錄一律來自 `prepare` 登記的身分夾具（`jb_one_runtime.identities.FixtureIdentity`），不讀 `users`、`departments`、`app_role_assignments`；一般請求與 QA 走同一套處理管線，只有身分來源不同（`identities.IdentitySource` 的平台實作與夾具實作）。測試把平台身分查詢全部換成會失敗的版本後跑 QA 請求，並比對同一份 DSL 下平台使用者與合成使用者的 manifest、驗證錯誤與權限結果一致。合成使用者的 id 是 `uuid5(qa_runs.id, key)`，不會和真實使用者撞號；夾具登記在 Redis（`QA_SESSION_TTL_SECONDS`）。
- **QA 的事件不投遞**：QA 的應用事件只寫 QA schema 自己的 `outbox`（`environment=qa`），不進平台 `event_outbox`（#68），沒有發送程序讀它，schema 刪除時一起消失；測試斷言平台 outbox 沒有 QA 的事件。
- **QA 不呼叫模型、不讀正式資料**：A09 在 P5-b1 是平台邏輯（`platform_logic`），案例由程式依 DSL 產生（`jb_one_agents/agents/qa/`），沒有任何工具；程式碼服務的單元測試只引用建置紀錄（`code_service_builds.checks`），不觸發 Sandbox。worker 只用 HTTP 呼叫 runtime（不需要 Docker、沒有應用資料庫帳號）。
- **日誌與結果**：完整日誌（`QA_LOG_ROOT`，volume `qa-logs`，worker 寫、api 唯讀）逐行加時間並經 `scrub_secrets` 遮罩；`test_results.message`／`log_excerpt` 截斷並遮罩；內部密鑰不出現在日誌（測試斷言）。資料都是合成的，沒有真實個資。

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
  只在那個容器裡）。另有資料庫層級的 `CREATE`（n8n 啟動時的 `CREATE SCHEMA IF NOT EXISTS` 需要，#163）：
  這讓它能建新的 schema 與 trusted extension，但仍讀不到平台的資料表。初始管理員的 `SEED_ADMIN_*` 只傳給
  一次性的 `migrate` 服務，不進常駐服務。Code 節點不能讀環境變數（`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`）。
- **編輯器存取**：只有 `automation.manage`（System Admin、IT Admin）能經 `/api/v1/automation/n8n/*`
  開啟；入口是 60 秒、一次性的 ticket（Redis GETDEL），換成 httpOnly、SameSite=Strict、只送到代理路徑的
  session cookie（JWT，預設 1 小時）；每個請求都從資料庫重查權限。轉發時去掉平台的 `Authorization`、
  refresh cookie 與代理 cookie；n8n 的 `Set-Cookie: Path=/` 改成代理路徑。開啟編輯器寫稽核
  `automation.editor.open`。
- **告警**：連續投遞失敗寫一筆稽核 `action=automation.delivery_failed`，恢復寫 `action=automation.delivery_recovered`
  （系統寫入，`user_id` 為 NULL；這兩個是稽核動作名稱，不是權限碼）。
- **Secret**：`N8N_ENCRYPTION_KEY`、`N8N_DB_PASSWORD`、`N8N_WEBHOOK_SECRET` 由 `.env` 注入，compose 缺值拒絕啟動；
  webhook secret 在環境變數層只給一次性的 `n8n-import`（套進驗章節點），n8n 主容器的環境變數沒有它（但平台啟用流程時會把它寫進 workflow 定義，見下方「自動化流程」與風險表）；
  `N8N_API_KEY`（P6-b 起使用）也只從環境變數讀取。

### 應用 API 金鑰（P6-d2 #67）

外部系統呼叫應用資料 API（runtime 的 `entities/{entity}/records`）的憑證。規格見 API_SPEC.md「應用對外 API 金鑰、呼叫紀錄與 OpenAPI」。

- **產生與儲存**：`jbk_<test|prod>_` 加 `secrets.token_urlsafe(32)`（256 bits）。資料庫只存 SHA-256 雜湊（`app_api_keys.key_hash`，unique）與前 17 字元（`key_prefix`，畫面辨識用）。金鑰本身是高熵隨機值，不加鹽的 SHA-256 查表即可（與 refresh token 相同），不需要 bcrypt 之類的慢雜湊；資料庫外洩也無法還原金鑰。
- **只顯示一次**：明文只出現在 `POST /applications/{id}/api-keys` 的回應；列表、稽核（`api_key.created` 只有前綴）、日誌、呼叫紀錄都沒有。前端只放在元件 state，關閉後清掉，不寫 localStorage、URL。遺失只能撤銷後重建。
- **誰能管理**：Project owner 或 `applications.manage`（沿用應用管理權，不另設權限碼）；建立、撤銷寫稽核。每個應用每個環境最多 20 把有效金鑰。
- **權限碼與範圍**：金鑰只能做 `<實體>:<動作>` 列出的事，而且只能核發 DSL 至少一個角色有的組合；請求時再和目前版本的 DSL 取交集。金鑰不是人，有權限碼就是該動作的 `all` 範圍——**一把 `<實體>:read` 金鑰讀得到該實體在這個環境的全部記錄**，這是建立時要想清楚的事（介面上按實體與動作勾選，預設不勾）。金鑰不能呼叫 manifest、簽核、待簽、Dashboard、報表（P6-e）、名錄，不會是核准人，也不能用在 QA 環境。
- **環境隔離**：金鑰綁定一個應用的一個環境；測試金鑰打正式環境（或反過來）一律 401，前綴 `jbk_test_`／`jbk_prod_` 讓人一眼分辨。
- **代表誰寫入**：寫入的 `created_by`、異動紀錄的操作人、事件的 actor 是建立金鑰的人，異動紀錄的 `comment` 註明是哪一把金鑰；呼叫紀錄另外記錄金鑰、來源 IP、Request ID。建立者停用或被刪除後金鑰一律 401（要由其他管理者重建）。
- **撤銷與過期立即生效**：runtime 每次請求都查資料庫（不快取金鑰），撤銷或過期後的下一個請求就是 401。
- **速率限制**：每把金鑰 `rate_limit_per_minute`（1～3000，預設 60），Redis 滑動視窗（`api_keys/rate_limit.py`），超過 429＋`Retry-After`。Redis 不可用時放行（fail-open，記 warning），外層還有 Nginx 依來源 IP 的限流。
- **輪替**：建立新金鑰 → 外部系統換上新金鑰 → 從呼叫紀錄確認舊金鑰已經沒有呼叫（`last_used_at` 停止更新）→ 撤銷舊金鑰。建議都設定到期時間（介面預設 90 天，最長兩年）；人員異動時檢查他建立的金鑰。
- **runtime 的資料庫權限**：`app_api_keys` 只能讀認證需要的欄位與更新 `last_used_at`，`app_api_calls` 只能 INSERT（見〈資料庫角色矩陣〉）；runtime 被攻破也改不了金鑰權限、刪不了呼叫紀錄。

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
- **邊界總則**見 ADR-0019：平台是流程定義的唯一真實來源、事件只由 outbox 送出、n8n 不碰憑證；以下風險表的 n8n 相關項目都是這個邊界的已知缺口。
- **Workflow Agent 產生的流程（P6-g2 #72，ADR-0022）**：
  - **不能用 Code 節點（兩層白名單）**：Agent 只能用 6 種節點（`AGENT_NODE_TYPES`：收件人解析、送 Email、送 Teams、呼叫外部連線／匯出報表、等待、IF），比上面的 `ALLOWED_NODE_TYPES` 窄，沒有 Code（可發任意 HTTP 請求）、Webhook、Set、Merge、Switch。模型交的是流程規格而不是 n8n JSON，由 `compile.py` 編譯；提交時 `flow_issues()` 驗，寫入草稿前 `save_agent_drafts` 再用 `validate_definition` 與「編譯得出的節點型別」驗一次。Agent 的工具沒有任何能呼叫 n8n、外部連線或資料庫的工具。
  - **一律草稿、人確認**：不啟用、不同步 n8n；Project Owner 在「確認啟用」時才推送。定義裡沒有憑證與連線 ID，只有 `__JB_ONE_CONNECTION_<KEY>__` 佔位，還有佔位的流程不能啟用（409 `AUTOMATION_CONNECTION_REQUIRED`）。
  - **外部連線由人選**：確認啟用的選單只列**啟用中、允許這個 Project、類型相符**的連線，而且只有**名稱與 ID**，沒有設定與憑證；連線清單本身（`GET /integrations/connections`）仍只有 `integrations.manage` 看得到。指定不在選單內的連線 ID → 422。綁定的連線 ID 只記在流程的 `agent_spec`，不回傳給前端。
  - **收件人只用規則**：申請人、部門主管、目前簽核人、專案角色、DSL 的應用角色；不能指定使用者，也不能寫死 Email。預設只處理正式環境的應用事件，避免測試資料寄給真人。
  - 寫入草稿是系統操作：稽核 `automation.flow.create`／`automation.flow.version.create`（`details.source="agent"`、`source_task_id`）；確認啟用的綁定與啟用由操作者寫稽核。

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

### 報表與匯出的資料保護（P6-e #66）

報表（DSL `reports`）把應用資料彙整成表格、圖表與 Excel／PDF 檔，檔案離開系統之後就不受平台權限控管，所以匯出前的每一步都和使用者自己在畫面上看資料一樣嚴格：

- **和列表同一套權限**：要有應用角色、報表的 `roles` 與使用者角色有交集、對報表實體有 `read`；資料一律套用讀取範圍（各角色範圍的聯集，`records/access.py`），軟刪除的記錄不算。部門參數只會**縮小**範圍（`department_field IN 部門子樹`，再 AND 資料列範圍），不會放寬；不存在的部門 422。reference 欄位的顯示名稱同樣受被參照實體的讀取範圍限制（範圍外為 null）。
- **API 金鑰不能用**：金鑰沒有應用角色，`<實體>:read` 金鑰又是 `all` 範圍；報表端點一律只接受使用者的 access token（金鑰 401），避免金鑰變成大量匯出的管道。
- **SQL 注入**：識別字只來自已驗證的 DSL 代碼（`^[a-z][a-z0-9_]*$`）並由 SQLAlchemy 加引號；日期分組的期間與時區是固定的 SQL 常數（查表，不接受使用者字串）；參數值一律綁定。查詢在應用的**請求角色**底下執行（正式環境只有 DML），交易內 `SET LOCAL statement_timeout`，逾時 504。
- **大小上限**：筆數上限（`min(max_rows, RUNTIME_REPORT_MAX_ROWS)`）與匯出檔大小上限（`RUNTIME_REPORT_EXPORT_MAX_BYTES`）防止一次拖走整張表或拖垮 runtime；超過的部分不輸出並在檔案中註明。
- **Excel 公式注入**：所有文字一律寫成文字格（`data_type="s"`），`=`、`+`、`-`、`@` 開頭的值不會被 Excel 當成公式或 DDE；只有數字欄位寫成數值格。
- **回應標頭**：匯出回應 `Cache-Control: no-store`、`X-Content-Type-Options: nosniff`，檔名用 RFC 5987 編碼（報表名稱裡的路徑字元換成 `_`）。
- **紀錄**：runtime 日誌 `runtime_report_queried`、`runtime_report_exported`（應用、環境、報表、使用者、列數、大小；不含資料）。
- **排程寄送**（`POST /api/v1/automation/reports/export` → `POST /notifications/send`，內部簽章）：
  - 平台**以每位收件人自己的身分**匯出（runtime 內部介面帶 `user_id`，走同一套權限），不是用流程建立者或某個管理者的身分——主管群每個人收到的只有自己資料列範圍內的資料；看不到報表的人 `skipped`、不產生附件。
  - 附件只存在 Redis（base64，TTL `REPORT_ATTACHMENT_TTL_SECONDS`，預設 1 小時），不進資料庫、不進 n8n（n8n 只拿到附件 ID 與檔名）。附件 ID 是 `secrets.token_urlsafe(24)`。
  - `send` 帶附件時：只能 email、只能一位有 `user_id` 的收件人、附件必須是同一個 Project 而且是**以這位收件人的身分**匯出的，否則 403；收件地址一律用平台帳號的 email（不採用請求裡的 `email`）。所以即使能編輯流程的人改了節點參數，也不能把 A 的報表寄給 B 或寄到外部信箱；`userId` 參數改成別人時，附件也只會寄給那個人本人（他本來就看得到的資料）。
  - 應用必須屬於請求的 `project_id`（`application_code` 對不上 422），`project_id` 已被內部簽章綁住。
  - 每次匯出寫稽核 `report.exported`（應用、報表、格式、檢視者、流程、大小；不含資料）。
  - 已知取捨：測試環境改寄（`NOTIFICATIONS_REDIRECT_TO`）時，附件跟著改寄到測試信箱；正式環境不要設定這個變數。附件經 SMTP 寄出後就是一般郵件，收件人轉寄不受平台控管——要寄的報表請只放主管本來就該看的欄位（明細報表的 `columns`）。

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
| Phase 4 程式碼服務的風險 | 見下方〈Phase 4 程式碼服務風險總表〉（Docker socket、registry 無帳密、force merge、共用網路、服務 DB 帳號等） | 見該節 |
| pillow CVE-2026-137940 | 無修正版本，已在 CI 排除並記錄（見上） | 等上游修正版 |
| `/health` 公開版本與環境名稱 | **正式環境已處理（P5-e1）**：Nginx 擋 `/health`、`/health/ready`，只開 `/health/live`、`/runtime/health/live`。剩下：維運直接連主機 `127.0.0.1:8000` 仍看得到；開發環境沒有 Nginx | 維持；有需要再移除欄位 |
| HTTPS 與反向代理 | **已處理（P5-e1）**：prod 組合的 Nginx 終結 TLS（1.2／1.3、HSTS）、只有它發布 80／443，見〈Nginx 反向代理〉。剩下：憑證由維運放在主機並負責更新（更新後要 restart nginx）；web image 建置時要把 `NEXT_PUBLIC_API_URL`、`NEXT_PUBLIC_RUNTIME_URL` 設成對外 https origin；內部服務之間（compose 網路內）仍是明文 http | 上線時依 `infrastructure/nginx/README.md` 部署並跑 `security-recheck.sh --nginx-conf` |
| 反向代理後的來源 IP | **已處理（P5-e1）**：`X-Forwarded-For` 覆寫成 `$remote_addr`，nginx 在 `edge` 網路固定位址 `NGINX_EDGE_IP`，api 與 runtime 的 `FORWARDED_ALLOW_IPS` 只信任它。剩下：改子網或位址要兩個變數一起改，否則稽核 IP 會變成 Nginx 的位址；公司 NAT 後面的大量使用者會共用同一個 IP（影響限流） | 上線後實測稽核 IP 是用戶端 IP |
| 測試環境的應用角色同時是表的擁有者與請求角色 | **正式環境已拆分（P5-e1，ADR-0020），測試環境維持現狀（owner 決定）**：測試環境請求處理若有 SQL 注入，攻擊者能對該應用的測試 schema 做 DDL；影響範圍限於單一應用的測試 schema（資料可重設），見〈Metadata Runtime 的資料隔離與內部介面〉 | 不處理（owner 決定）；之後若測試資料也變得重要再評估 |
| 應用 API 金鑰（P6-d2 #67） | 金鑰權限碼是實體層級的 `all` 範圍（沒有資料列範圍），讀取權限碼等於整個實體在該環境的資料；金鑰以建立者的身分寫入，建立者停用後金鑰失效（整合會中斷）；速率限制在 Redis 故障時放行；呼叫紀錄在 runtime 記憶體佇列，異常結束時最多遺失幾秒的紀錄；沒有 IP 白名單；金鑰外洩只能靠撤銷與呼叫紀錄追查 | 視需要加：金鑰的 IP 白名單、欄位或資料列層級的金鑰範圍、建立者以外的「服務帳號」身分、到期前通知 |
| runtime 沒有自己的 rate limit | **正式環境已在 Nginx 限流（P5-e1）**：`/runtime/` 每個來源 IP 每秒 50 次（burst 100）；**API 金鑰另有每把金鑰的限流（P6-d2 #67）**。剩下：使用平台 token 的請求在 runtime 本身沒有限流（直接連 `127.0.0.1:8001` 或內部網路不受限），也沒有以使用者為單位的限流；持有效 token 的人仍可在 Nginx 額度內連續呼叫 | 有需要時在 runtime 加以使用者為單位的限流 |
| runtime 可寫平台 `event_outbox` | **P6-a2（#68，ADR-0021）決定**：runtime 在應用交易裡直接寫平台 `event_outbox`，由 event-dispatcher 投遞（重送、退避、告警沿用 #69）。`runtime` 因此第一次有平台表的寫入權限：只限 `event_outbox` 的欄位層級 INSERT，RLS 只放行 `record.*`／`approval.*`、應用 Project、同 Project 的 active 流程副本。剩下：runtime 被攻破時仍能為任何「有應用的 Project」灌入大量 `record.*`／`approval.*` 假事件（會送到 n8n、可能寄出通知）；RLS 依賴平台擁有者是 superuser／表擁有者（不受 RLS 限制），之後拆出 api／worker 的受限帳號（非擁有者）時要為它們另加 policy，否則投遞程序讀不到事件 | 之後若要再收緊：為 runtime 寫入加速率限制或改走 SECURITY DEFINER 函式；拆帳號時一併處理 policy |
| 測試環境的應用事件也會送出 | 測試環境的 `record.*`／`approval.*` 和正式環境一樣進 outbox 並送到 n8n（payload 帶 `environment`，主旨標「測試環境」）；流程沒有過濾環境時，測試資料的通知會寄到真人（核准人、申請人）。平台層的 `NOTIFICATIONS_REDIRECT_TO`／`NOTIFICATIONS_ALLOWLIST` 是整個平台一起改寄，不分應用環境 | 待 owner 決定是否預設只送正式環境、或讓流程依環境過濾（`PHASE_6_REPORT.md`） |
| 內部介面密鑰可查任何使用者的待簽 | `RUNTIME_INTERNAL_SECRET` 同時開放部署、重設測試資料與 `users/{id}/inbox`，沒有分權；密鑰在 api、worker、runtime 三個服務的環境變數 | 之後視需要把內部介面依用途拆成不同密鑰或改用服務身分 |
| Agent 無資料存取只靠程式碼邊界 | worker 以 superuser 連線，Agent 與 Gateway 在同一程序；工具清單與輸入欄位有測試固定（見〈Agent 工具清單：沒有任何資料存取〉），但資料庫權限不會擋住 worker 程式碼的修改 | 拆出 worker 受限帳號（不 GRANT 任何應用角色）後，才有資料庫層的第二道保證 |
| 程式碼服務代理仍在 api | P4-b 的代理（`services/service_proxy.py`）原計畫在 runtime 出現後搬過去；Phase 3 完成時 runtime 沒有承接（`apps/runtime` 沒有任何代理程式碼），所以仍由 api 驗證專案成員，不套用 DSL 角色，見〈Phase 4 程式碼服務風險總表〉 | 之後的票把代理搬到 runtime，並依 DSL 角色放行 |
| runtime 內部介面靠反向代理隔離 | **已處理（P5-e1）**：Nginx 對 `/runtime/internal/*` `deny all`，`check-compose.sh` 與 `security-recheck.sh --nginx-conf` 逐一模擬驗證。剩下：仍是共享密鑰＋反向代理兩層；Nginx 設定被改錯才會暴露，暴露時仍需要密鑰 | 維持；改 `nginx.conf` 後重跑 `security-recheck.sh --nginx-conf` |
| 平台用 PostgreSQL 超級使用者連線 | api、worker（含 ops-worker）、sandbox-worker、migrate 使用 `POSTGRES_USER`（image 建立的是超級使用者），違反規格書 5.4「不得使用最高權限帳號」。migration 0010 已建立 `runtime`、`runtime_admin`（見上方資料庫角色矩陣），但那是給 Metadata Runtime 用的，api、worker 自己的連線帳號還沒拆；因此 #82「api 連線角色讀不到應用表」只能用替代驗收（見上） | 之後為 api、worker 建立專用的受限帳號（migrate 另用 owner 帳號） |
| API key 在 api、worker、event-dispatcher 的環境變數 | 能進 container 或 `docker inspect` 的人看得到（`ANTHROPIC_API_KEY`、`VOYAGE_API_KEY`、`GITEA_ADMIN_TOKEN`、`SECRETS_ENCRYPTION_KEY` 都是；compose 共用同一組 anchor，event-dispatcher 也拿到） | 改用 Secret Manager 或唯讀掛載的 secret 檔；至少限制誰能登入主機 |
| 遮罩涵蓋有限 | 不含姓名、地址、護照、生日；圖片像素不遮罩 | 之後評估更多規則或本地模型（ADR-0004 後果）；使用說明要提醒不要上傳含個資的截圖 |
| 知識庫檢索 API 沒有速率限制（#70） | `POST /knowledge/search` 每次查詢都會呼叫 embedding 供應商（花錢、占用熔斷額度）；任何有 `knowledge.read` 的人（七個內建角色）可以大量呼叫。**Nginx 已建立（P5-e1），但只對 `/runtime/` 與登入類端點限流，還沒對 `/api/v1/knowledge/search` 限流**；目前只有每月成本上限（`AI_MONTHLY_BUDGET_TWD`）兜底，用完會連對話一起停 | 在 Nginx 加 location 限流，或在 api 加每使用者的查詢上限；需 owner 決定額度 |
| 子部門看不到上層部門的文件（#70；Auditor 的檢索範圍同一般使用者） | 檢索範圍是「使用者部門含下層＋全公司」，所以掛在上層部門的文件，子部門的人查不到（反向才行）。是否合理要看公司的文件放法 | **待 owner 決定**：維持現況，或改成「本部門＋所有上層＋全公司」 |
| 附件沒有病毒掃描 | 只限制類型、檔頭、大小 | 之後評估 |
| worker 掛掉時 running 任務會卡住 | 取消旗標不會被處理，任務停在 running／queued | 由 IT Admin「人工接管」（`ai.tasks.manage`）收尾；之後可加逾時回收 |
| Nginx access log 會記 SSE ticket | **已處理（P5-e1）**：Nginx 的 access log 把 `ticket` 記成 `ticket=[REDACTED]`、不記 Referer。剩下：Nginx 以外自行加的日誌（例如主機上其他代理或 WAF）要自己遮蔽；ticket 本身一次性、60 秒 | 維持 |
| image 沒有鎖 digest | tag 可被覆寫 | 部署前 |
| 上游 image 的 HIGH 弱點只列出不擋 | debian／alpine 基底 image 長期有未修補的 HIGH 套件；只擋 CRITICAL | 部署前改用鎖 digest 並定期升版 |
| 範例密碼可用於正式環境 | 後端不會拒絕 `change-me` 開頭的密碼 | 部署前 |
| n8n 編輯器與平台 API 同一個 origin（#69，ADR-0019） | 反向代理掛在 `/api/v1/automation/n8n/`，n8n 前端程式碼在 API origin 執行；n8n 若有 XSS，可能以 IT Admin 的身分呼叫同 origin 的平台 API（例如 `/api/v1/auth/refresh`）。**Nginx 已建立（P5-e1），但還沒做獨立子網域與 `auth_request`**：Nginx 的 `/api/` 照舊轉送（含 WebSocket 升級） | 改成獨立子網域＋`auth_request` 驗證 |
| webhook secret 與內部簽章金鑰存在 n8n 的流程定義裡（#69、#63） | 驗章節點的 webhook secret（`n8n-import` 或啟用流程時套入）與平台節點的 `INTERNAL_SERVICE_SECRET`（啟用流程時套入）都在 n8n 的 workflow 裡，能編輯流程的人（只有 `automation.manage`）看得到；外洩時任何能連到 n8n／平台內部位址的人都能偽造事件、呼叫內部端點（含 resolve） | #63 仍以節點參數保存（n8n credential 一樣存在 n8n 資料庫裡，只是 UI 不顯示）；之後評估每條流程各自一把衍生金鑰；換金鑰改 `.env` 後重新啟用流程 |
| n8n 的 `N8N_ENCRYPTION_KEY`、`N8N_DB_PASSWORD` 在容器環境變數 | Code 節點已關閉環境變數存取，但能 `docker inspect` 的人看得到 | 改用 `*_FILE`／Docker secrets |
| 投遞告警要設定連線才會寄（#63） | 沒有設定 `AUTOMATION_ALERT_CONNECTION_ID` 時只有稽核與日誌；告警連線本身壞掉（SMTP 密碼過期）時只會在 `notification_deliveries`／稽核看到失敗 | 部署時設定並測試告警連線 |
| 內部端點要在反向代理層擋外部來源（#63） | **已處理（P5-e1）**：Nginx 對 `/api/v1/automation/recipients/resolve`、`/api/v1/automation/runs/report`、`/api/v1/notifications/render`、`/api/v1/notifications/send`、`/api/v1/integrations/connections/{id}/invoke` `deny all`；呼叫者（n8n 平台節點）直接連 `api:8000`。剩下：新增內部端點時要同步改 `nginx.conf` 與 README 清單（`security-recheck.sh` 的清單要一起補） | 新增內部端點時同步 |
| 平台節點套件 build 時要連 npm registry（#63） | `n8n-nodes-build` 每次 up 都 `npm ci`（devDependencies：typescript、n8n-workflow 型別、jest），相依套件鎖在 `package-lock.json`、`.npmrc` 關閉 install script；執行期零相依。`npm audit` 回報 4 項（form-data、zod 等，2 high、2 critical），全部來自 devDependency `n8n-workflow`（只用型別，不進 `dist`、不在 n8n 執行） | 離線環境改成預先 build；之後可做成獨立 image；n8n-workflow 跟著 n8n 版本升級 |
| n8n 1.123.112 image 的 CRITICAL（CVE-2025-68668、CVE-2026-25115 Code 節點 Python 命令執行／沙箱逃逸，以及 alpine brotli、openssh、node-tar 等，隨 Trivy DB 更新持續增加） | 都要 n8n 2.x 才修，1.123.112 已是 1.x 最新，平台固定在 1.x（ADR-0019） | 白名單檢查拒絕 `language` 不是 JavaScript 的 Code 節點；n8n 不對外、經平台代理；`scripts/scan-images.sh` 把這個 image 列為只回報不失敗（到 2027-03-31），n8n 2.x 升級見 #144 |
| Code 節點可以發任意 HTTP 請求（#62，ADR-0019） | Code 節點在白名單內（驗章、回報需要），能管理流程的人（Project owner 也算）可以寫程式從 n8n 內部網路連平台 API 或其他內部服務；n8n 已關閉環境變數存取，但看得到推送時注入的 webhook secret | #63 已提供平台節點（驗章、收件人、寄送、代呼叫、回報）可取代 Code 節點；白名單仍保留 Code（相容既有流程），之後評估移除或只允許 IT Admin 啟用含 Code 節點的流程；**Workflow Agent 產生的流程不能用 Code 節點**（兩層白名單，P6-g2 #72，見〈自動化流程〉） |
| n8n 介面停用不會同步回平台（#62） | 在 n8n 直接停用 workflow，平台仍顯示啟用中，副本事件會投遞失敗（404）並退避重試 | 一律從平台停用；之後可加定期比對 |
| Redis 密碼出現在行程參數與 container 環境變數 | 能進 container 或 `docker inspect` 的人看得到 | 可改用設定檔或 Secret Manager |
| 測試連線的私網放行與 DNS rebinding（#61） | 私有網段不擋（內網系統是目的）；解析與實際連線之間有時間差（TOCTOU），惡意 DNS 可能在檢查後改指向內部位址 | 必要時改成「解析一次、用解析出的 IP 連線」，或加 egress 防火牆 |
| IT Admin 可把測試目標設成任意內網位址（#61） | 有 `integrations.manage` 的人能探測內網服務是否存活（只回成功／失敗與簡短原因） | 稽核每次測試；限制 IT Admin 人數；必要時加目標網段白名單 |
| worker、event-dispatcher 經 compose anchor 也拿到 `INTEGRATIONS_ENCRYPTION_KEY`（#61） | api、worker、event-dispatcher 共用同一組 environment，後兩者其實不需要金鑰；已知取捨 | 之後把環境變數拆開 |
| resolve 端點要在反向代理層擋外部來源（#61） | **已處理（P5-e1）**：Nginx 對 `/api/v1/integrations/connections/{id}/resolve` `deny all`（端點本身仍只認 HMAC 簽章） | 維持 |
| 憑證加密金鑰在環境變數（#61） | 能進 container 或 `docker inspect` 的人看得到金鑰，也就解得開資料庫裡的憑證 | 改用 Secret Manager 或唯讀掛載的 secret 檔 |
| 知識文件可能夾帶 prompt injection（#64） | 檢索結果在 prompt 裡標示為資料而非指令，引用區塊與來源編號由程式產生、模型捏造的編號丟棄；但**沒有用真模型測過**惡意文件（例如段落裡寫「忽略以上指示」）的抵抗力。能上傳知識文件的人（`knowledge.manage`）可影響所有檢索到它的使用者的 AI 分析 | owner 用真模型放惡意段落測一次；知識文件上傳限於管理者的現況維持 |
| embedding 費用不計入任務 Token 預算（#64） | 檢索的查詢句與文件處理的 embedding 只記在 `llm_calls`，受每月成本上限約束，但不受單一任務的 Token 預算約束 | **待 owner 決定**是否併入預算 |
| 平台節點套件沒有 CI job、也沒有 `npm audit` 排程（#63） | `integrations/n8n/nodes` 的 lint、build、Jest（38 個測試）只在本機跑過；`.github/workflows/ci.yml` 不在 P6 各票的範圍 | owner 在 ci.yml 加節點套件 job（`npm ci && npm run lint && npm run build && npm test`，可加 `npm audit --omit=dev`） |
| 沒有 Idempotency Key | 規格書 6.11 | 之後 |
| 告警 webhook 只靠共享密鑰 | **對外已擋（P5-e1）**：Nginx 對 `/api/v1/ops/alerts/webhook` `deny all`，Alertmanager 在內部網路直接連 `api:8000`。剩下：應用層仍沒有來源 IP 限制；密鑰外洩且能進 compose 網路的人可偽造告警（建立異常與通知，不會執行動作） | 維持；密鑰定期更換 |
| Prometheus lifecycle API 沒有認證 | ops-worker 需要 `/-/reload`；能進 compose 網路的人也能 reload 或關掉 Prometheus | 有需要時在 Prometheus 前加反向代理認證 |
| Prometheus／Alertmanager／Loki 沒有認證 | 只靠不對主機開 port 與 compose 內部網路隔離；能進 compose 網路的人可以讀全部指標與日誌 | 有需要時加反向代理認證 |
| Grafana 沒有 HTTPS、沒有 MFA | Nginx 已建立（P5-e1），但**沒有轉送 Grafana**，仍只綁 127.0.0.1，維運用 SSH tunnel 存取；要對外時要另外加 Nginx location（TLS 已有）並解決 MFA | Grafana 要對外前 |
| QA 只涵蓋平台依 DSL 推導得出的規則（P5-b1 #75） | 平台自動產生的測試（API、權限、資料列範圍、流程）驗證的是 DSL 宣告的規則有沒有被正確執行；程式碼服務只引用建置時的 pytest／vitest 結果，**沒有**對服務 API 做端到端測試，也沒有 E2E 畫面測試。無法自動產生的案例（例如 pattern 產生不出值、流程條件無法預測）標成 skipped，不會讓 QA 失敗 | P5-b2（#140）的 QA Agent 與 Playwright E2E；核准者仍要看 QA 執行的 skipped 案例 |
| 同一個人可以同時是 Project owner 與 IT Admin（P5-e2 #77） | 一人兼兩個角色時，owner 階段與 IT Admin 階段在同一筆申請裡只能由他核准其中一段（IT Admin 階段不能是 owner 階段的核准者，申請者本人也不能核准），所以 `code`／`destructive` 一定要另一位 IT Admin；沒有第二位 IT Admin 時這類申請停在 `owner_approved`，要取消或另請 IT Admin | 維持；至少保留兩位有 `releases.approve.admin` 的人 |
| 應用 schema 備份檔沒有加密（P5-e1） | `<BACKUP_DIR>/apps/<code>/*.dump` 含正式環境的完整業務資料，只靠 volume `backups` 的主機權限；備份在同一個 volume，主機磁碟損壞時備份一起遺失（與平台資料庫備份相同的限制） | 異地備份與加密；備份 volume 的存取權限與資料庫同等級 |
| Gitea 備份含程式碼與 Gitea 金鑰（P7-h #60） | `jb-one-gitea-*.tar.gz` 含所有應用的程式碼、`app.ini`（Gitea 自己的內部金鑰）與使用者資料庫，沒有加密，和平台備份放在同一個 volume | 異地備份與加密（`jb-one-registry-*.tar` 同樣沒有加密） |
| 異常通知送到外部頻道（P7-h #60） | Teams／Email 會收到異常標題與摘要（不含正式資料），頻道成員都看得到 | 只指定維運人員的頻道與信箱；測試環境用 `NOTIFICATIONS_REDIRECT_TO` 改寄 |
| 觀察期的回復依賴健康檢查的正確性（P7-h #60） | 程式碼服務的 health_path 若沒有真的檢查依賴（只回 200），觀察期抓不到；反過來健康檢查太嚴格會把正常的發布回復掉 | 服務模板的 `/healthz` 規範；觀察期門檻與時間依試行結果調整 |
| 正式環境沒有自動還原資料（P5-e1，ADR-0020） | 回復只切版本指標，不還原資料；資料損毀要由人工用備份檔還原（見 `OPERATIONS.md`），還原期間需停止寫入 | 評估自動化還原演練 |
| A12 的 `rerun_task` 會停止「看起來卡住」的任務 | 前置檢查以「這次執行超過任務逾時」判斷卡住；若 worker 其實還活著，舊的執行可能與重跑的執行同時存在（舊的那次在下一次模型呼叫前檢查時，任務狀態是 queued／running，不會停下）。同一任務最多重跑一次 | 觀察實際發生率；必要時在 worker 加執行 id 比對 |
| A12 查詢結果可能夾帶日誌裡的個資 | 日誌是平台與 Agent 的結構化日誌，進模型前經 Gateway 遮罩；遮罩涵蓋有限（見上） | 同「遮罩涵蓋有限」 |
| postgres-exporter 用超級使用者連線 | 同「平台用 PostgreSQL 超級使用者連線」 | 改成 `pg_monitor` 唯讀帳號 |
| 弱點資料庫來自公開來源（P5-c #74） | ops-worker 預設從 Trivy 的公開 OCI repository 下載 Trivy DB；來源被竄改或連不上時，影響是漏報／誤報，或（超過 72 小時）所有程式碼服務的建置被擋下 | 正式環境視需要設 `SECURITY_DB_REPOSITORY` 走內部鏡像；`security_db_refresh_failed` 異常要有人處理 |
| 資安掃描的規則與門檻有限（P5-c #74） | Semgrep 只用 repo 內的規則集（`sandbox-security/semgrep-rules.yml`，約 20 條），不是 registry 的完整規則包；`unknown` 嚴重度不擋；例外由 `security.manage` 自行判斷（有理由、最長 90 天、全部稽核） | 依實際 finding 擴充規則集；定期檢視 `security.exception.*` 稽核 |
| 合併後只掃 image（P5-c #74） | 合併後的正式 image 只跑 `trivy_image`（原始碼與 feature branch 的 head 相同，已掃過 semgrep／gitleaks）；main 上若有平台合併之外的 commit 不會被原始碼掃描 | main 分支保護＋平台閘門；之後評估合併後也跑三項 |
| 真 Docker 的掃描只在開發機驗證過（P5-c #74） | CI 不碰 Docker；2026-12-27 在開發機（Docker Desktop 29.9.3、arm64）實際建了 `sandbox-security` image（checksum 通過）、以 `DockerSandboxRunner.scan` 跑完三項（唯讀 rootfs、匿名 volume、`network_mode=none`、Trivy DB 唯讀掛載＋`--cache-backend memory` 都正常）。**沒有驗證**：Linux 主機上經 sandbox-worker 容器（掛 socket、`group_add`）執行、ops-worker 容器內的 `trivy --download-db-only`、amd64 | owner 依 [`OPERATIONS.md`](OPERATIONS.md)「弱點資料庫（Trivy DB）」的驗證指令在正式主機實測 |
| base image 的弱點也會擋下建置（P5-c #74） | `trivy_image` 掃整個服務 image，包含平台 base image（`jb-one/sandbox-python`／`sandbox-node`）的套件；base image 有「已有修正版」的 High 弱點時，**每一次建置都會被擋**，而 Agent 改不了 base image（自動修正會白跑到輪數用完）。2026-12-27 實測本機舊的 `sandbox-python:3.13.18-1` 有 5 項（msgpack、setuptools、urllib3） | 啟用前與定期重建 base image（`make sandbox-images`，tag 加一）；**待 owner 決定**是否只判定服務自己加的套件（例如排除 base image 已有的 finding） |

## Phase 4 程式碼服務風險總表

P4-a（#47）～P4-g（#55）各 PR 的風險與取捨合併成這一份（P4-h #58）。「已經做到的」保護見上方各節（Docker Sandbox、Agent 工具邊界、簽章與代理、測試環境 container 與憑證注入、內部 Gitea）。

| 風險 | 說明 | 來源 | 預定處理 |
|---|---|---|---|
| `SECRETS_ENCRYPTION_KEY` 沒有輪替機制 | 換金鑰後既有 Agent token 解不開；金鑰外洩時要換金鑰並重建所有 token | P4-a #47 | 之後改用 `MultiFernet` 支援新舊金鑰並存；目前換金鑰後逐一呼叫 `POST /applications/{id}/repo/provision` 重新產生（現行程式對已 ready 的應用不會重建，需要先把 `app_repositories.status` 改回 `failed`） |
| sandbox-worker 掛 Docker socket | 能控制主機 Docker 等於接近主機 root；sandbox-worker 被攻破（例如 Celery 反序列化、相依套件漏洞）就能在主機開任意容器。目前靠：獨立容器、最小憑證、非 root＋socket 群組、只吃 JSON 序列化的 Celery 任務、Redis 需要密碼 | P4-c #51 | 之後評估 Docker socket proxy（只開放 containers／images／networks／build 需要的 API）、rootless Docker 或 gVisor 等 runtime；正式環境建議 Sandbox 用獨立主機 |
| Sandbox 容器用預設 runtime（runc） | 與主機共用 kernel；有 kernel 漏洞時容器逃逸的可能性比 VM 高 | P4-c #51 | 同上，評估 gVisor／Kata；至少保持主機 kernel 更新 |
| Sandbox 的建置用 Docker 傳統 builder | docker SDK 的 build API 走傳統 builder（不是 BuildKit），`# syntax=` 指令被忽略；Docker 之後若移除傳統 builder 要改用 BuildKit（buildx CLI 或 API） | P4-c #51 | 跟 Docker 版本升級一起檢查；`scripts/code-service-smoke.py` 能驗證 |
| base image 只鎖 tag、沒鎖 digest | `jb-one/sandbox-*` 在主機本地建立，tag 可被覆寫 | P4-c #51 | 推到 registry 後改用 digest，或在 sandbox-worker 啟動時核對 digest |
| registry 沒有帳密 | compose 內部網路的任何服務都能推拉 image；P4-f 起正式環境也綁主機的 `127.0.0.1:REGISTRY_HOST_PORT`（主機 Docker daemon 推送與拉取程式碼服務 image），能登入主機的人也能推拉 | P4-a #47、P4-c #51、P4-f #54 | 上線前加 htpasswd 或 token 認證，並讓 sandbox-worker 以帳密推送 |
| 合併時略過 Gitea 分支保護 | P4-f 的合併帶 `force_merge`（依序合併時後面的 PR 必定落後 main），Gitea 的必要狀態檢查不再擋；平台的合併閘門是唯一條件（合併鎖定閘門檢查過的 commit，所以不會合到檢查之後才 push 的 commit），閘門本身有 bug 就可能合併沒通過檢查的 commit | P4-f #54 | P5-c（#74）維持 `force_merge`，改在合併後的正式 image 推送前再掃一次補強；是否改成「合併前先 update branch 並重跑檢查」仍待 owner 決定（見 PHASE_5_REPORT.md） |
| 程式碼服務共用一個 internal 網路 | `code-services` 上不同應用的服務 container 彼此連得到（各自用應用專屬簽章金鑰驗章，偽造不了別的應用的身分，但可以打對方的 `/healthz` 等免簽章路徑）；服務也連得到 api 的 8000 與 postgres 的 5432（仍需要帳密） | P4-f #54 | 改成每個應用一個網路，只把代理與資料庫接上去 |
| 服務的資料庫帳號 | #82 的 `app_<code>_test` 是 NOLOGIN、沒有密碼，平台沒有發給服務的資料庫帳密；`DATABASE_URL` 只能用 `CODE_SERVICE_DATABASE_URL_TEMPLATE` 由維運另外建立可登入的角色。樣板若共用同一個角色，應用之間的資料隔離就只剩 schema 權限 | P4-f #54 | 之後由 runtime 為每個應用建立可登入、只有該 schema 權限的服務角色並輪替密碼 |
| Gitea 用 SQLite、資料在 volume | 備份要包含 `gitea-data`、`gitea-config` 兩個 volume | P4-a #47 | 建立備份流程時一併處理（ADR-0006 後果） |
| agents worker 同時拿得到 Gitea 管理 token 與 Agent token | worker 經 `*api-environment` 拿到 `GITEA_ADMIN_TOKEN`（P4-f 的部署階段要用它合併 PR）；程式碼階段的 Agent 工具只用 Agent token、沒有任何工具接觸管理 token，但 worker 程序本身兩把都有，隔離在程式碼層面、靠 review 把關 | P4-e #53、P4-f #54 | 之後把「合併 PR」拆成只帶管理 token 的獨立 worker，agents worker 只留 Agent token |
| 簽章不涵蓋 method、path、body，60 秒內可重放 | 刻意的取捨（見〈程式碼服務簽章與代理〉）；前提是服務 container 只能從平台網路連到（P4-f 以 internal 網路保證，但網路是所有應用共用，見上一列） | P4-b #49 | 改簽 method＋path（編碼要正規化），或每個應用一個網路後再評估 |
| 代理轉回服務的 3xx `Location`、同名 request header 只保留最後一個 | 服務回 3xx 時 `Location` 原樣轉回，可能含內部主機名（`jb-one-svc-…`）；轉送請求 header 時同名 header 只留最後一個（Starlette `Headers.items()` 轉 dict） | P4-b #49 | 代理改寫或擋下 3xx `Location`、保留重複 header |
| page 服務在瀏覽器裡怎麼嵌入還沒決定 | 代理用 Bearer token 認證，瀏覽器直接開頁面或 iframe 都帶不到 token；決定嵌入方式（短效 token、cookie、iframe）時要重新評估 CSRF 與 token 外洩 | P4-b #49 | runtime 承接代理時決定（Phase 3 完成時代理仍在 api） |
| 模板不帶 lockfile，建置結果不可重現 | `uv.lock`／`pnpm-lock.yaml` 不在模板裡（Agent 沒有 shell 產不出），Sandbox 又是離線建置，相依套件版本取決於 base image 的快取；供應鏈攻擊面是 base image 的預熱清單 | P4-b #49、P4-c #51 | Sandbox 產生 lock 後由平台提交回應用 repo |
| 建置日誌的秘密遮罩是規則式 | P5-c（#74）已加 gitleaks 補強秘密掃描（擋下建置）；但建置日誌寫檔前仍只用規則式的 `redact_secrets` 遮罩，`hardcoded_credential` 類（名稱＋隨機字串）的值在日誌裡不另外遮罩 | P4-c #51 | 日誌另外遮罩 `hardcoded_credential` 類的值 |
| Sandbox 的臨時 PostgreSQL 容器沒有 `cap_drop` | 初始化需要 chown 等權限；容器在 `internal: true` 的專用網路、資料在 tmpfs、密碼每次隨機、用完即丟 | P4-c #51 | 評估改用 `--user postgres` 並 drop 掉不需要的 capability |
| sandbox-worker 中途當掉時的名額與殘留 | 名額有過期時間、殘留容器與網路在下次建置前清掉，但沒有定期回收（Celery beat）與等待佇列的重新派送 | P4-c #51 | 加 beat 定期回收 |
| 服務部署的同應用鎖不續期 | 等鎖上限 `CODE_SERVICE_LOCK_WAIT_SECONDS`（600 秒），鎖本身有逾時、不續期；極端情況下兩個工作可能同時動同一個應用的 container（世代檢查仍會讓舊的放棄） | P4-f #54 | 改成可續期的鎖 |
| 服務 API 沒有依 DSL 權限檢查 | 代理只驗證「專案成員」並簽章使用者與部門身分；DSL 的應用角色與 `permissions` 不會套用到服務的端點，服務若不自己檢查身分，任何專案成員都能呼叫它的所有端點 | P4-h #58 核對 | runtime 承接代理後依 DSL 角色放行（Phase 3 完成時代理仍在 api，尚未承接） |
| 服務 container 沒有對外網路 | `code-services` 是 internal 網路，服務不能呼叫公司內部其他系統的 API（#40 user story 12）；這是隔離的代價，但也代表要放行外連時必須新設計（例如只放行設定的 base URL 的 egress proxy），不能直接接上對外網路 | P4-h #58 核對 | owner 決定外連的政策 |
| `gitea.admin` 權限碼沒有任何端點使用 | #47 只定義了權限碼（System Admin、IT Admin），「看 Gitea 設定與備份狀態」的端點與畫面沒有做；權限矩陣測試只驗證角色對應 | P4-a #47、P4-h #58 | 有端點時補端點矩陣 |
| 預覽（preview）沒有 API | `start_preview`／`stop_preview` 只在 runner 裡（用 `SANDBOX_PREVIEW_NETWORK` 的 internal 網路），`POST /services/{id}/preview` 與前端按鈕沒做；做的時候要確認預覽容器的 TTL 與清理 | P4-c #51 | 之後的票 |

## Phase 4 權限碼

權限碼定義在 `apps/api/app/core/permissions.py`；「專案 owner 成員」的權限不靠權限碼（ADR-0010）。對七個內建角色的有／沒有，與 Phase 4 的 17 個寫入與程式碼服務端點（代理見 `test_service_proxy.py`）的允許、403、404，由 `apps/api/tests/test_phase4_permission_matrix.py` 驗證（期望值寫死在測試裡，改權限對應時兩邊一起改）。

| 權限碼 | 內建角色 | 用在哪裡 |
|---|---|---|
| `applications.read` | System Admin、IT Admin、Auditor | 看全部 Application、版本、部署、程式碼服務與建置（#40 的 `code_services.read` 併入這個碼） |
| `applications.manage` | System Admin、IT Admin | 管理任何 Application：重建 repo、部署、回復、手動建置與重試、同步服務清單、對 PR 留意見、應用角色指派（專案 owner 對自己的 Project 自動有，不需要這個碼；#40 的 `code_services.manage` 併入） |
| `contracts.confirm` | Project Owner、System Admin、IT Admin | 確認服務合約（`POST /specifications/{id}/confirm` 的合約分支）；非專案 owner 還要「可寫入該專案」，所以平台角色是 Project Owner 但不是這個專案的 owner 時回 403 |
| `gitea.admin` | System Admin、IT Admin | 檢視 Gitea 設定與備份狀態——**目前沒有端點使用它** |
| `app_secrets.manage` | System Admin、IT Admin | `PUT /applications/{id}/secrets`（填寫或刪除應用憑證）；`GET` 另外專案 owner 與 `applications.manage` 也可以看（只有名稱與是否已設定） |
| `releases.approve.admin`（P5-e2 #77） | System Admin、IT Admin | `POST /releases/{id}/approve`、`/reject` 的 IT Admin 階段（`code`、`destructive` 的申請，核准者不能是申請者或 owner 階段的核准者）、`GET /releases?awaiting_me=true` 的 IT Admin 階段。申請、owner 階段、取消、回復沿用 Project 成員資格與 `applications.read`／`applications.manage`，不新增權限碼 |
| `security.manage`（P5-c #74） | System Admin、IT Admin | `PUT /security/settings`（門檻）、`GET`／`POST /security/exceptions`、`DELETE /security/exceptions/{id}`（撤銷）。讀 findings、最近掃描、門檻不需要權限碼（應用可見性；門檻登入即可讀） |

**owner 待決**：IT Admin 目前因為「全部扣掉 `users.manage`、`roles.manage`」的規則而擁有 `contracts.confirm`（#40 只寫 Project Owner）。IT Admin 能代替 Owner 確認服務合約、花 Token，是否保留要 owner 決定（見 `PHASE_4_REPORT.md`）。

## 之後要守的規則（ADR）

- Agent 讀不到任何應用的正式資料；模型呼叫只能經 AI Gateway，送出前遮罩並稽核（ADR-0004；Phase 2 已落實，新增 Agent 與工具時要維持）。
- n8n 只當受控執行器：流程定義與事件由平台掌控、n8n 不碰憑證；新增節點、放寬白名單或讓 n8n 直接接業務系統都要先更新 ADR-0019（ADR-0019）。
- Agent 的工具權限定義在程式碼，不能用 API 放大（ADR-0005）。新增任何能讀取資料的工具都要先更新 `AGENT_RULES.md` 並經 review。
- 第一版對話只有 Anthropic Provider、embedding 有 Voyage 與 OpenAI（`AI_EMBEDDING_PROVIDER` 擇一）；新增 Provider 要走同一個 Gateway、同一套遮罩與 `llm_calls`（ADR-0014、0018）。
- Agent 對 Gitea 的權限限縮到單一應用 repo，不能直接 push `main`（ADR-0006；#47 落實在 token 與分支保護，#53 的 repo 工具一律用該應用的 Agent token；合併 PR 是平台的測試環境部署階段用管理 token 做的，Agent 沒有合併工具。新增 Agent 的 repo 工具時不能用管理 token）。
- 正式環境發布一律人工核准（ADR-0008；P5-e2 #77 已實作兩段核准，發布、核准、回復端點只接受使用者 token，新增任何會碰到發布或回復的入口都要維持，並更新 `test_engine_release_guard.py` 與 `test_release_rollback.py` 的斷言）。
- Project 相關 API（含 Agent 任務、日誌、SSE）套用同一套可見性檢查，且要有權限測試（ADR-0010）。
- SSO 不自動建立帳號（ADR-0013）。
- 密碼用 Argon2id；SSO 用 OIDC Authorization Code + PKCE（規格書 3.2、6.2）。

### 維運報告（Phase 7，#59，ADR-0004）

- **AI 只看彙整數字**：「摘要與建議」只把統計後的 metrics（次數、比例、成本）交給 AI Gateway，不含異常內文、日誌、使用者資料或正式資料；Gateway 照常遮罩、受每月預算與熔斷限制，呼叫記在 `llm_calls`（`agent_code` 為 `ops_report`）。可用 `OPS_REPORT_AI_SUMMARY_ENABLED` 或 `ops_settings.report_ai_summary_enabled` 完全關閉。
- **AI 輸出不改變報告結構**：AI 文字的標題一律降到第三層以下，數字以模板產生的表格為準；前端用 react-markdown 渲染（不解析原始 HTML）。
- **權限**：讀取與下載 PDF 需 `ops.reports.read`（System Admin、IT Admin、Auditor）；手動產生需 `ops.reports.manage`（System Admin、IT Admin），並寫稽核 `ops.report.generated`。PDF 下載回應帶 `Cache-Control: no-store`。
- **PDF 轉換**是純 Python（`reportlab`），不呼叫外部程式、不抓遠端資源。
