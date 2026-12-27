# infrastructure/deployment

正式環境部署與維運腳本。部署本身用 repo 根目錄的 `docker-compose.yml`＋`docker-compose.prod.yml`，步驟見 [`docs/OPERATIONS.md`](../../docs/OPERATIONS.md)〈正式上線 runbook〉。

| 腳本 | 用途 | 說明 |
|---|---|---|
| `restore-drill.sh` | 平台資料庫還原演練（#46）：臨時 PostgreSQL 還原最近一次備份，比對資料表數與每表筆數 | `make restore-drill`；[OPERATIONS.md](../../docs/OPERATIONS.md)〈還原演練〉 |
| `restore-gitea-drill.sh` | Gitea 還原演練（P7-h #60）：最近一次 Gitea 備份解到臨時 volume、比對 repo 數與資料庫筆數、啟動臨時 Gitea 確認開得起來 | `make restore-gitea-drill`；[OPERATIONS.md](../../docs/OPERATIONS.md)〈Gitea 的備份與還原演練〉 |
| `restore-registry-drill.sh` | 內部 registry 還原演練（#159）：最近一次 registry 備份解到臨時 volume、啟動臨時 registry、逐一確認 `app_versions` 引用的 digest | `make restore-registry-drill`；[OPERATIONS.md](../../docs/OPERATIONS.md)〈registry 的備份與還原演練〉 |

三支都用 compose profile `restore-drill` 的臨時服務，結束時刪除臨時資料，不碰正式資料；報告存在 `restore-drill-reports/`（`.gitignore`）。正式環境加 `COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"`。
