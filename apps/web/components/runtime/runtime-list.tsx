"use client";

import { useRuntimeEnvironment } from "./runtime-environment";
import type {
  Dsl,
  RuntimeListFilterRange,
  RuntimeListQuery,
  RuntimeManifest,
  RuntimeRecord,
} from "@jb-one/shared-types";
import Link from "next/link";
import { useRouter } from "next/navigation";
import * as React from "react";

import { ConfirmBar, FailureNotice, Select } from "@/components/admin/form-bits";
import { RowActions, Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiClientOptions } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { deleteRecord, listRecords } from "@/lib/runtime-api";

import { entityStates, findEntity, resolveField, type FieldInfo } from "./entity-fields";
import { FieldValue, isNumericField } from "./field-format";
import { canDeleteRecord, createHref, editHref, rowHref } from "./navigation";
import { PageHeading } from "./page-heading";
import { DepartmentSelect, ReferencePicker, referenceLabel, UserPicker } from "./pickers";

type Filters = NonNullable<RuntimeListQuery["filters"]>;

export function recordTitle(record: RuntimeRecord, titleField: string | null): string {
  return referenceLabel(record, titleField);
}

/** 輸入框：Enter 或離開欄位時才送出變更（避免每打一個字就重新載入）。 */
function CommitInput({
  value,
  onCommit,
  ...props
}: { value: string; onCommit: (value: string) => void } & Omit<
  React.ComponentProps<"input">,
  "value" | "onChange" | "onBlur" | "onKeyDown"
>) {
  const [text, setText] = React.useState(value);
  const committed = React.useRef(value);
  function commit() {
    if (text === committed.current) return;
    committed.current = text;
    onCommit(text);
  }
  return (
    <Input
      {...props}
      value={text}
      onChange={(event) => setText(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          commit();
        }
      }}
    />
  );
}

/** datetime-local（無時區）→ 帶 offset 的 ISO；無法解析時原樣送出，讓伺服器回 422。 */
function toIso(local: string): string {
  const date = new Date(local);
  return Number.isNaN(date.getTime()) ? local : date.toISOString();
}

function FilterControl({
  code,
  manifest,
  field,
  entityCode,
  filters,
  onChange,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  field: FieldInfo;
  entityCode: string;
  filters: Filters;
  onChange: (next: Filters) => void;
  clientOptions?: ApiClientOptions;
}) {
  const entity = findEntity(manifest, entityCode);
  const [label, setLabel] = React.useState("");
  const id = `filter-${field.code}`;
  const current = filters[field.code];
  const single = Array.isArray(current) ? (current[0] ?? "") : "";
  const range: RuntimeListFilterRange = Array.isArray(current) || !current ? {} : current;

  function setSingle(value: string) {
    const next = { ...filters };
    if (value) next[field.code] = [value];
    else delete next[field.code];
    onChange(next);
  }
  function setRange(op: keyof RuntimeListFilterRange, value: string) {
    const merged = { ...range, [op]: value };
    if (!value) delete merged[op];
    const next = { ...filters };
    if (Object.keys(merged).length > 0) next[field.code] = merged;
    else delete next[field.code];
    onChange(next);
  }

  let control: React.ReactNode;
  switch (field.type) {
    case "enum":
    case "state":
    case "boolean": {
      const options =
        field.type === "enum"
          ? (field.options ?? [])
          : field.type === "state"
            ? (entity ? entityStates(entity) : []).map((state) => ({ value: state.code, label: state.name }))
            : [
                { value: "true", label: "是" },
                { value: "false", label: "否" },
              ];
      control = (
        <Select id={id} value={single} onChange={(event) => setSingle(event.target.value)}>
          <option value="">全部</option>
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </Select>
      );
      break;
    }
    case "user":
      control = (
        <UserPicker
          code={code}
          id={id}
          value={single}
          label={label}
          clientOptions={clientOptions}
          onChange={(value, text) => {
            setLabel(text);
            setSingle(value);
          }}
        />
      );
      break;
    case "department":
      control = (
        <DepartmentSelect
          code={code}
          id={id}
          value={single}
          emptyLabel="全部"
          clientOptions={clientOptions}
          onChange={setSingle}
        />
      );
      break;
    case "reference":
      control = field.refEntity ? (
        <ReferencePicker
          code={code}
          id={id}
          manifest={manifest}
          refEntity={field.refEntity}
          value={single}
          label={label}
          clientOptions={clientOptions}
          onChange={(value, text) => {
            setLabel(text);
            setSingle(value);
          }}
        />
      ) : null;
      break;
    case "date":
    case "datetime":
    case "integer":
    case "decimal": {
      const type =
        field.type === "date" ? "date" : field.type === "datetime" ? "datetime-local" : "number";
      const convert = field.type === "datetime" ? toIso : (value: string) => value;
      control = (
        <div className="flex items-center gap-1">
          <CommitInput
            id={id}
            type={type}
            aria-label={`${field.name}（起）`}
            value=""
            onCommit={(value) => setRange("gte", value ? convert(value) : "")}
          />
          <span aria-hidden="true">～</span>
          <CommitInput
            type={type}
            aria-label={`${field.name}（迄）`}
            value=""
            onCommit={(value) => setRange("lte", value ? convert(value) : "")}
          />
        </div>
      );
      break;
    }
    default:
      control = (
        <CommitInput
          id={id}
          value={range.contains ?? ""}
          onCommit={(value) => setRange("contains", value)}
        />
      );
  }
  return (
    <div className="min-w-[160px]">
      <Label htmlFor={id}>{field.name}</Label>
      {control}
    </div>
  );
}

