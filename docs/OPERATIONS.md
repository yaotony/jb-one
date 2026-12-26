# 維運手冊

平台上線後的日常維運：備份與還原、異常紀錄與告警、Maintenance Agent、維運報告。之後的票會再補上 runbook、災難復原手冊、壓力測試與上線檢查清單（母單 #43）。

## 備份與還原

平台資料庫（PostgreSQL，含所有平台資料表）每天自動備份一次，保留天數可設，到期自動清除；每次備份成功或失敗都記錄在 `backup_runs`，可以在「備份」API 與 Dashboard 的「最近一次備份」看到。另有一支還原演練腳本，證明備份「真的能還原」。

### 運作方式

```mermaid
flowchart LR
    beat["ops-worker 內嵌 beat<br/>每日 BACKUP_SCHEDULE"] -->|jb_one.backup.scheduled| q[(Redis 佇列 ops)]
    api["POST /api/v1/ops/backups/run<br/>（IT Admin 手動）"] -->|jb_one.backup.run| q
    q --> ow["ops-worker<br/>pg_dump 18"]
    ow -->|讀取| pg[(平台 PostgreSQL)]
    ow -->|寫入 .dump＋manifest| vol[(volume backups<br/>/data/backups)]
    ow -->|狀態、大小、錯誤| runs[(backup_runs)]
    ow -->|失敗才寫| audit[(audit_logs<br/>ops.backup.failed)]
```

- **ops-worker**（compose 服務）：Celery worker＋內嵌 beat，只消費 `ops` 佇列，是唯一掛載備份 volume `backups` 的服務。beat 內嵌在這裡，**只能跑一個實例**（不要 `--scale`，否則會重複排程）。執行 Agent 任務的 `worker` 不受影響。
- **備份內容**：`pg_dump --format=custom` 整個平台資料庫（所有 schema）。檔名 `jb-one-platform-<UTC 時間>.dump`，先寫成 `.partial`，成功後才改名，失敗或逾時不會留下看起來完整的檔案。
- **manifest**：同目錄的 `<備份檔>.manifest.json`，記錄備份當下每張表的筆數（與 pg_dump 用同一個 snapshot，數字完全對得上），還原演練以它為比對基準。
- **紀錄**：每次一筆 `backup_runs`（`queued`→`running`→`succeeded`／`failed`）。失敗另外寫稽核 `ops.backup.failed`（操作者為系統）；成功只寫 `backup_runs`。手動觸發另寫稽核 `ops.backup.requested`（操作者為觸發的人）。
- **保留天數**：每次**備份成功後**刪除超過 `BACKUP_RETENTION_DAYS` 的備份檔（依檔案修改時間），剛產生的那份永遠保留。備份失敗時不清除，連續失敗也不會把僅存的好備份刪光。`backup_runs` 紀錄不刪除，所以舊紀錄的 `location` 可能指向已清除的檔案。
- **進行中與中斷**：同一時間只會有一個備份；已有 queued／running 的紀錄時，排程這次略過、手動觸發回 409。排隊或執行超過 `BACKUP_TIMEOUT_SECONDS` 仍未結束的紀錄（例如 ops-worker 重啟）在下一次備份時改成 failed（「視為中斷」）並寫稽核。
- **密碼**：連線密碼只經環境變數 `PGPASSWORD` 傳給 pg_dump，不出現在指令列、日誌、錯誤訊息或稽核。

### 設定值

都在 `.env`（範本 `.env.example`），compose 轉給 api、worker、ops-worker：

| 變數 | 預設 | 說明 |
|---|---|---|
| `BACKUP_ENABLED` | `true` | 是否啟用每日排程（`false` 時仍可手動觸發） |
| `BACKUP_SCHEDULE` | `02:30` | 每日備份時間 `HH:MM`（24 小時制） |
| `BACKUP_TIMEZONE` | `Asia/Taipei` | 排程時間的時區（IANA 名稱；設為 Celery 的 `timezone`） |
| `BACKUP_RETENTION_DAYS` | `14` | 備份檔保留天數（1～3650） |
| `BACKUP_TIMEOUT_SECONDS` | `3600` | 單次 pg_dump 的時間上限（60～86400）；也是判斷「中斷」的門檻 |
| `BACKUP_DIR` | `/data/backups` | 備份目錄；compose 固定掛 volume `backups`，不從 `.env` 讀 |

