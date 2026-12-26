"use client";

import type { OpsReportDetail, OpsReportItem, ReportAiSummaryStatus, ReportPeriodType } from "@jb-one/shared-types";
import * as React from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { Checkbox, FailureNotice, Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";
import { downloadOpsReportPdf, generateOpsReport, getOpsReport, listOpsReports } from "@/lib/ops-api";

import { PermissionGate } from "./permission-gate";

const PAGE_SIZE = 20;
const PERIOD_LABEL: Record<ReportPeriodType, string> = { weekly: "週報", monthly: "月報" };
const AI_LABEL: Record<ReportAiSummaryStatus, string> = {
  generated: "有 AI 摘要",
  disabled: "AI 摘要關閉",
  skipped: "AI 摘要略過",
  failed: "AI 摘要失敗",
};

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

/** 維運報告頁：列表、線上閱讀（Markdown）、下載 PDF；手動產生需要 `ops.reports.manage`。 */
export function ReportsPage() {
  return (
    <PermissionGate anyOf={["ops.reports.read"]} title="沒有權限檢視維運報告">
      {(permissions) => <Reports canManage={permissions.includes("ops.reports.manage")} />}
    </PermissionGate>
  );
}

const periodText = (report: OpsReportItem) => {
  const start = new Date(report.period_start);
  const last = new Date(new Date(report.period_end).getTime() - 1000);
  return `${formatTimestamp(start.toISOString()).slice(0, 10)} ～ ${formatTimestamp(last.toISOString()).slice(0, 10)}`;
};

function Reports({ canManage }: { canManage: boolean }) {
  const [periodType, setPeriodType] = React.useState<ReportPeriodType | "">("");
  const [page, setPage] = React.useState(1);
  const [selected, setSelected] = React.useState<string | null>(null);
  const reports = useLoader(() => listOpsReports({ page, pageSize: PAGE_SIZE, periodType }), [page, periodType]);

  const total = reports.state.status === "ready" ? reports.state.data.meta.total : 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div className="space-y-4">
      {canManage ? (
        <GenerateForm
          onGenerated={(report) => {
            setSelected(report.id);
            setPage(1);
            reports.reload();
          }}
        />
      ) : null}

      <div className="flex items-end gap-2">
        <div>
          <Label htmlFor="report-type">類型</Label>
          <Select
            id="report-type"
            value={periodType}
            onChange={(e) => {
              setPeriodType(e.target.value as ReportPeriodType | "");
              setPage(1);
            }}
          >
            <option value="">全部</option>
            <option value="weekly">週報</option>
            <option value="monthly">月報</option>
          </Select>
        </div>
      </div>

      {reports.state.status === "loading" ? <LoadingState label="正在載入維運報告…" /> : null}
      {reports.state.status === "error" ? (
        <ErrorState title="無法載入維運報告">{describeFailure(reports.state.result)}</ErrorState>
      ) : null}
      {reports.state.status === "ready" ? (
        reports.state.data.items.length === 0 ? (
          <EmptyState title="還沒有維運報告">每週一與每月 1 日會自動產生第一份。</EmptyState>
        ) : (
          <>
            <Table aria-label="維運報告清單">
              <thead>
                <tr>
                  <Th>報告</Th>
                  <Th numeric>可用性</Th>
                  <Th numeric>異常數</Th>
                  <Th numeric>AI 成本</Th>
                  <Th>產生</Th>
                  <Th>
                    <span className="sr-only">操作</span>
                  </Th>
                </tr>
              </thead>
              <tbody>
                {reports.state.data.items.map((report) => (
                  <Tr key={report.id} data-testid={`report-${report.id}`}>
                    <Td>
                      <span className="font-bold">{report.title}</span>
                      <span className="block text-xs text-ink-3">
                        <Pill tone="gray">{PERIOD_LABEL[report.period_type]}</Pill> {periodText(report)}
                      </span>
                    </Td>
                    <Td numeric>
                      {report.headline.availability_percent === null ? "—" : `${report.headline.availability_percent}%`}
                    </Td>
                    <Td numeric>{report.headline.incident_total ?? "—"}</Td>
                    <Td numeric>
                      {report.headline.cost_twd === null ? "—" : `NT$${report.headline.cost_twd.toLocaleString("en-US")}`}
                    </Td>
                    <Td className="whitespace-nowrap">
                      <span className="data block">{formatTimestamp(report.generated_at)}</span>
                      <span className="text-xs text-ink-3">
                        {report.generated_by === "schedule" ? "排程" : "手動"}
                        {report.headline.ai_summary ? `・${AI_LABEL[report.headline.ai_summary]}` : ""}
                      </span>
                    </Td>
                    <Td>
                      <Button
                        variant="secondary"
                        aria-label={`閱讀：${report.title}`}
                        aria-pressed={selected === report.id}
                        onClick={() => setSelected(report.id)}
                      >
                        閱讀
                      </Button>
                    </Td>
                  </Tr>
                ))}
              </tbody>
            </Table>
            <nav aria-label="分頁" className="flex items-center justify-between">
              <span className="text-ink-3">
                共 <span className="data">{total}</span> 份，第 <span className="data">{page}</span> /{" "}
                <span className="data">{pageCount}</span> 頁
              </span>
              <div className="flex gap-2">
                <Button variant="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                  上一頁
                </Button>
                <Button variant="secondary" disabled={page >= pageCount} onClick={() => setPage(page + 1)}>
                  下一頁
                </Button>
              </div>
            </nav>
          </>
        )
      ) : null}

      {selected ? <ReportReader key={selected} id={selected} /> : null}
    </div>
  );
}

