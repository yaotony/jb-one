import type { Metadata } from "next";

import { QaCenter } from "@/components/applications/qa-center";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "QA 自動測試" };

export default function QaPage() {
  return (
    <>
      <PageHeader title="QA 自動測試" description="你看得到的應用最近的 QA 執行，以及各應用最近 30 天的通過率。" />
      <QaCenter />
    </>
  );
}
