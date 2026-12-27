# Phase 5 報告：QA、資安掃描閘門與正式環境發布

日期：2026-12-27　｜　範圍：issue #42（子票 #74、#139、#77、#75、#78；#73、#76 已由 Phase 3／4 完成而關閉；#140 hold；#79 為本票）

## 摘要

Phase 5 的程式、前端與文件已完成：程式碼服務的建置檢查加入資安掃描閘門（Semgrep、Trivy、gitleaks，離線弱點資料庫，門檻與例外），每個應用有**正式環境**（正式 schema 與角色拆分、部署前備份、永不 DROP、部署當下健康檢查失敗自動回復上一版、`/apps/{code}` 與 Nginx 反向代理），**發布申請**經兩段核准（Project owner、需要時再加 IT Admin）才部署正式環境、可手動回復，測試環境部署之後平台依 Application DSL **自動產生並執行 QA**（API、權限、流程測試，不呼叫模型）並擋下發布申請，應用程式中心有環境卡、版本標記、部署管理中心與 Dashboard 數字。AI 沒有任何發布工具，正式部署只能由人核准後的 worker 任務觸發（ADR-0008）。

但 **#42 的驗收尚未通過**（規格書 Phase 5：「AI 能自動完成程式生成、測試、修正、建置及部署」）：

1. **QA 的「自動修正」沒做**：QA Agent 呼叫模型、Playwright E2E、QA 失敗自動修正迴圈是 P5-b2（#140），owner 決定先 hold。現在 QA 失敗要人處理後重跑；建置與資安掃描失敗的自動修正（Phase 4 與 P5-c）有。
2. **真環境的完整流程沒有一起跑過**：compose 全開（api、worker、sandbox-worker、ops-worker、runtime、Nginx）從「申請發布」到「正式部署、自動回復、手動回復」沒有實跑；各 PR 只用假 container runtime、假 pg_dump、runtime ASGI 與真 PostgreSQL 驗證。本票的 `scripts/phase5-smoke.py` 讓 owner 能實跑，**真 Docker＋Trivy DB 的資安掃描情境已在開發機實跑通過**（第 3 節），真平台的 QA 與發布情境只用假平台驗證過腳本本身，**待 owner 在 compose 環境執行**。
3. **真模型沒有參與任何 Phase 5 的驗證**：Phase 5 沒有新增呼叫模型的 Agent（A09、A10、A11 都是平台邏輯）；Phase 3／4 的真模型驗收劇本（epic #44、#40）仍是 open。
4. **資安掃描預設門檻 `high`，第一次啟用前一定要先重建 Sandbox base image**，否則舊的 base image 本身的 High 弱點會擋下每一次建置（#142，owner 在主機執行）。
5. 兩個 user story 的缺口由本票核對發現（第 4、9 節）：QA 失敗沒有站內通知與平台事件；有自帶資料表 migration 的程式碼服務不能上正式環境（ADR-0020 第 7 點，已知限制）。

## 1. 已完成

五個 PR 已依 **#141 → #145 → #146 → #147 → #148** 的順序 squash 合併進 `main`；本票是 #79。下表的 migration 欄是合併後的最終編號。

| 票 | PR（合併 commit） | 內容 | migration |
|---|---|---|---|
| #74 P5-c | #141（`7c641c0`） | Security Agent（A10，平台邏輯）與資安掃描閘門：`SandboxRunner.scan`（semgrep、trivy_image、gitleaks，無網路、唯讀、非 root 的掃描容器；image `jb-one/sandbox-security:2026.12-1`）、離線 Trivy 弱點資料庫（ops-worker 每日更新、超過 72 小時擋下 `SECURITY_DB_STALE`）、門檻（預設 `high`）與例外（理由必填、最長 90 天）、`GET /builds/{id}/findings`、`/security/*` 端點、權限碼 `security.manage`、`/settings/security` 頁、合併後的正式 image 推送前再掃一次、`platform_logic` Agent 標示 | 0024 |
| #139 P5-e1 | #145（`f5458c8`） | 應用正式環境：[ADR-0020](docs/adr/0020-production-schema-changes-backup-and-rollback.md)、正式 schema `app_<code>`＋擁有者 `app_<code>_owner`＋只有 DML 的請求角色、每次正式部署前 `pg_dump`、部署當下健康檢查失敗自動回復、`deploy_production`／`rollback_production`、runtime 的 `/runtime/prod｜test/apps/{code}/...`、web 的 `/apps/{code}`（正式）與 `/apps/{code}/test`（測試）、Nginx 反向代理（擋內部端點、遮蔽 ticket、限流）、應用備份與人工還原 runbook | 0025 |
| #77 P5-e2 | #146（`0abef27`） | 發布申請與兩段核准（`dsl_only` 由 Project owner；`code`、`destructive` 再加 IT Admin，新權限碼 `releases.approve.admin`，職責分離）、發布閘門（測試版本與部署、掃描、QA、服務 migration、正式憑證…）、worker 任務 `jb_one.run_release`、正式環境手動回復（預覽＋回復）、站內通知與頁首鈴鐺、六種發布平台事件（給 n8n）、`POST /applications/{id}/publish` 改 410、`/api/v1/apps/{code}/prod/svc/…` 正式服務代理、A11 標為已實作（平台邏輯）、`docs/RELEASE_PROCESS.md` | 0026 |
| #75 P5-b1 | #147（`c1d0ae1`） | QA 執行環境 `app_<code>_qa`＋合成身分（身分夾具，不讀平台使用者表）、平台依 DSL 自動產生 API、權限、流程測試（`generate_platform_cases`，純函式、不呼叫模型）、單元測試引用最近一次通過的建置、任務樹的 `testing` 階段（第 13 個階段，A09 平台邏輯）、QA 中心 `/qa`、應用明細「測試」分頁、工作區測試階段卡、`qa.*` SSE、`RELEASE_REQUIRE_QA_PASSED` 預設 true | 0027 |
| #78 P5-f | #148（`ec5f8e1`） | 應用程式中心的環境卡（測試／正式）、每個版本的掃描／QA／變更類型／發布申請／環境標記、跨應用的部署管理中心（`GET /deployments`、`/applications/deployments`）、Dashboard 三個數字（`qa_pass_rate_month`、`deployments_month`、`rollbacks_month`）；不新增權限碼與 migration | 無 |
| #79 P5-h | 本票 | 文件對照程式碼逐項核對（第 8 節）、`check-docs-alignment.py` 涵蓋 Phase 5、`scripts/phase5-smoke.py`、`PHASE_5_REPORT.md`、README | 無 |

