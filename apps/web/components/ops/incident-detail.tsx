"use client";

import type { IncidentDetail as IncidentDetailData, IncidentEvent, IncidentStatus } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { ConfirmBar } from "@/components/admin/form-bits";
import { useLoader } from "@/components/admin/use-loader";
import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/field";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import {
  addIncidentNote,
  assignIncident,
  getIncident,
  listIncidentEvents,
  subscribeIncidentEvents,
  transitionIncident,
  type IncidentAction,
  type IncidentEventsOptions,
} from "@/lib/ops-api";

import { IncidentTimeline } from "./incident-timeline";
import { IncidentStatusPill, SeverityPill } from "./ops-format";
import { PermissionGate } from "./permission-gate";

const CLOSED: readonly IncidentStatus[] = ["resolved", "false_positive"];

/** 動作按鈕：依後端回的 `allowed_transitions`（狀態機）決定哪些出現，且只有 `ops.incidents.manage` 看得到。 */
const TRANSITION_BUTTONS: readonly {
  action: IncidentAction;
  target: IncidentStatus;
  label: string;
  /** 只有從這些狀態出發才顯示（確認只從「待處理」） */
  from?: IncidentStatus;
  variant: "primary" | "secondary" | "danger";
}[] = [
  { action: "acknowledge", target: "acknowledged", label: "確認", from: "open", variant: "primary" },
  { action: "escalate", target: "waiting_human", label: "轉人工處理", variant: "secondary" },
  { action: "resolve", target: "resolved", label: "標記已解決", variant: "secondary" },
  { action: "false-positive", target: "false_positive", label: "標記誤報", variant: "danger" },
];

/** 異常詳情：需要 `ops.incidents.read`；動作需要 `ops.incidents.manage`。 */
export function IncidentDetail({
  incidentId,
  eventSource,
}: {
  incidentId: string;
  eventSource?: IncidentEventsOptions["eventSource"];
}) {
  return (
    <PermissionGate anyOf={["ops.incidents.read"]} title="沒有權限檢視異常紀錄">
      {(permissions) => (
        <Detail incidentId={incidentId} canManage={permissions.includes("ops.incidents.manage")} eventSource={eventSource} />
      )}
    </PermissionGate>
  );
}

function BackLink() {
  return (
    <Link href="/ops/incidents" className="text-ink-2 underline-offset-2 hover:underline">
      回到異常紀錄
    </Link>
  );
}

function Detail({
  incidentId,
  canManage,
  eventSource,
}: {
  incidentId: string;
  canManage: boolean;
  eventSource?: IncidentEventsOptions["eventSource"];
}) {
  const { me } = useAuth();
  const detail = useLoader(() => getIncident(incidentId), [incidentId]);
  const history = useLoader(() => listIncidentEvents(incidentId), [incidentId]);
  const [live, setLive] = React.useState<IncidentEvent[]>([]);

  // SSE：這一筆異常的新事件即時加進時間軸、重新載入詳情（狀態、次數）；斷線自動換 ticket 重連並補發。
  const reloadDetail = React.useRef(detail.reload);
  React.useEffect(() => {
    reloadDetail.current = detail.reload;
  });
  React.useEffect(() => {
    return subscribeIncidentEvents(
      (event) => {
        if (event.incident_id !== incidentId) return;
        // 串流事件多帶 `incident` 摘要；時間軸只用事件本身（IncidentStreamEvent 是 IncidentEvent 的子型別）。
        setLive((previous) => (previous.some((item) => item.id === event.id) ? previous : [...previous, event]));
        reloadDetail.current();
      },
      { eventSource, incidentId },
    );
  }, [incidentId, eventSource]);

  const events = React.useMemo(() => {
    const merged = new Map<number, IncidentEvent>();
    for (const item of history.state.status === "ready" ? history.state.data : []) merged.set(item.id, item);
    for (const item of live) merged.set(item.id, item);
    return [...merged.values()].sort((a, b) => a.id - b.id);
  }, [history.state, live]);

  if (detail.state.status === "loading") return <LoadingState label="正在載入異常…" />;
  if (detail.state.status === "error") {
    return (
      <ErrorState title="無法載入異常" action={<BackLink />}>
        {describeFailure(detail.state.result)}
      </ErrorState>
    );
  }
  const incident = detail.state.data;
  const reloadAll = () => {
    detail.reload();
    history.reload();
  };

  return (
    <div className="space-y-5">
      <p>
        <BackLink />
      </p>

      <section aria-label="異常摘要" className="border border-rule bg-paper p-3 rounded-[var(--radius)]">
        <div className="flex flex-wrap items-center gap-2">
          <SeverityPill severity={incident.severity} />
          <IncidentStatusPill status={incident.status} />
          <h2 className="min-w-0 break-words">{incident.title}</h2>
        </div>
        {incident.summary ? <p className="mt-1 text-ink-2">{incident.summary}</p> : null}
        <dl className="mt-3 grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2 lg:grid-cols-3">
          <Fact label="規則" value={<span className="data">{incident.rule_code}</span>} />
          <Fact label="目標" value={<span className="data break-all">{incident.target}</span>} />
          <Fact label="服務" value={incident.service ?? "—"} />
          <Fact label="應用" value={incident.application_id ? <span className="data">{incident.application_id}</span> : "—"} />
          <Fact label="首次觸發" value={<span className="data">{formatTimestamp(incident.first_seen)}</span>} />
          <Fact label="最近觸發" value={<span className="data">{formatTimestamp(incident.last_seen)}</span>} />
          <Fact label="觸發次數" value={<span className="data">{incident.occurrence_count}</span>} />
          <Fact label="負責人" value={assigneeLabel(incident.assigned_to, me?.id)} />
          {incident.resolved_at ? <Fact label="關閉時間" value={<span className="data">{formatTimestamp(incident.resolved_at)}</span>} /> : null}
        </dl>
        {incident.source_recovered_at && !incident.resolved_at ? (
          <p className="mt-2 text-xs text-ink-3">來源已在 {formatTimestamp(incident.source_recovered_at)} 回報恢復；異常仍需要人確認後關閉。</p>
        ) : null}
        <Diagnosis diagnosis={incident.diagnosis} />
      </section>

      {canManage ? <Actions incident={incident} meId={me?.id ?? ""} onDone={reloadAll} /> : (
        <p className="text-ink-3">你的角色是唯讀（Auditor），不能操作這筆異常。</p>
      )}

      <section aria-label="時間軸">
        <div className="mb-2 flex items-center justify-between gap-2">
          <h2>時間軸</h2>
          <span className="text-xs text-ink-3">新事件會即時出現（斷線時自動重連）</span>
        </div>
        {history.state.status === "loading" ? <LoadingState label="正在載入時間軸…" /> : null}
        {history.state.status === "error" ? (
          <ErrorState title="無法載入時間軸">{describeFailure(history.state.result)}</ErrorState>
        ) : null}
        {history.state.status === "ready" ? <IncidentTimeline events={events} /> : null}
      </section>
    </div>
  );
}

