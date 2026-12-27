"use client";

import type { RuntimeEnv, RuntimeManifest, RuntimeMenuLink } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { useLoader } from "@/components/admin/use-loader";
import { useAuth } from "@/components/auth/auth-provider";
import { ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiClientOptions } from "@/lib/api-client";
import { getAccessToken } from "@/lib/auth/session";
import { describeFailure } from "@/lib/projects-api";
import { getManifest } from "@/lib/runtime-api";
import { cn } from "@/lib/utils";

import { appHref, pageHref } from "./navigation";
import { PageHeading } from "./page-heading";
import { RuntimeEnvironmentProvider, useRuntimeEnvironment } from "./runtime-environment";
import { RuntimeDashboardPage } from "./runtime-dashboard";
import { RuntimeDetailPage } from "./runtime-detail";
import { RuntimeFormPage } from "./runtime-form";
import { RuntimeListPage } from "./runtime-list";
import { RuntimeReportPage } from "./runtime-report";

/** 選單裡所有可點的頁面（攤平群組），依選單順序。 */
function flattenLinks(manifest: RuntimeManifest): RuntimeMenuLink[] {
  return manifest.menu.flatMap((item) => (item.type === "group" ? item.children : [item]));
}

/** 頁面標題：page 項目優先用 DSL 頁面的 `title`，找不到才用選單名稱。 */
function pageTitle(manifest: RuntimeManifest, link: RuntimeMenuLink): string {
  if (link.type === "page") return manifest.pages.find((page) => page.code === link.page)?.title ?? link.name;
  return link.name;
}

/** 應用執行畫面外殼：環境標示、應用選單、主區；`environment` 決定打正式或測試環境的 runtime。 */
export function RuntimeShell({
  code,
  environment,
  pageCode,
  recordId,
  clientOptions,
}: {
  code: string;
  environment: RuntimeEnv;
  pageCode?: string;
  /** 編輯（form 頁）或檢視（detail 頁）的記錄 id。 */
  recordId?: string;
  clientOptions?: ApiClientOptions;
}) {
  const { status } = useAuth();
  // 重新整理頁面後 access token 要等 AuthProvider refresh 回來；還在載入且沒有 token 就先等。
  const ready = status !== "loading" || getAccessToken() !== null;
  return (
    <RuntimeEnvironmentProvider environment={environment}>
      <div className="flex min-h-screen flex-col" data-testid="runtime-shell" data-environment={environment}>
        <EnvironmentBar environment={environment} />
        {ready ? (
          <RuntimeContent
            code={code}
            environment={environment}
            pageCode={pageCode}
            recordId={recordId}
            clientOptions={clientOptions}
          />
        ) : (
          <main className="p-6">
            <LoadingState label="正在確認登入狀態…" />
          </main>
        )}
      </div>
    </RuntimeEnvironmentProvider>
  );
}

/**
 * 頂部固定的環境條：測試環境用警示色，提醒這裡的資料可能被重設；
 * 正式環境只放低調的標示（不用警示色）。
 */
function EnvironmentBar({ environment }: { environment: RuntimeEnv }) {
  if (environment === "production") {
    return (
      <div
        role="note"
        aria-label="環境標示"
        className="sticky top-0 z-10 flex items-center justify-between gap-3 border-b border-dashed border-rule bg-paper px-4 py-1.5 text-ink-3"
      >
        <span>正式環境</span>
        <Link href="/applications" className="underline">
          回到 JB One
        </Link>
      </div>
    );
  }
  return (
    <div
      role="note"
      aria-label="測試環境提示"
      className="sticky top-0 z-10 flex items-center justify-between gap-3 border-b border-dashed border-warn bg-warn-bg px-4 py-1.5 text-warn"
    >
      <span className="font-bold">測試環境・資料可能被重設</span>
      <Link href="/applications" className="underline">
        回到 JB One
      </Link>
    </div>
  );
}

function RuntimeContent({
  code,
  environment,
  pageCode,
  recordId,
  clientOptions,
}: {
  code: string;
  environment: RuntimeEnv;
  pageCode?: string;
  recordId?: string;
  clientOptions?: ApiClientOptions;
}) {
  const loader = useLoader(() => getManifest(code, environment, clientOptions), [code, environment]);
  const state = loader.state;

  if (state.status === "loading") {
    return (
      <main className="p-6">
        <LoadingState label="正在載入應用…" />
      </main>
    );
  }
  if (state.status === "error") {
    return (
      <main className="max-w-[640px] p-6">
        <FailureMessage result={state.result} code={code} environment={environment} />
      </main>
    );
  }
  return <RuntimeLayout code={code} pageCode={pageCode} recordId={recordId} manifest={state.data} clientOptions={clientOptions} />;
}

function FailureMessage({
  result,
  code,
  environment,
}: {
  result: Extract<Awaited<ReturnType<typeof getManifest>>, { ok: false }>;
  code: string;
  environment: RuntimeEnv;
}) {
  if (result.kind === "http" && result.status === 403) {
    return <ErrorState title="你沒有這個應用的使用權限">請聯絡應用負責人指派應用角色。</ErrorState>;
  }
  if (result.kind === "http" && result.status === 404) {
    if (result.error.code === "APP_NOT_FOUND") {
      return <ErrorState title="找不到這個應用">請確認網址中的應用代碼是否正確。</ErrorState>;
    }
    if (environment === "production") {
      return (
        <ErrorState title="這個應用尚未發布">
          發布後才能在這裡使用。
          <br />
          想先試用的話，可以{" "}
          <Link href={appHref(code, "test")} className="underline">
            開啟測試環境
          </Link>
          （測試環境給 Project 成員驗收用，資料可能被重設）。
        </ErrorState>
      );
    }
    return <ErrorState title="這個應用還沒有部署到測試環境">請先到應用程式中心部署一個版本到測試環境。</ErrorState>;
  }
  if (result.kind === "network") {
    return <ErrorState title="無法連線到應用執行服務">{describeFailure(result)}</ErrorState>;
  }
  return <ErrorState title="無法載入應用">{describeFailure(result)}</ErrorState>;
}

