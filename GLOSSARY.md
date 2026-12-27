# Glossary

AI Enterprise Builder 的領域術語。程式碼、issue 標題、測試名稱都用這裡的說法。

## Application DSL

平台自訂、用 JSON Schema 驗證的應用程式描述格式，內容涵蓋資料模型、頁面、欄位、驗證規則、選單、權限、簽核流程與報表。它只描述結構，不包含任意程式碼。

## Metadata Runtime

平台上唯一一個共用的執行環境，執行時讀取 Application DSL，提供 Metadata 應用的畫面與 API。見 ADR-0001。

## Metadata 應用

完全由 Application DSL 描述、跑在 Metadata Runtime 上的應用程式。不產生程式碼，也不各自部署。

_避免使用_：動態應用、低程式碼應用。

## 程式碼服務

AI 為某個應用撰寫、DSL 做不到的部分，以獨立 container build 與部署，DSL 用宣告式引用它的 API 或頁面。一個應用可以有零到多個。見 ADR-0002。

_避免使用_：extension、plugin、自訂程式。

## Hybrid 應用

有附掛至少一個程式碼服務的應用。這是描述，不是一種要另外設定的模式。

## Project（專案）

開發一個應用的工作空間，放對話、需求、規格文件、Agent 任務。一個 Project 只對應一個 Application。見 ADR-0003。

## Application（應用程式）

Project 的產出物：一份 Application DSL 加上零到多個程式碼服務，有自己的版本與部署。建立 Project 時自動建立（`applications`），有一個應用代碼（`code`，例如 `it_request_a1b2c3`），同時是應用 repo 的名稱。

_避免使用_：系統、App（「App ID」這類固定欄位名稱除外）。

## AI Gateway

平台內唯一可以呼叫模型的出口，負責模型路由、資料遮罩、送出內容稽核、Token 與成本統計。見 ADR-0004。

_避免使用_：LLM Gateway（規格書 Phase 2 的寫法，指的是同一個東西）。

## 正式資料

應用在執行中產生的業務資料，存放在各應用的 schema 或 Database。Agent 永遠讀不到。

## Agent

`apps/agent-engine` 裡用程式碼定義的一個工作角色（A01 Orchestrator 到 A12 Maintenance），有固定的 prompt、工具清單與流程。資料庫只存它的執行設定。見 ADR-0005。

