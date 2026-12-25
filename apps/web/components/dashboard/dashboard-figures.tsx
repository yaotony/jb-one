"use client";

import type { DashboardSummary } from "@jb-one/shared-types";
import { useEffect, useState } from "react";

import { ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure, getDashboardSummary, type AuthedClientOptions } from "@/lib/projects-api";

type FiguresState =
  | { phase: "loading" }
  | { phase: "ready"; summary: DashboardSummary }
  | { phase: "error"; message: string };

function Figure({ label, value, testId }: { label: string; value: number; testId: string }) {
  return (
    <div className="figure" data-testid={testId}>
      <dt className="text-ink-2">{label}</dt>
      <dd className="data figure-value">{value}</dd>
    </div>
  );
}

/**
 * Dashboard 上方的數字列：只顯示後端有回的指標。
 * 「我的專案」每個人都有；「使用者數」只有管理者的回應才有，沒有就不顯示（不補 0）。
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
      {typeof summary.users_count === "number" ? (
        <Figure label="使用者數" value={summary.users_count} testId="figure-users" />
      ) : null}
    </dl>
  );
}