沒做、不在本票範圍：

| 票 | 狀態 | 說明 |
|---|---|---|
| #73 P5-a | 關閉 | Phase 4 已完成（PR #112、#125），剩下的移到 P5-c |
| #76 P5-d | 關閉 | Phase 3／4 已完成，剩下的移到 P5-e1、P5-e2、P5-f |
| #140 P5-b2 | **hold** | QA Agent（A09）呼叫模型產生測試案例、Playwright E2E、QA 失敗自動修正迴圈；何時排入由 owner 決定（第 12 節是接手點） |
| #71 P5-g | 已完成 | 平台 CI 補強與 Playwright E2E（PR #95，Phase 5 之前就合併） |
| #142 | open | P5-c 的啟用步驟與真環境驗證（owner 在主機執行，第 6 節） |
| #144 | open | n8n 升級到 2.x（修 CVE-2025-68668／CVE-2026-111497；Phase 6 的 ADR-0019 預告的評估，P5-c 掃描的結果促成） |
| #149 | open | CI 偶發失敗：`test_supplement_sent_while_running_is_in_next_input` |
| #60 P7-h | open | 發布後觀察期內的自動回復等（Phase 7；沿用本 Phase 的 `rollback_production`） |

### 專案目錄與資料（Phase 5 後的變化）

| 項目 | Phase 4 結束時 | 現在（2026-12-27，本票核對） |
|---|---|---|
| Alembic migration head | `0018` | **`0027`**（`0024` 資安掃描、`0025` 正式環境、`0026` 發布申請、`0027` QA） |
| 資料表 | 37 | **56**（ORM 與 migration 一致；Phase 5 新增 `security_findings`、`security_exceptions`、`security_settings`、`release_requests`、`release_approvals`、`qa_runs`、`test_cases`、`test_results` 共 8 張，Phase 6 另有 11 張） |
| 權限碼 | 32 | **39**（Phase 5 新增 `security.manage`、`releases.approve.admin`） |
| OpenAPI（api）method＋path | — | **199**（含不在 OpenAPI 的代理與 `/metrics` 共 230 個路由，另有 runtime 51 個；全部由 `check-docs-alignment.py` 核對） |
| ADR | 0001～0019 | **0001～0020**（新增 ADR-0020 正式環境資料結構、備份與回復） |
| Agent | A01～A08、A12 已實作；A09～A11 未實作 | **12 個全部已實作**；A09、A10、A11 是平台邏輯（不呼叫模型，`platform_logic`） |
| 任務樹階段 | 12 | **13**（加 `testing`；`security` 不在任務樹上，掃描併入 `build`／`deployment`） |
| 新的 compose／部署元件 | — | prod 組合的 `nginx`、volume `trivy-db`（固定名稱 `jb-one-trivy-db`）、`qa-logs`、`sandbox-security` image |
| 新的前端路由 | — | `/qa`、`/settings/security`、`/applications/releases`（與 `[id]`）、`/applications/deployments`、`/apps/[code]`（正式）與 `/apps/[code]/test`（測試）、頁首通知鈴鐺 |

## 2. 技術版本（Phase 5 新增，依 lockfile 與 compose）

| 元件 | 版本 | 用在哪裡 |
|---|---|---|
| Semgrep | 1.146.0（`pip --require-hashes`） | `jb-one/sandbox-security:2026.12-1` |
| Trivy | 0.77.0（image 內）；弱點資料庫由 ops-worker 以同版本下載 | 同上、`jb-one-trivy-db` volume |
| gitleaks | 8.30.1（官方 release、驗 sha256，amd64 與 arm64 各一組） | 同上 |
| Nginx | `nginxinc/nginx-unprivileged:1.31.7-alpine3.24-slim` | prod 組合的 `nginx` |
| PostgreSQL | `pgvector/pgvector:0.8.7-pg18-trixie`（沿用） | 應用正式 schema、QA schema、`pg_dump` 備份 |

## 3. 測試與檢查結果（本票的最後一個 commit，2026-12-27）

### CI（GitHub Actions）

| PR | head | 結論 |
|---|---|---|
| #141 | `899ddfc` | frontend、backend、templates、e2e、restore-drill success；**infrastructure failure**（`0021_knowledge_base.py` 的 Semgrep 既有誤報，#138 已在 `f0273f9` 修正，不是本 PR 造成） |
| #145 | `fe1c096` | 六個 job 全部 success（第一輪 frontend 因新路由測試的 stub 造成 vitest 未處理錯誤失敗，已修正） |
| #146 | `1414fe6` | 六個 job 全部 success（前三次 backend 在 `test_runtime_records_validation_api` 的 setup 失敗：GC 停頓超過 Redis 連線逾時 1 秒，已在 `tests/conftest.py` 加 `gc.collect()`＋`gc.freeze()`） |
| #147 | `b7dbccd` | 六個 job 全部 success |
| #148 | `d79b0b6` | 六個 job 全部 success（第一輪 backend 有偶發失敗，`gh run rerun --failed` 通過，見 #149） |
| `main` | `f0273f9`、`f5458c8`、`0abef27`、`c1d0ae1` 各一次 push | 全部 success |

本票的 CI 結論以 PR 頁面為準（見 PR #79 的描述）。

### 本機驗證（本票）

| 項目 | 指令 | 結果 |
|---|---|---|
| 文件對照 | `python3 scripts/check-docs-alignment.py` | **找不到 0 項**（含新增的 Phase 5 檢查 124 項與數字檢查 7 項；反向提示 0 條路由、0 張資料表、0 個錯誤碼） |
| 文件連結 | `python3 scripts/check-doc-links.py` | 壞連結 0 個 |
| Markdown | `npx -y markdownlint-cli2` | 0 個問題 |
| 後端 lint | `make lint`（ruff check、ruff format --check、mypy 全部範圍） | 通過 |
| 後端測試（無 DB） | `make test` | 1490 passed、1107 skipped（沒有 PostgreSQL／Redis 時整合測試 skip；含本票新增的 16 項） |
| 後端測試（PostgreSQL 18＋pgvector 0.8、fakeredis、`REQUIRE_SERVICES=1`） | `pytest -q -rs`（全新資料庫 `alembic upgrade head`、`alembic check`） | **2595 passed、2 skipped（模板工具鏈測試預設不跑）、0 failed**（10 分 56 秒；`alembic heads` 為 `0027 (head)`、`alembic check` 無差異） |
| 前端 | `pnpm -r typecheck`、`pnpm test`、`pnpm lint` | typecheck 通過；vitest web 871 passed；lint 通過 |
| smoke 腳本 | `scripts/phase5-smoke.py --dry-run`（三個情境） | 全部通過（第 3 節下方） |
| smoke 腳本的 lint | `ruff check`、`ruff format --check`、`mypy` | 通過（腳本不在 `make lint` 範圍內，手動檢查） |

