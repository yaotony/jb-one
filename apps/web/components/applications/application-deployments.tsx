"use client";

import type { DeploymentSummary } from "@jb-one/shared-types";
import * as React from "react";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { listDeployments } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";

import { DASH, DeploymentPill, ENVIRONMENT_LABEL, TRIGGER_LABEL } from "./application-status";
import { Pager } from "./pager";

const PAGE_SIZE = 20;

async function load(id: string, page: number): Promise<ApiResult<{ items: DeploymentSummary[]; total: number }>> {
  const result = await listDeployments(id, page);
  if (!result.ok) return result;
  return { ...result, data: { items: result.data, total: Number(result.meta.total ?? result.data.length) } };
}

/** 部署紀錄分頁：唯讀（建立部署在「版本」分頁）；有排隊中或部署中的列時，每隔 `pollIntervalMs` 自動重新載入。 */
export function ApplicationDeployments({
  applicationId,
  pollIntervalMs = 2000,
}: {
  applicationId: string;
  pollIntervalMs?: number;
}) {
  const [page, setPage] = React.useState(1);
  const deployments = useLoader(() => load(applicationId, page), [applicationId, page]);
  const state = deployments.state;
  const reload = deployments.reload;
  const hasActive =
    state.status === "ready" && state.data.items.some((item) => item.status === "queued" || item.status === "running");
  React.useEffect(() => {
    if (!hasActive) return;
    const timer = setTimeout(reload, pollIntervalMs);
    return () => clearTimeout(timer);
  }, [hasActive, pollIntervalMs, reload, state]);
  if (state.status === "loading") return <LoadingState label="正在載入部署紀錄…" />;
  if (state.status === "error") return <ErrorState title="無法載入部署紀錄">{describeFailure(state.result)}</ErrorState>;
  const { items, total } = state.data;
  if (items.length === 0) return <EmptyState title="還沒有部署紀錄" />;

  return (
    <div>
      <Table aria-label="部署紀錄">
        <thead>
          <tr>
            <Th numeric>版本</Th>
            <Th>類型</Th>
            <Th>環境</Th>
            <Th>狀態</Th>
            <Th>來源</Th>
            <Th>部署者</Th>
            <Th>開始</Th>
            <Th>完成</Th>
          </tr>
        </thead>
        <tbody>
          {items.map((deployment) => (
            <Tr key={deployment.id}>
              <Td numeric>v{deployment.version}</Td>
              <Td>
                {deployment.rollback_from ? "切回" : "部署"}
                {deployment.rollback_reason ? (
                  <p className="text-[12px] text-ink-3">原因：{deployment.rollback_reason}</p>
                ) : null}
              </Td>
              <Td>{ENVIRONMENT_LABEL[deployment.environment] ?? deployment.environment}</Td>
              <Td>
                <DeploymentPill status={deployment.status} />
              </Td>
              <Td>{TRIGGER_LABEL[deployment.triggered_by] ?? deployment.triggered_by}</Td>
              <Td>{deployment.deployed_by ? deployment.deployed_by.username : <span className="text-ink-3">{DASH}</span>}</Td>
              <Td className="data whitespace-nowrap">{formatDateTime(deployment.started_at)}</Td>
              <Td className="data whitespace-nowrap">{formatDateTime(deployment.completed_at)}</Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      <Pager page={page} pageSize={PAGE_SIZE} total={total} onPage={setPage} />
    </div>
  );
}
