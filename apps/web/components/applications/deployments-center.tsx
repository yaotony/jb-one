"use client";

import type {
  DeploymentDetail,
  DeploymentEnvironment,
  DeploymentListItem,
  DeploymentStatus,
  DeploymentTrigger,
} from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { getDeployment, listAllDeployments, listApplications } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";

import { DASH, DeploymentPill, ENVIRONMENT_LABEL, TRIGGER_LABEL } from "./application-status";
import { Pager } from "./pager";

const PAGE_SIZE = 20;
const STATUSES: readonly DeploymentStatus[] = ["queued", "running", "succeeded", "failed", "waiting_secrets"];
const STATUS_LABEL: Record<DeploymentStatus, string> = {
  queued: "排隊中",
  running: "部署中",
  succeeded: "已部署",
  failed: "部署失敗",
  waiting_secrets: "等待憑證",
};

interface Filters {
  applicationId: string;
  environment: DeploymentEnvironment | "";
  status: DeploymentStatus | "";
  triggeredBy: DeploymentTrigger | "";
  /** `YYYY-MM-DD`（台灣時間，含） */
  from: string;
  /** `YYYY-MM-DD`（台灣時間，含）；送出時換成隔天，因為後端的 `to` 不含 */
  to: string;
}

const NO_FILTERS: Filters = { applicationId: "", environment: "", status: "", triggeredBy: "", from: "", to: "" };

/** 日期（`YYYY-MM-DD`）加一天。 */
function nextDay(date: string): string {
  const value = new Date(`${date}T00:00:00Z`);
  value.setUTCDate(value.getUTCDate() + 1);
  return value.toISOString().slice(0, 10);
}

async function load(filters: Filters, page: number): Promise<ApiResult<{ items: DeploymentListItem[]; total: number }>> {
  const result = await listAllDeployments({
    page,
    pageSize: PAGE_SIZE,
    applicationId: filters.applicationId || undefined,
    environment: filters.environment || undefined,
    status: filters.status || undefined,
    triggeredBy: filters.triggeredBy || undefined,
    from: filters.from || undefined,
    to: filters.to ? nextDay(filters.to) : undefined,
  });
  if (!result.ok) return result;
  return { ...result, data: { items: result.data, total: Number(result.meta.total ?? result.data.length) } };
}

/** 回復部署標示「自動回復」或「手動回復」（`rollback_from` 非空）；一般部署為「部署」。 */
export function DeploymentKind({ deployment }: { deployment: DeploymentListItem }) {
  if (!deployment.rollback_from) return <span>部署</span>;
  const auto = deployment.triggered_by === "auto_rollback";
  return (
    <div>
      <Pill tone={auto ? "warn" : "info"}>{auto ? "自動回復" : "手動回復"}</Pill>
      {deployment.rollback_from_version !== null ? (
        <p className="text-[12px] text-ink-3">從 v{deployment.rollback_from_version} 切回</p>
      ) : null}
      {deployment.rollback_reason ? (
        <p className="text-[12px] text-ink-3">原因：{deployment.rollback_reason}</p>
      ) : null}
    </div>
  );
}

