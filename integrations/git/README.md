# integrations/git — 內部 Gitea client（`jb-one-git`）

平台碰 Gitea 的唯一入口（ADR-0006）。apps/api 以 path dependency 引用（`apps/api/pyproject.toml` 的 `[tool.uv.sources]`），worker 之後也照同樣方式使用，所以獨立成套件。P4-a（#47）建立。

| 模組 | 內容 |
|---|---|
| `client.py` | `GitClient` 介面（Protocol）：`create_repo`、`get_tree`、`read_file`、`commit_files(branch, files, message)`、`open_pr`、`get_pr`（P4-f #54）、`get_diff`、`comment_pr`、`merge_pr`（P4-f #54 加 `force`：平台合併閘門通過後以管理 token 略過分支保護；`head_commit_id`：只合併閘門檢查過的那個 commit）、`set_status`、`protect_branch`、`create_repo_token`、`aclose` |
| `diff.py` | `diff_commits(git, repo, base, head, prefix=...)`：兩個 commit 之間某個目錄的檔案差異（只用 `get_tree`＋`read_file`，版本比較用，P4-f #54） |
| `gitea.py` | `GiteaClient`：HTTP 實作（Gitea API v1，`httpx`），以管理 token 呼叫 |
| `testing.py` | `FakeGitClient`：記憶體版（repo、分支、PR、狀態檢查、分支保護、token），可用 `fail(method, times=…)` 注入錯誤 |
| `types.py` | `RepoInfo`、`TreeEntry`、`CommitInfo`、`PullRequest`、`BranchProtection`、`RepoToken`（`token` 不進 repr） |
| `errors.py` | `GitError` 子類，各有固定 `code`：`GIT_UNAVAILABLE`（連不上、逾時、5xx，可重試）、`GIT_PERMISSION_DENIED`（401／403）、`GIT_BRANCH_PROTECTED`、`GIT_NOT_FOUND`、`GIT_CONFLICT`（409／422）、`GIT_MERGE_BLOCKED`（405：狀態檢查未過）、`GIT_REQUEST_REJECTED` |
| `settings.py` | `GiteaSettings`：`GITEA_URL`、`GITEA_ADMIN_TOKEN`（只在這裡讀，`SecretStr`）、`GITEA_ORG`、逾時、必要狀態檢查名稱、Agent 帳號 email 網域 |

`build_git_client(settings)`：`GITEA_URL` 與 `GITEA_ADMIN_TOKEN` 都有設定才回 `GiteaClient`，否則回 `None`（api 啟動時放在 `app.state.git_client`）。

## repo 與 token 的做法

- repo 建在 `GITEA_ORG` 底下（不存在時自動建立 organization），私有、`auto_init`、預設分支 `main`；已存在時回傳既有 repo（冪等）。
- `protect_branch`：`enable_push=false`（誰都不能直接 push）、`enable_status_check=true` 且列出必要的 context；已有規則時改用 PATCH 更新（冪等）。
- `create_repo_token`：每個 repo 一個受限（restricted）帳號 `app-<repo 名稱>`（超過 40 字截斷加雜湊），只被加為該 repo 的 write 協作者；以該帳號的 basic auth（每次隨機密碼）產生 scope `write:repository`、`write:issue` 的 token。Gitea 規定建立 token 必須用帳密，所以不能用管理 token 直接產。產生前先撤銷同帳號名稱以 `jb-one-agent-` 開頭的舊 token；帳號已存在時以 full_name 標記（`jb-one Agent：<repo>`）確認是平台建立的，否則丟 `GitConflictError`。
- 回應不是預期格式（不是 JSON、缺欄位）或其他 httpx 錯誤一律轉成 `GitUnavailableError`，呼叫端只需要處理 `GitError`。
- 2026-12-25 以 `gitea/gitea:28.5.0-rootless` 實測過整條流程：建 repo（重複呼叫冪等）、分支保護、token；Agent token 直接寫 main 被擋（403）、在 feature branch commit／讀樹／讀檔／開 PR／diff／留言可用、狀態檢查未過時合併被擋（405）、`success` 後由管理 token 合併成功、讀不到其他 repo（404）；再產一次 token 後舊 token 回 401。

## 測試

測試放在 `apps/api/tests/test_git_client.py`（HTTP 實作用 `httpx.MockTransport`、假實作的規則）與 `tests/test_applications.py`（api 注入 `FakeGitClient`）。lint／型別檢查從 apps/api 執行：

```bash
cd apps/api
uv run ruff check ../../integrations/git && uv run mypy ../../integrations/git
```
