"use client";

import type { AlertRule, AlertSilence, IncidentSeverity } from "@jb-one/shared-types";
import * as React from "react";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { FailureNotice, Select } from "@/components/admin/form-bits";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";
import { createSilence, deleteSilence, listAlertRules, patchAlertRule, setAlertRuleEnabled } from "@/lib/ops-api";

import { SEVERITIES, SEVERITY_LABEL } from "./ops-format";
import { PermissionGate } from "./permission-gate";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

const SYNC_NOTICE = {
  queued: "已送出規則同步，Prometheus 稍後會載入新設定。",
  failed: "規則已儲存，但同步佇列暫時不可用；系統會定期補同步。",
  not_needed: "",
} as const;

/** 告警規則頁：看需要 `ops.rules.manage` 或 `ops.incidents.read`（唯讀）；修改只有 `ops.rules.manage`。 */
export function RulesAdmin() {
  return (
    <PermissionGate anyOf={["ops.rules.manage", "ops.incidents.read"]} title="沒有權限檢視告警規則">
      {(permissions) => <Rules canManage={permissions.includes("ops.rules.manage")} />}
    </PermissionGate>
  );
}

function Rules({ canManage }: { canManage: boolean }) {
  const rules = useLoader(() => listAlertRules(), []);
  const [notice, setNotice] = React.useState<string | null>(null);

  if (rules.state.status === "loading") return <LoadingState label="正在載入告警規則…" />;
  if (rules.state.status === "error") {
    return <ErrorState title="無法載入告警規則">{describeFailure(rules.state.result)}</ErrorState>;
  }
  if (rules.state.data.length === 0) return <EmptyState title="沒有告警規則" />;

  return (
    <div className="space-y-3">
      {!canManage ? <p className="text-ink-3">你的角色是唯讀，不能修改規則與靜音時段。</p> : null}
      {notice ? (
        <p role="status" className="rounded-[var(--radius)] border border-rule bg-copy4 p-2 text-ink-2">
          {notice}
        </p>
      ) : null}
      {rules.state.data.map((rule) => (
        <RuleCard
          key={`${rule.code}:${rule.updated_at}:${rule.silences.map((s) => s.id).join(",")}`}
          rule={rule}
          canManage={canManage}
          onChanged={(message) => {
            setNotice(message || null);
            rules.reload();
          }}
        />
      ))}
    </div>
  );
}

/** `datetime-local` 的值（本地時間）轉成 ISO 8601（UTC）。 */
function toIso(value: string): string | null {
  const date = new Date(value);
  return value && !Number.isNaN(date.getTime()) ? date.toISOString() : null;
}

