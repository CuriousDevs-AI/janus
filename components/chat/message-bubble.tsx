"use client";
import { useState } from "react";
import { FileText, MapPin, Reply, RotateCcw, Smartphone, SmilePlus } from "lucide-react";
import { toast } from "sonner";
import { api, message as errorMessage } from "@/lib/api/client";
import type { WhatsAppMessage } from "@/lib/api/types";
import { sendErrorWords } from "@/lib/chat/chat-words";
import { MessageStatus } from "@/components/chat/message-status";
import { cn } from "@/lib/utils";
import { formatTime } from "@/lib/format";

const QUICK_EMOJI = ["👍", "❤️", "😂", "🙏", "😮", "😢"];

function size(bytes: number | null) {
  if (!bytes) return "";
  return bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function mapLink(m: WhatsAppMessage) {
  const last = m.body.split("\n").at(-1) ?? "";
  return /^-?\d+(\.\d+)?,-?\d+(\.\d+)?$/.test(last) ? `https://www.google.com/maps?q=${last}` : null;
}

/** The file in a message: a photo, video or voice note plays inline; anything else downloads. */
function Media({ m }: { m: WhatsAppMessage }) {
  const media = m.media!;
  const src = `/api/backend/whatsapp/media/${media.id}`;
  if (media.status === "pending")
    return <p className="mb-1 bg-surface-2 px-3 py-6 text-center text-xs text-muted-foreground">Getting the file…</p>;
  if (media.status === "failed")
    return (
      <p className="mb-1 bg-surface-2 px-3 py-3 text-xs text-danger">
        {media.errorCode === "media_too_large" ? "The file is larger than 32 MB and was not saved." : "The file could not be saved from WhatsApp."}
      </p>
    );
  if (media.kind === "image" || media.kind === "sticker")
    return (
      <a href={src} target="_blank" rel="noreferrer" className="mb-1 block">
        {/* eslint-disable-next-line @next/next/no-img-element -- private, signed-in file */}
        <img src={src} alt={m.body || "Photo"} className={cn("max-h-72 object-contain", media.kind === "sticker" ? "w-32" : "max-w-full")} />
      </a>
    );
  if (media.kind === "video") return <video src={src} controls className="mb-1 max-h-72 max-w-full" />;
  if (media.kind === "audio") return <audio src={src} controls className="mb-1 w-64 max-w-full" />;
  return (
    <a href={src} className="mb-1 flex items-center gap-2 border border-border bg-surface px-3 py-2 hover:border-accent">
      <FileText className="size-5 shrink-0 text-accent" />
      <span className="min-w-0">
        <span className="block truncate text-xs font-medium">{media.filename || "Document"}</span>
        <span className="text-[10px] text-muted-foreground">{size(media.sizeBytes)} · Download</span>
      </span>
    </a>
  );
}

export function MessageBubble({
  m,
  conversationId,
  canWrite,
  onReply,
  onChanged,
}: {
  m: WhatsAppMessage;
  conversationId: string;
  canWrite: boolean;
  onReply: (m: WhatsAppMessage) => void;
  onChanged: () => void;
}) {
  const [picking, setPicking] = useState(false);
  const outbound = m.direction === "outbound";
  const reactions = Object.entries(m.reactions ?? {});
  const where = m.kind === "location" ? mapLink(m) : null;
  const canAct = canWrite && m.status !== "queued" && m.status !== "failed";

  async function react(emoji: string) {
    setPicking(false);
    try {
      await api(`/whatsapp/conversations/${conversationId}/messages/${m.id}/react`, {
        method: "POST",
        body: JSON.stringify({ emoji: m.reactions?.team === emoji ? "" : emoji }),
      });
      onChanged();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }
  async function retry() {
    try {
      await api(`/whatsapp/conversations/${conversationId}/messages/${m.id}/retry`, { method: "POST" });
      toast.success("Sending again.");
      onChanged();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }

  return (
    <div className={cn("group flex max-w-[80%] flex-col gap-0.5 py-0.5", outbound ? "ml-auto items-end" : "items-start")}>
      <div className={cn("flex items-center gap-1", outbound ? "flex-row-reverse" : "flex-row")}>
        <div className={cn("relative whitespace-pre-wrap break-words px-3 py-2 text-[13px] leading-relaxed shadow-sm", outbound ? "bg-accent-muted" : "bg-surface")}>
          {m.replyTo && (
            <div className="mb-1.5 border-l-2 border-accent bg-surface-2/70 px-2 py-1 text-[11px] text-muted-foreground">
              <span className="block font-medium text-foreground/80">{m.replyTo.direction === "inbound" ? "Customer" : "You"}</span>
              <span className="line-clamp-2">{m.replyTo.body || (m.replyTo.kind === "image" ? "📷 Photo" : m.replyTo.kind)}</span>
            </div>
          )}
          {m.kind === "email" && m.subject && (
            <p className="mb-1 border-b border-border/60 pb-1 text-[12px] font-semibold">{m.subject}</p>
          )}
          {m.media && <Media m={m} />}
          {where ? (
            <a href={where} target="_blank" rel="noreferrer" className="inline-flex items-start gap-1 hover:text-accent">
              <MapPin className="mt-0.5 size-3.5 shrink-0" />
              {m.body.split("\n").slice(0, -1).join(" ") || "Shared location"}
            </a>
          ) : (
            m.body
          )}
          <span className="ml-3 inline-flex items-center gap-1 align-bottom text-[10px] text-muted-foreground">
            {m.source === "phone" && <Smartphone className="size-2.5" aria-label="Sent from the WhatsApp Business app" />}
            {formatTime(m.createdAt, { hour: "2-digit", minute: "2-digit" })}
            {outbound && <MessageStatus status={m.status} />}
          </span>
          {reactions.length > 0 && (
            <span className={cn("absolute -bottom-3 flex gap-0.5 border border-border bg-surface px-1 text-xs shadow-sm", outbound ? "left-2" : "right-2")}>
              {reactions.map(([who, emoji]) => (
                <span key={who} title={who === "customer" ? "Customer" : "Your team"}>{emoji}</span>
              ))}
            </span>
          )}
        </div>
        {canAct && (
          <div className="relative flex gap-0.5 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
            <button type="button" aria-label="Reply to this message" onClick={() => onReply(m)} className="p-1 text-muted-foreground hover:text-foreground">
              <Reply className="size-3.5" />
            </button>
            {!outbound && (
              <button type="button" aria-label="React" onClick={() => setPicking((v) => !v)} className="p-1 text-muted-foreground hover:text-foreground">
                <SmilePlus className="size-3.5" />
              </button>
            )}
            {picking && (
              <div className="absolute bottom-full left-0 z-10 mb-1 flex gap-0.5 border border-border bg-surface p-1 shadow-md">
                {QUICK_EMOJI.map((e) => (
                  <button key={e} type="button" onClick={() => void react(e)} className={cn("px-1 text-base hover:bg-surface-2", m.reactions?.team === e && "bg-accent-muted")} aria-label={`React ${e}`}>
                    {e}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
      {reactions.length > 0 && <span className="h-2" aria-hidden />}
      {m.source === "phone" && <span className="text-[10px] text-muted-foreground">From the WhatsApp Business app</span>}
      {m.automation && outbound && <span className="text-[10px] text-muted-foreground">Automatic · {m.automation}</span>}
      {m.kind === "template" && <span className="text-[10px] text-muted-foreground">Template</span>}
      {m.errorCode && (
        <div className={cn("flex max-w-sm items-start gap-2 text-xs text-danger", outbound && "flex-row-reverse text-right")}>
          <p>{sendErrorWords(m.errorCode, m.status)}</p>
          {canWrite && (m.status === "failed" || m.status === "unknown") && (
            <button type="button" onClick={() => void retry()} className="inline-flex shrink-0 items-center gap-1 font-medium text-accent">
              <RotateCcw className="size-3" /> Send again
            </button>
          )}
        </div>
      )}
    </div>
  );
}