### `scripts/phase5-smoke.py` 的本機驗證範圍

腳本有總旗標與三個真實環境旗標（`JB_ONE_PHASE5_DOCKER`、`JB_ONE_PHASE5_PLATFORM`、`JB_ONE_PHASE5_WORKER_EXEC`），沒設旗標什麼都不做；`--dry-run` 強制離線。用法見 README「Phase 5」與 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#phase5-smokephase-5-的三段手動情境)。

| 情境 | 離線（`--dry-run`，假 Sandbox／假平台） | 真環境 |
|---|---|---|
| `scan-gate` | 通過：被擋 → 例外放行 → 到期再擋 → 資料庫過期 `SECURITY_DB_STALE` | **已實跑通過**（開發機 macOS、Docker Desktop 29.9.3、arm64；真 `DockerSandboxRunner.scan`、真 Trivy 0.77.0 離線資料庫）：三項掃描都在無網路、唯讀容器跑完；`FROM scratch` 的假 image（只含 urllib3 1.26.4 的套件記錄）Trivy 回 11 項，其中 8 項 High 以上被擋下（例如 CVE-2021-33503）；新增 8 筆例外後放行、4 秒後到期再擋；弱點資料庫 30 天前時 `trivy_image` 為 `SECURITY_DB_STALE`。測試用的 volume 與 image 跑完已移除 |
| `qa` | 通過：MVP 範例 DSL 的案例數 api 3、permission 6、workflow 11，共 20（平台 `generate_platform_cases` 算出的預期數，與假平台回的一致）；`qa_status`、案例清單來源核對 | **未跑**（需要 compose 全開的平台）：待 owner 執行 |
| `release` | 通過：A、B 各自 部署測試 → QA → 預覽 → 申請 → 正式部署（第一次沒有備份、第二次起有）→ 稽核與通知；C 健康檢查失敗 → 失敗部署＋`auto_rollback` 回到 B；手動回復到 A、B 的申請改 `rolled_back` | **未跑**：待 owner 執行（需要 `JB_ONE_PHASE5_WORKER_EXEC=1` 才會走到自動回復與手動回復，否則略過） |

另外 `apps/api/tests/test_phase5_smoke_script.py`（16 項）：沒設旗標不動作且結束碼 2、旗標缺設定結束碼 2、離線模式跑完每個情境、`--dry-run` 忽略真實環境旗標、沒有 `WORKER_EXEC` 時略過人為失敗與手動回復、**腳本發出的每個請求都對得上真實的 FastAPI 路由表**、CI workflow 不含這支腳本。

**離線的限制**：qa 與 release 的離線模式是對「記憶體內的假平台」執行同一份腳本程式。它驗證腳本的請求路徑、判定邏輯與輸出，**不驗證平台本身的行為**（平台行為由 pytest 與各 PR 的驗證負責）。假平台的欄位與狀態機照 `docs/API_SPEC.md`、`docs/RELEASE_PROCESS.md` 寫，真平台與它不一致時會在 owner 實跑時才發現。

## 4. #42 user stories 對照

狀態：**完成**＝程式與測試完成；**部分**＝缺一塊；**未做**。共 46 條：完成 39、部分 3、未做 4（四條未做都是 P5-b2 #140，hold）。Phase 5 沒有新增呼叫模型的流程，所以沒有「完成*（真模型未驗）」的項目；所有「完成」都未在**真環境（compose 全開）**驗證過，見第 6 節。

