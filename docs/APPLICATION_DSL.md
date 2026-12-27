# Application DSL

Application DSL 是描述一個 Metadata 應用的 JSON 文件，內容包括資料模型、頁面、選單、角色、權限、簽核、Dashboard 與報表。Metadata Runtime 執行時讀取 DSL（ADR-0001），DSL 做不到的部分則交給程式碼服務（ADR-0002）。術語以 `GLOSSARY.md` 為準。

本文件對應 `dsl_version` **1.0**。

## 原則

- **只描述結構，不含程式碼。** 條件一律寫成結構化的 `{field, op, value}`，再用 `and`／`or`／`not` 組合。JSON Schema 不接受字串運算式，runtime 也絕不執行 DSL 裡的任何字串（`pattern` 只用來比對格式）。
- **一個版本就是一份完整的 DSL。** 沒有局部修改的 API。修改指令會產生新的 `app_versions`，部署到測試環境時只套用加法變更（ADR-0015）。
- **有版本號。** 每份 DSL 都帶 `dsl_version`，驗證與載入依版本分派。runtime 必須能載入舊版本。
- **單一來源。** JSON Schema 是正本，Python 模型與 TypeScript 型別都要和它對齊，並由測試守住。api、runtime、agent-engine 都只透過 `jb_one_dsl` 解讀 DSL。

## 套件與用法

| 內容 | 位置 |
|---|---|
| JSON Schema（正本） | `packages/application-dsl/jb_one_dsl/schemas/dsl-1.0.schema.json` |
| Python 模型、驗證、loader | `packages/application-dsl/jb_one_dsl/`（套件名 `jb-one-dsl`，模組 `jb_one_dsl`） |
| MVP 範例 DSL（同時是測試 fixture） | `packages/application-dsl/jb_one_dsl/examples/it_request.json` |
| TypeScript 型別 | `packages/shared-types/src/application-dsl.ts`（從 `@jb-one/shared-types` 以 `Dsl` 命名空間匯出） |

api、agent-engine 與 runtime（`apps/runtime`）都以 uv path dependency（editable）安裝 `jb-one-dsl`，安裝方式和 `integrations/llm` 一樣。

```python
from jb_one_dsl import validate, validate_sections, load_dsl, mvp_example, json_schema

result = validate(dsl_json)          # 不會丟例外
if not result.ok:
    for issue in result.issues:      # ValidationIssue(path, code, message)
        print(issue.path, issue.code, issue.message)
else:
    dsl = result.dsl                 # jb_one_dsl.ApplicationDsl（Pydantic，frozen）

dsl = load_dsl(dsl_json)             # 不合格時丟 DslValidationError（.issues 是全部錯誤）
issues = validate_sections({"roles": [...], "menu": [...]})   # 只驗幾個頂層段落的結構（生成流程用，見「生成流程如何產出 DSL」）
schema = json_schema("1.0")          # 給 Agent 的唯讀 Schema 查詢工具用
example = mvp_example()              # MVP 範例，每次都是新的 dict
```

```ts
import type { ApplicationDsl, Dsl } from "@jb-one/shared-types";

function pageTitles(dsl: ApplicationDsl) {
  return dsl.pages.map((page: Dsl.Page) => (page.type === "dashboard" ? page.dashboard : page.title));
}
```

TypeScript 型別只描述結構，驗證一律在後端做。

## 驗證流程與錯誤格式

`validate()` 依序做三件事。前一步有錯就停在那一步，不會往下做。

1. **版本分派**：沒有 `dsl_version` 回 `version.missing`，不支援的版本回 `version.unsupported`。
2. **JSON Schema 結構驗證**（Draft 2020-12）：檢查型別、必填、不允許的屬性、列舉值、代碼格式、字串運算式。
3. **跨段落引用檢查**：檢查 Schema 表達不了的規則，完整清單見「跨段落引用檢查」一節。

`validate_sections(sections, version="1.0")` 是例外：只用完整 Schema 裡指定頂層段落的定義做第 2 步的結構驗證（**不做第 3 步的跨段落引用檢查**，因為被引用的段落可能還沒產生），回傳 `ValidationIssue` 的 tuple，錯誤路徑與 `validate()` 相同；不認得的段落名稱丟 `KeyError`。

每個錯誤都是 `ValidationIssue`：

| 欄位 | 內容 |
|---|---|
| `path` | 出錯值的 JSONPath，例如 `$.approvals[0].transitions[0].steps[1].condition`。缺少必填欄位時指到那個欄位本身，例如 `$.app.code` |
| `code` | 錯誤類別。`version.*` 是版本問題，`schema.*` 是結構問題（例如 `schema.expression_not_allowed`、`schema.unknown_type`、`schema.required`、`schema.min_items`、`schema.max_items`；其餘依 JSON Schema 關鍵字命名：`schema.type`、`schema.enum`、`schema.const`、`schema.pattern`、`schema.min_length`、`schema.max_length`、`schema.unique_items`、`schema.additional_properties`、`schema.one_of`，無法歸類的是 `schema.model`），`ref.*` 是引用問題（例如 `ref.unknown_field`、`ref.unknown_state`、`ref.unknown_role`、`ref.unknown_service`、`ref.unknown_report`）。`check_service_references()` 另外回 `manifest.invalid` 與 `ref.service_*`（見「services」一節） |
| `message` | 中文說明，直接回饋給 Agent 重交，或顯示給使用者 |

## 頂層結構

下表前十個段落都必填，沒有內容時給空陣列。`reports`（P6-e #66）是之後加的**選填**段落：省略等於空陣列，舊版本的 DSL 不用改也能照常驗證與載入（`to_json()` 也不會補上這一段）。

| 段落 | 型別 | 說明 |
|---|---|---|
| `dsl_version` | `"1.0"` | DSL 版本 |
| `app` | 物件 | `code`（2～40 字，應用 schema 名稱是 `app_<code>_test`）、`name`、`description?` |
| `roles` | 陣列，至少 1 個 | 應用角色 |
| `entities` | 陣列，至少 1 個 | 實體（一個實體對應應用 schema 裡的一張表） |
| `pages` | 陣列，至少 1 個 | list／form／detail／dashboard／service 頁面 |
| `menu` | 陣列 | 側欄選單 |
| `permissions` | 陣列 | 角色 × 實體 × 動作 × 資料列範圍 |
| `approvals` | 陣列 | 每個實體最多一個狀態機 |
| `dashboards` | 陣列 | count／sum／group_by／report widget |
| `reports` | 陣列（選填） | 報表：統計（分組＋聚合）或明細，見「reports」 |
| `services` | 陣列 | 程式碼服務目錄（Phase 4 起有內容，沒有程式碼服務時是空陣列） |

**代碼**（`code`、欄位代碼、狀態代碼、選項值等）一律是小寫英文開頭、只含小寫英文、數字與底線，最多 48 字。代碼會直接當成資料表或欄位名稱。**名稱**（`name`、`title`、`label`）是給人看的文字，1～100 字。所有物件都不允許 Schema 沒列出的屬性。

## roles

```json
{ "code": "applicant", "name": "申請人", "description": "全公司員工都能提出需求", "default": true }
```

`default: true` 表示所有平台使用者自動擁有這個角色，不用另外指派。整份 DSL 最多只能有一個 default 角色（`ref.multiple_default_roles`）。其他角色由 Project Owner 在應用程式中心指派給使用者、部門或平台角色（`app_role_assignments`），DSL 本身不指定是誰。

## entities

```json
{
  "code": "work_request",
  "name": "需求單",
  "soft_delete": true,
  "title_field": "title",
  "fields": [ { "code": "title", "name": "需求標題", "type": "string", "required": true, "max_length": 200 } ],
  "indexes": [ { "fields": ["assignee"] } ]
}
```

| 屬性 | 說明 |
|---|---|
| `soft_delete` | 預設 `true`，刪除時只寫 `deleted_at` |
| `title_field` | 這筆資料的顯示欄位（參照選單、簽核清單會用到），必須是自訂欄位 |
| `indexes` | `{fields, unique?}`，欄位可以是自訂欄位或系統欄位 |

實體代碼會成為應用 schema 裡的表名。`approval_instances`、`approval_steps`、`record_history`、`outbox`、`schema_meta` 是 runtime 自己用的表，不能拿來當實體代碼（`ref.reserved_entity`）。

