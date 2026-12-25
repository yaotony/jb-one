"use client";

import type { AuditLogItem, UserItem } from "@jb-one/shared-types";
import * as React from "react";

import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import {
  describeFailure,
  listAuditActions,
  listAuditLogs,
  listUsers,
  type ListAuditLogsQuery,
} from "@/lib/admin-api";

import { Select } from "./form-bits";
import { Table, Td, Th, Tr } from "./table";
import { useLoader } from "./use-loader";

const PAGE_SIZE = 50;

interface Filters {
  from: string;
  to: string;
  userId: string;
  action: string;
  resourceType: string;
  requestId: string;
}

const EMPTY_FILTERS: Filters = { from: "", to: "", userId: "", action: "", resourceType: "", requestId: "" };

/** `datetime-local` 的值（本地時間）轉成 ISO 8601（UTC）；空字串或無效值回 undefined。 */
function toIso(value: string): string | undefined {
  if (!value) return undefined;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}

/** 到秒的本地時間，等寬字型顯示。 */
export function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function toQuery(filters: Filters, page: number): ListAuditLogsQuery {
  return {
    page,
    pageSize: PAGE_SIZE,
    from: toIso(filters.from),
    to: toIso(filters.to),
    userId: filters.userId,
    action: filters.action,
    resourceType: filters.resourceType,
    requestId: filters.requestId,
  };
}

/** 稽核頁：只有 `audit_logs.read` 的人能用；其他人顯示無權限（後端同樣會回 403）。 */
export function AuditAdmin() {
  const { status, me } = useAuth();
  if (status === "loading") return <LoadingState />;
  if (!me?.permissions.includes("audit_logs.read")) {
    return (
      <ErrorState title="沒有權限檢視操作稽核">
        只有 System Admin、IT Admin、Auditor 與 Department Admin 可以查看稽核紀錄。
      </ErrorState>
    );
  }
  return <AuditLogs />;
}

