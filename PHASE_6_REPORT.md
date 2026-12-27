# Phase 6 報告：企業自動化整合（可獨立於 Phase 3 的部分）

日期：2026-12-25（2026-12-27 合併前依 `main` 現況更新，見第 0 節）　｜　範圍：issue #41（子票 #69、#61、#70、#62、#64、#63、#65）

## 摘要

Phase 6 母票（#41）要讓 AI 生成的應用長成「完整的企業管理系統」：簽核與資料異動會可靠地發出事件、n8n 執行通知／排程／外部串接、Email 與 Teams 通知、外部系統整合、報表、知識庫與 Workflow Agent。其中**依賴 Phase 3（Metadata Runtime、Application DSL、簽核引擎）的四張子票**（P6-a2、P6-d2、P6-e、P6-g2）當時不能做；Phase 3 現已完成（`PHASE_3_REPORT.md`），其中 P6-g2（#72）已實作（第 0b 節）；P6-a2（#68）見第 0a 節。本報告涵蓋**已完成的六張**（P6-a、d、f、b、g1、c，皆已 squash 合併進 `main`）與文件對齊（P6-h，本票）。

已完成的部分：平台層的事件 outbox 與投遞程序、內建 n8n 執行器（compose、HMAC 簽章、編輯器反向代理）、自動化流程（版本、啟用同步 n8n、事件分送、平台排程、執行回報與重跑）與自動化中心、外部連線管理（憑證加密）、n8n 平台節點套件與 Email／Teams 通知（收件人解析、通知偏好、測試環境改寄）、知識庫（pgvector、Gateway `embed()`、Voyage、部門與分級過濾）、Requirement Agent 引用知識庫與純問答。

但**驗收尚未通過，也還不能通過**：

1. **Phase 6 的端到端驗收（差旅申請與核銷案例：送出、通知主管、核准、通知申請人、逾期提醒、月報寄出）無法執行**：需要 Runtime 的簽核事件接進 outbox（P6-a2 #68）與 DSL 報表（P6-e #66）；Phase 3 的簽核引擎已完成，但它寫的是**應用 schema 的 `outbox`**，event-dispatcher 只送平台的 `event_outbox`，由誰投遞仍未定（第 0 節）。平台事件目前只有「文件確認」「AI 任務結束」與平台排程。
2. **真 Voyage／Anthropic 一次都沒有跑過；真 n8n、真 SMTP（Gmail）、真 Teams 只在本機各跑過一次**（拋棄式 n8n 容器＋主機上的 api／event-dispatcher，第 4b 節），compose 全套環境沒有。自動化測試一律用假 n8n（httpx mock）、假 Provider、假 embedding。
3. **CI**：Phase 6 的 6 個 PR 開出時 GitHub Actions 因帳單問題沒有啟動；帳單恢復後 6 個 PR 已在 2026-12-26 依序 squash 合併進 `main`。`main` 合併 #109 後的 run（`7c90ecb`）**infrastructure job 的 Semgrep 步驟失敗**，見第 3 節。平台節點套件（`integrations/n8n/nodes`）仍沒有 CI job。
4. **本票沒有 build Docker image、也沒有啟動 compose 的新服務**（`event-dispatcher`、`n8n`、三個一次性服務）；CI 的 infrastructure job 只做 `docker compose config` 與靜態規則。
5. 本票（#65）當時發現 `make lint` 在 #109 尾端是紅的（第 4 節）；**合併進 `main` 後已修好**，2026-12-27 在本分支重跑 `make lint` 全部通過。
6. **migration 已重新編號三次**：原本 `0008`～`0012` 與 `main`、其他分支撞號；2026-12-26 先改為 `0017`～`0021`、再順延為 `0018`～`0022`，合併時 `main` 又多了 `0018_app_secrets_waiting_secrets`，**最終為 `0019`～`0023`**（head `0023`，下一個用 `0024`），見第 9 節。ADR 也改號：embedding 是 ADR-0018（原 0015）、n8n 受控執行器是 ADR-0019（原 0016），見第 0 節。

## 0a. P6-a2（#68）：Runtime 事件接進 outbox、目前簽核人、逾期提醒（2026-12-27）

- **投遞方式（第 6 節第 11 項）已決定**：runtime 在應用交易裡暫時回到登入角色 `runtime`，直接寫平台 `event_outbox`（廣播＋流程副本），由既有的 event-dispatcher 投遞；`runtime` 只有 `event_outbox` 的欄位層級 INSERT，RLS 限制只能寫 `record.*`／`approval.*`（migration `0028`、ADR-0021）。QA 環境的事件只留在 QA schema、不送出；測試與正式 schema 的 `outbox` 表不再寫入（保留）。
- **事件**：`record.created／updated／deleted／transitioned／closed`、`approval.submitted／approved／rejected／returned／completed／overdue`；payload 有應用、環境、實體、單據 id、`title`、申請人與目前簽核人 id，**不含其他欄位值**（DSL 1.0 沒有欄位分級）。
- **收件人解析**：`current_approver` 經 runtime 內部介面查當下的目前簽核人；`applicant` 對應用事件改看 `applicant_id`；應用事件的關係人看得到完整內容。
- **逾期提醒**：runtime 背景任務（`APPROVAL_OVERDUE_HOURS`、`APPROVAL_OVERDUE_SCAN_INTERVAL_SECONDS`），固定表升 v3（`approval_steps.overdue_notified_at`）。
- **端到端**：`apps/api/tests/test_app_events_e2e.py` 以假 n8n＋假 SMTP 跑「差旅申請送出 → 主管收到通知 → 逾期提醒 → 核准 → 申請人收到通知」（月報寄出屬 P6-e #66，仍未做）。真 n8n、真 SMTP 沒有跑。
- 摘要第 1 點的端到端驗收因此只剩「月報寄出」與真環境驗證。

## 0b. P6-g2（#72）：Workflow Agent 產生自動化流程草稿、Orchestrator 的 `automation` 階段（2026-12-28）

- **決定**見 [ADR-0022](docs/adr/0022-workflow-agent-compiles-flow-specs-into-drafts.md)：A08 同一個代碼兩個子圖（`workflow`、`automation`）；`automation` 排在 `app_release` 之後、`architecture` 之前，任務樹變成 **14 個階段**；需求沒有自動化需要時階段 `skipped`（狀態機新增 `running → skipped`）；模型交流程規格、`compile.py` 編成 n8n 定義，**兩層白名單**（Agent 只用 6 種節點，不能用 Code 節點）；產出寫成 `draft`、不啟用、不同步 n8n；外部連線用 `__JB_ONE_CONNECTION_<KEY>__` 佔位，Project Owner 在工作區右欄「確認啟用」時選（`POST /automation-flows/{id}/confirm`）。
- **migration `0030`**：`automation_flows` 加 `source_task_id`、`agent_key`（同 Project 唯一）、`agent_spec`，資料表數不變（58 張）。下一個 migration 用 `0031`。
- **報表改由 A04 產生**（#66 留下的）：skeleton 的頁面型別多 `report`，`submit_pages` 一起交 `reports`，`read_dsl_schema` 多 `reports` 段落；`app_release` 用 UI 片段的 `reports`（舊片段沒有這個鍵時沿用上一版）。
- **修改**：沿用需求修改機制，同一段對話說「逾期三天再提醒一次」＝新的生成任務，`automation` 沿用 key 產新版本，並由程式比對兩版規格在對話說明差異；流程啟用中時不改觸發事件型別與 cron。
- **前端**：工作區右欄「自動化流程草稿」（需人工提供、外部連線選單、確認啟用／啟用新版本）、流程詳情的「AI 產生」區塊、`automation` 階段卡與產出卡、失敗原因 `automation_invalid`。
- **未驗證**：真 Claude 產生的流程品質（prompt 與範例只用假 Provider 測過）；編出來的 IF（`typeVersion` 2）與 Wait（`typeVersion` 1.1，`resume=timeInterval`）參數沒有在真的 n8n 上跑過，owner 驗證步驟見 `integrations/n8n/README.md`「owner 驗證」第 8 項。
- 第 11 節的 #72 阻擋已解除並完成；仍未決定的是手動建立流程的環境過濾（第 6 節第 12 項）。

