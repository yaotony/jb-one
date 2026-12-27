"use client";

import { useRuntimeEnvironment } from "./runtime-environment";
import type {
  RuntimeApprovalInstance,
  RuntimeApprovalInstanceStatus,
  RuntimeApprovalStep,
  RuntimeApprovalStepStatus,
  RuntimeApprovalView,
  RuntimeAvailableTransition,
  RuntimeEntity,
  RuntimeFieldError,
  RuntimeManifest,
  RuntimeRecord,
} from "@jb-one/shared-types";
import * as React from "react";

import { FailureNotice } from "@/components/admin/form-bits";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/field";
import { Order, type OrderStage, type OrderStep } from "@/components/ui/order";
import { Pill, type PillTone } from "@/components/ui/pill";
import { ErrorState } from "@/components/ui/state";
import type { ApiClientOptions, ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { decideApproval, runTransition, type RecordBody } from "@/lib/runtime-api";

import { resolveField } from "./entity-fields";
import { FieldControl, fromRecordValue, toBodyValue, type UiValue } from "./field-control";
import { formatDateTime } from "./field-format";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

const INSTANCE_LABEL: Record<RuntimeApprovalInstanceStatus, string> = {
  in_progress: "簽核中",
  approved: "已核准",
  rejected: "已退回",
};
const INSTANCE_TONE: Record<RuntimeApprovalInstanceStatus, PillTone> = {
  in_progress: "warn",
  approved: "ok",
  rejected: "bad",
};
const STEP_LABEL: Record<RuntimeApprovalStepStatus, string> = {
  waiting: "等待中",
  pending: "待簽",
  approved: "已核准",
  rejected: "已退回",
  skipped: "已跳過",
  cancelled: "已取消",
};
const STEP_STAGE: Record<RuntimeApprovalStepStatus, OrderStage> = {
  waiting: "pending",
  pending: "doing",
  approved: "done",
  rejected: "failed",
  skipped: "skipped",
  cancelled: "skipped",
};

function approverNames(step: RuntimeApprovalStep): string {
  const names = step.groups.flatMap((group) =>
    group.approvers.map((approver) => (approver.user.active ? approver.user.name : `${approver.user.name}（已停用）`)),
  );
  return names.length > 0 ? [...new Set(names)].join("、") : "—";
}

function toOrderStep(step: RuntimeApprovalStep): OrderStep {
  const note =
    step.status === "skipped"
      ? step.skipped_reason === "condition"
        ? "條件不成立，已跳過"
        : "已跳過"
      : step.status === "cancelled"
        ? "已取消"
        : undefined;
  return {
    id: step.code,
    who: approverNames(step),
    what: step.name,
    stage: STEP_STAGE[step.status],
    note: note ?? (step.status === "pending" ? "待簽" : undefined),
  };
}

function StepDetail({ step }: { step: RuntimeApprovalStep }) {
  if (step.groups.length === 0) {
    return step.skipped_reason === "condition" ? (
      <li data-testid={`step-${step.code}`} className="py-1.5 text-ink-3">
        <span className="font-bold text-ink-2">{step.name}</span>：條件不成立，已跳過
      </li>
    ) : null;
  }
  return (
    <li data-testid={`step-${step.code}`} className="py-1.5">
      <p>
        <span className="font-bold">{step.name}</span>
        <span className="ml-2 text-ink-3">
          {step.groups.length > 1 || step.groups.some((group) => group.approvers.length > 1)
            ? step.mode === "all"
              ? "全部同意"
              : "任一同意"
            : null}
        </span>
      </p>
      <ul className="m-0 list-none p-0 pl-3">
        {step.groups.flatMap((group) =>
          group.approvers.map((approver) => (
            <li key={`${group.index}-${approver.user.id}`} className="flex flex-wrap items-baseline gap-x-2 text-ink-2">
              <span className={approver.user.active ? "text-ink" : "text-ink-3 line-through"}>{approver.user.name}</span>
              {approver.user.active ? null : <span className="text-warn">已停用</span>}
              <span>{STEP_LABEL[approver.status]}</span>
              {approver.acted_at ? <span className="data">{formatDateTime(approver.acted_at)}</span> : null}
              {approver.comment ? <span className="text-ink-3">「{approver.comment}」</span> : null}
            </li>
          )),
        )}
      </ul>
    </li>
  );
}

function InstanceCard({ instance, current }: { instance: RuntimeApprovalInstance; current: boolean }) {
  return (
    <article
      aria-label={`${instance.transition.name}（${INSTANCE_LABEL[instance.status]}）`}
      data-testid={`instance-${instance.id}`}
      data-status={instance.status}
      className="mb-4"
    >
      <p className="mb-1.5 flex flex-wrap items-center gap-x-2">
        <span className="font-bold">{instance.transition.name}</span>
        <Pill tone={INSTANCE_TONE[instance.status]}>{INSTANCE_LABEL[instance.status]}</Pill>
        {current ? <span className="text-xs text-ink-3">目前這一張</span> : null}
        <span className="text-ink-2">
          {instance.requested_by.name} 送出
          <span className="data ml-2">{formatDateTime(instance.created_at)}</span>
        </span>
        {instance.completed_at ? (
          <span className="data text-ink-3">結束 {formatDateTime(instance.completed_at)}</span>
        ) : null}
      </p>
      {instance.status === "rejected" && instance.reject_to ? (
        <p className="mb-1 text-ink-3">已退回到「{instance.reject_to.name}」</p>
      ) : null}
      <Order steps={instance.steps.map(toOrderStep)} aria-label="簽核關卡" />
      <ul className="m-0 mt-1 list-none p-0">
        {instance.steps.map((step) => (
          <StepDetail key={step.code} step={step} />
        ))}
      </ul>
    </article>
  );
}

/** 明細頁的簽核鏈：每張簽核單（新到舊，含被退回的）、每關、每位核准人。 */
export function ApprovalChain({ view }: { view: RuntimeApprovalView }) {
  return (
    <section aria-label="簽核鏈" className="mb-5 border-b border-dashed border-rule pb-4">
      <h2 className="mb-2 flex flex-wrap items-center gap-2 text-[17px] font-bold">
        簽核
        {view.state ? (
          <span data-testid="approval-state" className="text-[14px] font-normal">
            目前狀態：<Pill tone={view.state.final ? "ok" : "warn"}>{view.state.name}</Pill>
          </span>
        ) : null}
      </h2>
      {view.instances.length === 0 ? (
        <p className="text-ink-3">尚未送出簽核</p>
      ) : (
        view.instances.map((instance) => (
          <InstanceCard key={instance.id} instance={instance} current={instance.id === view.current_instance_id} />
        ))
      )}
    </section>
  );
}

// ---- 動作按鈕與頁面內對話框 ----

type ActiveAction =
  | { kind: "transition"; transition: RuntimeAvailableTransition }
  | { kind: "approve" }
  | { kind: "reject" };

function isFieldError(value: unknown): value is RuntimeFieldError {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as RuntimeFieldError).field === "string" &&
    typeof (value as RuntimeFieldError).message === "string"
  );
}

