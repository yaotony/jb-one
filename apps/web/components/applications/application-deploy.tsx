"use client";

import type { DeploymentDetail, DeploymentLogEntry } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { ErrorState } from "@/components/ui/state";
import { createDeployment, getDeployment, rollbackTestEnvironment } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";

/** 部署的前端狀態：送出中 → 輪詢中 → 成功／失敗；送出本身被拒（409 等）是 `error`。 */
export type DeployState =
  | { phase: "submitting"; version: number }
  | { phase: "polling"; version: number; deploymentId: string; status: "queued" | "running" }
  | { phase: "succeeded"; version: number }
  | { phase: "failed"; version: number; detail: DeploymentDetail }
  /** 版本缺少應用憑證（P4-f #54）：IT Admin 補齊後平台自動重新部署，這裡停止輪詢 */
  | { phase: "waiting_secrets"; version: number; message: string }
  | { phase: "error"; version: number; message: string };

const DEFAULT_POLL_MS = 2000;

/**
 * 建立部署（或回復）並輪詢到結束（`GET /deployments/{id}` 直到 succeeded／failed）。
 * 成功時呼叫一次 `onDeployed`；元件卸載時停止輪詢。
 */
export function useDeploy({
  applicationId,
  pollIntervalMs = DEFAULT_POLL_MS,
  onDeployed,
}: {
  applicationId: string;
  pollIntervalMs?: number;
  onDeployed?: () => void;
}) {
  const [state, setState] = React.useState<DeployState | null>(null);
  const onDeployedRef = React.useRef(onDeployed);
  React.useEffect(() => {
    onDeployedRef.current = onDeployed;
  });
  const alive = React.useRef(true);
  React.useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const start = React.useCallback(
    async (appVersionId: string, version: number, options: { rollback?: boolean } = {}) => {
      setState({ phase: "submitting", version });
      // 回復走專用端點（P4-f #54）：重新啟動該版本的服務、健康檢查通過才切換
      const created = options.rollback
        ? await rollbackTestEnvironment(applicationId, { app_version_id: appVersionId })
        : await createDeployment(applicationId, { app_version_id: appVersionId, environment: "test" });
      if (!alive.current) return;
      if (!created.ok) {
        setState({ phase: "error", version, message: describeFailure(created) });
        return;
      }
      const deploymentId = created.data.id;
      let status: "queued" | "running" = created.data.status === "running" ? "running" : "queued";
      setState({ phase: "polling", version, deploymentId, status });

      // 輪詢：每次等 pollIntervalMs 再查，直到部署結束或元件卸載
      while (alive.current) {
        await new Promise((resolve) => setTimeout(resolve, pollIntervalMs));
        if (!alive.current) return;
        const polled = await getDeployment(deploymentId);
        if (!alive.current) return;
        if (!polled.ok) {
          setState({ phase: "error", version, message: describeFailure(polled) });
          return;
        }
        const detail = polled.data;
        if (detail.status === "succeeded") {
          setState({ phase: "succeeded", version });
          onDeployedRef.current?.();
          return;
        }
        if (detail.status === "failed") {
          setState({ phase: "failed", version, detail });
          return;
        }
        if (detail.status === "waiting_secrets") {
          const waiting = [...(detail.log ?? [])].reverse().find((entry) => entry.event === "waiting_secrets");
          setState({
            phase: "waiting_secrets",
            version,
            message: waiting?.message ?? "等待應用憑證；IT Admin 填入後會自動重新部署",
          });
          return;
        }
        if (detail.status !== status) {
          status = detail.status;
          setState({ phase: "polling", version, deploymentId, status });
        }
      }
    },
    [applicationId, pollIntervalMs],
  );

  const dismiss = React.useCallback(() => setState(null), []);
  const busy = state?.phase === "submitting" || state?.phase === "polling";
  return { state, start, dismiss, busy };
}

/** 失敗時最後一筆 error 紀錄的訊息（沒有破壞性變更清單時顯示）。 */
function lastErrorMessage(log: DeploymentLogEntry[]): string | null {
  for (let index = log.length - 1; index >= 0; index -= 1) {
    const entry = log[index]!;
    if (entry.level === "error" && entry.message) return entry.message;
  }
  return null;
}

