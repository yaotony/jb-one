"use client";

import type { DependencyCheck } from "@jb-one/shared-types";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Pill } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { getReady, toDependencyChecks, type ApiClientOptions } from "@/lib/api-client";

type HealthState =
  | { phase: "loading" }
  | { phase: "ready"; checks: DependencyCheck[] }
  | { phase: "unavailable"; message: string; checks: DependencyCheck[] }
  | { phase: "error"; message: string };

const DEPENDENCY_LABEL: Record<string, string> = {
  database: "資料庫（PostgreSQL）",
  redis: "快取（Redis）",
};

function CheckTable({ checks }: { checks: DependencyCheck[] }) {
  return (
    <table className="w-full border-collapse text-left">
      <thead>
        <tr className="text-xs text-ink-2">
          <th scope="col" className="py-1.5 pr-3 font-medium">依賴</th>
          <th scope="col" className="py-1.5 pr-3 font-medium">狀態</th>
          <th scope="col" className="py-1.5 text-right font-medium">延遲</th>
        </tr>
      </thead>
      <tbody>
        {checks.map((check) => (
          <tr key={check.name} className="border-t border-dashed border-rule">
            <td className="py-2 pr-3">
              <span className="data">{check.name}</span>
              <span className="ml-2 text-ink-3">{DEPENDENCY_LABEL[check.name] ?? ""}</span>
            </td>
            <td className="py-2 pr-3">
              <Pill tone={check.status === "ok" ? "ok" : "bad"}>
                {check.status === "ok" ? "ok" : "error"}
              </Pill>
              {check.error ? <span className="data ml-2 text-bad">{check.error}</span> : null}
            </td>
            <td className="data py-2 text-right">
              {check.latency_ms === null ? "—" : `${check.latency_ms} ms`}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

async function fetchHealth(clientOptions?: ApiClientOptions): Promise<HealthState> {
  const result = await getReady(clientOptions);
  if (result.ok) {
    return { phase: "ready", checks: result.data.checks };
  }
  if (result.kind === "http" && result.status === 503) {
    return {
      phase: "unavailable",
      message: result.error.message,
      checks: toDependencyChecks(result.error.details),
    };
  }
  if (result.kind === "http") {
    return { phase: "error", message: `後端回應 ${result.status}：${result.error.message}` };
  }
  if (result.kind === "network") {
    return { phase: "error", message: `無法連線到後端（${result.message}）` };
  }
  return { phase: "error", message: result.message };
}

/** 後端健康狀態：呼叫 /health/ready，顯示每一項依賴的 name／status／latency_ms。 */
export function HealthCard({ clientOptions }: { clientOptions?: ApiClientOptions }) {
  const [state, setState] = useState<HealthState>({ phase: "loading" });

  useEffect(() => {
    let cancelled = false;
    void fetchHealth(clientOptions).then((next) => {
      if (!cancelled) setState(next);
    });
    return () => {
      cancelled = true;
    };
  }, [clientOptions]);

  const recheck = () => {
    setState({ phase: "loading" });
    void fetchHealth(clientOptions).then(setState);
  };

  const paper = state.phase === "unavailable" || state.phase === "error" ? "pink" : "white";

  return (
    <Copy paper={paper} aria-labelledby="health-card-title" data-testid="health-card">
      <div className="mb-3 flex items-center justify-between gap-3">
        <h2 id="health-card-title">後端健康狀態</h2>
        <Button variant="secondary" onClick={recheck} disabled={state.phase === "loading"}>
          重新檢查
        </Button>
      </div>

      {state.phase === "loading" ? <LoadingState label="正在檢查後端…" /> : null}

      {state.phase === "ready" ? (
        <>
          <p className="mb-2">
            <Pill tone="ok">ready</Pill>
            <span className="ml-2 text-ink-3">所有依賴都可用</span>
          </p>
          <CheckTable checks={state.checks} />
        </>
      ) : null}

      {state.phase === "unavailable" ? (
        <>
          <ErrorState title="後端回報有依賴不可用（503）" className="mb-3">
            {state.message}。請確認服務是否啟動，並查看 <span className="data">docker compose logs</span>。
          </ErrorState>
          {state.checks.length > 0 ? <CheckTable checks={state.checks} /> : null}
        </>
      ) : null}

      {state.phase === "error" ? (
        <ErrorState title="無法取得後端健康狀態">
          {state.message}。請確認後端已啟動，且 <span className="data">NEXT_PUBLIC_API_URL</span> 設定正確，然後按「重新檢查」。
        </ErrorState>
      ) : null}
    </Copy>
  );
}
