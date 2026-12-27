import type {
  AppVersionStatus,
  ApplicationStatus,
  DeploymentEnvironment,
  DeploymentStatus,
  DeploymentTrigger,
  RepoProvisionStatus,
} from "@jb-one/shared-types";

import { Pill, type PillTone } from "@/components/ui/pill";

/** 沒資料一律顯示「—」（DESIGN.md：不顯示沒有資料的指標）。 */
export const DASH = "—";

const DEPLOYMENT_LABEL: Record<DeploymentStatus, string> = {
  succeeded: "已部署",
  running: "部署中",
  queued: "排隊中",
  failed: "部署失敗",
  waiting_secrets: "等待憑證",
};
const DEPLOYMENT_TONE: Record<DeploymentStatus, PillTone> = {
  succeeded: "ok",
  running: "info",
  queued: "gray",
  failed: "bad",
  waiting_secrets: "warn",
};

/** 部署狀態膠囊；null（沒有部署）顯示「—」。 */
export function DeploymentPill({ status }: { status: DeploymentStatus | null }) {
  if (status === null) return <span className="text-ink-3">{DASH}</span>;
  return <Pill tone={DEPLOYMENT_TONE[status] ?? "gray"}>{DEPLOYMENT_LABEL[status] ?? status}</Pill>;
}

const VERSION_LABEL: Record<AppVersionStatus, string> = {
  validated: "已驗證",
  deployed: "已部署",
  superseded: "已取代",
  rejected: "未通過",
};
const VERSION_TONE: Record<AppVersionStatus, PillTone> = {
  validated: "info",
  deployed: "ok",
  superseded: "gray",
  rejected: "bad",
};

export function VersionPill({ status }: { status: AppVersionStatus }) {
  return <Pill tone={VERSION_TONE[status] ?? "gray"}>{VERSION_LABEL[status] ?? status}</Pill>;
}

const APP_STATUS_LABEL: Record<ApplicationStatus, string> = {
  draft: "草稿",
  testing: "測試中",
  published: "已發布",
};
const APP_STATUS_TONE: Record<ApplicationStatus, PillTone> = {
  draft: "gray",
  testing: "info",
  published: "ok",
};

export function applicationStatusLabel(status: ApplicationStatus): string {
  return APP_STATUS_LABEL[status] ?? status;
}

export function ApplicationStatusPill({ status }: { status: ApplicationStatus }) {
  return <Pill tone={APP_STATUS_TONE[status] ?? "gray"}>{applicationStatusLabel(status)}</Pill>;
}

const REPO_LABEL: Record<RepoProvisionStatus, string> = { pending: "尚未建立", ready: "已建立", failed: "建立失敗" };
const REPO_TONE: Record<RepoProvisionStatus, PillTone> = { pending: "gray", ready: "ok", failed: "bad" };

export function RepoPill({ status }: { status: RepoProvisionStatus }) {
  return <Pill tone={REPO_TONE[status] ?? "gray"}>{REPO_LABEL[status] ?? status}</Pill>;
}

export const ENVIRONMENT_LABEL: Record<DeploymentEnvironment, string> = {
  test: "測試",
  production: "正式",
};

export const TRIGGER_LABEL: Record<DeploymentTrigger, string> = {
  user: "使用者",
  agent: "AI 任務",
  release: "發布核准",
  auto_rollback: "自動回復",
  maintenance: "維運",
};

/** 版本號顯示成 `v3`；null 顯示「—」。 */
export function versionLabel(version: number | null): string {
  return version === null ? DASH : `v${version}`;
}
