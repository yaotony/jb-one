"use client";

import type { FlowData, FlowStatus, Project } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useCan } from "@/components/admin/use-can";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import { listFlows } from "@/lib/automation-api";
import { listProjects } from "@/lib/projects-api";

import {
  FLOW_STATUS_LABEL,
  FlowStatusPill,
  LastRunCell,
  RequireAutomationRead,
  TRIGGER_LABEL,
  formatTime,
  triggerLabel,
} from "./flow-bits";

const PAGE_SIZE = 20;

interface Filters {
  projectId: string;
  status: FlowStatus | "";
  trigger: string;
}

const EMPTY: Filters = { projectId: "", status: "", trigger: "" };

/** 自動化中心 › 工作流程：看得到的 Project 的全部流程。 */
export function FlowsList() {
  return (
    <RequireAutomationRead>
      <FlowsTable />
    </RequireAutomationRead>
  );
}

/** 有 automation.manage，或至少一個未封存、可寫入的專案，才能新增流程。 */
export function creatableProjects(projects: Project[], manageAll: boolean): Project[] {
  return projects.filter((project) => project.status !== "archived" && (manageAll || project.can_write));
}

function FlowsTable() {
  const manageAll = useCan("automation.manage");
  const [filters, setFilters] = React.useState<Filters>(EMPTY);
  const [page, setPage] = React.useState(1);
  const projects = useLoader(() => listProjects({ pageSize: 100 }), []);
  const flows = useLoader(
    () =>
      listFlows({
        page,
        pageSize: PAGE_SIZE,
        projectId: filters.projectId,
        status: filters.status,
        triggerEventType: filters.trigger,
      }),
    [filters, page],
  );
  const projectList: Project[] = projects.state.status === "ready" ? projects.state.data : [];
  const canCreate = creatableProjects(projectList, manageAll).length > 0;
  const total = flows.state.status === "ready" ? flows.state.data.meta.total : 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  function set<K extends keyof Filters>(key: K, value: Filters[K]) {
    setFilters((previous) => ({ ...previous, [key]: value }));
    setPage(1);
  }

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div role="search" aria-label="篩選流程" className="flex flex-wrap items-end gap-2">
          <div>
            <Label htmlFor="flow-project">專案</Label>
            <Select id="flow-project" value={filters.projectId} onChange={(event) => set("projectId", event.target.value)}>
              <option value="">全部專案</option>
              {projectList.map((project) => (
                <option key={project.id} value={project.id}>
                  {project.name}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <Label htmlFor="flow-status">狀態</Label>
            <Select
              id="flow-status"
              value={filters.status}
              onChange={(event) => set("status", event.target.value as FlowStatus | "")}
            >
              <option value="">全部狀態</option>
              {(Object.keys(FLOW_STATUS_LABEL) as FlowStatus[]).map((value) => (
                <option key={value} value={value}>
                  {FLOW_STATUS_LABEL[value].label}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <Label htmlFor="flow-trigger">觸發</Label>
            <Select id="flow-trigger" value={filters.trigger} onChange={(event) => set("trigger", event.target.value)}>
              <option value="">全部觸發</option>
              {Object.entries(TRIGGER_LABEL).map(([code, label]) => (
                <option key={code} value={code}>
                  {label}
                </option>
              ))}
            </Select>
          </div>
        </div>
        {canCreate ? (
          <Button asChild>
            <Link href="/automation/flows/new">新增流程</Link>
          </Button>
        ) : null}
      </div>

      {flows.state.status === "loading" ? <LoadingState label="正在載入流程…" /> : null}
      {flows.state.status === "error" ? (
        <ErrorState title="無法載入流程">{describeFailure(flows.state.result)}</ErrorState>
      ) : null}
      {flows.state.status === "ready" ? (
        flows.state.data.items.length === 0 ? (
          <EmptyState title="沒有符合條件的流程">
            {Object.values(filters).some(Boolean) ? "換個條件再試一次。" : "還沒有任何自動化流程。"}
          </EmptyState>
        ) : (
          <>
            <Table aria-label="流程清單">
              <thead>
                <tr>
                  <Th>專案</Th>
                  <Th>名稱</Th>
                  <Th>觸發</Th>
                  <Th>狀態</Th>
                  <Th>最近執行</Th>
                  <Th>下次執行</Th>
                </tr>
              </thead>
              <tbody>
                {flows.state.data.items.map((flow) => (
                  <FlowRow key={flow.id} flow={flow} />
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

function FlowRow({ flow }: { flow: FlowData }) {
  return (
    <Tr data-testid={`flow-${flow.id}`}>
      <Td>{flow.project.name}</Td>
      <Td>
        <Link href={`/automation/flows/${flow.id}`} className="font-bold underline-offset-2 hover:underline">
          {flow.name}
        </Link>
        <span className="data block text-xs text-ink-3">v{flow.current_version}</span>
      </Td>
      <Td>
        {triggerLabel(flow.trigger_event_type)}
        {flow.cron ? <span className="data block text-xs text-ink-3">{flow.cron}</span> : null}
      </Td>
      <Td>
        <FlowStatusPill status={flow.status} />
      </Td>
      <Td>
        <LastRunCell run={flow.last_run} />
      </Td>
      <Td className="data whitespace-nowrap">{formatTime(flow.next_run_at)}</Td>
    </Tr>
  );
}
