# Phase 3 報告：Metadata 生成引擎與 MVP

日期：2026-12-26　｜　範圍：issue #44（子票 #87、#81、#82、#83、#84、#86、#85）

## 摘要

Phase 3 的程式、前端與文件已完成：專案成員在 AI 工作區用一句話描述需求並確認需求文件後，Architect、Database、UI、Workflow 四個 Agent 各產一段 Application DSL，平台組裝、驗證、建立應用版本並**自動部署到測試環境**；Metadata Runtime（獨立服務）直接讀 DSL 執行，在應用專屬的 PostgreSQL schema 與資料庫角色底下提供動態表單、列表、CRUD、欄位驗證、依部門的資料列範圍、異動紀錄、簽核流程（含「我的待簽」）與應用 Dashboard，不產生程式碼（ADR-0001、0011、0012）。應用程式中心有全部應用、我的應用、版本、部署、應用角色指派與 DSL 檢視。MVP「IT 工作需求管理系統」的範例 DSL 與驗收劇本（[docs/MVP_ACCEPTANCE.md](docs/MVP_ACCEPTANCE.md)）都已備妥。

但 **#44 的驗收尚未通過**（ADR-0012：「在 AI 工作區輸入 IT 工作需求管理系統的需求，產生的應用可以在測試環境實際使用，包括送出需求、指派、簽核、結案，而且部門之間的資料互相隔離」）：

1. **真模型沒有跑過。** 所有測試與 compose 煙霧測試都用假 Provider 或 DemoProvider（腳本化的回應，四段 DSL 片段是從 MVP 範例 DSL 拆出來的）。AI 能不能從 MVP 需求一次產出涵蓋表單、兩關簽核與三種資料範圍的可用 DSL、要重交幾次、花多少 Token 與成本，**沒有任何證據**。
2. **MVP 驗收劇本沒有人實際走過**（issue #85 的 ⏳ 項目，要由 owner 照 `docs/MVP_ACCEPTANCE.md` 跑一次並在 issue 回報）。劇本裡的「預期畫面」是依前端元件與 API 契約寫的，不是看著畫面寫的。
3. **前端沒有在瀏覽器裡操作過。** runtime 的列表、表單、明細、簽核、待簽、Dashboard 與工作區的閘門、產出卡只有 vitest（元件層）；Playwright E2E 在 CI 只走到確認文件閘門（CI 沒有 runtime 服務）。
4. **簽核引擎與 Dashboard（#84）沒有在 compose 全開的環境實跑過。** #82、#83、#86 各有一次獨立 compose 專案的煙霧測試（見第 4 節），#84 的 PR 只有本機測試紀錄。

## 1. 已完成

| 票 | PR | 內容 |
|---|---|---|
| #87 | #96 | P3-a：`packages/application-dsl`（`jb_one_dsl`）：DSL 1.0 的 JSON Schema、Pydantic 模型、`validate()`／`load_dsl()`、跨段落引用檢查、MVP 範例 `it_request.json`；`packages/shared-types` 的 TypeScript 型別與對齊測試；`docs/APPLICATION_DSL.md`；ADR-0015（測試環境只做加法）、0016（runtime 以平台 token 認證、DB Role 隔離）、0017（部門主管欄位）。與 #80 內容幾乎相同，另一個 session 的分支由 owner 擇一保留 |
| #81 | #106 | P3-b：migration 0010（`runtime`、`runtime_admin` 資料庫角色）、`migrate` 服務、DSL 驗證後才寫 `app_versions`、`GET /applications`、`PATCH /applications/{id}`、`GET /app-versions/{id}`、`GET\|PUT /applications/{id}/role-assignments`、`PATCH /departments/{id}` 設部門主管、應用程式中心（全部應用、我的應用、明細四個分頁）、Project 明細的應用區塊、部門頁的主管欄位、`import_example_dsl.py` |
| #82 | #123 | P3-c：Metadata Runtime 服務（`apps/runtime/jb_one_runtime`）：驗證平台 access token、應用角色解析、manifest、部署（planner 只做加法、advisory lock、每應用 schema 與角色、固定表）、重設測試資料、內部介面、快取失效；api 的部署與重設端點；worker 的部署任務；通用應用執行畫面外殼 `/apps/{code}`；compose 的 `runtime` 服務 |
| #83 | #124 | P3-d：runtime 的記錄 CRUD、欄位驗證、依角色的資料列範圍（own／department／department_tree／all 的聯集）、列表的篩選／排序／搜尋／分頁（白名單與參數綁定）、異動紀錄、使用者與部門名錄；前端的列表、表單、明細頁 |
| #84 | #130 | P3-e：簽核引擎（transition、核准人解析、all／any、退回補件、同一個應用交易內寫 `record_history` 與 `outbox`）、`GET /runtime/apps/{code}/inbox` 與 `GET /api/v1/me/inbox`、應用 Dashboard（count／sum／group_by）、平台 Dashboard 的「等我簽核」「我的應用」；前端的簽核動作與簽核鏈、我的待簽頁、Dashboard 頁；固定表 `runtime_schema_version` 升為 2 |
| #86 | #129 | P3-f：確認文件閘門與 `POST /ai/tasks/{id}/continue`、A03／A05／A04／A08 的 DSL 子圖（強制工具提交、`read_dsl_schema`、驗證不過回饋重交）、`app_release`（組裝、驗證、建版本、runtime dry-run、同一個 worker 程序內部署）、`artifact.created` 產出卡、工作區的閘門與產出卡、`scripts/ai-smoke.py --scenario generate-deploy` |
| #85 | 本 PR | P3-g：文件與實作對齊（第 9 節）、`PHASE_3_REPORT.md`、`docs/MVP_ACCEPTANCE.md`、`scripts/check-docs-alignment.py`、`scripts/check-doc-links.py`、`scripts/ai-smoke.py --mvp`、markdownlint 設定 |

## 2. 專案目錄與資料（Phase 3 後的變化）

