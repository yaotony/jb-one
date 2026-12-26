# integrations

外部系統整合：

- `entra-id/`：Microsoft Entra ID SSO（Phase 1；ADR-0013）
- `n8n/`：自動化流程（Phase 6；ADR-0011）。事件管線、簽章、驗章範例流程與 compose 匯入見 `n8n/README.md`（#69）
- `git/`：內部 Gitea client（`jb-one-git`；P4-a #47 實作，ADR-0006）
- `llm/`：模型供應商，只能經由 AI Gateway 呼叫（Phase 2；ADR-0004）
- `storage/`：檔案儲存

`llm/`、`git/` 是獨立的 Python 套件（apps/api 以 path dependency 引用）；其餘目錄目前只有 README。