設定格式錯誤（例如 `BACKUP_SCHEDULE=25:00`）時 api、worker、ops-worker 啟動失敗，錯誤訊息只列變數名稱。

**正式環境建議**：volume `backups` 和資料庫在同一台主機，主機全毀時備份也一起不見。上線前把它改成掛到另一顆磁碟或 NAS（在 `docker-compose.prod.yml` 覆寫 `volumes.backups` 為 bind mount 或 NFS volume），或另外排程把 `/data/backups` 同步到異地。磁碟空間約需「單份備份大小 ×（保留天數＋1）」。

### 查看狀態

- **Dashboard**：有 `ops.backups.read` 的人（System Admin、IT Admin、Auditor）在「最近一次備份」看到最後結束的那次備份的狀態、時間、大小；還沒有任何結束的備份時不顯示。
- **API**：`GET /api/v1/ops/backups`（分頁，`status`、`kind` 篩選），欄位見 `docs/API_SPEC.md`〈資料庫備份〉。
- **日誌**：`docker compose logs ops-worker`，事件 `backup_succeeded`、`backup_failed`、`backup_pruned`、`backup_marked_stale`。
- **檔案**：`docker compose exec ops-worker ls -l /data/backups`。

### 手動備份

| 方式 | 指令 | 說明 |
|---|---|---|
| API | `POST /api/v1/ops/backups/run`（需 `ops.backups.manage`） | 建 queued 紀錄交給 ops-worker，立即回 202；結果看 `GET /ops/backups` |
| 主機 | `make backup-now` | 在 ops-worker container 同步執行一次（不經佇列，ops-worker 沒在跑也能用），寫 `backup_runs`（trigger=manual） |

### 還原演練

證明最近一次備份可以還原。用 compose profile `restore-drill` 啟一個臨時 PostgreSQL（`restore-db`，不對主機開 port），還原後比對資料表數與每表筆數，輸出 Markdown 報告，結束時刪除臨時資料庫與它的 volume，**完全不碰正式資料庫**。

```bash
make restore-drill                                    # 最近一次備份；報告存到 restore-drill-reports/
./infrastructure/deployment/restore-drill.sh --file jb-one-platform-20261225T023000Z.dump   # 指定備份

# 正式環境（固定版本 image）
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml" ./infrastructure/deployment/restore-drill.sh
```

- 結束碼：`0` 全部一致；`1` 有資料表缺少、多出或筆數不一致；`2` 無法執行（找不到備份、沒有 manifest、還原目標不是空的、pg_restore 失敗）。
- 報告內容：備份檔與大小、備份時間與 PostgreSQL 版本、還原耗時、資料表數與總筆數（備份／還原後）、每張表的比對結果。
- 建議每月（以及每次升級 PostgreSQL 或改備份設定後）跑一次，報告留存作為演練紀錄。
- CI 的 `restore-drill` job 在每個 PR 以 seed 的最小資料集跑一次完整流程（build image → migrate → seed → 備份 → 還原演練）。

### 正式還原（災難發生時）

還原會覆蓋資料庫，務必先確認要還原的備份、並通知使用者停機。以下以開發組合示範，正式環境把 `docker compose` 換成 `docker compose -f docker-compose.yml -f docker-compose.prod.yml`。

