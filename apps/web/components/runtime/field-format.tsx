import type { RuntimeEntity, RuntimeRecordValue } from "@jb-one/shared-types";
import * as React from "react";

import { Pill, type PillTone } from "@/components/ui/pill";

import { entityStates, type FieldInfo } from "./entity-fields";

const TAIPEI_PARTS = new Intl.DateTimeFormat("en-US", {
  timeZone: "Asia/Taipei",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

/** ISO 8601 → Asia/Taipei 的 `YYYY-MM-DD HH:mm`；無法解析時回原字串。 */
export function formatDateTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const parts = TAIPEI_PARTS.formatToParts(date);
  const get = (type: string) => parts.find((part) => part.type === type)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")}`;
}

/** decimal（後端回字串）依 scale 補齊小數位；不轉成浮點數，避免失真。 */
export function formatDecimal(value: string | number, scale: number): string {
  const text = String(value);
  const [integer = "", fraction = ""] = text.split(".");
  if (scale <= 0) return integer;
  return `${integer}.${fraction.padEnd(scale, "0")}`;
}

export function isNumericField(field: FieldInfo): boolean {
  return field.type === "integer" || field.type === "decimal";
}

function stateTone(entity: RuntimeEntity, code: string): PillTone {
  const state = entityStates(entity).find((item) => item.code === code);
  if (state?.final) return "ok";
  if (code === entity.initial_state) return "gray";
  if (state?.editable) return "bad";
  return "warn";
}

export function Dash() {
  return <span className="text-ink-3">—</span>;
}

/** 依欄位型別顯示值。`display` 是 user／department／reference 的名稱（null 表示查不到或無權檢視）。 */
export function FieldValue({
  field,
  value,
  display,
  entity,
}: {
  field: FieldInfo;
  value: RuntimeRecordValue | undefined;
  display?: string | null;
  entity: RuntimeEntity;
}) {
  if (value === null || value === undefined || value === "") return <Dash />;

  switch (field.type) {
    case "integer":
      return <span className="data">{String(value)}</span>;
    case "decimal":
      return <span className="data">{formatDecimal(value as string | number, field.scale ?? 2)}</span>;
    case "date":
      return <span className="data">{String(value)}</span>;
    case "datetime":
      return <span className="data">{formatDateTime(String(value))}</span>;
    case "boolean":
      return <span>{value === true || value === "true" ? "是" : "否"}</span>;
    case "enum":
      return <span>{field.options?.find((option) => option.value === value)?.label ?? String(value)}</span>;
    case "state": {
      const code = String(value);
      const name = entityStates(entity).find((item) => item.code === code)?.name ?? code;
      return <Pill tone={stateTone(entity, code)}>{name}</Pill>;
    }
    case "user":
    case "department":
    case "reference":
      return display ? <span>{display}</span> : <span className="text-ink-3">無法檢視</span>;
    default:
      return <span>{String(value)}</span>;
  }
}
