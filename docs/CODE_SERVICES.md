# 程式碼服務（P4-b #49、P4-c #51、P4-d #52、P4-e #53、P4-f #54，P4-h #58 對照程式碼補齊）

Metadata 做不到的功能交給程式碼服務（ADR-0002）：Agent 在應用 repo 裡寫 FastAPI（api）或 Next.js（page）服務，平台把它們部署成 container。本文件說明服務的**形狀**、模板與 manifest、DSL 引用語法、平台代理的簽章協定，Docker Sandbox 的**建置與品質檢查**（P4-c），Architect Agent 決定要有哪些服務的**服務合約**（P4-d），以及 Database／Backend／Frontend Agent
依合約寫程式、開 PR、建置與自動修正的**程式碼階段**（P4-e），以及合併 PR、建正式 image、產生版本並部署到測試環境的**合併與部署**（P4-f）。術語見 `GLOSSARY.md`；DSL 欄位見 [APPLICATION_DSL.md](APPLICATION_DSL.md)；安全面見 [SECURITY.md](SECURITY.md)「程式碼服務簽章與代理」。

## 端到端流程：合約 → 程式碼 → 建置 → 合併 → 部署 → 回復

```mermaid
flowchart TB
    subgraph S1["1 需求與服務合約（api＋worker）"]
        A1["使用者在工作區送出需求"] --> A2["需求分析 A02：五份文件"]
        A2 --> A3["架構設計 A03：服務合約 service_contract"]
        A3 -->|"沒有服務"| SK["程式碼階段 skipped、任務 succeeded（只有 DSL）"]
        A3 -->|"有服務"| W1["架構設計與父任務 waiting_user"]
        W1 -->|"Owner 在對話給修改意見"| A3
        W1 -->|"POST /specifications/{id}/confirm（專案 Owner 或 contracts.confirm）"| B1
    end
    subgraph S2["2 程式碼階段（worker，只經 Agent token 與工具）"]
        B1["資料庫設計 A05：migration、合成資料"] --> B2["後端 A06：api 服務"]
        B2 --> B3["前端 A07：page 服務"]
        B3 --> PR["每個服務一個 feature branch ai/任務/服務＋一個 PR（pr.opened）"]
    end
    subgraph S3["3 建置與檢查（sandbox-worker，Docker Sandbox）"]
        PR --> C1["建 image，跑秘密掃描、Dockerfile 非 root、ruff／mypy／pytest 或 eslint／tsc／vitest"]
        C1 -->|"失敗且未達 N 輪"| FIX["失敗項目（遮罩）交回 Agent 自動修正"]
        FIX --> C1
        C1 -->|"失敗且超過 N 輪、Token 預算或建置總時限"| HUM["任務 failed：需要人處理，PR 保留"]
        C1 -->|"全部通過（build.completed）"| GATE["建置與檢查階段：每個服務 passed 且 commit＝分支 head"]
    end
    subgraph S4["4 合併（測試環境部署階段，A11 平台邏輯）"]
        GATE -->|"CODE_AUTO_MERGE_ENABLED=false"| HOLD["停在建置通過、待合併"]
        GATE --> M1["合併閘門再查一次"]
        M1 --> M2["管理 token 合併 PR：鎖 head commit、force（pr.merged）"]
        M2 --> M3["main commit 建正式 image 並 push registry（trigger=merge）"]
        M3 --> M4["新 app_versions：DSL＋服務 image digest＋git_commit_hash"]
    end
    subgraph S5["5 部署到測試環境與回復"]
        M4 --> D0{"缺應用憑證？"}
        D0 -->|"是"| WS["deployments waiting_secrets"]
        WS -->|"IT Admin PUT /applications/{id}/secrets"| D1
        D0 -->|"否"| D1["runtime 套用 schema → 啟動服務 container → 健康檢查"]
        D1 -->|"成功"| OK["test_version_id 切到新版（deploy.completed）、清理舊版 container"]
        D1 -->|"起不來或健康檢查失敗"| RB["只移除新 container、自動退回上一版（deploy.rolled_back）"]
        OK --> ROLL["手動回復：POST …/environments/test/rollback 切回任一舊版"]
    end
```

| 階段 | 誰做 | 主要 SSE 事件 | 稽核 | 失敗時 |
|---|---|---|---|---|
| 服務合約 | A03（worker） | `document.created`（`service_contract`）、`task.status`（`waiting_user`） | `contract.confirm` | `AI_INVALID_OUTPUT`、`AI_NO_REQUIREMENTS`；合約可依意見重產 |
| 程式碼 | A05／A06／A07（worker） | `stage.*`、`usage.updated`、`pr.opened` | — | `CODE_*`（見 [API_SPEC.md](API_SPEC.md)「程式碼服務的建置、程式碼階段與部署」） |
| 建置與檢查 | sandbox-worker | `build.started`、`build.check`、`build.completed`／`build.failed` | `code_service.build.trigger`／`retry`（手動時） | 自動修正 N 輪；超過則「需要人處理」，可 `POST /builds/{id}/retry` 或對 PR 留意見 |
| 合併 | 部署階段（worker，管理 token） | `pr.merged` | `application.pr_merged` | `DEPLOY_MERGE_FAILED`；任務 failed，重新執行不會重複合併 |
| 正式 image 與版本 | sandbox-worker＋worker | `build.*`（`trigger=merge`） | — | `DEPLOY_RELEASE_BUILD_FAILED` |
| 部署 | worker＋runtime＋sandbox-worker | `deploy.completed` | `application.deployed` | `waiting_secrets`；失敗自動退回並推 `deploy.rolled_back`，稽核 `application.rolled_back` |
| 回復 | api＋worker | `deploy.completed` | `application.rollback_requested` | 同部署 |

**前提**：測試環境部署階段要「新版本的 DSL 沿用目前測試版本（沒有就用最大版本號那一版）」，所以應用至少要有一個 DSL 版本。Phase 3 的 DSL 生成流程（#86）還沒完成，目前第一個 DSL 版本用 `make import-example-dsl` 匯入（見 [DEVELOPMENT.md](DEVELOPMENT.md)）；沒有任何 DSL 版本時部署階段以 `DEPLOY_NO_DSL` 失敗（PR 已合併，產生 DSL 後重新執行）。

驗證層級：每一段都有假 Provider／假 Gitea／假 Sandbox／假 container runtime 的 pytest；Gitea、Docker、registry、container 這些「真的外部系統」的部分另有 `scripts/code-service-smoke.py`（手動執行，CI 不跑，見 [DEVELOPMENT.md](DEVELOPMENT.md)「code-service-smoke」）；真模型寫出來的合約與程式碼品質沒有驗證過（見 `PHASE_4_REPORT.md`）。

實作位置：

