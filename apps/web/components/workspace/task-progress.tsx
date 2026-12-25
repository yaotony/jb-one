"use client";

import type { AgentTask, SpecificationItem } from "@jb-one/shared-types";
import { useState } from "react";

import { Order } from "@/components/ui/order";
import { Pill } from "@/components/ui/pill";
import type { ApiClientOptions } from "@/lib/api-client";
import { DocumentPreview, SPEC_STATUS } from "./document-preview";
import { FailureNotice, TaskControls, queuePosition, type TaskActions } from "./task-controls";
import {
  REQUIREMENT_STEPS,
  TASK_STATUS_LABEL,
  formatCost,
  formatTokens,
  orderSteps,
  stepStates,
  type StepDefinition,
} from "./task-format";

const STEP_LABEL = { done: "完成", doing: "進行中", pending: "等待中", failed: "失敗" } as const;

/** 右欄看到的任務狀態：任務樹＋SSE 推算的細項進度。 */
export interface TaskView {
  task: AgentTask;
  /** 最近一次 usage.updated 的 step */
  lastStep: string | null;
  /** stage.started 帶來的流程節點；重新整理後沒有就用預設 */
  steps?: StepDefinition[];
}

/**
 * 右欄「進度與產出」：工單（全部階段）、目前階段的細項、Token 用量與成本、產出文件（點開預覽）。
 */
export function TaskProgress({
  view,
  documents,
  clientOptions,
  actions,
  canConfirm = false,
  onConfirmed,
}: {
  view: TaskView | null;
  documents: SpecificationItem[];
  clientOptions?: ApiClientOptions;
  /** 取消／重新執行／人工接管（#29）；不給就不顯示按鈕 */
  actions?: TaskActions;
  /** 專案 Owner 或管理者：文件預覽有「確認此版」（#28） */
  canConfirm?: boolean;
  onConfirmed?: (spec: SpecificationItem) => void;
}) {
  const [preview, setPreview] = useState<SpecificationItem | null>(null);
  const previewDialog = preview ? (
    <DocumentPreview
      document={preview}
      onClose={() => setPreview(null)}
      clientOptions={clientOptions}
      canConfirm={canConfirm}
      onConfirmed={onConfirmed}
    />
  ) : null;
  const markdown = documents.filter((d) => d.document_type !== "structured");
  const structured = documents.filter((d) => d.document_type === "structured");

  if (!view) {
    return (
      <div className="task-progress">
        <p className="text-ink-3" data-testid="progress-empty">
          送出需求後會在這裡看到 AI 的進度
        </p>
        {documents.length ? <Outputs documents={[...markdown, ...structured]} onOpen={setPreview} /> : null}
        {previewDialog}
      </div>
    );
  }

  const { task } = view;
  const status = TASK_STATUS_LABEL[task.status];
  const current = task.children.find((c) => c.implemented && c.status !== "succeeded") ??
    [...task.children].reverse().find((c) => c.implemented);
  const steps = view.steps ?? REQUIREMENT_STEPS;
  const states = stepStates(steps, current?.status, view.lastStep, markdown.length);
  const failure = task.error ?? current?.error ?? null;
  const position = queuePosition(task);

  return (
    <div className="task-progress" data-testid="task-progress" data-status={task.status}>
      <div className="flex items-center gap-2">
        <span className="text-xs text-ink-2">工單</span>
        <Pill tone={status.tone}>{position ? `排隊中（第 ${position} 位）` : status.label}</Pill>
      </div>
      {position ? (
        <p className="text-xs text-ink-2" data-testid="queue-position">
          同時執行的 AI 任務已達上限，前面的任務完成後會自動開始
        </p>
      ) : null}
      <Order steps={orderSteps(task)} data-layout="grid" aria-label="任務階段" />

      {task.status === "waiting_user" ? <WaitingNotice task={task} /> : null}
      {failure && task.status === "failed" ? <FailureNotice error={failure} /> : null}
      {actions ? <TaskControls task={task} actions={actions} /> : null}

      {current ? (
        <section aria-labelledby="progress-list-title">
          <h3 id="progress-list-title" className="task-subhead">
            {current.name}・細項
          </h3>
          <ol className="progress-list" aria-label="目前階段細項">
            {steps.map((step, index) => (
              <li key={step.key} data-state={states[index]}>
                <span>{step.label}</span>
                <span className="sr-only">：{STEP_LABEL[states[index] ?? "pending"]}</span>
              </li>
            ))}
          </ol>
        </section>
      ) : null}

      <section aria-labelledby="usage-title">
        <h3 id="usage-title" className="task-subhead">
          Token 用量
        </h3>
        <dl className="usage" data-testid="task-usage">
          <div>
            <dt>輸入</dt>
            <dd className="data">{formatTokens(task.usage.input_tokens)}</dd>
          </div>
          <div>
            <dt>輸出</dt>
            <dd className="data">{formatTokens(task.usage.output_tokens)}</dd>
          </div>
          <div>
            <dt>預估成本</dt>
            <dd className="data">{formatCost(task.usage.cost_twd)}</dd>
          </div>
          <div>
            <dt>預算</dt>
            <dd className="data">{formatTokens(task.budget_tokens)}</dd>
          </div>
        </dl>
      </section>

      <Outputs documents={[...markdown, ...structured]} onOpen={setPreview} />
      {previewDialog}
    </div>
  );
}

function Outputs({ documents, onOpen }: { documents: SpecificationItem[]; onOpen: (doc: SpecificationItem) => void }) {
  return (
    <section aria-labelledby="outputs-title">
      <h3 id="outputs-title" className="task-subhead">
        產出文件
      </h3>
      {documents.length ? (
        <ul className="outputs" aria-label="產出文件清單">
          {documents.map((doc) => (
            <li key={doc.id}>
              <button type="button" onClick={() => onOpen(doc)}>
                <span className="outputs-name">{doc.filename}</span>
                {doc.status === "confirmed" ? <Pill tone={SPEC_STATUS.confirmed.tone}>已確認</Pill> : null}
                <span className="data outputs-meta">v{doc.version}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-ink-3">文件產出後會列在這裡</p>
      )}
    </section>
  );
}

/** 釐清問題（父任務彙總時帶上；沒有就看等待中的子任務）。 */
export function waitingQuestions(task: AgentTask): string[] {
  const fromParent = task.result?.questions;
  if (Array.isArray(fromParent)) return fromParent.map(String);
  const child = task.children.find((c) => c.status === "waiting_user");
  const fromChild = child?.result?.questions;
  return Array.isArray(fromChild) ? fromChild.map(String) : [];
}

/** 任務等待使用者回覆釐清問題（#28）：提示在中欄直接回覆，列出問題。 */
function WaitingNotice({ task }: { task: AgentTask }) {
  const questions = waitingQuestions(task);
  return (
    <section role="status" className="waiting-notice" data-testid="waiting-user" aria-labelledby="waiting-title">
      <h3 id="waiting-title" className="task-subhead">
        等待你的回覆
      </h3>
      <p className="text-xs text-ink-2">AI 需要你先回答下面的問題，直接在對話輸入框回覆，任務就會接著完成。</p>
      {questions.length ? (
        <ol className="waiting-questions">
          {questions.map((question, index) => (
            <li key={index}>{question}</li>
          ))}
        </ol>
      ) : null}
    </section>
  );
}
