"use client";

import { useRuntimeEnvironment } from "./runtime-environment";
import type {
  Dsl,
  RuntimeManifest,
  RuntimeReportCell,
  RuntimeReportColumn,
  RuntimeReportData,
  RuntimeReportExportFormat,
  RuntimeReportQuery,
  RuntimeReportRange,
  RuntimeReportWidgetResult,
} from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiClientOptions, ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { downloadReport, getReportData, saveBlob, type ReportDownload } from "@/lib/runtime-api";

import { Dash, formatDateTime, formatDecimal } from "./field-format";
import { formatMetric } from "./format-metric";
import { pageHref } from "./navigation";
import { PageHeading } from "./page-heading";
import { DepartmentSelect } from "./pickers";


// ---- 格式化 ----

function isEmptyCell(cell: RuntimeReportCell | undefined): boolean {
  return !cell || ((cell.label === null || cell.label === "") && (cell.value === null || cell.value === ""));
}

/** 一格的顯示文字：有 label 用 label；否則依欄位型別（decimal 是字串，只補位數與千分位，不轉浮點數）。沒有值是「—」。 */
export function formatReportCell(cell: RuntimeReportCell | undefined, column: RuntimeReportColumn | undefined): string {
  if (!cell) return "—";
  if (cell.label !== null && cell.label !== "") return cell.label;
  const value = cell.value;
  if (value === null || value === "") return "—";
  switch (column?.type) {
    case "integer":
      return formatMetric(String(value));
    case "decimal":
      return formatMetric(formatDecimal(value as string | number, column.scale ?? 2));
    case "datetime":
      return formatDateTime(String(value));
    case "boolean":
      return value === true || value === "true" ? "是" : "否";
    default:
      return String(value);
  }
}

function formatNumber(value: number, column: RuntimeReportColumn | undefined): string {
  return formatMetric(column?.type === "decimal" ? value.toFixed(column.scale ?? 2) : String(value));
}

function toNumber(cell: RuntimeReportCell | undefined): number {
  const number = Number(cell?.value);
  return Number.isFinite(number) ? number : 0;
}

// ---- 圖表資料 ----

const MAX_SLOTS = 8;
const OTHER = "其他";

/** 固定順序取色（不循環）；超過 8 個的項目併入「其他」，用中性灰。 */
function slotColor(index: number, other = false): string {
  return other ? "var(--ink-3)" : `var(--viz-${(index % MAX_SLOTS) + 1})`;
}

interface Point {
  value: number;
  text: string;
}

interface ChartModel {
  measure: RuntimeReportColumn;
  categories: string[];
  /** 沒有第二個分組時是空陣列。 */
  series: string[];
  points: Map<string, Point>;
}

const key = (category: string, series: string | null) => `${category}\u0000${series ?? ""}`;

function labelOf(cell: RuntimeReportCell | undefined, column: RuntimeReportColumn | undefined): string {
  return isEmptyCell(cell) ? "（未填）" : formatReportCell(cell, column);
}

