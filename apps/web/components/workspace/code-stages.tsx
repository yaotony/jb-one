"use client";

import type {
  AgentTask,
  BuildStatus,
  CodePullRequest,
  SpecificationItem,
} from "@jb-one/shared-types";
import Link from "next/link";

import { Pill, type PillTone } from "@/components/ui/pill";
import {
  AWAITING_MERGE_LABEL,
  CODE_PIPELINE,
  CODE_STAGES,
  NEEDS_HUMAN_LABEL,
  TASK_STATUS_LABEL,
  WAITING_SECRETS_LABEL,
  formatCost,
  formatTokens,
  isAwaitingMerge,
  isWaitingSecrets,
  needsHuman,
  waitingSecrets,
} from "./task-format";
import { useCan } from "@/components/admin/use-can";
import { SECRETS_PERMISSION } from "@/components/applications/application-secrets";

/** `pr.opened` 事件帶來的 PR（以服務名稱為 key，重新執行沿用同一個 PR）。 */
export interface PullRequestRef {
  service: string;
  stage: string;
  pr_number: number;
  pr_url: string | null;
  branch: string | null;
}

/** `pr.merged` 事件：測試環境部署階段把 PR 合併到 main（以服務名稱＋PR 編號對應）。 */
export interface MergedPullRequestRef {
  service: string;
  pr_number: number;
  pr_url: string | null;
  merge_commit: string;
}

/** `deploy.completed`／`deploy.rolled_back` 事件帶來的部署結果（工作區通知用）。 */
export type DeployEventRef =
  | { kind: "completed"; key: string; version: number; services: string[] }
  | {
      kind: "rolled_back";
      key: string;
      fromVersion: number;
      toVersion: number;
      /** 回復本身的結果：succeeded／failed */
      result: string;
      reason: string | null;
    };

/** `build.*` 事件帶來的建置進度（以 build_id 為 key）。 */
export interface BuildRef {
  build_id: string;
  service_id: string;
  service_name: string;
  status: BuildStatus;
  attempt: number;
  error_message: string | null;
}

const BUILD_LABEL: Record<BuildStatus, string> = {
  queued: "排隊中",
  building: "建置中",
  checking: "檢查中",
  passed: "通過",
  failed: "失敗",
};

/** 這張工單是不是已經進到程式碼階段（有任何程式碼階段離開了 queued）。 */
export function hasCodeStages(task: AgentTask): boolean {
  return task.children.some(
    (c) => c.implemented && CODE_STAGES.includes(c.stage ?? "") && c.status !== "queued" && c.status !== "not_implemented",
  );
}

function stagePill(task: AgentTask, child: AgentTask): { label: string; tone: PillTone } {
  if (needsHuman(child)) return { label: NEEDS_HUMAN_LABEL, tone: "bad" };
  if (isWaitingSecrets(child)) return { label: WAITING_SECRETS_LABEL, tone: "warn" };
  if (child.stage === "build" && child.status === "succeeded" && isAwaitingMerge(task)) {
    return { label: AWAITING_MERGE_LABEL, tone: "ok" };
  }
  if (child.stage === "deployment" && child.status === "queued" && isAwaitingMerge(task)) {
    return { label: "待合併後部署", tone: "gray" };
  }
  return TASK_STATUS_LABEL[child.status];
}

/** 父任務待合併時帶的 PR 清單（重新整理後還原用）。 */
function resultPullRequests(task: AgentTask): CodePullRequest[] {
  const list = task.result?.pull_requests;
  return Array.isArray(list) ? (list as CodePullRequest[]) : [];
}

function PullRequestLink({
  pr,
  merged = false,
}: {
  pr: { service: string; pr_number: number; pr_url: string | null };
  merged?: boolean;
}) {
  const label = `PR #${pr.pr_number}（${pr.service}）${merged ? "已合併" : ""}`;
  return pr.pr_url ? (
    <a href={pr.pr_url} target="_blank" rel="noopener noreferrer" className="data text-ink-2 underline">
      {label}
    </a>
  ) : (
    <span className="data">{label}</span>
  );
}

/**
 * 右欄「程式碼階段」清單（P4-g）：架構設計→資料庫設計→後端→前端→建置與檢查→測試環境部署。
 * 每階段顯示 Agent、狀態、Token、成本與產物連結（合約文件、PR、建置詳情）。
 */