function ReportReader({ id }: { id: string }) {
  const report = useLoader(() => getOpsReport(id), [id]);
  const [downloadError, setDownloadError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);

  if (report.state.status === "loading") return <LoadingState label="正在載入報告…" />;
  if (report.state.status === "error") {
    return <ErrorState title="無法載入這份報告">{describeFailure(report.state.result)}</ErrorState>;
  }
  const data: OpsReportDetail = report.state.data;

  async function onDownload() {
    setBusy(true);
    setDownloadError(null);
    const result = await downloadOpsReportPdf(id);
    setBusy(false);
    if (!result.ok) {
      setDownloadError(result.message);
      return;
    }
    const url = URL.createObjectURL(result.blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = result.filename;
    link.click();
    URL.revokeObjectURL(url);
  }

  return (
    <section aria-label="報告內容" className="rounded-[var(--radius)] border border-rule p-4">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="font-bold">{data.title}</h2>
        <Button variant="secondary" disabled={busy} onClick={onDownload}>
          {busy ? "下載中…" : "下載 PDF"}
        </Button>
      </div>
      {downloadError ? (
        <p role="alert" className="mb-2 text-bad">
          {downloadError}
        </p>
      ) : null}
      <div className="md" data-testid="report-content">
        <Markdown remarkPlugins={[remarkGfm]}>{data.content}</Markdown>
      </div>
    </section>
  );
}

function GenerateForm({ onGenerated }: { onGenerated: (report: OpsReportDetail) => void }) {
  const [type, setType] = React.useState<ReportPeriodType>("weekly");
  const [start, setStart] = React.useState("");
  const [end, setEnd] = React.useState("");
  const [ai, setAi] = React.useState(true);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!start) return;
    setBusy(true);
    setFailure(null);
    const result = await generateOpsReport({
      period_type: type,
      period_start: start,
      period_end: end || null,
      ai_summary: ai,
    });
    setBusy(false);
    if (result.ok) onGenerated(result.data);
    else setFailure(result);
  }

  return (
    <form
      onSubmit={onSubmit}
      aria-label="手動產生報告"
      className="flex flex-wrap items-end gap-2 rounded-[var(--radius)] border border-dashed border-rule p-3"
    >
      <div>
        <Label htmlFor="gen-type">類型</Label>
        <Select id="gen-type" value={type} onChange={(e) => setType(e.target.value as ReportPeriodType)}>
          <option value="weekly">週報</option>
          <option value="monthly">月報</option>
        </Select>
      </div>
      <div>
        <Label htmlFor="gen-start">起始日期</Label>
        <Input id="gen-start" type="date" required value={start} onChange={(e) => setStart(e.target.value)} />
      </div>
      <div>
        <Label htmlFor="gen-end">結束日期（含，可省略）</Label>
        <Input id="gen-end" type="date" value={end} onChange={(e) => setEnd(e.target.value)} />
      </div>
      <Checkbox label="加上 AI 摘要與建議" checked={ai} onChange={(e) => setAi(e.target.checked)} />
      <Button type="submit" disabled={busy || !start}>
        {busy ? "產生中…" : "手動產生"}
      </Button>
      {failure ? <FailureNotice result={failure} /> : null}
    </form>
  );
}
