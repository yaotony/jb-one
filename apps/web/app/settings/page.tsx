import type { Metadata } from "next";

import { DesignShowcase } from "@/components/design/design-showcase";
import { PageHeader } from "@/components/layout/page-header";
import { EmptyState } from "@/components/ui/state";

export const metadata: Metadata = { title: "設定" };

export default function SettingsPage() {
  return (
    <>
      <PageHeader title="設定" />
      <EmptyState>設定項目尚未開放。</EmptyState>
      <DesignShowcase />
    </>
  );
}