1. **選備份並先演練**：`docker compose exec ops-worker ls -l /data/backups` 找到要用的檔案，先跑 `./infrastructure/deployment/restore-drill.sh --file <檔名>`，結果必須是「通過」。
2. **停止寫入**：`docker compose stop web api worker ops-worker`（PostgreSQL 保持運作）。
3. **保留現況**（可選，但強烈建議）：`make backup-now`（一次性 container，不需要 ops-worker 在跑）留一份還原前的備份。
4. **重建資料庫**（在 postgres container 內執行，`POSTGRES_USER`、`POSTGRES_DB` 取自 container 的環境變數）：
   ```bash
   docker compose exec postgres sh -c \
     'psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE \"$POSTGRES_DB\" WITH (FORCE);" -c "CREATE DATABASE \"$POSTGRES_DB\";"'
   ```
5. **還原**：備份檔在 volume `backups` 裡，用 ops-worker 的 image（內含 pg_restore 18）執行：
   ```bash
   docker compose run --rm --no-deps ops-worker sh -c \
     'pg_restore --no-owner --no-privileges --exit-on-error \
        --dbname="$(echo "$DATABASE_URL" | sed "s/+asyncpg//")" /data/backups/<檔名>'
   ```
6. **驗證**：`docker compose run --rm api alembic -c /srv/database/alembic.ini current` 應為備份當時的版本；若映像比備份新，再跑 `make migrate`。抽查幾張表的筆數與 manifest（`<備份檔>.manifest.json`）一致。
7. **恢復服務**：`docker compose up -d`，確認 `/health/ready` 正常、可以登入、Dashboard 數字合理。
8. **記錄**：在稽核或維運紀錄寫下還原的備份檔、原因、執行人與時間。

### 常見問題

**備份失敗，錯誤是 `pg_dump 失敗（結束碼 1）：... server version mismatch`**
pg_dump 版本必須不低於資料庫。image 內建 PostgreSQL 18 client（`apps/api/Dockerfile` 的 `PG_CLIENT_MAJOR`）；PostgreSQL 升級大版本時要一起改。

**Dashboard 一直沒有「最近一次備份」**
確認 ops-worker 有在跑（`docker compose ps ops-worker`）且是 healthy；`BACKUP_ENABLED=false` 時只有手動觸發。也可以先 `make backup-now` 產生第一筆。

**手動觸發回 409**
已有進行中的備份（或排隊中但 ops-worker 沒在跑）。等它結束；如果是 ops-worker 沒啟動造成的 queued，超過 `BACKUP_TIMEOUT_SECONDS` 後下一次備份會把它改成 failed。

**磁碟快滿**
調小 `BACKUP_RETENTION_DAYS`，下一次成功備份後會清掉超過天數的檔案；或把 volume `backups` 移到較大的磁碟。

## 異常紀錄與告警

每一個告警都變成一筆可以追蹤到關閉的「異常紀錄」（#48）。來源有兩種，最後都走同一個建立／合併邏輯：

| 來源 | 規則 | 誰偵測 |
|---|---|---|
| Prometheus → Alertmanager → 平台 webhook | 服務不健康、API 5xx 比例、API P95、佇列積壓、慢查詢、連線數、磁碟、AI 成本異常；監控元件自己的 `JbOneMonitoringTargetDown` | Prometheus 依 ops-worker 產生的規則檔評估 |
| 平台內部事件 | Agent 任務卡住（同一階段執行超過逾時 × 2）、同一個 Agent 連續失敗 3 次、AI Gateway 熔斷、備份失敗 | worker（runner 階段失敗後、ops-worker 每 60 秒掃描、備份服務） |

### 運作方式

