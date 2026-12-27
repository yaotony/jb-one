# Phase 7 報告：自主維運及正式上線

日期：2026-12-28　｜　範圍：issue #43（子票 #45、#46、#48、#56、#57、#59、#50、#60）

## 摘要

Phase 7 母票（#43）要讓平台與它生成的應用在發布後持續被監控、異常自動被辨識、低風險問題自動修復、高風險問題帶著診斷交給人，並完成正式上線前的備份、災難復原、壓測、試行與 go／no-go 判斷。

- **P7-a～g**（#45、#46、#48、#56、#57、#59、#50）已在 2026-12-26 以 PR #118 整合進 `main`：監控底座、平台資料庫備份與還原演練、異常紀錄與告警、維運中心前端、A12 Maintenance Agent 與白名單修復、維運報告、壓力測試與上線前資安複檢（第 2 節）。
- **P7-h**（#60，本票）補上應用層的維運與上線作業：發布後的觀察期與自動回復、已發布應用的健康檢查與指標、兩個新的白名單動作、異常的嚴重度通知路由（Teams／Email）、Gitea 每日備份與還原演練、災難復原手冊、兩週試行清單、go／no-go 判斷表、正式上線 runbook（第 3 節）。
- 部分 #60 的驗收條件**已由 Phase 5／6 的票做掉**：部署當下的自動回復與 `deployments.triggered_by`／`rollback_reason`／`backup_path`、runtime 的應用健康端點（P5-e1 #139）、手動回復與回復通知（P5-e2 #77）、Teams／Email 寄送（P6-c #63）（第 4 節）。

**還不能宣告正式上線**：程式碼與文件面已完成，但下列都要 owner 在正式（或規格相當的測試）主機上實際執行並填入數字，本票只能用假實作在本機跑過，標為 `NEEDS_VERIFY`（第 11 節）：

1. 三種故障演練在 MVP 應用上的實際結果（第 5 節）。
2. 災難復原演練的 RTO／RPO 實測（第 8 節）。
3. 內部試行兩週的紀錄（第 9 節）。
4. 壓測：專用測試主機上 100 人 × 10 分鐘（第 6 節；P7-g 只在共用的 MacBook 上跑過 100 人 × 2 分鐘）。
5. 新的 compose 服務（`gitea-backup-worker`、`restore-gitea-drill`、`restore-gitea`）與觀察期在完整 compose 上執行一次；異常的 Teams／Email 實寄。
6. #142（sandbox base image 重建、amd64 sandbox-security、Trivy DB 真環境）與 n8n 的 owner 驗證（Phase 5、6 留下的項目，上線 runbook 第 5、9 步）。

## 1. 子票與狀態

| 子票 | 內容 | PR | 狀態 |
|---|---|---|---|
| P7-a #45 | 監控底座：Prometheus、Grafana、Loki、各服務指標、`/metrics` 存取控制、儀表板 | #97 → #118 | 已合併 |
| P7-b #46 | 平台資料庫每日備份、保留天數、還原演練（`make restore-drill`、CI restore-drill job） | #99 → #118 | 已合併 |
| P7-c #48 | 異常紀錄、告警規則（集合固定、閾值可調、靜音）、Alertmanager webhook、平台內通知 | #105 → #118 | 已合併 |
| P7-d #56 | 維運中心前端：系統監控、異常紀錄（時間軸、SSE）、告警規則、維運設定 | #107 → #118 | 已合併 |
| P7-e #57 | A12 Maintenance Agent：唯讀診斷工具、白名單修復（三個動作）、總開關與每小時上限、稽核 | #111 → #118 | 已合併 |
| P7-f #59 | 維運報告（週報、月報、PDF、AI 摘要可關閉） | #114 → #118 | 已合併 |
| P7-g #50 | k6 壓測、調校、上線前資安複檢清單與 `make security-recheck` | #113 → #118 | 已合併 |
| P7-h #60 | 應用層維運與正式上線（本票） | 本 PR | 待審 |

## 2. P7-a～g 已完成項目與測試結果

摘自 PR #118 與 `docs/OPERATIONS.md`；細節以這兩處為準。