```
packages/application-dsl  新增（jb_one_dsl）：Schema、模型、驗證、MVP 範例
packages/shared-types     新增 DSL 型別（Dsl 命名空間）、任務與產出卡型別
apps/runtime              jb_one_runtime（Metadata Runtime）：settings／db／identity／cache／manifest／ddl／records／approvals／dashboards／api/
apps/agent-engine         新增 A04 UI、A08 Workflow、A03 的應用架構 DSL 子圖、A05 的資料模型 DSL 子圖；agents/generation/（共用生成迴圈、組裝與 app_release）
apps/worker               新增部署任務（deploys、deploy_tasks、deploy_runtime）、生成流程的閘門與 app_release 執行
apps/api                  新增 applications、app_versions、deployments、role-assignments、me/inbox、ai continue 等端點
apps/web                  新增應用程式中心、通用應用執行畫面 /apps/[code]、工作區閘門與產出卡、待簽頁
database/                 migration 0009（四張平台表與 departments.manager_user_id）、0010（資料庫角色）；目前共 37 張資料表（Phase 3 沒有再新增）
scripts/                  ai-smoke.py（generate-deploy 情境）、check-docs-alignment.py、check-doc-links.py
```

四張 Phase 3 平台表是 `applications`、`app_versions`、`deployments`、`app_role_assignments`（migration 0009，由 Phase 4 的 #47 先建立，照 #44 的欄位定義），另有 `departments.manager_user_id`。應用資料在各應用自己的 schema `app_<code>_test`（不在 Alembic）：每個 DSL 實體一張表，加上固定表 `schema_meta`、`approval_instances`、`approval_steps`、`record_history`、`outbox`。端點、SSE 事件、錯誤碼見 `docs/API_SPEC.md`，表與欄位見 `docs/ERD.md`，DSL 語法見 `docs/APPLICATION_DSL.md`，資料庫角色矩陣見 `docs/SECURITY.md`。

## 3. 技術版本（Phase 3 新增，依 lockfile）

| 項目 | 版本 |
|---|---|
| jsonschema（DSL 的 Schema 驗證） | 4.26.0 |
| referencing | 0.37.0 |
| FastAPI（api 與 runtime 共用） | 0.168.4 |
| SQLAlchemy（Core，runtime 的查詢一律用 Core 組成） | 2.1.10 |
| asyncpg | 0.32.0 |
| redis-py（runtime 訂閱快取失效） | 8.2.1 |
| Application DSL | `dsl_version` 1.0（loader 以版本分派） |
| runtime 固定表 | `runtime_schema_version` 2 |

其餘同 `PHASE_0_REPORT.md`、`PHASE_2_REPORT.md`、`PHASE_4_REPORT.md`。

## 4. 測試與檢查結果（2026-12-26，基底 main `600f785`）

### CI（GitHub Actions）

main 的最近幾次 push：`600f785`（P3-e，本 PR 的基底）六個 job（backend、infrastructure、e2e、restore-drill、frontend、templates）全部 success；`b9df95b`（P3-f）backend job failure（未逐一檢視原因，下一個 push 已綠）；`d56a64d`（P3-d）被取消。本 PR 的 CI 結果以 PR 頁面為準。

### 本機驗證（本 PR，臨時 PostgreSQL 18＋fakeredis，`REQUIRE_SERVICES=1`，跑完已停掉）

| 指令 | 結果 |
|---|---|
| `make lint` | ruff check 通過；`ruff format --check` 532 個檔案通過；mypy 三組通過（251／20／251 個檔案） |
| 後端 pytest（`make test` 的同一組 testpaths，有 PostgreSQL 與 Redis） | **2050 passed、2 skipped**（2 個是預設不跑的模板工具鏈測試），7 分 35 秒 |
| `make test`（沒有 PostgreSQL／Redis） | **1252 passed、800 skipped**（skip 的是需要 PostgreSQL 的整合測試），15 秒 |
| `alembic upgrade head`、`alembic check` | head 0018（鏈：0009 → 0011～0016 → 0010 → 0017 → 0018），No new upgrade operations detected |
| `pnpm -r typecheck`、`pnpm lint` | 通過 |
| `pnpm test` | shared-types 59 passed；web 59 個檔案、613 passed |
| `python3 scripts/check-docs-alignment.py` | 找不到 **0** 項（見下表） |
| `python3 scripts/check-doc-links.py` | 本報告建立後 0 個壞連結 |
| `npx markdownlint-cli2`（`.markdownlint-cli2.jsonc`） | 39 個檔案 0 個問題 |
| 14 個 mermaid 區塊（ARCHITECTURE、ERD、CODE_SERVICES、APPLICATION_DSL） | 用 mermaid 的 parser 檢查語法全部通過（沒有渲染成圖看過） |
| `scripts/ai-smoke.py --dry-run`（`requirement`、`generate-deploy`、`generate-deploy --mvp`） | 三個都 succeeded（假 Provider；`generate-deploy` 組裝並驗證 DSL，不部署） |

#### 文件對照抽查的輸出

`python3 scripts/check-docs-alignment.py`（程式碼索引 871 個檔案；路由：api 139 個、runtime 19 個方法＋路徑）：

| 項目 | 對照 | 找不到 |
|---|---|---|
| API_SPEC 端點（inline code 的路徑；有寫方法就連方法一起比對） | 259 | 0 |
| API_SPEC 錯誤碼與 SSE 事件名稱 | 167 | 0 |
| ERD 資料表（含應用 schema 固定表） | 47 | 0 |
| SECURITY 權限碼、錯誤碼與常數、資料庫角色 | 67 | 0 |
| AGENTS_CATALOG 清單表（代碼、名稱、implemented、模型、預算、逾時、重試） | 12 | 0 |
| DEVELOPMENT 環境變數 | 99 | 0 |
| 反向：程式碼有、文件沒有 | 路由 0 條、資料表 0 張 | `ErrorCode` 只有 `SECRETS_NOT_CONFIGURED`（P4 報告已記：定義了但沒有程式使用） |

腳本找得到負面案例：在 DEVELOPMENT.md 暫時加一個不存在的環境變數時會列為 MISSING（結束碼 1），之後已還原。**它只確認「名稱存在」**，不比對欄位、狀態碼與行為。對照過程中發現的真實不一致見第 9 節。

### 各 PR 的驗證紀錄（引用 PR 內文，不是本 PR 重跑的）

