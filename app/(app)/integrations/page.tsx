"use client";

import Link from "next/link";
import { ArrowRight, Globe, Key, Plug, Webhook } from "lucide-react";
import { useApi } from "@/lib/api/use-api";
import { PageHeader } from "@/components/shared/page-header";
import type { Source } from "@/lib/api/types";

const KIND_META: Record<string, { label: string; icon: typeof Plug; desc: string }> = {
  webhook: { label: "Webhooks", icon: Webhook, desc: "Receive leads from external services via HTTP POST" },
  api_key: { label: "API Keys", icon: Key, desc: "Programmatic access for importing leads and events" },
  embed: { label: "Embeds", icon: Globe, desc: "Capture leads from your website with embedded forms" },
  oauth: { label: "Connected Apps", icon: Plug, desc: "Third-party integrations like WhatsApp and Meta Ads" },
};

export default function IntegrationsPage() {
  const sources = useApi<Source[]>("/sources");
  const all = sources.data ?? [];

  const groups = Object.entries(KIND_META).map(([kind, meta]) => {
    const items = all.filter((s) => s.connectionKind === kind);
    return { kind, ...meta, count: items.length, active: items.filter((s) => s.status === "connected").length };
  });

  return (
    <div className="flex h-full flex-col">
      <PageHeader title="Integrations" description="Connect external services, manage API keys, and configure data sources for your CRM" />

      <div className="flex-1 overflow-auto px-6 py-4">
        <div className="grid gap-3 sm:grid-cols-2">
          {groups.map((g) => (
            <Link
              key={g.kind}
              href={`/lead-sources?workspace=crm-sales&type=${g.kind}`}
              className="group flex items-start gap-4 rounded-lg border border-border bg-surface p-4 transition-colors hover:border-border-strong hover:shadow-sm"
            >
              <span className="flex size-10 shrink-0 items-center justify-center rounded-lg bg-accent-muted text-accent">
                <g.icon className="size-5" />
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <h3 className="text-sm font-semibold">{g.label}</h3>
                  {g.count > 0 && (
                    <span className="text-xs text-muted-foreground">
                      {g.active} of {g.count} active
                    </span>
                  )}
                </div>
                <p className="mt-1 text-xs text-muted-foreground">{g.desc}</p>
              </div>
              <ArrowRight className="mt-1 size-4 shrink-0 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100" />
            </Link>
          ))}
        </div>

        <div className="mt-6 rounded-lg border border-dashed border-border bg-surface px-6 py-8 text-center">
          <Plug className="mx-auto size-8 text-muted-foreground" />
          <h3 className="mt-3 text-sm font-semibold">All integrations are managed in Lead Sources</h3>
          <p className="mx-auto mt-1.5 max-w-md text-xs text-muted-foreground">
            Create webhooks, generate API keys, embed web forms, and connect third-party apps.
            Each source tracks lead volume, health status, and event history.
          </p>
          <Link
            href="/lead-sources?workspace=crm-sales"
            className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-accent px-4 py-2 text-sm font-medium text-white hover:bg-accent/90 transition-colors"
          >
            Go to Lead Sources <ArrowRight className="size-3.5" />
          </Link>
        </div>
      </div>
    </div>
  );
}
