"use client";

import { useState } from "react";
import { Check, Download, FileSignature, X } from "lucide-react";
import type { PublicQuote, QuoteDocument } from "@/lib/api/quotes-types";
import { formatDay, formatMoment, rupees } from "@/lib/api/quotes-types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SignaturePad } from "@/components/crm/signature-pad";
import { QuoteDocumentView } from "../../print/quotes/quote-document";

const REASONS = ["The price", "The timing", "We chose another supplier", "Something else"];

export function CustomerQuote({ token, initial }: { token: string; initial: PublicQuote }) {
  const [quote, setQuote] = useState(initial);
  const [sheet, setSheet] = useState<"accept" | "decline" | null>(null);
  const [name, setName] = useState("");
  const [contact, setContact] = useState("");
  const [agree, setAgree] = useState(false);
  const [reason, setReason] = useState("");
  const [detail, setDetail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Electronic signature: typed name, drawn signature, and a code sent to their email.
  const [mode, setMode] = useState<"sign" | "plain">("sign");
  const [email, setEmail] = useState("");
  const [signature, setSignature] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [codeSent, setCodeSent] = useState<{ sentTo: string; devNote: string | null } | null>(null);
  const doc = "number" in quote.document ? (quote.document as QuoteDocument) : null;

  async function respond(action: "accept" | "decline") {
    setBusy(true);
    setError(null);
    try {
      const body = action === "accept"
        ? { action, name: name.trim(), contact: contact.trim(), agree, version: quote.version }
        : { action, reason: [reason, detail.trim()].filter(Boolean).join(": "), version: quote.version };
      const response = await fetch(`/q/${token}/respond`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok) {
        if (data?.error?.code === "quote_revised") {
          setError("This quotation was updated. Reload the page to see the new version.");
        } else {
          setError(data?.error?.message || "That did not go through. Please try again.");
        }
        return;
      }
      setQuote(data as PublicQuote);
      setSheet(null);
    } catch {
      setError("We could not reach the server. Check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  async function signStep(step: "start" | "sign") {
    setBusy(true);
    setError(null);
    try {
      const body = step === "start"
        ? { step, name: name.trim(), email: email.trim(), version: quote.version }
        : { step, name: name.trim(), email: email.trim(), version: quote.version, code: code.trim(), signature, agree };
      const response = await fetch(`/q/${token}/sign`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok) {
        setError(data?.error?.code === "quote_revised"
          ? "This quotation was updated. Reload the page to see the new version."
          : data?.error?.message || "That did not go through. Please try again.");
        return;
      }
      if (step === "start") {
        setCodeSent({ sentTo: data.sentTo, devNote: data.devNote ?? null });
        setCode("");
      } else {
        setQuote(data as PublicQuote);
        setSheet(null);
      }
    } catch {
      setError("We could not reach the server. Check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  const validEmail = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim());
  const contactLine = [quote.sellerPhone, quote.sellerEmail].filter(Boolean).join(" or ");
  let banner: React.ReactNode = null;
  if (quote.status === "accepted") {
    banner = (
      <p className="border border-success/40 bg-success/10 px-3 py-2 text-sm">
        Accepted on {formatMoment(quote.respondedAt)}{quote.respondedBy ? ` by ${quote.respondedBy}` : ""}. {quote.company} has been told.
        {quote.signed && (
          <>
            {" "}Signed electronically{quote.countersigned ? ` and countersigned by ${quote.company}` : ""}.{" "}
            <a className="font-medium underline" href={`/q/${token}/signed-pdf`}>Download the signed copy</a>
          </>
        )}
      </p>
    );
  } else if (quote.status === "rejected") {
    banner = <p className="border border-border bg-surface-2 px-3 py-2 text-sm">You declined this quotation{quote.declineReason ? ` (${quote.declineReason})` : ""}. {quote.company} has been told.</p>;
  } else if (quote.expired) {
    banner = <p className="border border-warning/40 bg-warning/10 px-3 py-2 text-sm">This quotation has expired.{contactLine ? ` Contact ${quote.company} on ${contactLine} for a new one.` : ` Ask ${quote.company} for a new one.`}</p>;
  } else if (quote.status === "revising") {
    banner = <p className="border border-border bg-surface-2 px-3 py-2 text-sm">{quote.company} is updating this quotation. You will get the new version soon.</p>;
  } else if (quote.status === "cancelled") {
    banner = <p className="border border-border bg-surface-2 px-3 py-2 text-sm">This quotation was withdrawn.</p>;
  }

  return (
    <div className="min-h-screen bg-surface-2 pb-28 sm:pb-10">
      <header className="sticky top-0 z-10 border-b border-border bg-surface px-4 py-3">
        <div className="mx-auto flex max-w-[210mm] flex-wrap items-center justify-between gap-2">
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold">{quote.company}</p>
            <p className="text-xs text-muted-foreground">
              Quotation {quote.number}{quote.version > 1 ? ` (revision ${quote.version})` : ""}
              {quote.validUntil ? ` · Valid until ${formatDay(quote.validUntil)}` : ""}
            </p>
          </div>
          <Button size="sm" variant="secondary" className="gap-1.5" asChild>
            <a href={`/q/${token}/pdf`}><Download className="size-3.5" /> PDF</a>
          </Button>
        </div>
      </header>
      <main className="mx-auto max-w-[210mm] space-y-3 px-0 py-3 sm:px-4">
        {banner && <div className="px-4 sm:px-0">{banner}</div>}
        {doc && <div className="border-y border-border sm:border"><QuoteDocumentView doc={doc} /></div>}
        {quote.canRespond && (
          <div className="hidden justify-end gap-2 sm:flex">
            <Button variant="secondary" className="gap-1.5" onClick={() => setSheet("decline")}><X className="size-4" /> Decline</Button>
            <Button className="gap-1.5" onClick={() => setSheet("accept")}><Check className="size-4" /> Accept quotation</Button>
          </div>
        )}
      </main>
      {quote.canRespond && (
        <div className="fixed inset-x-0 bottom-0 z-20 flex items-center gap-2 border-t border-border bg-surface px-4 py-3 sm:hidden">
          <div className="mr-auto min-w-0">
            <p className="text-[11px] text-muted-foreground">Total incl. GST</p>
            <p className="truncate text-sm font-semibold tabular-nums">{rupees(quote.total)}</p>
          </div>
          <Button variant="secondary" size="sm" onClick={() => setSheet("decline")}>Decline</Button>
          <Button size="sm" onClick={() => setSheet("accept")}>Accept</Button>
        </div>
      )}

      <Dialog open={sheet !== null} onOpenChange={(open) => { if (!open) { setSheet(null); setError(null); } }}>
        <DialogContent className="sm:max-w-lg">
          {sheet === "accept" && mode === "sign" ? (
            <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void signStep(codeSent ? "sign" : "start"); }}>
              <DialogHeader>
                <DialogTitle>Sign and accept quotation {quote.number}</DialogTitle>
                <DialogDescription>{rupees(quote.total)} including GST, as shown above.</DialogDescription>
              </DialogHeader>
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="s-name">Your full name</Label>
                  <Input id="s-name" autoComplete="name" required minLength={2} maxLength={120} value={name} disabled={!!codeSent} onChange={(e) => setName(e.target.value)} />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="s-email">Your email</Label>
                  <Input id="s-email" type="email" autoComplete="email" required maxLength={320} value={email} disabled={!!codeSent} onChange={(e) => setEmail(e.target.value)} />
                </div>
              </div>
              <SignaturePad onChange={setSignature} />
              <label className="flex items-start gap-2 text-sm">
                <input type="checkbox" className="mt-1" checked={agree} onChange={(e) => setAgree(e.target.checked)} />
                I accept this quotation and its terms on behalf of {doc?.billTo.company || doc?.billTo.name || "my company"}, and agree to sign it electronically.
              </label>
              {codeSent && (
                <div className="space-y-1.5 border border-border bg-surface-2 p-3">
                  <Label htmlFor="s-code">Code sent to {codeSent.sentTo}</Label>
                  <Input id="s-code" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} />
                  <p className="text-[11px] text-muted-foreground">
                    It works for 10 minutes.{" "}
                    <button type="button" className="underline" disabled={busy} onClick={() => void signStep("start")}>Send a new code</button>
                  </p>
                  {codeSent.devNote && <p className="text-[11px] text-warning">{codeSent.devNote}</p>}
                </div>
              )}
              <p className="text-[11px] text-muted-foreground">
                This is an electronic signature with an audit trail: your name, drawing, email, IP address, browser, the time and a fingerprint (SHA-256) of this exact PDF are recorded. It is not an Aadhaar eSign or a Digital Signature Certificate.
              </p>
              {error && <p role="alert" className="text-sm text-danger">{error}</p>}
              {codeSent ? (
                <Button type="submit" className="w-full gap-1.5" disabled={busy || code.length !== 6 || !signature || !agree}>
                  <FileSignature className="size-4" /> {busy ? "Signing…" : "Sign and accept"}
                </Button>
              ) : (
                <Button type="submit" className="w-full" disabled={busy || name.trim().length < 2 || !validEmail || !signature || !agree}>
                  {busy ? "Sending…" : "Email me a code"}
                </Button>
              )}
              <button type="button" className="w-full text-center text-xs text-muted-foreground underline" onClick={() => { setMode("plain"); setError(null); }}>
                Accept without signing
              </button>
            </form>
          ) : sheet === "accept" ? (
            <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void respond("accept"); }}>
              <DialogHeader>
                <DialogTitle>Accept quotation {quote.number}</DialogTitle>
                <DialogDescription>{rupees(quote.total)} including GST, as shown above.</DialogDescription>
              </DialogHeader>
              <div className="space-y-1.5">
                <Label htmlFor="q-name">Your full name</Label>
                <Input id="q-name" autoComplete="name" required minLength={2} maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="q-contact">Email or phone (optional)</Label>
                <Input id="q-contact" autoComplete="email" maxLength={320} value={contact} onChange={(e) => setContact(e.target.value)} />
              </div>
              <label className="flex items-start gap-2 text-sm">
                <input type="checkbox" className="mt-1" checked={agree} onChange={(e) => setAgree(e.target.checked)} />
                I accept this quotation and its terms on behalf of {doc?.billTo.company || doc?.billTo.name || "my company"}.
              </label>
              {error && <p role="alert" className="text-sm text-danger">{error}</p>}
              <Button type="submit" className="w-full" disabled={busy || name.trim().length < 2 || !agree}>
                {busy ? "Accepting…" : "Accept"}
              </Button>
              <button type="button" className="w-full text-center text-xs text-muted-foreground underline" onClick={() => { setMode("sign"); setError(null); }}>
                Sign electronically instead
              </button>
            </form>
          ) : (
            <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void respond("decline"); }}>
              <DialogHeader>
                <DialogTitle>Decline quotation {quote.number}</DialogTitle>
                <DialogDescription>Tell {quote.company} why, so they can do better.</DialogDescription>
              </DialogHeader>
              <div className="flex flex-wrap gap-2">
                {REASONS.map((r) => (
                  <Button key={r} type="button" size="sm" variant={reason === r ? "default" : "secondary"} onClick={() => setReason(r)}>{r}</Button>
                ))}
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="q-reason">Anything to add (optional)</Label>
                <Textarea id="q-reason" rows={3} maxLength={400} value={detail} onChange={(e) => setDetail(e.target.value)} />
              </div>
              {error && <p role="alert" className="text-sm text-danger">{error}</p>}
              <Button type="submit" variant="destructive" className="w-full" disabled={busy || (!reason && detail.trim().length < 3)}>
                {busy ? "Sending…" : "Decline"}
              </Button>
            </form>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
