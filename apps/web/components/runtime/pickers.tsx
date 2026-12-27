"use client";

import { useRuntimeEnvironment } from "./runtime-environment";
import type { RuntimeDirectoryUser, RuntimeManifest, RuntimeRecord } from "@jb-one/shared-types";
import * as React from "react";

import { Select } from "@/components/admin/form-bits";
import { useLoader } from "@/components/admin/use-loader";
import type { ApiClientOptions } from "@/lib/api-client";
import { listDirectoryDepartments, listRecords, searchDirectoryUsers } from "@/lib/runtime-api";
import { cn } from "@/lib/utils";

import { findEntity } from "./entity-fields";

const DEBOUNCE_MS = 250;

export interface PickerProps {
  code: string;
  id?: string;
  value: string;
  /** 目前選取值的顯示名稱（選取後由選擇器回報；編輯時由記錄的 display 帶入）。 */
  label: string;
  onChange: (value: string, label: string) => void;
  clientOptions?: ApiClientOptions;
  disabled?: boolean;
  invalid?: boolean;
  describedBy?: string;
  placeholder?: string;
  /** 必填欄位：輸入框帶 `aria-required`。 */
  required?: boolean;
}

interface ComboboxOption {
  key: string;
  label: string;
  node: React.ReactNode;
}