| PR | 記錄 |
|---|---|
| #96 | `make test` 377 passed／222 skipped（DSL 套件 201 個測試）；docker build 成功並在容器內驗證範例 DSL |
| #106 | pytest 698 passed（有 PG）；用獨立 compose 專案實測 `migrate` 服務從空資料庫升到 0010，兩個角色的屬性與密碼正確 |
| #123 | pytest 1444 passed、2 skipped；**compose 煙霧測試**（postgres、redis、api、worker、runtime）：匯入範例 DSL、部署 202→succeeded（8 個 operations）、manifest、同版重部署 noop、重設測試資料、稽核；runtime 容器沒有平台帳號與秘密 |
| #124 | pytest 1801 passed、2 skipped；**compose 煙霧測試**：新增 201、驗證 422、列表篩選與注入 422、PATCH、異動紀錄、名錄、刪除 403（MVP 沒有 delete 權限）；**沒有用瀏覽器操作畫面** |
| #129 | pytest 1607 passed、2 skipped；**compose 煙霧測試**（`AI_PROVIDER=demo`）：`ai-smoke.py --scenario generate-deploy` 走完登入 → 閘門 → 確認六份文件 → continue → 四個產出卡 → 部署 v1 → manifest，兩次成功；Playwright E2E 本機沒跑 |
| #130 | 有 DB 時 2050 passed、2 skipped；無 DB 時 1252 passed、800 skipped；web 613 passed；**沒有 compose 實跑紀錄** |

## 5. #44 user stories 對照

狀態：**完成**＝程式碼與測試（後端整合測試或前端元件測試）都有；**部分**＝缺一塊；**未做**。標 `*` 的完成項目，品質取決於模型，**真模型沒有驗證過**。共 58 條：完成 55、部分 3、未做 0（#20、#58 的直開缺口由 #132 補上）。證據欄的測試名稱是核對當下存在且斷言與該條相符的測試（核對由人工讀程式碼與測試完成，沒有因此重跑；測試結果見第 4 節）。runtime 的整合測試在 `apps/api/tests/test_runtime_*.py`（需要真的 PostgreSQL），`apps/runtime/tests/` 只有純邏輯與邊界測試。