interface UnresolvedDetail {
  step?: string;
  group?: number;
  message: string;
}

function unresolvedDetails(failure: Failure): UnresolvedDetail[] {
  if (failure.kind !== "http" || failure.error.code !== "APPROVER_UNRESOLVED") return [];
  return failure.error.details.filter(
    (item): item is UnresolvedDetail =>
      typeof item === "object" && item !== null && typeof (item as UnresolvedDetail).message === "string",
  );
}

/** 只渲染後端說我能做的動作：transitions 與 approval_actions。 */
export function ApprovalActionButtons({
  view,
  active,
  onPick,
}: {
  view: RuntimeApprovalView;
  active: ActiveAction | null;
  onPick: (action: ActiveAction) => void;
}) {
  const isActive = (action: ActiveAction) =>
    active !== null &&
    active.kind === action.kind &&
    (action.kind !== "transition" || (active.kind === "transition" && active.transition.code === action.transition.code));
  return (
    <>
      {view.transitions.map((transition) => {
        const action: ActiveAction = { kind: "transition", transition };
        return (
          <Button
            key={transition.code}
            variant="primary"
            aria-pressed={isActive(action)}
            onClick={() => onPick(action)}
          >
            {transition.name}
          </Button>
        );
      })}
      {view.approval_actions.includes("approve") ? (
        <Button variant="primary" aria-pressed={isActive({ kind: "approve" })} onClick={() => onPick({ kind: "approve" })}>
          核准
        </Button>
      ) : null}
      {view.approval_actions.includes("reject") ? (
        <Button variant="danger" aria-pressed={isActive({ kind: "reject" })} onClick={() => onPick({ kind: "reject" })}>
          退回
        </Button>
      ) : null}
    </>
  );
}

/** 簽核區塊的狀態：按鈕在標題列、對話框在頁面內。由明細頁持有，送出成功後重新載入。 */
export function useApprovalActions() {
  const [active, setActive] = React.useState<ActiveAction | null>(null);
  return { active, pick: setActive, close: () => setActive(null) };
}

export type { ActiveAction };

