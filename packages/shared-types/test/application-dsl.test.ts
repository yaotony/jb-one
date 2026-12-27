/**
 * TypeScript 型別與 Application DSL JSON Schema 的對齊測試（#87）。
 *
 * - 編譯期：每個介面的鍵清單由 `shape<T>()` 綁定到型別（少列或多列鍵、必填與選填放錯邊都會編譯失敗），
 *   MVP fixture 必須能指派給 `Widen<ApplicationDsl>`。
 * - 執行期：同一份鍵清單與 Schema 的 `$defs` 比對（Schema 改了而型別沒跟上就失敗），
 *   列舉常數與 Schema 的 enum／const 比對，並用型別的鍵清單逐層解析 MVP fixture。
 *
 * Python 那一側的對齊測試在 packages/application-dsl/tests/test_dsl_alignment.py。
 */

import { describe, expect, it } from "vitest";

import fixtureJson from "../../application-dsl/jb_one_dsl/examples/it_request.json";
import schemaJson from "../../application-dsl/jb_one_dsl/schemas/dsl-1.0.schema.json";
import { Dsl, type ApplicationDsl } from "../src";

// ---- 型別工具 ----

type RequiredKeys<T> = { [K in keyof T]-?: object extends Pick<T, K> ? never : K }[keyof T];
type OptionalKeys<T> = Exclude<keyof T, RequiredKeys<T>>;
type Equal<A, B> = (<X>() => X extends A ? 1 : 2) extends <X>() => X extends B ? 1 : 2 ? true : false;
type Assert<T extends true> = T;

/** JSON import 會把字串常值放寬成 string；比對前把型別也放寬，只檢查結構。 */
type Widen<T> = T extends string
  ? string
  : T extends number
    ? number
    : T extends boolean
      ? boolean
      : T extends readonly (infer U)[]
        ? Widen<U>[]
        : T extends object
          ? { [K in keyof T]: Widen<T[K]> }
          : T;

interface Shape {
  required: string[];
  optional: string[];
}

/** 列出型別 T 的必填鍵與選填鍵；漏列任何一個鍵時第三個參數會變成必填，編譯失敗。 */
function shape<T>() {
  return <const R extends readonly RequiredKeys<T>[], const O extends readonly OptionalKeys<T>[]>(
    required: R,
    optional: O,
    // 只用來在漏列鍵時讓呼叫端編譯失敗，執行期不會用到
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    ..._exhaustive: [Exclude<RequiredKeys<T>, R[number]> | Exclude<OptionalKeys<T>, O[number]>] extends [never]
      ? []
      : ["漏列的鍵", Exclude<RequiredKeys<T>, R[number]> | Exclude<OptionalKeys<T>, O[number]>]
  ): Shape => ({ required: [...required].map(String), optional: [...optional].map(String) });
}

// ---- 每個 Schema $defs 物件對應的 TypeScript 介面 ----

const field = ["code", "name", "type"] as const;
const fieldOptional = ["description", "required", "unique", "default"] as const;
const page = ["code", "type", "title"] as const;

