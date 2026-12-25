import type { ImportProblem } from "@jb-one/shared-types";
import * as React from "react";

import { Button } from "@/components/ui/button";
import type { ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/admin-api";
import { cn } from "@/lib/utils";

export function Select({ className, ...props }: React.ComponentProps<"select">) {
  return <select className={cn("field-input", className)} {...props} />;
}

export function Checkbox({
  label,
  className,
  ...props
}: React.ComponentProps<"input"> & { label: React.ReactNode }) {
  return (
    <label className={cn("flex items-start gap-2", className)}>
      <input type="checkbox" className="mt-1 size-4 accent-[var(--ink)]" {...props} />
      <span>{label}</span>
    </label>
  );
}

function isImportProblem(value: unknown): value is ImportProblem {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as ImportProblem).row === "number" &&
    typeof (value as ImportProblem).field === "string"
  );
}

/** 表單送出失敗：說發生什麼；有逐行問題（CSV 匯入）時列出行號。 */
export function FailureNotice({
  result,
}: {
  result: Extract<ApiResult<unknown>, { ok: false }>;
}) {
  const problems =
    result.kind === "http" ? result.error.details.filter(isImportProblem) : [];
  return (
    <div role="alert" className="rounded-[var(--radius)] border border-stamp/60 bg-bad-bg p-3">
      <p className="font-bold text-bad">{describeFailure(result)}</p>
      {problems.length > 0 ? (
        <ul className="mt-2 max-h-48 overflow-y-auto">
          {problems.map((problem, index) => (
            <li key={`${problem.row}-${problem.field}-${index}`}>
              <span className="data">第 {problem.row} 行</span>　{problem.field}：{problem.message}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** 高風險動作的頁面內二次確認（不用瀏覽器對話框）。 */
export function ConfirmBar({
  title,
  children,
  confirmLabel,
  busy,
  onConfirm,
  onCancel,
}: {
  title: string;
  children?: React.ReactNode;
  confirmLabel: string;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <div
      role="alertdialog"
      aria-label={title}
      className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius)] border border-stamp/60 bg-copy2 p-3"
    >
      <div>
        <p className="font-bold">{title}</p>
        {children ? <p className="text-ink-2">{children}</p> : null}
      </div>
      <div className="flex gap-2">
        <Button variant="secondary" onClick={onCancel}>
          取消
        </Button>
        <Button variant="danger" disabled={busy} onClick={onConfirm}>
          {confirmLabel}
        </Button>
      </div>
    </div>
  );
}