function RuntimeLayout({
  code,
  pageCode,
  recordId,
  manifest,
  clientOptions,
}: {
  code: string;
  pageCode?: string;
  recordId?: string;
  manifest: RuntimeManifest;
  clientOptions?: ApiClientOptions;
}) {
  const links = flattenLinks(manifest);
  const fallbackPage = manifest.pages[0];
  const current = pageCode
    ? links.find((link) => link.page === pageCode)
    : (links[0] ?? undefined);

  let title: string | null = null;
  if (current) title = pageTitle(manifest, current);
  else if (pageCode) title = manifest.pages.find((page) => page.code === pageCode)?.title ?? null;
  else if (fallbackPage) title = fallbackPage.title;
  const activePage = current?.page ?? pageCode ?? fallbackPage?.code;
  const page = title ? manifest.pages.find((item) => item.code === activePage) : undefined;

  return (
    <div className="flex flex-1 max-tablet:flex-col">
      <aside
        aria-label="應用導覽"
        className="flex shrink-0 flex-col bg-[var(--ink)] text-[var(--on-ink)] max-tablet:flex-row max-tablet:items-center max-tablet:overflow-x-auto tablet:w-[232px]"
      >
        <div className="px-4 py-4 max-tablet:py-2 tablet:border-b tablet:border-dashed tablet:border-white/25">
          <p className="text-[17px] font-bold leading-tight">{manifest.app.name}</p>
          <p className="data opacity-70 max-tablet:hidden">{manifest.app.code}</p>
        </div>
        <nav aria-label="應用選單" className="flex flex-1 flex-col gap-0.5 p-2 max-tablet:flex-row max-tablet:p-1">
          {manifest.menu.map((item, index) =>
            item.type === "group" ? (
              <React.Fragment key={`g-${index}`}>
                <p className="mt-2 px-3 pt-1 text-[12px] opacity-60 max-tablet:hidden">{item.name}</p>
                {item.children.map((child, childIndex) => (
                  <NavLink key={`${index}-${childIndex}`} code={code} link={child} active={child.page === activePage} />
                ))}
              </React.Fragment>
            ) : (
              <NavLink key={`i-${index}`} code={code} link={item} active={item.page === activePage} />
            ),
          )}
        </nav>
      </aside>

      <main className="min-w-0 flex-1 px-6 py-5 max-tablet:px-3">
        {title ? (
          <PageContent
            code={code}
            manifest={manifest}
            page={page}
            title={title}
            recordId={recordId}
            clientOptions={clientOptions}
          />
        ) : (
          <ErrorState title="找不到這個頁面">
            你的角色看不到這個頁面，或它不存在。請從左側選單選擇頁面。
          </ErrorState>
        )}
      </main>
    </div>
  );
}

function NavLink({ code, link, active }: { code: string; link: RuntimeMenuLink; active: boolean }) {
  const env = useRuntimeEnvironment();
  return (
    <Link
      href={pageHref(code, env, link.page)}
      aria-current={active ? "page" : undefined}
      className={cn(
        "flex items-center rounded-[var(--radius)] px-3 py-2 whitespace-nowrap transition-colors",
        active ? "bg-[var(--paper)] font-bold text-[var(--ink)]" : "text-[var(--on-ink)]/85 hover:bg-white/10",
      )}
    >
      {link.name}
    </Link>
  );
}

/** 依 manifest 的 page type 分派：list／form／detail／dashboard／report 各自的元件，其餘維持提示。 */
function PageContent({
  code,
  manifest,
  page,
  title,
  recordId,
  clientOptions,
}: {
  code: string;
  manifest: RuntimeManifest;
  page: RuntimeManifest["pages"][number] | undefined;
  title: string;
  recordId?: string;
  clientOptions?: ApiClientOptions;
}) {
  if (page?.type === "list") {
    return <RuntimeListPage code={code} manifest={manifest} page={page} clientOptions={clientOptions} />;
  }
  if (page?.type === "form") {
    return (
      <RuntimeFormPage
        key={`${page.code}/${recordId ?? ""}`}
        code={code}
        manifest={manifest}
        page={page}
        recordId={recordId}
        clientOptions={clientOptions}
      />
    );
  }
  if (page?.type === "dashboard") {
    return <RuntimeDashboardPage key={page.code} code={code} manifest={manifest} page={page} title={title} clientOptions={clientOptions} />;
  }
  if (page?.type === "report") {
    return <RuntimeReportPage key={page.code} code={code} manifest={manifest} page={page} title={title} clientOptions={clientOptions} />;
  }
  if (page?.type === "detail") {
    if (!recordId) {
      return (
        <>
          <PageHeading title={title} />
          <ErrorState title="請從列表選擇一筆資料">這個頁面要指定一筆資料才能顯示。</ErrorState>
        </>
      );
    }
    return (
      <RuntimeDetailPage
        key={`${page.code}/${recordId}`}
        code={code}
        manifest={manifest}
        page={page}
        recordId={recordId}
        clientOptions={clientOptions}
      />
    );
  }
  return (
    <>
      <PageHeading title={title} />
      <p className="text-ink-3">此頁面將在後續版本提供</p>
    </>
  );
}
