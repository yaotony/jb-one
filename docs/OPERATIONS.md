# 維運手冊

平台上線後的日常維運：備份與還原。之後的票會再補上 runbook、災難復原手冊、壓力測試與上線檢查清單（母單 #43）。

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
