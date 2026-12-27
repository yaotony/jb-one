"use client";

import type { DashboardSummary } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";
import { useEffect, useState } from "react";

import { SEVERITIES, SEVERITY_LABEL } from "@/components/ops/ops-format";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { formatBytes } from "@/components/workspace/workspace-format";
import { describeFailure, getDashboardSummary, type AuthedClientOptions } from "@/lib/projects-api";

type FiguresState =
  | { phase: "loading" }
  | { phase: "ready"; summary: DashboardSummary }
  | { phase: "error"; message: string };

function Figure({
  label,
  value,
  testId,
  note,
}: {
  label: string;
  value: React.ReactNode;
  testId: string;
  note?: React.ReactNode;
}) {
  return (
    <div className="figure" data-testid={testId}>
      <dt className="text-ink-2">{label}</dt>
      <dd className="data figure-value">{value}</dd>
      {note ? <dd className="mt-1 text-xs text-ink-3">{note}</dd> : null}
    </div>
  );
}

const isNumber = (value: unknown): value is number => typeof value === "number";
const money = (value: number) => `NT$${value.toLocaleString("zh-TW", { maximumFractionDigits: 0 })}`;

/** 到分鐘的本地時間（例如 2026-12-25 02:30）。 */
function formatMinute(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

const BACKUP_STATUS: Record<string, string> = { succeeded: "成功", failed: "失敗" };

/**
 * Dashboard 上方的數字列：只顯示後端有回的指標。
 * 「我的專案」每個人都有；其餘欄位後端沒回就整格不顯示（不補 0）：
 * 「使用者數」只有管理者；「進行中 AI 任務」「等待我回覆的對話」依 conversations.read；
 * 「本月模型成本／上限」「成功／失敗任務（7 日）」只有 ai.usage.read（管理者，#31）。
 * 「最近一次備份」只有 ops.backups.read，且至少有一筆結束的備份才出現（#46）。
 * 「等我簽核」「我的應用」只有 runtime 取得到時才出現（#84），連到我的待簽頁與應用程式中心。
 * 「本月 QA 通過率」「本月部署」「本月回復」是我看得到的應用的本月數字（P5-f #78），一個應用都看不到時後端不回、整格不顯示；
 * 通過率本月沒有計入的執行時後端回 null，顯示「—」。
 * 「未關閉異常」只有 ops.incidents.read；0 筆是有資料的狀態，顯示「無異常」而不是隱藏（#56）。
 */
export function DashboardFigures({ clientOptions }: { clientOptions?: AuthedClientOptions }) {
  const [state, setState] = useState<FiguresState>({ phase: "loading" });

  useEffect(() => {
    let cancelled = false;
    void getDashboardSummary(clientOptions).then((result) => {
      if (cancelled) return;
      if (!result.ok) {
        setState({ phase: "error", message: describeFailure(result) });
      } else if (typeof result.data?.projects_count !== "number") {
        setState({ phase: "error", message: "後端回應的數字格式不正確" });
      } else {
        setState({ phase: "ready", summary: result.data });
      }
    });
    return () => {
      cancelled = true;
    };
  }, [clientOptions]);

  if (state.phase === "loading") return <LoadingState label="正在載入數字…" className="mb-5" />;
  if (state.phase === "error") {
    return (
      <ErrorState title="無法載入數字" className="mb-5">
        {state.message}
      </ErrorState>
    );
  }

  const { summary } = state;
  return (
    <dl className="figures mb-5" aria-label="我的數字">
      <Figure label="我的專案" value={summary.projects_count} testId="figure-projects" />
      {isNumber(summary.approvals_waiting_me) ? (
        <Figure
          label="等我簽核"
          value={
            <Link href="/applications/inbox" className="underline-offset-2 hover:underline">
              {summary.approvals_waiting_me}
            </Link>
          }
          testId="figure-approvals-waiting"
        />
      ) : null}
      {isNumber(summary.my_apps_count) ? (
        <Figure
          label="我的應用"
          value={
            <Link href="/applications/mine" className="underline-offset-2 hover:underline">
              {summary.my_apps_count}
            </Link>
          }
          testId="figure-my-apps"
        />
      ) : null}
      {summary.qa_pass_rate_month !== undefined ? (
        <Figure
          label="本月 QA 通過率"
          value={isNumber(summary.qa_pass_rate_month) ? `${summary.qa_pass_rate_month.toFixed(1)}%` : "—"}
          testId="figure-qa-pass-rate"
          note={isNumber(summary.qa_pass_rate_month) ? undefined : "本月沒有結束的 QA 執行"}
        />
      ) : null}
      {summary.deployments_month ? (
        <Figure
          label="本月部署"
          value={
            <>
              <span data-testid="deployments-month-test">{summary.deployments_month.test}</span>
              <span className="text-ink-3"> / </span>
              <span data-testid="deployments-month-production">{summary.deployments_month.production}</span>
            </>
          }
          testId="figure-deployments-month"
          note={
            <Link href="/applications/deployments" className="underline-offset-2 hover:underline">
              測試 / 正式（成功，不含回復）
            </Link>
          }
        />
      ) : null}
      {summary.rollbacks_month ? (
        <Figure
          label="本月回復"
          value={
            <>
              <span data-testid="rollbacks-month-auto">{summary.rollbacks_month.auto}</span>
              <span className="text-ink-3"> / </span>
              <span
                data-testid="rollbacks-month-manual"
                className={summary.rollbacks_month.manual > 0 ? "text-bad" : undefined}
              >
                {summary.rollbacks_month.manual}
              </span>
            </>
          }
          testId="figure-rollbacks-month"
          note="自動 / 手動"
        />
      ) : null}
      {isNumber(summary.users_count) ? (
        <Figure label="使用者數" value={summary.users_count} testId="figure-users" />
      ) : null}
      {isNumber(summary.ai_tasks_running) ? (
        <Figure label="進行中 AI 任務" value={summary.ai_tasks_running} testId="figure-ai-running" />
      ) : null}
      {isNumber(summary.conversations_waiting_me) ? (
        <Figure label="等待我回覆的對話" value={summary.conversations_waiting_me} testId="figure-waiting-me" />
      ) : null}
      {isNumber(summary.ai_cost_month_twd) ? (
        <Figure
          label="本月模型成本"
          value={money(summary.ai_cost_month_twd)}
          testId="figure-ai-cost"
          note={isNumber(summary.ai_budget_pct) ? `佔每月上限 ${summary.ai_budget_pct.toFixed(1)}%` : undefined}
        />
      ) : null}
      {summary.ai_tasks_7d ? (
        <Figure
          label="AI 任務（7 日）"
          value={
            <>
              <span data-testid="ai-7d-succeeded">{summary.ai_tasks_7d.succeeded}</span>
              <span className="text-ink-3"> / </span>
              <span data-testid="ai-7d-failed" className={summary.ai_tasks_7d.failed > 0 ? "text-bad" : undefined}>
                {summary.ai_tasks_7d.failed}
              </span>
            </>
          }
          testId="figure-ai-7d"
          note="成功 / 失敗"
        />
      ) : null}
      {summary.last_backup ? (
        <Figure
          label="最近一次備份"
          value={
            <span
              data-testid="last-backup-status"
              className={summary.last_backup.status === "failed" ? "text-bad" : undefined}
            >
              {BACKUP_STATUS[summary.last_backup.status] ?? summary.last_backup.status}
            </span>
          }
          testId="figure-last-backup"
          note={
            <>
              <time dateTime={summary.last_backup.finished_at}>{formatMinute(summary.last_backup.finished_at)}</time>
              {isNumber(summary.last_backup.size_bytes) ? ` · ${formatBytes(summary.last_backup.size_bytes)}` : null}
            </>
          }
        />
      ) : null}
      {summary.open_incidents ? (
        <Figure
          label="未關閉異常"
          value={
            summary.open_incidents.open_total === 0 ? (
              <span data-testid="open-incidents-none" className="text-ok">
                無異常
              </span>
            ) : (
              <Link href="/ops/incidents" data-testid="open-incidents-total" className="underline-offset-2 hover:underline">
                {summary.open_incidents.open_total}
              </Link>
            )
          }
          testId="figure-open-incidents"
          note={
            summary.open_incidents.open_total === 0
              ? undefined
              : SEVERITIES.filter((severity) => summary.open_incidents!.by_severity[severity] > 0)
                  .map((severity) => `${SEVERITY_LABEL[severity].label} ${summary.open_incidents!.by_severity[severity]}`)
                  .join("、")
          }
        />
      ) : null}
    </dl>
  );
}