| 項目 | 內容 | 驗證 |
|---|---|---|
| 監控（#45） | api、worker、runtime、PostgreSQL、Redis、Celery 佇列、AI Gateway 的指標；JSON 日誌帶 `request_id`、`task_id`；Grafana 四個儀表板；監控元件停掉平台照常運作 | `scripts/check-monitoring.sh`（promtool、amtool、loki -verify-config、儀表板 JSON）通過 |
| 備份（#46） | 每日 `pg_dump` 到 volume `backups`，manifest 記每表筆數；`BACKUP_RETENTION_DAYS`；失敗寫稽核與異常 | 單元與整合測試；CI 的 restore-drill job 每個 PR 跑完整的 build → migrate → seed → 備份 → 還原演練 |
| 異常紀錄（#48） | 13 條預設規則（8 條 Prometheus、5 條內部事件）、指紋合併、狀態機、SSE、靜音時段 | 整合測試；本票後規則為 16 條 |
| 維運中心（#56） | `/ops/monitoring`、`/ops/incidents`、`/ops/rules`、`/ops/settings` | 前端單元測試 |
| A12（#57） | 只用 Loki、Prometheus、任務中繼資料、部署紀錄診斷；白名單 `rerun_task`、`purge_expired_queue`、`release_temp_attachments`；前置檢查、驗證、每小時上限、總開關、稽核 | `test_maintenance_agent.py`、`test_engine_maintenance.py`（工具註冊表斷言沒有資料存取工具） |
| 維運報告（#59） | 週報、月報、可用性估算、MTTR、自動修復比例、成本、容量、備份狀態；PDF | `test_ops_reports.py` |
| 壓測與資安複檢（#50） | k6 情境、假 Provider、資料庫連線池與 Celery 送出的調校、`make security-recheck` | 本機 100 人 × 2 分鐘通過（第 6 節）；資安複檢的自動項目在 OPERATIONS〈正式上線前資安複檢清單〉 |

PR #118 合併時的本機結果：`make lint` 通過；`pytest`（乾淨資料庫）1232 passed、2 skipped；前端 lint、typecheck、test、build 通過；`check-compose.sh`、`check-monitoring.sh`、Semgrep、Trivy fs、pnpm audit、pip-audit 通過。當時 GitHub Actions 因帳單問題沒有執行，CI 已在之後恢復。

## 3. 本票（P7-h #60）新增

### 3.1 已發布應用的健康檢查與指標

- 每一輪（ops-worker 的 beat 每 `PROD_OBSERVATION_INTERVAL_SECONDS`＝60 秒排 `jb_one.observe_production`，一般 worker 執行）檢查所有已發布應用的正式環境：runtime 的應用健康（P5-e1 的 `GET /runtime/internal/apps/{code}/health`：DSL 版本、schema 版本、以請求角色查詢）與每個程式碼服務的 `health_path`（sandbox-worker 從 code-services 網路探測，`ServiceDeployer.probe`）。
- 觀察期以外，同一個元件連續失敗達規則門檻（預設 3 次）建立異常 `app_unhealthy`（`production/<code>`）或 `code_service_unhealthy`（`production/<code>/<服務>`），恢復時標「來源已恢復」。
- 指標 `jb_one_app_health{app, component}`（1／0）。

### 3.2 發布後的觀察期與自動回復

- 正式發布（不是回復）成功後建一筆 `deployment_observations`，觀察 10 分鐘（維運設定可改，0＝不觀察）；連續失敗 3 次（可改）就呼叫既有的 `rollback_production(triggered_by="maintenance")` 回到發布前的版本，`rollback_reason` 以 `observation：` 開頭。回復的通知、平台事件、發布申請改 `rolled_back` 沿用 P5-e2 的掛勾。
- `app_versions.rollback_safe`（migration 0031）：發布申請算出 `destructive` 的版本為 false，觀察期失敗只開 critical 異常 `app_observation_failed`、通知 Project owner 與 IT Admin，不回復；第一次發布（沒有上一版）也一樣。
- 稽核 `application.observation_started`／`application.observation_finished`。

### 3.3 白名單新增兩個動作