- **合併**：同一條規則、同一個目標（例如同一個佇列、同一個掛載點、同一個 Agent）在異常還沒關閉前再次觸發，合併到同一筆並把「次數」加一；Alertmanager 對同一次觸發的重複通知只更新「最近一次」時間。異常關閉（已解決或誤報）後再觸發，開新的一筆。
- **恢復不等於關閉**：Alertmanager 回報告警恢復時，平台只標記「來源已恢復」並寫進時間軸，**異常紀錄要人確認後關閉**。
- **狀態**：`open`（新）→ `acknowledged`（已確認，自動指派給確認的人）→ `waiting_human`（人工處理中）→ `resolved`（已解決）。`diagnosing`（Maintenance Agent 診斷中）、`auto_fixing`（白名單動作執行中）見下方〈Maintenance Agent 與自動修復〉。任何狀態都可以標成 `false_positive`（誤報）。不合法的轉換 API 回 409。
- **通知**：critical、high 的異常**建立**時，平台內通知寄給所有 System Admin、IT Admin（有 `ops.incidents.manage` 的人），`GET /api/v1/notifications` 讀取。Teams、Email 在 Phase 6。medium、low 只記錄。
- **時間軸**：建立、合併、恢復、狀態轉換、指派、備註、通知或靜音都寫一筆事件（`GET /api/v1/ops/incidents/{id}/events`），並即時推到 SSE（`GET /api/v1/ops/incidents/events`）。

### 日常處理

| 動作 | API（需 `ops.incidents.manage`） |
|---|---|
| 看未關閉的異常 | `GET /api/v1/ops/incidents?open_only=true`（可加 `severity`、`service`、`application_id`、`from`、`to`） |
| 確認（我來看） | `POST /api/v1/ops/incidents/{id}/acknowledge` |
| 轉人工處理 | `POST /api/v1/ops/incidents/{id}/escalate` |
| 留備註 | `POST /api/v1/ops/incidents/{id}/notes`，`{"note": "..."}` |
| 改負責人 | `POST /api/v1/ops/incidents/{id}/assign`，`{"assignee_id": "..."}` |
| 已解決 | `POST /api/v1/ops/incidents/{id}/resolve`（要先確認並轉人工處理） |
| 誤報 | `POST /api/v1/ops/incidents/{id}/false-positive`，誤報多的規則請調整閾值 |

系統監控頁的彙總（服務健康、24 小時 5xx 比例與 P95、佇列、AI Gateway、磁碟、最近一次備份、未關閉異常數）：`GET /api/v1/ops/overview`（需 `ops.overview.read`，Auditor 也有）。

### 調整告警規則與靜音

- **閾值、嚴重度**：`GET /api/v1/ops/alert-rules` 看目前的值與可調範圍；`PATCH /api/v1/ops/alert-rules/{code}`，例如 `{"thresholds": {"ratio_percent": 5}}`（需 `ops.rules.manage`）。超出範圍回 422。
- **啟用／停用**：`POST /api/v1/ops/alert-rules/{code}/enable`、`/disable`。停用後 Prometheus 不再評估、內部事件不再建立異常（已有的異常不受影響）。
- **生效方式**：Prometheus 規則改了之後，API 立刻交給 ops-worker 重新產生規則檔（volume `prometheus-rules`，Prometheus 讀 `/etc/prometheus-generated/jb-one-alert-rules.yml`）並呼叫 Prometheus reload。佇列不可用或 Prometheus 沒開時，ops-worker 每 `OPS_RULES_SYNC_INTERVAL_SECONDS` 的定期同步會補上（reload 失敗會一直重試到成功）。內部事件規則（任務卡住、Agent 連續失敗、熔斷、備份失敗）下一次偵測就用新值。
- **靜音時段**（排程維護）：`POST /api/v1/ops/silences`，`{"rule_code": "service_unhealthy", "starts_at": "...", "ends_at": "...", "reason": "系統維護"}`。每個時段屬於一條規則、最長 31 天；期間內異常照常記錄（時間軸標「靜音中」），但不建立通知。維護涉及多條規則時各建一筆。提前結束用 `DELETE /api/v1/ops/silences/{id}`。

### 設定值

