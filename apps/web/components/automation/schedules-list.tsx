"use client";

import type { FlowData } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import { listFlows } from "@/lib/automation-api";
import { describeCron } from "@/lib/cron-describe";

import { FlowStatusPill, LastRunCell, RequireAutomationRead, formatTime } from "./flow-bits";

/** 自動化中心 › 排程管理：排程型流程，依下次執行時間排序。 */
export function SchedulesList() {
  return (
    <RequireAutomationRead>
      <SchedulesTable />
    </RequireAutomationRead>
  );
}

function SchedulesTable() {
  const flows = useLoader(() => listFlows({ hasSchedule: true, pageSize: 100 }), []);
  if (flows.state.status === "loading") return <LoadingState label="正在載入排程…" />;
  if (flows.state.status === "error") {
    return <ErrorState title="無法載入排程">{describeFailure(flows.state.result)}</ErrorState>;
  }
  const { items, meta } = flows.state.data;
  if (items.length === 0) {
    return <EmptyState title="還沒有排程流程">新增流程時把觸發選成「排程」並填 cron。</EmptyState>;
  }
  return (
    <>
      <p className="mb-2 text-ink-3">
        cron 以 <span className="data">{meta.schedule_timezone}</span> 解讀；下次執行時間以你電腦的時區顯示。
        平台每 30 秒檢查一次，停機期間錯過的不補發。
      </p>
      <Table aria-label="排程清單">
        <thead>
          <tr>
            <Th>專案</Th>
            <Th>名稱</Th>
            <Th>cron</Th>
            <Th>狀態</Th>
            <Th>下次執行</Th>
            <Th>最近執行</Th>
          </tr>
        </thead>
        <tbody>
          {items.map((flow) => (
            <ScheduleRow key={flow.id} flow={flow} />
          ))}
        </tbody>
      </Table>
    </>
  );
}

function ScheduleRow({ flow }: { flow: FlowData }) {
  const described = flow.cron ? describeCron(flow.cron) : null;
  return (
    <Tr data-testid={`schedule-${flow.id}`}>
      <Td>{flow.project.name}</Td>
      <Td>
        <Link href={`/automation/flows/${flow.id}`} className="font-bold underline-offset-2 hover:underline">
          {flow.name}
        </Link>
      </Td>
      <Td>
        <span className="data">{flow.cron}</span>
        {described ? (
          <span className="block text-xs text-ink-3">{described.ok ? described.text : described.error}</span>
        ) : null}
      </Td>
      <Td>
        <FlowStatusPill status={flow.status} />
      </Td>
      <Td className="data whitespace-nowrap">
        {flow.status === "active" ? formatTime(flow.next_run_at) : <span className="text-ink-3">未啟用</span>}
      </Td>
      <Td>
        <LastRunCell run={flow.last_run} />
      </Td>
    </Tr>
  );
}