/** 部署明細（沿用 `GET /deployments/{id}`）：計畫的操作與執行日誌。 */
function DeploymentDetailPanel({ deploymentId, onClose }: { deploymentId: string; onClose: () => void }) {
  const loader = useLoader<DeploymentDetail>(() => getDeployment(deploymentId), [deploymentId]);
  const state = loader.state;
  return (
    <Copy paper="white" aria-label="部署明細" className="mt-4">
      <div className="mb-3 flex items-center justify-between gap-3">
        <h2>部署明細</h2>
        <Button variant="text" onClick={onClose}>
          關閉
        </Button>
      </div>
      {state.status === "loading" ? <LoadingState label="正在載入部署明細…" /> : null}
      {state.status === "error" ? <ErrorState title="無法載入部署明細">{describeFailure(state.result)}</ErrorState> : null}
      {state.status === "ready" ? (
        <div className="space-y-4">
          <p className="text-ink-2">
            計畫狀態：<span className="data">{state.data.plan.status ?? DASH}</span>
            <span className="ml-4">
              操作數：<span className="data">{state.data.plan.operations?.length ?? 0}</span>
            </span>
          </p>
          {state.data.log.length === 0 ? (
            <p className="text-ink-3">沒有部署日誌。</p>
          ) : (
            <Table aria-label="部署日誌">
              <thead>
                <tr>
                  <Th>時間</Th>
                  <Th>層級</Th>
                  <Th>事件</Th>
                  <Th>訊息</Th>
                </tr>
              </thead>
              <tbody>
                {state.data.log.map((entry, index) => (
                  <Tr key={`${entry.at}-${index}`}>
                    <Td className="data whitespace-nowrap">{formatDateTime(entry.at)}</Td>
                    <Td>
                      <Pill tone={entry.level === "error" ? "bad" : entry.level === "warning" ? "warn" : "gray"}>
                        {entry.level}
                      </Pill>
                    </Td>
                    <Td className="data">{entry.event}</Td>
                    <Td>{entry.message}</Td>
                  </Tr>
                ))}
              </tbody>
            </Table>
          )}
        </div>
      ) : null}
    </Copy>
  );
}

/**
 * 部署管理中心（P5-f #78）：跨應用的部署列表，依你看得到的應用過濾；篩選列（應用、環境、狀態、來源、起訖日）、列表、
 * 點「查看」在下方看既有的部署明細與日誌。回復部署標示自動或手動與原因，發布觸發的部署連到發布申請。
 */
