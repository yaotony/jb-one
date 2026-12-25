# 程式碼服務（P4-b #49）

Metadata 做不到的功能交給程式碼服務（ADR-0002）：Agent 在應用 repo 裡寫 FastAPI（api）或 Next.js（page）服務，平台把它們部署成 container。本文件說明服務的**形狀**、模板與 manifest、DSL 引用語法、平台代理的簽章協定。術語見 `GLOSSARY.md`；DSL 欄位見 [APPLICATION_DSL.md](APPLICATION_DSL.md)；安全面見 [SECURITY.md](SECURITY.md)「程式碼服務簽章與代理」。

實作位置：

| 內容 | 位置 |
|---|---|
| 模板、manifest、簽章協定 | `apps/generator/code`（Python 套件 `jb_one_codegen`） |
| DSL 引用語法與 `check_service_references` | `packages/application-dsl`（`jb_one_dsl`） |
| 代理 | `apps/api/app/api/v1/service_proxy.py`、`apps/api/app/services/service_proxy.py` |

> **代理暫放在平台 api。Phase 3 runtime（#82）出現後，這段要搬到 runtime 的 `/apps/{app_code}/svc/...`**，平台 api 的這條路由到時候移除。簽章協定與 `plan.services` 格式不變。

## 服務的形狀

- **一個服務＝應用 repo 根目錄的一個子目錄＝一個 container**。子目錄名稱就是服務名稱（`^[a-z][a-z0-9_]{1,31}$`，同時是 DSL `services[].code` 的子集）。
- 兩種種類：`api`（FastAPI，預設 port 8000）、`page`（Next.js，預設 port 3000）。同一個服務只能是一種。
- repo 根目錄有 `jb-one.manifest.json`，列出所有服務。
- 服務只信任平台（或 runtime）簽的身分 header，自己不做登入；除了 `/healthz`，沒有簽章的請求一律 401。

## 模板與渲染

```python
from jb_one_codegen import render_repo, render_service

files = render_repo(
    [
        ("api", "report_api", {
            "required_secrets": ["ERP_API_KEY"],
            "endpoints": [{"method": "GET", "path": "/items/{item_id}", "summary": "取得項目"}],
        }),
        ("page", "report_page", {
            "routes": [{"path": "/reports/monthly", "title": "月報"}],
            "api_service": "report_api",
        }),
    ]
)
# files: {repo 根目錄相對的 POSIX 路徑: 內容}；含 jb-one.manifest.json。同樣輸入一定得到同樣輸出。
```

`render_service(kind, name, contract)` 只渲染單一服務（路徑都以 `{name}/` 開頭）。渲染只做固定的 `{{佔位字串}}` 取代（沒有模板引擎），模板檔一律以 `.tmpl` 結尾，所以平台的 ruff／mypy 不會掃到；渲染後殘留 `{{` 會丟 `CodegenError`。和合約有關的程式（路由 stub、Settings 的 secret 欄位、頁面路由檔）由 Python 產生。

### 合約（`ServiceContract`）

所有欄位選填，未知欄位會被拒絕。任何違規都丟 `CodegenError`（中文訊息）。

| 欄位 | 說明 |
|---|---|
| `title` | 頁面標題；空值時用服務名稱 |
| `purpose` | 一句話用途，寫進服務的 README |
| `port` | 1024～65535；預設 api 8000、page 3000 |
| `required_secrets` | 需要的 secret 名稱（`^[A-Z][A-Z0-9_]{1,63}$`、不可重複）。api 會在 `Settings` 加對應的 `SecretStr` 欄位（預設 None）。保留名稱不可用：所有 `JB_ONE_` 開頭的名稱，以及 `DATABASE_URL`、`APP_DB_SCHEMA`、`API_SERVICE_URL`、`PORT`（部署時由平台注入）；也不可和 Python 保留字、`model_` 開頭的欄位衝突 |
| `endpoints`（只有 api） | `[{method: GET／POST／PUT／PATCH／DELETE, path, summary（1～60 字）}]`。不可用 `/healthz`、`/openapi.json`、`/whoami`；同一個 (method, path) 不可重複（`/a/{x}` 與 `/a/{y}` 視為同一條）；路徑參數不可重複，也不可是 Python 保留字或 `identity` |
| `routes`（只有 page） | `[{path, title（1～100 字）}]`。路徑不可帶參數、不可用 `/healthz`、段落不可以底線開頭（Next.js 視為私有目錄）；`/` 是首頁，只改首頁標題 |
| `api_service`（只有 page） | 這個頁面服務要呼叫的 api 服務名稱；`render_repo` 會檢查它存在而且是 api |

