"use client";

import { useRuntimeEnvironment } from "./runtime-environment";
import type {
  Dsl,
  RuntimeEntity,
  RuntimeFieldError,
  RuntimeManifest,
  RuntimeRecord,
} from "@jb-one/shared-types";
import Link from "next/link";
import { useRouter } from "next/navigation";
import * as React from "react";

import { FailureNotice } from "@/components/admin/form-bits";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/field";
import { ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiClientOptions, ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { createRecord, getRecord, updateRecord, type RecordBody } from "@/lib/runtime-api";

import { findEntity, resolveField, type FieldInfo } from "./entity-fields";
import { FieldControl, fromRecordValue, toBodyValue, type UiValue } from "./field-control";
import { afterDeleteHref, afterSaveHref } from "./navigation";
import { PageHeading } from "./page-heading";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

function defaultValue(field: FieldInfo): UiValue {
  const literal = field.default && "literal" in field.default ? field.default.literal : undefined;
  if (field.type === "boolean") return literal === true;
  return literal === undefined ? "" : String(literal);
}

const CONTEXT_HINTS: Record<Dsl.ContextSource, string> = {
  current_user: "留空時自動帶入你自己",
  current_user_department: "留空時自動帶入你的部門",
  now: "留空時自動帶入目前時間",
  today: "留空時自動帶入今天",
};

function isFieldError(value: unknown): value is RuntimeFieldError {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as RuntimeFieldError).field === "string" &&
    typeof (value as RuntimeFieldError).message === "string"
  );
}

/** form 頁：沒有 recordId 是新增，有是編輯（先載入記錄）。 */
export function RuntimeFormPage({
  code,
  manifest,
  page,
  recordId,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: Dsl.FormPage;
  recordId?: string;
  clientOptions?: ApiClientOptions;
}) {
  const entity = findEntity(manifest, page.entity);
  if (!entity) {
    return (
      <>
        <PageHeading title={page.title} />
        <ErrorState title="找不到這個資料類型">請聯絡應用負責人確認應用設定。</ErrorState>
      </>
    );
  }
  if (recordId) {
    return (
      <EditLoader
        code={code}
        manifest={manifest}
        page={page}
        entity={entity}
        recordId={recordId}
        clientOptions={clientOptions}
      />
    );
  }
  if (!entity.actions.includes("create")) {
    return (
      <>
        <PageHeading title={page.title} />
        <ErrorState title="你沒有新增這類資料的權限">請聯絡應用負責人指派應用角色。</ErrorState>
      </>
    );
  }
  return <FormBody code={code} manifest={manifest} page={page} entity={entity} clientOptions={clientOptions} />;
}

function EditLoader({
  code,
  manifest,
  page,
  entity,
  recordId,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: Dsl.FormPage;
  entity: RuntimeEntity;
  recordId: string;
  clientOptions?: ApiClientOptions;
}) {
  const env = useRuntimeEnvironment();
  const loader = useLoader(() => getRecord(code, env, entity.code, recordId, clientOptions), [code, env, entity.code, recordId]);
  const state = loader.state;
  if (state.status === "loading") return <LoadingState label="正在載入資料…" />;
  if (state.status === "error") {
    const notFound = state.result.kind === "http" && state.result.status === 404;
    return (
      <>
        <PageHeading title={page.title} />
        <ErrorState title={notFound ? "找不到這筆資料" : "無法載入資料"}>{describeFailure(state.result)}</ErrorState>
      </>
    );
  }
  if (!state.data.actions.includes("update")) {
    return (
      <>
        <PageHeading title={page.title} />
        <ErrorState title="你沒有編輯這筆資料的權限">這筆資料可能已進入簽核流程，或不在你可修改的範圍內。</ErrorState>
      </>
    );
  }
  return (
    <FormBody
      key={state.data.id}
      code={code}
      manifest={manifest}
      page={page}
      entity={entity}
      record={state.data}
      clientOptions={clientOptions}
    />
  );
}

