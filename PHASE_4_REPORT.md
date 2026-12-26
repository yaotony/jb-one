# Phase 4 報告：程式碼服務

日期：2026-12-26　｜　範圍：issue #40（子票 #47、#49、#51、#52、#53、#54、#55、#58）

## 摘要

Phase 4 的程式、前端與文件已完成：DSL 做不到的需求，會由 Architect Agent 拆成**程式碼服務**並產出服務合約，Project Owner 確認後，Database／Backend／Frontend Agent 在內部 Gitea 的應用 repo 開 feature branch 與 PR 寫程式，平台在 Docker Sandbox 建置與品質檢查（失敗自動修正、有輪數與預算上限），通過後合併 PR、建正式 image 推到內部 registry、產生鎖定 image digest 的新應用版本並部署到測試環境（缺應用憑證時等待、健康檢查失敗自動退回、可手動回復）；工作區與應用程式中心可看階段、建置、diff、版本比較與回復。正式環境發布、QA 與資安閘門留給 Phase 5，發布端點固定回 501。

但 **#40 的驗收尚未通過**：

1. **驗收劇本沒有在真環境跑過。** 「對 MVP 追加一個 DSL 做不到的需求，平台能生成程式碼服務、在 Sandbox 通過檢查、部署到測試環境，而且在應用裡實際可用」需要 Phase 3 的 DSL 生成流程（#86，仍是 open）與真模型；目前應用的第一個 DSL 版本要用 `make import-example-dsl` 匯入，沒有 DSL 版本時部署階段以 `DEPLOY_NO_DSL` 失敗。
2. **真模型沒有跑過。** 所有流程測試都用假 Provider；服務合約與程式碼的**品質**（Architect 拆得對不對、A06／A07 寫的程式碼能不能通過檢查、自動修正有沒有效）沒有任何證據。
3. **整套平台（compose 全開、經 Celery 的 sandbox-worker）沒有一起啟動過。** 本 PR 補上的 smoke 在同一個程序內用真 Gitea、真 Docker、真 registry 跑完整流程（腳本化模型），但沒有經過 api、資料庫、Celery 與 sandbox-worker 容器。
4. 兩個 user story 在核對時發現**實際上做不到**（見第 5、8 節）：服務的資料表在測試環境不會被建立（沒有人執行服務的 migration）、服務 container 沒有對外網路（不能呼叫公司內部其他系統）。

## 1. 已完成

| 票 | PR | 內容 |
|---|---|---|
| #47 | #101 | P4-a：`applications`／`app_versions`／`deployments`／`app_role_assignments`／`app_repositories`（migration 0009，照 Phase 3 #44 的欄位定義）、Gitea 與 registry 進 compose、`integrations/git` 與假實作、建立 Project 時自動建應用 repo（分支保護、限定 repo 的 Agent token，Fernet 加密存放）、權限碼 `applications.read`／`manage`、`contracts.confirm`、`gitea.admin` |
| #49 | #108 | P4-b：服務模板（api＝FastAPI、page＝Next.js）、manifest、DSL 引用語法、簽章協定 v1、api 代理（暫放 api） |
| #51 | #112 | P4-c：Docker Sandbox runner、品質檢查與秘密掃描、`code_services`／`code_service_builds`（migration 0011）、建置 API、sandbox-worker、程式碼服務分頁、`scripts/code-service-smoke.py`（建置段） |
| #52 | #116 | P4-d：A03 Architect 的服務合約子圖、`service_contract` 文件、任務狀態 `skipped`（migration 0012）、確認流程、前端合約預覽與確認 |
| #53 | #121 | P4-e：A05／A06／A07、Agent 工具（只能寫自己的 feature branch）、自動修正迴圈、PR 留意見、`llm_calls.metadata`（migration 0017）、程式碼階段的 Token 與建置時間上限 |
| #54 | #125、#126 | P4-f：合併閘門與合併、正式 image、`app_versions` 鎖 digest、測試環境部署與自動退回、手動回復、版本比較、`app_secrets` 與 `app_secrets.manage`（migration 0018）、發布端點 501 |
| #55 | #122、#127 | P4-g：工作區程式碼階段清單與通知、PR 留意見、模型管理頁成本分項；版本頁、兩版比較、回復、憑證設定頁、部署事件 |
| #58 | 本 PR | P4-h：文件對照程式碼核對與補齊、`PHASE_4_REPORT.md`、smoke 腳本擴充成完整流程、Phase 4 權限矩陣測試、smoke 發現的兩個問題的修正（第 8 節） |

