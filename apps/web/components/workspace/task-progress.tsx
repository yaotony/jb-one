"use client";

import type { AgentTask, SpecificationItem } from "@jb-one/shared-types";
import { useState } from "react";

import { Order } from "@/components/ui/order";
import { Pill } from "@/components/ui/pill";
import type { ApiClientOptions } from "@/lib/api-client";
import { getSpecification } from "@/lib/tasks-api";
import { describeFailure } from "@/lib/projects-api";
import { Button } from "@/components/ui/button";
import { ArtifactCards } from "./artifact-cards";
import { AutomationDrafts } from "./automation-drafts";
import {
  CodeStages,
  SecretsLink,
  codeNotices,
  hasCodeStages,
  type BuildRef,
  type DeployEventRef,
  type MergedPullRequestRef,
  type PullRequestRef,
} from "./code-stages";
import { DocumentPreview, SPEC_STATUS } from "./document-preview";
import { GenerationGate } from "./generation-gate";
import { QaStageCard, type QaLiveRef } from "./qa-stage";
import { FailureNotice, TaskControls, queuePosition, type TaskActions } from "./task-controls";
import {
  CODE_STAGES,
  AWAITING_MERGE_LABEL,
  CONTRACT_CONFIRMED_LABEL,
  DOCUMENTS_AWAITING_LABEL,
  TASK_STATUS_LABEL,
  defaultSteps,
  formatCost,
  formatTokens,
  isAwaitingDocuments,
  isAwaitingMerge,
  isContractConfirmed,
  METADATA_STAGES,
  orderSteps,
  stepStates,
  waitingSecrets,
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
  /** `steps` 屬於哪個階段（避免階段換了還顯示上一個階段的細項）；沒有就視為目前階段 */
  stepsStage?: string | null;
  /** `pr.opened` 事件帶來的 PR（P4-g） */
  pullRequests?: PullRequestRef[];
  /** `build.*` 事件帶來的建置進度，依第一次出現的順序（P4-g） */
  builds?: BuildRef[];
  /** `pr.merged` 事件帶來的已合併 PR（P4-g 第二部分） */
  mergedPullRequests?: MergedPullRequestRef[];
  /** `deploy.completed`／`deploy.rolled_back` 事件帶來的部署結果（通知用） */
  deploys?: DeployEventRef[];
  /** `qa.*` 事件帶來的 QA 即時狀態與進度（P5-b1 #75） */
  qa?: QaLiveRef;
}

/**
 * 右欄「進度與產出」：工單（全部階段）、目前階段的細項、Token 用量與成本、產出文件（點開預覽）。
 */
