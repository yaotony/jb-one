"use client";

import type {
  Application,
  SecurityException,
  SecurityExceptionStatus,
  SecurityScan,
  SecuritySettings,
  SecurityThreshold,
  SecurityTool,
} from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { BuildStatusPill, formatDateTime } from "@/components/applications/build-status";
import {
  SEVERITY_LABEL,
  SEVERITY_ORDER,
  ScanStatusPill,
  THRESHOLD_DESCRIPTION,
  TOOL_LABEL,
} from "@/components/applications/security-format";
import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill, type PillTone } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";
import { listApplications } from "@/lib/applications-api";
import {
  createSecurityException,
  getSecuritySettings,
  listSecurityExceptions,
  listSecurityScans,
  revokeSecurityException,
  updateSecuritySettings,
} from "@/lib/security-api";
import { cn } from "@/lib/utils";

import { ConfirmBar, FailureNotice, Select } from "./form-bits";
import { SidePanel } from "./side-panel";
import { RowActions, Table, Td, Th, Tr } from "./table";
import { useCan } from "./use-can";
import { useLoader } from "./use-loader";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;
type TabId = "threshold" | "exceptions" | "scans";

const TABS: readonly { id: TabId; label: string }[] = [
  { id: "threshold", label: "門檻" },
  { id: "exceptions", label: "例外清單" },
  { id: "scans", label: "最近掃描" },
];

export const MANAGE_PERMISSION = "security.manage";
export const MANAGE_REQUIRED_NOTE = "需要 security.manage 權限才能修改。";
/** 例外到期日最多幾天後。 */
export const EXCEPTION_MAX_DAYS = 90;
export const EXCEPTION_DEFAULT_DAYS = 30;

/** 資安掃描設定頁：門檻、例外清單、最近掃描三個分頁；登入即可看門檻與最近掃描，例外清單需要 `security.manage`。 */
export function SecurityAdmin() {
  const [tab, setTab] = React.useState<TabId>("threshold");
  return (
    <div>
      <div role="tablist" aria-label="資安掃描" className="mb-4 flex gap-1 border-b border-dashed border-rule">
        {TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            onClick={() => setTab(item.id)}
            className={cn(
              "-mb-px border-b-2 px-3 py-1.5 text-ink-2 hover:text-ink",
              tab === item.id ? "border-ink font-bold text-ink" : "border-transparent",
            )}
          >
            {item.label}
          </button>
        ))}
      </div>
      {tab === "threshold" ? <ThresholdTab /> : null}
      {tab === "exceptions" ? <ExceptionsTab /> : null}
      {tab === "scans" ? <ScansTab /> : null}
    </div>
  );
}

// ---- 門檻 ----

const THRESHOLDS: readonly SecurityThreshold[] = ["critical", "high", "medium", "low"];

function ThresholdTab() {
  const settings = useLoader(() => getSecuritySettings(), []);
  if (settings.state.status === "loading") return <LoadingState label="正在載入門檻…" />;
  if (settings.state.status === "error") {
    return <ErrorState title="無法載入門檻">{describeFailure(settings.state.result)}</ErrorState>;
  }
  return <ThresholdForm initial={settings.state.data} />;
}

function ThresholdForm({ initial }: { initial: SecuritySettings }) {
  const [saved, setSaved] = React.useState(initial);
  const [draft, setDraft] = React.useState<SecurityThreshold>(initial.severity_threshold);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);
  const dirty = draft !== saved.severity_threshold;

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setFailure(null);
    setNotice(null);
    const result = await updateSecuritySettings({ severity_threshold: draft });
    setBusy(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setSaved(result.data);
    setDraft(result.data.severity_threshold);
    setNotice("門檻已儲存，下一次建置起生效。");
  }

  return (
    <form noValidate onSubmit={save} aria-label="安全掃描門檻" className="space-y-3">
      <p className="text-ink-2">
        建置的安全掃描發現達到這個嚴重度以上、又沒有被例外蓋掉時，建置會被擋下。目前設定：
        <strong>{THRESHOLD_DESCRIPTION[saved.severity_threshold]}</strong>
        {saved.updated_by ? `（${saved.updated_by.username} 於 ${formatDateTime(saved.updated_at)} 修改）` : null}。
      </p>
      <fieldset className="space-y-2 border border-rule bg-paper p-3 rounded-[var(--radius)]" disabled={!saved.can_manage || busy}>
        <legend className="px-1 text-[12.5px] text-ink-2">擋下門檻</legend>
        {THRESHOLDS.map((value) => (
          <label key={value} className="flex items-center gap-2">
            <input
              type="radio"
              name="severity_threshold"
              className="size-4 accent-[var(--ink)]"
              value={value}
              checked={draft === value}
              onChange={() => setDraft(value)}
            />
            <span className="font-medium">{SEVERITY_LABEL[value]}</span>
            <span className="text-ink-2">{THRESHOLD_DESCRIPTION[value]}</span>
          </label>
        ))}
      </fieldset>
      {saved.can_manage ? (
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={busy || !dirty}>
            {busy ? "儲存中…" : "儲存"}
          </Button>
        </div>
      ) : (
        <p className="text-ink-3">{MANAGE_REQUIRED_NOTE}</p>
      )}
      {failure ? <FailureNotice result={failure} /> : null}
      {notice ? (
        <p role="status" className="rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          {notice}
        </p>
      ) : null}
    </form>
  );
}

