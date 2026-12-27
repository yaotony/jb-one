import type { Metadata } from "next";

import { ApplicationDetail } from "@/components/applications/application-detail";

export const metadata: Metadata = { title: "應用明細" };

type SearchParams = Record<string, string | string[] | undefined>;

function first(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

export default async function ApplicationDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams?: Promise<SearchParams>;
}) {
  const { id } = await params;
  const query = (await searchParams) ?? {};
  const from = first(query.from);
  const to = first(query.to);
  // `?tab=versions&from=&to=`：發布申請的版本比較深連結
  return (
    <ApplicationDetail
      applicationId={id}
      initialTab={first(query.tab)}
      initialCompare={from && to ? { from, to } : null}
      initialRunId={first(query.run) ?? null}
    />
  );
}