/** list 頁：篩選列、搜尋、表格、列操作、分頁。 */
export function RuntimeListPage({
  code,
  manifest,
  page,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: Dsl.ListPage;
  clientOptions?: ApiClientOptions;
}) {
  const env = useRuntimeEnvironment();
  const router = useRouter();
  const entity = findEntity(manifest, page.entity);
  const [filters, setFilters] = React.useState<Filters>({});
  const [q, setQ] = React.useState("");
  const [appliedQ, setAppliedQ] = React.useState("");
  const [pageNo, setPageNo] = React.useState(1);
  const [confirm, setConfirm] = React.useState<RuntimeRecord | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Parameters<typeof FailureNotice>[0]["result"] | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  const query: RuntimeListQuery = {
    list_page: page.code,
    q: appliedQ,
    page: pageNo,
    filters,
  };
  const records = useLoader(
    () => listRecords(code, env, page.entity, query, clientOptions),
    [code, env, page.code, appliedQ, pageNo, JSON.stringify(filters)],
  );

  if (!entity) {
    return (
      <>
        <PageHeading title={page.title} />
        <ErrorState title="找不到這個資料類型">請聯絡應用負責人確認應用設定。</ErrorState>
      </>
    );
  }

  const columns = page.columns.map((column) => resolveField(entity, column));
  const newHref = createHref(manifest, code, env, entity);

  function changeFilters(next: Filters) {
    setFilters(next);
    setPageNo(1);
  }

  function onSearch(event: React.FormEvent) {
    event.preventDefault();
    setAppliedQ(q.trim());
    setPageNo(1);
  }

  async function runDelete() {
    if (!confirm) return;
    setBusy(true);
    setFailure(null);
    const result = await deleteRecord(code, env, page.entity, confirm.id, clientOptions);
    setBusy(false);
    const title = recordTitle(confirm, entity?.title_field ?? null);
    setConfirm(null);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setNotice(`已刪除「${title}」`);
    records.reload();
  }

  const state = records.state;
  const total = state.status === "ready" ? state.data.meta.total : 0;
  const pageSize = state.status === "ready" ? state.data.meta.page_size : (page.page_size ?? 20);
  const pageCount = Math.max(1, Math.ceil(total / pageSize));

  return (
    <>
      <PageHeading
        title={page.title}
        actions={
          newHref ? (
            <Button asChild>
              <Link href={newHref}>新增</Link>
            </Button>
          ) : null
        }
      />

      {(page.search_fields?.length ?? 0) > 0 || (page.filters?.length ?? 0) > 0 ? (
        <div className="mb-3 flex flex-wrap items-end gap-3">
          {(page.search_fields?.length ?? 0) > 0 ? (
            <form role="search" aria-label="搜尋" onSubmit={onSearch} className="min-w-[220px]">
              <Label htmlFor="runtime-search">搜尋</Label>
              <Input
                id="runtime-search"
                type="search"
                value={q}
                maxLength={200}
                placeholder="輸入關鍵字，按 Enter 搜尋"
                onChange={(event) => setQ(event.target.value)}
              />
            </form>
          ) : null}
          {(page.filters ?? []).map((filterCode) => (
            <FilterControl
              key={filterCode}
              code={code}
              manifest={manifest}
              field={resolveField(entity, filterCode)}
              entityCode={page.entity}
              filters={filters}
              onChange={changeFilters}
              clientOptions={clientOptions}
            />
          ))}
        </div>
      ) : null}

      {notice ? (
        <p role="status" className="mb-3 text-ok">
          {notice}
        </p>
      ) : null}
      {failure ? (
        <div className="mb-3">
          <FailureNotice result={failure} />
        </div>
      ) : null}
      {confirm ? (
        <ConfirmBar
          title={`確定要刪除「${recordTitle(confirm, entity.title_field)}」？`}
          confirmLabel="確定刪除"
          busy={busy}
          onConfirm={runDelete}
          onCancel={() => setConfirm(null)}
        >
          刪除後無法在畫面上復原。
        </ConfirmBar>
      ) : null}

      {state.status === "loading" ? <LoadingState label="正在載入資料…" /> : null}
      {state.status === "error" ? (
        <ErrorState title={state.result.kind === "http" && state.result.status === 403 ? "你沒有檢視這類資料的權限" : "無法載入資料"}>
          {describeFailure(state.result)}
        </ErrorState>
      ) : null}
      {state.status === "ready" ? (
        state.data.items.length === 0 ? (
          <EmptyState title="目前沒有資料" />
        ) : (
          <Table aria-label={page.title}>
            <thead>
              <tr>
                {columns.map((column) => (
                  <Th key={column.code} numeric={isNumericField(column)}>
                    {column.name}
                  </Th>
                ))}
                <Th>
                  <span className="sr-only">操作</span>
                </Th>
              </tr>
            </thead>
            <tbody>
              {state.data.items.map((record) => {
                const href = rowHref(manifest, code, env, page.entity, record.id);
                const edit = editHref(manifest, code, env, page.entity, record);
                return (
                  <Tr
                    key={record.id}
                    className={href ? "cursor-pointer" : undefined}
                    onClick={href ? () => router.push(href) : undefined}
                  >
                    {columns.map((column) => (
                      <Td key={column.code} numeric={isNumericField(column)}>
                        <FieldValue
                          field={column}
                          value={record.values[column.code]}
                          display={record.display[column.code]}
                          entity={entity}
                        />
                      </Td>
                    ))}
                    <Td>
                      <RowActions onClick={(event) => event.stopPropagation()}>
                        {href ? (
                          <Button asChild variant="text">
                            <Link href={href}>檢視</Link>
                          </Button>
                        ) : null}
                        {edit ? (
                          <Button asChild variant="text">
                            <Link href={edit}>編輯</Link>
                          </Button>
                        ) : null}
                        {canDeleteRecord(record) ? (
                          <Button variant="text" onClick={() => setConfirm(record)}>
                            刪除
                          </Button>
                        ) : null}
                      </RowActions>
                    </Td>
                  </Tr>
                );
              })}
            </tbody>
          </Table>
        )
      ) : null}

      {state.status === "ready" ? (
        <div className="mt-3 flex items-center justify-between gap-3">
          <p className="text-ink-2">
            共 <span className="data">{total}</span> 筆・第 <span className="data">{pageNo}</span>／
            <span className="data">{pageCount}</span> 頁
          </p>
          <div className="flex gap-2">
            <Button variant="secondary" disabled={pageNo <= 1} onClick={() => setPageNo(pageNo - 1)}>
              上一頁
            </Button>
            <Button variant="secondary" disabled={pageNo >= pageCount} onClick={() => setPageNo(pageNo + 1)}>
              下一頁
            </Button>
          </div>
        </div>
      ) : null}
    </>
  );
}