路徑格式（和 DSL 的 `ServicePath` 相同）：`^/$|^(/([A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*|\{[a-z][a-z0-9_]*\}))+$`，最長 200 字；沒有 `..`、`//`、query。

### api 模板（FastAPI，Python 3.13，uv）

```
{name}/
  pyproject.toml          # uv，[tool.uv] package = false；ruff／mypy strict／pytest 設定；不帶 uv.lock
  Dockerfile              # 多階段；最後一個 stage 以 uid 10001 的 app 使用者執行（USER app）
  README.md  .dockerignore  .gitignore  alembic.ini
  service/                # 套件名稱固定是 service（不可叫 app，會和平台的 app 套件撞名）
    main.py               # create_app(settings=None)；掛驗章 middleware、/healthz、/whoami、合約路由
    settings.py           # JB_ONE_* 與 required_secrets；沒有 JB_ONE_SIGNING_KEY（≥32 字）啟動失敗
    signature.py          # jb_one_codegen/signing.py 的原封不動複製，不要改
    auth.py               # SignatureMiddleware、IdentityDep
    db.py                 # get_engine()（cache）；DATABASE_URL 沒設定時丟錯；目前沒有程式呼叫它
    routes/{health,identity,contract}.py   # contract.py 每個端點一個 stub，回 501 NOT_IMPLEMENTED
  migrations/             # alembic；SET search_path 到 APP_DB_SCHEMA；版本表 alembic_version_{name}；不執行 CREATE SCHEMA
  tests/                  # test_health、test_signature、test_openapi
```

- 驗章失敗回 401：`{"success": false, "error": {"code": "MISSING_SIGNATURE|INVALID_SIGNATURE|SIGNATURE_EXPIRED", "message": "…"}}`。`/healthz` 與 `/openapi.json` 免簽章。
- 同一個應用的多個 api 服務共用同一個資料庫 schema（`APP_DB_SCHEMA`，格式 `app_<…>`），所以 alembic 版本表依服務分開。schema 由平台的 runtime_admin 建立，服務自己不建。
- 測試用 `create_app(Settings(...))` 注入設定，不讀環境變數。

### page 模板（Next.js 16，pnpm 10.15，Node 24）

```
{name}/
  package.json  tsconfig.json  eslint.config.mjs  next.config.ts  next-env.d.ts  vitest.config.ts
  Dockerfile  README.md  .dockerignore  .gitignore      # 不帶 pnpm-lock.yaml；最後 stage USER app（uid 10001）
  proxy.ts                # Next 16 的 proxy 慣例（Node runtime）：除 /healthz、/_next/static 外都要驗章
  lib/signature.ts        # 簽章協定 v1 的 TypeScript 版（Web Crypto），不要改
  lib/config.ts           # 執行期讀環境變數；設定不完整時 proxy 回 500，不放行
  lib/identity.ts         # identityFromHeaders(await headers())
  lib/api-client.ts       # callApi(path, {identity})：用本服務的金鑰重新簽章後呼叫 api 服務（只能在 server 端）
  app/layout.tsx  app/page.tsx  app/healthz/route.ts  app/<每個 route>/page.tsx
  test/                   # signature、proxy、api-client、health（vitest）
```

`API_SERVICE_NAME` 由合約的 `api_service` 寫死；沒有設定時 `callApi` 直接丟錯。

## manifest（`jb-one.manifest.json`）

```json
{
  "manifest_version": "1.0",
  "services": [
    {"name": "report_api", "kind": "api", "port": 8000, "health_path": "/healthz", "required_secrets": ["ERP_API_KEY"]},
    {"name": "report_page", "kind": "page", "port": 3000, "health_path": "/healthz", "required_secrets": [], "api_service": "report_api"}
  ]
}
```

Schema 是 `jb_one_codegen/schemas/manifest-1.0.schema.json`（Draft 2020-12，所有物件 `additionalProperties: false`）；`services` 可以是空陣列，依 `name` 排序。服務目錄＝`name`，所以沒有 path 欄位。`validate_manifest(data)` 回傳 `ManifestIssue(path, code, message)` 清單：

| code | 情境 |
|---|---|
| `manifest.schema` | 不符合 Schema（path 指到出錯的值） |
| `manifest.duplicate_name` | 服務名稱重複 |
| `manifest.unknown_api_service` | `api_service` 指到不存在或不是 api 的服務 |
| `manifest.api_service_not_allowed` | api 服務帶了 `api_service` |
| `manifest.reserved_secret` | `required_secrets` 用了保留名稱 |

## DSL 引用語法

DSL 的 `services` 是「這份應用用到哪些服務」的目錄，三個地方可以引用：選單 `service_page`、`type: "service"` 的嵌入頁、list／detail 頁的 `actions`。規則、錯誤代碼與 `check_service_references(dsl, manifest)` 見 [APPLICATION_DSL.md](APPLICATION_DSL.md)「services」。原則：引用必須在 DSL 的 `services` 目錄裡，目錄裡的服務必須在 manifest 裡。