## 2. 專案目錄與資料（Phase 4 後的變化）

```
apps/agent-engine     新增 A03 contract 子圖、A05／A06／A07、agents/code/（工作區、工具迴圈、修正迴圈、建置與部署階段）、tools/code.py
apps/worker           新增 DbCodeRuntime、DbReleaseRuntime、builds（sandbox-worker）、deploy_flow、service_deploys
apps/generator/code   新增（jb_one_codegen）：模板、manifest、簽章
apps/runtime/sandbox  新增（jb_one_sandbox）：Docker runner、container 啟動參數、秘密掃描
apps/runtime          jb_one_runtime 由 Phase 3 #82 建立，Phase 4 只加了插入「服務部署步驟」的介面使用
integrations/git      新增（jb_one_git）：Gitea client 與記憶體假實作
database/             migration 0009、0011、0012、0017、0018（Phase 4）；目前共 37 張資料表
infrastructure/docker Sandbox base image（python、node）
scripts/              code-service-smoke.py（完整流程，手動）
```

資料表：`applications`（加 `gitea_repo`）、`app_versions`（加 `services`、`git_commit_hash`）、`deployments`（`plan.services`、狀態 `waiting_secrets`）、`app_repositories`、`code_services`、`code_service_builds`、`app_secrets`；`specifications.document_type` 加 `service_contract`、`agent_tasks.status` 加 `skipped`、`llm_calls.metadata`。端點、SSE 事件、錯誤碼見 `docs/API_SPEC.md`，表與欄位見 `docs/ERD.md`，流程圖見 `docs/CODE_SERVICES.md`。

## 3. 技術版本（Phase 4 新增，依 lockfile 與 image tag）

| 項目 | 版本 |
|---|---|
| Gitea | `gitea/gitea:28.5.0-rootless`（SQLite） |
| registry | `registry:3.1.5` |
| docker SDK（python） | 7.2.0 |
| cryptography（Fernet） | 51.0.1 |
| Sandbox base image | `jb-one/sandbox-python:3.13.18-1`、`jb-one/sandbox-node:24.24-1`（本機建置，只鎖 tag） |
| 服務模板 | api：FastAPI／uv／Python 3.13；page：Next.js 16／pnpm 10.15／Node 24 |

其餘同 `PHASE_0_REPORT.md`、`PHASE_2_REPORT.md`。

## 4. 測試與檢查結果（2026-12-26，本 PR 的最後一個 commit）

### CI（GitHub Actions）：已恢復執行