| 代碼 | 做什麼 | 經過哪個既有服務 |
|---|---|---|
| `restart_code_service` | 重啟不健康的程式碼服務 container（不換版本），重啟後照部署規則做健康檢查 | 派 `ServiceRestartJob` 到 sandbox 佇列，由 sandbox-worker 的 `ServiceDeployer.restart` 只重啟標籤與名稱都相符的既有 container |
| `restore_test_environment` | 測試環境最近一次部署失敗時，重新部署最後一次成功的版本 | 部署服務的 `prepare_test_deployment`（`POST …/environments/test/rollback` 用的同一個函式），交給部署任務 |

兩個動作都照 #57 的 `remediation/actions/` 寫法：前置檢查、執行（commit 後才派工）、動作後驗證（等結果最多 120 秒）、稽核。

### 3.4 嚴重度通知路由

- 維運設定新增「異常通知路由」：各嚴重度送平台內／Teams／Email，並指定 `teams_webhook`、`smtp` 外部連線（`ops_settings.notification_routing`，`PUT /ops/settings`）。預設 critical／high 三個都送、medium／low 只送平台內（#48 時 medium／low 不通知）。
- Teams／Email 不在異常的交易裡寄：寫 `incident_notifications`（migration 0031），ops-worker 每次掃描用 P6-c 的 `NotificationSender` 寄出，失敗重試到 3 次。

### 3.5 Gitea 每日備份與還原演練

- Gitea rootless 的檔案多半只有 uid 1000 讀得到（`git/`、`custom/`、`app.ini`、`jwt/private.pem`），ops-worker（uid 10001）讀不了。本票新增 compose 服務 `gitea-backup-worker`（api image、uid 1000、加入群組 10001、唯讀掛載 gitea-data／gitea-config、只消費 `gitea-backup` 佇列）。ops-worker 的每日備份任務做完平台資料庫後建立 `<BACKUP_DIR>/gitea/`（setgid 2770）並派工。
- 打包：SQLite 用唯讀連線的線上備份 API 取快照、repo 直接打包、manifest 記 repo 清單與數量與 SQLite `repository` 筆數；`backup_runs.kind=gitea`；失敗建立異常 `backup_failed`（目標 `gitea`）。
- 還原演練：`make restore-gitea-drill`（解到臨時 volume、比對、啟動臨時 Gitea）。

### 3.6 文件

- `docs/OPERATIONS.md`：〈Gitea 的備份與還原演練〉〈發布後的觀察期〉〈通知路由（Teams／Email）〉，以及新的四章〈災難復原手冊〉〈內部試行兩週檢查清單〉〈go／no-go 判斷表〉〈正式上線 runbook〉。
- API_SPEC、ERD（60 張資料表）、ARCHITECTURE（新章節〈發布後的觀察期與應用健康〉）、AGENTS_CATALOG（白名單五個）、SECURITY、RELEASE_PROCESS、GLOSSARY（觀察期、通知路由）、DEVELOPMENT、`.env.example`。

### 3.7 CI

`.github/workflows/ci.yml` 的 backend job `timeout-minutes` 30 → 45（最近一輪跑 29 分鐘）。

### 3.8 設計決定