| 內容 | 位置 |
|---|---|
| 模板、manifest、簽章協定 | `apps/generator/code`（Python 套件 `jb_one_codegen`） |
| DSL 引用語法與 `check_service_references` | `packages/application-dsl`（`jb_one_dsl`） |
| 代理 | `apps/api/app/api/v1/service_proxy.py`、`apps/api/app/services/service_proxy.py` |
| 服務與建置的資料表、API | `apps/api/app/models/code_service.py`、`api/v1/code_services.py`、`services/code_services.py`、`services/code_service_builds.py` |
| Sandbox runner、秘密掃描、Dockerfile 檢查 | `apps/runtime/sandbox`（Python 套件 `jb_one_sandbox`） |
| 建置流程（sandbox-worker） | `apps/worker/jb_one_worker/builds.py`、`build_tasks.py`、`build_runtime.py` |
| Sandbox base image | `infrastructure/docker/sandbox-python.Dockerfile`、`sandbox-node.Dockerfile` |
| 前端「程式碼服務」分頁 | `apps/web/components/applications/`（`/projects/{id}/application`） |
| 服務合約的產出（Architect Agent，P4-d） | `apps/agent-engine/jb_one_agents/agents/architect/contract/`（`schema.py`、`prompt.py`、`graph.py`） |
| 服務合約的確認（P4-d） | `apps/api/app/services/contract_confirmation.py`、`api/v1/project_documents.py`（`POST /specifications/{id}/confirm`） |
| 程式碼階段的 Agent（P4-e） | `apps/agent-engine/jb_one_agents/agents/database/`（A05）、`backend/`（A06）、`frontend/`（A07）、`code/`（共用：工作區、工具迴圈、修正迴圈、建置與檢查階段） |
| Agent 工具（P4-e） | `apps/agent-engine/jb_one_agents/tools/code.py` |
| 程式碼階段的 runtime（P4-e） | `apps/worker/jb_one_worker/code_runtime.py`（`DbCodeRuntime`）、`runner.py` |
| PR 意見（P4-e） | `apps/api/app/services/pull_request_comments.py`、`api/v1/code_services.py` |
| 測試環境部署階段（P4-f） | `apps/agent-engine/jb_one_agents/agents/code/deploy_stage.py`（流程）、`apps/worker/jb_one_worker/release_runtime.py`（`DbReleaseRuntime`） |
| 部署流程、服務 container（P4-f） | `apps/worker/jb_one_worker/deploy_flow.py`（等待憑證、自動退回）、`service_deploy_step.py`（`ServicesDeployStep`）、`service_deploys.py`＋`service_deploy_tasks.py`（sandbox-worker 端）、`apps/runtime/sandbox/jb_one_sandbox/containers.py`（`ContainerSpec`、docker SDK 實作） |
| 發布申請與核准、正式環境手動回復（P5-e2 #77） | `apps/api/app/api/v1/releases.py`、`services/releases.py`、`release_gates.py`；worker `production_release.py`（見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)） |
| 回復、版本比較、已移除的發布端點（410）、應用憑證（P4-f） | `apps/api/app/api/v1/app_releases.py`、`services/app_secrets.py`、`services/version_compare.py`、`services/deployments.py` |
| 前端：版本頁、憑證設定頁、工作區程式碼階段（P4-g #55） | `apps/web/components/applications/`（程式碼服務、版本、憑證設定三個分頁）、`apps/web/components/workspace/`（階段清單、PR 留意見、部署事件通知） |
| 真實環境 smoke test（P4-h） | `scripts/code-service-smoke.py` |
| 權限矩陣測試（P4-h） | `apps/api/tests/test_phase4_permission_matrix.py` |

> **代理暫放在平台 api。** Phase 3 的 runtime（#82）已經出現，但資料 CRUD、簽核引擎等還沒做、也沒有承接代理；這段要搬到 runtime 的 `/apps/{app_code}/{prod｜test}/svc/...`（#83 之後的 runtime 票），搬完後平台 api 的這條路由移除。簽章協定與 `plan.services` 格式不變。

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
- `tests/test_openapi.py`（平台負責、Agent 不能改）驗證合約宣告的每個路徑都在 OpenAPI、沒有平台簽章的請求一律 401——不論端點實作了沒有。P4-h 之前它斷言「每個合約端點回 501」，Agent 一實作端點這個受保護的測試就會失敗、任何實作都過不了檢查（跑真 Sandbox 的 smoke 才發現），已改掉。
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

**金鑰是應用專屬的衍生金鑰**：`key = HMAC-SHA256(SERVICE_SIGNING_SECRET, "jb-one/service-signing/v1/" + app_code).hexdigest()`（`derive_app_signing_key`）。**正式環境的金鑰不同**（P5-e1 #139）：`derive_app_signing_key(secret, app_code, "production")` 的 context 是 `"jb-one/service-signing/v1/production/" + app_code`；測試環境維持上面的 context（既有 container 不用重建）。兩個環境的金鑰不同，測試容器簽不出能通過正式容器驗章的簽章。部署時注入服務環境變數 `JB_ONE_SIGNING_KEY` 的是這個衍生值，**不是平台主金鑰**；一個應用的服務被攻破，偽造不了別的應用的身分。同一個應用的所有服務共用同一把金鑰（簽章裡的 `service` 欄位區分目標）。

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

`GET／POST／PUT／PATCH／DELETE /api/v1/apps/{app_code}/{prod｜test}/svc/{service}/{path}`（不在 OpenAPI；文件在 [API_SPEC.md](API_SPEC.md)）。三種路徑（P5-e2 #77）：`/apps/{app_code}/prod/svc/...` 轉到**正式環境**的容器；`/apps/{app_code}/test/svc/...` 轉到測試環境；舊的 `/apps/{app_code}/svc/...` 是測試環境的別名（與 runtime 的 `/runtime/apps/...` 同一種做法，既有呼叫不用改）。

- **權限（測試環境）**：登入（Bearer）→ 應用要看得到（`visible_application`，沿用 403／404 慣例）→ 必須是專案成員（有 `applications.read` 但不是成員的 IT Admin 回 403）→ 專案已封存回 404。
- **權限（正式環境，`/prod/svc`）**：登入 → 應用存在、Project 未封存（否則 404）→ 應用已發布（有 `current_version_id`，否則 503 `SERVICE_NOT_DEPLOYED`）→ 使用者在**正式版本的 DSL** 有應用角色（明確指派或 `default: true` 的角色，與 runtime 的 `resolve_app_roles` 同一套規則），沒有角色 403 `APP_ACCESS_DENIED`。**不要求是專案成員**：正式環境的使用者是應用使用者（和 `/runtime/prod/apps/...` 一致）。
- **位址**：依環境只讀該環境目前版本對應的最新一筆 `succeeded` 部署的 `plan.services[<service>].base_url`：測試環境讀 `applications.test_version_id` 的 `test` 部署，正式環境讀 `current_version_id` 的 `production` 部署（容器 `jb-one-svc-prod-…`）；使用者無法指定轉送位址。**簽章金鑰分環境**：正式環境用正式環境的衍生金鑰（P5-e1），測試環境的金鑰簽不過正式環境的服務。
- **轉送**：路徑去掉前綴後轉給服務（路徑會 percent-encode；含 `.`、`..` 段落回 404）；query string 原樣；body 讀進記憶體（上限 `SERVICE_PROXY_MAX_BODY_BYTES`，預設 10 MB，超過 413）；平台用 httpx 每個請求建一個 client（逾時 `SERVICE_PROXY_TIMEOUT_SECONDS`，預設 30 秒），不跟隨 redirect，回應以串流轉回。
- **移除的請求 header**：hop-by-hop（`Connection` 與它列出的、`Keep-Alive`、`Proxy-Authenticate`、`Proxy-Authorization`、`TE`、`Trailer`、`Transfer-Encoding`、`Upgrade`）、`Host`、`Content-Length`、`Authorization`、`Cookie`、`X-Request-ID`（換成平台的），以及**所有 `X-JB-One-*`**（防偽造）與 Next.js 內部用的 `x-middleware-*`、`x-nextjs-*`，再加上平台簽的六個 header。
- **移除的回應 header**：hop-by-hop、`Set-Cookie`、`Access-Control-*`（CORS 由平台負責）。服務的狀態碼、body 與其他 header 原樣轉回。
- **日誌**只記 `app_code`、`service`、`method`、`status`、`duration_ms`，不記任何 header 或簽章；httpx 的 INFO 日誌（含完整 URL）已關閉。

| HTTP | `code` | 情境 |
|---|---|---|
| 401 | `UNAUTHORIZED` | 沒帶或無效的 token |
| 403 | `FORBIDDEN` | 測試環境：沒有應用相關權限碼，或看得到但不是專案成員 |
| 403 | `APP_ACCESS_DENIED` | 正式環境（`/prod/svc`）：在這個應用沒有任何應用角色 |
| 404 | `NOT_FOUND` | 應用代碼不存在、看不到、專案已封存、服務名稱格式不合格、路徑含 `.`／`..` |
| 413 | `PAYLOAD_TOO_LARGE` | 請求內容超過上限 |
| 502 | `SERVICE_UNREACHABLE` | 連不到服務 |
| 502 | `SERVICE_SIGNATURE_REJECTED` | 服務回 401（拒絕了平台的簽章）。不原樣轉回：前端收到 401 會當成 token 過期去 refresh，造成循環 |
| 503 | `SERVICE_NOT_DEPLOYED` | 沒有該環境的版本（測試版本；正式環境還沒發布）、沒有該環境成功的部署、`plan` 裡沒有這個服務或內容不合格 |
| 504 | `SERVICE_TIMEOUT` | 服務逾時 |

### `deployments.plan.services` 的格式（部署票要遵守的介面）

```json
{
  "services": {
    "report_api":  {"kind": "api",  "base_url": "http://jb-one-svc-1a2b3c4d5e6f708192:8000"},
    "report_page": {"kind": "page", "base_url": "http://jb-one-svc-9f8e7d6c5b4a392817:3000"}
  }
}
```