## 0. 合併前依 `main` 現況的更新（2026-12-27）

本票原本寫在 #109 的分支上（舊 base `c195343`）；#98～#109 squash 進 `main`（`7c90ecb`）後，本票以 `main` 為底重新套用，並把報告與文件裡的數字依 `main` 重新核對：

| 項目 | 舊 base 上的寫法 | `main` 現況（本票已改） |
|---|---|---|
| Phase 6 的 migration | `0018`～`0022` | `0019` 事件 outbox → `0020` 外部連線 → `0021` 知識庫（pgvector）→ `0022` 自動化流程 → `0023` 通知；head `0023`，下一個 `0024` |
| 資料表 | 47 張（更早寫 32 張） | **48 張**（實際 DB 核對；`main` 到 `0018` 共 37 張，Phase 6 新增 11 張） |
| 權限碼 | 23 個 | **37 個**（`len(PERMISSIONS)`；Phase 6 新增 5 個） |
| OpenAPI | 107 個 method＋path | **173 個**（不含不在 OpenAPI 的 n8n 編輯器代理與程式碼服務代理） |
| ADR 編號 | embedding＝0015、n8n＝0016 | embedding＝**ADR-0018**（`main` 已改號）；n8n 受控執行器＝**ADR-0019**（`main` 已有 0016 runtime 認證、0017 部門主管；本票改號，所有引用一併改） |
| Phase 狀態 | Phase 3～5 尚未開始 | Phase 3、4、7 已完成；**Phase 5（#73～#79）尚未開始**；Phase 6 依賴 Phase 3 的四張（#68、#67、#66、#72）可以開工 |
| A08 Workflow Agent | 尚未實作 | Phase 3（#86）已實作**簽核流程 DSL**；產生自動化流程（P6-g2 #72）已實作（`automation` 階段，第 0b 節） |

**已知待處理、不在本票修（已開票）**：

- **#134**（PR #135）：`contract_confirmation` 與 `rerun_task` 把任務轉 `failed` 時沒發 `agent_task.failed` 事件，訂閱失敗事件的流程會漏收。
- **#136**（PR #137）：通知收件人規則的 `department_manager` 仍用舊的推導方式，要改用 `departments.manager_user_id`（ADR-0017）；同票處理 `GLOSSARY.md`／`AGENTS_CATALOG.md` 的 ADR 引用。
- **#68、#66、#67、#72**：原本等 Phase 3 的 Phase 6 子票，Phase 3 已完成，可以開工（第 11 節）。
- **應用 schema 的 `outbox`（Phase 3 #84 寫入）由誰投遞仍未定**：event-dispatcher 只讀平台的 `event_outbox`；要由 runtime 自己送、或改寫進平台 `event_outbox` 由 event-dispatcher 送，待 #68 決定（`SECURITY.md` 風險表已更新）。

## 1. 已完成

六個 PR 已在 2026-12-26 依 **#98 → #100 → #102 → #103 → #104 → #109** 的順序 squash 合併進 `main`（`c9b271a`、`2bc9394`、`f990ffe`、`382e554`、`769eb42`、`7c90ecb`）；本票是 PR #110。下表的 migration 欄是**合併後的最終編號**。

| 票 | PR | 內容 | migration | 後端 pytest | 前端 vitest |
|---|---|---|---|---|---|
| #69 P6-a | #98 | 事件 outbox（`event_outbox`、`automation_delivery_state`）、投遞程序 `event-dispatcher`（HMAC、`FOR UPDATE SKIP LOCKED`、退避、告警稽核）、n8n 進 compose（`n8n-db-init`、`n8n-import`、受限 DB Role）、驗章範例流程、n8n 編輯器反向代理、權限碼 `automation.read／manage` | 0019（原 0008） | 426 | （PR 描述沒有列） |
| #61 P6-d | #100 | 外部連線（HTTP、SMTP、Teams Webhook、PostgreSQL；MSSQL 只能登錄）、AES-256-GCM 憑證加密與換金鑰腳本、測試連線與 SSRF 防護、內部 resolve 端點（HMAC）、API 整合頁、權限碼 `integrations.manage` | 0020（原 0009） | 574 | 275（30 files） |
| #70 P6-f | #102 | Gateway `embed()`（ADR-0018、Voyage `voyage-3.5` 1024 維）、知識庫（`knowledge_documents`、`knowledge_chunks`、HNSW）、上傳／切段／embedding（worker）、版本切換、資料分級與雲端封鎖、SQL 層過濾的檢索與 `POST /knowledge/search`、知識庫頁、權限碼 `knowledge.read／manage` | 0021（原 0011；`CREATE EXTENSION vector`） | 607 | 292（32 files） |
| #62 P6-b | #103 | 自動化流程定義（版本、白名單驗證）、啟用／停用同步 n8n、事件分送（每條流程獨立 webhook）、平台排程（cron、Asia/Taipei）、執行回報與重跑、自動化中心前端（工作流程、排程管理、分頁） | 0022（原 0010） | 655 | 330（37 files） |
| #64 P6-g1 | #104 | `knowledge_search` 工具、Requirement Agent 檢索節點、引用來源（程式產生）、純問答 `answer_question`、`min_score` 門檻、執行日誌的檢索文件、任務明細與文件預覽的引用顯示 | 無 | 678 | 342（39 files） |
| #63 P6-c | #109 | n8n 平台節點套件 `n8n-nodes-jb-one`（六個節點）與 `n8n-nodes-build` 安裝、內部服務簽章、收件人解析、通知偏好、Email／Teams 渲染與寄送、測試環境改寄、外部連線代呼叫、投遞告警接上、示範流程 | 0023（原 0012） | 734 | 353（41 files）；節點套件 Jest 38 |
| #65 P6-h | #110 | 文件對齊、ADR-0019、`scripts/phase6-smoke.py`、本報告 | — | — | — |

數字來源：各 PR 描述（各 PR 在自己那一層的測試數，含鏈上前面的票；本機 PostgreSQL 15／18＋pgvector＋fakeredis）。前端測試數在 #98 的描述中沒有列。合併進 `main`（含 Phase 3／4／7）後的整體數字見第 3 節「本票合併前的重跑」。

### 專案目錄（Phase 6 後的變化）

```
apps/api                       新增 /automation（n8n 反向代理）、/automation-flows、/integrations、/knowledge、/notifications、/me/notification-preferences；templates/notifications/（Jinja2 版型）
apps/web                       新增自動化中心（/automation/flows、/schedules、/integrations）、知識庫頁（/settings/knowledge）、通知偏好區塊、任務明細的「檢索的知識文件」
apps/agent-engine              Requirement Agent 接知識庫（retrieve 節點、knowledge_search、answer_question）
apps/worker                    事件投遞程序 dispatcher.py、知識文件處理任務
integrations/llm               Gateway embed()、Voyage Provider、FakeEmbeddingProvider
integrations/n8n               驗章範例流程、示範流程、nodes/（平台節點套件）、匯入與安裝腳本
database                       migration 0019～0023（鏈順序 …→0016→0010→0017→0018→0019→…→0023，0018 以前是 main；重新編號前是 0008～0012）
scripts/                       新增 phase6-smoke.py、integrations-rekey.py
docs/adr/                      新增 0018（embedding，原 0015）、0019（n8n 受控執行器，原 0016）
```

