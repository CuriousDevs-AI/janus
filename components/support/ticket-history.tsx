"use client";

import * as React from "react";
import { toast } from "sonner";
import { Send, StickyNote } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useApi } from "@/lib/api/use-api";
import { addTicketNote, replyToTicket, type ReplyVia, type TicketEntry } from "@/lib/support/ticket-records";
import type { Ticket } from "@/lib/types";
import { cn, formatDateTime } from "@/lib/utils";

const VIA: Record<ReplyVia, string> = { email: "Email", phone: "Phone call", whatsapp: "WhatsApp", in_person: "In person" };
const KIND = { note: "Internal note", reply: "Reply", solution: "Solution" };
type Mode = "reply" | "note";

/** A ticket's notes, replies, solution and every step taken, kept on the server, and where the next one is written. */
export function TicketHistory({ ticket }: { ticket: Ticket }) {
  const path = `/support/tickets/${encodeURIComponent(ticket.id)}/history`;
  const { data, error, loading, reload } = useApi<TicketEntry[]>(path);
  const canEmail = /^\d+$/.test(ticket.customerId);
  const [mode, setMode] = React.useState<Mode>("reply");
  const [via, setVia] = React.useState<ReplyVia>(canEmail ? "email" : "phone");
  const [text, setText] = React.useState("");
  const [saving, setSaving] = React.useState(false);

  // Each step taken on the ticket (assigned, escalated, resolved) adds a line.
  React.useEffect(() => reload(), [ticket.updatedAt, reload]);

  async function save() {
    setSaving(true);
    const note = mode === "note" ? await addTicketNote(ticket.id, text) : null;
    const result = mode === "note" ? (note === null ? { error: null, delivered: true } : { error: note }) : await replyToTicket(ticket.id, text, via);
    setSaving(false);
    if (result.error !== null) {
      toast.error(result.error);
      return;
    }
    if (mode === "note") toast.success("Note added");
    else if (via !== "email") toast.success("Reply recorded");
    else if (result.delivered) toast.success("Email is on its way to the customer");
    else toast.warning("This is not the live system, so the email was not delivered.");
    setText("");
    reload();
  }

  return (
    <div className="rounded-lg border border-border bg-surface">
      <div className="border-b border-border p-4">
        <div className="mb-3 flex flex-wrap items-center gap-2" role="group" aria-label="What to write">
          {(["reply", "note"] as const).map((key) => (
            <Button key={key} size="sm" variant={mode === key ? "secondary" : "ghost"} aria-pressed={mode === key} onClick={() => setMode(key)}>
              {key === "reply" ? <Send className="size-3.5" /> : <StickyNote className="size-3.5" />}
              {key === "reply" ? "Reply to customer" : "Internal note"}
            </Button>
          ))}
        </div>
        <Textarea
          id="ticket-message"
          aria-label={mode === "reply" ? "Reply to customer" : "Internal note"}
          maxLength={5000}
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder={mode === "note" ? "Only your team sees this" : via === "email" ? "Write the email to the customer" : "What did you tell the customer?"}
          className="min-h-20"
        />
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
          {mode === "reply" ? (
            <div className="flex flex-wrap items-center gap-2">
              <Select value={via} onValueChange={(value) => setVia(value as ReplyVia)}>
                <SelectTrigger className="w-40" aria-label="How the customer is answered"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {(Object.keys(VIA) as ReplyVia[]).map((key) => <SelectItem key={key} value={key} disabled={key === "email" && !canEmail}>{VIA[key]}</SelectItem>)}
                </SelectContent>
              </Select>
              <p className="text-[11.5px] text-muted-foreground">{via === "email" ? "Sent from your company's mailbox." : "Records an answer you already gave. Nothing is sent."}</p>
            </div>
          ) : <span />}
          <Button size="sm" disabled={saving || text.trim().length < 3} onClick={() => void save()}>
            {saving ? "Saving…" : mode === "note" ? "Add note" : via === "email" ? "Send email" : "Record reply"}
          </Button>
        </div>
      </div>
      <div className="p-4">
        <p className="mb-3 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">History</p>
        {error ? <p className="text-[13px] text-danger">{error} <button type="button" className="underline" onClick={reload}>Try again</button></p> : null}
        {loading && !data ? <p className="text-[13px] text-muted-foreground">Loading the history…</p> : null}
        <ol className="flex flex-col gap-3">
          {(data ?? []).map((entry) => (
            <li key={entry.id} className={cn("text-[13px]", entry.kind !== "event" && "border border-border bg-surface-2 p-3", entry.kind === "solution" && "border-success/40")}>
              {entry.kind !== "event" ? (
                <Badge variant={entry.kind === "solution" ? "success" : entry.kind === "note" ? "warning" : "info"} className="mb-1.5">
                  {KIND[entry.kind]}{entry.via ? ` · ${VIA[entry.via]}` : ""}
                </Badge>
              ) : null}
              <p className="whitespace-pre-wrap break-words text-foreground">{entry.text}</p>
              <p className="text-[11px] text-muted-foreground">{entry.author ?? "Janus"} · {formatDateTime(entry.at)}</p>
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}
