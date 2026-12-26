"use client";

import type { Application } from "@jb-one/shared-types";
import Link from "next/link";
import { useEffect, useState } from "react";

import { useCan } from "@/components/admin/use-can";
import { PageHeader } from "@/components/layout/page-header";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { getProjectApplication } from "@/lib/code-services-api";
import { describeFailure, type AuthedClientOptions } from "@/lib/projects-api";
import { cn } from "@/lib/utils";
import { ApplicationSecrets, SECRETS_PERMISSION } from "./application-secrets";
import { ApplicationVersions } from "./application-versions";
import { CodeServicesTab } from "./code-services-tab";

type LoadState =
  | { phase: "loading" }
  | { phase: "ready"; application: Application }
  | { phase: "error"; status: number | null; message: string };

/** 應用程式中心的分頁：程式碼服務、版本，加上有 `app_secrets.manage` 才看得到的憑證設定。 */
const TABS = [
  { id: "code-services", label: "程式碼服務" },
  { id: "versions", label: "版本" },
  { id: "secrets", label: "憑證設定" },
] as const;

export type ApplicationCenterTab = (typeof TABS)[number]["id"];

export function parseCenterTab(value: string | null | undefined): ApplicationCenterTab {
  return TABS.find((tab) => tab.id === value)?.id ?? "code-services";
}

export function ApplicationCenter({
  projectId,
  clientOptions,
  initialServiceId,
  initialBuildId,
  initialTab,
}: {
  projectId: string;
  clientOptions?: AuthedClientOptions;
  initialServiceId?: string | null;
  initialBuildId?: string | null;
  /** `?tab=`：versions、secrets；其他值回到程式碼服務 */
  initialTab?: string | null;
}) {
  const [state, setState] = useState<LoadState>({ phase: "loading" });
  const [activeTab, setActiveTab] = useState<ApplicationCenterTab>(() => parseCenterTab(initialTab));
  const [reloadKey, setReloadKey] = useState(0);
  const canSecrets = useCan(SECRETS_PERMISSION);
  const visibleTabs = TABS.filter((tab) => tab.id !== "secrets" || canSecrets || activeTab === "secrets");

  useEffect(() => {
    let cancelled = false;
    void getProjectApplication(projectId, clientOptions).then((result) => {
      if (cancelled) return;
      setState(
        result.ok
          ? { phase: "ready", application: result.data }
          : { phase: "error", status: result.kind === "http" ? result.status : null, message: describeFailure(result) },
      );
    });
    return () => {
      cancelled = true;
    };
  }, [projectId, clientOptions, reloadKey]);

  return (
    <>
      <PageHeader title="應用程式中心" />
      {state.phase === "loading" ? <LoadingState label="正在載入應用…" /> : null}
      {state.phase === "error" ? (
        <ErrorState title={state.status === 404 ? "找不到這個應用" : "無法載入應用"}>
          {state.status === 404 ? "這個專案還沒有應用，或你不是專案成員。" : state.message}{" "}
          <Link href={`/projects/${encodeURIComponent(projectId)}`} className="text-ink-2 underline">
            回到專案明細
          </Link>
        </ErrorState>
      ) : null}
      {state.phase === "ready" ? (
        <>
          <nav aria-label="應用程式中心分頁" className="mb-4 flex gap-1 border-b border-dashed border-rule">
            {visibleTabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                aria-current={tab.id === activeTab ? "page" : undefined}
                onClick={() => setActiveTab(tab.id)}
                className={cn(
                  "-mb-px border-b-2 px-3 py-1.5 hover:text-ink",
                  tab.id === activeTab ? "border-ink font-bold text-ink" : "border-transparent text-ink-2",
                )}
              >
                {tab.label}
              </button>
            ))}
          </nav>
          {activeTab === "code-services" ? (
            <CodeServicesTab
              applicationId={state.application.id}
              applicationCode={state.application.code}
              clientOptions={clientOptions}
              initialServiceId={initialServiceId}
              initialBuildId={initialBuildId}
              onOpenSecrets={() => setActiveTab("secrets")}
            />
          ) : null}
          {activeTab === "versions" ? (
            <ApplicationVersions
              application={state.application}
              onDeployed={() => setReloadKey((key) => key + 1)}
              showPublish
            />
          ) : null}
          {activeTab === "secrets" ? <ApplicationSecrets applicationId={state.application.id} /> : null}
        </>
      ) : null}
    </>
  );
}
