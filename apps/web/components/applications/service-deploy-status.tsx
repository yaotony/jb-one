"use client";

import type { DeploymentServicePlan, DeploymentServiceState, DeploymentSummary } from "@jb-one/shared-types";
import Link from "next/link";
import { useEffect, useState } from "react";

import { useCan } from "@/components/admin/use-can";
import { Copy } from "@/components/ui/copy";
import { Pill, type PillTone } from "@/components/ui/pill";
import { getDeployment, listDeployments } from "@/lib/applications-api";
import type { AuthedClientOptions } from "@/lib/projects-api";

import { DeploymentPill, versionLabel } from "./application-status";
import { SECRETS_PERMISSION } from "./application-secrets";

/** 測試環境的部署狀態：最新一筆部署、目前在跑的服務（最近一次成功部署的 `plan.services`）、缺少的憑證。 */
export interface TestDeployInfo {
  latest: DeploymentSummary | null;
  /** 最近一次成功部署的服務（名稱 → 結果）；沒有成功過為空 */
  services: Record<string, DeploymentServicePlan>;
  /** 最新一筆在等憑證時，還缺的憑證名稱 */
  missingSecrets: string[];
}

export type TestDeployState =
  | { phase: "loading" }
  | { phase: "ready"; info: TestDeployInfo }
  | { phase: "error" };

/** 載入測試環境的部署狀態；失敗只影響這一區，不擋住程式碼服務分頁。 */
export function useTestDeployInfo(applicationId: string, clientOptions?: AuthedClientOptions): TestDeployState {
  const [state, setState] = useState<TestDeployState>({ phase: "loading" });

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const list = await listDeployments(applicationId, 1, clientOptions);
      if (cancelled) return;
      if (!list.ok) {
        setState({ phase: "error" });
        return;
      }
      const latest = list.data[0] ?? null;
      const succeeded = list.data.find((item) => item.status === "succeeded") ?? null;
      let services: Record<string, DeploymentServicePlan> = {};
      let missingSecrets: string[] = [];
      if (succeeded) {
        const detail = await getDeployment(succeeded.id, clientOptions);
        if (cancelled) return;
        if (detail.ok) services = detail.data.plan.services ?? {};
      }
      if (latest && latest.status === "waiting_secrets") {
        const detail = await getDeployment(latest.id, clientOptions);
        if (cancelled) return;
        if (detail.ok) {
          const entry = [...(detail.data.log ?? [])].reverse().find((item) => item.event === "waiting_secrets");
          missingSecrets = entry?.missing_secrets ?? [];
        }
      }
      setState({ phase: "ready", info: { latest, services, missingSecrets } });
    })();
    return () => {
      cancelled = true;
    };
  }, [applicationId, clientOptions]);

  return state;
}

const SERVICE_STATE_LABEL: Record<string, { label: string; tone: PillTone }> = {
  healthy: { label: "運作中", tone: "ok" },
  reused: { label: "運作中（沿用）", tone: "ok" },
  unhealthy: { label: "健康檢查失敗", tone: "bad" },
  start_failed: { label: "啟動失敗", tone: "bad" },
  not_started: { label: "未啟動", tone: "gray" },
};

export function ServiceStatePill({ status }: { status: DeploymentServiceState }) {
  const entry = SERVICE_STATE_LABEL[status] ?? { label: status, tone: "gray" as PillTone };
  return <Pill tone={entry.tone}>{entry.label}</Pill>;
}

/** 平台代理路徑：瀏覽器帶登入權杖呼叫；服務本身在內部網路，沒有對外網址。 */
export function proxyPath(applicationCode: string, serviceName: string): string {
  return `/api/v1/apps/${encodeURIComponent(applicationCode)}/svc/${encodeURIComponent(serviceName)}/`;
}

/**
 * 「測試環境部署」區塊：最新部署狀態（含「等待憑證」）與預覽說明。
 * 後端沒有預覽網址端點：服務在 `code-services` 內部網路，使用者只能走平台代理路徑，所以這裡只顯示代理路徑。
 */
export function TestDeploySection({
  state,
  projectId,
  onOpenSecrets,
}: {
  state: TestDeployState;
  projectId?: string;
  onOpenSecrets?: () => void;
}) {
  const canSecrets = useCan(SECRETS_PERMISSION);
  if (state.phase === "loading") return null;
  if (state.phase === "error") {
    return <p className="text-ink-3">無法載入測試環境的部署狀態，服務狀態與預覽路徑暫時不顯示。</p>;
  }
  const { latest, missingSecrets } = state.info;
  if (!latest) return null;
  const waiting = latest.status === "waiting_secrets";
  return (
    <Copy
      paper={waiting ? "pink" : "blue"}
      aria-label="測試環境部署"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 p-3"
    >
      <span className="text-ink-2">測試環境部署</span>
      <span className="data font-bold">{versionLabel(latest.version)}</span>
      <DeploymentPill status={latest.status} />
      {waiting ? (
        <span>
          缺少憑證
          {missingSecrets.length ? (
            <>
              ：<span className="data">{missingSecrets.join("、")}</span>
            </>
          ) : null}
          ；補齊後會自動重新部署。
          {canSecrets ? (
            onOpenSecrets ? (
              <button type="button" className="text-ink-2 underline" onClick={onOpenSecrets}>
                前往憑證設定
              </button>
            ) : projectId ? (
              <Link href={`/projects/${encodeURIComponent(projectId)}/application?tab=secrets`} className="text-ink-2 underline">
                前往憑證設定
              </Link>
            ) : null
          ) : (
            <span className="text-ink-3">請通知 IT Admin 設定。</span>
          )}
        </span>
      ) : null}
    </Copy>
  );
}
