"use client";

import type { Project, TaskListItem, TaskListSort, TaskStatus } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { useAuth } from "@/components/auth/auth-provider";
import { TASK_STATUS_LABEL, formatCost, formatTokens } from "@/components/workspace/task-format";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import { listAgents, listTasks, type ListTasksQuery } from "@/lib/ai-api";
import { listProjects } from "@/lib/projects-api";

const PAGE_SIZE = 20;
const STATUSES = Object.keys(TASK_STATUS_LABEL).filter((s) => s !== "not_implemented" && s !== "skipped") as TaskStatus[];

interface Filters {
  status: TaskStatus | "";
  projectId: string;
  agentCode: string;
  from: string;
  to: string;
}

const EMPTY_FILTERS: Filters = { status: "", projectId: "", agentCode: "", from: "", to: "" };

const SORTS: { value: string; label: string; sort: TaskListSort; descending: boolean }[] = [
  { value: "created_desc", label: "建立時間（新到舊）", sort: "created_at", descending: true },
  { value: "created_asc", label: "建立時間（舊到新）", sort: "created_at", descending: false },
  { value: "cost_desc", label: "成本（高到低）", sort: "cost_twd", descending: true },
  { value: "tokens_desc", label: "輸入 Token（多到少）", sort: "input_tokens", descending: true },
  { value: "completed_desc", label: "結束時間（新到舊）", sort: "completed_at", descending: true },
];

/** `datetime-local` 的值（本地時間）轉成 ISO 8601（UTC）；空字串或無效值回 undefined。 */
function toIso(value: string): string | undefined {
  if (!value) return undefined;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}

/** 任務管理頁：需要 `ai.tasks.manage` 或 `agents.read`（後者唯讀）。 */
export function TasksAdmin() {
  const { status, me } = useAuth();
  if (status === "loading") return <LoadingState />;
  const permissions = me?.permissions ?? [];
  if (!permissions.includes("ai.tasks.manage") && !permissions.includes("agents.read")) {
    return (
      <ErrorState title="沒有權限檢視任務管理">
        只有 System Admin、IT Admin 與 Auditor 可以查看所有 AI 任務。
      </ErrorState>
    );
  }
  return <TaskList />;
}

export function taskStatusPill(status: TaskStatus) {
  const meta = TASK_STATUS_LABEL[status];
  return <Pill tone={meta.tone}>{meta.label}</Pill>;
}

