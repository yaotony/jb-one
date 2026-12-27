"use client";

import type { GateItem, ReleaseDetail, ReleaseStage } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Label } from "@/components/ui/field";
import { Order, type OrderStage, type OrderStep } from "@/components/ui/order";
import { Pill } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/projects-api";
import { approveRelease, cancelRelease, getRelease, rejectRelease } from "@/lib/releases-api";

import { DASH, DeploymentPill } from "./application-status";
import { compareHref } from "./release-board";
import {
  ChangeClassPill,
  CheckPill,
  GateList,
  ReleaseStatusPill,
  SchemaCheckView,
  ServiceChanges,
  STAGE_LABEL,
  versionArrow,
} from "./release-format";

function approvalSteps(release: ReleaseDetail): OrderStep[] {
  return release.required_stages.map((stage: ReleaseStage) => {
    const decision = release.approvals.find((item) => item.stage === stage);
    let state: OrderStage = "pending";
    if (decision?.decision === "approved") state = "done";
    else if (decision?.decision === "rejected") state = "failed";
    else if (release.current_stage === stage) state = "doing";
    return { id: stage, who: STAGE_LABEL[stage] ?? stage, what: "核准", stage: state };
  });
}

function snapshotGates(release: ReleaseDetail): GateItem[] {
  const gates = release.gate_snapshot?.gates;
  return Array.isArray(gates) ? gates : [];
}