| # | 摘要 | 狀態 | 說明（證據） |
|---|---|---|---|
| 1 | 需求完成後停在「等待確認」 | 完成 | `generation_gate.py` 的 `validate_continue`、`waiting_reason=confirm_documents`；`test_generation_flow.py::test_gate_stops_after_requirement_and_does_not_schedule_generation`、前端 `generation-flow.test.tsx` |
| 2 | 確認文件後按「開始生成應用」 | 完成 | `POST /ai/tasks/{id}/continue`，Owner 或發起人才可；`test_generation_continue.py`（六份未全確認 409、一般成員 403） |
| 3 | 工單右欄四個階段依序顯示 | 完成* | 階段 `app_skeleton`／`data_model`／`ui`／`workflow`；`generation-flow.test.tsx`、`task-progress.test.tsx` |
| 4 | 後端前端標示不需要、測試安全等標示 Phase 5 | 部分 | 做法不同：後端、前端是 Phase 4 的程式碼階段，沒有程式碼服務時為 `skipped`，顯示「Metadata 應用不需要（沒有程式碼服務）」；測試、安全檢查（A09／A10）不在新任務樹，只有舊任務樹才顯示「Phase 5 起提供」（`code-stages.test.tsx`、`contract-flow.test.tsx`）。見第 8 節 |
| 5 | 每階段產出卡可點開看摘要 | 完成* | `artifact-cards.tsx`、`generation/artifacts.py::build_artifact`（程式產生，不靠模型）；`test_engine_generation.py::test_artifacts_summarize_fragments_without_the_model` |
| 6 | 完成後對話貼訊息、「開啟測試環境」連結與版本號 | 完成 | `generation/release.py::release_message`；`generation-flow.test.tsx`；`test_engine_generation.py::test_release_assembles_versions_dry_runs_deploys_and_reports` |
| 7 | 生成失敗顯示人話原因與建議 | 完成 | `task_failures.py` 的 `dsl_invalid`、`deploy_rejected`、`deploy_failed`、`budget_exceeded`；`test_generation_flow.py::test_invalid_fragment_over_limit_fails_with_dsl_invalid`、`task-progress.test.tsx` |
| 8 | 修改指令產生新版本、重新部署、資料保留 | 完成* | `test_generation_flow.py::test_revision_uses_previous_dsl_and_creates_v2`、`test_runtime_deploy.py::test_v2_adds_field_entity_and_index_and_keeps_old_data` |
| 9 | 破壞性修改被明確告知 | 完成 | 規則是「資料表有資料才擋」（見第 8 節）；`test_runtime_deploy.py::test_v2_type_change_with_data_is_rejected_and_nothing_changes`、`application-deploy.test.tsx` |
| 10 | A03→A05→A04→A08 依序，後面拿得到前面的產出 | 完成* | `generation/core.py`、`fragments.py::stage_issues`；`test_engine_generation.py::test_ui_agent_can_reference_state_field_and_status_values` |
| 11 | 片段驗證失敗回給同一 Agent 重交、有上限 | 完成* | 上限 `max_retries+1`，超過 `AI_DSL_INVALID`；`test_engine_generation.py::test_gives_up_after_max_retries_plus_one_with_paths_in_message` |
| 12 | Agent 管理頁：A03／A04／A05／A08 已實作可調，A06／A07 標不適用 | 部分 | 前半完成（`test_agents_admin_api.py::test_metadata_and_code_agents_can_be_toggled_and_configured`）；A06／A07 在 Phase 4 變成已實作、預設啟用的程式碼 Agent，**Agent 管理頁沒有「不適用」標示**（只有 AGENTS_CATALOG.md 的說明） |
| 13 | 有版本號的 DSL JSON Schema，api／runtime／agent-engine 共用 | 完成 | `jb_one_dsl/schemas/dsl-1.0.schema.json`；三邊都 import `jb_one_dsl`，`_VERSIONS` 依 `dsl_version` 分派 |
| 14 | DSL 只描述結構，條件結構化、沒有運算式 | 完成 | `test_dsl_validation.py` 的字串運算式案例（`schema.expression_not_allowed`，路徑指到出錯處）；運算子比 #44 多（第 8 節） |
| 15 | DSL 預留程式碼服務引用，只驗證 | 完成 | `service_references.py`、`test_dsl_service_references.py`；#44 寫的「runtime 回 501」已被 Phase 4 取代（runtime 不解讀 `services`，由 api 的 `service_proxy` 處理） |
| 16 | 應用中心看版本的 DSL 原文，唯讀可複製 | 完成 | `application-versions.tsx`；`test_applications_center.py::test_version_detail_contains_dsl`、`applications-pages.test.tsx` |
| 17 | TS 型別與 Python 模型對齊並有測試 | 完成 | `test_dsl_alignment.py`、`shared-types/test/application-dsl.test.ts` |
| 18 | 首次生成成功自動建 Application（名稱代碼由 Architect 決定，可改名） | 部分 | 不用另外建立這點有做到，但時機與來源不同：Application 在建立 Project 時就建好（#47），`code` 由專案名 slug 加 Project id 前 6 碼產生、DSL 的 `app.code` 必須等於它；首次生成只用 DSL 的 `app.name` 覆蓋名稱，改名走 `PATCH /applications/{id}`。原因是 Phase 4 的 Gitea repo 名稱需要事先確定 code（設計取捨） |
| 19 | 「全部應用」列出看得到的應用與欄位 | 完成 | `GET /applications`；`test_applications_center.py::test_visibility_matrix`、`applications-pages.test.tsx` |
| 20 | 「我的應用」只列有角色的應用，可直接開啟 | 完成 | `mine=true` 只列有明確角色指派的應用（`test_mine_lists_only_applications_with_role_assignments`）；已部署的列有「開啟測試環境」直開 `/apps/{code}`（#132，`applications-pages.test.tsx`） |
| 21 | 明細頁看版本列表與部署紀錄 | 完成 | `application-versions.tsx`、`application-deployments.tsx`；`test_applications.py::test_versions_and_deployments_are_listed_newest_first` |
| 22 | 測試環境切回前一版 | 完成 | `POST /applications/{id}/environments/test/rollback`；`test_runtime_deploy.py::test_rollback_to_v1_keeps_v2_columns` |
| 23 | 正式發布入口標示 Phase 5 | 完成 | `POST /applications/{id}/publish` 固定 501（`test_release_deploy.py::test_publish_returns_501_until_phase_5`）、前端按鈕 disabled |
| 24 | 重設測試資料（二次確認、稽核） | 完成 | `confirm_code`、稽核 `application.test_data_reset`；`test_test_data_reset.py`、前端「輸入正確應用代碼才能確認」 |
| 25 | 把使用者、部門、平台角色指派到應用角色 | 完成 | `PUT／GET /applications/{id}/role-assignments`（整組取代，含 `include_descendants`）；`test_replace_assignments_is_whole_set_with_audit` |
| 26 | 無應用角色看到「你沒有這個應用的使用權限」 | 完成 | runtime 403 `APP_ACCESS_DENIED`；`test_runtime_manifest_api.py::test_no_role_and_no_default_is_forbidden`、`runtime-shell.test.tsx` |
| 27 | 列表、明細、按鈕只出現角色能用的 | 完成 | `manifest.py` 依角色過濾選單、頁面、actions；`test_runtime_manifest.py::test_menu_and_pages_are_filtered_by_roles` |
| 28 | 資料列權限四種範圍 | 完成 | `records/access.py`；`test_runtime_records_scope.py::test_read_scope_matrix`、`test_out_of_scope_404_is_identical_to_missing_id` |
| 29 | 每個部門可設一位主管 | 完成 | `departments.manager_user_id`、`PATCH /departments/{id}`；`test_departments_api.py::test_set_and_clear_department_manager_with_audit`、`test_runtime_approvals.py::test_department_manager_walks_up_the_tree` |
| 30 | 角色指派、重設、版本切換寫稽核 | 完成 | `application.role_assignments_changed`、`application.test_data_reset`、`application.rollback_requested`、`application.deployed`、`application.rolled_back` |
| 31 | 選單與頁面，同一套設計語彙 | 完成 | `runtime-shell.tsx`；`runtime-shell.test.tsx`（瀏覽器未驗） |
| 32 | 列表：欄位、排序、篩選、搜尋、分頁、狀態膠囊 | 完成 | `records/query.py`；`test_runtime_records_crud.py`（排序分頁、篩選、搜尋跳脫、非法參數 422）、`runtime-list.test.tsx` |
| 33 | 表單依型別給控制項 | 完成 | `field-control.tsx`、`pickers.tsx`；`runtime-form.test.tsx` |
| 34 | 必填、長度、範圍、格式、唯一、選項驗證，逐欄錯誤 | 完成 | `records/validation.py`；`test_runtime_records_validation_api.py`（含併發重複 422 不是 500） |
| 35 | user／department 欄位從名錄選 | 完成 | `GET /runtime/apps/{code}/directory/users`、`/directory/departments`；`test_runtime_directory_api.py` |
| 36 | 申請人、申請部門、建立時間自動帶入 | 完成 | 系統欄位與 DSL `default` 來源；`test_create_fills_system_fields_defaults_and_display` |
| 37 | 明細頁：欄位、異動紀錄、簽核歷程 | 完成 | `runtime-detail.tsx`、`runtime-approvals.tsx`、`GET …/history`；`test_history_endpoint_format_and_displays` |
| 38 | 刪除只有 DSL 允許的實體與角色，預設軟刪除 | 完成 | `test_soft_delete_hides_record_but_keeps_history`、`test_hard_delete_when_soft_delete_is_false`、`test_non_editable_state_blocks_patch_and_delete` |
| 39 | 送出後進入 DSL 狀態並出現在簽核人待簽 | 完成 | `approvals/engine.py::run_transition`；`test_runtime_approvals.py::test_full_scenario_submit_approve_assign_start_close` |
| 40 | 「我的待簽」跨應用 | 完成 | `GET /api/v1/me/inbox`（經 `/runtime/internal/users/{id}/inbox`）、`/applications/inbox`；`test_me_inbox_aggregates_apps_and_dashboard_numbers`、`my-inbox.test.tsx` |
| 41 | 核准、退回（必填意見）、條件多一關 | 完成 | `test_threshold_adds_it_review_step`、`test_threshold_below_skips_it_review`、`test_require_comment_and_bad_body` |
| 42 | 平行簽核 all／any | 完成 | `test_parallel_groups`、`test_parallel_any_needs_every_group_to_reject`、`test_inactive_approver` |
| 43 | 被退回可補件再送，歷程保留 | 完成 | `test_reject_and_resubmit_keeps_both_rounds`、`runtime-approvals.test.tsx` |
| 44 | 指派、開始處理、結案等非簽核轉換由同一狀態機管 | 完成 | 無 steps 的 transition 走同一支 `run_transition`；PATCH 擋 `state`；非法 transition 409 |
| 45 | 明細頁用工單元件顯示整條簽核鏈 | 完成 | `runtime-approvals.tsx` 用 `<Order>`；`runtime-approvals.test.tsx` |
| 46 | 事件寫入 outbox 表 | 完成 | `approvals/outbox.py`；事件型別是技術名稱（第 8 節）；發送程序在 Phase 6 |
| 47 | Dashboard 依 DSL 顯示計數、加總、分組 | 完成 | `dashboards.py`；`test_dashboard_closed_this_month_and_sum`、`runtime-dashboard.test.tsx` |
| 48 | Dashboard 數字遵守資料列範圍 | 完成 | `test_dashboard_respects_row_scope`、`test_dashboard_visibility` |
| 49 | 沒有資料的指標顯示為零 | 完成 | `test_dashboard_empty_returns_zero`；count／sum 顯示 0，group_by 沒有資料時顯示「沒有資料」而不是各組為零 |
| 50 | runtime 是獨立服務與 container，自己的 DB 角色 | 完成 | compose 的 `runtime` 服務（與 api 共用 image、只換 command）；`test_runtime_db_roles.py`、`test_runtime_boundaries.py` |
| 51 | 每個應用自己的 schema 與 DB Role，請求時切換 | 完成 | `app_role_connection`（`SET LOCAL ROLE`）；`test_runtime_isolation.py` |
| 52 | 部署只做加法變更，其他拒絕並說明 | 完成 | `ddl/planner.py`；實作比 #44 寬（空表允許、切回舊版不擋，第 8 節）；`test_runtime_planner.py` |
| 53 | 部署紀錄保存 DDL 與結果 | 完成 | `deployments.plan`／`log`、`schema_meta.ddl`；`test_deploy_worker.py` |
| 54 | 版本切換後立即生效，不重啟 | 完成 | `cache.py`（TTL 加 Redis pub/sub）；`test_publish_invalidates_cache_within_two_seconds` |
| 55 | Agent 沒有讀應用 schema 的工具 | 完成 | `test_engine_generation.py::test_generation_stage_tools_are_only_submit_and_dsl_schema`、`test_generation_inputs_have_no_application_rows`；`/runtime/internal/*` 要共享密鑰 |
| 56 | 畫面明顯「測試環境」標示 | 完成 | `runtime-shell.tsx` 固定條；`runtime-shell.test.tsx` |
| 57 | 平台 Dashboard 的「等我簽核」「我的應用」 | 完成 | `dashboard.py`（runtime 不可用時整格不顯示，不補 0）；`dashboard-figures.test.tsx` |
| 58 | Project 明細頁顯示 Application、測試版本與連結 | 完成 | `project-detail.tsx`；「應用資訊」到 `/applications/{id}`，有測試版本時另有「開啟測試環境」直開 `/apps/{code}`（#132，`project-detail.test.tsx`） |

