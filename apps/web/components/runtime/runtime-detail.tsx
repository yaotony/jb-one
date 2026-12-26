"use client";

import type { Dsl, RuntimeEntity, RuntimeHistoryEntry, RuntimeManifest, RuntimeRecord } from "@jb-one/shared-types";
import Link from "next/link";
import { useRouter } from "next/navigation";
import * as React from "react";

import { ConfirmBar, FailureNotice } from "@/components/admin/form-bits";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiClientOptions, ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { deleteRecord, getRecord, getRecordHistory } from "@/lib/runtime-api";

import { findEntity, resolveField } from "./entity-fields";
import { FieldValue, formatDateTime } from "./field-format";
import { afterDeleteHref, canDeleteRecord, editHref } from "./navigation";
import { PageHeading } from "./page-heading";
import { referenceLabel } from "./pickers";

const ACTION_LABELS: Record<string, string> = {
  create: "建立",
  update: "修改",
  delete: "刪除",
};

/** 異動紀錄的動作名稱：CRUD 用固定標籤；其他（#84 的 transition）找實體的 transition 名稱，找不到就依狀態變化顯示。 */
export function historyActionLabel(entry: RuntimeHistoryEntry, entity: RuntimeEntity): string {
  const fixed = ACTION_LABELS[entry.action];
  if (fixed) return fixed;
  const transitionCode = entry.action.startsWith("transition:") ? entry.action.slice("transition:".length) : entry.action;
  const transition = entity.transitions.find((item) => item.code === transitionCode);
  if (transition) return transition.name;
  if (entry.from_state !== entry.to_state) return "狀態變更";
  return entry.action;
}

/** detail 頁：欄位區塊、編輯／刪除、異動紀錄時間軸。 */
export function RuntimeDetailPage({
  code,
  manifest,
  page,
  recordId,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: Dsl.DetailPage;
  recordId: string;
  clientOptions?: ApiClientOptions;
}) {
  const entity = findEntity(manifest, page.entity);
  const record = useLoader(
    () => getRecord(code, page.entity, recordId, clientOptions),
    [code, page.entity, recordId],
  );
  if (!entity) {
    return (
      <>
        <PageHeading title={page.title} />
        <ErrorState title="找不到這個資料類型">請聯絡應用負責人確認應用設定。</ErrorState>
      </>
    );
  }
  if (record.state.status === "loading") return <LoadingState label="正在載入資料…" />;
  if (record.state.status === "error") {
    const notFound = record.state.result.kind === "http" && record.state.result.status === 404;
    return (
      <>
        <PageHeading title={page.title} />
        <ErrorState title={notFound ? "找不到這筆資料" : "無法載入資料"}>
          {describeFailure(record.state.result)}
        </ErrorState>
      </>
    );
  }
  return (
    <DetailBody
      code={code}
      manifest={manifest}
      page={page}
      entity={entity}
      record={record.state.data}
      clientOptions={clientOptions}
    />
  );
}

