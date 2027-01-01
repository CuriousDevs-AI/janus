"use client";

import * as React from "react";
import { cn } from "@/lib/utils";
import { SwitchNameContext } from "@/components/ui/switch";

export function SectionCard({
  title,
  description,
  action,
  children,
  className,
}: {
  title?: string;
  description?: string;
  action?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("rounded-lg border border-border bg-surface p-5", className)}>
      {(title || description) && (
        <div className="mb-4 flex items-start justify-between gap-3">
          <div className="flex flex-col gap-0.5">
            {title && <h2 className="text-[13px] font-semibold text-foreground">{title}</h2>}
            {description && <p className="text-[12px] text-muted-foreground">{description}</p>}
          </div>
          {action}
        </div>
      )}
      {children}
    </div>
  );
}

export function SettingRow({
  label,
  description,
  children,
  className,
}: {
  label: string;
  description?: string;
  children: React.ReactNode;
  className?: string;
}) {
  const id = React.useId();
  return (
    <div className={cn("flex items-center justify-between gap-4 rounded-md border-b border-border/60 px-2 -mx-2 py-3 last:border-0 transition-colors hover:bg-surface-2/50", className)}>
      <div className="flex flex-col gap-0.5 pr-4">
        <p id={id} className="text-[13px] text-foreground">{label}</p>
        {description && <p className="text-[11.5px] text-muted-foreground">{description}</p>}
      </div>
      <div className="shrink-0"><SwitchNameContext.Provider value={id}>{children}</SwitchNameContext.Provider></div>
    </div>
  );
}

export function FieldRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</span>
      {children}
    </label>
  );
}