P4-f（#54）的部署步驟實際寫入的每一筆另外有 `image_digest`、`port`、`health_path`、`status`（`healthy`／`reused`／`unhealthy`／`start_failed`／`not_started`）、`detail`；代理只讀 `kind` 與 `base_url`。

`base_url` 必須是 `http`／`https`、有主機名稱、沒有帳密、query 與 fragment；不合格的項目代理視為未部署（503）並記 warning。

## 建置與品質檢查（P4-c #51）

```
POST /services/{id}/builds {branch} ─► api：解析分支 head、建 queued 的建置、排入 sandbox 佇列
                                       └► sandbox-worker：取併發名額 → building → checking → passed／failed
                                            │  Agent token 取服務目錄（Gitea API）
                                            │  Docker：base image 建 image（--network none）
                                            │  檢查容器：ruff、mypy、pytest／eslint、tsc、vitest
                                            │  worker 內：秘密掃描、Dockerfile 非 root
                                            │  掃描容器（P5-c #74）：semgrep、trivy_image、gitleaks
                                            │    → 門檻與例外判定、findings 寫 security_findings
                                            └► checks、build.* 事件、Gitea 狀態檢查（jb-one/checks）
```

### 服務清單從哪裡來

`code_services` 一列對應 manifest 的一個服務。`POST /applications/{id}/services/sync {branch}` 讀該分支的 `jb-one.manifest.json`（`validate_manifest`）新增或更新服務；manifest 沒列的既有服務不動。P4-e（#53）的 Agent 開 PR 後呼叫同一個 service 函式（`upsert_service`、`create_build(trigger="agent", pr_number=…, task_id=…)`）。

### Sandbox runner 介面（`jb_one_sandbox.SandboxRunner`）

| 方法 | 說明 |
|---|---|
| `build(repo, commit, service) -> BuiltImage` | 經 `GitClient` 取出 commit 的服務目錄（只收 UTF-8 文字檔，有檔數與大小上限），建 image；建不起來丟 `SandboxBuildError`，平台這端的問題（Docker 連不上、base image 不存在）丟 `SandboxUnavailableError` |
| `run_checks(image, service) -> list[CheckResult]` | 共同兩項（`secret_scan`、`dockerfile_user`）＋依種類三項工具；單項失敗不中斷，全部跑完回傳 |
| `start_preview(image) -> Preview`、`stop_preview(preview)` | 在 internal 預覽網路啟動服務，回平台內部網址與到期時間（API 與前端的預覽入口在之後的票） |
| `scan(image, service, *, tools=SECURITY_CHECKS) -> list[CheckResult]` | 資安掃描（P5-c #74）：`semgrep`、`gitleaks` 掃原始碼，`trivy_image` 掃剛建好的 image，每項帶 `findings`（統一格式的 `ScanFinding`）。**不判斷門檻與例外**（worker 依資料庫設定判定）：工具跑完是 `passed`，無法執行是 `error`（弱點資料庫過期時 `error_code=SECURITY_DB_STALE`）；`tools=("trivy_image",)` 用在合併後的正式 image。找不到掃描 image 丟 `SandboxUnavailableError` |
| `push(image, repository) -> str` | 把 image 推到內部 registry，回以 digest 鎖定的 `repository@sha256:…`（P4-f #54：合併後的正式 image）；推送失敗丟 `SandboxUnavailableError` |
| `release(image)` | 移除 image 與暫存來源碼（冪等，worker 一定會呼叫） |

runner 由 `RunnerFactory(git, log)` 每次建置建立一個：`git` 是只限該 repo 的 Agent token client，`log` 寫建置日誌。Docker 實作 `DockerSandboxRunner`；假實作 `jb_one_sandbox.testing.FakeSandbox`（依服務名或 `(服務名, attempt)` 回腳本化結果，秘密掃描與 Dockerfile 檢查照樣跑 repo 裡的真檔案；`Script(scan_findings=…, scan_errors=…, scan_durations=…, trivy_db_stale=…, release_scan_findings=…)` 腳本化掃描，`sandbox.scans` 記錄每次掃描的服務與工具）。

### 檢查項目

| 名稱 | 種類 | 怎麼跑 |
|---|---|---|
| `build` | 全部 | 建 image（失敗時 checks 只有這一項） |
| `secret_scan` | 全部 | worker 程序內，規則見 [SECURITY.md](SECURITY.md)「Docker Sandbox 與 sandbox-worker」與 `static_checks.py` |
| `dockerfile_user` | 全部 | worker 程序內：最後一個 stage 有 `USER` 且不是 root |
| `ruff` | api | `ruff check .` 且 `ruff format --check .` |
| `mypy` | api | `mypy .`（模板是 strict） |
| `pytest` | api | 需要資料庫時先 `alembic upgrade head`、`python tests/synthetic_data.py`，再 `pytest -q` |
| `eslint` | page | `pnpm exec eslint .` |
| `tsc` | page | `pnpm exec tsc --noEmit` |
| `vitest` | page | `pnpm exec vitest run` |
| `semgrep` | 全部 | 掃描容器：`semgrep scan --config <image 內的規則集> --metrics=off --json`（規則集 `infrastructure/docker/sandbox-security/semgrep-rules.yml`） |
| `trivy_image` | 全部 | 掃描容器：`docker save` 的 tar 交給 `trivy image --input … --skip-db-update --offline-scan --scanners vuln --ignore-unfixed`（上游沒有修正版的不判定），Trivy DB 唯讀掛載。**base image 的套件也在掃描範圍內**：base image 有已修正的 High 弱點時每次建置都會被擋，要重建 `make sandbox-images`（tag 加一） |
| `gitleaks` | 全部 | 掃描容器：`gitleaks dir /workspace --redact`（補強規則式的 `secret_scan`，兩項都保留） |

任一項 `failed` 或 `error` 整次建置 `failed`（`error_code=CHECKS_FAILED`；掃描本身無法執行時見下一節）。每項結果寫進 `code_service_builds.checks`（`{name, label, status, summary, details, duration_ms}`，`details` 是最多 40 行的重點錯誤，已遮掉秘密），並各推一個 `build.check` 事件。

**api 服務需要資料庫的測試**：服務有 `migrations/versions/*.py` 或 `tests/synthetic_data.py` 時，Sandbox 臨時啟動 PostgreSQL，測試容器拿到 `DATABASE_URL` 環境變數（`postgresql://sandbox:<隨機>@<容器>:5432/sandbox`）。合成資料一律由服務自己的 `tests/synthetic_data.py` 產生（Agent 不會拿到任何正式資料）。

### 資安掃描（P5-c #74）

掃描併入品質檢查，不另外建 Orchestrator 子圖：**掃描沒過＝建置沒過**，A06／A07 的自動修正迴圈照其他檢查失敗一樣接手（下方「自動修正迴圈」）。只改 DSL、沒有程式碼服務的版本不掃描（`app_versions.scan_status=not_applicable`）。

| 建置 | 掃描 | 沒過時 |
|---|---|---|
| `trigger=agent`／`manual` | 既有檢查之後跑 `semgrep`、`trivy_image`、`gitleaks` | 該項 `failed`、建置 `CHECKS_FAILED`，交給 Agent 修 |
| `trigger=merge`（合併後的正式 image） | `push` **之前**只跑 `trivy_image`（模板沒有 lockfile，合併後重建可能裝到不同版本的套件，不能只信 feature branch 的結果） | **不推送**；建置 `error_code=SECURITY_GATE_BLOCKED`，部署階段以同一個代碼失敗 |