### 欄位型別

每個欄位都有 `code`、`name`、`type`，選填 `description`、`required`（預設 false）、`unique`、`default`。各型別另外可用的屬性如下：

| `type` | 用途 | 型別專屬屬性 |
|---|---|---|
| `string` | 單行文字，建成 `varchar(max_length)`，沒寫 `max_length` 時是 `varchar(255)` | `min_length`、`max_length`（1～10000）、`pattern`（正規表示式，只比對；最長 200 字，不可有巢狀量詞如 `(a+)+`、`(a*)*` 或量詞內的多字元分支如 `(a\|aa)+`，違反時 `ref.invalid_value`） |
| `text` | 多行文字，建成 `text`（長度只在寫入時檢查） | `min_length`、`max_length` |
| `integer` | 整數 | `min`、`max` |
| `decimal` | 小數 | `min`、`max`、`scale`（小數位數 0～6，預設 2） |
| `boolean` | 是／否 | — |
| `date` | 日期 | — |
| `datetime` | 日期時間 | — |
| `enum` | 單選 | `options`（必填，`[{value, label}]`，`value` 是代碼） |
| `reference` | 參照同應用的另一個實體 | `entity`（必填，實體代碼） |
| `user` | 平台使用者（從公司名錄選） | — |
| `department` | 平台部門 | — |

型別寫錯（例如 `"money"`）會回 `schema.unknown_type`，路徑指到該欄位的 `.type`。在某個型別放了其他型別專屬的屬性（例如 string 欄位放 `options`）會回 `schema.additional_properties`。

### 系統欄位

runtime 會為每個實體自動建立下列欄位。自訂欄位不能用這些代碼。列表、明細、篩選、排序、條件、索引、Dashboard 可以引用它們（`deleted_at` 除外，軟刪除的記錄 runtime 一律不回傳），表單與 transition 不能填寫它們。

| 代碼 | 型別 | 說明 |
|---|---|---|
| `id` | id | 主鍵 |
| `state` | 狀態 | 只在實體有簽核流程時存在，值是 `approvals[].states[].code` |
| `created_by` | user | 建立者（申請人） |
| `created_department_id` | department | 建立者當時的部門（申請部門） |
| `created_at`、`updated_at` | datetime | 建立與更新時間 |
| `deleted_at` | datetime | 軟刪除時間。保留名稱，不能被引用 |

### 預設值與自動帶入（ValueSource）

`default` 與 transition 的 `set_fields[].source` 使用同一種寫法，二選一：

- `{ "literal": <字串／數字／布林> }`：固定值。必須和欄位型別相容，enum 欄位的值必須是它的選項之一。user、department、reference 欄位的值是資料 id，DSL 不能寫死，不能用 literal。
- `{ "from": "current_user" | "current_user_department" | "now" | "today" }`：執行當下由 runtime 帶入。`current_user` 只能用在 user 欄位，`current_user_department` 只能用在 department 欄位，`now` 只能用在 datetime 欄位，`today` 只能用在 date 欄位。

## 條件語法

條件只有四種形式：

```json
{ "field": "estimated_hours", "op": "gt", "value": 40 }
{ "and": [ <條件>, <條件> ] }
{ "or":  [ <條件>, <條件> ] }
{ "not": <條件> }
```

| `op` | 適用欄位 | `value` |
|---|---|---|
| `eq`、`ne` | 全部 | 單一值 |
| `gt`、`gte`、`lt`、`lte` | integer、decimal、date、datetime | 單一值（日期用 ISO 字串） |
| `in`、`not_in` | 全部 | 陣列 |
| `contains` | string、text | 字串 |
| `is_empty`、`is_not_empty` | 全部 | 不寫 `value` |
| `within` | date、datetime | `today`、`this_week`、`this_month`、`this_year`、`last_7_days`、`last_30_days` |

條件寫在哪個實體上，`field` 就只能是那個實體已宣告的自訂欄位或系統欄位。條件比對 `state` 時，值必須是存在的狀態代碼；比對 enum 欄位時，值必須是它的選項。

**執行時的語意**（runtime，`apps/runtime/jb_one_runtime/records/conditions.py`；transition 與簽核步驟的條件對記錄求值，Dashboard widget 的條件轉成 SQL，兩邊語意一致）：

- `eq`、`in` 遇到 null 為 false；`ne`、`not_in` 遇到 null 為 **true**。`gt`、`gte`、`lt`、`lte`、`contains`、`within` 遇到 null 為 false。
- `is_empty` 是 null 或空字串，`is_not_empty` 相反。`contains` 不分大小寫。
- `within` 以 **Asia/Taipei** 的日曆計算：`this_week` 從週一開始，`last_7_days`、`last_30_days` 含今天。
- 條件裡的固定值無法轉成欄位型別（例如 date 欄位寫了不是日期的字串）時，該條件視為 false（DSL 驗證只檢查 JSON 型別，不檢查日期格式）。

**不接受的寫法**（都會回 `schema.expression_not_allowed` 或 `schema.one_of`，路徑指到該條件）：

```json
"condition": "estimated_hours > 40"
"condition": { "expr": "estimated_hours > 40" }
```

## pages

所有頁面都有 `code`、`type`、`title`，選填 `roles`（只有這些角色看得到；省略表示所有應用角色都看得到）。

頁面代碼 `test` 是保留字（`ref.reserved_page`）：web 的 `/apps/<應用代碼>/test` 是測試環境的入口，正式環境是 `/apps/<應用代碼>`（P5-e1），所以頁面要換一個代碼。

| `type` | 必填 | 選填 |
|---|---|---|
| `list` | `entity`、`columns` | `filters`、`search_fields`（只能用 string／text 欄位）、`default_sort`（`{field, direction: asc／desc}`）、`page_size`（5～100）、`actions`（呼叫程式碼服務的按鈕，見「services」） |
| `form` | `entity`、`sections` | — |
| `detail` | `entity`、`sections` | `show_history`、`show_approvals`（預設 true）、`actions` |
| `dashboard` | `dashboard`（dashboards 的代碼） | — |
| `service` | `service`（page 服務的代碼）、`path`（該服務宣告過的頁面路徑） | — |
| `report` | `report`（reports 的代碼） | — |

`sections` 是 `[{title?, fields: [欄位代碼]}]`。form 的欄位只能是自訂欄位，list 與 detail 也可以放系統欄位。頁面上能不能新增、修改，仍由 permissions 決定。

## menu

選單項目有三種，用帶了哪些鍵來區分：

```json
{ "name": "需求單", "page": "request_list", "roles": ["applicant"] }
{ "name": "進階報表", "service_page": { "service": "report", "page": "main" } }
{ "name": "需求管理", "children": [ <前兩種項目> ] }
```

選單最多兩層。`roles` 是選填，作用和頁面的 `roles` 相同。

## permissions

```json
{ "role": "manager", "entity": "work_request", "actions": ["read"], "scope": "department" }
```

| 屬性 | 說明 |
|---|---|
| `actions` | `create`、`read`、`update`、`delete` 的子集合（不可重複） |
| `scope` | 資料列範圍：`own`（`created_by` 是自己）、`department`（`created_department_id` 是自己的部門）、`department_tree`（自己的部門與所有下層部門）、`all` |

- 同一個角色對同一個實體只能宣告一次。
- 範圍同時套用到列表、明細與 Dashboard 的數字。
- 實體有簽核流程時，`update` 只能在 `editable: true` 的狀態下直接修改記錄。其他狀態下的欄位異動一律透過 transition 的 `fields`。
- `permissions` 是空陣列又沒有 `default` 角色時，沒有任何人能使用這個應用，會回 `ref.no_access`。

### 資料列範圍的精確語意（runtime，#83）

