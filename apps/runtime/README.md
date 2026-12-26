# apps/runtime

Metadata Runtime：讀取 Application DSL、提供 Metadata 應用的畫面與 API，並執行簽核引擎（ADR-0001、ADR-0011）。Phase 3 起實作（尚未建立）。

| 目錄 | 內容 |
|---|---|
| `sandbox/` | Docker Sandbox runner（Python 套件 `jb_one_sandbox`，P4-c #51）：程式碼服務的建置與品質檢查，只有 sandbox-worker 使用。見 [sandbox/README.md](sandbox/README.md) |
