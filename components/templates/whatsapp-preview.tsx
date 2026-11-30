"use client";

import { Check, ExternalLink, Phone } from "lucide-react";
import { cn } from "@/lib/utils";
import type { WhatsAppButton, WhatsAppComponents } from "@/lib/api/types";
import { resolveVariables } from "./constants";

export function WhatsAppPreview({
  components,
  className,
}: {
  components: WhatsAppComponents;
  className?: string;
}) {
  const body = resolveVariables(components.body || "");
  const headerText = components.header?.type === "text" ? resolveVariables(components.header.text || "") : "";
  const footer = components.footer || "";

  return (
    <div className={cn("mx-auto w-[320px]", className)}>
      <div className="rounded-lg border border-border bg-[#e5ddd5] dark:bg-[#0b141a] p-4">
        {/* Phone header bar */}
        <div className="mb-3 flex items-center gap-2 rounded-lg bg-[#075e54] dark:bg-[#1f2c34] px-3 py-2">
          <div className="size-8 rounded-full bg-white/20" />
          <div>
            <p className="text-xs font-medium text-white">Business Name</p>
            <p className="text-[10px] text-white/60">online</p>
          </div>
        </div>

        {/* Message bubble */}
        <div className="ml-0 mr-8">
          <div className="rounded-lg bg-white dark:bg-[#1f2c34] shadow-sm">
            {/* Header */}
            {components.header?.type === "image" && (
              <div className="flex h-36 items-center justify-center rounded-t-lg bg-surface-2">
                <span className="text-xs text-muted-foreground">Image header</span>
              </div>
            )}
            {components.header?.type === "video" && (
              <div className="flex h-36 items-center justify-center rounded-t-lg bg-surface-2">
                <span className="text-xs text-muted-foreground">Video header</span>
              </div>
            )}
            {components.header?.type === "document" && (
              <div className="flex h-16 items-center justify-center rounded-t-lg bg-surface-2">
                <span className="text-xs text-muted-foreground">Document attachment</span>
              </div>
            )}
            {headerText && (
              <p className="px-2.5 pt-2 text-[13px] font-semibold text-foreground">{headerText}</p>
            )}

            {/* Body */}
            <div className="px-2.5 py-1.5">
              <p className="whitespace-pre-wrap text-[13px] leading-[18px] text-foreground">
                {body || <span className="italic text-muted-foreground">Type your message body...</span>}
              </p>
            </div>

            {/* Footer */}
            {footer && (
              <p className="px-2.5 pb-1 text-[11px] text-muted-foreground">{footer}</p>
            )}

            {/* Timestamp */}
            <div className="flex items-center justify-end gap-0.5 px-2.5 pb-1.5">
              <span className="text-[10px] text-muted-foreground">10:30 AM</span>
              <Check className="size-3 text-[#53bdeb]" />
            </div>
          </div>

          {/* Buttons */}
          {components.buttons.length > 0 && (
            <div className="mt-0.5 space-y-0.5">
              {components.buttons.map((btn, i) => (
                <button
                  key={i}
                  className="flex w-full items-center justify-center gap-1.5 rounded-lg bg-white dark:bg-[#1f2c34] py-2 text-xs font-medium text-[#00a884] shadow-sm"
                >
                  {btn.type === "url" && <ExternalLink className="size-3" />}
                  {btn.type === "phone_number" && <Phone className="size-3" />}
                  {btn.text || `Button ${i + 1}`}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
