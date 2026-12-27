"use client";

import { useRuntimeEnvironment } from "./runtime-environment";
import type { Dsl, RuntimeApprovalView, RuntimeEntity, RuntimeHistoryEntry, RuntimeManifest, RuntimeRecord } from "@jb-one/shared-types";
import Link from "next/link";
import { useRouter } from "next/navigation";
import * as React from "react";

import { ConfirmBar, FailureNotice } from "@/components/admin/form-bits";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiClientOptions, ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { deleteRecord, getApprovals, getRecord, getRecordHistory } from "@/lib/runtime-api";

import { findEntity, resolveField } from "./entity-fields";
import { FieldValue, formatDateTime } from "./field-format";
import { afterDeleteHref, canDeleteRecord, editHref } from "./navigation";
import { PageHeading } from "./page-heading";
import { referenceLabel } from "./pickers";
import {
  ApprovalActionButtons,
  ApprovalChain,
  ApprovalDialog,
  ApprovalLoadError,
  useApprovalActions,
} from "./runtime-approvals";

const ACTION_LABELS: Record<string, string> = {
  create: "建立",
  update: "修改",
  delete: "刪除",
};

/** 異動紀錄的動作名稱：CRUD 用固定標籤；其他（#84 的 transition）找實體的 transition 名稱，找不到就依狀態變化顯示。 */
export function historyActionLabel(entry: RuntimeHistoryEntry, entity: RuntimeEntity): string {
  const fixed = ACTION_LABELS[entry.action];
  if (fixed) return fixed;
  if (entry.action === "transition") return entry.transition?.name ?? "狀態變更";
  if (entry.action === "submit") return entry.transition ? `送出簽核（${entry.transition.name}）` : "送出簽核";
  if (entry.action === "approve") return entry.step ? `核准（${entry.step.name}）` : "核准";
  if (entry.action === "reject") return entry.step ? `退回（${entry.step.name}）` : "退回";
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
  const env = useRuntimeEnvironment();
  const entity = findEntity(manifest, page.entity);
  const record = useLoader(
    () => getRecord(code, env, page.entity, recordId, clientOptions),
    [code, env, page.entity, recordId],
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
      onReload={record.reload}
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
  onReload,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: Dsl.DetailPage;
  entity: RuntimeEntity;
  record: RuntimeRecord;
  onReload: () => void;
  clientOptions?: ApiClientOptions;
}) {
  const env = useRuntimeEnvironment();
  const router = useRouter();
  const hasApprovalFlow = entity.initial_state !== null;
  const [changes, setChanges] = React.useState(0);
  const approvals = useLoader<RuntimeApprovalView | null>(
    () =>
      hasApprovalFlow
        ? getApprovals(code, env, entity.code, record.id, clientOptions)
        : Promise.resolve({ ok: true, status: 200, data: null, meta: {} }),
    [code, env, entity.code, record.id, hasApprovalFlow],
  );
  const approvalActions = useApprovalActions();
  const approvalView = approvals.state.status === "ready" ? approvals.state.data : null;
  /** 簽核動作成功後：重新載入記錄、簽核鏈與異動紀錄。 */
  function afterApproval() {
    approvalActions.close();
    setChanges((value) => value + 1);
    onReload();
    approvals.reload();
  }
  const [confirming, setConfirming] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Extract<ApiResult<unknown>, { ok: false }> | null>(null);

  const edit = editHref(manifest, code, env, entity.code, record);
  const title = entity.title_field ? referenceLabel(record, entity.title_field) : page.title;
  const stateField = record.values.state !== undefined && record.values.state !== null ? resolveField(entity, "state") : null;

  async function runDelete() {
    setBusy(true);
    setFailure(null);
    const result = await deleteRecord(code, env, entity.code, record.id, clientOptions);
    setBusy(false);
    setConfirming(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    router.push(afterDeleteHref(manifest, code, env, entity.code));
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
            {approvalView ? (
              <ApprovalActionButtons view={approvalView} active={approvalActions.active} onPick={approvalActions.pick} />
            ) : null}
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

      {approvalActions.active ? (
        <ApprovalDialog
          key={approvalActions.active.kind === "transition" ? approvalActions.active.transition.code : approvalActions.active.kind}
          action={approvalActions.active}
          code={code}
          manifest={manifest}
          entity={entity}
          record={record}
          clientOptions={clientOptions}
          onDone={afterApproval}
          onCancel={approvalActions.close}
        />
      ) : null}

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

      {page.show_approvals !== false && hasApprovalFlow ? (
        approvals.state.status === "error" ? (
          <ApprovalLoadError failure={approvals.state.result} />
        ) : approvalView ? (
          <ApprovalChain view={approvalView} />
        ) : null
      ) : null}

      {page.show_history ? (
        <HistoryTimeline
          code={code}
          entity={entity}
          recordId={record.id}
          reloadKey={changes}
          clientOptions={clientOptions}
        />
      ) : null}
    </>
  );
}

function HistoryTimeline({
  code,
  entity,
  recordId,
  reloadKey,
  clientOptions,
}: {
  code: string;
  entity: RuntimeEntity;
  recordId: string;
  reloadKey: number;
  clientOptions?: ApiClientOptions;
}) {
  const env = useRuntimeEnvironment();
  const history = useLoader(
    () => getRecordHistory(code, env, entity.code, recordId, clientOptions),
    [code, env, entity.code, recordId, reloadKey],
  );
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
                {entry.comment ? <p className="mt-1 text-ink-3">意見：{entry.comment}</p> : null}
              </li>
            ))}
          </ol>
        )
      ) : null}
    </section>
  );
}
