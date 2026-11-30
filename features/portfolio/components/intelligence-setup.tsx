"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight, FileText } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SectionCard } from "@/components/settings/section-ui";
import { useWorkspace } from "@/components/layout/workspace-context";
import { usePortfolioApi } from "@/features/portfolio/lib/use-portfolio-api";
import type { PortfolioCompany, PortfolioKnowledgeItem } from "@/features/portfolio/types";

/** Fired after a fact or document is added, approved or removed, so every open chat answers with
 * what Janus knows now instead of the list it read when it opened. */
export const knowledgeChanged = "janus-knowledge-changed";
export const announceKnowledge = () => window.dispatchEvent(new Event(knowledgeChanged));

/** What Janus knows about each company beyond its records, as a short read-only summary: approved
 * facts, documents, and what waits for approval. Knowledge is managed in one place, the Knowledge
 * page (same store: janus_api/portfolio/knowledge.py is an adapter over janus_api/knowledge). */
/** `bare` drops the card's own heading, for a page that already names it. */
export function KnowledgeCard({ list, bare = false }: { list: PortfolioCompany[]; bare?: boolean }) {
  const { workspaceId } = useWorkspace();
  const items = usePortfolioApi<PortfolioKnowledgeItem[]>("/portfolio/knowledge");
  const reload = items.reload;
  React.useEffect(() => { window.addEventListener(knowledgeChanged, reload); return () => window.removeEventListener(knowledgeChanged, reload); }, [reload]);

  // Only the companies on this page: one company's Business Management shows only its own.
  const all = (items.data ?? []).filter((item) => list.some((company) => company.id === item.companyId));
  const suggested = all.filter((item) => item.status === "suggested");
  const facts = all.filter((item) => item.kind === "fact" && item.status === "approved");
  const documents = Object.values(all.filter((item) => item.kind === "document").reduce<Record<string, PortfolioKnowledgeItem[]>>((groups, item) => { (groups[item.document ?? item.id] ??= []).push(item); return groups; }, {}));
  const manage = `/knowledge?workspace=${workspaceId}`;
  const many = list.length > 1;

  const content = <div className="flex flex-col gap-3">
    {items.error && <p role="alert" className="text-sm text-danger">What Janus knows could not be read: {items.error}</p>}
    {items.loading && !items.data ? <p className="text-sm text-muted-foreground" role="status">Reading what Janus knows…</p> : <>
      <dl className="grid grid-cols-3 border border-border text-sm">
        <div className="px-3 py-2"><dt className="text-[11px] text-muted-foreground">Facts</dt><dd className="font-semibold tabular-nums">{facts.length}</dd></div>
        <div className="border-l border-border px-3 py-2"><dt className="text-[11px] text-muted-foreground">Documents</dt><dd className="font-semibold tabular-nums">{documents.length}</dd></div>
        <div className="border-l border-border px-3 py-2"><dt className="text-[11px] text-muted-foreground">Waiting for approval</dt><dd className={`font-semibold tabular-nums ${suggested.length ? "text-warning" : ""}`}>{suggested.length}</dd></div>
      </dl>
      {facts.length === 0 && documents.length === 0 && suggested.length === 0
        ? <p className="text-sm text-muted-foreground">Nothing yet. Add what is not in your records, such as &quot;Kavita Stores pays on the 20th&quot; or your refund policy, on the Knowledge page.</p>
        : <ul className="divide-y divide-border border-y border-border text-sm">
          {facts.slice(0, 5).map((item) => <li key={item.id} className="py-1.5">{many && <span className="text-muted-foreground">{item.company}: </span>}{item.body}</li>)}
          {documents.slice(0, 3).map((parts) => <li key={parts[0].document ?? parts[0].id} className="flex items-center gap-2 py-1.5"><FileText className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />{parts[0].title}<span className="text-xs text-muted-foreground">{many ? `${parts[0].company} · ` : ""}{parts.length} passage{parts.length === 1 ? "" : "s"}</span></li>)}
          {facts.length + documents.length > Math.min(facts.length, 5) + Math.min(documents.length, 3) && <li className="py-1.5 text-xs text-muted-foreground">And {facts.length + documents.length - Math.min(facts.length, 5) - Math.min(documents.length, 3)} more on the Knowledge page.</li>}
        </ul>}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">{suggested.length ? "Facts Janus suggested wait for approval on the Knowledge page. " : ""}Add, approve or remove facts, files and web pages there{many ? ", in each company" : ""}.</p>
        <Button asChild size="sm" variant="outline"><Link href={manage}>Manage knowledge<ArrowRight className="size-3.5" /></Link></Button>
      </div>
    </>}
  </div>;
  return bare
    ? <section className="border border-border bg-surface p-4">{content}</section>
    : <SectionCard title="What Janus knows" description="Facts and documents Janus uses beside your records. Everyone who can see a company's figures can see what Janus knows about it. Janus never remembers anything on its own: what it suggests waits for approval.">{content}</SectionCard>;
}
