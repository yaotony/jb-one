# Agent 規則

兩種「Agent」要分清楚：

1. **開發 Agent**：開發本 repo 的 AI coding agent（autopilot 派工的 Claude Code）。
2. **平台 Agent**：產品裡的 A01～A12（`GLOSSARY.md` 的「Agent」），尚未實作。

## 一、開發 Agent

### 開工前

- 讀 `CLAUDE.md`、`GLOSSARY.md`、相關的 `docs/adr/`。規格書與 ADR 衝突時以 ADR 為準；輸出若與 ADR 矛盾要明講。
- 術語用 `GLOSSARY.md` 的說法。
- 只在 issue 的分支工作，改動限於 issue 的 `影響範圍：`。

### 流程

Plan → Implement → Test → Review → Fix → Document → Commit。

- 每張 issue 一個 PR 到 `main`（ADR-0007），不直接 push `main`、不 force push。
- commit 用 conventional commits，引用 issue 編號。
- 新功能與修正要附測試；改了行為就改對應的 `docs/`。
- 改 schema 只能透過 Alembic migration。

### 禁止

- 讀取、輸出或提交 `.env`、密碼、token、連線字串。
- 把 Secret 寫進程式碼。
- 未取得授權就建立遠端 repo 或修改 GitHub 設定。
- 直接操作正式資料庫或正式資料。
- 掛 Docker socket、開 `privileged`、用 root 跑應用、開不必要的 port。
- 用假資料冒充功能結果；只做 UI 不做後端、只做 API 不做資料庫。
- 測試失敗或沒有執行卻宣稱完成。

遇到缺憑證、需要外部授權、重大資安風險或不可逆操作時，停下該項並回報。

## 二、平台 Agent（之後的 Phase 必須遵守）

| 規則 | 依據 |
|---|---|
| prompt、工具清單、LangGraph 流程寫在 `apps/agent-engine`，改動走 PR | ADR-0005 |
| `agents` 表只放啟用、模型、Token 預算、最大重試；`agent_executions` 記錄 agent-engine 的 commit | ADR-0005 |
| 模型呼叫只能經 AI Gateway | ADR-0004 |
| 沒有任何能讀應用正式資料的工具；診斷只用日誌、指標、合成資料 | ADR-0004 |
| 程式碼放內部 Gitea 的應用 repo，走 feature branch 與 PR | ADR-0006 |
| 可自主部署到測試環境；正式發布要人工核准 | ADR-0008 |
| 不能自行修改或關閉權限與安全限制 | 規格書 10.4 |

每個任務都要有（規格書 4.3）：明確任務與必要上下文、只用授權工具、結構化輸出、執行紀錄、失敗原因、重試上限、Timeout、Token 預算、可取消與人工接管。不得任意修改其他 Agent 的成果。