function RuleCard({
  rule,
  canManage,
  onChanged,
}: {
  rule: AlertRule;
  canManage: boolean;
  onChanged: (message: string) => void;
}) {
  const [thresholds, setThresholds] = React.useState<Record<string, string>>(() =>
    Object.fromEntries(rule.threshold_specs.map((spec) => [spec.key, String(rule.thresholds[spec.key] ?? spec.default)])),
  );
  const [severity, setSeverity] = React.useState<IncidentSeverity>(rule.severity);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const [localError, setLocalError] = React.useState<string | null>(null);

  const changedThresholds = rule.threshold_specs.filter(
    (spec) => Number(thresholds[spec.key]) !== (rule.thresholds[spec.key] ?? spec.default),
  );
  const dirty = changedThresholds.length > 0 || severity !== rule.severity;

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setLocalError(null);
    setFailure(null);
    const body: { thresholds?: Record<string, number>; severity?: IncidentSeverity } = {};
    for (const spec of changedThresholds) {
      const raw = thresholds[spec.key]?.trim() ?? "";
      const value = Number(raw);
      if (raw === "" || !Number.isFinite(value)) return setLocalError(`${spec.label}要填數字。`);
      if (spec.integer && !Number.isInteger(value)) return setLocalError(`${spec.label}要是整數。`);
      if (value < spec.minimum || value > spec.maximum) {
        return setLocalError(`${spec.label}要在 ${spec.minimum}～${spec.maximum} ${spec.unit} 之間。`);
      }
      (body.thresholds ??= {})[spec.key] = value;
    }
    if (severity !== rule.severity) body.severity = severity;
    setBusy(true);
    const result = await patchAlertRule(rule.code, body);
    setBusy(false);
    if (!result.ok) return setFailure(result);
    onChanged(`「${rule.name}」已儲存。${SYNC_NOTICE[result.data.rules_sync]}`);
  }

  async function toggle(enabled: boolean) {
    setBusy(true);
    setFailure(null);
    const result = await setAlertRuleEnabled(rule.code, enabled);
    setBusy(false);
    if (!result.ok) return setFailure(result);
    onChanged(`「${rule.name}」已${enabled ? "啟用" : "停用"}。${SYNC_NOTICE[result.data.rules_sync]}`);
  }

  return (
    <section
      aria-label={rule.name}
      data-testid={`rule-${rule.code}`}
      className="border border-rule bg-paper p-3 rounded-[var(--radius)]"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="flex flex-wrap items-center gap-2">
            {rule.name}
            <span className="data text-xs font-normal text-ink-3">{rule.code}</span>
            <Pill tone={rule.enabled ? "ok" : "gray"}>{rule.enabled ? "啟用中" : "已停用"}</Pill>
            {rule.source === "internal" ? <Pill tone="info">內部事件</Pill> : null}
          </h3>
          <p className="text-ink-3">{rule.description}</p>
        </div>
        <label className="flex items-center gap-2 whitespace-nowrap">
          <input
            type="checkbox"
            role="switch"
            className="size-4 accent-[var(--ink)]"
            aria-label={`啟用 ${rule.name}`}
            checked={rule.enabled}
            disabled={!canManage || busy}
            onChange={(event) => void toggle(event.target.checked)}
          />
          啟用
        </label>
      </div>

      <form noValidate onSubmit={save} aria-label={`${rule.name} 閾值`} className="mt-3 flex flex-wrap items-end gap-3">
        {rule.threshold_specs.map((spec) => (
          <div key={spec.key} className="w-40 max-tablet:w-full">
            <Label htmlFor={`${rule.code}-${spec.key}`}>
              {spec.label}（{spec.unit}）
            </Label>
            <Input
              id={`${rule.code}-${spec.key}`}
              type="number"
              inputMode="decimal"
              step={spec.integer ? 1 : "any"}
              min={spec.minimum}
              max={spec.maximum}
              className="data"
              value={thresholds[spec.key] ?? ""}
              disabled={!canManage || busy}
              onChange={(event) => setThresholds((previous) => ({ ...previous, [spec.key]: event.target.value }))}
            />
            <p className="mt-0.5 text-xs text-ink-3">
              預設 <span className="data">{spec.default}</span>，範圍 <span className="data">{spec.minimum}～{spec.maximum}</span>
            </p>
          </div>
        ))}
        <div className="w-40 max-tablet:w-full">
          <Label htmlFor={`${rule.code}-severity`}>嚴重度</Label>
          <Select
            id={`${rule.code}-severity`}
            value={severity}
            disabled={!canManage || busy}
            onChange={(event) => setSeverity(event.target.value as IncidentSeverity)}
          >
            {SEVERITIES.map((value) => (
              <option key={value} value={value}>
                {SEVERITY_LABEL[value].label}
              </option>
            ))}
          </Select>
        </div>
        {canManage ? (
          <Button type="submit" disabled={!dirty || busy} aria-label={`儲存 ${rule.name}`}>
            儲存
          </Button>
        ) : null}
      </form>
      {localError ? (
        <p role="alert" className="mt-2 text-bad">
          {localError}
        </p>
      ) : null}
      {failure ? (
        <div className="mt-2">
          <FailureNotice result={failure} />
        </div>
      ) : null}

      <Silences rule={rule} canManage={canManage} onChanged={onChanged} />
    </section>
  );
}

