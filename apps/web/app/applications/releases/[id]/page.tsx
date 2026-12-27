import type { Metadata } from "next";

import { ReleaseDetailView } from "@/components/applications/release-detail";

export const metadata: Metadata = { title: "申請明細" };

export default async function ReleaseDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ReleaseDetailView releaseId={id} />;
}