**部分的 3 條**：#4、#12、#18 是 Phase 4 之後的設計取捨（`skipped` 取代 `not_applicable`、A06／A07 變成程式碼階段 Agent、Application 提早到建立 Project 時建立）。原本遺漏的 #20（沒有一步直開 `/apps/{code}` 的連結）已由 #132 補上。核對沒有發現會讓任何一條失效的實作 bug。

## 6. 各 PR 的未驗證項目彙整

「CI 跑得到嗎」欄回答：這項能不能靠 CI 或本機的自動化測試驗證。**跑不到的就是「尚未驗證」**，由 owner 或有授權的人處理。

| 來源 | 項目 | CI 跑得到嗎 | 狀態與處理 |
|---|---|---|---|
| 全部 | **真模型的生成品質**：MVP 需求能否一次生成涵蓋需求的 DSL、DSL 片段重交幾次、四個階段與整體的 Token 與成本是否在預算內（A03 200,000、A05 300,000、A04 300,000、A08 200,000）、需求修改指令的表現 | 否（要 `ANTHROPIC_API_KEY`、會花錢） | **沒驗證**。owner 用 `scripts/ai-smoke.py --scenario generate-deploy --mvp` 跑，或直接走 MVP 劇本第 3～5 步 |
| #85 | **MVP 驗收劇本**（從登入到 Dashboard 與部門隔離的全部步驟） | 否（要真模型、docker 全開、人眼確認畫面） | **⏳ 事後驗證**：owner 照 `docs/MVP_ACCEPTANCE.md` 跑一次，把 `MVP_ACCEPTANCE.md` 第 14 節的結果範本貼回 issue #85 |
| #83、#84、#86 | **瀏覽器實機畫面**：runtime 的列表、表單、明細、簽核按鈕與對話框、待簽頁、Dashboard 長條圖、測試環境條、工作區閘門與產出卡、應用程式中心 | 部分（vitest 元件測試與 CI 的 Playwright E2E；E2E 只走到確認文件閘門） | **沒驗證**；也沒有對照 `DESIGN.md` 的視覺檢查 |
| #84 | **簽核引擎與 Dashboard 在 compose 全開環境的實跑**（經 api、worker、runtime 與瀏覽器 token） | 否 | **沒驗證**；整合測試用同一個程序內的 ASGI client 與真的 PostgreSQL |
| #82、#83、#86 | 以上三票的 compose 煙霧測試只用範例 DSL 或 DemoProvider，且各自在獨立 compose 專案跑一次 | 否 | 已跑過一次（見第 4 節），**不是**整合後的 main；MVP 劇本會再走一遍 |
| #86 | 修改指令 → 新版本 → 重新部署（user story 8）與破壞性變更被 dry-run 擋下後的使用者流程 | 部分（FakeProvider 腳本測試） | 真模型行為沒驗證；「沒有加法變更的事先檢查」（dry-run 才擋）是已知限制 |
| #86 | 等待應用憑證時的 `app_release`（測試版本有程式碼服務且缺憑證）：生成任務本身不會自動接續 | 部分 | 已知限制；MVP 沒有程式碼服務，不會遇到 |
| #82 | worker 中途死掉時，`running` 的部署不會自動標成失敗（同一個應用之後的部署被 409 擋住，要手動處理） | 否 | 沒處理 |
| #82、#83 | 測試環境的應用角色兼任 schema 擁有者與請求角色；api、worker 仍是 superuser，所以「api 讀不到應用表」只能用替代驗收（非 superuser 探測角色） | 部分（替代驗收有測試） | 已知取捨；Phase 5 拆擁有者角色與 DML 請求角色 |
| #82 | 反向代理必須擋下 `/runtime/internal/*` | 否（Nginx 還沒建立） | 沒處理；`docs/SECURITY.md` 與 prod compose 註解已寫明 |
| #83 | 沒有樂觀鎖（兩人同時改，後寫的蓋過前寫的）；列表沒有點欄頭排序、篩選不同步到網址 | 否 | 沒處理（API 已支援 `sort`） |
| #84 | outbox 只寫、沒有發送程序（n8n 在 Phase 6）；`me/inbox` 逐一掃所有已部署應用，應用多了要評估效能 | 否 | 沒處理 |
| #84 | 程式碼服務代理仍在 api，沒有搬進 runtime（P4 報告已列） | — | 沒處理 |
| 全部 | **CI 本身**：GitHub Actions 已恢復執行；`b9df95b` 的 backend job 失敗原因沒有逐一檢視 | — | main 最新一次（`600f785`）全綠；本 PR 以 PR 頁面為準 |