// ---- 例外清單 ----

const EXCEPTION_STATUS: Record<SecurityExceptionStatus, { tone: PillTone; label: string }> = {
  active: { tone: "ok", label: "生效中" },
  expired: { tone: "gray", label: "已到期" },
  revoked: { tone: "gray", label: "已撤銷" },
};

function ExceptionsTab() {
  const { status } = useAuth();
  const canManage = useCan(MANAGE_PERMISSION);
  if (status === "loading") return <LoadingState />;
  if (!canManage) {
    return (
      <p className="text-ink-2">
        {MANAGE_REQUIRED_NOTE}例外清單只有 System Admin 與 IT Admin 看得到。
      </p>
    );
  }
  return <ExceptionsList />;
}

/** 本機日期（YYYY-MM-DD），往後 `days` 天。 */
export function localDateAfter(days: number, from: Date = new Date()): string {
  const date = new Date(from.getFullYear(), from.getMonth(), from.getDate() + days);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function ExceptionsList() {
  const exceptions = useLoader(() => listSecurityExceptions(), []);
  const [adding, setAdding] = React.useState(false);
  const [revoking, setRevoking] = React.useState<SecurityException | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  async function revoke(target: SecurityException) {
    setBusy(true);
    setFailure(null);
    setNotice(null);
    const result = await revokeSecurityException(target.id);
    setBusy(false);
    setRevoking(null);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setNotice(`已撤銷 ${target.application_name} 的例外 ${target.rule_id}`);
    exceptions.reload();
  }

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <p className="text-ink-2">
          例外讓特定規則（或套件）的發現不擋建置，最長 {EXCEPTION_MAX_DAYS} 天，到期自動失效。
        </p>
        <Button onClick={() => setAdding(true)}>新增例外</Button>
      </div>
      {notice ? (
        <p role="status" className="mb-3 rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          {notice}
        </p>
      ) : null}
      {failure ? (
        <div className="mb-3">
          <FailureNotice result={failure} />
        </div>
      ) : null}
      {revoking ? (
        <ConfirmBar
          title={`確定撤銷「${revoking.application_name}」的例外 ${revoking.rule_id}？`}
          confirmLabel="撤銷例外"
          busy={busy}
          onCancel={() => setRevoking(null)}
          onConfirm={() => void revoke(revoking)}
        >
          撤銷後這項發現下一次建置起又會擋下建置；已撤銷的例外不會刪除，仍留在清單。
        </ConfirmBar>
      ) : null}
      {exceptions.state.status === "loading" ? <LoadingState label="正在載入例外…" /> : null}
      {exceptions.state.status === "error" ? (
        <ErrorState title="無法載入例外清單">{describeFailure(exceptions.state.result)}</ErrorState>
      ) : null}
      {exceptions.state.status === "ready" ? (
        exceptions.state.data.length === 0 ? (
          <EmptyState title="還沒有例外">所有掃描發現都依門檻判斷。</EmptyState>
        ) : (
          <Table aria-label="例外清單">
            <thead>
              <tr>
                <Th>應用</Th>
                <Th>工具</Th>
                <Th>規則</Th>
                <Th>套件</Th>
                <Th>理由</Th>
                <Th>到期</Th>
                <Th>建立者</Th>
                <Th>狀態</Th>
                <Th className="text-right">操作</Th>
              </tr>
            </thead>
            <tbody>
              {exceptions.state.data.map((item) => {
                const { tone, label } = EXCEPTION_STATUS[item.status];
                return (
                  <Tr key={item.id} data-testid={`exception-${item.id}`}>
                    <Td>{item.application_name}</Td>
                    <Td>{TOOL_LABEL[item.tool]}</Td>
                    <Td className="data">{item.rule_id}</Td>
                    <Td className="data">{item.package ?? "—"}</Td>
                    <Td>{item.reason}</Td>
                    <Td className="data whitespace-nowrap">{formatDateTime(item.expires_at)}</Td>
                    <Td>{item.created_by?.username ?? "—"}</Td>
                    <Td>
                      <Pill tone={tone}>{label}</Pill>
                    </Td>
                    <Td>
                      {item.status === "revoked" ? null : (
                        <RowActions>
                          <Button
                            variant="text"
                            disabled={busy}
                            aria-label={`撤銷 ${item.rule_id}`}
                            onClick={() => setRevoking(item)}
                          >
                            撤銷
                          </Button>
                        </RowActions>
                      )}
                    </Td>
                  </Tr>
                );
              })}
            </tbody>
          </Table>
        )
      ) : null}
      {adding ? (
        <AddExceptionPanel
          onClose={() => setAdding(false)}
          onCreated={() => {
            setAdding(false);
            setFailure(null);
            setNotice("已新增例外");
            exceptions.reload();
          }}
        />
      ) : null}
    </div>
  );
}

