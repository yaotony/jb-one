# infrastructure/docker

compose 檔依規格書第八章放在 repo 根目錄：

| 檔案 | 用途 |
|---|---|
| `docker-compose.yml` | 基底：postgres（pgvector/pgvector:0.8.7-pg18-trixie）、redis（redis:8.12.2-trixie）、api |
| `docker-compose.override.yml` | 開發：api 從原始碼 build、hot reload、port 只綁 127.0.0.1 |
| `docker-compose.prod.yml` | 正式：固定 image 版本、api 必須指定版本 tag、不合併 override |

後端 image 的 Dockerfile 在 `apps/api/Dockerfile`（build context 是 repo 根目錄）。

安全規則（CI 的 `scripts/check-compose.sh` 會檢查）：

- PostgreSQL、Redis 在基底與正式組合都不對主機開 port。
- 開發 override 發布的 port 一律綁 127.0.0.1。
- 正式組合的 image 都有固定版本 tag，不使用 `latest`。
- 沒有服務使用 privileged 或掛載 Docker socket；api 以 uid 10001 非 root 執行、唯讀檔案系統、drop 所有 capability。
