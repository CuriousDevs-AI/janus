"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Phone, PhoneCall, UserPlus } from "lucide-react";
import { apiPage, message } from "@/lib/api/client";
import type { Lead } from "@/lib/api/types";
import { SourceBadge } from "@/components/shared/source-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { formatRelativeTime } from "@/lib/utils";
import { formatPhone } from "@/lib/phone";

const SHOWN = 10;

/**
 * My Day's first list: new leads nobody has called, messaged or written a note on, the longest
 * waiting first. They have no task yet, so without this a day of new leads looks empty.
 */
export function NewLeadsToCall({ mine, crmId, refreshKey, onLog }: { mine: boolean; crmId: string | null; refreshKey: number; onLog: ((lead: Lead) => void) | null }) {
  const [found, setFound] = useState<{ rows: Lead[]; total: number } | null>(null);
  const [error, setError] = useState("");
  const query = `not_contacted=true${mine ? "&owner=me" : ""}${crmId ? `&crm_id=${encodeURIComponent(crmId)}` : ""}`;

  useEffect(() => {
    const controller = new AbortController();
    apiPage<Lead>(`/leads?${query}&sort=oldest&limit=${SHOWN}`, { signal: controller.signal })
      .then(({ rows, total }) => { if (!controller.signal.aborted) { setFound({ rows, total: total ?? rows.length }); setError(""); } })
      .catch((e) => { if (!controller.signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, [query, refreshKey]);

  if (error) return <p role="alert" className="text-xs text-danger">New leads could not be read: {error}</p>;
  if (!found || found.total === 0) return null;
  return (
    <section>
      <div className="mb-2 flex items-center gap-2">
        <UserPlus className="size-4 text-accent" />
        <h3 className="text-sm font-semibold">New leads to call</h3>
        <Badge variant="neutral" className="text-[10px]">{found.total}</Badge>
      </div>
      <ul className="divide-y divide-border border border-border bg-surface">
        {found.rows.map((lead) => (
          <li key={lead.id} className="flex flex-wrap items-center gap-3 px-3 py-2">
            <Link href={`/leads/${lead.id}?workspace=crm-sales`} className="min-w-0 flex-1 hover:text-accent">
              <span className="block truncate text-sm font-medium">{lead.contactName?.trim() || formatPhone(lead.phone) || lead.email || `Lead #${lead.id}`}</span>
              <span className="block truncate text-xs text-muted-foreground">{[lead.company, `came ${formatRelativeTime(lead.createdAt)}`, mine ? null : lead.ownerName ?? "Unassigned"].filter(Boolean).join(" · ")}</span>
            </Link>
            <SourceBadge source={lead.source} />
            {lead.phone && <Button size="sm" variant="secondary" asChild><a href={`tel:${lead.phone}`}><Phone className="size-3.5" /> Call</a></Button>}
            {onLog && <Button size="sm" variant="ghost" onClick={() => onLog(lead)}><PhoneCall className="size-3.5" /> Log call</Button>}
          </li>
        ))}
      </ul>
      {found.total > found.rows.length && (
        <Link href={`/leads?stage=new&notContacted=1${mine ? "&owner=me" : ""}&workspace=crm-sales`} className="mt-2 inline-block text-xs font-medium text-accent hover:underline">All {found.total} new leads</Link>
      )}
    </section>
  );
}
