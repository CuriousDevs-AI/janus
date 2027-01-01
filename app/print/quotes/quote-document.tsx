import { Fragment } from "react";
import type { QuoteDocument, QuoteParty } from "@/lib/api/quotes-types";
import { SUPPLY_TYPES, formatDay, rupees } from "@/lib/api/quotes-types";
import { formatPhone } from "@/lib/phone";

function Party({ title, party }: { title: string; party: Partial<QuoteParty> & { pan?: string } }) {
  const place = [party.city, party.state].filter(Boolean).join(", ") + (party.pin ? ` ${party.pin}` : "");
  return (
    <div className="min-w-0 space-y-0.5 text-sm">
      <p className="text-[11px] font-semibold uppercase tracking-wide text-black/55">{title}</p>
      <p className="font-semibold">{party.company || party.name || "Not recorded"}</p>
      {party.company && party.name && <p>{party.name}</p>}
      {party.address && <p className="break-words">{party.address}</p>}
      {place.trim() && <p>{place.trim()}{party.stateCode ? ` (${party.stateCode})` : ""}</p>}
      {party.gstin && <p>GSTIN: {party.gstin}</p>}
      {party.pan && <p>PAN: {party.pan}</p>}
      {(party.phone || party.email) && <p className="break-words">{[formatPhone(party.phone), party.email].filter(Boolean).join(" · ")}</p>}
    </div>
  );
}

/**
 * The quotation as the customer gets it, from the server's document model (frozen for a sent
 * version). The same model makes the PDF. Laid out for A4 and readable at phone width.
 */
