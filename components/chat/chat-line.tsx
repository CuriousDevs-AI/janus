"use client";
import { Lock } from "lucide-react";
import type { WhatsAppMessage } from "@/lib/api/types";
import { cn } from "@/lib/utils";
import { formatTime } from "@/lib/format";

/** Notes and system events: in the thread, but never sent to the customer. */
export function isInternal(m: Pick<WhatsAppMessage, "direction">) {
  return m.direction === "note" || m.direction === "system";
}

function time(iso: string) {
  return formatTime(iso, { hour: "2-digit", minute: "2-digit" });
}

/** Highlights "@Name" for the people the note mentions. */
function withMentions(body: string, names: string[]) {
  if (!names.length) return body;
  const pattern = new RegExp(`(@(?:${names.map((n) => n.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")}))`, "g");
  return body.split(pattern).map((part, i) =>
    i % 2 === 1 ? <span key={i} className="font-semibold text-accent">{part}</span> : part,
  );
}

export function ChatLine({
  m,
  names = {},
  compact = false,
}: {
  m: WhatsAppMessage;
  /** userId → name, to show who a note mentions. */
  names?: Record<string, string>;
  compact?: boolean;
}) {
  if (m.direction === "system") {
    return (
      <div className="my-1.5 flex justify-center">
        <span className="max-w-[90%] bg-surface-2 px-2.5 py-1 text-center text-[11px] text-muted-foreground">
          {m.body}
          <span className="ml-2 text-[10px] opacity-70">{time(m.createdAt)}</span>
        </span>
      </div>
    );
  }
  const mentioned = m.mentions.map((id) => names[id]).filter(Boolean);
  return (
    <div className={cn("my-1 flex flex-col items-end py-0.5", compact ? "max-w-[90%] self-end" : "ml-auto max-w-[80%]")}>
      <div className="border border-warning/40 bg-warning-muted px-3 py-2 text-[13px] leading-relaxed text-foreground">
        <p className="mb-1 flex items-center gap-1 text-[10px] font-medium text-warning">
          <Lock className="size-2.5" aria-hidden />
          Note · only your team sees this
        </p>
        <p className="whitespace-pre-wrap break-words">{withMentions(m.body, mentioned)}</p>
        <p className="mt-1 text-right text-[10px] text-muted-foreground">
          {m.automation ? `Workflow · ${m.automation}` : m.senderName ?? "Teammate"} · {time(m.createdAt)}
        </p>
      </div>
    </div>
  );
}
