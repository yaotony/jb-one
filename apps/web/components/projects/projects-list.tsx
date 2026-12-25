"use client";

import type { Project, ProjectListMeta, ProjectStatus } from "@jb-one/shared-types";
import Link from "next/link";
import { useEffect, useState } from "react";

import { buttonVariants, Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure, listProjects, type AuthedClientOptions } from "@/lib/projects-api";
import { cn } from "@/lib/utils";
import { formatDate, STATUS_LABEL, StatusPill } from "./project-status";

const PAGE_SIZE = 20;
const FILTERS: ProjectStatus[] = ["active", "published", "archived"];

type ListState =
  | { phase: "loading" }
  | { phase: "ready"; items: Project[]; meta: ProjectListMeta }
  | { phase: "error"; message: string };

function toMeta(meta: Record<string, unknown>, fallbackPage: number, count: number): ProjectListMeta {
  const num = (value: unknown, fallback: number) => (typeof value === "number" ? value : fallback);
  return {
    page: num(meta.page, fallbackPage),
    page_size: num(meta.page_size, PAGE_SIZE),
    total: num(meta.total, count),
  };
}

async function fetchList(
  filter: ProjectStatus | null,
  page: number,
  clientOptions?: AuthedClientOptions,
): Promise<ListState> {
  const result = await listProjects({ status: filter ?? undefined, page, pageSize: PAGE_SIZE }, clientOptions);
  if (!result.ok) return { phase: "error", message: describeFailure(result) };
  if (!Array.isArray(result.data)) {
    return { phase: "error", message: "後端回應的專案列表格式不正確" };
  }
  return { phase: "ready", items: result.data, meta: toMeta(result.meta, page, result.data.length) };
}

/** 專案列表：狀態篩選 chip（都不選＝進行中＋已發布，不含已封存）、表格、分頁。 */
export function ProjectsList({ clientOptions }: { clientOptions?: AuthedClientOptions }) {
  const [filter, setFilter] = useState<ProjectStatus | null>(null);
  const [page, setPage] = useState(1);
  const [state, setState] = useState<ListState>({ phase: "loading" });
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    void fetchList(filter, page, clientOptions).then((next) => {
      if (!cancelled) setState(next);
    });
    return () => {
      cancelled = true;
    };
  }, [filter, page, clientOptions, reloadKey]);

  const reload = () => {
    setState({ phase: "loading" });
    setReloadKey((key) => key + 1);
  };

  const toggle = (status: ProjectStatus) => {
    setState({ phase: "loading" });
    setPage(1);
    setFilter((current) => (current === status ? null : status));
  };

  const changePage = (next: number) => {
    setState({ phase: "loading" });
    setPage(next);
  };

  const totalPages =
    state.phase === "ready" ? Math.max(1, Math.ceil(state.meta.total / state.meta.page_size)) : 1;

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div role="group" aria-label="狀態篩選" className="flex flex-wrap gap-2">
          {FILTERS.map((status) => {
            const pressed = filter === status;
            return (
              <button
                key={status}
                type="button"
                aria-pressed={pressed}
                onClick={() => toggle(status)}
                className={cn(
                  "rounded-full border px-3 py-1 text-[13px] transition-colors",
                  pressed
                    ? "border-ink bg-ink text-on-ink"
                    : "border-rule bg-paper text-ink-2 hover:bg-copy4",
                )}
              >
                {STATUS_LABEL[status]}
              </button>
            );
          })}
        </div>
        <Link href="/projects/new" className={buttonVariants({ variant: "primary" })}>
          建立專案
        </Link>
      </div>

      <Copy paper="white" aria-label="專案列表" className="p-0">
        {state.phase === "loading" ? <LoadingState label="正在載入專案…" className="p-4" /> : null}

        {state.phase === "error" ? (
          <div className="p-4">
            <ErrorState
              title="無法載入專案列表"
              action={
                <Button variant="secondary" onClick={reload}>
                  重試
                </Button>
              }
            >
              {state.message}
            </ErrorState>
          </div>
        ) : null}

        {state.phase === "ready" && state.items.length === 0 ? (
          <div className="p-4">
            <EmptyState title={filter ? `沒有${STATUS_LABEL[filter]}的專案` : "你還沒有可見的專案"}>
              {filter
                ? "換一個篩選看看，或取消篩選。"
                : "專案預設只有成員與管理者看得到。按「建立專案」開始第一個。"}
            </EmptyState>
          </div>
        ) : null}

        {state.phase === "ready" && state.items.length > 0 ? (
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="text-xs text-ink-2">
                <th scope="col" className="px-4 py-2 font-medium">專案</th>
                <th scope="col" className="px-3 py-2 font-medium">狀態</th>
                <th scope="col" className="px-3 py-2 font-medium">部門</th>
                <th scope="col" className="px-3 py-2 font-medium">擁有者</th>
                <th scope="col" className="px-3 py-2 text-right font-medium">成員</th>
                <th scope="col" className="px-4 py-2 text-right font-medium">建立日</th>
              </tr>
            </thead>
            <tbody>
              {state.items.map((project) => (
                <tr key={project.id} className="border-t border-dashed border-rule hover:bg-copy4">
                  <td className="px-4 py-2">
                    <Link href={`/projects/${project.id}`} className="font-medium text-ink underline-offset-2 hover:underline">
                      {project.name}
                    </Link>
                  </td>
                  <td className="px-3 py-2">
                    <StatusPill status={project.status} />
                  </td>
                  <td className="px-3 py-2">{project.department.name}</td>
                  <td className="px-3 py-2">
                    <span className="data">{project.owner.employee_no}</span>
                    <span className="ml-2 text-ink-3">{project.owner.username}</span>
                  </td>
                  <td className="data px-3 py-2 text-right">{project.member_count}</td>
                  <td className="data px-4 py-2 text-right">{formatDate(project.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
      </Copy>

      {state.phase === "ready" && state.meta.total > 0 ? (
        <nav aria-label="分頁" className="mt-3 flex items-center justify-between gap-3">
          <p className="text-ink-3">
            第 <span className="data">{state.meta.page}</span>／<span className="data">{totalPages}</span> 頁，共{" "}
            <span className="data">{state.meta.total}</span> 筆
          </p>
          <div className="flex gap-2">
            <Button variant="secondary" disabled={page <= 1} onClick={() => changePage(page - 1)}>
              上一頁
            </Button>
            <Button variant="secondary" disabled={page >= totalPages} onClick={() => changePage(page + 1)}>
              下一頁
            </Button>
          </div>
        </nav>
      ) : null}
    </div>
  );
}