export function QuoteDocumentView({ doc, draft }: { doc: QuoteDocument; draft?: boolean }) {
  const inter = doc.mode === "inter";
  const intra = doc.mode === "intra";
  return (
    <article className="mx-auto w-full max-w-[210mm] space-y-5 bg-white p-4 text-black sm:p-8 print:p-0">
      {draft && (
        <p className="no-print border border-black/20 bg-black/5 px-3 py-2 text-xs">
          Draft preview. The customer gets a fixed copy when it is sent.
        </p>
      )}
      <header className="flex flex-wrap items-start justify-between gap-4 border-b border-black/20 pb-4">
        <div className="min-w-0 space-y-2">
          {doc.seller.logo && (
            // eslint-disable-next-line @next/next/no-img-element -- a stored data URL, not an optimisable asset
            <img src={doc.seller.logo} alt="" className="h-12 w-auto max-w-[180px] object-contain" />
          )}
          <p className="text-base font-semibold">{doc.seller.name || "Company name not recorded"}</p>
          {doc.title && <p className="text-sm italic">{doc.title}</p>}
        </div>
        <div className="text-left text-sm sm:text-right">
          <h1 className="text-2xl font-bold tracking-wide">QUOTATION</h1>
          <p>
            {doc.number}
            {doc.version > 1 ? ` · Revision ${doc.version}` : ""}
          </p>
          <p>Date: {doc.issuedOn ? formatDay(doc.issuedOn) : "Not sent yet"}</p>
          {doc.validUntil && <p>Valid until: {formatDay(doc.validUntil)}</p>}
          {doc.pos.label && <p>Place of supply: {doc.pos.label}</p>}
          {/* Only a supply with its own rules (SEZ, export) is worth saying to the customer. */}
          {doc.supplyLabel !== SUPPLY_TYPES.b2b && doc.supplyLabel !== SUPPLY_TYPES.b2c && <p className="text-black/60">{doc.supplyLabel}</p>}
        </div>
      </header>

      <div className={`grid gap-5 ${doc.shipTo ? "sm:grid-cols-3" : "sm:grid-cols-2"}`}>
        <Party title="From" party={doc.seller} />
        <Party title="Bill to" party={doc.billTo} />
        {doc.shipTo && <Party title="Ship to" party={doc.shipTo} />}
      </div>

      {/* Lines: a table on paper and wide screens, a list on a phone. */}
      <table className="hidden w-full border-collapse text-left text-sm sm:table print:table">
        <thead>
          <tr className="border-y border-black/30">
            <th className="py-2 pr-2 font-semibold">#</th>
            <th className="py-2 pr-2 font-semibold">Description</th>
            <th className="py-2 pr-2 font-semibold">HSN/SAC</th>
            <th className="py-2 pr-2 text-right font-semibold">Qty</th>
            <th className="py-2 pr-2 text-right font-semibold">Rate</th>
            <th className="py-2 pr-2 text-right font-semibold">Disc.</th>
            <th className="py-2 pr-2 text-right font-semibold">Taxable</th>
            <th className="py-2 text-right font-semibold">GST</th>
          </tr>
        </thead>
        <tbody>
          {doc.lines.map((l) => (
            <tr key={l.n} className="border-b border-black/10 align-top">
              <td className="py-1.5 pr-2">{l.n}</td>
              <td className="py-1.5 pr-2">
                {l.description}
                {l.details && <span className="block text-xs text-black/60">{l.details}</span>}
              </td>
              <td className="py-1.5 pr-2">{l.hsn || "—"}</td>
              <td className="py-1.5 pr-2 text-right tabular-nums">{l.quantity} {l.unit}</td>
              <td className="py-1.5 pr-2 text-right tabular-nums">{rupees(l.unitPrice)}</td>
              <td className="py-1.5 pr-2 text-right tabular-nums">{l.discount || "—"}</td>
              <td className="py-1.5 pr-2 text-right tabular-nums">{rupees(l.taxable)}</td>
              <td className="py-1.5 text-right tabular-nums">{l.rate}%</td>
            </tr>
          ))}
        </tbody>
      </table>
      <ol className="divide-y divide-black/10 border-y border-black/30 sm:hidden print:hidden">
        {doc.lines.map((l) => (
          <li key={l.n} className="space-y-0.5 py-2 text-sm">
            <div className="flex justify-between gap-3">
              <span className="min-w-0 font-medium">{l.n}. {l.description}</span>
              <span className="shrink-0 tabular-nums">{rupees(l.taxable)}</span>
            </div>
            {l.details && <p className="text-xs text-black/60">{l.details}</p>}
            <p className="text-xs text-black/60">
              {l.quantity} {l.unit} × {rupees(l.unitPrice)}
              {l.discount ? ` · less ${l.discount}` : ""} · GST {l.rate}% · {l.hsn ? `HSN/SAC ${l.hsn}` : "no HSN/SAC"}
            </p>
          </li>
        ))}
      </ol>

      <div className="grid gap-6 sm:grid-cols-[1fr_auto]">
        <div className="min-w-0 space-y-2 text-sm">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-black/55">Tax summary</p>
          <table className="w-full max-w-md border-collapse text-right text-xs tabular-nums">
            <thead>
              <tr className="border-b border-black/30">
                <th className="py-1 text-left font-semibold">Rate</th>
                <th className="py-1 font-semibold">Taxable</th>
                {inter ? <th className="py-1 font-semibold">IGST</th> : <><th className="py-1 font-semibold">CGST</th><th className="py-1 font-semibold">SGST</th></>}
              </tr>
            </thead>
            <tbody>
              {doc.summary.map((r) => (
                <tr key={r.rate} className="border-b border-black/10">
                  <td className="py-1 text-left">{r.rate}%</td>
                  <td className="py-1">{rupees(r.taxable)}</td>
                  {inter ? <td className="py-1">{rupees(r.igst)}</td> : <><td className="py-1">{rupees(r.cgst)}</td><td className="py-1">{rupees(r.sgst)}</td></>}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="text-xs">{doc.gstBasis}</p>
          {doc.legend && <p className="text-xs font-semibold">{doc.legend}</p>}
        </div>
        <dl className="grid min-w-[240px] grid-cols-[1fr_auto] gap-x-6 gap-y-1 text-sm tabular-nums">
          <dt className="text-black/60">Gross</dt><dd className="text-right">{rupees(doc.totals.gross)}</dd>
          {Number(doc.totals.discount) > 0 && (<><dt className="text-black/60">Discount</dt><dd className="text-right">−{rupees(doc.totals.discount)}</dd></>)}
          <dt className="text-black/60">Taxable value</dt><dd className="text-right">{rupees(doc.totals.taxable)}</dd>
          {inter && (<><dt className="text-black/60">IGST</dt><dd className="text-right">{rupees(doc.totals.igst)}</dd></>)}
          {intra && (<><dt className="text-black/60">CGST</dt><dd className="text-right">{rupees(doc.totals.cgst)}</dd><dt className="text-black/60">SGST</dt><dd className="text-right">{rupees(doc.totals.sgst)}</dd></>)}
          <dt className="border-t border-black/30 pt-1 font-semibold">Total</dt><dd className="border-t border-black/30 pt-1 text-right font-semibold">{rupees(doc.totals.total)}</dd>
        </dl>
      </div>
      <p className="text-sm italic">{doc.amountInWords}</p>

      {([["Payment terms", doc.paymentTerms], ["Delivery", doc.deliveryTerms], ["Terms and conditions", doc.terms], ["Notes", doc.notes]] as const)
        .filter(([, text]) => text)
        .map(([title, text]) => (
          <section key={title} className="text-sm">
            <h2 className="font-semibold">{title}</h2>
            <p className="whitespace-pre-wrap">{text}</p>
          </section>
        ))}
      {doc.bank && (
        <section className="text-sm">
          <h2 className="font-semibold">Bank details</h2>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4">
            {([["Bank", doc.bank.bankName], ["Account name", doc.bank.accountName], ["Account no.", doc.bank.accountNumber], ["IFSC", doc.bank.ifsc], ["Branch", doc.bank.branch], ["UPI", doc.bank.upi]] as const)
              .filter(([, v]) => v)
              .map(([k, v]) => (<Fragment key={k}><dt className="text-black/60">{k}</dt><dd className="break-all">{v}</dd></Fragment>))}
          </dl>
        </section>
      )}
      {doc.supersedes && <p className="text-xs italic">{doc.supersedes}</p>}
      <div className="pt-6 text-right text-sm">
        <p className="font-semibold">For {doc.signatory.company || "the company"}</p>
        <div className="h-10" />
        {doc.signatory.name && <p>{doc.signatory.name}{doc.signatory.title ? `, ${doc.signatory.title}` : ""}</p>}
        <p>Authorised Signatory</p>
      </div>
      <footer className="border-t border-black/20 pt-3 text-xs text-black/60">
        This is a quotation, not a tax invoice.{doc.preparedBy ? ` Prepared by ${doc.preparedBy}.` : ""}
      </footer>
    </article>
  );
}
