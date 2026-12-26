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

## Agent 任務

Orchestrator 分派給某個 Agent 的一件工作（`agent_tasks`），一次任務可能有多次執行（`agent_executions`）。

## 應用 repo

內部 Gitea 上存放某個 Application 程式碼服務的 Git repo，一個應用一個。和平台本身在 GitHub 上的 repo 是不同的東西。見 ADR-0006。

## Agent token

平台為某個應用 repo 產生、只能存取那一個 repo 的 Gitea 憑證（repo 專屬的受限帳號＋`write:repository`、`write:issue` scope），加密存在平台，只給 worker 使用。和平台用來建 repo 的「Gitea 管理 token」不同。

## 程式碼服務與服務 manifest

Metadata 做不到的功能，由 Agent 在應用 repo 寫成的 FastAPI（api）或 Next.js（page）服務；一個服務＝repo 根目錄的一個子目錄＝一個 container。repo 根目錄的 `jb-one.manifest.json`（服務 manifest）列出所有服務（名稱、種類、port、需要的 secret）。DSL 的 `services` 段落是引用目錄，manifest 是實際存在的服務清單，兩者用 `check_service_references` 對照。平台代理（之後是 runtime）用應用專屬金鑰簽章身分 header，服務只信任簽過章的請求。見 ADR-0002、`docs/CODE_SERVICES.md`。

## 服務合約

Architect Agent 讀完需求文件後產出的文件，說明哪些需求由 Application DSL（Metadata）涵蓋、哪些要拆成程式碼服務（api／page），每個服務的名稱、種類、端點或路由與需要的資料表。存成 `specifications` 的 `service_contract`（Markdown 說明加結構化 JSON）。Project Owner 確認服務合約之後，任務才會進入程式碼階段；合約沒有任何服務時，程式碼階段直接略過（`skipped`）。見 `docs/CODE_SERVICES.md`「服務合約」。

## Docker Sandbox 與建置

程式碼服務的**建置**（`code_service_builds` 的一筆）＝在 Docker Sandbox 用平台預製的 base image 建 image，再跑品質檢查（秘密掃描、Dockerfile 非 root，加上 Ruff／mypy／pytest 或 ESLint／tsc／vitest）。**Docker Sandbox** 是用過即丟、沒有對外網路、有 CPU／記憶體／PID／時間上限的容器，由獨立的 **sandbox-worker**（唯一掛 Docker socket 的平台容器）建立與清除。建置狀態 queued → building → checking → passed／failed，結果回報成 Gitea 狀態檢查。見 `docs/CODE_SERVICES.md`「建置與品質檢查」。

## 發布

把 Application 的某個版本部署到正式環境。一律要人工核准，核准者依變更類型而定。見 ADR-0008。部署到測試環境不叫發布。

_避免使用_：上線（容易和「平台正式上線」混淆）。

## 回復

把正式環境退回上一個已發布的版本。健康檢查失敗時可以自動執行。

_避免使用_：Rollback（中文文件裡統一用「回復」，API 路徑維持 `/rollback`）。

## 專案成員

被加入某個 Project、可以參與對話與需求的使用者（`project_members`）。和「應用使用者」不同。見 ADR-0010。

## 應用使用者

有權使用某個已發布 Application 的員工，由應用的 DSL 權限決定，和專案成員無關。

## 應用角色

Application DSL 的 `roles` 宣告的角色，例如申請人、資訊部人員、主管。Project Owner 把應用角色指派給平台使用者、部門或平台角色（`app_role_assignments`），DSL 的 `permissions` 與簽核再依應用角色決定能做什麼、看得到哪些資料。標了 `default` 的應用角色所有人自動擁有。和平台角色（System Admin、IT Admin 等）是兩回事。

## 應用 schema

Metadata Runtime 為每個應用、每個環境建立的 PostgreSQL schema（測試環境叫 `app_<code>_test`），裡面放實體資料表、簽核紀錄、異動紀錄與 outbox。只有該應用專屬的 DB Role 能存取。由 runtime 依 DSL 管理，不屬於 Alembic migration。見 ADR-0001、ADR-0016。

## 實體登錄表（physical）

