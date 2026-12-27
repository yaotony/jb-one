# 發布流程（P5-e2 #77）

把應用的一個版本從測試環境放上正式環境，一律走「發布申請 → 核准 → 部署」（[ADR-0008](adr/0008-production-publish-requires-human-approval.md)）。正式環境本身、正式部署與部署當下的自動回復見 [ADR-0020](adr/0020-production-schema-changes-backup-and-rollback.md) 與 P5-e1（#139）；本文件說明申請、核准、閘門、狀態與回復的規則。

程式碼位置：

| 項目 | 位置 |
|---|---|
| 狀態機與核准規則 | `apps/api/app/services/releases.py` |
| 閘門與變更類型 | `apps/api/app/services/release_gates.py` |
| 稽核、站內通知、平台事件、SSE | `apps/api/app/services/release_events.py` |
| API | `apps/api/app/api/v1/releases.py`（端點清單見 [API_SPEC.md](API_SPEC.md)「發布申請與核准」） |
| 核准後的部署、回復後的收尾 | `apps/worker/jb_one_worker/production_release.py`、`release_tasks.py` |
| 正式部署與回復本身（P5-e1） | `apps/worker/jb_one_worker/production.py` |

## 誰可以做什麼

| 動作 | 誰可以 |
|---|---|
| 申請發布 | 該 Project 的成員（owner 或一般成員），或有 `applications.manage` 的人（IT Admin） |
| owner 階段核准／退回 | 該 Project 的 owner 成員，**不能是申請者** |
| IT Admin 階段核准／退回 | 有 `releases.approve.admin` 的人（System Admin、IT Admin），**不能是申請者，也不能是 owner 階段的核准者** |
| 取消申請 | 只有申請者，而且還在 `pending` 或 `owner_approved` |
| 手動回復正式環境 | Project owner 或有 `applications.manage` 的人；原因必填 |
| 查看申請 | 看得到應用的人（Auditor、IT Admin 經 `applications.read` 看全部） |

- 權限碼只新增 `releases.approve.admin`；其他動作沿用 Project 成員資格與 `applications.read`／`applications.manage`。
- 看不到應用回 404；看得到但不符合資格回 403；順序或狀態不對回 409 `RELEASE_INVALID_TRANSITION`（例如 `code` 申請還在 `pending` 時 IT Admin 就按核准）。
- 退回必填意見，核准意見選填。意見與申請說明只進稽核與申請明細，不進平台事件（n8n）。

## 變更類型與核准矩陣

建立申請時，和**申請當時的正式版本**（`base_version_id`，第一次發布為空）比較：

| 變更類型 | 判斷 |
|---|---|
| `dsl_only` | 只改 DSL，正式環境 dry-run 沒有保留項目 |
| `code` | 任何程式碼服務的 image digest 不同，或服務增減；第一次發布而且有程式碼服務 |
| `destructive` | 正式環境 dry-run 有「保留」項目：DSL 拿掉實體、欄位、列舉選項、簽核狀態（ADR-0020 永不 DROP，資料留在資料表，但新版畫面看不到）。同時改到程式碼服務也算 `destructive` |

正式環境 dry-run 有「擋下」項目（欄位改型別或關聯實體、縮短長度、改必填或唯一等）時，申請直接被拒：409 `RELEASE_SCHEMA_BLOCKED`，`details` 是擋下的欄位與建議（正式環境部署不會成功，要修改 DSL 後重新產生版本）。

| 變更類型 \ 申請者 | 一般成員（或 IT Admin，非 owner） | Project owner | Project owner 且是 IT Admin |
|---|---|---|---|
| `dsl_only` | 另一位 Project owner 核准 → 部署 | owner 階段自動通過 → 直接部署 | owner 階段自動通過 → 直接部署 |
| `code`／`destructive` | Project owner 核准 → IT Admin 核准 → 部署 | owner 階段自動通過 → IT Admin 核准 → 部署 | owner 階段自動通過 → **另一位** IT Admin 核准 → 部署 |

- 申請者本人就是 Project owner 時，owner 階段在建立申請時自動通過：寫一筆 `release_approvals.auto=true` 與稽核 `release.owner_auto_approved`。
- IT Admin 階段的核准者不能是 owner 階段的核准者：一位同時是 Project owner 與 IT Admin 的人，在一筆申請裡只能核准一段。
- AI 不能發布：發布、核准、回復端點只接受使用者的 access token；Agent 的工具清單與 A12 的白名單修復動作都沒有發布相關的工具（測試守住，見 [SECURITY.md](SECURITY.md)）。

## 閘門

建立申請時與**最後一段核准**時都檢查；不通過回 409，`details` 列出每一項未通過的項目（`key`、`label`、`message`、`code`、`fields`）。只有一項不通過時錯誤碼是那一項的代碼，多項時是 `RELEASE_GATE_FAILED`。

