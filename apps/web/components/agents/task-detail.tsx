"use client";

import type { AgentTask, KnowledgeLogHit, TaskExecution, TaskListItem } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { useCan } from "@/components/admin/use-can";
import { useLoader } from "@/components/admin/use-loader";
import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Pill, type PillTone } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { FailureNotice, TaskControls, type TaskActions } from "@/components/workspace/task-controls";
import { SKIPPED_NOTE, formatCost, formatTokens, notImplementedNote } from "@/components/workspace/task-format";
import { describeFailure } from "@/lib/admin-api";
import { getTaskLogs, getTaskOverview } from "@/lib/ai-api";
import { cancelTask, getTask, handoverTask, retryTask } from "@/lib/tasks-api";

import { knowledgeDocumentHref } from "@/lib/citations";

import { taskStatusPill } from "./tasks-admin";

type ActionKind = "cancel" | "retry" | "handover";

/** 日誌 type（agent_executions.log）→ 顯示名稱與顏色。 */
export const LOG_TYPES: Record<string, { label: string; tone: PillTone }> = {
  status: { label: "狀態", tone: "info" },
  step: { label: "步驟", tone: "gray" },
  llm_call: { label: "模型呼叫", tone: "ok" },
  llm_error: { label: "模型錯誤", tone: "bad" },
  tool: { label: "工具", tone: "info" },
  warning: { label: "警告", tone: "warn" },
};

const text = (value: unknown): string | null =>
  typeof value === "string" && value ? value : typeof value === "number" ? String(value) : null;
const num = (value: unknown): number | null => (typeof value === "number" ? value : null);

/** 一筆日誌的摘要：模型呼叫顯示模型、Token、成本、延遲；其餘依 type 組一句話。 */
export function describeLogEntry(entry: Record<string, unknown>): string {
  const step = text(entry.step);
  switch (entry.type) {
    case "llm_call": {
      const parts = [
        text(entry.model) ?? "未知模型",
        `輸入 ${formatTokens(num(entry.input_tokens) ?? 0)}／輸出 ${formatTokens(num(entry.output_tokens) ?? 0)} Token`,
      ];
      const cost = num(entry.cost_twd);
      parts.push(cost === null ? "成本未計" : formatCost(cost));
      const latency = num(entry.latency_ms);
      if (latency !== null) parts.push(`${formatTokens(latency)} ms`);
      return `${step ? `${step}：` : ""}${parts.join("｜")}`;
    }
    case "llm_error":
      return `${step ? `${step}：` : ""}${text(entry.code) ?? ""} ${text(entry.message) ?? ""}`.trim();
    case "step":
      return `${step ?? "—"} ${entry.status === "completed" ? "完成" : "開始"}`;
    case "status": {
      const error = entry.error as { message?: unknown } | null | undefined;
      const detail = error && typeof error === "object" ? text(error.message) : null;
      return `${text(entry.status) ?? "—"}${text(entry.stage) ? `（${text(entry.stage)}）` : ""}${detail ? `：${detail}` : ""}`;
    }
    case "tool": {
      if (entry.tool === "knowledge_search" && Array.isArray(entry.hits)) {
        return `knowledge_search：命中 ${entry.hits.length} 個段落`;
      }
      if (entry.tool === "save_automation_drafts" && Array.isArray(entry.flows)) {
        const change = { created: "新增", updated: "新版本", unchanged: "未變更" } as Record<string, string>;
        const items = entry.flows.map((flow) => {
          const f = (flow ?? {}) as Record<string, unknown>;
          const label = change[String(f.change)] ?? text(f.change) ?? "";
          return `${text(f.name) ?? "—"}（${label}${label ? " " : ""}v${num(f.version) ?? "?"}）`;
        });
        return `寫入自動化流程草稿：${items.join("、")}`;
      }
      return text(entry.tool) ?? "工具呼叫";
    }
    case "warning":
      return `${step ?? "—"}${num(entry.attempt) !== null ? ` 第 ${num(entry.attempt)} 次` : ""}：${text(entry.reason) ?? ""}`;
    default:
      return JSON.stringify(entry);
  }
}

/** 任務明細頁：需要 `ai.tasks.manage` 或 `agents.read`。 */
export function TaskDetail({ taskId }: { taskId: string }) {
  const { status, me } = useAuth();
  if (status === "loading") return <LoadingState />;
  const permissions = me?.permissions ?? [];
  if (!permissions.includes("ai.tasks.manage") && !permissions.includes("agents.read")) {
    return (
      <ErrorState title="沒有權限檢視任務明細">只有 System Admin、IT Admin 與 Auditor 可以查看 AI 任務與執行日誌。</ErrorState>
    );
  }
  return <Detail taskId={taskId} permissions={permissions} userId={me?.id ?? ""} />;
}