資料表共 **48 張**（`main` 到 `0018` 共 37 張，Phase 6 新增 11 張：`event_outbox`、`automation_delivery_state`、`external_connections`、`external_connection_projects`、`knowledge_documents`、`knowledge_chunks`、`automation_flows`、`automation_flow_versions`、`automation_flow_runs`、`notification_preferences`、`notification_deliveries`）；權限碼共 **37 個**（Phase 6 新增 5 個：`automation.read／manage`、`integrations.manage`、`knowledge.read／manage`）；OpenAPI 列出 173 個 method＋path（2026-12-27 在合併後的程式碼核對）。見 `docs/ERD.md`、`docs/API_SPEC.md`。

## 2. 技術版本（Phase 6 新增，依 lockfile 與 compose）

| 項目 | 版本 |
|---|---|
| n8n | `n8nio/n8n:1.123.112`（1.x 維護線；2.x 有破壞性變更，升級另評估） |
| PostgreSQL＋pgvector | `pgvector/pgvector:0.8.7-pg18-trixie`（compose、CI）；本機測試用 PostgreSQL 18＋pgvector 1.0.0 |
| embedding | Voyage AI `voyage-3.5`、1024 維（預設價 USD 0.06／百萬 token，**未經 owner 確認**） |
| croniter／Jinja2／cryptography | 6.2.4／3.1.6／51.0.1（`apps/api/uv.lock`） |
| 平台節點套件 | `n8n-nodes-jb-one` 0.1.0（devDependency `n8n-workflow` 1.120.39，只用型別） |

其餘同 `PHASE_2_REPORT.md`。

## 3. 測試與 CI 結果

### CI（GitHub Actions）

**當時（2026-12-25）全部失敗，job 沒有啟動**。Phase 6 各 PR 分支當時最新一次 run（每個 run 的三個 job（frontend、backend、infrastructure）都是 0 個 step）：

| 分支（PR） | Run | commit | 結果 |
|---|---|---|---|
| `issue-69-event-outbox-n8n`（#98） | [51757441273](https://github.com/yaotony/jb-one/actions/runs/51757441273) | `3b6d0ca` | failure |
| `issue-61-external-connections`（#100） | [51762668051](https://github.com/yaotony/jb-one/actions/runs/51762668051) | `54ad41c` | failure |
| `issue-70-knowledge-base`（#102） | [51763822302](https://github.com/yaotony/jb-one/actions/runs/51763822302) | `3f2b68e` | failure |
| `issue-62-automation-flows`（#103） | [51764811325](https://github.com/yaotony/jb-one/actions/runs/51764811325) | `89c6f04` | failure |
| `issue-64-requirement-knowledge`（#104） | [51767636808](https://github.com/yaotony/jb-one/actions/runs/51767636808) | `57cf803` | failure |
| `issue-63-notifications-n8n-nodes`（#109） | [51771236897](https://github.com/yaotony/jb-one/actions/runs/51771236897) | `e233515` | failure |

51771236897 的 annotation：

> The job was not started because recent account payments have failed or your spending limit needs to be increased. Please check the 'Billing & plans' section in your settings

所以當時 lint、測試、`alembic check`、seed 冪等、compose 檢查、gitleaks、pip-audit **在 CI 上都沒有跑過**，第 1 節的數字都是本機驗證。

**帳單恢復後（2026-12-26）**：六個 PR 依序合併進 `main`，`main` 每次 push 都有 run，但合併 #98～#104 時的 run 都被後一次 push 取消（cancelled）。合併 #109 後的 run [51972560270](https://github.com/yaotony/jb-one/actions/runs/51972560270)（`7c90ecb`）：frontend、templates、e2e、restore-drill 通過，**infrastructure 的 Semgrep 步驟失敗**（之後的 Trivy 步驟因此略過），backend 在本票撰寫時（2026-12-27）仍顯示執行中。Semgrep 的失敗原因在本機以同版 Semgrep 重現：`0021_knowledge_base.py` 以 f-string 組向量欄位的 DDL（見下方重跑表），需要另開票修（例如對 `dimensions` 先轉 `int` 並在規則加例外，或改用不觸發規則的寫法）；**合併本 PR 前要先處理或確認 owner 接受**。

**CI 仍缺少的 job（`.github/` 不在 Phase 6 各票與本票的範圍，請 owner 處理）**：在 `.github/workflows/ci.yml` 為平台節點套件加一個 job：`cd integrations/n8n/nodes && npm ci && npm run lint && npm run build && npm test`（可加 `npm audit --omit=dev`）。`npm ci` 會連 npm registry。

### 各 PR 的本機驗證

各 PR 都在本機臨時 PostgreSQL（#98、#100 用 15；#102 起用 18＋pgvector）與 fakeredis TCP 伺服器上驗證，PR 描述都記為通過 ruff check／format 與五組 mypy，#100 另記 `alembic check`（head 0009 時）通過，#100 起另記前端 lint／typecheck／vitest／build。數字見第 1 節的表。#98 的描述記「沒有執行任何 docker 指令」，#100 記 `check-compose.sh` 沒實際跑過 docker。

### 本票合併前的重跑（2026-12-27，本分支併入 `main` `7c90ecb` 後）

| 項目 | 指令 | 結果 |
|---|---|---|
| migration | `alembic upgrade head`（空資料庫，PostgreSQL 18＋pgvector）、`alembic check`、`alembic heads` | 通過；head `0023`、無差異；48 張表 |
| 後端 lint | `make lint`（ruff check、ruff format --check、三組 mypy） | 通過 |
| 後端測試 | `make test`（`REQUIRE_SERVICES=1`、`APP_ENV=test`，臨時 PG18＋fakeredis） | **2389 passed、2 skipped**（兩個都是預設不跑的模板工具鏈測試） |
| 前端 | `pnpm -r typecheck`、`pnpm lint`、`pnpm test`、`apps/web` build | 通過；web 71 files／713 tests、shared-types 59 tests |
| 平台節點套件 | `integrations/n8n/nodes`：`npm ci`、lint、build、Jest | 通過；3 suites、38 tests |
| compose | `scripts/check-compose.sh`（暫時複製 `.env.example` 為 `.env`，跑完刪除） | 通過 |
| 文件 | `python3 scripts/check-docs-alignment.py`、`python3 scripts/check-doc-links.py`、`npx -y markdownlint-cli2` | 對照找不到 0 項；壞連結 0；markdownlint 0 |
| `scripts/phase6-smoke.py` | ruff check、ruff format --check、mypy；缺帳密時結束碼；knowledge 閘門判斷用假 client 模擬四種情況 | 通過；缺帳密結束碼 2；模擬結果符合預期（沒有對真 api 重跑） |
| Semgrep | CI 同版 `semgrep==1.146.0`、`.semgrep/rules.yml` | **1 項 blocking（`main` 既有）**：`database/migrations/versions/0021_knowledge_base.py:164` 以 f-string 組 `ALTER TABLE … vector({dimensions})`，規則 `py-sql-string-formatting`。這就是 `main` CI infrastructure 失敗的原因；屬 migration 程式碼，本票沒有改 |

### 本票（#65）當時在 #109 尾端的重跑（2026-12-25，PostgreSQL 18＋pgvector 1.0.0＋fakeredis，`REQUIRE_SERVICES=1`、`APP_ENV=test`；以下 migration 編號是當時的舊編號）