const SHAPES: Record<string, Shape> = {
  ApplicationDsl: shape<ApplicationDsl>()(
    ["dsl_version", "app", "roles", "entities", "pages", "menu", "permissions", "approvals", "dashboards", "services"],
    ["reports"],
  ),
  App: shape<Dsl.App>()(["code", "name"], ["description"]),
  Role: shape<Dsl.Role>()(["code", "name"], ["description", "default"]),
  LiteralValue: shape<Dsl.LiteralValue>()(["literal"], []),
  ContextValue: shape<Dsl.ContextValue>()(["from"], []),
  StringField: shape<Dsl.StringField>()(field, [...fieldOptional, "min_length", "max_length", "pattern"]),
  TextField: shape<Dsl.TextField>()(field, [...fieldOptional, "min_length", "max_length"]),
  IntegerField: shape<Dsl.IntegerField>()(field, [...fieldOptional, "min", "max"]),
  DecimalField: shape<Dsl.DecimalField>()(field, [...fieldOptional, "min", "max", "scale"]),
  BooleanField: shape<Dsl.BooleanField>()(field, fieldOptional),
  DateField: shape<Dsl.DateField>()(field, fieldOptional),
  DatetimeField: shape<Dsl.DatetimeField>()(field, fieldOptional),
  EnumOption: shape<Dsl.EnumOption>()(["value", "label"], []),
  EnumField: shape<Dsl.EnumField>()([...field, "options"], fieldOptional),
  ReferenceField: shape<Dsl.ReferenceField>()([...field, "entity"], fieldOptional),
  UserField: shape<Dsl.UserField>()(field, fieldOptional),
  DepartmentField: shape<Dsl.DepartmentField>()(field, fieldOptional),
  Index: shape<Dsl.Index>()(["fields"], ["unique"]),
  Entity: shape<Dsl.Entity>()(["code", "name", "fields"], ["description", "soft_delete", "title_field", "indexes"]),
  FieldCondition: shape<Dsl.FieldCondition>()(["field", "op"], ["value"]),
  AndCondition: shape<Dsl.AndCondition>()(["and"], []),
  OrCondition: shape<Dsl.OrCondition>()(["or"], []),
  NotCondition: shape<Dsl.NotCondition>()(["not"], []),
  FormSection: shape<Dsl.FormSection>()(["fields"], ["title"]),
  SortSpec: shape<Dsl.SortSpec>()(["field", "direction"], []),
  ListPage: shape<Dsl.ListPage>()(
    [...page, "entity", "columns"],
    ["roles", "filters", "search_fields", "default_sort", "page_size", "actions"],
  ),
  FormPage: shape<Dsl.FormPage>()([...page, "entity", "sections"], ["roles"]),
  DetailPage: shape<Dsl.DetailPage>()(
    [...page, "entity", "sections"],
    ["roles", "show_history", "show_approvals", "actions"],
  ),
  DashboardPage: shape<Dsl.DashboardPage>()([...page, "dashboard"], ["roles"]),
  EmbeddedServicePage: shape<Dsl.EmbeddedServicePage>()([...page, "service", "path"], ["roles"]),
  ReportPage: shape<Dsl.ReportPage>()([...page, "report"], ["roles"]),
  ServicePageRef: shape<Dsl.ServicePageRef>()(["service", "page"], []),
  MenuPageItem: shape<Dsl.MenuPageItem>()(["name", "page"], ["roles"]),
  MenuServicePageItem: shape<Dsl.MenuServicePageItem>()(["name", "service_page"], ["roles"]),
  MenuGroup: shape<Dsl.MenuGroup>()(["name", "children"], ["roles"]),
  Permission: shape<Dsl.Permission>()(["role", "entity", "actions", "scope"], []),
  State: shape<Dsl.State>()(["code", "name"], ["editable", "final"]),
  TransitionField: shape<Dsl.TransitionField>()(["field"], ["required"]),
  TransitionSetField: shape<Dsl.TransitionSetField>()(["field", "source"], []),
  RoleApprover: shape<Dsl.RoleApprover>()(["type", "role"], []),
  DepartmentManagerApprover: shape<Dsl.DepartmentManagerApprover>()(["type"], ["field"]),
  RecordUserFieldApprover: shape<Dsl.RecordUserFieldApprover>()(["type", "field"], []),
  UserApprover: shape<Dsl.UserApprover>()(["type", "employee_no"], []),
  ApprovalStep: shape<Dsl.ApprovalStep>()(["code", "name", "state", "approvers", "mode"], ["condition"]),
  Transition: shape<Dsl.Transition>()(
    ["code", "name", "from", "to", "roles"],
    ["condition", "fields", "set_fields", "steps", "reject_to", "require_comment"],
  ),
  Approval: shape<Dsl.Approval>()(["entity", "initial_state", "states", "transitions"], []),
  CountWidget: shape<Dsl.CountWidget>()(["code", "type", "title", "entity"], ["condition"]),
  SumWidget: shape<Dsl.SumWidget>()(["code", "type", "title", "entity", "field"], ["condition"]),
  GroupByWidget: shape<Dsl.GroupByWidget>()(
    ["code", "type", "title", "entity", "group_by", "aggregate"],
    ["condition", "field"],
  ),
  ReportWidget: shape<Dsl.ReportWidget>()(["code", "type", "title", "report"], []),
  Dashboard: shape<Dsl.Dashboard>()(["code", "name", "widgets"], []),
  ReportParameters: shape<Dsl.ReportParameters>()([], ["date_field", "default_range", "department_field"]),
  ReportGroup: shape<Dsl.ReportGroup>()(["field"], ["period"]),
  ReportMeasure: shape<Dsl.ReportMeasure>()(["code", "label", "aggregate"], ["field"]),
  ReportSort: shape<Dsl.ReportSort>()(["by", "direction"], []),
  ReportChart: shape<Dsl.ReportChart>()(["type"], ["measure"]),
  Report: shape<Dsl.Report>()(
    ["code", "name", "entity"],
    ["description", "roles", "condition", "parameters", "group_by", "measures", "columns", "sort", "max_rows", "chart"],
  ),
  ServiceEndpoint: shape<Dsl.ServiceEndpoint>()(["code", "method", "path"], []),
  ServicePage: shape<Dsl.ServicePage>()(["code", "title", "path"], []),
  ServiceAction: shape<Dsl.ServiceAction>()(["code", "name", "service", "method", "path"], ["roles", "confirm"]),
  Service: shape<Dsl.Service>()(["code", "name"], ["description", "kind", "endpoints", "pages"]),
};

