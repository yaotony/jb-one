# 應用的程式碼服務放在內部 Gitea，每個應用一個 repo

平台本身的程式碼放在 GitHub（`yaotony/jb-one`），由平台開發團隊維護。

AI 為應用撰寫的程式碼服務，放在平台 docker-compose 自帶的 **Gitea**，每個 Application 一個 repo，一個 repo 裡可以放多個程式碼服務。Agent 在 feature branch 上工作並開 PR，通過 QA 與 Security Scan 後才由平台合併。這符合 PRD 4.1「Git Repository 放公司內部」的原則。

## 考慮過的選項

- **GitHub organization，每個應用一個 repo**：不用自己維護 Git 服務，但「建 repo、開 PR、合併」這條平台核心流程會依賴外部服務的可用性、帳號方案與 API 額度。
- **平台自己存程式碼快照，不用 Git 服務**：diff、review、回復都要自己實作，等於重做一個簡化版的 Git。

## 後果

- 程式碼服務的 build、測試與掃描由平台的 worker 在 Docker Sandbox 裡執行，不用 GitHub Actions。平台本身的 CI 仍用 GitHub Actions。
- `app_versions.git_commit_hash` 指的是 Gitea 上應用 repo 的 commit。
- Gitea 的資料要納入備份與災難復原。
- 給 Agent 的 Gitea 權限要限縮到單一應用的 repo，而且不能直接 push 到 main。
