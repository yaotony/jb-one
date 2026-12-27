"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { ErrorState } from "@/components/ui/state";
import { navigateFullPage } from "@/lib/navigate";
import { createProject, describeFailure, type AuthedClientOptions } from "@/lib/projects-api";

/** 建立專案：名稱必填；所屬部門預設為建立者的部門，建立者自動成為 owner 成員。 */
export function ProjectCreateForm({ clientOptions }: { clientOptions?: AuthedClientOptions }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [nameError, setNameError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setSubmitError(null);
    const trimmed = name.trim();
    if (!trimmed) {
      setNameError("請輸入專案名稱。");
      return;
    }
    setNameError(null);
    setSubmitting(true);
    const result = await createProject(
      { name: trimmed, description: description.trim() || null },
      clientOptions,
    );
    if (result.ok) {
      navigateFullPage(`/projects/${encodeURIComponent(result.data.id)}`);
      return;
    }
    setSubmitting(false);
    setSubmitError(describeFailure(result));
  };

  return (
    <Copy paper="white" className="max-w-xl">
      <form className="space-y-4" aria-label="建立專案" onSubmit={(event) => void submit(event)} noValidate>
        <div>
          <Label htmlFor="project-name">專案名稱</Label>
          <Input
            id="project-name"
            name="name"
            value={name}
            maxLength={200}
            aria-invalid={nameError ? true : undefined}
            aria-describedby={nameError ? "project-name-error" : undefined}
            onChange={(event) => setName(event.target.value)}
          />
          {nameError ? (
            <p id="project-name-error" className="mt-1 text-[12.5px] text-bad">
              {nameError}
            </p>
          ) : null}
        </div>
        <div>
          <Label htmlFor="project-description">說明（選填）</Label>
          <textarea
            id="project-description"
            name="description"
            rows={4}
            maxLength={5000}
            className="field-input"
            value={description}
            onChange={(event) => setDescription(event.target.value)}
          />
        </div>
        <p className="text-ink-3">
          所屬部門預設為你的部門。你會自動成為這個專案的擁有者，之後可以在專案頁加入成員。
        </p>
        {submitError ? <ErrorState title="無法建立專案">{submitError}</ErrorState> : null}
        <div className="flex gap-2">
          <Button type="submit" disabled={submitting}>
            {submitting ? "建立中…" : "建立專案"}
          </Button>
          <Button variant="text" onClick={() => router.push("/projects")} disabled={submitting}>
            取消
          </Button>
        </div>
      </form>
    </Copy>
  );
}
