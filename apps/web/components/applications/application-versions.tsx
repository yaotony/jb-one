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

import { DASH, DeploymentPill, ENVIRONMENT_LABEL, VersionPill } from "./application-status";
import { DeployConfirm, DeployStatus, useDeploy } from "./application-deploy";
import { Pager } from "./pager";
import { ReleaseRequestDialog } from "./release-request-dialog";
import { ChangeClassPill, ReleaseStatusPill } from "./release-format";
import { VersionQaPill } from "./qa-format";
import { VersionScanPill } from "./security-format";
import { VersionCompare, shortDigest } from "./version-compare";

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
 * 版本分頁：測試環境目前版本、版本列表（DSL 版本與各服務 image digest）；「檢視 DSL」在表格下方唯讀顯示 DSL 原文，可複製。
 * 勾選兩個版本可比較（服務檔案差異與 DSL 差異）。每版另標示掃描、QA、變更類型、最近一筆發布申請與所在環境（P5-f #78），
 * 掃描連到專案的程式碼服務（建置 findings）、QA 連到應用的測試分頁、發布申請連到申請明細。
 * `can_manage` 的人可以把版本部署到測試環境，或回復到舊版（走 rollback 端點）：按鈕 → 頁內確認 → 輪詢部署結果。
 * `showPublish` 時顯示「發布到正式環境」：開啟申請發布對話框（發布目前的測試版本；沒有測試版本時 disabled）。
 */
