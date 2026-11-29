"use client";

import Link from "next/link";
import { ArrowRight, Bot, FileSpreadsheet, Globe, Key, MessageCircle, Phone, Webhook } from "lucide-react";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { PageHeader } from "@/components/shared/page-header";
import { CompanyKeyButton } from "@/components/ai/company-key-button";
import type { Source, WhatsAppConnection } from "@/lib/api/types";

type Card = { key: string; label: string; desc: string; icon: typeof Globe; connected: number; total: number; href: string; action: string; loading: boolean; hidden?: boolean };

const CALL_PRESETS = new Set(["exotel", "knowlarity", "myoperator", "tata_tele"]);

/**
 * Everything this company connects to Janus, each with what is connected now and where it is set
 * up: lead sources by kind, WhatsApp and email numbers, and the company's AI key. Nothing is listed
 * that Janus cannot connect yet.
 */
export default function IntegrationsPage() {
  const session = useSession();
  const sourcesAllowed = can(session, "sources:manage");
  const aiAllowed = can(session, "ai:manage");
  const sources = useApi<Source[]>(sourcesAllowed ? "/sources?limit=100" : null);
  const numbers = useApi<WhatsAppConnection[]>(sourcesAllowed ? "/whatsapp/numbers" : null);
  const keys = useApi<{ provider: string; enabled: boolean }[]>(aiAllowed ? "/ai/credentials" : null);
  const all = sources.data ?? [];
  const count = (pick: (s: Source) => boolean) => {
    const items = all.filter(pick);
    return { connected: items.filter((s) => s.status === "connected").length, total: items.length };
  };
  const chats = numbers.data ?? [];
  const cards: Card[] = [
    { key: "embed", label: "Website forms & chat widget", desc: "Enquiries from your website become leads with an owner.", icon: Globe, ...count((s) => s.connectionKind === "embed"), href: "/lead-sources/new?kind=embed", action: "Add a website form", loading: sources.loading },
    { key: "whatsapp", label: "WhatsApp & email", desc: "Business numbers and inboxes: every new chat becomes a lead, and replies go out from Janus.", icon: MessageCircle, connected: chats.filter((n) => n.status === "connected").length, total: chats.length, href: "/lead-sources/whatsapp", action: "Connect a number or inbox", loading: numbers.loading },
    { key: "calls", label: "Phone calls & missed calls", desc: "Exotel, Knowlarity, MyOperator or Tata Tele: new callers become leads, with recordings.", icon: Phone, ...count((s) => s.connectionKind === "webhook" && CALL_PRESETS.has(s.preset)), href: "/lead-sources/new?kind=webhook&preset=exotel&calls=1", action: "Connect calls", loading: sources.loading },
    { key: "webhook", label: "Webhooks", desc: "Leads from ad forms, Zapier, Make or your own tools, posted to Janus.", icon: Webhook, ...count((s) => s.connectionKind === "webhook" && !CALL_PRESETS.has(s.preset)), href: "/lead-sources/new?kind=webhook&preset=custom", action: "Add a webhook", loading: sources.loading },
    { key: "api", label: "REST API keys", desc: "Your own software creates leads with a key limited to that.", icon: Key, ...count((s) => s.connectionKind === "api_key"), href: "/lead-sources/new?kind=api_key", action: "Create a key", loading: sources.loading },
    { key: "csv", label: "Spreadsheet imports", desc: "Leads from a CSV file, checked row by row before they go in.", icon: FileSpreadsheet, ...count((s) => s.connectionKind === "csv"), href: "/lead-sources/new?kind=csv", action: "Import a file", loading: sources.loading },
    { key: "ai", label: "Company AI key", desc: "Your own AI provider (free or paid) for written answers, suggestions and the Sales Morning Agent.", icon: Bot, connected: (keys.data ?? []).filter((k) => k.enabled).length, total: (keys.data ?? []).length, href: "", action: "Set up a model", loading: keys.loading, hidden: !aiAllowed },
  ];
  const shown = cards.filter((card) => !card.hidden && (card.key === "ai" || sourcesAllowed));
  return (
    <div className="flex h-full flex-col">
      <PageHeader title="Integrations" description="What this company connects to Janus, what is connected now, and where each is set up." />
      <div className="flex-1 overflow-auto px-6 py-4">
        {!shown.length ? <p className="text-sm text-muted-foreground">Ask an owner or admin to connect lead sources and the company&apos;s AI key.</p>
          : <div className="grid gap-3 sm:grid-cols-2">
            {shown.map((card) => {
              const status = card.loading ? null : card.total ? <span className={`text-xs ${card.connected ? "text-success" : "text-warning"}`}>{card.connected} of {card.total} connected</span> : <span className="text-xs text-muted-foreground">Not connected</span>;
              const body = <>
                <span className="flex size-10 shrink-0 items-center justify-center bg-accent-muted text-accent"><card.icon className="size-5" /></span>
                <span className="min-w-0 flex-1">
                  <span className="flex flex-wrap items-center gap-2"><span className="text-sm font-semibold">{card.label}</span>{status}</span>
                  <span className="mt-1 block text-xs text-muted-foreground">{card.desc}</span>
                  {card.key === "ai"
                    ? <span className="mt-2 inline-flex text-xs"><CompanyKeyButton className="font-medium text-accent hover:underline" onSaved={keys.reload}>{card.total ? "Change the key" : card.action}</CompanyKeyButton></span>
                    : <span className="mt-2 inline-flex items-center gap-1 text-xs font-medium text-accent">{card.total ? "Manage" : card.action}<ArrowRight className="size-3" /></span>}
                </span>
              </>;
              const box = "group flex items-start gap-4 border border-border bg-surface p-4 transition-colors hover:border-accent";
              // The AI key is set up here, in a dialog: nobody is sent to Business Management.
              return card.key === "ai" ? <div key={card.key} className={box}>{body}</div>
                : <Link key={card.key} href={card.total && ["embed", "calls", "webhook", "api", "csv"].includes(card.key) ? "/lead-sources?workspace=crm-sales" : card.href} className={box}>{body}</Link>;
            })}
          </div>}
        <p className="mt-6 text-xs text-muted-foreground">Each source&apos;s health, recent events and failed deliveries are in <Link href="/lead-sources?workspace=crm-sales" className="text-accent hover:underline">Lead Sources</Link>.</p>
      </div>
    </div>
  );
}
