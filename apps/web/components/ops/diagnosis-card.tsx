import type { IncidentDiagnosis } from "@jb-one/shared-types";
import Link from "next/link";
import type * as React from "react";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { Pill } from "@/components/ui/pill";

import {
  DIAGNOSIS_CATEGORY_LABEL,
  EVIDENCE_SOURCE_LABEL,
  MAINTENANCE_DECISION_LABEL,
  REMEDIATION_ACTION_NAME,
  REMEDIATION_STATUS_LABEL,
  TRIGGERED_BY_LABEL,
} from "./ops-format";

/** 動作名稱：已知白名單用中文名稱，其餘退回代碼。 */
export const actionName = (code: string | null) => (code ? (REMEDIATION_ACTION_NAME[code] ?? code) : "—");

/**
 * Maintenance Agent（A12）的診斷結論卡片；沒有診斷就不顯示（不放假內容）。
 * 診斷未完成、自動修復暫停都要明講，避免使用者以為「沒有診斷」＝「沒有問題」。
 */
export function DiagnosisCard({ diagnosis }: { diagnosis: IncidentDiagnosis | null }) {
  if (!diagnosis) return null;
  const conclusion = diagnosis.diagnosis;
  return (
    <div className="mt-3 space-y-2 border-t border-dashed border-rule pt-2" data-testid="diagnosis">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-bold">診斷結論</p>
        {diagnosis.status === "incomplete" ? <Pill tone="warn">診斷未完成</Pill> : null}
        {diagnosis.auto_remediation === "paused" ? <Pill tone="gray">自動修復已暫停，只提供診斷</Pill> : null}
        <span className="text-xs text-ink-3">更新於 {formatTimestamp(diagnosis.updated_at)}</span>
        {diagnosis.task_id ? (
          <Link href={`/agents/tasks/${diagnosis.task_id}`} className="text-xs text-ink-2 underline-offset-2 hover:underline">
            查看診斷任務
          </Link>
        ) : null}
      </div>

      {diagnosis.status === "incomplete" ? (
        <p className="text-warn" role="note">
          診斷未完成{diagnosis.incomplete_reason ? `：${diagnosis.incomplete_reason}` : "。"}
          可以按「重新診斷」再試一次，或交人工處理。
        </p>
      ) : null}

      {conclusion ? (
        <>
          <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
            <Row label="分類" value={DIAGNOSIS_CATEGORY_LABEL[conclusion.category] ?? conclusion.category} />
            <Row label="信心" value={<span className="data">{Math.round(conclusion.confidence * 100)}%</span>} />
          </dl>
          <p className="text-ink-2">{conclusion.summary}</p>
          <dl className="space-y-1 text-sm">
            <Row label="根因" value={conclusion.root_cause} />
            <Row label="影響範圍" value={conclusion.impact} />
          </dl>
          {conclusion.evidence.length > 0 ? (
            <div>
              <p className="text-sm text-ink-3">證據</p>
              <ul className="list-disc pl-5 text-sm" aria-label="診斷證據">
                {conclusion.evidence.map((item, index) => (
                  <li key={index}>
                    <Pill tone="gray">{EVIDENCE_SOURCE_LABEL[item.source] ?? item.source}</Pill> {item.detail}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </>
      ) : null}

      {diagnosis.decision ? (
        <p className="text-sm">
          <span className="text-ink-3">處置決定　</span>
          <span className="font-bold">{MAINTENANCE_DECISION_LABEL[diagnosis.decision] ?? diagnosis.decision}</span>
          {diagnosis.decision === "needs_data" && diagnosis.needs_data_reason ? `：${diagnosis.needs_data_reason}` : null}
        </p>
      ) : null}

      {diagnosis.recommended_actions.length > 0 ? (
        <div>
          <p className="text-sm text-ink-3">建議處置</p>
          <ul className="space-y-1 text-sm" aria-label="建議處置">
            {diagnosis.recommended_actions.map((action, index) => (
              <li key={index} className="rounded-[var(--radius)] border border-dashed border-rule p-2">
                {action.action_code ? (
                  <p>
                    <span className="font-bold">{actionName(action.action_code)}</span>{" "}
                    <span className="data text-ink-3">{action.action_code}</span>
                    {action.target ? (
                      <>
                        {" → "}
                        <span className="data break-all">{action.target}</span>
                      </>
                    ) : null}
                  </p>
                ) : null}
                <p className="text-ink-2">{action.reason}</p>
                {action.manual_steps.length > 0 ? (
                  <ol className="mt-1 list-decimal pl-5" aria-label="人工處置步驟">
                    {action.manual_steps.map((step, stepIndex) => (
                      <li key={stepIndex}>{step}</li>
                    ))}
                  </ol>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {diagnosis.executed_actions.length > 0 ? (
        <div>
          <p className="text-sm text-ink-3">已執行的動作</p>
          <ul className="space-y-1 text-sm" aria-label="已執行的動作">
            {diagnosis.executed_actions.map((action) => {
              const status = REMEDIATION_STATUS_LABEL[action.status] ?? { label: action.status, tone: "gray" as const };
              return (
                <li key={action.remediation_id} className="flex flex-wrap items-center gap-2">
                  <Pill tone={status.tone}>{status.label}</Pill>
                  <span className="font-bold">{actionName(action.action_code)}</span>
                  <span className="data break-all text-ink-3">{action.target}</span>
                  <span className="text-ink-3">（{TRIGGERED_BY_LABEL[action.triggered_by] ?? action.triggered_by}）</span>
                  {action.summary ? <span className="text-ink-2">{action.summary}</span> : null}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function Row({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex gap-2">
      <dt className="shrink-0 text-ink-3">{label}</dt>
      <dd className="min-w-0 break-words">{value}</dd>
    </div>
  );
}