## 7. 與規格書 Phase 3 與第 11 章驗證表的對照

### 規格書第九章 Phase 3 的任務與驗收

| 任務 | 對應 | 狀態 |
|---|---|---|
| Application DSL | `packages/application-dsl`（#87） | 完成 |
| JSON Schema 驗證 | `dsl-1.0.schema.json`＋跨段落引用檢查；api 寫版本前驗證、runtime 部署前驗證、agent-engine 每段片段驗證 | 完成 |
| 動態表單引擎 | runtime 的 manifest／寫入驗證（#83）與前端 `runtime-form` | 完成（瀏覽器未驗） |
| 動態列表引擎 | runtime 的列表查詢（篩選、排序、搜尋、分頁）與前端 `runtime-list` | 完成（瀏覽器未驗） |
| CRUD 生成 | Metadata 應用不產生程式碼（ADR-0001）：runtime 解釋 DSL 提供 CRUD API | 完成 |
| 查詢功能 | 列表的 `filter[...]`、`sort`、`q`、分頁（白名單與參數綁定） | 完成 |
| 資料庫模型生成 | A05 產資料模型 DSL（#86）；runtime 依 DSL 建 schema 與表（#82，只做加法） | 完成（真模型未驗） |
| 頁面生成 | A04 產頁面與 Dashboard DSL（#86） | 完成（真模型未驗） |
| 權限綁定 | `app_role_assignments`（#81）、資料列範圍（#83） | 完成 |
| 預覽模式 | 測試環境就是預覽（#44 決定；`/apps/{code}`） | 完成 |
| **驗收**：輸入簡單管理系統需求，可以生成真正可新增、查詢、修改、刪除資料的應用程式 | 全流程 | **程式與測試完成；真模型與 owner 劇本未驗證** |

### 規格書第 11.2 節的驗證表（IT 工作需求管理系統）

打勾的意思是「程式、測試與文件都完成」；全部打勾的項目仍要靠 MVP 劇本與真模型驗證才算通過，所以標 ⏳。

| 驗證能力 | 通過標準 | 狀態 | 依據與缺口 |
|---|---|---|---|
| 需求分析 | 能產生 PRD | ✅ ⏳ | Phase 2 的 A02（真模型品質見 `PHASE_2_REPORT.md`）；MVP 劇本第 3 步 |
| 系統設計 | 能產生功能架構 | ✅ ⏳ | A03 的應用架構 DSL（模組、選單、角色、資料列範圍）與產出卡；劇本第 4 步 |
| DB 生成 | 能建立所需資料表 | ✅ ⏳ | A05 的資料模型 DSL＋runtime 建 `app_<code>_test` schema、`work_request` 與固定表；劇本第 5 步 |
| UI 生成 | 能建立操作頁面 | ✅ ⏳ | A04 的頁面 DSL＋通用應用執行畫面；劇本第 4、7、8 步（瀏覽器未驗） |
| Backend | 能產生 CRUD API | ✅ ⏳ | Metadata 應用的 CRUD 是 runtime 的實體 API，不產生程式碼；劇本第 8、11 步 |
| 權限 | 能限制部門資料 | ✅ ⏳ | 四種資料列範圍（own／department／department_tree／all）的 200／404 矩陣測試；劇本第 7、9、12 步 |
| Workflow | 能產生需求處理流程 | ✅ ⏳ | A08 的簽核 DSL＋簽核引擎（兩關、40 小時條件、退回補件）；劇本第 4、10、11 步 |
| QA | 核心測試通過 | Phase 5 | ADR-0012：到 QA Agent 的 Phase 再補驗 |
| Deployment | 能部署測試環境 | ✅（測試環境）；正式環境 Phase 5 | 自動部署、重設、回復（#82、#86、#54）；正式環境發布需人工核准（ADR-0008），端點固定回 501 |
| Maintenance | 能辨識及修正一般錯誤 | Phase 7（Maintenance Agent 已先做，驗收另行） | ADR-0012：到對應 Phase 再補驗 |

issue 文字寫「五項打勾」，但列出的是七項（需求分析、系統設計、DB 生成、UI 生成、Backend、權限、Workflow），本報告依列出的七項處理。

## 8. 與 #44 假設的對照

Phase 3 的規劃（#44）與最後的實作差異如下，條目依影響大小排列；PR 內文的決定清單（#106、#123、#124、#129、#130）是來源。