function Detail({ taskId, permissions, userId }: { taskId: string; permissions: string[]; userId: string }) {
  const overview = useLoader(() => getTaskOverview(taskId), [taskId]);
  const tree = useLoader(() => getTask(taskId), [taskId]);
  const logs = useLoader(() => getTaskLogs(taskId), [taskId]);
  const [pending, setPending] = React.useState<ActionKind | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  const reloadAll = () => {
    overview.reload();
    tree.reload();
    logs.reload();
  };

  async function run(kind: ActionKind, root: AgentTask) {
    setPending(kind);
    setNotice(null);
    const call = kind === "cancel" ? cancelTask : kind === "retry" ? retryTask : handoverTask;
    const result = await call(root.id);
    setPending(null);
    if (!result.ok) {
      setNotice(describeFailure(result));
      return;
    }
    reloadAll();
  }

  if (overview.state.status === "loading" || tree.state.status === "loading") {
    return <LoadingState label="正在載入任務…" />;
  }
  if (overview.state.status === "error") {
    return (
      <ErrorState title="無法載入任務" action={<BackLink />}>
        {describeFailure(overview.state.result)}
      </ErrorState>
    );
  }
  if (tree.state.status === "error") {
    return (
      <ErrorState title="無法載入任務樹" action={<BackLink />}>
        {describeFailure(tree.state.result)}
      </ErrorState>
    );
  }
  const head: TaskListItem = overview.state.data;
  const root: AgentTask = tree.state.data;
  const canHandover = permissions.includes("ai.tasks.manage");
  const actions: TaskActions = {
    canControl: canHandover || root.created_by === userId,
    canHandover,
    onCancel: () => void run("cancel", root),
    onRetry: () => void run("retry", root),
    onHandover: () => void run("handover", root),
    pending,
    notice,
  };

  return (
    <div className="flex flex-col gap-5">
      <BackLink />
      <Copy aria-labelledby="task-head-title" data-testid="task-head">
        <div className="mb-2 flex flex-wrap items-start justify-between gap-2">
          <h2 id="task-head-title">{head.project_name ?? "維運診斷"}</h2>
          {taskStatusPill(head.status)}
        </div>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm md:grid-cols-[auto_1fr_auto_1fr]">
          <dt className="text-ink-2">任務編號</dt>
          <dd className="data break-all">{head.id}</dd>
          {head.incident_id ? (
            <>
              <dt className="text-ink-2">異常紀錄</dt>
              <dd>
                <Link href={`/ops/incidents/${head.incident_id}`} className="underline-offset-2 hover:underline">
                  回到異常紀錄
                </Link>
              </dd>
            </>
          ) : null}
          <dt className="text-ink-2">發起人</dt>
          <dd>
            {head.creator_username ?? "—"}
            {head.creator_employee_no ? <span className="data text-ink-3"> {head.creator_employee_no}</span> : null}
          </dd>
          <dt className="text-ink-2">建立</dt>
          <dd className="data">{formatTimestamp(head.created_at)}</dd>
          <dt className="text-ink-2">開始／結束</dt>
          <dd className="data">
            {head.started_at ? formatTimestamp(head.started_at) : "—"} ／ {head.completed_at ? formatTimestamp(head.completed_at) : "—"}
          </dd>
          <dt className="text-ink-2">Token</dt>
          <dd className="data">
            輸入 {formatTokens(head.input_tokens)}／輸出 {formatTokens(head.output_tokens)}
          </dd>
          <dt className="text-ink-2">成本</dt>
          <dd className="data">{formatCost(head.cost_twd)}</dd>
          <dt className="text-ink-2">重新執行</dt>
          <dd className="data">
            {head.retry_count} / {head.max_retries}
          </dd>
          {head.queue_position ? (
            <>
              <dt className="text-ink-2">排隊</dt>
              <dd className="data">第 {head.queue_position} 位</dd>
            </>
          ) : null}
        </dl>
        {root.error ? (
          <div className="mt-3">
            <FailureNotice error={root.error} />
            {root.error.detail_code ? (
              <p className="mt-1 text-xs text-ink-3">
                原始代碼 <span className="data">{root.error.detail_code}</span>
              </p>
            ) : null}
          </div>
        ) : null}
        <div className="mt-3">
          <TaskControls task={root} actions={actions} />
        </div>
      </Copy>

      <section aria-labelledby="task-tree-title">
        <h2 id="task-tree-title" className="mb-2">
          任務樹
        </h2>
        <TaskTree root={root} />
      </section>

      <section aria-labelledby="task-logs-title">
        <h2 id="task-logs-title" className="mb-2">
          執行日誌
        </h2>
        {logs.state.status === "loading" ? <LoadingState label="正在載入日誌…" /> : null}
        {logs.state.status === "error" ? (
          <ErrorState title="無法載入執行日誌">{describeFailure(logs.state.result)}</ErrorState>
        ) : null}
        {logs.state.status === "ready" ? <Executions executions={logs.state.data} /> : null}
      </section>
    </div>
  );
}

function BackLink() {
  return (
    <Link href="/agents/tasks" className="text-sm text-ink-2 underline-offset-2 hover:underline">
      ← 回任務列表
    </Link>
  );
}