- **各動作分開計算，取聯集**：對某個動作，把使用者所有「有這個動作」的角色的範圍條件 OR 起來。不是只取最寬的一個，因為 `own` 與 `department` 互不包含：同時有 `own`（applicant）與 `department`（auditor）的 `read`，就看得到「自己建立、但在別的部門」與「本部門其他人建立」兩種記錄。`all` 加上任何範圍等於 `all`。沒有任何角色有的動作，一筆都看不到、也不能做。
- **讀取範圍決定記錄存不存在**：列表、明細、異動紀錄都只含讀取範圍內、未刪除的記錄。範圍外的記錄與不存在的 id 回應完全相同（404），不洩漏是否存在。
- **update、delete 只看有該動作的角色的範圍**：記錄在讀取範圍內、但不在 update（或 delete）範圍內 → 403 `FORBIDDEN`（例如主管看得到下層部門的需求，但他的角色沒有 `update`）。
- **`department` 以使用者「目前」的部門判斷**：使用者轉調後，看得到的範圍跟著變。`created_department_id` 是記錄**建立當下**使用者的部門，之後不會變。`department_tree` 是使用者目前的部門與所有下層部門（含自己）。
- **manifest 的 `scope` 只用來顯示**：它是各角色範圍裡最寬的一個，runtime 判斷資料一律用上面的聯集規則，不是用 manifest 的 `scope`。
- **reference 的顯示名稱遵守讀取範圍**：被參照的記錄不在使用者對被參照實體的讀取範圍內、已刪除、或使用者對該實體沒有 `read` 時，顯示名稱是 `null`（前端顯示「無法檢視」），值（id）仍然回傳。
- **簽核狀態**：實體有簽核流程時，記錄目前的狀態不是 `editable: true` → 修改與刪除都回 409 `RECORD_NOT_EDITABLE`（優先順序在 403 之後、驗證之前）；沒有簽核流程的實體不受這條限制。

## 寫入時的驗證（runtime，#83）

新增（POST）與修改（PATCH）時，runtime 依欄位宣告驗證 body，**一次回報所有錯誤**：422 `VALIDATION_ERROR`，`details: [{field, code, message}]`（見 [API_SPEC.md](API_SPEC.md)）。

| `code` | 情況 |
|---|---|
| `unknown_field` | DSL 沒宣告的欄位 |
| `not_allowed` | 系統欄位（`id`、`created_by`、`created_department_id`、`created_at`、`updated_at`、`deleted_at`）或 `state`：由系統管理，body 不可以帶（不會默默忽略） |
| `required` | 必填欄位最後是 null 或沒帶（POST，已套用預設值之後）；PATCH 把必填欄位設成 null |
| `invalid_type` | 型別不符：integer 收到 bool、小數或字串；decimal 收到非數字字串、NaN 或 Infinity；boolean 不是 bool；date 不是 `YYYY-MM-DD`；datetime 格式不對**或沒有時區**；uuid 格式不對；字串含 NUL 字元 |
| `too_short`／`too_long` | 長度（依 Python `len`，也就是字元數）小於 `min_length`、超過 `max_length`；string 沒寫 `max_length` 時上限 255 |
| `out_of_range` | integer、decimal 超出 `min`／`max`；integer 沒寫上下限時以 int64 為界；decimal 整數部分超過 18 位（欄位是 `numeric(24,6)`） |
| `scale` | decimal 小數位數超過 `scale`（沒寫預設 2，尾端的 0 不算） |
| `pattern` | string 不符合 `pattern`。用 `re.search`（和 JSON Schema 一樣，**錨點要自己寫在 pattern 裡**，`^[A-Z]+$` 才是整串符合），而且在長度檢查通過之後才比對 |
| `invalid_option` | enum 的值不在選項裡 |
| `user_inactive` | user 欄位的 id 不存在或使用者已停用（訊息統一，不區分是不存在還是停用） |
| `department_not_found` | department 欄位的 id 不存在 |
| `reference_not_found` | reference 的記錄不存在、已刪除、不在使用者對被參照實體的讀取範圍內，或使用者沒有被參照實體的 `read`（和「看得到」的規則一致） |
| `unique` | 欄位 `unique: true` 或 `indexes[].unique` 組合，在未刪除的資料中重複（PATCH 排除自己）。組合索引時 `details` 的每個欄位各列一筆 |

規則：

- **`""` 視為 null**（前端的空輸入）；string、text **不做 trim**。
- **預設值只在 POST、而且 key 完全沒出現時才套用**；key 有出現但值是 null，就不套用預設值（等於明確要求空值，必填欄位會是 `required`）。PATCH 不套用預設值。`now` 是目前時間，`today` 是 **Asia/Taipei** 的今天，`current_user`、`current_user_department` 是 token 使用者與他目前的部門。
- **PATCH 只驗證有帶的欄位**，所以 DSL 改版後留下來的舊資料，只要不重送那個欄位，不會擋住其他欄位的修改。值都沒變的 PATCH 不寫入、不寫異動紀錄、不更新 `updated_at`。有帶 reference 但值沒變時不重新檢查範圍（參照的記錄之後被移出範圍，不會讓沒動它的修改失敗）。
- **datetime 輸入必須帶時區**（ISO 8601 含 offset 或 `Z`，例如 `2027-01-10T08:00:00+08:00`），沒有時區是 `invalid_type`。輸出一律是 ISO 8601 UTC（`...+00:00`）。
- **unique 只檢查未刪除的記錄**（與資料庫的部分唯一索引 `WHERE deleted_at IS NULL` 一致）：軟刪除之後同值可以再建。組合中任一欄位是 null 就不檢查（NULL 語意同資料庫）。檢查通過後並行寫入撞到資料庫的唯一索引時，同樣回 422 `unique`（欄位由索引名稱對回去；對不到時 `field` 是 `_record`）。
- **不可編輯狀態（D3）**：實體有簽核流程且記錄目前的狀態不是 `editable: true`，PATCH 與 DELETE 都是 409 `RECORD_NOT_EDITABLE`，沒有簽核流程的實體不受限制。
- **刪除**：`soft_delete: true`（預設）設 `deleted_at`，之後列表、明細、異動紀錄都 404，但 `record_history` 保留；`soft_delete: false` 真的刪除資料列，`record_history` 照寫。
- 驗證在寫入的同一個資料庫交易內完成（檢查 → 寫入 → `record_history`），任何一步失敗整筆 rollback。

## approvals（簽核）

每個實體最多一個狀態機（ADR-0011）。實體有狀態機時，才會有系統欄位 `state`。

```json
{
  "entity": "work_request",
  "initial_state": "draft",
  "states": [ { "code": "draft", "name": "草稿", "editable": true }, { "code": "closed", "name": "已結案", "final": true } ],
  "transitions": [ <transition> ]
}
```

### transition

| 屬性 | 說明 |
|---|---|
| `code`、`name` | 按鈕與 API 路徑用的代碼與名稱 |
| `from` | 可以從哪些狀態執行（至少一個） |
| `to` | 完成後的狀態。可以等於 `from`，例如「更新進度」 |
| `roles` | 哪些應用角色可以發動（至少一個）。仍受該角色的資料列範圍限制。有 `steps` 時，這裡是發動送簽的人（例如申請人），各步驟的簽核由核准人執行 |
| `condition?` | 執行前提，條件不成立時按鈕不出現、API 回 409 |
| `fields?` | `[{field, required?}]`，執行時可以一併填寫的自訂欄位 |
| `set_fields?` | `[{field, source}]`，執行時自動寫入的值（例如結案時間 `{"from": "now"}`） |
| `steps?` | 簽核步驟。有步驟時必須寫 `reject_to` |
| `reject_to?` | 任一步驟退回時回到的狀態 |
| `require_comment?` | 執行時是否必填意見。退回一律必填意見 |

### 簽核步驟（steps）

```json
{
  "code": "it_review",
  "name": "資訊部評估",
  "state": "pending_it_review",
  "condition": { "field": "estimated_hours", "op": "gt", "value": 40 },
  "approvers": [ { "type": "role", "role": "it_staff" } ],
  "mode": "any"
}
```

- 步驟依序執行。記錄停在某一步時，`state` 是該步的 `state`。
- 有 `condition` 的步驟只在條件成立時才需要簽核，否則直接跳過。
- 最後一步完成後，記錄進入 transition 的 `to`。
- `approvers[]` 每一項是一個**核准群**，例如「擁有 it_staff 角色的人」。群內任一人簽核，就代表整群。
- `mode` 必填：`all` 是每一群都要同意（平行會簽），任一群退回就算退回；`any` 是任一群同意就通過，全部群都退回才算退回。只有一群時兩者相同。
- 步驟被退回時，記錄回到 `reject_to`，退回一律必填意見。退回目標狀態通常設成 `editable: true`，讓申請人補件後再送出。

