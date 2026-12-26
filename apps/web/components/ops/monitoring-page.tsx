"use client";

import type { OpsOverview } from "@jb-one/shared-types";
import Link from "next/link";
import { ExternalLink } from "lucide-react";
import * as React from "react";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Pill, type PillTone } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { formatBytes } from "@/components/workspace/workspace-format";
import { describeFailure } from "@/lib/admin-api";
import { GRAFANA_URL } from "@/lib/config";
import { getOpsOverview } from "@/lib/ops-api";

import { PermissionGate } from "./permission-gate";
import { SEVERITIES, SEVERITY_LABEL } from "./ops-format";

/** 預先做好的 Grafana 儀表板（infrastructure/monitoring/grafana/dashboards 的 uid）。 */
const DASHBOARD = {
  platform: "jb-one-platform-overview",
  aiTasks: "jb-one-ai-tasks",
  database: "jb-one-database-redis",
  capacity: "jb-one-capacity",
} as const;

const SERVICE_TONE: Record<"up" | "down" | "degraded", { label: string; tone: PillTone }> = {
  up: { label: "正常", tone: "ok" },
  degraded: { label: "部分異常", tone: "warn" },
  down: { label: "停止", tone: "bad" },
};

const BACKUP_STATUS: Record<string, { label: string; tone: PillTone }> = {
  succeeded: { label: "成功", tone: "ok" },
  failed: { label: "失敗", tone: "bad" },
};

/** 磁碟使用率超過這個百分比標警示（與預設告警規則「磁碟使用率超過 85%」一致）。 */
const DISK_WARN_PERCENT = 85;

function NoData() {
  return <span className="text-ink-3">無資料</span>;
}

/** 一個指標區塊：標題＋內容＋Grafana 連結（新分頁）。沒有資料就明講，不放假數字。 */
function Metric({
  title,
  testId,
  grafana,
  dashboard,
  children,
}: {
  title: string;
  testId: string;
  grafana: string | null;
  dashboard: string;
  children: React.ReactNode;
}) {
  return (
    <section data-testid={testId} aria-label={title} className="border border-rule bg-paper p-3 rounded-[var(--radius)]">
      <div className="mb-2 flex items-start justify-between gap-2">
        <h3 className="text-ink-2">{title}</h3>
        {grafana ? (
          <a
            href={`${grafana}/d/${dashboard}`}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={`在 Grafana 開啟：${title}`}
            className="inline-flex items-center gap-1 whitespace-nowrap text-xs text-ink-2 underline-offset-2 hover:underline"
          >
            Grafana
            <ExternalLink className="size-3" aria-hidden="true" />
          </a>
        ) : null}
      </div>
      {children}
    </section>
  );
}

const BigNumber = ({ value, unit }: { value: string; unit?: string }) => (
  <p className="data text-[26px] font-bold leading-tight">
    {value}
    {unit ? <span className="ml-1 text-sm font-normal text-ink-3">{unit}</span> : null}
  </p>
);

/** 系統監控頁：需要 `ops.overview.read`。 */
export function MonitoringPage() {
  return (
    <PermissionGate anyOf={["ops.overview.read"]} title="沒有權限檢視系統監控">
      {() => <Overview />}
    </PermissionGate>
  );
}

function Overview() {
  const { state, reload } = useLoader(() => getOpsOverview(), []);
  if (state.status === "loading") return <LoadingState label="正在載入系統狀態…" />;
  if (state.status === "error") {
    return (
      <ErrorState
        title="無法載入系統監控"
        action={
          <Button variant="secondary" onClick={reload}>
            重新載入
          </Button>
        }
      >
        {describeFailure(state.result)}
      </ErrorState>
    );
  }
  return <OverviewBody data={state.data} onReload={reload} />;
}

