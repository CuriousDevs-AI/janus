"use client";

import { useState } from "react";
import Link from "next/link";
import { Copy, FileText, Mail, MessageCircle, Send } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { Quote, SendOptions, SendResult } from "@/lib/api/quotes-types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";

type Channel = "email" | "whatsapp" | "manual";

/** Send the quote from the company's own inbox or number, or record that it went another way. */
export function SendDialog({ quote, onClose, onSent }: { quote: Quote; onClose: () => void; onSent: (q: Quote) => void }) {
  const options = useApi<SendOptions>(`/quotes/${quote.id}/send-options`);
  const o = options.data;
  const ready = (c: "email" | "whatsapp") => (o?.channels ?? []).filter((n) => n.channel === c && n.ready);
  const [channel, setChannel] = useState<Channel | null>(null);
  const [numberId, setNumberId] = useState<string | null>(null);
  const [subject, setSubject] = useState<string | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [template, setTemplate] = useState("");
  const [params, setParams] = useState<string[]>([]);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<SendResult | null>(null);

  const chosen: Channel = channel ?? (o ? (ready("email").length && o.email ? "email" : ready("whatsapp").length && o.phone ? "whatsapp" : "manual") : "manual");
  const numbers = chosen === "manual" ? [] : ready(chosen);
  const number = numbers.find((n) => n.numberId === numberId) ?? numbers[0];
  const body = text ?? (o ? (chosen === "email" ? o.message : o.whatsappText) : "");
  const tpl = number?.templates.find((t) => `${t.name}|${t.language}` === template);
  const needsTemplate = chosen === "whatsapp" && number && !number.windowOpen;

  function pickTemplate(value: string) {
    setTemplate(value);
    const t = number?.templates.find((x) => `${x.name}|${x.language}` === value);
    const link = o?.link ?? "";
    // Prefill the usual values: the customer's name, the quote number, the link.
    setParams(Array.from({ length: t?.parameterCount ?? 0 }, (_, i) => [o?.contactName?.split(" ")[0] ?? "", quote.number, link][i] ?? ""));
  }

  async function send() {
    setBusy(true);
    setError(null);
    try {
      const payload =
        chosen === "manual"
          ? { channel: "manual", note }
          : chosen === "email"
            ? { channel: "email", numberId: number?.numberId, subject: subject ?? o?.subject ?? "", message: body }
            : needsTemplate
              ? { channel: "whatsapp", numberId: number?.numberId, templateName: tpl?.name, language: tpl?.language, parameters: params }
              : { channel: "whatsapp", numberId: number?.numberId, message: body };
      const result = await api<SendResult>(`/quotes/${quote.id}/send`, { method: "POST", body: JSON.stringify(payload) });
      setDone(result);
      onSent(result.quote);
      toast.success(chosen === "manual" ? `${quote.number} marked as sent` : `${quote.number} is on its way`);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  const copy = async (value: string) => {
    try { await navigator.clipboard.writeText(value); toast.success("Link copied"); } catch { toast.error("Copy failed: select the link and copy it."); }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[92vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>Send {quote.number}{quote.version > 1 ? ` (revision ${quote.version})` : ""}</DialogTitle>
          <DialogDescription>The customer gets a fixed copy of this version and a link to accept it online.</DialogDescription>
        </DialogHeader>
        {!o && !options.error && <p className="text-sm text-muted-foreground" role="status">Checking your inboxes and numbers…</p>}
        {options.error && <p role="alert" className="text-sm text-danger">{options.error}</p>}
        {done ? (
          <div className="space-y-3 text-sm">
            <p>{done.messageId ? "Queued in the customer's chat. Delivery shows on the quote." : "Recorded as sent outside Janus."}</p>
            <div className="flex gap-2">
              <Input readOnly value={done.link} aria-label="Customer link" className="h-8 text-xs" />
              <Button size="sm" variant="secondary" className="gap-1" onClick={() => void copy(done.link)}><Copy className="size-3.5" /> Copy</Button>
            </div>
            {done.whatsappUrl && <Button size="sm" variant="secondary" asChild><a href={done.whatsappUrl} target="_blank" rel="noreferrer">Open WhatsApp with the link</a></Button>}
            {done.conversationId && <Button size="sm" variant="ghost" asChild><Link href={`/inbox?c=${done.conversationId}`}>Open the chat</Link></Button>}
            <DialogFooter><Button onClick={onClose}>Done</Button></DialogFooter>
          </div>
        ) : o && (
          <div className="space-y-4">
            {o.blockers.length > 0 && (
              <ul className="space-y-1 border border-warning/40 bg-warning-muted px-3 py-2 text-xs text-warning">
                {o.blockers.map((b) => <li key={b.code}>{b.message}</li>)}
              </ul>
            )}
            {o.doNotContact && <p className="text-xs text-danger">This customer asked not to be contacted. Only “Mark as sent” is possible.</p>}
            <div className="grid grid-cols-3 gap-1" role="tablist">
              {([["email", "Email", Mail], ["whatsapp", "WhatsApp", MessageCircle], ["manual", "Outside Janus", Send]] as const).map(([c, label, Icon]) => (
                <button key={c} role="tab" aria-selected={chosen === c} type="button" onClick={() => { setChannel(c); setText(null); setError(null); }}
                  className={cn("flex items-center justify-center gap-1.5 border px-2 py-2 text-xs font-medium", chosen === c ? "border-accent bg-accent-muted text-accent" : "border-border text-muted-foreground")}>
                  <Icon className="size-3.5" /> {label}
                </button>
              ))}
            </div>

            {chosen !== "manual" && numbers.length === 0 && (
              <p className="border border-border bg-surface-2 px-3 py-2 text-xs">
                No {chosen === "email" ? "email inbox" : "WhatsApp number"} is connected. Connect one in <Link className="underline" href="/inbox">Customer chats → Numbers</Link>, or send it yourself and choose “Outside Janus”.
              </p>
            )}
            {chosen === "email" && !o.email && <p className="text-xs text-warning">The customer has no email address on record.</p>}
            {chosen === "whatsapp" && !o.phone && <p className="text-xs text-warning">The customer has no phone number on record.</p>}

            {chosen !== "manual" && numbers.length > 0 && (
              <div className="space-y-3">
                {numbers.length > 1 && (
                  <div className="space-y-1">
                    <Label htmlFor="send-from" className="text-xs">Send from</Label>
                    <select id="send-from" className="h-8 w-full border border-input bg-surface-2 px-2 text-xs" value={number?.numberId} onChange={(e) => setNumberId(e.target.value)}>
                      {numbers.map((n) => <option key={n.numberId} value={n.numberId}>{n.label}</option>)}
                    </select>
                  </div>
                )}
                <p className="text-xs text-muted-foreground">To {chosen === "email" ? o.email : o.phone} · {o.contactName}</p>
                {chosen === "email" && (
                  <div className="space-y-1">
                    <Label htmlFor="send-subject" className="text-xs">Subject</Label>
                    <Input id="send-subject" className="h-8 text-sm" maxLength={300} value={subject ?? o.subject} onChange={(e) => setSubject(e.target.value)} />
                  </div>
                )}
                {needsTemplate ? (
                  <div className="space-y-2">
                    <p className="text-xs text-warning">
                      The 24-hour reply window is closed, so WhatsApp allows only an approved template.
                      {!o.whatsappOptIn && " No WhatsApp opt-in is recorded for this customer, so a template cannot be sent either."}
                    </p>
                    {number.problem && <p className="text-xs text-muted-foreground">{number.problem}</p>}
                    {number.templates.length > 0 && (
                      <select aria-label="Template" className="h-8 w-full border border-input bg-surface-2 px-2 text-xs" value={template} onChange={(e) => pickTemplate(e.target.value)}>
                        <option value="">Choose an approved template</option>
                        {number.templates.map((t) => <option key={`${t.name}|${t.language}`} value={`${t.name}|${t.language}`}>{t.name} ({t.language})</option>)}
                      </select>
                    )}
                    {tpl && (
                      <div className="space-y-2">
                        <p className="whitespace-pre-wrap border border-border bg-surface-2 p-2 text-xs">{tpl.body}</p>
                        {params.map((p, i) => (
                          <Input key={i} aria-label={`Template value ${i + 1}`} className="h-8 text-xs" placeholder={`{{${i + 1}}}`} value={p} onChange={(e) => setParams(params.map((x, n) => (n === i ? e.target.value : x)))} />
                        ))}
                        <p className="text-[11px] text-muted-foreground">Put the link in one of the values so the customer can open the quote.</p>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="space-y-1">
                    <Label htmlFor="send-text" className="text-xs">Message</Label>
                    <Textarea id="send-text" rows={6} maxLength={4000} value={body} onChange={(e) => setText(e.target.value)} />
                  </div>
                )}
                {!needsTemplate && (
                  <p className="flex items-center gap-1.5 text-xs text-muted-foreground"><FileText className="size-3.5" /> {o.filename} attached</p>
                )}
              </div>
            )}

            {chosen === "manual" && (
              <div className="space-y-1">
                <Label htmlFor="send-note" className="text-xs">How did it go out? (optional)</Label>
                <Input id="send-note" className="h-8 text-sm" maxLength={500} placeholder="Handed over at the meeting" value={note} onChange={(e) => setNote(e.target.value)} />
                <p className="text-[11px] text-muted-foreground">You get the link to share after this, and a WhatsApp shortcut if they have a phone number.</p>
              </div>
            )}

            {error && <p role="alert" className="text-sm text-danger">{error}</p>}
            <DialogFooter>
              <Button variant="secondary" onClick={onClose}>Cancel</Button>
              <Button
                disabled={
                  busy || o.blockers.length > 0 ||
                  (chosen !== "manual" && (!number || (chosen === "email" ? !o.email : !o.phone) || o.doNotContact)) ||
                  (needsTemplate && (!tpl || params.some((p) => !p.trim())))
                }
                onClick={() => void send()}
              >
                {busy ? "Sending…" : chosen === "manual" ? "Mark as sent" : "Send"}
              </Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