| # | 摘要 | 狀態 | 說明 |
|---|---|---|---|
| 1 | 測試環境部署後 QA 自動開始 | 完成 | 任務樹 `testing` 階段（P5-b1）；也可在「測試」分頁手動執行 |
| 2 | 進度欄看到各種測試的狀態 | 完成 | 工作區測試階段卡列出各類型的通過／失敗數（api、permission、workflow、unit；e2e 在 P5-b2） |
| 3 | QA Agent 依需求文件與驗收條件產生測試案例 | **未做** | 移到 P5-b2。P5-b1 的案例由 DSL 自動產生，沒有看需求文件，所以案例不會追溯到驗收條目 |
| 4 | 每個案例的結果與失敗訊息（摘要與完整日誌） | 完成 | `results[].message`／`log_excerpt`（失敗步驟的請求與回應，截斷並遮罩）與 `GET /qa/runs/{id}/logs` |
| 5 | 測試失敗自動交回負責的 Agent 修正並重跑 | **未做** | 移到 P5-b2。建置與資安掃描失敗的修正迴圈有（Phase 4、P5-c） |
| 6 | 看到第幾輪修正、上限、Token | **未做** | 移到 P5-b2 |
| 7 | 修正次數或預算用完標失敗並停止 | **未做** | 移到 P5-b2（QA 只有逾時：案例 `QA_CASE_TIMEOUT_SECONDS`、整次 `QA_RUN_TIMEOUT_SECONDS`） |
| 8 | 失敗後補充說明再重試 QA 階段 | 部分 | 可手動重新執行 QA；「補充說明」（`POST /ai/tasks/{id}/qa/retry`）在 P5-b2 |
| 9 | 權限測試驗證角色與部門資料隔離 | 完成 | `permission` 類案例：每個角色的動作權限與 own／department／department_tree／all 範圍 |
| 10 | 重大弱點擋住合併與部署 | 完成 | 掃描沒過＝建置沒過，合併閘門要求建置 passed；合併後的正式 image 推送前再掃，沒過以 `SECURITY_GATE_BLOCKED` 擋下部署 |
| 11 | 設定門檻與例外清單 | 完成 | `/settings/security`、`security.manage`；例外理由必填、最長 90 天 |
| 12 | QA 修正上限、Token 預算、逾時有預設值且可調 | 部分 | 逾時有預設值，用環境變數調（`QA_*`），不是畫面設定；修正上限與預算在 P5-b2 |
| 13 | QA 自動測試中心看所有應用的最近結果與通過率 | 完成 | `/qa`，`pass_rates`（最近 30 天） |
| 14 | 只改 DSL 的版本也跑權限測試 | 完成 | 案例由 DSL 產生，沒有程式碼服務的版本沒有 `unit` 類 |
| 15 | 測試在隔離的 QA 環境執行 | 完成 | `app_<code>_qa`＋合成身分；P5-b1 在真 runtime 驗證 `app_<code>_test` 每張表列數不變。QA 後 schema 與角色是否清乾淨要人工確認（第 6 節） |
| 16 | 自動 build、建 image、部署測試環境 | 完成 | Phase 4 |
| 17 | 測試環境網址、用自己的帳號登入 | 完成 | `/apps/{code}/test`（P5-e1 起；之前是 `/apps/{code}`） |
| 18 | 部署進度與日誌 | 完成 | Phase 4 |
| 19 | 測試環境部署失敗時平台自動處理 | 完成 | 建置失敗有修正迴圈、部署健康檢查失敗自動退回；不做由模型分析部署失敗（owner 2026-12-27 決定 A11 維持平台邏輯） |
| 20 | 每次部署對應 `app_versions` 與 Gitea commit | 完成 | Phase 4 |
| 21 | 新版取代舊的測試環境 | 完成 | Phase 4 |
| 22 | 容器有資源上限且沒有對外網路 | 完成 | Phase 4（也因此服務目前呼叫不到內部其他系統，Phase 4 報告 #12 的缺口沒變） |
| 23 | base image 與套件來源固定且可掃描 | 完成 | image 掃描：P5-c。**base image 本身的弱點會擋下每一次建置**，要先重建（#142） |
| 24 | 測試後提出發布申請 | 完成 | 版本頁／應用明細的「申請發布」 |
| 25 | 申請時顯示變更類型與需要誰核准 | 完成 | `GET /applications/{id}/releases/preview` |
| 26 | 只改 DSL 由 Project owner 核准；owner 自己申請視為已核准 | 完成 | `auto=true`＋稽核 `release.owner_auto_approved` |
| 27 | `code`、`destructive` 要另一位 IT Admin 核准 | 完成 | `releases.approve.admin`；不能是申請者，也不能是 owner 階段的核准者 |
| 28 | 待核准清單、測試結果、掃描結果、版本差異 | 完成 | `/applications/releases`（待我核准、全部）與明細（`gate_snapshot`、`compare`） |
| 29 | 核准或退回填意見 | 完成 | 退回的意見必填，核准選填 |
| 30 | 申請、核准、退回、部署、回復寫稽核 | 完成 | `release.*`、`application.production_*` |
| 31 | AI 不能自己把應用部署到正式環境 | 完成 | 沒有公開的正式部署端點；發布與回復端點只收使用者 token；Agent 工具清單沒有任何發布工具（測試斷言） |
| 32 | 發布時資料結構只做加法、事前備份 | 完成 | ADR-0020：永不 DROP、`pg_dump` 備份失敗就不部署 |
| 33 | 健康檢查通過才算發布完成並通知 | 完成 | `ProductionHealthStep`；`release.deployed` 站內通知與平台事件 |
| 34 | 部署當下健康檢查失敗自動回復並通知 | 完成 | `auto_rollback` 部署；通知 Project owner 與 IT Admin。發布後**觀察期內**的回復是 P7-h #60 |
| 35 | 手動回復到任何曾發布過的版本 | 完成 | `POST …/environments/production/rollback`，Project owner 或 `applications.manage` |
| 36 | 回復前看到會不會擋下或保留哪些欄位 | 完成 | `rollback-preview`；回復只切版本指標，不還原資料 |
| 37 | 回復紀錄（哪版到哪版、原因、自動或誰按的） | 完成 | `deployments` 的 `rollback_from`、`rollback_reason`、`triggered_by`；部署管理中心標示自動／手動與原因 |
| 38 | 目前版本、測試與正式環境狀態、最後部署時間 | 完成 | P5-f 的 `environments` 與兩張環境卡 |
| 39 | 版本列表與每版的測試、掃描、部署、發布結果 | 完成 | P5-f 的版本標記 |
| 40 | 兩個版本的差異 | 完成 | Phase 4 的 `versions/compare` |
| 41 | Department Admin 只看到本部門的 Application | 完成 | 沿用既有可見性（ADR-0010） |
| 42 | Auditor 唯讀查看所有部署與測試紀錄 | 完成 | `applications.read`：`/deployments`、`/qa/runs` 可讀、不能觸發 |
| 43 | 平台 CI 加入 `pnpm audit`、Semgrep、Trivy | 完成 | P5-g（PR #95） |
| 44 | 平台有跨服務的 Playwright E2E | 完成 | P5-g（PR #95） |
| 45 | QA 失敗、部署完成、發布核准、自動回復時收到通知，也能經 n8n 收到 | 部分 | 發布申請、核准、退回、發布完成、發布失敗、正式環境回復（自動與手動）有站內通知與平台事件（n8n 可訂閱）。**QA 失敗只有任務失敗訊息與 SSE `qa.completed`，沒有站內通知，也沒有平台事件**，n8n 訂閱不到；測試環境部署完成沿用 Phase 4 的工作區通知 |
| 46 | Dashboard 顯示月測試通過率、部署次數、回復次數 | 完成 | P5-f，月份邊界 Asia/Taipei |

## 5. 與規格書的對照

### 規格書第九章 Phase 5 的任務與驗收