核准人解析規則（`approvers[].type`）：

| `type` | 其他屬性 | 意思 |
|---|---|---|
| `role` | `role` | 擁有這個應用角色的所有人 |
| `department_manager` | `field?`（department 欄位，預設 `created_department_id`） | 該部門的主管（`departments.manager_user_id`，ADR-0017） |
| `record_user_field` | `field`（user 欄位） | 記錄上這個欄位的使用者 |
| `user` | `employee_no` | 指定員工 |

核准人在送出當下解析並記錄。之後的組織異動不影響進行中的單。

### 簽核引擎的執行規則（runtime，#84）

API 與回應格式見 [API_SPEC.md](API_SPEC.md)「簽核引擎、我的待簽、應用 Dashboard」。這裡是 DSL 語意在執行時的精確規則：

- **發動 transition**：使用者要有 `roles` 裡的角色，而且記錄要在**這些角色**對實體的讀取範圍內（不是使用者所有角色的範圍）；不符合 403。記錄目前的 `state` 是 NULL（實體後來才加簽核流程的舊記錄）視為 `initial_state`。
- **前提**：已有進行中的簽核、目前狀態不在 `from`、`condition` 對記錄**目前的值**不成立 → 409 `INVALID_TRANSITION`。
- **`fields`**：執行時只能填 transition 宣告的欄位，其他自訂欄位一律 `not_allowed`。`required: true` 是「執行後必須有值」：body 沒帶但記錄原本就有值也算。簽核中（`state` 不是 `editable: true`）的記錄不能 PATCH，所以**簽核中能改的欄位只有之後某個 transition 的 `fields`**；核准、退回本身不能改欄位。
- **`set_fields`**：在 `fields` 之後套用，同一欄位以 `set_fields` 為準。`now`、`today`、`current_user`、`current_user_department` 是執行者與執行當下的值。
- **步驟條件**：送出當下，對「套用 `fields` 與 `set_fields` 之後」的記錄求值；不成立的步驟跳過（簽核鏈顯示為 `skipped`）。全部跳過時簽核直接完成，記錄進入 `to`。
- **核准人解析**（送出當下一次解析完所有步驟，之後的組織異動不影響）：
  - `role`：擁有該應用角色的所有**啟用中**使用者（直接指派、部門指派、上層部門含下層、平台角色；`default` 角色是所有啟用中的使用者）。一群最多 200 人，超過 422。
  - `department_manager`：部門欄位（預設 `created_department_id`）的 `manager_user_id`；**沒有主管、主管已停用、或主管就是送出的人**時，沿上層部門往上找到為止。
  - `record_user_field`：該 user 欄位的值；沒有值或使用者已停用 → 422。
  - `user`：`employee_no` 對到的啟用中使用者；找不到 → 422。
  - 任何一群解析不到人 → 422 `APPROVER_UNRESOLVED`，`message` 說明是哪一關、哪一群、為什麼。
- **all／any**：同一群任一人簽就代表整群。`all` 每一群都同意才通過、任一群退回就退回；`any` 任一群同意就通過、全部群都退回才退回。同一人同時在多個群時，一次決定套用到他所有的群。
- **停用的核准人**：`any` 時其他群仍可完成這一關；`all` 時只要有一群的核准人全部停用，核准回 409 `APPROVER_INACTIVE`（不寫入），只能退回、由申請人重新送出（重新解析核准人）。
- **退回**：一律必填意見；記錄回到 `reject_to`，這張單（instance）結束為 `rejected`，還沒簽的人都取消。重新送出是新的一張，舊的保留在簽核鏈與異動紀錄。
- **核准人的檢視權**：被指派簽核的人看得到該筆記錄的明細、異動紀錄與簽核鏈，即使不在讀取範圍內或沒有應用角色。
- **異動紀錄**的 `action`：`transition`（沒有步驟）、`submit`（送簽）、`approve`、`reject`，並記下 transition 與步驟代碼。
- **應用事件**（P6-a2 #68，ADR-0021）：資料 CRUD、transition 與簽核在同一個應用交易裡寫進平台的 `event_outbox`，由 event-dispatcher 送到 n8n（`record.created`／`updated`／`deleted`／`transitioned`／`closed`、`approval.submitted`／`approved`／`rejected`／`returned`／`completed`／`overdue`）。payload 只帶 `title_field` 的值，**不帶其他欄位值**（DSL 1.0 沒有欄位分級）；QA 環境的事件不送出。型別與欄位見 API_SPEC「簽核引擎、我的待簽、應用 Dashboard」。
- **逾期提醒**：目前這一關等待超過平台設定 `APPROVAL_OVERDUE_HOURS`（預設 24 小時，0＝不提醒）發一次 `approval.overdue`，換到下一關重新計時。DSL 1.0 沒有每一關自己的期限（要用需要新的 `dsl_version`）。

## dashboards

```json
{
  "code": "overview",
  "name": "需求總覽",
  "widgets": [
    { "code": "by_state", "type": "group_by", "title": "各狀態件數", "entity": "work_request", "group_by": "state", "aggregate": "count" }
  ]
}
```

| `type` | 必填 | 選填 |
|---|---|---|
| `count` | `entity` | `condition` |
| `sum` | `entity`、`field`（integer／decimal） | `condition` |
| `group_by` | `entity`、`group_by`、`aggregate`（`count`／`sum`） | `field`（`aggregate` 為 sum 時必填）、`condition` |
| `report` | `report`（reports 的代碼，P6-e） | — |

`report` widget 依報表的圖表型別顯示一份報表（沒有 `entity`；資料列範圍、日期區間等都依報表的規則，見「reports」）。

`group_by` 只能用 enum、boolean、user、department、reference 欄位或 `state`。數字一律套用目前使用者的資料列範圍。沒有資料時顯示 0。widget 引用不存在的實體或欄位、加總非數字欄位、依不可分組的欄位分組，都在 DSL 驗證時擋下（`ref.unknown_entity`、`ref.unknown_field`、`ref.invalid_field_type`）。

執行時（runtime，#84）：只有看得到的 dashboard 頁引用的 Dashboard 可以查；`report` widget 只回引用，前端另外呼叫報表 API；使用者對 widget 的實體沒有 read 時數字是 0；enum、`state`、boolean 分組會列出全部選項（沒資料的是 0），user、department、reference 只列有資料的群；`within` 以 Asia/Taipei 的日曆計算，`this_week` 從週一開始。回應格式見 API_SPEC。

## reports（報表，P6-e #66）

一份報表＝資料來源實體＋固定篩選＋執行參數（日期區間、部門）＋**統計**（分組與聚合）或**明細**（欄位清單）＋排序＋圖表型別。用 `type: "report"` 的頁面顯示，或放進 Dashboard 的 `report` widget；排程寄送見 `integrations/n8n/README.md`。

```json
{
  "code": "requests_by_department",
  "name": "各部門需求統計",
  "entity": "work_request",
  "roles": ["manager", "it_staff"],
  "condition": { "field": "state", "op": "ne", "value": "draft" },
  "parameters": { "date_field": "created_at", "default_range": "this_month", "department_field": "created_department_id" },
  "group_by": [{ "field": "created_department_id" }],
  "measures": [
    { "code": "total", "label": "件數", "aggregate": "count" },
    { "code": "hours", "label": "預估工時合計", "aggregate": "sum", "field": "estimated_hours" }
  ],
  "sort": [{ "by": "total", "direction": "desc" }],
  "max_rows": 1000,
  "chart": { "type": "bar", "measure": "total" }
}
```

