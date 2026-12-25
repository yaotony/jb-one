import * as React from "react";

export function PageHeader({ title, description }: { title: string; description?: string }) {
  return (
    <div className="mb-5 border-b border-dashed border-rule pb-3">
      <h1>{title}</h1>
      {description ? <p className="mt-1 text-ink-3">{description}</p> : null}
    </div>
  );
}
