import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { ProjectCreateForm } from "@/components/projects/project-create-form";

export const metadata: Metadata = { title: "建立專案" };

export default function NewProjectPage() {
  return (
    <>
      <PageHeader title="建立專案" />
      <ProjectCreateForm />
    </>
  );
}
