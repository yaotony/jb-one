# jb-one-sandbox（apps/runtime/sandbox）

Docker Sandbox runner（P4-c #51，#40「Docker Sandbox」）：在用過即丟的容器建置程式碼服務並跑品質檢查。只有 `sandbox-worker`（`apps/worker/jb_one_worker/builds.py`）使用；說明見 [docs/CODE_SERVICES.md](../../../docs/CODE_SERVICES.md)「建置與品質檢查」，隔離與憑證見 [docs/SECURITY.md](../../../docs/SECURITY.md)「Docker Sandbox 與 sandbox-worker」。

| 模組 | 說明 |
|---|---|
| `runner.py` | `SandboxRunner` 介面：`build(repo, commit, service) -> BuiltImage`、`run_checks(image, service) -> list[CheckResult]`、`start_preview`、`stop_preview`、`release`；`RunnerFactory(git, log)` |
| `docker_runner.py` | Docker 實作（docker SDK）：base image 建置（`--network none`）、檢查容器（資源上限、非 root）、需要時臨時 PostgreSQL（internal 網路）、清理 |
| `static_checks.py` | 秘密掃描（`scan_text`、`secret_scan_check`、`redact_secrets`）與 Dockerfile 非 root 檢查（`dockerfile_user_check`），worker 程序內執行 |
| `source.py` | `fetch_service_source`：經 `GitClient` 取出 commit 的服務目錄（檔數、大小、UTF-8、路徑檢查） |
| `settings.py` | `SandboxSettings`（`SANDBOX_*` 環境變數；base image 必須固定 tag） |
| `testing.py` | 假實作 `FakeSandbox`：依服務名或 `(服務名, attempt)` 回腳本化結果；秘密掃描與 Dockerfile 檢查照樣跑 repo 裡的真檔案 |

## 測試

- `make test`：`tests/`（秘密掃描命中與不誤殺、Dockerfile、假 runner、輸出解析、設定），不需要 Docker。
- Docker 真實流程：`scripts/code-service-smoke.py`（`JB_ONE_CODE_SERVICE_SMOKE=1`，CI 不跑），見 docs/DEVELOPMENT.md。
