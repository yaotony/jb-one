/**
 * Application DSL 1.0 的 TypeScript 型別（#87）。
 *
 * 結構的正本是 packages/application-dsl/jb_one_dsl/schemas/dsl-1.0.schema.json；介面名稱與
 * Schema 的 `$defs` 同名，欄位與 `properties` 一一對應，選填欄位（不在 `required`）標成 `?`。
 * 對齊由 test/application-dsl.test.ts 守住；說明見 docs/APPLICATION_DSL.md。
 * 型別只描述結構，驗證（含跨段落引用檢查）一律由後端 `jb_one_dsl.validate()` 做。
 */

// ---- 列舉值（與 Schema 的 enum／const 一致） ----

export const DSL_VERSIONS = ["1.0"] as const;
export type DslVersion = (typeof DSL_VERSIONS)[number];

export const FIELD_TYPES = [
  "string",
  "text",
  "integer",
  "decimal",
  "boolean",
  "date",
  "datetime",
  "enum",
  "reference",
  "user",
  "department",
] as const;
export type FieldType = (typeof FIELD_TYPES)[number];

export const CONTEXT_SOURCES = ["current_user", "current_user_department", "now", "today"] as const;
export type ContextSource = (typeof CONTEXT_SOURCES)[number];

export const CONDITION_OPS = [
  "eq",
  "ne",
  "gt",
  "gte",
  "lt",
  "lte",
  "in",
  "not_in",
  "contains",
  "is_empty",
  "is_not_empty",
  "within",
] as const;
export type ConditionOp = (typeof CONDITION_OPS)[number];

export const PAGE_TYPES = ["list", "form", "detail", "dashboard", "service", "report"] as const;
export type PageType = (typeof PAGE_TYPES)[number];

export const PERMISSION_ACTIONS = ["create", "read", "update", "delete"] as const;
export type PermissionAction = (typeof PERMISSION_ACTIONS)[number];

/** 資料列範圍：自己的、本部門、本部門含下層、全部。 */
export const ROW_SCOPES = ["own", "department", "department_tree", "all"] as const;
export type RowScope = (typeof ROW_SCOPES)[number];

export const APPROVER_TYPES = ["role", "department_manager", "record_user_field", "user"] as const;
export type ApproverType = (typeof APPROVER_TYPES)[number];

export const APPROVAL_MODES = ["all", "any"] as const;
export type ApprovalMode = (typeof APPROVAL_MODES)[number];

export const SORT_DIRECTIONS = ["asc", "desc"] as const;
export type SortDirection = (typeof SORT_DIRECTIONS)[number];

export const WIDGET_TYPES = ["count", "sum", "group_by", "report"] as const;
export type WidgetType = (typeof WIDGET_TYPES)[number];

export const WIDGET_AGGREGATES = ["count", "sum"] as const;
export type WidgetAggregate = (typeof WIDGET_AGGREGATES)[number];

/** 報表（P6-e）的聚合、日期分組粒度、圖表型別與日期區間關鍵字（Asia/Taipei 日曆）。 */
export const REPORT_AGGREGATES = ["count", "sum", "avg", "min", "max"] as const;
export type ReportAggregate = (typeof REPORT_AGGREGATES)[number];

export const REPORT_PERIODS = ["day", "week", "month", "year"] as const;
export type ReportPeriod = (typeof REPORT_PERIODS)[number];

export const REPORT_CHART_TYPES = ["table", "bar", "line", "pie", "number"] as const;
export type ReportChartType = (typeof REPORT_CHART_TYPES)[number];

export const REPORT_RANGES = [
  "today",
  "this_week",
  "this_month",
  "this_year",
  "last_7_days",
  "last_30_days",
  "last_week",
  "last_month",
  "last_year",
] as const;
export type ReportRange = (typeof REPORT_RANGES)[number];

export const HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"] as const;
export type HttpMethod = (typeof HTTP_METHODS)[number];

/** 程式碼服務種類：api（FastAPI）或 page（Next.js）。 */
export const SERVICE_KINDS = ["api", "page"] as const;
export type ServiceKind = (typeof SERVICE_KINDS)[number];

/** runtime 為每個實體自動建立的系統欄位；`state` 只在實體有簽核流程時存在。 */
export const SYSTEM_FIELDS = [
  "id",
  "state",
  "created_by",
  "created_department_id",
  "created_at",
  "updated_at",
  "deleted_at",
] as const;
export type SystemField = (typeof SYSTEM_FIELDS)[number];

/** `within` 運算子可用的相對期間。 */
export const WITHIN_VALUES = ["today", "this_week", "this_month", "this_year", "last_7_days", "last_30_days"] as const;
export type WithinValue = (typeof WITHIN_VALUES)[number];

// ---- app、roles ----

export interface App {
  code: string;
  name: string;
  description?: string;
}

export interface Role {
  code: string;
  name: string;
  description?: string;
  /** true 表示所有平台使用者自動擁有此角色。 */
  default?: boolean;
}

