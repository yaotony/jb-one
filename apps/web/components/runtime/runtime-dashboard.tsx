"use client";

import { useRuntimeEnvironment } from "./runtime-environment";
import type {
  Dsl,
  RuntimeDashboardGroup,
  RuntimeGroupByWidgetResult,
  RuntimeManifest,
  RuntimeReportWidgetResult,
  RuntimeWidgetResult,
} from "@jb-one/shared-types";
import * as React from "react";

import { useLoader } from "@/components/admin/use-loader";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiClientOptions } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { getDashboardData } from "@/lib/runtime-api";

import { formatDateTime } from "./field-format";
import { formatMetric } from "./format-metric";
import { PageHeading } from "./page-heading";
import { ReportWidget } from "./runtime-report";

export { formatMetric };

function toNumber(value: number | string): number {
  const number = Number(value);
  return Number.isFinite(number) ? number : 0;
}

function groupLabel(group: RuntimeDashboardGroup): string {
  return group.label ?? (group.key === null ? "（未填）" : "（無法檢視）");
}

/** 分組長條：單一系列、單一色相；標題就是圖名，不需要圖例。每列都有文字數值，等於資料表。 */
function GroupBars({ widget }: { widget: RuntimeGroupByWidgetResult }) {
  const max = Math.max(0, ...widget.groups.map((group) => toNumber(group.value)));
  if (widget.groups.length === 0) {
    return <p className="text-ink-3">目前沒有資料</p>;
  }
  return (
    <ul aria-label={widget.title} className="m-0 grid list-none gap-1.5 p-0">
      {widget.groups.map((group, index) => {
        const label = groupLabel(group);
        const number = toNumber(group.value);
        const width = max > 0 ? Math.max((number / max) * 100, number > 0 ? 1.5 : 0) : 0;
        return (
          <li
            key={`${String(group.key)}-${index}`}
            title={`${label}：${formatMetric(group.value)}`}
            className="grid grid-cols-[minmax(80px,160px)_1fr_auto] items-center gap-3 max-tablet:grid-cols-[minmax(64px,110px)_1fr_auto]"
          >
            <span className="truncate text-ink-2">{label}</span>
            <span className="h-3.5 rounded-r-[4px] bg-rule-2" aria-hidden="true">
              <span
                data-testid="bar"
                className="block h-full rounded-r-[4px] bg-ink-2"
                style={{ width: `${width}%` }}
              />
            </span>
            <span className="data min-w-8 text-right">{formatMetric(group.value)}</span>
          </li>
        );
      })}
    </ul>
  );
}

function Widgets({
  code,
  manifest,
  widgets,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  widgets: RuntimeWidgetResult[];
  clientOptions?: ApiClientOptions;
}) {
  const numbers = widgets.filter(
    (widget): widget is Exclude<RuntimeWidgetResult, RuntimeGroupByWidgetResult | RuntimeReportWidgetResult> =>
      widget.type === "count" || widget.type === "sum",
  );
  const cards = widgets.filter(
    (widget): widget is RuntimeGroupByWidgetResult | RuntimeReportWidgetResult =>
      widget.type === "group_by" || widget.type === "report",
  );
  return (
    <>
      {numbers.length > 0 ? (
        <dl className="figures mb-6" aria-label="統計數字">
          {numbers.map((widget) => (
            <div key={widget.code} className="figure" data-testid={`widget-${widget.code}`}>
              <dt className="text-ink-2">{widget.title}</dt>
              <dd className="data figure-value">{formatMetric(widget.value)}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      <div className="grid gap-6 [grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr))]">
        {cards.map((widget) =>
          widget.type === "report" ? (
            <ReportWidget key={widget.code} code={code} manifest={manifest} widget={widget} clientOptions={clientOptions} />
          ) : (
            <section
              key={widget.code}
              aria-label={widget.title}
              data-testid={`widget-${widget.code}`}
              className="min-w-0 border border-dashed border-rule p-4"
            >
              <h2 className="mb-3 text-[14px] font-bold">{widget.title}</h2>
              <GroupBars widget={widget} />
            </section>
          ),
        )}
      </div>
    </>
  );
}

/** dashboard 頁：依 DSL 的 `dashboard` 代碼呼叫 runtime，count／sum 是數字卡，group_by 是分組長條。 */
export function RuntimeDashboardPage({
  code,
  manifest,
  page,
  title,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: Dsl.DashboardPage;
  title: string;
  clientOptions?: ApiClientOptions;
}) {
  const env = useRuntimeEnvironment();
  const loader = useLoader(() => getDashboardData(code, env, page.dashboard, clientOptions), [code, env, page.dashboard]);
  const state = loader.state;
  return (
    <>
      <PageHeading
        title={title}
        actions={
          state.status === "ready" ? (
            <span className="text-[12.5px] text-ink-3">統計時間 {formatDateTime(state.data.generated_at)}</span>
          ) : null
        }
      />
      {state.status === "loading" ? <LoadingState label="正在載入統計…" /> : null}
      {state.status === "error" ? (
        <ErrorState title="無法載入統計">{describeFailure(state.result)}</ErrorState>
      ) : null}
      {state.status === "ready" ? (
        state.data.widgets.length === 0 ? (
          <EmptyState title="這個 Dashboard 還沒有統計項目" />
        ) : (
          <Widgets code={code} manifest={manifest} widgets={state.data.widgets} clientOptions={clientOptions} />
        )
      ) : null}
    </>
  );
}
