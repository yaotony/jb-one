import type { IncidentEvent } from "@jb-one/shared-types";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { Pill } from "@/components/ui/pill";

import { EVENT_TYPE_LABEL, actorLabel, describeIncidentEvent } from "./ops-format";

/**
 * 異常時間軸：告警→診斷→動作→驗證→備註→狀態變更，依事件 id（時間）由舊到新。
 * 用有序清單加撕線；每筆有類型膠囊（形狀與文字都帶資訊）、描述、經手者與時間。
 */
export function IncidentTimeline({ events }: { events: readonly IncidentEvent[] }) {
  if (events.length === 0) return <p className="text-ink-3">還沒有時間軸事件。</p>;
  return (
    <ol aria-label="異常時間軸" className="border border-rule bg-paper rounded-[var(--radius)]">
      {events.map((event) => {
        const meta = EVENT_TYPE_LABEL[event.type] ?? { label: event.type, tone: "gray" as const };
        return (
          <li
            key={event.id}
            data-testid={`event-${event.id}`}
            data-type={event.type}
            className="flex gap-3 border-b border-dashed border-rule p-3 last:border-b-0 max-tablet:flex-col max-tablet:gap-1"
          >
            <div className="flex w-[11.5rem] shrink-0 flex-col gap-1 max-tablet:w-auto max-tablet:flex-row max-tablet:items-center max-tablet:gap-2">
              <Pill tone={meta.tone} className="self-start">
                {meta.label}
              </Pill>
              <time className="data text-xs text-ink-3" dateTime={event.created_at}>
                {formatTimestamp(event.created_at)}
              </time>
            </div>
            <div className="min-w-0 flex-1">
              <p className="break-words">{describeIncidentEvent(event)}</p>
              <p className="text-xs text-ink-3">{actorLabel(event.actor)}</p>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
