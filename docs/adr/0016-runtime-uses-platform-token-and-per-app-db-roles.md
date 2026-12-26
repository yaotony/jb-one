# Metadata Runtime 以平台 access token 認證，並切換應用專屬的 DB Role 來隔離資料

Metadata Runtime（`apps/runtime`）是獨立的 FastAPI 程序與 container，處理所有 Metadata 應用的請求（ADR-0001）。

**認證**：runtime 不另外做登入。前端呼叫 runtime 時帶平台簽發的 access token，runtime 用和 api 相同的簽章設定驗證。驗證通過後依 token 的使用者查 `app_role_assignments`，解析出他在這個應用的應用角色：直接指派、部門指派（可含下層）、平台角色指派，加上 DSL 的 `default` 角色。一個角色都沒有就回 403 `APP_ACCESS_DENIED`。

**資料隔離**：

- migration 建立登入角色 `runtime`，只對平台表 `applications`、`app_versions`、`app_role_assignments`、`users`、`departments`、`user_roles`、`roles` 有 SELECT 權限，碰不到平台最高權限帳號與其他平台表。
- 部署時，runtime 用另一個只有 CREATEROLE／CREATE 權限的 `runtime_admin` 連線，為每個應用的測試環境建立 schema `app_<code>_test` 和同名的 NOLOGIN 角色，並把角色 GRANT 給 `runtime`。
- 處理請求時，runtime 在交易開始時 `SET ROLE app_<code>_test`，請求結束（包括發生錯誤時）`RESET ROLE`。所以一個應用的請求在資料庫層面讀不到其他應用的 schema。
- api 與 worker 的連線角色不會被 GRANT 任何應用角色。Agent 沒有任何能讀應用 schema 的工具（ADR-0004）。

應用內的資料列權限（own／department／department_tree／all）在 runtime 的查詢條件裡實作，不使用 PostgreSQL Row Level Security。

## 考慮過的選項

- **runtime 自己做登入與 session**：使用者要登入兩次，或者要做跨服務 SSO。平台已經有 access token 與 refresh 流程，沒有必要。
- **每個應用一個可登入的 DB 帳號，各自一個連線池**：隔離更直接，但應用一多連線數就爆掉，每個應用還要多管一組密碼。用 `SET ROLE` 可以共用一個連線池，隔離效果相同。
- **runtime 直接用 api 的資料庫帳號**：最簡單，但違反規格書 5.4。runtime 的任何漏洞都會變成整個平台資料庫的漏洞。
- **用 PostgreSQL Row Level Security 做資料列權限**：可以把權限下推到資料庫，但政策要隨 DSL 動態產生，除錯困難。第一版先用查詢範圍實作，之後有高敏感應用再評估。

## 後果

- runtime 要拿得到 JWT 簽章設定（與 api 共用環境變數）。token 過期、撤銷的行為和平台一致，前端的 refresh 流程可以直接沿用。
- 連線池必須保證每次歸還連線前都 `RESET ROLE`，測試要驗證：用 api 的連線角色查應用表必須被拒絕、`SET ROLE` 真的生效。
- `runtime_admin` 的權限只在部署流程使用，不可用於處理一般請求。它要執行 `CREATE SCHEMA ... AUTHORIZATION app_<code>_test` 前，必須先取得該角色的 SET 權限（`GRANT app_<code>_test TO runtime_admin WITH SET TRUE`，或 `ALTER ROLE runtime_admin SET createrole_self_grant = 'set'`）。
- `runtime` 是 NOINHERIT，`SET ROLE app_<code>_test` 之後讀不到平台表（users、roles、departments）。應用角色解析、簽核找部門主管等需要平台資料的步驟要在 `SET ROLE` 之前完成，或先 `RESET ROLE`。
- 正式環境（Phase 5）比照建立 `app_<code>` schema 與角色。高敏感應用改放獨立 Database（ADR-0001），屆時再補連線方式。
- `docs/SECURITY.md` 要補上 DB 角色矩陣（由實作 runtime 的票更新）。
