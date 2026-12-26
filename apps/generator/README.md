# apps/generator

Metadata 功能生成（Application DSL）與程式碼服務生成引擎（規格書 M04、M05；ADR-0001、ADR-0002）。

| 子目錄 | 狀態 | 內容 |
|---|---|---|
| `code/` | P4-b（#49）已實作 | Python 套件 `jb_one_codegen`：程式碼服務模板（api＝FastAPI、page＝Next.js）、`jb-one.manifest.json`、代理簽章協定與衍生金鑰。見 [README](code/README.md) 與 [docs/CODE_SERVICES.md](../../docs/CODE_SERVICES.md) |
| Metadata 生成 | 尚未實作 | 之後放在這裡的其他子目錄（所以程式碼服務放在 `code/`，沒有佔用 `apps/generator` 整個目錄） |