應用 schema 的 `schema_meta.physical` 欄位，記錄該 schema 裡**實際存在**的資料表、欄位（型別、SQL 型別、關聯實體）與從 DSL 產生的索引。部署時 planner 拿它和目標 DSL 比對，決定要做哪些 DDL；DSL 拿掉的欄位仍留在裡面（資料表欄位不會被 DROP，ADR-0015）。不是 Alembic 的東西，也不是 DSL 的一部分。

## 內部介面

Metadata Runtime 的 `/runtime/internal/*` 端點（部署、重設測試資料），只給平台後端（worker、api）在內部網路用共享密鑰 `RUNTIME_INTERNAL_SECRET` 呼叫，使用者的登入 token 不能用。正式環境的反向代理必須擋下它。和給瀏覽器用的 `/runtime/apps/*` 是兩回事。見 ADR-0016、`docs/SECURITY.md`。

## 測試環境

讓專案成員試用某個應用版本的執行環境。對 Metadata 應用來說，測試環境就是一個應用 schema 加上 `applications.test_version_id` 指標，沒有 build，也沒有 image。部署到測試環境只做加法的資料結構變更（ADR-0015），畫面上要有明顯的「測試環境」標示。部署到測試環境不叫發布。

_避免使用_：預覽環境、staging。

## 合併閘門

AI 任務的「測試環境部署」階段合併 PR 之前的條件。Phase 4 只有一條：每個服務最近一次建置 passed，而且建置的 commit 就是 feature branch 目前的 head；通過後平台用 Gitea 管理 token 合併。Phase 5 在同一個位置加 QA 與資安閘門（ADR-0006）。見 `docs/CODE_SERVICES.md`「合併與部署」。

## 應用憑證

程式碼服務需要、但不能寫進程式碼的外部憑證（例如 ERP 的 API key），名稱在 manifest 的 `required_secrets` 宣告，值由 IT Admin 在平台填寫、加密存在 `app_secrets`，部署時才注入該服務的 container。缺少時部署停在「等待憑證」（`deployments.status=waiting_secrets`）。

_避免使用_：密碼、環境變數（指這個概念時）。

## 自動退回

部署到測試環境時，新版本的程式碼服務起不來或沒通過健康檢查，平台自動建立一筆 `rollback_from` 的部署，把測試環境切回上一版（`applications.test_version_id` 本來就沒有切換）。手動切回舊版叫「回復」（`POST /applications/{id}/environments/test/rollback`）。

## 簽核

應用裡要等人處理的審核流程，寫在 DSL、由 Metadata Runtime 的簽核引擎執行。見 ADR-0011。

## 自動化流程

由 n8n 執行、不需要等人的流程：通知、排程、外部系統串接。由 runtime 事件觸發。

_避免使用_：Workflow（規格書同時用它指簽核和自動化，容易混淆；`workflows` 資料表名稱等設計時再確認）。

## Provider

AI Gateway 底下對某一家模型 API 的實作（Anthropic、OpenAI、本地）。Agent 只面對 Gateway，不直接面對 Provider。見 ADR-0014。

## 對話

Project 底下使用者與 AI 的訊息序列（`conversations`／`messages`）。一個 Project 可以有多段對話，但共用同一份專案上下文。

## 任務

使用者送出需求後由 Orchestrator 建立的 `agent_tasks` 樹：父任務代表整次生成，子任務對應各 Agent 的階段。進度以 SSE 推播。

## 異常紀錄

一個告警或平台內部事件（任務卡住、Agent 連續失敗、AI Gateway 熔斷、備份失敗）對應的、可以追蹤到關閉的工作項目（資料表 `incidents`）。同一條告警規則、同一個目標在未關閉前再次觸發只會合併、遞增次數；關閉（已解決或誤報）後再觸發才開新的一筆。告警來源恢復不會自動關閉異常紀錄。見 #48。

_避免使用_：事件單、工單、ticket（ticket 是 SSE 的一次性憑證）。

## 告警規則

平台預設、集合固定的告警條件（服務不健康、5xx 比例、P95、任務卡住…），IT Admin 只能調整閾值、嚴重度、開關與靜音時段（資料表 `alert_rules`）。Prometheus 評估的規則由平台產生規則檔。

## 靜音時段

某條告警規則的一段時間（例如排程維護），期間內異常照常記錄，但不通知。
