"use client";

import type { AppVersionDetail, AppVersionSummary, Application } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { Button } from "@/components/ui/button";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { getAppVersion, listAppVersions } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";

import { DASH, VersionPill } from "./application-status";
import { DeployConfirm, DeployStatus, useDeploy } from "./application-deploy";
import { Pager } from "./pager";

const PAGE_SIZE = 20;

type DslState =
  | { phase: "loading"; versionId: string }
  | { phase: "ready"; version: AppVersionDetail }
  | { phase: "error"; message: string };

async function loadVersions(id: string, page: number): Promise<ApiResult<{ items: AppVersionSummary[]; total: number }>> {
  const result = await listAppVersions(id, page);
  if (!result.ok) return result;
  return { ...result, data: { items: result.data, total: Number(result.meta.total ?? result.data.length) } };
}

/**
 * 版本分頁：版本列表；「檢視 DSL」在表格下方唯讀顯示 DSL 原文，可複製。
 * `can_manage` 的人可以把版本部署到測試環境（或切回舊版）：按鈕 → 頁內確認 → 輪詢部署結果。
 */
export function ApplicationVersions({
  application,
  onDeployed,
  pollIntervalMs,
}: {
  application: Application;
  onDeployed?: () => void;
  pollIntervalMs?: number;
}) {
  const applicationId = application.id;
  const [page, setPage] = React.useState(1);
  const versions = useLoader(() => loadVersions(applicationId, page), [applicationId, page]);
  const [dsl, setDsl] = React.useState<DslState | null>(null);
  const [copyNotice, setCopyNotice] = React.useState<string | null>(null);
  const [confirming, setConfirming] = React.useState<AppVersionSummary | null>(null);
  const reloadVersions = versions.reload;
  const deploy = useDeploy({
    applicationId,
    pollIntervalMs,
    onDeployed: () => {
      reloadVersions();
      onDeployed?.();
    },
  });

  const currentVersion = application.test_version;
  const isRollback = (version: AppVersionSummary) => currentVersion !== null && version.version < currentVersion;

  function confirmDeploy() {
    if (!confirming) return;
    const target = confirming;
    setConfirming(null);
    void deploy.start(target.id, target.version);
  }

  async function viewDsl(versionId: string) {
    setCopyNotice(null);
    setDsl({ phase: "loading", versionId });
    const result = await getAppVersion(versionId);
    setDsl(result.ok ? { phase: "ready", version: result.data } : { phase: "error", message: describeFailure(result) });
  }

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopyNotice("已複製");
    } catch {
      setCopyNotice("複製失敗，請手動選取");
    }
  }

  const state = versions.state;
  if (state.status === "loading") return <LoadingState label="正在載入版本…" />;
  if (state.status === "error") {
    return <ErrorState title="無法載入版本">{describeFailure(state.result)}</ErrorState>;
  }
  const { items, total } = state.data;
  if (items.length === 0) {
    return <EmptyState title="還沒有版本">AI 開發完成並通過驗證後，版本會出現在這裡。</EmptyState>;
  }

  return (
    <div>
      <Table aria-label="版本列表">
        <thead>
          <tr>
            <Th numeric>版本</Th>
            <Th>來源任務</Th>
            <Th>建立者</Th>
            <Th>狀態</Th>
            <Th>修改摘要</Th>
            <Th>建立時間</Th>
            <Th className="text-right">操作</Th>
          </tr>
        </thead>
        <tbody>
          {items.map((version) => (
            <Tr key={version.id}>
              <Td numeric>v{version.version}</Td>
              <Td>
                {version.source_task_id ? (
                  <Link href={`/agents/tasks/${version.source_task_id}`} className="data text-ink-2 underline">
                    {version.source_task_id.slice(0, 8)}
                  </Link>
                ) : (
                  <span className="text-ink-3">{DASH}</span>
                )}
              </Td>
              <Td>{version.created_by ? version.created_by.username : <span className="text-ink-3">{DASH}</span>}</Td>
              <Td>
                <VersionPill status={version.status} />
              </Td>
              <Td>{version.change_summary ?? <span className="text-ink-3">{DASH}</span>}</Td>
              <Td className="data whitespace-nowrap">{formatDateTime(version.created_at)}</Td>
              <Td className="text-right">
                <div className="flex items-center justify-end gap-1">
                  {version.id === application.test_version_id ? (
                    <Pill tone="info">目前測試版本</Pill>
                  ) : application.can_manage && version.status !== "rejected" ? (
                    <Button
                      variant="secondary"
                      disabled={deploy.busy}
                      aria-label={`${isRollback(version) ? "切回這一版" : "部署到測試環境"} v${version.version}`}
                      onClick={() => {
                        deploy.dismiss();
                        setConfirming(version);
                      }}
                    >
                      {isRollback(version) ? "切回這一版" : "部署到測試環境"}
                    </Button>
                  ) : null}
                  <Button variant="text" onClick={() => void viewDsl(version.id)}>
                    檢視 DSL
                  </Button>
                </div>
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      <Pager page={page} pageSize={PAGE_SIZE} total={total} onPage={setPage} />

      {confirming ? (
        <DeployConfirm
          version={confirming.version}
          rollback={isRollback(confirming)}
          onConfirm={confirmDeploy}
          onCancel={() => setConfirming(null)}
        />
      ) : null}
      {deploy.state ? <DeployStatus state={deploy.state} onDismiss={deploy.dismiss} /> : null}

      {dsl ? (
        <section aria-label="DSL 檢視" className="mt-4 border border-rule bg-paper p-3 rounded-[var(--radius)]">
          {dsl.phase === "loading" ? <LoadingState label="正在載入 DSL…" /> : null}
          {dsl.phase === "error" ? <ErrorState title="無法載入 DSL">{dsl.message}</ErrorState> : null}
          {dsl.phase === "ready" ? (
            <>
              <div className="mb-2 flex items-center justify-between gap-3">
                <h3>
                  <span className="data">v{dsl.version.version}</span> 的 DSL 原文
                </h3>
                <div className="flex gap-2">
                  <Button variant="secondary" onClick={() => void copy(JSON.stringify(dsl.version.dsl, null, 2))}>
                    複製
                  </Button>
                  <Button variant="text" onClick={() => setDsl(null)}>
                    關閉
                  </Button>
                </div>
              </div>
              {copyNotice ? (
                <p role="status" className="mb-2 text-ink-2">
                  {copyNotice}
                </p>
              ) : null}
              <pre
                aria-label="DSL 原文"
                tabIndex={0}
                className="data max-h-[480px] overflow-auto whitespace-pre rounded-[var(--radius)] bg-copy4 p-3"
              >
                {JSON.stringify(dsl.version.dsl, null, 2)}
              </pre>
            </>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}