export function CodeStages({
  task,
  projectId,
  contract,
  pullRequests,
  builds,
  mergedPullRequests = [],
  onOpenDocument,
}: {
  task: AgentTask;
  projectId?: string;
  contract?: SpecificationItem;
  pullRequests: PullRequestRef[];
  builds: BuildRef[];
  mergedPullRequests?: MergedPullRequestRef[];
  onOpenDocument: (doc: SpecificationItem) => void;
}) {
  const canSecrets = useCan(SECRETS_PERMISSION);
  const isMerged = (pr: { service: string; pr_number: number }) =>
    mergedPullRequests.some((m) => m.service === pr.service && m.pr_number === pr.pr_number);
  const children = CODE_PIPELINE.map((stage) => task.children.find((c) => c.stage === stage && c.implemented)).filter(
    (c): c is AgentTask => !!c,
  );
  const fromResult = resultPullRequests(task);

  const prsFor = (stage: string): { service: string; pr_number: number; pr_url: string | null }[] => {
    const live = pullRequests.filter((p) => p.stage === stage);
    if (live.length) return live;
    const kind = stage === "backend" ? "api" : stage === "frontend" ? "page" : null;
    return fromResult.filter((p) => p.kind === kind);
  };

  const buildLinks = (): { id: string; serviceId: string | null; label: string }[] => {
    if (builds.length) {
      return builds.map((b) => ({
        id: b.build_id,
        serviceId: b.service_id,
        label: `${b.service_name} 第 ${b.attempt} 次（${BUILD_LABEL[b.status]}）`,
      }));
    }
    return fromResult.map((p) => ({ id: p.build_id, serviceId: null, label: `${p.service} 第 ${p.attempt} 次（通過）` }));
  };

  return (
    <section aria-labelledby="code-stages-title" data-testid="code-stages">
      <h3 id="code-stages-title" className="task-subhead">
        程式碼階段
      </h3>
      <ul className="code-stages" aria-label="程式碼階段清單">
        {children.map((child) => {
          const pill = stagePill(task, child);
          const stage = child.stage ?? "";
          const prs = stage === "backend" || stage === "frontend" ? prsFor(stage) : [];
          const buildItems = stage === "build" ? buildLinks() : [];
          const quiet = child.status === "skipped" || child.status === "queued";
          return (
            <li key={child.id} data-testid={`code-stage-${stage}`} data-status={child.status}>
              <div className="code-stage-head">
                <span className="font-medium">{child.name}</span>
                <span className="data text-ink-3">{child.agent_code}</span>
                <Pill tone={pill.tone}>{pill.label}</Pill>
              </div>
              {quiet && child.usage.input_tokens + child.usage.output_tokens === 0 ? null : (
                <p className="data code-stage-meta">
                  <span data-testid={`code-stage-${stage}-tokens`}>
                    Token {formatTokens(child.usage.input_tokens)}／{formatTokens(child.usage.output_tokens)}
                  </span>
                  <span data-testid={`code-stage-${stage}-cost`}>{formatCost(child.usage.cost_twd)}</span>
                </p>
              )}
              {stage === "architecture" && contract ? (
                <p className="code-stage-links">
                  <button type="button" className="text-ink-2 underline" onClick={() => onOpenDocument(contract)}>
                    合約文件
                  </button>
                </p>
              ) : null}
              {prs.length ? (
                <p className="code-stage-links">
                  {prs.map((pr) => (
                    <PullRequestLink key={pr.service} pr={pr} merged={isMerged(pr)} />
                  ))}
                </p>
              ) : null}
              {stage === "deployment" && mergedPullRequests.length ? (
                <p className="code-stage-links">
                  {mergedPullRequests.map((pr) => (
                    <PullRequestLink key={`${pr.service}-${pr.pr_number}`} pr={pr} merged />
                  ))}
                </p>
              ) : null}
              {isWaitingSecrets(child) ? (
                <p className="code-stage-links" data-testid="code-stage-secrets">
                  <span>
                    缺少憑證：
                    <span className="data">{(waitingSecrets(task)?.missing ?? []).join("、") || "（見憑證設定）"}</span>
                  </span>
                  {projectId && canSecrets ? (
                    <Link
                      className="text-ink-2 underline"
                      href={`/projects/${encodeURIComponent(projectId)}/application?tab=secrets`}
                    >
                      前往憑證設定
                    </Link>
                  ) : (
                    <span className="text-ink-3">請通知 IT Admin 設定</span>
                  )}
                </p>
              ) : null}
              {buildItems.length && projectId ? (
                <p className="code-stage-links">
                  {buildItems.map((b) => (
                    <Link
                      key={b.id}
                      className="text-ink-2 underline"
                      href={`/projects/${encodeURIComponent(projectId)}/application?build=${encodeURIComponent(b.id)}${
                        b.serviceId ? `&service=${encodeURIComponent(b.serviceId)}` : ""
                      }`}
                    >
                      建置詳情・{b.label}
                    </Link>
                  ))}
                </p>
              ) : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** 通知裡的「前往憑證設定」：有 `app_secrets.manage` 才給連結，否則請對方通知 IT Admin。 */
export function SecretsLink({ projectId }: { projectId?: string }) {
  const canSecrets = useCan(SECRETS_PERMISSION);
  if (projectId && canSecrets) {
    return (
      <>
        {" "}
        <Link className="text-ink-2 underline" href={`/projects/${encodeURIComponent(projectId)}/application?tab=secrets`}>
          前往憑證設定
        </Link>
      </>
    );
  }
  return <span className="text-ink-3"> 請通知 IT Admin 設定。</span>;
}

export interface CodeNotice {
  key: string;
  tone: "ok" | "bad" | "warn";
  title: string;
  text: string;
}

/**
 * 工作區的程式碼階段通知：建置失敗、需要人處理、等待憑證、部署完成、自動退回。
 * 由目前狀態推算：同一服務之後有建置通過就不再提示建置失敗；部署通知來自 `deploy.*` 事件。
 */
export function codeNotices(task: AgentTask, builds: BuildRef[], deploys: DeployEventRef[] = []): CodeNotice[] {
  const notices: CodeNotice[] = [];
  const secrets = waitingSecrets(task);
  if (secrets) {
    notices.push({
      key: "waiting-secrets",
      tone: "warn",
      title: WAITING_SECRETS_LABEL,
      text: `測試環境部署缺少應用憑證${secrets.missing.length ? `：${secrets.missing.join("、")}` : ""}。IT Admin 補齊後，部署會自動接續。`,
    });
  }
  const humanStage = task.children.find(needsHuman);
  if (humanStage) {
    notices.push({
      key: "needs-human",
      tone: "bad",
      title: NEEDS_HUMAN_LABEL,
      text: `${humanStage.name}沒有通過：${humanStage.error?.message ?? task.error?.message ?? "自動修正已達上限"}。PR 已保留、不會合併，請到 Gitea 處理，或在 PR 留意見請 Agent 再試。`,
    });
  }
  const latest = new Map<string, BuildRef>();
  for (const build of builds) latest.set(build.service_id, build);
  for (const build of latest.values()) {
    if (build.status !== "failed") continue;
    notices.push({
      key: `build-failed-${build.service_id}`,
      tone: "warn",
      title: "建置失敗",
      text: `${build.service_name} 第 ${build.attempt} 次建置失敗${build.error_message ? `：${build.error_message}` : ""}`,
    });
  }
  for (const deploy of deploys) {
    if (deploy.kind === "completed") {
      notices.push({
        key: `deploy-${deploy.key}`,
        tone: "ok",
        title: "部署完成",
        text: `v${deploy.version} 已部署到測試環境${deploy.services.length ? `（服務：${deploy.services.join("、")}）` : ""}。`,
      });
    } else {
      notices.push({
        key: `deploy-${deploy.key}`,
        tone: deploy.result === "succeeded" ? "warn" : "bad",
        title: "已自動退回上一版",
        text:
          `v${deploy.fromVersion} 的服務沒有正常啟動，` +
          (deploy.result === "succeeded"
            ? `平台已退回 v${deploy.toVersion}`
            : `退回 v${deploy.toVersion} 也失敗，請到應用程式中心查看部署紀錄`) +
          (deploy.reason ? `：${deploy.reason}` : "。"),
      });
    }
  }
  return notices;
}