// ---- 值來源 ----

export type Scalar = string | number | boolean;

export interface LiteralValue {
  literal: Scalar;
}

export interface ContextValue {
  from: ContextSource;
}

export type ValueSource = LiteralValue | ContextValue;

// ---- 欄位 ----

interface FieldBase<T extends FieldType> {
  code: string;
  name: string;
  type: T;
  description?: string;
  required?: boolean;
  unique?: boolean;
  default?: ValueSource;
}

export interface StringField extends FieldBase<"string"> {
  min_length?: number;
  max_length?: number;
  /** 格式檢查用的正規表示式（只比對，不執行）。 */
  pattern?: string;
}

export interface TextField extends FieldBase<"text"> {
  min_length?: number;
  max_length?: number;
}

export interface IntegerField extends FieldBase<"integer"> {
  min?: number;
  max?: number;
}

export interface DecimalField extends FieldBase<"decimal"> {
  min?: number;
  max?: number;
  /** 小數位數，預設 2。 */
  scale?: number;
}

export type BooleanField = FieldBase<"boolean">;
export type DateField = FieldBase<"date">;
export type DatetimeField = FieldBase<"datetime">;

export interface EnumOption {
  value: string;
  label: string;
}

export interface EnumField extends FieldBase<"enum"> {
  options: EnumOption[];
}

export interface ReferenceField extends FieldBase<"reference"> {
  /** 同一份 DSL 裡的實體代碼。 */
  entity: string;
}

export type UserField = FieldBase<"user">;
export type DepartmentField = FieldBase<"department">;

export type EntityField =
  | StringField
  | TextField
  | IntegerField
  | DecimalField
  | BooleanField
  | DateField
  | DatetimeField
  | EnumField
  | ReferenceField
  | UserField
  | DepartmentField;

export interface Index {
  fields: string[];
  unique?: boolean;
}

export interface Entity {
  code: string;
  name: string;
  description?: string;
  /** 預設 true：刪除只寫 deleted_at。 */
  soft_delete?: boolean;
  title_field?: string;
  fields: EntityField[];
  indexes?: Index[];
}

// ---- 條件（只有結構化條件，沒有字串運算式） ----

export type ConditionValue = Scalar | null | Scalar[];

export interface FieldCondition {
  field: string;
  op: ConditionOp;
  value?: ConditionValue;
}

export interface AndCondition {
  and: Condition[];
}

export interface OrCondition {
  or: Condition[];
}

export interface NotCondition {
  not: Condition;
}

export type Condition = FieldCondition | AndCondition | OrCondition | NotCondition;

// ---- 頁面 ----

export interface FormSection {
  title?: string;
  fields: string[];
}

export interface SortSpec {
  field: string;
  direction: SortDirection;
}

/** list／detail 頁上的按鈕：呼叫某個 api 服務的端點（經平台代理）。 */
export interface ServiceAction {
  code: string;
  name: string;
  service: string;
  method: HttpMethod;
  /** 服務內的路徑；list 頁不可帶參數，detail 頁只能用 `{id}`。 */
  path: string;
  roles?: string[];
  confirm?: boolean;
}

interface PageBase<T extends PageType> {
  code: string;
  type: T;
  title: string;
  /** 只有這些角色看得到；空或省略表示所有應用角色。 */
  roles?: string[];
}

export interface ListPage extends PageBase<"list"> {
  entity: string;
  columns: string[];
  filters?: string[];
  search_fields?: string[];
  default_sort?: SortSpec;
  page_size?: number;
  actions?: ServiceAction[];
}

export interface FormPage extends PageBase<"form"> {
  entity: string;
  sections: FormSection[];
}

export interface DetailPage extends PageBase<"detail"> {
  entity: string;
  sections: FormSection[];
  show_history?: boolean;
  show_approvals?: boolean;
  actions?: ServiceAction[];
}

export interface DashboardPage extends PageBase<"dashboard"> {
  dashboard: string;
}

/** 把某個 page 服務的頁面嵌進應用（service 必須是 page 服務，path 必須是它宣告過的頁面路徑）。 */
export interface EmbeddedServicePage extends PageBase<"service"> {
  service: string;
  path: string;
}

/** 報表頁：顯示 reports 段落的一份報表（篩選列、表格與圖表、匯出）。 */
export interface ReportPage extends PageBase<"report"> {
  report: string;
}

export type Page = ListPage | FormPage | DetailPage | DashboardPage | EmbeddedServicePage | ReportPage;

// ---- 選單 ----

export interface ServicePageRef {
  service: string;
  page: string;
}

export interface MenuPageItem {
  name: string;
  page: string;
  roles?: string[];
}

export interface MenuServicePageItem {
  name: string;
  service_page: ServicePageRef;
  roles?: string[];
}

export type MenuLink = MenuPageItem | MenuServicePageItem;

export interface MenuGroup {
  name: string;
  roles?: string[];
  children: MenuLink[];
}