| 決定 | 理由 | 沒有選的做法 |
|---|---|---|
| 觀察期回復的 `triggered_by` 用 `maintenance`（不是 `auto_rollback`） | P5-e1／P5-e2 已經約定：`auto_rollback`＝部署當下的自動回復，`maintenance`＝觀察期（`RELEASE_PROCESS.md` 回復表、`release_events.rollback_message` 的「觀察期自動回復」字樣、ERD）。沿用就不用改通知文字與文件；`rollback_reason` 以 `observation：` 開頭方便篩選 | 用 `auto_rollback`：通知會寫成「部署當下自動回復」，與實際不符 |
| `rollback_safe` 是 `app_versions` 的欄位（建立發布申請時寫入，migration 回填） | 版本的屬性、可查可稽核；之後服務 migration 機制完成時可以依更多條件設定 | 每次觀察時即時算：`change_class` 只在申請時算得出（要 dry-run），觀察期不該再呼叫 runtime dry-run |
| 觀察期檢查與回復在一般 worker 執行（beat 在 ops-worker） | 需要 runtime 內部密鑰與正式部署的設定；ops-worker 刻意沒有這些 | 給 ops-worker 加部署秘密：擴大 ops-worker 的權限（它已有資料庫備份與 Prometheus reload） |
| 服務健康由 sandbox-worker 探測 | code-services 網路只允許 api、postgres、sandbox-worker（`check-compose.sh` 第 10 項） | 把 worker 接上 code-services 網路：AI 寫的服務就能連到 worker |
| 連不上 runtime 與沒有探測結果算「不明」 | 平台重啟或 sandbox 忙於建置時不會把正常的發布回復掉；runtime 停擺由 `service_unhealthy` 處理 | 一律算失敗：平台升級時所有觀察中的應用都會被回復 |
| Teams／Email 走 outbox（`incident_notifications`） | `report_incident` 在各種呼叫端的交易裡執行，不能在交易裡做網路 I/O；outbox 保證 commit 後一定寄、可重試 | commit 後直接寄：每個呼叫端都要加掛勾，失敗沒有重試 |
| 新增 `gitea-backup-worker`（uid 1000） | 實測 ops-worker 讀不到 Gitea 的檔案（權限 0700／0600）；同 image、唯讀掛載、只寫子目錄 | `gitea dump`：要 `docker exec`，ops-worker 沒有 Docker；給 sandbox-worker 做：混進程式碼服務的職責 |
| 動作代碼 `restore_test_environment`（不叫 `rollback_test_deployment`） | ADR-0008 的守門測試要求白名單代碼不含 `rollback`／`deploy`，以免看起來能動正式環境；這個動作只碰測試環境 | 改守門測試：削弱對正式環境的保護意圖 |

## 4. #60 驗收條件對照

| 驗收條件 | 狀態 | 在哪裡 |
|---|---|---|
| 應用層健康檢查與指標（Runtime 回報 DSL 版本與連線；程式碼服務回報自己的健康） | 完成 | Runtime 的應用健康端點已由 P5-e1（#139）做掉；本票加每輪檢查所有已發布應用、`app_unhealthy`／`code_service_unhealthy`、`jb_one_app_health` 指標（3.1） |
| 觀察期（預設 10 分鐘，可設）與自動回復；`deployments` 加 `auto_rollback_of`、`rollback_reason`；Project Owner 收到通知；寫稽核 | 完成 | 觀察期、狀態機、`rollback_safe` 分支為本票（3.2）。`rollback_reason`、`triggered_by` 已由 P5-e1 加；`auto_rollback_of` 與既有 `rollback_from` 重疊，沿用 `rollback_from`。通知 Project owner 與 IT Admin 沿用 P5-e2；稽核兩筆新的＋既有 `application.production_rolled_back` |
| 白名單新增重啟程式碼服務與回復測試環境部署，透過 Phase 5 的部署服務執行 | 完成 | 3.3 |
| 嚴重度對應 Teams／Email／平台內通知可設定 | 完成 | 3.4；Teams／Email 寄送本身是 P6-c（#63） |
| Gitea 備份進排程與還原演練 | 完成（真 compose 待驗證） | 3.5；本機以真 Gitea 驗證過打包與還原（第 7 節） |
| `docs/OPERATIONS.md` 補災難復原手冊、試行清單、go／no-go 表、上線 runbook | 完成 | 3.6 |
| PHASE_7_REPORT：三種故障演練、壓測、備份還原、災難復原、試行紀錄的實際數字 | 部分 | 本文件；本機能跑的已跑並填入，真環境的標 `NEEDS_VERIFY`（第 5～9 節） |
| 測試：觀察期狀態機、rollback_safe 分支、新白名單動作、通知路由 | 完成 | 第 10 節 |

## 5. 三種故障演練

演練對象是 MVP 應用（IT 工作需求管理系統）。以下「本機假實作」是用自動化測試的假實作（`FakeContainerRuntime`、runtime ASGI、FakeProvider）在本機跑的結果，時間是測試的執行時間，**不是真環境的時間**；真環境要照「腳本化步驟」實際做一次，填「真環境結果」。

### 5.1 停掉程式碼服務

**腳本化步驟**（正式組合，`COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"`）：