function OverviewBody({ data, onReload }: { data: OpsOverview; onReload: () => void }) {
  const grafana = data.links.grafana?.replace(/\/+$/, "") || GRAFANA_URL;
  const prometheusUp = data.prometheus.available;
  const { http } = data;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2 text-ink-3">
        <span>
          更新時間 <span className="data">{formatTimestamp(data.generated_at)}</span>
          {data.active_alerts !== null ? (
            <>
              ・觸發中告警 <span className="data" data-testid="active-alerts">{data.active_alerts}</span>
            </>
          ) : null}
        </span>
        <Button variant="secondary" onClick={onReload}>
          重新整理
        </Button>
      </div>

      {!prometheusUp ? (
        <ErrorState title="Prometheus 目前查不到">
          服務健康與以下指標暫時沒有資料（不是 0）。{data.prometheus.error ?? ""}請確認監控元件是否在執行；平台本身不受影響。
        </ErrorState>
      ) : null}

      <section aria-label="服務健康">
        <h2 className="mb-2">服務健康</h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4" data-testid="service-health">
          {data.services.map((service) => {
            const meta = SERVICE_TONE[service.status];
            return (
              <div key={service.name} className="border border-rule bg-paper p-3 rounded-[var(--radius)]" data-testid={`service-${service.name}`}>
                <div className="flex items-center justify-between gap-2">
                  <span className="data font-bold">{service.name}</span>
                  <Pill tone={meta.tone}>{meta.label}</Pill>
                </div>
                <p className="mt-1 text-xs text-ink-3">
                  實例 <span className="data">{service.instances_up}</span> / <span className="data">{service.instances_total}</span> 在線
                </p>
              </div>
            );
          })}
          {data.dependencies.map((dep) => (
            <div key={dep.name} className="border border-rule bg-paper p-3 rounded-[var(--radius)]" data-testid={`dependency-${dep.name}`}>
              <div className="flex items-center justify-between gap-2">
                <span className="data font-bold">{dep.name}</span>
                <Pill tone={dep.status === "ok" ? "ok" : "bad"}>{dep.status === "ok" ? "正常" : "無法連線"}</Pill>
              </div>
              <p className="mt-1 text-xs text-ink-3">
                {dep.latency_ms !== null ? (
                  <>
                    回應 <span className="data">{dep.latency_ms.toFixed(1)}</span> ms
                  </>
                ) : (
                  "API 直接檢查"
                )}
              </p>
            </div>
          ))}
          {prometheusUp && data.services.length === 0 ? <p className="text-ink-3">Prometheus 沒有回報任何服務。</p> : null}
        </div>
        {grafana ? (
          <p className="mt-2 text-xs">
            <a
              href={`${grafana}/d/${DASHBOARD.platform}`}
              target="_blank"
              rel="noopener noreferrer"
              aria-label="在 Grafana 開啟：服務健康"
              className="inline-flex items-center gap-1 text-ink-2 underline-offset-2 hover:underline"
            >
              Grafana 平台總覽 <ExternalLink className="size-3" aria-hidden="true" />
            </a>
          </p>
        ) : null}
      </section>

      <section aria-label="關鍵指標">
        <h2 className="mb-2">關鍵指標</h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <Metric title="5xx 比例（24 小時）" testId="metric-5xx" grafana={grafana} dashboard={DASHBOARD.platform}>
            {http.error_ratio_24h === null ? (
              <NoData />
            ) : (
              <>
                <BigNumber value={http.error_ratio_24h.toFixed(2)} unit="%" />
                {http.requests_24h !== null ? (
                  <p className="text-xs text-ink-3">
                    共 <span className="data">{http.requests_24h.toLocaleString("zh-TW")}</span> 個請求
                  </p>
                ) : null}
              </>
            )}
          </Metric>

          <Metric title="API P95 延遲（24 小時）" testId="metric-p95" grafana={grafana} dashboard={DASHBOARD.platform}>
            {http.p95_ms_24h === null ? <NoData /> : <BigNumber value={Math.round(http.p95_ms_24h).toLocaleString("zh-TW")} unit="ms" />}
          </Metric>

          <Metric title="佇列長度" testId="metric-queues" grafana={grafana} dashboard={DASHBOARD.aiTasks}>
            {data.queues.length === 0 ? (
              <NoData />
            ) : (
              <ul>
                {data.queues.map((queue) => (
                  <li key={queue.name} className="flex justify-between gap-2">
                    <span className="data">{queue.name}</span>
                    {queue.length === null ? <NoData /> : <span className="data">{queue.length}</span>}
                  </li>
                ))}
              </ul>
            )}
          </Metric>

          <Metric title="AI Gateway" testId="metric-gateway" grafana={grafana} dashboard={DASHBOARD.aiTasks}>
            {data.ai_gateway.length === 0 ? (
              <NoData />
            ) : (
              <ul className="space-y-1">
                {data.ai_gateway.map((provider) => (
                  <li key={provider.provider} className="flex items-center justify-between gap-2">
                    <span className="data">{provider.provider}</span>
                    {!provider.configured ? (
                      <Pill tone="gray">未設定</Pill>
                    ) : provider.circuit_open ? (
                      <Pill tone="bad">熔斷中 {Math.round(provider.circuit_open_seconds)} 秒</Pill>
                    ) : (
                      <Pill tone="ok">正常</Pill>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Metric>

          <Metric title="磁碟使用率" testId="metric-disks" grafana={grafana} dashboard={DASHBOARD.capacity}>
            {data.disks.length === 0 ? (
              <NoData />
            ) : (
              <ul className="space-y-1">
                {data.disks.map((disk) => (
                  <li key={`${disk.instance}:${disk.mountpoint}`} className="flex items-center justify-between gap-2">
                    <span className="data truncate" title={`${disk.instance} ${disk.mountpoint}`}>
                      {disk.mountpoint}
                    </span>
                    <Pill tone={disk.usage_percent >= DISK_WARN_PERCENT ? "warn" : "ok"}>
                      <span className="data">{disk.usage_percent.toFixed(1)}%</span>
                    </Pill>
                  </li>
                ))}
              </ul>
            )}
          </Metric>

          <Metric title="最近備份" testId="metric-backup" grafana={grafana} dashboard={DASHBOARD.capacity}>
            {data.last_backup === null ? (
              <p className="text-ink-3">尚無備份紀錄</p>
            ) : (
              <>
                <Pill tone={BACKUP_STATUS[data.last_backup.status]?.tone ?? "gray"}>
                  {BACKUP_STATUS[data.last_backup.status]?.label ?? data.last_backup.status}
                </Pill>
                <p className="mt-1 text-xs text-ink-3">
                  <time className="data" dateTime={data.last_backup.finished_at}>
                    {formatTimestamp(data.last_backup.finished_at)}
                  </time>
                  {data.last_backup.size_bytes !== null ? ` ・ ${formatBytes(data.last_backup.size_bytes)}` : null}
                </p>
                {data.last_backup.error ? <p className="mt-1 text-xs text-bad">{data.last_backup.error}</p> : null}
              </>
            )}
          </Metric>

          <Metric title="未關閉異常" testId="metric-incidents" grafana={null} dashboard="">
            {data.incidents.open_total === 0 ? (
              <p className="font-bold text-ok">無異常</p>
            ) : (
              <>
                <BigNumber value={String(data.incidents.open_total)} unit="筆" />
                <p className="mt-1 flex flex-wrap gap-1">
                  {SEVERITIES.filter((s) => data.incidents.by_severity[s] > 0).map((s) => (
                    <Pill key={s} tone={SEVERITY_LABEL[s].tone}>
                      {SEVERITY_LABEL[s].label} <span className="data">{data.incidents.by_severity[s]}</span>
                    </Pill>
                  ))}
                </p>
              </>
            )}
            <p className="mt-2 text-xs">
              <Link href="/ops/incidents" className="text-ink-2 underline-offset-2 hover:underline">
                前往異常紀錄
              </Link>
            </p>
          </Metric>
        </div>
        {!grafana ? <p className="mt-2 text-xs text-ink-3">尚未設定 Grafana 網址（API 的 OPS_GRAFANA_URL），指標沒有連結。</p> : null}
      </section>
    </div>
  );
}