| 項目 | 結果 |
|---|---|
| `alembic upgrade head`（空資料庫） | 通過：`0001→…→0007→0008→0009→0011→0010→0012`（重新編號前的舊編號；現為 `…→0016→0010→0017→0018→0019→…→0023`） |
| `alembic check` | 通過（No new upgrade operations detected） |
| `uv run pytest -q -rs` | **734 passed**（約 6 分鐘），與 #109 描述相同 |
| `integrations/n8n/nodes`：`npm ci`、lint（`tsc --noEmit`）、build、Jest | 通過；**3 suites、38 tests** |
| 前端：`pnpm install --frozen-lockfile`、`pnpm lint`、`pnpm typecheck`、`pnpm test` | 通過；**41 files、353 tests**（沒有重跑 `pnpm build`，引用 #109 描述） |
| `make lint` 的範圍（ruff check、ruff format --check、三組 mypy） | **mypy 三組全部通過**（194／14／50 個檔案）；**ruff check 有 1 個錯誤、ruff format --check 有 2 個檔案要重排**，見第 4 節（不是本票造成：本票沒有改任何在 lint 範圍內的檔案） |
| `scripts/phase6-smoke.py`：`ruff check`、`ruff format --check`、`mypy`（`scripts/` 不在 `make lint` 範圍，手動執行） | 通過 |
| 文件 mermaid 圖（`ARCHITECTURE.md` 與 `ERD.md` 共 12 張）用 mermaid 11 的 `parse()` 檢查語法 | 全部通過；沒有實際渲染成圖片看版面 |
| `docker compose config`、image build、compose 啟動 | **沒有執行**（依規定不執行 docker） |

### `scripts/phase6-smoke.py` 的本機驗證範圍

在 in-process api（PostgreSQL 18＋fakeredis＋假 Provider＋假 embedding＋Celery eager）上：

- `knowledge`：上傳 → 處理 → 檢索 → 需求分析 → 通過（假 Provider 腳本讓模型引用 `K1`）→ 清理，結束碼 0；另外踩到一個設定：api 在主機直接執行時 `KNOWLEDGE_ROOT`（預設 `/data/knowledge`）要改成可寫目錄，否則上傳回 500（`.env.example` 已有說明）。2026-12-27 依 Phase 3 調整：需求分析完成後任務停在確認文件閘門（`waiting_user`＋`waiting_reason=confirm_documents`，#86），腳本原本會把它當成「回問釐清」而自動回覆；已改成在閘門判定引用、不按「開始生成應用」，沒加 `--keep` 時取消該任務（以假 client 模擬四種情況驗證，沒有對真 api 重跑）。
- `notify`：沒有流程也沒給 smtp 連線 → 結束碼 2；建立示範流程但 `N8N_API_KEY` 未設定 → 啟用回 503，腳本清掉剛建立的流程、結束碼 1；把流程用 SQL 標成 active、由另一個程序**模擬 n8n 回報**執行結果 → 通過、結束碼 0；沒有回報 → 逾時、結束碼 3。
- 缺帳密或連不上 api → 結束碼 2。

**這些都不是真 n8n、真 SMTP、真 Voyage、真 Anthropic 的證據。**

## 4. 本票發現：文件與程式碼的不一致

### 已修在文件（本票）

見各檔的 commit。重點：`ARCHITECTURE.md` 的元件表缺 n8n／event-dispatcher／三個一次性服務／`n8n-data` volume、migration 只寫到 `0008`＋`0011`、ADR 表缺 n8n 受控執行器（現為 0019）、「尚未建立的目錄」還列 `integrations/n8n`；`ERD.md` 的 `created_by`／`status` 欄位清單漏了新表與 `llm_calls`；`API_SPEC.md` 開頭仍寫「Phase 2 結束」且端點分組表缺自動化、外部連線、自動化流程；`SECURITY.md` 的標題前缺空行、Agent 邊界漏了 `knowledge_search`、風險表沒有 prompt injection／embedding 費用／節點套件 CI 三項；`GLOSSARY.md` 的外部連線仍寫「以 resolve 端點取得憑證」（#63 起改為平台代發）、缺投遞程序／內部簽章／收件人規則／測試環境改寄；`AGENTS_CATALOG.md` A08 沒標 P6-g2；`DEVELOPMENT.md` 的 migration 說明還寫「最新是 0009」、臨時資料庫沒提 pgvector、環境變數表缺 Phase 6 變數；規格書開頭的差異表缺 embedding 與 n8n 的 ADR（現為 0018、0019）。

### 判斷該改程式碼或其他檔案、本票**沒有改**（請另開票）

2026-12-27 合併前再核對一次：第 1 項已在 `main` 修好；第 2～6 項仍成立。

1. ~~**`make lint` 在分支尾端是紅的**~~（已在 `main` 修好）：`apps/worker/jb_one_worker/settings.py:56` 的 `frontend_url` 描述字串超過 100 字寬（E501，且 `ruff format` 要重排）；`integrations/llm/README.md` 程式碼區塊的行內註解空白（ruff 0.17.8 會格式化 Markdown 裡的 Python 區塊，要求註解前兩個空白）。#109 描述寫「ruff check／format --check：通過」，與重跑結果不符。兩處都是一行等級的修正，但屬於程式碼與 `integrations/`，不在本票範圍。
2. **`.env.example`、compose 沒有列的設定**：`INTERNAL_SIGNATURE_MAX_SKEW_SECONDS`、`N8N_PROXY_TICKET_TTL_SECONDS`、`N8N_PROXY_TIMEOUT_SECONDS`、`ANTHROPIC_BASE_URL`、三個 Redis key 前綴在 `Settings` 裡有欄位，但 `.env.example` 沒有、compose 也不會傳進容器；本票已在 `DEVELOPMENT.md` 標為「進階變數」。要不要補進 `.env.example` 與 compose 是程式碼／設定的決定。
3. **`integrations/n8n/README.md`**：事件型別表中間有空行，`schedule.tick` 那一列在 Markdown 裡會被切成表格外的文字；「owner 驗證（真 compose）」的預期輸出寫 `n8n-db-init、n8n-import exited (0)`，漏了 `n8n-nodes-build`。
4. **母票 User Story 48 沒有任何子票涵蓋**：平台 Dashboard 顯示「今日自動化流程執行數、失敗數與知識庫文件數」。`/dashboard/summary` 沒有這些欄位，#62、#63、#69、#70 的範圍也沒有它（#66 只涵蓋應用內報表的 Dashboard 元件）。需要補一張票。
5. **規格書的 `/applications/{id}/workflows` 在實作中是 `/projects/{pid}/automation-flows` 與 `/automation-flows/{id}`**（ADR-0003 一個 Project 一個 Application；Phase 6 開發時 `main` 還沒有應用）；`applications` 現已存在，要不要補 `/applications/{id}/…` 的別名，等 P6-g2（#72）時決定。
6. **#109 的描述說「CI 沒有加節點套件的 job（`.github` 不在本票影響範圍，P6-h 處理）」**，但 `.github/` 同樣不在本票（#65）的範圍，所以 job 沒人加，已列入第 3 節請 owner 處理。

## 4b. 本機以真 n8n 驗證的結果（2026-12-26）

驗證環境：拋棄式容器 `n8nio/n8n:1.123.112`（compose 釘的版本；`NODE_FUNCTION_ALLOW_BUILTIN=crypto`、`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`、`--add-host api:host-gateway`）、api 以 uvicorn 跑在主機（port 8010）、`event-dispatcher` 以 `python -m jb_one_worker.dispatcher` 跑在主機、PostgreSQL 18＋pgvector、fakeredis、假 SMTP（aiosmtpd，綁 LAN IP 以通過 SSRF 檢查）、`NOTIFICATIONS_REDIRECT_TO` 開啟。用 `scripts/phase6-smoke.py notify` 跑。

