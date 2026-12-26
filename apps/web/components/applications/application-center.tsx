"use client";

import type { Application } from "@jb-one/shared-types";
import Link from "next/link";
import { useEffect, useState } from "react";

import { PageHeader } from "@/components/layout/page-header";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { getProjectApplication } from "@/lib/code-services-api";
import { describeFailure, type AuthedClientOptions } from "@/lib/projects-api";
import { cn } from "@/lib/utils";
import { CodeServicesTab } from "./code-services-tab";

type LoadState =
  | { phase: "loading" }
  | { phase: "ready"; application: Application }
  | { phase: "error"; status: number | null; message: string };

/** 應用程式中心的分頁；目前只有「程式碼服務」，之後的分頁（版本、部署）加在這裡。 */
const TABS = [{ id: "code-services", label: "程式碼服務" }] as const;

export function ApplicationCenter({
  projectId,
  clientOptions,
  initialServiceId,
  initialBuildId,
}: {
  projectId: string;
  clientOptions?: AuthedClientOptions;
  initialServiceId?: string | null;
  initialBuildId?: string | null;
}) {
  const [state, setState] = useState<LoadState>({ phase: "loading" });
  const activeTab: (typeof TABS)[number]["id"] = "code-services";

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
  }, [projectId, clientOptions]);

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
            {TABS.map((tab) => (
              <span
                key={tab.id}
                aria-current={tab.id === activeTab ? "page" : undefined}
                className={cn(
                  "-mb-px border-b-2 px-3 py-1.5",
                  tab.id === activeTab ? "border-ink font-bold text-ink" : "border-transparent text-ink-2",
                )}
              >
                {tab.label}
              </span>
            ))}
          </nav>
          <CodeServicesTab
            applicationId={state.application.id}
            clientOptions={clientOptions}
            initialServiceId={initialServiceId}
            initialBuildId={initialBuildId}
          />
        </>
      ) : null}
    </>
  );
}