export type MenuItem = MenuPageItem | MenuServicePageItem | MenuGroup;

// ---- 權限 ----

export interface Permission {
  role: string;
  entity: string;
  actions: PermissionAction[];
  scope: RowScope;
}

// ---- 簽核 ----

export interface State {
  code: string;
  name: string;
  /** true 時有 update 權限的角色可以直接修改記錄。 */
  editable?: boolean;
  final?: boolean;
}

export interface TransitionField {
  field: string;
  required?: boolean;
}

export interface TransitionSetField {
  field: string;
  source: ValueSource;
}

export interface RoleApprover {
  type: "role";
  role: string;
}

export interface DepartmentManagerApprover {
  type: "department_manager";
  /** 取哪個部門欄位的主管，預設 created_department_id（申請人部門）。 */
  field?: string;
}

export interface RecordUserFieldApprover {
  type: "record_user_field";
  field: string;
}

export interface UserApprover {
  type: "user";
  employee_no: string;
}

export type Approver = RoleApprover | DepartmentManagerApprover | RecordUserFieldApprover | UserApprover;

export interface ApprovalStep {
  code: string;
  name: string;
  state: string;
  condition?: Condition;
  approvers: Approver[];
  mode: ApprovalMode;
}

export interface Transition {
  code: string;
  name: string;
  from: string[];
  to: string;
  roles: string[];
  condition?: Condition;
  fields?: TransitionField[];
  set_fields?: TransitionSetField[];
  steps?: ApprovalStep[];
  reject_to?: string;
  require_comment?: boolean;
}

export interface Approval {
  entity: string;
  initial_state: string;
  states: State[];
  transitions: Transition[];
}

// ---- Dashboard ----

interface WidgetBase<T extends Exclude<WidgetType, "report">> {
  code: string;
  type: T;
  title: string;
  entity: string;
  condition?: Condition;
}

export type CountWidget = WidgetBase<"count">;

export interface SumWidget extends WidgetBase<"sum"> {
  field: string;
}

export interface GroupByWidget extends WidgetBase<"group_by"> {
  group_by: string;
  aggregate: WidgetAggregate;
  field?: string;
}

/** 在 Dashboard 顯示一份報表（依報表的圖表型別呈現）。 */
export interface ReportWidget {
  code: string;
  type: "report";
  title: string;
  report: string;
}

export type Widget = CountWidget | SumWidget | GroupByWidget | ReportWidget;

export interface Dashboard {
  code: string;
  name: string;
  widgets: Widget[];
}

// ---- 報表（P6-e） ----

export interface ReportParameters {
  /** 日期區間套用的欄位（date／datetime）。 */
  date_field?: string;
  /** 沒有帶日期參數時的預設區間；需要 date_field。 */
  default_range?: ReportRange;
  /** 部門參數套用的欄位（department），含下層部門。 */
  department_field?: string;
}

export interface ReportGroup {
  field: string;
  /** 只用在 date／datetime 欄位，而且日期欄位必填。 */
  period?: ReportPeriod;
}

export interface ReportMeasure {
  code: string;
  label: string;
  aggregate: ReportAggregate;
  /** sum／avg：integer、decimal；min／max：數字或日期；count 不寫。 */
  field?: string;
}

export interface ReportSort {
  /** 統計報表是 measure 代碼或分組欄位；明細報表是欄位代碼。 */
  by: string;
  direction: SortDirection;
}

export interface ReportChart {
  type: ReportChartType;
  measure?: string;
}

/** 統計報表（measures，可加 group_by）或明細報表（columns），兩者擇一。 */
export interface Report {
  code: string;
  name: string;
  description?: string;
  entity: string;
  roles?: string[];
  condition?: Condition;
  parameters?: ReportParameters;
  group_by?: ReportGroup[];
  measures?: ReportMeasure[];
  columns?: string[];
  sort?: ReportSort[];
  max_rows?: number;
  chart?: ReportChart;
}

// ---- 程式碼服務（ADR-0002、P4-b） ----

export interface ServiceEndpoint {
  code: string;
  method: HttpMethod;
  path: string;
}

export interface ServicePage {
  code: string;
  title: string;
  path: string;
}

export interface Service {
  code: string;
  name: string;
  description?: string;
  /** 不寫時由 endpoints／pages 推得；與 manifest 不一致時以 manifest 為準（會被回報）。 */
  kind?: ServiceKind;
  endpoints?: ServiceEndpoint[];
  pages?: ServicePage[];
}

// ---- 整份 DSL ----

export interface ApplicationDsl {
  dsl_version: DslVersion;
  app: App;
  roles: Role[];
  entities: Entity[];
  pages: Page[];
  menu: MenuItem[];
  permissions: Permission[];
  approvals: Approval[];
  dashboards: Dashboard[];
  /** P6-e 新增，選填（舊版本的 DSL 沒有這一段）。 */
  reports?: Report[];
  services: Service[];
}