const TOOLS: readonly SecurityTool[] = ["semgrep", "trivy_image", "gitleaks"];

function AddExceptionPanel({ onClose, onCreated }: { onClose: () => void; onCreated: () => void }) {
  const apps = useLoader(() => listApplications({ pageSize: 100 }), []);
  const [applicationId, setApplicationId] = React.useState("");
  const [tool, setTool] = React.useState<SecurityTool>("semgrep");
  const [ruleId, setRuleId] = React.useState("");
  const [pkg, setPkg] = React.useState("");
  const [reason, setReason] = React.useState("");
  const [expires, setExpires] = React.useState(() => localDateAfter(EXCEPTION_DEFAULT_DAYS));
  const [saving, setSaving] = React.useState(false);
  const [localError, setLocalError] = React.useState<string | null>(null);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const minDate = localDateAfter(1);
  const maxDate = localDateAfter(EXCEPTION_MAX_DAYS);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setFailure(null);
    setLocalError(null);
    if (!applicationId) return setLocalError("請選擇應用。");
    if (!ruleId.trim()) return setLocalError("請填寫規則 ID。");
    if (!reason.trim()) return setLocalError("請填寫理由。");
    if (!expires || expires < minDate || expires > maxDate) {
      return setLocalError(`到期日要在明天到 ${EXCEPTION_MAX_DAYS} 天內（${minDate} ～ ${maxDate}）。`);
    }
    setSaving(true);
    const result = await createSecurityException({
      application_id: applicationId,
      tool,
      rule_id: ruleId.trim(),
      package: pkg.trim() === "" ? null : pkg.trim(),
      reason: reason.trim(),
      // 當天 00:00（本機時間）：一定在未來，也不會超過 90 天
      expires_at: new Date(`${expires}T00:00:00`).toISOString(),
    });
    setSaving(false);
    if (!result.ok) return setFailure(result);
    onCreated();
  }

  const applications: Application[] = apps.state.status === "ready" ? apps.state.data : [];

  return (
    <SidePanel title="新增例外" onClose={onClose}>
      <form noValidate onSubmit={submit} className="space-y-3" aria-label="新增例外">
        <div>
          <Label htmlFor="sx-app">應用</Label>
          <Select id="sx-app" value={applicationId} onChange={(e) => setApplicationId(e.target.value)}>
            <option value="">請選擇</option>
            {applications.map((app) => (
              <option key={app.id} value={app.id}>
                {app.name}（{app.code}）
              </option>
            ))}
          </Select>
          {apps.state.status === "error" ? (
            <p className="mt-1 text-xs text-bad">{describeFailure(apps.state.result)}</p>
          ) : null}
        </div>
        <div>
          <Label htmlFor="sx-tool">工具</Label>
          <Select id="sx-tool" value={tool} onChange={(e) => setTool(e.target.value as SecurityTool)}>
            {TOOLS.map((value) => (
              <option key={value} value={value}>
                {TOOL_LABEL[value]}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="sx-rule">規則 ID</Label>
          <Input id="sx-rule" className="data" value={ruleId} onChange={(e) => setRuleId(e.target.value)} />
          <p className="mt-1 text-xs text-ink-3">例如 Semgrep 規則名稱、CVE 編號、gitleaks 規則。</p>
        </div>
        <div>
          <Label htmlFor="sx-pkg">套件（選填）</Label>
          <Input id="sx-pkg" className="data" value={pkg} onChange={(e) => setPkg(e.target.value)} />
          <p className="mt-1 text-xs text-ink-3">只想豁免某個套件的弱點時填寫；留白代表整條規則。</p>
        </div>
        <div>
          <Label htmlFor="sx-reason">理由</Label>
          <textarea
            id="sx-reason"
            className="field-input min-h-[72px] w-full"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <div>
          <Label htmlFor="sx-expires">到期日</Label>
          <Input
            id="sx-expires"
            type="date"
            className="data"
            min={minDate}
            max={maxDate}
            value={expires}
            onChange={(e) => setExpires(e.target.value)}
          />
          <p className="mt-1 text-xs text-ink-3">預設 {EXCEPTION_DEFAULT_DAYS} 天後，最多 {EXCEPTION_MAX_DAYS} 天。</p>
        </div>
        {localError ? (
          <p role="alert" className="text-bad">
            {localError}
          </p>
        ) : null}
        {failure ? <FailureNotice result={failure} /> : null}
        <div className="flex justify-end gap-2 border-t border-dashed border-rule pt-3">
          <Button type="button" variant="secondary" onClick={onClose}>
            取消
          </Button>
          <Button type="submit" disabled={saving}>
            {saving ? "送出中…" : "新增"}
          </Button>
        </div>
      </form>
    </SidePanel>
  );
}

// ---- 最近掃描 ----

function ScansTab() {
  const scans = useLoader(() => listSecurityScans(), []);
  if (scans.state.status === "loading") return <LoadingState label="正在載入最近掃描…" />;
  if (scans.state.status === "error") {
    return <ErrorState title="無法載入最近掃描">{describeFailure(scans.state.result)}</ErrorState>;
  }
  return <ScansTable scans={scans.state.data} />;
}

function ScansTable({ scans }: { scans: SecurityScan[] }) {
  if (scans.length === 0) {
    return <EmptyState title="還沒有掃描結果">服務建置完成後，掃描結果會出現在這裡。</EmptyState>;
  }
  return (
    <Table aria-label="最近掃描">
      <thead>
        <tr>
          <Th>應用</Th>
          <Th>服務</Th>
          <Th>建置</Th>
          <Th>掃描結果</Th>
          {SEVERITY_ORDER.map((severity) => (
            <Th key={severity} numeric>
              {SEVERITY_LABEL[severity]}
            </Th>
          ))}
          <Th numeric>已例外</Th>
          <Th>時間</Th>
        </tr>
      </thead>
      <tbody>
        {scans.map((scan) => (
          <Tr key={scan.service_id} data-testid={`scan-${scan.service_id}`}>
            <Td>
              <Link href={`/applications/${encodeURIComponent(scan.application_id)}`} className="text-ink-2 underline">
                {scan.application_name}
              </Link>
            </Td>
            <Td>{scan.service_name}</Td>
            <Td>
              <BuildStatusPill status={scan.build_status} />
              <Link
                href={`/projects/${encodeURIComponent(scan.project_id)}/application?build=${encodeURIComponent(scan.build_id)}&service=${encodeURIComponent(scan.service_id)}`}
                aria-label={`建置 ${scan.build_id.slice(0, 8)}`}
                className="data ml-2 text-xs text-ink-2 underline"
              >
                {scan.build_id.slice(0, 8)}
              </Link>
            </Td>
            <Td>
              <ScanStatusPill status={scan.scan_status} />
            </Td>
            {SEVERITY_ORDER.map((severity) => (
              <Td key={severity} numeric>
                {scan.finding_counts[severity] ?? 0}
              </Td>
            ))}
            <Td numeric>{scan.excepted_count}</Td>
            <Td className="data whitespace-nowrap">{scan.finished_at ? formatDateTime(scan.finished_at) : "—"}</Td>
          </Tr>
        ))}
      </tbody>
    </Table>
  );
}
