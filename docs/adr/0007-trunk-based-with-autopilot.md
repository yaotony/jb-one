# 平台本身用 trunk-based 分支，由 autopilot 派工

`yaotony/jb-one` 只有 `main` 和短命的 issue 分支。每張 issue 一個 PR，GitHub Actions CI 通過後 squash 合併回 `main`；發布時用 git tag 標版本。規格書 10.2 的 `develop` 與 `release/*` 不使用。

開發工作走 autopilot：先開 issue（含驗收條件與 `影響範圍：`），再由排程派給 Claude Code。「AI 不得直接 push 到 `main`，所有變更都要經過 PR 與 CI」這條規則照舊。

## 考慮過的選項

- **照規格用 GitFlow**：多一條長期存在的 `develop` 分支要同步，autopilot 的合併目標也要改。對單一平台、持續交付的情境沒有好處。
- **Trunk-based，但不接 autopilot**：放掉現成的派工、合併閘門與清理流程，改成人工作業。

## 後果

- 要新增 `/Volumes/ExSSD/src/autopilot/repos/jb-one.conf`（autopilot-add-repo），之後開單一律用 `create-issue.sh`。
- `main` 必須隨時可以部署，未完成的功能要靠 feature flag 或不接上入口來隔離。
- 這個決定只管平台 repo。應用 repo（Gitea）的分支規則另外由平台控制（ADR-0006）。
