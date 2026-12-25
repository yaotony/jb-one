import type { ProjectMemberRole, ProjectStatus } from "@jb-one/shared-types";

import { Pill, type PillTone } from "@/components/ui/pill";

export const STATUS_LABEL: Record<ProjectStatus, string> = {
  active: "進行中",
  published: "已發布",
  archived: "已封存",
};

const STATUS_TONE: Record<ProjectStatus, PillTone> = {
  active: "info",
  published: "ok",
  archived: "gray",
};

export const ROLE_LABEL: Record<ProjectMemberRole, string> = { owner: "擁有者", member: "成員" };

export function StatusPill({ status }: { status: ProjectStatus }) {
  return <Pill tone={STATUS_TONE[status] ?? "gray"}>{STATUS_LABEL[status] ?? status}</Pill>;
}

/** 日期只取到日（資料字體）；格式不對就原樣顯示。 */
export function formatDate(iso: string): string {
  return /^\d{4}-\d{2}-\d{2}/.test(iso) ? iso.slice(0, 10) : iso;
}