| 變數 | 預設 | 說明 |
|---|---|---|
| `OPS_ALERT_WEBHOOK_TOKEN` | （無；開發 override 有固定開發值） | Alertmanager 呼叫平台 webhook 的共享密鑰，至少 16 字元；**prod 必填**。api 讀環境變數、Alertmanager 由 compose config `alert_webhook_token` 掛成檔案，兩邊同一個值 |
| `OPS_PROMETHEUS_URL` | `http://prometheus:9090` | 系統監控彙總查詢、規則 reload |
| `OPS_ALERTMANAGER_URL` | `http://alertmanager:9093` | 系統監控彙總（觸發中的告警數） |
| `OPS_QUERY_TIMEOUT_SECONDS` | `3` | 查 Prometheus／Alertmanager 的逾時 |
| `OPS_GRAFANA_URL` | 空 | 系統監控頁的 Grafana 連結（瀏覽器開得到的網址） |
| `OPS_RULES_FILE` | `/data/prometheus-rules/jb-one-alert-rules.yml` | 規則檔位置；compose 固定，不從 `.env` 讀 |
| `OPS_MONITOR_INTERVAL_SECONDS` | `60` | ops-worker 偵測任務卡住與熔斷的間隔 |
| `OPS_RULES_SYNC_INTERVAL_SECONDS` | `300` | ops-worker 定期重新產生規則檔的間隔 |

輪替 webhook 密鑰：改 `.env` 的 `OPS_ALERT_WEBHOOK_TOKEN` 後 `docker compose up -d api alertmanager`（重建兩個容器）；切換那幾秒的告警會被 401，Alertmanager 會重送。

### 常見問題

**告警沒有變成異常紀錄**

1. `docker compose logs api | grep alert_webhook`：看到 `alert_webhook_rejected` 表示密鑰不一致或沒設定（`reason` 會寫 `invalid_token`／`token_not_configured`）。
2. `docker compose logs alertmanager`：webhook 連不到 api（例如 api 沒啟動）時 Alertmanager 會記錄並重試。
3. 規則被停用了（`GET /api/v1/ops/alert-rules`），平台會忽略該規則的告警。

**改了閾值，Prometheus 沒生效**

- `docker compose logs ops-worker | grep alert_rules`：`alert_rules_reloaded` 表示成功；`alert_rules_reload_failed` 表示 Prometheus 沒開或連不到（之後會重試）；`alert_rules_file_write_failed` 表示規則檔寫不進 volume。
- 寫不進 volume 的常見原因：volume `prometheus-rules` 是 Prometheus 先建立的（擁有者是 root，ops-worker 以 uid 10001 執行）。compose 已讓 Prometheus 在 ops-worker 之後啟動；如果是舊環境，停掉兩個服務後 `docker volume rm jb-one_prometheus-rules` 再 `make up`（規則檔會重新產生，不會遺失設定）。
- `docker compose exec prometheus cat /etc/prometheus-generated/jb-one-alert-rules.yml` 看目前的規則檔；Prometheus 介面的 Status → Rules 看實際載入的規則。

**同一個問題一直開新的異常**

指紋是「規則代碼＋目標」。告警的 `target` label 會變（例如 instance 每次重建都換 IP）時會被當成不同目標；平台產生的規則都帶固定的 `target` 樣板，自訂規則請也加上 `target` label。

## Maintenance Agent 與自動修復

A12 Maintenance Agent（#57）在 medium 以上的異常建立後自動接手診斷：只用日誌（Loki）、指標（Prometheus）、任務與執行紀錄、部署紀錄（Phase 5 前為空）判斷，把根因、證據、影響範圍、分類、信心與建議寫進異常的「診斷結論」與時間軸。建議的是白名單內的低風險動作時直接執行、驗證、回報；其他情況轉「待人工處置」並通知。白名單與每個動作的規則見 `docs/AGENTS_CATALOG.md`〈A12 Maintenance Agent〉，工具邊界見 `docs/SECURITY.md`。

### 啟用

1. A12 預設停用。到「AI Agent 中心 › Agent 管理」啟用 A12，視需要調整模型、Token 預算（預設 60,000）、逾時（預設 300 秒）。
2. 到「維運中心 › 維運設定」確認「暫停自動修復」總開關與每小時上限（預設 2 次）。想先觀察 Agent 的判斷，可以先暫停自動修復（只診斷不動手），確認建議合理再打開。
3. 停用 A12：異常紀錄、通知照常；只是沒有自動診斷與自動修復（監控不依賴 AI）。

