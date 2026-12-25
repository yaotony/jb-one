# infrastructure/docker

compose 檔依規格書第八章放在 repo 根目錄：

| 檔案 | 用途 |
|---|---|
| `docker-compose.yml` | 基底：postgres（pgvector/pgvector:0.8.7-pg18-trixie）、redis（redis:8.12.2-trixie）、api、worker、event-dispatcher（事件投遞）、n8n（n8nio/n8n:1.123.112）與一次性的 n8n-db-init（建 n8n 的受限 DB Role）、n8n-import（匯入範例流程） |
| `docker-compose.override.yml` | 開發：api 從原始碼 build、hot reload、port 只綁 127.0.0.1 |
| `docker-compose.prod.yml` | 正式：固定 image 版本、api 必須指定版本 tag、不合併 override |

後端 image 的 Dockerfile 在 `apps/api/Dockerfile`（build context 是 repo 根目錄）。

安全規則（CI 的 `scripts/check-compose.sh` 會檢查）：

- PostgreSQL、Redis、n8n、event-dispatcher 在基底與正式組合都不對主機開 port（開發 override 才把 n8n 綁 127.0.0.1:5678）。
- 開發 override 發布的 port 一律綁 127.0.0.1。
- 正式組合的 image 都有固定版本 tag，不使用 `latest`。
- 沒有服務使用 privileged；只有 sandbox-worker 掛 Docker socket（並檢查它不帶平台秘密、沒有 port、唯讀、drop 所有 capability）。api／worker／event-dispatcher 以 uid 10001 非 root 執行、唯讀檔案系統、drop 所有 capability；n8n 以 image 內建的 node（uid 1000）執行、drop 所有 capability。

## Sandbox base image（P4-c #51）

| 檔案 | image（預設 tag） | 內容 |
|---|---|---|
| `sandbox-python.Dockerfile`＋`sandbox-python/pyproject.toml` | `jb-one/sandbox-python:3.13.18-1` | Python 3.13.18＋uv 0.14.0＋預熱的 uv 離線快取（api 模板相依、dev 工具、常用套件），`UV_OFFLINE=1` |
| `sandbox-node.Dockerfile`＋`sandbox-node/package.json` | `jb-one/sandbox-node:24.24-1` | Node 24.24＋pnpm 10.15.0＋預熱的 npm 快取、pnpm metadata 快取與 store（固定在 `/opt`，page 模板相依），`npm_config_offline=true` |

```bash
make sandbox-images        # 在主機 Docker 建好（sandbox-worker 用主機 Docker，所以建在主機）
make sandbox-images-push   # 推到內部 registry（預設 127.0.0.1:5001）
```

建置與檢查都在 `--network none` 執行，服務只能用快取裡的套件。要加套件：改相依清單、tag 加一、重建，並同步 `.env` 的 `SANDBOX_PYTHON_IMAGE`／`SANDBOX_NODE_IMAGE`。說明見 [docs/CODE_SERVICES.md](../../docs/CODE_SERVICES.md)「建置與品質檢查」。