| #44 的假設 | 實際 | 差異與影響 |
|---|---|---|
| 生成第一次成功時才建 Application，名稱與代碼由 Architect 決定 | Application 在**建立 Project 時**就建好（#47，同交易建 `app_repositories`）；`code` ＝專案名 slug＋Project id 前 6 碼，DSL 的 `app.code` 必須相符；首次生成只覆蓋 `name` | Phase 4 的 Gitea repo 名稱要先確定 code。#44 的「衝突加後綴」作廢 |
| 任務樹：A06／A07 固定新狀態 `not_applicable`，A06／A07 啟用回 409 | **沒有** `not_applicable`；沿用 #52 的 `skipped`。A06／A07 維持已實作、可啟停；新增階段 `architecture`（服務合約，在 Metadata 部署**之後**）、`app_release`（A11、平台邏輯）；任務樹 12 個階段 | owner 2026-12-26 決定（#129）。Agent 管理頁沒有「不適用」標示 |
| 破壞性變更（刪欄位、改型別、縮長度、加 NOT NULL）一律拒絕 | 只在資料表**有資料**時才擋；空表允許重建；切回舊版一律不擋、改記為 `retained`（欄位永不實際 DROP）；新唯一索引遇重複資料不論空表都擋 | ADR-0015 已補充；影響 user story 9、52 |
| `applications.status` 以外的部署狀態只有 queued／running／succeeded／failed | 另有 `waiting_secrets`（migration 0018，程式碼服務缺憑證時） | Phase 4 加入 |
| runtime 對 `users` 有 SELECT | 只開非敏感欄位（不含 `password_hash`、`external_subject` 等）；`runtime_admin` 只有 CREATE ON DATABASE 與 CREATEROLE，不 GRANT 給任何人；兩者 NOINHERIT；migration 0010 接在 0016 之後（沒有 0008） | 比 #44 更嚴格；migration 編號鏈 0009 → 0011～0016 → 0010 → 0017 → 0018 |
| 選人用下拉選單 | Project owner 常只有 General User，沒有 `users.read`：改負責人與指派使用者都用**員工編號**；`GET role-assignments` 在可管理時一併回部門與平台角色選項 | #106 的決定 |
| 「我的應用」是獨立頁面與端點 | `GET /applications?mine=true`，只算明確的角色指派，不含 DSL `default` 角色 | 頁面分頁「全部應用」「我的應用」；側欄只有一項「應用程式中心」 |
| 部署成功後由 api 通知 runtime 失效快取 | 由 **worker** 在部署完成時 `PUBLISH jb-one:runtime:app-invalidated`，runtime 訂閱；另有 TTL 後備 | 發送端不同 |
| 內部介面用平台 token | `/runtime/internal/*`（部署、dry-run、重設測試資料、使用者待簽彙總）用共享密鑰 `RUNTIME_INTERNAL_SECRET`；使用者 token 一律 401 | 正式環境的反向代理必須擋下 |
| 非空 `services` 時 runtime 回 501 | runtime 完全不解讀 `services`；程式碼服務由 api 的 `service_proxy` 代理（Phase 4） | 代理沒有搬進 runtime |
| 平台 API 只有 #44 列的幾支，`/rollback`、`/publish` 不做 | 另有 `GET /projects/{id}/application`、`GET /applications/{id}/deployments`、`POST …/environments/test/rollback`、`GET …/versions/compare`、`POST …/publish`（固定 501）、`repo/provision`、`GET\|PUT …/secrets` | Phase 4 擴充 |
| 權限碼只新增 `applications.read`、`applications.manage` | 另有 `contracts.confirm`、`gitea.admin`、`app_secrets.manage`（Phase 4）；Project Owner 角色本身沒有 `applications.manage`，靠專案 owner 成員資格；Department Admin 沒有 `applications.read` | 權限矩陣比 #44 多 |
| 核准與退回是 transition | 獨立端點 `POST …/approval/{approve\|reject}`；簽核檢視叫 `/approvals`（GLOSSARY 避免 Workflow 一詞）；主管就是送出人時往上找上一層主管；被指派的核准人即使不在讀取範圍也能看該筆記錄 | #130 的決定 |
| outbox 事件為「已送出」「已核准」等 | `event_type`：`record.submitted`、`record.transitioned`、`approval.approved`、`approval.rejected`、`approval.completed`、`record.closed`；payload 只放 title 與使用者 id，不放姓名與 email | Phase 6 的 n8n 對照這份清單 |
| 需求階段產出五份文件 | continue 的條件是**六份**文件（含 `REQUIREMENTS.json`）全部 confirmed，而且操作者是專案 Owner 或任務發起人（IT Admin 沒有例外） | — |
| `app_release` 走 Celery 排隊 | 在**同一個 worker 程序內** `await run_deployment()`（不排 Celery 再輪詢，避免 worker 只有一個並行名額時自己等自己）；走 #54 的完整部署流程 | 階段逾時＝A11 逾時加建置總時限 |
| DSL 條件運算子 `{field, op, value}` | 12 種 op（eq、ne、gt、gte、lt、lte、in、not_in、contains、is_empty、is_not_empty、within）；核准人類型 role、department_manager、record_user_field、user | schema 比 #44 敘述豐富 |
| DSL 套件在 `application-dsl/` | 在 `packages/application-dsl/`（Python 套件 `jb_one_dsl`），沒有加進 pnpm workspace；TypeScript 型別手寫並以測試對齊，不是從 Schema 產生 | — |
| runtime 的測試放 `apps/runtime/tests/` | 需要真 PostgreSQL 的 runtime 整合測試放 `apps/api/tests/test_runtime_*.py`；`apps/runtime/tests/` 只有純邏輯與邊界 | 看覆蓋率要兩處都看 |

另外，#44 的「建議拆票」(a)～(g) 實際是七張票 #87、#81、#82、#83、#84、#86、#85，前端分散在各票（應用程式中心在 #81、執行畫面在 #82／#83／#84、工作區與產出卡在 #86），沒有獨立的前端票。

## 9. 本 PR 發現並處理的問題

文件對照程式碼的核對（抽查腳本加人工逐段審閱）修了這些不一致：

