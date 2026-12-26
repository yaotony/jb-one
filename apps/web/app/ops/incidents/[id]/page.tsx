import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { IncidentDetail } from "@/components/ops/incident-detail";
import { OpsTabs } from "@/components/ops/ops-tabs";

export const metadata: Metadata = { title: "異常詳情" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <>
      <PageHeader title="異常詳情" description="維運中心：時間軸、確認、指派、解決與備註。" />
      <OpsTabs />
      <IncidentDetail incidentId={id} />
    </>
  );
}
