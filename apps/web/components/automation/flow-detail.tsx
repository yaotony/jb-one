"use client";

import type { AgentFlowInfo, AutomationConnectionType, FlowData } from "@jb-one/shared-types";
import Link from "next/link";
import { useRouter } from "next/navigation";
import * as React from "react";

import { ConfirmBar, FailureNotice } from "@/components/admin/form-bits";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/admin-api";
import { activateFlow, deactivateFlow, deleteFlow, getFlow } from "@/lib/automation-api";
import { describeCron } from "@/lib/cron-describe";

import { FlowStatusPill, LastRunCell, RequireAutomationRead, formatTime, triggerLabel } from "./flow-bits";
import { FlowRuns } from "./flow-runs";
import { FlowVersions } from "./flow-versions";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

/** 流程詳情：基本資料、啟用／停用／刪除、版本、執行紀錄。 */
export function FlowDetail({ flowId }: { flowId: string }) {
  return (
    <RequireAutomationRead>
      <DetailLoader flowId={flowId} />
    </RequireAutomationRead>
  );
}

function DetailLoader({ flowId }: { flowId: string }) {
  const flow = useLoader(() => getFlow(flowId), [flowId]);
  if (flow.state.status === "loading") return <LoadingState />;
  if (flow.state.status === "error") {
    return <ErrorState title="無法載入流程">{describeFailure(flow.state.result)}</ErrorState>;
  }
  return <Detail initial={flow.state.data} />;
}

function Detail({ initial }: { initial: FlowData }) {
  const router = useRouter();
  const [flow, setFlow] = React.useState(initial);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const [warning, setWarning] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [confirmDelete, setConfirmDelete] = React.useState(false);

  const refresh = React.useCallback(async () => {
    const result = await getFlow(flow.id);
    if (result.ok) setFlow(result.data);
  }, [flow.id]);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setFailure(null);
    setWarning(null);
    await action();
    setBusy(false);
  }

  const activate = () =>
    run(async () => {
      const result = await activateFlow(flow.id);
      if (result.ok) setFlow(result.data);
      else setFailure(result);
    });

  const deactivate = () =>
    run(async () => {
      const result = await deactivateFlow(flow.id);
      if (!result.ok) {
        setFailure(result);
        return;
      }
      setFlow(result.data.flow);
      if (!result.data.meta.n8n_synced) {
        setWarning(
          `平台已停用這條流程，不會再送事件給它；但 n8n 沒有同步停用（${result.data.meta.n8n_error ?? "原因不明"}），請 IT Admin 到 n8n 確認。`,
        );
      }
    });

  const remove = () =>
    run(async () => {
      const result = await deleteFlow(flow.id);
      if (result.ok) {
        router.push("/automation/flows");
        return;
      }
      setConfirmDelete(false);
      setFailure(result);
    });

  const cron = flow.cron ? describeCron(flow.cron) : null;
  const outdated = flow.status === "active" && flow.active_version !== null && flow.active_version < flow.current_version;

  return (
    <div>
      <Copy paper="white">
        <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="flex items-center gap-2">
              {flow.name} <FlowStatusPill status={flow.status} />
            </h2>
            {flow.description ? <p className="mt-1 text-ink-2">{flow.description}</p> : null}
          </div>
          {flow.can_manage ? (
            <div className="flex flex-wrap gap-2" aria-label="流程操作">
              {flow.status === "active" ? (
                <>
                  {outdated ? (
                    <Button disabled={busy} onClick={() => void activate()}>
                      重新啟用（套用 v{flow.current_version}）
                    </Button>
                  ) : null}
                  <Button variant="danger" disabled={busy} onClick={() => void deactivate()}>
                    停用
                  </Button>
                </>
              ) : (
                <Button disabled={busy} onClick={() => void activate()}>
                  啟用
                </Button>
              )}
              <Button asChild variant="secondary">
                <Link href={`/automation/flows/${flow.id}/edit`}>編輯基本資料</Link>
              </Button>
              {flow.status !== "active" ? (
                <Button variant="text" disabled={busy} onClick={() => setConfirmDelete(true)}>
                  刪除
                </Button>
              ) : null}
            </div>
          ) : null}
        </div>

        {confirmDelete ? (
          <ConfirmBar
            title={`刪除「${flow.name}」？`}
            confirmLabel="確定刪除"
            busy={busy}
            onConfirm={() => void remove()}
            onCancel={() => setConfirmDelete(false)}
          >
            版本與執行紀錄會一起刪除，無法復原。
          </ConfirmBar>
        ) : null}
        {failure ? <FailureNotice result={failure} /> : null}
        {warning ? (
          <div role="status" className="mb-3 rounded-[var(--radius)] border border-rule bg-copy2 p-3">
            {warning}
          </div>
        ) : null}

        <dl className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2">
          <dt className="text-ink-2">專案</dt>
          <dd>{flow.project.name}</dd>
          <dt className="text-ink-2">觸發</dt>
          <dd>
            {triggerLabel(flow.trigger_event_type)} <span className="data text-ink-3">{flow.trigger_event_type}</span>
          </dd>
          {flow.cron ? (
            <>
              <dt className="text-ink-2">cron</dt>
              <dd>
                <span className="data">{flow.cron}</span>
                {cron?.ok ? <span className="ml-2 text-ink-3">{cron.text}（Asia/Taipei）</span> : null}
              </dd>
              <dt className="text-ink-2">下次執行</dt>
              <dd className="data">{flow.status === "active" ? formatTime(flow.next_run_at) : "未啟用"}</dd>
            </>
          ) : null}
          <dt className="text-ink-2">版本</dt>
          <dd className="data">
            最新 v{flow.current_version}
            {flow.active_version ? `／啟用中 v${flow.active_version}` : ""}
          </dd>
          <dt className="text-ink-2">n8n workflow</dt>
          <dd className="data">{flow.n8n_workflow_id ?? "—"}</dd>
          <dt className="text-ink-2">最近執行</dt>
          <dd>
            <LastRunCell run={flow.last_run} />
          </dd>
          <dt className="text-ink-2">建立</dt>
          <dd>
            {flow.created_by?.username ?? "—"} <span className="data text-ink-3">{formatTime(flow.created_at)}</span>
          </dd>
        </dl>
      </Copy>

      {flow.agent ? <AgentInfo agent={flow.agent} /> : null}

      <FlowVersions flow={flow} onSaved={() => void refresh()} />
      <FlowRuns flow={flow} />
    </div>
  );
}