export function ApprovalDialog({
  action,
  code,
  manifest,
  entity,
  record,
  clientOptions,
  onDone,
  onCancel,
}: {
  action: ActiveAction;
  code: string;
  manifest: RuntimeManifest;
  entity: RuntimeEntity;
  record: RuntimeRecord;
  clientOptions?: ApiClientOptions;
  onDone: () => void;
  onCancel: () => void;
}) {
  const env = useRuntimeEnvironment();
  const transition = action.kind === "transition" ? action.transition : null;
  const fields = React.useMemo(
    () => (transition?.fields ?? []).map((item) => ({ ...resolveField(entity, item.field), required: item.required })),
    [transition, entity],
  );
  const commentRequired = action.kind === "reject" || (transition?.require_comment ?? false);
  const title =
    action.kind === "approve" ? "核准" : action.kind === "reject" ? "退回" : (transition?.name ?? "").toString();

  const [values, setValues] = React.useState<Record<string, UiValue>>(() =>
    Object.fromEntries(fields.map((field) => [field.code, fromRecordValue(field, record.values[field.code])])),
  );
  const [labels, setLabels] = React.useState<Record<string, string>>(() =>
    Object.fromEntries(fields.map((field) => [field.code, record.display[field.code] ?? ""])),
  );
  const [comment, setComment] = React.useState("");
  const [localErrors, setLocalErrors] = React.useState<Record<string, string>>({});
  const [submitting, setSubmitting] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);

  const serverErrors: Record<string, string[]> = {};
  if (failure?.kind === "http" && failure.status === 422) {
    for (const detail of failure.error.details.filter(isFieldError)) {
      (serverErrors[detail.field] ??= []).push(detail.message);
    }
  }
  const unresolved = failure ? unresolvedDetails(failure) : [];
  const showGeneric =
    failure !== null && !(failure.kind === "http" && failure.status === 422 && failure.error.code === "VALIDATION_ERROR");

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    const errors: Record<string, string> = {};
    const trimmed = comment.trim();
    if (commentRequired && trimmed === "") errors._comment = action.kind === "reject" ? "退回時必須填寫意見" : "請填寫意見";
    for (const field of fields) {
      const ui = values[field.code] ?? "";
      if (field.required && ui === "") errors[field.code] = "這個欄位必填";
    }
    setLocalErrors(errors);
    if (Object.keys(errors).length > 0) return;

    setSubmitting(true);
    setFailure(null);
    let result;
    if (action.kind === "transition") {
      const body: RecordBody = {};
      for (const field of fields) {
        const ui = values[field.code] ?? "";
        if (typeof ui === "boolean" || ui !== "") body[field.code] = toBodyValue(field, ui);
      }
      result = await runTransition(
        code,
        env,
        entity.code,
        record.id,
        action.transition.code,
        { comment: trimmed || null, ...(fields.length > 0 ? { values: body } : {}) },
        clientOptions,
      );
    } else {
      result = await decideApproval(code, env, entity.code, record.id, action.kind, { comment: trimmed || null }, clientOptions);
    }
    setSubmitting(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    onDone();
  }

  const commentError = localErrors._comment ?? (serverErrors._comment ?? []).join("；");
  return (
    <form
      role="dialog"
      aria-label={title}
      noValidate
      onSubmit={onSubmit}
      className="mb-4 max-w-[640px] rounded-[var(--radius)] border border-rule bg-copy4 p-4"
    >
      <h2 className="mb-1 text-[17px] font-bold">{title}</h2>
      {transition?.has_approval ? <p className="mb-3 text-ink-2">送出後會進入簽核流程。</p> : null}

      {showGeneric && failure ? (
        <div className="mb-3">
          {unresolved.length > 0 ? (
            <div role="alert" className="rounded-[var(--radius)] border border-stamp/60 bg-bad-bg p-3">
              <p className="font-bold text-bad">{describeFailure(failure)}</p>
              <ul className="mt-1 list-disc pl-5">
                {unresolved.map((item, index) => (
                  <li key={index}>{item.message}</li>
                ))}
              </ul>
            </div>
          ) : (
            <FailureNotice result={failure} />
          )}
        </div>
      ) : null}

      <div className="grid gap-4">
        {fields.map((field) => {
          const id = `approval-field-${field.code}`;
          const errors = [localErrors[field.code], ...(serverErrors[field.code] ?? [])].filter(Boolean);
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
                describedBy={errors.length > 0 ? `${id}-error` : undefined}
                clientOptions={clientOptions}
                onChange={(next, nextLabel) => {
                  setValues((current) => ({ ...current, [field.code]: next }));
                  if (nextLabel !== undefined) setLabels((current) => ({ ...current, [field.code]: nextLabel }));
                }}
              />
              {errors.length > 0 ? (
                <p id={`${id}-error`} className="mt-1 text-bad">
                  {errors.join("；")}
                </p>
              ) : null}
            </div>
          );
        })}
        <div>
          <Label htmlFor="approval-comment">
            意見
            {commentRequired ? <span aria-hidden="true"> *</span> : <span className="text-ink-3">（選填）</span>}
          </Label>
          <textarea
            id="approval-comment"
            className="field-input"
            rows={3}
            aria-required={commentRequired || undefined}
            aria-invalid={commentError ? true : undefined}
            aria-describedby={commentError ? "approval-comment-error" : undefined}
            value={comment}
            onChange={(event) => setComment(event.target.value)}
          />
          {commentError ? (
            <p id="approval-comment-error" className="mt-1 text-bad">
              {commentError}
            </p>
          ) : null}
        </div>
      </div>

      <div className="mt-4 flex gap-2">
        <Button type="submit" variant={action.kind === "reject" ? "danger" : "primary"} disabled={submitting}>
          確定{title}
        </Button>
        <Button variant="secondary" onClick={onCancel} disabled={submitting}>
          取消
        </Button>
      </div>
    </form>
  );
}

export function ApprovalLoadError({ failure }: { failure: Failure }) {
  return (
    <section aria-label="簽核鏈" className="mb-5">
      <ErrorState title="無法載入簽核資料">{describeFailure(failure)}</ErrorState>
    </section>
  );
}