Phase 0～2 報告寫的「CI 一次都沒有實際執行」已不成立：main 的 push（`d3d1ee8`，P4-g 第二部分，run [51923896149](https://github.com/yaotony/jb-one/actions/runs/51923896149)）六個 job（backend、infrastructure、e2e、restore-drill、frontend、templates）全部 success。最近 15 個 run 是 8 success、5 failure、2 cancelled（failure 與 cancelled 沒有逐一檢視原因，本報告不對它們下結論）。本 PR 的 CI 結果以 PR 頁面為準。

### 本機驗證（臨時 PostgreSQL 18＋fakeredis，`REQUIRE_SERVICES=1`，跑完都已確認結束）

| 指令 | 結果 |
|---|---|
| `make lint` | ruff check、`ruff format --check`（465 個檔案）通過；mypy 三組通過（237／20／198 個檔案） |
| 後端 pytest（`make test` 的同一組 testpaths，共 1541 個） | **1539 passed、2 skipped**（2 個是預設不跑的模板工具鏈測試）。單一 `make test` 超過 10 分鐘（約 7 分鐘的整合測試加上其餘），所以分成四次前景執行（`tests/test_a*`＋`test_b*` 217 個、其餘四批 715＋230＋377 個，全部通過，加總剛好是收集到的 1541） |
| `make test-templates`（對渲染出的 api 與 page 服務真的跑工具鏈） | `2 passed`（含本 PR 修改的 `tests/test_openapi.py` 模板） |
| `alembic upgrade head`、`alembic check` | No new upgrade operations detected |
| `rtk proxy pnpm lint`、`pnpm typecheck` | 通過 |
| `pnpm test` | shared-types 59 passed；web 50 個檔案、499 passed |
| `COMPOSE="docker compose --env-file .env.example" make config` | 通過；`scripts/check-compose.sh`（載入 `.env.example`）全部通過，含第 10 項 `code-services` 網路 |

本 PR 新增的測試：`apps/api/tests/test_phase4_permission_matrix.py`（59 個：五個 Phase 4 權限碼 × 七個內建角色；十七個端點；3 種關係 × 7 個角色＝21 組，每組跑全部端點）、`apps/api/tests/test_code_service_smoke_script.py`（6 個：沒設旗標不動作、旗標缺設定回 2、離線流程跑完每個段落、CI workflow 不含 smoke 腳本）、`apps/runtime/sandbox/tests/test_sandbox_runners.py` 的 push digest 三個。

### `scripts/code-service-smoke.py` 的真實環境執行（本機，Docker Desktop 29.9.3 containerd image store，linux/arm64）

用 `docker run` 起一個臨時的 `gitea/gitea:28.5.0-rootless`（SQLite，環境變數與 compose 相同、`cap_drop ALL`）與腳本自己起的臨時 `registry:3.1.5`，跑完全部移除（沒有殘留的 container、網路、volume 或 image）。**模型是腳本化的（假 Provider，沒有呼叫任何真模型）**。

| 情境 | 結果 |
|---|---|
| 離線（假 Gitea、假 Sandbox） | 全部通過（約 1 秒） |
| 假 Gitea＋真 Docker，`--kind api` | contract、code、merge、release、deploy、upgrade、rollback 全部通過（103.9 秒） |
| **真 Gitea＋真 Docker＋真 registry，`--kind api`** | 全部通過（112.2 秒）：合約 → A06 寫程式、PR #1、Sandbox 的 ruff／mypy／pytest 全過 → 管理 token 合併（鎖 head commit、force）→ main commit 建正式 image 推 registry 取得 digest → 服務 container 啟動（user 10001、唯讀、`cap_drop ALL`、不發布 port、只接 internal 網路）、健康檢查、簽章請求 200／沒簽章 401 → v2（改一行、PR #2、建置、合併、新 digest）部署後移除 v1 → 壞版本（簽章金鑰太短）健康檢查失敗只移除新 container、v2 仍健康 → 手動回復到 v1（本機 image 先清掉，從 registry 依 digest 拉回） |
| 真 Gitea＋真 Docker＋真 registry，`--kind page --skip-upgrade` | contract、code（eslint／tsc／vitest／`next build`）、merge、release、deploy 全部通過（139.1 秒） |
| 真模型（`JB_ONE_SMOKE_MODEL=1`） | **沒有執行**。只驗證了接線：沒有 key 回 2；假 key 加連不上的 base URL 會走到 AI Gateway 並以 `ProviderUnavailableError` 明確失敗 |

這次執行同時發現並修正了兩個問題，見第 8 節。smoke **沒有**涵蓋的部分：經 Celery 的 sandbox-worker（掛 socket 的容器內）、`ServiceDeployer` 的 Redis 世代鎖、compose 的 `code-services` 網路與 compose 的 registry、平台資料庫的版本與部署狀態機、api 代理、需要資料庫的 Sandbox 路徑（服務有 migration 時臨時啟動 PostgreSQL；腳本化的合約沒有資料表）。

## 5. #40 user stories 對照

狀態：**完成**＝程式與測試完成；**部分**＝缺一塊；**未做**。標 `*` 的完成項目，品質取決於模型，**真模型沒有驗證過**。共 57 條：完成 44、部分 12、未做 1。

| # | 摘要 | 狀態 | 說明 |
|---|---|---|---|
| 1 | 自動判斷 DSL 做得到／做不到 | 完成* | A03 |
| 2 | 先列出服務、API 與頁面、DSL 做不到的理由 | 完成* | 合約文件與預覽 |
| 3 | Project Owner 確認或給修改意見 | 完成 | 修改意見產新版，舊版保留 |
| 4 | DSL 全涵蓋時跳過程式碼階段 | 完成 | `skipped` |
| 5 | 合約存成固定格式文件版本 | 完成 | 結構化 JSON；「OpenAPI 摘要」是 `endpoints[]`，沒有完整 OpenAPI 文件 |
| 6 | 修改需求時判斷改既有或新增服務 | 完成* | `change=existing／new` |
| 7 | 技術棧 FastAPI／Next.js／PostgreSQL | 完成 | |
| 8 | 固定專案模板 | 完成 | `jb_one_codegen`；`make test-templates` 通過 |
| 9 | Database Agent 產生 migration，只在應用 schema 建表 | **部分** | migration 產生、限制只在應用 schema（工具層擋 `CREATE SCHEMA` 等）、在 Sandbox 的臨時資料庫驗證；**測試環境沒有任何步驟執行服務的 migration**，有資料表的服務部署後沒有表 |
| 10 | API 自帶 OpenAPI、輸入驗證、錯誤處理 | 完成* | 模板與 A06 prompt |
| 11 | 附單元測試與整合測試 | **部分** | pytest 端點測試與 page 的 vitest；沒有要求需要資料庫的整合測試 |
| 12 | 服務能呼叫公司內部其他系統 API | **部分** | 憑證注入完成；服務 container 在 internal 網路**沒有對外路由**，實際外連做不到 |
| 13 | 憑證由平台注入，不寫進程式碼、不給 Agent | **部分** | `app_secrets` 完成；服務連應用資料庫的 `DATABASE_URL` 只能靠維運另外建角色填 `CODE_SERVICE_DATABASE_URL_TEMPLATE` |
| 14 | API 要求平台簽的使用者身分，並依 DSL 權限檢查 | **部分** | 簽章身分完成（無簽章 401）；DSL 應用角色的檢查沒做，代理只驗證專案成員 |
| 15 | 建立 Application 時自動建應用 repo | 完成 | 建立 Project 時就建立（比 #44 早） |
| 16 | feature branch＋PR，不能直接推 main | 完成 | 工具層與 Gitea 分支保護兩道 |
| 17 | Agent 的 Gitea 權限只限該 repo、main 有分支保護 | 完成 | 受限帳號＋repo 專屬 token；真 Gitea 驗證過 |
| 18 | 平台看 PR diff | 完成 | `GET /builds/{id}/diff` 與前端 diff 檢視器 |
| 19 | 比較兩版的程式碼服務與 DSL 差異 | 完成 | `versions/compare` 與版本頁 |
| 20 | 對 PR 留意見並要求 AI 修改 | 完成 | 後端與前端 |
| 21 | Gitea 在 compose，資料目錄納入備份清單 | **部分** | compose 完成；備份流程沒有包含 `gitea-data`、`gitea-config`（風險表已列） |
| 22 | 工程師用自己的帳號登入 Gitea | **部分** | Gitea 本機帳號（不開註冊、無 SSO）要由管理員在 Gitea 手動建立並授權；平台沒有管理畫面，沒有驗證過 |
| 23 | 每個 PR 自動建 image、跑格式／型別／單元測試 | 完成 | 真 Docker 驗證過（api 與 page 兩種） |
| 24 | Sandbox 沒有對外網路、沒有正式資料庫、有資源上限 | 完成 | `--network none`、資源與時限；smoke 驗證過 |
| 25 | 測試用資料庫是臨時建立、合成資料 | 完成 | 需要資料庫的路徑沒有在真 Docker 跑過（見第 6 節） |
| 26 | 檢查失敗時 AI 自動修正 | 完成* | 假 Provider 測試；真模型修正能力沒驗證 |
| 27 | 修正有次數上限，超過標「需要人處理」 | 完成 | 預設 3 次 |
| 28 | 看建置步驟、耗時、檢查結果與日誌 | 完成 | 程式碼服務分頁 |
| 29 | 在 Sandbox 啟動服務並從平台點「預覽」 | **未做** | runner 有 `start_preview`／`stop_preview`；沒有 API 與前端按鈕 |
| 30 | 同時 Sandbox 數量有上限，超過排隊 | 完成 | `SANDBOX_MAX_CONCURRENT_BUILDS` |
| 31 | base image 由平台預製並鎖版本 | 完成 | 只鎖 tag，沒鎖 digest |
| 32 | Sandbox 用過即丟 | 完成 | smoke 確認沒有殘留 |
| 33 | 檢查通過後自動合併並記 commit | 完成 | 真 Gitea 驗證過 |
| 34 | 合併後建正式 image 推到內部 registry | 完成 | 用臨時 registry 驗證；compose 的 registry 沒有實際用過 |
| 35 | `app_versions` 鎖 DSL 版本與服務 image digest | 完成 | |
| 36 | 新版本自動部署到測試環境，DSL 引用的路徑代理到服務 | **部分** | 部署完成；代理暫放 api，沒有搬到 Metadata Runtime |
| 37 | container 只拿該應用 DB Role 連線與該服務的憑證 | **部分** | 憑證只注入宣告它的服務；DB 帳號沒有 per-app 登入角色（#82 的角色是 NOLOGIN） |
| 38 | 健康檢查失敗自動退回上一版 | 完成 | 假 container runtime 的整合測試；容器層用真 Docker 驗證過 |
| 39 | 手動把測試環境退回任一先前版本 | 完成 | |
| 40 | 發布入口標示「Phase 5 提供」且不可按 | 完成 | 端點 501、按鈕 disabled |
| 41 | 只改 DSL 的版本不重新 build 服務 | 完成 | 沿用測試版本的 `services` |
| 42 | 右欄階段清單真的會跑 | 完成 | 兩個部分的前端（#122、#127） |
| 43 | 每個階段顯示 Agent、Token、成本、結果連結 | 完成 | |
| 44 | 「程式碼服務」分頁：服務、版本、最新建置、預覽網址 | **部分** | 預覽網址只顯示代理路徑，不是可點的連結（沒有預覽端點） |
| 45 | 點進服務看建置歷史、PR、diff、日誌 | 完成 | |
| 46 | 版本頁顯示 DSL 版本與服務 digest，可比較 | 完成 | |
| 47 | 建置失敗、需要人處理、部署完成的通知 | 完成 | 工作區通知 |
| 48 | Architect、Database、Backend、Frontend 變成可啟用、可調整 | 完成 | A03、A05～A07 |
| 49 | 工具寫在程式碼且畫面看得到清單 | **部分** | 工具在程式碼、有列舉測試；畫面只有「由程式碼定義」的備註，沒有工具清單（任務日誌看得到工具呼叫） |
| 50 | 工具裡沒有連正式資料庫或讀正式資料的工具 | 完成 | 列舉測試斷言 |
| 51 | 一次生成有 Token 總預算與建置時間總上限 | 完成 | |
| 52 | 模型管理頁看成本分項 | 完成 | `GET /ai/usage/stages` |
| 53 | repo 建立、PR 合併、部署、回復、合約確認、人工接管都寫稽核 | 完成 | |
| 54 | 硬編碼密碼、Token、連線字串建置時擋下 | 完成 | 規則式秘密掃描 |
| 55 | container 非 root、唯讀、只開需要的 port | 完成 | 真 Docker 驗證過 |
| 56 | 服務不能存取平台管理端點與其他應用的網路 | **部分** | 所有應用共用一個 internal 網路，服務之間與 api 的 8000 連得到（風險表已列） |
| 57 | 傳給模型的程式碼與日誌經 Gateway 遮罩 | 完成 | 修正指令另外先遮罩 |

## 6. 各 PR 的未驗證項目彙整

「本 PR 後」欄是 P4-h 之後的狀態。

| 來源 | 項目 | 本 PR 後 |
|---|---|---|
| 全部 | **真模型品質**（合約、程式碼、自動修正、成本是否在預算內） | 沒驗證；smoke 預留 `JB_ONE_SMOKE_MODEL=1`，由 owner 跑 |
| 全部 | **CI 未執行**（Phase 0～2 的結論） | 已恢復；main 最近一次 push 全綠，本 PR 以 PR 頁面為準 |
| #112 | 真 Gitea 模式 smoke（#101 已用真 Gitea 驗證過 client） | 已跑（第 4 節）；平台堆疊（api＋worker 經 Gitea）仍沒一起跑 |
| #112 | 需要資料庫的 Sandbox 路徑（有 migration 的服務臨時起 PostgreSQL） | **仍沒跑過**（腳本化的合約沒有資料表） |
| #112 | node base image 離線設定只在 Docker Desktop 驗證；Linux 的 `DOCKER_SOCKET_GID` | 沒驗證（本機是 Docker Desktop） |
| #112 | 預覽 API 與前端按鈕 | 沒做（user story 29） |
| #112 | 日誌不遮罩 `hardcoded_credential`、臨時 PostgreSQL 沒 `cap_drop`、沒有 Celery beat 回收 | 沒處理（SECURITY 風險表） |
| #108 | page 服務在瀏覽器裡的嵌入方式 | 沒決定（代理用 Bearer token，瀏覽器帶不到） |
| #108 | 模板沒有 lockfile、簽章重放、代理轉回 3xx `Location`、同名 header 只留最後一個 | 沒處理（風險表） |
| #116 | page 服務的 `api_service` 指向合約沒列出的既有 api 服務時，交給 `render_repo` 前要先合併 | 沒處理；`codegen_services()` 的 docstring 有註明 |
| #121 | 工具迴圈沒有對話截斷（靠 Token 預算與輪數擋）；已確認合約但停在 queued 的舊任務不會自動補排入 | 沒處理 |
| #121、#125 | worker 同時拿得到 `GITEA_ADMIN_TOKEN` 與 Agent token | 沒處理（風險表） |
| #125 | **真 Docker 部署與 push** | smoke 已驗證（Docker runner、container 啟動參數、digest 拉取、健康檢查、回復）；經 sandbox-worker 容器的路徑沒驗證 |
| #125 | 服務的 DB 帳號改用設定值（`CODE_SERVICE_DATABASE_URL_TEMPLATE`） | 沒處理；對應 user story 13、37 |
| #125 | 共用 `code-services` 網路 | 沒處理（user story 56） |
| #125 | `force_merge` 讓 Gitea 必要狀態檢查不再是第二道防線 | 沒處理（owner 待決） |
| #125 | A11 維持「未實作」 | owner 待決 |
| #126 | 部署鎖不續期 | 沒處理 |
| #122、#127 | 瀏覽器端沒有 Playwright 實機驗證，只有 vitest | 沒驗證 |
| #127 | 沒有預覽網址端點；手動部署的 `deploy.*` 沒有 `task_id`；部署列表不帶 `plan`；DSL 差異的 `before`／`after` 可能缺欄位 | 沒處理 |
| P4-h | 服務 migration 在測試環境沒人執行；服務 container 沒有對外路由；DSL 權限檢查缺；`gitea.admin` 沒有端點 | 核對時發現，已寫進文件，沒處理 |

## 7. 與 Phase 3 假設的對照表（#44）

| #40／#44 的假設 | 實際 | 差異與影響 |
|---|---|---|
| `applications` 欄位照 #44，Phase 4 加 `gitea_repo` | 一致；加密的 Agent token 放獨立的 `app_repositories`（避免 `runtime` 角色讀到密文） | 建立時機：Phase 3 原定「生成第一次成功時建立」，P4-a 改成**建立 Project 時就建立**（`status=draft`） |
| `app_versions` 加 `services` JSONB 與 `git_commit_hash` | 一致（`services` 內容是 `{kind, image, image_digest, port, health_path, required_secrets, api_service?, build_id}`） | 只改 DSL 的版本沿用目前測試版本的 `services` 與 `git_commit_hash` |
| 部署沿用 `deployments`（取代 `app_environments`） | 一致；`plan.services` 放服務位址表，新增狀態 `waiting_secrets`（migration 0018） | #82 的 `DeploymentRunner(steps=…)` 介面沒改，服務部署是插入的 `ServicesDeployStep` |
| DSL 的 `services` 預留段落 | 實作：`Service.kind`、`type: "service"` 嵌入頁、list／detail 的 `actions`、`ServicePath`、`check_service_references`；DSL 1.0 不升版 | `jb_one_codegen` 與 `jb_one_dsl` 互不相依，靠 manifest 的 `name`／`kind` 對照 |
| `applications.read`／`manage` 權限碼，`manage` 涵蓋 `code_services.manage` | 一致；另外 `contracts.confirm`、`gitea.admin`、`app_secrets.manage` | `gitea.admin` 沒有端點使用 |
| **代理從 Phase 3 的 runtime 出去** | **沒有**：runtime（#82）沒有承接代理，代理暫放在 api（`/api/v1/apps/{code}/svc/...`） | 搬遷留給 #83 之後的 runtime 票；簽章協定與 `plan.services` 格式不變；page 的瀏覽器嵌入也卡在這裡 |
| runtime 的 DB Role 機制讓服務連應用 schema | **沒有**：#82 的 `app_<code>_test` 是 NOLOGIN、沒有取得密碼的方式 | 改用維運設定的樣板；之後要由 runtime 為每個應用建服務專用的登入角色 |
| Orchestrator 任務樹已有佔位階段 | 一致：改成 7 個階段（需求分析、架構設計、資料庫設計、後端、前端、建置與檢查、測試環境部署），UI／流程／測試／安全移到 `DEFERRED_STAGES` | A03 與 #86 共用同一個模組，各一個子圖（`contract/`、預留 `dsl/`） |
| Phase 3 交付「DSL 生成與自動部署」，Phase 4 接在後面 | **Phase 3 的 #86（A03／A05／A04／A08 產 DSL、continue、組裝與自動部署）、#83（Runtime CRUD）、#84（簽核引擎）還沒完成** | Phase 4 的部署階段需要現有的 DSL 版本（沒有時 `DEPLOY_NO_DSL`），所以驗收劇本目前只能用匯入的範例 DSL |
| migration 編號 | `0010`（#81 的 DB 角色）沿用先前保留的編號，鏈為 `0009 → 0011～0016 → 0010 → 0017 → 0018`；`0008` 保留給 #69 | 新 migration 從 `0019` 接 `0018` |

## 8. 本 PR 發現並處理的問題

這三項是跑真 Sandbox 的 smoke 才發現的。其中前兩項**超出「只改文件與測試」的範圍**（一個是模板測試，一個是 runner 的行為），因為不修的話完整流程根本走不通；請 owner 確認，不同意可以單獨 revert。

1. **api 模板的 `tests/test_openapi.py` 讓任何實作都過不了檢查**（`apps/generator/code/jb_one_codegen/templates/api/tests/test_openapi.py.tmpl`）。它是平台保護的檔案（Agent 寫不進也刪不掉），內容卻斷言「每個合約端點回 501」；Agent 一實作端點，Sandbox 的 pytest 就失敗，自動修正也修不好。假 Sandbox 的測試永遠不會碰到它。已改成「合約每個路徑都在 OpenAPI、沒有簽章的請求一律 401」（不論端點實作了沒有），模板 README 的說明一併改掉；`make test-templates` 通過。已用舊模板產生的應用 repo 仍是舊的 `test_openapi.py`，需重新渲染或手動更新。
2. **`DockerSandboxRunner.push` 在 containerd image store 取不到 digest**（`apps/runtime/sandbox/jb_one_sandbox/docker_runner.py`）。push 的串流只有最後一行 `<tag>: digest: sha256:… size: …`、沒有 `aux.Digest`（Docker Desktop 預設就是這樣），原本的程式會回報「推送 image 後沒有取得 registry 的 digest」，等於合併後的正式 image 在這種 Docker 上推不出去。補上讀取最後一行，並加三個單元測試（經典 store、containerd store、沒有 digest／有錯誤）。
3. **Docker Desktop 上，registry 用動態指派的主機 port 時 daemon 推送多層 image 會失敗**（`Head "https://127.0.0.1:…": connection refused`）。只影響用 `-p 127.0.0.1::5000` 這類寫法的臨時 registry；compose 的 registry 用固定的 `REGISTRY_HOST_PORT`，沒有這個問題。smoke 的臨時 registry 改成自己挑固定 port，`docs/DEVELOPMENT.md` 有註明。

另外，文件對照程式碼的核對修了這些不一致：`ERD.md`（資料表 36 → 37、migration 0017／0018、權限碼 31 → 32 缺 `app_secrets.manage`）、`API_SPEC.md`（標題與分組表漏 Phase 4 端點、「建置通過、待合併」的描述前後矛盾、缺 Phase 4 錯誤碼與 `PUBLISH_NOT_AVAILABLE`、「之後的端點」過期）、`ARCHITECTURE.md`（Phase 0～2 的標題、registry 孤立節點、依賴圖與實際 import 不符、`deployment` 階段「還沒有 Agent」的過期描述、ADR 表）、`SECURITY.md`（CI 沒有執行的過期描述、Agent 工具邊界、各 PR 的風險表分散在各處）、`DEVELOPMENT.md`（migration 最新編號、Phase 4 設定變數、smoke）、`README.md`（進度、目錄、服務表）、`GLOSSARY.md`（拆出「服務 manifest」「建置」「Docker Sandbox」，對齊「服務合約」「應用憑證」）。

## 9. 已知問題與風險

完整清單（合併各 PR 的風險表）見 `docs/SECURITY.md`「Phase 4 程式碼服務風險總表」。最需要注意的：

- 沒有任何人執行服務的資料庫 migration，所以有自己資料表的 api 服務在測試環境沒有表（user story 9）。
- 服務 container 沒有對外網路，不能呼叫其他系統（user story 12）；放行外連的政策還沒有。
- sandbox-worker 掛 Docker socket（接近主機 root）、Sandbox 用 runc、registry 沒有帳密、base image 只鎖 tag。
- 合併帶 `force_merge`：平台的合併閘門是唯一的合併條件。
- 所有應用的服務共用一個 internal 網路；簽章不涵蓋 method、path、body，60 秒內可重放。
- `ErrorCode.SECRETS_NOT_CONFIGURED` 定義了但沒有任何程式使用（不影響行為，沒有清掉）。

## 10. owner 待決事項

1. **`contracts.confirm` 要不要給 IT Admin。** #40 只寫 Project Owner；目前 IT Admin（與 System Admin）因為「全部扣掉 `users.manage`、`roles.manage`」的規則而有，可以代替 Owner 確認合約、啟動會花 Token 的程式碼階段。不給的話要改 `permissions.py` 的 IT Admin 對應（與 `test_phase4_permission_matrix.py` 的期望值）。
2. **簽章重放風險是否接受。** 目前簽章不涵蓋 method、path、body，60 秒內可重放；前提是服務 container 只從平台網路連到。要更嚴可以改簽 method＋path（編碼要正規化）或改成每個應用一個網路。
3. **A11 要不要標成已實作。** `build`、`deployment` 兩個階段已經由 worker 執行，但都是平台邏輯、不呼叫模型，所以目前維持「未實作」（不可啟用、設定無作用）。標成已實作會讓 AI Agent 中心出現一個「可啟用」卻沒有模型行為的 Agent；建議等真的要讓模型分析部署失敗時再標。
4. **服務對外連線的政策。** `code-services` 是 internal 網路，服務不能呼叫公司內部其他系統（user story 12）。要放行需要新設計（例如只放行設定的 base URL 的 egress proxy）。
5. **服務的資料庫帳號與 migration 怎麼執行。** 由 runtime 為每個應用建立服務專用的登入角色，並在部署時執行服務的 Alembic migration？這會決定 Phase 3 runtime 與 Phase 4 的邊界（user story 9、13、37）。
6. **代理何時搬到 runtime。** 目前暫放 api；page 服務的瀏覽器嵌入方式（短效 token、cookie、iframe）也要在那時決定。
7. **`force_merge`**：維持（平台閘門是唯一條件），還是改成「合併前先 update branch 並重跑檢查」。
8. **要不要做預覽**（user story 29）與 **`gitea.admin` 的端點**（Gitea 設定與備份狀態頁）。
9. **Gitea 備份**：`gitea-data`、`gitea-config` 要納入備份流程（ADR-0006 的後果；Phase 7 的 P7-h 有 Gitea 備份）。
10. **真模型驗收由誰跑、預算多少。** 用 `JB_ONE_SMOKE_MODEL=1` 跑一次 smoke（會花錢）；A05～A07 預設 Token 預算 300,000／600,000／600,000、一次生成總預算 2,000,000。
11. **第 8 節前兩項超出範圍的修正是否接受。**

## 11. 代為決定（本 PR，請 owner 過目）

- smoke 的三個「真」環境各用一個旗標（`JB_ONE_SMOKE_GITEA`、`JB_ONE_SMOKE_DOCKER`、`JB_ONE_SMOKE_MODEL`），加上原本的總旗標；舊的用法（只設總旗標加 `GITEA_URL`）不再自動啟用真 Gitea 與真 Docker。
- smoke 的真模型段落用 `make_test_gateway(providers=[AnthropicProvider])`（記憶體的狀態與紀錄、真的 Provider），不經平台的 Redis 與資料庫；預算與遮罩照常。
- 權限矩陣放新檔 `test_phase4_permission_matrix.py`，不併進 `test_admin_permission_matrix.py`（後者拒絕一律是 403，Phase 4 端點看不到應用時是 404），做法照 #47。
- `ERD.md` 的資料表數是 37（ORM 與 migration 一致）。

## 12. 下一階段建議

依序：

1. owner 決定第 10 節的待決事項（特別是 1、4、5）。
2. 用真模型跑一次 `code-service-smoke.py`（`JB_ONE_SMOKE_MODEL=1`），評估合約與程式碼品質；再在有 Docker 的機器上 `make up` 全開，走一次「合約確認 → 部署」，確認經 Celery 與 sandbox-worker 的路徑。
3. 補「服務 migration 的部署步驟」與服務專用的資料庫角色（user story 9、13、37）——這是目前最大的功能缺口。
4. 完成 Phase 3 的 #86（DSL 生成）與 runtime 承接代理，才能跑 #40 的驗收劇本。
5. 進入 **Phase 5**（QA Agent、Security Agent 與資安閘門、正式環境發布與人工核准、DevOps Agent）：合併閘門的位置已預留（ADR-0006），發布端點目前固定回 501。
