"use client";
import { Lock } from "lucide-react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";

/** A lock beside a field the person's role can read but not change, with why on hover or focus. */
export function FieldLock({ label }: { label: string }) {
  const why = `${label} is read only for your role. An Owner or Admin can change this in People & Access → Roles.`;
  return (
    <TooltipProvider delayDuration={150}>
      <Tooltip>
        <TooltipTrigger asChild>
          <span tabIndex={0} role="img" aria-label={why} className="inline-flex items-center text-muted-foreground outline-none focus-visible:text-foreground">
            <Lock className="size-3" />
          </span>
        </TooltipTrigger>
        <TooltipContent className="max-w-60">{why}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
