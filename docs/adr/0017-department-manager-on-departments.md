# 部門主管記在 `departments.manager_user_id`，供簽核解析「申請人部門主管」

Application DSL 的核准人解析規則有一種是 `department_manager`：找某個部門欄位（預設是申請人的部門 `created_department_id`）的主管。平台在 `departments` 新增可空欄位 `manager_user_id`，每個部門最多一位主管，由有 `departments.manage` 權限的管理者在系統管理的部門頁設定，變更寫入稽核。

- 簽核引擎在**送出當下**解析主管並記錄在 `approval_steps`。之後主管異動，不影響進行中的單。
- 部門沒有設定主管時，送出失敗，訊息寫明「申請部門尚未設定主管，請聯絡系統管理者」。不自動往上層部門找，也不跳過這一關。

## 考慮過的選項

- **把擁有 Department Admin 平台角色的人當成主管**：Department Admin 管的是平台帳號與部門資料，不一定是業務上的簽核主管，而且一個部門可能有好幾位。
- **從 Entra ID 同步每位員工的 manager**：最貼近實際組織，但需要 Microsoft Graph 的應用程式權限與同步機制（ADR-0013 也把同步列為之後的事）。等做了使用者同步，可以改由同步寫入同一個欄位，簽核規則不變。
- **在 DSL 裡指定每個部門的主管**：DSL 是 AI 產生的結構描述，不應該寫死人員；而且每個應用都要各寫一次，組織異動時要改所有應用。

## 後果

- `departments` 多一個可空外鍵 `manager_user_id → users.id`，由 Phase 3 的資料表票新增 migration，並更新 `docs/ERD.md`。
- 一個部門只有一位主管。需要「代理人」或「多位主管會簽」時，用 DSL 的 `role` 或 `record_user_field` 核准人搭配平行步驟表達，或之後另開 ADR。
- 主管空缺時送出會失敗。管理者在 MVP 驗收前，必須先替參與的部門設好主管。
