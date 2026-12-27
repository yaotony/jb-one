# Metadata Runtime 在應用交易裡直接寫平台的事件 outbox

ADR-0011 要求 runtime 有可靠的事件 outbox，n8n 失效不能影響簽核。Phase 3 的簽核引擎（#84）先把事件寫在每個應用 schema 自己的 `outbox` 表，但沒有任何程序投遞它；Phase 6 的 P6-a（#69）另外建了平台 `public` schema 的 `event_outbox` 與 event-dispatcher（HMAC 簽章、退避、告警、流程副本），自動化流程與通知都訂閱它。ADR-0019 把「應用 schema 的 outbox 由誰投遞」留給 P6-a2（#68），本 ADR 是這個決定。

## 決定

1. **runtime 直接寫平台 `event_outbox`，不再使用應用 schema 的 `outbox`**（測試與正式環境）。資料異動與簽核的請求本來就在一個應用交易裡（`SET LOCAL ROLE <應用請求角色>`）；寫完資料後，**同一個交易**用 `set_config('role', 'none', true)` 暫時回到登入角色 `runtime`，寫 `event_outbox`（廣播一筆，訂閱的 active 流程各一筆副本，同 api 的 `emit_event`），再切回應用角色。業務 rollback 時事件一起消失；commit 成功事件就一定在 outbox，之後的投遞、重試、告警、副本、重跑全部沿用 #69／#62 的 event-dispatcher。
2. **`runtime` 第一次有平台表的寫入權限，範圍壓到最小**（migration 0028，`docs/SECURITY.md` 資料庫角色矩陣）：
   - `event_outbox` 只有**欄位層級的 INSERT**（`id`、`event_type`、`occurred_at`、`project_id`、`actor_user_id`、`payload`、`target_flow_id`），沒有 SELECT／UPDATE／DELETE：看不到也改不了任何事件與投遞狀態（`status`、`attempts`、`next_attempt_at` 只能是預設值）。
   - `automation_flows` 只有欄位層級的 SELECT（`id`、`project_id`、`trigger_event_type`、`status`、`created_at`），用來寫副本。
   - `event_outbox` 啟用 **Row Level Security**，policy `runtime_app_events` 只放行 `runtime` INSERT：`event_type` 是 `record.%`／`approval.%`；`project_id` 屬於某個應用；`target_flow_id` 是 NULL 或同 Project、同觸發型別、active 的流程。runtime 即使被攻破也偽造不了 `release.*`、`specification.confirmed` 等平台事件，也塞不了副本給別的 Project 的流程。平台擁有者（目前 api、worker、event-dispatcher 共用的 superuser，也是表擁有者）不受 RLS 影響。
3. **QA 環境的事件不送出**：QA（`app_<code>_qa`，合成身分、每次重建）的事件只寫 QA schema 自己的 `outbox`，不進平台 outbox。測試與正式 schema 的 `outbox` 表從此不再寫入，依 ADR-0020 保留不 DROP；#68 之前累積在那裡的事件**不補送**（當時沒有消費者，補送會讓 n8n 收到過期的通知）。
4. **事件型別**（對齊既有的 `<資源>.<過去式動作>` 命名，登記在 api `services/events.py` 的 `APP_EVENT_TYPES` 與 runtime `app_events.py`）：資料 `record.created`／`updated`／`deleted`／`transitioned`／`closed`；簽核 `approval.submitted`（原 #84 的 `record.submitted` 改名）／`approved`／`rejected`／`returned`（單被退回、記錄回到 `reject_to` 等補件，對應票上的「退回」）／`completed`／`overdue`。同一個交易的多筆事件 `occurred_at` 依序各加 1 微秒，投遞順序與發生順序一致。
5. **payload 只放識別資訊**：應用（id、code、name）、環境、實體（code、name）、`record_id`、`title`（`title_field` 的值）、`detail_page`、`applicant_id`、`current_approver_ids`、transition／狀態／步驟的代碼與名稱、`instance_id`。**DSL 1.0 沒有欄位分級**，所以採最嚴格的過濾：`title` 以外的欄位值一律不放（`record.updated` 只列 `changed_fields` 代碼）；不放姓名、email。
6. **目前簽核人與逾期提醒也由 runtime 負責**：收件人解析的 `current_approver` 經 runtime 內部介面查「當下」還在等的核准人（api 不連應用 schema，ADR-0016）；逾期提醒是 runtime 的背景任務（`APPROVAL_OVERDUE_HOURS`、`APPROVAL_OVERDUE_SCAN_INTERVAL_SECONDS`），在應用交易裡標記 `approval_steps.overdue_notified_at`（固定表 v3）並寫 `approval.overdue`，同一關只提醒一次。