function Silences({
  rule,
  canManage,
  onChanged,
}: {
  rule: AlertRule;
  canManage: boolean;
  onChanged: (message: string) => void;
}) {
  const [starts, setStarts] = React.useState("");
  const [ends, setEnds] = React.useState("");
  const [reason, setReason] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const [localError, setLocalError] = React.useState<string | null>(null);

  async function add(event: React.FormEvent) {
    event.preventDefault();
    setLocalError(null);
    setFailure(null);
    const startsAt = toIso(starts);
    const endsAt = toIso(ends);
    if (!startsAt || !endsAt) return setLocalError("請填開始與結束時間。");
    if (new Date(endsAt) <= new Date(startsAt)) return setLocalError("結束時間要晚於開始時間。");
    if (!reason.trim()) return setLocalError("請填靜音原因（例如排程維護）。");
    setBusy(true);
    const result = await createSilence({ rule_code: rule.code, starts_at: startsAt, ends_at: endsAt, reason: reason.trim() });
    setBusy(false);
    if (!result.ok) return setFailure(result);
    onChanged(`「${rule.name}」已新增靜音時段。`);
  }

  async function remove(silence: AlertSilence) {
    setBusy(true);
    setFailure(null);
    const result = await deleteSilence(silence.id);
    setBusy(false);
    if (!result.ok) return setFailure(result);
    onChanged(`「${rule.name}」的靜音時段已刪除。`);
  }

  return (
    <div className="mt-3 border-t border-dashed border-rule pt-3">
      <h4 className="mb-1 text-ink-2">靜音時段</h4>
      <p className="mb-2 text-xs text-ink-3">靜音期間告警只記錄在異常紀錄，不發通知。</p>
      {rule.silences.length === 0 ? (
        <p className="mb-2 text-ink-3">沒有進行中或排定的靜音時段。</p>
      ) : (
        <ul aria-label={`${rule.name} 靜音時段`} className="mb-2 space-y-1">
          {rule.silences.map((silence) => (
            <li key={silence.id} className="flex flex-wrap items-center justify-between gap-2" data-testid={`silence-${silence.id}`}>
              <span>
                <span className="data">
                  {formatTimestamp(silence.starts_at)} ～ {formatTimestamp(silence.ends_at)}
                </span>
                　{silence.reason}
                {silence.active ? <Pill tone="warn" className="ml-2">靜音中</Pill> : null}
              </span>
              {canManage ? (
                <Button variant="text" disabled={busy} onClick={() => void remove(silence)} aria-label={`刪除靜音時段：${silence.reason}`}>
                  刪除
                </Button>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {canManage ? (
        <form onSubmit={add} aria-label={`${rule.name} 新增靜音`} className="flex flex-wrap items-end gap-2">
          <div className="max-tablet:w-full">
            <Label htmlFor={`${rule.code}-sil-start`}>開始</Label>
            <Input id={`${rule.code}-sil-start`} type="datetime-local" value={starts} onChange={(e) => setStarts(e.target.value)} />
          </div>
          <div className="max-tablet:w-full">
            <Label htmlFor={`${rule.code}-sil-end`}>結束</Label>
            <Input id={`${rule.code}-sil-end`} type="datetime-local" value={ends} onChange={(e) => setEnds(e.target.value)} />
          </div>
          <div className="min-w-48 flex-1 max-tablet:w-full">
            <Label htmlFor={`${rule.code}-sil-reason`}>原因</Label>
            <Input id={`${rule.code}-sil-reason`} maxLength={200} placeholder="例如：排程維護" value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
          <Button type="submit" variant="secondary" disabled={busy} aria-label={`新增 ${rule.name} 靜音時段`}>
            新增靜音
          </Button>
        </form>
      ) : null}
      {localError ? (
        <p role="alert" className="mt-2 text-bad">
          {localError}
        </p>
      ) : null}
      {failure ? (
        <div className="mt-2">
          <FailureNotice result={failure} />
        </div>
      ) : null}
    </div>
  );
}
