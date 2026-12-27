"use client";

import type { Application, DeploymentSummary, Release } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { listProductionDeployments } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";
import { listApplicationReleases } from "@/lib/releases-api";

import { DASH, DeploymentPill, TRIGGER_LABEL } from "./application-status";
import { Pager } from "./pager";
import { ProductionRollbackDialog } from "./production-rollback-dialog";
import { ChangeClassPill, ReleaseStatusPill, STAGE_LABEL, versionArrow } from "./release-format";

const PAGE_SIZE = 20;

async function loadReleases(id: string, page: number): Promise<ApiResult<{ items: Release[]; total: number }>> {
  const result = await listApplicationReleases(id, page, PAGE_SIZE);
  if (!result.ok) return result;
  return { ...result, data: { items: result.data, total: Number(result.meta.total ?? result.data.length) } };
}

async function loadDeployments(id: string): Promise<ApiResult<DeploymentSummary[]>> {
  const result = await listProductionDeployments(id);
  if (!result.ok) return result;
  return { ...result, data: result.data.filter((item) => item.environment === "production") };
}

/** 能回復的版本：曾在正式環境部署成功、而且不是目前的正式版本。依版本號由新到舊。 */
export function rollbackCandidates(
  deployments: DeploymentSummary[],
  currentVersionId: string | null,
): { id: string; version: number }[] {
  const seen = new Map<string, number>();
  for (const item of deployments) {
    if (item.status === "succeeded" && item.app_version_id !== currentVersionId) {
      seen.set(item.app_version_id, item.version);
    }
  }
  return [...seen.entries()].map(([id, version]) => ({ id, version })).sort((a, b) => b.version - a.version);
}