/** 依 `chart.measure／category／series` 把 rows 整理成 類別×系列→數值；系列超過 8 個時，第 8 個起併成「其他」。 */
function buildModel(data: RuntimeReportData): ChartModel | null {
  const { chart, columns, rows } = data;
  const measureIndex = columns.findIndex((column) => column.key === chart.measure);
  if (measureIndex < 0) return null;
  const categoryIndex = chart.category ? columns.findIndex((column) => column.key === chart.category) : -1;
  const seriesIndex = chart.type !== "pie" && chart.series ? columns.findIndex((column) => column.key === chart.series) : -1;
  const measure = columns[measureIndex]!;

  const categories: string[] = [];
  const seriesNames: string[] = [];
  const raw: { category: string; series: string | null; cell: RuntimeReportCell | undefined }[] = [];
  for (const row of rows) {
    const category = categoryIndex >= 0 ? labelOf(row[categoryIndex], columns[categoryIndex]) : "";
    const series = seriesIndex >= 0 ? labelOf(row[seriesIndex], columns[seriesIndex]) : null;
    if (!categories.includes(category)) categories.push(category);
    if (series !== null && !seriesNames.includes(series)) seriesNames.push(series);
    raw.push({ category, series, cell: row[measureIndex] });
  }

  const folded = seriesNames.length > MAX_SLOTS;
  const series = folded ? [...seriesNames.slice(0, MAX_SLOTS - 1), OTHER] : seriesNames;
  const kept = new Set(series);
  const sums = new Map<string, { value: number; cell: RuntimeReportCell | undefined }>();
  for (const item of raw) {
    const name = item.series === null ? null : kept.has(item.series) ? item.series : OTHER;
    const k = key(item.category, name);
    const previous = sums.get(k);
    sums.set(k, { value: (previous?.value ?? 0) + toNumber(item.cell), cell: previous ? undefined : item.cell });
  }
  const points = new Map<string, Point>();
  for (const [k, sum] of sums) {
    points.set(k, { value: sum.value, text: sum.cell ? formatReportCell(sum.cell, measure) : formatNumber(sum.value, measure) });
  }
  return { measure, categories, series, points };
}

function Legend({ names }: { names: string[] }) {
  return (
    <ul aria-label="圖例" className="m-0 mb-3 flex list-none flex-wrap gap-x-4 gap-y-1 p-0 text-[12.5px] text-ink-2">
      {names.map((name, index) => (
        <li key={name} className="flex items-center gap-1.5">
          <span
            aria-hidden="true"
            className="inline-block size-2.5 rounded-[2px]"
            style={{ background: slotColor(index, name === OTHER && names.length === MAX_SLOTS) }}
          />
          {name}
        </li>
      ))}
    </ul>
  );
}

function seriesColor(model: ChartModel, index: number): string {
  return slotColor(index, model.series[index] === OTHER && model.series.length === MAX_SLOTS);
}

// ---- 長條 ----

