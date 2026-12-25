# Metadata 應用由共用 runtime 直接讀 DSL 執行

Metadata 模式產生的應用程式不產生程式碼、不各自 build 或部署。平台有一個共用的 **Metadata Runtime**，執行時讀取應用目前版本的 Application DSL，產生表單、列表、查詢與 CRUD API。發布或回復版本只是切換 `applications.current_version_id` 指向的 `app_versions`。每個應用的業務資料放在各自的 PostgreSQL schema（高敏感應用放獨立 Database），並由應用專屬的 DB Role 存取。

## 考慮過的選項

- **DSL 編譯成 Next.js + FastAPI 程式碼，每個應用各自一個 container**：可以和程式碼生成共用部署路徑，但 Phase 3 就得先做好 build、image 與部署，四週做不完。而且每個簡單的 CRUD 應用都要佔一個 container。
- **共用 runtime 加上直接掛進去的 AI 程式碼 extension**：AI 產的程式碼會跑在所有應用共用的程序裡，打破應用之間的隔離，所以不採用。

## 後果

- Runtime 只能執行 DSL 描述得出來的東西，DSL 的表達能力就是 Metadata 應用的上限。
- DSL 必須先通過 JSON Schema 驗證才會被 runtime 載入。Runtime 絕不執行 DSL 裡夾帶的任意程式碼或運算式。
- Runtime 一次升級就會影響所有 Metadata 應用，所以 DSL 要有版本號，runtime 要能向下相容。
