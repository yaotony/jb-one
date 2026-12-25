"use client";

import { TASK_FAILURE_REASONS, type AgentTask, type TaskError, type TaskFailureCode } from "@jb-one/shared-types";

import { Button } from "@/components/ui/button";

/** 目前檢視者能對任務做什麼（Workspace 依 `me.permissions` 與是否為發起人計算）。 */
export interface TaskActions {
  /** 發起人或有 `ai.tasks.manage`：可取消、重新執行 */
  canControl: boolean;
  /** 有 `ai.tasks.manage`：可人工接管 */
  canHandover: boolean;
  onCancel: () => void;
  onRetry: () => void;
  onHandover: () => void;
  /** 送出中的操作（按鈕停用） */
  pending: "cancel" | "retry" | "handover" | null;
  /** 上一次操作失敗的訊息 */
  notice: string | null;
}

const ACTIVE = new Set(["queued", "running", "waiting_user"]);

/** 排隊中的位置（`result.queue_position`，#29）。 */
export function queuePosition(task: AgentTask): number | null {
  if (task.status !== "queued") return null;
  const value = task.result?.queue_position;
  return typeof value === "number" && value > 0 ? value : null;
}

function reasonOf(error: TaskError) {
  return TASK_FAILURE_REASONS[error.code as TaskFailureCode] ?? null;
}

/** 失敗原因：標題（對照表）、具體說明、下一步建議。 */
export function FailureNotice({ error }: { error: TaskError }) {
  const reason = reasonOf(error);
  const suggestion = error.suggestion ?? reason?.suggestion ?? null;
  return (
    <div role="alert" className="task-error" data-code={error.code}>
      {reason ? <strong className="block">{reason.title}</strong> : null}
      <p>{error.message}</p>
      {suggestion ? (
        <p className="text-xs" data-testid="failure-suggestion">
          建議：{suggestion}
        </p>
      ) : null}
    </div>
  );
}

/** 取消／重新執行／人工接管：依任務狀態與權限顯示。 */
export function TaskControls({ task, actions }: { task: AgentTask; actions: TaskActions }) {
  const active = ACTIVE.has(task.status);
  const retryExhausted = task.retry_count >= task.max_retries;
  const showCancel = active && actions.canControl;
  const showRetry = task.status === "failed" && actions.canControl;
  const showHandover = active && actions.canHandover;
  if (!showCancel && !showRetry && !showHandover && !actions.notice) return null;
  const busy = actions.pending !== null;

  return (
    <div className="task-actions flex flex-wrap items-center gap-2" aria-label="任務操作" role="group">
      {showCancel ? (
        <Button
          variant="secondary"
          className="text-xs"
          onClick={actions.onCancel}
          disabled={busy || task.cancel_requested}
        >
          {task.cancel_requested ? "正在取消…" : actions.pending === "cancel" ? "取消中…" : "取消任務"}
        </Button>
      ) : null}
      {showRetry ? (
        <>
          <Button
            variant="primary"
            className="text-xs"
            onClick={actions.onRetry}
            disabled={busy || retryExhausted}
            aria-describedby={retryExhausted ? "retry-limit-note" : undefined}
          >
            {actions.pending === "retry" ? "重新執行中…" : "重新執行"}
          </Button>
          {retryExhausted ? (
            <span id="retry-limit-note" className="text-xs text-ink-3">
              已重新執行 {task.retry_count} 次，達到上限 {task.max_retries} 次；請調整需求後重新送出，或聯絡資訊中心
            </span>
          ) : null}
        </>
      ) : null}
      {showHandover ? (
        <Button variant="danger" className="text-xs" onClick={actions.onHandover} disabled={busy}>
          {actions.pending === "handover" ? "接管中…" : "人工接管"}
        </Button>
      ) : null}
      {actions.notice ? (
        <p role="status" className="text-xs text-ink-2">
          {actions.notice}
        </p>
      ) : null}
    </div>
  );
}