- **嚴重度**：`critical`／`high`／`medium`／`low`／`unknown`；Semgrep 的 `ERROR`／`WARNING`／`INFO` 對應 high／medium／low，gitleaks 一律 high，Trivy 照原樣。
- **門檻**：`security_settings.severity_threshold`（預設 high，設定頁「設定 › 資安掃描」改）。有任何**未被例外蓋掉**、嚴重度 ≥ 門檻的 finding，該項 `failed`；`unknown` 不擋。
- **例外**：「應用＋工具＋規則 ID（＋套件，可省略）」比對；理由與到期日必填（最長 90 天）；到期或撤銷後不再生效，下一次建置再擋。命中例外的 finding 仍寫進 `security_findings`（`exception_id`），並寫稽核 `security.exception.applied`。
- **修正迴圈收到的內容**：該項 `details` 只列擋下的 finding，一行一筆「`[HIGH] semgrep py-eval-exec service/main.py:12 — 說明`」（Trivy 另附「套件 x 版本，修正版本 y」），修正指令送模型前經 Gateway 遮罩（#53）。
- **平台問題不交給 Agent**：弱點資料庫過期或不存在 → `trivy_image` 為 `error`、建置 `SECURITY_DB_STALE`；掃描工具無法執行或找不到掃描 image → `SANDBOX_UNAVAILABLE`。兩者 Gitea 狀態檢查都回報 `error`，AI 任務直接失敗（不浪費修正輪數）。弱點資料庫的更新與處理見 [OPERATIONS.md](OPERATIONS.md)「弱點資料庫（Trivy DB）」。
- **版本的掃描狀態**（`app_versions.scan_status`）：合併後產生的版本依合併建置的 `trivy_image` 結果寫 `passed`／`failed`（沒有掃描紀錄是 `not_run`）；沒有程式碼服務是 `not_applicable`；只改 DSL 而沿用測試版本 `services` 的版本沿用那一版的掃描狀態（image 沒變）。
- **API 與畫面**：`GET /builds/{id}/findings`、`GET /security/findings`、`GET /security/scans`、`GET／PUT /security/settings`、`GET／POST /security/exceptions`、`DELETE /security/exceptions/{id}`（見 [API_SPEC.md](API_SPEC.md)）；建置明細的「安全掃描發現」表、設定頁「資安掃描」（門檻、例外清單、最近掃描）、版本頁的掃描狀態。
- **A10 Security Agent**：平台邏輯、不呼叫模型（`platform_logic`，見 [AGENTS_CATALOG.md](AGENTS_CATALOG.md)）。

### base image（`make sandbox-images`）

| image | 內容 |
|---|---|
| `jb-one/sandbox-python:3.13.18-1` | `python:3.13.18-slim-trixie`＋uv 0.14.0（`/uv` 與 `/usr/local/bin/uv`）＋預熱的 uv 快取（api 模板的相依與 dev 群組、`httpx`、`openpyxl`、`python-dateutil`），`UV_OFFLINE=1` |
| `jb-one/sandbox-node:24.24-1` | `node:24.24-alpine3.25`＋pnpm 10.15.0＋預熱的 npm 快取與 pnpm store（page 模板的相依），`npm_config_offline=true` |
| `jb-one/sandbox-security:2026.12-1`（P5-c #74） | `python:3.13.18-slim-trixie`＋Semgrep 1.146.0（pip `--require-hashes`）＋Trivy 0.77.0＋gitleaks 8.30.1（官方 release 驗 sha256）＋規則集，`USER 10001`；不含弱點資料庫（ops-worker 下載到 volume `trivy-db`） |

模板 Dockerfile 以 build arg 換成這兩個 image（`PYTHON_IMAGE`＝`UV_IMAGE`＝python base、`NODE_IMAGE`＝node base），建置與檢查都離線完成。**服務要用快取裡沒有的套件會建置失敗**：改 `infrastructure/docker/sandbox-*/` 的相依清單、tag 加一（`-2`）、`make sandbox-images`，並同步 `.env` 的 `SANDBOX_*_IMAGE`。`make sandbox-images-push` 推到內部 registry（預設開發用的 `127.0.0.1:5001`），其他主機以同一個 tag 拉取。

### Gitea 狀態檢查

開始 `pending`、全部通過 `success`、檢查失敗 `failure`、Sandbox 本身不可用 `error`，context 是 `GITEA_REQUIRED_STATUS_CONTEXT`（預設 `jb-one/checks`，main 分支保護要求它）。同一個 commit 只有一個 context，所以一個 PR 只放一個服務（#40 的「每個服務一個 PR」）。

### 設定（sandbox-worker 的環境變數）

`SANDBOX_MAX_CONCURRENT_BUILDS`（2）、`SANDBOX_CPUS`（1）、`SANDBOX_MEMORY_MB`（1024）、`SANDBOX_PIDS_LIMIT`（256）、`SANDBOX_BUILD_TIMEOUT_SECONDS`（900）、`SANDBOX_CHECK_TIMEOUT_SECONDS`（600）、`SANDBOX_BUILD_NETWORK`（none）、`SANDBOX_PYTHON_IMAGE`、`SANDBOX_NODE_IMAGE`、`SANDBOX_POSTGRES_IMAGE`、`SANDBOX_MAX_SOURCE_FILES`（2000）、`SANDBOX_MAX_SOURCE_BYTES`（20 MB）、`BUILD_LOG_ROOT`、`BUILD_LOG_MAX_BYTES`；資安掃描（P5-c #74）：`SANDBOX_SECURITY_IMAGE`、`SANDBOX_SCAN_TIMEOUT_SECONDS`（600）、`SANDBOX_TRIVY_DB_VOLUME`（jb-one-trivy-db）、`SANDBOX_TRIVY_DB_DIR`（/data/trivy-db）、`SECURITY_DB_MAX_AGE_HOURS`（72）；api 另讀 `BUILD_LOG_ROOT`、`BUILD_LOG_TAIL_BYTES`。完整說明在 `.env.example`。

## 服務合約（Architect Agent 產出，#52）

服務合約是 Architect Agent（A03）讀完需求文件後交給 Owner 確認的文件：哪些需求由 Application DSL 涵蓋，哪些拆成程式碼服務。存成 `specifications` 的 `service_contract`（`content` 是 Markdown，`structured` 是下列 JSON）；確認後才會進入程式碼階段。Agent 的流程與限制見 [AGENTS_CATALOG.md](AGENTS_CATALOG.md) 的 A03，確認的 API 與權限見 [API_SPEC.md](API_SPEC.md)「AI 任務規則」的服務合約確認。

### `structured` 的結構（`schema_version` 1）

| 欄位 | 說明 |
|---|---|
| `schema_version` | 目前 1 |
| `mode` | `new`（第一版）或 `revision`（依修改意見產的新版；`change_summary` 必填） |
| `summary` | 整體說明，給 Owner 看（1～3000 字） |
| `dsl_scope` | 由 Application DSL 涵蓋的需求（字串清單，最多 50 項） |
| `services` | 要有的程式碼服務，最多 10 個；全部由 DSL 涵蓋時給空陣列（程式碼階段會 `skipped`） |
| `change_summary` | 這一版改了什麼（`revision` 才必填） |
| `open_questions` | 需要 Owner 回答的問題（最多 20 項） |

`services[]` 的欄位：

| 欄位 | 說明 | 進 codegen |
|---|---|---|
| `name`、`kind` | 服務名稱與種類（`api`／`page`），規則同「服務的形狀」 | 是（`render_service(kind, name, …)` 的參數） |
| `change` | `new`（新增服務）或 `existing`（修改既有服務） | 否 |
| `title`、`purpose`、`required_secrets` | 同「合約」 | 是，原樣 |
| `endpoints`（`{method, path, summary}`）、`routes`（`{path, title}`）、`api_service` | 同「合約」 | 是，原樣 |
| `rationale` | 為什麼 Application DSL 做不到 | 否 |
| `requirement_refs` | 對應的需求編號 | 否 |
| `tables` | 服務自己需要的資料表 `[{name, purpose}]`（`name` 為小寫英文與底線），之後 Database Agent 依此產生 migration | 否 |

「是」的欄位會原樣進 `jb_one_codegen.ServiceContract`：`ContractService.codegen_contract()` 回傳該服務的合約 dict，`ServiceContractOutput.codegen_services()` 回傳 `[(kind, name, contract)]`，可直接交給 `render_repo`。每個服務在驗證時就呼叫 `parse_contract()`，所以通過驗證的合約一定能渲染（端點路徑、保留名稱等規則與 codegen 完全一致）。

額外的規則（`submit_service_contract` 驗證，不合格以 `tool_result(is_error)` 回給模型重交）：

- `api` 服務至少一個 endpoint；`page` 服務至少一個 route。
- `page` 服務不能有 `tables`（資料表放在它呼叫的 api 服務）；同一服務的資料表名稱不可重複。
- 服務名稱在合約內不可重複。
- `change=existing` 必須是 Application 既有的服務，而且種類相同；`change=new` 不能與既有服務同名。
- `api_service` 必須指向這份合約或既有服務裡的 `api` 服務。