// 判別欄位的常值聯集必須剛好等於列舉常數（多一種或少一種型別都編譯失敗）
export type TypeLevelChecks = [
  Assert<Equal<Dsl.EntityField["type"], Dsl.FieldType>>,
  Assert<Equal<Dsl.Page["type"], Dsl.PageType>>,
  Assert<Equal<Dsl.Approver["type"], Dsl.ApproverType>>,
  Assert<Equal<Dsl.Widget["type"], Dsl.WidgetType>>,
  Assert<Equal<ApplicationDsl["dsl_version"], Dsl.DslVersion>>,
];

// ---- Schema 的讀取工具 ----

interface JsonSchemaNode {
  $ref?: string;
  const?: unknown;
  enum?: unknown[];
  items?: JsonSchemaNode;
  oneOf?: JsonSchemaNode[];
  properties?: Record<string, JsonSchemaNode>;
  required?: string[];
}

const schema = schemaJson as unknown as JsonSchemaNode & { $defs: Record<string, JsonSchemaNode> };
const defs = schema.$defs;

function resolve(node: JsonSchemaNode): JsonSchemaNode {
  const name = node.$ref?.replace("#/$defs/", "");
  return name ? (defs[name] ?? node) : node;
}

function defOf(name: string): JsonSchemaNode {
  const node = name === "ApplicationDsl" ? schema : defs[name];
  if (!node) throw new Error(`Schema 沒有 $defs.${name}`);
  return node;
}

/** oneOf 各分支的 `type` 常數（例如 EntityField 的十一種欄位型別）。 */
function variantConsts(name: string): unknown[] {
  return (defOf(name).oneOf ?? []).map((v) => resolve(v).properties?.type?.const);
}

function enumOf(name: string, property: string): unknown[] {
  const prop = resolve(defOf(name).properties?.[property] ?? {});
  const node = prop.items ? resolve(prop.items) : prop;
  return node.enum ?? (node.const === undefined ? [] : [node.const]);
}

const sorted = (values: readonly unknown[]) => [...values].map(String).sort();

// ---- 測試 ----