/** ARIA combobox＋listbox：輸入後 debounce 查詢；上下鍵移動、Enter 選取、Esc 關閉。 */
function Combobox({
  id,
  value,
  label,
  onChange,
  search,
  disabled,
  invalid,
  describedBy,
  placeholder,
  required,
}: Pick<
  PickerProps,
  "id" | "value" | "label" | "onChange" | "disabled" | "invalid" | "describedBy" | "placeholder" | "required"
> & {
  search: (text: string) => Promise<ComboboxOption[] | null>;
}) {
  const generated = React.useId();
  const baseId = id ?? generated;
  const listId = `${baseId}-listbox`;
  const [text, setText] = React.useState("");
  const [open, setOpen] = React.useState(false);
  const [options, setOptions] = React.useState<ComboboxOption[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  const [active, setActive] = React.useState(-1);
  const requestRef = React.useRef(0);
  const searchRef = React.useRef(search);
  React.useEffect(() => {
    searchRef.current = search;
  });

  // 開啟時（或輸入變了）debounce 後查詢；用序號丟掉過期的回應。
  React.useEffect(() => {
    if (!open || disabled) return;
    const request = ++requestRef.current;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 輸入變更後先標示載入中
    setLoading(true);
    const timer = setTimeout(() => {
      searchRef.current(text).then((result) => {
        if (request !== requestRef.current) return;
        setLoading(false);
        setFailed(result === null);
        setOptions(result ?? []);
        setActive(-1);
      });
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text, open, disabled]);

  function select(option: ComboboxOption) {
    onChange(option.key, option.label);
    setText("");
    setOpen(false);
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!open) {
        setOpen(true);
        return;
      }
      if (options.length === 0) return;
      const step = event.key === "ArrowDown" ? 1 : -1;
      setActive((current) => (current + step + options.length) % options.length);
    } else if (event.key === "Enter") {
      // 開啟中一律攔下 Enter，避免誤送出表單。
      if (open) {
        event.preventDefault();
        const option = options[active];
        if (option) select(option);
      }
    } else if (event.key === "Escape" && open) {
      event.preventDefault();
      setOpen(false);
    }
  }

  if (value) {
    return (
      <div className="flex items-center gap-2">
        {/* 唯讀輸入框：可聚焦、可被 <label htmlFor> 標示，螢幕閱讀器讀得到目前選取的值。 */}
        <input
          id={baseId}
          readOnly
          className="field-input flex-1"
          value={label || value}
          aria-required={required || undefined}
          aria-invalid={invalid || undefined}
          aria-describedby={describedBy}
        />
        {disabled ? null : (
          <button
            type="button"
            className="text-ink-2 underline"
            aria-label={`清除${label ? `「${label}」` : ""}`}
            onClick={() => onChange("", "")}
          >
            清除
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="relative">
      <input
        id={baseId}
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={active >= 0 ? `${baseId}-opt-${active}` : undefined}
        aria-invalid={invalid || undefined}
        aria-required={required || undefined}
        aria-describedby={describedBy}
        autoComplete="off"
        className="field-input"
        disabled={disabled}
        placeholder={placeholder}
        value={text}
        onChange={(event) => {
          setText(event.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={onKeyDown}
      />
      {open ? (
        <ul
          id={listId}
          role="listbox"
          className="absolute z-20 mt-1 max-h-60 w-full overflow-y-auto rounded-[var(--radius)] border border-rule bg-paper py-1 shadow-md"
        >
          {options.map((option, index) => (
            <li
              key={option.key}
              id={`${baseId}-opt-${index}`}
              role="option"
              aria-selected={index === active}
              className={cn("cursor-pointer px-3 py-1.5", index === active ? "bg-copy4" : "hover:bg-copy4")}
              // mousedown 先於 blur，用它選取才不會因為輸入框失焦而先關閉。
              onMouseDown={(event) => {
                event.preventDefault();
                select(option);
              }}
            >
              {option.node}
            </li>
          ))}
          {options.length === 0 ? (
            <li role="presentation" className="px-3 py-1.5 text-ink-3">
              {loading ? "搜尋中…" : failed ? "無法載入選項" : "沒有符合的資料"}
            </li>
          ) : null}
        </ul>
      ) : null}
    </div>
  );
}

function userOption(user: RuntimeDirectoryUser): ComboboxOption {
  return {
    key: user.id,
    label: user.name,
    node: (
      <>
        {user.name}・<span className="data">{user.employee_no}</span>
        {user.department ? `・${user.department.name}` : ""}
      </>
    ),
  };
}

/** 使用者選擇器：打名錄 API（只回 name、employee_no、部門）。 */
export function UserPicker({ code, clientOptions, ...props }: PickerProps) {
  const env = useRuntimeEnvironment();
  const search = React.useCallback(
    async (text: string) => {
      const result = await searchDirectoryUsers(code, env, { q: text, limit: 20 }, clientOptions);
      return result.ok ? result.data.map(userOption) : null;
    },
    [code, env, clientOptions],
  );
  return <Combobox {...props} search={search} placeholder={props.placeholder ?? "輸入姓名或員編搜尋"} />;
}

export function referenceLabel(record: RuntimeRecord, titleField: string | null): string {
  const title = titleField ? record.values[titleField] : null;
  return title !== null && title !== undefined && title !== "" ? String(title) : record.id.slice(0, 8);
}

/** reference 選擇器：打被參照實體的列表 API（`q` 只搜 title_field）；沒有 read 權限時停用。 */
export function ReferencePicker({
  manifest,
  refEntity,
  code,
  clientOptions,
  ...props
}: PickerProps & { manifest: RuntimeManifest; refEntity: string }) {
  const env = useRuntimeEnvironment();
  const entity = findEntity(manifest, refEntity);
  const canRead = entity?.actions.includes("read") === true;
  const titleField = entity?.title_field ?? null;
  const search = React.useCallback(
    async (text: string) => {
      // 被參照實體沒有 title_field 時後端不接受 q（422），只列第一頁。
      const query = titleField ? { q: text, page_size: 20 } : { page_size: 20 };
      const result = await listRecords(code, env, refEntity, query, clientOptions);
      if (!result.ok) return null;
      return result.data.items.map((record) => {
        const label = referenceLabel(record, titleField);
        return { key: record.id, label, node: <>{label}</> };
      });
    },
    [code, env, refEntity, titleField, clientOptions],
  );
  if (!canRead) {
    return (
      <input
        id={props.id}
        className="field-input"
        disabled
        value=""
        placeholder="沒有權限選擇"
        aria-required={props.required || undefined}
        aria-describedby={props.describedBy}
      />
    );
  }
  return <Combobox {...props} search={search} placeholder={props.placeholder ?? "輸入關鍵字搜尋"} />;
}

/** 部門 select：全部部門，依階層用全形空白縮排。 */
export function DepartmentSelect({
  code,
  id,
  value,
  onChange,
  clientOptions,
  disabled,
  invalid,
  required,
  describedBy,
  emptyLabel = "（不指定）",
}: {
  code: string;
  id?: string;
  value: string;
  onChange: (value: string) => void;
  clientOptions?: ApiClientOptions;
  disabled?: boolean;
  invalid?: boolean;
  required?: boolean;
  describedBy?: string;
  emptyLabel?: string;
}) {
  const env = useRuntimeEnvironment();
  const departments = useLoader(() => listDirectoryDepartments(code, env, clientOptions), [code, env]);
  const list = departments.state.status === "ready" ? departments.state.data : [];
  return (
    <Select
      id={id}
      value={value}
      disabled={disabled}
      aria-invalid={invalid || undefined}
      aria-required={required || undefined}
      aria-describedby={describedBy}
      onChange={(event) => onChange(event.target.value)}
    >
      <option value="">{emptyLabel}</option>
      {list.map((department) => (
        <option key={department.id} value={department.id}>
          {`${"　".repeat(department.depth)}${department.name}`}
        </option>
      ))}
    </Select>
  );
}