```bash
# 0. 前置：A12 啟用、自動修復總開關打開；MVP 應用已發布且有程式碼服務；觀察期已結束
# 1. 找出服務 container，記下時間後停掉
docker ps --filter label=jb-one.environment=production --filter label=jb-one.app=<應用代碼> \
  --format '{{.Names}} {{.Label "jb-one.service"}}'
date -u +%FT%TZ; docker stop <container 名稱>
# 2. 等待偵測（預設每 60 秒一輪、連續 3 次）：異常列表出現 code_service_unhealthy
curl -s -H "Authorization: Bearer $TOKEN" \
  "https://<網域>/api/v1/ops/incidents?open_only=true" | jq '.data[] | {id, rule_code, target, status}'
# 3. A12 自動診斷並執行 restart_code_service；看時間軸
curl -s -H "Authorization: Bearer $TOKEN" "https://<網域>/api/v1/ops/incidents/<id>/events" \
  | jq -r '.data[] | "\(.created_at) \(.payload.kind) \(.payload.summary // "")"'
# 4. 確認 container 已回來、服務可用
docker ps --filter name=<container 名稱>; date -u +%FT%TZ
```

**預期**：`code_service_unhealthy`（high）建立 → A12 診斷（`diagnosis_completed`，建議 `restart_code_service`）→ `precheck_passed` → `action_executed` → `verification_passed` → 異常 `resolved`；稽核 `ops.remediation.succeeded`。

**本機假實作結果**（`test_observation.py::test_fault_drill_stopped_service_is_fixed_by_maintenance_agent`）：通過。停掉後第 **3** 輪建立異常（規則門檻 3），A12（FakeProvider 的診斷）選 `restart_code_service`，sandbox-worker 的假 runtime 重啟同一個 container，健康檢查通過，異常 `resolved`；整段在測試裡 0.35 秒（不含真實的輪詢間隔與模型時間）。人工按「執行建議的修復」的路徑另有 `test_restart_code_service_action_restarts_and_verifies`。

**真環境估計**：偵測 ≈ 3 × 60 秒；A12 診斷一次模型呼叫約數十秒；重啟＋健康檢查約 10～60 秒。

| 項目 | 真環境結果 |
|---|---|
| 停止時間 → 異常建立 | `NEEDS_VERIFY` |
| 異常建立 → 診斷完成 | `NEEDS_VERIFY` |
| 診斷完成 → resolved | `NEEDS_VERIFY` |
| 停止 → 服務恢復（總計） | `NEEDS_VERIFY` |
| 是否需要人工介入 | `NEEDS_VERIFY` |

### 5.2 發布一個健康檢查必失敗的版本

有兩層防護，演練兩種版本：

- **部署當下就失敗**（例如服務啟動後 `/healthz` 一直回 500）：P5-e1 的 `ProductionHealthStep` 重試 `PROD_HEALTH_CHECK_RETRIES` 次後，平台自動回復上一版（`triggered_by=auto_rollback`），發布申請 `failed`。
- **部署時通過、上線後才壞**（例如服務啟動 2 分鐘後開始回 500，或依賴的外部系統掛掉）：本票的觀察期在 3 輪後回復（`triggered_by=maintenance`、`rollback_reason` 以 `observation：` 開頭），原本 `deployed` 的申請改 `rolled_back`。

**腳本化步驟**：

```bash
# 1. 準備一個版本：在應用 repo 的程式碼服務把 /healthz 改成啟動 120 秒後回 500（或用環境變數開關），
#    走正常流程合併 → 測試環境 → 申請發布 → 核准（程式碼類需要兩位 IT Admin）
# 2. 記下核准時間，觀察部署紀錄
curl -s -H "Authorization: Bearer $TOKEN" \
  "https://<網域>/api/v1/applications/<id>/deployments?environment=production" \
  | jq '.data[] | {version, status, triggered_by, rollback_reason, created_at, completed_at}'
# 3. 觀察期的結果（資料庫）
$COMPOSE exec postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "SELECT status, checks, consecutive_failures, reason, started_at, finished_at FROM deployment_observations ORDER BY created_at DESC LIMIT 3"
# 4. Project owner 與 IT Admin 的通知、稽核 application.observation_finished
```

**本機假實作結果**：

