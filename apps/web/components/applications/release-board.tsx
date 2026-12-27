"use client";

import type { Release } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { listReleases } from "@/lib/releases-api";
import { cn } from "@/lib/utils";

import { DASH } from "./application-status";
import { Pager } from "./pager";
import { ChangeClassPill, CheckPill, ReleaseStatusPill, STAGE_LABEL, versionArrow } from "./release-format";

const PAGE_SIZE = 20;

const TABS = [
  { id: "awaiting", label: "待我核准" },
  { id: "all", label: "全部" },
] as const;
type TabId = (typeof TABS)[number]["id"];

async function load(tab: TabId, page: number): Promise<ApiResult<{ items: Release[]; total: number }>> {
  const result = await listReleases({ awaitingMe: tab === "awaiting", page, pageSize: PAGE_SIZE });
  if (!result.ok) return result;
  return { ...result, data: { items: result.data, total: Number(result.meta.total ?? result.data.length) } };
}

/** 版本比較的深連結：應用明細的版本分頁直接開啟比較。第一次發布沒有 base 版本，不提供。 */
export function compareHref(release: Pick<Release, "application" | "base_version" | "version">): string | null {
  if (!release.base_version) return null;
  const query = new URLSearchParams({ tab: "versions", from: release.base_version.id, to: release.version.id });
  return `/applications/${encodeURIComponent(release.application.id)}?${query.toString()}`;
}

/** 發布核准頁：「待我核准」與「全部」兩個分頁，每筆連到申請明細。 */
export function ReleaseBoard({ initialTab }: { initialTab?: string | null }) {
  const [tab, setTab] = React.useState<TabId>(() => (initialTab === "all" ? "all" : "awaiting"));
  const [page, setPage] = React.useState(1);
  const loader = useLoader(() => load(tab, page), [tab, page]);
  const baseId = React.useId();
  const state = loader.state;

  function selectTab(next: TabId) {
    setTab(next);
    setPage(1);
  }

  return (
    <div>
      <div role="tablist" aria-label="發布核准分頁" className="mb-4 flex gap-1 border-b border-dashed border-rule">
        {TABS.map((item) => {
          const selected = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              id={`${baseId}-tab-${item.id}`}
              aria-selected={selected}
              aria-controls={`${baseId}-panel`}
              onClick={() => selectTab(item.id)}
              className={cn(
                "-mb-px border-b-2 px-3 py-1.5 text-ink-2 hover:text-ink",
                selected ? "border-ink font-bold text-ink" : "border-transparent",
              )}
            >
              {item.label}
            </button>
          );
        })}
      </div>

      <div role="tabpanel" id={`${baseId}-panel`} aria-labelledby={`${baseId}-tab-${tab}`}>
        {state.status === "loading" ? <LoadingState label="正在載入發布申請…" /> : null}
        {state.status === "error" ? <ErrorState title="無法載入發布申請">{describeFailure(state.result)}</ErrorState> : null}
        {state.status === "ready" ? (
          state.data.items.length === 0 ? (
            <EmptyState title={tab === "awaiting" ? "目前沒有等你核准的申請" : "還沒有發布申請"} />
          ) : (
            <>
              <Table aria-label="發布申請列表">
                <thead>
                  <tr>
                    <Th>應用</Th>
                    <Th>版本</Th>
                    <Th>變更類型</Th>
                    <Th>目前階段</Th>
                    <Th>申請者</Th>
                    <Th>掃描</Th>
                    <Th>QA</Th>
                    <Th>版本比較</Th>
                    <Th>申請時間</Th>
                  </tr>
                </thead>
                <tbody>
                  {state.data.items.map((release) => {
                    const compare = compareHref(release);
                    return (
                      <Tr key={release.id}>
                        <Td>
                          <Link href={`/applications/releases/${release.id}`} className="font-medium text-ink-2 underline">
                            {release.application.name}
                          </Link>
                          <p className="data text-[12px] text-ink-3">{release.application.code}</p>
                        </Td>
                        <Td className="data whitespace-nowrap">{versionArrow(release.base_version, release.version)}</Td>
                        <Td>
                          <ChangeClassPill value={release.change_class} />
                        </Td>
                        <Td>
                          <ReleaseStatusPill status={release.status} />
                          {release.current_stage ? (
                            <p className="text-[12px] text-ink-3">等 {STAGE_LABEL[release.current_stage]}</p>
                          ) : null}
                        </Td>
                        <Td>
                          {release.requested_by ? release.requested_by.username : <span className="text-ink-3">{DASH}</span>}
                        </Td>
                        <Td>
                          <CheckPill status={release.scan_status} />
                        </Td>
                        <Td>
                          <CheckPill status={release.qa_status} />
                        </Td>
                        <Td>
                          {compare ? (
                            <Link href={compare} className="text-ink-2 underline">
                              比較版本
                            </Link>
                          ) : (
                            <span className="text-ink-3">{DASH}</span>
                          )}
                        </Td>
                        <Td className="data whitespace-nowrap">{formatDateTime(release.created_at)}</Td>
                      </Tr>
                    );
                  })}
                </tbody>
              </Table>
              <Pager page={page} pageSize={PAGE_SIZE} total={state.data.total} onPage={setPage} />
            </>
          )
        ) : null}
      </div>
    </div>
  );
}
