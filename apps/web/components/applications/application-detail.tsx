"use client";

import type { Application } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { useCan } from "@/components/admin/use-can";
import { useLoader } from "@/components/admin/use-loader";
import { PageHeader } from "@/components/layout/page-header";
import { appHref } from "@/components/runtime/navigation";
import { Button } from "@/components/ui/button";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { getApplication } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";
import { cn } from "@/lib/utils";

import { applicationStatusLabel } from "./application-status";
import { ApplicationApi } from "./application-api";
import { ApplicationDeployments } from "./application-deployments";
import { ApplicationOverview } from "./application-overview";
import { ApplicationReleases } from "./application-releases";
import { ApplicationRoles } from "./application-roles";
import { ApplicationSecrets, SECRETS_PERMISSION } from "./application-secrets";
import { ApplicationTests } from "./application-tests";
import { ApplicationVersions } from "./application-versions";
import { ReleaseRequestDialog } from "./release-request-dialog";
import { TestDataReset } from "./test-data-reset";

const TABS = [
  { id: "overview", label: "概覽" },
  { id: "versions", label: "版本" },
  { id: "deployments", label: "部署紀錄" },
  { id: "tests", label: "測試" },
  { id: "releases", label: "發布" },
  { id: "roles", label: "應用角色指派" },
  { id: "api", label: "API" },
  /** 只有 `app_secrets.manage` 看得到 */
  { id: "secrets", label: "憑證設定" },
] as const;

type TabId = (typeof TABS)[number]["id"];

/** 應用明細：概覽、版本、部署紀錄、測試（QA）、發布、應用角色指派、API（OpenAPI 文件、API 金鑰與呼叫紀錄；`?tab=api` 可直接開啟）分頁，加上有 `app_secrets.manage` 才看得到的憑證設定（頁內切換）。 */
export function ApplicationDetail({
  applicationId,
  pollIntervalMs,
  initialTab,
  initialCompare = null,
  initialRunId = null,
}: {
  applicationId: string;
  /** 部署輪詢間隔（毫秒）；預設 2000，測試用。 */
  pollIntervalMs?: number;
  /** `?tab=`：開啟時選取的分頁；不認得的值回到概覽。 */
  initialTab?: string | null;
  /** `?tab=versions&from=&to=`：開啟時直接顯示的版本比較。 */
  initialCompare?: { from: string; to: string } | null;
  /** `?tab=tests&run=`：開啟時直接顯示的 QA 執行明細。 */
  initialRunId?: string | null;
}) {
  const loader = useLoader(() => getApplication(applicationId), [applicationId]);
  const [tab, setTab] = React.useState<TabId>(() => TABS.find((item) => item.id === initialTab)?.id ?? "overview");
  const [updated, setUpdated] = React.useState<Application | null>(null);
  const [resetOpen, setResetOpen] = React.useState(false);
  const [publishOpen, setPublishOpen] = React.useState(false);
  const baseId = React.useId();
  const canSecrets = useCan(SECRETS_PERMISSION);
  const visibleTabs = TABS.filter((item) => item.id !== "secrets" || canSecrets);

  const state = loader.state;
  if (state.status === "loading") {
    return (
      <>
        <PageHeader title="應用明細" />
        <LoadingState label="正在載入應用…" />
      </>
    );
  }
  if (state.status === "error") {
    const notFound = state.result.kind === "http" && state.result.status === 404;
    return (
      <>
        <PageHeader title="應用明細" />
        <ErrorState title={notFound ? "找不到這個應用，或你沒有權限查看" : "無法載入應用"}>
          {notFound ? null : describeFailure(state.result)}{" "}
          <Link href="/applications" className="text-ink-2 underline">
            回到應用列表
          </Link>
        </ErrorState>
      </>
    );
  }

  const application = updated?.id === applicationId ? updated : state.data;
  const reloadApplication = loader.reload;
  // 部署成功後測試版本與狀態都變了：丟掉本地的修改暫存，重新向後端取得
  function onDeployed() {
    setUpdated(null);
    reloadApplication();
  }

  return (
    <>
      <PageHeader
        title={application.name}
        description={`代碼 ${application.code}・狀態 ${applicationStatusLabel(application.status)}`}
      />
      <div className="-mt-2 mb-4 flex flex-wrap items-center justify-end gap-3">
        {application.test_version_id ? (
          <Button variant="secondary" asChild>
            <Link href={appHref(application.code, "test")}>開啟測試環境</Link>
          </Button>
        ) : null}
        {application.status === "published" ? (
          <Button variant="secondary" asChild>
            <Link href={appHref(application.code, "production")}>開啟正式環境</Link>
          </Button>
        ) : null}
        {application.can_manage && application.test_version_id ? (
          <Button variant="secondary" disabled={resetOpen} onClick={() => setResetOpen(true)}>
            重設測試資料
          </Button>
        ) : null}
        <Button
          variant="secondary"
          disabled={!application.test_version_id || publishOpen}
          onClick={() => setPublishOpen(true)}
        >
          申請發布
        </Button>
        {!application.test_version_id ? (
          <span className="text-ink-3">先部署一個版本到測試環境才能申請發布</span>
        ) : null}
      </div>

      {publishOpen && application.test_version_id ? (
        <ReleaseRequestDialog
          applicationId={application.id}
          versionId={application.test_version_id}
          onClose={() => setPublishOpen(false)}
        />
      ) : null}

      {resetOpen && application.can_manage && application.test_version_id ? (
        <TestDataReset application={application} onClose={() => setResetOpen(false)} />
      ) : null}

      <div role="tablist" aria-label="應用明細分頁" className="mb-4 flex gap-1 border-b border-dashed border-rule">
        {visibleTabs.map((item) => {
          const selected = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              id={`${baseId}-tab-${item.id}`}
              aria-selected={selected}
              aria-controls={`${baseId}-panel-${item.id}`}
              onClick={() => setTab(item.id)}
              className={cn(
                "-mb-px border-b-2 px-3 py-1.5 text-ink-2 hover:text-ink",
                selected ? "border-ink font-bold text-ink" : "border-transparent",
              )}
            >
              {item.label}
            </button>
          );
        })}
      </div>

      <div role="tabpanel" id={`${baseId}-panel-${tab}`} aria-labelledby={`${baseId}-tab-${tab}`}>
        {tab === "overview" ? <ApplicationOverview application={application} onUpdated={setUpdated} /> : null}
        {tab === "versions" ? (
          <ApplicationVersions
            application={application}
            onDeployed={onDeployed}
            pollIntervalMs={pollIntervalMs}
            initialCompare={initialCompare}
          />
        ) : null}
        {tab === "deployments" ? <ApplicationDeployments applicationId={application.id} pollIntervalMs={pollIntervalMs} /> : null}
        {tab === "tests" ? (
          <ApplicationTests application={application} initialRunId={initialRunId} pollIntervalMs={pollIntervalMs} />
        ) : null}
        {tab === "releases" ? <ApplicationReleases application={application} onRolledBack={onDeployed} /> : null}
        {tab === "roles" ? <ApplicationRoles applicationId={application.id} /> : null}
        {tab === "api" ? <ApplicationApi application={application} /> : null}
        {tab === "secrets" ? <ApplicationSecrets applicationId={application.id} /> : null}
      </div>
    </>
  );
}