/** 發布申請明細：摘要、核准鏈與紀錄、申請時的閘門快照、部署結果；可核准／退回／取消時有操作區。 */
export function ReleaseDetailView({ releaseId }: { releaseId: string }) {
  const loader = useLoader(() => getRelease(releaseId), [releaseId]);
  const [updated, setUpdated] = React.useState<ReleaseDetail | null>(null);
  const [comment, setComment] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [confirmCancel, setConfirmCancel] = React.useState(false);
  const commentId = React.useId();
  const state = loader.state;

  if (state.status === "loading") {
    return (
      <>
        <PageHeader title="申請明細" />
        <LoadingState label="正在載入申請…" />
      </>
    );
  }
  if (state.status === "error") {
    const notFound = state.result.kind === "http" && state.result.status === 404;
    return (
      <>
        <PageHeader title="申請明細" />
        <ErrorState title={notFound ? "找不到這個申請，或你沒有權限查看" : "無法載入申請"}>
          {notFound ? null : describeFailure(state.result)}{" "}
          <Link href="/applications/releases" className="text-ink-2 underline">
            回到發布核准
          </Link>
        </ErrorState>
      </>
    );
  }

  const release = updated?.id === releaseId ? updated : state.data;
  const compare = release.compare
    ? `/applications/${encodeURIComponent(release.application.id)}?${new URLSearchParams({
        tab: "versions",
        from: release.compare.from_version_id,
        to: release.compare.to_version_id,
      }).toString()}`
    : compareHref(release);
  const gates = snapshotGates(release);
  const snapshot = release.gate_snapshot ?? {};
  const commentText = comment.trim();

  async function act(run: () => ReturnType<typeof approveRelease>) {
    setError(null);
    setBusy(true);
    const result = await run();
    setBusy(false);
    if (!result.ok) {
      setError(describeFailure(result));
      return;
    }
    setUpdated(result.data);
    setComment("");
    setConfirmCancel(false);
  }

  return (
    <>
      <PageHeader
        title="申請明細"
        description={`${release.application.name}（${release.application.code}）${versionArrow(release.base_version, release.version)}`}
      />

      <div className="space-y-5">
        <Copy paper="white" aria-labelledby="release-summary-title">
          <h2 id="release-summary-title" className="mb-3">
            摘要
          </h2>
          <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
            <dt className="text-ink-3">應用</dt>
            <dd>
              <Link href={`/applications/${release.application.id}`} className="text-ink-2 underline">
                {release.application.name}
              </Link>
            </dd>
            <dt className="text-ink-3">版本</dt>
            <dd className="data">{versionArrow(release.base_version, release.version)}</dd>
            <dt className="text-ink-3">變更類型</dt>
            <dd>
              <ChangeClassPill value={release.change_class} />
            </dd>
            <dt className="text-ink-3">狀態</dt>
            <dd>
              <ReleaseStatusPill status={release.status} />
              {release.current_stage ? (
                <span className="ml-2 text-ink-3">等 {STAGE_LABEL[release.current_stage]} 核准</span>
              ) : null}
            </dd>
            <dt className="text-ink-3">申請者</dt>
            <dd>{release.requested_by ? release.requested_by.username : DASH}</dd>
            <dt className="text-ink-3">說明</dt>
            <dd className="whitespace-pre-wrap">{release.note ?? <span className="text-ink-3">{DASH}</span>}</dd>
            <dt className="text-ink-3">掃描／QA</dt>
            <dd className="flex gap-2">
              <CheckPill status={release.scan_status} />
              <CheckPill status={release.qa_status} />
            </dd>
            <dt className="text-ink-3">申請時間</dt>
            <dd className="data">{formatDateTime(release.created_at)}</dd>
            <dt className="text-ink-3">結案時間</dt>
            <dd className="data">{formatDateTime(release.decided_at)}</dd>
            <dt className="text-ink-3">版本比較</dt>
            <dd>
              {compare ? (
                <Link href={compare} className="text-ink-2 underline">
                  比較版本
                </Link>
              ) : (
                <span className="text-ink-3">{DASH}（第一次發布沒有可比較的版本）</span>
              )}
            </dd>
          </dl>
        </Copy>

        <Copy paper="white" aria-labelledby="release-approvals-title">
          <h2 id="release-approvals-title" className="mb-3">
            核准紀錄
          </h2>
          {release.required_stages.length > 0 ? <Order aria-label="核准流程" steps={approvalSteps(release)} className="mb-3" /> : null}
          {release.approvals.length === 0 ? (
            <p className="text-ink-3">還沒有人核准或退回。</p>
          ) : (
            <ul aria-label="核准紀錄" className="space-y-2">
              {release.approvals.map((approval) => (
                <li key={approval.id} className="border-b border-dashed border-rule pb-2 last:border-b-0">
                  <p className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{STAGE_LABEL[approval.stage] ?? approval.stage}</span>
                    <Pill tone={approval.decision === "approved" ? "ok" : "bad"}>
                      {approval.decision === "approved" ? "核准" : "退回"}
                    </Pill>
                    {approval.auto ? <Pill tone="info">自動通過</Pill> : null}
                    <span className="text-ink-3">{approval.approver ? approval.approver.username : "系統"}</span>
                    <span className="data text-ink-3">{formatDateTime(approval.created_at)}</span>
                  </p>
                  {approval.comment ? <p className="mt-1 whitespace-pre-wrap">意見：{approval.comment}</p> : null}
                </li>
              ))}
            </ul>
          )}
        </Copy>

        {release.can_approve || release.can_cancel ? (
          <Copy paper="pink" aria-labelledby="release-actions-title">
            <h2 id="release-actions-title" className="mb-3">
              處理這個申請
            </h2>
            {release.can_approve ? (
              <div className="space-y-2">
                <div>
                  <Label htmlFor={commentId}>意見（核准選填，退回必填）</Label>
                  <textarea
                    id={commentId}
                    className="field-input min-h-20"
                    value={comment}
                    onChange={(event) => setComment(event.target.value)}
                  />
                </div>
                <div className="flex items-center gap-2">
                  <Button
                    disabled={busy}
                    onClick={() => void act(() => approveRelease(release.id, commentText ? { comment: commentText } : {}))}
                  >
                    核准
                  </Button>
                  <Button
                    variant="danger"
                    disabled={busy || commentText === ""}
                    onClick={() => void act(() => rejectRelease(release.id, { comment: commentText }))}
                  >
                    退回
                  </Button>
                  {commentText === "" ? <span className="text-ink-3">退回要填寫意見</span> : null}
                </div>
              </div>
            ) : null}
            {release.can_cancel ? (
              <div className={release.can_approve ? "mt-4 border-t border-dashed border-rule pt-3" : ""}>
                {confirmCancel ? (
                  <div role="group" aria-label="確認取消申請" className="flex flex-wrap items-center gap-3">
                    <p>確定取消這個發布申請？取消後要重新申請。</p>
                    <Button variant="danger" disabled={busy} onClick={() => void act(() => cancelRelease(release.id))}>
                      確認取消
                    </Button>
                    <Button variant="secondary" onClick={() => setConfirmCancel(false)}>
                      先不要
                    </Button>
                  </div>
                ) : (
                  <Button variant="secondary" disabled={busy} onClick={() => setConfirmCancel(true)}>
                    取消申請
                  </Button>
                )}
              </div>
            ) : null}
            {error ? (
              <ErrorState title="操作失敗" className="mt-3">
                {error}
              </ErrorState>
            ) : null}
          </Copy>
        ) : null}

        <Copy paper="white" aria-labelledby="release-deploy-title">
          <h2 id="release-deploy-title" className="mb-3">
            部署結果
          </h2>
          {release.deployment ? (
            <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
              <dt className="text-ink-3">部署版本</dt>
              <dd className="data">v{release.deployment.version}</dd>
              <dt className="text-ink-3">狀態</dt>
              <dd>
                <DeploymentPill status={release.deployment.status} />
              </dd>
              <dt className="text-ink-3">完成時間</dt>
              <dd className="data">{formatDateTime(release.deployment.completed_at)}</dd>
            </dl>
          ) : (
            <p className="text-ink-3">還沒有部署。</p>
          )}
          {release.error_code || release.error_message ? (
            <ErrorState title="發布失敗" className="mt-3">
              {release.error_code ? <p className="data">{release.error_code}</p> : null}
              {release.error_message ? <p>{release.error_message}</p> : null}
            </ErrorState>
          ) : null}
        </Copy>

        <Copy paper="white" aria-labelledby="release-snapshot-title">
          <h2 id="release-snapshot-title" className="mb-1">
            申請時的閘門快照
          </h2>
          <p className="mb-3 text-ink-3">檢查時間 {formatDateTime(snapshot.checked_at ?? null)}</p>
          <GateList gates={gates} label="閘門快照" />
          {snapshot.schema_check !== undefined ? (
            <section aria-label="快照資料結構" className="mt-3">
              <h3 className="mb-1">資料結構</h3>
              <SchemaCheckView check={snapshot.schema_check} label="快照資料結構預覽" />
            </section>
          ) : null}
          {Array.isArray(snapshot.services) && snapshot.services.length > 0 ? (
            <section aria-label="快照服務變更" className="mt-3">
              <h3 className="mb-1">服務變更</h3>
              <ServiceChanges services={snapshot.services} />
            </section>
          ) : null}
        </Copy>
      </div>
    </>
  );
}