describe("Application DSL 型別與 JSON Schema 對齊", () => {
  const objectDefs = Object.entries(defs)
    .filter(([, node]) => node.properties)
    .map(([name]) => name);

  it.each([...objectDefs, "ApplicationDsl"])("%s 的鍵與必填和 Schema 一致", (name) => {
    const node = defOf(name);
    const tsShape = SHAPES[name];

    expect(tsShape, `Schema 的 ${name} 沒有對應的 TypeScript 介面`).toBeDefined();
    expect(sorted([...tsShape!.required, ...tsShape!.optional])).toEqual(sorted(Object.keys(node.properties ?? {})));
    expect(sorted(tsShape!.required)).toEqual(sorted(node.required ?? []));
  });

  it("每個 TypeScript 介面都對應到 Schema 的定義", () => {
    expect(sorted(Object.keys(SHAPES))).toEqual(sorted([...objectDefs, "ApplicationDsl"]));
  });

  it("列舉常數與 Schema 的 enum／const 一致", () => {
    expect(sorted(Dsl.DSL_VERSIONS)).toEqual(sorted(enumOf("ApplicationDsl", "dsl_version")));
    expect(sorted(Dsl.FIELD_TYPES)).toEqual(sorted(variantConsts("EntityField")));
    expect(sorted(Dsl.PAGE_TYPES)).toEqual(sorted(variantConsts("Page")));
    expect(sorted(Dsl.APPROVER_TYPES)).toEqual(sorted(variantConsts("Approver")));
    expect(sorted(Dsl.WIDGET_TYPES)).toEqual(sorted(variantConsts("Widget")));
    expect(sorted(Dsl.CONDITION_OPS)).toEqual(sorted(enumOf("FieldCondition", "op")));
    expect(sorted(Dsl.CONTEXT_SOURCES)).toEqual(sorted(enumOf("ContextValue", "from")));
    expect(sorted(Dsl.PERMISSION_ACTIONS)).toEqual(sorted(enumOf("Permission", "actions")));
    expect(sorted(Dsl.ROW_SCOPES)).toEqual(sorted(enumOf("Permission", "scope")));
    expect(sorted(Dsl.APPROVAL_MODES)).toEqual(sorted(enumOf("ApprovalStep", "mode")));
    expect(sorted(Dsl.SORT_DIRECTIONS)).toEqual(sorted(enumOf("SortSpec", "direction")));
    expect(sorted(Dsl.WIDGET_AGGREGATES)).toEqual(sorted(enumOf("GroupByWidget", "aggregate")));
    expect(sorted(Dsl.HTTP_METHODS)).toEqual(sorted(enumOf("ServiceEndpoint", "method")));
    expect(sorted(Dsl.HTTP_METHODS)).toEqual(sorted(enumOf("ServiceAction", "method")));
    expect(sorted(Dsl.SERVICE_KINDS)).toEqual(sorted(enumOf("Service", "kind")));
    expect(sorted(Dsl.REPORT_AGGREGATES)).toEqual(sorted(enumOf("ReportMeasure", "aggregate")));
    expect(sorted(Dsl.REPORT_PERIODS)).toEqual(sorted(enumOf("ReportGroup", "period")));
    expect(sorted(Dsl.REPORT_CHART_TYPES)).toEqual(sorted(enumOf("ReportChart", "type")));
    expect(sorted(Dsl.REPORT_RANGES)).toEqual(sorted(enumOf("ReportParameters", "default_range")));
    expect(sorted(Dsl.SORT_DIRECTIONS)).toEqual(sorted(enumOf("ReportSort", "direction")));
  });
});

// ---- 用 TypeScript 的鍵清單逐層解析 MVP fixture ----

type Json = Record<string, unknown>;

const FIELD_DEFS: Record<Dsl.FieldType, string> = {
  string: "StringField",
  text: "TextField",
  integer: "IntegerField",
  decimal: "DecimalField",
  boolean: "BooleanField",
  date: "DateField",
  datetime: "DatetimeField",
  enum: "EnumField",
  reference: "ReferenceField",
  user: "UserField",
  department: "DepartmentField",
};
const PAGE_DEFS: Record<Dsl.PageType, string> = {
  list: "ListPage",
  form: "FormPage",
  detail: "DetailPage",
  dashboard: "DashboardPage",
  service: "EmbeddedServicePage",
  report: "ReportPage",
};
const APPROVER_DEFS: Record<Dsl.ApproverType, string> = {
  role: "RoleApprover",
  department_manager: "DepartmentManagerApprover",
  record_user_field: "RecordUserFieldApprover",
  user: "UserApprover",
};
const WIDGET_DEFS: Record<Dsl.WidgetType, string> = {
  count: "CountWidget",
  sum: "SumWidget",
  group_by: "GroupByWidget",
  report: "ReportWidget",
};

