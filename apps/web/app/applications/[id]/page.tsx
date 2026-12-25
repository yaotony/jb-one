import type { Metadata } from "next";

import { ApplicationDetail } from "@/components/applications/application-detail";

export const metadata: Metadata = { title: "應用明細" };

export default async function ApplicationDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ApplicationDetail applicationId={id} />;
}