| 任務 | 對應 | 狀態 |
|---|---|---|
| QA Agent | A09：平台依 DSL 自動產生並執行測試（P5-b1，不呼叫模型）；模型版（依需求文件產生案例）P5-b2 | 平台邏輯版完成；模型版 **hold** |
| Unit Test | 程式碼服務的 pytest／vitest：Phase 4 的建置檢查；QA 引用最近一次通過的建置結果，不重跑 | 完成 |
| Integration Test | `api`／`permission`／`workflow` 案例打真的 runtime（QA schema、合成身分） | 完成（不含需要資料庫的程式碼服務整合測試） |
| Playwright | 平台自己的 E2E（P5-g）有；應用的瀏覽器 E2E 在 P5-b2 | **未做**（應用端） |
| Security Scan | P5-c：Semgrep、Trivy、gitleaks，門檻與例外 | 完成 |
| 自動錯誤分析 | 建置與掃描失敗交回 A06／A07（Phase 4、P5-c）；QA 失敗與部署失敗的模型分析不做 | **部分**（owner 決定 A11 維持平台邏輯） |
| 自動修正 | 建置與資安掃描失敗：有輪數與預算上限的修正迴圈；QA 失敗：P5-b2 | **部分** |
| CI/CD | 平台自己的 CI（P5-g）；應用的「建置 → 檢查 → 合併 → image → 測試環境 → 發布申請 → 正式環境」 | 完成 |
| 測試環境部署 | Phase 3／4 | 完成 |
| 正式環境部署 | P5-e1、P5-e2（人工核准，ADR-0008） | 完成 |
| Rollback | 部署當下自動回復（P5-e1）、手動回復（P5-e2）；觀察期回復 P7-h #60 | 完成（觀察期除外） |
| **驗收**：AI 能自動完成程式生成、測試、修正、建置及部署 | 全流程 | **程式與測試完成；QA 失敗的自動修正（P5-b2）未做、真環境與真模型的劇本未驗證** |

### 規格書第 11.2 節驗證表的 QA 與 Deployment 兩列（IT 工作需求管理系統）

Phase 3 報告把這兩列標成「Phase 5」，ADR-0012 規定到對應的 Phase 再補驗。以下是 Phase 5 補驗的結果。

| 驗證能力 | 通過標準 | Phase 5 的結果 | 依據與缺口 |
|---|---|---|---|
| QA | 核心測試通過 | ✅ 平台自動測試（⏳ 真環境） | P5-b1 在**真 runtime（ASGI）＋真 PostgreSQL** 對 MVP 範例 DSL（`it_request`）執行：**20 個案例全部通過**（api 3、permission 6、workflow 11），QA schema 用完刪除、`app_<code>_test` 每張表列數不變；擴充 DSL（reference、unique、pattern、department 欄位、4 個角色、3 個實體）**41 個案例全部通過**。本票的 `phase5-smoke.py qa` 離線算出同樣的 20（3／6／11）。**缺口**：compose 全開的真平台沒跑（待 owner，第 6 節）；「核心測試」是平台依 DSL 產生的，驗證「DSL 描述的權限與流程被 runtime 正確執行」，**不驗證需求文件裡的業務情境是否被涵蓋**（那是 P5-b2 的 `acceptance_ref`） |
| Deployment | 能部署測試環境 | ✅（測試環境，Phase 3／4）；**正式環境 ✅ 完成（⏳ 真環境）** | P5-e1／P5-e2 用真 PostgreSQL＋runtime ASGI＋假 container runtime＋假 `pg_dump` 驗證完整流程：備份 → 套用 → 服務 → 健康 → 切換、備份失敗不碰 schema、健康檢查失敗自動回復、第一次發布失敗只標失敗、手動回復、型別不相容被擋；應用 schema 的人工還原步驟在 PostgreSQL 18 實測（`DROP SCHEMA … CASCADE`＋`pg_restore` 後擁有者、請求角色權限、預設權限與資料都回到備份當下）；Nginx 在 Docker 以假 upstream 驗證路由與內部端點 403。**缺口**：真 container、真 ops-worker 備份、Nginx 在 compose 全開下的整合沒跑過 |

## 6. 各 PR 的未驗證項目彙整（`RESULT: NEEDS_VERIFY`）

「本票後」欄是 P5-h 之後的狀態。**「需要的旗標」**指 `phase5-smoke.py` 能涵蓋它的哪一個環境。

| 來源 | 項目 | 本票後 | 與其他票的關係 |
|---|---|---|---|
| 全部 | **瀏覽器實機**（Playwright）：`/settings/security`、建置明細、發布申請與核准、QA 中心、部署管理中心、通知鈴鐺、環境卡 | 沒驗證，只有 vitest | 無（P5-b2 的 Playwright 是應用端 E2E） |
| 全部 | compose 全開（含 Nginx、sandbox-worker、ops-worker）一起跑 | 沒驗證 | `phase5-smoke.py` 的真平台模式是第一次機會 |
| #141 | Linux 正式主機上經 **sandbox-worker 容器**（掛 socket、`group_add`）的真掃描；**ops-worker 容器**內 `trivy --download-db-only`（含 volume 權限） | 沒驗證（開發機上 `DockerSandboxRunner.scan` 已實跑，本票 scan-gate 再跑一次通過） | **#142**（owner 在主機執行）；指令見 `docs/OPERATIONS.md`「弱點資料庫 › 驗證指令」 |
| #141 | amd64 的 `sandbox-security` image 建置 | 沒驗證（只建過 arm64） | #142 |
| #141 | 重建 Sandbox base image（舊的 `sandbox-python:3.13.18-1` 有 5 項已有修正版的 High，預設門檻下擋下每一次建置） | **未處理，啟用前必做** | #142 |
| #145 | 正式部署：第一次 `succeeded` 且 `backup_path` 空；第二次起 `/data/backups/apps/<code>/<部署 id>.dump` 存在；`https://<網域>/apps/<code>` 可操作 | 部署與備份路徑由 `phase5-smoke.py release` 核對（路徑欄位）；**備份檔是否真的存在、能否 `pg_restore` 沒涵蓋** | PR 內文的 worker 內程式片段 |
| #145 | 健康檢查失敗的自動回復（失敗部署＋`auto_rollback`、`current_version_id` 不變、只剩上一版容器） | `phase5-smoke.py release` 在 `WORKER_EXEC=1` 時涵蓋（部署、稽核、通知、版本指標）；**容器層（`docker ps --filter label=jb-one.environment=production`）沒涵蓋** | 腳本內的 worker 片段與 PR 內文相同做法 |
| #145 | 手動回復（先備份、`dry_run=planned`、指標回舊版、稽核） | `phase5-smoke.py release` 涵蓋 | — |
| #145 | **Nginx**：`security-recheck.sh --nginx-conf infrastructure/nginx --base-url https://<網域>`、`/runtime/internal/deployments`、`/metrics`、`/health`、告警 webhook 都 403、稽核 IP 是用戶端真實 IP、SSE `ticket` 在 access log 是 `[REDACTED]` | **沒涵蓋，仍待人工** | `docs/OPERATIONS.md`「Nginx 反向代理」 |
| #145 | 應用 schema 人工還原演練 | **沒涵蓋，仍待人工** | `docs/OPERATIONS.md`「應用正式環境的備份與還原」 |
| #146 | 申請 → 核准 → 部署（`dsl_only`）、手動回復、發布與回復通知 | `phase5-smoke.py release` 涵蓋 | — |
| #146 | **兩段核准**（有程式碼服務的版本：owner → IT Admin）與之後 `GET /api/v1/apps/<代碼>/prod/svc/<服務>/healthz` 轉到 `jb-one-svc-prod-…` 容器 | **沒涵蓋**（腳本只走 `dsl_only`） | 需要 Gitea、Sandbox 與一個程式碼服務；Phase 4 的驗收劇本也卡在這裡 |
| #146 | 發布事件（`release.*`、`deployment.rolled_back`）進 outbox 並由 n8n 投遞 | **沒涵蓋** | 依賴 Phase 6 的 n8n（真 n8n 的驗證見 `PHASE_6_REPORT.md`；n8n 2.x 見 #144） |
| #147 | 以 MVP 範例 DSL 在真 runtime 服務跑一次 QA，預期 20 個案例（3／6／11）全過、`qa_status=passed` | `phase5-smoke.py qa` 涵蓋 | — |
| #147 | QA 結束後資料庫沒有 `app_<code>_qa` schema 與 `app_<code>_qa`、`app_<code>_qa_owner` 角色；`app_<code>_test` 資料不變；worker 能寫 volume `qa-logs`、下載完整日誌有逐行時間 | **沒涵蓋，仍待人工**：`docker compose exec postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "select nspname from pg_namespace where nspname like 'app\_%\_qa'" -c "select rolname from pg_roles where rolname like 'app\_%\_qa%'"`，預期兩個查詢都是 0 列 | — |
| #148 | （沒有標 NEEDS_VERIFY）純顯示與彙總票；前端只有 vitest | 沒驗證瀏覽器畫面 | — |
| 本票 | `phase5-smoke.py` 的 `qa`、`release` 真平台模式本身（HTTP 路徑與欄位已用真實路由表與 pydantic schema 核對，離線通過；但沒有對真平台跑過） | **待 owner 執行**；失敗時先看是腳本還是平台的問題 | — |
| 其他 | **n8n 1.x 的兩個 CRITICAL（CVE-2025-68668、CVE-2026-111497）** 用 `.trivyignore.yaml`（到期 2027-03-31）暫擋，Code 節點拒絕 Python | 不屬於 Phase 5，但是 P5-c 的掃描與 #138 的 CI 修正促成 | **#144**（升級 2.x） |
| 其他 | CI 偶發失敗 | 不屬於 Phase 5 的功能 | **#149** |

