"use client";

import { sourceMeta } from "@/lib/crm/lead-sources";
import { cn } from "@/lib/utils";

/** Where a lead came from. `plain` drops the tinted background (coloured icon and text only). */
export function SourceBadge({ source, className, plain }: { source: string; className?: string; plain?: boolean }) {
  const { label, icon: Icon, color, bg } = sourceMeta(source);
  return (
    <span className={cn("inline-flex items-center gap-1 text-[10px] font-medium", plain ? "" : cn("rounded-md px-1.5 py-0.5", bg), color, className)}>
      <Icon className="size-3" />
      {label}
    </span>
  );
}