| 情境 | 測試 | 結果 |
|---|---|---|
| 部署當下健康檢查失敗 | `test_production_deploy.py::test_health_failure_rolls_back_to_previous_production_version`、`test_release_deploy.py::test_health_check_failure_rolls_back_to_previous_version`（P5-e1／e2 既有） | 通過；自動回復上一版（測試 1.6 秒、1.3 秒） |
| 上線後才壞（觀察期） | `test_observation.py::test_unhealthy_service_rolls_back_to_previous_version` | 通過；門檻設 2 時第 2 輪回復到 v1、`triggered_by=maintenance`、`rollback_reason` 以 `observation：` 開頭並寫「連續 2 次失敗」、owner 與 IT Admin 收到「觀察期自動回復完成」、`application.observation_finished` 的 `result=rolled_back`（測試 0.7 秒） |
| 破壞性變更的版本 | `test_destructive_version_only_alerts` | 通過；不回復，critical 異常 `app_observation_failed`，owner 與 IT Admin 收到「［觀察期失敗］」 |
| 第一次發布 | `test_first_publish_cannot_roll_back` | 通過；不回復，`alerted` |
| 連不上 runtime | `test_runtime_unreachable_is_unknown` | 通過；三輪都不累計 |
| 期滿沒有任何有效檢查 | `test_observation_unit.py::test_window_end_without_any_valid_check_extends_then_alerts` | 通過；延長一個觀察期，仍沒有就開異常 |

| 項目 | 真環境結果 |
|---|---|
| 部署當下失敗 → 自動回復完成 | `NEEDS_VERIFY` |
| 上線後開始失敗 → 觀察期回復完成 | `NEEDS_VERIFY` |
| owner 收到通知的時間與管道 | `NEEDS_VERIFY` |

### 5.3 讓任務卡住

**腳本化步驟**：

```bash
# 1. 在工作區送出一個 AI 生成需求，等任務進到某個階段（running）
# 2. 讓這次執行停住：暫停 worker 容器（模擬 worker 失去回應），記下時間
date -u +%FT%TZ; $COMPOSE pause worker
# 3. 等超過「該階段逾時 × 2」（task_stuck 規則，預設倍數 2），ops-worker 的掃描建立 task_stuck
# 4. 恢復 worker，A12 診斷並執行 rerun_task（同一個任務最多一次）
$COMPOSE unpause worker
curl -s -H "Authorization: Bearer $TOKEN" "https://<網域>/api/v1/ops/incidents?open_only=true" | jq
# 5. 任務管理頁確認任務重新排入並完成
```

**本機假實作結果**：`test_maintenance_agent.py::test_auto_diagnosis_rerun_task_verified_and_resolved`（#57 既有）通過：`task_stuck` → A12 診斷 → `rerun_task`（前置檢查：執行超過逾時；執行：標逾時失敗、`prepare_retry`、重新排入）→ 驗證 retry_count +1 → `resolved`（測試 0.5 秒）。

**真環境估計**：偵測時間取決於該階段的逾時（例如 600 秒 × 2 ＝ 20 分鐘）＋掃描間隔 60 秒。

| 項目 | 真環境結果 |
|---|---|
| 暫停 → `task_stuck` 建立 | `NEEDS_VERIFY` |
| `task_stuck` → resolved | `NEEDS_VERIFY` |
| 任務最後的狀態 | `NEEDS_VERIFY` |

## 6. 壓測紀錄

P7-g（#50）在 MacBook（Docker Desktop、與其他工作共用）上的結果，詳見 `docs/OPERATIONS.md`〈本機實測紀錄（2026-12-25，P7-g）〉：

| 執行 | 規模 | API P95 最慢的操作 | 頁面 P95 最慢 | AI 任務 | SSE | 錯誤率 | 結果 |
|---|---|---|---|---|---|---|---|
| after100c | 100 人 × 2 分鐘 | 建立 AI 任務 259 ms | 25 ms | 20/20 | 68/68 | 0.00% | 通過 |
| after100d | 100 人 × 2 分鐘 | 建立 AI 任務 240 ms | 16 ms | 20/20 | 68/68 | 0.00% | 通過 |

規格目標：100 同時使用者、10 同時 AI 任務、API P95 < 500 ms。本機兩次 100 人 × 2 分鐘通過，但負載產生器與被測系統同機、測試機有其他工作，數字有 ±2～3 倍的起伏。