function FormBody({
  code,
  manifest,
  page,
  entity,
  record,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: Dsl.FormPage;
  entity: RuntimeEntity;
  record?: RuntimeRecord;
  clientOptions?: ApiClientOptions;
}) {
  const env = useRuntimeEnvironment();
  const router = useRouter();
  const sections = page.sections.map((section) => ({
    title: section.title,
    // 系統欄位由伺服器管理，不放進表單。
    fields: section.fields.map((fieldCode) => resolveField(entity, fieldCode)).filter((field) => !field.system),
  }));
  const allFields = sections.flatMap((section) => section.fields);

  const [initial] = React.useState<Record<string, UiValue>>(() =>
    Object.fromEntries(
      allFields.map((field) => [
        field.code,
        record ? fromRecordValue(field, record.values[field.code]) : defaultValue(field),
      ]),
    ),
  );
  const [values, setValues] = React.useState<Record<string, UiValue>>(initial);
  const [labels, setLabels] = React.useState<Record<string, string>>(() =>
    Object.fromEntries(
      allFields.map((field) => [field.code, record?.display[field.code] ?? ""]),
    ),
  );
  const [submitting, setSubmitting] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);

  const fieldErrors: Record<string, string[]> = {};
  const unplaced: RuntimeFieldError[] = [];
  if (failure?.kind === "http" && failure.status === 422) {
    for (const detail of failure.error.details.filter(isFieldError)) {
      if (allFields.some((field) => field.code === detail.field)) {
        (fieldErrors[detail.field] ??= []).push(detail.message);
      } else {
        unplaced.push(detail);
      }
    }
  }
  const showGenericFailure = failure !== null && !(failure.kind === "http" && failure.status === 422);

  function setValue(fieldCode: string, value: UiValue) {
    setValues((current) => ({ ...current, [fieldCode]: value }));
  }

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    const body: RecordBody = {};
    for (const field of allFields) {
      const ui = values[field.code] ?? "";
      if (record) {
        if (ui !== initial[field.code]) body[field.code] = toBodyValue(field, ui);
      } else if (typeof ui === "boolean" || ui !== "") {
        body[field.code] = toBodyValue(field, ui);
      }
    }
    if (record && Object.keys(body).length === 0) {
      router.push(afterSaveHref(manifest, code, env, entity.code, record.id));
      return;
    }
    setSubmitting(true);
    setFailure(null);
    const result = record
      ? await updateRecord(code, env, entity.code, record.id, body, clientOptions)
      : await createRecord(code, env, entity.code, body, clientOptions);
    setSubmitting(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    router.push(afterSaveHref(manifest, code, env, entity.code, result.data.id));
  }

  const user = manifest.user;
  return (
    <>
      <PageHeading title={page.title} />
      <form noValidate onSubmit={onSubmit} className="max-w-[720px]" aria-label={page.title}>
        {record ? null : (
          <p className="mb-4 rounded-[var(--radius)] bg-copy4 px-3 py-2 text-ink-2">
            申請人：{user.name}・申請部門：{user.department?.name ?? "—"}・建立時間：送出時自動記錄
          </p>
        )}

        {showGenericFailure && failure ? (
          <div className="mb-4">
            <FailureNotice result={failure} />
          </div>
        ) : null}
        {unplaced.length > 0 ? (
          <div role="alert" className="mb-4 rounded-[var(--radius)] border border-stamp/60 bg-bad-bg p-3">
            <p className="font-bold text-bad">有欄位未通過驗證，請修正後再送出</p>
            <ul className="mt-1">
              {unplaced.map((detail, index) => (
                <li key={`${detail.field}-${index}`}>
                  {resolveField(entity, detail.field).name}：{detail.message}
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {sections.map((section, index) => (
          <fieldset key={index} className="mb-5 min-w-0 border-0 p-0">
            {section.title ? <legend className="mb-2 text-[14px] font-bold">{section.title}</legend> : null}
            <div className="grid gap-4">
              {section.fields.map((field) => {
                const id = `field-${field.code}`;
                const errors = fieldErrors[field.code] ?? [];
                const contextHint =
                  !record && field.default && "from" in field.default ? CONTEXT_HINTS[field.default.from] : undefined;
                const describedBy =
                  [contextHint ? `${id}-hint` : null, errors.length > 0 ? `${id}-error` : null]
                    .filter(Boolean)
                    .join(" ") || undefined;
                return (
                  <div key={field.code}>
                    <Label htmlFor={id}>
                      {field.name}
                      {field.required ? <span aria-hidden="true"> *</span> : null}
                    </Label>
                    <FieldControl
                      field={field}
                      id={id}
                      value={values[field.code] ?? ""}
                      label={labels[field.code] ?? ""}
                      code={code}
                      manifest={manifest}
                      invalid={errors.length > 0}
                      describedBy={describedBy}
                      clientOptions={clientOptions}
                      onChange={(next, nextLabel) => {
                        setValue(field.code, next);
                        if (nextLabel !== undefined) setLabels((current) => ({ ...current, [field.code]: nextLabel }));
                      }}
                    />
                    {contextHint ? (
                      <p id={`${id}-hint`} className="mt-1 text-[12.5px] text-ink-3">
                        {contextHint}
                      </p>
                    ) : null}
                    {errors.length > 0 ? (
                      <p id={`${id}-error`} className="mt-1 text-bad">
                        {errors.join("；")}
                      </p>
                    ) : null}
                  </div>
                );
              })}
            </div>
          </fieldset>
        ))}

        <div className="flex gap-2 border-t border-dashed border-rule pt-4">
          <Button type="submit" disabled={submitting}>
            {record ? "儲存" : "送出"}
          </Button>
          <Button asChild variant="secondary">
            <Link href={record ? afterSaveHref(manifest, code, env, entity.code, record.id) : afterDeleteHref(manifest, code, env, entity.code)}>
              取消
            </Link>
          </Button>
        </div>
      </form>
    </>
  );
}