### 流程

```
異常建立（medium 以上、A12 啟用）
  → 診斷任務（任務管理頁可篩 A12，連回異常）  異常：open → diagnosing
  → 診斷結論寫進異常
     ├─ 白名單動作可處理、總開關開：前置檢查 → 執行 → 驗證   異常：diagnosing → auto_fixing
     │     ├─ 驗證通過 → resolved
     │     └─ 驗證沒過／執行失敗 → waiting_human＋通知
     ├─ 同目標一小時內已達上限、動作停用 → 拒絕，waiting_human＋通知
     ├─ 需要看實際資料 → waiting_human＋通知（不執行任何動作）
     ├─ 建議人工處置、或自動修復已暫停 → waiting_human＋通知（診斷結論附步驟）
     └─ 逾時、Token 預算用完、取消 → 「診斷未完成」，waiting_human＋通知
```

- **觸發時機**：Alertmanager 告警建立異常後立刻排；平台內部事件（任務卡住等）由 ops-worker 每 `OPS_MONITOR_INTERVAL_SECONDS` 秒掃描時補排。只排建立不超過 `OPS_AUTO_DIAGNOSE_WINDOW_SECONDS`（預設 1 小時）、還是 `open` 的異常；人先按了「確認」的就不會自動診斷（可以手動按「重新診斷」）。A12 自己的異常（A12 連續失敗、診斷任務卡住）不自動診斷。
- **診斷任務**沿用 AI 任務的機制：與 AI 生成共用同時執行上限（`AI_MAX_CONCURRENT_TASKS`），沒有名額時留在佇列，ops-worker 下一次掃描會重新排入；取消用任務管理頁的「取消」（只有 `ai.tasks.manage`）。

### 日常處理

| 動作 | 畫面／API |
|---|---|
| 看診斷結論 | 異常詳情的「診斷結論」卡片（分類、信心、根因、證據、影響、建議處置、已執行的動作）；`GET /api/v1/ops/incidents/{id}` 的 `diagnosis` |
| 執行建議的修復 | 「執行建議的修復」；`POST /api/v1/ops/incidents/{id}/actions`，`{"action_code": "rerun_task"}`（需 `ops.incidents.manage`）。總開關暫停時人工照樣可以按，但每小時上限與動作啟用照樣適用 |
| 交人工處理 | 「交人工處理」；`POST /api/v1/ops/incidents/{id}/escalate` |
| 重新診斷（附補充資訊） | 「重新診斷」；`POST /api/v1/ops/incidents/{id}/diagnose`，`{"note": "剛換過 Redis 密碼"}` |
| 看修復紀錄 | `GET /api/v1/ops/incidents/{id}/actions`；稽核紀錄篩 `ops.remediation.` |
| 暫停自動修復、調上限 | 「維運中心 › 維運設定」；`PUT /api/v1/ops/settings`（需 `ops.settings.manage`） |

### 設定值

| 變數 | 預設 | 說明 |
|---|---|---|
| `OPS_LOKI_URL` | `http://loki:3100` | Agent 唯讀日誌查詢；監控元件沒開時 Agent 照常診斷，只是少了日誌證據 |
| `OPS_AUTO_REMEDIATION_ENABLED` | `true` | 總開關的預設值；維運設定頁改過就以資料庫（`ops_settings`）為準 |
| `OPS_REMEDIATION_HOURLY_LIMIT` | `2` | 同一目標一小時內最多修復幾次的預設值（1～20）；同上 |
| `OPS_AUTO_DIAGNOSE_WINDOW_SECONDS` | `3600` | 異常建立後多久內自動排診斷 |
| `OPS_REMEDIATION_QUEUES` | `agents,ops` | 「清除過期佇列訊息」可以處理的 Celery 佇列 |
| `OPS_TEMP_ATTACHMENT_MAX_AGE_HOURS` | `24` | 上傳後沒送出的附件超過幾小時算過期暫存檔 |

### 常見問題