| 屬性 | 說明 |
|---|---|
| `code`、`name`、`description?` | 代碼、名稱、說明 |
| `entity` | 資料來源實體 |
| `roles?` | 能看這份報表的應用角色；省略＝所有應用角色。報表頁的 `roles` 只決定頁面是否出現，能不能查詢看報表自己的 `roles` |
| `condition?` | 固定篩選，條件語法同上 |
| `parameters?` | 執行參數：`date_field`（date／datetime 欄位，日期區間套用在它上面）、`default_range`（沒帶日期參數時的預設區間，需要 `date_field`）、`department_field`（department 欄位，部門參數套用在它上面，**含下層部門**） |
| `group_by?` | 統計報表的分組欄位（1～2 個）：`{field, period?}`。可以用 enum、boolean、user、department、reference、`state`，或 date／datetime 加 `period`（`day`／`week`／`month`／`year`，Asia/Taipei，週從週一開始；日期欄位分組時必填） |
| `measures?` | 統計值（1～10 個）：`{code, label, aggregate, field?}`。`aggregate`：`count`（不帶 `field`）、`sum`／`avg`（integer、decimal）、`min`／`max`（數字或日期） |
| `columns?` | 明細報表的欄位（1～30 個，可以用系統欄位）。和 `measures` **二選一** |
| `sort?` | `[{by, direction}]`（1～3 個）：統計報表的 `by` 是 measure 代碼或分組欄位，明細報表是欄位代碼 |
| `max_rows?` | 1～10000，預設 1000（runtime 另有上限 `RUNTIME_REPORT_MAX_ROWS`） |
| `chart?` | `{type, measure?}`：`table`（預設，任何報表）、`bar`／`line`（統計報表、1～2 個分組，第二個分組是系列）、`pie`（統計報表、剛好 1 個分組）、`number`（統計報表、沒有分組）；`measure` 是圖表用的 measure，預設第一個 |

日期區間關鍵字（`default_range`，執行時的 `range` 參數也用這一組）：`today`、`this_week`、`this_month`、`this_year`、`last_7_days`、`last_30_days`（同條件的 `within`），加上 `last_week`、`last_month`、`last_year`。

引用檢查（錯誤代碼）：報表代碼重複、measure 代碼重複或和分組欄位同名、分組欄位重複（`ref.duplicate_code`）；實體、欄位、角色不存在（`ref.unknown_entity`、`ref.unknown_field`、`ref.unknown_role`）；欄位型別不能分組、聚合或當參數（`ref.invalid_field_type`）；日期分組沒有 `period`、非日期欄位寫了 `period`、`count` 帶了 `field`、其他聚合沒帶 `field`、`default_range` 沒有 `date_field`（`ref.invalid_value`）；排序或圖表引用了不存在的 measure（`ref.unknown_measure`）；`measures` 與 `columns` 都寫或都沒寫、明細報表有 `group_by`、圖表型別和報表形狀不合（`ref.invalid_report`）；報表頁、`report` widget 引用的報表不存在（`ref.unknown_report`）。

**執行時**（runtime，P6-e #66；API 與回應格式見 [API_SPEC.md](API_SPEC.md)「報表」）：

- **權限**：使用者要有應用角色，而且報表的 `roles` 與他的角色有交集；對報表實體沒有 `read` 時 403（不是回空結果）。資料列範圍和列表同一套（各角色讀取範圍的聯集），軟刪除的記錄不算。部門參數只會縮小範圍，不會放寬。
- **逾時與筆數上限**：查詢在應用交易內 `SET LOCAL statement_timeout`（`RUNTIME_REPORT_STATEMENT_TIMEOUT_MS`，預設 10 秒），逾時 504 `REPORT_TIMEOUT`；最多 `min(max_rows, RUNTIME_REPORT_MAX_ROWS)` 列，超過的不回傳並標示 `truncated`。
- **匯出**：Excel（openpyxl）與 PDF（reportlab），同樣的權限與參數、不分頁，檔案超過 `RUNTIME_REPORT_EXPORT_MAX_BYTES`（預設 10 MB）413 `REPORT_TOO_LARGE`。
- **API 金鑰**不能查報表（金鑰沒有應用角色）。

## services（程式碼服務）

依 ADR-0002，DSL 透過宣告式引用使用程式碼服務的 API 或頁面。`services` 是這份 DSL 用到哪些服務的**目錄**；服務本身（程式碼、模板、manifest）見 `docs/CODE_SERVICES.md`。

```json
[
  {
    "code": "report_api",
    "name": "報表 API",
    "kind": "api",
    "endpoints": [
      { "code": "export", "method": "GET", "path": "/export" },
      { "code": "approve", "method": "POST", "path": "/requests/{id}/approve" }
    ]
  },
  {
    "code": "report_page",
    "name": "進階報表",
    "kind": "page",
    "pages": [ { "code": "main", "title": "報表", "path": "/" } ]
  }
]
```

- **一個服務只能是一種**：`kind`（選填）是 `api` 或 `page`。不寫時由內容推得（有 `endpoints` 是 api，有 `pages` 是 page）。同一個服務不能同時有 `endpoints` 與 `pages`；`kind` 是 api 就不能有 `pages`，是 page 就不能有 `endpoints`（`ref.invalid_service_kind`）。
- **路徑格式**（`ServicePath`）：以 `/` 開頭，每段是英數、底線、連字號與點（`a.b` 可以），或 `{參數}`（小寫英文開頭）；不可有 `..`、`//`、query、fragment，最長 200 字。`/` 是根路徑。不合格是 `schema.pattern`。服務頁面的路徑不可帶參數（`ref.invalid_service_path`）。
- **引用規則**：引用必須在 DSL 的 `services` 目錄裡（`ref.unknown_service`），而且引用到的頁面或端點必須是那個服務宣告過的。

三個可以引用服務的地方：

| 位置 | 寫法 | 檢查 |
|---|---|---|
| 選單 | `{ "name": "報表", "service_page": { "service": "report_page", "page": "main" } }` | 服務已宣告（`ref.unknown_service`），頁面代碼在該服務的 `pages`（`ref.unknown_page`） |
| 嵌入頁 | `{ "code": "report_embed", "type": "service", "title": "進階報表", "service": "report_page", "path": "/", "roles": [...] }` | 服務已宣告；必須是 page 服務（`ref.invalid_service_kind`）；`path` 必須是該服務宣告過的頁面路徑（`ref.unknown_service_path`）；`roles` 都存在（`ref.unknown_role`） |
| list／detail 頁的 `actions` | `{ "code": "approve", "name": "核可", "service": "report_api", "method": "POST", "path": "/requests/{id}/approve", "roles": [...], "confirm": true }` | 同一頁內 `code` 不重複（`ref.duplicate_code`）；服務已宣告；必須是 api 服務；`method` 加 `path` 必須是該服務宣告過的端點（`ref.unknown_service_path`）；list 頁的 `path` 不可帶參數、detail 頁只能用 `{id}`（`ref.invalid_service_path`）；`roles` 都存在 |

`actions` 的呼叫會經平台代理（`/api/v1/apps/{app_code}/{prod｜test}/svc/{service}/{path}`，舊的 `/api/v1/apps/{app_code}/svc/...` 是測試環境別名，目前仍在平台 api，runtime 沒有承接這條路由，見 [API_SPEC.md](API_SPEC.md)「程式碼服務代理」）；`{id}` 由前端換成目前這筆資料的 id。

### 和 manifest 對照：`check_service_references(dsl, manifest)`

`validate()` 只看 DSL 自己。DSL 宣告的服務是否真的存在於應用 repo，要拿 repo 根目錄的 `jb-one.manifest.json`（格式見 `docs/CODE_SERVICES.md`）來比：

```python
from jb_one_dsl import check_service_references

result = check_service_references(dsl_json, manifest_json)   # 同樣回傳 ValidationResult
```

1. 先跑 `validate(dsl)`，不通過就直接回傳（格式錯誤、`service`＋`path` 寫法不合格都會在這一步失敗）。
2. manifest 沒有 `services` 陣列，或項目缺字串型別的 `name`／`kind`：`manifest.invalid`（路徑 `$`）。
3. DSL 宣告的服務不在 manifest：`ref.service_not_in_manifest`（路徑 `$.services[i].code`，訊息列出 manifest 有哪些服務）。
4. DSL 寫了 `kind` 但和 manifest 不同，或沒寫 `kind` 但 endpoints／pages 與 manifest 的種類不符：`ref.service_kind_mismatch`（以 manifest 為準）。
5. 嵌入頁、選單 `service_page`、`actions` 指到的服務，用 manifest 的種類再檢查一次：`ref.service_kind_mismatch`（路徑指到引用的位置）。

這個函式只讀 manifest 的 `name` 與 `kind`，`jb_one_dsl` 不依賴 `jb_one_codegen`。

## 跨段落引用檢查

下列規則由 `jb_one_dsl` 在 Schema 驗證通過後檢查，錯誤代碼在括號內：