## 簽章協定 v1

HMAC-SHA256。平台代理（之後是 runtime）簽章；服務驗章。實作只有一份 Python 原始碼 `jb_one_codegen/signing.py`（只用標準函式庫），渲染 api 模板時原封不動複製進服務；TypeScript 版（page 模板的 `lib/signature.ts`）另寫，兩邊靠下面的固定測試向量保證一致。

**Header**（名稱不分大小寫）：

| Header | 內容 |
|---|---|
| `X-JB-One-User-Id` | 使用者 id |
| `X-JB-One-Department-Id` | 使用者所屬部門 id |
| `X-JB-One-App-Code` | 應用代碼 |
| `X-JB-One-Service` | 目標服務名稱 |
| `X-JB-One-Timestamp` | 簽章時間（epoch 秒，純數字） |
| `X-JB-One-Signature` | `v1=<hex>` |

**被簽的字串**（欄位以換行分隔，欄位值不可含換行）：

```
jb-one-svc-v1\n{timestamp}\n{app_code}\n{service}\n{user_id}\n{department_id}
```

簽章＝`"v1=" + HMAC-SHA256(key, 上面的字串).hexdigest()`。**不簽 method、path 與 body**（原因與重放風險見 SECURITY.md）。

**金鑰是應用專屬的衍生金鑰**：`key = HMAC-SHA256(SERVICE_SIGNING_SECRET, "jb-one/service-signing/v1/" + app_code).hexdigest()`（`derive_app_signing_key`）。部署時注入服務環境變數 `JB_ONE_SIGNING_KEY` 的是這個衍生值，**不是平台主金鑰**；一個應用的服務被攻破，偽造不了別的應用的身分。同一個應用的所有服務共用同一把金鑰（簽章裡的 `service` 欄位區分目標）。

**時效**：預設 60 秒（`JB_ONE_SIGNATURE_MAX_AGE_SECONDS`，api 服務限制 1～300 秒，超出範圍啟動失敗；page 服務超出範圍時退回 60；平台代理與服務在同一台主機，時鐘一致）。

**驗章的判斷順序**（`verify_headers`）：

1. 六個 header 缺任何一個或是空值：`MISSING_SIGNATURE`
2. 任一個值含 `\r`／`\n`，或時間戳不是純數字：`INVALID_SIGNATURE`
3. app_code 或 service 和服務自己的設定不符：`INVALID_SIGNATURE`
4. 簽章不符（`hmac.compare_digest`／常數時間比較）：`INVALID_SIGNATURE`
5. 簽章正確，但 `|now − timestamp| > max_age`：`SIGNATURE_EXPIRED`（先驗簽章，只有真的簽過的舊請求才會回「過期」）

**固定測試向量**（寫死在 codegen 測試、api 模板測試、page 模板測試與本文件）：

| 項目 | 值 |
|---|---|
| key | `test-signing-key-0123456789abcdef0123456789abcdef` |
| timestamp | `1767225600` |
| app_code | `it_request_ab12cd` |
| service | `report_api` |
| user_id | `11111111-1111-1111-1111-111111111111` |
| department_id | `22222222-2222-2222-2222-222222222222` |
| **signature** | `v1=f6339f2cef30a2673d349f6cbec6f1298885c6b86bdc15002da9aa65f88d5126` |

衍生金鑰向量：`derive_app_signing_key("platform-secret-0123456789abcdef0123456789", "it_request_ab12cd")` ＝ `147626bd7ade64531647bec4eafc5469bf84a4322455cd77f5b3c54054247f60`。

**網路隔離要求**：簽章不涵蓋 method、path、body，60 秒內可以重放，所以服務 container 必須**只能從平台或 runtime 的網路連到**，不可對外發布 port（部署票要保證）。

## 代理

`GET／POST／PUT／PATCH／DELETE /api/v1/apps/{app_code}/svc/{service}/{path}`（不在 OpenAPI；文件在 [API_SPEC.md](API_SPEC.md)）。