### 與 #142、#144、#149、#140 的關係

- **#142**（啟用 P5-c）：**阻擋所有真實的程式碼服務建置**，在 owner 完成前，資安掃描閘門只在假實作驗證過。本票的 scan-gate 情境用不依賴 base image 的假 image 驗證閘門邏輯；#142 要驗的是「真建置、經 sandbox-worker 容器、amd64」。
- **#144**（n8n 2.x）：與 Phase 5 的程式碼無關，是 Phase 6 的收尾；但發布事件要經 n8n 寄 Email／Teams，升級後要重驗 `phase6-smoke.py notify`。
- **#149**（偶發測試）：只影響 CI 穩定度；PR #146、#148 都被它或同類問題擋過。建議在下一個 Phase 開工前修掉。
- **#140**（P5-b2）：hold；它補的是 user story 3、5、6、7、8（補充說明）、12（修正上限與預算）。第 12 節有接手點。

## 7. Phase 4 報告第 10 節待決事項在 Phase 5 的處理

| # | Phase 4 的待決事項 | Phase 5 的處理 |
|---|---|---|
| 1 | `contracts.confirm` 要不要給 IT Admin | **沒處理**，現況不變（IT Admin 因「全部扣掉 `users.manage`、`roles.manage`」的規則而有）。新增的 `security.manage`、`releases.approve.admin` 也依同一條規則給 System Admin、IT Admin |
| 2 | 簽章重放風險是否接受 | **沒處理**，風險不變（60 秒內可重放；服務 container 只能從平台網路連到）。P5-e2 的正式服務代理沿用同一個協定，但**簽章金鑰分環境**（正式環境的衍生金鑰 context 不同），一個環境被攻破偽造不了另一個環境 |
| 3 | A11 要不要標成已實作 | **已處理**（owner 2026-12-27）：A09、A10、A11 都標已實作，屬於**平台邏輯**、不呼叫模型；Agent 中心標示「平台邏輯，不呼叫模型」、`PATCH` 帶設定回 409 `AGENT_PLATFORM_LOGIC`。A09 在 P5-b2 才會改成呼叫模型 |
| 4 | 服務對外連線的政策 | **沒處理** |
| 5 | 服務的資料庫帳號與 migration 怎麼執行 | **部分**：正式環境直接擋下有自帶 migration 的版本（ADR-0020 第 7 點，`SERVICE_MIGRATION_UNSUPPORTED`；合併時依 repo 樹在 `app_versions.services[*].migrations` 記錄，舊版本沒有這個欄位也視為不能上正式）；測試環境與服務專用 DB 角色仍沒做。**這是目前最大的功能缺口**：有自己資料表的程式碼服務只能在測試環境，不能發布 |
| 6 | 代理何時搬到 runtime | **部分**：代理仍在 api，但 P5-e2 依環境分路徑（`/api/v1/apps/{code}/prod/svc/…` 轉正式容器、`/test/svc/…` 與舊路徑轉測試容器）；page 服務的瀏覽器嵌入方式仍沒決定 |
| 7 | `force_merge` | **維持**，P5-c 改用「合併後的正式 image 推送前再掃一次」補強；是否改成「合併前先 update branch 並重跑檢查」仍待 owner（第 10 節） |
| 8 | 預覽（user story 29）與 `gitea.admin` 端點 | **沒處理** |
| 9 | Gitea 備份 | **沒處理**（P5-e1 的應用 schema 備份不含 Gitea）；P7-h #60 的驗收含 Gitea 備份 |
| 10 | 真模型驗收由誰跑、預算多少 | **沒處理**；Phase 5 沒有新增呼叫模型的流程 |
| 11 | Phase 4 第 8 節前兩項超出範圍的修正是否接受 | PR 已合併進 `main`，沒有人要求 revert，視為接受 |

## 8. 本票發現並處理的問題（文件與程式碼的不一致）