- 各集合內的代碼不可重複：角色、實體、欄位、選項、頁面、Dashboard、widget、狀態、transition、步驟、服務、端點、服務頁面、同一頁的 actions（`ref.duplicate_code`）。
- 自訂欄位不可使用系統欄位代碼（`ref.reserved_field`）。實體代碼不可使用 runtime 保留的表名（`ref.reserved_entity`）。頁面代碼不可是 `test`（`ref.reserved_page`）：web 的 `/apps/<應用代碼>/test` 是測試環境的入口（正式環境是 `/apps/<應用代碼>`），這個代碼會和它衝突。default 角色最多一個（`ref.multiple_default_roles`）。
- 頁面、索引、條件、Dashboard、報表、transition 引用的欄位必須存在於對應實體（`ref.unknown_field`）。form 與 transition 不可填寫系統欄位（`ref.system_field`）。
- 頁面、權限、簽核、widget、報表、reference 欄位引用的實體必須存在（`ref.unknown_entity`）。
- `initial_state`、`from`、`to`、`reject_to`、步驟的 `state`、條件比對的狀態值都必須是已宣告的狀態（`ref.unknown_state`）。
- 權限、transition、核准人、頁面、選單、嵌入頁、actions、報表引用的角色必須存在（`ref.unknown_role`）。
- 選單、嵌入頁、actions 引用的服務必須在 `services` 裡（`ref.unknown_service`）。選單引用的頁面、服務頁面必須存在（`ref.unknown_page`）。dashboard 頁面引用的 Dashboard 必須存在（`ref.unknown_dashboard`）。report 頁面與 `report` widget 引用的報表必須存在（`ref.unknown_report`）。
- 報表：排序與圖表引用的 measure 必須存在（`ref.unknown_measure`）；統計／明細二選一、明細報表不能分組、圖表型別要符合報表形狀（`ref.invalid_report`）；其他見「reports」。
- 程式碼服務：同一個服務不能同時有 endpoints 與 pages、`kind` 要和內容一致、嵌入頁只能引用 page 服務、actions 只能引用 api 服務（`ref.invalid_service_kind`）；嵌入頁的路徑、action 的 method＋path 必須是服務宣告過的（`ref.unknown_service_path`）；服務頁面與 actions 的路徑參數規則（`ref.invalid_service_path`）。
- 有簽核步驟的 transition 必須有 `reject_to`（`ref.missing_reject_to`）。每個實體只能有一個簽核流程（`ref.duplicate_approval`）。同一角色對同一實體只能有一筆權限（`ref.duplicate_permission`）。
- 欄位型別必須符合用途，例如 sum 只能用數字欄位、`department_manager` 的 `field` 必須是 department 欄位（`ref.invalid_field_type`）。運算子、值與欄位型別要相容（`ref.invalid_condition`）。預設值、`pattern`、`min`／`max` 要合法，user／department／reference 欄位不能寫死值（`ref.invalid_value`）。
- `permissions` 為空且沒有 `default` 角色（`ref.no_access`）。

## 生成流程如何產出 DSL（#86）

AI 生成應用時，DSL 不是一次寫完，而是四個 Agent 各交一段**片段**，最後由平台邏輯組成整份 DSL 再驗證。程式在 `apps/agent-engine/jb_one_agents/agents/generation/`，流程與 API 見 [API_SPEC.md](API_SPEC.md)「AI 任務規則」、Agent 說明見 [AGENTS_CATALOG.md](AGENTS_CATALOG.md)。

| 階段（任務樹的 `stage`） | Agent | 提交工具 | 片段內容（對應的 DSL 段落） |
|---|---|---|---|
| `app_skeleton` | A03 | `submit_app_skeleton` | `app`（名稱、說明，**沒有 `code`**）、`roles`、`menu`，另有 `skeleton`（模組、實體、頁面〔型別含 `report`，為每份報表規劃一個報表頁〕、各角色資料列範圍的規劃，只給後面三個階段看，**不進最終 DSL**） |
| `data_model` | A05 | `submit_data_model` | `entities`、`permissions` |
| `ui` | A04 | `submit_pages` | `pages`、`dashboards`、`reports`（P6-g2 #72 起報表由 A04 產生） |
| `workflow` | A08 | `submit_approvals` | `approvals`（沒有簽核需求給空陣列） |
| `app_release` | A11（平台邏輯，不呼叫模型） | — | 組裝、驗證、建版本、dry-run、部署（見下） |

每一段片段存在子任務的 `result.dsl_fragment`；四段合起來才是整份 DSL。`services` 不由這四個階段產生，組裝時沿用上一版 DSL 的 `services`（沒有上一版是 `[]`）。

**報表（P6-e #66）由 A04 UI 階段產生（P6-g2 #72）**：A03 的 skeleton 在需求提到報表時為每份報表規劃一個 `report` 頁（`report` 欄位填報表代碼）並放進選單；A04 的 `submit_pages` 一起交 `pages`（含 `type: report` 的頁面）、`dashboards`（含 `report` widget）與 `reports`（報表定義），三者互相引用，放在同一個片段才能一起驗證。`app_release` 組裝時用 UI 片段的 `reports`；**舊任務的 UI 片段沒有 `reports` 鍵時沿用上一版 DSL 的 `reports`**（P6-g2 之前的行為），空陣列則不放這一段。修改時保留既有報表代碼（A04 prompt 要求只做加法），因為 A08 的自動化流程「匯出報表」節點引用的是報表代碼。prompt 範例與測試樣本用含報表的 MVP 範例（`fragments.example_dsl()`）；`read_dsl_schema` 的 `pages`、`dashboards` 不再隱藏 `report` 型別，也多一個 `reports` 段落。已知限制：新版拿掉了報表引用的欄位或實體時，`app_release` 的完整驗證會回 `$.reports[...]` 的錯誤（`AI_DSL_INVALID`）。

**每一階段的生成與驗證**（`core.py`、`fragments.py`）：

1. 輸入是已確認的需求文件（六份）、前面階段的片段與上一版 DSL；有上一版 DSL 時階段結果的 `mode` 是 `revision`，否則是 `new`。
2. 模型只能用兩個工具：提交工具（強制呼叫）與唯讀的 `read_dsl_schema`（`schema_tool.py`，`section` 是 `app`、`roles`、`menu`、`entities`、`fields`、`permissions`、`pages`、`dashboards`、`approvals`、`reports`、`conditions`，回傳 `jb_one_dsl.json_schema()` 裡對應的段落與它引用的 `$defs`）。沒有資料庫、HTTP、shell；輸入沒有任何應用資料列。
3. 提交後先過 Pydantic（片段頂層結構），再過 `stage_issues()`：`app_skeleton` 用 `validate_sections()` 驗 `app`、`roles`、`menu` 的結構，再加上對照 `skeleton` 的自訂檢查（代碼格式與重複、引用的角色與實體是否存在等）；其他階段組一份「暫時 DSL」（還沒產生的段落放能通過驗證的 stub 資料）交給 `jb_one_dsl.validate()`，**只保留路徑落在本階段段落的錯誤**（`data_model` 看 `$.entities`、`$.permissions`；`ui` 看 `$.pages`、`$.dashboards`、`$.menu`、`$.reports`）。
4. 不合格時錯誤（帶 JSON 路徑）以 `tool_result(is_error)` 回給模型重交。提交次數上限是 `agents.max_retries` ＋ 1，超過就失敗（`AI_DSL_INVALID`，任務失敗原因 `dsl_invalid`）；`max_tokens` 截斷又沒有可用提交是 `AI_OUTPUT_TRUNCATED`。
5. 通過後由程式（不靠模型）從片段整理一張產出卡（`artifacts.py`，SSE `artifact.created`）。

**`app_release` 階段**（`release.py`、`apps/worker/jb_one_worker/app_release_runtime.py`）：

