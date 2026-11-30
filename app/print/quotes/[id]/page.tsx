"use client";

import { use } from "react";
import { Download, Printer } from "lucide-react";
import { useApi } from "@/lib/api/use-api";
import type { DocumentResponse } from "@/lib/api/quotes-types";
import { formatDay } from "@/lib/api/quotes-types";
import { Button } from "@/components/ui/button";
import { QuoteDocumentView } from "../quote-document";

/**
 * A quotation as it went to the customer: the frozen copy of a sent version (with its issue
 * date, never the date of a later status change), or the live draft. Print it, or download the
 * PDF the server made from the same document.
 */
export default function QuotePrint({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ version?: string }>;
}) {
  const { id } = use(params);
  const { version } = use(searchParams);
  const query = version && /^\d+$/.test(version) ? `?version=${version}` : "";
  const doc = useApi<DocumentResponse>(`/quotes/${encodeURIComponent(id)}/document${query}`);
  if (!doc.data) {
    return (
      <p className="p-8 text-sm" role={doc.error ? "alert" : "status"}>
        {doc.error ?? "Loading quotation…"}
      </p>
    );
  }
  const { document, frozen, sha256 } = doc.data;
  return (
    <div className="mx-auto max-w-[210mm] p-3 sm:p-4 print:p-0">
      <div className="no-print mb-3 flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">
          {frozen
            ? `As sent on ${formatDay(document.issuedOn)} · document ${sha256?.slice(0, 12)}`
            : "Draft: this changes until the quote is sent."}
        </p>
        <div className="flex gap-2">
          <Button size="sm" variant="secondary" className="gap-1.5" asChild>
            <a href={`/print/quotes/${encodeURIComponent(id)}/pdf${query}`}>
              <Download className="size-3.5" /> Download PDF
            </a>
          </Button>
          <Button size="sm" className="gap-1.5" onClick={() => window.print()}>
            <Printer className="size-3.5" /> Print
          </Button>
        </div>
      </div>
      <div className="border border-border print:border-0">
        <QuoteDocumentView doc={document} draft={!frozen} />
      </div>
    </div>
  );
}