- **權限**：登入（Bearer）→ 應用要看得到（`visible_application`，沿用 403／404 慣例）→ 必須是專案成員（有 `applications.read` 但不是成員的 IT Admin 回 403）→ 專案已封存回 404。
- **位址**：只讀 `applications.test_version_id` 對應的最新一筆 `succeeded` 的 `test` 部署的 `plan.services[<service>].base_url`；使用者無法指定轉送位址。
- **轉送**：路徑去掉前綴後轉給服務（路徑會 percent-encode；含 `.`、`..` 段落回 404）；query string 原樣；body 讀進記憶體（上限 `SERVICE_PROXY_MAX_BODY_BYTES`，預設 10 MB，超過 413）；平台用 httpx 每個請求建一個 client（逾時 `SERVICE_PROXY_TIMEOUT_SECONDS`，預設 30 秒），不跟隨 redirect，回應以串流轉回。
- **移除的請求 header**：hop-by-hop（`Connection` 與它列出的、`Keep-Alive`、`Proxy-Authenticate`、`Proxy-Authorization`、`TE`、`Trailer`、`Transfer-Encoding`、`Upgrade`）、`Host`、`Content-Length`、`Authorization`、`Cookie`、`X-Request-ID`（換成平台的），以及**所有 `X-JB-One-*`**（防偽造）與 Next.js 內部用的 `x-middleware-*`、`x-nextjs-*`，再加上平台簽的六個 header。
- **移除的回應 header**：hop-by-hop、`Set-Cookie`、`Access-Control-*`（CORS 由平台負責）。服務的狀態碼、body 與其他 header 原樣轉回。
- **日誌**只記 `app_code`、`service`、`method`、`status`、`duration_ms`，不記任何 header 或簽章；httpx 的 INFO 日誌（含完整 URL）已關閉。

| HTTP | `code` | 情境 |
|---|---|---|
| 401 | `UNAUTHORIZED` | 沒帶或無效的 token |
| 403 | `FORBIDDEN` | 沒有應用相關權限碼，或看得到但不是專案成員 |
| 404 | `NOT_FOUND` | 應用代碼不存在、看不到、專案已封存、服務名稱格式不合格、路徑含 `.`／`..` |
| 413 | `PAYLOAD_TOO_LARGE` | 請求內容超過上限 |
| 502 | `SERVICE_UNREACHABLE` | 連不到服務 |
| 502 | `SERVICE_SIGNATURE_REJECTED` | 服務回 401（拒絕了平台的簽章）。不原樣轉回：前端收到 401 會當成 token 過期去 refresh，造成循環 |
| 503 | `SERVICE_NOT_DEPLOYED` | 沒有測試版本、沒有成功的測試部署、`plan` 裡沒有這個服務或內容不合格 |
| 504 | `SERVICE_TIMEOUT` | 服務逾時 |

### `deployments.plan.services` 的格式（部署票要遵守的介面）

```json
{
  "services": {
    "report_api":  {"kind": "api",  "base_url": "http://report-api.internal:8000"},
    "report_page": {"kind": "page", "base_url": "http://report-page.internal:3000"}
  }
}
```

`base_url` 必須是 `http`／`https`、有主機名稱、沒有帳密、query 與 fragment；不合格的項目代理視為未部署（503）並記 warning。

## 測試

| 指令 | 內容 |
|---|---|
| `make test` | 快速測試，不需要網路：渲染檔案集合與決定性、Dockerfile 非 root、不合格合約、manifest、簽章、**api 模板在程序內執行**（`/healthz` 免簽章；`/whoami` 無簽章、簽章錯、過期各回 401）、代理單元與整合測試（整合測試需要 PostgreSQL／Redis） |
| `make test-templates` | 對渲染出的 api 與 page 服務真的跑工具鏈：api 跑 `uv sync`、`ruff check`、`ruff format --check`、`mypy`、`pytest`；page 跑 `pnpm install`、`lint`、`typecheck`、`test`。需要 uv、Node 24、pnpm 10.15，第一次要連網；不涵蓋 `next build` 與 docker build（Sandbox 票 P4-d） |

工具鏈測試用 `RUN_TEMPLATE_TOOLCHAIN=1` 啟用，沒設時 skip；設了但工具不存在會失敗，不會默默通過。CI 另有 `templates` job 必跑。

## 尚未處理

- **page 服務在瀏覽器裡怎麼用**：代理用 Bearer token 認證，瀏覽器直接開頁面或用 iframe 載入都帶不到 token；Next 的 basePath 與對外前綴也還沒定。等 Phase 3 runtime（#82）決定嵌入方式（短效 token、cookie 或 iframe）。目前只保證 API 型呼叫可用。
- **模板沒有 lockfile**（`uv.lock`、`pnpm-lock.yaml`）：版本範圍和平台對齊，但 build 結果可能不同。Dockerfile 有 lock 就 `--frozen`，沒有就一般安裝；建議 Sandbox 票（P4-d）在第一次建置時產生 lock 並提交到應用 repo。
- **重放**：簽章不涵蓋 method、path、body（見上）。要更嚴的話可以改簽 method＋path，代價是編碼要正規化。
- **部署**：把服務 build 成 image、注入 `JB_ONE_*` 環境變數、寫入 `deployments.plan.services` 屬於部署票。