## 考慮過的選項

- **保留應用 schema 的 `outbox`，由 event-dispatcher 或 runtime 的背景程序定期搬到平台 outbox**：交易一致性一樣好（寫入時仍是同一個交易），但多一段「搬運」：每個應用、每個環境都要輪詢，搬運本身要處理重複搬（搬到一半掛掉）、搬運延遲、應用 schema 越來越多時的掃描成本；event-dispatcher（平台擁有者連線）若要讀應用 schema，等於讓平台帳號依賴應用 schema 的存取，違反 ADR-0016「api／worker 不碰應用 schema」的方向；交給 runtime 搬則 runtime 一樣需要寫平台 outbox 的權限，只是多繞一圈。
- **runtime 經內部 HTTP 請 api 寫**：api 寫自己的表最自然，但 HTTP 呼叫不在應用交易裡——應用交易 commit 後才呼叫會在中間掛掉時遺失事件，commit 前呼叫則 api 寫成功、應用交易 rollback 時多出不存在的事件，兩者都破壞 ADR-0019「業務成功＝事件一定會被投遞」；要補就得再做一層 outbox，回到上一個選項。
- **runtime 自己投遞到 n8n**：重做 #69 的簽章、退避、告警、流程副本與重跑，n8n 也會有兩個事件來源；ADR-0019 規定事件只由平台 outbox 送出。
- **給應用請求角色（`app_<code>_test` 等）INSERT 權限，不切回 `runtime`**：少一次角色切換，但每個應用角色都多了平台表權限，應用請求處理的 SQL 注入就能直接寫平台表；切回 `runtime` 讓權限只在一個角色上、只在 runtime 自己的程式碼路徑使用。
- **用 SECURITY DEFINER 函式代寫**：runtime 只需要 EXECUTE，驗證與副本邏輯在函式裡；但函式由 superuser 擁有、要自己固定 `search_path`，副本邏輯會在 SQL 與 Python（api 的 `emit_event`）各一份，改起來都要 migration。欄位層級權限加 RLS 已經能表達同樣的邊界。

## 後果

- runtime 的每個寫入請求多兩到三個查詢（查 Project、查訂閱流程、INSERT）；都在同一個交易內，n8n 停機不影響。
- `runtime` 角色的權限矩陣多了一列（`event_outbox` INSERT），`docs/SECURITY.md` 與 `test_app_events.py` 固定這個邊界（偽造、讀取、修改一律被拒）。之後拆出 api／worker 的受限帳號（非表擁有者）時，`event_outbox` 已經啟用 RLS，**必須為它們另加 policy**，否則投遞程序讀不到事件。
- 測試環境的事件也會送到 n8n（payload 帶 `environment`，通知主旨標「測試環境」）；流程沒有過濾環境時，測試資料的通知會寄給真人。是否預設只送正式環境待 owner 決定（`PHASE_6_REPORT.md`）。
- DSL 加上欄位分級（或「可出現在通知的欄位」白名單）之前，通知只能顯示 `title`；要更多欄位需要新的 `dsl_version` 與本 ADR 的修訂。
- 逾期門檻是平台層設定，DSL 1.0 沒有每一關各自的期限；同一關只提醒一次，不會重複催。
