"use client";

import type { IncidentItem, IncidentSeverity, IncidentStatus } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import {
  listIncidents,
  subscribeIncidentEvents,
  type IncidentEventsOptions,
  type ListIncidentsQuery,
} from "@/lib/ops-api";

import {
  INCIDENT_STATUSES,
  INCIDENT_STATUS_LABEL,
  IncidentStatusPill,
  SEVERITIES,
  SEVERITY_LABEL,
  SeverityPill,
} from "./ops-format";
import { PermissionGate } from "./permission-gate";

const PAGE_SIZE = 20;

interface Filters {
  severity: IncidentSeverity | "";
  status: IncidentStatus | "";
  service: string;
  applicationId: string;
  from: string;
  to: string;
}

const EMPTY_FILTERS: Filters = { severity: "", status: "", service: "", applicationId: "", from: "", to: "" };

/** `datetime-local` 的值（本地時間）轉成 ISO 8601（UTC）；空字串或無效值回 undefined。 */
function toIso(value: string): string | undefined {
  if (!value) return undefined;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}

/** 異常紀錄列表：需要 `ops.incidents.read`（Auditor 唯讀）。 */
export function IncidentsList({ eventSource }: { eventSource?: IncidentEventsOptions["eventSource"] }) {
  return (
    <PermissionGate anyOf={["ops.incidents.read"]} title="沒有權限檢視異常紀錄">
      {() => <List eventSource={eventSource} />}
    </PermissionGate>
  );
}

function List({ eventSource }: { eventSource?: IncidentEventsOptions["eventSource"] }) {
  const [draft, setDraft] = React.useState<Filters>(EMPTY_FILTERS);
  const [applied, setApplied] = React.useState<Filters>(EMPTY_FILTERS);
  const [page, setPage] = React.useState(1);

  const query: ListIncidentsQuery = {
    page,
    pageSize: PAGE_SIZE,
    severity: applied.severity,
    status: applied.status,
    service: applied.service.trim(),
    applicationId: applied.applicationId.trim(),
    from: toIso(applied.from),
    to: toIso(applied.to),
  };
  const incidents = useLoader(() => listIncidents(query), [applied, page]);

  // 新異常或狀態變動時重新載入目前這一頁（SSE，含斷線重連）。
  const reloadRef = React.useRef(incidents.reload);
  React.useEffect(() => {
    reloadRef.current = incidents.reload;
  });
  React.useEffect(() => subscribeIncidentEvents(() => reloadRef.current(), { eventSource }), [eventSource]);

  const hasFilters = Object.values(applied).some(Boolean);
  const set = <K extends keyof Filters>(key: K, value: Filters[K]) => setDraft((previous) => ({ ...previous, [key]: value }));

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

  const total = incidents.state.status === "ready" ? incidents.state.data.meta.total : 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div>
      <form onSubmit={onSubmit} role="search" aria-label="篩選異常" className="mb-3 flex flex-wrap items-end gap-2">
        <div>
          <Label htmlFor="inc-severity">嚴重度</Label>
          <Select id="inc-severity" value={draft.severity} onChange={(e) => set("severity", e.target.value as IncidentSeverity | "")}>
            <option value="">全部嚴重度</option>
            {SEVERITIES.map((value) => (
              <option key={value} value={value}>
                {SEVERITY_LABEL[value].label}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="inc-status">狀態</Label>
          <Select id="inc-status" value={draft.status} onChange={(e) => set("status", e.target.value as IncidentStatus | "")}>
            <option value="">全部狀態</option>
            {INCIDENT_STATUSES.map((value) => (
              <option key={value} value={value}>
                {INCIDENT_STATUS_LABEL[value].label}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="inc-service">服務</Label>
          <Input id="inc-service" placeholder="例如 api" value={draft.service} onChange={(e) => set("service", e.target.value)} />
        </div>
        <div>
          <Label htmlFor="inc-app">應用 ID</Label>
          <Input id="inc-app" value={draft.applicationId} onChange={(e) => set("applicationId", e.target.value)} />
        </div>
        <div>
          <Label htmlFor="inc-from">時間起</Label>
          <Input id="inc-from" type="datetime-local" value={draft.from} onChange={(e) => set("from", e.target.value)} />
        </div>
        <div>
          <Label htmlFor="inc-to">時間迄</Label>
          <Input id="inc-to" type="datetime-local" value={draft.to} onChange={(e) => set("to", e.target.value)} />
        </div>
        <Button type="submit" variant="secondary">
          套用篩選
        </Button>
        <Button type="button" variant="text" onClick={onReset}>
          清除
        </Button>
      </form>

      {incidents.state.status === "loading" ? <LoadingState label="正在載入異常紀錄…" /> : null}
      {incidents.state.status === "error" ? (
        <ErrorState title="無法載入異常紀錄">{describeFailure(incidents.state.result)}</ErrorState>
      ) : null}
      {incidents.state.status === "ready" ? (
        incidents.state.data.items.length === 0 ? (
          <EmptyState title={hasFilters ? "沒有符合條件的異常" : "目前沒有異常紀錄"}>
            {hasFilters ? "換個條件，或清除篩選再試一次。" : "平台運作正常，告警觸發後會出現在這裡。"}
          </EmptyState>
        ) : (
          <>
            <Table aria-label="異常清單">
              <thead>
                <tr>
                  <Th>嚴重度</Th>
                  <Th>異常</Th>
                  <Th>狀態</Th>
                  <Th>服務／應用</Th>
                  <Th numeric>次數</Th>
                  <Th>最近觸發</Th>
                </tr>
              </thead>
              <tbody>
                {incidents.state.data.items.map((incident) => (
                  <IncidentRow key={incident.id} incident={incident} />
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

function IncidentRow({ incident }: { incident: IncidentItem }) {
  return (
    <Tr data-testid={`incident-${incident.id}`}>
      <Td>
        <SeverityPill severity={incident.severity} />
      </Td>
      <Td>
        <Link href={`/ops/incidents/${incident.id}`} className="font-bold underline-offset-2 hover:underline">
          {incident.title}
        </Link>
        <span className="data block text-xs text-ink-3">{incident.rule_code}</span>
      </Td>
      <Td>
        <IncidentStatusPill status={incident.status} />
        {incident.source_recovered_at && !incident.resolved_at ? (
          <span className="block text-xs text-ink-3">來源已恢復</span>
        ) : null}
      </Td>
      <Td>
        {incident.service ?? <span className="text-ink-3">—</span>}
        {incident.application_id ? <span className="data block text-xs text-ink-3">{incident.application_id}</span> : null}
      </Td>
      <Td numeric>{incident.occurrence_count}</Td>
      <Td className="data whitespace-nowrap">{formatTimestamp(incident.last_seen)}</Td>
    </Tr>
  );
}