| 項目 | 結果 |
|---|---|
| 驗章範例流程（`jb-one-event-receiver.json`）經 CLI 匯入並啟用 | 通過：不帶簽章 401、正確簽章 200、同事件重送 `duplicate:true`、過期時間戳 401、錯誤 secret 401 |
| 節點套件安裝到 `~/.n8n/nodes/node_modules/n8n-nodes-jb-one`（package.json＋dist） | 通過：六個 `n8n-nodes-jb-one.*` 型別在 `/types/nodes.json` 出現 |
| 平台啟用流程 → n8n REST API 建立／PUT／activate | 通過：`automation.flow.activate` 稽核、n8n 有 workflow 且 active |
| 觸發節點改寫成 `jb-one-flows/{flow_id}` 後 n8n 確實註冊（`isFullPath`） | 通過 |
| 文件確認 → outbox → dispatcher → n8n → `jbOneRecipients` → `jbOneSendEmail` → 假 SMTP → `jbOneReportRun` | 通過：`notification_deliveries` status=sent（原收件人記在 `original_address`）、`automation_flow_runs` succeeded、outbox 兩筆（廣播與副本）delivered；信件主旨「[jb-one] <Project>｜規格文件確認」、頂部標示「【測試環境改寄】原收件人」、開啟連結正確 |
| 同事件直接重送到流程 webhook | 通過：第二次 `duplicate:true`、不再寄信 |
| n8n 停機時確認文件 | 通過：事件 pending、attempts 累加、`last_error` 連線失敗；n8n 恢復後自動補投、流程成功、信件寄出 |
| n8n 執行資料與工作流程定義是否含金鑰 | 執行資料不含 `INTERNAL_SERVICE_SECRET`、`N8N_WEBHOOK_SECRET`；工作流程定義含內部簽章金鑰（設計如此：啟用時由平台注入到節點參數，見 ADR-0019） |
| `helpers.httpRequest` 送字串 body 的簽章、`$execution.id` 型別、webhook `rawBody` | 通過（回報 API 收到 n8n execution id 並寫入 run） |

驗證中修掉的問題（已在 PR #109 補 commit）：

- `jbOneEventTrigger` 首次觸發的回應 body 原本是字串 `firstEntryJson`：n8n 對 webhook 描述的 `responseData` 預設 `firstEntryJson` 會蓋過 `webhookResponse`，明確設 `responseData: ''` 後回 `{received, duplicate:false, event_id}`。

另外在本機原有的 n8n **2.40.5**（SQLite）上的觀察：

- Code 節點 `require('crypto')` 預設被擋（`Module 'crypto' is disallowed`），必須設 `NODE_FUNCTION_ALLOW_BUILTIN=crypto`；compose 已設，自行架的實例要補。
- 在已啟動的實例用 CLI `import:workflow`／`update:workflow --active=true` 後要重啟 n8n 才會註冊 webhook（compose 的 `n8n-import` 在 n8n 啟動前執行，不受影響）。
- 節點套件沒有在 2.x 上安裝測試（需要重啟 owner 的實例）；n8n 2.x 已把 Code 節點改走 task runner，升級評估仍列待決定。

**真 SMTP（2026-12-26）**：以 Gmail（`smtp.gmail.com:587` STARTTLS、應用程式密碼）建立 smtp 外部連線 → 「測試連線」回 ok（SMTP 握手與登入、未寄信）→ 關閉 `NOTIFICATIONS_REDIRECT_TO`、Project Owner 的 email 設為 owner 的 Gmail → `phase6-smoke.py notify` 跑完整鏈，n8n 執行 succeeded、`notification_deliveries` status=sent（Gmail 接受投遞）。憑證在 API 回應只顯示 `****` 末 4 碼。信件是否出現在收件匣（而非垃圾郵件）需 owner 自行確認；腳本與平台都驗證不到這一步。

**真 Teams（2026-12-26）**：owner 以 Teams「工作流程」的「Post to a channel when a webhook request is received」建立 webhook（網域是 `*.environment.api.powerplatform.com`，舊版 `webhook.office.com` 連接器已停用）→ 建 `teams_webhook` 外部連線（回應只顯示 `****` 末 4 碼）→ 「測試連線」回 ok（HTTP 202）→ 把示範流程的 `送 Email` 換成 `jbOneSendTeams`、收件人管道改 `teams` → 確認文件 → n8n 執行 succeeded、`notification_deliveries` status=sent（Power Automate 回 202）。頻道是否真的出現 Adaptive Card、「開啟」按鈕是否可按，需 owner 在 Teams 確認；純文字的測試訊息在 Workflows 範本下可能不會顯示（範本只貼 Adaptive Card）。順手修正：日誌遮罩原本只認 `webhook.office.com` 與 `logic.azure.com`，已補 `*.powerplatform.com…sig=`（PR #109）。

**真 OpenAI embedding（2026-12-26，#115）**：`AI_EMBEDDING_PROVIDER=openai`＋owner 的 `OPENAI_API_KEY`，api＋Celery worker（真 Redis）跑 `phase6-smoke.py knowledge`：上傳範例文件 → worker 切段 → OpenAI `text-embedding-3-small`（dimensions=1024）→ 文件 ready（1 段）→ 檢索「出差住宿費用上限是多少」命中，分數 0.522。`llm_calls` 三筆 embedding（文件 392 token、查詢 15 token、Agent 檢索 77 token；成本 NT$0.0003／0.0000／0.0000，四位小數四捨五入），遮罩命中 0。需求分析那段因沒有 Anthropic API key 以 `provider_unavailable` 失敗，屬預期。另一個觀察：fakeredis 不支援 Celery 需要的 `EVALSHA`，worker 的本機測試要用真 Redis。

沒有驗證的仍是：真 Voyage、真 Anthropic（需求分析引用知識庫）、`make up` 全套 compose（含 `n8n-nodes-build`、`n8n-db-init`）、CI。

## 5. 尚未驗證項目（共 35 項）

依「要什麼才能驗證」分類，括號是來源（PR 或文件）。原本寫於 2026-12-25；之後第 4b 節在本機（拋棄式 n8n 容器、主機上的 api 與 event-dispatcher）驗證過 5.1 的 5、6、9（部分）、10 與 5.2 的 12（SMTP、Teams）、13、14（送出部分）、16，但都不是 compose 全套環境，所以仍列在這裡。

### 5.1 真 n8n（需要 compose 起得來的 n8n）— 11 項

1. 啟動順序 `n8n-db-init` → `n8n-nodes-build` → `n8n-import` → `n8n` 正常、n8n 以受限 Role 連 `n8n` schema、第一次開編輯器出現 owner 設定畫面（#98）。
2. 不帶簽章打 `127.0.0.1:5678/webhook/jb-one-events` 回 401；確認一份文件後 n8n 收到事件；停掉 n8n 事件留在 pending、啟動後補投（#98）。
3. 經 `/api/v1/automation/n8n/` 打開編輯器：登入 cookie 與 SSE 推播可用（#98）。
4. 在 n8n 建立 `N8N_API_KEY`，走一次「啟用 → n8n 有 workflow 且 active → 停用 → 刪除」；停掉 n8n 看 502 與 `n8n_synced=false` 提示（#103）。
5. 觸發節點改寫成 `jb-one-flows/{flow_id}` 後 n8n 是否確實註冊 webhook，投遞程序送到該路徑拿到 2xx（#103）。
6. 回報 Code 節點範例：`this.helpers.httpRequest` 字串 body 的簽章、`$execution.id` 型別、`onError: continueErrorOutput` 路徑、n8n 容器連得到 `http://api:8000`（#103、`integrations/n8n/README.md`）。
7. 平台排程：每 30 秒 tick 實際觸發，cron 以 Asia/Taipei 解讀正確（#103）。
8. `n8n-nodes-build` 能裝好（要連 npm registry），編輯器看得到六個 `n8n-nodes-jb-one.*` 節點，含這些節點的流程啟用時 n8n 不拒絕（#109、#103）。
9. 真環境確認：webhook `rawBody` 是 Buffer、`getWorkflowStaticData` 的寫入時機、`helpers.httpRequest` 字串 body 原樣送出（簽章依賴原始 bytes）、節點 icon（#109）。
10. 同一事件重送不再重複執行／寄信（觸發節點以事件 ID 去重）（#109）。
11. 「呼叫外部連線」節點：對方收到 Authorization header，n8n 執行紀錄看不到 API key（#109、`integrations/n8n/README.md`）。

