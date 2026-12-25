"use client";

import type { OpsSettings as OpsSettingsData, OpsSettingsUpdate } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { ConfirmBar, FailureNotice } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";
import { getOpsSettings, updateOpsSettings } from "@/lib/ops-api";

import { PermissionGate } from "./permission-gate";
import { REMEDIATION_TARGET_TYPE_LABEL } from "./ops-format";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

const LIMIT_MIN = 1;
const LIMIT_MAX = 20;

/** 維運設定頁：需要 `ops.settings.manage`（讀取與修改都是）。 */
export function OpsSettings() {
  return (
    <PermissionGate anyOf={["ops.settings.manage"]} title="沒有權限檢視維運設定">
      {() => <Settings />}
    </PermissionGate>
  );
}

function Settings() {
  const settings = useLoader(() => getOpsSettings(), []);
  if (settings.state.status === "loading") return <LoadingState label="正在載入維運設定…" />;
  if (settings.state.status === "error") {
    return <ErrorState title="無法載入維運設定">{describeFailure(settings.state.result)}</ErrorState>;
  }
  return <SettingsForm settings={settings.state.data} />;
}

interface Draft {
  autoRemediation: boolean;
  hourlyDefault: string;
  actions: Record<string, { enabled: boolean; limit: string }>;
}

const toDraft = (settings: OpsSettingsData): Draft => ({
  autoRemediation: settings.auto_remediation_enabled,
  hourlyDefault: String(settings.hourly_limit_default),
  actions: Object.fromEntries(
    settings.actions.map((action) => [
      action.code,
      { enabled: action.enabled, limit: action.hourly_limit === null ? "" : String(action.hourly_limit) },
    ]),
  ),
});

function parseLimit(raw: string): number | null {
  const value = Number(raw.trim());
  return raw.trim() !== "" && Number.isInteger(value) && value >= LIMIT_MIN && value <= LIMIT_MAX ? value : null;
}

