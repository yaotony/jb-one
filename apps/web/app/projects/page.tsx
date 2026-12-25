import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { ProjectsList } from "@/components/projects/projects-list";

export const metadata: Metadata = { title: "專案" };

export default function ProjectsPage() {
  return (
    <>
      <PageHeader title="專案" description="你是成員、或管理範圍內的專案。" />
      <ProjectsList />
    </>
  );
}
