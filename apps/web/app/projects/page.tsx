import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { EmptyState } from "@/components/ui/state";

export const metadata: Metadata = { title: "專案" };

export default function ProjectsPage() {
  return (
    <>
      <PageHeader title="專案" />
      <EmptyState>專案功能尚未開放。</EmptyState>
    </>
  );
}