後續的 Agent 用 `jb_one_agents.agents.architect.contract.parse_service_contract(structured)` 讀回 `specifications.structured`（格式不符丟 `ValidationError`）。

### 確認流程

1. 需求分析成功後，架構設計階段產出 `service_contract`。合約沒有服務 → 資料庫設計、後端、前端、建置與檢查、測試環境部署 5 個程式碼階段改成 `skipped`，任務 succeeded。
2. 有服務 → 架構設計子任務與父任務 `waiting_user`，Owner 檢視後可在對話給修改意見（產新版，舊版保留），或用 `POST /specifications/{id}/confirm` 確認。
3. 確認後架構設計 succeeded、父任務回到 `queued` 並交給 worker，依序執行程式碼階段（下一節）。

## 程式碼階段（P4-e #53）

合約確認後，worker 依序執行五個階段（任務樹的子任務）；前四個在本節，最後的測試環境部署見下一節〈合併與部署〉：

```
資料庫設計（A05）── 有 tables 的 api 服務：feature branch＋模板骨架＋Alembic migration＋合成資料
   ↓
後端（A06）──────── 每個 api 服務：實作 → 開 PR → 建置與檢查 ⇄ 自動修正（最多 N 輪）
   ↓
前端（A07）──────── 每個 page 服務：同上
   ↓
建置與檢查（A11 的位置，平台邏輯）── 確認每個服務的 PR 都有通過的建置、commit 就是分支 head
   ↓
測試環境部署（A11，平台邏輯，P4-f #54）── 合併閘門 → 合併 PR → 正式 image → 新版本 → 部署
（worker 設 CODE_AUTO_MERGE_ENABLED=false 時不執行：父任務 queued＋code_status=awaiting_merge）
```

### feature branch 與 PR

- **一個服務一個 feature branch、一個 PR**：分支名稱 `ai/<父任務 id>/<服務名稱>`（含任務 id，同一個任務重新執行或 PR 意見都沿用）。
- 第一次處理服務時從 main 開出分支，提交平台模板骨架（新服務才 `render_service`；修改既有服務直接在現有程式碼上改）與合併後的 `jb-one.manifest.json`（main 既有的服務＋合約全部服務，每個分支內容相同，多個 PR 依序合併不衝突）。
- A05 先在分支上寫 migration；A06／A07 接著寫程式碼、開 PR。PR 標題 `feat(<服務>): <標題>`，描述含**這個服務的合約摘要**（種類、用途、為什麼 DSL 做不到、端點／頁面／資料表／憑證）與合約版本、任務 id。開 PR 時推 `pr.opened`。
- 建置用 #51 的流程：`code_service_builds`（`trigger=agent`、`task_id`＝後端／前端子任務、`pr_number`、`attempt`＝這個任務裡這個服務的第幾次建置）→ sandbox 佇列 → `build.*` 事件與 Gitea 狀態檢查。agents worker 只建紀錄並輪詢結果，Docker 只在 sandbox-worker。
- 服務進度（branch、PR 編號與網址）存在父任務 `input.code_services`。

### Agent 工具（ADR-0005）

定義在 `jb_one_agents/tools/code.py`，實作只透過注入的 `GitClient`（該應用 repo 的 Agent token，不是管理 token）與 `CodeRuntime.run_build`；測試用 `FakeGitClient`＋`FakeSandbox`。

| 工具 | 交給模型 | 限制 |
|---|---|---|
| `repo.read_tree`、`repo.read_file` | 是 | 只能讀這個應用 repo；單檔最多回 60,000 字 |
| `repo.write_files` | 是 | **只能寫這個任務、這個服務的 feature branch**（寫 main 或其他分支一律 `ToolDeniedError`）；路徑只能在可寫範圍（A05：`<服務>/migrations/versions/` 與 `<服務>/tests/synthetic_data.py`；A06／A07：`<服務>/`；任何人都不能改 manifest）；**服務裡平台負責的檔案寫不進也刪不掉**（api：`Dockerfile`、`.dockerignore`、`pyproject.toml`、`alembic.ini`、`migrations/env.py`、`migrations/script.py.mako`、`service/main.py`、`service/settings.py`、`service/signature.py`、`service/auth.py`、三個模板測試；page：`Dockerfile`、`.dockerignore`、`package.json`、`tsconfig.json`、`eslint.config.mjs`、`vitest.config.ts`、`proxy.ts`、`lib/signature.ts`、`lib/config.ts`、`lib/identity.ts`、`lib/api-client.ts`、四個模板測試——簽章與驗章、非 root、search_path、品質檢查設定改了就能繞過檢查）；不能有 `..`、絕對路徑；單檔 200 KB、一次 40 個檔；migration 不可以 `CREATE/DROP/ALTER SCHEMA`、`search_path`、`schema=`（只在應用自己的 schema） |
| `repo.open_pr` | 否（流程） | feature branch → main；已有開啟中的 PR 時沿用 |
| `sandbox.run_checks` | 否（流程） | 觸發建置並等結果；受建置總時限與取消檢查 |
| `sandbox.read_result` | 是 | 這個服務在這個任務裡最近一次建置 |
| `contract.read`、`dsl.read` | 是 | 已確認的合約（這個服務、整份摘要、它呼叫的 api 服務端點）與 DSL（測試版，否則正式版） |

模型看到的名稱把 `.` 換成 `_`（`repo_write_files`…），另外只有結構化輸出 `submit_work`（摘要）。**沒有 shell、資料庫、網路工具。** 每次工具呼叫（成功、拒絕、參數錯誤）寫進 `agent_executions.log`（`type=tool`：工具名稱、服務、分支、路徑與大小、commit、結果；不記檔案內容）。

### 寫程式的工具迴圈

模型每一輪必須呼叫工具（`tool_choice=any`），做完呼叫 `submit_work`。終止條件寫在程式碼：`submit_work`（這次迴圈至少要成功寫入一次）、超過 `CODE_AGENT_MAX_TURNS` 輪（預設 25，`AI_CODE_TURNS_EXCEEDED`）、回覆被截斷、Token 預算、取消。工具失敗以 `tool_result(is_error)` 回給模型（例如寫 main 被拒的理由），模型可以改正後繼續。

### 自動修正迴圈

```
建置（attempt k）── passed ─→ 下一個服務
      │ failed
      ├─ 平台問題（Sandbox 不可用、佇列、repo 未就緒、建置總時限、弱點資料庫過期）→ 階段 failed，不交給 Agent
      ├─ 已修正 N 輪 → 對話「需要人處理」＋最後錯誤，階段 failed（CODE_CHECKS_FAILED），PR 保留
      └─ 修正指令（失敗項目＋每項最多 40 行重點錯誤，資安掃描只列擋下的 finding，**經 Gateway 遮罩**）
         → 同一個 Agent 修 → 建置（attempt k+1）
```

- N＝該 Agent 的 `agents.max_retries`（A05～A07 預設 3，AI Agent 中心可調）。修正指令的遮罩後內容前 800 字與命中數寫進執行日誌（`type=fix`）。
- 修正一律交給服務的 Agent（api→A06、page→A07）；A06 也可以修正 A05 寫的 migration。
- **重新執行**（`POST /ai/tasks/{id}/retry`）：已通過且分支沒有新 commit 的服務略過；上次修正輪數用完的服務直接從上次的檢查結果開始新一輪（N 輪重新計算），不重寫；PR 已開但上次是平台問題、中途停掉或有人另外 push 了 commit 的服務，直接對分支 head 重跑檢查。
- **修改既有服務**（`change=existing`）：不渲染模板，分支從 main 開出（manifest 不用改時，等 Agent 第一次寫入才建立分支）；A05 只把「分支相對 main 新增的 migration」當成這次已寫過，已有 migration 時新的要接在最新一個後面，合約的資料表都已存在時可以不寫檔。
- **Agent 停用**：合約裡有該 Agent 要處理的服務時才要求它啟用（例如合約只有 api 服務時停用 A07 不影響任務）。

### PR 意見

Owner（或 `applications.manage`）在平台呼叫 `POST /services/{id}/pull-requests/{number}/comments`：意見留言到 Gitea 的 PR，並寫進該服務程式碼階段子任務的 `input.revisions`；任務必須停在「建置通過、待合併」或 failed。該階段與建置與檢查階段重新排入，Agent 依意見（經遮罩）修改、產生新 commit、重跑建置與自動修正，通過後再次停在待合併。

### 預算與時限