| key | 條件 | 單獨不通過的錯誤碼 |
|---|---|---|
| `project_active` | Project 未封存 | `RELEASE_GATE_FAILED` |
| `not_in_production` | 版本不是目前的正式版本 | `RELEASE_GATE_FAILED` |
| `test_version` | 版本是目前的 `test_version_id`，而且這個應用**最近一筆測試環境部署**就是這個版本、狀態 `succeeded`（測試環境有部署進行中或剛失敗時不能發布） | `RELEASE_GATE_FAILED` |
| `scan` | `scan_status` 為 `passed` 或 `not_applicable`（P5-c #74） | `RELEASE_GATE_FAILED` |
| `qa` | `RELEASE_REQUIRE_QA_PASSED=true`（**預設**，P5-b1 #75 起）時 `qa_status` 必須是 `passed`：版本要在測試環境跑過一次 QA 而且通過（任務樹的 `testing` 階段會自動跑；手動在應用的「測試」分頁「重新執行 QA」，見 [API_SPEC.md](API_SPEC.md)〈QA 執行〉）。QA 環境錯誤或取消時 `qa_status` 回到 `not_run`，要重跑。QA 失敗或環境錯誤時，觸發者與 Project owner 會收到站內通知（#152）。設成 `false` 只限緊急情況（QA 不擋，核准者要自行確認測試結果） | `RELEASE_GATE_FAILED` |
| `service_migrations` | 沒有自帶 migration 的程式碼服務（ADR-0020 第 7 點，與正式部署同一個判斷） | `SERVICE_MIGRATION_UNSUPPORTED` |
| `secrets` | 正式環境的應用憑證齊全（只列名稱，不列值） | `SECRETS_NOT_CONFIGURED` |

另外：

- 同一個應用同時只能有一筆進行中的申請（`pending`、`owner_approved`、`approved`、`deploying`；部分唯一索引）：409 `RELEASE_IN_PROGRESS`。
- 部署前（worker）再確認一次：目前的正式版本仍是 `base_version_id`，否則申請轉 `failed`（`RELEASE_BASE_CHANGED`），要重新申請（期間有別的發布或回復，原本的 dry-run 與變更類型已經不準）。
- 申請前可以用 `GET /applications/{id}/releases/preview?version_id=` 看變更類型、需要誰核准與每一項閘門的結果（畫面的「申請發布」對話框）；預覽不建立任何資料，runtime 無法使用時 `schema_check` 為 null。
- 申請時的閘門結果、dry-run 摘要與服務差異存在 `release_requests.gate_snapshot`。

## 狀態機

```mermaid
stateDiagram-v2
    [*] --> pending: 申請（一般成員）
    [*] --> owner_approved: 申請（Project owner，code／destructive，自動通過 owner 階段）
    [*] --> approved: 申請（Project owner，dsl_only，自動通過）
    pending --> owner_approved: owner 核准（code／destructive）
    pending --> approved: owner 核准（dsl_only）
    owner_approved --> approved: IT Admin 核准
    pending --> rejected: 退回
    owner_approved --> rejected: 退回
    pending --> cancelled: 申請者取消
    owner_approved --> cancelled: 申請者取消
    approved --> deploying: worker 開始部署
    approved --> failed: 正式版本已改變／佇列無法使用
    deploying --> deployed: 正式部署成功
    deploying --> failed: 正式部署失敗（含部署當下已自動回復）
    deployed --> rolled_back: 之後被回復（手動或觀察期）
```

- `approved` 之後由 worker 任務 `jb_one.run_release`（只帶 `release_request_id`）處理：鎖住申請、確認狀態是 `approved` 而且核准紀錄完整（owner 階段核准；`code`／`destructive` 另有 IT Admin 階段核准、核准者不是申請者也不是 owner 階段的核准者）、確認正式版本沒變，才轉 `deploying` 並呼叫 P5-e1 的 `deploy_production(..., triggered_by="release", release_request_id=...)`。任務不接受任意的應用或版本。
- 部署成功 → `deployed`；失敗 → `failed`，`deployment_id` 指向失敗的那筆部署，`error_code`／`error_message` 是部署日誌最後一筆的錯誤。部署停在「等待正式環境憑證」時申請保持 `deploying`，IT Admin 補齊憑證後部署自動重新排入，結束時一樣更新申請。
- 最後核准時佇列無法使用（交不給 worker）→ 申請轉 `failed`（`QUEUE_UNAVAILABLE`），API 回 503，要重新申請。

## 回復

三種回復都**只切版本指標與程式碼服務的 image、不還原資料**（ADR-0020 第 5 點：正式環境從不 DROP，舊版本讀得到它需要的欄位；回復前一樣先備份、再 dry-run）。