const CONNECTION_TYPE_LABEL: Record<AutomationConnectionType, string> = {
  smtp: "SMTP 寄信",
  teams_webhook: "Teams Webhook",
  http: "HTTP API",
};

/** AI 產生的流程說明（A08）：摘要、需要的外部連線、需人工提供的項目。 */
function AgentInfo({ agent }: { agent: AgentFlowInfo }) {
  return (
    <Copy paper="white" className="mt-4" data-testid="flow-agent-info">
      <h3 className="mb-2">AI 產生</h3>
      {agent.summary ? <p className="text-ink-2">{agent.summary}</p> : null}
      <dl className="mt-2 grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2">
        <dt className="text-ink-2">外部連線</dt>
        <dd>
          {agent.connections.length ? (
            <ul className="m-0 list-none p-0">
              {agent.connections.map((connection) => (
                <li key={connection.key}>
                  {connection.purpose}
                  <span className="data ml-2 text-ink-3">{CONNECTION_TYPE_LABEL[connection.type] ?? connection.type}</span>
                </li>
              ))}
            </ul>
          ) : (
            "不需要"
          )}
        </dd>
        <dt className="text-ink-2">需人工提供</dt>
        <dd>
          {agent.manual_inputs.length ? (
            <ul className="m-0 list-disc pl-4">
              {agent.manual_inputs.map((input, index) => (
                <li key={index}>
                  {input.item}
                  {input.reason ? <span className="text-ink-3">（{input.reason}）</span> : null}
                </li>
              ))}
            </ul>
          ) : (
            "沒有"
          )}
        </dd>
      </dl>
    </Copy>
  );
}