function TaskList() {
  const [draft, setDraft] = React.useState<Filters>(EMPTY_FILTERS);
  const [applied, setApplied] = React.useState<Filters>(EMPTY_FILTERS);
  const [sortKey, setSortKey] = React.useState(SORTS[0]!.value);
  const [page, setPage] = React.useState(1);

  const projects = useLoader(() => listProjects({ pageSize: 100, includeArchived: true }), []);
  const agents = useLoader(() => listAgents(), []);
  const sort = SORTS.find((item) => item.value === sortKey) ?? SORTS[0]!;
  const query: ListTasksQuery = {
    page,
    pageSize: PAGE_SIZE,
    sort: sort.sort,
    descending: sort.descending,
    status: applied.status,
    projectId: applied.projectId,
    agentCode: applied.agentCode,
    from: toIso(applied.from),
    to: toIso(applied.to),
  };
  const tasks = useLoader(() => listTasks(query), [applied, sortKey, page]);

  const projectList: Project[] = projects.state.status === "ready" ? projects.state.data : [];
  const loadedAgents = agents.state.status === "ready" ? agents.state.data : [];
  // A12（Maintenance Agent）的診斷任務也在這裡；Agent 清單沒回 A12 時補一個選項，才能篩得到。
  const agentList = loadedAgents.some((agent) => agent.code === "A12")
    ? loadedAgents
    : [...loadedAgents, { code: "A12", name: "Maintenance Agent" }];
  const hasFilters = Object.values(applied).some(Boolean);

  function set<K extends keyof Filters>(key: K, value: Filters[K]) {
    setDraft((previous) => ({ ...previous, [key]: value }));
  }
  function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    setApplied(draft);
    setPage(1);
  }
  function onReset() {
    setDraft(EMPTY_FILTERS);
    setApplied(EMPTY_FILTERS);
    setPage(1);
  }

  const total = tasks.state.status === "ready" ? tasks.state.data.meta.total : 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div>
      <form onSubmit={onSubmit} role="search" aria-label="篩選任務" className="mb-3 flex flex-wrap items-end gap-2">
        <div>
          <Label htmlFor="task-status">狀態</Label>
          <Select
            id="task-status"
            value={draft.status}
            onChange={(event) => set("status", event.target.value as TaskStatus | "")}
          >
            <option value="">全部狀態</option>
            {STATUSES.map((value) => (
              <option key={value} value={value}>
                {TASK_STATUS_LABEL[value].label}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="task-project">專案</Label>
          <Select id="task-project" value={draft.projectId} onChange={(event) => set("projectId", event.target.value)}>
            <option value="">全部專案</option>
            {projectList.map((project) => (
              <option key={project.id} value={project.id}>
                {project.name}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="task-agent">Agent</Label>
          <Select id="task-agent" value={draft.agentCode} onChange={(event) => set("agentCode", event.target.value)}>
            <option value="">全部 Agent</option>
            {agentList.map((agent) => (
              <option key={agent.code} value={agent.code}>
                {agent.code} {agent.name}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="task-from">建立時間起</Label>
          <Input id="task-from" type="datetime-local" value={draft.from} onChange={(event) => set("from", event.target.value)} />
        </div>
        <div>
          <Label htmlFor="task-to">建立時間迄</Label>
          <Input id="task-to" type="datetime-local" value={draft.to} onChange={(event) => set("to", event.target.value)} />
        </div>
        <div>
          <Label htmlFor="task-sort">排序</Label>
          <Select
            id="task-sort"
            value={sortKey}
            onChange={(event) => {
              setSortKey(event.target.value);
              setPage(1);
            }}
          >
            {SORTS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </Select>
        </div>
        <Button type="submit" variant="secondary">
          套用篩選
        </Button>
        <Button type="button" variant="text" onClick={onReset}>
          清除
        </Button>
      </form>

      {tasks.state.status === "loading" ? <LoadingState label="正在載入任務…" /> : null}
      {tasks.state.status === "error" ? (
        <ErrorState title="無法載入任務">{describeFailure(tasks.state.result)}</ErrorState>
      ) : null}
      {tasks.state.status === "ready" ? (
        tasks.state.data.items.length === 0 ? (
          <EmptyState title="沒有符合條件的任務">
            {hasFilters ? "換個條件，或清除篩選再試一次。" : "目前還沒有任何 AI 任務。"}
          </EmptyState>
        ) : (
          <>
            <Table aria-label="任務清單">
              <thead>
                <tr>
                  <Th>專案</Th>
                  <Th>發起人</Th>
                  <Th>Agent（階段）</Th>
                  <Th>狀態</Th>
                  <Th>開始</Th>
                  <Th>結束</Th>
                  <Th numeric>Token（輸入／輸出）</Th>
                  <Th numeric>成本</Th>
                </tr>
              </thead>
              <tbody>
                {tasks.state.data.items.map((task) => (
                  <TaskRow key={task.id} task={task} />
                ))}
              </tbody>
            </Table>
            <nav aria-label="分頁" className="mt-3 flex items-center justify-between">
              <span className="text-ink-3">
                共 <span className="data">{total}</span> 筆，第 <span className="data">{page}</span> /{" "}
                <span className="data">{pageCount}</span> 頁
              </span>
              <div className="flex gap-2">
                <Button variant="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                  上一頁
                </Button>
                <Button variant="secondary" disabled={page >= pageCount} onClick={() => setPage(page + 1)}>
                  下一頁
                </Button>
              </div>
            </nav>
          </>
        )
      ) : null}
    </div>
  );
}

function TaskRow({ task }: { task: TaskListItem }) {
  return (
    <Tr data-testid={`task-${task.id}`}>
      <Td>
        <Link href={`/agents/tasks/${task.id}`} className="font-bold underline-offset-2 hover:underline">
          {task.project_name ?? "—（維運診斷）"}
        </Link>
        <span className="block text-xs text-ink-3">{task.name}</span>
        {task.incident_id ? (
          <Link href={`/ops/incidents/${task.incident_id}`} className="block text-xs text-ink-2 underline-offset-2 hover:underline">
            異常紀錄
          </Link>
        ) : null}
      </Td>
      <Td>
        {task.creator_username ?? <span className="text-ink-3">—</span>}
        {task.creator_employee_no ? <span className="data block text-xs text-ink-3">{task.creator_employee_no}</span> : null}
      </Td>
      <Td>
        <span className="data">{task.current_agent_code ?? task.agent_code}</span>
        <span className="block text-xs text-ink-3">{task.current_stage_name ?? "—"}</span>
      </Td>
      <Td>
        {taskStatusPill(task.status)}
        {task.status === "queued" && task.queue_position ? (
          <span className="block text-xs text-ink-3">第 {task.queue_position} 位</span>
        ) : null}
        {task.cancel_requested && task.status === "running" ? (
          <span className="block text-xs text-ink-3">正在取消…</span>
        ) : null}
        {task.error ? <span className="block text-xs text-bad">{task.error.message}</span> : null}
      </Td>
      <Td className="data whitespace-nowrap">{task.started_at ? formatTimestamp(task.started_at) : "—"}</Td>
      <Td className="data whitespace-nowrap">{task.completed_at ? formatTimestamp(task.completed_at) : "—"}</Td>
      <Td numeric>
        {formatTokens(task.input_tokens)} / {formatTokens(task.output_tokens)}
      </Td>
      <Td numeric>{formatCost(task.cost_twd)}</Td>
    </Tr>
  );
}