| 設定 | 預設 | 說明 |
|---|---|---|
| `agents.token_budget`（A05／A06／A07） | 300,000／600,000／600,000 | 每個階段每次執行的 Token 上限 |
| `CODE_GENERATION_TOKEN_BUDGET` | 2,000,000 | 一次生成所有程式碼階段合計的 Token 上限（用完 `budget_exceeded`，PR 保留） |
| `CODE_BUILD_TOTAL_TIMEOUT_SECONDS` | 3,600 | 一次生成所有建置合計的等待時間（超過 `timeout`／`CODE_BUILD_TIMEOUT`，PR 保留） |
| `agents.timeout_seconds`（A05／A06／A07） | 900／1,800／1,800 | 階段逾時；程式碼階段開始時寫回子任務的上限＝它＋建置總時限 |
| `CODE_BUILD_POLL_SECONDS`、`CODE_AGENT_MAX_TURNS` | 3、25 | 輪詢間隔、工具迴圈上限 |

「一次生成」＝worker 這次接手父任務起算（父任務 `input.code_run_started_at`）：合約確認、重新執行、PR 意見各算一次，所以總預算用完後重新執行或留 PR 意見還能再跑。

`llm_calls.metadata` 記 `stage`（每個 Agent 的呼叫都有）與 `service`（程式碼階段），模型管理依階段彙總成本用。

## 合併與部署（P4-f #54）

建置與檢查階段之後，worker 接著跑**測試環境部署**階段（任務樹的 `deployment`，代碼 A11，平台邏輯、不呼叫模型；A11 在 AI Agent 中心仍標「未實作」，因為建置與部署兩個階段都沒有模型）。

```
合併閘門 ─ 每個服務：有 PR、最近一次建置 passed、建置的 commit＝feature branch 目前的 head
   ↓        （建置階段已檢查一次，這裡再查一次：中間有人 push 就不合併，任務 failed「請重新執行」）
合併 PR ─ 依服務名稱順序，平台的 Gitea 管理 token、head_commit_id＝閘門檢查過的 commit
   ↓        （head 變了 Gitea 回 409、不合併）＋force_merge（略過 Gitea 分支保護：依序合併時後面的
   ↓        PR 一定落後 main）；合併前先查 PR：已經合併而且 head 就是那個 commit 時直接採用（冪等），
   ↓        被關閉時任務失敗；每個 PR 推 pr.merged、稽核 application.pr_merged
正式 image ─ 讀 main 的 jb-one.manifest.json；每個服務以 main commit 在 sandbox-worker 建置
   ↓        （code_service_builds：trigger=merge、branch main），不跑品質檢查；push 之前跑 trivy_image
   ↓        （P5-c #74），沒過不推送、任務以 SECURITY_GATE_BLOCKED 失敗；通過才 push 到內部 registry
新版本 ─ app_versions：version＋1、dsl／dsl_version 沿用目前測試版本（沒有就用最大版本號那一版）、
   ↓        services 鎖 digest、git_commit_hash＝main commit、status validated、source_task_id、
   ↓        scan_status 依合併建置的 trivy_image 結果
部署 ─ 建立 test 部署並在同一個程序執行（#82 的 schema 部署＋啟動服務 container＋健康檢查）
```

每一步的結果存在父任務 `input.release`（`merged`、`commit`、`images`、`app_version_id`、`deployment_id`），重新執行或補齊憑證後接續時不會重複合併或重建版本；部署已失敗時重新執行會對同一個版本再部署一次。

**結果**：成功 → 階段 `result.code_status=deployed`，父任務 succeeded；健康檢查失敗 → 自動退回上一版，任務 failed（「v2 部署到測試環境失敗：…；已自動退回 v1。PR 已合併，修正後請重新執行或在程式碼服務頁對 PR 留意見」）；缺應用憑證 → 階段 `waiting_user`（`waiting_reason=secrets`），IT Admin 補齊後接續。

### 正式環境的服務 container 與限制（P5-e1 #139，ADR-0020）

正式部署（`deploy_production`）在 schema 套用之後用同一個 `ServicesDeployStep` 啟動服務，差別只在環境參數：

| 項目 | 測試環境 | 正式環境 |
|---|---|---|
| 容器名稱 | `jb-one-svc-<18 hex>` | `jb-one-svc-prod-<18 hex>` |
| 標籤 | `jb-one.environment=test` | `jb-one.environment=production` |
| 應用憑證 | `app_secrets.environment=test` | `app_secrets.environment=production`（缺少時 `waiting_secrets`，補齊後自動重新部署；`PUT /applications/{id}/secrets?environment=production`） |
| `JB_ONE_SIGNING_KEY` | context `jb-one/service-signing/v1/` + code | context `jb-one/service-signing/v1/production/` + code（兩個環境金鑰不同） |
| `APP_DB_SCHEMA`、`DATABASE_URL` 樣板的 `{role}`／`{schema}` | `app_<code>_test` | `app_<code>` |
| 健康檢查 | `CODE_SERVICE_HEALTH_TIMEOUT_SECONDS` | 重試 `PROD_HEALTH_CHECK_RETRIES` 次、每次 `PROD_HEALTH_CHECK_TIMEOUT_SECONDS` 秒，另有 runtime 的應用健康檢查（`ProductionHealthStep`，錯誤碼 `APP_HEALTH_CHECK_FAILED`） |
| 切換指標 | `test_version_id` | `current_version_id`（第一次成功時 `status=published`、寫 `published_at`） |
| 失敗 | 自動退回上一版（`rollback_from`） | schema 套用後任何一步失敗都自動回復（`triggered_by=auto_rollback`、`rollback_reason`）；第一次發布沒有上一版時只標失敗並移除這次啟動的正式容器 |

- **`migrations` 標記與正式環境的限制**：合併 PR 產生新版本時，依 repo 樹在每個服務的 `app_versions.services[*]` 記 `migrations`（布林：有沒有 `<服務>/migrations/versions/*.py`）。**版本只要有任何服務的 `migrations` 為 true，或服務沒有這個欄位（P5-e1 之前建立的版本，無法確認）就不能部署到正式環境**：部署直接 `failed`（`SERVICE_MIGRATION_UNSUPPORTED`），不備份、不碰 schema、不啟動 container。原因是服務的 migration 目前測試環境也沒有執行（見〈尚未處理〉），正式環境不能沿用這個缺口；服務專用的資料庫角色與平台執行的 migration 步驟完成後，這條限制才會移除（要改寫 ADR-0020 第 7 點）。沒有資料表的服務（沒有 `migrations/versions/*.py`）不受影響。
- **正式環境的服務代理已完成（P5-e2 #77）**：`/api/v1/apps/{code}/prod/svc/...` 轉到正式環境的容器（要有應用角色、用正式環境的簽章金鑰）；舊的 `/api/v1/apps/{code}/svc/...` 是測試環境別名，見〈代理〉。代理本身仍暫放在 api，尚未搬到 runtime。

### `app_versions.services`

```json
{"report_api": {"kind": "api", "image": "127.0.0.1:5001/jb-one-apps/it_request_a1b2c3/report_api@sha256:…",
  "image_digest": "sha256:…", "port": 8000, "health_path": "/healthz", "required_secrets": ["ERP_API_KEY"],
  "build_id": "…", "migrations": false}}
```

`port`、`health_path`、`required_secrets`、`api_service` 取自 main 的 manifest；`migrations`（P5-e1 起，合併 PR 產生版本時依 repo 樹寫入）表示服務目錄有沒有 `migrations/versions/*.py`，正式部署用它判斷能不能部署。**只改 DSL 的版本不重新 build**：`create_app_version` 沒有帶 `services` 時沿用**目前測試版本**（還沒有測試版本時用最大版本號那一版）的 `services` 與 `git_commit_hash`，和合併後的版本一樣以測試版本為基準；部署時 container 指紋相同，直接沿用執行中的 container。取捨：若有新合併、還在等憑證而沒部署的版本，之後再做的只改 DSL 版本會沿用測試版本的舊 image。

### 部署流程（`deploy_flow.execute_deployment`）

手動部署（`POST /applications/{id}/deployments`）、回復（`POST …/environments/test/rollback`）與 AI 任務的部署階段都走同一個流程（測試環境）。**正式環境**（P5-e1 #139）用同一套 `deploy_flow.execute_deployment` 與 `ServicesDeployStep`，但只由內部函式 `jb_one_worker.production.deploy_production`／`rollback_production` 觸發（沒有公開端點），前面多了備份與回復前的 dry-run，後面多了應用健康檢查，見下方〈正式環境的服務 container〉：