- **過期的敘述**：README「Phase 3 的 DSL 生成流程（#86）、Runtime 資料 CRUD 與簽核引擎尚未完成」、ARCHITECTURE「Metadata 生成還沒有」、DEVELOPMENT「在還沒有 Agent 產生版本之前」、ERD `incidents.application_id`「applications 在 Phase 3 建立後補上 FK」（實際沒有補）、ERD「尚未建立」寫「測試與正式部署」（`deployments` 已存在）、ERD `app_repositories` 的 runtime 權限描述（實際 runtime 碰不到這張表）、API_SPEC「Agent 管理」寫未實作 A04～A12（現在只有 A09～A11）、API_SPEC 與 APPLICATION_DSL 把程式碼服務代理寫成「runtime 出現後搬到 runtime」（實際仍在 api）、AGENTS_CATALOG 寫 A11 只有「產生版本與測試部署」階段與「建置及部署程式碼階段尚未實作」（`app_release`、`build`、`deployment` 三個平台邏輯階段都已實作，A11 本身仍不呼叫模型）。
- **與程式碼不符的數字**：API_SPEC 的 `POST /ai/generate` 寫 7 個階段子任務（實際任務樹 12 個階段）、SECURITY 寫「api、worker、migrate 共用 `POSTGRES_USER`」（compose 實際上 sandbox-worker、ops-worker 也用）、AGENTS_CATALOG「新增或啟用一個 Agent」的步驟寫 `stages.py` 有 `implemented` 欄位（實際由 `kind` 推導）與 seed 行為。
- **缺漏**：API_SPEC 的總覽分組表漏列 Phase 3 的端點（`/continue`、`/versions`、`/app-versions/{id}`、`/role-assignments`、`/repo/provision`、runtime 的實際路徑）、錯誤碼表缺 `DEPLOY_ABORTED`、`AI_NO_PREVIOUS_STAGE` 與幾個 Agent 流程自己丟的 `detail_code`；ARCHITECTURE 的 ADR 表沒有標示 0001、0011、0012、0015、0016、0017 已實作的部分，也沒有資料庫角色與應用 schema 的圖；SECURITY 沒有 Agent 工具清單與「各連線身分一覽」；APPLICATION_DSL 沒有生成流程如何產出 DSL（`validate_sections()`、片段驗證、`app_release`）、runtime 實作範圍與已知限制、`schema.*` 錯誤碼的完整清單；GLOSSARY 缺簽核引擎、待簽、部門主管、應用 Dashboard、outbox、runtime schema 版本、DSL 片段、組裝。
- **Markdown 問題**：APPLICATION_DSL 的 `pattern` 列表格內 `(a|aa)+` 的 `|` 沒有跳脫，會把表格切成多欄（已跳脫）；兩處行首的 `#48`、`#82` 被 lint 當成標題（已跳脫）；幾處清單、程式碼區塊前後缺空行與檔尾多餘空行。
- **沒有處理的**：`database/seeds/seed.py` 檔頭註解寫「A03、A05～A07 enabled」，漏了 #86 的 A04、A08（註解，不影響行為；本票的範圍是文件與腳本，沒有動它）。

另外補上：`scripts/ai-smoke.py` 加 `--mvp`（改用 MVP 驗收的需求文字，與劇本第 3 步同一段）；`docs/DEVELOPMENT.md` 補「重設測試資料與測試帳號」「文件對照抽查」兩節與 `--mvp` 選項；根目錄 `.markdownlint-cli2.jsonc`。

## 10. 已知問題與風險

完整清單見 `docs/SECURITY.md`「尚未實作或已知風險」與「Phase 4 程式碼服務風險總表」。Phase 3 最需要注意的：

- api、worker、migrate、sandbox-worker、ops-worker 共用平台擁有者帳號（`POSTGRES_USER`，superuser）；`runtime`／`runtime_admin` 的隔離對這些服務沒有效果（拆出受限帳號留待之後）。
- 測試環境的 `app_<code>_test` 兼任表擁有者與請求角色：請求處理若有 SQL 注入，可對該應用 schema 做 DDL。查詢一律用 SQLAlchemy Core、識別字來自 DSL 白名單、值參數化，並有 Semgrep 規則與注入字串測試擋住，但風險仍在，Phase 5 要拆。
- 內部介面（`/runtime/internal/*`）靠共享密鑰與網路隔離；反向代理還沒建，正式環境要擋下。runtime 沒有 rate limit。
- outbox 只寫不發；簽核通知、n8n 都在 Phase 6。
- 名錄讓同一應用的任何成員查得到全公司啟用中同仁的 username 與員工編號（選擇負責人需要）。
- 部署的 `running` 狀態不會因 worker 當掉而自動結束。
- 沒有樂觀鎖。

## 11. owner 待決事項

1. **MVP 驗收由誰、何時跑。** 照 `docs/MVP_ACCEPTANCE.md` 在 docker 全開、有 `ANTHROPIC_API_KEY` 的環境跑一次（約花數十萬到上百萬 Token；`AI_MONTHLY_BUDGET_TWD` 預設 3000），結果貼回 issue #85。
2. **真模型生成失敗時的處理方向。** 如果 AI 產的 DSL 常常驗證不過或缺功能，是要調 prompt／工具、放寬預算與重交次數，還是先接受「AI 產骨架、人修 DSL」？目前沒有 DSL 手動編輯器（#44 明確排除）。
3. **api、worker 的受限資料庫帳號何時拆**，與測試環境應用角色的擁有者／請求角色分離（Phase 5 預定）。
4. **outbox 發送程序**：Phase 6 的 n8n，或是先做平台內通知。
5. **程式碼服務代理何時搬進 runtime**（P4 報告第 10 節第 6 項，Phase 3 沒有承接）。
6. **#80 與 #87 重複**：#96 的說明提到另一個 session 在做同一張票；請確認 #80 已關閉。
7. **`contracts.confirm` 等 Phase 4 待決事項**仍照 `PHASE_4_REPORT.md` 第 10 節。

## 12. 代為決定（本 PR，請 owner 過目）

- 抽查腳本放 `scripts/check-docs-alignment.py`，**只確認名稱存在**，CI 不跑；腳本載入兩個 FastAPI app 取得實際路由（需要 uv，不連資料庫）。
- 沒有把 markdownlint 加進 CI：專案原本沒有設定，加了 `.markdownlint-cli2.jsonc` 讓 `npx markdownlint-cli2` 可以在本機跑；關掉的規則寫在檔案註解裡。
- 規格書第 11 章表格的「五項打勾」依 issue 實際列出的七項處理（見第 7 節）。
- MVP 劇本的測試帳號（兩個部門的申請人與主管、資訊部人員）、需求文字與預期畫面是依前端元件與範例 DSL 設計的，沒有照著跑過。
- `PHASE_3_REPORT.md` 的 user stories 狀態依程式碼與測試核對（第 5 節）；對模型品質有依賴的標 `*`。

## 13. 下一階段建議

依序：

1. owner 跑 MVP 驗收劇本（第 11 節第 1 項），把結果與缺漏回報；依結果決定要調 Agent 的 prompt、預算還是 DSL 能力。
2. 在 docker 全開的環境對 main 重跑一次 `ai-smoke.py --scenario generate-deploy --mvp`（DemoProvider），確認簽核引擎與 Dashboard 經 api、worker、runtime 的路徑。
3. 瀏覽器實機走過 runtime 畫面與工作區，必要時補 Playwright 的 runtime 案例（需要 CI 啟動 runtime 與 migrate 服務）。
4. 處理 Phase 3 留下的安全債：api、worker 的受限帳號、應用角色拆擁有者與請求角色、內部介面的反向代理規則。
5. 進入 **Phase 5**（QA Agent、Security Agent 與資安閘門、正式環境發布與人工核准）；ADR-0012 的 QA 與正式 Deployment 驗證在那時補。
