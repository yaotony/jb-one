import type { Metadata } from "next";
import { Suspense } from "react";

import { SsoCallback } from "@/components/auth/sso-callback";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "登入中" };

export default function LoginCallbackPage() {
  return (
    <>
      <PageHeader title="登入中" />
      <Suspense fallback={null}>
        <SsoCallback />
      </Suspense>
    </>
  );
}