function SettingsForm({ settings: initial }: { settings: OpsSettingsData }) {
  const [saved, setSaved] = React.useState(initial);
  const [draft, setDraft] = React.useState<Draft>(() => toDraft(initial));
  const [confirmPause, setConfirmPause] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);
  const [localError, setLocalError] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  const agent = saved.maintenance_agent;

  function setAction(code: string, patch: Partial<Draft["actions"][string]>) {
    setDraft((previous) => ({
      ...previous,
      actions: { ...previous.actions, [code]: { ...previous.actions[code]!, ...patch } },
    }));
  }

  /** 與已儲存的設定比對，只送有變的欄位。 */
  function buildPatch(): { body: OpsSettingsUpdate } | { error: string } {
    const body: OpsSettingsUpdate = {};
    if (draft.autoRemediation !== saved.auto_remediation_enabled) body.auto_remediation_enabled = draft.autoRemediation;
    const hourly = parseLimit(draft.hourlyDefault);
    if (hourly === null) return { error: `每小時上限預設要是 ${LIMIT_MIN}～${LIMIT_MAX} 的整數。` };
    if (hourly !== saved.hourly_limit_default) body.hourly_limit_default = hourly;
    for (const action of saved.actions) {
      const current = draft.actions[action.code]!;
      const change: { enabled?: boolean; hourly_limit?: number | null } = {};
      if (current.enabled !== action.enabled) change.enabled = current.enabled;
      const limit = current.limit.trim() === "" ? null : parseLimit(current.limit);
      if (current.limit.trim() !== "" && limit === null) {
        return { error: `「${action.name}」的每小時上限要是 ${LIMIT_MIN}～${LIMIT_MAX} 的整數，或留白沿用預設。` };
      }
      if (limit !== action.hourly_limit) change.hourly_limit = limit;
      if (Object.keys(change).length > 0) (body.actions ??= {})[action.code] = change;
    }
    return { body };
  }

  const patch = buildPatch();
  const dirty = "error" in patch || Object.keys(patch.body).length > 0;

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setFailure(null);
    setNotice(null);
    setLocalError(null);
    if ("error" in patch) return setLocalError(patch.error);
    setBusy(true);
    const result = await updateOpsSettings(patch.body);
    setBusy(false);
    if (!result.ok) return setFailure(result);
    setSaved(result.data);
    setDraft(toDraft(result.data));
    setNotice("維運設定已儲存。");
  }

  return (
    <form noValidate onSubmit={save} aria-label="維運設定" className="space-y-4">
      <section aria-label="自動修復" className="border border-rule bg-paper p-3 rounded-[var(--radius)]">
        <h2 className="mb-2">自動修復</h2>
        {confirmPause ? (
          <ConfirmBar
            title="確定暫停自動修復？"
            confirmLabel="暫停自動修復"
            onCancel={() => setConfirmPause(false)}
            onConfirm={() => {
              setDraft((previous) => ({ ...previous, autoRemediation: false }));
              setConfirmPause(false);
            }}
          >
            Agent 只診斷不動手，人工按的修復不受影響。按下「儲存」後才會生效。
          </ConfirmBar>
        ) : null}
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            role="switch"
            className="size-4 accent-[var(--ink)]"
            aria-label="暫停自動修復"
            checked={!draft.autoRemediation}
            disabled={busy}
            onChange={(event) => {
              if (event.target.checked) setConfirmPause(true);
              else setDraft((previous) => ({ ...previous, autoRemediation: true }));
            }}
          />
          暫停自動修復
          <Pill tone={draft.autoRemediation ? "ok" : "warn"}>{draft.autoRemediation ? "自動修復運作中" : "已暫停，只診斷"}</Pill>
        </label>
        <p className="mt-1 text-xs text-ink-3">暫停後 Agent 只診斷、不會自己動手；人工在異常詳情按的修復仍可執行。</p>

        <div className="mt-3 w-48 max-tablet:w-full">
          <Label htmlFor="hourly-default">每小時上限預設</Label>
          <Input
            id="hourly-default"
            type="number"
            inputMode="numeric"
            min={LIMIT_MIN}
            max={LIMIT_MAX}
            step={1}
            className="data"
            value={draft.hourlyDefault}
            disabled={busy}
            onChange={(event) => setDraft((previous) => ({ ...previous, hourlyDefault: event.target.value }))}
          />
          <p className="mt-0.5 text-xs text-ink-3">同一目標一小時內最多修復幾次（{LIMIT_MIN}～{LIMIT_MAX}）。</p>
        </div>
      </section>

      <section aria-label="白名單動作" className="space-y-2">
        <h2>白名單動作</h2>
        <p className="text-ink-3">白名單寫在程式碼，不能從這裡新增；這裡只能啟用、停用與調整每小時上限。</p>
        <Table aria-label="白名單動作清單">
          <thead>
            <tr>
              <Th>名稱</Th>
              <Th>說明</Th>
              <Th>目標類型</Th>
              <Th>啟用</Th>
              <Th>每小時上限</Th>
            </tr>
          </thead>
          <tbody>
            {saved.actions.map((action) => {
              const current = draft.actions[action.code]!;
              return (
                <Tr key={action.code} data-testid={`action-${action.code}`}>
                  <Td>
                    <span className="font-bold">{action.name}</span>
                    <span className="data block text-xs text-ink-3">{action.code}</span>
                  </Td>
                  <Td>{action.description}</Td>
                  <Td>{REMEDIATION_TARGET_TYPE_LABEL[action.target_type] ?? action.target_type}</Td>
                  <Td>
                    <input
                      type="checkbox"
                      role="switch"
                      className="size-4 accent-[var(--ink)]"
                      aria-label={`啟用 ${action.name}`}
                      checked={current.enabled}
                      disabled={busy}
                      onChange={(event) => setAction(action.code, { enabled: event.target.checked })}
                    />
                  </Td>
                  <Td>
                    <Input
                      type="number"
                      inputMode="numeric"
                      min={LIMIT_MIN}
                      max={LIMIT_MAX}
                      step={1}
                      className="data w-24"
                      aria-label={`${action.name} 每小時上限`}
                      placeholder="沿用預設"
                      value={current.limit}
                      disabled={busy}
                      onChange={(event) => setAction(action.code, { limit: event.target.value })}
                    />
                    <span className="mt-0.5 block text-xs text-ink-3">
                      目前生效 <span className="data">{action.effective_hourly_limit}</span> 次
                      {action.hourly_limit === null ? "（沿用預設）" : ""}
                    </span>
                  </Td>
                </Tr>
              );
            })}
          </tbody>
        </Table>
      </section>

      <section aria-label="Maintenance Agent" className="border border-rule bg-paper p-3 rounded-[var(--radius)]">
        <h2 className="mb-1">Maintenance Agent（{agent.code}）</h2>
        <p className="flex flex-wrap items-center gap-2">
          <Pill tone={agent.status === "enabled" ? "ok" : "gray"}>{agent.status === "enabled" ? "已啟用" : "未啟用"}</Pill>
          {!agent.implemented ? <Pill tone="warn">尚未實作</Pill> : null}
          <Link href="/agents" className="text-ink-2 underline-offset-2 hover:underline">
            到 Agent 管理調整啟用狀態
          </Link>
        </p>
      </section>

      {notice ? (
        <p role="status" className="rounded-[var(--radius)] border border-rule bg-copy4 p-2 text-ink-2">
          {notice}
        </p>
      ) : null}
      {localError ? (
        <p role="alert" className="text-bad">
          {localError}
        </p>
      ) : null}
      {failure ? <FailureNotice result={failure} /> : null}
      <Button type="submit" disabled={!dirty || busy}>
        {busy ? "儲存中…" : "儲存"}
      </Button>
    </form>
  );
}
