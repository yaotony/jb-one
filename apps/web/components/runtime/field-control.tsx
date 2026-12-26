import type { RuntimeManifest, RuntimeRecordValue } from "@jb-one/shared-types";
import * as React from "react";

import { Checkbox, Select } from "@/components/admin/form-bits";
import { Input } from "@/components/ui/field";
import type { ApiClientOptions } from "@/lib/api-client";

import type { FieldInfo } from "./entity-fields";
import { DepartmentSelect, ReferencePicker, UserPicker } from "./pickers";

export type UiValue = string | boolean;

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

/** ISO → datetime-local 的值（瀏覽器所在時區）。 */
function toLocalInput(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function fromRecordValue(field: FieldInfo, value: RuntimeRecordValue | undefined): UiValue {
  if (field.type === "boolean") return value === true;
  if (value === null || value === undefined) return "";
  if (field.type === "datetime") return toLocalInput(String(value));
  return String(value);
}

/** 表單值 → 送出的 JSON 值；空字串是 null。datetime 轉成帶 offset 的 ISO。 */
export function toBodyValue(field: FieldInfo, ui: UiValue): RuntimeRecordValue {
  if (typeof ui === "boolean") return ui;
  if (ui === "") return null;
  if (field.type === "integer") {
    const number = Number(ui);
    return Number.isFinite(number) ? number : ui;
  }
  if (field.type === "datetime") {
    const date = new Date(ui);
    return Number.isNaN(date.getTime()) ? ui : date.toISOString();
  }
  return ui;
}

function decimalStep(scale: number | undefined): string {
  const digits = scale ?? 2;
  return digits > 0 ? `0.${"0".repeat(digits - 1)}1` : "1";
}

/** 依欄位型別畫輸入元件；form 頁與簽核對話框共用。`onChange` 的第二個參數是 user／reference 選取後的顯示名稱。 */
export function FieldControl({
  field,
  id,
  value,
  label,
  onChange,
  code,
  manifest,
  invalid,
  describedBy,
  clientOptions,
}: {
  field: FieldInfo;
  id: string;
  value: UiValue;
  label: string;
  onChange: (value: UiValue, label?: string) => void;
  code: string;
  manifest: RuntimeManifest;
  invalid: boolean;
  describedBy?: string;
  clientOptions?: ApiClientOptions;
}) {
  const ui = value;
  const text = typeof ui === "string" ? ui : "";
  const common = {
    id,
    "aria-required": field.required || undefined,
    "aria-invalid": invalid || undefined,
    "aria-describedby": describedBy,
  };
  const set = (event: { target: { value: string } }) => onChange(event.target.value);
  switch (field.type) {
    case "text":
      return <textarea {...common} className="field-input" rows={4} maxLength={field.maxLength} value={text} onChange={set} />;
    case "integer":
      return <Input {...common} type="number" step={1} value={text} onChange={set} />;
    case "decimal":
      return <Input {...common} type="number" step={decimalStep(field.scale)} value={text} onChange={set} />;
    case "date":
      return <Input {...common} type="date" value={text} onChange={set} />;
    case "datetime":
      return <Input {...common} type="datetime-local" value={text} onChange={set} />;
    case "boolean":
      return <Checkbox {...common} label="是" checked={ui === true} onChange={(event) => onChange(event.target.checked)} />;
    case "enum":
      return (
        <Select {...common} value={text} onChange={set}>
          <option value="">請選擇</option>
          {(field.options ?? []).map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </Select>
      );
    case "user":
      return (
        <UserPicker
          code={code}
          id={id}
          value={text}
          label={label}
          invalid={invalid}
          required={field.required}
          describedBy={describedBy}
          clientOptions={clientOptions}
          onChange={(next, nextLabel) => onChange(next, nextLabel)}
        />
      );
    case "reference":
      return field.refEntity ? (
        <ReferencePicker
          code={code}
          id={id}
          manifest={manifest}
          refEntity={field.refEntity}
          value={text}
          label={label}
          invalid={invalid}
          required={field.required}
          describedBy={describedBy}
          clientOptions={clientOptions}
          onChange={(next, nextLabel) => onChange(next, nextLabel)}
        />
      ) : null;
    case "department":
      return (
        <DepartmentSelect
          code={code}
          id={id}
          value={text}
          invalid={invalid}
          required={field.required}
          describedBy={describedBy}
          clientOptions={clientOptions}
          onChange={(next) => onChange(next)}
        />
      );
    default:
      return <Input {...common} type="text" maxLength={field.maxLength} value={text} onChange={set} />;
  }
}