**異常建立了但沒有診斷**

1. A12 是否啟用（Agent 管理頁，或 `GET /api/v1/ops/settings` 的 `maintenance_agent.status`）。
2. 嚴重度是 low，或異常已經被人「確認」過、或建立超過 `OPS_AUTO_DIAGNOSE_WINDOW_SECONDS`：手動按「重新診斷」。
3. `docker compose logs ops-worker | grep diagnosis`：`diagnosis_schedule_failed`／`diagnosis_enqueue_failed` 表示排程或佇列有問題；`docker compose logs worker | grep diagnosis` 看任務本身。

**Agent 說「需要看實際資料」**

這是刻意的保守：Agent 沒有任何能讀正式資料的工具（ADR-0004）。請依診斷結論的 `needs_data_reason` 由有權限的人查看資料後處理，再標記已解決。

**同一個問題被拒絕自動修復**

時間軸的 `action_refused` 會寫原因：總開關暫停、動作被停用、或同一目標一小時內已修復達上限。上限是防止無限重啟的煞車，請人工確認根因後再處理；確實需要時可以在維運設定頁暫時調高該動作的上限。

## 維運報告

每週一與每月 1 日，ops-worker 自動產生一份維運報告；主管在「維運中心 › 維運報告」線上閱讀或下載 PDF。IT Admin 也能手動產生指定期間的報告。

### 運作方式

- **排程**：ops-worker 的 beat 在每週一與每月 1 日的 `OPS_REPORT_SCHEDULE`（預設 `08:00`）產生「上一個完整的週（週一～週日）／月」的報告。時間與期間的切分都用 `BACKUP_TIMEZONE`（預設 `Asia/Taipei`）的當地午夜。同一期間的排程報告只會有一份（資料庫唯一索引），beat 重送或 ops-worker 重啟不會重複；手動產生每次都是一份新的，不覆蓋排程那份。
- **數字全部來自查詢**，AI 不參與計算：

| 指標 | 來源與定義 |
|---|---|
| 可用性 | `incidents` 中 `service_unhealthy` 規則的異常（不含誤報）從建立到「來源恢復／關閉／期間結束」的區間，所有服務聯集即停機時間，可用性 ＝ 1 － 停機 ÷ 期間。這是**估算**（精度取決於告警偵測間隔），不是探測結果；沒有用 Prometheus 查 `up` |
| 異常數、MTTR | 期間內建立的異常依嚴重度計數；MTTR ＝ 已解決（resolved）異常的 `resolved_at － first_seen` 平均 |
| 自動修復比例與成功率 | 期間內建立、非誤報的異常中，有 Agent 觸發且驗證通過的修復動作者的比例；成功率 ＝ 這些異常的 Agent 動作中，實際執行（succeeded／verification_failed／failed）者的成功比例，拒絕與前置檢查未過不計 |
| 誤報率 | 期間內建立的異常中標為「誤報」的比例 |
| Token 與成本 | `llm_calls`（依 Agent 拆分；缺價格的呼叫另列） |
| 容量趨勢 | 資料庫大小（`pg_database_size`，產生當下，並與上一期同類型報告比較）、附件（`attachments` 累計到期間結束）、每日任務數（`agent_tasks` 建立日）、最近 6 個月成本（`llm_calls`）、磁碟使用率（Prometheus，產生當下；查不到時顯示「暫時無法取得」） |
| 備份狀態 | 期間內結束的 `backup_runs`：成功率、最近一次與最近一次成功 |