function Fact({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex gap-2">
      <dt className="shrink-0 text-ink-3">{label}</dt>
      <dd className="min-w-0">{value}</dd>
    </div>
  );
}

function assigneeLabel(assignedTo: string | null, meId?: string): React.ReactNode {
  if (!assignedTo) return <span className="text-ink-3">未指派</span>;
  if (assignedTo === meId) return "我";
  return <span className="data">{assignedTo.slice(0, 8)}</span>;
}

/** Maintenance Agent 的診斷（P7-e 才會有）；沒有就不顯示，不放假內容。 */
function Diagnosis({ diagnosis }: { diagnosis: IncidentDetailData["diagnosis"] }) {
  if (!diagnosis) return null;
  const text = (key: string) => (typeof diagnosis[key] === "string" ? (diagnosis[key] as string) : null);
  const conclusion = text("summary") ?? text("root_cause");
  return (
    <div className="mt-3 border-t border-dashed border-rule pt-2" data-testid="diagnosis">
      <p className="font-bold">診斷結論</p>
      <p className="text-ink-2">{conclusion ?? JSON.stringify(diagnosis)}</p>
    </div>
  );
}

function Actions({ incident, meId, onDone }: { incident: IncidentDetailData; meId: string; onDone: () => void }) {
  const [pending, setPending] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [confirm, setConfirm] = React.useState<"false-positive" | null>(null);
  const [note, setNote] = React.useState("");

  const closed = CLOSED.includes(incident.status);

  async function run(key: string, call: () => ReturnType<typeof transitionIncident> | ReturnType<typeof addIncidentNote>) {
    setPending(key);
    setError(null);
    const result = await call();
    setPending(null);
    setConfirm(null);
    if (!result.ok) {
      setError(describeFailure(result));
      return false;
    }
    onDone();
    return true;
  }

  const buttons = TRANSITION_BUTTONS.filter(
    (button) => incident.allowed_transitions.includes(button.target) && (!button.from || button.from === incident.status),
  );
  const canAssignToMe = !closed && incident.assigned_to !== meId;

  return (
    <section aria-label="處置動作" className="border border-rule bg-copy4 p-3 rounded-[var(--radius)]">
      <h2 className="mb-2">處置</h2>
      {confirm === "false-positive" ? (
        <ConfirmBar
          title="確定標記為誤報？"
          confirmLabel="標記誤報"
          busy={pending !== null}
          onCancel={() => setConfirm(null)}
          onConfirm={() => void run("false-positive", () => transitionIncident(incident.id, "false-positive"))}
        >
          誤報會關閉這筆異常；同一告警再次觸發時會開新的一筆。
        </ConfirmBar>
      ) : null}
      <div className="flex flex-wrap gap-2">
        {buttons.map((button) => (
          <Button
            key={button.action}
            variant={button.variant}
            disabled={pending !== null}
            onClick={() =>
              button.action === "false-positive"
                ? setConfirm("false-positive")
                : void run(button.action, () => transitionIncident(incident.id, button.action))
            }
          >
            {button.label}
          </Button>
        ))}
        {canAssignToMe ? (
          <Button
            variant="secondary"
            disabled={pending !== null}
            onClick={() => void run("assign", () => assignIncident(incident.id, { assignee_id: meId }))}
          >
            指派給我
          </Button>
        ) : null}
        {!closed && incident.assigned_to ? (
          <Button
            variant="text"
            disabled={pending !== null}
            onClick={() => void run("unassign", () => assignIncident(incident.id, { assignee_id: null }))}
          >
            取消指派
          </Button>
        ) : null}
        {buttons.length === 0 && closed ? <span className="self-center text-ink-3">這筆異常已關閉。</span> : null}
      </div>

      <form
        className="mt-3"
        onSubmit={(event) => {
          event.preventDefault();
          const text = note.trim();
          if (!text) return;
          void run("note", () => addIncidentNote(incident.id, text)).then((done) => {
            if (done) setNote("");
          });
        }}
      >
        <Label htmlFor="incident-note">備註</Label>
        <textarea
          id="incident-note"
          className="field-input min-h-16"
          maxLength={2000}
          placeholder="記下你查到的線索、處置過程"
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
        <Button type="submit" variant="secondary" className="mt-2" disabled={pending !== null || !note.trim()}>
          加備註
        </Button>
      </form>
      {error ? (
        <p role="alert" className="mt-2 text-bad">
          {error}
        </p>
      ) : null}
    </section>
  );
}
