# Workflow Agent 交流程規格、平台編成 n8n 草稿，由人確認啟用

P6-g2（#72）要讓 A08 Workflow Agent 依需求產生自動化流程（通知、逾期提醒、排程寄送報表、外部串接）。票是 Phase 3 前寫的：當時 A08 規劃成「產自動化流程定義的 Agent」，但 P3-f（#86）已經把 A08 實作成 Metadata 階段 `workflow`，產 Application DSL 的 `approvals`；自動化流程的平台（P6-b #62 流程與版本、P6-c #63 平台節點、P6-e #66 報表匯出）也已經在 Phase 6 做好。本 ADR 決定 A08 怎麼產生流程、排在任務樹的哪裡、產出怎麼進到平台。

## 決定

1. **A08 有兩個子圖，同一個 Agent 代碼**：`workflow`（Metadata 階段，產 DSL 的 `approvals`，#86 不變）與新的 `automation`（產 n8n 自動化流程草稿）。不新增 Agent 代碼：12 個 Agent 是規格書的編號，Agent 管理頁、權限與成本統計都以代碼為單位，簽核與自動化本來就是同一個 Agent 的工作（ADR-0011：簽核在 DSL，n8n 只做周邊）。兩個階段共用 A08 的模型、預算、逾時與重試設定。
2. **`automation` 排在 `app_release` 之後、`architecture` 之前**（任務樹變成 14 個階段）：流程要引用**部署後**的 DSL（實體、狀態、動作、簽核關卡、角色、報表），所以要在組裝與部署之後；不放在程式碼階段之後，因為程式碼階段可能停在「建置通過、待合併」（`CODE_AUTO_MERGE_ENABLED=false`），排在後面會讓流程永遠等不到；`testing`（A09）仍是最後一個。
3. **需求沒有自動化需要時階段 `skipped`**：先看已確認的需求文件、結構化需求與最新訊息有沒有「通知、提醒、排程、每月、逾期、Email、Teams、串接、API、報表…」等關鍵字（`catalog.SIGNAL_KEYWORDS`；英文要完整的字），都沒有而且這個專案也沒有 Agent 先前產生的流程 → 不呼叫模型直接略過；模型判斷不需要（交空陣列）也略過。Agent 回 `stage_status="skipped"`，worker 把子任務 `running → skipped`（狀態機新增這個轉換），父任務照常往下跑。
4. **模型交「流程規格」，不交 n8n JSON**：觸發（事件型別、實體、cron、環境）、節點圖（6 種節點：收件人解析、送 Email、送 Teams、呼叫外部連線／匯出報表、等待、IF；`after`／`branch` 組成樹狀分支）、需要的外部連線（key、類型、用途）、需人工提供的項目。平台的固定參數（`baseUrl`、簽章金鑰佔位、`flowId`）、觸發節點、篩選事件的 IF（應用事件依實體與環境過濾）與回報執行結果節點由 `compile.py` 補上（純函式、結果固定）。
5. **兩層白名單**：Agent 只能用 `AGENT_NODE_TYPES`（6 種），比平台的 `ALLOWED_NODE_TYPES` 窄——**不能用 Code 節點**（可以發任意 HTTP 請求）、Webhook、Set、Merge、Switch。提交時先用 Pydantic（工具的 JSON Schema）與 `flow_issues()` 驗：節點白名單、觸發事件型別存在於平台登記的 `EVENT_TYPES`、收件人規則合法（不能指定個別使用者、`role` 只能是專案角色、`app_role` 要在 DSL、目前簽核人只能用在應用事件）、引用的實體、狀態、動作、關卡、報表存在於 DSL、cron 格式、節點圖（送出前要有收件人、收件人不能接在收件人後面）。不合格以 `tool_result(is_error)` 帶 JSON 路徑重交，沿用 #86 的提交迴圈與 `agents.max_retries`（`submit_loop`）；超過 → `AI_AUTOMATION_INVALID`（失敗原因 `automation_invalid`）。寫入前平台再驗一次（`validate_definition`、`normalize_cron`、節點 ⊆ `COMPILED_NODE_TYPES`）。
6. **產出寫成草稿，不啟用、不同步 n8n**（`app.services.automation_drafts.save_agent_drafts`）：`automation_flows` 新增 `source_task_id`、`agent_key`（同 Project 唯一）、`agent_spec`（migration 0030）。新 key → draft v1（`source='agent'`）；既有 key → 定義或觸發有變才產新版本。**流程啟用中時不改觸發事件型別與 cron**（已在 n8n 跑的版本是照原本的觸發設計的），在對話說明要停用後再改；新版本不會自動推送。
7. **外部連線由人選**：Agent 不知道連線 ID，定義裡放 `__JB_ONE_CONNECTION_<KEY>__` 佔位。Project Owner 在工作區右欄「確認啟用」（`POST /automation-flows/{id}/confirm`）：每個佔位換成一條啟用中、允許這個 Project、類型相符的外部連線（剛好一條可用就自動用，多條要選，沒有就回 409 `AUTOMATION_CONNECTION_REQUIRED` 請 IT Admin 建立），產新版本後走既有的啟用流程。綁定記在 `agent_spec.connections[].connection_id`，Agent 之後重新產生同一條流程時沿用，不用再選。還有佔位的流程 `POST /activate` 也回 409。
8. **修改沿用 P3-f 的需求修改機制**：在同一段對話說「逾期三天再提醒一次」＝新的生成任務（需求文件新版 → 確認 → continue → DSL 修改 → 部署 → `automation`）。`automation` 拿到 Agent 先前產生的流程規格與最新訊息，沿用 key 產新版本，並由程式（不靠模型）比對兩版規格，在對話說明差異（觸發、節點增減與調整、新的外部連線）。
9. **知識庫**：`automation` 以系統摘要、流程名稱與最新訊息檢索（`knowledge_search`，任務發起者的可見範圍，ADR-0018），結果放進 prompt；檢索失敗只記警告。A08 的內部工具因此多了 `knowledge_search`，模型的工具只有 `submit_automation_flows`。

