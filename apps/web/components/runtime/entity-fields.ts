import type { Dsl, RuntimeEntity, RuntimeManifest } from "@jb-one/shared-types";

/** runtime 欄位的型別：DSL 欄位型別加上系統欄位 `state`。 */
export type RuntimeFieldType = Dsl.FieldType | "state";

export interface FieldInfo {
  code: string;
  name: string;
  type: RuntimeFieldType;
  system: boolean;
  required: boolean;
  options?: Dsl.EnumOption[];
  scale?: number;
  minLength?: number;
  maxLength?: number;
  /** reference 欄位指到的實體代碼。 */
  refEntity?: string;
  default?: Dsl.ValueSource;
}

const SYSTEM_FIELD_INFO: Record<string, { name: string; type: RuntimeFieldType }> = {
  state: { name: "狀態", type: "state" },
  created_by: { name: "申請人", type: "user" },
  created_department_id: { name: "申請部門", type: "department" },
  created_at: { name: "建立時間", type: "datetime" },
  updated_at: { name: "更新時間", type: "datetime" },
};

export function findEntity(manifest: RuntimeManifest, code: string): RuntimeEntity | undefined {
  return manifest.entities.find((entity) => entity.code === code);
}

/** 欄位定義：manifest 的 `fields` 是 DSL 原樣；系統欄位用固定的顯示名稱。找不到的欄位當成字串。 */
export function resolveField(entity: RuntimeEntity, code: string): FieldInfo {
  const dslField = (entity.fields as unknown as Dsl.EntityField[]).find((field) => field.code === code);
  if (dslField) {
    const info: FieldInfo = {
      code,
      name: dslField.name,
      type: dslField.type,
      system: false,
      required: dslField.required === true,
      default: dslField.default,
    };
    if (dslField.type === "enum") info.options = dslField.options;
    if (dslField.type === "decimal") info.scale = dslField.scale ?? 2;
    if (dslField.type === "string" || dslField.type === "text") {
      info.minLength = dslField.min_length;
      info.maxLength = dslField.max_length;
    }
    if (dslField.type === "reference") info.refEntity = dslField.entity;
    return info;
  }
  const system = SYSTEM_FIELD_INFO[code];
  if (system) return { code, ...system, system: true, required: false };
  return { code, name: code, type: "string", system: true, required: false };
}

export function entityStates(entity: RuntimeEntity): Dsl.State[] {
  return entity.states as unknown as Dsl.State[];
}
