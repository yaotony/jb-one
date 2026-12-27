import type {
  ChangeClass,
  GateItem,
  ReleaseStage,
  ReleaseStatus,
  SchemaCheck,
  ServiceChange,
} from "@jb-one/shared-types";

import { Pill, type PillTone } from "@/components/ui/pill";

import { DASH } from "./application-status";
import { shortDigest } from "./version-compare";

export const CHANGE_CLASS_LABEL: Record<ChangeClass, string> = {
  dsl_only: "只改 DSL",
  code: "程式碼服務",
  destructive: "破壞性變更",
};
const CHANGE_CLASS_TONE: Record<ChangeClass, PillTone> = { dsl_only: "info", code: "warn", destructive: "bad" };

/** 變更類型膠囊；null（還沒判定）顯示「—」。 */
export function ChangeClassPill({ value }: { value: ChangeClass | null | undefined }) {
  if (!value) return <span className="text-ink-3">{DASH}</span>;
  return <Pill tone={CHANGE_CLASS_TONE[value] ?? "gray"}>{CHANGE_CLASS_LABEL[value] ?? value}</Pill>;
}

export const STAGE_LABEL: Record<ReleaseStage, string> = { owner: "Project owner", it_admin: "IT Admin" };

export const RELEASE_STATUS_LABEL: Record<ReleaseStatus, string> = {
  pending: "待 owner 核准",
  owner_approved: "待 IT Admin 核准",
  approved: "已核准",
  deploying: "部署中",
  deployed: "已部署",
  failed: "失敗",
  rejected: "已退回",
  cancelled: "已取消",
  rolled_back: "已回復",
};
const RELEASE_STATUS_TONE: Record<ReleaseStatus, PillTone> = {
  pending: "warn",
  owner_approved: "warn",
  approved: "info",
  deploying: "info",
  deployed: "ok",
  failed: "bad",
  rejected: "bad",
  cancelled: "gray",
  rolled_back: "warn",
};

export function ReleaseStatusPill({ status }: { status: ReleaseStatus }) {
  return <Pill tone={RELEASE_STATUS_TONE[status] ?? "gray"}>{RELEASE_STATUS_LABEL[status] ?? status}</Pill>;
}

const CHECK_LABEL: Record<string, { tone: PillTone; label: string }> = {
  passed: { tone: "ok", label: "通過" },
  failed: { tone: "bad", label: "未通過" },
  running: { tone: "info", label: "執行中" },
  not_run: { tone: "gray", label: "未執行" },
  not_applicable: { tone: "gray", label: "不適用" },
};

/** 掃描與 QA 結果的小膠囊；未知的值原樣顯示。 */
export function CheckPill({ status }: { status: string | null | undefined }) {
  if (!status) return <span className="text-ink-3">{DASH}</span>;
  const item = CHECK_LABEL[status];
  return <Pill tone={item?.tone ?? "gray"}>{item?.label ?? status}</Pill>;
}

export function versionArrow(base: { version: number } | null, target: { version: number }): string {
  return base ? `v${base.version} → v${target.version}` : `首次發布 → v${target.version}`;
}

/** 閘門清單：未通過的項目用紅底醒目標示，訊息一併列出。 */
export function GateList({ gates, label = "閘門檢查" }: { gates: GateItem[]; label?: string }) {
  if (gates.length === 0) return <p className="text-ink-3">沒有閘門資料。</p>;
  return (
    <ul aria-label={label} className="space-y-1.5">
      {gates.map((gate) => (
        <li
          key={gate.key}
          data-passed={gate.passed}
          className={
            gate.passed
              ? "flex flex-wrap items-baseline gap-2"
              : "flex flex-wrap items-baseline gap-2 rounded-[var(--radius)] bg-bad-bg px-2 py-1.5"
          }
        >
          <Pill tone={gate.passed ? "ok" : "bad"}>{gate.passed ? "通過" : "未通過"}</Pill>
          <span className="font-medium">{gate.label}</span>
          {gate.message ? <span className={gate.passed ? "text-ink-3" : "text-bad"}>{gate.message}</span> : null}
        </li>
      ))}
    </ul>
  );
}

const SERVICE_STATUS_LABEL: Record<ServiceChange["status"], string> = {
  added: "新增",
  removed: "移除",
  changed: "有變更",
  unchanged: "沒有變更",
};
const SERVICE_STATUS_TONE: Record<ServiceChange["status"], PillTone> = {
  added: "ok",
  removed: "bad",
  changed: "warn",
  unchanged: "gray",
};

export function ServiceChanges({ services }: { services: ServiceChange[] }) {
  if (services.length === 0) return <p className="text-ink-3">沒有程式碼服務。</p>;
  return (
    <ul aria-label="服務變更" className="space-y-1">
      {services.map((service) => (
        <li key={service.name} className="flex flex-wrap items-baseline gap-2">
          <span className="data font-bold">{service.name}</span>
          <Pill tone={SERVICE_STATUS_TONE[service.status] ?? "gray"}>
            {SERVICE_STATUS_LABEL[service.status] ?? service.status}
          </Pill>
          {service.status !== "unchanged" ? (
            <span className="data text-ink-3">
              {shortDigest(service.from_image_digest)} → {shortDigest(service.to_image_digest)}
            </span>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

const SCHEMA_STATUS_LABEL: Record<SchemaCheck["status"], string> = {
  applied: "已套用",
  noop: "沒有結構變更",
  planned: "會調整資料結構",
  rejected: "會被擋下",
};

/** 資料結構預覽：擋下的項目與建議、會保留不刪的欄位。 */
export function SchemaCheckView({ check, label = "資料結構預覽" }: { check: SchemaCheck | null; label?: string }) {
  if (!check) return <p className="text-ink-3">無法預覽資料結構（執行環境暫時不可用）。</p>;
  return (
    <div aria-label={label} role="group" className="space-y-2">
      <p>
        {SCHEMA_STATUS_LABEL[check.status] ?? check.status}
        {check.operations > 0 ? <span className="data ml-2 text-ink-3">{check.operations} 項操作</span> : null}
        {check.is_rollback ? <span className="ml-2 text-ink-3">（回復）</span> : null}
      </p>
      {check.blocked.length > 0 ? (
        <ul aria-label="被擋下的變更" className="space-y-1.5 rounded-[var(--radius)] bg-bad-bg p-2">
          {check.blocked.map((item, index) => (
            <li key={`${item.entity}-${item.field ?? ""}-${index}`}>
              <p className="text-bad">
                <span className="data font-bold">
                  {item.entity}
                  {item.field ? `.${item.field}` : ""}
                </span>{" "}
                {item.message}
              </p>
              {item.suggestion ? <p className="text-ink-2">建議：{item.suggestion}</p> : null}
            </li>
          ))}
        </ul>
      ) : null}
      {check.retained.length > 0 ? (
        <div>
          <p className="text-ink-2">以下欄位會保留，不會被刪除：</p>
          <ul aria-label="會保留的欄位" className="list-disc pl-5 text-ink-3">
            {check.retained.map((item, index) => (
              <li key={`${item.entity}-${item.field ?? ""}-${index}`}>
                <span className="data">
                  {item.entity}
                  {item.field ? `.${item.field}` : ""}
                </span>
                ：{item.message}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}