function DetailBody({
  code,
  manifest,
  page,
  entity,
  record,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: Dsl.DetailPage;
  entity: RuntimeEntity;
  record: RuntimeRecord;
  clientOptions?: ApiClientOptions;
}) {
  const router = useRouter();
  const [confirming, setConfirming] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Extract<ApiResult<unknown>, { ok: false }> | null>(null);

  const edit = editHref(manifest, code, entity.code, record);
  const title = entity.title_field ? referenceLabel(record, entity.title_field) : page.title;
  const stateField = record.values.state !== undefined && record.values.state !== null ? resolveField(entity, "state") : null;

  async function runDelete() {
    setBusy(true);
    setFailure(null);
    const result = await deleteRecord(code, entity.code, record.id, clientOptions);
    setBusy(false);
    setConfirming(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    router.push(afterDeleteHref(manifest, code, entity.code));
  }

  return (
    <>
      <PageHeading
        caption={page.title}
        title={
          <span className="flex flex-wrap items-center gap-2">
            {title}
            {stateField ? (
              <span className="text-[14px] font-normal">
                <FieldValue field={stateField} value={record.values.state} entity={entity} />
              </span>
            ) : null}
          </span>
        }
        actions={
          <>
            {edit ? (
              <Button asChild variant="secondary">
                <Link href={edit}>編輯</Link>
              </Button>
            ) : null}
            {canDeleteRecord(record) ? (
              <Button variant="danger" onClick={() => setConfirming(true)}>
                刪除
              </Button>
            ) : null}
          </>
        }
      />

      {confirming ? (
        <ConfirmBar
          title={`確定要刪除「${title}」？`}
          confirmLabel="確定刪除"
          busy={busy}
          onConfirm={runDelete}
          onCancel={() => setConfirming(false)}
        >
          刪除後無法在畫面上復原。
        </ConfirmBar>
      ) : null}
      {failure ? (
        <div className="mb-3">
          <FailureNotice result={failure} />
        </div>
      ) : null}

      {page.sections.map((section, index) => (
        <section
          key={index}
          aria-label={section.title ?? "資料"}
          className="mb-5 border-b border-dashed border-rule pb-4"
        >
          {section.title ? <h2 className="mb-2 text-[14px] font-bold">{section.title}</h2> : null}
          <dl className="grid grid-cols-[minmax(120px,200px)_1fr] gap-x-4 gap-y-2 max-tablet:grid-cols-1">
            {section.fields.map((fieldCode) => {
              const field = resolveField(entity, fieldCode);
              return (
                <React.Fragment key={fieldCode}>
                  <dt className="text-[12.5px] text-ink-2">{field.name}</dt>
                  <dd className="min-w-0 whitespace-pre-wrap break-words">
                    <FieldValue
                      field={field}
                      value={record.values[fieldCode]}
                      display={record.display[fieldCode]}
                      entity={entity}
                    />
                  </dd>
                </React.Fragment>
              );
            })}
          </dl>
        </section>
      ))}

      {page.show_history ? (
        <HistoryTimeline code={code} entity={entity} recordId={record.id} clientOptions={clientOptions} />
      ) : null}
    </>
  );
}

function HistoryTimeline({
  code,
  entity,
  recordId,
  clientOptions,
}: {
  code: string;
  entity: RuntimeEntity;
  recordId: string;
  clientOptions?: ApiClientOptions;
}) {
  const history = useLoader(() => getRecordHistory(code, entity.code, recordId, clientOptions), [code, entity.code, recordId]);
  const state = history.state;
  return (
    <section aria-label="異動紀錄">
      <h2 className="mb-2 text-[17px] font-bold">異動紀錄</h2>
      {state.status === "loading" ? <LoadingState label="正在載入異動紀錄…" /> : null}
      {state.status === "error" ? (
        <ErrorState title="無法載入異動紀錄">{describeFailure(state.result)}</ErrorState>
      ) : null}
      {state.status === "ready" ? (
        state.data.length === 0 ? (
          <p className="text-ink-3">尚無異動紀錄</p>
        ) : (
          <ol className="m-0 list-none p-0">
            {state.data.map((entry) => (
              <li key={entry.id} className="border-b border-dashed border-rule py-3 last:border-b-0">
                <p>
                  <span className="font-bold">{entry.actor?.name ?? "系統"}</span>
                  <span className="data mx-2 text-ink-2">{formatDateTime(entry.created_at)}</span>
                  <span>{historyActionLabel(entry, entity)}</span>
                </p>
                {entry.changes.length > 0 ? (
                  <ul className="mt-1 list-none p-0 text-ink-2">
                    {entry.changes.map((change) => {
                      const field = resolveField(entity, change.field);
                      return (
                        <li key={change.field}>
                          {field.name}：
                          <FieldValue field={field} value={change.from} display={change.from_display} entity={entity} />
                          {" → "}
                          <FieldValue field={field} value={change.to} display={change.to_display} entity={entity} />
                        </li>
                      );
                    })}
                  </ul>
                ) : null}
                {entry.comment ? <p className="mt-1 text-ink-3">{entry.comment}</p> : null}
              </li>
            ))}
          </ol>
        )
      ) : null}
    </section>
  );
}