/** 檢查物件的鍵符合型別的鍵清單，回傳錯誤（路徑：訊息）。 */
function checkKeys(defName: string, value: unknown, path: string): string[] {
  const tsShape = SHAPES[defName];
  if (!tsShape) return [`${path}: 沒有 ${defName} 的鍵清單`];
  if (typeof value !== "object" || value === null || Array.isArray(value)) return [`${path}: 應為物件`];
  const keys = Object.keys(value);
  const allowed = new Set([...tsShape.required, ...tsShape.optional]);
  return [
    ...tsShape.required.filter((k) => !keys.includes(k)).map((k) => `${path}.${k}: 缺少必填鍵`),
    ...keys.filter((k) => !allowed.has(k)).map((k) => `${path}.${k}: ${defName} 沒有這個鍵`),
  ];
}

function byType<T extends string>(table: Record<T, string>, value: unknown): string {
  const kind = (value as Json).type as T;
  return table[kind] ?? `未知型別 ${String(kind)}`;
}

function menuDef(item: Json): string {
  if ("children" in item) return "MenuGroup";
  return "service_page" in item ? "MenuServicePageItem" : "MenuPageItem";
}

function parseFixture(dsl: Json): string[] {
  const errors = checkKeys("ApplicationDsl", dsl, "$");
  const each = (key: string, fn: (item: Json, path: string) => void) =>
    ((dsl[key] as Json[]) ?? []).forEach((item, i) => fn(item, `$.${key}[${i}]`));

  errors.push(...checkKeys("App", dsl.app, "$.app"));
  each("roles", (r, p) => errors.push(...checkKeys("Role", r, p)));
  each("entities", (e, p) => {
    errors.push(...checkKeys("Entity", e, p));
    (e.fields as Json[]).forEach((f, j) => errors.push(...checkKeys(byType(FIELD_DEFS, f), f, `${p}.fields[${j}]`)));
  });
  each("pages", (pg, p) => {
    errors.push(...checkKeys(byType(PAGE_DEFS, pg), pg, p));
    ((pg.actions as Json[] | undefined) ?? []).forEach((a, j) =>
      errors.push(...checkKeys("ServiceAction", a, `${p}.actions[${j}]`)),
    );
  });
  each("menu", (m, p) => {
    errors.push(...checkKeys(menuDef(m), m, p));
    ((m.children as Json[] | undefined) ?? []).forEach((c, j) =>
      errors.push(...checkKeys(menuDef(c), c, `${p}.children[${j}]`)),
    );
  });
  each("permissions", (pm, p) => errors.push(...checkKeys("Permission", pm, p)));
  each("approvals", (a, p) => {
    errors.push(...checkKeys("Approval", a, p));
    (a.states as Json[]).forEach((s, j) => errors.push(...checkKeys("State", s, `${p}.states[${j}]`)));
    (a.transitions as Json[]).forEach((t, j) => {
      const tp = `${p}.transitions[${j}]`;
      errors.push(...checkKeys("Transition", t, tp));
      ((t.steps as Json[] | undefined) ?? []).forEach((s, k) => {
        errors.push(...checkKeys("ApprovalStep", s, `${tp}.steps[${k}]`));
        (s.approvers as Json[]).forEach((ap, l) =>
          errors.push(...checkKeys(byType(APPROVER_DEFS, ap), ap, `${tp}.steps[${k}].approvers[${l}]`)),
        );
      });
    });
  });
  each("dashboards", (d, p) => {
    errors.push(...checkKeys("Dashboard", d, p));
    (d.widgets as Json[]).forEach((w, j) => errors.push(...checkKeys(byType(WIDGET_DEFS, w), w, `${p}.widgets[${j}]`)));
  });
  each("reports", (r, p) => {
    errors.push(...checkKeys("Report", r, p));
    if (r.parameters !== undefined) errors.push(...checkKeys("ReportParameters", r.parameters, `${p}.parameters`));
    if (r.chart !== undefined) errors.push(...checkKeys("ReportChart", r.chart, `${p}.chart`));
    ((r.group_by as Json[] | undefined) ?? []).forEach((g, j) =>
      errors.push(...checkKeys("ReportGroup", g, `${p}.group_by[${j}]`)),
    );
    ((r.measures as Json[] | undefined) ?? []).forEach((m, j) =>
      errors.push(...checkKeys("ReportMeasure", m, `${p}.measures[${j}]`)),
    );
    ((r.sort as Json[] | undefined) ?? []).forEach((s, j) =>
      errors.push(...checkKeys("ReportSort", s, `${p}.sort[${j}]`)),
    );
  });
  each("services", (s, p) => {
    errors.push(...checkKeys("Service", s, p));
    ((s.endpoints as Json[] | undefined) ?? []).forEach((e, j) =>
      errors.push(...checkKeys("ServiceEndpoint", e, `${p}.endpoints[${j}]`)),
    );
    ((s.pages as Json[] | undefined) ?? []).forEach((pg, j) =>
      errors.push(...checkKeys("ServicePage", pg, `${p}.pages[${j}]`)),
    );
  });
  return errors;
}