| 項目 | 結果 |
|---|---|
| 專用測試主機 `LOADTEST_VUS=100 LOADTEST_DURATION=10m` | `NEEDS_VERIFY` |
| 容量餘裕（往上加壓到出現瓶頸） | `NEEDS_VERIFY` |
| 本票改動對壓測的影響 | 觀察期每輪對每個已發布應用多一次 runtime 內部呼叫與一份 sandbox 探測工作，不在使用者請求路徑上；沒有重跑壓測 |

## 7. 備份與還原紀錄

| 項目 | 結果 |
|---|---|
| 平台資料庫還原演練（`make restore-drill`） | CI 的 restore-drill job 每個 PR 都跑（seed 的最小資料集）；正式主機的資料量：`NEEDS_VERIFY` |
| Gitea 打包（本機、真 Gitea） | 2026-12-28 本機：`gitea/gitea:28.5.0-rootless` 執行中（1 位使用者、2 個 repo），以 uid 1000＋群組 10001 唯讀掛載打包：0.8 秒、66 KB、80 個檔案，manifest repo 數 2、SQLite `repository` 2；ops-worker 的 uid 10001 會被 `git/` 的 0700 擋下（這是改用 `gitea-backup-worker` 的原因） |
| Gitea 還原（本機、真 Gitea） | 解到兩個新的 volume：repo 2／2、筆數 2／2、`integrity_check` ok；臨時 Gitea 2 秒內 `/api/healthz` 通過，原帳號經 API 列出 2 個 repo、讀得到 `README.md`，使用者 1 位 |
| `make backup-gitea-now`、`make restore-gitea-drill` 整支在 compose 執行 | `NEEDS_VERIFY`（要新版 image；本機的 api image 是舊版，當時是掛上新的 `gitea.py` 逐步執行） |
| 應用正式 schema 的人工還原演練（OPERATIONS〈人工還原步驟〉） | `NEEDS_VERIFY` |
| 備份 volume 移到另一顆磁碟或異地同步 | `NEEDS_VERIFY` |

## 8. 災難復原演練紀錄

手冊與量測方式見 `docs/OPERATIONS.md`〈災難復原手冊〉（RPO 目標 ≤ 24 小時；RTO 建議 4 小時，待 owner 核定）。

| 日期 | 情境 | 備份時間 | 宣告時間 | 恢復時間 | RPO 實測 | RTO 實測 | 主要問題 |
|---|---|---|---|---|---|---|---|
| `NEEDS_VERIFY` | 主機全毀（在正式主機以外的測試主機做） | | | | | | |

已補（#159）：volume `registry-data`（程式碼服務的 image）已納入每日備份與還原演練（`make backup-registry-now`、`make restore-registry-drill`，手冊第 7 步）。`NEEDS_VERIFY`：在真 compose 上打包、演練與還原到正式 volume 尚未跑過。

## 9. 內部試行紀錄

清單與每日紀錄表見 `docs/OPERATIONS.md`〈內部試行兩週檢查清單〉。

| 項目 | 結果 |
|---|---|
| 試行期間、部門、應用 | `NEEDS_VERIFY` |
| 14 天的異常數（critical／high／medium／low） | `NEEDS_VERIFY` |
| 自動修復次數與成功率 | `NEEDS_VERIFY` |
| 觀察期回復次數 | `NEEDS_VERIFY` |
| 備份成功率（postgres、gitea） | `NEEDS_VERIFY` |
| 可用性（維運報告估算） | `NEEDS_VERIFY` |
| go／no-go 結論 | `NEEDS_VERIFY` |

## 10. 本票的測試與驗證

新增與修改的測試：

