"use client";

import { useRouter, useSearchParams } from "next/navigation";
import * as React from "react";

import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { ErrorState } from "@/components/ui/state";
import { login } from "@/lib/api-client";
import { loginErrorMessage, ssoErrorMessage } from "@/lib/auth/messages";
import { safeNextPath } from "@/lib/auth/route-guard";
import { API_URL } from "@/lib/config";

export function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const next = safeNextPath(params.get("next"));
  const ssoError = ssoErrorMessage(params.get("error"));

  const [identifier, setIdentifier] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [error, setError] = React.useState<string | null>(null);
  const [submitting, setSubmitting] = React.useState(false);

  async function onSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    const result = await login(identifier.trim(), password);
    if (result.ok) {
      router.replace(next);
      return;
    }
    setError(loginErrorMessage(result));
    setSubmitting(false);
  }

  const message = error ?? ssoError;

  return (
    <Copy paper="white" className="max-w-sm">
      {message ? <ErrorState title={message} className="mb-3" /> : null}
      <form className="space-y-3" aria-label="帳號密碼登入" onSubmit={onSubmit}>
        <div>
          <Label htmlFor="login-identifier">員工編號或電子郵件</Label>
          <Input
            id="login-identifier"
            name="identifier"
            type="text"
            autoComplete="username"
            required
            value={identifier}
            onChange={(event) => setIdentifier(event.target.value)}
          />
        </div>
        <div>
          <Label htmlFor="login-password">密碼</Label>
          <Input
            id="login-password"
            name="password"
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        </div>
        <Button type="submit" className="w-full" disabled={submitting}>
          {submitting ? "登入中…" : "登入"}
        </Button>
      </form>
      <hr className="tear my-4" />
      <Button variant="secondary" className="w-full" asChild>
        <a href={`${API_URL}/api/v1/auth/sso/login?next=${encodeURIComponent(next)}`}>使用 Microsoft 公司帳號登入</a>
      </Button>
    </Copy>
  );
}
