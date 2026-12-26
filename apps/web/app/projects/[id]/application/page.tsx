import type { Metadata } from "next";

import { ApplicationCenter } from "@/components/applications/application-center";

export const metadata: Metadata = { title: "應用程式中心" };

export default async function ApplicationPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ApplicationCenter projectId={id} />;
}