1. **等待憑證**：目標版本需要、但 `app_secrets` 還沒設定的憑證 → 部署 `waiting_secrets`，不呼叫 runtime、不啟動 container。
2. `DeploymentRunner(resources, steps=[ServicesDeployStep])`（#82 的介面，不變）：runtime 套用 schema → 部署步驟啟動服務 → 成功才切換 `test_version_id`。
3. 成功推 `deploy.completed`。
4. 部署步驟失敗（`SERVICE_START_FAILED`、`SERVICE_HEALTH_CHECK_FAILED`、`STEP_TIMEOUT`）→ 自動退回：建立 `rollback_from`＝失敗版本、`app_version_id`＝目前測試版本的部署並執行，推 `deploy.rolled_back`、稽核 `application.rolled_back`。沒有上一版（第一次部署）就只標失敗。

### 服務 container（`ServicesDeployStep` → sandbox-worker）

agents worker 沒有 Docker socket，所以部署步驟用 `DispatchAndPollStep` 範本：組好每個服務的環境變數、整包用 `SecretCipher` 加密 → `jb_one.run_service_deploy`（`sandbox` 佇列）→ 輪詢 sandbox-worker 寫在 Redis 的結果（`SERVICE_DEPLOY_REDIS_KEY_PREFIX:result:<job>`，保留 1 天）。

| 環境變數 | 內容 |
|---|---|
| `JB_ONE_APP_CODE`、`JB_ONE_SERVICE_NAME` | 應用代碼、服務名稱 |
| `JB_ONE_SIGNING_KEY` | `derive_app_signing_key(SERVICE_SIGNING_SECRET, app_code, environment)`（主金鑰不注入；正式環境的 context 不同） |
| `APP_DB_SCHEMA` | 測試 `app_<code>_test`、正式 `app_<code>`（#82、P5-e1 建立的 schema） |
| `DATABASE_URL` | `CODE_SERVICE_DATABASE_URL_TEMPLATE`（`{role}`、`{schema}`、`{code}`；正式環境的 `{role}`／`{schema}` 是 `app_<code>`）；沒設定就不注入，見〈尚未處理〉 |
| `PORT` | manifest 的 port |
| `API_SERVICE_URL` | page 服務：同版本 `api_service` 的 `base_url` |
| manifest 的 `required_secrets` | 只注入**這個服務**宣告的應用憑證，且只取**同一個環境**的值（測試容器用測試憑證、正式容器用正式憑證） |

sandbox-worker 端（`service_deploys.ServiceDeployer`）：

- 容器名稱 `jb-one-svc-<18 hex>`（測試環境；P4-f 起不變）＝`sha256(應用代碼/服務/指紋)`，指紋＝image digest＋環境變數的雜湊；**正式環境**是 `jb-one-svc-prod-<18 hex>`，並加標籤 `jb-one.environment=production`（測試是 `test`；P5-e1 之前建立的沒有標籤，視為測試），所以兩個環境不會撞名。同名而且執行中就沿用（只改 DSL、回復時舊版還在跑）；換 image 或換憑證一定是新 container。
- 啟動參數（`ContainerSpec`）：`user 10001:10001`、`read_only`、`/tmp` tmpfs（`nosuid,nodev,noexec,size=64m`）、`cap_drop ALL`、`no-new-privileges`、`CODE_SERVICE_MEMORY_MB`／`CODE_SERVICE_CPUS`／`CODE_SERVICE_PIDS_LIMIT`、只 expose manifest port、不發布到主機、只接 `CODE_SERVICE_NETWORK`、`restart unless-stopped`。image 依 digest 拉取。
- 健康檢查：`http://<容器名稱>:<port><health_path>`，`CODE_SERVICE_HEALTH_TIMEOUT_SECONDS` 內回 2xx。
- 全部健康 → 回報成功，**不移除舊版**；任一失敗或任何例外 → 只移除這次新建的 container，舊版繼續服務。
- 舊版的移除：部署成功、`test_version_id`（正式環境是 `current_version_id`）已經切到新版之後，`deploy_flow` 另派一份清理工作（`jb_one.run_service_cleanup`），移除同應用、**同一個環境**不在新版名單上的 container（測試部署不動正式容器，反之亦然；世代 key 也分環境）。派送失敗時，多出來的 container 會在下一次成功部署的清理時移除。
- 同一個應用的工作互不干擾：部署步驟派工時把 `SERVICE_DEPLOY_REDIS_KEY_PREFIX:latest:<應用代碼>` 設成這次的部署 id（世代）；sandbox 端在開始、回報成功前、清理前都檢查世代，比較舊的工作（例如逾時後還在排隊、已經自動退回）直接放棄、只移除自己新建的 container。工作另有期限（＝部署步驟的等待上限），過了就不執行。同一個應用的啟動與清理以 Redis 鎖排成一列（等待上限 `CODE_SERVICE_LOCK_WAIT_SECONDS`）。
- image 必須是 `CODE_SERVICE_REGISTRY` 底下、以 digest 鎖定（`repository@sha256:…`），否則不啟動（`SERVICE_IMAGE_REJECTED`）。

### 應用憑證（`app_secrets`）

manifest 的 `required_secrets`（例如 `ERP_API_KEY`）由 IT Admin（`app_secrets.manage`）在 `PUT /applications/{id}/secrets` 填寫，Fernet 加密存放；API、稽核、日誌、部署計畫只有名稱。缺憑證時部署停在 `waiting_secrets`，補齊後 api 把部署改回 `queued` 重新交給 worker（AI 任務在等的就讓部署階段重新排入）。保留名稱（`JB_ONE_*`、`DATABASE_URL`、`APP_DB_SCHEMA`、`API_SERVICE_URL`、`PORT`）不能設定。

### 回復與版本比較

- `POST /applications/{id}/environments/test/rollback`（`app_version_id`）：Project owner 或 `applications.manage`；建立 `rollback_from`＝目前測試版本的部署，同一個部署流程重新啟動該版本的服務。
- `GET /applications/{id}/versions/compare?from=&to=`：每個服務的 image digest 與兩版 `git_commit_hash` 之間該服務目錄的檔案差異（`jb_one_git.diff_commits`：`get_tree` 比 blob sha、`read_file`＋difflib；`GitClient.get_diff` 只能取 PR 的 diff），以及 DSL 的 JSON 差異。
- `POST /applications/{id}/publish`：固定 410 `PUBLISH_ENDPOINT_REMOVED`（P5-e2 #77）；正式發布改走發布申請與核准（`POST /applications/{id}/releases`，見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)，ADR-0008）。

### 設定

| 變數 | 誰讀 | 說明 |
|---|---|---|
| `CODE_AUTO_MERGE_ENABLED` | worker | 預設 true；false＝緊急停用自動合併 |
| `GITEA_ADMIN_TOKEN` | worker | 合併 PR（沿用 api 的同一個值） |
| `CODE_SERVICE_DATABASE_URL_TEMPLATE` | worker | 服務的 `DATABASE_URL` 樣板（選填） |
| `CODE_SERVICE_DEPLOY_TIMEOUT_SECONDS`、`CODE_SERVICE_DEPLOY_POLL_SECONDS` | worker | 等服務啟動與健康檢查的上限與輪詢間隔 |
| `CODE_SERVICE_REGISTRY`、`CODE_SERVICE_REPOSITORY_PREFIX` | sandbox-worker | 正式 image 推到哪裡（主機 Docker daemon 連得到的位址） |
| `CODE_SERVICE_NETWORK` | sandbox-worker、compose | 服務 container 唯一連接的 internal 網路 |
| `CODE_SERVICE_HEALTH_TIMEOUT_SECONDS`、`CODE_SERVICE_MEMORY_MB`、`CODE_SERVICE_CPUS`、`CODE_SERVICE_PIDS_LIMIT` | sandbox-worker | 健康檢查時限與資源上限 |
| `CODE_SERVICE_LOCK_WAIT_SECONDS` | sandbox-worker | 同一個應用的服務工作排隊等待的上限 |

## 測試

