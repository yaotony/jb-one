"use client";

import type {
  AgentTask,
  AutomationDraftRef,
  AutomationTaskResult,
  ConnectionRequiredDetail,
  AutomationConnectionType,
  FlowData,
} from "@jb-one/shared-types";
import { AutomationErrorCode } from "@jb-one/shared-types";
import Link from "next/link";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Pill } from "@/components/ui/pill";
import type { ApiClientOptions } from "@/lib/api-client";
import { confirmFlow, listFlows } from "@/lib/automation-api";
import { describeFailure } from "@/lib/projects-api";

/** 外部連線類型的中文名稱。 */
const CONNECTION_TYPE_LABEL: Record<AutomationConnectionType, string> = {
  smtp: "SMTP 寄信",
  teams_webhook: "Teams Webhook",
  http: "HTTP API",
};

/** 找出 automation 階段子任務。 */
export function automationStage(task: AgentTask): AgentTask | undefined {
  return task.children.find((c) => c.stage === "automation");
}

function isConnectionDetail(value: unknown): value is ConnectionRequiredDetail {
  return typeof value === "object" && value !== null && typeof (value as ConnectionRequiredDetail).key === "string";
}

/** 一條流程的即時狀態（以 `listFlows` 為準；抓不到就用 ref 的 status）。 */
interface LiveFlow {
  status: AutomationDraftRef["status"];
  can_manage: boolean;
  current_version: number | null;
  active_version: number | null;
}

function fromFlowData(flow: FlowData): LiveFlow {
  return {
    status: flow.status,
    can_manage: flow.can_manage,
    current_version: flow.current_version,
    active_version: flow.active_version,
  };
}

/**
 * 工作區右欄「自動化流程草稿」（P6-g2 #72）：列出 automation 階段（A08）寫入的流程草稿，
 * Project Owner 逐條「確認啟用」；流程需要外部連線時，在該列綁定連線後再啟用。
 * 階段 skipped 顯示一行說明，其他狀態（執行中、失敗…）不顯示。
 */
export function AutomationDrafts({
  task,
  projectId,
  clientOptions,
}: {
  task: AgentTask;
  projectId?: string;
  clientOptions?: ApiClientOptions;
}) {
  const child = automationStage(task);
  const result = (child?.result ?? null) as Partial<AutomationTaskResult> | null;
  const flows = child?.status === "succeeded" && Array.isArray(result?.flows) ? result.flows : [];
  const [live, setLive] = useState<Record<string, LiveFlow>>({});
  const flowIds = flows.map((f) => f.id).join(",");

  useEffect(() => {
    if (!flowIds || !projectId) return;
    let cancelled = false;
    void listFlows({ projectId, pageSize: 100 }, clientOptions).then((response) => {
      if (cancelled || !response.ok) return;
      setLive(Object.fromEntries(response.data.items.map((flow) => [flow.id, fromFlowData(flow)])));
    });
    return () => {
      cancelled = true;
    };
  }, [flowIds, projectId, clientOptions]);

  if (child?.status === "skipped") {
    return (
      <p className="text-xs text-ink-3" data-testid="automation-skipped">
        {typeof result?.summary === "string" && result.summary ? result.summary : "需求沒有通知、排程、串接或報表，略過自動化流程"}
      </p>
    );
  }
  if (!flows.length) return null;

  return (
    <section aria-labelledby="automation-drafts-title" data-testid="automation-drafts">
      <h3 id="automation-drafts-title" className="task-subhead">
        自動化流程草稿
      </h3>
      <ul className="artifact-cards" aria-label="自動化流程草稿">
        {flows.map((flow) => (
          <DraftRow
            key={flow.id}
            flow={flow}
            live={live[flow.id]}
            clientOptions={clientOptions}
            onUpdated={(data) => setLive((prev) => ({ ...prev, [flow.id]: fromFlowData(data) }))}
          />
        ))}
      </ul>
    </section>
  );
}