## 考慮過的選項

- **擴充 `workflow` 階段，一次產 DSL approvals 與自動化流程**：少一個階段，但那時 DSL 還沒組裝、驗證、部署，流程引用的狀態與報表可能在 `app_release` 被拒；DSL 片段與 n8n 草稿的驗證、重交、失敗原因也會混在一起，片段不合格時連流程一起重來。
- **新增 Agent 代碼**：Agent 編號固定 12 個（規格書 2.3、`agents_catalog.py`、seed、Agent 管理頁），多一個代碼要動 seed 與權限；而且簽核與流程自動化在規格書本來就是同一個 Agent。
- **讓模型直接寫 n8n workflow JSON**：彈性最大，但平台節點的佔位字串、`baseUrl`、`flowId`、IF／Wait 的參數格式都要模型寫對，錯一個就在執行時失敗；白名單也只能靠事後過濾，模型很容易拿 Code 節點解決問題。流程規格＋編譯讓白名單成為「只能表達這些」而不是「事後擋掉」。
- **排在 `testing` 之前（程式碼階段之後）**：票上的寫法，但 `CODE_AUTO_MERGE_ENABLED=false` 時任務停在 `deployment` 之前，自動化流程永遠不會產生；流程也不依賴程式碼服務。
- **Agent 產出直接啟用**：違反「n8n 只做周邊、正式動作要人確認」的方向；而且外部連線的選擇、Teams 頻道、要不要寄給真人都需要人判斷。
- **用平台的事件分送依實體過濾（不在 n8n 裡放 IF）**：要改 `emit_event` 與 runtime 的副本邏輯並加欄位；目前用編譯時加的「篩選事件」IF 節點即可，之後若流程數量大到 n8n 負擔過重再評估。

## 後果

- 任務樹 14 個階段；舊任務樹沒有 `automation`，照樣顯示。`TRANSITIONS["running"]` 多了 `skipped`。
- `automation` 失敗時父任務 `failed`（失敗原因 `automation_invalid`），但應用已在測試環境；重新執行只重跑這個階段之後的部分。
- 編出來的 IF（typeVersion 2）與 Wait（typeVersion 1.1，`resume=timeInterval`）參數沒有在真的 n8n 上跑過，要 owner 在真環境確認（PR 的 NEEDS_VERIFY）。
- 外部連線的名稱會出現在 Project Owner 的「確認啟用」選單（只有名稱與 ID，沒有設定與憑證）；連線清單本身仍只有 `integrations.manage` 看得到。
- Agent 產生的流程預設只處理**正式環境**的應用事件（規格的 `environment` 預設 `production`），避免測試資料寄給真人（ADR-0021 的後果）；需求明確要測試環境才會用 `test`。
- 報表（`reports`）同時改由 A04 產生（#66 留下的）：skeleton 的頁面型別多了 `report`，A04 一起交報表頁、報表 widget 與報表定義，`app_release` 組裝時用 UI 片段的 `reports`（舊片段沒有這個鍵時沿用上一版）。自動化流程的「匯出報表」只能引用 DSL 裡的報表代碼。
