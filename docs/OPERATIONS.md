# 維運手冊

平台上線後的日常維運：[備份與還原](#備份與還原)（含[Gitea 的備份與還原演練](#gitea-的備份與還原演練)、[registry 的備份與還原演練](#registry-的備份與還原演練)、[應用正式環境的備份與還原](#應用正式環境的備份與還原)）、[應用的發布與回復](#應用的發布與回復)（含[發布後的觀察期](#發布後的觀察期)）、[異常紀錄與告警](#異常紀錄與告警)（含[通知路由](#通知路由teamsemail)）、[Maintenance Agent 與自動修復](#maintenance-agent-與自動修復)、[維運報告](#維運報告)、[效能測試](#效能測試)、[Nginx 反向代理（正式環境）](#nginx-反向代理正式環境)、[正式上線前資安複檢清單](#正式上線前資安複檢清單)、[災難復原手冊](#災難復原手冊)、[內部試行兩週檢查清單](#內部試行兩週檢查清單)、[go／no-go 判斷表](#gono-go-判斷表)、[正式上線 runbook](#正式上線-runbook)。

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

- **ops-worker**（compose 服務）：Celery worker＋內嵌 beat，只消費 `ops` 佇列，掛載備份 volume `backups`（另外只有 `gitea-backup-worker`、`registry-backup-worker` 寫各自的子目錄）。beat 內嵌在這裡，**只能跑一個實例**（不要 `--scale`，否則會重複排程）。執行 Agent 任務的 `worker` 不受影響。
- **備份內容**：`pg_dump --format=custom` 整個平台資料庫（所有 schema）。檔名 `jb-one-platform-<UTC 時間>.dump`，先寫成 `.partial`，成功後才改名，失敗或逾時不會留下看起來完整的檔案。
- **manifest**：同目錄的 `<備份檔>.manifest.json`，記錄備份當下每張表的筆數（與 pg_dump 用同一個 snapshot，數字完全對得上），還原演練以它為比對基準。
- **紀錄**：每次一筆 `backup_runs`（`queued`→`running`→`succeeded`／`failed`）。失敗另外寫稽核 `ops.backup.failed`（操作者為系統）；成功只寫 `backup_runs`。手動觸發另寫稽核 `ops.backup.requested`（操作者為觸發的人）。
- **保留天數**：每次**備份成功後**刪除超過 `BACKUP_RETENTION_DAYS` 的備份檔（依檔案修改時間），剛產生的那份永遠保留。備份失敗時不清除，連續失敗也不會把僅存的好備份刪光。`backup_runs` 紀錄不刪除，所以舊紀錄的 `location` 可能指向已清除的檔案。
- **進行中與中斷**：同一種類（`kind`）同一時間只會有一個備份（平台資料庫、Gitea、registry 各自獨立，可以同時跑）；已有 queued／running 的紀錄時，排程這次略過、手動觸發回 409。排隊或執行超過 `BACKUP_TIMEOUT_SECONDS` 仍未結束的紀錄（例如 ops-worker 重啟）在下一次備份時改成 failed（「視為中斷」）並寫稽核。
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

- **Dashboard**：有 `ops.backups.read` 的人（System Admin、IT Admin、Auditor）在「最近一次備份」看到平台資料庫（`kind=postgres`，P7-h #60 起不含 Gitea）最後結束的那次備份的狀態、時間、大小；還沒有任何結束的備份時不顯示。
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
- 報告內容：備份檔與大小、備份時間與 PostgreSQL 版本、還原耗時、還原前補建的角色、資料表數與總筆數（備份／還原後）、每張表的比對結果。
- **角色**：資料庫角色是 cluster 層級，不在備份檔裡；`--no-owner --no-privileges` 略過擁有者與 GRANT，但 Row Level Security 的 policy 仍以 `TO <角色>` 引用角色（migration 0028 的 `runtime_app_events ... TO runtime`）。演練在還原前先用 `pg_restore --schema-only -f -` 從**備份本身**列出所有 policy 引用的角色，目標沒有的建成 NOLOGIN（不給權限），所以之後新增 policy 或角色不用改腳本。
- 建議每月（以及每次升級 PostgreSQL 或改備份設定後）跑一次，報告留存作為演練紀錄。
- CI 的 `restore-drill` job 在每個 PR 以 seed 的最小資料集跑一次完整流程（build image → migrate → seed → 備份 → 還原演練）。

### Gitea 的備份與還原演練

P7-h（#60）起，Gitea（應用 repo 與它的 SQLite 資料庫、`app.ini`）也每天備份一次，跟在平台資料庫備份之後。

- **誰做**：ops-worker 的每日備份任務做完平台資料庫後，建立 `<BACKUP_DIR>/gitea/`（擁有者 uid 10001、群組 10001、setgid `2770`），把 `jb_one.backup.gitea` 派到 `gitea-backup` 佇列。Gitea rootless 以 uid 1000 執行，`git/`、`custom/`、`app.ini`、`jwt/private.pem` 等只有擁有者讀得到，ops-worker（uid 10001）讀不了，所以由 compose 服務 **`gitea-backup-worker`** 執行：api image、以 uid 1000 執行並加入群組 10001、**唯讀**掛載 `gitea-data`、`gitea-config`，只寫 `backups` 的 `gitea/` 子目錄。它是只有一個佇列、併發 1 的 Celery worker，平常閒置。
- **內容**：`<BACKUP_DIR>/gitea/jb-one-gitea-<UTC 時間>.tar.gz`（先寫 `.partial`，成功才改名）＋`<檔名>.manifest.json`（repo 清單與數量、SQLite `repository` 筆數、檔案數）。SQLite 用唯讀連線的線上備份 API 取一致的快照，不直接複製正在寫入的檔案；repo（bare git）直接打包，備份期間有人 push 時最壞是少了那次 push（下一次備份會有）。不打包會重建的 `data/tmp`、`data/queues`、`data/sessions`、`log`。
- **紀錄與保留**：每次一筆 `backup_runs`（`kind=gitea`，`details` 有 `repositories`、`db_repositories`、`files`）；失敗寫稽核 `ops.backup.failed` 並建立異常 `backup_failed`（目標 `gitea`）。保留天數與平台備份相同（`BACKUP_RETENTION_DAYS`），成功後清除更舊的 Gitea 備份。
- **關閉**：`.env` 設 `GITEA_BACKUP_ENABLED=false`（ops-worker 不再派工）。
- **檔案含什麼**：所有應用的程式碼、`app.ini`（Gitea 自己的內部金鑰）與使用者資料庫，沒有另外加密，保護等級與平台資料庫備份相同（見 [SECURITY.md](SECURITY.md)〈資料庫備份〉）。

手動與演練：

| 想做的事 | 指令 | 說明 |
|---|---|---|
| 立即打包一次 | `make backup-gitea-now` | 先在 ops-worker 建好目錄（`gitea-prepare`），再在 `gitea-backup-worker` 同步執行（寫 `backup_runs`，trigger=manual）；結束碼 0 成功、1 失敗、3 已有備份在跑 |
| 還原演練 | `make restore-gitea-drill`（＝`./infrastructure/deployment/restore-gitea-drill.sh [--file <檔名>]`） | 用 profile `restore-drill` 建兩個臨時 volume（擁有者 uid 1000）、把最近一次 Gitea 備份解進去，比對 repo 數與 SQLite `repository` 筆數（基準是 manifest）與 `PRAGMA integrity_check`，再用這兩個 volume 啟一個臨時 Gitea（`restore-gitea`，不對主機開 port）確認開得起來、讀得到使用者；結束時刪除臨時 Gitea 與 volume。報告在 `restore-drill-reports/restore-gitea-drill-*.md` |

- 演練的解壓縮拒絕絕對路徑、`..`、連結與裝置檔，目標目錄不是空的就拒絕（不會蓋掉真的 Gitea）。結束碼：`0` 通過；`1` repo 數或筆數不一致、或臨時 Gitea 起不來；`2` 無法執行（找不到備份、沒有 manifest）。
- 正式環境：`COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml" ./infrastructure/deployment/restore-gitea-drill.sh`。
- 真的要把 Gitea 救回來（不是演練）見〈災難復原手冊〉的「只還原 Gitea」。
- **本機實測**（2026-12-28，P7-h #60，`gitea/gitea:28.5.0-rootless`）：對**執行中**的 Gitea（1 位使用者、2 個 repo）以 uid 1000 唯讀打包，0.8 秒、66 KB、80 個檔案，manifest 的 repo 數與 SQLite 筆數都是 2；解到兩個新的 volume 後 `integrity_check` 為 `ok`，臨時 Gitea 2 秒內通過 `/api/healthz`，用原帳號經 API 列出 2 個 repo、讀得到 `README.md`。當時用的是本機既有的 api image 掛上新的 `gitea.py` 逐步執行；`restore-gitea-drill.sh` 整支腳本與 `gitea-backup-worker` 服務要等新版 image 建好後在正式主機跑一次（`NEEDS_VERIFY`）。

### registry 的備份與還原演練

#159 起，內部 registry（程式碼服務的正式 image，volume `registry-data`）也每天備份一次，跟在平台資料庫備份之後。`app_versions` 以 digest 鎖定 image，重新建置的 digest 不同，所以 image 遺失後只能靠備份補回。

- **誰做**：ops-worker 的每日備份任務建立 `<BACKUP_DIR>/registry/`（擁有者 uid 10001、群組 10001、setgid `2770`），把 `jb_one.backup.registry` 派到 `registry-backup` 佇列，由 compose 服務 **`registry-backup-worker`** 執行：api image、**唯讀**掛載 `registry-data`、只寫 `backups` 的 `registry/` 子目錄。它以 uid 0（`registry-data` 的擁有者，registry 的 image 以 root 執行）、群組 10001 執行，但 `cap_drop: ALL`、唯讀根檔案系統。
- **內容**：`<BACKUP_DIR>/registry/jb-one-registry-<UTC 時間>.tar`（整個儲存區的 `repositories` 與 `blobs`，image layer 本身已壓縮所以不再 gzip；不含上傳中的 `_uploads`；先寫 `.partial`，成功才改名）＋`<檔名>.manifest.json`（打包前 `app_versions` 引用的 `repository@digest`、打包時就不存在的 `missing`、看不懂的引用 `unparsed`）。link 檔先打包、blob 後打包，備份期間有人 push 不會留下指向不存在 blob 的 link。
- **紀錄與保留**：每次一筆 `backup_runs`（`kind=registry`，`details` 有 `references`、`missing`、`unparsed`、`files`）；失敗寫稽核 `ops.backup.failed` 並建立異常 `backup_failed`（目標 `registry`）。保留最近 `REGISTRY_BACKUP_KEEP` 份（預設 7）。**`missing` 不是 0 代表 registry 裡已經少了被引用的 image**（備份仍記成功，還原演練會不通過；日誌事件 `registry_backup_references_incomplete`）。
- **磁碟**：每份約等於 `registry-data` 的大小，整個備份位置約需「`registry-data` 大小 ×（`REGISTRY_BACKUP_KEEP`＋1）」。超過 `BACKUP_TIMEOUT_SECONDS` 會中止並記失敗。
- **關閉**：`.env` 設 `REGISTRY_BACKUP_ENABLED=false`。

| 想做的事 | 指令 | 說明 |
|---|---|---|
| 立即打包一次 | `make backup-registry-now` | 先在 ops-worker 建好目錄（`registry-prepare`），再在 `registry-backup-worker` 同步執行；結束碼 0 成功、1 失敗、3 已有備份在跑 |
| 還原演練 | `make restore-registry-drill`（＝`bash ./infrastructure/deployment/restore-registry-drill.sh [--file <檔名>]`） | 用 profile `restore-drill` 啟一個臨時 registry（`restore-registry`，不對主機開 port），把備份解到臨時 volume，對 manifest 裡的每個 digest `HEAD` manifest、再確認它引用的 config／layer blob 都在；結束時刪除臨時 registry 與 volume。報告在 `restore-drill-reports/restore-registry-drill-*.md` |

- 比對基準是 **備份當下** `app_versions` 引用的 digest（寫在 manifest），不是演練當下的資料庫：備份之後才發布的版本本來就不在這份備份裡。
- 結束碼：`0` 通過；`1` 有 image 缺少或引用看不懂；`2` 無法執行（找不到備份、沒有 manifest、目標不是空的、臨時 registry 連不上）。
- 正式環境：`COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml" bash ./infrastructure/deployment/restore-registry-drill.sh`。
- `NEEDS_VERIFY`：`registry-backup-worker` 與演練腳本尚未在真 compose 上跑過（打包、還原、驗證邏輯由 pytest 以模擬的儲存區與 registry API 測過）。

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

5. **還原**：同一個 PostgreSQL 叢集上 `runtime`、`runtime_admin` 角色都還在（只重建了資料庫）；若是還原到**全新的叢集**，要先依 migration 0010 建立 `runtime`、`runtime_admin` 角色（屬性與密碼見該 migration），否則 `event_outbox` 的 policy（`TO runtime`）會還原失敗。注意 `--no-privileges` 不會還原 GRANT：還原後 `runtime` 對平台表的權限（0010 的 SELECT、0028 的 `event_outbox` INSERT 與 `automation_flows` SELECT）要照這兩個 migration 的 `upgrade()` 重新授權（`alembic_version` 已是最新，`make migrate` 不會重跑它們）。備份檔在 volume `backups` 裡，用 ops-worker 的 image（內含 pg_restore 18）執行：

   ```bash
   docker compose run --rm --no-deps ops-worker sh -c \
     'pg_restore --no-owner --no-privileges --exit-on-error \
        --dbname="$(echo "$DATABASE_URL" | sed "s/+asyncpg//")" /data/backups/<檔名>'
   ```

6. **驗證**：`docker compose run --rm api alembic -c /srv/database/alembic.ini current` 應為備份當時的版本；若映像比備份新，再跑 `make migrate`。抽查幾張表的筆數與 manifest（`<備份檔>.manifest.json`）一致。
7. **恢復服務**：`docker compose up -d`，確認 `/health/ready` 正常、可以登入、Dashboard 數字合理。
8. **記錄**：在稽核或維運紀錄寫下還原的備份檔、原因、執行人與時間。

### 應用正式環境的備份與還原

P5-e1（#139，ADR-0020）起，**每次**部署到應用正式環境（含回復）在套用任何 DDL 之前，先對該應用的正式 schema 做一次 `pg_dump`；備份失敗就不部署（部署 `failed`、`APP_BACKUP_FAILED`，runtime 沒被呼叫、schema 完全不動）。第一次發布時 schema 還不存在，沒有資料需要備份，這一步略過（`deployments.backup_path` 為空）。這份備份和上面的平台資料庫備份是兩套：平台備份每天一次、整個資料庫；應用備份只含單一應用的正式 schema，在每次正式部署前產生，用來把單一應用救回部署前一刻。

- **位置與檔名**：`<BACKUP_DIR>/apps/<應用代碼>/<部署 id>.dump`（`BACKUP_DIR` 預設 `/data/backups`，同一個 volume `backups`，只有 ops-worker 掛載可寫），格式 `pg_dump --format=custom --schema=app_<code>`。同目錄的 `<部署 id>.dump.manifest.json` 記錄備份當下該 schema 每張表的筆數（與 pg_dump 同一個 snapshot），還原後以它比對。`deployments.backup_path` 存這個路徑；`GET /deployments/{id}` 與稽核 `application.production_deployed` 都看得到。
- **誰做**：agents worker 的正式部署流程派工到 `ops` 佇列的 `jb_one.backup.app_schema`（`AppBackupStep`），由 ops-worker 執行並輪詢到完成；等待上限 `APP_BACKUP_TIMEOUT_SECONDS`。
- **保留份數**：每個應用保留最近 `APP_BACKUP_KEEP` 份，每次備份成功後刪除更舊的（連同 manifest）。清除只看檔名是 `<uuid>.dump` 的檔案，不會動到平台備份（`jb-one-platform-*.dump`）。
- **磁碟空間**：約需「單份備份大小 × `APP_BACKUP_KEEP` × 應用數」；大應用的備份會拉長部署時間（上限 `APP_BACKUP_TIMEOUT_SECONDS`）。備份檔含該應用的**完整正式業務資料且沒有加密**，主機與備份磁碟的存取權限要和資料庫同等級；跟平台備份一樣，建議把 volume `backups` 放到另一顆磁碟或同步到異地。

設定值（`.env`，compose 轉給 worker；ops-worker 用既有的 `DATABASE_URL`、`BACKUP_DIR`、`BACKUP_TIMEOUT_SECONDS`、`REDIS_URL`）：

| 變數 | 預設 | 說明 |
|---|---|---|
| `APP_BACKUP_KEEP` | `10` | 每個應用保留最近幾份備份 |
| `APP_BACKUP_TIMEOUT_SECONDS` | `1800` | worker 等 ops-worker 完成一次應用備份的上限（秒） |
| `PROD_HEALTH_CHECK_RETRIES` | `3` | 正式部署的健康檢查（runtime 應用健康與每個服務）重試次數 |
| `PROD_HEALTH_CHECK_TIMEOUT_SECONDS` | `60` | 每次健康檢查的時限（秒） |

**什麼時候需要還原**：正式環境的回復（版本切回舊版、部署當下的自動回復）**只切版本指標與程式碼服務的 image、不還原資料**（因為正式環境從不 DROP，舊版本讀得到它需要的欄位），所以一般的發布失敗不需要用到備份。備份檔是給資料被誤刪、被錯誤程式寫壞、或 schema 損毀這類災難用的，**平台不會自動還原**，由維運人工執行下列步驟。

#### 人工還原步驟（單一應用的正式 schema）

以下以 `<code>` 代表應用代碼，開發組合示範；正式環境把 `docker compose` 換成 `docker compose -f docker-compose.yml -f docker-compose.prod.yml`。還原會**覆蓋**該應用目前的正式資料，備份時間點之後使用者輸入的資料會遺失，務必先通知該應用的使用者停機。

1. **選備份**：`docker compose exec ops-worker ls -lt /data/backups/apps/<code>/` 列出備份；每份對應一次部署（`GET /applications/{id}/deployments` 的 `backup_path`），內容是**那次部署開始前**的狀態。看 manifest 的表筆數確認是你要的時間點。
2. **先在臨時資料庫驗證**（強烈建議）：建一個拋棄式資料庫，用同一份備份還原並比對 manifest 的筆數，確認備份檔可用、資料是你要的：

   ```bash
   docker compose run --rm --no-deps ops-worker sh -c '
     base="$(echo "$DATABASE_URL" | sed "s/+asyncpg//")"
     admin="$(echo "$base" | sed "s#/[^/]*$#/postgres#")"
     psql "$admin" -c "CREATE DATABASE restore_check_<code>"
     tmp="$(echo "$base" | sed "s#/[^/]*$#/restore_check_<code>#")"
     pg_restore --no-owner --no-privileges --exit-on-error --dbname="$tmp" /data/backups/apps/<code>/<部署 id>.dump
     psql "$tmp" -c "SELECT count(*) FROM app_<code>.<某張表>"
     psql "$admin" -c "DROP DATABASE restore_check_<code>"'
   ```

3. **停止寫入**：停掉會寫這個應用正式資料的程序。`docker compose stop runtime worker`（runtime 停止後正式與測試環境的請求都會停；worker 停止避免同時有正式部署），並停掉該應用的正式程式碼服務容器：`docker ps --filter label=jb-one.environment=production --filter name=jb-one-svc-prod` 找出後 `docker stop`。
4. **保留現況**（強烈建議）：先把目前的 schema 另存一份，還原錯了還能回來：

   ```bash
   docker compose run --rm --no-deps ops-worker sh -c \
     'pg_dump --format=custom --schema=app_<code> \
        --file=/data/backups/apps/<code>/before-restore-$(date -u +%Y%m%dT%H%M%SZ).dump.keep \
        "$(echo "$DATABASE_URL" | sed "s/+asyncpg//")"'
   ```

   （副檔名不是 `.dump`，所以不會被自動清除）。
5. **還原**：先刪掉目前的正式 schema，再從備份整份重建（備份檔含 `CREATE SCHEMA`、擁有者、請求角色的權限與預設權限，以及所有表與資料）。用平台擁有者帳號（`POSTGRES_USER`）執行，**不要加 `--no-owner`／`--no-privileges`**：

   ```bash
   docker compose run --rm --no-deps ops-worker sh -c '
     url="$(echo "$DATABASE_URL" | sed "s/+asyncpg//")"
     psql "$url" -v ON_ERROR_STOP=1 -c "DROP SCHEMA app_<code> CASCADE" &&
     pg_restore --exit-on-error --dbname="$url" /data/backups/apps/<code>/<部署 id>.dump'
   ```

   不用 `pg_restore --clean`：它只會刪掉備份裡有的物件，**備份之後那次部署新增的表會留下來**，而還原後的 `schema_meta` 不記得它們，下一次部署會因為重複建立而失敗。先 `DROP SCHEMA … CASCADE` 才會完整回到備份當下（已在 PostgreSQL 18 實測：擁有者、請求角色的 DML 權限、`schema_meta` 只讀、預設權限都會還原，之後新增的表會消失）。資料庫角色（`app_<code>_owner`、`app_<code>`）是 cluster 層級，**不在備份檔裡**；同一個資料庫叢集上它們還在。若是還原到全新的叢集，要先照 ADR-0020 的定義建立兩個角色（NOLOGIN NOINHERIT，擁有者 GRANT 給 `runtime_admin`、請求角色 GRANT 給 `runtime`，皆 `WITH SET`）。
6. **對齊版本指標與 `schema_meta`**：還原後 `app_<code>.schema_meta` 回到備份時間點，**最新一列的 `app_version_id` 就是 schema 目前實際對應的版本**，`applications.current_version_id` 必須和它一致，否則 runtime 會用新版 DSL 讀舊 schema：

   ```sql
   SELECT app_version_id, version FROM app_<code>.schema_meta ORDER BY id DESC LIMIT 1;
   UPDATE applications SET current_version_id = '<上面查到的 app_version_id>' WHERE code = '<code>';
   ```

   之後要再往前部署新版時照常走正式部署流程（會重新備份、重新套用新增的欄位與表）。
7. **驗證**：以請求角色確認權限（`docker compose exec postgres psql -U "$POSTGRES_USER" -c "SET ROLE app_<code>; SELECT count(*) FROM app_<code>.schema_meta"` 應成功，`CREATE TABLE app_<code>.x(i int)` 應被拒）；抽查幾張表的筆數與 manifest 一致。
8. **恢復服務並讓快取失效**：`docker compose start runtime worker`、啟動該應用的正式程式碼服務容器（或對目前版本重新部署一次）。runtime 的應用快取（`RUNTIME_APP_CACHE_TTL_SECONDS`，預設 300 秒）重啟 runtime 就會清空，不重啟要等 TTL 過期；確認 `GET /runtime/internal/apps/<code>/health?environment=production` 的 `status` 是 `ok`、`schema_version_id` 與 `current_version_id` 一致，且可以用正式環境的畫面登入操作。
9. **記錄**：在維運紀錄寫下還原的備份檔、原因、資料遺失的時間範圍、執行人與時間。

### 常見問題

**備份失敗，錯誤是 `pg_dump 失敗（結束碼 1）：... server version mismatch`**
pg_dump 版本必須不低於資料庫。image 內建 PostgreSQL 18 client（`apps/api/Dockerfile` 的 `PG_CLIENT_MAJOR`）；PostgreSQL 升級大版本時要一起改。

**Dashboard 一直沒有「最近一次備份」**
確認 ops-worker 有在跑（`docker compose ps ops-worker`）且是 healthy；`BACKUP_ENABLED=false` 時只有手動觸發。也可以先 `make backup-now` 產生第一筆。

**手動觸發回 409**
已有進行中的備份（或排隊中但 ops-worker 沒在跑）。等它結束；如果是 ops-worker 沒啟動造成的 queued，超過 `BACKUP_TIMEOUT_SECONDS` 後下一次備份會把它改成 failed。

**磁碟快滿**
調小 `BACKUP_RETENTION_DAYS`，下一次成功備份後會清掉超過天數的檔案；或把 volume `backups` 移到較大的磁碟。

## 應用的發布與回復

P5-e2（#77，ADR-0008）起，把應用版本放上正式環境一律走「發布申請 → 核准 → 部署」。規則（核准矩陣、閘門、狀態機、三種回復）見 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)；這裡只寫維運人員日常會碰到的操作。正式部署前的備份與人工還原見上一節〈應用正式環境的備份與還原〉。

### 核准發布

1. 申請者在應用總覽按「申請發布」（先要有已部署到測試環境的版本），對話框會顯示變更類型、需要誰核准、每一項閘門的結果；有閘門沒通過時不能送出，畫面會列出原因。
2. 頁首的通知鈴鐺收到申請後，到側邊欄「發布核准」（`/applications/releases`）：「待我核准」分頁只列輪到自己的申請，「全部」分頁看所有看得到的申請。點進申請明細可看閘門結果、掃描與 QA 摘要、版本比較（`versions/compare`），然後核准或退回（退回必填意見）。
3. `dsl_only`（只改 DSL）由 Project owner 核准後直接部署；`code`（程式碼服務有變）與 `destructive`（DSL 拿掉實體、欄位或選項）在 owner 核准後，還要**另一位**有 `releases.approve.admin` 的 IT Admin 核准（不能是申請者，也不能是 owner 階段的核准者）。通知鈴鐺會通知所有 IT Admin，維運上要保持至少兩位 IT Admin。
4. 部署結果看申請明細的狀態（`deployed`／`failed`）與應用「發布」分頁的正式環境部署紀錄；失敗時 `error_code`／`error_message` 是原因，部署日誌看 `GET /deployments/{id}`。

### 手動回復正式環境

正式環境出問題（例如新版本上線後才發現行為錯誤）時，Project owner 或 IT Admin 可以把正式環境切回曾經部署成功過的版本：

1. 到應用明細的「發布」分頁，在「可回復的版本」對目標版本按「回復到這個版本」。
2. 畫面先顯示回復預覽：資料結構會保留哪些欄位、程式碼服務的 image 差異。顯示「不能回復到這個版本」（資料結構與目前不相容）時不能繼續，要改走發布新版本。
3. 填寫回復原因（必填）並確認。回復是非同步的（202）：worker 先備份、再 dry-run、再切換版本指標與服務，完成後原本 `deployed` 的申請變成 `rolled_back`，Project owner 與 IT Admin 收到通知。結果看應用「發布」分頁的部署紀錄（`triggered_by` 是 `user`、有回復原因）。
4. 回復**不還原資料**：資料被誤刪或寫壞要依〈應用正式環境的備份與還原〉人工還原。

### 發布後的觀察期

P7-h（#60，ADR-0008）起，正式發布（不是回復）成功後進入觀察期：平台定期檢查這個應用的健康，連續失敗就**自動回復到發布前的版本**，不用等人。

- **檢查什麼**：Metadata Runtime 的應用健康（`GET /runtime/internal/apps/<code>/health?environment=production`：`status=ok`、以請求角色查詢成功、schema 是觀察中的版本），加上每個程式碼服務的 `health_path`（由 sandbox-worker 從 code-services 網路探測）。
- **多久**：預設觀察 10 分鐘、每 60 秒一輪、連續 3 次失敗就處理。分鐘數與門檻在「維運中心 › 維運設定」的「發布觀察期」改（`ops_settings.observation`；分鐘數設 0＝不觀察），新的值從下一次發布開始生效。
- **處理方式**：

  | 情況 | 結果 |
  |---|---|
  | 期滿都沒有連續失敗達門檻 | `passed` |
  | 連續失敗達門檻，版本 `rollback_safe=true`、有上一版 | 呼叫 `rollback_production` 回到上一版：部署紀錄 `triggered_by=maintenance`、`rollback_reason` 以 `observation：` 開頭；原本 `deployed` 的申請改 `rolled_back`；Project owner 與 IT Admin 收到「正式環境觀察期自動回復完成」通知 → `rolled_back` |
  | 回復本身失敗 | `rollback_failed`，另開 critical 異常 `app_observation_failed` 並通知 |
  | 版本 `rollback_safe=false`（申請時算出 `destructive`，DSL 拿掉了實體、欄位或選項）或第一次發布（沒有上一版） | **不回復**，開 critical 異常 `app_observation_failed`，通知 Project owner 與 IT Admin，由人判斷要手動回復還是修正後再發布 → `alerted` |
  | 觀察期間正式版本被其他發布或手動回復改變，或準備回復時已有其他正式部署進行中 | `superseded`（新的發布會開始自己的觀察期） |
  | 期滿時一次有效的檢查都沒有（全部「不明」） | 延長一個觀察期長度再等；仍然沒有 → `alerted`＋critical 異常（無法確認新版本健康） |

- **不算失敗的情況**：連不上 runtime 本身（平台層故障，`service_unhealthy` 告警會處理）、sandbox-worker 忙於建置而沒回某個服務的探測結果（其他元件也沒有失敗時），這一輪算「不明」：只記錄、不累計，也不算一次有效的檢查，避免平台重啟或建置佔滿 sandbox 時把正常的發布回復掉。應用有正式部署進行中時該輪略過。
- **看結果**：應用「發布」分頁的部署紀錄（`triggered_by`、`rollback_reason`）；稽核 `application.observation_started`、`application.observation_finished`（結果、檢查與失敗次數、回復部署、異常）；資料表 `deployment_observations`（`last_check` 是最近一次檢查的摘要）；worker 日誌 `observation_tick`、`observation_finished`。
- **觀察期以外**：同一輪也檢查其他已發布的應用。同一個元件連續失敗達規則門檻（預設 3 次，規則頁可調）時建立異常：runtime 失敗 `app_unhealthy`（目標 `production/<應用代碼>`）、程式碼服務失敗 `code_service_unhealthy`（目標 `production/<應用代碼>/<服務>`）；恢復時時間軸標「來源已恢復」。A12 啟用時，`code_service_unhealthy` 會被診斷並可用白名單動作 `restart_code_service` 重啟服務（見〈Maintenance Agent 與自動修復〉）。指標 `jb_one_app_health{app, component}`（worker 的指標 server）。
- **誰執行**：ops-worker 的 beat 每 `PROD_OBSERVATION_INTERVAL_SECONDS` 秒排一次 `jb_one.observe_production` 到 `agents` 佇列，由一般 worker 執行（它有 runtime 內部介面與正式部署的設定，ops-worker 刻意沒有）；worker 很忙時過期的一輪會被丟掉（`expires`＝間隔）。同一時間只有一輪（Redis 鎖 `jb-one:observation:lock`）。

### 設定

| 變數 | 預設 | 說明 |
|---|---|---|
| `PROD_OBSERVATION_MINUTES`、`PROD_OBSERVATION_FAILURE_THRESHOLD` | `10`、`3` | 觀察期分鐘數（0＝不觀察）與連續失敗門檻的預設值；維運設定頁改過就以資料庫為準（P7-h #60） |
| `PROD_OBSERVATION_INTERVAL_SECONDS` | `60` | 觀察期與應用健康檢查的間隔（10～3600 秒）；beat 讀，改了要重啟 ops-worker |
| `RELEASE_REQUIRE_QA_PASSED` | `true` | `true` 時，版本的 `qa_status` 必須是 `passed` 才能申請與最後核准（P5-b1 #75 起預設開啟）。QA 沒過或環境錯誤時，在應用的「測試」分頁看失敗的案例與日誌、修正後「重新執行 QA」。只有緊急情況才改成 `false`（QA 不擋發布），改完要重啟 api（申請與核准都在 api 檢查） |

### 常見問題

**申請一直停在 `deploying`**
通常是版本需要的**正式環境**應用憑證還沒設定：部署停在 `waiting_secrets`（申請保持 `deploying`，不會失敗）。IT Admin 在應用明細的憑證設定的「正式」欄補齊（`PUT /applications/{id}/secrets?environment=production`）後，部署自動重新排入，結束時申請會更新成 `deployed` 或 `failed`。缺哪些憑證看部署日誌的 `missing_secrets`（只有名稱）。不想補憑證時，沒有「取消」進行中部署的操作；`deploying` 的申請要等部署結束，必要時由 IT Admin 補齊憑證讓它跑完（或失敗）。

**申請 `failed`，`error_code` 是 `RELEASE_BASE_CHANGED`**
核准到部署之間，正式環境的版本已經被另一次發布或回復改變，原本的 dry-run 與變更類型不再準確，平台沒有部署。**重新申請**（原申請不能重送）；同一個應用同時只能有一筆進行中的申請。

**申請 `failed`，`error_code` 是 `QUEUE_UNAVAILABLE`（核准時回 503）**
最後一段核准時任務佇列（Redis／Celery）無法使用，沒有交給 worker。先確認 worker 與 Redis 正常（`docker compose ps worker redis`），再**重新申請**。

**申請 `failed`，錯誤碼是 `APP_BACKUP_FAILED`、`APP_HEALTH_CHECK_FAILED`、`SERVICE_HEALTH_CHECK_FAILED` 等部署錯誤**
正式部署本身失敗：備份失敗時 schema 沒有被碰；套用 schema 之後失敗時平台已自動回復上一個正式版本（部署紀錄有 `triggered_by=auto_rollback` 的那一筆，Project owner 與 IT Admin 會收到通知）。修正原因後重新申請。

**申請時回 409 `RELEASE_GATE_FAILED`／`SERVICE_MIGRATION_UNSUPPORTED`／`SECRETS_NOT_CONFIGURED`**
照 `details` 列出的項目處理：測試環境最近一次部署必須成功且是這個版本、資安掃描要 `passed`（或沒有程式碼服務）、有程式碼服務自帶 migration 的版本目前不能上正式環境、正式環境憑證要先補齊。核准時閘門也會再檢查一次。

**申請時回 409 `RELEASE_SCHEMA_BLOCKED`**
正式環境不允許這類資料結構變更（改欄位型別或關聯實體、縮短長度、改必填或唯一等）。修改 DSL 後重新產生版本再申請。

**`code` 申請停在 `owner_approved`，沒有人可以核准**
IT Admin 階段不能是申請者，也不能是 owner 階段的核准者；只剩一位 IT Admin 且他剛好是其中一個時沒人能核准。請另一位有 `releases.approve.admin` 的人核准，或由申請者取消後重新安排。

## 應用 API 金鑰與呼叫紀錄

外部系統用[應用 API 金鑰](../GLOSSARY.md#應用-api-金鑰)呼叫應用資料 API（P6-d2 #67）。金鑰由 Project owner 或應用管理者在「應用程式中心 › 應用明細 › API」建立、撤銷；規則見 `docs/API_SPEC.md`「應用對外 API 金鑰、呼叫紀錄與 OpenAPI」、資安考量見 `docs/SECURITY.md`「應用 API 金鑰」。

### 呼叫紀錄的保留

- runtime 把每次金鑰呼叫寫進 `app_api_calls`（記憶體佇列、每秒批次寫入；runtime 重啟時最多遺失幾秒的紀錄）。
- ops-worker 的 beat 任務 `jb_one.ops.purge_api_calls` **每小時**刪除超過 `API_CALL_RETENTION_DAYS` 天（預設 90，1～3650）的紀錄，每批 5000 筆一個交易，不會長時間鎖表。ops-worker 沒在跑時紀錄只會累積、不會遺失。
- 容量估算：一筆約 250 bytes（含索引約 500 bytes）；每天 10 萬次呼叫、保留 90 天約 4.5 GB。量大時調短保留天數，或請外部系統改用列表的 `page_size`（最多 100）減少呼叫次數。
- 要留更久（例如稽核需求）：保留天數調大，或在清除前用 `pg_dump --table=app_api_calls` 另存。

| 環境變數 | 預設 | 說明 |
|---|---|---|
| `API_CALL_RETENTION_DAYS` | `90` | 呼叫紀錄保留天數（ops-worker 讀；格式錯誤時啟動失敗） |

### 常見問題

- **外部系統一直收到 401**：在「API」分頁看金鑰狀態（已撤銷、已過期），以及呼叫紀錄的狀態碼與路徑。測試金鑰（`jbk_test_…`）只能打 `/runtime/test/…`，正式金鑰（`jbk_prod_…`）只能打 `/runtime/prod/…`；建立金鑰的人被停用後金鑰也會 401，要由其他管理者重建。
- **收到 429**：超過金鑰的 `rate_limit_per_minute`，照回應的 `Retry-After` 秒數重試；需要更高的額度就建立新金鑰（速率建立後不能改）並撤銷舊的。整個來源 IP 太頻繁時是 Nginx 的限流（`/runtime/` 每秒 50 次，見 `infrastructure/nginx/README.md`）。
- **呼叫紀錄沒有出現**：紀錄最多晚幾秒寫入；查不到的金鑰（打錯字）不會記錄。runtime 日誌出現 `api_call_log_write_failed`／`api_call_log_queue_full` 表示資料庫寫不進去。
- **金鑰外洩**：立刻撤銷（下一個請求就 401），再用呼叫紀錄的來源 IP、路徑與時間追查影響範圍；有寫入權限碼時，從異動紀錄的 comment（「經由API 金鑰…」）找出被改過的資料。

## 報表（P6-e #66）

應用的報表（DSL `reports`，見 [APPLICATION_DSL.md](APPLICATION_DSL.md)「reports」）由 runtime 即時查詢應用 schema，沒有預先彙總的表；大的報表會直接壓在應用資料庫上，所以 runtime 對每次查詢加了三道限制：

| 環境變數（runtime） | 預設 | 說明 |
|---|---|---|
| `RUNTIME_REPORT_STATEMENT_TIMEOUT_MS` | `10000` | 報表查詢在應用交易內先 `SET LOCAL statement_timeout`（毫秒，100～600000）。超過時 PostgreSQL 取消查詢，API 回 504 `REPORT_TIMEOUT`，runtime 日誌 `runtime_report_timeout`（應用、實體、門檻）。只影響報表，不影響列表、簽核等其他查詢 |
| `RUNTIME_REPORT_MAX_ROWS` | `10000` | 報表最多幾列（1～100000）；實際上限是 `min(DSL 的 max_rows（預設 1000）, 這個值)`。超過的列不回傳，畫面與匯出檔都會註明 |
| `RUNTIME_REPORT_EXPORT_MAX_BYTES` | `10485760`（10 MB） | Excel／PDF 匯出檔的大小上限（64 KB～100 MB），超過回 413 `REPORT_TOO_LARGE`；Email 附件也受 SMTP 伺服器的大小限制 |
| `RUNTIME_REPORT_PDF_FONT_PATH` | 空 | PDF 要內嵌的中文字型（容器內的 TrueType `.ttf`／`.ttc` 路徑，例如掛載進 runtime 的 Noto Sans TC）。空白時用 PDF 內建的繁體中文 CID 字型 `MSung-Light`：**不內嵌**，Acrobat、Chrome、Edge、macOS 預覽程式都能顯示，但少數沒有 CJK 字型的閱讀器（例如部分 Linux 精簡環境）會顯示方框。Noto Sans CJK 的 `.otf`（CFF 外框）reportlab 不能用，要用 TrueType 版本 |

**調整建議**：

- 逾時常發生：先看是哪個應用、哪份報表（日誌 `runtime_report_timeout`、`runtime_report_queried`），請使用者縮小日期區間或選部門；資料量真的很大時，在 DSL 為報表的日期欄位與分組欄位加索引（`entities[].indexes`，部署時建立），再考慮調高門檻。門檻調高會讓單一查詢佔用連線更久（runtime 連線池 `RUNTIME_DATABASE_POOL_SIZE` 預設 10）。
- 每次查詢與匯出都記在 runtime 日誌：`runtime_report_queried`（應用、環境、報表、使用者、列數）、`runtime_report_exported`（另含格式、大小、是否截斷）。排程寄送的匯出另外寫平台稽核 `report.exported`。
- 匯出在 runtime 程序內產生（PDF 在背景執行緒），1 萬列的 PDF 約數秒；大量同時匯出會吃 CPU，必要時調低 `RUNTIME_REPORT_MAX_ROWS`。

### 排程寄送報表

示範流程與設定步驟見 `integrations/n8n/README.md`「示範流程：排程寄送報表給主管」。常見問題：

- **主管沒收到信**：流程執行紀錄有沒有失敗；`notification_deliveries` 有沒有這位主管的紀錄（skipped 看 `error`，例如關閉了 Email 通知）。稽核 `report.exported` 的 `skipped: true` 表示這位主管看不到報表（不是應用角色、報表的 `roles` 不含他的角色，或他的角色對實體沒有 read）。
- **附件不存在或已過期（404）**：匯出到寄送之間超過 `REPORT_ATTACHMENT_TTL_SECONDS`（api，預設 3600 秒）；重跑流程即可。附件存在 Redis（`{AUTOMATION_REDIS_KEY_PREFIX}:report-attachment:*`），Redis 重啟也會清掉。
- **413**：報表太大，調小日期區間（流程的「日期區間」參數）或改用 Excel（PDF 通常比較大）；平台另有 `REPORT_ATTACHMENT_MAX_BYTES`（預設 10 MB）。

## 異常紀錄與告警

每一個告警都變成一筆可以追蹤到關閉的「異常紀錄」（#48）。來源有兩種，最後都走同一個建立／合併邏輯：

| 來源 | 規則 | 誰偵測 |
|---|---|---|
| Prometheus → Alertmanager → 平台 webhook | 服務不健康、API 5xx 比例、API P95、佇列積壓、慢查詢、連線數、磁碟、AI 成本異常；監控元件自己的 `JbOneMonitoringTargetDown` | Prometheus 依 ops-worker 產生的規則檔評估 |
| 平台內部事件 | Agent 任務卡住（同一階段執行超過逾時 × 2）、同一個 Agent 連續失敗 3 次、AI Gateway 熔斷、備份失敗、弱點資料庫更新失敗（P5-c #74）；已發布應用的健康檢查失敗（`app_unhealthy`）、程式碼服務不健康（`code_service_unhealthy`）、發布觀察期失敗（`app_observation_failed`，P7-h #60） | worker（runner 階段失敗後、ops-worker 每 60 秒掃描、備份服務、弱點資料庫更新、觀察期與應用健康檢查每 60 秒） |

### 運作方式

- **合併**：同一條規則、同一個目標（例如同一個佇列、同一個掛載點、同一個 Agent）在異常還沒關閉前再次觸發，合併到同一筆並把「次數」加一；Alertmanager 對同一次觸發的重複通知只更新「最近一次」時間。異常關閉（已解決或誤報）後再觸發，開新的一筆。
- **恢復不等於關閉**：Alertmanager 回報告警恢復時，平台只標記「來源已恢復」並寫進時間軸，**異常紀錄要人確認後關閉**。
- **狀態**：`open`（新）→ `acknowledged`（已確認，自動指派給確認的人）→ `waiting_human`（人工處理中）→ `resolved`（已解決）。`diagnosing`（Maintenance Agent 診斷中）、`auto_fixing`（白名單動作執行中）見下方〈Maintenance Agent 與自動修復〉。任何狀態都可以標成 `false_positive`（誤報）。不合法的轉換 API 回 409。
- **通知**：異常**建立**時（與轉「待人工處置」時），依〈通知路由〉寄給所有 System Admin、IT Admin（有 `ops.incidents.manage` 的人）。預設 critical、high 送平台內通知＋Teams＋Email，medium、low 只送平台內通知（`GET /api/v1/notifications` 讀取）。合併不再通知。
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

### 通知路由（Teams／Email）

P7-h（#60）起，異常依嚴重度決定送哪些管道，在「維運中心 › 維運設定」的「異常通知路由」設定（`PUT /api/v1/ops/settings` 的 `notification_routing`，需 `ops.settings.manage`）：

1. 先在「自動化中心 › API 整合」建立外部連線：Teams 用 `teams_webhook`（Incoming Webhook，選只有維運人員的頻道）、Email 用 `smtp`。
2. 在維運設定頁勾每個嚴重度要送的管道（平台內通知／Teams／Email），並選 Teams 與 Email 用的連線；勾了但沒選連線時那個管道不會送（畫面會提示）。連線類型不對或不存在時 API 回 422。
3. 存檔後新的異常就照新的路由。

- **寄送方式**：Teams／Email 不在建立異常的交易裡寄。平台先寫一筆 `incident_notifications`（pending），ops-worker 每次掃描（`OPS_MONITOR_INTERVAL_SECONDS`，預設 60 秒）用 P6-c 的寄送邏輯寄出：Email 每位收件人一封、Teams 一則卡片（含「開啟」連結 `<WEB_BASE_URL 或 FRONTEND_URL>/ops/incidents/<id>`）。失敗（連線停用、Webhook 回錯、SMTP 錯誤）下一輪重試，第 3 次仍失敗標 `failed`；連線被刪除標 `skipped`；沒有設定 `INTEGRATIONS_ENCRYPTION_KEY` 時直接 `failed`。每一封照常寫 `notification_deliveries`，失敗寫稽核 `notification.delivery_failed`。
- **這是系統告警**：收件人固定是有 `ops.incidents.manage` 的人，不看個人的通知偏好、不受連線的「允許 Project」清單限制；測試環境的改寄（`NOTIFICATIONS_REDIRECT_TO`／`NOTIFICATIONS_ALLOWLIST`）照樣套用。
- **靜音時段**內不通知（任何管道）。
- **查寄送結果**：`incident_notifications` 的 `status`、`attempts`、`last_error`；`notification_deliveries`；ops-worker 日誌 `incident_notifications_delivered`、`incident_notification_failed`。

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
- **白名單動作**（程式碼固定，見 `docs/AGENTS_CATALOG.md`）：`rerun_task`（任務卡住）、`purge_expired_queue`、`release_temp_attachments`，P7-h（#60）加 `restart_code_service`（`code_service_unhealthy` 的服務 container 經 sandbox-worker 重啟並驗證健康）與 `restore_test_environment`（測試環境最近一次部署失敗時，重新部署最後一次成功的版本）。人工在異常詳情按「執行建議的修復」也可以指定目標，例如 `{"action_code": "restart_code_service", "target": "production/crm/report_api"}`；動作要等結果（最多 120 秒）才回應。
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

## 弱點資料庫（Trivy DB）

程式碼服務的資安掃描閘門（P5-c #74）用 Trivy 掃服務 image。掃描容器沒有網路，弱點資料庫由 ops-worker 下載到 volume `trivy-db`（名稱固定 `jb-one-trivy-db`），sandbox-worker 與掃描容器都唯讀掛載。資料庫太舊時**所有程式碼服務的建置都會被擋下**，所以這裡要有人顧。

### 運作方式

- **更新排程**：ops-worker 的 beat 每 `SECURITY_DB_CHECK_INTERVAL_MINUTES`（預設 60）分鐘執行 `jb_one.security.db_refresh`；距離上次下載超過 `SECURITY_DB_REFRESH_HOURS`（預設 24）或資料庫不存在才真的下載（`trivy image --download-db-only --cache-dir /data/trivy-db`），所以平常等於每日更新一次，新安裝在第一個小時內就會有資料庫，下載失敗也會在下一個小時重試。
- **下載時間**：成功後寫 `/data/trivy-db/jb-one-refresh.json`（`downloaded_at`、Trivy 版本、來源）。sandbox-worker 每次掃描前讀這個檔案。
- **過期**：下載時間超過 `SECURITY_DB_MAX_AGE_HOURS`（預設 72）或資料庫不存在時，`trivy_image` 結果為 `error`，建置失敗、`error_code` 為 `SECURITY_DB_STALE`，訊息「弱點資料庫過期或不存在，請確認 ops-worker 的 security_db_refresh」。這是平台問題，AI 的自動修正不會接手；Gitea 狀態檢查也回報 error。
- **失敗告警**：下載失敗寫 ops-worker 日誌（`security_db_refresh_failed`），並建立一筆 medium 異常（規則「弱點資料庫更新失敗」，目標 `trivy-db`，同一個小時內重複失敗合併成一次）。
- **大小**：解壓後約 2 GB（2026-12 實測 `trivy.db` 1.9 GB），volume 所在磁碟要留空間；下載的壓縮檔暫存在 ops-worker 的 `/tmp`（tmpfs）。
- **base image 也在掃描範圍**：服務 image 是從平台的 `jb-one/sandbox-python`／`sandbox-node` 建的，base image 有已修正的 High 弱點時，每一次建置都會被 `trivy_image` 擋下（Agent 改不了 base image）。看到多個應用同時被同一個 CVE 擋，先重建 base image（`make sandbox-images`，tag 加一並同步 `.env`）。上游還沒有修正版的弱點不判定（`--ignore-unfixed`）。

### 設定值

| 變數 | 預設 | 用在哪裡 | 說明 |
|---|---|---|---|
| `SECURITY_DB_REFRESH_ENABLED` | `true` | ops-worker | 是否自動更新 |
| `SECURITY_DB_REFRESH_HOURS` | `24` | ops-worker | 距離上次下載超過幾小時就重新下載 |
| `SECURITY_DB_CHECK_INTERVAL_MINUTES` | `60` | ops-worker | beat 檢查的間隔 |
| `SECURITY_DB_REPOSITORY` | 空 | ops-worker | Trivy DB 的 OCI repository；空白＝Trivy 預設的公開來源，正式環境可改成內部鏡像 |
| `SECURITY_DB_TIMEOUT_SECONDS` | `900` | ops-worker | 一次下載的時限 |
| `SECURITY_DB_MAX_AGE_HOURS` | `72` | sandbox-worker | 超過幾小時沒更新就擋下建置 |
| `SANDBOX_SECURITY_IMAGE` | `jb-one/sandbox-security:2026.12-1` | sandbox-worker | 掃描 image（`make sandbox-images` 一起建） |
| `SANDBOX_SCAN_TIMEOUT_SECONDS` | `600` | sandbox-worker | 一個掃描容器的時限 |

### 日常處理

| 想做的事 | 做法 |
|---|---|
| 立刻更新資料庫 | `make security-db-refresh`（在 ops-worker 執行，一律下載；輸出 `refreshed：下載完成` 為成功） |
| 看上次下載時間 | `docker compose exec ops-worker cat /data/trivy-db/jb-one-refresh.json` |
| 看掃描結果 | 「設定 › 資安掃描 › 最近掃描」；建置明細的「安全掃描發現」表 |
| 調整門檻、新增或撤銷例外 | 「設定 › 資安掃描」（需 `security.manage`：System Admin、IT Admin）；例外最長 90 天，到期後下一次建置會再擋 |
| 改版掃描工具或規則 | 改 `infrastructure/docker/sandbox-security.Dockerfile` 或 `sandbox-security/` 底下的檔案、tag 加一、`make sandbox-images`，同步 `.env` 的 `SANDBOX_SECURITY_IMAGE` |

### 常見問題

**建置失敗，原因是 `SECURITY_DB_STALE`**

1. `docker compose ps ops-worker`：ops-worker 有沒有在跑（beat 內嵌在這個服務）。
2. `docker compose logs ops-worker | grep security_db`：看下載失敗的原因（多半是連不到來源、DNS 或代理）。異常紀錄裡也會有一筆「弱點資料庫（Trivy DB）更新失敗」。
3. 修好之後 `make security-db-refresh`，再到建置頁重試建置（或讓 AI 任務重新執行）。
4. 離線環境：設 `SECURITY_DB_REPOSITORY` 指向內部鏡像，或在有網路的主機下載後把 `db/` 目錄與 `jb-one-refresh.json` 複製進 volume（下載時間要是實際下載的時間）。

**建置失敗，原因是 `SANDBOX_UNAVAILABLE`，訊息含「資安掃描無法執行」或「找不到資安掃描 image」**

在主機執行 `make sandbox-images`（會建 `jb-one/sandbox-security`），確認 tag 與 `.env` 的 `SANDBOX_SECURITY_IMAGE` 一致。

**合併後部署失敗，原因是 `SECURITY_GATE_BLOCKED`**

合併後重建的正式 image 有達到門檻的弱點（模板沒有 lockfile，合併時可能裝到不同版本的套件），所以沒有推送也沒有部署。到該次合併建置（trigger＝merge）的建置明細看 findings：升級套件後重新執行任務；確認可以接受時由 `security.manage` 加例外（必填理由、最長 90 天）後重新執行。

### 驗證指令（真 Docker＋真 Trivy DB；CI 不跑）

CI 只用假實作驗證流程與容器參數。2026-12-27 已在開發機（Docker Desktop 29.9.3、arm64）實際建過 image 並以 `DockerSandboxRunner.scan` 跑完三項；上線前仍要在正式主機（Linux、經 sandbox-worker 與 ops-worker 容器）實際跑一次（`RESULT: NEEDS_VERIFY`，P5-c #74）：

```bash
# 1. 建 python、node 與 sandbox-security image（需要網路；arm64 主機會用 arm64 的 checksum）
make sandbox-images
# 2. ops-worker 下載 Trivy DB，預期輸出「refreshed：下載完成」
make up && make security-db-refresh
docker compose exec ops-worker cat /data/trivy-db/jb-one-refresh.json
# 3. 唯讀快取＋無網路＋非 root 的掃描（與 sandbox-worker 啟動的掃描容器同樣的參數）：
#    預期列出 python 基底 image 的弱點表，沒有任何資料庫或網路錯誤
docker save python:3.13.18-slim-trixie -o /tmp/jb-one-scan-test.tar
docker run --rm --network none --read-only --user 10001:10001 --tmpfs /tmp \
  -v jb-one-trivy-db:/trivy-cache:ro -v /tmp/jb-one-scan-test.tar:/workspace/image.tar:ro \
  jb-one/sandbox-security:2026.12-1 \
  trivy image --input /workspace/image.tar --cache-dir /trivy-cache --cache-backend memory \
  --skip-db-update --skip-java-db-update --offline-scan --skip-version-check \
  --scanners vuln --severity CRITICAL,HIGH --format table
rm /tmp/jb-one-scan-test.tar
# 4. 平台流程：到任一程式碼服務按「手動建置」，建置明細的檢查應含 Semgrep、Trivy、gitleaks 三項，
#    「安全掃描發現」表有資料；把 jb-one-refresh.json 的 downloaded_at 改成 4 天前再建置一次，
#    預期失敗、error_code 為 SECURITY_DB_STALE（測完 make security-db-refresh 還原）
```

## 效能測試

用一個指令對測試環境跑壓力測試，拿到一份與規格目標比對的 Markdown 報告。

規格目標（規格書 3.2）：**100 同時使用者、10 同時 AI 任務、API P95 < 500 ms、頁面 P95 < 3 秒**。

### 工具：k6

選 k6（不用 locust）：單一執行檔、腳本是 JavaScript、一台機器就能產生 100 人等級的負載，內建 P50／P95／P99 與閾值；
不需要在專案裡再多一套 Python 相依。主機沒有安裝 k6 時，`run.sh` 自動改用 docker image（`grafana/k6:2.4.0`，
`LOADTEST_K6_IMAGE` 可換），所以只要有 docker 就能跑。

檔案（都在 `scripts/loadtest/`）：

| 檔案 | 用途 |
|---|---|
| `loadtest.js` | k6 腳本：情境、指標、閾值、暖機、建立與停用測試帳號 |
| `run.sh` | 入口：檢查環境、啟動 k6、同時取樣容器資源（`docker stats`）、呼叫 `report.py` |
| `report.py` | 把 k6 摘要與資源取樣整理成 Markdown，並與規格目標比對（只用標準函式庫，測試在 `apps/api/tests/test_loadtest_config.py`） |
| `docker-compose.loadtest.yml` | 拋棄式壓測環境的 compose 疊加檔（假 Provider、無 hot reload、放寬 rate limit） |

### 怎麼跑

```bash
# 1. 啟動拋棄式壓測環境（compose 專案 jb-one-loadtest，與開發環境互不影響）；需要 .env
make loadtest-up

# 2. 壓測（預設 20 人、2 分鐘）；報告在 loadtest-results/<編號>/report.md
make loadtest
LOADTEST_VUS=100 LOADTEST_DURATION=10m make loadtest     # 規格規模

# 3. 清掉容器與資料（含 volume）
make loadtest-down
```

開發環境已占用 `8000`、`3000`、`5432`、`6379` 時，先設定別的主機 port 再 `make loadtest-up`（`run.sh` 讀同一組變數）：

```bash
export API_HOST_PORT=28000 WEB_HOST_PORT=23000 POSTGRES_HOST_PORT=25432 REDIS_HOST_PORT=26379
make loadtest-up && make loadtest
```

對**既有的測試環境**壓測（不用 `loadtest-up`）：設 `LOADTEST_BASE_URL`、`LOADTEST_WEB_URL` 與管理員帳號，
環境必須是非 production（假 Provider 要開得起來，見下），且 rate limit 要放寬（見下）。

結束碼：`0` 全部達標、`1` 有項目不達標（**含規模未達 100 人**）、`2` 前置檢查或 k6 本身失敗。

### 參數（環境變數，全部有預設值）

| 變數 | 預設 | 說明 |
|---|---|---|
| `LOADTEST_VUS` | `20` | 同時使用者數（依情境比例分配；規格目標 100） |
| `LOADTEST_DURATION` | `2m` | 持續時間（k6 格式），不含爬升 |
| `LOADTEST_RAMP_UP` | `10s` | 爬升時間 |
| `LOADTEST_AI_TASKS` | `10` | 同時送出的 AI 任務數（另外的 VU，不計入同時使用者） |
| `LOADTEST_AI_ROUNDS` | `2` | AI 任務情境重複幾輪 |
| `LOADTEST_AI_TIMEOUT_SECONDS` | `120` | 單一 AI 任務等待上限 |
| `LOADTEST_SSE_HOLD_SECONDS` | `30` | 每次 SSE 連線保持幾秒 |
| `LOADTEST_THINK_MIN_SECONDS`／`MAX` | `1`／`3` | 使用者操作之間的停頓 |
| `LOADTEST_API_P95_MS`／`LOADTEST_PAGE_P95_MS` | `500`／`3000` | 判定門檻（規格值） |
| `LOADTEST_WARMUP` | `true` | 量測前先暖機（見下）；`false` 可量到冷啟動 |
| `LOADTEST_BASE_URL` | `http://127.0.0.1:${API_HOST_PORT:-8000}` | API 位址 |
| `LOADTEST_WEB_URL` | `http://127.0.0.1:${WEB_HOST_PORT:-3000}` | Web 位址；設成空字串就不測 Web 頁面 |
| `LOADTEST_ADMIN_IDENTIFIER`／`LOADTEST_ADMIN_PASSWORD` | `make` 預設 `admin`／拋棄式密碼 | 建立測試帳號用的管理員；`make loadtest-up` 會用同一組建立 |
| `LOADTEST_COMPOSE_PROJECT` | `jb-one-loadtest` | 取樣 `docker stats` 的 compose 專案；對遠端環境壓測時取不到資源資料，報告會註明 |
| `LOADTEST_K6` | `auto` | `auto`（有 k6 用 k6，否則 docker）、`local`、`docker` |
| `LOADTEST_OUTPUT_DIR` | `loadtest-results/<編號>` | 報告、k6 摘要（`summary.json`）、資源取樣（`docker-stats.jsonl`） |

壓測環境（`docker-compose.loadtest.yml`）另有：`LOADTEST_API_WORKERS`（uvicorn 程序數，預設 1）、
`LOADTEST_AI_DELAY_SECONDS`（假 Provider 每次呼叫的延遲，預設 1 秒）、`LOADTEST_AI_MONTHLY_BUDGET_TWD`、
`LOADTEST_*_RATE_LIMIT_*`（登入與 refresh 的限流，預設放寬到 1,000,000）、`LOADTEST_PROFILES`（要連監控一起起就設 `monitoring`）。

### 情境

`LOADTEST_VUS` 依比例分配給下列情境（每個 VU 屬於一個情境，操作之間有 1～3 秒停頓）：

| 情境 | 比例 | 內容 |
|---|---|---|
| login | 10% | `POST /auth/login`（含 Argon2id 密碼驗證） |
| dashboard | 25% | Dashboard 頁：Web HTML、`GET /auth/me`、`GET /dashboard/summary` 並行 |
| users | 15% | 使用者管理頁：Web HTML、`GET /users`（分頁、排序）並行 |
| conversation | 25% | 建立對話、送出訊息 |
| sse | 15% | 取得 ticket 後保持專案 SSE 連線 `LOADTEST_SSE_HOLD_SECONDS` 秒 |
| web | 10% | Web 各頁 HTML（登入、Dashboard、專案） |
| ai_tasks | 固定 `LOADTEST_AI_TASKS` 個 VU | 每個 VU 建立對話、`POST /ai/generate`、取 ticket 以 SSE 等到任務結束、再查任務狀態必須是 `succeeded`；與一般流量同時進行 |

帳號：`setup` 用管理員建立 `LOADTEST_VUS + LOADTEST_AI_TASKS + 5` 個 `project_owner` 帳號（員工編號 `LT<編號>-n`，各自一個專案）、
預先登入取得 token（所以登入情境以外的流量不會被登入成本干擾）；`teardown` 把帳號停用（平台沒有刪除使用者的功能）。
`make loadtest-down` 會連資料一起移除。

量測方式：

- **頁面載入**＝瀏覽器並行載入該頁的 HTML 與它呼叫的 API，取最慢的那個請求的時間。
- **SSE 保持**：k6 的 HTTP 要等回應結束才回傳，所以以 timeout 當作「保持了這麼久」：撐到指定秒數才逾時算成功，
  伺服器提早結束或回錯誤算失敗。k6 會把這種逾時印成 `Request Failed ... request timeout` 警告，是預期的。
  任務事件串流則是任務結束後由伺服器關閉，所以那個請求回來就代表任務結束。
- **容器資源**：`run.sh` 每 5 秒 `docker stats --no-stream` 取樣一次（只針對 `LOADTEST_COMPOSE_PROJECT`）；CPU 是 docker 的百分比，100% 代表用滿一顆核心。
- 失敗的請求最多印 20 筆（`LOADTEST_MAX_FAILURE_LOGS`）在 k6 輸出，方便對照伺服器日誌。

### 判定與報告

`report.py` 產出 Markdown：每個操作的請求數、錯誤率、P50／P95／P99、容器 CPU 與記憶體，以及下表的通過／不通過。

| 項目 | 通過條件 |
|---|---|
| 同時使用者 | `LOADTEST_VUS` ≥ 100（縮小規模時依規格判不通過，報告會註明延遲數字不能代表 100 人） |
| API P95 | 每一個 API 操作的 P95 < 500 ms |
| 頁面 P95 | 每一個頁面的 P95 < 3 秒（沒有設定 `LOADTEST_WEB_URL` 時標「未測」） |
| 同時 AI 任務 | 至少 10 個同時送出，全部在上限內以 `succeeded` 結束 |
| SSE 連線保持 | 100% 保持到指定秒數 |
| 錯誤率 | API 請求的 HTTP 錯誤率 < 1% |

整體「通過」＝沒有任何項目不通過，且至少有一項實測。

### 假 Provider

壓測不能呼叫真的模型（會花錢、也量不到平台本身）。`AI_FAKE_PROVIDER=true` 讓 api 與 worker 的 AI Gateway 改用
`jb_one_llm.providers.loadtest.LoadTestProvider`：呼叫、用量、成本、熔斷、日誌都照正常流程記錄，只是回應固定
（需求分析 Agent 呼叫 `submit_requirements`，內容用 `jb_one_agents.testing.sample_requirements()`）、每次延遲 `AI_FAKE_PROVIDER_DELAY_SECONDS`（預設 1 秒）、
用量固定 100／200 token。

| 變數 | 預設 | 說明 |
|---|---|---|
| `AI_FAKE_PROVIDER` | `false` | 啟用假 Provider。**`APP_ENV=production` 時設成 `true` 會讓 api、worker 啟動失敗**；prod compose 另外固定寫死 `false` |
| `AI_FAKE_PROVIDER_DELAY_SECONDS` | `1` | 每次模型呼叫的模擬延遲（0～60 秒） |

只有 `make loadtest-up` 的疊加檔會把它打開；基底、開發與 prod compose 都是關閉。

### 放寬的設定（只限壓測環境）

壓測環境相對於開發環境的差別（`docker-compose.loadtest.yml`）：假 Provider；不使用 `--reload`／`watchfiles`（輪詢檔案變動本身就吃 CPU）；
登入與 refresh 的 rate limit 放寬（壓測從同一個 IP 用大量帳號登入，否則會被正常的防護擋下）；每月 AI 預算調高。
**這些放寬值不可帶到正式環境。** 資安複檢清單有對應的檢查項目。

### CI

`.github/workflows/loadtest.yml` 只能手動觸發（Actions → Run workflow，`workflow_dispatch`），不在 PR 或 `main` 的必跑流程：
`loadtest` job 在 runner 上 `make loadtest-up`、`make loadtest`，報告寫進 job summary 並上傳 artifact；
`security-recheck` job 跑 `scripts/security-recheck.sh`。可選參數：同時使用者數、持續時間、要跑哪些 job。
GitHub 標準 runner 只有 4 vCPU，100 人的結果僅供參考，正式驗收請在規格相當的測試主機上跑。

### 本機實測紀錄（2026-12-25，P7-g）

**環境**：MacBook（Docker Desktop，VM 10 vCPU、7.7 GiB），`make loadtest-up` 的拋棄式環境（api 單一 uvicorn 程序、worker 並行 4、PostgreSQL 18、Redis 8，
假 Provider 延遲 1 秒）；k6 以 docker image 在同一台機器上執行，所以**負載產生器與被測系統共用同一台機器的 CPU**，
而且這台機器同時有其他專案的容器與工作在跑（報告開頭的 load average 就是用來標示這件事：安靜時約 3～6，忙碌時 10 以上）。
絕對數字因此偏悲觀、起伏也大，不等於正式主機的表現；正式驗收請在規格相當、沒有其他工作的測試主機上跑 `LOADTEST_VUS=100 LOADTEST_DURATION=10m`。

**規模**：先依規定縮小規模跑 20 人 × 2 分鐘（爬升 10 秒），再另外跑完整規格人數 100 人 × 2 分鐘（沒有拉到 10 分鐘）。

| 執行 | 規模 | 測試機 load avg（開始） | API P95 最慢的操作 | 頁面 P95 最慢 | AI 任務 | SSE 保持 | 錯誤率 | 整體 |
|---|---|---|---|---|---|---|---|---|
| formal20b | 20 人 × 2 分鐘 | 未記錄 | 建立 AI 任務 329 ms | 41 ms | 20/20 | 13/13 | 0.00% | 不通過（僅因 20 < 100 人） |
| formal20c | 20 人 × 2 分鐘 | 10.7 | 建立 AI 任務 727 ms | 52 ms | 18/20 | 13/13 | 0.15% | 不通過（見下） |
| after100c | 100 人 × 2 分鐘 | 6.5 | 建立 AI 任務 259 ms | 25 ms | 20/20 | 68/68 | 0.00% | **通過** |
| after100d | 100 人 × 2 分鐘 | 3.7 | 建立 AI 任務 240 ms | 16 ms | 20/20 | 68/68 | 0.00% | **通過** |

- 20 人兩次「不通過」的原因：規模未達 100 人是規格判定使然（報告第一欄）；formal20c 另外是測試機負載 10 以上時 k6 自己連線逾時
  （`dial: i/o timeout`，1 筆建立對話失敗，連帶兩個 AI 任務沒送出），不是平台回錯誤。
- 100 人 × 2 分鐘（after100d，測試機相對安靜）各操作的延遲：

  | 操作 | 請求數 | P50 | P95 | P99 |
  |---|---:|---:|---:|---:|
  | 登入 | 602 | 48 ms | 89 ms | 155 ms |
  | 取得登入者 | 1555 | 5 ms | 14 ms | 24 ms |
  | Dashboard 摘要 | 1555 | 5 ms | 15 ms | 28 ms |
  | 使用者列表 | 936 | 6 ms | 16 ms | 38 ms |
  | 建立對話 | 811 | 8 ms | 30 ms | 122 ms |
  | 送出訊息 | 791 | 7 ms | 19 ms | 34 ms |
  | 建立 AI 任務（受理） | 20 | 113 ms | 240 ms | 257 ms |
  | 取得 SSE ticket | 88 | 5 ms | 35 ms | 48 ms |
  | 查詢任務狀態 | 20 | 15 ms | 23 ms | 27 ms |

  AI 任務 20/20 成功，送出到結束 P50 4.45 s／P95 6.66 s（10 個同時、worker 並行 4、含排隊與 1 秒假延遲）；SSE 68/68 保持 30 秒；
  容器資源：api CPU 平均 85%（尖峰 651%，是登入的 Argon2id 同時運算）、記憶體 213～475 MiB；postgres 平均 6%、173～188 MiB；
  redis 平均 0.5%、11～13 MiB；web 平均 6%、130～170 MiB；worker 平均 6%、630 MiB。
- 同一台測試機忙碌時（load average 15 以上）的 100 人執行（after100b）：登入 P95 5.7 s、其餘 API P95 2～6 s、錯誤率約 1%，
  但 AI 任務仍全部完成。這說明結果對測試機負載很敏感，也是報告要記 load average 的原因。
- 結論：在安靜的測試機上，100 人、10 個同時 AI 任務可以達到 API P95 < 500 ms 與頁面 P95 < 3 s（頁面是 Next.js 的 HTML 加 API，沒有量到瀏覽器端渲染）。
  容量餘裕沒有量：沒有往上加壓到出現瓶頸，也沒有跑 10 分鐘以上的長時間測試。

### 調校紀錄（改了什麼、前後數字）

| # | 發現 | 處置 | 前 → 後 |
|---|---|---|---|
| 1 | 資料庫連線池只有 SQLAlchemy 預設 5＋10，100 人時請求在池子前排隊，P95 之外的尾端特別長 | 新增 `DATABASE_POOL_SIZE`／`DATABASE_MAX_OVERFLOW`（程式碼預設不變 5／10），compose 預設改 20／20 | 100 人 90 秒、各跑兩次（含暖機前的腳本版本）：登入 P95 770 ms／1.97 s → 555 ms／359 ms，取得登入者 288／851 ms → 170／83 ms，建立對話 504 ms／1.92 s → 423／162 ms。腳本修正後 100 人 2 分鐘 P99：登入 785 → 326 ms、取得登入者 395 → 144 ms、使用者列表 407 → 200 ms、建立對話 423 → 202 ms（P95 兩者都通過，差異落在雜訊內） |
| 2 | `POST /ai/generate` 與重新執行任務在 event loop 上同步呼叫 Celery `delay()`（建立 broker 連線、送訊息）；10 個同時送出時互相卡住，冷啟動時尤其明顯 | 改成 `await asyncio.to_thread(...)`（行為不變，AI 任務相關測試 40 個全過） | 建立 AI 任務 P95：未暖機的第一批 1.24～1.66 s；暖機後、改前 490 ms（20 人）／585 ms（100 人）；改後 329 ms（20 人）／240～259 ms（100 人） |
| 3 | 量測方法造成人為尖峰：所有 VU 在第一秒同時建專案（建立專案 P95 1.15 s）；第一批 AI 任務吃到冷啟動 | 壓測腳本：專案改在 setup 建立、量測前先暖機（`LOADTEST_WARMUP=false` 可量冷啟動） | 不是平台調校，是讓數字反映穩態；建立專案不再列入情境 |
| 4 | uvicorn 程序數 1 → 4 | **沒有採用**：取得登入者 P95 258 → 216 ms、建立對話 623 → 390 ms，但登入 801 → 1020 ms，兩次量測落在雜訊內；且多程序下 `/metrics` 需要 multiprocess 目錄（api 尚未支援） | 壓測環境保留 `LOADTEST_API_WORKERS` 供之後驗證 |

調校 #1、#2 之前的第一次探索（100 人、2 分鐘、連線池 5＋10、無暖機）：登入 P95 1.05 s、取得登入者 501 ms、Dashboard 摘要 509 ms、
使用者列表 534 ms、建立對話 978 ms，整體不通過；其餘數字見上表。

### 發現但這次沒處理

- **登入的 Argon2id 是 CPU 大戶**：100 人時 api CPU 尖峰 600% 以上，登入同時進行時其他請求的尾端延遲會被拉高。
  參數屬資安決策（RFC 9106），沒有為了效能調低；若要改善，方向是限制同時驗證數或獨立登入程序。壓測的登入比例（10% 的 VU 持續登入）遠高於實際使用，屬保守設計。
- 實測的 API 是單一 uvicorn 程序。若正式環境需要更高餘裕，再評估多程序（連同 `/metrics` 的 multiprocess 支援）。
- k6 與被測系統同機、測試機有其他工作：數字有 ±2～3 倍的起伏，需要在專用測試主機重跑後再當成驗收依據。
- 沒有量到瀏覽器端渲染時間（k6 不執行 JavaScript）；頁面 P95 是 HTML 加 API 的並行載入時間。

### 清理

`make loadtest-down` 移除容器與 volume；`loadtest-results/` 在 `.gitignore`。本次實測結束後已執行，沒有留下臨時容器或資料。

## Nginx 反向代理（正式環境）

P5-e1（#139）起，`docker-compose.prod.yml` 有一個 `nginx` 服務：終結 TLS、把 `/` 轉給 web、`/api/` 轉給 api、`/runtime/` 轉給 runtime；**prod 組合中只有它對主機發布 80／443**（`NGINX_HTTP_PORT`、`NGINX_HTTPS_PORT`），其他服務只綁 `127.0.0.1`。設定檔與部署步驟、路由、擋下的端點清單、限流與 container 加固都寫在 [`infrastructure/nginx/README.md`](../infrastructure/nginx/README.md)，資安說明見 [`SECURITY.md`](SECURITY.md)〈Nginx 反向代理〉。開發環境沒有 Nginx。

部署重點（細節看 README）：

1. 把 TLS 憑證鏈與私鑰放在主機上只有 root 讀得到的位置，`.env` 設定 `NGINX_TLS_CERT_FILE`、`NGINX_TLS_KEY_FILE`（主機路徑，唯讀掛進 container；container 以 uid 101 執行，檔案權限要讓它讀得到）。
2. web image 建置時 `NEXT_PUBLIC_API_URL`、`NEXT_PUBLIC_RUNTIME_URL` 都設成對外的 https origin（同一個網域），`.env` 的 `CORS_ORIGINS`、`FRONTEND_URL` 也用這個 origin。
3. `.env` 的 `NGINX_EDGE_IP`（預設 `172.31.250.10`）與 `EDGE_SUBNET`（預設 `172.31.250.0/24`）：nginx 在 `edge` 網路的固定位址，api 與 runtime 的 `FORWARDED_ALLOW_IPS` 只信任它，**兩個變數要一起改**，否則登入限流與稽核的來源 IP 會變成 Nginx 的位址。
4. `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d`；更新憑證後 `docker compose -f docker-compose.yml -f docker-compose.prod.yml restart nginx`。
5. 驗證：`./scripts/security-recheck.sh --nginx-conf infrastructure/nginx`（靜態檢查，**必須通過**），上線後再加 `--base-url https://<網域>` 做實際探測；`./scripts/check-compose.sh` 第 12 項檢查 nginx 服務的設定。

新增或修改內部端點（只給 compose 內部網路呼叫的端點）時，要同步更新 `nginx.conf` 的 `deny all` 清單、README 的表與 `security-recheck.sh` 的模擬清單，否則新端點會經 Nginx 對外。公司 NAT 後面大量使用者共用同一個 IP 時，依實際流量調高 `nginx.conf` 的限流 `rate`／`burst`。

## 正式上線前資安複檢清單

上線前（以及每次大改之後）照這份清單走一遍：能自動化的由 `scripts/security-recheck.sh` 執行，其餘人工逐項確認並簽核。
資安現況與已知風險在 [`SECURITY.md`](SECURITY.md)。

### 自動檢查：`make security-recheck`

```bash
# 權限矩陣測試需要「全新、可丟棄」的 PostgreSQL（先 alembic upgrade head）與 Redis：
# 測試會建立帳號與資料，部分測試假設資料庫是空的（例如稽核 action 清單），已有資料的庫會誤報失敗
export DATABASE_URL=postgresql+asyncpg://user:pass@127.0.0.1:5432/jb_one_test REDIS_URL=redis://:pass@127.0.0.1:6379/0
make security-recheck
./scripts/security-recheck.sh --base-url https://jb-one.example.com --nginx-conf infrastructure/nginx --strict --report recheck.md
```

輸出每一項的 `[通過]`／`[失敗]`／`[略過]` 與原因，最後一行統計；有任何失敗結束碼為 1，`--strict` 會把「略過」也視為失敗（上線前最後一次請加）。
`--skip <項目>` 可跳過單項（`permission-matrix`、`gitleaks`、`pip-audit`、`pnpm-audit`、`compose`、`nginx`、`live`）。

| 項目 | 做什麼 | 失敗代表 |
|---|---|---|
| 權限矩陣回歸測試 | 以 `REQUIRE_SERVICES=1` 跑 Phase 1 權限矩陣（七個內建角色 × users／departments／roles 端點）與專案、對話、AI 任務、指標端點的權限測試 | 某個角色能做不該做的事，或服務連不上（不會因為 skip 而假通過） |
| Secret 掃描 | `gitleaks git --redact`：掃 repo 裡所有 ref 的完整歷史（與 CI 相同；在多個 worktree 並存的本機，其他分支的測試範本也會被掃到，上線前請在乾淨的 clone 跑） | 歷史中有疑似密碼、token、金鑰；要輪替並清除歷史 |
| Python 相依弱點 | `pip-audit`（版本與 CI 相同），依 `uv.lock` | 有已知弱點的套件，升級或評估後記錄例外 |
| 前端相依弱點 | `pnpm audit --prod --audit-level high` | 有 high 以上的弱點 |
| Compose 暴露面 | `scripts/check-compose.sh`（PostgreSQL／Redis 不發布 port、prod 固定 tag、無 privileged／Docker socket、監控只有 Grafana 綁 127.0.0.1）；另確認 prod 組合 `AI_FAKE_PROVIDER=false`、`APP_ENV=production`、`AUTH_COOKIE_SECURE=true`、內部服務沒有發布 port | 有內部服務對主機開放，或壓測用的設定被帶進正式組合 |
| Nginx 暴露面 | 掃 `infrastructure/nginx`（或 `--nginx-conf` 指定的設定）：有 `proxy_pass` 的設定必須擋掉 `/metrics`、`/health`（只開 `/health/live`）、`/runtime/internal/*`、告警 webhook、n8n 平台節點用的 resolve／render／send／invoke 等內部端點（依 Nginx 的 location 選擇規則逐一模擬網址，含 `//`、`%XX`、`./` 與結尾 `/` 的變形），且 `ticket` 在 access log 遮蔽、`/runtime/` 與登入端點有限流、`X-Forwarded-For` 覆寫成 `$remote_addr` | 指標、版本資訊或內部端點經反向代理公開，或限流與來源 IP 設定被改掉。**上線前必須以 `--nginx-conf infrastructure/nginx`（或實際部署使用的設定）通過，不可 `--skip nginx`** |
| 已部署環境探測 | 指定 `--base-url` 才做：`/metrics` 無 token 與錯誤 token 都被拒（403／404）、`/health` 沒有洩漏版本與環境、`/docs` 關閉（404）、`/health/live` 200 | 實際對外的服務與設定不一致 |

**2026-12-26 本機跑一次的結果**（P5-e1 之前的紀錄，當時 repo 還沒有 Nginx 設定，所以沒有 Nginx 這一項；現在 `--nginx-conf infrastructure/nginx` 必須通過）：

| 項目 | 結果 |
|---|---|
| 權限矩陣回歸 | 通過（全新資料庫，124 個測試）。第一次指到已有壓測資料的資料庫時 `test_audit_logs_api` 誤報失敗，所以文件要求全新資料庫 |
| Secret 掃描 | 本機失敗：31 筆，全部在 `apps/generator` 的測試範本與測試（其他分支／worktree 的簽章測試用假金鑰，被 `generic-api-key` 規則誤判），不在本分支；上線前在乾淨 clone 重跑，並決定要加 `.gitleaks.toml` 白名單或改測試資料 |
| Python 相依弱點 | **失敗：`pillow 13.0.0`（CVE-2026-137940）有已知弱點**，需升級（本票沒有改相依套件，待處理） |
| 前端相依弱點 | 通過（`--prod`，無 high 以上） |
| Compose 暴露面 | 通過 |
| 已部署環境探測 | 對開發環境探測時失敗（`/health` 洩漏版本、`/docs` 開啟），符合預期：開發環境不是 production；對 production 才有意義 |

### 人工項目

以下無法由腳本判斷，逐項確認後在「確認人」欄簽名、記下日期。

| 類別 | 項目 | 怎麼確認 | 確認人／日期 |
|---|---|---|---|
| HTTPS | 全站只走 HTTPS：HTTP（80）只回 `/health/live`，其他一律 301 到 HTTPS（Nginx 已設定，見〈Nginx 反向代理（正式環境）〉）；憑證有效、不會在 30 天內到期；TLS 只開 1.2 以上；有 HSTS（`Strict-Transport-Security`） | `curl -I http://…`、`curl -I https://…`、SSL Labs 或 `openssl s_client` | |
| HTTPS | Grafana 若對外：經反向代理＋HTTPS（直接綁 `127.0.0.1:3001` 不對外） | 外部網段連 3001 應連不到 | |
| Cookie | refresh token cookie 為 `Secure`、`HttpOnly`、`SameSite=Strict`、路徑 `/api/v1/auth`，名稱 `jb_one_refresh`；prod 的 `AUTH_COOKIE_SECURE` 固定 `true` | 登入後看瀏覽器開發者工具的 Cookie 欄位；前端與 API 必須同站（same-site），否則 refresh 帶不到 cookie | |
| Cookie | SSO 的 state cookie 為 `HttpOnly`、`SameSite=Lax`，callback 結束後清除 | 走一次 Entra 登入 | |
| Grafana 帳號 | 已換掉預設密碼（`GRAFANA_ADMIN_PASSWORD` 不是範例值，且密碼只在第一次建立 volume 時生效，之後要用 `grafana cli admin reset-admin-password`）；只有 IT Admin 有帳號；不允許註冊與匿名存取；沒有多餘的 org 與 API key | 登入 Grafana 看 Administration → Users；試匿名存取 | |
| webhook 來源限制 | 所有接收 webhook 的端點（P7-c 的 Alertmanager → 平台告警 webhook、Gitea webhook、Teams／Email 通知回呼）都有：共享密鑰或簽章驗證、來源 IP 限制（只允許內部網段或對方公布的 IP）、請求大小與頻率限制、失敗寫稽核 | 用錯誤密鑰與非允許來源各打一次，應被拒絕並留下紀錄 | |
| 密鑰 | `.env` 內沒有任何範例值（`change-me…`、`dev-only…`）：`POSTGRES_PASSWORD`、`REDIS_PASSWORD`、`JWT_SECRET`（≥ 32 字元）、`METRICS_TOKEN`、`GRAFANA_ADMIN_PASSWORD`、`ENTRA_CLIENT_SECRET`、`SEED_ADMIN_PASSWORD`（建完初始管理員後改密碼或清除） | 人工核對；`SECURITY.md` 記載後端不會拒絕 `change-me` 開頭的密碼 | |
| 壓測殘留 | 正式環境沒有壓測用設定：`AI_FAKE_PROVIDER=false`、rate limit 為預設（`LOGIN_RATE_LIMIT_*`、`REFRESH_RATE_LIMIT_*`）、`AI_MONTHLY_BUDGET_TWD` 是核定值；沒有 `LT…` 開頭的測試帳號 | 看 `docker compose config` 的輸出與使用者列表 | |
| 網路 | 防火牆只對外開 443（及必要的 80 轉址）；PostgreSQL、Redis、Prometheus、Alertmanager、Loki 沒有任何對外 port；只有 Grafana 在 `127.0.0.1` | 從外部網段做 port scan | |
| 指標 | `METRICS_ALLOWED_CIDRS` 只含監控網段；`METRICS_TOKEN` 已換成正式值並同步給 Prometheus；Nginx 擋掉 `/metrics`（`security-recheck.sh --nginx-conf` 已驗證設定，這裡確認實際部署） | 外部 `curl https://…/metrics` 回 403／404 | |
| 帳號 | System Admin 只有必要人數；已停用離職與測試帳號；SSO 綁定名單正確（ADR-0013，不自動建帳號） | 使用者管理頁 | |
| 資料庫 | 平台使用受限 DB Role，而非 PostgreSQL 超級使用者（`SECURITY.md` 的已知風險，上線前處理或簽核接受風險） | `\du` 與連線字串 | |
| 備份 | 資料庫與 Gitea 備份已排程並做過還原演練（P7-d 完成後）；應用正式環境的備份目錄 `/data/backups/apps/` 有空間，並依〈應用正式環境的備份與還原〉演練過一次人工還原 | 看備份紀錄與演練報告 | |
| 稽核 | 稽核日誌（`audit_logs`）可查、append-only 觸發器存在；試跑一次登入失敗、權限變更，確認有紀錄 | 稽核頁 | |
| Agent 邊界 | Agent 讀不到應用正式資料（ADR-0004）；模型呼叫只經 AI Gateway；正式發布需人工核准（ADR-0008） | 抽測一個應用的發布流程（申請 → 核准 → 部署 → 手動回復，見〈應用的發布與回復〉；`RELEASE_REQUIRE_QA_PASSED` 的值是核定值） | |

### 簽核

| 日期 | 版本（git tag／commit） | 自動檢查結果（附 `--report` 檔） | 人工項目 | 簽核人 |
|---|---|---|---|---|
| | | | | |

## 災難復原手冊

P7-h（#60）。這份手冊給「平台或它的資料壞了、要從備份救回來」的情況；單純的服務重啟、應用發布失敗、版本回復不在範圍內（見〈異常紀錄與告警〉〈Maintenance Agent 與自動修復〉〈應用的發布與回復〉）。**目前沒有任何一次實際的災難復原演練紀錄**：下面的步驟由既有的備份與還原演練（`make restore-drill`、`make restore-gitea-drill`）與各步驟的說明組成，整條流程在正式主機上的實際耗時與問題要靠第一次演練取得（見〈演練紀錄表〉）。

### 目的與範圍

| 情境 | 影響 | 要用的備份 | 對應步驟 |
|---|---|---|---|
| 主機全毀（硬碟、整台機器遺失） | 全部服務停擺；volume 內的資料都在那顆磁碟上 | 異地的平台資料庫備份、Gitea 備份、registry 備份、`.env` | 見下方〈主機全毀的完整復原順序〉 |
| 平台資料庫損毀或被誤刪（主機還在） | 平台功能全部不可用或資料錯誤；應用的正式資料也在同一個資料庫（各應用的 `app_<code>` schema） | 平台資料庫備份 `jb-one-platform-<UTC 時間>.dump` | 〈備份與還原 › 正式還原（災難發生時）〉（[連結](#正式還原災難發生時)） |
| 單一應用的正式資料損毀（誤刪、被錯誤程式寫壞） | 只有該應用 | 該應用每次正式部署前的備份 `<BACKUP_DIR>/apps/<code>/<部署 id>.dump` | 〈應用正式環境的備份與還原 › 人工還原步驟〉（[連結](#人工還原步驟單一應用的正式-schema)） |
| Gitea 資料損毀（repo 遺失、SQLite 壞掉） | 新的 Project 建不出應用 repo、程式碼階段與合併建置失敗；已部署的服務不受影響 | Gitea 備份 `<BACKUP_DIR>/gitea/jb-one-gitea-<UTC 時間>.tar.gz` 與 `.manifest.json` | 下方〈只還原 Gitea〉 |
| 備份 volume `backups` 遺失（磁碟壞掉、誤刪 volume） | 平台、Gitea 與 registry 都沒有可用的備份，下一次災難無法復原 | 無；先確認是否有異地副本 | 立刻 `make backup-now`、`make backup-gitea-now`、`make backup-registry-now` 重新產生一份，並修正備份位置（見〈正式上線 runbook〉第 12 步） |

#### 只還原 Gitea

Gitea 的資料在 volume `gitea-data`（repo 與 SQLite）與 `gitea-config`（`app.ini`）。`gitea-drill` 只會解到**空目錄**，所以還原到正式 volume 要先把現有的兩個 volume 清空（或改用全新的 volume）：

```bash
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
# 1. 停 Gitea 與依賴它的服務，先確認要用的備份（備份 volume 內的檔名）
$COMPOSE stop gitea gitea-backup-worker api worker sandbox-worker
$COMPOSE exec ops-worker ls -lt /data/backups/gitea
# 2. 把壞掉的 volume 改名保留或刪除後重建（volume 名稱以 docker volume ls 為準，專案名稱 jb-one 時為 jb-one_gitea-data、jb-one_gitea-config）
docker volume rm jb-one_gitea-data jb-one_gitea-config
$COMPOSE run --rm --no-deps --entrypoint true gitea      # 以 Gitea 的 image 重建 volume，擁有者是 uid 1000
# 3. 解回兩個空 volume（步驟與參數同〈主機全毀的完整復原順序〉第 6 步）
# 4. 啟動並驗證
$COMPOSE up -d gitea gitea-backup-worker api worker sandbox-worker
```

驗證與記錄同第 6 步之後的檢查。`NEEDS_VERIFY`：還原到**正式** volume 的步驟（不是演練用的臨時 volume）要在第一次演練時由 owner 在正式主機實際跑過。

### RPO 與 RTO

| 名詞 | 定義 | 目標 | 依據 |
|---|---|---|---|
| RPO（Recovery Point Objective） | 災難發生時，可以接受遺失多久的資料 | 平台資料庫、Gitea 與 registry：**≤ 24 小時**；應用正式 schema：**到最近一次正式部署前**（每次部署前另有備份）。每天備份一次（預設 `BACKUP_SCHEDULE=02:30`），最壞情況是備份後一分鐘發生災難，遺失近 24 小時 | 每日備份的頻率 |
| RTO（Recovery Time Objective） | 從宣告災難到服務恢復的時間 | **建議 4 小時**（建議值，**待 owner 核定**） | 尚無實測資料；第一次演練後依實測調整 |

**RTO 估算**（未實測，僅供規劃）：新主機與 `.env` 約 1 小時、取回異地備份視大小與頻寬、平台資料庫與 Gitea 還原約 30 分鐘、registry 還原約等於把 `registry-data` 大小的 tar 解開一次（以 100 MB/s 估，每 10 GB 約 2 分鐘）＋服務重新部署與驗證約 1 小時。有 registry 備份後，程式碼服務的應用**不必重新建置與發布**（沒有備份時這一步與應用數成正比，且正式發布要人工核准，4 小時做不到）。

- 兩者都是**目標**，不是保證。RPO 最大的洞是「平台資料庫與 Gitea 的備份在同一台主機的 volume `backups`」：沒有異地副本時，主機全毀等於沒有備份，所以〈正式上線 runbook〉第 12 步要求把備份移到另一顆磁碟或異地同步。
- `BACKUP_SCHEDULE` 只有一個時間點，目前沒有一天多次備份的設定；RPO 要低於 24 小時需要另開票。
- 備份只涵蓋 PostgreSQL（平台資料庫與各應用 schema）、Gitea 與內部 registry。**沒有備份的東西**：`.env` 與 TLS 憑證（主機上的檔案）、Redis（佇列與快取，可重建）、Loki／Prometheus 的歷史資料、n8n 的 `n8n-data`（設定目錄；流程資料在 PostgreSQL，隨平台資料庫備份）、`attachments` 與 `knowledge` volume（上傳的附件與知識庫檔案）、`build-logs`、`qa-logs`。主機全毀後這些要接受遺失或另行備份。

### 量測方式

| 指標 | 怎麼量 | 起點與終點 |
|---|---|---|
| RPO 實測 | 災難發生時間 − 使用的備份的 manifest `created_at` | 平台備份看 `<備份檔>.manifest.json`（及還原演練報告的「備份時間」）；Gitea 看 `gitea/jb-one-gitea-….tar.gz.manifest.json`。兩份各算一次，取較大者 |
| RTO 實測 | 宣告災難的時間 → 恢復的時間 | 恢復＝主機上 `curl -fsS http://127.0.0.1:8000/health/ready` 回 200、可以用管理員帳號登入、Dashboard 數字合理 |
| 各步驟耗時 | 每一步開始與結束各記一次時間（`date -u`） | 停服務、取回備份、還原平台資料庫、還原 Gitea、還原 registry、migrate、啟動服務、重新部署程式碼服務、驗證 |

還原演練報告已有「還原耗時」（平台資料庫：`restore-drill-reports/restore-drill-*.md`；Gitea：`restore-gitea-drill-*.md`），可當作單項步驟的下限；整體 RTO 還包含取回備份、建新主機、等待人工操作的時間，**必須在演練時以牆上時間量**。

### 主機全毀的完整復原順序

在新主機從零復原。以下指令都在 repo 根目錄、正式組合（`COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"`）。

1. **新主機**：安裝 Docker Engine 與 Compose plugin（版本與舊主機相同或更新），依〈正式上線 runbook〉第 1 步開防火牆與 DNS（DNS 指向新位址需要時間，要提早處理）。
2. **取回 repo 與 `.env`**：`git clone` 取得與災難前**相同版本**的 repo（git tag／commit 記在〈簽核〉表）。`.env` 不在 git 裡，必須從**另外安全保存**的副本取回（密碼管理器或加密的異地保管）。這些值遺失就無法復原：

   | 變數 | 遺失的後果 |
   |---|---|
   | `SECRETS_ENCRYPTION_KEY` | 應用 repo 的 Agent token 與應用憑證解不開；要對每個應用重跑 `POST /api/v1/applications/{id}/repo/provision`、重新填寫憑證 |
   | `INTEGRATIONS_ENCRYPTION_KEY`（含 `INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS`） | 外部連線（SMTP、Teams webhook 等）的憑證解不開，要重新建立連線，通知與 n8n 流程都受影響 |
   | `SERVICE_SIGNING_SECRET` | 換新值後所有程式碼服務都要重新部署才拿得到新的衍生金鑰 |
   | `N8N_ENCRYPTION_KEY` | n8n 已存的 credential 解不開 |
   | `JWT_SECRET` | 所有登入階段失效，使用者重新登入即可；不會遺失資料 |
   | `RUNTIME_INTERNAL_SECRET`、`OPS_ALERT_WEBHOOK_TOKEN`、`METRICS_TOKEN`、`N8N_WEBHOOK_SECRET`、`INTERNAL_SERVICE_SECRET` | 可以重新產生，同步改相關服務即可 |
   | `POSTGRES_PASSWORD`、`RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD` | 新叢集可以設新值；但 `runtime`、`runtime_admin` 與應用角色的密碼要與新 `.env` 一致 |
   | `GITEA_ADMIN_TOKEN` | Gitea 的 SQLite 還原後 token 預期仍有效；不是的話 `make gitea-admin-token` 重新產生 |
   | TLS 憑證與私鑰（`NGINX_TLS_CERT_FILE`、`NGINX_TLS_KEY_FILE` 指的檔案） | 重新申請 |

   `.env` 的其他變數照〈正式上線 runbook〉第 3 步核對。
3. **取回異地的備份**：找最近一份平台資料庫備份（`.dump`＋`.manifest.json`）、最近一份 Gitea 備份（`.tar.gz`＋`.manifest.json`）、最近一份 registry 備份（`.tar`＋`.manifest.json`），以及需要還原單一應用時的 `apps/<code>/` 備份。放進新主機的 volume `backups`（volume 由 compose 建立，名稱以 `docker volume ls` 為準，專案名稱 `jb-one` 時為 `jb-one_backups`），並讓 ops-worker（uid 10001）讀寫得到：

   ```bash
   $COMPOSE up --no-start ops-worker        # 先讓 compose 建出 volume
   docker run --rm --user 0:0 --entrypoint sh \
     -v jb-one_backups:/data/backups -v /path/to/offsite:/src:ro \
     "$API_IMAGE:$API_IMAGE_TAG" \
     -c 'mkdir -p /data/backups/gitea /data/backups/registry &&
         cp /src/jb-one-platform-*.dump* /data/backups/ &&
         cp /src/jb-one-gitea-*.tar.gz* /data/backups/gitea/ &&
         cp /src/jb-one-registry-*.tar* /data/backups/registry/ &&
         chown -R 10001:10001 /data/backups && chown -R 1000:10001 /data/backups/gitea &&
         chmod 2770 /data/backups/gitea /data/backups/registry'
   ```

   Gitea 備份放在 `gitea/` 子目錄（擁有者 uid 1000、群組 10001、setgid 2770），與每日排程產生的權限相同（見〈Gitea 的備份與還原演練〉）。

   `NEEDS_VERIFY`：`API_IMAGE`、`API_IMAGE_TAG` 要先在 shell 設成 `.env` 的值，且 image 已能在新主機取得（拉取或載入）。
4. **起 PostgreSQL 與 Redis、建 runtime 角色**：`$COMPOSE up -d postgres redis`，等到 healthy。新叢集只有一個空的 `POSTGRES_DB`；`runtime`、`runtime_admin` 角色要依 migration 0010 建立（屬性與密碼見該 migration 與 `RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD`），這是〈正式還原（災難發生時）〉第 5 步已經寫明的前置作業。應用角色（`app_<code>_owner`、`app_<code>`）也在叢集層級、不在備份檔裡；新叢集要照 ADR-0020 的定義建立（見〈人工還原步驟〉第 5 步最後一段）。
5. **還原平台資料庫**：照〈正式還原（災難發生時）〉第 4～6 步。新主機的資料庫是空的，第 4 步「重建資料庫」可以略過；`pg_restore` 之後要補回 `--no-privileges` 沒還原的 GRANT（第 5 步已列出 migration 與內容）。這一步先不要啟動 web、api、worker。
6. **還原 Gitea**：把兩個空 volume 準備好（擁有者必須是 Gitea rootless 的 uid 1000），再用 api image 解回。`gitea-drill` 會**拒絕非空的目錄**，所以只能還原到空 volume：

   ```bash
   # 1) 用 gitea 服務建 gitea-data、gitea-config（擁有者 uid 1000），不啟動 Gitea
   $COMPOSE run --rm --no-deps --entrypoint true gitea
   # 2) 以 uid 1000 執行 gitea-drill，直接解到這兩個 volume（--file 省略時用最新的一份）
   docker run --rm --user 1000:1000 --group-add 10001 \
     -v jb-one_backups:/data/backups:ro \
     -v jb-one_gitea-data:/restore/gitea-data \
     -v jb-one_gitea-config:/restore/gitea-config \
     "$API_IMAGE:$API_IMAGE_TAG" \
     python -m jb_one_worker.backups gitea-drill \
       --file jb-one-gitea-<UTC 時間>.tar.gz \
       --data-dir /restore/gitea-data --config-dir /restore/gitea-config
   ```

   `--file` 是 `/data/backups/gitea/` 裡的檔名；`--group-add 10001` 才讀得到這個目錄。報告輸出 repo 數與 SQLite `repository` 筆數與 manifest 比對，結束碼 `0` 才算通過（`1` 不一致、`2` 無法執行）。備份檔含 Gitea 的 `app.ini`（內有 Gitea 內部金鑰）與所有程式碼，保管與傳輸要比照 `.env`。`NEEDS_VERIFY`：還原到正式 volume 的這組指令是照演練腳本（`infrastructure/deployment/restore-gitea-drill.sh`）的做法整理的，尚未在正式主機跑過。
7. **還原 registry**（程式碼服務的 image）：在啟動服務之前，把備份解到**空的** `registry-data`，再啟動 registry 確認 `app_versions` 引用的 digest 都在：

   ```bash
   $COMPOSE up --no-start registry          # 先讓 compose 建出空的 volume
   $COMPOSE --profile restore-drill run --rm --no-deps -v jb-one_registry-data:/restore/real \
     restore-registry-drill python -m jb_one_worker.backups registry-restore --data-dir /restore/real
   $COMPOSE up -d registry
   $COMPOSE --profile restore-drill run --rm --no-deps restore-registry-drill \
     python -m jb_one_worker.backups registry-drill --verify-only --url http://registry:5000
   ```

   兩個指令都可以加 `--file <檔名>` 指定備份（`/data/backups/registry/` 裡；預設最新的一份）。驗證的結束碼 `0` 才算通過；缺少的 image 只能重新走「合併建置 → 產生新版本 → 部署測試 → 申請發布」。image 回來後服務 container 不會自己出現：第 8 步啟動平台後，有程式碼服務的應用要對目前版本重新部署一次（不必重新建置）。沒有 registry 備份時，這些應用的服務起不來（找不到 image），只有純 DSL 的應用不受影響。`NEEDS_VERIFY`：上面的指令與重新部署尚未在真的主機跑過。
8. **啟動**：`$COMPOSE up -d`。若 image 比備份新，先 `COMPOSE="$COMPOSE" make migrate`（`make migrate` 預設只用開發組合，所以要傳 `COMPOSE`）。Nginx 需要 TLS 憑證與私鑰在主機上（第 2 步）。
9. **驗證**：
   - `docker compose -f docker-compose.yml -f docker-compose.prod.yml ps` 全部 healthy；`curl -fsS http://127.0.0.1:8000/health/ready` 回 200。
   - 管理員可以登入、Dashboard 數字合理、〈備份與還原 › 查看狀態〉看得到歷史備份紀錄。
   - Gitea：`make restore-gitea-drill` 的演練對象是備份檔而不是正式服務，驗證正式 Gitea 要看 `$COMPOSE exec gitea gitea admin user list`、建一個測試 Project 看應用 repo 能建立。
   - 應用：抽查兩個應用的正式環境能開啟（`GET /runtime/internal/apps/<code>/health?environment=production` 的 `status` 為 `ok`）。
   - 立即 `make backup-now`、`make backup-gitea-now`、`make backup-registry-now` 產生復原後的第一份備份。
10. **記錄**：填〈演練紀錄表〉（真的災難也要填）、寫維運紀錄，並針對遺失的東西（備份後的資料、registry）通知受影響的使用者。

### 演練紀錄表

| 日期 | 情境 | 使用的備份檔 | 備份時間 | 災難宣告時間 | 恢復時間 | RPO 實測 | RTO 實測 | 各步驟耗時 | 問題與改進 | 執行人 |
|---|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | 停服務：／還原 DB：／還原 Gitea：／還原 registry：／migrate：／啟動：／驗證： | | |

`NEEDS_VERIFY`：第一次實際演練由 owner 在正式主機執行後填入。

### 演練頻率

- 每季至少演練一次（建議在正式主機以外的測試主機做完整的「主機全毀」情境；在正式主機只做不影響服務的 `make restore-drill`、`make restore-gitea-drill`、`make restore-registry-drill`）。
- 每次升級 PostgreSQL 或 Gitea 大版本之後也要演練（PostgreSQL 大版本也要同步改 `apps/api/Dockerfile` 的 `PG_CLIENT_MAJOR`，見〈備份與還原 › 常見問題〉）。
- 每次演練的耗時與問題寫進上面的表，改進項目要有人負責與期限。

## 內部試行兩週檢查清單

內部試行是正式上線前的最後一道驗證：用真實的使用者與應用，連續兩週觀察平台的穩定度與維運機制是否真的有用。結果是〈go／no-go 判斷表〉的主要證據之一。

### 目的、範圍與角色

- **目的**：在小範圍的真實使用下，確認功能驗收、備份、通知、觀察期自動回復、Maintenance Agent 與值班流程在日常運作中成立，並找出壓測與驗收測不到的問題。
- **範圍**：挑 1～2 個部門、2～3 個真實應用（含至少一個有程式碼服務的應用、至少一個有簽核流程的應用）；試行期間不開放其他部門。
- **角色**：

| 角色 | 職責 |
|---|---|
| 試行負責人 | 統籌每日檢查、收集使用者回報、每週與試行結束時彙整紀錄、提出結案或延長 |
| IT Admin 值班 | 處理異常紀錄（critical／high 要有人確認與處理）、備份與觀察期異常、核准程式碼類發布；至少兩位（發布核准需要另一位 IT Admin，見〈應用的發布與回復 › 核准發布〉） |
| Project Owner | 各試行應用的負責人：核准發布、回報使用者問題、確認自動回復後的狀態 |

### 開始前檢查（Day 0）

| 項目 | 怎麼確認 | 完成 |
|---|---|---|
| 正式上線 runbook 全部步驟完成 | 〈正式上線 runbook〉每一步的「預期結果」 | |
| 備份與兩個還原演練通過 | `make backup-now`、`make backup-gitea-now`、`make restore-drill`、`make restore-gitea-drill` 的報告（`restore-drill-reports/`） | |
| 通知路由已設定且收到測試通知 | 「維運中心 › 維運設定」設定各嚴重度送平台內／Teams／Email，並指定 Teams（`teams_webhook`）與 Email（`smtp`）外部連線；實際寄出一則測試並在 Teams 與信箱確認收到 | |
| A12 Maintenance Agent 狀態已決定 | 啟用或停用已記錄；啟用時確認「暫停自動修復」總開關與每小時上限（見〈Maintenance Agent 與自動修復 › 啟用〉）。建議試行第一週先暫停自動修復只診斷，確認建議合理再打開 | |
| 觀察期設定 | 預設 10 分鐘（`PROD_OBSERVATION_MINUTES`，維運設定頁可改）、每 60 秒檢查（`PROD_OBSERVATION_INTERVAL_SECONDS`）、連續失敗 3 次回復（`PROD_OBSERVATION_FAILURE_THRESHOLD`）；確認值已核定 | |
| 資安複檢已簽核 | 〈正式上線前資安複檢清單 › 簽核〉 | |
| 值班表與聯絡窗口 | 試行兩週每天誰值班、critical 異常下班時間怎麼找到人 | |
| 試行使用者已通知 | 範圍、已知限制、回報問題的窗口 | |

### 每日檢查

| 項目 | 怎麼看 | 正常標準 |
|---|---|---|
| 未關閉異常數 | 「維運中心 › 異常紀錄」；`GET /api/v1/ops/incidents?open_only=true` | critical、high 都已有人「確認」且有處理中的負責人；沒有超過 1 天未處理的 critical／high |
| 前一天備份：平台資料庫 | Dashboard「最近一次備份」；`GET /api/v1/ops/backups` | 最近一次 `succeeded`（kind=postgres），時間在 24 小時內 |
| 前一天備份：Gitea | 同上（`backup_runs.kind=gitea`） | 最近一次 `succeeded`，repo 數與 manifest 的 `repository_count` 合理（不會無故減少） |
| Trivy 弱點資料庫新鮮度 | `docker compose -f docker-compose.yml -f docker-compose.prod.yml exec ops-worker cat /data/trivy-db/jb-one-refresh.json` 看 `downloaded_at` | 距今不超過 `SECURITY_DB_REFRESH_HOURS`（24 小時）加一個檢查間隔；沒有 `SECURITY_DB_STALE` 的建置失敗 |
| AI 成本與預算 | 「維運中心 › 系統監控」的 AI Gateway 區塊；`GET /api/v1/ops/overview`；週報的「Token 與成本」 | 本月累計在 `AI_MONTHLY_BUDGET_TWD`（核定值）內，沒有「AI 成本異常」異常 |
| 佇列積壓 | 系統監控頁的佇列；Grafana 的平台總覽 | 沒有「佇列積壓」異常；任務在合理時間內結束 |
| 觀察期結果 | 各應用「發布」分頁的部署紀錄：當天有沒有 `triggered_by=maintenance`、`rollback_reason` 以 `observation：` 開頭的回復；異常紀錄有沒有 `app_observation_failed`、`app_unhealthy`、`code_service_unhealthy` | 有回復的每一次都已和 Project Owner 確認原因；沒有未處理的 `app_observation_failed` |
| 使用者回報的問題 | 試行負責人收集（表單、信件或群組） | 每一件都有紀錄、負責人與處理狀態；沒有重複出現的未修問題 |

### 每週檢查

| 項目 | 怎麼看 | 正常標準 |
|---|---|---|
| 維運週報 | 「維運中心 › 維運報告」（每週一產生上週的報告，見〈維運報告〉） | 週報有產生；可用性、異常數、MTTR 已檢視並寫入下方紀錄 |
| 自動修復成功率 | 週報的「自動修復與誤報」 | 有執行的修復中驗證通過的比例不低於試行負責人與 IT 主管事先約定的值（建議 80%，**待核定**）；失敗的每一筆都有人看過原因 |
| 誤報率 | 同上 | 誤報多的規則已調整閾值或停用（〈異常紀錄與告警 › 調整告警規則與靜音〉） |
| 壓測是否需重跑 | 這兩週是否改過影響效能的設定、資料量是否明顯增加（週報「容量趨勢」） | 沒有大改動就不用重跑；有的話依〈效能測試〉重跑並與 go／no-go 門檻比對 |
| 備份還原 | 每週至少一次 `make restore-drill`、`make restore-gitea-drill`（在正式主機，不影響服務） | 兩份報告都是「通過」 |

### 兩週紀錄表

每天一列。`NEEDS_VERIFY`：試行由 owner 安排，實際數字試行時填。

| 日期 | 異常數（critical／high／medium／low） | 自動修復次數與成功 | 觀察期回復次數 | 備份結果（postgres／gitea） | 使用者回報 | 值班人 | 備註 |
|---|---|---|---|---|---|---|---|
| Day 1 | | | | | | | |
| Day 2 | | | | | | | |
| Day 3 | | | | | | | |
| Day 4 | | | | | | | |
| Day 5 | | | | | | | |
| Day 6 | | | | | | | |
| Day 7 | | | | | | | |
| Day 8 | | | | | | | |
| Day 9 | | | | | | | |
| Day 10 | | | | | | | |
| Day 11 | | | | | | | |
| Day 12 | | | | | | | |
| Day 13 | | | | | | | |
| Day 14 | | | | | | | |

### 結案條件

試行同時滿足下列才可以結案、進入〈go／no-go 判斷表〉：

- 連續 14 天都有填紀錄表，沒有跳過的日子。
- 沒有未解決的 critical 異常；high 異常都有處理結論。
- 每日備份（平台資料庫與 Gitea）連續成功，沒有中斷超過 24 小時。
- 觀察期回復的每一次都有原因與處置，且沒有同一個原因重複發生。
- 使用者回報的問題都有結論（修好、接受風險或列入後續待辦並有期限）。
- 試行負責人填寫結案摘要（可用性、異常總數與 MTTR、自動修復成功率、使用者滿意度或意見）並附在 go／no-go 表的證據欄。

未達成時延長試行（不超過兩週）或判定 no-go，不可只調整標準讓它過關。

## go／no-go 判斷表

正式上線前由 IT 主管與 Project Owner 逐項判定。**判定結果與證據連結要填實際值**；下表的「門檻」是這份文件建議的值，標示「建議」的需要 owner 核定。

### 判斷表

| 類別 | 條件 | 怎麼量 | 門檻 | 必要 | 結果（通過／不通過／例外核准） | 證據連結 |
|---|---|---|---|---|---|---|
| 功能驗收 | MVP 驗收流程全部通過 | 依 [MVP_ACCEPTANCE.md](MVP_ACCEPTANCE.md) 的 14 個步驟，在正式環境或同等環境執行並填結果回報範本 | 每一步 PASS（FAIL 要有結論） | 是 | | |
| 資安 | 資安複檢簽核 | 〈正式上線前資安複檢清單〉自動檢查 `--strict` 全通過、人工項目逐項簽核；`SECURITY.md` 的已知風險有接受或處理的紀錄 | 沒有「失敗」或「略過」；人工項目全部簽名 | 是 | | |
| 備份 | 平台資料庫與 Gitea 每日備份連續成功 | `backup_runs`（kind=postgres、gitea）連續 14 天 `succeeded` | 無缺漏 | 是 | | |
| 備份 | 兩個還原演練通過 | `make restore-drill`、`make restore-gitea-drill` 在正式主機的報告 | 結束碼 `0` | 是 | | |
| 備份 | 備份存在於另一顆磁碟或異地 | 備份 volume 的實際位置與異地副本的最近一份 | 與主機資料磁碟分離 | 是 | | |
| 災難復原 | 災難復原演練的 RTO、RPO 達標 | 〈演練紀錄表〉的實測值 | RPO ≤ 24 小時；RTO ≤ 4 小時（建議值，待 owner 核定） | 是 | | |
| 故障演練 | 停掉程式碼服務，平台自動處理 | 在 MVP 應用上停掉程式碼服務 container，看異常紀錄時間軸：偵測（`code_service_unhealthy`）→ Maintenance Agent 診斷 → `restart_code_service` → 驗證 | 服務自動恢復，過程在異常紀錄看得見 | 是 | | |
| 故障演練 | 發布一個健康檢查必失敗的版本，觀察期自動回復 | 發布健康檢查必失敗的版本，觀察期內連續失敗 3 次 | 自動回復上一版（`triggered_by=maintenance`、`rollback_reason` 以 `observation：` 開頭）、Project Owner 收到通知、寫稽核 | 是 | | |
| 故障演練 | 讓任務卡住，平台自動處理 | 讓一個 Agent 任務在同一階段超過逾時 × 2，看異常與 `rerun_task` | 異常建立、Maintenance Agent 重跑並驗證，或在拒絕時轉人工並通知 | 是 | | |
| 效能 | 壓測 P95 達標 | 依〈效能測試〉的「判定與報告」跑一次，報告整體「通過」 | 100 同時使用者、10 同時 AI 任務、API P95 < 500 ms、頁面 P95 < 3 秒、錯誤率 < 1%、SSE 100% 保持 | 是 | | |
| 試行 | 兩週內沒有未解決的 critical | 〈兩週紀錄表〉與異常紀錄 | 0 筆未解決 critical；high 都有結論 | 是 | | |
| 可用性 | 試行期間可用性 | 週報的可用性（依 `service_unhealthy` 異常估算，見〈維運報告〉） | ≥ 99%（建議值；規格書的長期目標為 99.5%，核定值由 owner 決定） | 是 | | |
| 通知 | 通知管道實測 | 維運設定頁設定的 Teams 與 Email 各實際收到一則 critical 測試通知 | 兩個管道都收到 | 是 | | |
| 上線前置 | #142 的 sandbox base image 與 Trivy DB 驗證完成 | `gh issue view 142` 的四項驗收：新 base image 通過 `trivy_image`、amd64 sandbox-security 建置成功、Trivy DB 更新成功且無 `SECURITY_DB_STALE`、真建置三項掃描結果可見 | #142 驗收條件全部勾選 | 是 | | |
| 上線前置 | n8n owner 驗證完成 | [integrations/n8n/README.md](../integrations/n8n/README.md) 的「owner 驗證」兩節（平台節點 8 項與真 compose） | 全部通過或例外有紀錄 | 是 | | |
| 營運 | 值班與聯絡窗口確定 | 值班表、critical 異常的升級流程與聯絡人 | 上線後第一週有人 24 小時可聯絡 | 是 | | |
| 營運 | 回退計畫確認 | 〈正式上線 runbook〉第 15 步 | 有負責人、有演練或書面確認 | 是 | | |

### 判斷規則

- **任何「必要」項目不通過就 no-go**，不因為其他項目表現好而抵銷。
- 「不通過」的項目修正後重新量測並更新證據；不可只改結果欄而沒有新的證據。
- **例外核准**：必要項目暫時無法達成時，要由 **IT 主管與 Project Owner 一起簽核**，並在證據欄記錄：不通過的原因、風險、補償措施、處理期限與負責人。例外有期限，到期要重新判定。
- 判定 no-go 時，記錄原因與重新評估的日期；判定 go 時，同時確定上線日期與〈正式上線 runbook〉的負責人。

### 簽核表

| 日期 | 版本（git tag／commit、`API_IMAGE_TAG`、`WEB_IMAGE_TAG`） | 決定（go／no-go） | 例外核准（項目、期限） | 簽核人（IT 主管、Project Owner） |
|---|---|---|---|---|
| | | | | |

## 正式上線 runbook

照順序執行，每一步的「預期結果」都確認後才做下一步。正式環境的指令都用 `docker compose -f docker-compose.yml -f docker-compose.prod.yml`（以下簡寫成 `$COMPOSE`，先 `COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"`）；`make` 目標預設用開發組合，要對正式組合執行時傳 `COMPOSE="…"`。需要 owner 在真環境執行、本票無法驗證的步驟標 `NEEDS_VERIFY`。

### 1. 主機與網路

| 項目 | 內容 |
|---|---|
| 指令或動作 | 準備 Linux 主機與 Docker；防火牆只對外開 443（80 只做轉址到 https）；DNS 把網域指向主機；PostgreSQL、Redis、Prometheus、Alertmanager、Loki 不對外（prod 組合只有 nginx 發布 80／443） |
| 預期結果 | 從外部網段 port scan 只看到 80、443；`dig <網域>` 指到主機 |
| 出錯怎麼辦 | 看到其他 port：檢查防火牆與 `docker compose ps` 的 port 發布；DNS 還沒生效先在 hosts 暫時指定做後續步驟 |

### 2. 取得 image

| 項目 | 內容 |
|---|---|
| 指令或動作 | api 與 web image 由 CI 建置並以版本 tag 發布，照 `docker-compose.prod.yml` 檔頭：`.env` 設 `API_IMAGE`、`API_IMAGE_TAG`、`WEB_IMAGE`、`WEB_IMAGE_TAG`（固定版本，不可用 latest）。api image 建置時帶 `--build-arg ENGINE_VERSION=<git commit>`；web image 建置時帶 `--build-arg NEXT_PUBLIC_API_URL=<對外 https origin>`、`--build-arg NEXT_PUBLIC_RUNTIME_URL=<同一個 origin>`，要開 SSO 另帶 `--build-arg NEXT_PUBLIC_SSO_ENABLED=true`。`NEXT_PUBLIC_*` 在建置時寫進前端，之後改環境變數無效 |
| 預期結果 | 兩個 image 能在主機取得（`docker image inspect <image>:<tag>` 或拉取成功） |
| 出錯怎麼辦 | 前端連到錯的 API 位址：web image 要重建重發，不是改 `.env`；CI 因帳單停擺時 Actions 不啟動 runner，改在本機驗證後以相同流程建置（`NEEDS_VERIFY`：正式 image 的建置與推送由 owner 執行） |

### 3. `.env`

| 項目 | 內容 |
|---|---|
| 指令或動作 | `cp .env.example .env`，把所有範例值（`change-me…`、`dev-only…`）換成正式值；缺少必填變數時 `$COMPOSE config` 會在這一步失敗 |
| 預期結果 | `$COMPOSE config --quiet` 沒有錯誤 |
| 出錯怎麼辦 | 錯誤訊息會指出缺哪個變數；不要用範例值湊數（後端不會拒絕 `change-me` 開頭的密碼，見〈正式上線前資安複檢清單〉） |

prod 必填變數（`docker-compose.prod.yml` 與基底 compose 的 `:?`，缺任何一個 `config` 都會失敗）：

| 類別 | 變數 | 備註 |
|---|---|---|
| image | `API_IMAGE`、`API_IMAGE_TAG`、`WEB_IMAGE`、`WEB_IMAGE_TAG` | 固定版本 |
| 資料庫與快取 | `POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`、`REDIS_PASSWORD` | |
| runtime 資料庫角色 | `RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD` | 至少 16 字元英數與 `-_`；`make migrate` 與 runtime 用 |
| 登入與網址 | `JWT_SECRET`（≥ 32 字元）、`CORS_ORIGINS`、`FRONTEND_URL` | 後兩者是對外 https origin |
| 加密與簽章 | `SECRETS_ENCRYPTION_KEY`、`SERVICE_SIGNING_SECRET`（皆 ≥ 32 字元）、`INTEGRATIONS_ENCRYPTION_KEY`（base64 32 bytes） | **另外安全保存，遺失無法復原**（見〈災難復原手冊〉） |
| 內部介面 | `RUNTIME_INTERNAL_SECRET`（≥ 32 字元，api、worker、runtime 同一個值） | `INTERNAL_SERVICE_SECRET` 不強制，沒設定時 n8n 平台節點呼叫的內部端點回 503，**要用 n8n 平台節點就要設** |
| 監控與告警 | `METRICS_TOKEN`、`OPS_ALERT_WEBHOOK_TOKEN`（皆 ≥ 16 字元）、`GRAFANA_ADMIN_PASSWORD` | |
| Gitea | `GITEA_ROOT_URL`（對外網址，結尾加 `/`） | `GITEA_ADMIN_TOKEN` 首次啟動後再填（第 8 步） |
| n8n | `N8N_ENCRYPTION_KEY`（≥ 32 字元，**遺失無法復原**）、`N8N_WEBHOOK_SECRET`（≥ 32 字元）、`N8N_DB_PASSWORD`、`N8N_EDITOR_BASE_URL`（API 對外網址＋`/api/v1/automation/n8n/`） | |
| Nginx | `NGINX_TLS_CERT_FILE`、`NGINX_TLS_KEY_FILE`（主機檔案路徑） | |
| 程式碼服務 | `DOCKER_SOCKET_GID`、`SANDBOX_PYTHON_IMAGE`、`SANDBOX_NODE_IMAGE`、`SANDBOX_POSTGRES_IMAGE`、`SANDBOX_SECURITY_IMAGE` | base image 的 tag 一律固定 |

另外要確認（不是 `:?` 必填，但上線需要）：`SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`、`SEED_ADMIN_EMPLOYEE_NO`、`SEED_ADMIN_USERNAME`（第 7 步建初始管理員，建完改密碼或清除）、`AI_MONTHLY_BUDGET_TWD`（核定值）、AI 供應商的 API Key、`NGINX_EDGE_IP` 與 `EDGE_SUBNET`（要改兩個一起改）、`GITEA_BACKUP_ENABLED`（預設 `true`）。**`.env` 本身要另外安全保存**（不進 git、不放在備份 volume 裡），並限制讀取權限。

### 4. Nginx 與 TLS 憑證

| 項目 | 內容 |
|---|---|
| 指令或動作 | 依〈Nginx 反向代理（正式環境）〉與 [infrastructure/nginx/README.md](../infrastructure/nginx/README.md)：把憑證鏈與私鑰放在主機上只有 root 讀得到的位置，`.env` 設 `NGINX_TLS_CERT_FILE`、`NGINX_TLS_KEY_FILE`；container 以 uid 101 執行，兩個檔案要讓它讀得到（例如 `chmod 0644 fullchain.pem`、`chown 101 privkey.pem && chmod 0400 privkey.pem`）；`CORS_ORIGINS`、`FRONTEND_URL` 與 web image 的 `NEXT_PUBLIC_*` 都用同一個對外 origin |
| 預期結果 | 第 7～10 步啟動服務後，`curl -I http://<網域>` 回 301 到 https、`curl -I https://<網域>` 回 200；`./scripts/security-recheck.sh --nginx-conf infrastructure/nginx` 通過 |
| 出錯怎麼辦 | nginx 起不來：看 `$COMPOSE logs nginx`，多半是憑證路徑或權限。更新憑證後 `$COMPOSE restart nginx`。憑證 30 天內到期要先換 |

### 5. sandbox base image（#142）

| 項目 | 內容 |
|---|---|
| 指令或動作 | 在 sandbox-worker 連的那個 Docker 上：改 `.env` 的 `SANDBOX_PYTHON_IMAGE`、`SANDBOX_NODE_IMAGE`、`SANDBOX_SECURITY_IMAGE` 的 tag（各加一，例如 `…-1` 改 `…-2`），再 `make sandbox-images`（Makefile 的預設值與 `.env` 要一致，必要時以 `make sandbox-images SANDBOX_PYTHON_IMAGE=… SANDBOX_NODE_IMAGE=… SANDBOX_SECURITY_IMAGE=…` 傳入）。接著用 Trivy 對新 base image 檢查 `--ignore-unfixed` 下沒有 ≥ high 的 finding，並在 **amd64** 主機確認 `jb-one/sandbox-security` 建置成功（checksum 通過）。驗證指令照〈弱點資料庫（Trivy DB） › 驗證指令〉與 `gh issue view 142`。設定 `DOCKER_SOCKET_GID`＝`stat -c %g /var/run/docker.sock` |
| 預期結果 | 三個 image 建置成功；Trivy 對新 base image 無 ≥ high；唯讀快取＋無網路＋非 root 的掃描列出弱點表而沒有資料庫或網路錯誤；#142 的四項驗收勾選 |
| 出錯怎麼辦 | 新 base image 仍有 ≥ high：決定是否把判定改成只看服務自己加的套件（需另開票，見 #142）；`SANDBOX_UNAVAILABLE`：確認 tag 與 `.env` 一致；多個應用同時被同一個 CVE 擋：重建 base image |

`NEEDS_VERIFY`：整步由 owner 在正式主機（Linux、amd64）執行，結果貼回 #142。

### 6. Trivy 弱點資料庫

| 項目 | 內容 |
|---|---|
| 指令或動作 | `$COMPOSE up -d` 起來之後（ops-worker 在跑）：`COMPOSE="$COMPOSE" make security-db-refresh`；再 `$COMPOSE exec ops-worker cat /data/trivy-db/jb-one-refresh.json` |
| 預期結果 | 輸出 `refreshed：下載完成`；`downloaded_at` 是剛剛的時間；建置不再出現 `SECURITY_DB_STALE` |
| 出錯怎麼辦 | 照〈弱點資料庫（Trivy DB） › 常見問題〉：看 `$COMPOSE logs ops-worker \| grep security_db`；離線環境設 `SECURITY_DB_REPOSITORY` 或手動複製資料庫到 volume `jb-one-trivy-db` |

### 7. 資料庫

| 項目 | 內容 |
|---|---|
| 指令或動作 | `COMPOSE="$COMPOSE" make migrate`（正式組合要傳 `COMPOSE`，否則用到開發組合；migrate 服務需要 `RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD`）；`COMPOSE="$COMPOSE" make seed`（冪等；用 `migrate` 服務執行，有設定 `SEED_ADMIN_*` 時建立初始 System Admin，含 `$` 的值在 `.env` 要用單引號）；用該帳號登入後改密碼，並清除 `.env` 的 `SEED_ADMIN_PASSWORD` |
| 預期結果 | `$COMPOSE run --rm api alembic -c /srv/database/alembic.ini current` 為最新版本；seed 輸出「已建立初始 System Admin」；管理員可以登入 |
| 出錯怎麼辦 | migrate 失敗不要硬繼續：看錯誤訊息，必要時依〈正式還原（災難發生時）〉從備份還原再重試；應用啟動不會自動 migrate。seed 輸出「略過建立初始 System Admin」：確認 `.env` 有 `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`，且 image 與 compose 檔是同一版。知識文件上傳回 500：確認 volume `knowledge` 的擁有者是 10001（修法見 `docs/DEVELOPMENT.md`「啟動」） |

### 8. Gitea

| 項目 | 內容 |
|---|---|
| 指令或動作 | `$COMPOSE up -d gitea` 後，照 `docs/DEVELOPMENT.md`「Gitea 首次設定」：`COMPOSE="$COMPOSE" make gitea-admin-token`（預設管理員帳號 `jb-one-admin`，已存在則略過）印出管理 token，填進 `.env` 的 `GITEA_ADMIN_TOKEN`，再 `$COMPOSE up -d` 讓 api 與 worker 重新讀取 |
| 預期結果 | 建立一個 Project，應用 repo 建立成功（不是 `GIT_NOT_CONFIGURED`） |
| 出錯怎麼辦 | repo 記為待重試：確認 `GITEA_ADMIN_TOKEN` 與 `GITEA_URL`（compose 內預設 `http://gitea:3000`）；`$COMPOSE logs gitea` |

### 9. n8n

| 項目 | 內容 |
|---|---|
| 指令或動作 | 照 [integrations/n8n/README.md](../integrations/n8n/README.md)：`N8N_ENCRYPTION_KEY`、`N8N_DB_PASSWORD`、`N8N_WEBHOOK_SECRET`、`N8N_EDITOR_BASE_URL`（及要用平台節點時的 `INTERNAL_SERVICE_SECRET`）已設定；`$COMPOSE up -d` 後依「owner 驗證（真 compose）」確認 `n8n`、`event-dispatcher` healthy、`n8n-db-init` 與 `n8n-import` exited (0)、無簽章的 webhook 回 401，再依「owner 驗證（真 n8n／SMTP／Teams）」的 8 項逐項確認 |
| 預期結果 | 確認一份文件後 `event-dispatcher` 有 `automation_event_delivered`、n8n 的 Executions 有成功的執行；停 n8n 時事件留在 pending，恢復後補投 |
| 出錯怎麼辦 | 依 README 的疑點與「回應與重試」；`n8n-import` 失敗時用 README 的手動匯入方式。`n8n` 記錄 `permission denied`：確認 `n8n-db-init` exited (0)（它給 n8n 角色資料庫的 `CREATE`，每次 `up` 重跑）。`n8n-nodes-build` 找不到 `tsc`：確認主機上的 `integrations/n8n/build-nodes.sh` 是新版（`npm ci --include=dev`） |

`NEEDS_VERIFY`：README 列出的真 n8n、SMTP、Teams 驗證都要 owner 在真環境完成，go／no-go 表有對應項目。

### 10. 監控

| 項目 | 內容 |
|---|---|
| 指令或動作 | `.env` 的 `COMPOSE_PROFILES=monitoring`（或 `$COMPOSE --profile monitoring up -d`）；確認 `METRICS_TOKEN`、`OPS_ALERT_WEBHOOK_TOKEN`、`GRAFANA_ADMIN_PASSWORD` 已設定（不是範例值）；Grafana 只綁 `127.0.0.1`，要對外時經反向代理加 HTTPS |
| 預期結果 | `make monitoring-check` 通過；Prometheus 的目標都是 up；平台的「維運中心 › 系統監控」有數字；人為讓一條規則觸發能在異常紀錄看到（Alertmanager → 平台 webhook） |
| 出錯怎麼辦 | 告警沒變成異常紀錄：照〈異常紀錄與告警 › 常見問題〉（密鑰不一致最常見）；Grafana 密碼只在第一次建立 volume 時生效，之後用 `grafana cli admin reset-admin-password` |

### 11. 維運設定

| 項目 | 內容 |
|---|---|
| 指令或動作 | 在「維運中心 › 維運設定」：決定 A12 是否啟用（Agent 管理頁；見〈Maintenance Agent 與自動修復 › 啟用〉）與「暫停自動修復」總開關、每小時上限；確認發布觀察期（預設 10 分鐘、60 秒檢查一次、連續失敗 3 次回復）；設定各嚴重度的通知路由（預設 critical／high 送平台內、Teams、Email，medium／low 只送平台內），並建立 `teams_webhook` 與 `smtp` 外部連線供通知使用。**實際寄一則測試**到 Teams 與 Email |
| 預期結果 | Teams 頻道與信箱都收到測試通知；ops-worker 每分鐘寄出、失敗重試 3 次，沒有積壓在待寄狀態 |
| 出錯怎麼辦 | 沒收到：確認外部連線已指定（沒有指定就不會送外部管道）、SMTP 或 webhook 位址可從主機連到、`$COMPOSE logs ops-worker`；外部連線的憑證依賴 `INTEGRATIONS_ENCRYPTION_KEY` |

`NEEDS_VERIFY`：Teams 與 Email 的真實寄送由 owner 在真環境確認。

### 12. 備份驗證

| 項目 | 內容 |
|---|---|
| 指令或動作 | 依序：`COMPOSE="$COMPOSE" make backup-now`、`COMPOSE="$COMPOSE" make backup-gitea-now`、`COMPOSE="$COMPOSE" ./infrastructure/deployment/restore-drill.sh`（即 `make restore-drill` 的正式組合）、`COMPOSE="$COMPOSE" ./infrastructure/deployment/restore-gitea-drill.sh`（即 `make restore-gitea-drill`）、`COMPOSE="$COMPOSE" make backup-registry-now`、`COMPOSE="$COMPOSE" bash ./infrastructure/deployment/restore-registry-drill.sh`（即 `make restore-registry-drill`）。volume `backups` 改到另一顆磁碟，或把備份檔同步到異地，並確認異地副本能被取回 |
| 預期結果 | 六個指令都成功；三份報告在 `restore-drill-reports/`，結束碼 `0`；`GET /api/v1/ops/backups` 有 `postgres`、`gitea`、`registry` 三種紀錄；異地有最近一份備份 |
| 出錯怎麼辦 | 照〈備份與還原 › 常見問題〉與報告內的原因；演練「不通過」就是 no-go 項目，不可帶著上線 |

`NEEDS_VERIFY`：正式主機上的實際結果與異地同步由 owner 驗證。

### 13. 資安複檢

| 項目 | 內容 |
|---|---|
| 指令或動作 | `./scripts/security-recheck.sh --base-url https://<網域> --nginx-conf infrastructure/nginx --strict --report recheck.md`（權限矩陣測試需要全新、可丟棄的資料庫，環境準備見〈正式上線前資安複檢清單 › 自動檢查〉）；人工項目逐項簽核 |
| 預期結果 | 沒有 `[失敗]` 或 `[略過]`；〈簽核〉表填妥並附 `recheck.md` |
| 出錯怎麼辦 | 照〈正式上線前資安複檢清單〉的失敗代表欄處理；已知會失敗的項目（例如 Python 相依弱點）要先升級或記錄例外 |

### 14. 煙霧測試

| 項目 | 內容 |
|---|---|
| 指令或動作 | 以真實帳號依序：登入 → 建立 Project → AI 生成一個小應用並部署到測試環境 → 申請發布 → 核准（程式碼類要兩位 IT Admin）→ 正式環境可以開啟使用 → 觀察期（預設 10 分鐘）通過；再手動回復一次演練（〈應用的發布與回復 › 手動回復正式環境〉）。完整的功能驗收依 [MVP_ACCEPTANCE.md](MVP_ACCEPTANCE.md) |
| 預期結果 | 每一步成功；正式環境的畫面可登入操作；觀察期結束沒有異常；手動回復後回到前一版 |
| 出錯怎麼辦 | 發布失敗：照〈應用的發布與回復 › 常見問題〉；觀察期自動回復了：看部署紀錄的 `rollback_reason` 與異常紀錄，確認原因後再發布 |

### 15. 宣告上線與回退計畫

| 項目 | 內容 |
|---|---|
| 指令或動作 | 填〈go／no-go 判斷表〉的簽核表後宣告上線並通知使用者。上線後**第一週加強值班**：每天檢查〈內部試行兩週檢查清單 › 每日檢查〉的項目，critical／high 異常當天處理 |
| 預期結果 | 第一週沒有未處理的 critical；每日備份成功；使用者問題有窗口 |
| 出錯怎麼辦 | 見下方回退計畫 |

**整個平台要回退時**：

1. 通知使用者停機，`$COMPOSE stop web api worker ops-worker`（保留 PostgreSQL）。
2. 先 `COMPOSE="$COMPOSE" make backup-now` 留一份回退前的備份。
3. 把 `.env` 的 `API_IMAGE_TAG`、`WEB_IMAGE_TAG` 改回前一個版本，`$COMPOSE up -d`。
4. 前一個版本的程式如果相容目前的資料庫結構，到此為止；**migration 不一定可逆**（沒有 `downgrade`，或 downgrade 會遺失資料）時不要用 `alembic downgrade` 硬退，改依〈正式還原（災難發生時）〉從上線前（第 12 步產生）的備份還原平台資料庫，並接受備份之後的資料遺失，通知受影響的使用者。
5. 還原後依〈正式還原（災難發生時）〉第 6～8 步驗證、恢復服務與記錄。應用正式資料損毀時另依〈應用正式環境的備份與還原 › 人工還原步驟〉。
