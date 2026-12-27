"use client";

import type { Application, ApplicationStatus } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { Select } from "@/components/admin/form-bits";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useCan } from "@/components/admin/use-can";
import { useLoader } from "@/components/admin/use-loader";
import { departmentLabel, formatDateTime } from "@/components/admin/users-admin";
import { appHref } from "@/components/runtime/navigation";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { listDepartments } from "@/lib/admin-api";
import type { ApiResult } from "@/lib/api-client";
import { listApplications } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";

import { DeploymentPill, versionLabel } from "./application-status";

const PAGE_SIZE = 20;
type PublishedFilter = "" | "yes" | "no";
const SEARCH_DEBOUNCE_MS = 300;

interface ApplicationsPage {
  items: Application[];
  total: number;
}

async function loadPage(params: Parameters<typeof listApplications>[0]): Promise<ApiResult<ApplicationsPage>> {
  const result = await listApplications(params);
  if (!result.ok) return result;
  const total = Number(result.meta.total ?? result.data.length);
  return { ...result, data: { items: result.data, total } };
}

/** 應用列表：搜尋（名稱或代碼）、狀態、部門篩選，表格與分頁。`mine` 只列有應用角色的應用，已發布的可直接開啟，有測試版本的可開啟測試環境。 */
export function ApplicationsList({ mine }: { mine: boolean }) {
  const canReadDepartments = useCan("departments.read");
  const [q, setQ] = React.useState("");
  const [appliedQ, setAppliedQ] = React.useState("");
  const [status, setStatus] = React.useState<ApplicationStatus | "">("");
  const [departmentId, setDepartmentId] = React.useState("");
  const [published, setPublished] = React.useState<PublishedFilter>("");
  const [page, setPage] = React.useState(1);

  // 輸入停下來 300ms 後才帶 q 查詢，並回到第 1 頁
  React.useEffect(() => {
    if (q === appliedQ) return;
    const timer = setTimeout(() => {
      setAppliedQ(q);
      setPage(1);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [q, appliedQ]);

  const departments = useLoader(
    () =>
      canReadDepartments
        ? listDepartments()
        : Promise.resolve({ ok: true as const, status: 200, data: [], meta: {} }),
    [canReadDepartments],
  );
  const departmentList = departments.state.status === "ready" ? departments.state.data : [];

  const applications = useLoader(
    () =>
      loadPage({
        page,
        pageSize: PAGE_SIZE,
        q: appliedQ,
        status: status || undefined,
        departmentId: departmentId || undefined,
        published: published === "" ? undefined : published === "yes",
        mine,
      }),
    [page, appliedQ, status, departmentId, published, mine],
  );

  const state = applications.state;
  const total = state.status === "ready" ? state.data.total : 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const filtered = appliedQ !== "" || status !== "" || departmentId !== "" || published !== "";

  return (
    <div>
      <form
        role="search"
        aria-label="篩選應用"
        className="mb-3 flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          setAppliedQ(q);
          setPage(1);
        }}
      >
        <div>
          <Label htmlFor="app-q">搜尋</Label>
          <Input
            id="app-q"
            type="search"
            placeholder="名稱或代碼"
            value={q}
            onChange={(event) => setQ(event.target.value)}
            className="w-60"
          />
        </div>
        <div>
          <Label htmlFor="app-status">狀態</Label>
          <Select
            id="app-status"
            value={status}
            onChange={(event) => {
              setStatus(event.target.value as ApplicationStatus | "");
              setPage(1);
            }}
          >
            <option value="">全部狀態</option>
            <option value="draft">草稿</option>
            <option value="testing">測試中</option>
            <option value="published">已發布</option>
          </Select>
        </div>
        <div>
          <Label htmlFor="app-published">正式環境</Label>
          <Select
            id="app-published"
            value={published}
            onChange={(event) => {
              setPublished(event.target.value as PublishedFilter);
              setPage(1);
            }}
          >
            <option value="">全部</option>
            <option value="yes">已發布</option>
            <option value="no">尚未發布</option>
          </Select>
        </div>
        {canReadDepartments ? (
          <div>
            <Label htmlFor="app-department">部門</Label>
            <Select
              id="app-department"
              value={departmentId}
              onChange={(event) => {
                setDepartmentId(event.target.value);
                setPage(1);
              }}
            >
              <option value="">全部部門</option>
              {departmentList.map((department) => (
                <option key={department.id} value={department.id}>
                  {departmentLabel(department)}
                </option>
              ))}
            </Select>
          </div>
        ) : null}
        <Button type="submit" variant="secondary">
          搜尋
        </Button>
      </form>

      {state.status === "loading" ? <LoadingState label="正在載入應用…" /> : null}
      {state.status === "error" ? (
        <ErrorState
          title="無法載入應用列表"
          action={
            <Button variant="secondary" onClick={applications.reload}>
              重試
            </Button>
          }
        >
          {describeFailure(state.result)}
        </ErrorState>
      ) : null}

      {state.status === "ready" && state.data.items.length === 0 ? (
        filtered ? (
          <EmptyState title="沒有符合條件的應用">換一個篩選看看，或清除搜尋條件。</EmptyState>
        ) : (
          <EmptyState title={mine ? "你還沒有被指派任何應用角色" : "還沒有你看得到的應用"}>
            {mine
              ? "有人在應用的「應用角色指派」把你加進去後，會出現在這裡。"
              : "建立專案後會自動產生對應的應用；其他人的應用要先被指派角色才看得到。"}
          </EmptyState>
        )
      ) : null}

      {state.status === "ready" && state.data.items.length > 0 ? (
        <Table aria-label="應用列表">
          <thead>
            <tr>
              <Th>應用</Th>
              <Th>所屬部門</Th>
              <Th>負責人</Th>
              <Th numeric>目前測試版本</Th>
              <Th>測試環境狀態</Th>
              <Th numeric>正式版本</Th>
              <Th>正式環境狀態</Th>
              <Th>最後更新</Th>
              {mine ? (
                <Th>
                  <span className="sr-only">操作</span>
                </Th>
              ) : null}
            </tr>
          </thead>
          <tbody>
            {state.data.items.map((application) => (
              <Tr key={application.id}>
                <Td>
                  <Link
                    href={`/applications/${application.id}`}
                    className="font-medium text-ink underline-offset-2 hover:underline"
                  >
                    {application.name}
                  </Link>
                  <div className="data text-[12px] text-ink-3">{application.code}</div>
                </Td>
                <Td>{application.department.name}</Td>
                <Td>
                  {application.owner.username}
                  <span className="data ml-2 text-ink-3">{application.owner.employee_no}</span>
                </Td>
                <Td numeric>{versionLabel(application.test_version)}</Td>
                <Td>
                  <DeploymentPill status={application.test_environment_status} />
                </Td>
                <Td numeric>
                  {application.environments.production ? (
                    versionLabel(application.environments.production.version)
                  ) : (
                    <span className="font-sans text-ink-3">尚未發布</span>
                  )}
                </Td>
                <Td>
                  {application.environments.production ? (
                    <>
                      <DeploymentPill status={application.production_environment_status} />
                      {application.environments.production.last_deployment?.triggered_by === "auto_rollback" ? (
                        <p className="text-[12px] text-ink-3">自動回復</p>
                      ) : null}
                    </>
                  ) : (
                    <span className="text-ink-3">尚未發布</span>
                  )}
                </Td>
                <Td className="data whitespace-nowrap">{formatDateTime(application.updated_at)}</Td>
                {mine ? (
                  <Td className="whitespace-nowrap">
                    {application.current_version_id ? (
                      <Link
                        href={appHref(application.code, "production")}
                        className="text-ink-2 underline"
                        aria-label={`開啟：${application.name}`}
                      >
                        開啟
                      </Link>
                    ) : null}
                    {application.test_version_id ? (
                      <Link
                        href={appHref(application.code, "test")}
                        className={`text-ink-2 underline${application.current_version_id ? " ml-3" : ""}`}
                        aria-label={`開啟測試環境：${application.name}`}
                      >
                        開啟測試環境
                      </Link>
                    ) : null}
                  </Td>
                ) : null}
              </Tr>
            ))}
          </tbody>
        </Table>
      ) : null}

      {state.status === "ready" && total > 0 ? (
        <nav aria-label="分頁" className="mt-3 flex items-center justify-between gap-3">
          <p className="text-ink-3">
            第 <span className="data">{page}</span> 頁，共 <span className="data">{total}</span> 筆
          </p>
          <div className="flex gap-2">
            <Button variant="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>
              上一頁
            </Button>
            <Button variant="secondary" disabled={page >= pageCount} onClick={() => setPage(page + 1)}>
              下一頁
            </Button>
          </div>
        </nav>
      ) : null}
    </div>
  );
}