export function ApplicationVersions({
  application,
  onDeployed,
  pollIntervalMs,
  showPublish = false,
  initialCompare = null,
}: {
  application: Application;
  onDeployed?: () => void;
  pollIntervalMs?: number;
  /** 在版本頁上方顯示「發布到正式環境」（申請發布）。 */
  showPublish?: boolean;
  /** 一進來就開啟的版本比較（發布申請明細的深連結 `?tab=versions&from=&to=`）。 */
  initialCompare?: { from: string; to: string } | null;
}) {
  const applicationId = application.id;
  const [page, setPage] = React.useState(1);
  const versions = useLoader(() => loadVersions(applicationId, page), [applicationId, page]);
  const [dsl, setDsl] = React.useState<DslState | null>(null);
  const [copyNotice, setCopyNotice] = React.useState<string | null>(null);
  const [confirming, setConfirming] = React.useState<AppVersionSummary | null>(null);
  const [selected, setSelected] = React.useState<string[]>([]);
  const [comparing, setComparing] = React.useState<{ from: string; to: string } | null>(initialCompare);
  const [publishing, setPublishing] = React.useState(false);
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
    void deploy.start(target.id, target.version, { rollback: isRollback(target) });
  }

  /** 最多選兩個：選第三個時丟掉最早選的那個。 */
  function toggleSelected(version: AppVersionSummary) {
    setComparing(null);
    setSelected((current) =>
      current.includes(version.id) ? current.filter((id) => id !== version.id) : [...current, version.id].slice(-2),
    );
  }

  function startCompare(items: AppVersionSummary[]) {
    const picked = items.filter((item) => selected.includes(item.id)).sort((a, b) => a.version - b.version);
    if (picked.length !== 2) return;
    setComparing({ from: picked[0]!.id, to: picked[1]!.id });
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
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <p aria-label="測試環境目前版本" className="flex items-center gap-2">
          <span className="text-ink-2">測試環境目前版本</span>
          {application.test_version !== null ? (
            <span className="data font-bold">v{application.test_version}</span>
          ) : (
            <span className="text-ink-3">尚未部署</span>
          )}
          <DeploymentPill status={application.test_environment_status} />
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="secondary" disabled={selected.length !== 2} onClick={() => startCompare(items)}>
            比較所選版本
          </Button>
          {selected.length !== 2 ? <span className="text-ink-3">勾選兩個版本後可比較</span> : null}
          {showPublish ? (
            <>
              <Button
                variant="secondary"
                disabled={!application.test_version_id || publishing}
                onClick={() => setPublishing(true)}
              >
                發布到正式環境
              </Button>
              {!application.test_version_id ? (
                <span className="text-ink-3">先部署一個版本到測試環境才能申請發布</span>
              ) : null}
            </>
          ) : null}
        </div>
      </div>
      <Table aria-label="版本列表">
        <thead>
          <tr>
            <Th>
              <span className="sr-only">選取比較</span>
            </Th>
            <Th numeric>版本</Th>
            <Th>DSL 版本</Th>
            <Th>服務 image digest</Th>
            <Th>來源任務</Th>
            <Th>建立者</Th>
            <Th>狀態</Th>
            <Th>安全掃描</Th>
            <Th>QA</Th>
            <Th>變更類型</Th>
            <Th>發布申請</Th>
            <Th>環境</Th>
            <Th>修改摘要</Th>
            <Th>建立時間</Th>
            <Th className="text-right">操作</Th>
          </tr>
        </thead>
        <tbody>
          {items.map((version) => (
            <Tr key={version.id}>
              <Td>
                <input
                  type="checkbox"
                  aria-label={`選取 v${version.version} 比較`}
                  checked={selected.includes(version.id)}
                  onChange={() => toggleSelected(version)}
                />
              </Td>
              <Td numeric>v{version.version}</Td>
              <Td className="data">{version.dsl_version}</Td>
              <Td>
                {Object.keys(version.services).length ? (
                  <ul className="data space-y-0.5">
                    {Object.entries(version.services).map(([name, digest]) => (
                      <li key={name}>
                        {name} <span className="text-ink-3">{shortDigest(digest)}</span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <span className="text-ink-3">{DASH}</span>
                )}
              </Td>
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
              <Td>
                {version.scan_status === "passed" || version.scan_status === "failed" ? (
                  <Link
                    href={`/projects/${encodeURIComponent(application.project_id)}/application`}
                    aria-label={`查看 v${version.version} 的掃描結果`}
                    className="no-underline"
                  >
                    <VersionScanPill status={version.scan_status} />
                  </Link>
                ) : (
                  <VersionScanPill status={version.scan_status} />
                )}
              </Td>
              <Td>
                {version.qa_status === "not_run" ? (
                  <VersionQaPill status={version.qa_status} />
                ) : (
                  <Link
                    href={`/applications/${encodeURIComponent(applicationId)}?tab=tests`}
                    aria-label={`查看 v${version.version} 的 QA 執行`}
                    className="no-underline"
                  >
                    <VersionQaPill status={version.qa_status} />
                  </Link>
                )}
              </Td>
              <Td>
                <ChangeClassPill value={version.change_class} />
              </Td>
              <Td>
                {version.latest_release ? (
                  <Link
                    href={`/applications/releases/${encodeURIComponent(version.latest_release.id)}`}
                    aria-label={`查看 v${version.version} 的發布申請`}
                    className="no-underline"
                  >
                    <ReleaseStatusPill status={version.latest_release.status} />
                  </Link>
                ) : (
                  <span className="text-ink-3">{DASH}</span>
                )}
              </Td>
              <Td>
                {version.environments.length > 0 ? (
                  <span className="flex flex-wrap gap-1">
                    {version.environments.map((environment) => (
                      <Pill key={environment} tone={environment === "production" ? "ok" : "info"}>
                        {ENVIRONMENT_LABEL[environment] ?? environment}
                      </Pill>
                    ))}
                  </span>
                ) : (
                  <span className="text-ink-3">{DASH}</span>
                )}
              </Td>
              <Td>
                {version.change_summary ? (
                  // 長摘要最多兩行，完整內容放 title（#162）
                  <p className="line-clamp-2 w-[280px] break-words" title={version.change_summary}>
                    {version.change_summary}
                  </p>
                ) : (
                  <span className="text-ink-3">{DASH}</span>
                )}
              </Td>
              <Td className="data whitespace-nowrap">{formatDateTime(version.created_at)}</Td>
              <Td className="text-right">
                <div className="flex items-center justify-end gap-1">
                  {version.id === application.test_version_id ? (
                    <Pill tone="info">目前測試版本</Pill>
                  ) : application.can_manage && version.status !== "rejected" ? (
                    <Button
                      variant="secondary"
                      disabled={deploy.busy}
                      aria-label={`${isRollback(version) ? "回復到這一版" : "部署到測試環境"} v${version.version}`}
                      onClick={() => {
                        deploy.dismiss();
                        setConfirming(version);
                      }}
                    >
                      {isRollback(version) ? "回復到這一版" : "部署到測試環境"}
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

      {publishing && application.test_version_id ? (
        <ReleaseRequestDialog
          applicationId={applicationId}
          versionId={application.test_version_id}
          onClose={() => setPublishing(false)}
        />
      ) : null}

      {comparing ? (
        <VersionCompare
          applicationId={applicationId}
          fromId={comparing.from}
          toId={comparing.to}
          onClose={() => setComparing(null)}
        />
      ) : null}

      {confirming ? (
        <DeployConfirm
          version={confirming.version}
          rollback={isRollback(confirming)}
          onConfirm={confirmDeploy}
          onCancel={() => setConfirming(null)}
        />
      ) : null}
      {deploy.state ? (
        <DeployStatus
          state={deploy.state}
          onDismiss={deploy.dismiss}
          secretsHref={`/projects/${encodeURIComponent(application.project_id)}/application?tab=secrets`}
        />
      ) : null}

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