1. **組裝並驗證**：`assemble_dsl()` 把四段片段組成整份 DSL（`dsl_version` 固定 `"1.0"`，`app.code` 一律用 `applications.code`），再跑完整的 `jb_one_dsl.validate()`（含跨段落引用檢查）；不合格 → `AI_DSL_INVALID`。
2. **建立應用版本**：`create_app_version`（狀態 `validated`），`services`、`git_commit_hash` 沿用目前測試版本。
3. **檢查資料結構變更**：呼叫 runtime 內部介面的 dry-run；回 `rejected`（有破壞性變更，ADR-0015）→ 版本標 `rejected`、階段失敗（`APP_DEPLOY_REJECTED`，失敗原因 `deploy_rejected`），測試環境維持原版本。
4. **部署到測試環境**：建 `deployments` 並在同一個 worker 程序內執行到結束；失敗 → `APP_DEPLOY_FAILED`（`deploy_failed`）。成功後對話回「已部署 vN」與測試環境連結 `/apps/{code}/test`。

**`automation` 階段（A08，P6-g2 #72）**：`app_release` 之後，A08 讀這次部署的 DSL（只讀，不修改 DSL）設計自動化流程：觸發的實體、IF 條件的狀態／動作／簽核關卡、收件人的應用角色、「匯出報表」的報表代碼都必須存在於這份 DSL，所以流程引用的是部署後的版本。流程是 n8n 草稿（`automation_flows`），不屬於 DSL；簽核仍由 DSL 的 `approvals` 與 Metadata Runtime 執行（ADR-0011），流程只做周邊的通知與串接。見 [AGENTS_CATALOG.md](AGENTS_CATALOG.md)「A08 自動化流程」。

整個流程的錯誤代碼見 [API_SPEC.md](API_SPEC.md)「錯誤碼」。

## runtime 實作範圍與已知限制

Metadata Runtime（`apps/runtime`，ADR-0001、0011、0016）目前對各段落的處理：

| 段落 | runtime 怎麼用 |
|---|---|
| `roles`、`permissions` | 解析使用者的應用角色（直接指派、部門指派、平台角色、`default`），依角色與資料列範圍決定可見性與可做的動作 |
| `entities` | 部署時產生資料表與索引（只做加法，ADR-0015）；記錄的新增、修改、刪除、驗證與異動紀錄 |
| `pages`、`menu` | 依 `roles` 過濾後放進 manifest；列表頁的 `columns`、`filters`、`search_fields`、`default_sort`、`page_size` 決定列表查詢的白名單與預設值。`service` 頁與頁面的 `actions` 原樣放在 manifest，runtime 不呼叫程式碼服務 |
| `approvals` | 簽核引擎（transition、核准、退回、我的待簽、應用事件與逾期提醒），規則見「簽核引擎的執行規則」 |
| `dashboards` | `count`、`sum`、`group_by` 三種 widget，套用使用者的資料列範圍；`report` widget 由前端呼叫報表 API |
| `reports` | 報表查詢與 Excel／PDF 匯出（資料列範圍、日期與部門參數、statement timeout、筆數與檔案大小上限），見「reports」 |
| `services` | runtime 不解讀這一段；程式碼服務由平台的部署與代理處理（見 CODE_SERVICES.md） |

DSL 與 runtime 目前**沒有**的能力（要用就需要新的 `dsl_version` 或 ADR）：

- widget 只有 `count`、`sum`、`group_by` 與引用報表的 `report`；表格、長條、折線、圓餅、數字卡由報表提供（P6-e），沒有自訂圖表或公式欄位；聚合只有 count、sum、avg、min、max，報表最多兩個分組欄位、不能跨實體 join。
- 條件只能「欄位 op 固定值」，沒有欄位對欄位比較、跨實體條件或運算式。
- 權限是「角色 × 實體 × 動作 × 資料列範圍」，沒有欄位層級權限。
- 每個實體最多一個簽核流程；同一個 transition 的簽核步驟依序執行，沒有平行的步驟；核准人在送出當下解析一次。
- reference 欄位在資料庫沒有外鍵，由 runtime 在寫入時檢查。
- 欄位沒有資料分級（例如「機密」），所以應用事件一律只帶 `title_field` 的值；簽核關卡沒有各自的期限，逾期門檻是平台設定。
- `validate()` 目前只支援 `dsl_version` `"1.0"`。

## 對外 API 與 OpenAPI（P6-d2 #67）

每個應用的資料 API 可以核發 API 金鑰給外部系統（規則見 [API_SPEC.md](API_SPEC.md)「應用對外 API 金鑰、呼叫紀錄與 OpenAPI」），OpenAPI 文件由 DSL 產生（`apps/runtime/jb_one_runtime/openapi.py`）。DSL 不用為此新增任何段落，對應規則如下：

- **權限碼**：`<實體代碼>:<動作>`。可以核發的組合＝`permissions` 裡**至少一個角色**有的（實體, 動作）；`update`、`delete` 要同時有同實體的 `read`。金鑰沒有資料列範圍：有權限碼就是該動作的全部記錄（相當於 `scope: all`）。DSL 改版拿掉某個組合後，已核發的金鑰也立刻不能再做那件事。
- **列出哪些實體與操作**：只列有可核發動作的實體；`read` → 列表、明細、異動紀錄，`create` → POST，`update` → PATCH，`delete` → DELETE。每個操作的 `x-jb-permission` 是需要的權限碼。
- **欄位 → JSON Schema**（`components.schemas.<Entity>Create`／`<Entity>Update`／`<Entity>Values`）：

  | DSL 型別 | 新增、修改的 body | 回應的值 |
  |---|---|---|
  | `string` | `string`，`maxLength`（沒寫時 255）、`minLength`、`pattern` | `string` |
  | `text` | `string`，`minLength`、`maxLength` | `string` |
  | `integer` | `integer`，`minimum`、`maximum` | `integer`（int64） |
  | `decimal` | `number` 或數字字串，`minimum`、`maximum` | 依 `scale` 補齊小數位的字串（`format: decimal`） |
  | `boolean` | `boolean` | `boolean` |
  | `date`、`datetime` | `string`（`date`／`date-time`；datetime 必須含時區） | 同左（datetime 一律 UTC） |
  | `enum` | `string`，`enum` 是選項值（說明列出 `值＝標籤`） | 同左 |
  | `reference`、`user`、`department` | `string`（`uuid`） | 同左，顯示名稱在 `display` |

  非必填欄位可以是 `null`；必填而且沒有 `default` 的欄位列在 Create 的 `required`；Update 至少一個欄位、所有欄位選填；兩者都 `additionalProperties: false`（系統欄位不能帶）。`Values` 另含系統欄位 `state`、`created_by`、`created_department_id`、`created_at`、`updated_at`。
- **列表的查詢參數**：`page`、`page_size`（1～100）、`sort`（自訂欄位與系統欄位，`-` 開頭遞減，預設 `-created_at`）、`q`（有 `title_field` 才有，搜尋 title 欄位）、`filter[<欄位>]`（等於；重複給是「其中之一」）、範圍型別（integer、decimal、date、datetime）另有 `filter[<欄位>][gte]`／`[lte]`、文字型別另有 `filter[<欄位>][contains]`。OpenAPI 不列 `list_page`（金鑰沒有應用角色，只能用沒有限定 `roles` 的列表頁），不指定時篩選與排序的白名單是全部欄位（`id`、`deleted_at` 除外）。
- **錯誤**：統一格式 `{success: false, error: {code, message, details}}`，各操作列出 401、403、404、409、422、429。

## 平台自動測試（P5-b1 #75）

每個版本部署到測試環境之後，平台依 DSL **自動產生**測試（`jb_one_agents/agents/qa/`，純函式、不呼叫模型），在每次重建的 QA schema `app_<code>_qa` 以合成身分執行（見 [ARCHITECTURE.md](ARCHITECTURE.md)「QA 執行環境」）。**預期結果依本文件的規格推導**，不是讀 runtime 的實作；同一份 DSL 一定產生相同的案例（`fingerprint`＝類型＋目標＋情境的 SHA-256）。

**身分夾具**：四個部門 `hq` →（`sales` → `sales_team`）、`it`；每個 DSL 角色在每個部門一位使用者（`sales` 多一位，測「同部門的其他人」），每個部門一位主管（`departments.manager_user_id`），一位沒有角色的 `qa_assignee`（user 欄位的值），DSL 有 `user` 型別的核准人時每個員工編號一位使用者。使用者的有效角色＝指派的角色＋所有 `default` 角色。

