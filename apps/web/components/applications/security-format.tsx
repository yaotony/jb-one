import type {
  AppVersionScanStatus,
  SecurityScanStatus,
  SecuritySeverity,
  SecurityThreshold,
  SecurityTool,
} from "@jb-one/shared-types";

import { Pill, type PillTone } from "@/components/ui/pill";

export const SEVERITY_ORDER: readonly SecuritySeverity[] = ["critical", "high", "medium", "low", "unknown"];

const SEVERITY: Record<SecuritySeverity, { tone: PillTone; label: string }> = {
  critical: { tone: "bad", label: "Critical" },
  high: { tone: "bad", label: "High" },
  medium: { tone: "warn", label: "Medium" },
  low: { tone: "info", label: "Low" },
  unknown: { tone: "gray", label: "Unknown" },
};

export const SEVERITY_LABEL: Record<SecuritySeverity, string> = {
  critical: SEVERITY.critical.label,
  high: SEVERITY.high.label,
  medium: SEVERITY.medium.label,
  low: SEVERITY.low.label,
  unknown: SEVERITY.unknown.label,
};

export const TOOL_LABEL: Record<SecurityTool, string> = {
  semgrep: "Semgrep",
  trivy_image: "Trivy",
  gitleaks: "gitleaks",
};

export const THRESHOLD_DESCRIPTION: Record<SecurityThreshold, string> = {
  critical: "只有 Critical 擋下",
  high: "High 以上擋下",
  medium: "Medium 以上擋下",
  low: "Low 以上擋下",
};

export function SeverityPill({ severity }: { severity: SecuritySeverity }) {
  const { tone, label } = SEVERITY[severity];
  return <Pill tone={tone}>{label}</Pill>;
}

const SCAN_STATUS: Record<SecurityScanStatus, { tone: PillTone; label: string }> = {
  passed: { tone: "ok", label: "通過" },
  failed: { tone: "bad", label: "未通過" },
  error: { tone: "warn", label: "無法執行" },
  not_run: { tone: "gray", label: "未掃描" },
};

export function ScanStatusPill({ status }: { status: SecurityScanStatus }) {
  const { tone, label } = SCAN_STATUS[status];
  return <Pill tone={tone}>{label}</Pill>;
}

const VERSION_SCAN_STATUS: Record<AppVersionScanStatus, { tone: PillTone; label: string }> = {
  not_run: { tone: "gray", label: "未掃描" },
  passed: { tone: "ok", label: "通過" },
  failed: { tone: "bad", label: "未通過" },
  not_applicable: { tone: "gray", label: "不適用" },
};

export function VersionScanPill({ status }: { status: AppVersionScanStatus }) {
  const { tone, label } = VERSION_SCAN_STATUS[status];
  return <Pill tone={tone}>{label}</Pill>;
}