`check-docs-alignment.py` 在本票之前就是 0 項（它只確認名稱存在），以下是本票逐項人工核對、以及新增的檢查抓到的**過期敘述**，都已改在文件（沒有改程式碼）：

1. 資料表總數與 migration 編號：`ARCHITECTURE.md` 寫 53 張、`0009`～`0026`，`DEVELOPMENT.md` 寫「目前最新是 `0026`、下一個用 `0026`」；實際 56 張、head `0027`。改成與 `ERD.md` 一致。
2. 任務樹階段數：`ARCHITECTURE.md`（兩處）與 `API_SPEC.md` 寫 12 個階段、「`testing` 不在新任務樹上」；P5-b1 後是 13 個，`testing` 是最後一個階段（QA 沒通過時父任務 `failed`）。
3. `API_SPEC.md`「Agent 管理」：寫「未實作的 Agent 目前是 A09、A11」、「平台邏輯目前 A10」；實際 12 個全部已實作、A09～A11 都是平台邏輯。
4. `API_SPEC.md`「平台內通知」：`category` 寫「目前只有 `incident`」；P5-e2 起還有 `release`。
5. `API_SPEC.md` 稽核 action 前綴只列到 `project.`；補上 Phase 4～6 的前綴（`application.`、`release.`、`security.`…）。
6. `API_SPEC.md`、`ARCHITECTURE.md` 開頭的「目前（Phase 0～4…）」補上 Phase 5。
7. `GLOSSARY.md` 的「合併閘門」寫「Phase 5 在同一個位置加 QA 與資安閘門」；實際：資安掃描併入建置 passed、QA 不擋合併而是擋發布申請。另新增詞條「資安掃描閘門」（原本沒有）。
8. `SECURITY.md` 風險表的 `force_merge` 一列寫「Phase 5 加 QA／資安閘門時一併評估」；改成 P5-c 的決定與待決狀態。
9. `MVP_ACCEPTANCE.md` 對照表的 QA、Deployment 兩列補上 Phase 5 的現況。
10. `README.md`：進度、服務表（補 `ops-worker`、`nginx`）、文件列表（補發布流程）、前端頁面、`phase5-smoke.py` 用法。

`scripts/check-docs-alignment.py` **新增兩組檢查**（見 `docs/DEVELOPMENT.md`「文件對照抽查」）：(a) Phase 5 的路由（api 33 條、runtime 7 條）、8 張新資料表與 11 個新欄位、2 個權限碼、13 個錯誤碼、10 個 SSE 事件、6 個平台事件、7 個稽核 action、A09～A11 的 `platform_logic`、OPERATIONS／ARCHITECTURE／ADR／README 的段落、9 個 GLOSSARY 詞條，**要同時在程式碼與文件找得到**；(b) 文件裡寫死的數字（資料表總數、migration 最新編號、任務樹階段數）對照實際。另外把 API_SPEC 的事件名稱檢查擴到 `release`、`qa`、`rollback` 網域。已確認新檢查能抓到上面第 1、2 項的舊敘述（把 ARCHITECTURE、DEVELOPMENT、API_SPEC 還原成改前的版本，檢查回報 5 項找不到：資料表總數、兩處 migration 編號、兩處階段數）。

### 判斷該改程式碼或其他檔案、本票**沒有改**（請另開票）

- **QA 失敗沒有站內通知與平台事件**（user story 45）：QA 結束只發 SSE `qa.completed` 與任務失敗訊息；n8n 訂閱不到 QA 失敗。要補的話在 `qa_runs` 完成時 `emit_event`＋站內通知（比照 `release_events.py`）。
- `.env.example` 沒有列 `QA_LOG_ROOT`、`QA_LOG_TAIL_BYTES`（compose 只設了 `QA_LOG_ROOT`，`QA_LOG_TAIL_BYTES` 用預設的 512 KB；兩個預設值在 `DEVELOPMENT.md` 與 `API_SPEC.md` 有寫）。影響很小，要不要補由 owner 決定。

## 9. 已知問題與風險

完整清單見 `docs/SECURITY.md` 的各風險表（P5-c、P5-e1、P5-e2、P5-b1 各自更新過）。最需要注意的：

- **資安閘門預設擋下所有真實建置**，直到 base image 重建（#142）。是否改成「只判定服務自己加的套件」（`--ignore-unfixed` 之外再排除 base image 的發現）還沒決定。
- **有自帶資料表 migration 的程式碼服務不能發布到正式環境**（ADR-0020 第 7 點）；服務專用 DB 角色與 migration 的部署步驟沒做。
- **應用備份檔沒有加密、和平台備份在同一個 volume**（`backups`），主機磁碟損壞時一起遺失；**正式環境不會自動還原資料**，回復只切版本指標（舊版本讀得到它需要的欄位，因為從不 DROP）。
- **測試環境的應用角色同時是表的擁有者與請求角色**（只有正式環境拆分，owner 決定）；SQL 注入的影響範圍限於該應用的測試 schema。
- **QA 案例由 DSL 產生**：驗證 DSL 的權限與流程被 runtime 正確執行，不驗證需求文件的業務情境，也沒有 E2E；`RELEASE_REQUIRE_QA_PASSED=true` 意味著 QA 通過只是**必要條件**，不代表業務正確。
- **合併仍帶 `force_merge`**，平台的合併閘門是唯一條件。
- **Nginx 與 TLS**：憑證由維運放在主機並負責更新；web image 建置時要設 `NEXT_PUBLIC_API_URL`、`NEXT_PUBLIC_RUNTIME_URL` 為對外 https origin；改子網或位址要同步 `NGINX_EDGE_IP` 與 `FORWARDED_ALLOW_IPS`，否則稽核 IP 會變成 Nginx 的位址。
- **正式環境的觀察期回復沒做**（P7-h #60）：發布成功後才出問題，只能靠人手動回復。
- **CI 穩定度**：#149（偶發的 prompt 斷言）與 #146 遇到的 GC 停頓同屬「測試共用大型資料庫與 Redis」的脆弱；已有 `conftest.py` 的 `gc.freeze()` 緩解。
- **n8n 1.x 有兩個 CRITICAL**（#144）：以白名單暫擋到 2027-03-31。

## 10. owner 待決事項