| 指令 | 內容 |
|---|---|
| `make test` | 快速測試，不需要網路：渲染檔案集合與決定性、Dockerfile 非 root、不合格合約、manifest、簽章、**api 模板在程序內執行**（`/healthz` 免簽章；`/whoami` 無簽章、簽章錯、過期各回 401）、代理單元與整合測試（整合測試需要 PostgreSQL／Redis） |
| `make test-templates` | 對渲染出的 api 與 page 服務真的跑工具鏈：api 跑 `uv sync`、`ruff check`、`ruff format --check`、`mypy`、`pytest`；page 跑 `pnpm install`、`lint`、`typecheck`、`test`。需要 uv、Node 24、pnpm 10.15，第一次要連網；不涵蓋 `next build` 與 docker build（Sandbox 票 P4-c） |

`scripts/code-service-smoke.py`（手動，CI 不跑）：在同一個程序串起合約→程式碼→建置→合併→正式 image→部署→升級→回復，真 Gitea、真 Docker、真模型各用環境旗標啟用，沒設就略過那一段，用法與結果見 [DEVELOPMENT.md](DEVELOPMENT.md)「code-service-smoke」。

工具鏈測試用 `RUN_TEMPLATE_TOOLCHAIN=1` 啟用，沒設時 skip；設了但工具不存在會失敗，不會默默通過。CI 另有 `templates` job 必跑。

程式碼階段（P4-e）：`make test` 跑 `apps/agent-engine/tests/test_engine_code_agents.py`（假 Provider＋`FakeGitClient`＋`FakeSandbox`：A05→A06→建置與檢查、修正迴圈與遮罩、輪數用完、平台錯誤、重新執行、PR 意見、工具邊界、Token 預算、輪數上限）與 `apps/api/tests/test_code_agents.py`（真 PostgreSQL／Redis：合約確認到待合併、修正、需要人處理與 SSE `build.failed`、PR 意見 API、Token 總預算、建置總時限、取消、Agent 停用）。

合併與部署（P4-f）：`make test` 跑 `apps/api/tests/test_release_deploy.py`（真 PostgreSQL／Redis＋runtime ASGI＋假 Gitea／Sandbox／container runtime／Provider：待合併到 PR merged、digest 寫進新版本、測試環境指向新版、`deploy.completed`、任務 succeeded；健康檢查失敗自動退回與 `deploy.rolled_back`；手動回復與 403；等待憑證到 IT Admin 填入後成功、憑證不外流；container 啟動參數；版本比較與只改 DSL 不重建；publish 501）、`test_release_migration.py`（0018 可升可降）、`test_version_compare_unit.py`、`apps/agent-engine/tests/test_engine_deploy_stage.py`（合併閘門擋下沒建置的 commit、接續、退回訊息）與 `apps/worker/tests/test_service_deploys_unit.py`（沿用、部署不停舊版而由清理移除、失敗或例外只移除新建的、世代與期限、registry 限制）、`apps/runtime/sandbox/tests/test_service_containers.py`（以 mock 的 docker client 斷言實際交給 Docker 的隔離參數）。

資安掃描（P5-c #74）：`apps/runtime/sandbox/tests/test_security_scan.py`（三種工具輸出解析、弱點資料庫新鮮度、假 runner 的腳本化、Docker 實作以 mock 的 docker client 斷言掃描容器的隔離參數）、`apps/api/tests/test_security_scan.py`（High 擋下、Medium 放行、unknown 不擋、例外命中放行與稽核、例外到期與撤銷後再擋、DB 過期 `SECURITY_DB_STALE`、findings 可見性、設定與例外的權限）、`test_code_agents.py`（掃描沒過交回 A06、第 2 輪通過、修正指令遮罩）、`test_release_deploy.py`（merge image 掃描沒過不 push、部署 `SECURITY_GATE_BLOCKED`、版本 scan_status）、`test_security_migration.py`、`test_security_db_refresh.py` 與 `apps/worker/tests/test_security_db_unit.py`。真 Docker＋真 Trivy DB 見 [OPERATIONS.md](OPERATIONS.md)「弱點資料庫（Trivy DB）」的驗證指令。

建置與品質檢查（P4-c）：`make test` 跑 `apps/runtime/sandbox/tests`（秘密掃描命中與不誤殺、Dockerfile、假 runner、輸出解析）與 `apps/api/tests/test_code_services.py`（假 Gitea＋假 runner＋Celery eager：狀態機與 SSE 序列、腳本化失敗、Gitea 狀態、併發排隊、重試、diff、權限矩陣）。**Docker 的真實流程只在 `scripts/code-service-smoke.py`**（`JB_ONE_CODE_SERVICE_SMOKE=1` 才執行，CI 不跑），見 [DEVELOPMENT.md](DEVELOPMENT.md)「code-service-smoke」。

## 尚未處理

- **page 服務在瀏覽器裡怎麼用**：代理用 Bearer token 認證，瀏覽器直接開頁面或用 iframe 載入都帶不到 token；Next 的 basePath 與對外前綴也還沒定。等 Phase 3 runtime（#82）決定嵌入方式（短效 token、cookie 或 iframe）。目前只保證 API 型呼叫可用。
- **模板沒有 lockfile**（`uv.lock`、`pnpm-lock.yaml`）：版本範圍和平台對齊，但 build 結果可能不同。Dockerfile 有 lock 就 `--frozen`，沒有就一般安裝（Sandbox 內離線、從 base image 快取解析）。P4-c、P4-e 都沒有自動產生 lock 並提交回應用 repo（Agent 沒有 shell，產不出 lock；之後可以讓 Sandbox 產生後由平台提交）。
- **預覽**：runner 有 `start_preview`／`stop_preview`，但 `POST /services/{id}/preview` 與前端按鈕在之後的票。
- **重放**：簽章不涵蓋 method、path、body（見上）。要更嚴的話可以改簽 method＋path，代價是編碼要正規化。
- **服務的資料庫帳號**（P4-f）：#82 的 `app_<code>_test` 是 NOLOGIN、沒有密碼，平台沒有發給服務的資料庫帳密；`DATABASE_URL` 目前只能由維運另外建立可登入的角色後填 `CODE_SERVICE_DATABASE_URL_TEMPLATE`。之後由 runtime 為每個應用建立服務專用的登入角色。
- **網路**（P4-f）：所有應用的服務共用一個 internal 網路 `code-services`，彼此連得到；之後改成每個應用一個網路。
- **Docker 真實流程**（P4-f、P4-h）：CI 沒有真 Docker 的測試；`scripts/code-service-smoke.py`（手動）在 P4-h 涵蓋了真 Gitea、真 Docker 的建置與檢查、合併、正式 image 與 push、container 啟動與健康檢查、簽章請求、升級與回復（模型是腳本化的）。沒有涵蓋：經 Celery 的 sandbox-worker（掛 socket 的容器內執行）、`ServiceDeployer` 的 Redis 世代與鎖、compose 的 `code-services` 網路、平台資料庫的版本與部署狀態機。
- **服務資料表在測試與正式環境都沒有被建立**（P4-h 核對發現；P5-e1 起正式環境直接擋下有 migration 的版本，見〈正式環境的服務 container 與限制〉）：A05 寫的 Alembic migration 只在 Sandbox 的臨時 PostgreSQL 裡跑過（驗證用）；測試環境部署只由 runtime 套用 DSL 的 schema，服務 container 啟動時（`uvicorn`）與部署流程都沒有執行 `alembic upgrade`，所以有資料表的 api 服務在測試環境沒有自己的資料表。需要一個由平台執行的「服務 migration」部署步驟（用服務專用的資料庫角色，見上一條）。
- **服務 container 沒有對外網路**（P4-h 核對發現）：`code-services` 是 internal 網路（沒有對外路由，這是隔離設計），所以服務**不能呼叫公司內部其他系統的 API**（#40 user story 12）；憑證注入已完成，但外連的網路路徑（例如只放行設定的 base URL 的 egress proxy）還沒設計，待 owner 決定。
- **服務 API 的 DSL 權限檢查**：代理只驗證「專案成員」並簽章使用者與部門身分；依 DSL 的應用角色決定誰能呼叫服務的哪個端點，要等 runtime 承接代理後在那一層做（#40 user story 14 部分完成）。
- **前端**：版本頁（比較、回復）、憑證設定頁、工作區部署事件已在 #55（#122、#127）完成；瀏覽器端沒有實機（Playwright）驗證，只有 vitest。預覽網址只顯示代理路徑（`/api/v1/apps/{code}/svc/{service}/`），不是可點的連結。