export function TaskProgress({
  view,
  documents,
  clientOptions,
  projectId,
  actions,
  canConfirm = false,
  canConfirmContract = false,
  canContinue = false,
  onConfirmed,
  onContinued,
  onRevise,
}: {
  view: TaskView | null;
  documents: SpecificationItem[];
  clientOptions?: ApiClientOptions;
  /** 建置詳情連結用；不給就不顯示建置連結 */
  projectId?: string;
  /** 取消／重新執行／人工接管（#29）；不給就不顯示按鈕 */
  actions?: TaskActions;
  /** 專案 Owner 或管理者：文件預覽有「確認此版」（#28） */
  canConfirm?: boolean;
  /** 專案 Owner，或有 contracts.confirm 且能寫入專案：服務合約預覽有「確認合約」（P4-d） */
  canConfirmContract?: boolean;
  /** 專案 Owner 或任務發起人：確認文件後可以「開始生成應用」（#86） */
  canContinue?: boolean;
  onConfirmed?: (spec: SpecificationItem) => void;
  /** 開始生成成功：用回傳的任務更新畫面（#86） */
  onContinued?: (task: AgentTask) => void;
  /** 合約修改意見：走對話回覆目前的任務；沒有進行中的任務就不給 */
  onRevise?: (text: string) => Promise<boolean>;
}) {
  const [preview, setPreview] = useState<SpecificationItem | null>(null);
  const previewDialog = preview ? (
    <DocumentPreview
      document={preview}
      onClose={() => setPreview(null)}
      clientOptions={clientOptions}
      canConfirm={canConfirm}
      canConfirmContract={canConfirmContract}
      onConfirmed={onConfirmed}
      onRevise={onRevise}
    />
  ) : null;
  const markdown = documents.filter((d) => d.document_type !== "structured" && d.document_type !== "service_contract");
  const contracts = documents.filter((d) => d.document_type === "service_contract");
  // 需求文件（Markdown）、REQUIREMENTS.json，最後是服務合約
  const structured = [...documents.filter((d) => d.document_type === "structured"), ...contracts];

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
  const current = currentStage(task);
  const steps =
    view.steps && (view.stepsStage == null || view.stepsStage === current?.stage)
      ? view.steps
      : defaultSteps(current?.stage);
  // 細項進度的「文件已產出」：架構設計看合約，Metadata 階段不產文件，其他階段看需求文件
  const stageDocs =
    current?.stage === "architecture"
      ? contracts.length
      : METADATA_STAGES.includes(current?.stage ?? "")
        ? 0
        : markdown.length;
  // 等 Owner 確認合約時，Architect 的工作已經做完
  const stageStatus =
    current?.stage === "architecture" && current.status === "waiting_user" && stageDocs > 0
      ? "succeeded"
      : current?.status;
  const states = stepStates(steps, stageStatus, view.lastStep, stageDocs);
  const contractConfirmed = isContractConfirmed(task);
  const awaitingMerge = isAwaitingMerge(task);
  const awaitingDocuments = isAwaitingDocuments(task);
  const showCode = hasCodeStages(task);
  const notices = showCode ? codeNotices(task, view.builds ?? [], view.deploys ?? []) : [];
  const failure = task.error ?? current?.error ?? null;
  const position = queuePosition(task);

  return (
    <div className="task-progress" data-testid="task-progress" data-status={task.status}>
      {awaitingDocuments ? (
        <GenerationGate
          task={task}
          documents={documents}
          clientOptions={clientOptions}
          canConfirm={canConfirm}
          canContinue={canContinue}
          onConfirmed={onConfirmed}
          onContinued={onContinued}
          onOpen={setPreview}
        />
      ) : null}
      <div className="flex items-center gap-2">
        <span className="text-xs text-ink-2">工單</span>
        <Pill tone={status.tone}>
          {position
            ? `排隊中（第 ${position} 位）`
            : awaitingDocuments
              ? DOCUMENTS_AWAITING_LABEL
              : awaitingMerge
              ? AWAITING_MERGE_LABEL
              : contractConfirmed
                ? CONTRACT_CONFIRMED_LABEL
                : status.label}
        </Pill>
      </div>
      {position ? (
        <p className="text-xs text-ink-2" data-testid="queue-position">
          同時執行的 AI 任務已達上限，前面的任務完成後會自動開始
        </p>
      ) : null}
      <Order steps={orderSteps(task)} data-layout="grid" aria-label="任務階段" />

      {task.status === "waiting_user" && !awaitingDocuments ? (
        <WaitingNotice task={task} documents={documents} clientOptions={clientOptions} onOpen={setPreview} />
      ) : null}
      {notices.length ? (
        <div className="code-notices" data-testid="code-notices">
          {notices.map((notice) => (
            <p key={notice.key} role="status" className="code-notice" data-tone={notice.tone}>
              <strong>{notice.title}</strong>　{notice.text}
              {notice.key === "waiting-secrets" ? <SecretsLink projectId={projectId} /> : null}
            </p>
          ))}
        </div>
      ) : null}
      {failure && task.status === "failed" ? <FailureNotice error={failure} /> : null}
      {actions ? <TaskControls task={task} actions={actions} /> : null}

      <ArtifactCards task={task} />
      <AutomationDrafts task={task} projectId={projectId} clientOptions={clientOptions} />
      <QaStageCard task={task} live={view.qa} />

      {showCode ? (
        <CodeStages
          task={task}
          projectId={projectId}
          contract={contracts[0]}
          pullRequests={view.pullRequests ?? []}
          builds={view.builds ?? []}
          mergedPullRequests={view.mergedPullRequests ?? []}
          onOpenDocument={setPreview}
        />
      ) : null}

      {current && !(showCode && CODE_STAGES.includes(current.stage ?? "") && !view.steps) ? (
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

/**
 * 目前階段：第一個還沒完成、可執行的階段。略過（skipped）、尚未提供，以及合約確認後
 * 排隊等後續版本的程式碼階段都不算；全部完成時落在最後一個做完的階段（通常是 architecture）。
 */
export function currentStage(task: AgentTask): AgentTask | undefined {
  // 確認文件閘門（#86）：需求分析已做完、後面的階段都還沒開始，目前階段就是需求分析
  if (isAwaitingDocuments(task)) {
    const requirement = task.children.find((c) => c.stage === "requirement");
    if (requirement) return requirement;
  }
  const confirmed = isContractConfirmed(task) || isAwaitingMerge(task);
  const runnable = (c: AgentTask) =>
    c.implemented &&
    c.status !== "skipped" &&
    c.status !== "not_implemented" &&
    !(confirmed && c.status === "queued" && CODE_STAGES.includes(c.stage ?? ""));
  const ordered = [...task.children].sort((a, b) => a.order_index - b.order_index);
  return ordered.find((c) => runnable(c) && c.status !== "succeeded") ?? [...ordered].reverse().find(runnable);
}

/** 等待確認服務合約（P4-d）：合約 id 與服務數量；不是這種等待就回 null。 */
export function waitingContract(task: AgentTask): { contractId: string | null; services: number | null } | null {
  const child = task.children.find((c) => c.status === "waiting_user" && c.result?.waiting_reason === "confirm_contract");
  const source = task.result?.waiting_reason === "confirm_contract" ? task.result : child?.result;
  if (!source) return null;
  const id = source.contract_id ?? child?.result?.contract_id;
  const services = child?.result?.services;
  return {
    contractId: typeof id === "string" ? id : null,
    services: typeof services === "number" ? services : null,
  };
}

/** 釐清問題（父任務彙總時帶上；沒有就看等待中的子任務）。 */
export function waitingQuestions(task: AgentTask): string[] {
  const fromParent = task.result?.questions;
  if (Array.isArray(fromParent)) return fromParent.map(String);
  const child = task.children.find((c) => c.status === "waiting_user");
  const fromChild = child?.result?.questions;
  return Array.isArray(fromChild) ? fromChild.map(String) : [];
}

/** 任務等待使用者：回覆釐清問題（#28），或確認服務合約（P4-d）。 */
function WaitingNotice({
  task,
  documents,
  clientOptions,
  onOpen,
}: {
  task: AgentTask;
  documents: SpecificationItem[];
  clientOptions?: ApiClientOptions;
  onOpen: (doc: SpecificationItem) => void;
}) {
  // 等應用憑證（P4-g 第二部分）：不需要使用者回覆，提示在程式碼階段通知與清單
  if (waitingSecrets(task)) return null;
  const contract = waitingContract(task);
  if (contract) {
    return <ContractNotice contract={contract} documents={documents} clientOptions={clientOptions} onOpen={onOpen} />;
  }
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

function ContractNotice({
  contract,
  documents,
  clientOptions,
  onOpen,
}: {
  contract: { contractId: string | null; services: number | null };
  documents: SpecificationItem[];
  clientOptions?: ApiClientOptions;
  onOpen: (doc: SpecificationItem) => void;
}) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const open = async () => {
    setError(null);
    const known = documents.find((d) => d.id === contract.contractId) ??
      (contract.contractId ? undefined : documents.find((d) => d.document_type === "service_contract"));
    if (known) {
      onOpen(known);
      return;
    }
    if (!contract.contractId) {
      setError("找不到待確認的合約文件。");
      return;
    }
    setLoading(true);
    const result = await getSpecification(contract.contractId, clientOptions);
    setLoading(false);
    if (!result.ok) {
      setError(describeFailure(result));
      return;
    }
    onOpen(result.data);
  };

  return (
    <section role="status" className="waiting-notice" data-testid="waiting-contract" aria-labelledby="waiting-title">
      <h3 id="waiting-title" className="task-subhead">
        服務合約待確認
      </h3>
      <p className="text-xs text-ink-2">
        {contract.services !== null ? `AI 規劃了 ${contract.services} 個程式碼服務，` : "AI 規劃了程式碼服務，"}
        Owner 確認合約後才會進入程式碼階段。
      </p>
      <p className="text-xs text-ink-2">要修改就在預覽裡填修改意見，或直接在對話輸入框回覆。</p>
      {error ? (
        <p role="alert" className="task-error">
          {error}
        </p>
      ) : null}
      <Button variant="secondary" onClick={() => void open()} disabled={loading}>
        {loading ? "載入中…" : "檢視合約"}
      </Button>
    </section>
  );
}
