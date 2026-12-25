# infrastructure/ci-cd

GitHub Actions workflow 實際放在 `.github/workflows/`（GitHub 只讀那裡）。

## `.github/workflows/ci.yml`

PR 與 push 到 `main` 時執行。分支策略依 ADR-0007（trunk-based，CI 綠燈後 squash 合併）。

| job | 內容 |
|---|---|
| backend | `uv sync --frozen`、ruff、mypy、`alembic upgrade head`（乾淨資料庫）、`alembic check`、seed 執行兩次比對、pytest（PostgreSQL＋Redis service container，`REQUIRE_SERVICES=1` 讓整合測試不會被 skip） |
| infrastructure | `scripts/check-compose.sh`（compose config 與安全規則）、gitleaks secret scanning（掃完整 git 歷史）、pip-audit dependency scanning（依 `uv.lock`） |
| frontend | 由 #4 加入 |

供應鏈與權限：

- 第三方 action 鎖完整 commit SHA，註解標示版本；gitleaks 以固定版本下載並驗證 SHA-256。
- workflow 只有 `permissions: contents: read`，checkout 不保留憑證（`persist-credentials: false`）。
- 不使用任何 repository 或 environment secret；service container 的資料庫密碼是 CI 專用的拋棄式測試值。
