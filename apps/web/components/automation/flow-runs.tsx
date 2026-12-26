"use client";

import type { FlowData, RunData } from "@jb-one/shared-types";
import * as React from "react";

import { FailureNotice } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/admin-api";
import { listRuns, rerunFlowRun } from "@/lib/automation-api";

import { RunStatusPill, formatTime, triggerLabel } from "./flow-bits";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

/** 執行紀錄（n8n 回報）：失敗的列在可管理且流程啟用中時可以「重跑」。 */
export function FlowRuns({ flow, refreshKey = 0 }: { flow: FlowData; refreshKey?: number }) {
  const [tick, setTick] = React.useState(0);
  const runs = useLoader(() => listRuns(flow.id, { pageSize: 50 }), [flow.id, refreshKey, tick]);
  const [busyId, setBusyId] = React.useState<string | null>(null);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const canRerun = flow.can_manage && flow.status === "active";

  async function rerun(run: RunData) {
    setBusyId(run.id);
    setFailure(null);
    const result = await rerunFlowRun(run.id);
    setBusyId(null);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setTick((value) => value + 1);
  }

  return (
    <section aria-labelledby="flow-runs-heading" className="mt-6">
      <h2 id="flow-runs-heading" className="mb-2">
        執行紀錄
      </h2>
      {failure ? <FailureNotice result={failure} /> : null}
      {runs.state.status === "loading" ? <LoadingState label="正在載入執行紀錄…" /> : null}
      {runs.state.status === "error" ? (
        <ErrorState title="無法載入執行紀錄">{describeFailure(runs.state.result)}</ErrorState>
      ) : null}
      {runs.state.status === "ready" ? (
        runs.state.data.items.length === 0 ? (
          <EmptyState title="還沒有執行紀錄">n8n 執行流程後回報，這裡就會出現。</EmptyState>
        ) : (
          <Table aria-label="執行紀錄">
            <thead>
              <tr>
                <Th>建立時間</Th>
                <Th>事件</Th>
                <Th>版本</Th>
                <Th>狀態</Th>
                <Th>開始</Th>
                <Th>結束</Th>
                <Th>n8n 執行 ID</Th>
                {canRerun ? (
                  <Th>
                    <span className="sr-only">操作</span>
                  </Th>
                ) : null}
              </tr>
            </thead>
            <tbody>
              {runs.state.data.items.map((run) => (
                <Tr key={run.id} data-testid={`run-${run.id}`}>
                  <Td className="data whitespace-nowrap">{formatTime(run.created_at)}</Td>
                  <Td>
                    {run.event_type ? triggerLabel(run.event_type) : <span className="text-ink-3">—</span>}
                    {run.rerun_of ? <span className="block text-xs text-ink-3">重跑</span> : null}
                  </Td>
                  <Td className="data">{run.flow_version ? `v${run.flow_version}` : "—"}</Td>
                  <Td>
                    <RunStatusPill status={run.status} />
                    {run.error ? <span className="block max-w-80 break-words text-xs text-bad">{run.error}</span> : null}
                  </Td>
                  <Td className="data whitespace-nowrap">{formatTime(run.started_at)}</Td>
                  <Td className="data whitespace-nowrap">{formatTime(run.finished_at)}</Td>
                  <Td className="data">{run.n8n_execution_id ?? "—"}</Td>
                  {canRerun ? (
                    <Td>
                      {run.status === "failed" ? (
                        <Button variant="secondary" disabled={busyId === run.id} onClick={() => void rerun(run)}>
                          重跑
                        </Button>
                      ) : null}
                    </Td>
                  ) : null}
                </Tr>
              ))}
            </tbody>
          </Table>
        )
      ) : null}
    </section>
  );
}
