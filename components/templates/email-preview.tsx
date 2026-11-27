"use client";

import { useState } from "react";
import { Monitor, Smartphone } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { resolveVariables } from "./constants";

export function EmailPreview({
  subject,
  preheader,
  bodyHtml,
  senderName,
  senderEmail,
  className,
}: {
  subject: string;
  preheader: string;
  bodyHtml: string;
  senderName: string;
  senderEmail: string;
  className?: string;
}) {
  const [view, setView] = useState<"desktop" | "mobile">("desktop");
  const resolvedSubject = resolveVariables(subject);
  const resolvedBody = resolveVariables(bodyHtml);

  return (
    <div className={cn("flex flex-col", className)}>
      <div className="mb-3 flex items-center gap-1">
        <Button
          variant={view === "desktop" ? "default" : "ghost"}
          size="sm"
          className="h-7 gap-1 text-xs"
          onClick={() => setView("desktop")}
        >
          <Monitor className="size-3" /> Desktop
        </Button>
        <Button
          variant={view === "mobile" ? "default" : "ghost"}
          size="sm"
          className="h-7 gap-1 text-xs"
          onClick={() => setView("mobile")}
        >
          <Smartphone className="size-3" /> Mobile
        </Button>
      </div>

      <div className={cn(
        "mx-auto rounded-lg border border-border bg-white dark:bg-surface overflow-hidden",
        view === "desktop" ? "w-full max-w-[600px]" : "w-[375px]",
      )}>
        {/* Email client chrome */}
        <div className="border-b border-border bg-surface-2 px-4 py-3">
          <div className="space-y-1.5">
            <div className="flex items-center gap-2 text-xs">
              <span className="font-medium text-muted-foreground w-12">From:</span>
              <span className="text-foreground">{senderName || "Your Company"} &lt;{senderEmail || "noreply@company.com"}&gt;</span>
            </div>
            <div className="flex items-center gap-2 text-xs">
              <span className="font-medium text-muted-foreground w-12">To:</span>
              <span className="text-foreground">Rahul Sharma &lt;rahul@example.com&gt;</span>
            </div>
            <div className="flex items-center gap-2 text-xs">
              <span className="font-medium text-muted-foreground w-12">Subject:</span>
              <span className="font-medium text-foreground">{resolvedSubject || "No subject"}</span>
            </div>
            {preheader && (
              <p className="text-[11px] text-muted-foreground italic">{resolveVariables(preheader)}</p>
            )}
          </div>
        </div>

        {/* Email body */}
        <div className="p-4">
          {resolvedBody ? (
            <div className="whitespace-pre-wrap text-sm leading-relaxed text-foreground">{resolvedBody}</div>
          ) : (
            <p className="text-sm italic text-muted-foreground">Start typing your email body...</p>
          )}
        </div>
      </div>
    </div>
  );
}