/** 部署進度與結果面板（放在版本表格下方）。 */
export function DeployStatus({
  state,
  onDismiss,
  secretsHref,
}: {
  state: DeployState;
  onDismiss: () => void;
  /** 應用憑證設定頁；等待憑證時顯示連結（只有 `app_secrets.manage` 進得去，其他人看到說明即可）。 */
  secretsHref?: string;
}) {
  const label = `v${state.version}`;

  if (state.phase === "submitting" || state.phase === "polling") {
    const text =
      state.phase === "polling" && state.status === "running"
        ? `正在部署 ${label} 到測試環境…`
        : state.phase === "polling"
          ? `${label} 已排入佇列，等待部署…`
          : `正在送出 ${label} 的部署…`;
    return (
      <Copy paper="pink" aria-label="部署狀態" className="mt-4 p-3">
        <p role="status">{text}</p>
      </Copy>
    );
  }

  if (state.phase === "succeeded") {
    return (
      <Copy paper="yellow" aria-label="部署狀態" className="mt-4 flex items-center justify-between gap-3 p-3">
        <p role="status" className="text-ok">
          {label} 已部署到測試環境
        </p>
        <Button variant="text" onClick={onDismiss}>
          關閉
        </Button>
      </Copy>
    );
  }

  if (state.phase === "waiting_secrets") {
    return (
      <Copy paper="yellow" aria-label="部署狀態" className="mt-4 flex items-center justify-between gap-3 p-3">
        <p role="status">
          {label} 等待應用憑證：{state.message}
          {secretsHref ? (
            <>
              {" "}
              <Link href={secretsHref} className="text-ink-2 underline">
                前往憑證設定
              </Link>
            </>
          ) : null}
        </p>
        <Button variant="text" onClick={onDismiss}>
          關閉
        </Button>
      </Copy>
    );
  }

  if (state.phase === "error") {
    return (
      <div className="mt-4" aria-label="部署狀態">
        <ErrorState
          title={`無法部署 ${label}`}
          action={
            <Button variant="text" onClick={onDismiss}>
              關閉
            </Button>
          }
        >
          {state.message}
        </ErrorState>
      </div>
    );
  }

  const destructive = state.detail.plan.destructive ?? [];
  const fallback = lastErrorMessage(state.detail.log ?? []);
  return (
    <div className="mt-4" aria-label="部署狀態">
      <ErrorState
        title={`${label} 部署失敗`}
        action={
          <Button variant="text" onClick={onDismiss}>
            關閉
          </Button>
        }
      >
        {destructive.length > 0 ? (
          <>
            <p>下列變更會破壞測試環境已有的資料，因此沒有套用：</p>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              {destructive.map((change, index) => (
                <li key={`${change.entity}.${change.field ?? ""}.${change.code}.${index}`}>
                  <span className="data">{change.field ? `${change.entity}.${change.field}` : change.entity}</span>
                  ：{change.message}。建議：{change.suggestion}
                </li>
              ))}
            </ul>
          </>
        ) : (
          <p>{fallback ?? "部署沒有完成，請到「部署紀錄」查看。"}</p>
        )}
      </ErrorState>
    </div>
  );
}

/** 頁內確認列：部署或切回之前再問一次（不用瀏覽器對話框）。 */
export function DeployConfirm({
  version,
  rollback,
  onConfirm,
  onCancel,
}: {
  version: number;
  rollback: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Copy
      paper="pink"
      role="group"
      aria-label="確認部署"
      className="mt-4 flex flex-wrap items-center justify-between gap-3 p-3"
    >
      <p>{rollback ? `確定把測試環境切回 v${version}？資料不會變動。` : `確定把 v${version} 部署到測試環境？`}</p>
      <div className="flex gap-2">
        <Button onClick={onConfirm}>確認</Button>
        <Button variant="secondary" onClick={onCancel}>
          取消
        </Button>
      </div>
    </Copy>
  );
}
