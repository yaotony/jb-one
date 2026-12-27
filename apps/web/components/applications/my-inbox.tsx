"use client";

import type { MeInbox, RuntimeEnv } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/runtime/field-format";
import { pageHref } from "@/components/runtime/navigation";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { AuthedClientOptions } from "@/lib/projects-api";
import { describeFailure, getMeInbox } from "@/lib/projects-api";

const LIMIT = 50;

/** 我的待簽：跨應用等我處理的簽核（`GET /api/v1/me/inbox`），點一列進該記錄的明細頁。 */
export function MyInbox({ clientOptions }: { clientOptions?: AuthedClientOptions }) {
  // 預設不指定環境，讓後端決定；使用者切換後才帶 `environment`。
  const [selected, setSelected] = React.useState<RuntimeEnv | undefined>(undefined);
  const loader = useLoader(() => getMeInbox(LIMIT, clientOptions, selected), [selected]);
  const state = loader.state;
  const current = selected ?? (state.status === "ready" ? state.data.environment : undefined);
  return (
    <div>
      <EnvironmentSwitch current={current} onSelect={setSelected} />
      <InboxBody state={state} />
    </div>
  );
}

const ENV_OPTIONS: { value: RuntimeEnv; label: string }[] = [
  { value: "production", label: "正式環境" },
  { value: "test", label: "測試環境" },
];

function EnvironmentSwitch({
  current,
  onSelect,
}: {
  current: RuntimeEnv | undefined;
  onSelect: (environment: RuntimeEnv) => void;
}) {
  return (
    <div role="group" aria-label="待簽環境" className="mb-3 flex gap-1.5">
      {ENV_OPTIONS.map((option) => (
        <Button
          key={option.value}
          variant={current === option.value ? "primary" : "secondary"}
          aria-pressed={current === option.value}
          onClick={() => onSelect(option.value)}
        >
          {option.label}
        </Button>
      ))}
    </div>
  );
}

function InboxBody({ state }: { state: ReturnType<typeof useLoader<MeInbox>>["state"] }) {
  if (state.status === "loading") return <LoadingState label="正在載入待簽項目…" />;
  if (state.status === "error") {
    const unconfigured = state.result.kind === "http" && state.result.status === 503;
    return (
      <ErrorState title={unconfigured ? "暫時無法取得待簽項目" : "無法載入待簽項目"}>
        {describeFailure(state.result)}
      </ErrorState>
    );
  }
  const { items, pending_total: total, unavailable_apps: unavailable, environment } = state.data;
  const appNames = new Map(state.data.apps.map((app) => [app.code, app.name]));
  return (
    <div>
      {unavailable.length > 0 ? (
        <div role="status" className="mb-3 rounded-[var(--radius)] border border-warn/50 bg-warn-bg p-3 text-warn">
          <p className="font-bold">有些應用暫時讀不到，下面的待簽可能不完整</p>
          <p data-testid="unavailable-apps">
            {unavailable.map((appCode) => appNames.get(appCode) ?? appCode).join("、")}
          </p>
        </div>
      ) : null}
      {items.length === 0 ? (
        <EmptyState title="目前沒有等你簽核的項目" />
      ) : (
        <>
          <p className="mb-2 text-ink-2" data-testid="inbox-total">
            共 {total} 筆等你簽核
            {total > items.length ? `，先列出最早的 ${items.length} 筆` : null}
          </p>
          <Table aria-label="待簽項目">
            <thead>
              <tr>
                <Th>應用</Th>
                <Th>資料</Th>
                <Th>關卡</Th>
                <Th>申請人</Th>
                <Th>送出時間</Th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <Tr key={`${item.instance_id}-${item.step.code}`}>
                  <Td>{item.app.name}</Td>
                  <Td>
                    {item.detail_page ? (
                      <Link
                        href={pageHref(item.app.code, environment, item.detail_page, item.record_id)}
                        className="font-bold underline-offset-2 hover:underline"
                      >
                        {item.title ?? "（未命名）"}
                      </Link>
                    ) : (
                      <span className="font-bold">{item.title ?? "（未命名）"}</span>
                    )}
                    <span className="ml-2 text-ink-3">{item.entity.name}</span>
                  </Td>
                  <Td>
                    {item.step.name}
                    <span className="ml-2 text-ink-3">{item.transition.name}</span>
                  </Td>
                  <Td>
                    {item.requested_by.name}
                    {item.requested_department?.name ? (
                      <span className="ml-2 text-ink-3">{item.requested_department.name}</span>
                    ) : null}
                  </Td>
                  <Td className="data whitespace-nowrap">{formatDateTime(item.submitted_at)}</Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        </>
      )}
    </div>
  );
}
