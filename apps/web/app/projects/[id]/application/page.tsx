import type { Metadata } from "next";

import { ApplicationCenter } from "@/components/applications/application-center";

export const metadata: Metadata = { title: "應用程式中心" };

export default async function ApplicationPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ service?: string | string[]; build?: string | string[]; tab?: string | string[] }>;
}) {
  const { id } = await params;
  const query = await searchParams;
  const first = (value: string | string[] | undefined) => (Array.isArray(value) ? value[0] : value) ?? null;
  return (
    <ApplicationCenter
      projectId={id}
      initialServiceId={first(query.service)}
      initialBuildId={first(query.build)}
      initialTab={first(query.tab)}
    />
  );
}
