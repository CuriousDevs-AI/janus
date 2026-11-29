"use client";

import * as React from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { AlertTriangle, CheckCircle2, Clock, FileSpreadsheet, FileText, Globe, Loader2, Lock, Package, ScrollText, Type, BookOpen } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import type { KnowledgeCitation, KnowledgeSource } from "@/lib/api/knowledge-types";
import { cn } from "@/lib/utils";

/** "PDF", "Excel", "Web page" … for a source. */
export function kindLabel(source: Pick<KnowledgeSource, "type" | "format">) {
  if (source.type === "url") return source.format === "pdf" ? "Web PDF" : "Web page";
  if (source.type === "text") return "Text";
  if (source.type === "fact") return "Fact";
  return { pdf: "PDF", docx: "Word", xlsx: "Excel", csv: "CSV", txt: "Text file" }[source.format ?? ""] ?? "File";
}

export function KindIcon({ source, className }: { source: Pick<KnowledgeSource, "type" | "format">; className?: string }) {
  const Icon = source.type === "url" ? Globe
    : source.type === "fact" ? Type
    : source.type === "text" ? ScrollText
    : source.format === "xlsx" || source.format === "csv" ? FileSpreadsheet
    : FileText;
  return <Icon className={cn("size-4 shrink-0 text-muted-foreground", className)} aria-hidden />;
}

export function StatusBadge({ source }: { source: Pick<KnowledgeSource, "status" | "passages" | "error"> }) {
  if (source.status === "processing") return <Badge variant="info"><Loader2 className="size-3 animate-spin" aria-hidden />Processing…</Badge>;
  if (source.status === "failed") return <Badge variant="danger" title={source.error ?? undefined}><AlertTriangle className="size-3" aria-hidden />Failed</Badge>;
  if (source.status === "needs_review") return <Badge variant="warning"><Clock className="size-3" aria-hidden />Waiting for review</Badge>;
  if (source.status === "outdated") return <Badge variant="warning">Outdated</Badge>;
  return <Badge variant="success" className="whitespace-nowrap"><CheckCircle2 className="size-3" aria-hidden />Ready · {source.passages} passage{source.passages === 1 ? "" : "s"}</Badge>;
}

export function InternalBadge() {
  return <Badge variant="neutral" title="Never quoted to customers; still used inside the company"><Lock className="size-3" aria-hidden />Internal only</Badge>;
}

export function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** The detail page of a source, keeping the workspace the person came from. */
export function sourceHref(id: string, workspace: string | null, passageId?: string | null) {
  const query = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  return `/knowledge/${id}${query}${passageId ? `#p${passageId}` : ""}`;
}

function escape(word: string) {
  return word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** The text with the searched words (and their synonyms) marked, whole words only. */
export function Highlight({ text, words }: { text: string; words: string[] }) {
  const usable = words.filter((word) => word.length > 1 || /\d/.test(word));
  if (!usable.length) return <>{text}</>;
  // \b does not see Devanagari letters, so a match must not sit inside a longer word.
  const pattern = new RegExp(`(?<![\\p{L}\\p{M}\\p{N}])(${usable.map(escape).join("|")})(?![\\p{L}\\p{M}\\p{N}])`, "giu");
  const parts = text.split(pattern);
  return <>{parts.map((part, index) => index % 2 === 1 ? <mark key={index} className="bg-warning-muted px-0.5 text-foreground">{part}</mark> : <React.Fragment key={index}>{part}</React.Fragment>)}</>;
}

/** "Based on: Price list (rows 2–14) · PVC pipe 2 inch" under an AI reply, each opening its source. */
export function BasedOn({ sources, workspace, empty }: { sources: KnowledgeCitation[]; workspace: string | null; empty?: React.ReactNode }) {
  if (!sources.length) return empty ? <p className="text-[11px] text-muted-foreground">{empty}</p> : null;
  return (
    <p className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[11px] text-muted-foreground">
      <BookOpen className="size-3" aria-hidden />
      <span>Based on:</span>
      {sources.map((source, index) => {
        const label = <>{source.kind === "product" && <Package className="size-3" aria-hidden />}{source.name}{source.where ? <span className="text-muted-foreground"> ({source.where})</span> : null}</>;
        return (
          <React.Fragment key={source.ref}>
            {index > 0 && <span aria-hidden>·</span>}
            {source.kind === "knowledge" && source.sourceId
              ? <Link href={sourceHref(source.sourceId, workspace, source.passageId)} className="inline-flex items-center gap-1 font-medium text-foreground underline-offset-2 hover:underline">{label}</Link>
              : <Link href={workspace ? `/products?workspace=${encodeURIComponent(workspace)}` : "/products"} className="inline-flex items-center gap-1 font-medium text-foreground underline-offset-2 hover:underline" title="From your product catalogue">{label}</Link>}
          </React.Fragment>
        );
      })}
    </p>
  );
}

/** Under the reply box after Suggest: which knowledge and products the draft used, or that none
 * matched. The draft is never sent by itself. */
export function SuggestionBasis({ sources }: { sources: KnowledgeCitation[] }) {
  const workspace = useSearchParams().get("workspace");
  const add = workspace ? `/knowledge?workspace=${encodeURIComponent(workspace)}` : "/knowledge";
  return (
    <div className="px-0.5">
      <BasedOn
        sources={sources}
        workspace={workspace}
        empty={<>No knowledge matched, so this draft is from the chat only. <Link href={add} className="font-medium text-foreground hover:underline">Add knowledge</Link></>}
      />
    </div>
  );
}