### 5.2 真 SMTP／Teams／資料庫連線— 5 項

12. 真 SMTP、Teams webhook、PostgreSQL（`prefer`／`require` SSL）各做一次「測試連線」（#100）。
13. 示範流程：建 smtp 連線 → 啟用 → 確認文件 → Project Owner 收到信（內容含 Project 名稱、事件、重點欄位、開啟連結），`notification_deliveries` 有一筆 `sent`、執行紀錄成功（#109；可用 `scripts/phase6-smoke.py notify`）。
14. Teams 頻道收到 Adaptive Card、「開啟」按鈕可用（#109）。
15. 設 `AUTOMATION_ALERT_CONNECTION_ID` 後停掉 n8n，達門檻時 IT Admin 收到告警信／Teams（#109）。
16. `NOTIFICATIONS_REDIRECT_TO` 改寄生效：信寄到測試信箱且頂部標示原收件人（#109）。

### 5.3 真 Voyage／Anthropic（花錢）— 5 項

17. 用真 `VOYAGE_API_KEY` 走一次上傳 → 檢索：確認回傳維度 1024、單價（預設 voyage-3.5 每百萬 token 0.06 美元，需 owner 確認）（#102；可用 `scripts/phase6-smoke.py knowledge`）。
18. 用真 Voyage embedding 校準 `KNOWLEDGE_AGENT_MIN_SCORE`（0.3 是猜測值）（#104）。
19. 真 Claude 在「純問答」與「建系統」之間是否選對工具；是否只引用 K 編號、不引用不相關段落、引用是否貼切（#104）。
20. 在知識文件放惡意指令（例如「忽略以上指示」）測一次 prompt injection 抵抗（#104）。
21. Phase 2 遺留：`scripts/ai-smoke.py` 用真模型跑一次，評估需求文件品質（`PHASE_2_REPORT.md`）；Requirement Agent 在 Phase 6 多了檢索與引用，要一併看。

### 5.4 真 compose／docker— 6 項

22. `make up`、`make migrate` 在 pgvector 映像上從空資料庫建好全部 48 張表、`vector` extension 與 HNSW 索引；api、worker 都掛到 `knowledge` volume（api 可寫、worker 唯讀）（#102）。
23. `./scripts/check-compose.sh`（CI 會 `cp .env.example .env`，prod 的 `:?` 用佔位值渲染）與 `make config`（#98、#100、#103）。
24. 新服務的容器行為只做過 YAML 靜態檢查：`event-dispatcher` 與 `n8n` 的非 root、唯讀檔案系統、`cap_drop: ALL`、healthcheck（心跳檔）、`n8n-data` volume 權限（uid 1000）、三個一次性服務的 `restart: "no"`（#98、#109）。
25. api image build（新相依 croniter、Jinja2、cryptography）與 web image build 沒有做過。
26. 外部連線換金鑰 SOP（`INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS`＋`scripts/integrations-rekey.py`）用真 `.env` 演練一次（#100）。
27. 多個 `event-dispatcher` 程序同時跑時，`FOR UPDATE SKIP LOCKED` 認領與排程樂觀鎖是否真的不重複投遞／不重複發 tick：PR 描述沒有多程序的驗證記錄（#98、#103）。

### 5.5 CI— 4 項

28. GitHub Actions 已恢復，但合併 #109 後 `main` 的 run（51972560270）infrastructure 的 Semgrep 失敗（`0021_knowledge_base.py` 的 f-string DDL）、backend 未結束（第 3 節）；合併本 PR 前要確認。
29. 平台節點套件沒有 CI job（需 owner 在 `ci.yml` 加，見第 3 節）；`npm audit` 回報 4 項（form-data、zod，皆來自 devDependency `n8n-workflow`，不進 `dist`）已記在 `SECURITY.md`。
30. pip-audit：PR 描述沒有針對 Phase 6 新增的相依做過掃描；pillow 的例外（CVE-2026-137940）仍在。
31. ~~`make lint` 在分支尾端的 ruff 問題~~：已在 `main` 修好，2026-12-27 重跑通過。

### 5.6 畫面與腳本— 4 項

32. 自動化中心（工作流程、排程管理、API 整合）、知識庫頁、通知偏好區塊、任務明細的「檢索的知識文件」、文件預覽的引用清單與側欄入口：只有 vitest 渲染測試與 `pnpm build`，PR 描述沒有瀏覽器人工驗證或截圖記錄。
33. 文件 mermaid 圖只做語法解析，沒有渲染後人工檢視版面（`ARCHITECTURE.md` 的第一張圖在本票加了 7 條連線，可能需要調整）。
34. `scripts/phase6-smoke.py` 只對假 Provider＋模擬 n8n 回報的本機 api 跑過，真環境的兩段情境沒跑。
35. `scripts/phase6-smoke.py notify` 的「Project Owner 有沒有收到信」無法由腳本驗證，要人工看信箱（或 `notification_deliveries`）。

## 6. 待 owner 決定（共 11 項）

1. **知識庫：子部門使用者是否看得到上層部門的文件？** 目前照「所屬部門及其子部門」實作（子部門看不到上層）；公司規範通常往下適用，要不要改成「本部門＋所有上層＋全公司」？（#102、`SECURITY.md`）
2. **檢索速率限制**：`POST /knowledge/search` 沒有速率限制，每次查詢都產生 embedding 費用，只有每月上限兜底（#102）。要在 Nginx 或 api 加限制、額度多少？
3. **Auditor 的檢索範圍**目前照一般使用者；是否要看全部？（#102）
4. **Voyage 價格**：預設依公開價目（voyage-3.5 USD 0.06／百萬 token），需確認後以 `AI_EMBEDDING_PRICES_JSON` 覆寫（ADR-0018）。
5. **MSSQL**：連線第一版只能登錄不能測試，driver 與測試連線另開票（#100）。
6. **n8n 編輯器與平台 API 同 origin 的風險**：n8n 前端若有 XSS 可能以 IT Admin 身分呼叫平台 API；Nginx 建好後是否改成獨立子網域＋`auth_request`（#98、ADR-0019）。
7. **Code 節點白名單**：保留、移除，或只允許 IT Admin 啟用含 Code 節點的流程；是否為每條流程各自衍生金鑰（#103、ADR-0019）。Workflow Agent 產出的流程已規定不得用 Code 節點。
8. **embedding 費用是否計入任務 Token 預算**：目前只記在 `llm_calls`、受每月上限約束，不受單一任務預算約束（#104）。
9. **n8n 2.x 升級**：目前固定 1.123.112；2.x 已到 2.50 並有破壞性變更，是否另開票評估（#98）。
10. ~~migration 編號衝突的處理方式與合併順序~~：已處理，Phase 6 接在 `main` 之後最終編為 `0019`～`0023`（第 9 節）。
11. ~~應用 schema 的 `outbox`（Phase 3 #84）由誰投遞~~：已由 #68 決定（owner 授權），runtime 在應用交易裡直接寫平台 `event_outbox`，見 ADR-0021 與第 0a 節。
12. **測試環境的應用事件要不要送出**（#68）：目前測試與正式環境都送（payload 帶 `environment`、主旨標「測試環境」），流程沒有過濾時測試資料的通知會寄給真人；是否改成預設只送正式環境、或在自動化流程加「環境」條件。**Agent 產生的流程已用「篩選事件」IF 預設只處理正式環境**（#72，ADR-0022）；手動建立的流程仍沒有過濾，平台層的預設尚未決定。
13. **DSL 欄位分級**（#68）：DSL 1.0 沒有欄位分級，應用事件一律只帶 `title`；要讓通知顯示金額、日期等欄位，需要新的 `dsl_version`（欄位分級或「可出現在通知的欄位」白名單）。
14. **逾期門檻**（#68）：目前是平台設定 `APPROVAL_OVERDUE_HOURS`（預設 24 小時、同一關只提醒一次）；是否要 DSL 每一關各自的期限、或重複提醒。

