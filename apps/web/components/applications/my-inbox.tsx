"use client";

import Link from "next/link";
import * as React from "react";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/runtime/field-format";
import { pageHref } from "@/components/runtime/navigation";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { AuthedClientOptions } from "@/lib/projects-api";
import { describeFailure, getMeInbox } from "@/lib/projects-api";

const LIMIT = 50;

/** 我的待簽：跨應用等我處理的簽核（`GET /api/v1/me/inbox`），點一列進該記錄的明細頁。 */
export function MyInbox({ clientOptions }: { clientOptions?: AuthedClientOptions }) {
  const loader = useLoader(() => getMeInbox(LIMIT, clientOptions), []);
  const state = loader.state;
  if (state.status === "loading") return <LoadingState label="正在載入待簽項目…" />;
  if (state.status === "error") {
    const unconfigured = state.result.kind === "http" && state.result.status === 503;
    return (
      <ErrorState title={unconfigured ? "暫時無法取得待簽項目" : "無法載入待簽項目"}>
        {describeFailure(state.result)}
      </ErrorState>
    );
  }
  const { items, pending_total: total, unavailable_apps: unavailable } = state.data;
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
                        href={pageHref(item.app.code, item.detail_page, item.record_id)}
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