function AuditLogs() {
  const [draft, setDraft] = React.useState<Filters>(EMPTY_FILTERS);
  const [applied, setApplied] = React.useState<Filters>(EMPTY_FILTERS);
  const [page, setPage] = React.useState(1);
  const [expanded, setExpanded] = React.useState<ReadonlySet<string>>(new Set());

  const actions = useLoader(() => listAuditActions(), []);
  const users = useLoader(() => listUsers({ pageSize: 100, sort: "employee_no" }), []);
  const logs = useLoader(() => listAuditLogs(toQuery(applied, page)), [applied, page]);

  const actionList = actions.state.status === "ready" ? actions.state.data : [];
  const userList: UserItem[] = users.state.status === "ready" ? users.state.data.items : [];
  const hasFilters = Object.values(applied).some(Boolean);

  function set<K extends keyof Filters>(key: K, value: Filters[K]) {
    setDraft((previous) => ({ ...previous, [key]: value }));
  }

  function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    setApplied(draft);
    setPage(1);
    setExpanded(new Set());
  }

  function onReset() {
    setDraft(EMPTY_FILTERS);
    setApplied(EMPTY_FILTERS);
    setPage(1);
    setExpanded(new Set());
  }

  function toggle(id: string) {
    setExpanded((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  const total = logs.state.status === "ready" ? logs.state.data.meta.total : 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div>
      <form
        onSubmit={onSubmit}
        role="search"
        aria-label="篩選稽核紀錄"
        className="mb-3 flex flex-wrap items-end gap-2"
      >
        <div>
          <Label htmlFor="audit-from">起（含）</Label>
          <Input
            id="audit-from"
            type="datetime-local"
            value={draft.from}
            onChange={(event) => set("from", event.target.value)}
          />
        </div>
        <div>
          <Label htmlFor="audit-to">迄（含）</Label>
          <Input
            id="audit-to"
            type="datetime-local"
            value={draft.to}
            onChange={(event) => set("to", event.target.value)}
          />
        </div>
        <div>
          <Label htmlFor="audit-user">操作者</Label>
          <Select id="audit-user" value={draft.userId} onChange={(event) => set("userId", event.target.value)}>
            <option value="">全部操作者</option>
            {userList.map((user) => (
              <option key={user.id} value={user.id}>
                {user.employee_no} {user.username}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="audit-action">動作類型</Label>
          <Select id="audit-action" value={draft.action} onChange={(event) => set("action", event.target.value)}>
            <option value="">全部動作</option>
            {actionList.map((action) => (
              <option key={action} value={action}>
                {action}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="audit-resource">資源類型</Label>
          <Input
            id="audit-resource"
            placeholder="例如 user、project"
            value={draft.resourceType}
            onChange={(event) => set("resourceType", event.target.value)}
            className="w-40"
          />
        </div>
        <div>
          <Label htmlFor="audit-request">request_id</Label>
          <Input
            id="audit-request"
            value={draft.requestId}
            onChange={(event) => set("requestId", event.target.value)}
            className="data w-72"
          />
        </div>
        <Button type="submit" variant="secondary">
          套用篩選
        </Button>
        <Button type="button" variant="text" onClick={onReset}>
          清除
        </Button>
      </form>

      {logs.state.status === "loading" ? <LoadingState /> : null}
      {logs.state.status === "error" ? (
        <ErrorState title="無法載入稽核紀錄">{describeFailure(logs.state.result)}</ErrorState>
      ) : null}
      {logs.state.status === "ready" ? (
        logs.state.data.items.length === 0 ? (
          <EmptyState title="沒有符合條件的稽核紀錄">
            {hasFilters ? "換個條件，或清除篩選再試一次。" : "目前還沒有任何稽核紀錄。"}
          </EmptyState>
        ) : (
          <>
            <Table aria-label="稽核紀錄">
              <thead>
                <tr>
                  <Th>時間</Th>
                  <Th>操作者</Th>
                  <Th>動作</Th>
                  <Th>資源</Th>
                  <Th>IP</Th>
                  <Th>request_id</Th>
                  <Th className="text-right">細節</Th>
                </tr>
              </thead>
              <tbody>
                {logs.state.data.items.map((log) => (
                  <AuditRows key={log.id} log={log} open={expanded.has(log.id)} onToggle={() => toggle(log.id)} />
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

function AuditRows({ log, open, onToggle }: { log: AuditLogItem; open: boolean; onToggle: () => void }) {
  const detailsId = `audit-details-${log.id}`;
  return (
    <>
      <Tr>
        <Td className="data whitespace-nowrap">{formatTimestamp(log.created_at)}</Td>
        <Td>
          {log.user ? (
            <>
              {log.user.username} <span className="data text-ink-3">{log.user.employee_no}</span>
            </>
          ) : (
            <span className="text-ink-3">系統</span>
          )}
        </Td>
        <Td className="data">{log.action}</Td>
        <Td>
          <span className="data">{log.resource_type}</span>
          {log.resource_id ? <span className="data text-ink-3"> {log.resource_id}</span> : null}
        </Td>
        <Td className="data">{log.ip ?? "—"}</Td>
        <Td className="data break-all">{log.request_id ?? "—"}</Td>
        <Td className="text-right">
          <Button
            variant="text"
            aria-expanded={open}
            aria-controls={detailsId}
            aria-label={`${open ? "收合" : "展開"} ${log.action} 的細節`}
            onClick={onToggle}
          >
            {open ? "收合" : "展開"}
          </Button>
        </Td>
      </Tr>
      {open ? (
        <tr id={detailsId} className="border-b border-dashed border-rule bg-copy4">
          <td colSpan={7} className="px-3 py-2">
            <pre className="data max-h-64 overflow-auto whitespace-pre-wrap break-all">
              {JSON.stringify(log.details, null, 2)}
            </pre>
          </td>
        </tr>
      ) : null}
    </>
  );
}
