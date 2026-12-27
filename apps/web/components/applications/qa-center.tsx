"use client";

import type { QaPassRate, QaRun, QaRunStatus } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { listQaRuns, passRatesFromMeta } from "@/lib/qa-api";

import { Pager } from "./pager";
import { QA_TRIGGER_LABEL, QaRunStatusPill, QaTypeSummary, formatRate, qaRunStatusLabel } from "./qa-format";

const PAGE_SIZE = 20;
const STATUSES: readonly QaRunStatus[] = ["queued", "running", "passed", "failed", "cancelled", "error"];

interface QaRunsPage {
  items: QaRun[];
  total: number;
  rates: QaPassRate[];
}

async function load(params: Parameters<typeof listQaRuns>[0]): Promise<ApiResult<QaRunsPage>> {
  const result = await listQaRuns(params);
  if (!result.ok) return result;
  return {
    ...result,
    data: {
      items: result.data,
      total: Number(result.meta.total ?? result.data.length),
      rates: passRatesFromMeta(result.meta),
    },
  };
}

/** 到該應用「測試」分頁的這次執行明細。 */
export function qaRunHref(run: Pick<QaRun, "id" | "application">): string {
  const query = new URLSearchParams({ tab: "tests", run: run.id });
  return `/applications/${encodeURIComponent(run.application.id)}?${query.toString()}`;
}

/** QA 中心：全平台最近的 QA 執行（依應用、狀態篩選）與各應用最近 30 天的通過率。 */
export function QaCenter() {
  const [applicationId, setApplicationId] = React.useState("");
  const [status, setStatus] = React.useState<QaRunStatus | "">("");
  const [page, setPage] = React.useState(1);
  // 篩選後 `meta.pass_rates` 可能只剩一個應用：累積看過的應用，讓下拉選單與通過率不會縮水
  const [known, setKnown] = React.useState<Record<string, QaPassRate>>({});
  const loader = useLoader(
    () => load({ applicationId: applicationId || undefined, status: status || undefined, page, pageSize: PAGE_SIZE }),
    [applicationId, status, page],
  );
  const state = loader.state;
  React.useEffect(() => {
    if (state.status !== "ready") return;
    const rates = state.data.rates;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 把這次回應的通過率併入已知清單
    if (rates.length) setKnown((current) => ({ ...current, ...Object.fromEntries(rates.map((r) => [r.application.id, r])) }));
  }, [state]);

  // 這次回應的通過率立刻併入（不等 effect 寫進 state），畫面第一次就有完整的下拉選項
  const latest = state.status === "ready" ? state.data.rates : [];
  const merged = { ...known, ...Object.fromEntries(latest.map((r) => [r.application.id, r])) };
  const rates = Object.values(merged);

  return (
    <div className="space-y-6">
      <section aria-labelledby="qa-rates-title">
        <h2 id="qa-rates-title" className="mb-2">
          最近 30 天通過率
        </h2>
        {rates.length === 0 ? (
          <p className="text-ink-3">{state.status === "loading" ? "正在載入…" : "最近 30 天還沒有已完成的 QA 執行。"}</p>
        ) : (
          <Table aria-label="各應用通過率">
            <thead>
              <tr>
                <Th>應用</Th>
                <Th numeric>通過／已完成</Th>
                <Th numeric>通過率</Th>
              </tr>
            </thead>
            <tbody>
              {rates.map((item) => (
                <Tr key={item.application.id}>
                  <Td>
                    {item.application.name}
                    <p className="data text-[12px] text-ink-3">{item.application.code}</p>
                  </Td>
                  <Td numeric>
                    {item.passed}／{item.total}
                  </Td>
                  <Td numeric>{formatRate(item.rate)}</Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        )}
      </section>

      <section aria-labelledby="qa-runs-title">
        <h2 id="qa-runs-title" className="mb-2">
          最近的執行
        </h2>
        <form role="search" aria-label="篩選 QA 執行" className="mb-3 flex flex-wrap items-end gap-2" onSubmit={(e) => e.preventDefault()}>
          <div>
            <Label htmlFor="qa-application">應用</Label>
            <Select
              id="qa-application"
              value={applicationId}
              onChange={(event) => {
                setApplicationId(event.target.value);
                setPage(1);
              }}
            >
              <option value="">全部應用</option>
              {rates.map((item) => (
                <option key={item.application.id} value={item.application.id}>
                  {item.application.name}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <Label htmlFor="qa-status">狀態</Label>
            <Select
              id="qa-status"
              value={status}
              onChange={(event) => {
                setStatus(event.target.value as QaRunStatus | "");
                setPage(1);
              }}
            >
              <option value="">全部狀態</option>
              {STATUSES.map((item) => (
                <option key={item} value={item}>
                  {qaRunStatusLabel(item)}
                </option>
              ))}
            </Select>
          </div>
        </form>

        {state.status === "loading" ? <LoadingState label="正在載入 QA 執行…" /> : null}
        {state.status === "error" ? <ErrorState title="無法載入 QA 執行">{describeFailure(state.result)}</ErrorState> : null}
        {state.status === "ready" ? (
          state.data.items.length === 0 ? (
            <EmptyState title={applicationId || status ? "沒有符合條件的 QA 執行" : "還沒有 QA 執行"} />
          ) : (
            <>
              <Table aria-label="QA 執行列表">
                <thead>
                  <tr>
                    <Th>應用</Th>
                    <Th numeric>版本</Th>
                    <Th>狀態</Th>
                    <Th>各類型通過數</Th>
                    <Th>觸發方式</Th>
                    <Th>開始</Th>
                    <Th>完成</Th>
                  </tr>
                </thead>
                <tbody>
                  {state.data.items.map((run) => (
                    <Tr key={run.id}>
                      <Td>
                        <Link href={qaRunHref(run)} className="font-medium text-ink-2 underline">
                          {run.application.name}
                        </Link>
                        <p className="data text-[12px] text-ink-3">{run.application.code}</p>
                      </Td>
                      <Td numeric>v{run.version}</Td>
                      <Td>
                        <QaRunStatusPill status={run.status} />
                      </Td>
                      <Td>
                        <QaTypeSummary summary={run.summary} />
                      </Td>
                      <Td>{QA_TRIGGER_LABEL[run.triggered_by] ?? run.triggered_by}</Td>
                      <Td className="data whitespace-nowrap">{formatDateTime(run.started_at)}</Td>
                      <Td className="data whitespace-nowrap">{formatDateTime(run.completed_at)}</Td>
                    </Tr>
                  ))}
                </tbody>
              </Table>
              <Pager page={page} pageSize={PAGE_SIZE} total={state.data.total} onPage={setPage} />
            </>
          )
        ) : null}
      </section>
    </div>
  );
}
