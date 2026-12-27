import type { Metadata } from "next";

import { ReleaseBoard } from "@/components/applications/release-board";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "發布核准" };

export default async function ReleasesPage({
  searchParams,
}: {
  searchParams?: Promise<{ tab?: string | string[] }>;
}) {
  const query = (await searchParams) ?? {};
  const tab = Array.isArray(query.tab) ? query.tab[0] : query.tab;
  return (
    <>
      <PageHeader title="發布核准" description="應用發布到正式環境的申請：待你核准的，以及全部申請。" />
      <ReleaseBoard initialTab={tab} />
    </>
  );
}