| 測試 | 涵蓋 |
|---|---|
| `apps/worker/tests/test_observation_unit.py` | 觀察期狀態機（健康歸零、不明不算、達門檻回復、`rollback_safe=false` 與第一次發布只開異常、期滿通過、期滿那一輪先處理失敗）、健康檢查結果組合、部署計畫轉探測目標 |
| `apps/api/tests/test_observation.py` | 發布開始觀察期與期滿通過、服務不健康自動回復（通知、稽核、`triggered_by`、`rollback_reason`）、破壞性版本與第一次發布只開異常、連不上 runtime、superseded、觀察期設 0、觀察期以外建立與恢復 `code_service_unhealthy`、`restart_code_service`（人工與 A12 自動）、前置檢查拒絕、`restore_test_environment` |
| `apps/api/tests/test_notification_routing.py` | 維運設定讀寫與驗證（連線類型、範圍、稽核）、critical 排入 Teams／Email、medium 只有平台內、空路由不通知、沒有連線不排入、寄出成功、失敗重試到上限、沒有金鑰、連線刪除 |
| `apps/worker/tests/test_service_deploys_unit.py` | `ServiceDeployer.restart`（標籤不符拒絕、重啟失敗、逾期、健康檢查失敗）、`probe`、job 驗證 |
| `apps/worker/tests/test_gitea_backup_unit.py` | 打包與還原往返、排除暫存、缺 repo 偵測、拒絕非空目錄與路徑穿越、清除、CLI、目錄權限 |
| `apps/api/tests/test_backups.py` | 每日排程派出 Gitea 打包、失敗寫稽核與異常 |
| 既有測試的調整 | 規則 16 條、白名單 5 個、medium 也有平台內通知、Celery 路由、ADR-0008 守門測試補說明 |

驗證結果（本機；CI 結果見 PR）：

| 檢查 | 結果 |
|---|---|
| `make lint`（ruff check、ruff format --check、mypy 三組） | 見 PR |
| `make test`（全新資料庫、`REQUIRE_SERVICES=1`） | 見 PR |
| `alembic heads`／`alembic check`／降級再升級 | 見 PR |
| 前端 `pnpm -r typecheck`、`pnpm lint`、`pnpm test`、web build | 見 PR |
| `scripts/check-compose.sh`、`check-docs-alignment.py`、`check-doc-links.py`、markdownlint、Semgrep | 見 PR |

## 11. owner 要在真環境做的事（NEEDS_VERIFY）

1. 用新版 image 起完整 compose（prod 組合），確認 `gitea-backup-worker` healthy，跑 `make backup-gitea-now`、`make restore-gitea-drill`，把報告附到第 7 節。
2. 觀察期：發布一個正常版本，確認 `deployment_observations` 期滿 `passed`；照 5.2 發布一個上線後才壞的版本，確認自動回復與通知。
3. 照 5.1、5.3 做另外兩種故障演練，填第 5 節的表。
4. 維運設定指定 Teams 與 Email 連線，用一筆 critical 異常（例如在測試主機停掉 Redis 一分鐘）確認兩個管道都收到。
5. 災難復原演練（測試主機做主機全毀），填第 8 節與 OPERATIONS〈演練紀錄表〉，核定 RTO。
6. 專用測試主機 100 人 × 10 分鐘壓測，填第 6 節。
7. #142：sandbox base image 重建、amd64 sandbox-security、Trivy DB 在容器內更新、真建置的三項掃描。
8. n8n 的 owner 驗證（`integrations/n8n/README.md`）。
9. 內部試行兩週，填第 9 節，最後依 go／no-go 判斷表簽核。

## 12. 已知限制與後續

- **registry 備份是整個 volume**（#159）：每份約等於 `registry-data` 的大小，image 多了以後要注意備份位置的容量（`REGISTRY_BACKUP_KEEP`）與打包時間（`BACKUP_TIMEOUT_SECONDS`）。
- **觀察期的檢查在 `agents` 佇列**：AI 任務很多時，這一輪可能延後（過期的一輪會被丟掉，`expires`＝間隔）；若觀察期常常沒有結果，再評估獨立佇列。
- **服務探測依賴 sandbox-worker**：建置佔滿 sandbox-worker 時探測沒有結果（算「不明」），觀察期在這段時間等於只看 runtime。
- **白名單動作要等結果**：人工按 `restart_code_service`／`restore_test_environment` 時 API 最多等 120 秒才回應。
- **Gitea 打包期間的 push**：repo 直接打包，備份期間的 push 可能只有一部分（下一次備份會完整）；要零誤差就在維護時段停 Gitea 後 `make backup-gitea-now`。
- **前端沒有顯示觀察期狀態**：目前看部署紀錄、稽核與資料表；應用「發布」分頁顯示觀察中／結果可另開票。
- **#60 以外的 #43 user story**：應用異常時顯示「系統維護中」（#18）、Project Owner 看自己應用的異常（#17）不在本票範圍，沒有做。