function BarChart({ model, label }: { model: ChartModel; label: string }) {
  const max = Math.max(0, ...[...model.points.values()].map((point) => point.value));
  const width = (value: number) => (max > 0 ? Math.max((value / max) * 100, value > 0 ? 1.5 : 0) : 0);
  const grouped = model.series.length > 0;
  return (
    <div role="img" aria-label={label}>
      {grouped ? <Legend names={model.series} /> : null}
      <ul className="m-0 grid list-none gap-2 p-0">
        {model.categories.map((category) => (
          <li
            key={category}
            className="grid grid-cols-[minmax(80px,160px)_1fr] items-start gap-3 max-tablet:grid-cols-[minmax(64px,110px)_1fr]"
          >
            <span className="truncate pt-px text-ink-2" title={category}>
              {category}
            </span>
            <span className="grid gap-1">
              {(grouped ? model.series : [null]).map((name, index) => {
                const point = model.points.get(key(category, name));
                if (!point) return null;
                return (
                  <span
                    key={name ?? "all"}
                    title={`${category}${name ? `・${name}` : ""}：${point.text}`}
                    className="grid grid-cols-[1fr_auto] items-center gap-3"
                  >
                    <span className="h-3.5 rounded-r-[4px] bg-rule-2" aria-hidden="true">
                      <span
                        data-testid="bar"
                        className="block h-full rounded-r-[4px]"
                        style={{
                          width: `${width(point.value)}%`,
                          background: grouped ? seriesColor(model, index) : "var(--ink-2)",
                        }}
                      />
                    </span>
                    <span className="data min-w-8 text-right">{point.text}</span>
                  </span>
                );
              })}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// ---- 折線 ----

const W = 640;
const H = 280;
// right 要容得下最後一個置中的 X 軸標籤的一半（truncate 後最多 9 字 × 11px，#162）
const M = { left: 64, right: 56, top: 16, bottom: 44 };

function truncate(text: string, length = 8): string {
  return text.length > length ? `${text.slice(0, length)}…` : text;
}

function LineChart({ model, label }: { model: ChartModel; label: string }) {
  const names = model.series.length > 0 ? model.series : [null];
  const values = [...model.points.values()].map((point) => point.value);
  const lo = Math.min(0, ...values);
  let hi = Math.max(0, ...values);
  if (hi === lo) hi = lo + 1;
  const plotW = W - M.left - M.right;
  const plotH = H - M.top - M.bottom;
  const count = model.categories.length;
  const x = (index: number) => (count <= 1 ? M.left + plotW / 2 : M.left + (index * plotW) / (count - 1));
  const y = (value: number) => M.top + plotH - ((value - lo) / (hi - lo)) * plotH;
  const step = Math.ceil(count / 8);
  const ticks = [...new Set([lo, 0, hi])];
  return (
    <div role="img" aria-label={label}>
      {model.series.length > 0 ? <Legend names={model.series} /> : null}
      <div className="overflow-x-auto">
        <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full min-w-[420px]" aria-hidden="true">
          {ticks.map((tick) => (
            <g key={tick}>
              <line x1={M.left} x2={W - M.right} y1={y(tick)} y2={y(tick)} stroke="var(--rule-2)" strokeWidth={1} />
              <text x={M.left - 8} y={y(tick)} textAnchor="end" dominantBaseline="middle" fontSize={11} fill="var(--ink-3)">
                {formatNumber(tick, model.measure)}
              </text>
            </g>
          ))}
          {model.categories.map((category, index) =>
            index % step === 0 ? (
              <text key={category} x={x(index)} y={H - M.bottom + 18} textAnchor="middle" fontSize={11} fill="var(--ink-3)">
                {truncate(category)}
              </text>
            ) : null,
          )}
          {names.map((name, seriesIdx) => {
            const color = name === null ? "var(--ink-2)" : seriesColor(model, seriesIdx);
            const present = model.categories.flatMap((category, index) => {
              const point = model.points.get(key(category, name));
              return point ? [{ category, index, point }] : [];
            });
            return (
              <g key={name ?? "all"} data-testid="line-series">
                <polyline
                  fill="none"
                  stroke={color}
                  strokeWidth={2}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                  points={present.map((item) => `${x(item.index)},${y(item.point.value)}`).join(" ")}
                />
                {present.map((item) => (
                  <circle
                    key={item.category}
                    cx={x(item.index)}
                    cy={y(item.point.value)}
                    r={4}
                    fill={color}
                    stroke="var(--paper)"
                    strokeWidth={2}
                  >
                    <title>{`${item.category}${name ? `・${name}` : ""}：${item.point.text}`}</title>
                  </circle>
                ))}
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}

// ---- 圓餅（甜甜圈） ----

function PieChart({ model, label }: { model: ChartModel; label: string }) {
  const positive = model.categories.flatMap((category) => {
    const point = model.points.get(key(category, null));
    return point && point.value > 0 ? [{ category, value: point.value, text: point.text }] : [];
  });
  // 超過 8 類：前 7 類照列，其餘併成「其他」
  const slices =
    positive.length > MAX_SLOTS
      ? [
          ...positive.slice(0, MAX_SLOTS - 1),
          (() => {
            const value = positive.slice(MAX_SLOTS - 1).reduce((sum, item) => sum + item.value, 0);
            return { category: OTHER, value, text: formatNumber(value, model.measure) };
          })(),
        ]
      : positive;
  const total = slices.reduce((sum, slice) => sum + slice.value, 0);
  if (total <= 0) return <p className="text-ink-3">目前沒有可顯示的資料</p>;

  const R = 71;
  const circumference = 2 * Math.PI * R;
  const gap = slices.length > 1 ? 2 : 0;
  const arcs = slices.map((slice, index) => {
    const before = slices.slice(0, index).reduce((sum, item) => sum + item.value, 0);
    const start = (before / total) * circumference;
    const fraction = slice.value / total;
    const length = fraction * circumference;
    const arc = {
      ...slice,
      pct: `${(fraction * 100).toFixed(1)}%`,
      fraction,
      dash: `${Math.max(length - gap, 0)} ${circumference}`,
      offset: -start,
      mid: (start + length / 2) / circumference,
      color: slotColor(index, slice.category === OTHER && slices.length === MAX_SLOTS),
    };
    return arc;
  });

  return (
    <div role="img" aria-label={label} className="flex flex-wrap items-center gap-6">
      <svg viewBox="0 0 200 200" className="size-[200px] shrink-0 max-tablet:size-[160px]" aria-hidden="true">
        <g transform="rotate(-90 100 100)">
          {arcs.map((arc) => (
            <circle
              key={arc.category}
              data-testid="pie-slice"
              cx={100}
              cy={100}
              r={R}
              fill="none"
              stroke={arc.color}
              strokeWidth={38}
              strokeDasharray={arc.dash}
              strokeDashoffset={arc.offset}
            >
              <title>{`${arc.category}：${arc.text}（${arc.pct}）`}</title>
            </circle>
          ))}
        </g>
        {arcs
          .filter((arc) => arc.fraction >= 0.06)
          .map((arc) => {
            const angle = arc.mid * 2 * Math.PI - Math.PI / 2;
            return (
              <text
                key={arc.category}
                x={100 + R * Math.cos(angle)}
                y={100 + R * Math.sin(angle)}
                textAnchor="middle"
                dominantBaseline="middle"
                fontSize={11}
                fontWeight={700}
                fill="#fff"
                stroke="rgb(0 0 0 / 0.5)"
                strokeWidth={2.5}
                paintOrder="stroke"
              >
                {arc.pct}
              </text>
            );
          })}
      </svg>
      <ul aria-label="圖例" className="m-0 grid min-w-[200px] flex-1 list-none gap-1.5 p-0">
        {arcs.map((arc) => (
          <li key={arc.category} className="grid grid-cols-[auto_1fr_auto_auto] items-center gap-2">
            <span aria-hidden="true" className="inline-block size-2.5 rounded-[2px]" style={{ background: arc.color }} />
            <span className="truncate text-ink-2" title={arc.category}>
              {arc.category}
            </span>
            <span className="data text-right">{arc.text}</span>
            <span className="data w-14 text-right text-ink-3">{arc.pct}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// ---- 數字卡 ----

function NumberChart({ data }: { data: RuntimeReportData }) {
  const index = data.columns.findIndex((column) => column.key === data.chart.measure);
  const column = data.columns[index];
  const cell = data.rows[0]?.[index];
  return (
    <dl className="figures" aria-label={`${data.name}統計數字`}>
      <div className="figure" data-testid="report-number">
        <dt className="text-ink-2">{column?.label ?? data.name}</dt>
        <dd className="data figure-value">{cell ? formatReportCell(cell, column) : "0"}</dd>
      </div>
    </dl>
  );
}

/** 報表的圖：bar／line／pie／number；table 型別不畫圖（只有下方的表格）。自製 SVG／CSS，沒有圖表函式庫。 */
export function ReportChart({ data }: { data: RuntimeReportData }) {
  const type = data.chart.type;
  if (type === "table") return null;
  if (type === "number") return <NumberChart data={data} />;
  const model = buildModel(data);
  if (!model) return null;
  const typeName = { bar: "長條圖", line: "折線圖", pie: "圓餅圖" }[type];
  const label = `${data.name}（${typeName}，數值：${model.measure.label}）`;
  if (type === "bar") return <BarChart model={model} label={label} />;
  if (type === "line") return <LineChart model={model} label={label} />;
  return <PieChart model={model} label={label} />;
}

// ---- 表格 ----

function isNumericColumn(column: RuntimeReportColumn): boolean {
  return column.type === "integer" || column.type === "decimal";
}

function ReportTable({ data, limit }: { data: RuntimeReportData; limit?: number }) {
  const rows = limit ? data.rows.slice(0, limit) : data.rows;
  return (
    <Table>
      <caption className="sr-only">{data.name}資料表</caption>
      <thead>
        <tr>
          {data.columns.map((column) => (
            <Th key={column.key} numeric={isNumericColumn(column)}>
              {column.label}
            </Th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, rowIndex) => (
          <Tr key={rowIndex}>
            {data.columns.map((column, columnIndex) => {
              const cell = row[columnIndex];
              return (
                <Td key={column.key} numeric={isNumericColumn(column)}>
                  {isEmptyCell(cell) ? <Dash /> : formatReportCell(cell, column)}
                </Td>
              );
            })}
          </Tr>
        ))}
      </tbody>
    </Table>
  );
}

// ---- 錯誤訊息 ----

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

function loadFailureMessage(result: Failure): string {
  if (result.kind === "http" && (result.status === 504 || result.error.code === "REPORT_TIMEOUT")) {
    return "報表查詢逾時，請縮小日期區間或選擇部門後再試。";
  }
  return describeFailure(result);
}

function exportFailureMessage(failure: Extract<ReportDownload, { ok: false }>): string {
  if (failure.status === 413 || failure.code === "REPORT_TOO_LARGE") {
    return "報表資料量太大，無法匯出。請縮小日期區間或選擇部門後再試。";
  }
  if (failure.status === 504 || failure.code === "REPORT_TIMEOUT") {
    return "報表匯出逾時，請縮小日期區間或選擇部門後再試。";
  }
  if (failure.status === 403) return "你沒有權限匯出這份報表。";
  return failure.message;
}

// ---- 篩選 ----

type Mode = RuntimeReportRange | "custom";

interface Filters {
  mode: Mode;
  from: string;
  to: string;
  departmentId: string;
}

const PRESETS: { value: RuntimeReportRange; label: string }[] = [
  { value: "this_month", label: "本月" },
  { value: "last_month", label: "上個月" },
  { value: "this_year", label: "今年" },
  { value: "last_30_days", label: "最近 30 天" },
  { value: "all", label: "不限" },
];

const isPreset = (range: string | null | undefined): range is RuntimeReportRange =>
  PRESETS.some((preset) => preset.value === range);

/** 後端實際套用的參數 → 控制項的值（預設區間不在快速選項內時，改以自訂起迄日顯示）。 */
function filtersFromParameters(parameters: RuntimeReportData["parameters"]): Filters {
  const departmentId = parameters.department?.id ?? "";
  const from = parameters.from ?? "";
  const to = parameters.to ?? "";
  if (isPreset(parameters.range)) return { mode: parameters.range, from, to, departmentId };
  return { mode: from || to ? "custom" : "all", from, to, departmentId };
}

function filtersToQuery(filters: Filters | null): RuntimeReportQuery {
  if (!filters) return {};
  const query: RuntimeReportQuery = {};
  if (filters.mode === "custom") {
    if (filters.from || filters.to) {
      if (filters.from) query.from = filters.from;
      if (filters.to) query.to = filters.to;
    } else {
      query.range = "all";
    }
  } else {
    query.range = filters.mode;
  }
  if (filters.departmentId) query.department_id = filters.departmentId;
  return query;
}

const PAGE_SIZE = 50;
const CHART_PAGE_SIZE = 1000;

/** report 頁：篩選列、匯出、圖與表格。 */
export function RuntimeReportPage({
  code,
  manifest,
  page,
  title,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: Dsl.ReportPage;
  title: string;
  clientOptions?: ApiClientOptions;
}) {
  const env = useRuntimeEnvironment();
  const ids = React.useId();
  const definition = manifest.reports?.find((report) => report.code === page.report);

  const [filters, setFilters] = React.useState<Filters | null>(null);
  const [pageNo, setPageNo] = React.useState(1);
  // 非 table 圖型一次取全部（1000）；圖型先從 manifest 推測，回應後以實際為準
  const [chartType, setChartType] = React.useState<string>(definition?.chart?.type ?? "table");
  const paged = chartType === "table";
  const baseQuery = filtersToQuery(filters);
  const query: RuntimeReportQuery = paged
    ? { ...baseQuery, page: pageNo, page_size: PAGE_SIZE }
    : { ...baseQuery, page_size: CHART_PAGE_SIZE };

  const loader = useLoader(
    () => getReportData(code, env, page.report, query, clientOptions),
    [code, env, page.report, JSON.stringify(query)],
  );
  const state = loader.state;
  const loaded = state.status === "ready" ? state.data : null;
  const data = loaded?.data ?? null;
  const meta = loaded?.meta ?? null;
  if (data && data.chart.type !== chartType && (data.chart.type === "table") !== paged) {
    setChartType(data.chart.type);
  }

  const dateField = definition?.parameters?.date_field ?? data?.parameters.date_field ?? null;
  const departmentField = definition?.parameters?.department_field ?? data?.parameters.department_field ?? null;
  const defaultRange = definition?.parameters?.default_range ?? null;
  const effective: Filters =
    filters ??
    (data
      ? filtersFromParameters(data.parameters)
      : { mode: defaultRange && isPreset(defaultRange) ? defaultRange : "all", from: "", to: "", departmentId: "" });
  const showFilters = Boolean(dateField || departmentField) && (data !== null || definition !== undefined || filters !== null);
  const shownFrom = effective.mode === "custom" ? effective.from : (data?.parameters.from ?? "");
  const shownTo = effective.mode === "custom" ? effective.to : (data?.parameters.to ?? "");

  function apply(next: Filters) {
    setFilters(next);
    setPageNo(1);
  }
  function selectMode(mode: Mode) {
    const next: Filters = { ...effective, mode };
    if (mode === "custom") {
      next.from = shownFrom;
      next.to = shownTo;
    }
    apply(next);
  }
  function setDate(field: "from" | "to", value: string) {
    const next: Filters = { ...effective, mode: "custom", from: shownFrom, to: shownTo };
    next[field] = value;
    apply(next);
  }

  const [exporting, setExporting] = React.useState<RuntimeReportExportFormat | null>(null);
  const [exportError, setExportError] = React.useState<string | null>(null);
  const [exportNote, setExportNote] = React.useState<string | null>(null);
  async function onExport(format: RuntimeReportExportFormat) {
    setExporting(format);
    setExportError(null);
    setExportNote(null);
    const result = await downloadReport(code, env, page.report, format, baseQuery, clientOptions);
    setExporting(null);
    if (!result.ok) {
      setExportError(exportFailureMessage(result));
      return;
    }
    if (result.truncated) setExportNote("資料超過匯出上限，匯出檔只含前面的部分資料。");
    saveBlob(result.blob, result.filename);
  }

  const total = meta?.total ?? 0;
  const pageCount = meta ? Math.max(1, Math.ceil(meta.total / Math.max(meta.page_size, 1))) : 1;

  return (
    <>
      <PageHeading
        title={title}
        caption={data?.description}
        actions={
          <>
            <Button variant="secondary" disabled={exporting !== null} onClick={() => onExport("xlsx")}>
              {exporting === "xlsx" ? "匯出中…" : "匯出 Excel"}
            </Button>
            <Button variant="secondary" disabled={exporting !== null} onClick={() => onExport("pdf")}>
              {exporting === "pdf" ? "匯出中…" : "匯出 PDF"}
            </Button>
          </>
        }
      />
      {exportError ? (
        <p role="alert" className="mb-3 text-bad">
          {exportError}
        </p>
      ) : null}
      {exportNote ? (
        <p role="status" className="mb-3 text-warn">
          {exportNote}
        </p>
      ) : null}

      {showFilters ? (
        <div role="group" aria-label="報表篩選" className="mb-5 flex flex-wrap items-end gap-3">
          {dateField ? (
            <>
              <div>
                <Label htmlFor={`${ids}-range`}>日期區間</Label>
                <Select id={`${ids}-range`} value={effective.mode} onChange={(event) => selectMode(event.target.value as Mode)}>
                  {PRESETS.map((preset) => (
                    <option key={preset.value} value={preset.value}>
                      {preset.label}
                    </option>
                  ))}
                  <option value="custom">自訂</option>
                </Select>
              </div>
              <div>
                <Label htmlFor={`${ids}-from`}>起日</Label>
                <Input id={`${ids}-from`} type="date" value={shownFrom} onChange={(event) => setDate("from", event.target.value)} />
              </div>
              <div>
                <Label htmlFor={`${ids}-to`}>迄日</Label>
                <Input id={`${ids}-to`} type="date" value={shownTo} onChange={(event) => setDate("to", event.target.value)} />
              </div>
            </>
          ) : null}
          {departmentField ? (
            <div>
              <Label htmlFor={`${ids}-department`}>部門</Label>
              <DepartmentSelect
                code={code}
                id={`${ids}-department`}
                value={effective.departmentId}
                onChange={(departmentId) => apply({ ...effective, departmentId })}
                clientOptions={clientOptions}
                emptyLabel="全部部門"
              />
            </div>
          ) : null}
        </div>
      ) : null}

      {state.status === "loading" ? <LoadingState label="正在載入報表…" /> : null}
      {state.status === "error" ? (
        <ErrorState title="無法載入報表">{loadFailureMessage(state.result)}</ErrorState>
      ) : null}
      {data && meta ? (
        data.rows.length === 0 ? (
          <EmptyState title="這個條件下沒有資料">請調整日期區間或部門後再試。</EmptyState>
        ) : (
          <>
            {meta.truncated ? (
              <p role="status" className="mb-3 text-warn">
                資料超過上限 {meta.max_rows} 列，只顯示前 {meta.max_rows} 列
              </p>
            ) : null}
            {data.chart.type !== "table" ? (
              <section className="mb-6 border border-dashed border-rule p-4" aria-label="圖表">
                <ReportChart data={data} />
              </section>
            ) : null}
            <ReportTable data={data} />
            <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
              {paged && data.chart.type === "table" ? (
                <>
                  <p className="text-ink-2">
                    共 <span className="data">{total}</span> 列・第 <span className="data">{meta.page}</span>／
                    <span className="data">{pageCount}</span> 頁
                  </p>
                  <div className="flex gap-2">
                    <Button variant="secondary" disabled={meta.page <= 1} onClick={() => setPageNo(meta.page - 1)}>
                      上一頁
                    </Button>
                    <Button variant="secondary" disabled={meta.page >= pageCount} onClick={() => setPageNo(meta.page + 1)}>
                      下一頁
                    </Button>
                  </div>
                </>
              ) : (
                <p className="text-ink-2">
                  共 <span className="data">{total}</span> 列
                </p>
              )}
            </div>
          </>
        )
      ) : null}
    </>
  );
}

/** Dashboard 的報表 widget：不帶參數（套預設區間）呼叫報表 API，用 `ReportChart` 畫；有對應的 report 頁才給「開啟報表」連結。 */
export function ReportWidget({
  code,
  manifest,
  widget,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  widget: RuntimeReportWidgetResult;
  clientOptions?: ApiClientOptions;
}) {
  const env = useRuntimeEnvironment();
  const loader = useLoader(
    () => getReportData(code, env, widget.report, { page_size: CHART_PAGE_SIZE }, clientOptions),
    [code, env, widget.report],
  );
  const state = loader.state;
  const reportPage = manifest.pages.find((item) => item.type === "report" && item.report === widget.report);
  return (
    <section
      aria-label={widget.title}
      data-testid={`widget-${widget.code}`}
      className="min-w-0 border border-dashed border-rule p-4"
    >
      <div className="mb-3 flex items-start justify-between gap-3">
        <h2 className="text-[14px] font-bold">{widget.title}</h2>
        {reportPage ? (
          <Link href={pageHref(code, env, reportPage.code)} className="shrink-0 text-[12.5px] text-ink-2 underline">
            開啟報表
          </Link>
        ) : null}
      </div>
      {state.status === "loading" ? <LoadingState label="正在載入報表…" /> : null}
      {state.status === "error" ? <p className="text-bad">{loadFailureMessage(state.result)}</p> : null}
      {state.status === "ready" ? (
        state.data.data.rows.length === 0 ? (
          <p className="text-ink-3">目前沒有資料</p>
        ) : state.data.data.chart.type === "table" ? (
          <ReportTable data={state.data.data} limit={10} />
        ) : (
          <ReportChart data={state.data.data} />
        )
      ) : null}
    </section>
  );
}