- **Markdown 由固定模板渲染**，段落固定：關鍵指標、可用性、異常紀錄、自動修復與誤報、Token 與成本、容量趨勢、備份狀態、資料來源與說明。所有數字另存在 `ops_reports.metrics`（JSON）。
- **AI「摘要與建議」**：有開啟時，報告最前面多一段，由 AI Gateway（`agent_code` 為 `ops_report`，受每月預算與熔斷限制，記在 `llm_calls`）依統計數字撰寫；只送彙整後的數字，不送異常內文、日誌或正式資料。**預算用完、熔斷、供應商沒設定或任何錯誤都只是略過這一段**，報告其餘部分照常產生（`metrics.ai_summary.status` 為 `skipped`／`failed`，原因一併記錄）。
- **PDF**：由報告的 Markdown 即時轉出，使用純 Python 的 `reportlab`，image 不需要任何系統套件。中文預設用 PDF 內建的繁體中文字型（不內嵌，Acrobat、Chrome、Preview 等閱讀器用系統字型顯示）；要內嵌字型（例如離線列印環境）就設定 `OPS_REPORT_PDF_FONT_PATH` 指向含繁體中文的 TrueType 字型檔（`.ttf`，需自行放進 image 或掛載）。

### 設定值

| 變數 | 預設 | 說明 |
|---|---|---|
| `OPS_REPORT_ENABLED` | `true` | 是否排程產生（手動產生不受影響） |
| `OPS_REPORT_SCHEDULE` | `08:00` | 排程時間 HH:MM（`BACKUP_TIMEZONE` 的當地時間） |
| `OPS_REPORT_AI_SUMMARY_ENABLED` | `true` | 是否加上 AI 摘要的預設值；`false` ＝完全不呼叫模型 |
| `OPS_REPORT_PDF_FONT_PATH` | 空 | PDF 內嵌的 TrueType 字型檔路徑 |

資料庫的 `ops_settings` 有 `report_ai_summary_enabled`（布林）這一列時以它為準，不用改環境變數、不用重啟：

```sql
INSERT INTO ops_settings (key, value) VALUES ('report_ai_summary_enabled', 'false'::jsonb)
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now();
```

手動產生時也可以只對該次傳 `ai_summary: false`。

### 日常使用

| 想做的事 | 做法 |
|---|---|
| 看報告 | 「維運中心 › 維運報告」（需 `ops.reports.read`：System Admin、IT Admin、Auditor）；`GET /api/v1/ops/reports`、`/{id}` |
| 下載 PDF | 報告頁「下載 PDF」；`GET /api/v1/ops/reports/{id}/pdf` |
| 補產生某期間 | 報告頁「手動產生」（需 `ops.reports.manage`：System Admin、IT Admin）；`POST /api/v1/ops/reports/generate`。結束日期省略時週報＝起日起 7 天、月報＝起日所在月月底；期間最長 366 天、起日不可是未來 |
| 關閉 AI 摘要 | 見上面的設定值 |

### 常見問題

**週一沒有新報告**

1. ops-worker 有沒有在跑（`docker compose ps ops-worker`；beat 內嵌在這個服務）。
2. `OPS_REPORT_ENABLED` 是否為 `true`、`OPS_REPORT_SCHEDULE` 的時間是否已過（`BACKUP_TIMEZONE` 的當地時間）。
3. `docker compose logs ops-worker | grep jb_one.ops.report`；任務回傳 `skipped` 代表該期間已有排程報告。缺的那一期用手動產生補上。

**報告沒有「摘要與建議」**

看報告的 `metrics.ai_summary`（`GET /ops/reports/{id}`）：`disabled` 是設定或該次要求關閉；`skipped` 的 `reason` 會寫原因（月預算用完、熔斷、供應商沒設定…）；`failed` 看 ops-worker／api 日誌的 `ops_report_ai_summary_failed`。

**可用性不是 100% 但服務一直都正常**

可用性是依異常紀錄估算的：該服務的 `service_unhealthy` 異常若是誤報，標為「誤報」後重新產生該期間報告即可排除；仍在處理中的異常會算到期間結束。

**磁碟使用率顯示「暫時無法取得」**

Prometheus 查不到（監控元件沒開或位址 `OPS_PROMETHEUS_URL` 不對），其餘數字不受影響。

**PDF 的中文變成方塊**

閱讀器缺少繁體中文系統字型；改用 Acrobat／Chrome，或設定 `OPS_REPORT_PDF_FONT_PATH` 內嵌字型。