/** 發布分頁：這個應用的發布申請、正式環境的部署紀錄、手動回復（`can_manage` 才有按鈕）。 */
export function ApplicationReleases({
  application,
  onRolledBack,
}: {
  application: Application;
  /** 回復排入後呼叫（讓外層重新載入應用）。 */
  onRolledBack?: () => void;
}) {
  const [page, setPage] = React.useState(1);
  const releases = useLoader(() => loadReleases(application.id, page), [application.id, page]);
  const deployments = useLoader(() => loadDeployments(application.id), [application.id]);
  const [rollbackTarget, setRollbackTarget] = React.useState<{ id: string; version: number } | null>(null);
  const reloadDeployments = deployments.reload;

  const deploymentState = deployments.state;
  const candidates =
    deploymentState.status === "ready" ? rollbackCandidates(deploymentState.data, application.current_version_id) : [];

  return (
    <div className="space-y-6">
      <section aria-labelledby="app-releases-title">
        <h2 id="app-releases-title" className="mb-2">
          發布申請
        </h2>
        <ReleaseList state={releases.state} page={page} onPage={setPage} />
      </section>

      <section aria-labelledby="app-prod-deployments-title">
        <h2 id="app-prod-deployments-title" className="mb-2">
          正式環境部署紀錄
        </h2>
        {deploymentState.status === "loading" ? <LoadingState label="正在載入部署紀錄…" /> : null}
        {deploymentState.status === "error" ? (
          <ErrorState title="無法載入部署紀錄">{describeFailure(deploymentState.result)}</ErrorState>
        ) : null}
        {deploymentState.status === "ready" ? (
          deploymentState.data.length === 0 ? (
            <EmptyState title="還沒有正式環境的部署紀錄" />
          ) : (
            <Table aria-label="正式環境部署紀錄">
              <thead>
                <tr>
                  <Th numeric>版本</Th>
                  <Th>類型</Th>
                  <Th>狀態</Th>
                  <Th>來源</Th>
                  <Th>部署者</Th>
                  <Th>完成</Th>
                </tr>
              </thead>
              <tbody>
                {deploymentState.data.map((item) => (
                  <Tr key={item.id}>
                    <Td numeric>v{item.version}</Td>
                    <Td>
                      {item.rollback_from ? "回復" : "部署"}
                      {item.rollback_reason ? (
                        <p className="text-[12px] text-ink-3">原因：{item.rollback_reason}</p>
                      ) : null}
                    </Td>
                    <Td>
                      <DeploymentPill status={item.status} />
                    </Td>
                    <Td>{TRIGGER_LABEL[item.triggered_by] ?? item.triggered_by}</Td>
                    <Td>{item.deployed_by ? item.deployed_by.username : <span className="text-ink-3">{DASH}</span>}</Td>
                    <Td className="data whitespace-nowrap">{formatDateTime(item.completed_at)}</Td>
                  </Tr>
                ))}
              </tbody>
            </Table>
          )
        ) : null}
      </section>

      {application.can_manage ? (
        <section aria-labelledby="app-rollback-title">
          <h2 id="app-rollback-title" className="mb-2">
            手動回復
          </h2>
          {deploymentState.status !== "ready" ? null : candidates.length === 0 ? (
            <p className="text-ink-3">沒有可以回復的版本（只能回復到曾在正式環境部署成功、且不是目前正式版本的版本）。</p>
          ) : (
            <ul aria-label="可回復的版本" className="space-y-1.5">
              {candidates.map((candidate) => (
                <li key={candidate.id} className="flex items-center gap-3">
                  <span className="data font-bold">v{candidate.version}</span>
                  <Button
                    variant="secondary"
                    aria-label={`回復到這個版本 v${candidate.version}`}
                    onClick={() => setRollbackTarget(candidate)}
                  >
                    回復到這個版本
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {rollbackTarget ? (
            <ProductionRollbackDialog
              key={rollbackTarget.id}
              applicationId={application.id}
              versionId={rollbackTarget.id}
              versionNumber={rollbackTarget.version}
              onClose={() => setRollbackTarget(null)}
              onQueued={() => {
                reloadDeployments();
                onRolledBack?.();
              }}
            />
          ) : null}
        </section>
      ) : null}
    </div>
  );
}

function ReleaseList({
  state,
  page,
  onPage,
}: {
  state: ReturnType<typeof useLoader<{ items: Release[]; total: number }>>["state"];
  page: number;
  onPage: (page: number) => void;
}) {
  if (state.status === "loading") return <LoadingState label="正在載入發布申請…" />;
  if (state.status === "error") return <ErrorState title="無法載入發布申請">{describeFailure(state.result)}</ErrorState>;
  const { items, total } = state.data;
  if (items.length === 0) return <EmptyState title="還沒有發布申請" />;
  return (
    <div>
      <Table aria-label="發布申請">
        <thead>
          <tr>
            <Th>版本</Th>
            <Th>變更類型</Th>
            <Th>狀態</Th>
            <Th>申請者</Th>
            <Th>申請時間</Th>
            <Th className="text-right">操作</Th>
          </tr>
        </thead>
        <tbody>
          {items.map((release) => (
            <Tr key={release.id}>
              <Td className="data whitespace-nowrap">{versionArrow(release.base_version, release.version)}</Td>
              <Td>
                <ChangeClassPill value={release.change_class} />
              </Td>
              <Td>
                <ReleaseStatusPill status={release.status} />
                {release.current_stage ? (
                  <p className="text-[12px] text-ink-3">等 {STAGE_LABEL[release.current_stage]}</p>
                ) : null}
              </Td>
              <Td>{release.requested_by ? release.requested_by.username : <span className="text-ink-3">{DASH}</span>}</Td>
              <Td className="data whitespace-nowrap">{formatDateTime(release.created_at)}</Td>
              <Td className="text-right">
                <Link href={`/applications/releases/${release.id}`} className="text-ink-2 underline">
                  查看申請
                </Link>
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      <Pager page={page} pageSize={PAGE_SIZE} total={total} onPage={onPage} />
    </div>
  );
}
