/**
 * 維運報告（#59）。後端對應：apps/api/app/schemas/ops_reports.py。
 * 兩邊欄位必須一致；改任何一邊都要同步另一邊。
 */

export type ReportPeriodType = "weekly" | "monthly";
export type ReportGenerator = "schedule" | "user";
/** AI 摘要狀態：generated＝有產生；disabled＝設定或這次要求關閉；skipped／failed＝想產生但沒成功（報告其餘照常）。 */
export type ReportAiSummaryStatus = "generated" | "disabled" | "skipped" | "failed";

export interface ReportHeadline {
  availability_percent: number | null;
  incident_total: number | null;
  cost_twd: number | null;
  ai_summary: ReportAiSummaryStatus | null;
}

export interface OpsReportItem {
  id: string;
  period_type: ReportPeriodType;
  period_start: string;
  /** 不含 */
  period_end: string;
  title: string;
  generated_at: string;
  generated_by: ReportGenerator;
  generated_by_user_id: string | null;
  headline: ReportHeadline;
}

export interface OpsReportDetail extends OpsReportItem {
  /** Markdown */
  content: string;
  metrics: Record<string, unknown>;
}

export interface GenerateReportRequest {
  period_type: ReportPeriodType;
  /** 當地日期 YYYY-MM-DD，含 */
  period_start: string;
  /** 當地日期，含；省略時 weekly＝起日起 7 天、monthly＝起日所在月的月底 */
  period_end?: string | null;
  ai_summary?: boolean;
}