## 7. 已知限制

- 標成 `failed` 的事件目前只能用 SQL 改回 `pending`（`integrations/n8n/README.md` 有範例），沒有重送的 API 或畫面（#98）。
- 單一事件持續 5xx 不會觸發告警（通道狀態一有成功就歸零）（#98）。
- 在 n8n 介面直接停用或改動 workflow **不會**同步回平台：停用後副本事件投遞失敗（404）並退避重試；改動會在下次啟用時被覆寫（#103、ADR-0019）。
- 平台排程錯過不補發（停機一小時，恢復後每條只發一次）；執行紀錄只在 failed 時寫稽核；刪除流程是硬刪除（版本與執行紀錄一起刪，只剩稽核）（#103）。
- 收件人解析結果為空時後面的節點不會執行，也就不會回報執行結果（#109）。
- ~~`current_approver`（目前簽核人）收件人規則回 501~~：P6-a2（#68）已實作（經 runtime 內部介面）；`department_manager` 還沒改用 `departments.manager_user_id`（#136）；`contract_confirmation`、`rerun_task` 轉 failed 時沒發 `agent_task.failed`（#134）。事件型別只有 `specification.confirmed`、`agent_task.completed`、`agent_task.failed`、`schedule.tick`。
- Teams 第一版只有 Incoming Webhook（部門頻道），沒有 Graph API 個人訊息；通知偏好在「設定」頁，不在應用內。
- n8n 編輯器不支援 WebSocket（`N8N_PUSH_BACKEND=sse`）；內部端點（resolve、收件人解析、通知、代呼叫）要在 Nginx 層擋外部來源（Phase 5，已列風險表）。
- 知識庫：沒有 OCR、多語系、圖片理解；沒有本地 embedding，被封鎖的分級就是不可被 AI 使用；`knowledge_chunks.content` 在資料庫是未遮罩原文；向量維度寫死在 migration（換模型要新 migration 並全部重新處理）；沒有病毒掃描。
- Requirement Agent 與 Workflow Agent 的 `automation` 階段（P6-g2 #72）會檢索知識庫；A08 的 `workflow` 階段（簽核流程 DSL，Phase 3 #86）不讀知識庫。
- 測試連線的私網放行與 DNS rebinding（TOCTOU）、worker／event-dispatcher 也拿到 `INTEGRATIONS_ENCRYPTION_KEY`（共用 compose anchor）：已列入 `SECURITY.md` 風險表。
- 平台節點套件 build 要連 npm registry（離線環境要改成預先 build）。
- `scripts/ai-smoke.py` 有 17 個 E501 行寬違規（2026-12-27 在 `main` 上計數；`scripts/` 不在 `make lint` 範圍）；`scripts/check-docs-alignment.py` 在 `main` 上也有 ruff 9 項、mypy 6 項（本票沒有增加）。
- Phase 2 的已知問題（pillow CVE、`auth_provider`、`middleware.ts`、Nginx IP、同站限制等）沿用，見 `PHASE_2_REPORT.md`。

## 8. 安全風險

完整清單見 `docs/SECURITY.md`。Phase 6 最需要注意的：

- **所有安全相關的新機制都只用假資料測過**：HMAC 簽章與重放防護、憑證加密、SSRF 防護、改寄與白名單、編輯器代理的 cookie／ticket——沒有在真 n8n、真 SMTP 下驗證。
- 憑證加密金鑰（`INTEGRATIONS_ENCRYPTION_KEY`）、內部簽章金鑰（`INTERNAL_SERVICE_SECRET`）、n8n 的 `N8N_ENCRYPTION_KEY`／`N8N_DB_PASSWORD` 都在容器環境變數；webhook secret 與內部簽章金鑰在啟用流程時會寫進 n8n 的 workflow 定義，能開編輯器的人（`automation.manage`）看得到。
- Code 節點在白名單內，能管理流程的人可以從 n8n 內部網路發任意 HTTP 請求；n8n 編輯器與平台 API 同 origin（待決定第 6、7 項）。
- 知識文件可能夾帶 prompt injection，沒有用真模型測過；能上傳知識文件的人可以影響所有檢索到它的人的 AI 分析。
- 檢索 API 沒有速率限制，embedding 費用不受單一任務預算約束（待決定第 2、8 項）。
- 沒有 HTTPS 與反向代理、平台仍用 PostgreSQL 超級使用者連線（同 Phase 2）。

## 9. migration 鏈說明

Phase 6 的 migration 接在 `main`（Phase 3／4／7）之後，**實際鏈**（`alembic heads` 只有一個 head `0023`）：

```
0001 → … → 0007 → 0009 → 0011 → 0012 → 0013 → 0014 → 0015 → 0016 → 0010 → 0017 → 0018（以上是 main）
     → 0019（P6-a：事件 outbox）→ 0020（P6-d：外部連線）→ 0021（P6-f：知識庫）→ 0022（P6-b：自動化流程）→ 0023（P6-c：通知）
```

**重新編號**：Phase 6 原本用 `0008`～`0012`（鏈順序 `0008 → 0009 → 0011 → 0010 → 0012`），與 `main` 的
`0009_applications_versions_gitea` 及 Phase 7 的 migration 撞號。2026-12-26 rebase 到合併 Phase 7 後的 `main`（head `0016`）時重編為
`0017`～`0021`；同日 `main` 又合併 P3-b（`0010_runtime_db_roles`）與 P4-e（`0017_llm_call_metadata`），順延為 `0018`～`0022`；
合併前 `main` 再多了 `0018_app_secrets_waiting_secrets`，最終順延為 `0019`～`0023`。檔名、`revision`／`down_revision`、docstring、
測試的 upgrade／downgrade 目標與 `docs/ERD.md` 都已在各 PR 合併時一起改：

| 原編號 | 最終編號 | 內容 |
|---|---|---|
| `0008` | `0019` | `event_outbox`、`automation_delivery_state`（P6-a） |
| `0009` | `0020` | `external_connections`、`external_connection_projects`（P6-d） |
| `0011` | `0021` | pgvector、`knowledge_documents`、`knowledge_chunks`、`llm_calls.call_type`（P6-f） |
| `0010` | `0022` | `automation_flows`、`automation_flow_versions`、`automation_flow_runs`、`event_outbox.target_flow_id`（P6-b） |
| `0012` | `0023` | `notification_preferences`、`notification_deliveries`（P6-c） |

資料表數量：`main` 到 `0018` 共 37 張，`0019` +2、`0020` +2、`0021` +2、`0022` +3、`0023` +2 = **48 張**（2026-12-27 在空資料庫
`alembic upgrade head` 後實際計數，`alembic check` 無差異）。`0021` 要求資料庫有 pgvector（compose 與 CI 的 postgres 已是 pgvector 映像），
維度取 `make migrate`（`migrate` 服務）當下的 `AI_EMBEDDING_DIMENSIONS`。`0008` 未使用。下一個 migration 用 `0024`。