function TaskTree({ root }: { root: AgentTask }) {
  const rows = [root, ...[...root.children].sort((a, b) => a.order_index - b.order_index)];
  return (
    <ul aria-label="任務樹" className="m-0 list-none border border-rule bg-paper p-0 rounded-[var(--radius)]">
      {rows.map((task) => {
        const isRoot = task.parent_task_id === null;
        return (
          <li
            key={task.id}
            data-testid={`tree-${task.id}`}
            className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-dashed border-rule px-3 py-2 last:border-b-0"
            style={{ paddingLeft: isRoot ? undefined : 32 }}
          >
            <span className="data">{task.agent_code}</span>
            <span className="font-bold">{task.name}</span>
            {taskStatusPill(task.status)}
            <span className="data ml-auto text-xs text-ink-3">
              {task.status === "skipped"
                ? SKIPPED_NOTE
                : task.implemented
                  ? `${formatTokens(task.usage.input_tokens)} / ${formatTokens(task.usage.output_tokens)} Token・${formatCost(task.usage.cost_twd)}`
                  : notImplementedNote(task.stage)}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function Executions({ executions }: { executions: TaskExecution[] }) {
  const [open, setOpen] = React.useState<ReadonlySet<string>>(new Set());
  if (executions.length === 0) {
    return <p className="text-ink-3">這個任務還沒有任何執行紀錄（排隊中或尚未開始）。</p>;
  }
  const toggle = (id: string) =>
    setOpen((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  return (
    <div className="flex flex-col gap-3">
      {executions.map((execution) => {
        const expanded = open.has(execution.id);
        const bodyId = `log-${execution.id}`;
        return (
          <Copy key={execution.id} data-testid={`execution-${execution.id}`} aria-label={`執行 ${execution.agent_code} 第 ${execution.attempt} 次`}>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
              <span className="data font-bold">{execution.agent_code}</span>
              <span>{execution.stage ?? "—"}</span>
              <span className="data text-ink-3">第 {execution.attempt} 次</span>
              <Pill tone={execution.status === "succeeded" ? "ok" : execution.status === "failed" ? "bad" : execution.status === "running" ? "info" : "gray"}>
                {execution.status}
              </Pill>
              <span className="data text-sm text-ink-2">{execution.model_name ?? "—"}</span>
              <span className="data text-sm text-ink-2">
                {formatTokens(execution.token_input)} / {formatTokens(execution.token_output)} Token・{formatCost(execution.cost_twd)}
              </span>
              <span className="data text-xs text-ink-3">engine {execution.engine_version}</span>
              <Button
                variant="text"
                className="ml-auto"
                aria-expanded={expanded}
                aria-controls={bodyId}
                onClick={() => toggle(execution.id)}
              >
                {expanded ? "收合日誌" : `展開日誌（${execution.log.length}）`}
              </Button>
            </div>
            <KnowledgeDocuments hits={execution.knowledge ?? []} />
            {expanded ? (
              <ol id={bodyId} aria-label="執行日誌" className="m-0 mt-3 list-none border-t border-dashed border-rule p-0 pt-2">
                {execution.log.length === 0 ? <li className="text-ink-3">沒有日誌</li> : null}
                {execution.log.map((entry, index) => {
                  const type = typeof entry.type === "string" ? entry.type : "unknown";
                  const meta = LOG_TYPES[type] ?? { label: type, tone: "gray" as PillTone };
                  return (
                    <li key={index} data-type={type} className="flex flex-wrap items-baseline gap-x-3 py-1 text-sm">
                      <span className="data text-xs text-ink-3">{typeof entry.at === "string" ? formatTimestamp(entry.at) : "—"}</span>
                      <Pill tone={meta.tone}>{meta.label}</Pill>
                      <span className="break-all">{describeLogEntry(entry)}</span>
                    </li>
                  );
                })}
              </ol>
            ) : null}
          </Copy>
        );
      })}
    </div>
  );
}

/** Agent 這次執行檢索到的知識文件（#64）：標題、分數；有 `knowledge.manage` 的人可以點開文件。 */
function KnowledgeDocuments({ hits }: { hits: KnowledgeLogHit[] }) {
  const canOpen = useCan("knowledge.manage");
  if (hits.length === 0) return null;
  return (
    <div className="mt-3 border-t border-dashed border-rule pt-2" data-testid="knowledge-hits">
      <h3 className="mb-1 text-sm font-bold">檢索的知識文件</h3>
      <ul aria-label="檢索的知識文件" className="m-0 list-none p-0 text-sm">
        {hits.map((hit) => (
          <li key={hit.document_id} className="flex flex-wrap items-baseline gap-x-3 py-0.5">
            {canOpen ? (
              <Link href={knowledgeDocumentHref(hit.document_id)} className="underline underline-offset-2">
                {hit.title || hit.document_id}
              </Link>
            ) : (
              <span>{hit.title || hit.document_id}</span>
            )}
            <span className="data text-xs text-ink-3">分數 {hit.score.toFixed(3)}</span>
            <span className="data break-all text-xs text-ink-3">{hit.document_id}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