| 回復 | 觸發 | `deployments.triggered_by` | 申請 |
|---|---|---|---|
| 部署當下的自動回復（P5-e1） | 正式部署套用 schema 之後失敗（服務或健康檢查），自動切回上一個正式版本 | `auto_rollback`（帶同一個 `release_request_id`） | 這次的申請 `failed` |
| 觀察期回復（P7-h #60） | 正式發布成功後的觀察期（預設 10 分鐘）內，runtime 應用健康或程式碼服務健康連續失敗達門檻（預設 3 次），ops-worker 排的檢查（worker 執行）呼叫 `rollback_production` 回到發布前的版本；`rollback_reason` 以 `observation：` 開頭。版本 `rollback_safe=false`（申請時算出 `destructive`）或第一次發布**不回復**，只開 critical 異常 `app_observation_failed` 並通知 | `maintenance` | 被回復版本的 `deployed` 申請 → `rolled_back` |
| 手動回復 | `POST /applications/{id}/environments/production/rollback`（`{to_version_id, reason}`） | `user` | 被回復版本的 `deployed` 申請 → `rolled_back` |

手動回復：

1. 畫面「發布」分頁對「曾在正式環境部署成功過、而且不是目前正式版本」的版本提供「回復到這個版本」。
2. 先呼叫 `GET …/environments/production/rollback-preview?to=` 顯示 dry-run（會保留哪些欄位、是否被擋下）與程式碼服務的 digest 差異；被擋下（欄位型別或關聯實體不同）時不能回復。
3. 填寫原因並確認：API 建立一筆 `queued` 的正式回復部署（`rollback_from`＝目前正式版本），交給 worker 任務 `jb_one.run_production_rollback`（只執行 `triggered_by=user`、queued 的回復部署），回 202，用 `GET /deployments/{id}` 看結果。
4. 目標必須曾經在正式環境部署成功過，否則 409；目標就是目前版本 409；有正式部署進行中 409 `DEPLOYMENT_IN_PROGRESS`；還沒發布 409 `APP_NOT_DEPLOYED`。

任何回復完成（成功或失敗）時：通知 Project owner 與有 `releases.approve.admin` 的人（IT Admin）、寫平台事件 `deployment.rolled_back`、推 SSE `rollback.completed`（開始時推 `rollback.started`）。

## 稽核、通知與事件

| 動作 | 稽核（`resource_type=release_request`） | 站內通知（category `release`） | 平台事件（outbox） | SSE |
|---|---|---|---|---|
| 申請 | `release.requested` | Project owner（不含申請者本人） | `release.requested` | `release.requested` |
| 自動通過 owner 階段 | `release.owner_auto_approved` | － | `release.approved`（`auto=true`） | `release.approved` |
| 進入 IT Admin 階段 | － | 有 `releases.approve.admin` 的人（不含申請者與 owner 核准者） | － | － |
| 核准 | `release.approved`（含階段、意見） | 申請者與 Project owner | `release.approved`（含階段） | `release.approved` |
| 退回 | `release.rejected`（含階段、意見） | 申請者與 Project owner | `release.rejected` | `release.rejected` |
| 取消 | `release.cancelled` | － | － | － |
| 開始部署 | `release.deploying` | － | － | `release.deploying` |
| 部署成功／失敗 | `release.deployed`／`release.failed` | 申請者與 Project owner | `release.deployed`／`release.failed` | `release.deployed`／`release.failed` |
| 回復完成 | 被回復的申請 `release.rolled_back` | Project owner 與 IT Admin（`resource_type=application`） | `deployment.rolled_back` | `rollback.completed` |

- 每筆稽核都有誰（`user_id`）、何時、應用、版本、變更類型、狀態與意見；正式部署與回復本身的稽核沿用 P5-e1（`application.production_deployed`、`application.production_rolled_back`），手動回復另有 `application.production_rollback_requested`（含原因）。
- 站內通知在頁首的通知鈴鐺（未讀數每 60 秒與視窗取得焦點時更新）；點一則會標記已讀並開啟申請明細或應用的「發布」分頁。
- 平台事件給 Phase 6 的自動化流程訂閱（寄 Email／Teams），版型在 `apps/api/app/templates/notifications/`（`notification_render.py` 的發布事件重點欄位）；通知偏好頁自動列出這六個事件。payload 只有摘要（應用、版本、變更類型、狀態、錯誤碼），沒有申請說明與意見。

## 真環境驗證（NEEDS_VERIFY）

本機測試以 runtime ASGI、假的 container 與 pg_dump 跑過完整流程；真環境（compose 全開）請 owner 依序確認：

1. 一般成員在應用總覽按「申請發布」：對話框顯示變更類型、需要誰核准、每一項閘門。
2. Project owner 在「發布核准」頁核准 → 正式部署成功、`https://<網域>/apps/<代碼>` 可以使用、申請 `deployed`、申請者收到站內通知。
3. 有程式碼服務的版本：owner 核准後 IT Admin 收到通知，IT Admin 核准後部署；正式環境的服務經 `/api/v1/apps/<代碼>/prod/svc/<服務>/…` 呼叫得到。
4. 應用「發布」分頁對舊版本按「回復到這個版本」：預覽顯示保留欄位，填原因確認後正式環境回到舊版本，原申請變成 `rolled_back`，Project owner 與 IT Admin 收到通知。
