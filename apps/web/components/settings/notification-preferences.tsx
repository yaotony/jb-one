"use client";

import type {
  NotificationChannel,
  NotificationPreference,
  NotificationPreferencesData,
} from "@jb-one/shared-types";
import * as React from "react";

import { useLoader } from "@/components/admin/use-loader";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { FailureNotice } from "@/components/admin/form-bits";
import { Button } from "@/components/ui/button";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import type { ApiClientOptions, ApiResult } from "@/lib/api-client";
import { getNotificationPreferences, updateNotificationPreferences } from "@/lib/notifications-api";

/** 全部事件列的 event_type（對應後端 null）。 */
const ALL_EVENTS = "";

/** 本畫面只編輯「全部專案」的列；key＝`事件代碼|管道`，事件為空字串代表全部事件。 */
type Explicit = Record<string, boolean>;
const keyOf = (eventType: string, channel: NotificationChannel) => `${eventType}|${channel}`;

function initialExplicit(preferences: NotificationPreference[]): Explicit {
  const result: Explicit = {};
  for (const row of preferences) {
    if (row.project_id === null) result[keyOf(row.event_type ?? ALL_EVENTS, row.channel)] = row.enabled;
  }
  return result;
}

export function NotificationPreferences({ clientOptions }: { clientOptions?: ApiClientOptions }) {
  const { state } = useLoader(() => getNotificationPreferences(clientOptions), []);
  if (state.status === "loading") return <LoadingState label="載入通知偏好…" />;
  if (state.status === "error") {
    return <ErrorState title="無法載入通知偏好">{describeFailure(state.result)}</ErrorState>;
  }
  return <PreferencesForm initial={state.data} clientOptions={clientOptions} />;
}

function PreferencesForm({
  initial,
  clientOptions,
}: {
  initial: NotificationPreferencesData;
  clientOptions?: ApiClientOptions;
}) {
  const [data, setData] = React.useState(initial);
  const [explicit, setExplicit] = React.useState<Explicit>(() => initialExplicit(initial.preferences));
  const [dirty, setDirty] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [saved, setSaved] = React.useState(false);
  const [failure, setFailure] = React.useState<Extract<ApiResult<unknown>, { ok: false }> | null>(null);

  const allEventsValue = (channel: NotificationChannel) => explicit[keyOf(ALL_EVENTS, channel)] ?? true;
  const valueOf = (eventType: string, channel: NotificationChannel) =>
    eventType === ALL_EVENTS
      ? allEventsValue(channel)
      : (explicit[keyOf(eventType, channel)] ?? allEventsValue(channel));
  const isInherited = (eventType: string, channel: NotificationChannel) =>
    eventType !== ALL_EVENTS && explicit[keyOf(eventType, channel)] === undefined;

  const toggle = (eventType: string, channel: NotificationChannel, checked: boolean) => {
    setExplicit((previous) => {
      const next = { ...previous };
      const key = keyOf(eventType, channel);
      // 事件列切回與「全部事件」相同的值＝改回沿用，刪掉該列（不留冗餘列）。
      const inherited = previous[keyOf(ALL_EVENTS, channel)] ?? true;
      if (eventType !== ALL_EVENTS && checked === inherited) delete next[key];
      else next[key] = checked;
      return next;
    });
    setDirty(true);
    setSaved(false);
  };

  const save = async () => {
    setSaving(true);
    setFailure(null);
    setSaved(false);
    // 保留 GET 回來的所有專案層級列原樣；全部專案的列由畫面上「有明確設定」的格子重建。
    const kept = data.preferences.filter((row) => row.project_id !== null);
    const mine: NotificationPreference[] = Object.entries(explicit).map(([key, enabled]) => {
      const [eventType = ALL_EVENTS, channel] = key.split("|");
      return {
        project_id: null,
        event_type: eventType === ALL_EVENTS ? null : eventType,
        channel: channel as NotificationChannel,
        enabled,
      };
    });
    const result = await updateNotificationPreferences({ preferences: [...kept, ...mine] }, clientOptions);
    setSaving(false);
    if (!result.ok) {
      setFailure(result);
      return;
    }
    setData(result.data);
    setExplicit(initialExplicit(result.data.preferences));
    setDirty(false);
    setSaved(true);
  };

  const rows = [{ code: ALL_EVENTS, label: "全部事件" }, ...data.event_types];

  return (
    <section aria-labelledby="notification-preferences-title" className="mb-8">
      <h2 id="notification-preferences-title" className="mb-1 text-[14px]">
        通知偏好
      </h2>
      <p className="mb-3 text-ink-2">
        自動化流程寄送通知時，依這裡的設定決定要用哪些管道。預設全部開啟；目前只設定「全部專案」。
      </p>
      <Table>
        <thead>
          <tr>
            <Th>事件</Th>
            {data.channels.map((channel) => (
              <Th key={channel.code}>{channel.label}</Th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((event) => (
            <Tr key={event.code || "all"}>
              <Td className={event.code === ALL_EVENTS ? "font-bold" : undefined}>
                {event.label}
                {event.code === ALL_EVENTS ? <span className="ml-2 text-[12px] font-normal text-ink-3">預設值</span> : null}
              </Td>
              {data.channels.map((channel) => {
                const inherited = isInherited(event.code, channel.code);
                return (
                  <Td key={channel.code}>
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        className="size-4 accent-[var(--ink)]"
                        aria-label={`${event.label} – ${channel.label}`}
                        checked={valueOf(event.code, channel.code)}
                        onChange={(e) => toggle(event.code, channel.code, e.target.checked)}
                      />
                      {inherited ? <span className="text-[12px] text-ink-3">沿用全部事件</span> : null}
                    </label>
                  </Td>
                );
              })}
            </Tr>
          ))}
        </tbody>
      </Table>
      {failure ? (
        <div className="mt-3">
          <FailureNotice result={failure} />
        </div>
      ) : null}
      <div className="mt-3 flex items-center gap-3">
        <Button onClick={save} disabled={!dirty || saving}>
          {saving ? "儲存中…" : "儲存"}
        </Button>
        {saved ? (
          <span role="status" className="text-ok">
            已儲存
          </span>
        ) : null}
      </div>
    </section>
  );
}
