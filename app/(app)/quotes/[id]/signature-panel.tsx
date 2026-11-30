"use client";

import { useState } from "react";
import { CheckCircle2, Download, FileSignature, ShieldAlert } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { QuoteEsign } from "@/lib/api/quotes-types";
import { formatMoment } from "@/lib/api/quotes-types";
import { SignaturePad } from "@/components/crm/signature-pad";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

const short = (hash: string | null) => (hash ? `${hash.slice(0, 12)}…${hash.slice(-6)}` : "none");

/** The quote's electronic signature: the signed copy, its audit certificate, a fresh hash check, and countersigning. */
export function SignaturePanel({ quoteId, status }: { quoteId: string; status: string }) {
  const result = useApi<QuoteEsign>(`/quotes/${quoteId}/signature`);
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [signature, setSignature] = useState<string | null>(null);
  const [agree, setAgree] = useState(false);
  const [busy, setBusy] = useState(false);
  const data = result.data;
  if (!data) return null;
  const s = data.signed;

  async function countersign() {
    setBusy(true);
    try {
      await api<QuoteEsign>(`/quotes/${quoteId}/countersign`, { method: "POST", body: JSON.stringify({ title: title.trim(), signature, agree }) });
      toast.success("Countersigned. The signed copy now has both signatures.");
      setOpen(false);
      result.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="space-y-2 border border-border bg-surface p-4 text-sm">
      <h2 className="flex items-center gap-1.5 font-semibold"><FileSignature className="size-4" /> Signature</h2>
      {!s ? (
        <p className="text-xs text-muted-foreground">
          {status === "sent"
            ? "Not signed yet. When the customer accepts on the quote link they can sign: typed name, drawn signature and a code sent to their email."
            : "Not signed electronically."}
        </p>
      ) : (
        <>
          <p className="text-xs text-muted-foreground">{s.kind}</p>
          <ul className="space-y-2 text-xs">
            {s.signatures.map((sig) => (
              <li key={sig.party} className="border border-border p-2">
                <p className="font-medium">{sig.party === "customer" ? "Customer" : "Countersigned"}: {sig.name}{sig.title ? `, ${sig.title}` : ""}</p>
                <p className="text-muted-foreground">
                  {formatMoment(sig.signedAt)}{sig.email ? ` · ${sig.email}` : ""}
                  {sig.otpVerifiedAt ? " · email code confirmed" : " · signed in to Janus"}
                  {sig.ip ? ` · ${sig.ip}` : ""}
                </p>
              </li>
            ))}
          </ul>
          <dl className="space-y-1 text-xs">
            <div>
              <dt className="text-muted-foreground">Quotation PDF signed (rev {s.version})</dt>
              <dd className="break-all font-mono" title={s.originalPdfSha256}>SHA-256 {short(s.originalPdfSha256)}</dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Signed copy</dt>
              <dd className="break-all font-mono" title={s.signedPdfSha256 ?? ""}>SHA-256 {short(s.signedPdfSha256)}</dd>
            </div>
          </dl>
          {[s.originalCheck, s.signedCheck].map((c, i) => (
            <p key={i} className={`flex items-start gap-1.5 text-xs ${c.ok ? "text-success" : "text-danger"}`}>
              {c.ok ? <CheckCircle2 className="mt-0.5 size-3.5 shrink-0" /> : <ShieldAlert className="mt-0.5 size-3.5 shrink-0" />}
              {c.message}
            </p>
          ))}
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" className="gap-1.5" asChild disabled={!s.signedCheck.ok}>
              <a href={`/print/quotes/${quoteId}/signed`}><Download className="size-3.5" /> Signed copy and certificate</a>
            </Button>
            {s.canCountersign && <Button size="sm" className="gap-1.5" onClick={() => setOpen(true)}><FileSignature className="size-3.5" /> Countersign</Button>}
          </div>
        </>
      )}
      <p className="border-t border-border pt-2 text-[11px] text-muted-foreground">
        Aadhaar eSign: not connected. {data.aadhaar.message}
      </p>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Countersign for the company</DialogTitle>
            <DialogDescription>Your signature goes on the same PDF the customer signed. You are signed in, so no email code is asked.</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1.5">
              <Label htmlFor="cs-title">Your designation (optional)</Label>
              <Input id="cs-title" maxLength={120} placeholder="Director" value={title} onChange={(e) => setTitle(e.target.value)} />
            </div>
            <SignaturePad onChange={setSignature} />
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-1" checked={agree} onChange={(e) => setAgree(e.target.checked)} />
              I am authorised to sign this quotation for the company.
            </label>
          </div>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button>
            <Button disabled={busy || !signature || !agree} onClick={() => void countersign()}>{busy ? "Signing…" : "Countersign"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