describe("MVP 範例 DSL 在 TypeScript 這一側", () => {
  // 編譯期：fixture 的結構必須能放進 ApplicationDsl（字串常值放寬後比對）
  const widened: Widen<ApplicationDsl> = fixtureJson;

  it("依 TypeScript 型別的鍵清單可以完整解析", () => {
    expect(parseFixture(fixtureJson as unknown as Json)).toEqual([]);
    expect(widened.dsl_version).toBe("1.0");
  });

  it("解析出的值都在列舉常數之內，可以用判別聯集讀取", () => {
    const dsl = fixtureJson as unknown as ApplicationDsl;
    const fieldTypes = dsl.entities.flatMap((e) => e.fields.map((f) => f.type));
    const conditionStep = dsl.approvals[0]?.transitions.find((t) => t.code === "submit")?.steps?.[1];
    const dashboardPage = dsl.pages.find((p): p is Dsl.DashboardPage => p.type === "dashboard");

    expect(fieldTypes.every((t) => (Dsl.FIELD_TYPES as readonly string[]).includes(t))).toBe(true);
    expect(dsl.permissions.every((p) => (Dsl.ROW_SCOPES as readonly string[]).includes(p.scope))).toBe(true);
    expect(conditionStep?.condition).toEqual({ field: "estimated_hours", op: "gt", value: 40 });
    expect(dashboardPage?.dashboard).toBe("overview");
    expect(dsl.dashboards[0]?.widgets).toHaveLength(4);
    const reportPage = dsl.pages.find((p): p is Dsl.ReportPage => p.type === "report");
    expect(dsl.reports?.map((r) => r.code)).toContain(reportPage?.report);
  });

  it("嵌入頁、actions 與 service kind 也能依鍵清單解析", () => {
    const withServices = JSON.parse(JSON.stringify(fixtureJson)) as Json;
    (withServices.services as Json[]).push(
      {
        code: "report_api",
        name: "報表 API",
        kind: "api",
        endpoints: [{ code: "export", method: "GET", path: "/export" }],
      },
      { code: "report_page", name: "報表頁", kind: "page", pages: [{ code: "main", title: "報表", path: "/" }] },
    );
    const pages = withServices.pages as Json[];
    pages.push({ code: "report_embed", type: "service", title: "進階報表", service: "report_page", path: "/" });
    pages[0]!.actions = [{ code: "export", name: "匯出", service: "report_api", method: "GET", path: "/export" }];

    expect(parseFixture(withServices)).toEqual([]);
    const dsl = withServices as unknown as ApplicationDsl;
    const embedded = dsl.pages.find((p): p is Dsl.EmbeddedServicePage => p.type === "service");
    expect(embedded?.service).toBe("report_page");
    expect(dsl.services[0]?.kind).toBe("api");
  });

  it("鍵清單會擋下型別沒有的鍵", () => {
    const broken = JSON.parse(JSON.stringify(fixtureJson)) as Json;
    (broken.app as Json).script = "alert(1)";

    expect(parseFixture(broken)).toEqual(["$.app.script: App 沒有這個鍵"]);
  });
});