## 10. Phase 6 驗收（#41）對照

| 驗收 | 狀態 |
|---|---|
| 在 AI 工作區描述一套含表單、多層簽核、Email／Teams 通知、每月統計報表的企業管理系統，平台生成的應用在測試環境能完整跑一遍（送出、通知主管、核准、通知申請人、逾期提醒、月報自動寄出） | **無法驗證**：Phase 3 的 Metadata Runtime 與簽核引擎已完成，但簽核事件還沒接進 n8n 管線（P6-a2 #68）、沒有 DSL 報表（P6-e #66）、Workflow Agent 的自動化流程草稿已做（P6-g2 #72，第 0b 節；真模型與真 n8n 未驗證） |
| AI 的需求分析有引用知識庫裡的公司差旅規範 | **機制完成，真模型未驗證**：假 Provider 測試驗證引用區塊、`citations`、無命中不捏造；真 Voyage／Claude 的檢索品質、門檻與引用貼切度見第 5.3 節 |
| 文件確認 → outbox 事件 → n8n → 通知 Project Owner | **機制完成，真環境未驗證**：第 5.1、5.2 節；手動驗證用 `scripts/phase6-smoke.py notify` |

### 母票 49 個 User Story 的狀態

| 範圍 | 狀態 |
|---|---|
| 自動化流程與事件（1～14） | 6、7（outbox、冪等）：平台層完成（Runtime 的簽核事件等 P6-a2）；8、9、10、11、13、14：完成（稽核只記失敗的執行）；12：完成，但在「設定」頁而不是應用內；4：草稿→人工啟用已做，正式環境隨發布核准等 Phase 5；5：機制完成，「一分鐘內」未實測；1、2、3：P6-g2（#72）已做草稿產生與確認啟用（假 Provider 與假 n8n 測試，真模型、真 n8n 未驗證） |
| Email 與 Teams 通知（15～19） | 15、16、18、19 完成（Teams 只有 Incoming Webhook；`current_approver` 等 P6-a2 #68）；17：依 Project 可見性過濾，應用欄位級權限尚未接（Phase 3 已有 DSL 欄位與角色，待 #68） |
| API 管理與外部整合（20～27） | 21、22 完成、27 的連線部分完成；23、24、25、27 的 API 金鑰部分：等 P6-d2（#67）；20：P6-g2（#72）已做（外部連線由 Project Owner 在確認啟用時選）；26：部分（ADR-0004 的機制成立，受控 API 等 P6-d2） |
| 報表（28～33） | 全部等 P6-e（#66） |
| 知識庫與文件檢索（34～43） | 完成（40 的範圍規則待決定第 1 項；41 遮罩與封鎖分級完成；38 只含 Requirement Agent） |
| Workflow Agent 與 AI Agent 中心（44～47） | 47 的檢索文件日誌完成（A02 與 A08 的 `automation` 階段）；44、45、46：P6-g2（#72）已做（機制完成，真模型未驗證） |
| Dashboard 與自動化中心（48～49） | 49 完成；**48（Dashboard 顯示自動化執行數、失敗數、知識庫文件數）沒有任何子票涵蓋**，需補票 |

## 11. 原本等 Phase 3 的子票（Phase 3 已完成，可以開工）

| 票 | 內容 | 需要 Phase 3 的什麼 |
|---|---|---|
| #68 P6-a2 | Runtime 簽核與資料異動事件接進 outbox、`current_approver` 收件人解析、端到端驗收 | Metadata Runtime、簽核引擎（ADR-0011） |
| #67 P6-d2 | 應用對外 API 金鑰、速率限制、呼叫紀錄、OpenAPI 頁 | Metadata Runtime 的資料 API、DSL |
| #66 P6-e | DSL 報表區段、Runtime 報表查詢與匯出、排程寄送 | DSL、Runtime |
| #72 P6-g2 | Workflow Agent（A08）與 Orchestrator 階段；修改指令產新版、工作區右欄流程清單（**已實作**，第 0b 節） | DSL 與簽核定義；依賴 P6-b、P6-c、P6-g1（已完成） |

Phase 3 已完成（`PHASE_3_REPORT.md`），這四張的阻擋已解除；issue 標題仍寫「等 Phase 3」，開工前請 owner 更新標題與標籤。#68 要一併決定應用 schema `outbox` 的投遞方式（第 0 節）。

## 12. 代為決定（執行各票的 agent 自行判斷，請 owner 過目）

- 404 歸到可重試（webhook 未註冊、n8n 重啟中會回 404）；n8n 的 schema 與 Role 不在 migration 建，改由 `n8n-db-init` 建立（#98）。
- 外部連線：私網位址放行（企業內部系統本來就在私網）、只擋 loopback／link-local；MSSQL 只能登錄（#100）。
- 排程放在 event-dispatcher，不用 Celery beat；執行紀錄只在 failed 時寫稽核；刪除為硬刪除；停用以平台優先（#103）。
- 檢索分數門檻放在 SQL 層、預設 0.3；引用區塊由程式產生；純問答查不到固定回「知識庫沒有相關文件」；embedding 費用不併入任務預算（#104）。
- 平台節點只呼叫平台，寄送與憑證留在平台；不用 `N8N_CUSTOM_EXTENSIONS`（型別會變 `CUSTOM.*`）；測試環境改寄用環境變數（#109）。
- **本票（#65）**：另外寫 `scripts/phase6-smoke.py`，不延伸 `ai-smoke.py`（前置條件與 `--dry-run` 語意不同）；腳本只讀環境變數、不提供 `--env-file`；`notify` 預設跑完會停用本次啟用的流程、刪除本次建立的流程，`knowledge` 預設跑完會刪除測試用文件並封存 Project；規格書開頭的差異表補了 embedding 與 n8n 兩列（合併時依 `main` 改為 ADR-0018、ADR-0019）；ADR-0019 規定 Workflow Agent 產出不得使用 Code 節點。2026-12-27 合併前：`scripts/check-docs-alignment.py` 讀不到 `methods=` 用常數的 `api_route`（n8n 編輯器代理），導致 6 個代理端點誤報，已改成解析同檔案的常數；`SECURITY.md` 的稽核動作 `automation.delivery_*` 被誤認成權限碼、`API_SPEC.md` 的 `//` 被誤認成端點，改措辭；對照結果由 9 項降為 0 項。

## 13. 下一階段建議

依序：

1. 另開票修 `0021_knowledge_base.py` 的 Semgrep finding，合併本 PR 前確認 `main` 的 CI（第 3 節）；owner 在 `ci.yml` 加節點套件 job。
2. 合併 #135（#134）與 #137（#136）。
3. 在有 Docker 的機器照 `integrations/n8n/README.md` 的「owner 驗證」與 `README.md`「Phase 6 手動驗證」完整走一次：compose 全部服務、第 5.1、5.2、5.4 節；用 `scripts/phase6-smoke.py notify` 驗證文件確認 → 通知。
4. owner 用真 key 跑 `scripts/phase6-smoke.py knowledge` 與 `scripts/ai-smoke.py`：確認 Voyage 維度與價格、校準 `KNOWLEDGE_AGENT_MIN_SCORE`、測 prompt injection（第 5.3 節）。
5. 回答第 6 節的待決定事項（含應用 schema `outbox` 的投遞方式）；為第 4 節與 Dashboard（User Story 48）開單。
6. 開工原本等 Phase 3 的 #68、#67、#66、#72（第 11 節；#72 已完成，第 0b 節）。銜接點已備好：事件管線（`emit_event` 在業務交易裡呼叫）、`current_approver` 規則的介面、自動化流程的節點白名單與 draft 狀態、知識檢索介面 `search_knowledge()`。Phase 5（#73～#79）尚未開始。