Workflow Agent（A08）有兩個任務樹階段、同一個 Agent 代碼：`workflow`（產 DSL 的簽核流程）與 `automation`（部署後產生[自動化流程草稿](#自動化流程草稿)，P6-g2 #72，ADR-0022）；兩個階段共用 A08 的模型、預算、逾時與重試設定。

## Agent 任務

Orchestrator 分派給某個 Agent 的一件工作（`agent_tasks`），一次任務可能有多次執行（`agent_executions`）。

## 應用 repo

內部 Gitea 上存放某個 Application 程式碼服務的 Git repo，一個應用一個。和平台本身在 GitHub 上的 repo 是不同的東西。見 ADR-0006。

## Agent token

平台為某個應用 repo 產生、只能存取那一個 repo 的 Gitea 憑證（repo 專屬的受限帳號＋`write:repository`、`write:issue` scope），加密存在平台，只給 worker 使用。和平台用來建 repo 的「Gitea 管理 token」不同。

## 服務 manifest

應用 repo 根目錄的 `jb-one.manifest.json`，列出這個 Application 實際存在的所有程式碼服務：名稱、種類（api／page）、port、健康檢查路徑、需要的應用憑證名稱（`required_secrets`），page 服務另有 `api_service`。一個服務＝repo 根目錄的一個子目錄＝一個 container。DSL 的 `services` 段落只是「這份 DSL 引用哪些服務」的目錄，manifest 才是實際存在的服務清單，兩者用 `check_service_references` 對照。平台（`POST /applications/{id}/services/sync`）讀它建立 `code_services`，部署時讀它決定每個服務的 port、健康檢查與要注入哪些憑證。見 `docs/CODE_SERVICES.md`「manifest」。

_避免使用_：服務設定檔、service.yaml。

## 服務合約

Architect Agent（A03）讀完需求文件後產出、交給 Project Owner 確認的文件：哪些需求由 Application DSL（Metadata）涵蓋、哪些要拆成程式碼服務（api／page），以及每個服務的名稱、種類、端點或路由、需要的資料表與應用憑證名稱，並說明「為什麼 DSL 做不到」。存成 `specifications` 的 `service_contract`（Markdown 說明加結構化 JSON），狀態 `draft` → `confirmed`。**Project Owner 確認之後**（專案 owner 成員，或具 `contracts.confirm` 且可寫入該專案的管理者，`POST /specifications/{id}/confirm`），任務才會進入程式碼階段，程式碼只依確認過的合約產生；Owner 在對話給修改意見則產生新版（舊版保留）。合約沒有任何服務時，程式碼階段直接略過（`skipped`）。見 `docs/CODE_SERVICES.md`「服務合約」。

_避免使用_：API 規格、設計文件（指這個概念時）。

## 確認文件閘門

需求分析完成後、開始生成應用之前的暫停點（#86）：父任務 `waiting_user`、`waiting_reason=confirm_documents`。專案 Owner 或任務發起人確認這一版六份需求文件，再按「開始生成應用」（`POST /ai/tasks/{id}/continue`），才會依序執行 Metadata 階段（應用架構、資料模型、UI 生成、流程、產生版本與測試部署）。閘門期間在對話說明＝修改需求，AI 會產生新版文件並再停回閘門。與「服務合約」的確認是先後兩道獨立的閘門。見 `docs/ARCHITECTURE.md`「任務狀態機」。

## 產出卡

Metadata 階段完成後，工單區顯示的該階段產出摘要（模組與選單、資料模型、頁面與報表、簽核流程、應用版本，以及 `automation` 階段的自動化流程）：標題、摘要、數量與逐項清單，由程式從 DSL 片段或流程規格產生（不靠模型），存在子任務 `result.artifact` 並以 SSE `artifact.created` 推送；「應用版本」卡有開啟測試環境的連結。

## Docker Sandbox 與建置

## 建置

程式碼服務在 Docker Sandbox 裡的一次建置（`code_service_builds` 的一筆）：用平台預製的 base image 建 image，再跑品質檢查（秘密掃描、Dockerfile 非 root，加上 Ruff／mypy／pytest 或 ESLint／tsc／vitest）。狀態 queued → building → checking → passed／failed，結果回報成 Gitea 的狀態檢查（`jb-one/checks`）。`trigger` 是 `agent`（Agent 寫完程式碼後）、`manual`（Project owner 在畫面按「開始建置」）或 `merge`（合併後建正式 image，只有 build 與 push，不跑品質檢查）。檢查失敗時 Agent 會自動修正再建置（`attempt` 加一，有輪數上限）。見 `docs/CODE_SERVICES.md`「建置與品質檢查」。

_避免使用_：編譯、pipeline、CI（指這個概念時；平台不用 Gitea Actions）。

## Docker Sandbox

用過即丟的容器環境：沒有對外網路、沒有正式資料庫連線、有 CPU／記憶體／PID／時間上限，建置與檢查完成後容器、臨時資料庫、網路與暫存來源碼全部移除。由獨立的 **sandbox-worker**（唯一掛 Docker socket 的平台容器，只聽 `sandbox` 佇列）建立與清除，同時也負責啟動測試環境的服務 container。見 ADR-0006、`docs/SECURITY.md`「Docker Sandbox 與 sandbox-worker」。

## 發布

把 Application 的某個版本部署到正式環境。一律走[發布申請](#發布申請)，要人工核准，核准者依[變更類型](#變更類型)而定（[兩段核准](#兩段核准)）；AI 不能發布。見 ADR-0008、`docs/RELEASE_PROCESS.md`。部署到測試環境不叫發布。

_避免使用_：上線（容易和「平台正式上線」混淆）。

## 發布申請

把一個應用版本發布到正式環境的申請（`release_requests` 的一筆）：記錄申請者、版本、申請當時的正式版本（`base_version_id`）、[變更類型](#變更類型)、狀態（`pending` → `owner_approved` → `approved` → `deploying` → `deployed`／`failed`；也可能 `rejected`、`cancelled`、`rolled_back`）與申請時的[發布閘門](#發布閘門)結果。同一個應用同時只能有一筆進行中的申請。申請者是該 Project 的成員，或有 `applications.manage` 的人。最後一段核准後由 worker 呼叫正式部署。見 `docs/RELEASE_PROCESS.md`、ADR-0008。

_避免使用_：發布單、上線申請。

## 變更類型

建立[發布申請](#發布申請)時，拿申請版本和申請當時的正式版本比較算出來的類型，決定需要幾段核准：`dsl_only`（只改 DSL，沒有保留項目）、`code`（程式碼服務的 image digest 不同或服務增減；第一次發布而且有程式碼服務）、`destructive`（DSL 拿掉實體、欄位、選項或簽核狀態，正式環境保留不 DROP；同時改到程式碼服務也算）。正式環境 dry-run 會擋下的變更（改型別、縮短長度等）不是一種類型，申請直接被拒（`RELEASE_SCHEMA_BLOCKED`）。算出的類型也寫在 `app_versions.change_class`，供版本頁顯示。

## 發布閘門

建立[發布申請](#發布申請)與最後一段核准時都要通過的檢查：Project 未封存、版本不是目前的正式版本、版本是目前的測試版本且最近一次測試環境部署成功、資安掃描 `passed` 或 `not_applicable`、QA 通過（`RELEASE_REQUIRE_QA_PASSED`，預設 true；見 [QA 執行](#qa-執行)）、沒有自帶 migration 的程式碼服務、正式環境憑證齊全。不通過回 409 並列出是哪一項。核准後、部署前 worker 還會再確認正式版本仍是申請時的那一版（否則 `RELEASE_BASE_CHANGED`）。

## 兩段核准

[發布申請](#發布申請)的核准流程：**owner 階段**由該 Project 的 owner 核准（不能是申請者；申請者本人就是 Project owner 時自動通過）；`code`、`destructive` 還要 **IT Admin 階段**，核准者需要權限碼 `releases.approve.admin`，而且不能是申請者，也不能是 owner 階段的核准者。`dsl_only` 只有 owner 階段。退回必填意見。

## 回復

把環境退回先前的版本。測試環境：手動切回任一舊的 `app_versions`（`POST /applications/{id}/environments/test/rollback`），以及部署健康檢查失敗時的「自動退回」。正式環境：內部函式 `rollback_production` 把 `current_version_id` 切回曾在正式環境成功過的版本，三種來源——正式部署當下失敗的「自動退回」（P5-e1）、發布觀察期內健康檢查連續失敗的自動回復（P7-h #60，`triggered_by=maintenance`；`rollback_safe=false` 的版本只開異常不回復）、Project owner 或 IT Admin 在畫面或 `POST /applications/{id}/environments/production/rollback` 做的手動回復（P5-e2，原因必填）；**只切版本指標與程式碼服務的 image，不還原資料**（ADR-0020）。

_避免使用_：Rollback（中文文件裡統一用「回復」，API 路徑維持 `/rollback`）。

## 專案成員

被加入某個 Project、可以參與對話與需求的使用者（`project_members`）。和「應用使用者」不同。見 ADR-0010。

## 應用使用者

有權使用某個已發布 Application 的員工，由應用的 DSL 權限決定，和專案成員無關。

## 應用角色

Application DSL 的 `roles` 宣告的角色，例如申請人、資訊部人員、主管。Project Owner 把應用角色指派給平台使用者、部門或平台角色（`app_role_assignments`），DSL 的 `permissions` 與簽核再依應用角色決定能做什麼、看得到哪些資料。標了 `default` 的應用角色所有人自動擁有。和平台角色（System Admin、IT Admin 等）是兩回事。

## 資料列範圍

DSL `permissions` 的 `scope`，決定使用者對某個實體「哪幾筆記錄」能做某個動作：`own`（自己建立的）、`department`（建立當下在自己目前的部門）、`department_tree`（自己部門與所有下層部門）、`all`。runtime 對每個動作分開計算，把使用者所有「有這個動作」的應用角色的範圍取**聯集**（不是只取最寬的）；讀取範圍外的記錄對使用者等於不存在（404），看得到但不在 update／delete 範圍內是 403。manifest 的 `scope` 只用來顯示。見 `docs/APPLICATION_DSL.md`〈資料列範圍的精確語意〉。

## 應用 schema

Metadata Runtime 為每個應用、每個環境建立的 PostgreSQL schema（測試環境叫 `app_<code>_test`，正式環境叫 `app_<code>`；另有只在 QA 執行期間存在的 [QA 環境](#qa-環境) `app_<code>_qa`），裡面放實體資料表、簽核紀錄、異動紀錄與 outbox（自 #68 起只有 QA 環境寫入；測試與正式環境的事件寫平台的 `event_outbox`）。只有該應用專屬的 DB Role 能存取（測試環境一個角色，正式環境拆成擁有者角色與請求角色）。由 runtime 依 DSL 管理，不屬於 Alembic migration。見 ADR-0001、ADR-0016。

## 實體登錄表（physical）

應用 schema 的 `schema_meta.physical` 欄位，記錄該 schema 裡**實際存在**的資料表、欄位（型別、SQL 型別、關聯實體）與從 DSL 產生的索引。部署時 planner 拿它和目標 DSL 比對，決定要做哪些 DDL；DSL 拿掉的欄位仍留在裡面（資料表欄位不會被 DROP，ADR-0015）。不是 Alembic 的東西，也不是 DSL 的一部分。

## 內部介面

Metadata Runtime 的 `/runtime/internal/*` 端點（部署、重設測試資料、使用者待簽彙總、應用健康、[QA 環境](#qa-環境)的 prepare／execute／teardown），只給平台後端（worker、api）在內部網路用共享密鑰 `RUNTIME_INTERNAL_SECRET` 呼叫，使用者的登入 token 不能用。正式環境的 Nginx 擋下它。和給瀏覽器用的 `/runtime/prod/apps/*`、`/runtime/test/apps/*` 是兩回事。見 ADR-0016、`docs/SECURITY.md`。

## QA 執行

對某個應用版本跑一次平台自動測試（`qa_runs` 的一筆）：平台依 [Application DSL](#application-dsl) 自動產生 API、權限（含[資料列範圍](#資料列範圍)）、流程測試（不呼叫模型），加上程式碼服務最近一次通過的建置的 pytest／vitest 結果，在 [QA 環境](#qa-環境)以[合成身分](#合成身分)執行。結果是 `passed`、`failed`（有案例沒過）或 `error`（平台問題，例如 runtime 不可用），寫進版本的 `qa_status`，擋[發布申請](#發布申請)，不擋測試環境部署。由任務樹的「測試」階段自動觸發，也可以在應用的「測試」分頁手動重跑。見 `docs/APPLICATION_DSL.md`「平台自動測試」。

_避免使用_：跑測試（不清楚是建置檢查還是 QA）、QA 單。

## QA 環境

QA 執行專用的應用 schema `app_<code>_qa`：每次 [QA 執行](#qa-執行)前重建（刪除再套用該版 DSL）、結束時刪除，角色比照正式環境拆成擁有者與只有 DML 的請求角色。和讓專案成員試用的[測試環境](#測試環境)（`app_<code>_test`）是兩回事：QA 不會動到試用資料，也碰不到正式資料。只經 runtime 的[內部介面](#內部介面)使用，沒有對外網址。

## 合成身分

[QA 執行](#qa-執行)用的假使用者與假部門：由平台依 DSL 的角色產生的「身分夾具」（部門樹、部門主管、每個角色在每個部門的使用者），id 是 `uuid5(QA 執行 id, key)`，不在平台的 `users`、`departments` 裡。QA 模式下 runtime 只從夾具解析使用者、部門與應用角色，不讀平台的身分資料。

_避免使用_：測試帳號（容易以為是平台上真的帳號）。

## 測試環境

讓專案成員試用某個應用版本的執行環境。對 Metadata 應用來說，測試環境就是一個應用 schema 加上 `applications.test_version_id` 指標，沒有 build，也沒有 image；有程式碼服務的 Hybrid 應用，測試環境另外有每個服務的 container（依 `app_versions.services` 的 image digest 啟動，只接 internal 網路 `code-services`，平台代理轉送請求）。部署到測試環境只做加法的資料結構變更（ADR-0015），畫面上要有明顯的「測試環境」標示。部署到測試環境不叫發布。

_避免使用_：預覽環境、staging。

## 正式環境

Application 給一般使用者實際使用的執行環境：`/apps/<應用代碼>`（web）與 `/runtime/prod/apps/<應用代碼>/...`（runtime），讀 `applications.current_version_id` 指向的版本，資料在正式 schema `app_<code>`，與測試環境各有自己的 schema、資料庫角色、應用憑證與簽章金鑰，但共用 `app_role_assignments`。第一次正式部署成功後應用狀態是 `published`（`published_at`）。正式環境的資料結構只做加法且永不 DROP、沒有「重設資料」這條退路（ADR-0020）；部署前一律先做應用備份，部署與回復只由平台內部函式（`deploy_production`、`rollback_production`）執行，沒有能直接部署的公開 API：只有核准後的[發布申請](#發布申請)與手動回復會交給 worker，也不是 AI 能做的事（ADR-0008）。見 `docs/ARCHITECTURE.md`「應用正式環境」「發布申請與核准」。

_避免使用_：生產環境、上線環境（「上線」容易和「平台正式上線」混淆）。

## 應用備份

每次部署到正式環境（含回復）在套用任何 DDL 之前，對該應用的正式 schema 做的 `pg_dump`，檔案在 `<BACKUP_DIR>/apps/<應用代碼>/<部署 id>.dump`，路徑記在 `deployments.backup_path`；備份失敗就不部署，每個應用保留最近 `APP_BACKUP_KEEP` 份。它是給資料損毀這類災難人工還原用的，平台不會自動用它還原（回復不還原資料）；步驟見 `docs/OPERATIONS.md`「應用正式環境的備份與還原」。和平台資料庫的每日備份（`backup_runs`）是兩套。

## 請求角色與擁有者角色

正式環境把應用 schema 的 DB Role 拆成兩個（ADR-0020）：**擁有者角色** `app_<code>_owner` 擁有 schema 與所有表，只在部署時由 `runtime_admin` 切換過去做 DDL；**請求角色** `app_<code>` 只有 DML 權限（SELECT／INSERT／UPDATE／DELETE），runtime 處理請求時切換成它，所以請求處理即使有 SQL 注入也做不了 DDL。測試環境維持單一角色 `app_<code>_test`（同時是擁有者與請求角色，owner 決定）。

## 資安掃描閘門

程式碼服務的建置檢查裡的三項資安掃描：Semgrep（原始碼規則）、Trivy（服務 image 的套件弱點，用離線的弱點資料庫、不連網）、gitleaks（秘密），在無網路的掃描容器執行（P5-c #74，Security Agent A10 是平台邏輯、不呼叫模型）。嚴重度排序 `critical > high > medium > low`，`unknown` 一律不擋；達到門檻（`security_settings`，預設 `high`）而且沒被**例外**蓋掉的 finding 會讓該項檢查失敗，建置就算失敗，交回 A06／A07 自動修正。例外以應用＋工具＋規則（＋套件）比對，理由必填、最長 90 天，到期或撤銷後下一次建置再擋；調整門檻與例外要 `security.manage`。弱點資料庫由 ops-worker 每日更新，超過 72 小時沒更新時 `trivy_image` 為 error（`SECURITY_DB_STALE`），建置失敗但不交給 Agent 修。版本的結果記在 `app_versions.scan_status`，發現記在 `security_findings`。見 `docs/SECURITY.md`、`docs/OPERATIONS.md`「弱點資料庫」。

## 合併閘門

AI 任務的「測試環境部署」階段合併 PR 之前的條件。Phase 4 只有一條：每個服務最近一次建置 passed，而且建置的 commit 就是 feature branch 目前的 head；通過後平台用 Gitea 管理 token 合併。Phase 5 起建置的 `passed` 也包含資安掃描（Semgrep、Trivy、gitleaks，P5-c #74，門檻與例外見[資安掃描閘門](#資安掃描閘門)），合併後的正式 image 在推送前再掃一次；QA 不擋合併，擋的是[發布申請](#發布申請)的發布閘門（ADR-0006）。見 `docs/CODE_SERVICES.md`「合併與部署」。

## 應用憑證

程式碼服務需要、但不能寫進程式碼的外部憑證（例如 ERP 的 API key），名稱在 manifest 的 `required_secrets` 宣告，值由 IT Admin（`app_secrets.manage`）在平台填寫（`PUT /applications/{id}/secrets`）、加密存在 `app_secrets`，部署時才注入「宣告了它的那個服務」的 container（測試與正式環境各有一組憑證，只注入同一個環境的 container）；Agent 與任何 API 回應、稽核、日誌都看不到值，只有名稱。缺少時部署停在「等待憑證」（`deployments.status=waiting_secrets`），補齊後自動重新部署。

_避免使用_：密碼、環境變數（指這個概念時）。

## 應用 API 金鑰

外部系統呼叫應用資料 API（runtime 的 `entities/{entity}/records`）用的憑證，綁定一個應用的一個環境（測試金鑰 `jbk_test_…`、正式金鑰 `jbk_prod_…`）。Project owner 或 `applications.manage` 在應用明細的「API」分頁建立，明文只在建立時顯示一次，平台只存雜湊；可以設定[權限碼](#api-權限碼)、速率限制與有效期，可撤銷。寫入的資料以建立金鑰的人為建立者。和[應用憑證](#應用憑證)方向相反：應用憑證是**我們**呼叫外部系統用的，API 金鑰是**外部系統**呼叫我們用的。見 `docs/SECURITY.md`「應用 API 金鑰」。

_避免使用_：token、access token（那是平台登入的 token）、API key（指這個概念時）。

## API 權限碼

[應用 API 金鑰](#應用-api-金鑰)上列的授權，格式 `<實體代碼>:<動作>`（`read`、`create`、`update`、`delete`），例如 `work_request:read`。只能核發 DSL `permissions` 至少一個角色有的組合；金鑰沒有資料列範圍，有權限碼就是該實體這個動作的全部資料。和平台的權限碼（`applications.manage` 這種，給平台使用者的角色）是兩回事。

## API 呼叫紀錄

每次用[應用 API 金鑰](#應用-api-金鑰)呼叫資料 API 的紀錄（`app_api_calls`）：時間、金鑰、方法、路徑、狀態碼、耗時、來源 IP、Request ID，包含被拒絕（401、403、429）的呼叫。保留 `API_CALL_RETENTION_DAYS` 天。

## 自動退回

部署時，新版本的程式碼服務起不來或沒通過健康檢查，平台自動建立一筆 `rollback_from` 的部署，把環境切回上一版（測試環境的 `applications.test_version_id`、正式環境的 `current_version_id` 本來就沒有切換）。正式環境的自動退回在 schema 套用之後任何一步失敗都會觸發（`triggered_by=auto_rollback`），第一次發布沒有上一版時只標失敗。手動切回舊版叫「回復」（`POST /applications/{id}/environments/test/rollback`）。

## 簽核

應用裡要等人處理的審核流程（簽核流程：每個實體最多一個狀態機，transition 可帶多關簽核步驟），寫在 DSL `approvals`、由 Metadata Runtime 的簽核引擎執行。見 ADR-0011。

一次送簽是一張「簽核單」（`approval_instances`），每一關的每位核准人一列（`approval_steps`）。**核准群**是 DSL `approvers[]` 的一項（例如「資訊部人員角色」），群內任一人簽就代表整群；`all`／`any` 決定要每一群都同意還是任一群同意。核准人在送出當下解析，之後組織異動不影響進行中的單。「我的待簽」是輪到我、還沒簽的關卡（跨應用彙總在平台的 `GET /api/v1/me/inbox`）。

## 簽核引擎

Metadata Runtime 裡執行 DSL `approvals` 的部分（`apps/runtime/jb_one_runtime/approvals/`，ADR-0011）：執行 transition、核准、退回。每個請求在**一個應用交易**內，同時寫入記錄欄位與 `state`、簽核單與核准人（`approval_instances`、`approval_steps`）、異動紀錄（`record_history`）與[應用事件](#應用事件)，任何一步失敗整筆 rollback。核准人在送出當下解析；解析不到人是 `APPROVER_UNRESOLVED`，目前狀態不能執行是 `INVALID_TRANSITION`。規則見 `docs/APPLICATION_DSL.md`〈簽核引擎的執行規則〉。

_避免使用_：簽核服務、workflow engine（指這個概念時）。

## 待簽（我的待簽）

輪到某位核准人處理、還沒簽的一關（`approval_steps.status = pending`，而且單還在簽核中、就是目前這一關）。同一張單我在這一關有多個群時只算一次。單一應用看 `GET /runtime/apps/{code}/inbox`；跨所有已部署應用的彙總是平台的 `GET /api/v1/me/inbox`（api 不連應用 schema，經 runtime 內部介面取得），平台 Dashboard 的「等我簽核」（`approvals_waiting_me`）用同一個來源。

## 部門主管

`departments.manager_user_id` 指向的使用者，每個部門最多一位，由有 `departments.manage` 權限的管理者設定（`PATCH /departments/{id}`）。簽核核准人 `department_manager` 用它解析「申請人的部門主管」，沒有主管、主管已停用或主管就是送出的人時，沿上層部門往上找。見 ADR-0017。

## 應用 Dashboard

應用自己的統計頁：DSL `dashboards` 宣告 widget（`count`、`sum`、`group_by`，以及引用一份[報表](#報表)的 `report`），由 `dashboard` 類型的頁面引用，runtime 以 `GET /runtime/apps/{code}/dashboards/{dashboard}` 計算，數字套用使用者的資料列範圍。和平台首頁的 Dashboard（`GET /api/v1/dashboard/summary`，專案數、AI 任務、備份、異常等）是兩回事。見 `docs/APPLICATION_DSL.md`〈dashboards〉。

_避免使用_：報表（指 Dashboard 這個概念時；報表是 DSL 的 `reports`，見下一條）。

## 報表

DSL `reports` 宣告的一份資料彙整（P6-e #66）：資料來源實體、固定篩選、執行參數（日期區間、部門）、**統計報表**（`group_by` 分組＋`measures` 聚合：count、sum、avg、min、max）或**明細報表**（`columns` 欄位清單）、排序與圖表型別（表格、長條、折線、圓餅、數字卡）。由 `report` 類型的頁面顯示，或放進[應用 Dashboard](#應用-dashboard) 的 `report` widget；runtime 以 `GET /runtime/{prod｜test}/apps/{code}/reports/{report}` 查詢、`/export` 匯出 Excel／PDF，資料套用使用者的[資料列範圍](#資料列範圍)，查詢有 statement timeout 與筆數上限。DSL 做不到的進階報表（跨實體、自訂版型）仍是[程式碼服務](#程式碼服務)的事。報表由 A04 UI Agent 產生（A03 的 skeleton 為每份報表規劃一個 `report` 頁，P6-g2 #72）。見 `docs/APPLICATION_DSL.md`〈reports〉。

_避免使用_：報告（`ops_reports` 是平台的營運報告，和應用的報表無關）、報表服務（指程式碼服務時說「程式碼服務」）。

## 排程寄送報表

一條排程（`schedule.tick`）觸發的[自動化流程](#自動化流程)：[收件人規則](#收件人規則)解析收件人（通常是應用的某個應用角色，例如主管）→「呼叫外部連線」節點的「匯出應用報表」**以每位收件人自己的身分**匯出報表（平台經 runtime 內部介面，資料是他自己資料列範圍內的）→「送 Email」以附件寄給他本人。附件暫存在 Redis、只能寄給匯出時的檢視者本人。示範流程 `integrations/n8n/workflows/jb-one-scheduled-report.json`，見 `integrations/n8n/README.md`。

## outbox

應用 schema 裡的 `outbox` 固定表。#84 時簽核引擎把事件寫在這裡；P6-a2（#68，ADR-0021）起測試與正式環境的事件改寫平台的 `event_outbox`（見[應用事件](#應用事件)），這張表**只剩 QA 環境寫入**（QA 的事件不送出），保留不 DROP。平台層的 outbox 見[事件](#事件)。

## runtime schema 版本

應用 schema 裡固定表（`schema_meta`、`approval_instances`、`approval_steps`、`record_history`、`outbox`）的版本號（`RUNTIME_SCHEMA_VERSION`，目前 3，記在每筆 `schema_meta.runtime_schema_version`）。改固定表時提高版本號且只做加法；首次部署建最新版，已部署的 schema 在下一次部署時補欄位升級。和 `dsl_version`（DSL 格式版本）、`app_versions.version`（應用版本號）是三件不同的事。見 `docs/ERD.md`〈應用 schema〉。

## DSL 片段

生成流程中，四個 DSL Agent（A03 應用架構、A05 資料模型、A04 UI、A08 流程）各自交出的一段 Application DSL（例如 `entities` 加 `permissions`），存在子任務的 `result.dsl_fragment`。每段單獨驗證，整份 DSL 要到「組裝」才存在。A03 的片段另帶只給後面階段參考、不進最終 DSL 的 `skeleton` 規劃。見 `docs/APPLICATION_DSL.md`〈生成流程如何產出 DSL〉。

## 組裝（app_release）

任務樹的最後一個 Metadata 階段（`stage=app_release`，A11，平台邏輯、不呼叫模型）：把四段 DSL 片段組成整份 DSL 並完整驗證，建立新的應用版本（`app_versions`，狀態 `validated`），請 runtime dry-run 檢查資料結構變更（有破壞性變更就標 `rejected`、階段失敗），再部署到測試環境。完成後對話回「已部署 vN」與測試環境連結，並出現「應用版本」產出卡。之後 A08 的 `automation` 階段才依這份部署後的 DSL 產生[自動化流程草稿](#自動化流程草稿)。

## 自動化流程

由 n8n 執行、不需要等人的流程：通知、排程、外部系統串接。由事件或平台排程觸發。
資料表 `automation_flows`（#62）：每條流程屬於一個 Project，訂閱一種事件型別（`trigger_event_type`）。

- **狀態**：草稿（draft）→ 啟用中（active）⇄ 已停用（disabled）。啟用＝平台把目前版本推送到 n8n 並開啟；
  停用＝平台先停，再盡力停 n8n。只有草稿與已停用的可以刪除（硬刪除）。
- **版本**（`automation_flow_versions`）：每次儲存定義產一個新版本，舊版本不改。「目前版本」是最新的，
  「啟用版本」是正在 n8n 跑的；改了定義要再「重新啟用」才會套用。
- **執行紀錄**（`automation_flow_runs`）：n8n 每執行一次回報一筆（排隊中／執行中／成功／失敗）；失敗的可以「重跑」。
- **平台排程**：觸發型別是 `schedule.tick` 的流程帶 cron（5 欄位，以 Asia/Taipei 解讀），由事件投遞程序每
  30 秒檢查到期的發一次；錯過的不補發。
- **來源**（`source`）：`manual`（人在自動化中心建立）或 `agent`（Workflow Agent 產生的[草稿](#自動化流程草稿)，P6-g2 #72）。

畫面上在側欄「自動化中心」（分頁：工作流程、排程管理、API 整合；API 整合只對 `integrations.manage` 顯示）。

平台是流程定義的唯一真實來源：啟用時覆寫 n8n 裡的 workflow，在 n8n 裡人工改的不會同步回來；n8n 只是執行器，不保存業務狀態、不碰憑證。見 ADR-0019。

_避免使用_：Workflow（規格書同時用它指簽核和自動化，容易混淆）。

## 自動化流程草稿

Workflow Agent（A08）在任務樹的 `automation` 階段依需求產生的[自動化流程](#自動化流程)（P6-g2 #72，ADR-0022）：`source=agent`、狀態 `draft`、版本 1，**不啟用、不同步 n8n**，由 Project Owner 在工作區右欄「自動化流程草稿」逐條[確認啟用](#確認啟用)。每條草稿有 Agent 給的流程代碼（`agent_key`，同 Project 唯一）與流程規格（`agent_spec`）；修改需求時 Agent 沿用同一個 key 產新版本，而不是再建一條。Agent 只能用 6 種節點、不能用 Code 節點；預設只處理正式環境的應用事件。

_避免使用_：AI 流程、自動產生的流程（用「草稿」才表達出還沒啟用）。

## 流程規格

Workflow Agent 交出的流程描述（P6-g2 #72）：觸發（事件型別、實體、cron、環境）、節點圖（收件人解析、送 Email、送 Teams、呼叫外部連線／匯出報表、等待、IF，用 `after`／`branch` 組成樹狀分支）、需要的外部連線（key、類型、用途）與[需人工提供](#需人工提供)的項目。它**不是 n8n 的 workflow JSON**：平台的固定參數、觸發節點、篩選事件的 IF 與回報執行結果節點由平台程式（`compile.py`）編譯時補上，所以白名單是「只能表達這些」而不是事後過濾。見 ADR-0022。

## 確認啟用

Project Owner（有流程管理權限者）對[自動化流程草稿](#自動化流程草稿)按下的動作（`POST /automation-flows/{id}/confirm`）：把定義裡的外部連線佔位 `__JB_ONE_CONNECTION_<KEY>__` 換成一條啟用中、允許這個 Project、類型相符的[外部連線](#外部連線)（剛好一條可用就自動用，多條要選，沒有就回 409 `AUTOMATION_CONNECTION_REQUIRED`，請 IT Admin 建立），產新版本後推送到 n8n 並啟用。綁定記在流程規格，Agent 之後重新產生同一條流程時沿用。還有佔位的流程不能用一般的「啟用」。

## 需人工提供

[流程規格](#流程規格)裡 Agent 做不到、要人處理的項目：每條外部連線（要在確認啟用時選連線）加上 Agent 列的其他事項（例如外部 API 的路徑與欄位對照、要先指派的應用角色）。顯示在對話的說明訊息、`automation` 子任務的產出卡、工作區右欄的草稿清單與流程詳情頁的「AI 產生」區塊。

## 事件

平台在某件業務發生後寫進 outbox（`event_outbox`）的一筆紀錄，例如「文件已確認」「Agent 任務已完成」。
事件與觸發它的業務寫入在同一個資料庫交易；投遞程序以 at-least-once 送到 n8n，觸發自動化流程。
每個事件有唯一的事件 ID（冪等鍵），payload 只放摘要，不含正式資料。型別名稱用 `<資源>.<過去式動作>`，
例如 `specification.confirmed`。目前有 `specification.confirmed`、`agent_task.completed`、`agent_task.failed`、發布事件（`release.requested`、`release.approved`、`release.rejected`、`release.deployed`、`release.failed`、`deployment.rolled_back`，P5-e2）與平台排程的 `schedule.tick`；Metadata Runtime 的簽核與資料異動事件見[應用事件](#應用事件)（P6-a2 #68）。見 ADR-0011、ADR-0019、ADR-0021、`integrations/n8n/README.md`。

一個事件寫進 outbox 時是一筆**廣播事件**（送到 n8n 的 `jb-one-events`），另外為每條訂閱它的啟用中自動化流程
各寫一筆**副本**（`target_flow_id`＝該流程，送到 `jb-one-flows/{flow_id}`）。`schedule.tick`（平台排程到期）
與重跑只有副本。

和「任務事件」（`task_events`，給 SSE 推播進度用）不同。

_避免使用_：訊息、通知（通知是自動化流程收到事件後做的事）。

## 應用事件

Metadata Runtime 在**同一個應用交易**裡寫進平台 `event_outbox` 的[事件](#事件)（P6-a2 #68，ADR-0021）：資料異動 `record.created`、`record.updated`、`record.deleted`、`record.transitioned`、`record.closed`，簽核 `approval.submitted`、`approval.approved`、`approval.rejected`、`approval.returned`（單被退回、等申請人補件）、`approval.completed` 與[逾期提醒](#逾期提醒) `approval.overdue`。payload 帶應用、環境、實體、單據 id、`title`、申請人與[目前簽核人](#目前簽核人)的 id，不帶其他欄位值與個資。測試與正式環境都會送出（帶 `environment`），QA 環境不送出。

## 目前簽核人

一張進行中的單，目前這一關還在等（`pending`）的核准人。應用事件的 `current_approver_ids` 是事件發生當下的快照；通知的收件人規則 `current_approver` 則經 runtime 內部介面查**當下**的目前簽核人（`GET /runtime/internal/apps/{code}/records/{entity}/{record_id}/current-approvers`）。

## 逾期提醒

簽核的某一關等待超過 `APPROVAL_OVERDUE_HOURS`（預設 24 小時，0＝不提醒）時，runtime 的背景任務發一次 `approval.overdue`（同一關只提醒一次，換關重新計時；QA 環境不提醒）。收到事件後寄不寄提醒、寄給誰由自動化流程決定（通常是[目前簽核人](#目前簽核人)）。

## 投遞程序

compose 服務 `event-dispatcher`（`python -m jb_one_worker.dispatcher`，與 api 同一個 image）：把 `event_outbox` 的事件簽章（HMAC-SHA256）後送到 n8n，at-least-once、失敗退避重試、連續失敗寫稽核並告警；同一個迴圈也負責平台排程（到期的 cron 發 `schedule.tick`）。不是 Celery worker，不跟 Agent 任務搶名額。

_避免使用_：dispatcher worker、事件 worker。

## 內部簽章

n8n 的平台節點呼叫平台內部端點（收件人解析、通知渲染與寄送、外部連線代呼叫）用的 HMAC 簽章：以 `INTERNAL_SERVICE_SECRET` 簽「時間戳、方法、路徑、body 雜湊」，300 秒內有效、Redis 防重放，內部端點不吃 Bearer。和事件投遞的簽章（`N8N_WEBHOOK_SECRET`，平台 → n8n）是兩把不同的金鑰。

## Provider

AI Gateway 底下對某一家模型 API 的實作（Anthropic、OpenAI、本地）。Agent 只面對 Gateway，不直接面對 Provider。見 ADR-0014。

## 對話

Project 底下使用者與 AI 的訊息序列（`conversations`／`messages`）。一個 Project 可以有多段對話，但共用同一份專案上下文。

## 任務

使用者送出需求後由 Orchestrator 建立的 `agent_tasks` 樹：父任務代表整次生成，子任務對應各 Agent 的階段。進度以 SSE 推播。

## 外部連線

IT Admin 在「自動化中心 › API 整合」維護的外部系統連線（`external_connections`）：HTTP API、SMTP、Teams Webhook、資料庫四種類型。
憑證加密存放、只能寫入不能讀出（只顯示末 4 碼）；每條連線有「允許的 Project」清單，**清單為空＝沒有任何 Project 可以使用**。
自動化流程（n8n）用連線時，由平台節點以內部簽章呼叫平台，**平台解出憑證並代為寄送或發出 HTTP 請求**（`notifications/send`、`connections/{id}/invoke`），憑證不進 n8n；內部 resolve 端點（把明文交給 n8n）只保留給特殊情況，每次取用都寫稽核。見 `docs/SECURITY.md`。

_避免使用_：Credential 管理（那是 n8n 自己的概念）、整合帳號。

## 平台節點

平台提供給 n8n 的 community node 套件 `n8n-nodes-jb-one`（`integrations/n8n/nodes/`）裡的六個節點：平台事件觸發、
收件人解析、送 Email、送 Teams、呼叫外部連線（另有「匯出應用報表」操作，P6-e）、回報執行結果。節點只負責呼叫平台（內部簽章），收件人解析、版型、
寄送與外部連線的憑證都在平台，不落 n8n。自動化流程的節點白名單以 `n8n-nodes-jb-one.<節點>` 表示。

_避免使用_：自訂節點、外掛節點。

## 收件人規則

自動化流程描述「通知誰」的方式：申請人、部門主管（目前解析成申請人部門的 Department Admin，沒有就往上層找；#136 會改成與簽核一致，用 `departments.manager_user_id`）、指定角色（`project:owner`、`project:member` 或平台角色代碼）、指定使用者，而不是寫死 Email；由「收件人解析」節點在執行時交給平台解析。「目前簽核人」由 P6-a2（#68）提供，「應用角色」（某個應用在某個環境擁有某個 DSL 角色的人，例如主管群）由 P6-e（#66）提供。每位收件人最後能收到哪些管道，還要依通知偏好與對 Project 的可見性過濾。

## 測試環境改寄

伺服器設定 `NOTIFICATIONS_REDIRECT_TO` 時，不在 `NOTIFICATIONS_ALLOWLIST` 的收件人一律改寄到測試信箱，內容頂部標示原收件人；只設白名單則白名單外不寄。正式環境不設定。

## 通知偏好

使用者自己決定哪些事件、從哪個管道（Email、Teams）收自動化流程寄出的通知（`notification_preferences`）。
可以設定「全部專案／某個 Project」×「全部事件／某個事件型別」×管道的開關；**沒有設定＝全部開啟**，越具體的設定越優先。
收件人解析與寄送都依它過濾，關閉的管道不送。在「設定 › 通知偏好」修改（任何登入者，只能改自己的），變更寫稽核。
系統告警（事件投遞連續失敗）不受通知偏好影響。

_避免使用_：訂閱設定、通知設定（容易和 IT Admin 的通知連線設定混淆）。

## 知識文件

公司內部、供 AI 與員工查詢的文件（`knowledge_documents`，由 `knowledge.manage` 的人上傳）。屬於某個部門或全公司，有資料分級與版本，處理成段落與向量後才能被檢索。和 Project 的「規格文件」（`specifications`）、對話「附件」不同。見 ADR-0018。

_避免使用_：知識條目、wiki 文章。

## 段落（chunk）

知識文件切成的檢索單位（`knowledge_chunks`），每段保存原文與向量。一份文件每個版本有自己的一批段落，檢索只用目前可用版本（`indexed_version`）的段落。

## 知識檢索

把查詢句經 AI Gateway 轉成向量，在使用者有權限的知識文件段落中依 cosine 相似度找出最相近的幾段（`search_knowledge`、`POST /knowledge/search`）。部門範圍與資料分級在查詢時過濾。

_避免使用_：搜尋（容易和列表的關鍵字篩選混淆）、RAG（只在談實作手法時用）。

## 引用來源

Requirement Agent 產出的文件所依據的知識文件段落（#64）。五份 Markdown 文件末尾的「## 引用來源」與 `structured.citations` 由程式依檢索結果產生（文件標題、段落序號、文件 ID），只在有命中且 Agent 實際引用時才有；Agent 不能自己編來源。

_避免使用_：參考資料、出處（和附件、規格文件混淆）。

## 純問答

使用者只是詢問公司規定或流程、沒有要建立或修改系統時，Requirement Agent 依知識庫檢索結果直接回答並附來源，不產生規格文件；查不到時回「知識庫沒有相關文件」（`answer_question`，#64）。

## 資料分級

知識文件的機敏程度：`public`、`internal`、`confidential`。設定 `KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS` 可指定哪些分級不送雲端：這些文件不產生向量、不可被 AI 使用（`ai_usable = false`）。見 ADR-0004、0018。

## Embedding

文字轉成向量的呼叫，由 AI Gateway 的 `embed()` 執行：先遮罩、只送遮罩後文字，並寫 `llm_calls`（`call_type = embedding`）。Provider 與對話的 Provider 分開（第一版 Voyage AI）。見 ADR-0018。

## 異常紀錄

一個告警或平台內部事件（任務卡住、Agent 連續失敗、AI Gateway 熔斷、備份失敗）對應的、可以追蹤到關閉的工作項目（資料表 `incidents`）。同一條告警規則、同一個目標在未關閉前再次觸發只會合併、遞增次數；關閉（已解決或誤報）後再觸發才開新的一筆。告警來源恢復不會自動關閉異常紀錄。見 #48。

_避免使用_：事件單、工單、ticket（ticket 是 SSE 的一次性憑證）。

## 告警規則

平台預設、集合固定的告警條件（服務不健康、5xx 比例、P95、任務卡住…），IT Admin 只能調整閾值、嚴重度、開關與靜音時段（資料表 `alert_rules`）。Prometheus 評估的規則由平台產生規則檔。

## 靜音時段

某條告警規則的一段時間（例如排程維護），期間內異常照常記錄，但不通知。

## 觀察期

正式發布（不是回復）成功後的一段時間（預設 10 分鐘，維運設定可改，0＝不觀察），平台每分鐘檢查 Metadata Runtime 的應用健康與各程式碼服務的健康；連續失敗達門檻（預設 3 次）就自動[回復](#回復)到發布前的版本（`triggered_by=maintenance`）。版本 `rollback_safe=false`（含破壞性變更）或第一次發布只開 critical 異常、通知 Project owner 與 IT Admin，不回復（ADR-0008、P7-h #60；資料表 `deployment_observations`）。

_避免使用_：灰度期、試用期。

## 通知路由

異常嚴重度對應的通知管道（平台內通知、Teams、Email），IT Admin 在維運設定頁設定；預設 critical／high 三個都送、medium／low 只送平台內。Teams／Email 由 ops-worker 寄出（P7-h #60）。