export function DeploymentsCenter() {
  const [draft, setDraft] = React.useState<Filters>(NO_FILTERS);
  const [filters, setFilters] = React.useState<Filters>(NO_FILTERS);
  const [page, setPage] = React.useState(1);
  const [selected, setSelected] = React.useState<string | null>(null);

  const applications = useLoader(() => listApplications({ pageSize: 100 }), []);
  const applicationOptions = applications.state.status === "ready" ? applications.state.data : [];
  const deployments = useLoader(() => load(filters, page), [filters, page]);
  const state = deployments.state;
  const filtered = JSON.stringify(filters) !== JSON.stringify(NO_FILTERS);

  function set<K extends keyof Filters>(key: K, value: Filters[K]) {
    setDraft((current) => ({ ...current, [key]: value }));
  }

  return (
    <div>
      <form
        role="search"
        aria-label="篩選部署"
        className="mb-3 flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          setFilters(draft);
          setPage(1);
          setSelected(null);
        }}
      >
        <div>
          <Label htmlFor="dep-application">應用</Label>
          <Select id="dep-application" value={draft.applicationId} onChange={(e) => set("applicationId", e.target.value)}>
            <option value="">全部應用</option>
            {applicationOptions.map((application) => (
              <option key={application.id} value={application.id}>
                {application.name}（{application.code}）
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="dep-environment">環境</Label>
          <Select
            id="dep-environment"
            value={draft.environment}
            onChange={(e) => set("environment", e.target.value as Filters["environment"])}
          >
            <option value="">全部環境</option>
            <option value="test">{ENVIRONMENT_LABEL.test}</option>
            <option value="production">{ENVIRONMENT_LABEL.production}</option>
          </Select>
        </div>
        <div>
          <Label htmlFor="dep-status">狀態</Label>
          <Select id="dep-status" value={draft.status} onChange={(e) => set("status", e.target.value as Filters["status"])}>
            <option value="">全部狀態</option>
            {STATUSES.map((status) => (
              <option key={status} value={status}>
                {STATUS_LABEL[status]}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="dep-trigger">來源</Label>
          <Select
            id="dep-trigger"
            value={draft.triggeredBy}
            onChange={(e) => set("triggeredBy", e.target.value as Filters["triggeredBy"])}
          >
            <option value="">全部來源</option>
            {(Object.keys(TRIGGER_LABEL) as DeploymentTrigger[]).map((trigger) => (
              <option key={trigger} value={trigger}>
                {TRIGGER_LABEL[trigger]}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="dep-from">起始日</Label>
          <Input id="dep-from" type="date" value={draft.from} onChange={(e) => set("from", e.target.value)} />
        </div>
        <div>
          <Label htmlFor="dep-to">結束日</Label>
          <Input id="dep-to" type="date" value={draft.to} onChange={(e) => set("to", e.target.value)} />
        </div>
        <Button type="submit" variant="secondary">
          篩選
        </Button>
        <Button
          type="button"
          variant="text"
          onClick={() => {
            setDraft(NO_FILTERS);
            setFilters(NO_FILTERS);
            setPage(1);
            setSelected(null);
          }}
        >
          清除
        </Button>
      </form>

      {state.status === "loading" ? <LoadingState label="正在載入部署…" /> : null}
      {state.status === "error" ? (
        <ErrorState
          title="無法載入部署列表"
          action={
            <Button variant="secondary" onClick={deployments.reload}>
              重試
            </Button>
          }
        >
          {describeFailure(state.result)}
        </ErrorState>
      ) : null}

      {state.status === "ready" && state.data.items.length === 0 ? (
        filtered ? (
          <EmptyState title="沒有符合條件的部署">換一個篩選看看，或清除篩選條件。</EmptyState>
        ) : (
          <EmptyState title="還沒有部署紀錄">應用部署到測試或正式環境後，會出現在這裡。</EmptyState>
        )
      ) : null}

      {state.status === "ready" && state.data.items.length > 0 ? (
        <>
          <Table aria-label="部署列表">
            <thead>
              <tr>
                <Th>應用</Th>
                <Th numeric>版本</Th>
                <Th>環境</Th>
                <Th>類型</Th>
                <Th>狀態</Th>
                <Th>來源</Th>
                <Th>發布申請</Th>
                <Th>開始</Th>
                <Th>完成</Th>
                <Th>
                  <span className="sr-only">操作</span>
                </Th>
              </tr>
            </thead>
            <tbody>
              {state.data.items.map((deployment) => (
                <Tr key={deployment.id}>
                  <Td>
                    <Link
                      href={`/applications/${deployment.application_id}`}
                      className="font-medium text-ink underline-offset-2 hover:underline"
                    >
                      {deployment.application_name}
                    </Link>
                    <div className="data text-[12px] text-ink-3">{deployment.application_code}</div>
                  </Td>
                  <Td numeric>v{deployment.version}</Td>
                  <Td>{ENVIRONMENT_LABEL[deployment.environment] ?? deployment.environment}</Td>
                  <Td>
                    <DeploymentKind deployment={deployment} />
                  </Td>
                  <Td>
                    <DeploymentPill status={deployment.status} />
                  </Td>
                  <Td>{TRIGGER_LABEL[deployment.triggered_by] ?? deployment.triggered_by}</Td>
                  <Td>
                    {deployment.release_request_id ? (
                      <Link href={`/applications/releases/${deployment.release_request_id}`} className="text-ink-2 underline">
                        查看申請
                      </Link>
                    ) : (
                      <span className="text-ink-3">{DASH}</span>
                    )}
                  </Td>
                  <Td className="data whitespace-nowrap">{formatDateTime(deployment.started_at)}</Td>
                  <Td className="data whitespace-nowrap">{formatDateTime(deployment.completed_at)}</Td>
                  <Td>
                    <Button
                      variant="text"
                      aria-label={`查看部署：${deployment.application_name} v${deployment.version}`}
                      onClick={() => setSelected(deployment.id)}
                    >
                      查看
                    </Button>
                  </Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pager page={page} pageSize={PAGE_SIZE} total={state.data.total} onPage={setPage} />
        </>
      ) : null}

      {selected ? <DeploymentDetailPanel deploymentId={selected} onClose={() => setSelected(null)} /> : null}
    </div>
  );
}
