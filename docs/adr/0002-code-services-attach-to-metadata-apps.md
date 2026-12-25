# DSL 做不到的部分寫成獨立的程式碼服務，附掛在應用底下

每個應用程式一定有一份 Application DSL，跑在 Metadata Runtime 上（ADR-0001）。DSL 表達不了的需求，由 AI 寫成一個或多個 **程式碼服務**，每個服務是獨立 build、獨立部署的 container。DSL 透過宣告式引用使用服務提供的 API 或自訂頁面。程式碼服務只能用該應用的 DB Role 存取資料，碰不到 Metadata Runtime 程序本身。

規格書的 `generation_mode`（metadata／code／hybrid）不再當成應用層級的欄位。一個應用是不是「hybrid」，看它有沒有附掛程式碼服務就知道。

## 考慮過的選項

- **每個應用二擇一（metadata 或整個寫成程式碼）**：一個應用只要有一項需求 DSL 做不到，就得整個改寫成程式碼，原本的表單和列表全部要重做。
- **照規格保留三種模式，細節等 Phase 4 再定**：Phase 3 的 DSL 和資料表會照模糊的定義先做出來，到 Phase 4 再改的成本很高。

## 後果

- DSL 需要一種引用程式碼服務的語法（API 端點、頁面路由），而且 Phase 3 就要預留。
- `app_versions` 要同時鎖定 DSL 版本和每個程式碼服務的 image digest，回復版本時才能一起退回。
- 程式碼服務走完整的 QA、Security Scan、build 與部署流程；只改 DSL 的變更不用 build。