| 類型 | 涵蓋的規則 | 預期結果怎麼推導 |
|---|---|---|
| `api` | 每個實體以權限最完整的角色做新增、列表、明細、修改、刪除；必填沒填；格式不對 | 新增 201、回應的欄位值與送出的一致、`created_by` 是建立者、有簽核流程時 `state` 是 `initial_state`；列表與明細看得到；修改、刪除依該角色的動作與初始狀態是否 `editable`（沒有動作 403、不可編輯 409、刪除後明細 404）。必填：`POST {}` 回 422，每個沒有預設值的必填欄位都有 `required`。格式：每個欄位一個不合法的值（超過長度 `too_long`、型別不對 `invalid_type`、不是選項 `invalid_option`、不存在的使用者 `user_inactive`、部門 `department_not_found`、參照 `reference_not_found`）加一個沒宣告的欄位（`unknown_field`），422 的 `details` 逐一列出 |
| `permission` | 每個實體 × 每個角色的新增、讀取、修改、刪除；每個有讀取權限的角色的資料列範圍 | 動作：沒有 `create`／`read` 403；記錄不在讀取範圍 404；在讀取範圍但不在 update／delete 範圍 403；狀態不可編輯 409（順序同「資料列範圍的精確語意」）。範圍：自己、同部門其他人、下層部門、上層部門、平行部門各建一筆，依 `own`／`department`／`department_tree`／`all` 的聯集判斷看得到（200）或看不到（404） |
| `workflow` | 每個 transition 由允許的角色執行、不允許的角色執行；簽核關卡落到正確的核准人；核准、退回後的狀態 | 從 `initial_state` 依序執行 transition（含所有簽核步驟的核准）走到 transition 的 `from`；允許的角色（而且記錄在「這些角色」的讀取範圍內）執行成功，狀態是第一個要簽的步驟或 `to`；每一關由規則決定的核准人（`department_manager`＝記錄部門的主管、往上找；`role`＝有該角色的人；`record_user_field`＝欄位上的使用者；`user`＝員工編號）看得到核准動作、其他人看不到，核准後到下一關或 `to`；退回回到 `reject_to`；不允許的角色 403（記錄不在他的讀取範圍時 404）。有條件的步驟在一般資料下被跳過時，另外用讓條件成立的資料測一次 |
| `unit` | 程式碼服務（版本的 `services`）各一筆 | 引用該服務最近一次通過的建置（優先用版本記錄的 `build_id`）的 pytest（api）或 vitest（page）結果，**不重跑**；沒有通過的建置是 failed。只改 DSL、沒有程式碼服務的版本沒有 `unit` |

**產生不出來的案例會標成 skipped 並附原因**，不會讓 QA 失敗，也不會默默消失：例如必填欄位的 `pattern` 產生不出符合的值、建立記錄需要參照的實體但角色不能新增它、transition 或簽核步驟的條件用到產生測試時無法預測的值（`within`、`now` 帶入的時間）。unique 欄位與唯一索引的值會依序號變化（含 `pattern`），同一次執行建立的記錄不會撞值。

平台自動測試**不涵蓋**：Dashboard 的數字、列表的篩選與排序參數、異動紀錄內容、程式碼服務的 API 與頁面（只引用建置時的單元測試）、E2E 畫面測試（P5-b2 #140）。

## 版本與相容性

- `validate()`／`load_dsl()` 依 `dsl_version` 分派到該版本的 Schema、模型與引用檢查（`jb_one_dsl/validation.py` 的 `_VERSIONS`）。
- 新增 DSL 版本時新增一份 Schema、模型與引用檢查，舊版本保留不動。runtime 必須能載入資料庫裡所有舊版本的 DSL。
- 應用版本之間的資料變更只做加法，例如新實體、新欄位、新索引、新選項。刪欄位、改型別、縮短長度、加上必填等變更部署時會被拒絕，見 ADR-0015。所以欄位代碼一旦用過，就不要改作他用。

## 範例：MVP「IT 工作需求管理系統」

完整內容見 `packages/application-dsl/jb_one_dsl/examples/it_request.json`。這份範例同時是文件範例、runtime 測試 fixture，也是 owner 依 ADR-0012 驗收時比對 AI 產出的參考，三者共用同一份檔案。

- **實體**：`work_request` 需求單。欄位有標題、分類（enum）、優先級（enum，預設普通）、需求說明、期望完成日、預估工時（decimal，必填）、處理人員（user）、進度（integer 0～100）、實際工時、測試紀錄、結案時間。申請人與申請部門使用系統欄位 `created_by`、`created_department_id`。
- **角色**：`applicant` 申請人（`default`，全員）、`it_staff` 資訊部人員、`manager` 主管。
- **權限**：申請人 create／read／update、範圍 `own`；主管 read、範圍 `department`；資訊部 read、範圍 `all`。
- **簽核**：`draft` →（送出）→ `pending_manager`（申請人部門主管核准）→ 預估工時大於 40 時多一關 `pending_it_review`（資訊部任一人評估）→ `pending_assignment` →（指派，必填處理人員）→ `assigned` →（開始處理）→ `in_progress` →（更新進度，可重複）→（結案，必填實際工時，自動寫入結案時間與進度 100）→ `closed`。任一關退回都回到 `returned`（可編輯），補件後可以再送出。
- **Dashboard**：各狀態件數、各部門件數、本月結案數（`state = closed` 且 `closed_at within this_month`）、每月需求趨勢（`report` widget）。
- **報表**（P6-e）：各部門需求統計（依申請部門的件數、預估工時合計與平均，長條圖，預設本月）、每月需求趨勢（依提出月份分組，折線圖，預設今年）、結案明細（上個月結案的需求單明細）；主管與資訊部看得到，選單「報表」群組。

送出這一步的完整寫法：

```json
{
  "code": "submit",
  "name": "送出",
  "from": ["draft", "returned"],
  "to": "pending_assignment",
  "roles": ["applicant"],
  "steps": [
    {
      "code": "manager_approval",
      "name": "主管核准",
      "state": "pending_manager",
      "approvers": [{ "type": "department_manager" }],
      "mode": "any"
    },
    {
      "code": "it_review",
      "name": "資訊部評估",
      "state": "pending_it_review",
      "condition": { "field": "estimated_hours", "op": "gt", "value": 40 },
      "approvers": [{ "type": "role", "role": "it_staff" }],
      "mode": "any"
    }
  ],
  "reject_to": "returned"
}
```

## 測試

```bash
make lint && make test                                     # 含 packages/application-dsl（ruff、mypy、pytest）
pnpm --filter @jb-one/shared-types typecheck              # 編譯期對齊（鍵清單綁定型別、fixture 可指派）
pnpm --filter @jb-one/shared-types test                   # 執行期對齊（鍵清單與列舉常數比對 Schema、解析 fixture）
```

- `packages/application-dsl/tests/test_dsl_validation.py`：MVP 範例通過驗證，每一類違規各有失敗案例，並斷言錯誤路徑；`validate_sections()` 也在這裡。
- `packages/application-dsl/tests/test_dsl_reports.py`：`reports` 段落的結構、引用檢查（每一類違規與路徑）、選填段落的相容性。
- `packages/application-dsl/tests/test_dsl_service_references.py`：`check_service_references()` 對照 manifest（引用存在、不存在、種類不符、manifest 不合格）。
- `packages/application-dsl/tests/test_dsl_alignment.py`：Pydantic 模型的欄位、必填與列舉值必須和 Schema 一致。
- `apps/agent-engine/tests/test_engine_generation.py`、`apps/api/tests/test_generation_flow.py`：生成流程（片段驗證與重交、組裝、`app_release`、`continue`）。
- `apps/runtime/tests/test_runtime_approvals_unit.py`、`apps/api/tests/test_runtime_approvals.py`：簽核引擎與條件求值。
- `apps/runtime/tests/test_runtime_reports_unit.py`、`apps/api/tests/test_runtime_reports.py`、`apps/api/tests/test_scheduled_report_e2e.py`：報表的參數與匯出檔、查詢與資料列範圍、逾時與筆數上限、排程寄送（P6-e）。
- `packages/shared-types/test/application-dsl.test.ts`：TypeScript 介面的鍵與必填（編譯期綁定型別）、列舉常數必須和 Schema 一致，同一份 MVP fixture 在 TypeScript 這一側也要能解析。

修改 Schema 時，要同步修改 Python 模型、TypeScript 型別、本文件，必要時也修改範例。少改任何一邊，對齊測試都會失敗。