function DraftRow({
  flow,
  live,
  clientOptions,
  onUpdated,
}: {
  flow: AutomationDraftRef;
  live: LiveFlow | undefined;
  clientOptions?: ApiClientOptions;
  onUpdated: (data: FlowData) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [required, setRequired] = useState<ConnectionRequiredDetail[] | null>(null);
  const [picked, setPicked] = useState<Record<string, string>>({});

  const status = live?.status ?? flow.status;
  const canManage = live?.can_manage ?? false;
  const outdated =
    status === "active" &&
    live?.active_version != null &&
    live.current_version != null &&
    live.current_version > live.active_version;
  const showButton = canManage && (status !== "active" || outdated);
  const pill = outdated
    ? { tone: "warn" as const, label: "有新版本待啟用" }
    : status === "active"
      ? { tone: "ok" as const, label: "啟用中" }
      : status === "disabled"
        ? { tone: "warn" as const, label: "已停用" }
        : { tone: "gray" as const, label: "草稿" };

  async function submit(connections?: Record<string, string>) {
    setBusy(true);
    setError(null);
    const response = await confirmFlow(flow.id, connections, clientOptions);
    setBusy(false);
    if (response.ok) {
      setRequired(null);
      onUpdated(response.data);
      return;
    }
    if (response.kind === "http" && response.error.code === AutomationErrorCode.AUTOMATION_CONNECTION_REQUIRED) {
      const details = response.error.details.filter(isConnectionDetail);
      if (details.length) {
        setRequired(details);
        // 預設選第一個候選連線；使用者可再改
        setPicked(
          Object.fromEntries(details.filter((d) => d.candidates?.length).map((d) => [d.key, d.candidates[0]!.id])),
        );
        return;
      }
    }
    setError(describeFailure(response));
  }

  const cron = flow.cron ? `　排程 ${flow.cron}` : "";
  const bindable = required?.length ? required.every((d) => d.candidates?.length) : false;

  return (
    <li className="artifact-card" data-testid={`automation-flow-${flow.id}`} data-status={status}>
      <h4 className="artifact-title flex flex-wrap items-center gap-2">
        {flow.name}
        <Pill tone={pill.tone}>{pill.label}</Pill>
      </h4>
      <p className="artifact-counts data">
        <span>
          觸發：{flow.trigger_label}
          {cron}
        </span>
      </p>
      {flow.summary ? <p className="artifact-summary">{flow.summary}</p> : null}
      {flow.manual_inputs?.length ? (
        <div className="mt-1 text-xs">
          <p className="font-bold text-ink-2">需人工提供</p>
          <ul className="m-0 list-disc pl-4">
            {flow.manual_inputs.map((input, index) => (
              <li key={index}>
                {input.item}
                {input.reason ? <span className="text-ink-3">（{input.reason}）</span> : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {flow.trigger_kept ? (
        <p className="mt-1 text-xs text-ink-3">流程啟用中，觸發條件的變更沒有套用。</p>
      ) : null}

      {required ? (
        <div className="mt-2 space-y-2 text-xs" data-testid={`automation-connections-${flow.id}`}>
          <p className="font-bold text-ink-2">這條流程需要外部連線</p>
          {required.map((detail) => (
            <div key={detail.key} className="space-y-1">
              <p>
                {detail.purpose}　<span className="data text-ink-3">{CONNECTION_TYPE_LABEL[detail.type] ?? detail.type}</span>
              </p>
              {detail.candidates?.length ? (
                <select
                  aria-label={`${detail.purpose}的連線`}
                  className="w-full rounded-[var(--radius)] border border-rule bg-white px-2 py-1"
                  value={picked[detail.key] ?? ""}
                  disabled={busy}
                  onChange={(event) => setPicked((prev) => ({ ...prev, [detail.key]: event.target.value }))}
                >
                  {detail.candidates.map((candidate) => (
                    <option key={candidate.id} value={candidate.id}>
                      {candidate.name}
                    </option>
                  ))}
                </select>
              ) : (
                <p role="status" className="text-ink-2">
                  沒有可用的 {CONNECTION_TYPE_LABEL[detail.type] ?? detail.type} 連線：請 IT Admin 到「自動化中心 › API 整合」建立，並把這個專案加入允許清單。{" "}
                  <Link href="/automation/integrations" className="underline">
                    前往 API 整合
                  </Link>
                </p>
              )}
            </div>
          ))}
          {bindable ? (
            <Button disabled={busy} onClick={() => void submit(picked)}>
              綁定並啟用
            </Button>
          ) : null}
        </div>
      ) : null}

      {error ? (
        <p role="alert" className="task-error mt-2">
          {error}
        </p>
      ) : null}

      <div className="artifact-actions">
        {showButton && !required ? (
          <Button disabled={busy} onClick={() => void submit()}>
            {outdated ? "啟用新版本" : "確認啟用"}
          </Button>
        ) : null}
        <Link href={`/automation/flows/${flow.id}`} className="artifact-link">
          查看流程
        </Link>
      </div>
    </li>
  );
}