1. **執行 #142**（重建 base image、amd64 的 `sandbox-security` image、`make security-db-refresh`、真建置驗證）。完成前不要把任何應用交給 Agent 真建置。
2. **base image 的弱點要不要排除在閘門之外**（只判定服務自己加的套件）？現況：base image 與服務一起判定。
3. **在 compose 環境實跑 `phase5-smoke.py` 的 `qa` 與 `release`**（第 3 節的指令），並人工做第 6 節「沒涵蓋」的項目（Nginx、還原演練、QA schema 清理、兩段核准的程式碼服務）。
4. **P5-b2（#140）何時排入、預算多少**（QA Agent 呼叫模型、Playwright、自動修正迴圈；每次 QA 會花模型費用）。
5. **QA 失敗要不要通知**（站內通知＋平台事件）？建議要，開一張小票。
6. **有資料表的程式碼服務怎麼上正式環境**：服務專用的資料庫角色與 migration 的部署步驟（Phase 4 報告 #5，目前最大的功能缺口）。
7. **`force_merge`**：維持，還是改成「合併前先 update branch 並重跑檢查」（Phase 4 報告 #7）。
8. **`contracts.confirm` 要不要給 IT Admin**、**簽章重放是否接受**、**服務對外連線政策**（Phase 4 報告 #1、#2、#4，Phase 5 都沒動）。
9. **應用備份要不要加密、異地備份**；**要不要做自動還原演練**（目前只有平台資料庫有 restore-drill）。
10. **觀察期回復（P7-h #60）的排程**，以及 Gitea 備份（Phase 4 報告 #9）。
11. **真模型驗收**（epic #44、#40）：誰跑、預算多少（Phase 4 報告 #10）。
12. **n8n 升級（#144）的時間**。

## 11. 代為決定（本票，請 owner 過目）

- **smoke 腳本的旗標命名**：`JB_ONE_PHASE5_SMOKE`（總旗標）、`JB_ONE_PHASE5_DOCKER`、`JB_ONE_PHASE5_PLATFORM`、`JB_ONE_PHASE5_WORKER_EXEC`；不沿用 `code-service-smoke` 的 `JB_ONE_SMOKE_*`，避免同一個環境變數同時啟用兩支腳本。
- **離線模式 = 同一份腳本程式對記憶體內假平台執行**（`httpx.MockTransport`），而不是跳過 qa 與 release；`--dry-run` 一律強制離線且不需要總旗標。理由：「離線跑完每個情境」要能驗證腳本的請求與判定邏輯，並用真實路由表核對請求路徑。
- **`scan-gate` 用 `FROM scratch` 的假 image**（只含 urllib3 1.26.4 的套件記錄），不用平台的 base image：結果不受 base image 本身的弱點影響（那是 #142 的問題），也不需要網路。例外清單放記憶體，不寫資料庫。
- **`release` 的真平台模式要求登入帳號是 Project owner**（owner 階段自動通過）；腳本不能核准自己的申請，也就沒有涵蓋兩段核准。選這個是因為 `dsl_only` 的路徑不需要 Gitea 與 Sandbox。
- **人為健康檢查失敗用 worker 容器內的內部函式**（只讓前 `PROD_HEALTH_CHECK_RETRIES` 次失敗，之後呼叫原本的檢查，自動回復才能通過），沿用 #145 的 NEEDS_VERIFY 做法，不新增任何測試用的後門或端點。
- **`check-docs-alignment.py` 的 Phase 5 清單寫死在腳本裡**（不從文件反推）：之後改名或移除會失敗，提醒同步改文件；代價是新增 Phase 5 之後的端點不會自動納入。
- 文件只改過期的敘述，不重寫各 PR 已寫好的章節。

## 12. 下一階段建議

依序：

1. **owner 做 #142**，再在 compose 環境實跑 `phase5-smoke.py`（`qa`、`release`，加 `WORKER_EXEC`），把結果貼回 #79 或本報告；做第 6 節的人工項目。
2. **開票補小缺口**：QA 失敗的站內通知與平台事件（第 8、10 節）；`.env.example` 補 `QA_LOG_*`（可選）。
3. **P5-b2（#140）的接手點**（owner 排入時）：
   - A09 改 `platform_logic=false`（`agents_catalog.py`），Agent 中心的模型與預算設定自動生效（#74 建立的機制）；`testing` 階段在平台案例之外加一個模型節點，輸入已確認的需求文件、DSL、服務合約端點，輸出 `source=agent` 的案例（`test_cases.source` 已有 `platform`／`agent`、`type` 已有 `e2e`、`steps` 是結構化 JSON，不需要改 `test_cases` 結構），案例要有 `acceptance_ref` 追溯驗收條目；資料變更依 #140 第 4 節（`test_cases.acceptance_ref`、`qa_runs.fix_round／parent_run_id／tokens_used`、`qa_artifacts`），用新的 migration（現在的 head 是 `0027`）。
   - Playwright：新的 `jb-one/sandbox-playwright` image 與 `SandboxRunner.run_e2e`；瀏覽器如何以合成身分登入 QA 環境要新增 ADR（QA 專用金鑰簽發短效 token 對應身分夾具）。`qa_runs` 的執行器已把「執行一個案例」抽成 `run_case`，E2E 是新的案例類型。
   - 自動修正迴圈：沿用 Phase 4 的 PR 修改指令機制（A06／A07）與 `app_release` 組裝（DSL 片段）；失敗分類（實體／欄位／驗證交 A05、頁面交 A04、流程與簽核交 A08）。`phase5-smoke.py qa` 可直接當回歸，因為 `expected_case_counts` 與 `summary.by_type` 已核對。
4. **P7-h（#60）的接手點**：觀察期內的自動回復呼叫 `jb_one_worker.production.rollback_production(session, application_id, target_version_id, triggered_by="maintenance", reason=…, actor_id=None)`；完成時的通知、`deployment.rolled_back` 事件與發布申請改 `rolled_back` 已由 `deploy_flow` 的掛勾處理（`docs/RELEASE_PROCESS.md`「回復」）。`deployments.triggered_by` 已有 `maintenance`；`rollback_reason` 欄位已存在。`phase5-smoke.py release` 的 worker 內程式片段是呼叫同一個函式。
5. **補服務 migration 的部署步驟與服務專用 DB 角色**（第 10 節 #6），讓有資料表的程式碼服務能發布。
6. **完成 Phase 3／4 的真模型驗收劇本**（#44、#40），才能跑規格書 Phase 5 驗收「AI 自動完成程式生成、測試、修正、建置及部署」的完整劇本。
